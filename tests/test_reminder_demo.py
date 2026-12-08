"""/test: the test account's made-up timetable and tasks, their reminders, the readable copy.

Telegram and Redis are fakes, so no network request is made. The clock is moved
forward instead of waiting.
"""
import os
os.environ.setdefault('GEMINI_API_KEY', 'offline-test-key')
os.environ.setdefault('GEMINI_MODEL', 'offline-test-model')
os.environ.setdefault('TELEGRAM_BOT_TOKEN', '123456:offline-test-token')

import json
import time
import unittest
from contextlib import contextmanager
from datetime import datetime, timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import httpx
from telegram.error import NetworkError

import assistant_bot
import bot_store
import main
import moodle
import notifications
import portal_schedule
import reminder_demo
import reminder_demo_bot
import rooms
from harness import BotHarness
from test_durable_reminders import LESSON, FakeRedis

COPY = 'sduhub:test:42'


def at(*parts):
    return datetime(*parts, tzinfo=rooms.CAMPUS_TZ)


def due_keys(data, moment):
    return [(item['part'], item['kind']) for item in reminder_demo.due(data, int(moment.timestamp()), 'en')]


class MadeUpItemsTests(unittest.TestCase):
    def test_ids_come_from_the_environment(self):
        with patch.dict(os.environ, {'TEST_TELEGRAM_IDS': ' 42, 77;name,,-5 '}):
            self.assertEqual(reminder_demo.tester_ids(), {42, 77})
            self.assertTrue(reminder_demo.is_tester(42))
            self.assertFalse(reminder_demo.is_tester(43))
            self.assertFalse(reminder_demo.is_tester(None))
        with patch.dict(os.environ, {'TEST_TELEGRAM_IDS': ''}):
            self.assertEqual(reminder_demo.tester_ids(), set())

    def test_lead_times_are_the_default_ones(self):
        self.assertEqual((reminder_demo.CLASS_LEAD // 60,), notifications.DEFAULT_LEADS['class'])
        self.assertEqual((reminder_demo.DEADLINE_LEAD // 3600,), notifications.DEFAULT_LEADS['deadline'])

    def test_works_at_any_second_day_and_season(self):
        # The last second of a minute, just before midnight, a Sunday, after the end of teaching.
        for now in (at(2026, 12, 7, 15, 30, 59), at(2026, 12, 7, 23, 50, 1), at(2026, 12, 13, 12, 0), at(2027, 7, 1, 3, 0, 30)):
            with self.subTest(now=now):
                data = {}
                reminder_demo.start(data, now)
                minute = now.replace(second=0)
                self.assertEqual(due_keys(data, now), [('now', 'class'), ('now', 'deadline')])
                self.assertEqual(len(due_keys(data, minute + timedelta(seconds=179))), 2)
                self.assertEqual(due_keys(data, minute + timedelta(minutes=3)),
                                 [('now', 'class'), ('now', 'deadline'), ('auto', 'class'), ('auto', 'deadline')])
                # A class that has started needs no reminder; nothing is sent after the second one.
                self.assertNotIn(('now', 'class'), due_keys(data, minute + timedelta(minutes=15)))
                self.assertEqual(due_keys(data, minute + timedelta(minutes=18)), [])
                first = reminder_demo.items(data['reminder_test'], 'en')[0]
                begins = minute + timedelta(minutes=15)
                self.assertEqual((first['day'], first['start']), (rooms.DAYS[begins.weekday()], f'{begins:%H:%M}'))

    def test_the_scheduled_check_includes_the_account_only_during_the_test(self):
        data = {}
        self.assertFalse(bot_store.subscribed(data))
        reminder_demo.start(data, datetime.now(rooms.CAMPUS_TZ))
        self.assertTrue(bot_store.subscribed(data))
        with patch.object(bot_store.time, 'time', return_value=data['reminder_test']['until']):
            self.assertFalse(bot_store.subscribed(data))
            self.assertTrue(bot_store.subscribed({**data, 'class_notifications': True}))

    def test_made_up_and_real_items_are_never_mixed(self):
        data = {}
        self.assertEqual((reminder_demo.timetable(data, 'en'), reminder_demo.tasks(data, 'en')), ([], []))
        reminder_demo.start(data, datetime.now(rooms.CAMPUS_TZ))
        self.assertEqual((len(reminder_demo.timetable(data, 'en')), len(reminder_demo.tasks(data, 'en'))), (2, 2))
        self.assertEqual(set(reminder_demo.timetable(data, 'en')[0]), set(LESSON))
        self.assertEqual(reminder_demo.timetable({**data, 'portal': {'student_id': '123'}}, 'en'), [])
        self.assertEqual(reminder_demo.tasks({**data, 'moodle': {'token': 'own'}}, 'en'), [])


class OnVercelTests(BotHarness):
    """Through the webhook and /api/cron/reminders, with the state in Redis."""

    async def asyncSetUp(self):
        await super().asyncSetUp()
        self.redis = FakeRedis()
        self.store = self.redis.store()
        for p in (patch.object(bot_store, 'current', return_value=self.store),
                  patch.object(main, 'TELEGRAM_MODE', 'webhook'), patch.object(main, 'WEBHOOK_SECRET', ''),
                  patch.object(main, '_telegram_app', self.app),
                  patch.dict(os.environ, {'VERCEL': '1', 'CRON_SECRET': '', 'REMINDERS_ENABLED': 'on',
                                          'TEST_TELEGRAM_IDS': '42'})):
            self.patches.append(p)
            p.start()
        self.client = httpx.AsyncClient(transport=httpx.ASGITransport(app=main.app), base_url='https://hub.test')

    async def asyncTearDown(self):
        await self.client.aclose()
        await super().asyncTearDown()

    async def process(self, payload):
        self.counter += 1
        payload['update_id'] = self.counter
        self.assertEqual((await self.client.post('/telegram/webhook', json=payload)).status_code, 200)

    @contextmanager
    def later(self, seconds):
        """The clock this long after the test started."""
        moment = self.started() + seconds
        with patch.object(main, 'datetime') as cron, patch.object(reminder_demo_bot, 'datetime') as card, patch.object(
                time, 'time', return_value=moment):
            cron.now.return_value = card.now.return_value = datetime.fromtimestamp(moment, rooms.CAMPUS_TZ)
            card.fromtimestamp = datetime.fromtimestamp
            yield

    def started(self):
        return self.app.user_data[42]['reminder_test']['started']

    async def cron(self, seconds):
        self.redis.values.pop('sduhub:bot:tick', None)  # as if 50 seconds had passed
        with self.later(seconds):
            return (await self.client.post('/api/cron/reminders')).json()

    async def status(self, seconds):
        with self.later(seconds):
            await self.tap('test:status')
        return self.last_edit()

    def copy(self):
        return json.loads(self.redis.values[COPY])

    async def test_class_and_deadline_reminders_arrive_at_once(self):
        await self.text('/test')
        lesson, deadline, card = self.sent_texts()
        clock = lambda seconds, pattern: f'{datetime.fromtimestamp(self.started() + seconds, rooms.CAMPUS_TZ):{pattern}}'  # noqa: E731
        self.assertIn('Your class starts soon\nSoftware Architecture (test)', lesson)
        self.assertIn(clock(15 * 60, '%H:%M') + ' · 📍 G107', lesson)
        self.assertIn('Deadline reminder\nCSS 301 · Lab 4: Architecture diagram (test)', deadline)
        self.assertIn('Due: ' + clock(12 * 3600, '%d.%m.%Y %H:%M'), deadline)
        self.assertIn('Remaining: 12h 0m', deadline)
        self.assertIn('15 min before the class', card)
        self.assertIn('12 h before the deadline', card)
        self.assertEqual((card.count('✅'), card.count('⏳'), card.count('❌')), (2, 2, 0))
        self.assertIn(COPY, card)
        self.assertEqual([button for _, button in self.last_buttons()[0]], ['test:status', 'test:start'])
        self.ai.assert_not_awaited()

    async def test_the_automatic_check_sends_the_second_part_once(self):
        await self.text('/test')
        sent = self.send.await_count
        self.assertEqual((await self.cron(60))['students'], 1)
        self.assertEqual(self.send.await_count, sent)  # not due yet
        self.app.user_data[42].clear()  # another Vercel instance: nothing in memory
        self.app.user_data[42].update(await self.store.load_user(42))
        await self.cron(200)
        self.assertEqual(self.send.await_count, sent + 2)
        self.assertIn('Mobile Development (test)', self.sent_texts()[-2])
        self.assertIn('Lab 2: App prototype (test)', self.sent_texts()[-1])
        self.assertTrue(all(entry['reminder_sent'] for entry in self.copy()['timetable'] + self.copy()['deadlines']))
        await self.cron(260)
        self.assertEqual(self.send.await_count, sent + 2)
        card = await self.status(300)
        self.assertEqual((card.count('✅'), card.count('⏳'), card.count('❌')), (4, 0, 0))
        self.assertNotIn('not running', card)
        # An hour later no check has run, but these four did arrive: no warning.
        self.assertNotIn('not running', await self.status(3600))

    async def test_without_automatic_checks_the_card_says_so(self):
        await self.text('/test')
        self.assertIn('none in the last 24 hours', self.last_text())
        self.assertIn('The automatic check is not running now', self.last_text())
        sent = self.send.await_count
        card = await self.status(19 * 60)
        self.assertEqual((card.count('✅'), card.count('⏳'), card.count('❌')), (2, 0, 2))
        self.assertEqual(self.send.await_count, sent)  # looking at the result sends nothing
        self.assertIsNone(self.copy()['timetable'][1]['reminder_sent'])

    async def test_a_late_check_sends_nothing_and_forgets_the_account(self):
        await self.text('/test')
        sent = self.send.await_count
        self.assertEqual(await self.store.reminder_users(), [42])
        self.assertEqual((await self.cron(19 * 60))['students'], 0)
        self.assertEqual(self.send.await_count, sent)
        self.assertEqual(await self.store.reminder_users(), [])

    async def test_the_result_is_kept_for_a_day(self):
        await self.text('/test')
        copy = self.redis.values[COPY]
        self.assertIn('no longer kept', await self.status(86400))
        self.assertEqual(self.redis.values[COPY], copy)

    async def test_start_again_is_a_new_test(self):
        await self.text('/test')
        first = self.started()
        with self.later(120):
            await self.tap('test:start')
        self.assertEqual(self.started(), first + 120)
        self.assertEqual(len(self.sent_texts()), 6)  # two reminders and a card, twice
        marks = [key for key in self.app.user_data[42]['reminders_sent'] if key.startswith('test:')]
        self.assertTrue(marks and all(key.startswith(f'test:{first + 120}:') for key in marks), marks)

    async def test_a_reminder_telegram_refused_is_sent_by_the_next_check(self):
        reply = self.send.return_value
        self.send.side_effect = [NetworkError('offline'), reply, reply]
        await self.text('/test')
        self.assertEqual(self.last_text().count('✅'), 1)
        self.send.side_effect = None
        sent = self.send.await_count
        await self.cron(60)
        self.assertEqual(self.send.await_count, sent + 1)
        self.assertIn('Software Architecture (test)', self.last_text())

    async def test_anyone_else_only_sees_their_own_id(self):
        for start in (self.text('/test', user_id=43), self.tap('test:start', user_id=43), self.tap('test:status', user_id=43)):
            await start
            self.assertIn('<code>43</code>', self.last_text())
            self.assertIn('TEST_TELEGRAM_IDS', self.last_text())
        self.assertEqual(self.send.await_count, 3)
        self.assertNotIn('reminder_test', self.app.user_data[43])
        self.assertNotIn('sduhub:test:43', self.redis.values)
        self.assertEqual(await self.store.reminder_users(), [])

    async def test_not_in_a_group(self):
        await self.text('/test', chat_type='group')
        self.send.assert_not_awaited()
        self.assertNotIn('reminder_test', self.app.user_data[42])

    async def test_only_the_made_up_data_is_readable_in_redis(self):
        secrets = {'portal': {'student_id': '240103092', 'cookies': {'PHPSESSID': 'portal-cookie'}},
                   'moodle': {'mode': 'token', 'token': 'moodle-token', 'username': '240103092'},
                   'history': [{'role': 'user', 'text': 'private question'}],
                   'personal_schedule_cache': {'session': 'x', 'fetched': 1, 'items': [LESSON]}}
        self.app.user_data[42].update(secrets, class_notifications=True, class_leads=[5, 30])
        await self.text('/test')
        raw, copy = self.redis.values[COPY], self.copy()
        for private in ('240103092', 'portal-cookie', 'moodle-token', 'private question', LESSON['course']):
            self.assertNotIn(private, raw)
        self.assertEqual(set(copy), {'about', 'telegram_id', 'updated', 'test_started', 'timetable', 'deadlines', 'settings'})
        self.assertEqual(copy['telegram_id'], 42)
        self.assertEqual([entry['title'] for entry in copy['timetable']],
                         ['Software Architecture (test)', 'Mobile Development (test)'])
        self.assertTrue(copy['timetable'][0]['reminder_sent'] and copy['deadlines'][0]['reminder_sent'])
        self.assertEqual([entry['reminder_sent'] for entry in (copy['timetable'][1], copy['deadlines'][1])], [None, None])
        self.assertEqual(copy['settings'], {
            'language': 'en', 'class_reminders': 'on', 'class_reminder_minutes': '5, 30', 'deadline_reminders': 'off',
            'deadline_reminder_hours': '12', 'mysdu_connected': True, 'moodle_connected': True})
        self.assertEqual(self.redis.ttls[COPY], reminder_demo.COPY_TTL)
        # Every record, the test account's too, stays encrypted.
        self.assertRegex(self.redis.values['sduhub:bot:user:42'], r'^[A-Za-z0-9_=-]+$')

    async def test_no_copy_once_the_id_is_taken_out_of_vercel(self):
        await self.text('/test')
        del self.redis.values[COPY]
        with patch.dict(os.environ, {'TEST_TELEGRAM_IDS': '77'}):
            await self.cron(200)
        self.assertNotIn(COPY, self.redis.values)

    async def test_own_accounts_and_settings_are_left_alone(self):
        own = {'portal': {'student_id': '123', 'cookies': {'sid': 'one'}}, 'moodle': {'mode': 'token', 'token': 'own'},
               'class_notifications': True, 'deadline_notifications': True, 'class_leads': [60]}
        self.app.user_data[42].update(own)
        with patch.object(portal_schedule, 'fetch_schedule', new=AsyncMock(return_value=[LESSON])) as classes, patch.object(
                moodle, 'fetch_deadlines', new=AsyncMock(return_value=[
                    moodle.Deadline('INF 345', 'Own homework', int(time.time()) + 5 * 86400)])) as deadlines:
            await self.text('/test')
            classes.assert_not_awaited()  # /test sends its own two reminders, nothing else
            deadlines.assert_not_awaited()
            self.assertEqual({key: self.app.user_data[42][key] for key in own}, own)
            await self.text('/schedule')
            self.assertIn(LESSON['title'], self.last_text())
            self.assertNotIn('(test)', self.last_text())
            await self.text('/deadline')
            self.assertIn('Own homework', self.send.await_args.args[1])
            self.assertNotIn('(test)', self.send.await_args.args[1])

    async def test_timetable_and_deadline_screens_show_the_made_up_items(self):
        await self.text('/schedule')
        self.assertIn('Connect MySDU', self.last_text())
        await self.text('/test')
        await self.text('/schedule')
        self.assertIn('made-up timetable', self.last_text())
        self.assertIn('CSS 301 · Software Architecture (test)', self.last_text())
        self.assertNotIn('personal MySDU timetable', self.last_text())
        await self.text('/deadline')
        self.assertIn('Lab 4: Architecture diagram (test)', self.send.await_args.args[1])
        # The AI assistant gets the same items.
        toolbox = assistant_bot.TelegramToolbox(
            SimpleNamespace(effective_chat=SimpleNamespace(type='private'), effective_user=SimpleNamespace(id=42)),
            SimpleNamespace(user_data=self.app.user_data[42]))
        self.assertEqual(len((await toolbox.tool_get_my_schedule({}, 'en')).data['classes']), 2)
        answer = await toolbox.tool_get_my_deadlines({}, 'en')
        self.assertIsNone(answer.auth)
        self.assertEqual(len(answer.data['deadlines']), 2)
        # The next day the account is an ordinary one again.
        self.app.user_data[42]['reminder_test']['started'] -= reminder_demo.DEADLINE_LEAD
        self.assertEqual((await toolbox.tool_get_my_deadlines({}, 'en')).auth, 'moodle')
        self.assertEqual((await toolbox.tool_get_my_schedule({}, 'en')).data['classes'], [])

    async def test_command_leaves_a_sign_in(self):
        await self.text('/deadline')
        await self.tap('deadline:register')
        await self.text('/test')
        self.assertIn('Reminder test', self.last_text())
        self.assertNotIn('login_flow', self.app.user_data[42])
        await self.text('hello')  # a question again, not a Moodle username
        self.ai.assert_awaited_once()

    async def test_switched_off_reminders_send_nothing(self):
        with patch.dict(os.environ, {'REMINDERS_ENABLED': 'off'}):
            await self.text('/test')
        self.assertEqual(self.send.await_count, 1)
        self.assertIn('REMINDERS_ENABLED=off', self.last_text())
        self.assertNotIn('✅', self.last_text())

    async def test_menu_follows_the_environment(self):
        menu = lambda: [command.command for command in self.app.bot.set_my_commands.call_args.args[0]]  # noqa: E731
        with patch.dict(os.environ, {'TEST_TELEGRAM_IDS': ''}):
            await self.text('/start')
            self.assertNotIn('test', menu())
            self.assertEqual(self.app.user_data[42]['menu_version'], 4)
        await self.text('/start')  # the ID was added in Vercel
        self.assertIn('test', menu())
        calls = self.app.bot.set_my_commands.await_count
        await self.text('/start')
        self.assertEqual(self.app.bot.set_my_commands.await_count, calls)  # once, not on every message
        with patch.dict(os.environ, {'TEST_TELEGRAM_IDS': '77'}):
            await self.text('/start')
            self.assertNotIn('test', menu())


class OnAPersistentHostTests(BotHarness):
    """python bot.py: no Redis, the minute job sends the second part."""

    async def test_minute_job(self):
        with patch.object(bot_store, 'current', return_value=None), patch.dict(
                os.environ, {'VERCEL': '', 'REMINDERS_ENABLED': 'on', 'TEST_TELEGRAM_IDS': '42'}):
            await self.text('/test')
            self.assertIn('runs every minute', self.last_text())
            self.assertNotIn('sduhub:test', self.last_text())
            sent = self.send.await_count
            with patch.object(notifications, 'datetime') as clock:
                clock.now.return_value = datetime.now(rooms.CAMPUS_TZ) + timedelta(minutes=4)
                clock.fromtimestamp = datetime.fromtimestamp
                for _ in range(2):
                    await notifications.tick(SimpleNamespace(application=self.app))
            self.assertEqual(self.send.await_count, sent + 2)
            self.assertIn('Mobile Development (test)', self.sent_texts()[-2])


if __name__ == '__main__':
    unittest.main()
