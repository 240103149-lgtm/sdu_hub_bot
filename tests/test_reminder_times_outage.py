"""Reminder times the student chooses, and what students hear during a MySDU outage."""
import os
os.environ.setdefault('GEMINI_API_KEY', 'offline-test-key')
os.environ.setdefault('GEMINI_MODEL', 'offline-test-model')
os.environ.setdefault('TELEGRAM_BOT_TOKEN', '123456:offline-test-token')

import copy
from datetime import datetime, timedelta
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock, Mock, patch

import httpx

import bot_store
import grade
import grade_bot
import moodle
import notifications
import portal_schedule
import rooms
from harness import BotHarness

NOW = datetime(2026, 11, 23, 12, 15, tzinfo=rooms.CAMPUS_TZ)  # Monday; the lesson starts at 12:30
LESSON = {'day': 'Mo', 'start': '12:30', 'end': '13:20', 'room': 'G107', 'teacher': 'Lecturer',
          'course': 'CSS 217', 'title': 'Software Architecture', 'section': '01-N'}
PORTAL = {'student_id': '240103149', 'cookies': {'sid': 'one'}}
LOGIN = '<form method="post" action="/login"><input name="username"><input type="password" name="password"></form>'


def fake_app(data):
    return SimpleNamespace(user_data={42: data}, bot=SimpleNamespace(send_message=AsyncMock()),
                           mark_data_for_update_persistence=Mock())


def texts(app):
    return [call.kwargs['text'] for call in app.bot.send_message.await_args_list]


class LeadTimeTests(unittest.IsolatedAsyncioTestCase):
    def test_defaults_and_invalid_values(self):
        self.assertEqual(notifications.leads({}, 'class'), [15])
        self.assertEqual(notifications.leads({}, 'deadline'), [12])
        self.assertEqual(notifications.leads({'class_leads': [60, 7, 'x', 5]}, 'class'), [5, 60])
        self.assertEqual(notifications.leads({'deadline_leads': [99]}, 'deadline'), [12])

    async def test_several_class_reminders_one_message_each(self):
        app = fake_app({'lang': 'en', 'portal': PORTAL, 'class_notifications': True, 'class_leads': [60, 15]})
        with patch.object(portal_schedule, 'fetch_schedule', new=AsyncMock(return_value=[LESSON])):
            await notifications.check_user(app, 42, NOW - timedelta(minutes=45))  # 60 min before
            await notifications.check_user(app, 42, NOW - timedelta(minutes=40))
            self.assertEqual(app.bot.send_message.await_count, 1)
            await notifications.check_user(app, 42, NOW)  # 15 min before
            await notifications.check_user(app, 42, NOW + timedelta(minutes=5))
        self.assertEqual(app.bot.send_message.await_count, 2)

    async def test_enabled_late_sends_one_reminder_not_every_passed_time(self):
        app = fake_app({'lang': 'en', 'portal': PORTAL, 'class_notifications': True, 'class_leads': [5, 30, 60]})
        with patch.object(portal_schedule, 'fetch_schedule', new=AsyncMock(return_value=[LESSON])):
            await notifications.check_user(app, 42, NOW)  # 15 min before: the 30 and 60 min times have passed
            self.assertEqual(app.bot.send_message.await_count, 1)
            await notifications.check_user(app, 42, NOW + timedelta(minutes=11))  # 4 min before: the 5 min one
        self.assertEqual(app.bot.send_message.await_count, 2)

    async def test_only_an_earlier_class_reminder(self):
        app = fake_app({'lang': 'en', 'portal': PORTAL, 'class_notifications': True, 'class_leads': [60]})
        with patch.object(portal_schedule, 'fetch_schedule', new=AsyncMock(return_value=[LESSON])):
            await notifications.check_user(app, 42, NOW - timedelta(minutes=46))  # 61 min before
            app.bot.send_message.assert_not_awaited()
            await notifications.check_user(app, 42, NOW - timedelta(minutes=44))  # 59 min before
            await notifications.check_user(app, 42, NOW)
        app.bot.send_message.assert_awaited_once()

    async def test_deadline_one_day_and_three_hours_before(self):
        stamp = int(NOW.timestamp())
        item = moodle.Deadline('CSS 217', 'Assignment', stamp + 24 * 3600)
        app = fake_app({'lang': 'en', 'moodle': {'mode': 'token', 'token': 't'}, 'deadline_notifications': True,
                        'deadline_leads': [24, 3]})
        with patch.object(moodle, 'fetch_deadlines', new=AsyncMock(return_value=[item])):
            await notifications.check_user(app, 42, NOW)
            self.assertIn('24h 0m', texts(app)[-1])
            await notifications.check_user(app, 42, NOW + timedelta(hours=12))
            self.assertEqual(app.bot.send_message.await_count, 1)
            await notifications.check_user(app, 42, NOW + timedelta(hours=21))
        self.assertEqual(app.bot.send_message.await_count, 2)
        self.assertIn('3h 0m', texts(app)[-1])


class ReminderTimesCardTests(BotHarness):
    def edited(self):
        markup = self.edit.call_args.kwargs['reply_markup']
        return [(b.text, b.callback_data) for row in markup.inline_keyboard for b in row]

    async def test_choose_several_times_and_keep_at_least_one(self):
        await self.text('/notify')
        self.assertIn('Remind me 15 min before class and 12 h before a Moodle deadline.', self.last_text())
        self.assertIn(('⏱ Change reminder times', 'notify:times'), [b for row in self.last_buttons() for b in row])
        await self.tap('notify:times')
        self.assertIn(('✅ 12 h', 'notify:lead:deadline:12'), self.edited())
        self.assertIn(('✅ 15 min', 'notify:lead:class:15'), self.edited())
        self.assertIn(('2 d', 'notify:lead:deadline:48'), self.edited())
        self.assertIn(('1 h', 'notify:lead:class:60'), self.edited())
        data = self.app.user_data[42]
        await self.tap('notify:lead:deadline:24')
        self.assertEqual(data['deadline_leads'], [12, 24])
        await self.tap('notify:lead:deadline:12')
        self.assertEqual(data['deadline_leads'], [24])
        await self.tap('notify:lead:deadline:24')  # the last one stays
        self.assertEqual(data['deadline_leads'], [24])
        self.assertTrue(self.answer.call_args.kwargs.get('show_alert'))
        await self.tap('notify:lead:class:30')
        self.assertEqual(data['class_leads'], [15, 30])
        self.assertIn('Remind me 30 min, 15 min before class and 1 d before a Moodle deadline.', self.last_edit())
        await self.tap('notify:noop')  # a heading does nothing
        await self.tap('notify:home')
        self.assertIn(('Deadlines · 1 d · Off', 'notify:deadline'), self.edited())
        self.assertIn(('Classes · 30 min, 15 min · Off', 'notify:class'), self.edited())


class OutageTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        grade._probe.clear()

    async def test_outage_uses_the_saved_timetable_and_tells_the_student_once(self):
        data = {'lang': 'en', 'portal': PORTAL, 'class_notifications': True}
        app = fake_app(data)
        with patch.object(portal_schedule, 'fetch_schedule', new=AsyncMock(return_value=[LESSON])):
            await notifications.check_user(app, 42, NOW - timedelta(hours=1))  # saves the timetable
        data['personal_schedule_cache']['fetched'] -= 1000  # too old to skip MySDU
        down = AsyncMock(side_effect=grade.PortalError('unavailable'))
        with patch.object(portal_schedule, 'fetch_schedule', new=down):
            await notifications.check_user(app, 42, NOW)
            self.assertIn('Software Architecture', texts(app)[-1])  # the reminder still comes
            self.assertIn('portal', data)  # an outage never signs the student out
            self.assertEqual(app.bot.send_message.await_count, 1)  # a short blip is not announced
            await notifications.check_user(app, 42, NOW + timedelta(minutes=11))
            self.assertIn('MySDU is down right now', texts(app)[-1])
            await notifications.check_user(app, 42, NOW + timedelta(minutes=12))
            self.assertEqual(app.bot.send_message.await_count, 2)  # announced once
        with patch.object(portal_schedule, 'fetch_schedule', new=AsyncMock(return_value=[LESSON])):
            await notifications.check_user(app, 42, NOW + timedelta(minutes=20))
        self.assertIn('MySDU works again', texts(app)[-1])
        self.assertNotIn('portal_down_since', data)
        self.assertEqual(app.bot.send_message.await_count, 3)

    async def test_session_lost_in_the_outage_asks_to_sign_in_again(self):
        data = {'lang': 'en', 'portal': PORTAL, 'class_notifications': True,
                'portal_down_since': int(NOW.timestamp()) - 3600, 'portal_down_notified': int(NOW.timestamp()) - 3000}
        app = fake_app(data)
        with patch.object(portal_schedule, 'fetch_schedule', new=AsyncMock(side_effect=grade.PortalError('session_expired'))):
            await notifications.check_user(app, 42, NOW)
        self.assertNotIn('portal', data)
        self.assertIn('works again, but after the outage you need to sign in again', texts(app)[-1])
        self.assertNotIn('portal_down_since', data)

    async def test_after_the_session_ends_reminders_go_on_from_the_saved_timetable(self):
        """No password is kept, so MySDU ending the session cannot be undone by the
        bot; the class reminders still come from the saved timetable for 7 days."""
        later = dict(LESSON, start='14:30', end='15:20', title='Databases')
        data = {'lang': 'en', 'portal': copy.deepcopy(PORTAL), 'class_notifications': True}
        app = fake_app(data)
        with patch.object(portal_schedule, 'fetch_schedule', new=AsyncMock(side_effect=grade.PortalError('session_expired'))), \
             patch.object(notifications, 'saved_classes', new=AsyncMock(return_value=[LESSON, later])) as saved:
            await notifications.check_user(app, 42, NOW)
            self.assertNotIn('portal', data)
            self.assertEqual(data['portal_expired']['student_id'], PORTAL['student_id'])
            self.assertTrue(any('last saved timetable' in text for text in texts(app)))
            self.assertTrue(any('Software Architecture' in text for text in texts(app)))
            await notifications.check_user(app, 42, NOW + timedelta(hours=2))  # no session any more
            self.assertIn('Databases', texts(app)[-1])
            self.assertEqual(saved.await_args.args[0]['student_id'], PORTAL['student_id'])
            count = app.bot.send_message.await_count
            await notifications.check_user(app, 42, NOW + timedelta(days=8, hours=2))
            self.assertEqual(app.bot.send_message.await_count, count)  # too old: it stops
            self.assertNotIn('portal_expired', data)
        signed_in = {'lang': 'en', 'portal': copy.deepcopy(PORTAL), 'class_notifications': True,
                     'portal_expired': {'student_id': PORTAL['student_id'], 'since': int(NOW.timestamp())}}
        with patch.object(portal_schedule, 'fetch_schedule', new=AsyncMock(return_value=[])):
            await notifications.check_user(fake_app(signed_in), 42, NOW)
        self.assertNotIn('portal_expired', signed_in)

    async def test_watch_tells_when_mysdu_works_again(self):
        stamp = int(NOW.timestamp())
        data = {'lang': 'en', 'portal_watch': stamp - 60}
        self.assertTrue(bot_store.subscribed(data))  # the scheduled check looks at this student
        app = fake_app(data)
        with patch.object(grade, 'portal_up', new=AsyncMock(return_value=False)):
            await notifications.check_user(app, 42, NOW)
        app.bot.send_message.assert_not_awaited()
        with patch.object(grade, 'portal_up', new=AsyncMock(return_value=True)):
            await notifications.check_user(app, 42, NOW + timedelta(minutes=5))
            await notifications.check_user(app, 42, NOW + timedelta(minutes=10))
        app.bot.send_message.assert_awaited_once()
        self.assertIn('MySDU works again. Please try again.', texts(app)[-1])
        self.assertNotIn('portal_watch', data)
        old = fake_app({'lang': 'en', 'portal_watch': stamp - 2 * 86400})
        with patch.object(grade, 'portal_up', new=AsyncMock(return_value=True)) as probe:
            await notifications.check_user(old, 42, NOW)
        probe.assert_not_awaited()
        old.bot.send_message.assert_not_awaited()
        self.assertNotIn('portal_watch', old.user_data[42])

    def test_scheduled_check_keeps_outage_flags(self):
        before = {'portal': PORTAL}
        after = {'portal': PORTAL, 'portal_down_since': 5, 'portal_watch': None}
        after.pop('portal_watch')
        latest = copy.deepcopy(before)
        self.assertTrue(notifications._merge(latest, before, after))
        self.assertEqual(latest['portal_down_since'], 5)

    async def test_expired_only_when_the_portal_itself_works(self):
        def portal(down):
            def respond(request):
                if 'cookie' in request.headers:  # the saved session
                    return httpx.Response(403)
                return httpx.Response(503) if down else httpx.Response(200, text=LOGIN)
            return httpx.MockTransport(respond)

        with self.assertRaises(grade.PortalError) as error:
            await portal_schedule.fetch_schedule({'SID': 'x'}, portal(down=True))
        self.assertEqual(error.exception.key, 'unavailable')  # an outage, the session is kept
        with self.assertRaises(grade.PortalError) as error:
            await portal_schedule.fetch_schedule({'SID': 'x'}, portal(down=False))
        self.assertEqual(error.exception.key, 'session_expired')
        self.assertTrue(await grade.portal_up(portal(down=False)))
        self.assertFalse(await grade.portal_up(portal(down=True)))


class InteractiveOutageTests(BotHarness):
    async def test_grades_during_an_outage_promise_a_notice(self):
        self.app.user_data[42]['portal'] = {'student_id': '240103149', 'cookies': {'SID': 'x'}}
        with patch.object(grade_bot.grade, 'fetch_transcript', new=AsyncMock(side_effect=grade.PortalError('unavailable'))):
            await self.text('/grade')
        self.assertIn("I'll tell you when the portal works again.", self.last_text())
        self.assertIn('portal_watch', self.app.user_data[42])
        self.assertIn('portal', self.app.user_data[42])  # still signed in


if __name__ == '__main__':
    unittest.main()
