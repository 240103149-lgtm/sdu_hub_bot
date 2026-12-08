"""The campus map: plan data (static/map-plan.js), the page, its texts and /api/rooms/now."""
import os
os.environ.setdefault('GEMINI_API_KEY', 'offline-test-key')
os.environ.setdefault('GEMINI_MODEL', 'offline-test-model')
os.environ.setdefault('TELEGRAM_BOT_TOKEN', '123456:offline-test-token')

import contextlib
import io
import json
import re
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import httpx

import i18n
import main
import room_finder
import rooms
import web_assistant

STATIC = Path(__file__).resolve().parent.parent / 'static'


def plan():
    source = (STATIC / 'map-plan.js').read_text(encoding='utf-8')
    return json.loads(source.split('window.SDU_PLAN = ', 1)[1].rsplit(';', 1)[0])


def numbers(items):
    """Room numbers of plan items; one large room can have two ("n2")."""
    return [item[key] for item in items for key in ('n', 'n2') if item.get(key)]


def corners(flat):
    return list(zip(flat[0::2], flat[1::2]))


def inside(point, polygon):
    (x, y), hit = point, False
    for (ax, ay), (bx, by) in zip(polygon, polygon[1:] + polygon[:1]):
        if (ay > y) != (by > y) and x < (bx - ax) * (y - ay) / (by - ay) + ax:
            hit = not hit
    return hit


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
            drawn = numbers(items)
            self.assertEqual(len(drawn), len(set(drawn)), floor)  # no number twice
            for block in 'DEFGH':
                for room in range(1, 9):
                    self.assertIn(f'{block}{floor}{room:02d}', drawn)

    def test_block_i_is_a_wing_and_three_rooms_across_the_hall(self):
        # The university's campus map: after H, a wing like D-H and, across the hall, one room,
        # a large one with two numbers ("I 110, I 111" in the timetable) and one room.
        across = {'1': ['I109', 'I110', 'I111', 'I112'], '2': ['I210', 'I211', 'I212', 'I213'],
                  '3': ['I309', 'I310', 'I311', 'I312']}
        outline = corners(self.plan['outline'])
        self.assertLessEqual(max(x for x, _ in outline), self.plan['w'])
        for floor, items in self.plan['floors'].items():
            rooms_i = [item for item in items if item['b'] == 'I' and item.get('n')]
            last = int(across[floor][-1][2:])
            self.assertEqual(sorted(numbers(rooms_i)), [f'I{floor}{n:02d}' for n in range(1, last + 1)])
            wing_h = max(x for item in items if item['b'] == 'H' and item.get('n') for x, _ in corners(item['p']))
            for item in rooms_i:
                for corner in corners(item['p']):
                    self.assertGreater(corner[0], wing_h, item['n'])
                    self.assertTrue(inside(corner, outline), (item['n'], corner))
            row = [item for item in rooms_i if item['n'] in across[floor]]
            wing = [item for item in rooms_i if item not in row]
            self.assertEqual(numbers(row), across[floor])
            self.assertEqual([bool(item.get('n2')) for item in row], [False, True, False])
            # The numbers grow towards H, and the hall lies between the row and the wing.
            self.assertEqual(row, sorted(row, key=lambda item: -max(item['p'][0::2])))
            wing_end = max(y for item in wing for y in item['p'][1::2])
            row_start = min(y for item in row for y in item['p'][1::2])
            hall = next(corners(item['p']) for item in items if item['b'] == 'I' and item['k'] == 'hall')
            self.assertGreater(row_start - wing_end, 300)
            self.assertTrue(inside((min(row[1]['p'][0::2]), row_start - 60), hall))
        timetable = {key for key in rooms.load_schedule().rooms if re.fullmatch(r'I\d{3}', key)}
        drawn = {number for items in self.plan['floors'].values() for number in numbers(items)}
        self.assertTrue(timetable and timetable <= drawn, timetable - drawn)

    def test_canteen_and_library_on_every_floor(self):
        for floor, items in self.plan['floors'].items():
            places = {item.get('pl') for item in items}
            self.assertIn('canteen', places, floor)
            self.assertIn('library', places, floor)
        # The labs of the angled building near G are not block I.
        labs = [item for item in self.plan['floors']['1'] if item.get('pl') in ('miniRedHall', 'bioLab', 'chemLab')]
        self.assertEqual({item['b'] for item in labs}, {'G'})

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
        drawn = {number for items in self.plan['floors'].values() for number in numbers(items)}
        drawn |= {code for barrel in self.plan['barrels'] for code in barrel['rooms']}
        for key in rooms.load_schedule().rooms:
            match = re.fullmatch(r'([A-I])(\d{2,3})', key)
            if not match:
                continue  # online sections, the sports hall
            # Drawn exactly, or at least its block (the map then highlights the block).
            self.assertTrue(key in drawn or match.group(1) in self.plan['blocks'], key)

    def test_the_plan_is_built_by_the_script(self):
        # scripts/campus_map/build_plan.py writes static/map-plan.js: edit the script, not the JSON.
        script = STATIC.parent / 'scripts' / 'campus_map' / 'build_plan.py'
        code = script.read_text(encoding='utf-8')
        target_line = "out_path = HERE.parent.parent / 'static' / 'map-plan.js'"
        self.assertIn(target_line, code)
        with tempfile.TemporaryDirectory() as folder, contextlib.redirect_stdout(io.StringIO()):
            target = Path(folder) / 'map-plan.js'
            exec(compile(code.replace(target_line, 'out_path = Path(OUT)'), str(script), 'exec'),
                 {'__file__': str(script), 'OUT': str(target), '__name__': 'build_plan'})
            built = target.read_text(encoding='utf-8')
        self.assertEqual(built, (STATIC / 'map-plan.js').read_text(encoding='utf-8'))

    def test_scripts_build_the_page_without_html_strings(self):
        for name in ('map.js', 'app.js'):
            source = (STATIC / name).read_text(encoding='utf-8')
            self.assertIsNone(re.search(r'\.(inner|outer)HTML\b|insertAdjacentHTML|document\.write', source), name)

    def test_dragging_the_map_does_not_close_the_mini_app(self):
        # Telegram closes a mini app on a vertical swipe, the same move that drags the plan:
        # the swipe is off on the map and on again in every other tab.
        source = (STATIC / 'app.js').read_text(encoding='utf-8')
        show_tab = source.split('function showTab(name) {', 1)[1].split('\n  }\n', 1)[0]
        self.assertIn('telegramEvent("web_app_setup_swipe_behavior", { allow_vertical_swipe: name !== "map" });', show_tab)
        self.assertIn('if (name === "map") telegramEvent("web_app_expand");', show_tab)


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
        self.assertNotIn('vrmir3d', page)  # no link to the 3D tour
        self.assertNotIn('map-approx', page)  # the map shows its rooms without an "approximate" note
        for name in ('map.js', 'map-plan.js'):
            self.assertNotIn('vrmir3d', (STATIC / name).read_text(encoding='utf-8'), name)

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



class RoomFinderTests(unittest.TestCase):
    """"Where is D107?" in the bot and the website chat: room_finder reads the map's own plan."""

    def test_every_room_is_found_where_the_map_draws_it(self):
        data = plan()
        for floor, items in data['floors'].items():
            for item in items:
                for number in numbers([item]):
                    found = room_finder.find(number)
                    self.assertEqual((found['block'], found['floor'], found['on_plan']), (item['b'], floor, True), number)
        for barrel in data['barrels']:
            for index, number in enumerate(barrel['rooms']):
                alias = f"{barrel['id']}{index + 1}"
                for query in (number, alias):
                    found = room_finder.find(query)
                    self.assertEqual((found['room'], found['floor'], found['barrel']), (number, str(index + 1), alias), query)

    def test_as_students_type_it(self):
        for query, room in (('Д107', 'D107'), ('d 107', 'D107'), ('F-105', 'F105'), ('аудитория Е205', 'E205'),
                            ('room D 107', 'D107'), ('бочка А2', 'D218'), ('I 110, I 111', 'I110, I111'),
                            ('I111', 'I110, I111'), ('Н105', 'H105'), ('І103', 'I103')):
            self.assertEqual(room_finder.find(query)['room'], room, query)

    def test_the_keyboard_letters_are_the_maps_own(self):
        js = (STATIC / 'map.js').read_text(encoding='utf-8')
        table = dict(re.findall(r"'(.)': '(.)'", re.search(r"const CYRILLIC = \{([^}]*)\}", js).group(1)))
        self.assertEqual(table, {chr(code): letter for code, letter in room_finder.CYRILLIC.items()})

    def test_a_room_the_plan_does_not_draw_and_one_that_does_not_exist(self):
        for query, floor in (('H111', '1'), ('H01', '0'), ('G350', '3'), ('H04', '0')):
            found = room_finder.find(query)
            self.assertEqual((found['block'], found['floor'], found['on_plan']), (query[0], floor, False), query)
        # Timetable rooms off the plan, placed as students know them; floor 0 is not drawn.
        for query, room, floor, place in (('H01', 'H01', '0', 'opposite rooms H101-H105'),
                                          ('Н 03', 'H03', '0', 'opposite rooms H101-H105'),
                                          ('H111', 'H111', '1', 'opposite rooms H101-H105'),
                                          ('sh 5', 'SH5', '0', 'under room H107')):
            found = room_finder.find(query)
            self.assertEqual((found['room'], found['block'], found['floor'], found['place']), (room, 'H', floor, place), query)
        js = (STATIC / 'map.js').read_text(encoding='utf-8')
        table = re.search(r"const OFF_PLAN = \{(.*?)\};", js, re.S).group(1)
        rows = re.findall(r"(\w+): \['(\w)', '(\d)', '(\w+)'\]", table)
        self.assertEqual({code: (b, f, h) for code, b, f, h in rows}, room_finder.OFF_PLAN)  # the same places
        for lang in ('en', 'ru', 'kk'):
            web = json.loads((STATIC.parent / 'locales' / f'{lang}.json').read_text(encoding='utf-8'))['web']
            self.assertTrue(all(web.get(hint) for _, _, hint in room_finder.OFF_PLAN.values()), lang)
        for query in ('Z999', 'F905', '', '107', 'library', 'the D block'):
            self.assertIsNone(room_finder.find(query), query)

    def test_the_link_opens_the_room_on_the_websites_map(self):
        with patch.dict(os.environ, {'WEBAPP_URL': 'https://example.test/'}):
            self.assertEqual(room_finder.find('Д107')['map_link'], 'https://example.test/?view=map&room=D107')
            self.assertEqual(room_finder.map_link(), 'https://example.test/?view=map')
        app = (STATIC / 'app.js').read_text(encoding='utf-8')
        self.assertIn(".get('view')", app)  # app.js opens the map tab ...
        self.assertIn(".get('room')", app)  # ... and focuses the room

    def test_website_chat_gets_the_same_answer(self):
        import asyncio

        result = asyncio.run(web_assistant.WebToolbox().run('find_room', {'room': 'A1'}, 'en'))
        self.assertEqual((result.data['room'], result.data['floor'], result.data['barrel']), ('D117', '1', 'A1'))
        # The website shows no button under the answer, so the link goes into the text.
        self.assertIn('?view=map&room=D117', result.data['map_link'])
        self.assertIn('Markdown link', result.data['answer_format'])
        missing = asyncio.run(web_assistant.WebToolbox().run('find_room', {'room': 'Q1'}, 'en'))
        self.assertFalse(missing.data['found'])
        self.assertIn('Do not mention a map link', missing.data['answer_format'])


if __name__ == '__main__':
    unittest.main()
