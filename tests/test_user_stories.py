"""Acceptance checks for user stories 1-7 (numbers as in the project's main sheet).

Offline: no Telegram, portal, Moodle or AI requests are made.
"""
import os
os.environ.setdefault('GEMINI_API_KEY', 'offline-test-key')
os.environ.setdefault('GEMINI_MODEL', 'offline-test-model')
os.environ.setdefault('TELEGRAM_BOT_TOKEN', '123456:offline-test-token')

import re
import sys
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import httpx

sys.path.insert(0, str(Path(__file__).parent))
from harness import BotHarness  # noqa: E402

import core  # noqa: E402
import login_guard  # noqa: E402
import rooms  # noqa: E402
import telegram_bot  # noqa: E402

from datetime import date, datetime, timedelta, timezone  # noqa: E402


def next_weekday(weekday):
    """The next date (after today, campus time) that falls on `weekday` (0 = Monday)."""
    day = datetime.now(rooms.CAMPUS_TZ).date() + timedelta(days=1)
    while day.weekday() != weekday:
        day += timedelta(days=1)
    return day


class US1ChatbotTests(unittest.TestCase):
    """US1 Free-format AI chatbot query."""

    def test_no_answer_within_the_budget_is_a_connection_error(self):
        def slow(contents, system_prompt, deadline=None):
            time.sleep(1.0)
            return SimpleNamespace(text='too late')

        with patch.object(core, 'RESPONSE_BUDGET', 0.2), patch.object(core, 'ask_ai', slow):
            started = time.monotonic()
            with self.assertRaises(core.AssistantError) as error:
                core.answer('How do I get a transcript?', [], 'en')
            waited = time.monotonic() - started
        self.assertEqual(error.exception.key, 'connection')
        self.assertLess(waited, 0.8)  # stopped at the budget, did not wait for the reply
        self.assertTrue(error.exception.localized('en').startswith('Connection error'))

    def test_unreachable_server_is_a_connection_error(self):
        def unreachable(contents, system_prompt, deadline=None):
            raise httpx.ConnectError('no route to host')

        with patch.object(core, 'ask_ai', unreachable):
            with self.assertRaises(core.AssistantError) as error:
                core.answer('Сабақ кестесін қалай құрамын?', [], 'en')
        self.assertEqual(error.exception.key, 'connection')
        self.assertTrue(error.exception.localized('kk').startswith('Қосылым қатесі'))

    def test_fallback_sentence_is_fixed_and_in_the_question_language(self):
        prompts = []

        def fake(contents, system_prompt, deadline=None):
            prompts.append(system_prompt)
            return SimpleNamespace(text='ok')

        with patch.object(core, 'ask_ai', fake):
            self.assertEqual(core.answer('What is the capital of France?', [], 'kk'), 'ok')
            core.answer('Где находится столовая?', [], 'en')
        self.assertIn('"I don\'t have this information, please contact the administration."', prompts[0])
        self.assertIn('"У меня нет этой информации, пожалуйста, обратитесь в администрацию."', prompts[1])
        self.assertIn('Answer ONLY using the knowledge base below', prompts[0])

    def test_kazakh_typed_without_kazakh_letters_is_answered_in_kazakh(self):
        cases = {
            'Медпунктте не бар?': 'kk',  # was answered in Russian
            'Медпунктке калай барамын?': 'kk',
            'Справка алу керек': 'kk',
            'Грантта окимын 70 балдан аспай калсам не болады': 'kk',
            'Общага бар ма': 'kk',
            'FX қашан?': 'kk',
            'Где находится медпункт?': 'ru',
            'В медпункте есть врач?': 'ru',
            'Не делать если не сдал?': 'ru',
            'Можно ли пересдать FX?': 'ru',
            'How do I get a transcript?': 'en',
        }
        for question, expected in cases.items():
            for ui in ('kk', 'ru', 'en'):
                with self.subTest(question=question, ui=ui):
                    self.assertEqual(core.detect_lang(question, ui), expected)
        # One word that is the same in both languages follows the chosen bot language.
        self.assertEqual(core.detect_lang('Медпункт', 'kk'), 'kk')
        self.assertEqual(core.detect_lang('Медпункт', 'ru'), 'ru')
        self.assertEqual(core.detect_lang('Медпункт', 'en'), 'ru')

    def test_fallback_tells_whom_to_contact(self):
        replies = iter([
            'Менде бұл ақпарат жоқ, әкімшілікке хабарласыңыз.',
            'у меня нет этой информации пожалуйста обратитесь в администрацию',
            "I don't have this information, please contact the administration.",
        ])

        def fake(contents, system_prompt, deadline=None):
            return SimpleNamespace(text=next(replies))

        with patch.object(core, 'ask_ai', fake):
            kk = core.answer('Асхана қай уақытта ашылады?', [], 'kk')
            ru = core.answer('Когда открывается столовая?', [], 'ru')
            en = core.answer('When does the canteen open?', [], 'en')
        self.assertTrue(kk.startswith('Менде бұл ақпарат жоқ, әкімшілікке хабарласыңыз.\n\nБайланыс:'))
        self.assertTrue(ru.startswith('У меня нет этой информации, пожалуйста, обратитесь в администрацию.\n\nКонтакты:'))
        self.assertTrue(en.startswith("I don't have this information, please contact the administration.\n\nContacts:"))
        for text in (kk, ru, en):
            self.assertIn('ssc@sdu.edu.kz', text)
            self.assertIn('+7 (727) 307 95 65', text)

    def test_follow_up_about_contacts_is_answerable(self):
        prompts = []

        def fake(contents, system_prompt, deadline=None):
            prompts.append((contents, system_prompt))
            return SimpleNamespace(text='SSC: ssc@sdu.edu.kz')

        history = [
            {'role': 'user', 'text': 'Асхана қай уақытта ашылады?'},
            {'role': 'model', 'text': 'Менде бұл ақпарат жоқ, әкімшілікке хабарласыңыз.'},
        ]
        with patch.object(core, 'ask_ai', fake):
            self.assertEqual(core.answer('Қалай хабарласамын?', history, 'kk'), 'SSC: ssc@sdu.edu.kz')
        contents, prompt = prompts[0]
        self.assertEqual(len(contents), 3)  # the earlier turns go to the model too
        self.assertIn('FOLLOW-UP RULE', prompt)
        self.assertIn('қалай хабарласамын?', prompt)
        self.assertIn('How to contact the administration', prompt)  # knowledge entry
        self.assertIn('"медпункт"', prompt)  # informal names map to the official ones
        self.assertIn('Medical Center (медпункт', prompt)
        self.assertIn('say to use /deadline', prompt)


class US2GuideRenderingTests(unittest.TestCase):
    """US2 View course registration guide: what Telegram actually shows."""

    def test_markdown_guide_is_readable_in_telegram(self):
        chunks = telegram_bot.render_chunks(core.load_guide('en').strip())
        joined = '\n'.join(chunks)
        for leftover in ('**', '](', ':----', '\\'):
            self.assertNotIn(leftover, joined)
        self.assertIn('<b>Overview</b>', joined)
        self.assertIn('<a href="https://my.sdu.edu.kz/">my.sdu.edu.kz</a>', joined)
        self.assertIn('<b>Stage · Dates in 2026</b>', joined)
        self.assertIn('• Course Registration — August 10–21', joined)
        self.assertIn('• Add - Drop — September 7–13', joined)
        self.assertIn('• Light green — In basket — The course has been added to your list', joined)
        for chunk in chunks:
            self.assertLessEqual(telegram_bot.tg_len(chunk), telegram_bot.TELEGRAM_LIMIT)
        self.assertEqual(telegram_bot.strip_tags('<b>See</b> <a href="https://x.kz/?a=1&amp;b=2">x.kz</a>'), 'See x.kz')

    def test_guide_is_published_in_every_interface_language(self):
        """The website showed the English guide for KZ and RU too: every
        language now has its own file, with the same structure."""
        titles = {'kk': 'пәндерге тіркелу нұсқаулығы', 'ru': 'Руководство по регистрации',
                  'en': 'Course Registration Guide'}
        shapes = set()
        for lang, title in titles.items():
            guide = core.load_guide(lang)
            self.assertIn(title, guide.splitlines()[0])
            lines = [line.strip() for line in guide.splitlines() if line.strip() and not line.startswith('<!--')]
            shapes.add((sum(line.startswith('#') for line in lines), sum(line.startswith('|') for line in lines),
                        guide.count('](https://')))
            joined = '\n'.join(telegram_bot.render_chunks(guide.strip()))
            for leftover in ('**', '](', ':----', '<!--'):
                self.assertNotIn(leftover, joined)
        self.assertEqual(len(shapes), 1)  # same headings, table rows and links as the English original
        # The AI reads the facts once, from the English original.
        names = [path.name for path in core.knowledge_files()]
        self.assertIn('registration_guide.md', names)
        self.assertNotIn('registration_guide.kk.md', names)
        self.assertNotIn('registration_guide.ru.md', names)

    def test_text_that_only_looks_like_markdown_stays_safe(self):
        self.assertEqual(telegram_bot.render_line('a | b'), 'a | b')
        self.assertEqual(telegram_bot.render_line('[x](javascript:alert(1))'), '[x](javascript:alert(1))')
        self.assertEqual(telegram_bot.render_line('<script>'), '&lt;script&gt;')
        self.assertEqual(telegram_bot.tables_to_lines('| only a row |\n---'), '| only a row |\n---')


class US2GuideFlowTests(BotHarness):
    async def test_guide_has_the_portal_button(self):
        await self.text('/guide')
        self.assertIn('How to create your schedule', self.last_text())
        self.assertEqual(self.last_buttons(), [[('📄 Full guide (file)', 'guide:file')],
                                               [('🔗 Open the registration portal', 'https://my.sdu.edu.kz/')]])
        await self.tap('guide:file')  # the full guide as a Word file
        sent = self.app.bot.send_document.call_args.kwargs
        self.assertEqual(sent['filename'], 'SDU_course_registration_guide.docx')
        self.assertTrue(sent['document'].getvalue().startswith(b'PK'))  # a .docx is a zip file

    async def test_not_published_guide_is_never_replaced_by_another(self):
        with patch.object(core, 'load_guide', return_value=None):
            await self.text('/guide')
        self.assertEqual(self.last_text(), 'Guide not available for this semester. Please contact the Registrar\'s office.')
        self.assertEqual(self.last_buttons(), [])

    async def test_temporary_failure_offers_retry(self):
        with patch.object(core, 'load_guide', side_effect=core.GuideError('disk busy')):
            await self.text('/guide')
        self.assertEqual(self.last_text(), 'Registration guide is temporarily unavailable. Please try again.')
        self.assertEqual(self.last_buttons(), [[('🔄 Retry', 'guide:retry')]])
        await self.tap('guide:retry')  # the service is back
        self.assertIn('How to create your schedule', '\n'.join(self.sent_texts()[-3:]))
        self.ai.assert_not_awaited()

    async def test_website_api_separates_missing_and_temporary(self):
        import main
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=main.app), base_url='http://test') as client:
            with patch.object(core, 'load_guide', return_value=None):
                missing = await client.get('/api/guide?lang=ru')
            with patch.object(core, 'load_guide', side_effect=core.GuideError('x')):
                broken = await client.get('/api/guide?lang=en')
            ok = await client.get('/api/guide?lang=en')
            kazakh = await client.get('/api/guide?lang=kk')
            russian = await client.get('/api/guide?lang=ru')
        self.assertTrue(kazakh.text.startswith('# SDU порталында пәндерге тіркелу нұсқаулығы'))
        self.assertTrue(russian.text.startswith('# Руководство по регистрации на курсы'))
        self.assertEqual(missing.status_code, 404)
        self.assertIn('Инструкция для этого семестра', missing.json()['detail'])
        self.assertEqual(broken.status_code, 503)
        self.assertEqual(ok.status_code, 200)


class US3IntervalTests(unittest.TestCase):
    """US3 Find available classrooms: a date, a start time and an end time."""

    NOW = datetime(2026, 10, 18, 10, 0, tzinfo=timezone.utc)  # Sunday, 15:00 in Almaty

    def test_search_formats_and_invalid_input(self):
        tuesday = date(2026, 10, 20)
        for text in ('20.10 14:00-16:00', '2026-10-20 14:00 16:00', '20.10.2026 14:00 – 16:00'):
            self.assertEqual(rooms.parse_search(text, self.NOW), rooms.Search(tuesday, 840, 960), text)
        self.assertEqual(rooms.parse_search('14:00-16:00', self.NOW).date, date(2026, 10, 18))
        for text in ('', '14:30'):  # not an interval: the class-period view, as before
            self.assertIsNone(rooms.parse_search(text, self.NOW))
        for text, key in (('20.10 16:00-14:00', 'invalid'), ('20.10 14:00-14:00', 'invalid'),
                          ('31.02 10:00-11:00', 'invalid'), ('20.10 14:00', 'invalid'), ('17.10 14:00-16:00', 'past')):
            with self.assertRaises(rooms.SearchError, msg=text) as error:
                rooms.parse_search(text, self.NOW)
            self.assertEqual(error.exception.key, key)
        search = rooms.Search(tuesday, 840, 960)
        self.assertEqual(rooms.search_from_code(search.code()), search)

    def test_only_rooms_free_for_the_whole_interval(self):
        schedule = rooms.parse_schedule([
            {'day': 'Tu', 'start': '12:30', 'end': '14:00', 'room': 'A 101', 'building': 'Main'},    # ends at start
            {'day': 'Tu', 'start': '16:00', 'end': '17:00', 'room': 'A 102', 'building': 'Main'},    # starts at end
            {'day': 'Tu', 'start': '15:30', 'end': '16:20', 'room': 'A 103', 'building': 'Main'},    # overlaps the end
            {'day': 'Tu', 'start': '13:30', 'end': '14:20', 'room': 'B 201', 'building': 'Law'},     # overlaps the start
            {'day': 'Tu', 'start': '08:30', 'end': '22:20', 'room': 'C 301', 'building': 'Main'},
            {'day': 'Mo', 'start': '14:30', 'end': '15:20', 'room': 'B 202', 'building': 'Law'},     # another day
        ])
        with patch.object(rooms, 'load_schedule', return_value=schedule):
            free = rooms.free_rooms_between('Tu', 840, 960)
            self.assertEqual([item.room.name for item in free], ['A 101', 'A 102', 'B 202'])
            self.assertEqual({item.room.name: item.until for item in free}, {'A 101': None, 'A 102': 960, 'B 202': None})
            rooms.check_search(rooms.Search(date(2026, 10, 20), 840, 960))
            for search, key in ((rooms.Search(date(2026, 10, 25), 840, 960), 'no_classes'),
                                (rooms.Search(date(2026, 10, 20), 420, 540), 'hours')):
                with self.assertRaises(rooms.SearchError) as error:
                    rooms.check_search(search)
                self.assertEqual(error.exception.key, key)


class US3RoomsFlowTests(BotHarness):
    async def test_interval_result_lists_building_label_interval_and_data_date(self):
        tuesday = next_weekday(1)
        await self.text(f'/rooms {tuesday:%d.%m} 14:00-16:00')
        body = self.last_text()
        self.assertIn(f'Tuesday, {tuesday:%d.%m.%Y}, 14:00–16:00', body)
        self.assertIn('✅ Available according to schedule', body)
        self.assertIn('🏢 Main building - Engineering block', body)
        self.assertIn('Schedule data as of 04.10.2026', body)
        schedule = rooms.load_schedule()
        for name in [line for line in body.split('\n') if line.startswith('<b>')]:
            for room in name.split('— ', 1)[1].split(', '):
                key = rooms.room_key(room.split(' (')[0])
                busy = schedule.busy.get(('Tu', key), [])
                self.assertFalse(any(c.start < 960 and 840 < c.end for c in busy), room)

    async def test_invalid_search_is_not_submitted(self):
        await self.text('/rooms 20.10 16:00-14:00')
        self.assertTrue(self.last_text().startswith('Select a date and an end time later than the start time.'))
        await self.text(f'/rooms {next_weekday(6):%d.%m} 14:00-16:00')
        self.assertIn('There are no classes in the schedule on', self.last_text())

    async def test_no_rooms_and_loading_failure_are_different(self):
        tuesday = next_weekday(1)
        with patch.object(rooms, 'free_rooms_between', return_value=[]):
            await self.text(f'/rooms {tuesday:%d.%m} 14:00-16:00')
        self.assertIn('No classrooms available for the selected time.', self.last_text())
        self.assertNotIn('temporarily unavailable', self.last_text())

        with patch.object(rooms, 'load_schedule', side_effect=rooms.ScheduleError('missing')):
            await self.text(f'/rooms {tuesday:%d.%m} 14:00-16:00')
        self.assertEqual(self.last_text(), 'Classroom availability is temporarily unavailable. Please try again.')
        retry = self.last_buttons()[0][0]
        self.assertEqual(retry, ('🔄 Retry', f'roomsq:{tuesday:%Y%m%d}:1400:1600'))
        await self.tap(retry[1])  # the data is back: same date and interval
        self.assertIn(f'{tuesday:%d.%m.%Y}, 14:00–16:00', self.last_edit())

        with patch.object(rooms, 'load_schedule', side_effect=rooms.ScheduleError('missing')):
            await self.text('/rooms')
        self.assertEqual(self.last_buttons(), [[('🔄 Retry', 'rooms:now')]])


SAMPLE_EVENTS = """# Events
## 1. Late concert
- Date: November 20, 2026
- Venue: Blue Hall
## 2. Early lecture
- Date: November 20, 2026
- Time: 09:00
## 3. Cancelled fair
- Date: November 5, 2026
- Time: 12:00
- Venue: Main hall
- Status: Cancelled
## 4. Moved workshop
- Date: November 1, 2026
- Status: Postponed
- New date: December 3, 2026
## 5. Moved talk
- Date: November 2, 2026
- Status: Postponed
## 6. Secret draft
- Date: November 10, 2026
- Status: Draft
"""


class US4EventsTests(unittest.TestCase):
    """US4 View campus events."""

    def test_order_statuses_and_missing_details(self):
        import events_bot
        events = events_bot.parse_events(SAMPLE_EVENTS)
        # By start date and time; a postponed event starts on its new date; no date yet -> last.
        self.assertEqual([e.title for e in events],
                         ['Cancelled fair', 'Early lecture', 'Late concert', 'Moved workshop', 'Moved talk'])
        text = events_bot.render_events(SAMPLE_EVENTS, 'en', date(2026, 10, 18))
        self.assertNotIn('Secret draft', text)
        self.assertIn('Cancelled fair** · ❌ Cancelled', text)
        self.assertIn('Moved workshop** · ⏸ Postponed, new date: 03.12.2026', text)
        self.assertIn('Moved talk** · ⏸ Postponed, New date to be confirmed', text)
        late = next(e for e in events if e.title == 'Late concert')
        self.assertIn('🕒 To be confirmed · 📍 Blue Hall', events_bot.render_details(late, 'en', date(2026, 10, 18)))
        early = next(e for e in events if e.title == 'Early lecture')
        self.assertIn('🕒 09:00 · 📍 To be confirmed', events_bot.render_details(early, 'en', date(2026, 10, 18)))

    def test_range_is_inclusive_and_uses_the_new_date_of_a_postponed_event(self):
        import events_bot
        text = events_bot.render_events(SAMPLE_EVENTS, 'en', date(2026, 10, 18), date(2026, 11, 5), date(2026, 11, 20))
        for title in ('Cancelled fair', 'Early lecture', 'Late concert'):
            self.assertIn(title, text)
        for title in ('Moved workshop', 'Moved talk', 'Secret draft'):
            self.assertNotIn(title, text)
        self.assertIn('Moved workshop', events_bot.render_events(SAMPLE_EVENTS, 'en', date(2026, 10, 18),
                                                                 date(2026, 12, 3), date(2026, 12, 3)))
        self.assertEqual(events_bot.parse_range('05.11-20.11', date(2026, 10, 18)), (date(2026, 11, 5), date(2026, 11, 20)))
        self.assertEqual(events_bot.parse_range('2026-11-05', date(2026, 10, 18)), (date(2026, 11, 5), date(2026, 11, 5)))
        self.assertIsNone(events_bot.parse_range('', date(2026, 10, 18)))
        for bad in ('20.11-05.11', '31.02-01.03', 'soon'):
            with self.assertRaises(ValueError, msg=bad):
                events_bot.parse_range(bad, date(2026, 10, 18))

    def test_real_events_file(self):
        import events_bot
        events = events_bot.parse_events(events_bot.EVENTS_FILE.read_text(encoding='utf-8'))
        self.assertEqual([e.date for e in events], sorted(e.date for e in events))
        icbcb = next(e for e in events if 'ICBCB' in e.title)
        self.assertIsNone(icbcb.time)  # not published: shown as "To be confirmed"
        party = next(e for e in events if e.title.startswith('International Students'))
        self.assertEqual((party.time, party.venue), ('17:30', 'program'))


class US4EventsFlowTests(BotHarness):
    async def test_range_details_and_messages(self):
        import events_bot
        await self.text('/events 09.10-15.10')
        body = self.last_text()
        self.assertIn('Selected dates: 09.10.2026 – 15.10.2026', body)
        self.assertIn('Welcome Party 2026', body)
        self.assertIn('ICBCB-2026', body)
        self.assertNotIn('Transformation Seminar', body)
        self.assertNotIn('SDU FEST', body)
        buttons = self.last_buttons()[0]
        self.assertEqual([label for label, _ in buttons], ['ℹ️ 1', 'ℹ️ 2'])
        await self.tap(buttons[1][1])
        details = self.last_text()
        self.assertIn('Application (submission) deadline: September 20, 2026', details)
        self.assertIn('does not register you', details)

        await self.text('/events 15.10-09.10')
        self.assertTrue(self.last_text().startswith('Select a start date and an end date on or after the start date.'))
        await self.text('/events 01.01.2027-31.01.2027')
        self.assertIn('No campus events found for the selected dates.', self.last_text())

        with patch.object(events_bot, 'EVENTS_FILE', Path(self.temp.name)):  # a folder: exists, can't be read
            await self.text('/events 09.10-15.10')
        self.assertEqual(self.last_text(), 'Campus events are temporarily unavailable. Please try again.')
        self.assertNotIn('No campus events found', self.last_text())
        retry = self.last_buttons()[0][0]
        self.assertEqual(retry[1], 'events:retry:20261009-20261015')
        await self.tap(retry[1])  # the source is back; the chosen dates are kept
        self.assertIn('Selected dates: 09.10.2026 – 15.10.2026', self.last_text())

        with patch.object(events_bot, 'EVENTS_FILE', Path(self.temp.name) / 'missing.md'):
            await self.text('/events')
        self.assertEqual(self.last_text(), 'Event information has not been published yet.')
        self.ai.assert_not_awaited()


def semester_with_unpublished_grades():
    import grade
    return grade.Semester('2026 - 2027. 1', courses=[
        grade.Course('CSS 217', 'Software Architecture', '3', '5', '91', 'A-', '3.67', ''),
        grade.Course('CSS 301', 'Machine Learning', '3', '5', '', '', '', ''),
        grade.Course('MAT 251', 'Statistics', '3', '5', '', 'IP', '', ''),
    ], ects='15', spa='3.67', gpa='3.50')


class US5GradesTests(BotHarness):
    """US5 View grades and academic transcript."""

    async def asyncSetUp(self):
        await super().asyncSetUp()
        import grade_bot
        names = patch.object(grade_bot, '_translate_names',
                             new=AsyncMock(side_effect=lambda names, lang: {n: n for n in names}))
        self.patches.append(names)
        names.start()
        self.app.user_data[42]['portal'] = {'student_id': '240103149', 'cookies': {}}

    async def test_semester_buttons_name_the_semester(self):
        """Usability: the buttons say which semester they open, not a bare number."""
        import grade
        import grade_bot
        semesters = [grade.Semester(title=f"2025 - 2026. {n}", courses=[]) for n in (1, 2)]
        rows = grade_bot._keyboard(semesters, 0, 'kk').inline_keyboard
        self.assertEqual([[b.text for b in row] for row in rows],
                         [['Келесі семестр ▶'], ['✓ 2025–26 · 1', '2025–26 · 2']])
        rows = grade_bot._keyboard(semesters, 1, 'en').inline_keyboard
        self.assertEqual([b.callback_data for b in rows[0]], ['gr:0'])
        self.assertEqual(rows[1][1].text, '✓ 2025–26 · 2')

    async def test_unpublished_grade_is_labelled_not_zero(self):
        import grade_bot
        with patch.object(grade_bot.grade, 'fetch_transcript', new=AsyncMock(return_value=[semester_with_unpublished_grades()])):
            await self.text('/grade')
        page = self.last_text()
        self.assertIn('<b>CSS 217</b> | Software Architecture | 5 ECTS | <b>A-</b>', page)
        self.assertIn('<b>CSS 301</b> | Machine Learning | 5 ECTS | <i>Not published</i>', page)
        self.assertIn('<b>MAT 251</b> | Statistics | 5 ECTS | <i>Not published</i>', page)
        self.assertNotIn('| <b>0</b>', page)
        self.assertIn('GPA 3.50', page)

    async def test_service_failure_offers_retry_and_empty_record_is_explained(self):
        import grade_bot
        failing = AsyncMock(side_effect=grade_bot.PortalError('unavailable'))
        with patch.object(grade_bot.grade, 'fetch_transcript', new=failing):
            await self.text('/grade')
        self.assertEqual(self.last_text(), 'MySDU is temporarily unavailable. Please try again later.\n'
                                           "I'll tell you when the portal works again.")
        self.assertEqual(self.last_buttons(), [[('🔄 Retry', 'gr:retry')]])
        self.assertIn('portal', self.app.user_data[42])  # a failure does not sign the student out
        grade_bot._CACHE[42] = (time.monotonic(), [])  # an older, empty result must not be reused
        recovered = AsyncMock(return_value=[semester_with_unpublished_grades()])
        with patch.object(grade_bot.grade, 'fetch_transcript', new=recovered):
            await self.tap('gr:retry')
        recovered.assert_awaited_once()
        self.assertIn('Software Architecture', self.last_edit())

        grade_bot._CACHE.clear()
        with patch.object(grade_bot.grade, 'fetch_transcript', new=AsyncMock(return_value=[])):
            await self.text('/grade')
        self.assertEqual(self.last_text(), 'No academic records available.')


class FakePortal:
    """grade.PortalLogin stand-in. `password_ok` decides the outcome; counts logins."""
    password_ok = True
    created = 0

    def __init__(self, *args, **kwargs):
        FakePortal.created += 1

    async def submit_credentials(self, student_id, password):
        import grade
        if not FakePortal.password_ok:
            raise grade.PortalError('bad_credentials')
        return False

    def cookies(self):
        return {'session': 'cookie'}

    async def close(self):
        pass


def retry_text(left, who='student number'):
    """US7 "Invalid credentials" with the attempts left; the password is typed again in place."""
    fix = 'the student number' if who == 'student number' else 'the username'
    return (f'❌ Invalid credentials: wrong {who} or password. Attempts left: {left}.\n'
            f'Type the password here again (the message will be deleted). If {fix} was wrong, tap the button.\n'
            'To cancel: /cancel')


class US7AuthenticationTests(BotHarness):
    """US7 Student system authentication."""

    async def asyncSetUp(self):
        await super().asyncSetUp()
        import grade_bot
        FakePortal.created, FakePortal.password_ok = 0, True
        portal = patch.object(grade_bot.grade, 'PortalLogin', FakePortal)
        self.patches.append(portal)
        portal.start()

    def edited_texts(self):
        return [c.kwargs.get('text', '') for c in self.edit.call_args_list]

    async def sign_in(self, command='/grade', student_id='240103149', password='secret'):
        await self.text(command)
        await self.tap({'/grade': 'grade:register', '/login': 'login:signin'}[command])
        await self.text(student_id)
        await self.text(password)

    async def test_the_test_account_signs_in_without_mysdu(self):
        """The commission's test account: sample data in the bot too, MySDU is never asked."""
        FakePortal.password_ok = False  # asking MySDU would fail the sign-in
        with patch.dict(os.environ, {'DEMO_ACCOUNT_ID': '000000000', 'DEMO_ACCOUNT_PASSWORD': 'offline-demo-password'}):
            await self.sign_in(student_id='000000000', password='wrong')
            self.assertEqual(self.edited_texts()[-1], retry_text(4))
            await self.text('offline-demo-password')
        portal = self.app.user_data[42]['portal']
        self.assertEqual((portal['student_id'], portal['cookies']), ('000000000', {'sduhub_demo': '1'}))
        self.ai.assert_not_awaited()

    async def test_five_wrong_passwords_lock_the_account(self):
        FakePortal.password_ok = False
        await self.sign_in()
        for left in (4, 3, 2, 1):
            if left < 4:
                await self.text('secret')  # typed again right away: no command needed
            self.assertEqual(self.edited_texts()[-1], retry_text(left))
            buttons = self.edit.call_args.kwargs['reply_markup'].inline_keyboard
            self.assertEqual(buttons[0][0].callback_data, 'grade:newid')
        await self.text('secret')
        locked = 'Account temporarily locked: 5 failed sign-in attempts in a row. Try again in 15 min.'
        self.assertEqual(self.edited_texts()[-1], locked)
        self.assertEqual(FakePortal.created, 5)
        self.assertEqual(self.delete.await_count, 5)  # every password message was deleted

        FakePortal.password_ok = True  # even the right password must wait now
        await self.text('/grade')
        await self.tap('grade:register')
        await self.text('240103149')
        self.assertEqual(self.last_text(), locked)
        self.assertEqual(FakePortal.created, 5)  # the portal was not contacted
        self.assertNotIn('login_flow', self.app.user_data[42])
        self.assertNotIn('portal', self.app.user_data[42])

        entry = self.app.bot_data['login_failures']['portal:240103149']
        entry['until'] = time.time() - 1  # the 15 minutes are over
        await self.sign_in()
        self.assertEqual(self.app.user_data[42]['portal']['student_id'], '240103149')
        self.assertNotIn('portal:240103149', self.app.bot_data['login_failures'])
        self.ai.assert_not_awaited()

    async def test_success_resets_the_counter_and_other_accounts_are_separate(self):
        FakePortal.password_ok = False
        await self.sign_in(student_id='240100111')
        await self.sign_in(student_id='240100111')
        await self.sign_in(student_id='240100222')
        self.assertIn('Attempts left: 4.', self.edited_texts()[-1])
        FakePortal.password_ok = True
        await self.sign_in(student_id='240100111')
        self.app.user_data[42].pop('portal')
        FakePortal.password_ok = False
        await self.sign_in(student_id='240100111')
        self.assertIn('Attempts left: 4.', self.edited_texts()[-1])

    async def test_login_command_opens_the_main_menu(self):
        await self.text('/login')
        self.assertIn('Sign in to SDU Hub', self.last_text())
        self.assertEqual(self.last_buttons(), [[('🔐 Sign in', 'login:signin'), ('✖️ Cancel', 'login:cancel')]])
        with patch('builtins.print') as printed:
            await self.tap('login:signin')
            self.assertIn('student number', self.last_edit())
            await self.text('240103149')
            await self.text('secret-password')
        self.assertEqual(self.last_text(),
                         '✅ Signed in as 240103149. Your personal features, such as grades and documents, '
                         'are now available. Sign out: /account')
        menu = [data for row in self.last_buttons() for _, data in row]
        self.assertIn('menu:grade', menu)
        self.assertIn('menu:documents', menu)
        timing = [str(call.args[0]) for call in printed.call_args_list if '[auth]' in str(call.args[0])]
        self.assertTrue(any('portal password check' in line and '(target 3s)' in line for line in timing), timing)
        self.assertNotIn('secret-password', repr(dict(self.app.user_data[42])))
        self.assertTrue(self.delete.await_count >= 1)  # the password message was deleted

        await self.text('/login')
        self.assertEqual(self.last_text(), "You're already signed in as 240103149. Sign out: /account")
        self.ai.assert_not_awaited()

    async def test_login_cancel_wrong_password_hint_and_group_chat(self):
        await self.text('/login')
        await self.tap('login:cancel')
        self.assertEqual(self.last_edit(), 'Sign-in cancelled. Send /account to start again.')
        self.assertNotIn('login_flow', self.app.user_data[42])
        FakePortal.password_ok = False
        await self.sign_in(command='/login')
        self.assertEqual(self.edited_texts()[-1], retry_text(4))
        await self.text('/login', user_id=-100, chat_type='group')
        self.assertIn('private chat', self.last_text())
        names = [name for name, _ in telegram_bot.COMMAND_LABELS['en']]
        self.assertIn('account', names)  # /login still works, /account is the one listed
        self.assertIn('/account — sign in or unlink your accounts', telegram_bot.text('start', 'en'))

    async def test_moodle_sign_in_is_protected_too(self):
        import moodle
        failing = AsyncMock(side_effect=moodle.MoodleError('bad_credentials'))
        with patch.object(moodle, 'login', new=failing):
            for _ in range(5):
                await self.text('/deadline')
                await self.tap('deadline:register')
                await self.text('123456789')
                await self.text('wrong')
        self.assertEqual(self.edited_texts()[-1],
                         'Account temporarily locked: 5 failed sign-in attempts in a row. Try again in 15 min.')
        failures = [text for text in self.edited_texts() if 'Invalid credentials' in text]
        self.assertEqual([re.search(r'Attempts left: (\d+)\.', text).group(1) for text in failures],
                         ['4', '3', '2', '1'])
        await self.text('/deadline')
        await self.tap('deadline:register')
        await self.text('123456789')  # the same account: still locked
        self.assertTrue(self.last_text().startswith('Account temporarily locked'))
        self.assertEqual(failing.await_count, 5)

    async def test_wrong_password_is_typed_again_without_a_command(self):
        """The bug from the live bot: after a wrong password the next message went to
        the AI chat. Now it is the next attempt - in every portal sign-in."""
        await self.text('/documents')
        await self.tap('docs:signin')
        await self.text('240103149')
        FakePortal.password_ok = False
        await self.text('wrong-pass1')
        self.assertEqual(self.edited_texts()[-1], retry_text(4))
        FakePortal.password_ok = True
        await self.text('right-pass2')  # no /documents needed
        self.assertEqual(self.app.user_data[42]['portal']['student_id'], '240103149')
        self.assertIn('How are you enrolling?', self.last_text())  # /documents continues by itself
        self.assertEqual(self.delete.await_count, 2)
        self.ai.assert_not_awaited()  # neither password reached the AI
        self.assertNotIn('wrong-pass1', repr(dict(self.app.user_data[42])))

    async def test_change_student_number_after_a_wrong_password(self):
        FakePortal.password_ok = False
        await self.sign_in(student_id='240100111')
        await self.tap('grade:newid')
        self.assertIn('student number', self.last_edit())
        FakePortal.password_ok = True
        await self.text('240100222')
        await self.text('right-pass')
        self.assertEqual(self.app.user_data[42]['portal']['student_id'], '240100222')
        self.ai.assert_not_awaited()
        await self.tap('grade:newid')  # an old button after the sign-in: harmless
        self.assertEqual(self.answer.call_args.kwargs.get('show_alert'), True)

    async def test_moodle_password_is_typed_again_too(self):
        import moodle
        attempts = AsyncMock(side_effect=[moodle.MoodleError('bad_credentials'), {'mode': 'token', 'token': 't'}])
        with patch.object(moodle, 'login', new=attempts), \
             patch.object(moodle, 'fetch_deadlines', new=AsyncMock(return_value=[])):
            await self.text('/deadline')
            await self.tap('deadline:register')
            await self.text('123456789')
            await self.text('wrong-pass')
            self.assertEqual(self.edited_texts()[-1], retry_text(4, who='username'))
            await self.text('right-pass')
        self.assertEqual(self.app.user_data[42]['moodle']['token'], 't')
        self.assertEqual(attempts.await_count, 2)
        self.ai.assert_not_awaited()

    async def test_password_typed_after_the_lock_never_reaches_the_ai(self):
        FakePortal.password_ok = False
        await self.sign_in()
        for _ in range(4):
            await self.text('secret')
        self.assertTrue(self.edited_texts()[-1].startswith('Account temporarily locked'))
        deleted = self.delete.await_count
        await self.text('MyPass123!')  # the student tries once more, in the plain chat
        self.ai.assert_not_awaited()
        self.assertEqual(self.delete.await_count, deleted + 1)
        self.assertTrue(self.last_text().startswith('🔒 That looked like a password'))
        await self.text('How do I reset my portal password?')  # a real question still works
        self.ai.assert_awaited_once()

    async def test_password_typed_after_the_sign_in_expired_is_deleted(self):
        FakePortal.password_ok = False
        await self.sign_in()
        self.app.user_data[42]['login_started'] -= 601  # the student came back 10 minutes later
        deleted = self.delete.await_count
        await self.text('MyPass123!')
        self.assertEqual(self.delete.await_count, deleted + 1)
        self.assertEqual(self.last_text(), 'The sign-in session expired (over 10 minutes). Start again with /grade.')
        self.assertEqual(FakePortal.created, 1)  # not sent to the portal...
        await self.text('MyPass123!')  # ...and typed once more: not to the AI either
        self.ai.assert_not_awaited()
        self.assertTrue(self.last_text().startswith('🔒 That looked like a password'))

    def test_what_looks_like_a_password(self):
        for text in ('MyPass123!', 'qwerty12', 'abc$defg', 'Zhannur!', 'Qwerty12?'):
            self.assertTrue(login_guard.looks_like_password(text), text)
        for text in ('GPA?', 'Почему?', 'Рахмет', 'How do I reset my password?', '👍👍👍👍', 'abc', ''):
            self.assertFalse(login_guard.looks_like_password(text), text)
        user_data = {}
        self.assertFalse(login_guard.maybe_secret(user_data, 'MyPass123!'))  # no sign-in ended badly
        login_guard.note_failed_signin(user_data)
        self.assertTrue(login_guard.maybe_secret(user_data, 'MyPass123!'))
        user_data['signin_failed_at'] -= login_guard.SECRET_WINDOW + 1
        self.assertFalse(login_guard.maybe_secret(user_data, 'MyPass123!'))  # too long ago


if __name__ == '__main__':
    unittest.main()
