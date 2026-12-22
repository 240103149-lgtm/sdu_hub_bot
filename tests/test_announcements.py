"""US16: view the latest university announcements (sdu.edu.kz + the official
Telegram channels), filter them by topic and subscribe to alerts about new posts."""
import os
os.environ.setdefault('GEMINI_API_KEY', 'offline-test-key')
os.environ.setdefault('GEMINI_MODEL', 'offline-test-model')
os.environ.setdefault('TELEGRAM_BOT_TOKEN', '123456:offline-test-token')
os.environ.setdefault('ANNOUNCEMENTS_LIVE', 'off')

from datetime import datetime, timedelta
from types import SimpleNamespace
import time
import unittest
from unittest.mock import AsyncMock, Mock, patch

import httpx

import announcements
import assistant
import assistant_bot
import bot_store
import notifications
import notifications_bot
import rooms
from harness import BotHarness

NOW = datetime(2026, 11, 23, 12, 15, tzinfo=rooms.CAMPUS_TZ)  # 07:15 UTC

WEBSITE_ROWS = [
    {'id': 142489, 'date_gmt': '2026-11-23T05:00:00', 'link': 'https://sdu.edu.kz/en/a-literary-evening/',
     'title': {'rendered': 'A Literary Evening &#8211; Poetry and Quiz'},
     'excerpt': {'rendered': '<p>Students held a poetry evening.</p>'}},
    {'id': 142400, 'date_gmt': '2026-11-10T08:00:00', 'link': 'https://sdu.edu.kz/en/erasmus/',
     'title': {'rendered': 'Erasmus+ exchange grants are open'}, 'excerpt': {'rendered': ''}},
    {'id': 1, 'date_gmt': '2026-11-23T05:00:00', 'link': 'https://evil.example/x',
     'title': {'rendered': 'Not from the university'}, 'excerpt': ''},
]

TELEGRAM_PAGE = """<html><body><section class="tgme_channel_history">
<div class="tgme_widget_message_wrap"><div class="tgme_widget_message text_not_supported_wrap js-widget_message" data-post="sdu_university/976">
<div class="tgme_widget_message_bubble"><div class="tgme_widget_message_text js-message_text" dir="auto"><b>SDU University signed memoranda</b><br/>at the III International Forum of Strategic Partners.<br/><a href="https://sdu.edu.kz/">sdu.edu.kz</a></div>
<div class="tgme_widget_message_footer"><a class="tgme_widget_message_date" href="https://t.me/sdu_university/976"><time datetime="2026-11-23T06:11:00+00:00" class="time">12:11</time></a></div></div></div></div>
<div class="tgme_widget_message_wrap"><div class="tgme_widget_message js-widget_message" data-post="sdu_university/977">
<div class="tgme_widget_message_bubble"><div class="tgme_widget_message_text js-message_text">Scholarship applications are open!<br/>Apply until 5 December.</div>
<div class="tgme_widget_message_footer"><a class="tgme_widget_message_date"><time datetime="2026-11-23T06:30:00+00:00">12:30</time></a></div></div></div></div>
<div class="tgme_widget_message_wrap"><div class="tgme_widget_message js-widget_message" data-post="sdu_university/975">
<div class="tgme_widget_message_bubble"><a class="tgme_widget_message_photo_wrap" href="https://t.me/sdu_university/975"></a>
<div class="tgme_widget_message_footer"><a class="tgme_widget_message_date"><time datetime="2026-11-22T01:56:00+00:00">06:56</time></a></div></div></div></div>
<div class="tgme_widget_message_wrap"><div class="tgme_widget_message js-widget_message" data-post="other_channel/5">
<div class="tgme_widget_message_text">Forwarded from elsewhere</div><time datetime="2026-11-22T01:56:00+00:00"></time></div></div>
</section></body></html>"""

SCHOLARSHIP = 'tg:sdu_university:977'


def feed(telegram='ok'):
    items = announcements.parse_website(WEBSITE_ROWS)
    if telegram == 'ok':
        items += announcements.parse_telegram(TELEGRAM_PAGE, 'sdu_university')
    items.sort(key=lambda item: (item['published'], item['id']), reverse=True)
    return {'items': items, 'sources': {'website': 'ok', 'telegram': telegram}, 'stale': False,
            'fetched_at': time.time()}


class ParsingTests(unittest.TestCase):
    def test_website_posts_are_cleaned_and_unsafe_links_dropped(self):
        items = announcements.parse_website(WEBSITE_ROWS)
        self.assertEqual([item['id'] for item in items], ['web:142489', 'web:142400'])
        self.assertEqual(items[0]['title'], 'A Literary Evening – Poetry and Quiz')
        self.assertEqual(items[0]['summary'], 'Students held a poetry evening.')
        self.assertEqual(items[0]['published'], '2026-11-23T05:00:00+00:00')
        self.assertEqual(items[0]['topics'], ['events'])
        self.assertEqual(items[1]['topics'], ['scholarships', 'international'])

    def test_a_format_change_is_an_error_not_an_empty_list(self):
        with self.assertRaises(announcements.FeedError):
            announcements.parse_website({'code': 'rest_no_route'})
        with self.assertRaises(announcements.FeedError):
            announcements.parse_website([{'unexpected': True}])
        self.assertEqual(announcements.parse_website([]), [])
        with self.assertRaises(announcements.FeedError):
            announcements.parse_telegram('<html><body>Channel not found</body></html>', 'sdu_university')

    def test_public_telegram_channel_preview(self):
        items = announcements.parse_telegram(TELEGRAM_PAGE, 'sdu_university')
        # the photo-only post and another channel's post are left out
        self.assertEqual([item['id'] for item in items], ['tg:sdu_university:976', SCHOLARSHIP])
        item = items[0]
        self.assertEqual(item['source'], 'telegram')
        self.assertEqual(item['title'], 'SDU University signed memoranda')
        self.assertEqual(item['summary'], 'at the III International Forum of Strategic Partners. sdu.edu.kz')
        self.assertEqual(item['url'], 'https://t.me/sdu_university/976')
        self.assertEqual(item['published'], '2026-11-23T06:11:00+00:00')
        self.assertIn('international', item['topics'])
        self.assertEqual(items[1]['topics'], ['scholarships'])

    def test_channel_list_is_configurable_and_validated(self):
        with patch.dict(os.environ, {'TELEGRAM_CHANNELS': '@sdu_media, bad/name, sdu_university'}):
            self.assertEqual(announcements.telegram_channels(), ['sdu_media', 'sdu_university'])
        with patch.dict(os.environ, {}, clear=False):
            os.environ.pop('TELEGRAM_CHANNELS', None)
            self.assertEqual(announcements.telegram_channels(), ['sdu_university', 'sdu_media'])

    def test_topics_in_three_languages(self):
        self.assertEqual(announcements.classify('Футбол турнирі өтті'), ['sports'])
        self.assertEqual(announcements.classify('Стипендия для студентов'), ['scholarships'])
        self.assertEqual(announcements.classify('Талапкерлерге арналған ашық есік күні'), ['admission'])
        self.assertIn('career', announcements.classify('Summer internship with a partner company'))
        self.assertEqual(announcements.classify('The rector congratulated the staff'), ['general'])
        self.assertEqual(announcements.classify('until the start'), ['general'])  # word starts only

    def test_filter_by_topic_and_source(self):
        items = feed()['items']
        self.assertEqual([i['id'] for i in announcements.select(items, 'scholarships')], [SCHOLARSHIP, 'web:142400'])
        self.assertEqual([i['id'] for i in announcements.select(items, source='telegram')],
                         [SCHOLARSHIP, 'tg:sdu_university:976'])
        self.assertEqual(len(announcements.select(items, 'all', 'all')), 4)
        self.assertEqual(announcements.SOURCES, ('website', 'telegram'))  # no Instagram


class AlertSelectionTests(unittest.TestCase):
    def test_only_new_posts_after_subscribing_matching_topics(self):
        items = feed()['items']
        now = NOW.timestamp()
        since = now - 86400
        self.assertEqual([i['id'] for i in announcements.due_for({'announcements_since': since}, items, now)],
                         ['web:142489', 'tg:sdu_university:976', SCHOLARSHIP])  # oldest first; 10.11 is too old
        self.assertEqual([i['id'] for i in announcements.due_for(
            {'announcements_since': since, 'announcement_topics': ['scholarships']}, items, now)], [SCHOLARSHIP])
        self.assertEqual(announcements.due_for({'announcements_since': now - 60}, items, now), [])  # no backlog
        many = [{**items[0], 'id': f'web:{n}'} for n in range(10)]
        self.assertEqual(len(announcements.due_for({'announcements_since': since}, many, now)),
                         announcements.NOTIFY_PER_CHECK)

    def test_alerts_count_as_a_subscription_for_the_scheduled_check(self):
        self.assertTrue(bot_store.subscribed({'announcement_notifications': True}))
        self.assertFalse(bot_store.subscribed({'announcement_notifications': True, 'reminders_blocked': True}))
        self.assertFalse(bot_store.subscribed({'announcement_topics': ['sports']}))


class FetchTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        announcements._cache.clear()
        self.env = patch.dict(os.environ, {'ANNOUNCEMENTS_LIVE': 'on', 'TELEGRAM_CHANNELS': ''})
        self.env.start()

    def tearDown(self):
        self.env.stop()
        announcements._cache.clear()

    async def test_each_language_reads_its_own_website_category_plus_telegram(self):
        web = AsyncMock(return_value=announcements.parse_website(WEBSITE_ROWS))
        tg = AsyncMock(return_value=announcements.parse_telegram(TELEGRAM_PAGE, 'sdu_university'))
        with patch.object(announcements, '_get_website', new=web), patch.object(announcements, '_get_telegram', new=tg):
            result = await announcements.fetch_announcements('en')
            self.assertEqual(result['sources'], {'website': 'ok', 'telegram': 'off'})
            tg.assert_not_awaited()
            announcements._cache.clear()
            with patch.dict(os.environ, {'TELEGRAM_CHANNELS': 'sdu_university'}):
                result = await announcements.fetch_announcements('kk')
        self.assertEqual(result['sources'], {'website': 'ok', 'telegram': 'ok'})
        self.assertEqual([i['id'] for i in result['items']],
                         [SCHOLARSHIP, 'tg:sdu_university:976', 'web:142489', 'web:142400'])
        self.assertEqual(web.await_args.args[1], 'kk')

    async def test_one_source_failing_still_shows_the_other_and_all_failing_is_an_error(self):
        with patch.dict(os.environ, {'TELEGRAM_CHANNELS': 'sdu_university'}), \
                patch.object(announcements, '_get_website', new=AsyncMock(side_effect=httpx.ConnectError('down'))), \
                patch.object(announcements, '_get_telegram',
                             new=AsyncMock(return_value=announcements.parse_telegram(TELEGRAM_PAGE, 'sdu_university'))):
            result = await announcements.fetch_announcements('en')
        self.assertEqual(result['sources'], {'website': 'error', 'telegram': 'ok'})
        announcements._cache.clear()
        with patch.object(announcements, '_get_website', new=AsyncMock(side_effect=announcements.FeedError('x'))):
            with self.assertRaises(announcements.FeedError):
                await announcements.fetch_announcements('en')

    async def test_telegram_channels_are_read_from_their_public_preview(self):
        page = AsyncMock(return_value=SimpleNamespace(text=TELEGRAM_PAGE, raise_for_status=lambda: None))
        with patch.dict(os.environ, {'TELEGRAM_CHANNELS': 'sdu_university,sdu_media'}), \
                patch.object(httpx.AsyncClient, 'get', new=page), \
                patch.object(announcements, '_get_website', new=AsyncMock(return_value=[])):
            result = await announcements.fetch_announcements('en')
        self.assertEqual(result['sources'], {'website': 'ok', 'telegram': 'ok'})
        # the sdu_media page here names another channel, so only sdu_university posts count
        self.assertEqual([i['id'] for i in result['items']], [SCHOLARSHIP, 'tg:sdu_university:976'])
        self.assertEqual({call.args[0] for call in page.await_args_list},
                         {'https://t.me/s/sdu_university', 'https://t.me/s/sdu_media'})

    async def test_cache_then_stale_copy_after_a_failure(self):
        web = AsyncMock(return_value=announcements.parse_website(WEBSITE_ROWS))
        with patch.object(announcements, '_get_website', new=web):
            await announcements.fetch_announcements('en')
            await announcements.fetch_announcements('en')
        web.assert_awaited_once()
        announcements._cache['website:en']['fetched_at'] -= announcements.TTL + 1
        with patch.object(announcements, '_get_website', new=AsyncMock(side_effect=httpx.ConnectError('down'))):
            result = await announcements.fetch_announcements('en')
        self.assertTrue(result['stale'])
        self.assertEqual(len(result['items']), 2)

    async def test_switched_off(self):
        with patch.dict(os.environ, {'ANNOUNCEMENTS_LIVE': 'off'}):
            with self.assertRaises(announcements.FeedError):
                await announcements.fetch_announcements('en')


class DeliveryTests(unittest.IsolatedAsyncioTestCase):
    def app(self, data):
        return SimpleNamespace(user_data={42: data}, bot=SimpleNamespace(send_message=AsyncMock()),
                               mark_data_for_update_persistence=Mock())

    async def test_new_post_is_sent_once_with_its_link(self):
        app = self.app({'lang': 'en', 'announcement_notifications': True,
                        'announcements_since': NOW.timestamp() - 86400, 'announcement_topics': ['scholarships']})
        with patch.object(announcements, 'fetch_announcements', new=AsyncMock(return_value=feed())):
            await notifications.check_user(app, 42, NOW)
            await notifications.check_user(app, 42, NOW + timedelta(minutes=5))
        app.bot.send_message.assert_awaited_once()
        text = app.bot.send_message.await_args.kwargs['text']
        self.assertIn('Scholarship applications are open!', text)
        self.assertIn('https://t.me/sdu_university/977', text)
        self.assertIn('ann:' + SCHOLARSHIP, app.user_data[42]['reminders_sent'])

    async def test_switched_off_or_source_down_sends_nothing(self):
        app = self.app({'lang': 'en', 'announcement_notifications': False,
                        'announcements_since': NOW.timestamp() - 86400})
        fetch = AsyncMock(return_value=feed())
        with patch.object(announcements, 'fetch_announcements', new=fetch):
            await notifications.check_user(app, 42, NOW)
        fetch.assert_not_awaited()
        app.user_data[42]['announcement_notifications'] = True
        with patch.object(announcements, 'fetch_announcements', new=AsyncMock(side_effect=announcements.FeedError())):
            await notifications.check_user(app, 42, NOW)
        app.bot.send_message.assert_not_awaited()


class NewsBotTests(BotHarness):
    async def asyncSetUp(self):
        await super().asyncSetUp()
        p = patch.object(announcements, 'fetch_announcements', new=AsyncMock(return_value=feed()))
        self.patches.append(p)
        self.fetch = p.start()

    async def test_news_lists_posts_and_filters_by_topic_in_place(self):
        await self.text('/news')
        text = self.last_text()
        self.assertIn('University announcements', text)
        self.assertIn('A Literary Evening', text)
        self.assertIn('Scholarship applications are open!', text)
        self.assertNotIn('Instagram', text)
        data = [d for row in self.last_buttons() for _, d in row]
        self.assertIn('news:v:scholarships:all', data)
        self.assertIn('news:v:all:telegram', data)
        self.assertNotIn('news:v:all:instagram', data)
        self.assertIn('news:sub', data)
        sent = self.send.await_count
        await self.tap('news:v:scholarships:all')
        self.assertEqual(self.send.await_count, sent)  # the same card changes
        self.assertIn('Erasmus+', self.last_edit())
        self.assertIn('Scholarship applications', self.last_edit())
        self.assertNotIn('Literary', self.last_edit())

    async def test_topic_argument_and_menu_button(self):
        await self.text('/news scholarships')
        self.assertIn('Erasmus+', self.last_text())
        self.assertNotIn('Literary', self.last_text())
        await self.tap('menu:news')  # from the main menu: a new card, the menu stays
        self.assertIn('Literary', self.last_text())

    async def test_a_failing_source_is_labelled(self):
        self.fetch.return_value = feed('error')
        await self.text('/news')
        self.assertIn('Telegram is temporarily unavailable', self.last_text())
        self.assertIn('A Literary Evening', self.last_text())

    def edited_buttons(self):
        return [[(b.text, b.callback_data) for b in row] for row in self.edit.call_args.kwargs['reply_markup'].inline_keyboard]

    async def test_subscribe_choose_topics_and_unsubscribe(self):
        await self.tap('news:sub')
        self.assertIn('Announcement alerts', self.last_edit())
        # off: only "turn on" and "back", no topic buttons to puzzle over
        self.assertEqual([[d for _, d in row] for row in self.edited_buttons()], [['news:on'], ['news:v:all:all']])
        before = time.time()
        await self.tap('news:on')
        data = self.app.user_data[42]
        self.assertTrue(data['announcement_notifications'])
        self.assertGreaterEqual(data['announcements_since'], before)
        self.assertIn('Alerts are on', self.last_edit())
        self.assertIn('Now: all topics', self.last_edit())
        self.assertEqual(self.edited_buttons()[0], [('✅ All topics', 'news:st:all')])
        await self.tap('news:st:scholarships')
        await self.tap('news:st:sports')
        self.assertEqual(data['announcement_topics'], ['scholarships', 'sports'])
        self.assertEqual(self.edited_buttons()[0], [('All topics', 'news:st:all')])
        await self.tap('news:st:sports')
        self.assertEqual(data['announcement_topics'], ['scholarships'])
        self.assertIn('Now: 💰 Scholarships', self.last_edit())
        await self.tap('news:st:all')
        self.assertEqual(data['announcement_topics'], [])
        await self.tap('news:on')
        self.assertFalse(data['announcement_notifications'])
        self.assertIn('Turn on alerts', str(self.edited_buttons()))

    async def test_groups_can_read_but_not_subscribe(self):
        await self.text('/news', user_id=-100, chat_type='group')
        data = [d for row in self.last_buttons() for _, d in row]
        self.assertNotIn('news:sub', data)
        await self.tap('news:on', user_id=-100, chat_type='group')
        self.assertNotIn('announcement_notifications', self.app.user_data[-100])

    async def test_load_failure_offers_retry(self):
        self.fetch.side_effect = announcements.FeedError('down')
        await self.text('/news')
        self.assertIn('could not be loaded', self.last_text())
        self.assertEqual(self.last_buttons()[0][0][1], 'news:v:all:all')

    async def test_reminder_card_links_to_announcement_alerts(self):
        text, keyboard = notifications_bot.settings({}, 'en')
        self.assertIn('news:sub', [b.callback_data for row in keyboard.inline_keyboard for b in row])
        await self.text('/start news_sub')
        self.assertIn('Announcement alerts', self.last_text())


class AssistantAndApiTests(unittest.IsolatedAsyncioTestCase):
    def test_assistant_answers_news_questions_itself(self):
        self.assertIn('get_announcements', {tool.name for tool in assistant.TOOLS})
        self.assertTrue(hasattr(assistant_bot.TelegramToolbox, 'tool_get_announcements'))
        # a news question is answered with the news, not only "see the card"
        self.assertIn('NEWS IS THE EXCEPTION', assistant.SERVICES_RULE)
        self.assertIn('не жаңалық', assistant.SERVICES_RULE)
        self.assertNotIn('Instagram', {tool.name: tool.description for tool in assistant.TOOLS}['get_announcements'])
        facts = announcements.facts(feed(), {'topic': 'scholarships'})
        self.assertEqual(facts['count'], 2)
        self.assertEqual(facts['announcements'][0]['url'], 'https://t.me/sdu_university/977')
        self.assertEqual(facts['announcements'][0]['date'], '23.11.2026')  # campus time

    async def test_public_api_filters_and_reports_failures(self):
        import main
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=main.app), base_url='http://test') as client:
            with patch.object(announcements, 'fetch_announcements', new=AsyncMock(return_value=feed())) as fetch:
                body = (await client.get('/api/announcements?lang=ru&topic=scholarships')).json()
                self.assertEqual(fetch.await_args.args[0], 'ru')
                self.assertEqual([i['id'] for i in body['items']], [SCHOLARSHIP, 'web:142400'])
                self.assertEqual(body['sources'], {'website': 'ok', 'telegram': 'ok'})
                self.assertEqual((await client.get('/api/announcements?topic=nope')).status_code, 422)
                self.assertEqual((await client.get('/api/announcements?source=instagram')).status_code, 422)
            with patch.object(announcements, 'fetch_announcements', new=AsyncMock(side_effect=announcements.FeedError())):
                self.assertEqual((await client.get('/api/announcements')).status_code, 503)


if __name__ == '__main__':
    unittest.main()
