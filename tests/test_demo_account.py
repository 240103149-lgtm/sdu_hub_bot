"""The test account (demo_account.py): sample data, never MySDU or Moodle."""
import os
os.environ.setdefault('GEMINI_API_KEY', 'offline-test-key')
os.environ.setdefault('GEMINI_MODEL', 'offline-test-model')
os.environ.setdefault('TELEGRAM_BOT_TOKEN', '123456:offline-test-token')

import unittest
from datetime import datetime
from unittest.mock import AsyncMock, patch

import httpx

import bot_store
import demo_account
import grade
import main
import moodle
import rooms
import saved_schedule
from test_durable_reminders import FakeRedis

DEMO = {'DEMO_ACCOUNT_ID': '000000000', 'DEMO_ACCOUNT_PASSWORD': 'offline-demo-password'}


def no_network(*args, **kwargs):
    raise AssertionError('the test account must not contact MySDU or Moodle')


class DemoAccountTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.env = patch.dict(os.environ, {'WEB_SESSION_SECRET': 'offline-test-session-encryption-key', **DEMO})
        self.env.start()
        self.redis = FakeRedis()
        self.patches = [patch.object(bot_store, 'current', return_value=self.redis.store()),
                        patch.object(grade.PortalLogin, 'submit_credentials', new=AsyncMock(side_effect=no_network)),
                        patch.object(moodle, 'login', new=AsyncMock(side_effect=no_network)),
                        patch.object(moodle, 'fetch_month', new=AsyncMock(side_effect=no_network))]
        for item in self.patches:
            item.start()
        self.client = httpx.AsyncClient(transport=httpx.ASGITransport(app=main.app), base_url='https://hub.test')
        self.headers = {'X-SDU-Hub': '1', 'Origin': 'https://hub.test'}

    async def asyncTearDown(self):
        await self.client.aclose()
        for item in reversed(self.patches):
            item.stop()
        self.env.stop()

    async def sign_in(self, account, password=DEMO['DEMO_ACCOUNT_PASSWORD']):
        return await self.client.post(f'/api/me/{account}/login', headers=self.headers,
                                      json={'username': DEMO['DEMO_ACCOUNT_ID'], 'password': password})

    async def test_sample_month_without_the_university(self):
        for account in ('mysdu', 'moodle'):
            response = await self.sign_in(account)
            self.assertEqual(response.json(), {'status': 'connected', 'demo': True})
        today = datetime.now(rooms.CAMPUS_TZ).date()
        data = (await self.client.get('/api/me/month')).json()
        self.assertEqual((data['mysdu']['status'], data['mysdu']['demo']), ('ready', True))
        self.assertEqual((data['moodle']['status'], data['moodle']['demo']), ('ready', True))
        expected = {item.title for item in demo_account.deadlines()
                    if datetime.fromtimestamp(item.due, rooms.CAMPUS_TZ).month == today.month}
        self.assertEqual({item['title'] for item in data['moodle']['items']}, expected)
        # Nothing of the test account is saved in the timetable database.
        self.assertIsNone(await saved_schedule.load(DEMO['DEMO_ACCOUNT_ID']))
        self.assertFalse(any(':schedule:' in key for key in self.redis.values))

    async def test_bot_reads_sample_data_for_the_test_account(self):
        import notifications
        import portal_schedule
        cookies = demo_account.portal_cookies()
        with patch.object(httpx.AsyncClient, 'send', new=AsyncMock(side_effect=no_network)):
            self.assertEqual(len(await portal_schedule.fetch_schedule(cookies)), len(demo_account.TIMETABLE))
            self.assertEqual((await grade.fetch_transcript(cookies))[0].gpa, '3.42')
            upcoming = await moodle.fetch_deadlines(demo_account.session(), upcoming_only=True)
        self.assertEqual([item.title for item in upcoming][0], 'Lab 4: Architecture diagram')
        # Its classes are reminded any week, also outside the teaching terms.
        monday = datetime(2027, 8, 2, 8, 45, tzinfo=rooms.CAMPUS_TZ)  # no term: August
        self.assertEqual(notifications.upcoming_personal(demo_account.timetable(), monday), [])
        reminded = notifications.upcoming_personal(demo_account.timetable(), monday, any_day=True)
        self.assertEqual([item['title'] for item in reminded], ['Software Architecture'])

    async def test_one_tap_test_account_on_my_calendar(self):
        response = await self.client.post('/api/me/demo', headers=self.headers, json={})
        self.assertEqual(response.json(), {'status': 'connected', 'demo': True})
        data = (await self.client.get('/api/me/month')).json()
        self.assertEqual((data['mysdu']['demo'], data['moodle']['demo']), (True, True))
        with patch.dict(os.environ, {'DEMO_ACCOUNT_PASSWORD': 'off'}):
            self.assertEqual((await self.client.post('/api/me/demo', headers=self.headers, json={})).status_code, 404)

    async def test_wrong_password_is_refused_and_counted(self):
        response = await self.sign_in('mysdu', password='wrong')
        self.assertEqual((response.status_code, response.json()['detail']), (401, 'bad_credentials'))
        self.assertFalse(any(value.startswith('sdu_web_mysdu=') for value in response.headers.get_list('set-cookie')))

    async def test_can_be_turned_off(self):
        with patch.dict(os.environ, {'DEMO_ACCOUNT_PASSWORD': 'off'}):
            self.assertIsNone(demo_account.credentials())
            self.assertFalse(demo_account.matches(DEMO['DEMO_ACCOUNT_ID'], 'off'))

    async def test_assistant_sees_the_sample_data(self):
        import web_assistant
        toolbox = web_assistant.WebToolbox()
        toolbox.portal_loaded = True
        toolbox.portal = demo_account.session()
        toolbox.moodle = demo_account.session()
        schedule = await toolbox._run('get_my_schedule', {}, 'en')
        self.assertEqual([row['room'] for row in schedule.data['classes']][:2], ['G107', 'D117'])
        grades = await toolbox._run('get_my_grades', {}, 'en')
        self.assertEqual(grades.data['semesters'][0]['gpa'], '3.42')
        deadlines = await toolbox._run('get_my_deadlines', {}, 'en')
        self.assertEqual(len(deadlines.data['deadlines']), len(demo_account.DEADLINES))


if __name__ == '__main__':
    unittest.main()
