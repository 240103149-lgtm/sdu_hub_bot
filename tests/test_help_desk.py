"""Help desk: students write to the administrator from the bot or the website,
the administrator (ADMIN_IDS) answers by replying."""
import os
os.environ.setdefault('GEMINI_API_KEY', 'offline-test-key')
os.environ.setdefault('GEMINI_MODEL', 'offline-test-model')
os.environ.setdefault('TELEGRAM_BOT_TOKEN', '123456:offline-test-token')

import time
import unittest
from unittest.mock import AsyncMock, patch

import httpx

import help_desk
import main
from harness import BotHarness

ADMIN = 7001


class BotHelpDeskTests(BotHarness):
    async def asyncSetUp(self):
        self.admins = patch.dict(os.environ, {'ADMIN_IDS': str(ADMIN)})
        self.admins.start()
        help_desk._tickets.clear()
        help_desk._recent.clear()
        await super().asyncSetUp()

    async def asyncTearDown(self):
        await super().asyncTearDown()
        self.admins.stop()

    def sent_to(self, chat_id):
        return [call.kwargs.get('text', '') for call in self.send.call_args_list if call.kwargs.get('chat_id') == chat_id]

    async def reply_to(self, quoted, text, user_id):
        await self.process({'message': self.message(user_id, text=text, reply_to_message={
            'message_id': 5, 'date': int(time.time()), 'chat': {'id': user_id, 'type': 'private'},
            'from': {'id': 999, 'is_bot': True, 'first_name': 'Hub'}, 'text': quoted})})

    async def open_ticket(self):
        await self.text('/help')
        self.assertIn(('✉️ Write to the administrator', 'help:write'), self.last_buttons()[0])
        await self.tap('help:write')
        self.assertIn('administrator', self.last_text())
        await self.text('The map shows G107 in the wrong place')
        [message] = self.sent_to(ADMIN)
        ticket = help_desk.ticket_in(message)
        self.assertTrue(ticket)
        self.assertIn('G107 in the wrong place', message)
        self.assertIn(ticket, self.last_text())  # the student's confirmation
        self.ai.assert_not_awaited()  # the message went to the administrator, not the assistant
        return ticket, message

    async def test_student_writes_and_the_administrator_answers(self):
        ticket, message = await self.open_ticket()
        await self.reply_to(message, 'Thanks, fixed it!', user_id=ADMIN)
        [answer] = self.sent_to(42)[-1:]
        self.assertIn('Thanks, fixed it!', answer)
        self.assertIn(ticket, answer)
        self.assertTrue((await help_desk.load_ticket(ticket))['answered'])
        self.assertIn(ticket, self.last_text())  # "delivered" for the administrator

        # The student replies to the answer: a follow-up in the same ticket.
        await self.reply_to(answer, 'It works now', user_id=42)
        follow_up = self.sent_to(ADMIN)[-1]
        self.assertIn('It works now', follow_up)
        self.assertEqual(help_desk.ticket_in(follow_up), ticket)
        self.assertFalse((await help_desk.load_ticket(ticket))['answered'])
        self.ai.assert_not_awaited()

    async def test_reply_command_and_inbox(self):
        ticket, _ = await self.open_ticket()
        await self.text(f'/reply {ticket} We are on it', user_id=ADMIN)
        self.assertIn('We are on it', self.sent_to(42)[-1])
        await self.text('/admin', user_id=ADMIN)
        self.assertIn(ticket, self.last_text())
        await self.text('/admin')  # a student
        self.assertEqual(self.last_text(), help_desk.text('admin_only', 'en'))

    async def test_an_ordinary_message_still_reaches_the_assistant(self):
        await self.text('When is the exam week?')
        self.ai.assert_awaited_once()
        self.assertEqual(self.sent_to(ADMIN), [])

    async def test_cancel_and_no_administrator(self):
        await self.tap('help:write')
        await self.tap('help:cancel')
        await self.text('Just a question')
        self.assertEqual(self.sent_to(ADMIN), [])
        self.ai.assert_awaited_once()
        with patch.dict(os.environ, {'ADMIN_IDS': ''}):
            await self.tap('help:write')
        self.assertEqual(self.last_text(), help_desk.text('not_configured', 'en'))

    async def test_deep_link_opens_the_form(self):
        await self.text('/start help')
        self.assertEqual(self.last_text(), help_desk.text('prompt', 'en'))


class WebsiteHelpTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.env = patch.dict(os.environ, {'ADMIN_IDS': f'{ADMIN}, 7002', 'WEB_SESSION_SECRET': 'offline-test-session-encryption-key'})
        self.env.start()
        help_desk._rate.clear()
        self.sent = AsyncMock()
        self.api = patch.object(help_desk, '_send_via_api', new=self.sent)
        self.api.start()
        self.store = patch('bot_store.current', return_value=None)
        self.store.start()
        self.client = httpx.AsyncClient(transport=httpx.ASGITransport(app=main.app), base_url='https://hub.test')
        self.headers = {'X-SDU-Hub': '1', 'Origin': 'https://hub.test', 'X-Real-IP': '10.0.0.1'}

    async def asyncTearDown(self):
        await self.client.aclose()
        self.store.stop()
        self.api.stop()
        self.env.stop()

    async def post(self, **body):
        return await self.client.post('/api/me/help', headers=self.headers,
                                      json={'message': 'The canteen prices are old', 'contact': '@student', 'lang': 'ru', **body})

    async def test_message_reaches_every_administrator(self):
        response = await self.post(page='map')
        self.assertEqual(response.status_code, 200)
        data = response.json()
        self.assertEqual((data['status'], data['answer_in_telegram']), ('sent', False))
        self.assertEqual(sorted(call.args[0] for call in self.sent.call_args_list), [ADMIN, 7002])
        message = self.sent.call_args.args[1]
        self.assertIn(data['ticket'], message)
        self.assertIn('@student', message)
        self.assertIn('The canteen prices are old', message)
        self.assertEqual(response.headers['cache-control'], 'private, no-store')

    async def test_html_is_escaped(self):
        await self.post(message='<b>bold</b> & <script>x</script>')
        message = self.sent.call_args.args[1]
        self.assertNotIn('<script>', message)
        self.assertIn('&lt;script&gt;', message)

    async def test_rate_limit_and_same_origin(self):
        for _ in range(help_desk.RATE_LIMIT):
            self.assertEqual((await self.post()).status_code, 200)
        self.assertEqual((await self.post()).json()['detail'], 'too_many')
        response = await self.client.post('/api/me/help', json={'message': 'hello there'})
        self.assertEqual(response.status_code, 403)

    async def test_not_configured_and_undelivered(self):
        with patch.dict(os.environ, {'ADMIN_IDS': ''}):
            self.assertEqual((await self.post()).json()['detail'], 'help_not_configured')
        self.sent.side_effect = help_desk.HelpDeskError('down')
        self.assertEqual((await self.post()).status_code, 502)

    async def test_from_the_mini_app_the_answer_comes_in_the_bot(self):
        import web_accounts
        token = web_accounts._cipher().encrypt(b'{"account":"telegram","session":{"user_id":4242}}').decode()
        self.client.cookies.set('sdu_web_telegram', token, domain='hub.test', path='/api/me')
        data = (await self.post()).json()
        self.assertTrue(data['answer_in_telegram'])
        self.assertEqual((await help_desk.load_ticket(data['ticket']))['chat_id'], 4242)


if __name__ == '__main__':
    unittest.main()
