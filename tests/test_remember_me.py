"""Remember me (vault.py): passwords kept only as ciphertext the team cannot open,
with the key in the student's own browser; signing in again by itself."""
import os
os.environ.setdefault('GEMINI_API_KEY', 'offline-test-key')
os.environ.setdefault('GEMINI_MODEL', 'offline-test-model')
os.environ.setdefault('TELEGRAM_BOT_TOKEN', '123456:offline-test-token')

import unittest
from unittest.mock import AsyncMock, patch

import httpx
from cryptography.fernet import InvalidToken

import bot_store
import grade
import main
import moodle
import portal_schedule
import vault
from test_durable_reminders import FakeRedis

STUDENT = '123456789'
PASSWORD = 'correct horse battery staple'
LESSON = {'course': 'INF 406', 'title': 'Data Ethics', 'day': 'Tu', 'start': '08:30', 'end': '09:20',
          'room': 'I 201', 'section': '02-N', 'source': 'mysdu'}


class RememberMeTests(unittest.IsolatedAsyncioTestCase):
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

    def vault_values(self):
        return {key: value for key, value in self.redis.values.items() if ':vault:' in key}

    async def sign_in(self, remember=True, needs_code=False):
        login = AsyncMock(return_value=needs_code)
        with patch.object(grade.PortalLogin, 'submit_credentials', new=login), \
                patch.object(grade.PortalLogin, 'cookies', return_value={'PHPSESSID': 'site'}):
            response = await self.client.post('/api/me/mysdu/login', headers=self.headers, json={
                'username': STUDENT, 'password': PASSWORD, 'remember': remember})
        self.assertEqual(response.status_code, 200, response.text)
        return response

    async def month(self, login=None, cookies=None):
        login = login or AsyncMock(return_value=False)
        with patch.object(grade.PortalLogin, 'submit_credentials', new=login), \
                patch.object(grade.PortalLogin, 'cookies', return_value=cookies if cookies is not None else {'PHPSESSID': 'again'}), \
                patch.object(portal_schedule, 'fetch_schedule', new=AsyncMock(return_value=[LESSON])):
            response = await self.client.get('/api/me/month?month=2026-11-01')
        return response.json()['mysdu'], login

    def expire_session(self):
        self.client.cookies.delete('sdu_web_mysdu')

    async def test_the_team_sees_only_ciphertext(self):
        response = await self.sign_in()
        self.assertEqual(response.json(), {'status': 'connected', 'remembered': True})
        [(key, sealed)] = self.vault_values().items()
        self.assertNotIn(STUDENT, key)
        for plain in (STUDENT, PASSWORD, 'correct', '"p"'):
            self.assertNotIn(plain, sealed)
        # Not even the site secret (or the bot state key) opens it: the key is in the browser.
        with self.assertRaises(InvalidToken):
            self.redis.store().cipher.decrypt(sealed.encode())
        cookie = response.headers.get_list('set-cookie')
        vault_cookie = next(value for value in cookie if value.startswith('sdu_web_vault='))
        self.assertIn('HttpOnly', vault_cookie)
        self.assertIn('Path=/api/me', vault_cookie)
        self.assertNotIn(PASSWORD, ''.join(cookie))

    async def test_an_expired_session_signs_in_again_by_itself(self):
        await self.sign_in()
        self.expire_session()
        mysdu, login = await self.month()
        self.assertEqual(mysdu['status'], 'ready')
        self.assertTrue(mysdu['remembered'])
        login.assert_awaited_once_with(STUDENT, PASSWORD)
        # The new session is kept: the next read does not sign in again.
        again, second = await self.month()
        self.assertEqual(again['status'], 'ready')
        second.assert_not_awaited()

    async def test_without_remember_me_nothing_is_kept_and_old_entries_go(self):
        await self.sign_in(remember=True)
        self.assertTrue(self.vault_values())
        response = await self.sign_in(remember=False)
        self.assertEqual(response.json(), {'status': 'connected'})
        self.assertEqual(self.vault_values(), {})
        self.expire_session()
        mysdu, login = await self.month()
        self.assertEqual(mysdu['status'], 'expired')
        login.assert_not_awaited()

    async def test_email_code_is_asked_once_without_the_password(self):
        await self.sign_in()
        self.expire_session()
        with patch('web_accounts._pending', return_value={'cookies': {}, 'form': '<form></form>', 'url': 'https://my.sdu.edu.kz/'}):
            mysdu, login = await self.month(login=AsyncMock(return_value=True))
        self.assertEqual((mysdu['status'], mysdu['remembered']), ('code_required', True))
        login.assert_awaited_once()
        # While that code is pending no second e-mail is triggered.
        again, second = await self.month(login=AsyncMock(return_value=True))
        self.assertEqual(again['status'], 'code_required')
        second.assert_not_awaited()

    async def test_a_changed_password_is_forgotten(self):
        await self.sign_in()
        self.expire_session()
        mysdu, _ = await self.month(login=AsyncMock(side_effect=grade.PortalError('bad_credentials')))
        self.assertEqual(mysdu['status'], 'expired')
        self.assertEqual(self.vault_values(), {})

    async def test_disconnect_erases_the_remembered_password(self):
        await self.sign_in()
        response = await self.client.post('/api/me/disconnect', json={'account': 'mysdu'}, headers=self.headers)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(self.vault_values(), {})

    async def test_moodle_is_remembered_too(self):
        with patch.object(moodle, 'login', new=AsyncMock(return_value={'mode': 'token', 'token': 't1', 'username': STUDENT})):
            response = await self.client.post('/api/me/moodle/login', headers=self.headers, json={
                'username': STUDENT, 'password': PASSWORD, 'remember': True})
        self.assertEqual(response.json(), {'status': 'connected', 'remembered': True})
        self.client.cookies.delete('sdu_web_moodle')
        login = AsyncMock(return_value={'mode': 'token', 'token': 't2', 'username': STUDENT})
        with patch.object(moodle, 'login', new=login), \
                patch.object(moodle, 'fetch_month', new=AsyncMock(return_value=[])):
            data = (await self.client.get('/api/me/month?month=2026-11-01')).json()['moodle']
        self.assertEqual((data['status'], data['remembered']), ('ready', True))
        login.assert_awaited_once_with(STUDENT, PASSWORD)

    async def test_without_a_database_remember_me_is_off(self):
        with patch.object(bot_store, 'current', return_value=None):
            config = (await self.client.get('/api/config')).json()
            response = await self.sign_in()
        self.assertFalse(config['remember_me'])
        self.assertEqual(response.json(), {'status': 'connected'})
        self.assertFalse(any(value.startswith('sdu_web_vault=') for value in response.headers.get_list('set-cookie')))

    async def test_another_browser_cannot_read_it(self):
        await self.sign_in()
        [(key, _)] = self.vault_values().items()
        device_id = key.rsplit(':', 2)[1]
        stranger = {'id': device_id, 'key': vault.new_device()['key']}
        self.assertIsNone(await vault.load(stranger, 'mysdu'))


if __name__ == '__main__':
    unittest.main()
