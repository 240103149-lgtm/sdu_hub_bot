"""The campus map: plan data (static/map-plan.js), the page, its texts and /api/rooms/now."""
import os
os.environ.setdefault('GEMINI_API_KEY', 'offline-test-key')
os.environ.setdefault('GEMINI_MODEL', 'offline-test-model')
os.environ.setdefault('TELEGRAM_BOT_TOKEN', '123456:offline-test-token')

import json
import re
import unittest
from pathlib import Path
from unittest.mock import patch

import httpx

import i18n
import main
import rooms

STATIC = Path(__file__).resolve().parent.parent / 'static'


def plan():
    source = (STATIC / 'map-plan.js').read_text(encoding='utf-8')
    return json.loads(source.split('window.SDU_PLAN = ', 1)[1].rsplit(';', 1)[0])


class PlanDataTests(unittest.TestCase):
    def setUp(self):
        self.plan = plan()

    def test_three_floors_of_blocks_a_to_i(self):
        self.assertEqual(sorted(self.plan['floors']), ['1', '2', '3'])
        self.assertEqual(sorted(self.plan['blocks']), list('ABCDEFGHI'))
        for floor, items in self.plan['floors'].items():
            for item in items:
                self.assertIn(item['k'], ('hall', 'class', 'room', 'place', 'stair'), (floor, item))
                self.assertIn(item['b'], 'ABCDEFGHI')
                self.assertGreaterEqual(len(item['p']), 6)
                self.assertEqual(len(item['p']) % 2, 0)

    def test_every_wing_has_rooms_01_to_08_on_every_floor(self):
        for floor, items in self.plan['floors'].items():
            numbers = {item['n'] for item in items if item.get('n')}
            for block in 'DEFGH':
                for room in range(1, 9):
                    self.assertIn(f'{block}{floor}{room:02d}', numbers)

    def test_barrels_are_the_students_names(self):
        # A1 = D117 ... D2 = E221: the round lecture halls, floor 1 and floor 2.
        names = {barrel['id'] + str(level + 1): code for barrel in self.plan['barrels']
                 for level, code in enumerate(barrel['rooms'])}
        self.assertEqual(names, {'A1': 'D117', 'A2': 'D218', 'B1': 'D116', 'B2': 'D217',
                                 'C1': 'D113', 'C2': 'D214', 'D1': 'E117', 'D2': 'E221'})

    def test_every_place_has_a_name_in_every_language(self):
        keys = {item['pl'] for items in self.plan['floors'].values() for item in items if item.get('pl')}
        keys |= {poi['pl'] for poi in self.plan['pois']}
        for lang in i18n.LANGS:
            names = i18n.section(lang, 'web')['mapPlaces']
            self.assertEqual(keys - set(names), set(), lang)

    def test_every_timetable_room_of_the_main_building_can_be_found(self):
        drawn = {item['n'] for items in self.plan['floors'].values() for item in items if item.get('n')}
        drawn |= {code for barrel in self.plan['barrels'] for code in barrel['rooms']}
        for key in rooms.load_schedule().rooms:
            match = re.fullmatch(r'([A-I])(\d{2,3})', key)
            if not match:
                continue  # online sections, the sports hall
            # Drawn exactly, or at least its block (the map then highlights the block).
            self.assertTrue(key in drawn or match.group(1) in self.plan['blocks'], key)

    def test_scripts_build_the_page_without_html_strings(self):
        for name in ('map.js', 'app.js'):
            source = (STATIC / name).read_text(encoding='utf-8')
            self.assertIsNone(re.search(r'\.(inner|outer)HTML\b|insertAdjacentHTML|document\.write', source), name)


class MapPageTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.client = httpx.AsyncClient(transport=httpx.ASGITransport(app=main.app), base_url='http://test')

    async def asyncTearDown(self):
        await self.client.aclose()

    async def test_page_has_the_map_tab_floors_and_help(self):
        page = (await self.client.get('/')).text
        for fragment in ('id="tab-map"', 'id="panel-map"', 'id="map-root"', 'data-floor="1"', 'data-floor="2"',
                         'data-floor="3"', 'id="help-dialog"', 'id="account-remember"', 'id="theme-toggle"'):
            self.assertIn(fragment, page)
        for name in ('map.js', 'map-plan.js'):
            self.assertEqual((await self.client.get('/static/' + name)).status_code, 200)

    async def test_free_rooms_now(self):
        view = rooms.View('Mo', rooms.Slot(rooms.to_minutes('10:00'), rooms.to_minutes('10:50')), 'now')
        with patch.object(rooms, 'current_view', return_value=view):
            response = await self.client.get('/api/rooms/now')
        self.assertEqual(response.status_code, 200)
        data = response.json()
        self.assertEqual((data['day'], data['start'], data['end'], data['status']), ('Mo', '10:00', '10:50', 'now'))
        expected = {rooms.room_key(item.room.name) for item in rooms.free_rooms(view)}
        self.assertEqual(set(data['free']), expected)
        self.assertTrue(set(data['free']) <= set(data['rooms']))
        self.assertTrue(all(' ' not in key for key in data['rooms']))
        self.assertTrue(all(until is None or re.fullmatch(r'\d\d:\d\d', until) for until in data['free'].values()))
        self.assertIn('max-age', response.headers['cache-control'])


if __name__ == '__main__':
    unittest.main()
