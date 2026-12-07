"""SDU Life events in the student's language (event_translation.py).

SDU Life publishes an event once, often in Kazakh, also on its /en pages. The
bot and the website translate it into the chosen language; the AI is replaced
by a fake translator, so no network request is made.
"""
import os
os.environ.setdefault('GEMINI_API_KEY', 'offline-test-key')
os.environ.setdefault('GEMINI_MODEL', 'offline-test-model')
os.environ.setdefault('TELEGRAM_BOT_TOKEN', '123456:offline-test-token')
os.environ.setdefault('CAMPUS_EVENTS_LIVE', 'off')

import json
import unittest
from unittest.mock import AsyncMock, patch

import httpx

import campus_events
import event_translation
from harness import BotHarness

DESCRIPTION = ('🎙️ JANA TALKS | «Болашақты кім қалыптастырады?»\n\n'
               'Белгілі спикерлер мен студенттер жаңа идеялар туралы ашық әңгімелеседі. ' * 4).strip()
EVENT = {
    'id': 303, 'title': 'JANA TALKS', 'date': '2030-12-08T12:00:00+00:00', 'has_time': True,
    'venue': 'SDU LIFE CENTRE', 'organizer': 'Жас ғалымдар клубы', 'description': DESCRIPTION,
    'categories': [], 'image': None, 'url': 'https://life.sdu.edu.kz/en/events/303',
}
KAZAKH_TITLE = {**EVENT, 'id': 304, 'title': 'Ашық есік күні', 'venue': 'Кітапхана',
                'description': 'Барлығын шақырамыз!', 'url': 'https://life.sdu.edu.kz/en/events/304'}
FEED = {'events': [EVENT, KAZAKH_TITLE], 'source': campus_events.SOURCE, 'fetched_at': 100, 'stale': False}
ENGLISH = {
    DESCRIPTION: '🎙️ JANA TALKS | “Who shapes the future?”\n\nSpeakers and students talk openly about new ideas.',
    'Жас ғалымдар клубы': 'Young Scientists Club',
    'Ашық есік күні': 'Open Day',
    'Кітапхана': 'Library',
    'Барлығын шақырамыз!': 'Everyone is welcome!',
}


class FakeTranslator:
    """Stands in for the AI model: knows ENGLISH, records every request."""

    def __init__(self, fail=False):
        self.calls, self.fail = [], fail

    def __call__(self, system, text, deadline):
        self.calls.append(text)
        if self.fail:
            raise TimeoutError('the model did not answer')
        if 'JSON array' in system:
            return json.dumps([ENGLISH.get(item, item) for item in json.loads(text)], ensure_ascii=False)
        return '```\n' + ENGLISH[text] + '\n```'  # fences are removed


class FakeStore:
    """The Redis REST store with only what translations use."""

    def __init__(self):
        self.data = {}

    async def pipeline(self, commands):
        results = []
        for command in commands:
            if command[0] == 'GET':
                results.append(self.data.get(command[1]))
            else:
                self.data[command[1]] = command[2]
                results.append('OK')
        return results

    def seal(self, record):
        return 'sealed:' + json.dumps(record, ensure_ascii=False)

    def _open(self, value):
        return json.loads(value[len('sealed:'):]) if value and value.startswith('sealed:') else None


class TranslationTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        event_translation._memory.clear()
        self.addCleanup(event_translation._memory.clear)

    def test_only_text_in_another_language_is_sent(self):
        needs = event_translation.needs_translation
        self.assertTrue(needs('🎙️ JANA TALKS | «Болашақты кім қалыптастырады?»', 'en'))
        self.assertTrue(needs('Актовый зал, второй этаж', 'en'))
        self.assertFalse(needs('GAP PREMIA 2026', 'en'))
        self.assertFalse(needs('', 'en'))
        self.assertTrue(needs('Ашық есік күні', 'ru'))
        self.assertFalse(needs('Встреча с выпускниками и работодателями', 'ru'))
        self.assertTrue(needs('Приглашаем всех студентов на встречу с выпускниками', 'kk', long=True))
        self.assertFalse(needs('Ашық есік күні', 'kk'))
        # Names of events and clubs in Latin letters stay as published...
        self.assertFalse(needs('Sparkling Stories', 'ru'))
        self.assertFalse(needs('SDU LIFE CENTRE', 'kk'))
        # ...but an English description is translated.
        self.assertTrue(needs('Join us for an evening of stories, music and new friends.', 'ru', long=True))

    async def test_translated_once_then_remembered(self):
        fake = FakeTranslator()
        with patch.object(event_translation, '_ask_blocking', side_effect=fake), \
                patch.object(event_translation.bot_store, 'current', return_value=None):
            events, state = await event_translation.localize(
                [EVENT, KAZAKH_TITLE], 'en', ('title', 'venue', 'organizer', 'description'))
            self.assertEqual(state, 'translated')
            self.assertEqual(events[0]['description'], ENGLISH[DESCRIPTION])
            self.assertEqual(events[0]['title'], 'JANA TALKS')  # nothing to translate
            self.assertEqual(events[0]['venue'], 'SDU LIFE CENTRE')
            self.assertEqual(events[0]['organizer'], 'Young Scientists Club')
            self.assertEqual((events[1]['title'], events[1]['venue']), ('Open Day', 'Library'))
            self.assertEqual(EVENT['description'], DESCRIPTION)  # the feed itself is not changed
            # The long description alone, the short texts together: two requests.
            self.assertEqual(len(fake.calls), 2)
            self.assertIn(DESCRIPTION, fake.calls)
            again, state = await event_translation.localize([EVENT], 'en', ('description',))
            self.assertEqual((again[0]['description'], state), (ENGLISH[DESCRIPTION], 'translated'))
            self.assertEqual(len(fake.calls), 2)
            # Kazakh for a Kazakh-speaking student: no request at all.
            same, state = await event_translation.localize([EVENT], 'kk', ('title', 'venue', 'description'))
            self.assertEqual((same[0]['description'], state), (DESCRIPTION, 'original'))
            self.assertEqual(len(fake.calls), 2)

    async def test_saved_translation_survives_a_cold_start(self):
        store, fake = FakeStore(), FakeTranslator()
        with patch.object(event_translation, '_ask_blocking', side_effect=fake), \
                patch.object(event_translation.bot_store, 'current', return_value=store):
            await event_translation.localize([EVENT], 'en', ('description',))
            self.assertEqual(len(fake.calls), 1)
            self.assertTrue(all(value.startswith('sealed:') for value in store.data.values()))
            event_translation._memory.clear()  # a new serverless instance
            events, state = await event_translation.localize([EVENT], 'en', ('description',))
        self.assertEqual((events[0]['description'], state), (ENGLISH[DESCRIPTION], 'translated'))
        self.assertEqual(len(fake.calls), 1)

    async def test_failure_shows_the_original(self):
        fake = FakeTranslator(fail=True)
        with patch.object(event_translation, '_ask_blocking', side_effect=fake), \
                patch.object(event_translation.bot_store, 'current', return_value=None):
            events, state = await event_translation.localize([EVENT], 'en', ('title', 'description'))
            self.assertEqual((events[0]['description'], state), (DESCRIPTION, 'failed'))
            await event_translation.localize([EVENT], 'en', ('description',))
        self.assertEqual(len(fake.calls), 2)  # a failure is not remembered: tried again

    async def test_odd_answers_are_not_used(self):
        def odd(system, text, deadline):
            return '["only one"]' if 'JSON array' in system else ''
        with patch.object(event_translation, '_ask_blocking', side_effect=odd), \
                patch.object(event_translation.bot_store, 'current', return_value=None):
            events, state = await event_translation.localize([KAZAKH_TITLE, EVENT], 'en', ('title', 'venue', 'description'))
        self.assertEqual(state, 'failed')
        self.assertEqual(events[0]['title'], 'Ашық есік күні')
        self.assertEqual(events[1]['description'], DESCRIPTION)


class LiveEventsHarness(BotHarness):
    """The bot with SDU Life answering FEED and the fake translator."""

    async def asyncSetUp(self):
        await super().asyncSetUp()
        event_translation._memory.clear()
        self.fake = FakeTranslator()
        for p in (patch.dict(os.environ, {'CAMPUS_EVENTS_LIVE': 'on'}),
                  patch.object(campus_events, 'fetch_events', new=AsyncMock(return_value=FEED)),
                  patch.object(event_translation, '_ask_blocking', side_effect=self.fake),
                  patch.object(event_translation.bot_store, 'current', return_value=None)):
            self.patches.append(p)
            p.start()

    async def asyncTearDown(self):
        event_translation._memory.clear()
        await super().asyncTearDown()


class EnglishBotTests(LiveEventsHarness):
    LANG = 'en'

    async def test_event_details_in_english(self):
        await self.tap('life:303')
        text = self.last_text()
        self.assertIn('Who shapes the future?', text)
        self.assertNotIn('Болашақты', text)
        self.assertIn('Translated automatically', text)
        self.assertIn(('Open SDU Life', 'https://life.sdu.edu.kz/en/events/303'), self.last_buttons()[0])

    async def test_event_list_titles_in_english(self):
        await self.text('/events')
        text = self.last_text()
        self.assertIn('Open Day', text)
        self.assertIn('Library', text)
        self.assertIn('JANA TALKS', text)
        self.assertIn(('Open Day', 'life:304'), [button for row in self.last_buttons() for button in row])

    async def test_original_with_a_note_when_translation_fails(self):
        self.fake.fail = True
        await self.tap('life:303')
        text = self.last_text()
        self.assertIn('Болашақты', text)
        self.assertIn('Translation isn’t available right now', text)


class KazakhBotTests(LiveEventsHarness):
    LANG = 'kk'

    async def test_kazakh_event_needs_no_translation(self):
        await self.tap('life:303')
        text = self.last_text()
        self.assertIn('Болашақты', text)
        self.assertNotIn('🌐', text)
        self.assertEqual(self.fake.calls, [])


class WebsiteTests(unittest.IsolatedAsyncioTestCase):
    async def test_events_and_details_in_the_sites_language(self):
        import main
        event_translation._memory.clear()
        self.addCleanup(event_translation._memory.clear)
        fake = FakeTranslator()
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=main.app), base_url='http://test') as client:
            with patch.object(campus_events, 'fetch_events', new=AsyncMock(return_value=FEED)), \
                    patch.object(event_translation, '_ask_blocking', side_effect=fake), \
                    patch.object(event_translation.bot_store, 'current', return_value=None):
                plain = (await client.get('/api/events')).json()
                self.assertEqual(plain['events'][1]['title'], 'Ашық есік күні')  # without ?lang: as published
                listed = (await client.get('/api/events?lang=en')).json()
                self.assertEqual(listed['events'][1]['title'], 'Open Day')
                self.assertEqual(listed['events'][0]['organizer'], 'Young Scientists Club')
                details = (await client.get('/api/events/303?lang=en')).json()
                self.assertEqual(details['translation'], 'translated')
                self.assertEqual(details['event']['description'], ENGLISH[DESCRIPTION])
                kazakh = (await client.get('/api/events/303?lang=kk')).json()
                self.assertEqual((kazakh['translation'], kazakh['event']['description']), ('original', DESCRIPTION))
                self.assertEqual((await client.get('/api/events/999?lang=en')).status_code, 404)
            with patch.object(campus_events, 'fetch_events', new=AsyncMock(side_effect=campus_events.FeedError())):
                self.assertEqual((await client.get('/api/events/303?lang=en')).status_code, 503)


if __name__ == '__main__':
    unittest.main()
