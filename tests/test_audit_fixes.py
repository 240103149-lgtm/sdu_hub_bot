"""Fixes from the December 2026 audit.

- US7 on the website: wrong passwords lock the account there too, and with
  Redis the bot and the website share one lock per account.
- Edited messages and channel posts never reach the handlers.
- An unexpected Moodle calendar answer is "unexpected_page", not a 500.
- One forged history message cannot make a model request huge.
- The webhook answers 400 to a body that is not a Telegram update.
"""
import os
os.environ.setdefault('GEMINI_API_KEY', 'offline-test-key')
os.environ.setdefault('GEMINI_MODEL', 'offline-test-model')
os.environ.setdefault('TELEGRAM_BOT_TOKEN', '123456:offline-test-token')

import unittest
from unittest.mock import AsyncMock, patch

import httpx

import bot_store
import core
import grade
import login_guard
import main
import moodle
import web_accounts
from harness import BotHarness
from test_durable_reminders import FakeRedis

STUDENT = '240103149'


class WebsiteLockTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.env = patch.dict(os.environ, {'WEB_SESSION_SECRET': 'offline-test-session-encryption-key'})
        self.env.start()
        web_accounts._FAILURES.clear()
        self.client = httpx.AsyncClient(transport=httpx.ASGITransport(app=main.app), base_url='https://hub.test')
        self.headers = {'X-SDU-Hub': '1', 'Origin': 'https://hub.test'}

    async def asyncTearDown(self):
        await self.client.aclose()
        web_accounts._FAILURES.clear()
        self.env.stop()

    async def moodle_login(self, error=None):
        login = AsyncMock(side_effect=moodle.MoodleError(error)) if error else \
            AsyncMock(return_value={'mode': 'token', 'token': 'private', 'username': STUDENT})
        with patch.object(moodle, 'login', new=login):
            response = await self.client.post('/api/me/moodle/login', headers=self.headers,
                                              json={'username': STUDENT, 'password': 'test-password'})
        return response, login

    async def test_five_wrong_moodle_passwords_lock_the_website_sign_in(self):
        for _ in range(login_guard.MAX_FAILURES - 1):
            response, _ = await self.moodle_login('bad_credentials')
            self.assertEqual((response.status_code, response.json()['detail']), (401, 'bad_credentials'))
        response, _ = await self.moodle_login('bad_credentials')
        self.assertEqual((response.status_code, response.json()['detail']), (429, 'account_locked'))
        self.assertEqual(int(response.headers['retry-after']), int(login_guard.LOCK_SECONDS))
        # Even the right password waits now, and Moodle is not contacted.
        response, login = await self.moodle_login()
        self.assertEqual(response.status_code, 429)
        login.assert_not_awaited()
        self.assertIsNone(self.client.cookies.get(web_accounts.PREFIX + 'moodle'))

    async def test_a_right_password_resets_the_count(self):
        for _ in range(login_guard.MAX_FAILURES - 1):
            await self.moodle_login('bad_credentials')
        response, _ = await self.moodle_login()
        self.assertEqual(response.json(), {'status': 'connected'})
        response, _ = await self.moodle_login('bad_credentials')
        self.assertEqual(response.status_code, 401)  # counting starts again

    async def test_an_outage_is_not_a_wrong_password(self):
        for _ in range(login_guard.MAX_FAILURES + 1):
            response, _ = await self.moodle_login('unavailable')
            self.assertEqual(response.status_code, 502)

    async def test_portal_wrong_passwords_lock_too(self):
        class Wrong:
            async def submit_credentials(self, *args):
                raise grade.PortalError('bad_credentials')

            async def close(self):
                pass

        with patch.object(grade, 'PortalLogin', Wrong):
            codes = []
            for _ in range(login_guard.MAX_FAILURES):
                response = await self.client.post('/api/me/mysdu/login', headers=self.headers,
                                                  json={'username': STUDENT, 'password': 'test-password'})
                codes.append(response.status_code)
        self.assertEqual(codes, [401] * (login_guard.MAX_FAILURES - 1) + [429])


class SharedLockTests(unittest.IsolatedAsyncioTestCase):
    """With Redis, a lock set on one instance (or by the bot) holds everywhere."""

    async def asyncSetUp(self):
        self.redis = FakeRedis()
        self.current = patch.object(bot_store, 'current', return_value=self.redis.store())
        self.current.start()

    async def asyncTearDown(self):
        self.current.stop()

    async def test_count_and_lock_are_shared_between_tables(self):
        bot_data, website = {}, {}  # two instances, each with its own memory
        for attempt in range(login_guard.MAX_FAILURES - 1):
            table = bot_data if attempt % 2 else website
            self.assertGreater(await login_guard.record_failure_shared(table, 'portal', STUDENT), 0)
        self.assertEqual(await login_guard.record_failure_shared(bot_data, 'portal', STUDENT), 0)
        self.assertGreater(await login_guard.locked_for_shared(website, 'portal', STUDENT), 0)
        self.assertGreater(await login_guard.locked_for_shared({}, 'portal', STUDENT), 0)
        self.assertEqual(await login_guard.locked_for_shared({}, 'moodle', STUDENT), 0)
        self.assertFalse(any(STUDENT in key for key in self.redis.values))  # only a hash of the account

    async def test_success_clears_the_shared_count(self):
        for _ in range(login_guard.MAX_FAILURES - 1):
            await login_guard.record_failure_shared({}, 'moodle', STUDENT)
        await login_guard.record_success_shared({}, 'moodle', STUDENT)
        self.assertEqual(await login_guard.record_failure_shared({}, 'moodle', STUDENT), login_guard.MAX_FAILURES - 1)

    async def test_redis_down_falls_back_to_memory(self):
        self.redis.down = True
        table = {}
        for _ in range(login_guard.MAX_FAILURES - 1):
            await login_guard.record_failure_shared(table, 'portal', STUDENT)
        self.assertEqual(await login_guard.record_failure_shared(table, 'portal', STUDENT), 0)
        self.assertGreater(await login_guard.locked_for_shared(table, 'portal', STUDENT), 0)


class EditedMessageTests(BotHarness):
    async def test_an_edit_during_the_password_step_changes_nothing(self):
        await self.text('/grade')
        await self.tap('grade:register')
        await self.text(STUDENT)
        asked = len(self.sent_texts())
        await self.process({'edited_message': {**self.message(text='an edited question'), 'edit_date': 1}})
        self.assertEqual(len(self.sent_texts()), asked)  # no answer, no crash (tearDown checks errors)
        self.assertEqual(self.app.user_data[42].get('grade_sid'), STUDENT)  # still waiting for the password
        self.ai.assert_not_awaited()

    async def test_an_edited_question_is_not_answered_again(self):
        await self.process({'edited_message': {**self.message(text='When is the exam week?'), 'edit_date': 1}})
        self.ai.assert_not_awaited()
        self.send.assert_not_awaited()


class MoodleMonthTests(unittest.IsolatedAsyncioTestCase):
    async def month(self, payload):
        def respond(request):
            return httpx.Response(200, json=payload)
        with patch.object(moodle, '_client', side_effect=lambda transport=None, cookies=None: httpx.AsyncClient(
                transport=httpx.MockTransport(respond))):
            return await moodle.fetch_month({'mode': 'token', 'token': 'test'}, 2026, 12)

    async def test_unexpected_shapes_are_unexpected_page(self):
        for payload in ({'weeks': ['not a week']}, {'weeks': [{'days': [None, {'events': None}]}]}):
            self.assertEqual(await self.month(payload), [])
        with self.assertRaises(moodle.MoodleError) as error:
            await self.month(['not', 'a', 'calendar'])
        self.assertEqual(error.exception.key, 'unexpected_page')


class HistoryTests(unittest.TestCase):
    def test_one_history_message_is_capped(self):
        role, text = core._as_turn({'role': 'user', 'text': 'x' * 100_000})
        self.assertEqual((role, len(text)), ('user', core.MAX_TURN_LENGTH))


class WebhookTests(unittest.IsolatedAsyncioTestCase):
    async def test_a_body_that_is_not_an_update_is_rejected(self):
        with patch.object(main, 'TELEGRAM_MODE', 'webhook'), patch.object(main, 'WEBHOOK_SECRET', 'secret'):
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=main.app), base_url='https://hub.test') as client:
                wrong = await client.post(main.WEBHOOK_PATH, content=b'{}', headers={'X-Telegram-Bot-Api-Secret-Token': 'nope'})
                broken = await client.post(main.WEBHOOK_PATH, content=b'not json', headers={'X-Telegram-Bot-Api-Secret-Token': 'secret'})
                listed = await client.post(main.WEBHOOK_PATH, json=[1, 2], headers={'X-Telegram-Bot-Api-Secret-Token': 'secret'})
        self.assertEqual(wrong.status_code, 403)
        self.assertEqual((broken.status_code, listed.status_code), (400, 400))


if __name__ == '__main__':
    unittest.main()
