"""US8 document check: offline tests (no Telegram, portal or AI calls).

The bot only shows whether each file meets the conditions of the official
list; students take the originals to the Admissions Office themselves, so
nothing is submitted or forwarded to staff:
  - every required document meets the conditions -> "🎉 ... Take the originals ..."
  - another document, a missing condition (the transcript, the physician's
    report), an unclear file or a wrong format -> what to fix
  - only the result is stored, never the file
"""
import os
os.environ.setdefault('GEMINI_API_KEY', 'offline-test-key')
os.environ.setdefault('GEMINI_MODEL', 'offline-test-model')
os.environ.setdefault('TELEGRAM_BOT_TOKEN', '123456:offline-test-token')

import contextlib
import json
import sqlite3
from datetime import datetime, timezone
from pathlib import Path
import sys
import tempfile
import time
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import httpx
from google.genai import errors
from telegram import Chat, Message, Update, User
from telegram.ext import ExtBot

import assistant
import bot_store
import core
import doc_check
import documents
import documents_bot
import deadline_bot
import grade_bot
import telegram_bot

GRANT_REQUIRED = ['application_form', 'school_certificate', 'unt_certificate', 'medical_075',
                  'fluorography', 'vaccination_063', 'photo_3x4', 'student_fee_receipt', 'grant_certificate']


class CatalogTests(unittest.TestCase):
    def test_official_checklist_loads_for_both_tracks(self):
        catalog = documents.load_catalog()
        self.assertEqual(catalog.source, 'https://sdu.edu.kz/en/admission-3-2/')
        self.assertEqual([d.id for d in catalog.required('grant')], GRANT_REQUIRED)
        paid = [d.id for d in catalog.required('paid')]
        self.assertIn('tuition_receipt', paid)
        self.assertNotIn('grant_certificate', paid)
        self.assertEqual(len(paid), 9)
        optional = [d.id for d in catalog.for_track('paid') if not d.required]
        self.assertEqual(optional, ['english_certificate', 'pedagogical_exam', 'interview_protocol', 'military_id'])
        self.assertEqual(catalog.get('photo_3x4').formats, ('jpg', 'png'))
        for doc in catalog.documents:
            for lang in ('kk', 'ru', 'en'):
                self.assertTrue(doc.names.get(lang) and doc.shorts.get(lang), (doc.id, lang))
                if not doc.required:
                    self.assertTrue(doc.when.get(lang), (doc.id, lang))

    def test_malformed_checklist_is_refused(self):
        base = {'tracks': [{'id': 'grant', 'name': {'en': 'Grant'}}],
                'documents': [{'id': 'x', 'tracks': ['grant'], 'formats': ['pdf'], 'name': {'en': 'X'}}]}
        documents.parse_catalog(base)
        for broken in (
            {**base, 'documents': [{**base['documents'][0], 'formats': ['docx']}]},
            {**base, 'documents': [{**base['documents'][0], 'tracks': ['other']}]},
            {**base, 'documents': base['documents'] * 2},
            {**base, 'documents': [{**base['documents'][0], 'id': 'Bad Id!'}]},
        ):
            with self.assertRaises(ValueError):
                documents.parse_catalog(broken)
        with patch.object(documents, 'CATALOG_FILE', Path(tempfile.gettempdir()) / 'no-such-file.json'):
            with self.assertRaises(documents.CatalogError):
                documents.load_catalog()

    def test_conditions_and_notes_come_from_the_official_page(self):
        catalog = documents.load_catalog()
        conditions = {doc.id: [c.id for c in doc.conditions] for doc in catalog.documents if doc.conditions}
        self.assertEqual(conditions, {'school_certificate': ['transcript'], 'fluorography': ['report'],
                                      'english_certificate': ['level']})
        for doc in catalog.documents:
            for cond in doc.conditions:
                for lang in ('kk', 'ru', 'en'):
                    self.assertTrue(cond.fails.get(lang), (doc.id, cond.id, lang))
        self.assertIn('6', catalog.get('photo_3x4').note('en'))
        self.assertEqual(catalog.get('unt_certificate').note('en'), '')
        base = {'tracks': [{'id': 'grant', 'name': {'en': 'Grant'}}],
                'documents': [{'id': 'x', 'tracks': ['grant'], 'formats': ['pdf'], 'name': {'en': 'X'}}]}
        good = {'id': 'part', 'check': 'Is the part there?', 'fail': {'en': 'the part is missing'}}
        documents.parse_catalog({**base, 'documents': [{**base['documents'][0], 'conditions': [good]}]})
        for broken in ([good, good], [{**good, 'check': ' '}], [{**good, 'fail': {'kk': 'жоқ'}}], [{**good, 'id': 'Bad!'}]):
            with self.assertRaises(ValueError):
                documents.parse_catalog({**base, 'documents': [{**base['documents'][0], 'conditions': broken}]})


class ValidationTests(unittest.TestCase):
    def test_file_format_needs_matching_extension_and_mime(self):
        cases = [
            ('scan.pdf', 'application/pdf', 'pdf'),
            ('Photo.JPEG', 'image/jpeg', 'jpg'),
            ('photo.png', None, 'png'),
            (None, 'image/png', 'png'),
            ('scan.pdf', 'application/octet-stream', 'pdf'),
            ('essay.docx', 'application/vnd.openxmlformats-officedocument.wordprocessingml.document', None),
            ('picture.pdf', 'image/png', None),   # a picture renamed to .pdf
            ('noextension', 'application/zip', None),
        ]
        for name, mime, expected in cases:
            self.assertEqual(documents.file_format(name, mime), expected, (name, mime))

    def test_rules_per_document(self):
        catalog = documents.load_catalog()
        photo, unt = catalog.get('photo_3x4'), catalog.get('unt_certificate')
        limit = catalog.max_bytes
        self.assertEqual(documents.check_file(photo, 'photo.pdf', 'application/pdf', 1000, limit), 'bad_format')
        self.assertIsNone(documents.check_file(photo, 'photo.png', 'image/png', 1000, limit))
        self.assertIsNone(documents.check_file(unt, 'unt.pdf', 'application/pdf', limit, limit))
        self.assertEqual(documents.check_file(unt, 'unt.pdf', 'application/pdf', limit + 1, limit), 'too_large')
        self.assertEqual(documents.describe_format('essay.docx', None), 'DOCX')


def model_reply(document_type, readable=True, confidence='high', **answers):
    """A reply of the model: every condition question answered true unless given."""
    catalog = documents.load_catalog()
    conditions = {key: True for key, _ in doc_check.questions(catalog)}
    conditions.update(answers)
    return {'document_type': document_type, 'readable': readable, 'confidence': confidence, 'conditions': conditions}


class DocCheckTests(unittest.TestCase):
    """The AI check (doc_check.py), without a real model."""

    def setUp(self):
        self.catalog = documents.load_catalog()

    def verdict(self, requested, document_type, readable=True, confidence='high', **answers):
        return doc_check.decide(self.catalog.get(requested), model_reply(document_type, readable, confidence, **answers))

    def test_decisions(self):
        cases = [
            ('unt_certificate', 'unt_certificate', True, 'high', {}, 'ok'),
            ('unt_certificate', 'unt_certificate', False, 'low', {}, 'unclear'),   # unreadable: ask for a clearer one
            ('unt_certificate', 'timetable', True, 'high', {}, 'wrong'),
            ('unt_certificate', 'passport', True, 'high', {}, 'wrong'),
            ('unt_certificate', 'student_id_card', True, 'medium', {}, 'wrong'),
            ('unt_certificate', 'school_certificate', True, 'low', {}, 'unclear'),  # unsure: no hard "wrong"
            ('unt_certificate', 'other_document', False, 'high', {}, 'unclear'),
            ('photo_3x4', 'not_a_document', False, 'high', {}, 'wrong'),            # a holiday photo
            ('photo_3x4', 'portrait_photo', True, 'high', {}, 'ok'),
            ('student_fee_receipt', 'payment_receipt', True, 'high', {}, 'ok'),     # both receipts look alike
            ('tuition_receipt', 'payment_receipt', True, 'medium', {}, 'ok'),
            ('school_certificate', 'school_certificate', True, 'high', {'school_certificate__transcript': False}, 'unmet'),
            ('fluorography', 'fluorography', True, 'high', {'fluorography__report': False}, 'unmet'),
            ('english_certificate', 'english_certificate', True, 'high', {'english_certificate__level': False}, 'unmet'),
            # Another document's question does not matter.
            ('unt_certificate', 'unt_certificate', True, 'high', {'school_certificate__transcript': False}, 'ok'),
            # An unreadable certificate is "unclear", not "the transcript is missing".
            ('school_certificate', 'school_certificate', False, 'high', {'school_certificate__transcript': False}, 'unclear'),
        ]
        for requested, detected, readable, confidence, answers, outcome in cases:
            with self.subTest(requested=requested, detected=detected, answers=answers):
                self.assertEqual(self.verdict(requested, detected, readable, confidence, **answers).outcome, outcome)
        unmet = self.verdict('school_certificate', 'school_certificate', school_certificate__transcript=False)
        self.assertEqual(unmet.unmet, ('transcript',))
        no_answer = doc_check.decide(self.catalog.get('fluorography'),
                                     {'document_type': 'fluorography', 'readable': True, 'confidence': 'high'})
        self.assertEqual((no_answer.outcome, no_answer.unmet), ('unmet', ('report',)))  # not answered: not met

    def test_the_model_answers_only_labels_and_yes_no_and_is_not_told_the_expected_one(self):
        schema = doc_check.schema(self.catalog)
        self.assertEqual(set(schema['properties']), {'document_type', 'readable', 'confidence', 'conditions'})
        self.assertEqual(schema['properties']['readable'], {'type': 'boolean'})
        for name in ('document_type', 'confidence'):  # enums only: no field can carry text from the file
            self.assertIn('enum', schema['properties'][name])
        conditions = schema['properties']['conditions']
        self.assertEqual(set(conditions['properties']), {'school_certificate__transcript', 'fluorography__report',
                                                         'english_certificate__level'})
        self.assertTrue(all(value == {'type': 'boolean'} for value in conditions['properties'].values()))
        self.assertEqual(conditions['required'], list(conditions['properties']))
        self.assertIn('PRIVACY RULE', doc_check.SYSTEM)
        self.assertIn('IIN', doc_check.SYSTEM)

        requests = []

        def generate_content(model, contents, config):
            requests.append((contents, config))
            return SimpleNamespace(text=json.dumps(model_reply('timetable')))

        client = SimpleNamespace(models=SimpleNamespace(generate_content=generate_content))
        unt = self.catalog.get('unt_certificate')
        with patch.object(doc_check, '_gemini', return_value=client), patch.object(doc_check, 'enabled', return_value=True), \
             patch('builtins.print') as printed:
            verdict = doc_check.check(b'%PDF-1.4 SPECIMEN NAME SURNAME 950101300123', 'application/pdf', unt, self.catalog)
            doc_check.check(b'synthetic', 'image/jpeg', self.catalog.get('school_certificate'), self.catalog)
        self.assertEqual((verdict.outcome, verdict.detected), ('wrong', 'timetable'))
        contents, config = requests[0]
        parts = contents[0].parts
        self.assertEqual(parts[0].inline_data.mime_type, 'application/pdf')
        question = parts[1].text
        self.assertEqual(question, doc_check.prompt(self.catalog))
        self.assertEqual(question, requests[1][0][0].parts[1].text)  # the same question for every request
        self.assertNotIn('requested', question.lower())
        self.assertIn('school_certificate__transcript:', question)
        self.assertEqual(config.response_mime_type, 'application/json')
        logged = ' '.join(str(c.args[0]) for c in printed.call_args_list)
        self.assertIn('requested=unt_certificate detected=timetable', logged)
        for secret in ('SPECIMEN', 'SURNAME', '950101300123'):
            self.assertNotIn(secret, logged)

    def test_a_reply_without_the_answers_goes_to_the_next_model(self):
        asked = []

        def generate_content(model, contents, config):
            asked.append(model)
            if model == 'primary-model':
                return SimpleNamespace(text='{"document_type": "fluorography", "readable": true, "confidence": "high"}')
            return SimpleNamespace(text=json.dumps(model_reply('fluorography', fluorography__report=False)))

        client = SimpleNamespace(models=SimpleNamespace(generate_content=generate_content))
        with patch.object(core, 'AI_PROVIDER', 'gemini'), patch.object(core, 'MODEL', 'primary-model'), \
             patch.object(core, 'FALLBACK_MODEL', 'backup-model'), patch.object(doc_check, 'MODEL', ''), \
             patch.object(doc_check, '_gemini', return_value=client), \
             patch.object(doc_check, 'enabled', return_value=True), patch('builtins.print') as printed:
            verdict = doc_check.check(b'synthetic scan', 'application/pdf', self.catalog.get('fluorography'), self.catalog)
        self.assertEqual(asked, ['primary-model', 'backup-model'])
        self.assertEqual((verdict.outcome, verdict.unmet), ('unmet', ('report',)))
        self.assertIn('-> unmet unmet=report', ' '.join(str(c.args[0]) for c in printed.call_args_list))

    def test_a_busy_or_missing_model_hands_over_to_the_next(self):
        """A model over its per-minute quota (429) is not asked again, a model that
        no longer exists (404) neither; the last resort still answers."""
        asked = []

        def generate_content(model, contents, config):
            asked.append(model)
            if model == 'primary-model':
                raise errors.ClientError(429, {'error': {'code': 429, 'message': 'quota', 'status': 'RESOURCE_EXHAUSTED'}})
            if model == 'gemini-2.5-flash-lite':
                raise errors.ClientError(404, {'error': {'code': 404, 'message': 'gone', 'status': 'NOT_FOUND'}})
            return SimpleNamespace(text=json.dumps(model_reply('not_a_document')))

        client = SimpleNamespace(models=SimpleNamespace(generate_content=generate_content))
        photo = self.catalog.get('photo_3x4')
        with patch.object(core, 'AI_PROVIDER', 'gemini'), patch.object(core, 'MODEL', 'primary-model'), \
             patch.object(core, 'FALLBACK_MODEL', 'gemini-2.5-flash-lite'), patch.object(doc_check, 'MODEL', ''), \
             patch.object(doc_check, '_gemini', return_value=client), \
             patch.object(doc_check, 'enabled', return_value=True), patch('builtins.print'):
            verdict = doc_check.check(b'synthetic picture', 'image/jpeg', photo, self.catalog)
        self.assertEqual(asked, ['primary-model', 'gemini-2.5-flash-lite', 'gemini-flash-latest'])
        self.assertEqual((verdict.outcome, verdict.detected), ('wrong', 'not_a_document'))
        with patch.object(doc_check, 'MODEL', 'gemini-flash-lite-latest'):
            self.assertEqual(doc_check._models(), ['gemini-flash-lite-latest', 'gemini-flash-latest',
                                                   'gemini-3.5-flash-lite', 'gemini-3.1-flash-lite'])  # never twice

    def test_an_overloaded_model_hands_over_at_once(self):
        """The live check failed after 30 s: the overloaded model was asked twice
        (504, then a timeout) and the fallback never got its turn."""
        asked, overloaded = [], errors.ServerError(504, {'error': {'code': 504, 'message': 'Deadline expired',
                                                                  'status': 'DEADLINE_EXCEEDED'}})

        def generate_content(model, contents, config):
            asked.append(model)
            if model == 'primary-model' or len(asked) <= 4:  # the whole first round is overloaded
                raise overloaded
            return SimpleNamespace(text=json.dumps(model_reply('identity_card')))

        client = SimpleNamespace(models=SimpleNamespace(generate_content=generate_content))
        unt = self.catalog.get('unt_certificate')
        with patch.object(core, 'AI_PROVIDER', 'gemini'), patch.object(core, 'MODEL', 'primary-model'), \
             patch.object(core, 'FALLBACK_MODEL', 'backup-model'), patch.object(doc_check, 'MODEL', ''), \
             patch.object(doc_check, '_gemini', return_value=client), \
             patch.object(doc_check, 'enabled', return_value=True), patch('builtins.print'):
            verdict = doc_check.check(b'synthetic scan', 'application/pdf', unt, self.catalog)
        self.assertEqual(asked, ['primary-model', 'backup-model', 'gemini-flash-latest', 'gemini-flash-lite-latest',
                                 'gemini-3.5-flash-lite'])  # the named stable model answers in round 1
        self.assertEqual((verdict.outcome, verdict.detected), ('wrong', 'identity_card'))

    def test_probe_shows_each_model_without_the_key(self):
        def generate_content(model, contents, config):
            if model == 'gemini-flash-latest':
                raise errors.ClientError(429, {'error': {'code': 429, 'message': 'quota', 'status': 'RESOURCE_EXHAUSTED'}})
            return SimpleNamespace(text='ok')

        client = SimpleNamespace(models=SimpleNamespace(generate_content=generate_content))
        with patch.object(doc_check, '_probe', None), patch.object(doc_check, 'MODEL', ''), \
             patch.object(core, 'AI_PROVIDER', 'deepseek'), \
             patch.dict(os.environ, {'GEMINI_API_KEY': 'secret-key-value', 'GEMINI_MODEL': ''}), \
             patch.object(doc_check, '_gemini', return_value=client):
            status = doc_check.probe()
        self.assertTrue(status['enabled'] and status['gemini_key_set'] and status['working'])
        self.assertEqual(status['models']['gemini-flash-latest']['error'], 'ClientError 429')
        self.assertTrue(status['models']['gemini-flash-lite-latest']['ok'])
        self.assertNotIn('secret-key-value', json.dumps(status))

    def test_unavailable_model_and_switched_off_check(self):
        unt = self.catalog.get('unt_certificate')
        with patch.object(doc_check, 'enabled', return_value=True), \
             patch.object(doc_check, 'classify', side_effect=TimeoutError('busy')):
            self.assertEqual(doc_check.check(b'x', 'image/jpeg', unt, self.catalog).outcome, 'unavailable')
        with patch.dict(os.environ, {'DOCUMENT_CHECK': 'off'}):
            self.assertFalse(doc_check.enabled())
            self.assertEqual(doc_check.check(b'x', 'image/jpeg', unt, self.catalog).outcome, 'off')


class StoreTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.db = documents.DocumentStore(Path(self.temp.name) / 'documents.db')
        self.catalog = documents.load_catalog()

    def tearDown(self):
        self.temp.cleanup()

    def test_results_and_what_is_still_not_ready(self):
        self.db.start(self.catalog, '240103149', 'grant')
        checklist = self.db.record(self.catalog, '240103149', 'unt_certificate', documents.READY)
        self.assertEqual([d.id for d in documents.not_ready(self.catalog, checklist)],
                         [d for d in GRANT_REQUIRED if d != 'unt_certificate'])
        checklist = self.db.record(self.catalog, '240103149', 'school_certificate', documents.NOT_READY,
                                   unmet=('transcript',))
        check = checklist.checks['school_certificate']
        self.assertEqual((check.result, check.unmet, check.detected), (documents.NOT_READY, ('transcript',), ''))
        self.db.record(self.catalog, '240103149', 'medical_075', documents.NOT_READY, detected='passport')
        self.assertEqual(self.db.get('240103149').checks['medical_075'].detected, 'passport')

        self.db.record(self.catalog, '240103149', 'school_certificate', documents.READY)  # a better file
        self.assertEqual(self.db.get('240103149').checks['school_certificate'].unmet, ())
        for doc in GRANT_REQUIRED:
            self.db.record(self.catalog, '240103149', doc, documents.READY)
        self.assertEqual(documents.not_ready(self.catalog, self.db.get('240103149')), [])

        paid = self.db.start(self.catalog, '240103149', 'paid')  # the results stay; the list changes
        self.assertEqual(paid.checks['unt_certificate'].result, documents.READY)
        self.assertEqual([d.id for d in documents.not_ready(self.catalog, paid)], ['tuition_receipt'])

    def test_bad_input_is_refused(self):
        with self.assertRaises(ValueError):
            self.db.start(self.catalog, '240103149', 'unknown')
        self.db.start(self.catalog, '240103149', 'grant')
        with self.assertRaises(ValueError):
            self.db.record(self.catalog, '240103149', 'unt_certificate', 'verified')
        with self.assertRaises(ValueError):
            self.db.record(self.catalog, '240103149', 'diploma', documents.READY)
        with self.assertRaises(LookupError):
            self.db.record(self.catalog, 'nobody', 'unt_certificate', documents.READY)
        self.assertIsNone(self.db.get('nobody'))

    def test_the_old_review_data_is_removed_and_the_track_kept(self):
        path = Path(self.temp.name) / 'old.db'
        conn = sqlite3.connect(path)
        conn.executescript("""
            CREATE TABLE submissions (student_id TEXT PRIMARY KEY, chat_id INTEGER, track TEXT, status TEXT,
                                      submitted_at TEXT, updated_at TEXT);
            CREATE TABLE submitted_documents (id INTEGER PRIMARY KEY, student_id TEXT, doc_type TEXT, kind TEXT,
                                              file_id TEXT, file_name TEXT, status TEXT, uploaded_at TEXT);
            INSERT INTO submissions VALUES ('240103149', 42, 'paid', 'under_review', '2026-11-01', '2026-11-01');
            INSERT INTO submitted_documents VALUES (1, '240103149', 'medical_075', 'document', 'secret-file-id',
                                                    'Ivanov 075.pdf', 'under_review', '2026-11-01');
        """)
        conn.commit()
        conn.close()
        db = documents.DocumentStore(path)
        checklist = db.get('240103149')
        self.assertEqual((checklist.track, checklist.checks), ('paid', {}))
        tables = {row[0] for row in sqlite3.connect(path).execute("SELECT name FROM sqlite_master WHERE type = 'table'")}
        self.assertEqual(tables, {'checklists', 'document_checks'})
        documents.DocumentStore(path)  # opening it again changes nothing
        self.assertEqual(db.get('240103149').track, 'paid')


sys.path.insert(0, str(Path(__file__).parent))
from test_durable_reminders import FakeRedis  # noqa: E402


class DocumentRedis(FakeRedis):
    """FakeRedis plus RedisDocumentStore's one script."""

    def __init__(self):
        super().__init__()
        self.meanwhile = None  # runs once just before the next write: another instance writing

    def run(self, command):
        name, *args = command
        if name.upper() == 'EVAL':
            self.commands.append('EVAL')
            script, keys, key, expected, new = args
            assert script == documents.CAS_SCRIPT and keys == '1'
            if self.meanwhile:
                meanwhile, self.meanwhile = self.meanwhile, None
                meanwhile()
            if (self.values.get(key) or '') != expected:
                return 0
            self.values[key] = new
            return 1
        return super().run(command)

    def documents_store(self, secret='offline-documents-secret'):
        return documents.RedisDocumentStore('https://redis.test', 'test-token', bot_store._cipher(), secret,
                                            transport=httpx.MockTransport(self.handler))


class RedisStoreTests(StoreTests):
    """The same procedures in Redis, where Vercel keeps them (/tmp is wiped)."""

    def setUp(self):
        super().setUp()
        self.redis = DocumentRedis()
        self.db = self.redis.documents_store()

    def test_a_cold_start_keeps_every_result(self):
        self.db.start(self.catalog, '240103149', 'grant')
        for doc in GRANT_REQUIRED:
            self.db.record(self.catalog, '240103149', doc, documents.READY)
        fresh = self.redis.documents_store()  # a new instance: nothing in memory
        self.assertEqual(documents.not_ready(self.catalog, fresh.get('240103149')), [])

    def test_records_are_encrypted_and_keyed_without_the_number(self):
        self.db.start(self.catalog, '240103149', 'grant')
        self.db.record(self.catalog, '240103149', 'unt_certificate', documents.NOT_READY, detected='passport')
        stored = json.dumps(self.redis.values, ensure_ascii=False)
        for plain in ('240103149', 'unt_certificate', 'passport', 'not_ready', 'grant'):
            self.assertNotIn(plain, stored)
        other = self.redis.documents_store(secret='another-secret')
        self.assertIsNone(other.get('240103149'))  # the key depends on the secret

    def test_two_writers_at_once_lose_nothing(self):
        self.db.start(self.catalog, '240103149', 'grant')
        other = self.redis.documents_store()
        # While one check is recorded, another instance records a second one.
        self.redis.meanwhile = lambda: other.record(self.catalog, '240103149', 'fluorography', documents.UNCLEAR)
        self.db.record(self.catalog, '240103149', 'unt_certificate', documents.READY)
        checks = self.db.get('240103149').checks
        self.assertEqual({doc: check.result for doc, check in checks.items()},
                         {'unt_certificate': documents.READY, 'fluorography': documents.UNCLEAR})

    def test_the_old_review_record_is_migrated_and_deleted(self):
        digest = self.db._digest('240103149')
        old_key = self.db.prefix + 'student:' + digest
        self.redis.values[old_key] = self.db._seal({
            'student_id': '240103149', 'chat_id': 42, 'track': 'paid', 'status': 'under_review',
            'documents': [{'id': 1, 'doc_type': 'medical_075', 'file_id': 'secret-file-id',
                           'file_name': 'Ivanov 075.pdf', 'status': 'under_review'}]})
        checklist = self.db.get('240103149')
        self.assertEqual((checklist.track, checklist.checks), ('paid', {}))
        self.assertNotIn(old_key, self.redis.values)
        record = self.db._open(self.redis.values[self.db._record_key(digest)])
        self.assertNotIn('secret-file-id', json.dumps(record))
        self.db.record(self.catalog, '240103149', 'medical_075', documents.READY)
        self.assertEqual(self.db.get('240103149').track, 'paid')

    def test_redis_down_is_a_storage_error(self):
        self.redis.down = True
        with self.assertRaises(documents.StorageError):
            self.db.get('240103149')

    def test_redis_is_used_when_it_is_set_up(self):
        clean = {name: '' for pair in bot_store.ENV_PAIRS for name in pair}
        with tempfile.TemporaryDirectory() as temp, patch.dict(documents._stores, clear=True), \
                patch.object(documents, 'DB_PATH', Path(temp) / 'documents.db'):
            with patch.dict(os.environ, {**clean, 'DOCUMENTS_DB_PATH': ''}):
                self.assertIsInstance(documents.store(), documents.DocumentStore)
            with patch.dict(os.environ, {**clean, 'DOCUMENTS_DB_PATH': '', 'KV_REST_API_URL': 'https://kv.test',
                                         'KV_REST_API_TOKEN': 't'}):
                self.assertIsInstance(documents.store(), documents.RedisDocumentStore)
                self.assertIs(documents.store(), documents.store())
            with patch.dict(os.environ, {**clean, 'DOCUMENTS_DB_PATH': str(Path(temp) / 'x.db'),
                                         'KV_REST_API_URL': 'https://kv.test', 'KV_REST_API_TOKEN': 't'}):
                self.assertIsInstance(documents.store(), documents.DocumentStore)  # an explicit file wins

    def test_the_old_review_data_is_removed_and_the_track_kept(self):
        pass  # SQLite only; the Redis migration has its own test above


class FakePortalLogin:
    """Stands in for grade.PortalLogin: the portal accepts the password, no 2FA."""

    def __init__(self, *args, **kwargs):
        pass

    async def submit_credentials(self, student_id, password):
        return False

    def cookies(self):
        return {'session': 'portal-cookie'}

    async def close(self):
        pass


class FlowTests(unittest.IsolatedAsyncioTestCase):
    """Real Telegram updates through the real Application, as in test_unified_bot."""

    async def asyncSetUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.patches = []

        def mocked(name, **kwargs):
            p = patch.object(ExtBot, name, **kwargs)
            self.patches.append(p)
            return p.start()

        async def initialize(bot):
            bot._bot_user = User(999, 'Hub', True, username='hub_test_bot')

        mocked('initialize', new=initialize)
        mocked('shutdown', new=AsyncMock())
        message = Message(1, datetime.now(timezone.utc), Chat(42, 'private'), text='reply')
        self.send = mocked('send_message', new=AsyncMock(return_value=message))
        self.edit = mocked('edit_message_text', new=AsyncMock(return_value=message))
        self.answer = mocked('answer_callback_query', new=AsyncMock(return_value=True))
        mocked('delete_message', new=AsyncMock(return_value=True))
        mocked('send_chat_action', new=AsyncMock(return_value=True))
        mocked('set_my_commands', new=AsyncMock(return_value=True))
        mocked('delete_my_commands', new=AsyncMock(return_value=True))
        mocked('get_me', new=AsyncMock(return_value=User(999, 'Hub', True, username='hub_test_bot')))
        self.send_document = mocked('send_document', new=AsyncMock(return_value=message))
        self.send_photo = mocked('send_photo', new=AsyncMock(return_value=message))
        self.edit_markup = mocked('edit_message_reply_markup', new=AsyncMock(return_value=message))
        for p in (
            patch.object(telegram_bot, 'STATE_FILE', Path(self.temp.name) / 'state.pickle'),
            patch.object(documents, 'DB_PATH', Path(self.temp.name) / 'documents.db'),
            patch.dict(documents._stores, clear=True),
            patch.dict(os.environ, {'DOCUMENTS_REVIEWER_IDS': '777'}),  # an old setting: it does nothing now
            patch.object(doc_check, 'enabled', return_value=False),  # the format checks only; see the AI tests
            patch.object(assistant, 'run', new=AsyncMock(return_value=assistant.Answer(text='AI answer', lang='en'))),
        ):
            self.patches.append(p)
            started = p.start()
            if isinstance(started, AsyncMock):
                self.ai = started
        self.app = telegram_bot.build_application()
        message.set_bot(self.app.bot)
        await self.app.initialize()
        self.app.user_data[42]['lang'] = 'en'
        self.errors = []

        async def error_handler(update, context):
            self.errors.append(context.error)

        self.app.add_error_handler(error_handler)
        self.counter = 0

    async def asyncTearDown(self):
        self.assertEqual(self.errors, [])
        # Nothing is ever forwarded: there is no review by staff any more.
        self.send_document.assert_not_awaited()
        self.send_photo.assert_not_awaited()
        self.assertEqual([c for c in self.send.call_args_list if c.kwargs.get('chat_id') == 777], [])
        await self.app.shutdown()
        for p in reversed(self.patches):
            p.stop()
        deadline_bot.ACTIVE.clear()
        grade_bot.PENDING.clear()
        self.temp.cleanup()

    # ------------------------------------------------------------ helpers ----

    def user(self, user_id):
        return {'id': user_id, 'is_bot': False, 'first_name': 'Student'}

    async def process(self, payload):
        self.counter += 1
        payload['update_id'] = self.counter
        await self.app.process_update(Update.de_json(payload, self.app.bot))

    def message(self, user_id=42, chat_type='private', **fields):
        return {'message_id': self.counter + 1000, 'date': int(time.time()),
                'chat': {'id': user_id, 'type': chat_type}, 'from': self.user(user_id), **fields}

    async def text(self, text, user_id=42, chat_type='private'):
        fields = {'text': text}
        if text.startswith('/'):
            fields['entities'] = [{'type': 'bot_command', 'offset': 0, 'length': len(text.split()[0])}]
        await self.process({'message': self.message(user_id, chat_type, **fields)})

    async def tap(self, data, user_id=42, chat_type='private', **message_fields):
        message = self.message(user_id, chat_type, **(message_fields or {'text': 'menu'}))
        await self.process({'callback_query': {'id': str(self.counter), 'from': self.user(user_id),
                                               'chat_instance': 'test', 'data': data, 'message': message}})

    async def upload(self, name='scan.pdf', mime='application/pdf', size=50_000, photo=False):
        n = self.counter
        if photo:
            sizes = [{'file_id': f'small-{n}', 'file_unique_id': f's{n}', 'width': 90, 'height': 120, 'file_size': 900},
                     {'file_id': f'photo-{n}', 'file_unique_id': f'p{n}', 'width': 900, 'height': 1200, 'file_size': size}]
            await self.process({'message': self.message(photo=sizes)})
        else:
            document = {'file_id': f'file-{n}', 'file_unique_id': f'u{n}', 'file_name': name,
                        'mime_type': mime, 'file_size': size}
            await self.process({'message': self.message(document=document)})

    def sent_texts(self, chat_id=None):
        return [c.kwargs.get('text', '') for c in self.send.call_args_list
                if chat_id is None or c.kwargs.get('chat_id') == chat_id]

    def last_text(self):
        return self.sent_texts()[-1]

    def last_buttons(self):
        return [b.callback_data for row in self.send.call_args.kwargs['reply_markup'].inline_keyboard for b in row]

    def link_portal(self, student_id='240103149'):
        self.app.user_data[42]['portal'] = {'student_id': student_id, 'cookies': {}}

    def checklist(self):
        return documents.store().get('240103149')

    def result(self, doc_id):
        check = self.checklist().checks.get(doc_id)
        return check.result if check else documents.MISSING

    def stored_text(self):
        """Everything the store holds about the student, readable."""
        db = documents.store()
        if isinstance(db, documents.RedisDocumentStore):
            return json.dumps([db._open(value) for value in self.redis.values.values()], ensure_ascii=False)
        conn = sqlite3.connect(documents.DB_PATH)
        tables = [row[0] for row in conn.execute("SELECT name FROM sqlite_master WHERE type = 'table'")]
        return repr([conn.execute(f'SELECT * FROM {table}').fetchall() for table in tables])

    async def start_checklist(self):
        self.link_portal()
        await self.text('/documents')
        await self.tap('docs:track:grant')

    # -------------------------------------------------------------- tests ----

    async def test_sign_in_first_then_checklist_opens(self):
        await self.text('/documents')
        self.assertIn('first sign in to the university portal', self.last_text())
        self.assertIn('The bot sends your documents nowhere', self.last_text())
        buttons = self.send.call_args.kwargs['reply_markup'].inline_keyboard[0]
        self.assertEqual([b.callback_data for b in buttons], ['docs:signin', 'docs:nosignin'])
        self.assertEqual(self.app.user_data[42]['login_flow'], 'documents')

        await self.tap('docs:signin')
        self.assertIn('student number', self.edit.call_args.kwargs['text'])
        await self.text('240103149')
        with patch.object(grade_bot.grade, 'PortalLogin', FakePortalLogin):
            await self.text('secret-password')
        self.assertEqual(self.app.user_data[42]['portal']['student_id'], '240103149')
        self.assertNotIn('login_flow', self.app.user_data[42])
        self.assertNotIn('secret-password', repr(dict(self.app.user_data[42])))
        self.assertIn('How are you enrolling?', self.last_text())  # the checklist continues by itself
        keyboard = self.send.call_args.kwargs['reply_markup'].inline_keyboard
        self.assertEqual([b.callback_data for b in keyboard[0]], ['docs:track:grant', 'docs:track:paid'])
        self.ai.assert_not_awaited()

    async def test_declining_sign_in_and_group_chats(self):
        await self.text('/documents')
        await self.tap('docs:nosignin')
        self.assertIn('Send /documents', self.edit.call_args.kwargs['text'])
        self.assertNotIn('login_flow', self.app.user_data[42])
        self.app.user_data[-100]['lang'] = 'en'
        await self.text('/documents', user_id=-100, chat_type='group')
        self.assertIn('private chat', self.last_text())
        await self.tap('menu:documents', user_id=-100, chat_type='group')
        self.assertIn('private chat', self.last_text())
        self.assertNotIn('login_flow', self.app.user_data[-100])
        self.ai.assert_not_awaited()

    async def test_checklist_shows_what_meets_the_conditions_and_submits_nothing(self):
        self.link_portal()
        await self.tap('menu:documents')
        self.assertIn('How are you enrolling?', self.last_text())
        await self.tap('docs:track:grant')
        board = self.edit.call_args.kwargs
        self.assertIn('Meets the conditions: 0 of 9 required documents', board['text'])
        self.assertIn('⬜ UNT certificate — not checked yet', board['text'])
        self.assertIn('⬜ Military ID (copy) — if you have completed compulsory military service', board['text'])
        self.assertIn('sdu.edu.kz/en/admission-3-2', board['text'])
        self.assertIn('Take the originals and copies to the SDU Admissions Office yourself', board['text'])
        buttons = [b.callback_data for row in board['reply_markup'].inline_keyboard for b in row]
        self.assertEqual(buttons[-2:], ['docs:refresh', 'docs:tracks'])
        self.assertEqual(len(buttons), 12 + 2)  # 9 required + 3 optional documents of the grant track
        self.assertNotIn('docs:submit', buttons)

        await self.tap('docs:up:photo_3x4')
        self.assertIn('Send «Photo 3×4 cm» as a file', self.last_text())
        self.assertIn('The file is not stored', self.last_text())
        self.assertIn('ℹ️ The Admissions Office needs 6 printed copies.', self.last_text())
        await self.tap('docs:up:unt_certificate')
        await self.upload(name='unt.pdf')  # the AI check is off here: the format only
        texts = self.sent_texts()
        self.assertIn('⏳ The format of «UNT certificate» is fine. The content check is switched off in this bot.', texts)
        self.assertIn('⏳ UNT certificate — format OK, content not checked yet', self.last_text())
        self.assertIn('Meets the conditions: 0 of 9', self.last_text())
        self.assertEqual(self.result('unt_certificate'), documents.UNCHECKED)
        self.assertNotIn('doc_pending', self.app.user_data[42])

        await self.tap('docs:submit')  # a button of the old review flow: the checklist is shown again
        self.assertIn('Meets the conditions: 0 of 9', self.edit.call_args.kwargs['text'])
        await self.tap('docr:ok:1')    # a staff button of the old flow: nothing happens
        self.app.user_data[42]['lang'] = 'kk'
        await self.tap('docs:refresh')
        self.assertIn('Шарттарға сай: 0 / 9 міндетті құжат', self.edit.call_args.kwargs['text'])
        self.ai.assert_not_awaited()

    async def test_wrong_format_and_size_are_refused_and_nothing_is_recorded(self):
        self.link_portal()
        await self.text('/documents')
        await self.tap('docs:track:paid')
        await self.tap('docs:up:photo_3x4')
        await self.upload(name='photo.pdf', mime='application/pdf')
        self.assertIn("«Photo 3×4 cm» cannot be checked: wrong file format (PDF). Allowed: JPG, PNG", self.last_text())
        await self.upload(name='essay.docx', mime='application/msword')
        self.assertIn('wrong file format (DOCX)', self.last_text())
        await self.upload(name='huge.png', mime='image/png', size=11 * 1024 * 1024)
        self.assertIn('the file is too large (11 MB, the limit is 10 MB)', self.last_text())
        self.assertEqual(self.result('photo_3x4'), documents.MISSING)
        await self.upload(name='me.png', mime='image/png')  # the document is still chosen
        self.assertEqual(self.result('photo_3x4'), documents.UNCHECKED)
        self.ai.assert_not_awaited()

    async def test_files_without_a_chosen_document_and_cancel(self):
        await self.upload(name='screenshot.png', mime='image/png')  # not using /documents
        self.assertEqual(self.last_text(), telegram_bot.text('not_text', 'en'))
        self.link_portal()
        await self.text('/documents')
        await self.tap('docs:track:grant')
        await self.upload(name='scan.pdf')
        self.assertIn('Which document is this?', self.last_text())
        self.assertEqual(self.checklist().checks, {})

        await self.tap('docs:up:medical_075')
        await self.text('/cancel')
        self.assertEqual(self.last_text(), 'File upload cancelled.')
        self.assertNotIn('doc_pending', self.app.user_data[42])
        await self.upload(name='scan.pdf')
        self.assertIn('Which document is this?', self.last_text())

        await self.tap('docs:up:medical_075')
        self.app.user_data[42]['doc_pending']['at'] -= documents_bot.UPLOAD_TTL + 1
        await self.upload(name='late.pdf')
        self.assertIn('Which document is this?', self.last_text())
        self.ai.assert_not_awaited()

    async def test_documents_command_replaces_another_sign_in(self):
        await self.text('/grade')
        await self.tap('grade:register')
        await self.text('240103149')
        self.assertEqual(self.app.user_data[42]['grade_sid'], '240103149')
        await self.text('/documents')
        self.assertNotIn('grade_sid', self.app.user_data[42])
        self.assertEqual(self.app.user_data[42]['login_flow'], 'documents')
        await self.text('/cancel')
        self.assertIn('Send /documents', self.last_text())
        self.assertNotIn('login_flow', self.app.user_data[42])
        # /documents is no longer in the "/" menu, but the 📄 button in 📋 Processes keeps it.
        self.assertNotIn('documents', [name for name, _ in telegram_bot.COMMAND_LABELS['en']])
        self.assertIn(('documents', 'menu:documents'), [b for row in telegram_bot.SECTION_BUTTONS['process'] for b in row])
        await self.text('/review')  # the staff command of the old flow is gone
        self.assertNotIn('Only admissions staff', self.last_text())
        self.ai.assert_not_awaited()

    # ------------------------------------------------------- the AI check ----

    @contextlib.contextmanager
    def ai_check(self, result):
        """The AI check answers `result`: a dict, or an exception for an unavailable model."""
        telegram_file = SimpleNamespace(download_as_bytearray=AsyncMock(return_value=bytearray(b'%PDF-1.4 test')))
        classify = patch.object(doc_check, 'classify', side_effect=result if isinstance(result, Exception) else None,
                                return_value=None if isinstance(result, Exception) else result)
        with patch.object(doc_check, 'enabled', return_value=True), \
             patch.object(ExtBot, 'get_file', new=AsyncMock(return_value=telegram_file)), classify as model:
            yield model

    async def checked_upload(self, doc_id, result, name='upload.pdf', photo=False):
        """Upload a file for `doc_id` while the AI check answers `result`."""
        with self.ai_check(result) as model:
            await self.tap(f'docs:up:{doc_id}')
            if photo:
                await self.upload(photo=True)
            else:
                await self.upload(name=name)
        return model

    async def test_qa_all_required_documents_meet_the_conditions(self):
        await self.start_checklist()
        for doc in GRANT_REQUIRED:
            await self.checked_upload(doc, model_reply(doc_check.label_for(doc)), photo=doc == 'photo_3x4')
            self.assertEqual(self.edit.call_args.kwargs['text'],
                             f'✅ «{documents.load_catalog().get(doc).label("en")}» meets the conditions.')
        board = self.last_text()
        self.assertIn('🎉 All required documents meet the conditions. Take the originals and copies to the '
                      'Admissions Office.', board)
        self.assertIn('✅ UNT certificate — meets the conditions', board)
        self.assertIn('⬜ IELTS or SDU Language School certificate — if you have one', board)  # optional
        self.assertEqual(documents.not_ready(documents.load_catalog(), self.checklist()), [])
        self.ai.assert_not_awaited()

    async def test_ai_check_another_document_does_not_meet_the_conditions(self):
        await self.start_checklist()
        for detected, kind in (('timetable', 'a class timetable'), ('passport', 'a passport'),
                               ('student_id_card', 'a student ID card')):
            with self.subTest(detected=detected):
                model = await self.checked_upload('unt_certificate', model_reply(detected))
                model.assert_called_once()
                self.assertEqual(self.edit.call_args.kwargs['text'],
                                 f"⚠️ This file doesn't look like «UNT certificate» — it looks like {kind}. "
                                 "Please send «UNT certificate».")
                self.assertIn(f'⚠️ UNT certificate — does not meet the conditions: it looks like {kind}',
                              self.last_text())
                check = self.checklist().checks['unt_certificate']
                self.assertEqual((check.result, check.detected), (documents.NOT_READY, detected))
                self.assertEqual(self.app.user_data[42]['doc_pending']['type'], 'unt_certificate')

    async def test_ai_check_names_the_condition_that_is_not_met(self):
        await self.start_checklist()
        await self.checked_upload('school_certificate',
                                  model_reply('school_certificate', school_certificate__transcript=False))
        self.assertEqual(self.edit.call_args.kwargs['text'],
                         '⚠️ «School certificate with transcript» does not meet the conditions yet:\n'
                         '• the transcript (the page with grades) is not visible — put the certificate and its '
                         'transcript into one PDF\nPlease send a corrected file.')
        self.assertIn('⚠️ School certificate with transcript — does not meet the conditions: the transcript',
                      self.last_text())
        self.assertEqual(self.checklist().checks['school_certificate'].unmet, ('transcript',))
        self.assertEqual(self.app.user_data[42]['doc_pending']['type'], 'school_certificate')

        with self.ai_check(model_reply('school_certificate')):  # the corrected file follows at once
            await self.upload(name='certificate-and-transcript.pdf')
        self.assertIn('✅ School certificate with transcript — meets the conditions', self.last_text())
        self.assertEqual(self.result('school_certificate'), documents.READY)
        self.assertNotIn('doc_pending', self.app.user_data[42])

        self.app.user_data[42]['lang'] = 'kk'
        await self.checked_upload('fluorography', model_reply('fluorography', fluorography__report=False))
        self.assertIn('дәрігердің қорытындысы көрінбейді', self.edit.call_args.kwargs['text'])

    async def test_ai_check_asks_for_a_clearer_file(self):
        await self.start_checklist()
        await self.checked_upload('unt_certificate', model_reply('unt_certificate', readable=False, confidence='low'))
        self.assertIn("I can't see this file clearly enough to check «UNT certificate»",
                      self.edit.call_args.kwargs['text'])
        self.assertIn('❓ UNT certificate — unclear — send a sharper file', self.last_text())
        self.assertEqual(self.result('unt_certificate'), documents.UNCLEAR)

    async def test_ai_check_accepts_the_right_document(self):
        await self.start_checklist()
        await self.checked_upload('unt_certificate', model_reply('unt_certificate'), name='unt.pdf')
        self.assertEqual(self.edit.call_args.kwargs['text'], '✅ «UNT certificate» meets the conditions.')
        await self.checked_upload('photo_3x4', model_reply('portrait_photo'), photo=True)
        self.assertIn('Meets the conditions: 2 of 9 required documents', self.last_text())
        self.assertEqual(self.result('photo_3x4'), documents.READY)
        self.ai.assert_not_awaited()

    async def test_only_the_result_is_kept_never_the_file(self):
        await self.start_checklist()
        await self.checked_upload('medical_075', model_reply('passport'), name='Ivanov Askar 075.pdf')
        stored = self.stored_text()
        self.assertIn('passport', stored)  # the result...
        for secret in ('Ivanov', 'Askar', 'file-'):  # ...but not the file, its name or its Telegram id
            self.assertNotIn(secret, stored)

    def choices(self):
        return [b.callback_data for row in self.edit.call_args.kwargs['reply_markup'].inline_keyboard for b in row]

    async def test_ai_check_unavailable_offers_to_check_again(self):
        await self.start_checklist()
        await self.checked_upload('photo_3x4', TimeoutError('the model is overloaded'), photo=True)
        self.assertEqual(self.edit.call_args.kwargs['text'],
                         '⏳ The format of «Photo 3×4 cm» is fine, but the automatic check is not available right '
                         'now, so its content is not checked yet. Try again in a minute.')
        self.assertEqual(self.choices(), ['docs:recheck'])
        self.assertIn('⏳ Photo 3×4 cm — format OK, content not checked yet', self.last_text())
        self.assertEqual(self.result('photo_3x4'), documents.UNCHECKED)
        self.assertIn('doc_unchecked', self.app.user_data[42])

        with self.ai_check(model_reply('portrait_photo')) as model:
            await self.tap('docs:recheck')
        model.assert_called_once()
        self.assertIsNone(self.edit_markup.call_args.kwargs['reply_markup'])  # the button is used up
        self.assertEqual(self.edit.call_args.kwargs['text'], '✅ «Photo 3×4 cm» meets the conditions.')
        self.assertEqual(self.result('photo_3x4'), documents.READY)
        self.assertNotIn('doc_unchecked', self.app.user_data[42])

        with self.ai_check(model_reply('portrait_photo')) as model:
            await self.tap('docs:recheck')  # tapped twice: nothing is waiting now
        model.assert_not_called()
        self.assertIn('no longer waiting', self.answer.call_args.kwargs['text'])

    async def test_a_late_or_old_check_again_button_does_nothing(self):
        await self.start_checklist()
        await self.checked_upload('photo_3x4', TimeoutError('busy'), photo=True)
        self.app.user_data[42]['doc_unchecked']['at'] -= documents_bot.UPLOAD_TTL + 1
        for action in ('docs:recheck', 'docs:unchecked'):  # docs:unchecked: a button of the old flow
            with self.subTest(action=action):
                with self.ai_check(model_reply('portrait_photo')) as model:
                    await self.tap(action)
                model.assert_not_called()
                self.assertTrue(self.answer.call_args.kwargs['show_alert'])
                self.assertIn('no longer waiting', self.answer.call_args.kwargs['text'])
                self.assertEqual(self.result('photo_3x4'), documents.UNCHECKED)

    async def test_missing_checklist_file_is_explained(self):
        self.link_portal()
        with patch.object(documents, 'CATALOG_FILE', Path(self.temp.name) / 'missing.json'):
            await self.text('/documents')
        self.assertIn('has not been published yet', self.last_text())
        self.assertNotIn('login_flow', self.app.user_data[42])


class RedisFlowTests(FlowTests):
    """Every flow above with the results in Redis, as on Vercel."""

    async def asyncSetUp(self):
        await super().asyncSetUp()
        self.redis = DocumentRedis()
        redis = patch.object(documents, '_redis_store', return_value=self.redis.documents_store())
        self.patches.append(redis)
        redis.start()

    async def test_redis_down_is_explained_politely(self):
        self.link_portal()
        self.redis.down = True
        await self.text('/documents')
        self.assertIn(documents_bot.t('storage_error', 'en'), self.sent_texts())


if __name__ == '__main__':
    unittest.main()
