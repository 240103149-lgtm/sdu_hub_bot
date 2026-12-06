"""Telegram mini app: the site reuses the MySDU/Moodle sign-ins made in the bot."""
import os
os.environ.setdefault('GEMINI_API_KEY', 'offline-test-key')
os.environ.setdefault('GEMINI_MODEL', 'offline-test-model')
os.environ.setdefault('TELEGRAM_BOT_TOKEN', '123456:offline-test-token')

import hashlib
import hmac
import json
import time
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch
from urllib.parse import urlencode

import httpx

import bot_store
import main
import telegram_bot
import web_accounts

TOKEN = '123456:offline-test-token'
PORTAL = {'student_id': '240103092', 'cookies': {'PHPSESSID': 'bot-portal-session'}}
MOODLE = {'mode': 'token', 'token': 'bot-moodle-token', 'username': '240103092'}


def init_data(user_id=42, signed_at=None, token=TOKEN, **extra):
    fields = {'auth_date': str(int(signed_at or time.time())), 'query_id': 'AAH-test',
              'user': json.dumps({'id': user_id, 'first_name': 'Student'}), **extra}
    check = '\n'.join(f'{key}={value}' for key, value in sorted(fields.items()))
    secret = hmac.new(b'WebAppData', token.encode(), hashlib.sha256).digest()
    fields['hash'] = hmac.new(secret, check.encode(), hashlib.sha256).hexdigest()
    return urlencode(fields)


class SignatureTests(unittest.TestCase):
    def test_genuine_data_gives_the_user(self):
        self.assertEqual(web_accounts.telegram_user_id(init_data(), TOKEN), 42)

    def test_forged_tampered_or_stale_data_is_rejected(self):
        self.assertIsNone(web_accounts.telegram_user_id(init_data(token='999:other-bot'), TOKEN))
        self.assertIsNone(web_accounts.telegram_user_id(init_data().replace('%22id%22%3A+42', '%22id%22%3A+43'), TOKEN))
        self.assertIsNone(web_accounts.telegram_user_id(init_data(signed_at=time.time() - 2 * 3600), TOKEN))
        self.assertIsNone(web_accounts.telegram_user_id('user=%7B%22id%22%3A42%7D', TOKEN))
        self.assertIsNone(web_accounts.telegram_user_id(init_data(), ''))


class MiniAppSignInTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.env = patch.dict(os.environ, {'WEB_SESSION_SECRET': 'offline-test-session-encryption-key', 'TELEGRAM_BOT_TOKEN': TOKEN})
        self.env.start()
        self.client = httpx.AsyncClient(transport=httpx.ASGITransport(app=main.app), base_url='https://hub.test')
        self.headers = {'X-SDU-Hub': '1', 'Origin': 'https://hub.test'}
        self.store = SimpleNamespace(load_user=AsyncMock(return_value={'portal': PORTAL, 'moodle': MOODLE, 'lang': 'kk'}))

    async def asyncTearDown(self):
        await self.client.aclose()
        self.env.stop()

    async def sign_in(self, data):
        with patch.object(bot_store, 'current', return_value=self.store):
            return await self.client.post('/api/me/telegram', json={'init_data': data}, headers=self.headers)

    def session(self, response, account):
        cookie = next(c for c in response.headers.get_list('set-cookie') if c.startswith(web_accounts.PREFIX + account + '='))
        # A token ending in "=" padding is sent quoted; the server unquotes it, and
        # cryptography >= 51 no longer skips the quotes when decoding.
        token = cookie.split(';')[0].split('=', 1)[1].strip('"')
        self.assertIn('HttpOnly', cookie)
        return json.loads(web_accounts._cipher().decrypt(token.encode()))['session']

    async def test_bot_sign_ins_become_site_sessions(self):
        response = await self.sign_in(init_data())
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json(), {'mysdu': True, 'moodle': True})
        self.store.load_user.assert_awaited_once_with(42)
        self.assertEqual(self.session(response, 'mysdu'), {'cookies': PORTAL['cookies'], 'student_id': '240103092'})
        self.assertEqual(self.session(response, 'student'), {'student_id': '240103092'})
        self.assertEqual(self.session(response, 'moodle'), MOODLE)
        self.assertNotIn('bot-portal-session', response.text)

    async def test_forged_data_reads_nothing(self):
        response = await self.sign_in(init_data(token='999:other-bot'))
        self.assertEqual((response.status_code, response.json()['detail']), (401, 'invalid_telegram_data'))
        self.store.load_user.assert_not_awaited()
        self.assertFalse(response.headers.get_list('set-cookie'))

    async def test_needs_the_site_header(self):
        with patch.object(bot_store, 'current', return_value=self.store):
            response = await self.client.post('/api/me/telegram', json={'init_data': init_data()})
        self.assertEqual(response.status_code, 403)
        self.store.load_user.assert_not_awaited()

    async def test_student_not_signed_in_in_the_bot(self):
        self.store.load_user.return_value = None
        response = await self.sign_in(init_data())
        self.assertEqual(response.json(), {'mysdu': False, 'moodle': False})
        # Only the Telegram user (for answers from the help desk), no account session.
        self.assertEqual([cookie.split('=', 1)[0] for cookie in response.headers.get_list('set-cookie')], ['sdu_web_telegram'])

    async def test_site_sign_in_is_kept(self):
        token = web_accounts._cipher().encrypt(json.dumps({'account': 'mysdu', 'session': {'cookies': {'PHPSESSID': 'site'}}}).encode()).decode()
        self.client.cookies.set(web_accounts.PREFIX + 'mysdu', token, domain='hub.test', path='/api/me')
        response = await self.sign_in(init_data())
        self.assertEqual(response.json(), {'mysdu': True, 'moodle': True})
        self.assertFalse(any(c.startswith(web_accounts.PREFIX + 'mysdu=') for c in response.headers.get_list('set-cookie')))

    async def test_without_bot_state(self):
        with patch.object(bot_store, 'current', return_value=None):
            response = await self.client.post('/api/me/telegram', json={'init_data': init_data()}, headers=self.headers)
        self.assertEqual(response.status_code, 503)


class MenuButtonTests(unittest.IsolatedAsyncioTestCase):
    async def test_menu_button_opens_the_calendar(self):
        bot = SimpleNamespace(set_chat_menu_button=AsyncMock())
        await telegram_bot._set_mini_app_button(SimpleNamespace(bot=bot))
        button = bot.set_chat_menu_button.call_args.kwargs['menu_button']
        self.assertEqual(button.web_app.url, 'https://sdu-hub-bot.vercel.app/?view=schedule')
        with patch.dict(os.environ, {'WEBAPP_URL': 'http://insecure.example'}):
            self.assertIsNone(telegram_bot.mini_app_url())


if __name__ == '__main__':
    unittest.main()
