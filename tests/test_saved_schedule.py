"""Saved MySDU timetables in Redis: written on every good read, used when MySDU cannot be read."""
import os
os.environ.setdefault('GEMINI_API_KEY', 'offline-test-key')
os.environ.setdefault('GEMINI_MODEL', 'offline-test-model')
os.environ.setdefault('TELEGRAM_BOT_TOKEN', '123456:offline-test-token')

import time
import unittest
from datetime import datetime
from unittest.mock import AsyncMock, patch

import httpx

import bot_store
import grade
import main
import notifications
import portal_schedule
import rooms
import saved_schedule
import web_accounts
from test_durable_reminders import FakeRedis
from test_reminder_times_outage import fake_app, texts

STUDENT = '123456789'
LESSON = {'course': 'INF 406', 'title': 'Data Ethics', 'day': 'Tu', 'start': '08:30', 'end': '09:20',
          'room': 'I 201', 'section': '02-N', 'source': 'mysdu'}


class SavedScheduleStoreTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.redis = FakeRedis()
        self.current = patch.object(bot_store, 'current', return_value=self.redis.store())
        self.current.start()

    async def asyncTearDown(self):
        self.current.stop()

    async def test_round_trip_is_encrypted_and_keyed_without_the_number(self):
        self.assertTrue(await saved_schedule.save(STUDENT, [LESSON]))
        [(key, value)] = self.redis.values.items()
        self.assertTrue(key.startswith('sduhub:bot:schedule:'))
        self.assertNotIn(STUDENT, key)
        self.assertNotIn('INF 406', value)
        saved = await saved_schedule.load(STUDENT)
        self.assertEqual(saved['items'], [LESSON])
        self.assertAlmostEqual(saved['saved_at'], time.time(), delta=5)
        self.assertIsNone(await saved_schedule.load('240103093'))

    async def test_unchanged_timetable_is_not_rewritten(self):
        await saved_schedule.save(STUDENT, [LESSON])
        self.assertFalse(await saved_schedule.save(STUDENT, [LESSON]))
        self.assertTrue(await saved_schedule.save(STUDENT, [{**LESSON, 'room': 'F305'}]))

    async def test_invalid_number_or_redis_down_is_harmless(self):
        self.assertFalse(await saved_schedule.save('123', [LESSON]))
        self.assertEqual(self.redis.values, {})
        self.redis.down = True
        self.assertFalse(await saved_schedule.save(STUDENT, [LESSON]))
        self.assertIsNone(await saved_schedule.load(STUDENT))

    async def test_forget(self):
        await saved_schedule.save(STUDENT, [LESSON])
        await saved_schedule.forget(STUDENT)
        self.assertIsNone(await saved_schedule.load(STUDENT))

    async def test_bot_reads_are_saved_for_the_website(self):
        data = {'portal': {'student_id': STUDENT, 'cookies': {'sid': 'bot'}}}
        with patch.object(portal_schedule, 'fetch_schedule', new=AsyncMock(return_value=[LESSON])):
            await notifications.personal_classes(data)
        self.assertEqual((await saved_schedule.load(STUDENT))['items'], [LESSON])

    async def test_outage_reminders_come_only_from_a_recent_saved_timetable(self):
        # The website saved the timetable; the bot has no copy of its own. A copy
        # older than a week may be last semester's: no reminders from it.
        grade._probe.clear()
        lesson = {**LESSON, 'day': 'Mo', 'start': '12:30', 'end': '13:20'}
        now = datetime(2026, 11, 23, 12, 15, tzinfo=rooms.CAMPUS_TZ)  # a Monday, 15 minutes before
        down = AsyncMock(side_effect=grade.PortalError('unavailable'))
        for age, expected in ((3600, 1), (6 * 86400, 1), (notifications.STALE_SCHEDULE + 3600, 0), (150 * 86400, 0)):
            self.redis.values.clear()
            with patch.object(time, 'time', return_value=now.timestamp() - age):
                await saved_schedule.save(STUDENT, [lesson])
            data = {'lang': 'en', 'portal': {'student_id': STUDENT, 'cookies': {'sid': 'bot'}},
                    'class_notifications': True}
            app = fake_app(data)
            with patch.object(portal_schedule, 'fetch_schedule', new=down), \
                    patch.object(time, 'time', return_value=now.timestamp()):
                await notifications.check_user(app, 42, now)
            self.assertEqual(sum('Data Ethics' in text for text in texts(app)), expected, age)
            self.assertIn('portal', data)  # an outage never signs the student out


class SavedScheduleWebsiteTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.env = patch.dict(os.environ, {'WEB_SESSION_SECRET': 'offline-test-session-encryption-key'})
        self.env.start()
        self.redis = FakeRedis()
        self.current = patch.object(bot_store, 'current', return_value=self.redis.store())
        self.current.start()
        self.client = httpx.AsyncClient(transport=httpx.ASGITransport(app=main.app), base_url='https://hub.test')
        self.headers = {'X-SDU-Hub': '1', 'Origin': 'https://hub.test'}

    async def asyncTearDown(self):
        await self.client.aclose()
        self.current.stop()
        self.env.stop()

    async def sign_in(self):
        login = AsyncMock(return_value=False)
        with patch.object(grade.PortalLogin, 'submit_credentials', new=login), \
                patch.object(grade.PortalLogin, 'cookies', return_value={'PHPSESSID': 'site'}):
            response = await self.client.post('/api/me/mysdu/login', json={'username': STUDENT, 'password': 'pw'}, headers=self.headers)
        self.assertEqual(response.json(), {'status': 'connected'})

    async def month(self, **fetch):
        with patch.object(portal_schedule, 'fetch_schedule', new=AsyncMock(**fetch)):
            return (await self.client.get('/api/me/month?month=2026-11-01')).json()['mysdu']

    async def test_good_read_is_saved_and_shown_during_an_outage(self):
        await self.sign_in()
        fresh = await self.month(return_value=[LESSON])
        self.assertEqual(fresh['status'], 'ready')
        self.assertNotIn('saved_at', fresh)
        self.assertEqual((await saved_schedule.load(STUDENT))['items'], [LESSON])

        down = await self.month(side_effect=grade.PortalError('unavailable'))
        self.assertEqual(down['status'], 'unavailable')
        self.assertEqual([item['date'] for item in down['items']], [item['date'] for item in fresh['items']])
        self.assertIn('saved_at', down)

    async def test_expired_session_still_shows_the_saved_timetable(self):
        await self.sign_in()
        await self.month(return_value=[LESSON])
        expired = await self.month(side_effect=grade.PortalError('session_expired'))
        self.assertEqual(expired['status'], 'expired')
        self.assertTrue(expired['items'])
        # The MySDU cookie is gone now; the student cookie still finds the saved copy.
        later = await self.month(side_effect=AssertionError('MySDU must not be called'))
        self.assertEqual((later['status'], bool(later['items'])), ('expired', True))

    async def test_disconnect_forgets_the_saved_timetable(self):
        await self.sign_in()
        await self.month(return_value=[LESSON])
        response = await self.client.post('/api/me/disconnect', json={'account': 'mysdu'}, headers=self.headers)
        self.assertEqual(response.status_code, 200)
        self.assertIsNone(await saved_schedule.load(STUDENT))
        after = await self.month(side_effect=AssertionError('MySDU must not be called'))
        self.assertEqual((after['status'], after['items']), ('disconnected', []))


if __name__ == '__main__':
    unittest.main()
