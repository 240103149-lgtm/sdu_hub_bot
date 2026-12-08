"""The unified AI assistant: tool calling, sign-in with automatic continuation,
conversation context, and both providers' request formats.

Offline: the model is a scripted stand-in (or a fake Gemini client / a fake
DeepSeek HTTP response); the portal and Moodle are test doubles.
"""
import os
os.environ.setdefault('GEMINI_API_KEY', 'offline-test-key')
os.environ.setdefault('GEMINI_MODEL', 'offline-test-model')
os.environ.setdefault('TELEGRAM_BOT_TOKEN', '123456:offline-test-token')

import copy
import json
import sys
import time
import unittest
from datetime import datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import httpx
from google.genai import errors

sys.path.insert(0, str(Path(__file__).parent))
from harness import BotHarness  # noqa: E402

import academic_calendar  # noqa: E402
import assistant  # noqa: E402
import core  # noqa: E402
import grade  # noqa: E402
import grade_bot  # noqa: E402
import moodle  # noqa: E402
import rooms  # noqa: E402
from assistant import Call, Reply  # noqa: E402


class ScriptedModel:
    """Stands in for Gemini / DeepSeek: replays scripted turns and records
    everything it was given, so tests can check what reached the model."""

    def __init__(self, *turns):
        self.turns = list(turns)
        self.chats = []    # {"system", "history", "question"} for every question
        self.results = []  # the tool results it received

    def new_chat(self, system, history, question):
        model = self
        model.chats.append({'system': system, 'history': list(history), 'question': question})

        class Chat:
            def ask(self, name, timeout):
                turn = model.turns.pop(0)
                if isinstance(turn, BaseException):
                    raise turn
                return turn

            def add_results(self, results):
                model.results.append(results)

            def add_facts(self, results):
                model.results.append(results)

        return Chat()

    def everything_seen(self):
        return json.dumps([self.chats, [[(c.name, d) for c, d in r] for r in self.results]],
                          ensure_ascii=False, default=str)


def call(name, **args):
    return Reply(text='', calls=[Call(id=f'call-{name}', name=name, args=args)])


def say(text):
    return Reply(text=text, calls=[])


class Toolbox:
    """A toolbox double for the conversation tests."""

    def __init__(self, **results):
        self.results, self.calls = results, []

    async def run(self, name, args, lang):
        self.calls.append((name, args, lang))
        return self.results[name]


# ------------------------------------------------------------ the loop ----


class ConversationTests(unittest.IsolatedAsyncioTestCase):
    async def ask(self, model, toolbox, question='What deadlines do I have?', history=(), lang='en'):
        with patch.object(assistant, 'new_chat', model.new_chat):
            return await assistant.run(question, list(history), lang, toolbox)

    async def test_plain_answer_keeps_the_us1_rules(self):
        model = ScriptedModel(say("I don't have this information, please contact the administration."))
        answer = await self.ask(model, Toolbox(), 'When does the canteen open?')
        self.assertTrue(answer.text.startswith("I don't have this information"))
        self.assertIn('ssc@sdu.edu.kz', answer.text)  # the fallback always comes with contacts
        self.assertEqual(answer.tools, [])

    async def test_tool_result_goes_back_to_the_model(self):
        toolbox = Toolbox(get_my_deadlines=assistant.ToolResult(
            {'deadlines': [{'course': 'CSS 206', 'title': 'Lab 3', 'due': '2026-11-03 23:59'}]},
            summary='[shown: Moodle deadlines, 1]'))
        model = ScriptedModel(call('get_my_deadlines'), say('Your nearest deadline is Lab 3 (CSS 206).'))
        answer = await self.ask(model, toolbox)
        self.assertEqual(answer.text, 'Your nearest deadline is Lab 3 (CSS 206).')
        self.assertEqual(answer.tools, ['get_my_deadlines'])
        self.assertEqual(answer.summaries, ['[shown: Moodle deadlines, 1]'])
        (sent,), = model.results
        self.assertEqual(sent[0].name, 'get_my_deadlines')
        self.assertEqual(sent[1]['deadlines'][0]['title'], 'Lab 3')

    async def test_sign_in_needed_stops_before_asking_the_model_again(self):
        model = ScriptedModel(call('get_my_grades'), say('never asked'))
        answer = await self.ask(model, Toolbox(get_my_grades=assistant.ToolResult({}, auth='portal')),
                                'Show me my grades')
        self.assertEqual(answer.auth, 'portal')
        self.assertEqual(answer.text, '')
        self.assertEqual(model.turns, [say('never asked')])  # the second turn was not used

    async def test_prompt_offers_tools_sources_and_never_asks_for_passwords(self):
        model = ScriptedModel(say('ok'))
        await self.ask(model, Toolbox(), 'Жатақханаға қалай өтініш беремін?', lang='en')
        prompt = model.chats[0]['system']
        self.assertIn('TOOLS: you can act', prompt)
        self.assertIn('NEVER ask for a password', prompt)
        self.assertNotIn('say to use /deadline', prompt)  # the website's command rule is replaced
        self.assertIn('OFFICIAL SOURCES', prompt)
        self.assertIn('"Дереккөз:"', prompt)  # the source label in the question's language
        self.assertIn('Student House (dormitory', prompt)  # the knowledge base is there

    async def test_follow_up_gets_the_earlier_turns(self):
        model = ScriptedModel(say('F101 and F104.'))
        history = [{'role': 'user', 'text': 'Free rooms now?'},
                   {'role': 'assistant', 'text': 'Here they are.\n[shown: 3 free rooms for Mo 10:30-11:20: F101, F104, G305]'}]
        await self.ask(model, Toolbox(), 'Which of them are in block F?', history)
        self.assertEqual(model.chats[0]['history'], [
            ('user', 'Free rooms now?'),
            ('assistant', 'Here they are.\n[shown: 3 free rooms for Mo 10:30-11:20: F101, F104, G305]'),
        ])

    async def test_slow_or_unreachable_model_is_a_connection_error(self):
        class Slow:
            def new_chat(self, *args):
                return SimpleNamespace(ask=lambda name, timeout: time.sleep(1.0))

        with patch.object(core, 'RESPONSE_BUDGET', 0.2), patch.object(assistant, 'new_chat', Slow().new_chat):
            started = time.monotonic()
            with self.assertRaises(core.AssistantError) as error:
                await assistant.run('Free rooms?', [], 'en', Toolbox())
        self.assertEqual(error.exception.key, 'connection')
        self.assertLess(time.monotonic() - started, 0.8)

        model = ScriptedModel(*[httpx.ConnectError('no route to host')] * 10)
        with patch.object(core, 'RESPONSE_BUDGET', 0.5), patch.object(core, 'RETRY_PAUSE', 0.01):
            with self.assertRaises(core.AssistantError) as error:
                await self.ask(model, Toolbox(), 'Free rooms?')
        self.assertEqual(error.exception.key, 'connection')

    async def test_an_overloaded_model_hands_over_to_the_next_at_once(self):
        """Gemini overloaded: the next model is asked straight away, not the same one
        again after a pause - within the 5 s budget the next one would never come."""
        asked = []

        class Chat:
            def ask(self, model, timeout):
                asked.append(model)
                if model == 'primary':
                    raise errors.ServerError(503, {'error': {'code': 503, 'message': 'overloaded', 'status': 'UNAVAILABLE'}})
                if model == 'gemini-2.5-flash-lite':  # a fallback model that no longer exists
                    raise errors.ClientError(404, {'error': {'code': 404, 'message': 'gone', 'status': 'NOT_FOUND'}})
                return say('Answer from the last resort.')

        with patch.object(core, 'AI_PROVIDER', 'gemini'), patch.object(core, 'MODEL', 'primary'), \
             patch.object(core, 'FALLBACK_MODEL', 'gemini-2.5-flash-lite'), \
             patch.object(assistant, 'new_chat', lambda *args: Chat()), patch('builtins.print'):
            answer = await assistant.run('What is GPA?', [], 'en', Toolbox())
        self.assertEqual(asked, ['primary', 'gemini-2.5-flash-lite', core.GEMINI_LAST_RESORT])
        self.assertIn('Answer from the last resort.', answer.text)

    def test_tool_calls_written_as_text(self):
        """Seen live: the model wrote <result name="get_my_grades">...</result> instead of calling it."""
        found = lambda text: [(c.name, c.args) for c in assistant.written_calls(text)]  # noqa: E731
        self.assertEqual(found('<result name="get_my_grades">All courses with final grades, semester and '
                               'cumulative GPA</result>'), [('get_my_grades', {})])
        self.assertEqual(found('<tool_call>{"name": "find_free_rooms", "arguments": {"start_time": "14:00"}}'
                               '</tool_call>'), [('find_free_rooms', {'start_time': '14:00'})])
        self.assertEqual(found("<function_call name='get_my_deadlines'/>"), [('get_my_deadlines', {})])
        self.assertEqual(found('GPA < 2.0 means academic probation.'), [])
        self.assertEqual(found('<result name="delete_everything">x</result>'), [])  # not one of our tools
        self.assertEqual(assistant.strip_written_calls('Here: <tool_call>{"name": "get_my_grades"}</tool_call>'), 'Here:')

    async def test_empty_and_too_long_questions(self):
        for question, key in (('  ', 'empty'), ('x' * 2001, 'too_long')):
            with self.assertRaises(core.AssistantError) as error:
                await self.ask(ScriptedModel(), Toolbox(), question)
            self.assertEqual(error.exception.key, key)

    async def test_own_classes_are_never_answered_from_memory(self):
        # The model "knew" the timetable without asking for it: its text is
        # dropped, the timetable is loaded and the model answers from it.
        toolbox = Toolbox(get_my_schedule=assistant.ToolResult(
            {'classes': [{'day': 'Tu', 'start': '10:30', 'course': 'CSS 206', 'room': 'F105'}]},
            summary='[shown: personal MySDU timetable or sign-in button]'))
        model = ScriptedModel(say('Ертең 09:00-де физика, G301 аудиториясында.'),
                              say('Ертең 10:30-да CSS 206, F105 аудиториясында.'))
        answer = await self.ask(model, toolbox, 'Ертең қандай сабағым бар?', lang='kk')
        self.assertEqual(answer.text, 'Ертең 10:30-да CSS 206, F105 аудиториясында.')
        self.assertEqual(answer.tools, ['get_my_schedule'])
        self.assertEqual([name for name, _, _ in toolbox.calls], ['get_my_schedule'])
        (sent,), = model.results
        self.assertEqual(sent[1]['classes'][0]['room'], 'F105')  # the model saw the real timetable
        self.assertNotIn('физика', answer.text)
        self.assertIn('ALWAYS call get_my_schedule', model.chats[0]['system'])

    async def test_where_a_room_is_is_never_guessed(self):
        # Live bot: "с1 бочка қайда" -> "C1 is in block C" (it is D113, block D),
        # with no find_room call and no card. The guess is dropped, the tool runs.
        toolbox = Toolbox(find_room=assistant.ToolResult(
            {'found': True, 'room': 'D113', 'block': 'D', 'floor': '1', 'barrel': 'C1', 'on_plan': True},
            summary='[shown: D113: block D, floor 1, a map button]'))
        model = ScriptedModel(say('С1 бочка С блогында орналасқан.'),
                              say('С1 бочка — D113, D блогы, 1-қабат.'))
        answer = await self.ask(model, toolbox, 'с1 бочка қайда', lang='kk')
        self.assertEqual(answer.text, 'С1 бочка — D113, D блогы, 1-қабат.')
        self.assertEqual(toolbox.calls[0][:2], ('find_room', {'room': 'C1'}))
        (sent,), = model.results
        self.assertEqual(sent[1]['room'], 'D113')  # the model saw the real room

        for question, room in (('с1 бочка', 'C1'), ('где находится д107', 'D107'), ('F205', 'F205'),
                               ('Which floor is D218 on?', 'D218')):
            self.assertEqual(assistant.asks_where_room(question), room, question)
        for question in ('D107-де сабақ қашан', 'Где столовая?', 'Where is the canteen?',
                         'What is in the D107 exam schedule this evening?'):
            self.assertIsNone(assistant.asks_where_room(question), question)

    async def test_own_classes_without_mysdu_ask_to_sign_in_instead_of_guessing(self):
        model = ScriptedModel(say('Your next class is Calculus at 9:00 in room A101.'), say('never asked'))
        answer = await self.ask(model, Toolbox(get_my_schedule=assistant.ToolResult({}, auth='portal')),
                                'When is my next class?')
        self.assertEqual(answer.auth, 'portal')
        self.assertEqual(answer.text, '')
        self.assertEqual(model.turns, [say('never asked')])

    async def test_a_schedule_the_model_loaded_itself_is_not_loaded_twice(self):
        toolbox = Toolbox(get_my_schedule=assistant.ToolResult({'classes': []}, summary='[shown: timetable]'))
        model = ScriptedModel(call('get_my_schedule'), say('You have no classes tomorrow.'))
        answer = await self.ask(model, toolbox, 'What classes do I have tomorrow?')
        self.assertEqual(answer.text, 'You have no classes tomorrow.')
        self.assertEqual(len(toolbox.calls), 1)

    async def test_other_questions_keep_the_models_answer(self):
        for question in ('When do classes begin in spring?', 'Сабақ кестесіне қалай тіркелемін?',
                         'Как настроить напоминания о парах?', 'Where is the canteen?'):
            model = ScriptedModel(say('Here is the answer.'))
            toolbox = Toolbox()
            answer = await self.ask(model, toolbox, question)
            self.assertEqual(toolbox.calls, [], question)
            self.assertIn('Here is the answer.', answer.text)

    async def test_the_model_knows_the_campus_time_for_free_rooms_now(self):
        # "Free rooms now?" used to make the model guess a time: the prompt had
        # only the date and told it to turn "now" into HH:MM.
        model = ScriptedModel(say('ok'))
        moment = datetime(2026, 12, 8, 14, 5, tzinfo=rooms.CAMPUS_TZ)
        with patch.object(assistant, '_now', return_value=moment):
            await self.ask(model, Toolbox(), 'Қазір бос аудитория бар ма?', lang='kk')
        prompt = model.chats[0]['system']
        self.assertIn('TIME NOW: 14:05 campus time (UTC+5), Tuesday 08.12.2026.', prompt)
        self.assertTrue(prompt.endswith('call find_free_rooms without start_time and end_time.'))
        self.assertIn('WITHOUT start_time and end_time', prompt)
        self.assertNotIn('turn "now"', prompt)
        # The rest of the prompt does not change during the day (the provider caches it).
        with patch.object(assistant, '_now', return_value=moment + timedelta(hours=3)):
            await self.ask(model := ScriptedModel(say('ok')), Toolbox(), 'Қазір бос аудитория бар ма?', lang='kk')
        later = model.chats[0]['system']
        self.assertEqual(later.split('TIME NOW:')[0], prompt.split('TIME NOW:')[0])

    def test_questions_about_the_students_own_classes(self):
        own = ('Ертең қандай сабағым бар?', 'Ертен кандай сабагым бар?', 'Келесі сабақ қай аудиторияда?',
               'Бүгін сабақ бар ма?', 'Менің кестемді көрсет', 'Дүйсенбіде қандай сабақтарым бар?',
               'Какие пары у меня завтра?', 'Когда следующая пара?', 'Покажи моё расписание',
               'Расписание на четверг', 'What classes do I have tomorrow?', 'When is my next class?',
               'Show my timetable', "What's today's schedule?", 'Do I have any lectures on Friday?')
        other = ('When do classes begin in spring?', 'Сабақ кестесі қашан шығады?',
                 'Сабақ кестесіне қалай тіркелемін?', 'Как зарегистрироваться на пары?',
                 'When is my final exam?', 'Емтихан кестесі қашан?', 'Turn on my class reminders',
                 'Как настроить напоминания о парах?', 'Where is the canteen?', 'Кестеменен танысу',
                 'Когда начинаются занятия в весеннем семестре?', 'Free rooms now?')
        for question in own:
            self.assertTrue(assistant.asks_for_own_timetable(question), question)
        for question in other:
            self.assertFalse(assistant.asks_for_own_timetable(question), question)


# ------------------------------------------------------- the providers ----


class ProviderFormatTests(unittest.TestCase):
    def test_website_chat_hands_over_to_the_next_model_at_once(self):
        asked = []

        def generate_content(model, contents, config):
            asked.append(model)
            if model == 'primary':
                raise errors.ServerError(503, {'error': {'code': 503, 'message': 'overloaded', 'status': 'UNAVAILABLE'}})
            return SimpleNamespace(text='ok')

        client = SimpleNamespace(models=SimpleNamespace(generate_content=generate_content))
        with patch.object(core, 'AI_PROVIDER', 'gemini'), patch.object(core, 'MODEL', 'primary'), \
             patch.object(core, 'FALLBACK_MODEL', None), patch.object(core, 'client', client), patch('builtins.print'):
            reply = core.ask_ai(['What is GPA?'], 'system prompt')
        # No GEMINI_FALLBACK_MODEL configured: the last resort still answers.
        self.assertEqual((asked, reply.text), (['primary', core.GEMINI_LAST_RESORT], 'ok'))

    def test_deepseek_tool_calling_request_and_reply(self):
        sent = []

        def post(url, headers, json, timeout):
            sent.append((url, headers, copy.deepcopy(json)))  # httpx serializes the body at once
            message = {'role': 'assistant', 'content': None, 'tool_calls': [
                {'id': 'call_1', 'type': 'function',
                 'function': {'name': 'find_free_rooms', 'arguments': '{"date": "2026-11-02", "start_time": "14:00"}'}},
                {'id': 'call_2', 'type': 'function', 'function': {'name': 'get_my_grades', 'arguments': '{broken'}},
            ]}
            return httpx.Response(200, json={'choices': [{'message': message, 'finish_reason': 'tool_calls'}]},
                                  request=httpx.Request('POST', url))

        chat = assistant.DeepSeekChat('SYSTEM', [('user', 'hi'), ('assistant', 'hello')], 'Free rooms tomorrow 14:00?')
        with patch.object(assistant.httpx, 'post', post):
            reply = chat.ask('deepseek-flash', 5)
        url, headers, body = sent[0]
        self.assertEqual(url, 'https://api.deepseek.com/chat/completions')
        self.assertTrue(headers['Authorization'].startswith('Bearer '))
        self.assertEqual(body['thinking'], {'type': 'disabled'})
        self.assertEqual([m['role'] for m in body['messages']], ['system', 'user', 'assistant', 'user'])
        self.assertEqual({t['function']['name'] for t in body['tools']}, {t.name for t in assistant.TOOLS})
        self.assertEqual(reply.calls[0], Call('call_1', 'find_free_rooms', {'date': '2026-11-02', 'start_time': '14:00'}))
        self.assertEqual(reply.calls[1].args, {})  # invalid JSON from the model: no arguments

        chat.add_results([(reply.calls[0], {'free_count': 2})])
        self.assertEqual(chat.messages[-2]['role'], 'assistant')
        self.assertEqual(chat.messages[-2]['tool_calls'][0]['id'], 'call_1')
        self.assertEqual(chat.messages[-1], {'role': 'tool', 'tool_call_id': 'call_1', 'content': '{"free_count": 2}'})

    def test_gemini_function_calling_keeps_the_model_turn(self):
        from google.genai import types

        content = types.Content(role='model', parts=[
            types.Part(function_call=types.FunctionCall(id='fc-1', name='get_my_deadlines', args={}),
                       thought_signature=b'signature'),
        ])
        response = SimpleNamespace(candidates=[SimpleNamespace(content=content)])
        received = []

        def generate_content(model, contents, config):
            received.append((model, list(contents), config))
            return response

        client = SimpleNamespace(models=SimpleNamespace(generate_content=generate_content))
        with patch.object(core, 'client', client):
            chat = assistant.GeminiChat('SYSTEM', [('assistant', 'earlier answer')], 'What deadlines do I have?')
            reply = chat.ask('gemini-test', 5)
        self.assertEqual(reply.calls, [Call('fc-1', 'get_my_deadlines', {})])
        model, contents, config = received[0]
        self.assertEqual([c.role for c in contents], ['model', 'user'])
        self.assertTrue(config.automatic_function_calling.disable)
        names = {d.name for d in config.tools[0].function_declarations}
        self.assertEqual(names, {t.name for t in assistant.TOOLS})
        self.assertIs(chat.contents[-1], content)  # sent back as it came, with its signature

        chat.add_results([(reply.calls[0], {'deadlines': []})])
        answer = chat.contents[-1]
        self.assertEqual(answer.role, 'user')
        self.assertEqual(answer.parts[0].function_response.name, 'get_my_deadlines')
        self.assertEqual(answer.parts[0].function_response.id, 'fc-1')
        self.assertEqual(answer.parts[0].function_response.response, {'result': {'deadlines': []}})


# -------------------------------------------- the assistant in the bot ----


class FakePortal:
    """grade.PortalLogin stand-in: any password works, no 2FA code."""

    def __init__(self, *args, **kwargs):
        pass

    async def submit_credentials(self, student_id, password):
        return False

    def cookies(self):
        return {'session': 'cookie'}

    async def close(self):
        pass


def transcript():
    return [grade.Semester('2026 - 2027. 1', courses=[
        grade.Course('CSS 217', 'Software Architecture', '3', '5', '91', 'A-', '3.67', ''),
    ], ects='5', spa='3.67', gpa='3.50')]


def two_semesters():
    """Discrete Mathematics failed, then retaken; Calculus I and II; one course in progress."""
    return [
        grade.Semester('2025 - 2026. 1', courses=[
            grade.Course('MAT 151', 'Calculus I', '3', '6', '78', 'C+', '2.33', ''),
            grade.Course('MAT 156', 'Discrete Mathematics', '3', '6', '45', 'F', '0', ''),
        ], ects='12', spa='1.17', gpa='1.17'),
        grade.Semester('2025 - 2026. 2', courses=[
            grade.Course('MAT 152', 'Calculus II', '3', '6', '88', 'B+', '3.33', ''),
            grade.Course('MAT 156', 'Discrete Mathematics', '3', '6', '91', 'A-', '3.67', ''),
            grade.Course('CSS 217', 'Software Architecture', '3', '5', '', '', '', ''),
        ], ects='17', spa='3.50', gpa='2.40'),
    ]


class CourseMatchTests(unittest.TestCase):
    """grade.match_courses: which transcript courses "my grade in ..." means."""

    def codes(self, query):
        return [(s.title[-1], c.code) for s, c in grade.match_courses(two_semesters(), query)]

    def test_code_in_any_spelling(self):
        self.assertEqual(self.codes('MAT 152'), [('2', 'MAT 152')])
        self.assertEqual(self.codes('mat152'), [('2', 'MAT 152')])
        self.assertEqual(self.codes('my grade for CSS-217?'), [('2', 'CSS 217')])

    def test_name_words_and_every_attempt(self):
        self.assertEqual(self.codes('Discrete Mathematics'), [('1', 'MAT 156'), ('2', 'MAT 156')])
        self.assertEqual(self.codes('discrete math'), [('1', 'MAT 156'), ('2', 'MAT 156')])
        self.assertEqual(self.codes('software architecture'), [('2', 'CSS 217')])

    def test_numbers_are_exact_and_roman_numbers_are_numbers(self):
        self.assertEqual(self.codes('Calculus'), [('1', 'MAT 151'), ('2', 'MAT 152')])
        self.assertEqual(self.codes('Calculus 2'), [('2', 'MAT 152')])
        self.assertEqual(self.codes('Calculus II'), [('2', 'MAT 152')])
        self.assertEqual(self.codes('calculus 1'), [('1', 'MAT 151')])

    def test_nicknames_and_other_courses_match_nothing(self):
        # The AI turns "дискретка" into "Discrete Mathematics" before it asks.
        self.assertEqual(self.codes('дискретка'), [])
        self.assertEqual(self.codes('Organic Chemistry'), [])
        self.assertEqual(self.codes(''), [])
        self.assertEqual(self.codes('of'), [])


def next_monday():
    day = datetime.now(rooms.CAMPUS_TZ).date() + timedelta(days=1)
    while day.weekday() != 0:
        day += timedelta(days=1)
    return day


class AssistantBotTests(BotHarness):
    async def asyncSetUp(self):
        await super().asyncSetUp()
        self.ai_patcher.stop()  # the real assistant.run, with a scripted model
        self.patches.remove(self.ai_patcher)
        self.model = ScriptedModel()
        model = patch.object(assistant, 'new_chat', self.model.new_chat)
        self.patches.append(model)
        model.start()

    def script(self, *turns):
        self.model.turns += list(turns)

    def all_sent(self):
        return '\n'.join(self.sent_texts())

    def message_with(self, text_part):
        return next(c.kwargs['text'] for c in reversed(self.send.call_args_list)
                    if text_part in c.kwargs.get('text', ''))

    def buttons_of(self, text_part):
        for c in reversed(self.send.call_args_list):
            if text_part in c.kwargs.get('text', ''):
                markup = c.kwargs.get('reply_markup')
                return [[b.callback_data or b.url for b in row] for row in markup.inline_keyboard] if markup else []
        self.fail(f'no message with {text_part!r}')

    async def test_grades_sign_in_then_the_question_is_answered_by_itself(self):
        self.script(call('get_my_grades'))
        await self.text('Show me my grades')
        self.assertIn('university portal (my.sdu.edu.kz) account', self.last_text())
        self.assertEqual(self.last_buttons(), [[('🔐 Sign in', 'auth:portal'), ('✖️ Not now', 'auth:later')]])
        self.assertEqual(self.app.user_data[42]['pending_ask']['text'], 'Show me my grades')

        await self.tap('auth:portal')
        self.assertIn('student number', self.last_edit())
        await self.text('240103149')
        self.script(call('get_my_grades'), say('Your cumulative GPA is 3.50.'))
        with patch.object(grade_bot.grade, 'PortalLogin', FakePortal), \
             patch.object(grade_bot.grade, 'fetch_transcript', new=AsyncMock(return_value=transcript())):
            await self.text('secret-password')

        sent = self.all_sent()
        self.assertIn('✅ Now, your question: «Show me my grades»', sent)
        self.assertIn('Your cumulative GPA is 3.50.', sent)
        self.assertIn('<b>CSS 217</b> | Software Architecture | 5 ECTS | <b>A-</b>', sent)  # the /grade card
        self.assertEqual(self.app.user_data[42]['portal']['student_id'], '240103149')
        self.assertNotIn('pending_ask', self.app.user_data[42])
        self.assertTrue(self.delete.await_count >= 1)  # the password message was deleted
        self.assertNotIn('secret-password', self.model.everything_seen())  # never reached the AI
        self.assertNotIn('secret-password', repr(dict(self.app.user_data[42])))
        self.assertEqual([chat['question'] for chat in self.model.chats], ['Show me my grades'] * 2)

    async def test_typed_yes_starts_the_sign_in_and_typed_no_declines(self):
        self.script(call('get_my_grades'))
        await self.text('Show me my grades')
        await self.text('иә')  # instead of tapping [🔐 Sign in]
        self.assertIn('student number', self.last_text())
        await self.text('240103149')
        self.script(call('get_my_grades'), say('Your cumulative GPA is 3.50.'))
        with patch.object(grade_bot.grade, 'PortalLogin', FakePortal), \
             patch.object(grade_bot.grade, 'fetch_transcript', new=AsyncMock(return_value=transcript())):
            await self.text('ok')  # a password that looks like "yes" is still the password
        self.assertIn('Your cumulative GPA is 3.50.', self.all_sent())
        self.assertNotIn('ok', [chat['question'] for chat in self.model.chats])
        self.app.user_data[42].pop('portal')
        self.script(call('get_my_grades'))
        await self.text('Show me my grades')
        chats = len(self.model.chats)
        await self.text('жоқ')
        self.assertNotIn('pending_ask', self.app.user_data[42])
        self.assertNotIn('login_flow', self.app.user_data[42])
        self.assertEqual(len(self.model.chats), chats)  # not sent to the AI

    async def test_deadlines_sign_in_to_moodle_then_answered_once(self):
        self.script(call('get_my_deadlines'))
        await self.text('What deadlines do I have?')
        self.assertIn('Moodle (moodle.sdu.edu.kz) account', self.last_text())
        await self.tap('auth:moodle')
        self.assertIn('Moodle', self.last_edit())
        await self.text('240103092')
        due = int(time.time()) + 86400
        items = [moodle.Deadline(course='CSS 206', title='Lab 3', due=due, url='https://moodle.sdu.edu.kz/mod/assign/view.php?id=1')]
        fetch = AsyncMock(return_value=items)
        self.script(call('get_my_deadlines'), say('Your nearest deadline is Lab 3 (CSS 206), tomorrow.'))
        with patch.object(moodle, 'login', new=AsyncMock(return_value={'mode': 'token', 'token': 't'})), \
             patch.object(moodle, 'fetch_deadlines', new=fetch):
            await self.text('moodle-password')
        sent = self.all_sent()
        self.assertIn('Your nearest deadline is Lab 3 (CSS 206), tomorrow.', sent)
        self.assertIn('Lab 3</a>', sent)  # the /deadline card, with the link
        fetch.assert_awaited_once()  # the list is not sent twice after the sign-in
        self.assertNotIn('moodle-password', self.model.everything_seen())
        deadlines = self.model.results[-1][0][1]['deadlines']
        self.assertEqual((deadlines[0]['course'], deadlines[0]['title'], deadlines[0]['overdue']), ('CSS 206', 'Lab 3', False))

    async def test_not_now_forgets_the_question(self):
        self.script(call('get_my_deadlines'))
        await self.text('What deadlines do I have?')
        await self.tap('auth:later')
        self.assertEqual(self.last_edit(), 'Okay. Ask me again whenever you like.')
        self.assertNotIn('pending_ask', self.app.user_data[42])

    async def test_free_rooms_from_plain_words_and_a_follow_up(self):
        monday = next_monday()
        self.script(call('find_free_rooms', date=monday.isoformat(), start_time='14:00', end_time='16:00'),
                    say('Many rooms are free then, for example F101.'))
        await self.text('Are there any free classrooms next Monday from 14 to 16?')
        sent = self.all_sent()
        self.assertIn('Many rooms are free then, for example F101.', sent)
        self.assertIn(f'{monday:%d.%m.%Y}, 14:00–16:00', sent)  # the /rooms interval card
        self.assertIn('Available according to schedule', sent)
        data = self.model.results[-1][0][1]
        self.assertGreater(data['free_count'], 0)
        self.assertEqual(data['free_count'], len(rooms.free_rooms_between('Mo', 14 * 60, 16 * 60)))
        remembered = self.app.user_data[42]['history'][-1]['text']
        self.assertIn('[shown:', remembered)

        self.script(say('F101, F102 and F103 are in block F.'))
        await self.text('Which of them are in block F?')
        self.assertIn('[shown:', self.model.chats[-1]['history'][-1][1])  # the follow-up sees the card
        self.assertEqual(self.last_text(), 'F101, F102 and F103 are in block F.')

    async def test_where_a_room_is_with_a_map_button(self):
        self.script(call('find_room', room='Д107'), say('D107 is in block D, on the first floor.'))
        await self.text('Where is D107?')
        self.assertIn('D107 is in block D, on the first floor.', self.all_sent())
        card = self.message_with('📍')
        self.assertIn('D107', card)
        self.assertIn('Block D, Floor 1', card)
        self.assertEqual(self.buttons_of('📍'), [['https://sdu-hub-bot.vercel.app/?view=map&room=D107']])
        data = self.model.results[-1][0][1]
        self.assertEqual((data['block'], data['floor'], data['on_plan']), ('D', '1', True))
        self.assertIn('[shown: D107: block D, floor 1', self.app.user_data[42]['history'][-1]['text'])

        self.script(call('find_room', room='бочка А2'), say('It is the barrel A2.'))
        await self.text('Бочка А2 қай қабатта?')
        self.assertIn('D218', self.message_with('📍'))
        self.assertEqual(self.model.results[-1][0][1]['barrel'], 'A2')

        self.script(call('find_room', room='Z999'), say('There is no such room.'))
        await self.text('Where is Z999?')
        self.assertFalse(self.model.results[-1][0][1]['found'])
        self.assertIn('Nothing found', self.all_sent())
        self.assertIn('room', self.app.user_data[42]['history'][-1]['text'])

    async def test_events_guide_and_documents_cards(self):
        self.script(call('get_campus_events', from_date='2026-09-01', to_date='2026-10-31'),
                    say('These events took place in September and October.'))
        await self.text('Which campus events were in September and October?')
        self.assertIn('These events took place', self.all_sent())
        self.assertTrue(any(str(b).startswith('ev:') for row in self.buttons_of('Campus events') for b in row))

        self.script(call('get_registration_guide'), say('Here is the guide.'))
        await self.text('How do I register for courses?')
        self.assertIn('How to create your schedule', self.last_text())  # a short guide, not the whole file
        buttons = [b for row in self.last_buttons() for _, b in row]
        self.assertEqual(buttons, ['guide:file', 'https://my.sdu.edu.kz/'])

        self.script(call('get_required_documents', track='grant'), say('Here is the official list.'))
        await self.text('What documents do I need to submit?')
        card = self.last_text()
        self.assertIn('UNT certificate', card)
        self.assertIn('https://sdu.edu.kz/en/admission-3-2/', card)
        self.assertEqual(self.last_buttons(), [[('📄 Submit documents', 'menu:documents')]])

    async def test_canteen_total_is_a_bill_from_the_code(self):
        self.script(call('canteen_order_total', items=[{'name': 'Beef shawarma', 'quantity': 2}, {'name': 'Ayran'}]),
                    say('Here is your bill.'))
        await self.text('2 сиыр етімен шаурма мен айран қанша болады?')
        self.assertIn('Барлығы: 3 330 ₸', self.all_sent())  # 2 × 1 490 + 350, added up in code
        call_, data = self.model.results[-1][-1]  # what the model reads back
        self.assertEqual((call_.name, data['total_tenge']), ('canteen_order_total', 3330))

    async def test_personal_data_is_not_shown_in_a_group(self):
        self.app.user_data[-100]['lang'] = 'en'
        self.app.user_data[-100]['portal'] = {'student_id': '240103149', 'cookies': {}}
        fetch = AsyncMock(return_value=transcript())
        self.script(call('get_my_grades'), say('I can show grades only in a private chat.'))
        with patch.object(grade_bot.grade, 'fetch_transcript', new=fetch):
            await self.text('Show me my grades', user_id=-100, chat_type='group')
        fetch.assert_not_awaited()
        self.assertIn('only in a private chat with the bot', self.all_sent())
        self.assertNotIn('pending_ask', self.app.user_data[-100])

    async def test_asking_to_log_in_opens_the_sign_in(self):
        self.script(call('sign_in', account='moodle'))
        await self.text('Log me in to Moodle')
        self.assertIn('Sign in to Moodle (moodle.sdu.edu.kz)', self.last_text())
        self.assertEqual(self.last_buttons()[0][0], ('🔐 Sign in', 'auth:moodle'))
        self.assertNotIn('pending_ask', self.app.user_data[42])  # nothing to answer afterwards

    async def test_connection_error_is_reported(self):
        self.script(*[httpx.ConnectError('down')] * 10)
        with patch.object(core, 'RESPONSE_BUDGET', 0.3), patch.object(core, 'RETRY_PAUSE', 0.01):
            await self.text('What is GPA?')
        self.assertTrue(self.last_text().startswith('Connection error'))

    async def test_grade_command_shows_grades_right_after_sign_in(self):
        await self.text('/grade')
        await self.tap('grade:register')
        await self.text('240103149')
        with patch.object(grade_bot.grade, 'PortalLogin', FakePortal), \
             patch.object(grade_bot.grade, 'fetch_transcript', new=AsyncMock(return_value=transcript())):
            await self.text('secret-password')
        self.assertIn('✅', self.last_edit())  # "linked"
        self.assertIn('<b>CSS 217</b>', self.last_text())  # ...and the grades, without /grade again
        self.assertEqual(self.model.chats, [])  # commands do not go through the AI

    def sign_in_with(self, semesters):
        self.app.user_data[42]['portal'] = {'student_id': '240103149', 'cookies': {}}
        fetch = patch.object(grade_bot.grade, 'fetch_transcript', new=AsyncMock(return_value=semesters))
        self.patches.append(fetch)
        fetch.start()

    async def test_one_course_grade_is_shown_alone(self):
        self.sign_in_with(two_semesters())
        self.script(call('get_my_grades', course='Discrete Mathematics'),
                    say('You got F in the first attempt and A- after retaking it.'))
        await self.text('What did I get in discrete math?')
        self.assertEqual(self.message_with('📘'), (
            '📘 <b>MAT 156</b> · Discrete Mathematics\n🗓 2025–2026, Semester 1 · 6 ECTS\nScore 45 · <b>F</b> · 0\n\n'
            '📘 <b>MAT 156</b> · Discrete Mathematics\n🗓 2025–2026, Semester 2 · 6 ECTS\nScore 91 · <b>A-</b> · 3.67'))
        self.assertEqual(self.buttons_of('📘'), [['gr:now']])
        self.assertIn('You got F in the first attempt and A- after retaking it.', self.all_sent())
        seen = self.model.results[-1][0][1]
        self.assertEqual(seen['asked_course'], 'Discrete Mathematics')
        self.assertEqual(seen['matching_courses'], ['2025 - 2026. 1: MAT 156 Discrete Mathematics F',
                                                    '2025 - 2026. 2: MAT 156 Discrete Mathematics A-'])
        self.assertIn('[shown: the grade for MAT 156', self.app.user_data[42]['history'][-1]['text'])

        await self.tap('gr:now')  # "All grades": the usual /grade page, latest semester
        self.assertIn('<b>CSS 217</b> | Software Architecture | 5 ECTS | <i>Not published</i>', self.last_edit())

    async def test_course_in_progress_is_not_a_zero(self):
        self.sign_in_with(two_semesters())
        self.script(call('get_my_grades', course='CSS 217'), say('Software Architecture has no final grade yet.'))
        await self.text('What is my grade in CSS 217?')
        self.assertIn('📘 <b>CSS 217</b> · Software Architecture\n🗓 2025–2026, Semester 2 · 5 ECTS\n<i>Not published</i>',
                      self.all_sent())
        self.assertIn('attestation', self.model.results[-1][0][1]['not_published_means'])

    async def test_unknown_course_shows_the_latest_semester(self):
        self.sign_in_with(two_semesters())
        self.script(call('get_my_grades', course='Organic Chemistry'),
                    say('I could not find Organic Chemistry on your transcript.'))
        await self.text('My grade in organic chemistry?')
        self.assertIn('📊 <b>2025–2026, Semester 2</b>  (2/2)', self.all_sent())
        self.assertTrue(self.model.results[-1][0][1]['matching_courses'].startswith('none:'))

    async def test_a_tool_call_written_as_text_still_runs(self):
        written = say('<result name="get_my_grades">All courses with final grades, semester and cumulative GPA</result>')
        self.script(written)
        await self.text('Бағамды көргім келеді')  # not signed in: the sign-in comes first, as for a real call
        self.assertIn('университет порталындағы (my.sdu.edu.kz) аккаунтыңыз керек', self.last_text())
        self.assertEqual(self.last_buttons()[0][0][1], 'auth:portal')
        self.assertEqual(self.app.user_data[42]['pending_ask']['text'], 'Бағамды көргім келеді')

        self.app.user_data[42].pop('pending_ask')
        self.sign_in_with(transcript())
        self.script(written)
        await self.text('Бағамды көргім келеді')
        sent = self.all_sent()
        self.assertIn('<b>CSS 217</b> | Software Architecture | 5 ECTS | <b>A-</b>', sent)  # the grades card
        self.assertNotIn('<result', sent)  # the markup never reaches the student
        self.assertEqual(len(self.model.chats), 2)  # one model turn each time: the card is the answer

    # ------------------------------------------------- US13 academic calendar ----

    def window_around_now(self, title='Late withdrawal'):
        now = datetime.now(rooms.CAMPUS_TZ).replace(tzinfo=None, second=0, microsecond=0)
        start, end = now - timedelta(days=10), now + timedelta(days=10)
        return academic_calendar.Event(title, start, end, 'OPENED'), f'{start:%d.%m.%Y %H:%M} – {end:%d.%m.%Y %H:%M}'

    async def test_calendar_question_shows_the_portals_system_calendar(self):
        self.app.user_data[42]['portal'] = {'student_id': '240103149', 'cookies': {}}
        event, span = self.window_around_now()
        calendar = academic_calendar.Calendar('2026 - 2027 Fall', [event])
        self.script(call('get_academic_calendar'), say('Late withdrawal is open for 10 more days.'))
        with patch.object(academic_calendar, 'fetch_calendar', new=AsyncMock(return_value=calendar)):
            await self.text('When does withdrawal end?')
        self.assertIn('THIS STUDENT IS SIGNED IN TO THE PORTAL', self.model.chats[-1]['system'])
        self.assertIn('Late withdrawal is open for 10 more days.', self.all_sent())
        self.assertIn(f'🟢 <b>Late withdrawal</b>: {span} · open now', self.message_with('🗓'))
        seen = self.model.results[-1][0][1]
        self.assertEqual((seen['term'], seen['events'][0]['now']), ('2026 - 2027 Fall', 'open'))
        self.assertIn('a date alone means to the end of that day', seen['meaning'])
        self.assertIn('[shown: System Calendar, 2026 - 2027 Fall: Late withdrawal', self.app.user_data[42]['history'][-1]['text'])

    async def test_calendar_question_never_asks_for_a_sign_in(self):
        fetch = AsyncMock()
        self.script(call('get_academic_calendar'), say('Late withdrawal ends on 11.12.2026.'))
        with patch.object(academic_calendar, 'fetch_calendar', new=fetch):
            await self.text('Уиздроул қашан бітеді')  # the question from the live bot, which asked for Moodle
        fetch.assert_not_awaited()
        self.assertNotIn('SIGNED IN TO THE PORTAL', self.model.chats[-1]['system'])
        self.assertEqual(self.last_text(), 'Late withdrawal ends on 11.12.2026.')
        self.assertEqual(self.model.results[-1][0][1]['source'], 'knowledge base')
        self.assertNotIn('pending_ask', self.app.user_data[42])

        self.app.user_data[42]['portal'] = {'student_id': '240103149', 'cookies': {}}
        self.script(call('get_academic_calendar'), say('Late withdrawal ends on 11.12.2026.'))
        expired = AsyncMock(side_effect=grade.PortalError('session_expired'))
        with patch.object(academic_calendar, 'fetch_calendar', new=expired):
            await self.text('When does withdrawal end?')
        self.assertEqual(self.model.results[-1][0][1]['source'], 'knowledge base')  # not a sign-in either
        self.assertNotIn('portal', self.app.user_data[42])  # the dead session is forgotten
        self.assertNotIn('pending_ask', self.app.user_data[42])

    def test_calendar_dates_are_not_moodle_deadlines(self):
        tools = {tool.name: tool.description for tool in assistant.TOOLS}
        self.assertIn('Never ask for a sign-in', tools['get_academic_calendar'])
        self.assertIn('NOT university dates', tools['get_my_deadlines'])
        self.assertIn('Never use get_my_deadlines for them', assistant.SERVICES_RULE)


if __name__ == '__main__':
    unittest.main()


class NoteTests(unittest.TestCase):
    def test_copied_shown_notes_are_removed_from_the_reply(self):
        import assistant
        text = 'Дереккөз: https://sdu.edu.kz/en/admission-3-2/\n[shown: the grant track document submission and missing documents]'
        self.assertEqual(assistant.strip_notes(text), 'Дереккөз: https://sdu.edu.kz/en/admission-3-2/')


class CanteenTests(unittest.TestCase):
    def test_canteen_prices_are_in_the_knowledge_base(self):
        prompt, _ = core.system_prompt('Асханада шай қанша тұрады?', 'kk')
        for line in ['| 1 990 ₸ |', '| MacTea (instant tea) | MacTea (ерігіш шай) | MacTea (растворимый чай) | 150 ₸ |', '| Corn hot dog | Жүгерілі хот-дог | Хот-дог кукурузный | 1 100 ₸ |']:
            self.assertIn(line, prompt)
        self.assertIn('Do not invent a price', prompt)

    def test_canteen_card_has_every_section_and_fits_one_message(self):
        import canteen
        import telegram_bot
        places = canteen.load_places()
        self.assertEqual([[names[0] for names, _ in sections] for _, sections in places], [
            ['Combos', 'Hot food', 'Baked goods', 'Desserts', 'Drinks', 'Extras'],
            ['Pizza', 'Pide', 'Doner', 'Burgers, hot dogs, toasts', 'Snacks', 'Combos', 'Drinks'],
        ])
        rows = [row for section in canteen.load_menu() for row in section[1]]
        self.assertTrue(all(row[3].endswith('₸') for row in rows))
        self.assertEqual(len({row[0] for row in rows}), len(rows))  # English names are unique: the bill can find them
        for lang in ['kk', 'ru', 'en']:
            cards = canteen.render_places(lang)
            self.assertEqual(len(cards), 2)  # one message per counter
            self.assertTrue(all(len(telegram_bot.render_chunks(card)) == 1 for card in cards))
        self.assertIn('• Тауықпен пиде — **1 590 ₸**', canteen.render_places('kk')[1])
        self.assertNotIn('Тауық етімен пиде', canteen.render_places('kk')[0])  # the large pide is only at Belka Food
        self.assertIn('• Сиыр етімен шаурма + Coca-Cola — **1 690 ₸**', canteen.render('kk'))


class CanteenOrderTests(unittest.TestCase):
    def test_the_code_adds_up_the_order(self):
        import canteen
        order = canteen.order_total([
            {'name': 'Chicken shawarma', 'quantity': 2},
            {'name': 'айран'},                       # any language, no quantity: 1
            {'name': 'Combo 2'},                     # the start of a long name
            {'name': 'Шанышқы', 'quantity': '3'},
            {'name': 'chiken shawarma'},             # a typo: the same dish, one line
            {'name': 'Pizza'},                       # not in the menu: not counted
        ])
        self.assertEqual([(line.names[0], line.quantity) for line in order.lines],
                         [('Chicken shawarma', 3), ('Ayran', 1),
                          ('Combo 2: chicken doner + cola 0.5 L + fries', 1), ('Fork', 3)])
        self.assertEqual(order.total, 3 * 1390 + 350 + 2790 + 3 * 20)
        self.assertEqual(order.unknown, ['Pizza'])
        card = canteen.render_order(order, 'kk')
        self.assertIn('Барлығы: 7 370 ₸', card)
        self.assertIn('Pizza', card)

    def test_an_unclear_name_is_never_guessed(self):
        import canteen
        order = canteen.order_total([{'name': 'шаурма'}, {'name': 'Chicken shawarma', 'quantity': 999}])
        self.assertEqual(order.unknown, ['шаурма'])  # chicken, beef or mixed? not chosen by the code
        self.assertEqual(order.lines[0].quantity, canteen.MAX_QUANTITY)

    def test_the_two_counters_are_never_mixed_up_in_a_bill(self):
        import canteen
        order = canteen.order_total([{'name': 'Small pide'}, {'name': 'Chicken pide'},
                                     {'name': 'Pizza Pepperoni'}, {'name': 'Coca-Cola 1 L'},
                                     {'name': 'Coca-Cola or another soft drink, 0.5 L'}])
        self.assertEqual([line.price for line in order.lines], [460, 1590, 3290, 690, 450])
        self.assertEqual(order.total, 6480)
