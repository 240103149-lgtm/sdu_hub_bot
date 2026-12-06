"""Build static/map-plan.js (SDU main building, floors 1-3) for the campus map.

    python scripts/campus_map/build_plan.py

Inputs next to this script: rooms_trace.json (regions traced from the floor-1
plan of the SDU 3D tour, map units, 6167 wide) and footprint.json (the outer
outline). Wing rooms, the I wing east of H, the upper floors and the named
places are added below, from the official campus map and from students.
Edit this file and run it again instead of editing the generated JSON.
"""
import json
from pathlib import Path

HERE = Path(__file__).resolve().parent
trace = {r['id']: r for r in json.load(open(HERE / 'rooms_trace.json'))}
outline = json.load(open(HERE / 'footprint.json'))[0]['pts']
out_path = HERE.parent.parent / 'static' / 'map-plan.js'
IX = 990  # one wing spacing: D 1661, E 2630, F 3512, G 4495, H 5487 (x0 of the straight row)
assert [round(v) for v in outline[121]] == [6053, 1375] and [round(v) for v in outline[124]] == [6030, 1244]
I_OUTLINE = [[6053 + 914, 1375], [5977 + IX, 1218]] + [[x + IX, y] for x, y in (
    (5925, 556), (5813, 554), (5803, 539), (5797, 465), (5685, 467), (5684, 542), (5667, 560), (5485, 563))] + [
    [5482 + IX, 1262], [6030, 1262]]
outline = outline[:122] + I_OUTLINE + outline[124:]  # H's base notch becomes the corridor to the I wing

W, H = 7050, 2359  # 6167 = the 3D-tour plan; the I wing (east of H) needs more room


def flat(pts):
    return [int(round(v)) for p in pts for v in p]


def rect(x0, y0, x1, y1):
    return [[x0, y0], [x1, y0], [x1, y1], [x0, y1]]


def clip(poly, x0, y0, x1, y1):
    """Sutherland-Hodgman clip of a polygon by an axis-aligned rectangle."""
    def edge(points, inside, cut):
        res = []
        for i, cur in enumerate(points):
            prev = points[i - 1]
            if inside(cur):
                if not inside(prev):
                    res.append(cut(prev, cur))
                res.append(cur)
            elif inside(prev):
                res.append(cut(prev, cur))
        return res

    def at_x(x):
        return lambda a, b: [x, a[1] + (b[1] - a[1]) * (x - a[0]) / ((b[0] - a[0]) or 1e-9)]

    def at_y(y):
        return lambda a, b: [a[0] + (b[0] - a[0]) * (y - a[1]) / ((b[1] - a[1]) or 1e-9), y]

    p = [list(map(float, q)) for q in poly]
    p = edge(p, lambda q: q[0] >= x0, at_x(x0))
    p = edge(p, lambda q: q[0] <= x1, at_x(x1))
    p = edge(p, lambda q: q[1] >= y0, at_y(y0))
    p = edge(p, lambda q: q[1] <= y1, at_y(y1))
    return p


def region(i):
    return trace[i]['pts']


WINGS = {  # straight column x0, room walls (far end first), slanted rooms (106, 107, 108)
    'D': dict(x0=1661, straight=[22, 36, 44, 57, 62], slanted=[23, 34, 52], top=591, bottom=1241),
    'E': dict(x0=2630, straight=[25, 37, 45, 58, 63], slanted=[24, 35, 53], top=592, bottom=1242),
    'F': dict(x0=3512, straight=[20, 31, 42, 56, 60], slanted=[15, 30, 49], top=568, bottom=1229),
    'G': dict(x0=4495, straight=[16, 32, 43, 54, 61], slanted=[17, 28, 50], top=568, bottom=1229),
    'H': dict(x0=5487, straight=[18, None, None, None, None], slanted=[19, 29, 51], top=568, bottom=1229),
}
H_SPLIT = [rect(5492, 714, 5684, 835), rect(5492, 840, 5684, 961),
           rect(5492, 976, 5684, 1096), rect(5492, 1101, 5684, 1221)]  # H104..H101 (user's labels)

PLACE_OF = {  # room number -> place key (from the 3D tour)
    'E105': 'ielts', 'E107': 'extension', 'F105': 'studio', 'H108': 'aiLab',
}


def wing_rooms(floor):
    items = []
    for block, w in WINGS.items():
        numbers = [f'{block}{floor}{n:02d}' for n in (5, 4, 3, 2, 1)]
        polys = []
        for idx, rid in enumerate(w['straight']):
            if rid is None:
                polys.append(H_SPLIT[idx - 1])
            else:
                polys.append(region(rid))
        for number, poly in zip(numbers, polys):
            item = {'k': 'class', 'b': block, 'n': number, 'p': flat(poly)}
            place = PLACE_OF.get(number) if floor == 1 else None
            if place:
                item['pl'] = place
            items.append(item)
        for number, rid in zip((6, 7, 8), w['slanted']):
            code = f'{block}{floor}{number:02d}'
            kind = 'room' if number == 6 else 'class'
            item = {'k': kind, 'b': block, 'n': code, 'p': flat(region(rid))}
            place = PLACE_OF.get(code) if floor == 1 else None
            if place:
                item['pl'] = place
            items.append(item)
    return items


def wing_corridor_at(x0, top, bottom, block, reach=12):
    return {'k': 'hall', 'b': block, 'p': flat([[x0 + 205, top - 40], [x0 + 300, top - 40],
                                                 [x0 + 347, bottom + reach], [x0 + 205, bottom + reach]])}


def wing_corridor(block):
    w = WINGS[block]
    return wing_corridor_at(w['x0'], w['top'], w['bottom'], block)


CANTEEN = [
    {'k': 'place', 'b': 'F', 'pl': 'canteen', 'p': flat(clip(region(27), 3440, 1575, 4047, 2300))},
    {'k': 'place', 'b': 'F', 'pl': 'canteen', 'p': flat(region(125))},
]


def i_wing(floor):
    """Block I: a wing like D-H, one wing spacing east of H (students' description).
    The timetable has rooms up to I_13 on a floor, so 13 rooms in the wings' U order:
    01 by the main corridor up to 07 at the far end, then 08 back down to 13. Approximate."""
    x0, top, bottom = 5487 + IX, 568, 1229
    items = [wing_corridor_at(x0, top, bottom, 'I', reach=33),  # down to the corridor to H
             {'k': 'hall', 'b': 'I', 'ap': 1, 'p': flat(rect(6020, 1262, 5977 + IX - 10, 1372))},
             {'k': 'stair', 'b': 'I', 'p': flat(rect(5736 + IX, 545, 5788 + IX, 653))}]
    y0, y1, gap = 571, 1221, 6
    step = (y1 - y0 + gap) / 7
    for n in range(1, 8):  # straight row, 01 nearest the corridor
        bottom_y = y1 - (n - 1) * step
        items.append({'k': 'class', 'b': 'I', 'n': f'I{floor}{n:02d}', 'ap': 1,
                      'p': flat(rect(5492 + IX, bottom_y - step + gap, 5685 + IX, bottom_y))})
    def right(y):  # the slanted outer wall, as in H, minus the wall
        return 5977 + IX - (1218 - y) * (5977 - 5925) / (1218 - 556) - 14
    step = (y1 - y0 + gap) / 6
    for i, n in enumerate(range(8, 14)):  # the other row, 08 at the far end
        a = y0 + i * step
        b = a + step - gap
        items.append({'k': 'class', 'b': 'I', 'n': f'I{floor}{n:02d}', 'ap': 1,
                      'p': flat([[5812 + IX, a], [right(a), a], [right(b), b], [5812 + IX, b]])})
    return items


BLOCK_OF_ROOM = {}
for b, ids in {
    'A': [4, 6, 11, 21, 38, 41, 46, 47, 59, 64],
    'B': [39, 48, 68, 83],
    'C': [77, 78, 79, 84, 129],
    'D': [85, 89, 93, 101, 122, 123, 124, 126],
    'E': [82, 88, 94, 102, 103, 119, 120],
    'F': [14, 67, 74, 75, 92, 95, 97, 106, 115],
    'G': [65, 70, 71, 76, 86, 90, 96, 98, 100],
    'H': [66, 87, 91, 99, 110, 111, 112, 114, 116, 117, 127, 128],
}.items():
    for i in ids:
        BLOCK_OF_ROOM[i] = b

HALLS = {0: 'A', 9: 'G', 12: 'D', 13: 'E', 26: 'H', 27: 'F', 69: 'D', 105: 'C', 107: 'D'}
STAIRS = {7: 'E', 8: 'F', 10: 'H'}

floor1 = []
for i, b in HALLS.items():
    floor1.append({'k': 'hall', 'b': b, 'p': flat(region(i))})
for i, b in STAIRS.items():
    floor1.append({'k': 'stair', 'b': b, 'p': flat(region(i))})
for i, b in BLOCK_OF_ROOM.items():
    floor1.append({'k': 'room', 'b': b, 'p': flat(region(i))})
# Named places (3D tour panoramas inside them)
floor1 += [
    {'k': 'place', 'b': 'A', 'pl': 'redHall', 'p': flat(rect(468, 60, 1131, 545))},
    {'k': 'place', 'b': 'A', 'pl': 'researchHub', 'p': flat(region(5))},
    {'k': 'place', 'b': 'B', 'pl': 'library', 'p': flat(region(40))},
    {'k': 'place', 'b': 'B', 'pl': 'senate', 'p': flat(region(104))},
    {'k': 'place', 'b': 'C', 'pl': 'wifi', 'p': flat(region(109))},
    {'k': 'place', 'b': 'C', 'pl': 'digital', 'p': flat(region(130))},
    {'k': 'place', 'b': 'D', 'pl': 'store', 'p': flat(region(80))},
    {'k': 'place', 'b': 'E', 'pl': 'service', 'p': flat(region(81))},
] + CANTEEN + [
    {'k': 'room', 'b': 'F', 'p': flat(region(108))},
    {'k': 'place', 'b': 'G', 'pl': 'medical', 'p': flat(region(73))},
    {'k': 'place', 'b': 'G', 'pl': 'medical', 'p': flat(region(72))},
    {'k': 'place', 'b': 'G', 'pl': 'miniRedHall', 'p': flat(region(121))},
    {'k': 'place', 'b': 'G', 'pl': 'bioLab', 'p': flat(region(118))},
    {'k': 'place', 'b': 'G', 'pl': 'chemLab', 'p': flat(region(113))},
]
floor1 += wing_rooms(1)
floor1 += i_wing(1)

GALLERY = {'k': 'hall', 'b': 'E', 'p': flat(rect(1840, 1250, 6030, 1420))}


def upper(floor):
    items = [GALLERY] + [wing_corridor(b) for b in WINGS]
    items += [{'k': 'stair', 'b': b, 'p': flat(region(i))} for i, b in STAIRS.items()]
    items += wing_rooms(floor)
    # The angled building near G keeps its footprint upstairs; its rooms are not known yet.
    items += [{'k': 'room', 'b': 'G', 'p': flat(region(i))} for i in (113, 118, 121)]
    # Students: the library spans floors 1-3, the canteen is in the same place on every floor.
    items.append({'k': 'place', 'b': 'B', 'pl': 'library', 'p': flat(region(40))})
    items += CANTEEN
    items += i_wing(floor)
    return items


plan = {
    'v': 1, 'w': W, 'h': H,
    'outline': flat(outline),
    'floors': {'1': floor1, '2': upper(2), '3': upper(3)},
    # The round lecture halls ("бочки"): entrance on floor 1 and on floor 2.
    'barrels': [
        {'id': 'A', 'x': 1697, 'y': 1876, 'r': 186, 'b': 'D', 'rooms': ['D117', 'D218']},
        {'id': 'B', 'x': 2034, 'y': 1706, 'r': 138, 'b': 'D', 'rooms': ['D116', 'D217']},
        {'id': 'C', 'x': 2409, 'y': 1871, 'r': 170, 'b': 'D', 'rooms': ['D113', 'D214']},
        {'id': 'D', 'x': 2920, 'y': 1711, 'r': 136, 'b': 'E', 'rooms': ['E117', 'E221']},
    ],
    # Points without their own room on the plan
    'pois': [
        {'pl': 'entrance', 'f': 1, 'b': 'C', 'x': 735, 'y': 2228},
        {'pl': 'entrance2', 'f': 1, 'b': 'G', 'x': 4520, 'y': 2262},
        {'pl': 'counseling', 'f': 1, 'b': 'E', 'x': 2248, 'y': 1682},
        {'pl': 'market', 'f': 1, 'b': 'F', 'x': 4163, 'y': 1745},
    ],
    # Block letters, outside the building like on the university's map
    'blocks': {
        'A': [330, 215], 'B': [175, 1110], 'C': [520, 2290], 'D': [1764, 455], 'E': [2731, 455],
        'F': [3616, 440], 'G': [4598, 440], 'H': [5589, 440], 'I': [5589 + IX, 440],
    },
}

with open(out_path, 'w', encoding='utf-8') as fh:
    fh.write('/* SDU main building, floors 1-3, as vector data for the campus map (static/map.js).\n'
             '   Generated by scripts/campus_map/build_plan.py: edit the script, not this file.\n'
             '   Coordinates: map units of the floor-1 plan, x along the building (A..I), y across it.\n'
             '   Floor 1 was traced from a floor plan of the building; floors 2-3 repeat the wings (approximate).\n'
             '   Block I (east of H) and the canteen and library upstairs come from students; items with "ap"\n'
             '   are approximate. Room numbers: the official campus map and students. */\n')
    fh.write('window.SDU_PLAN = ')
    json.dump(plan, fh, separators=(',', ':'), ensure_ascii=False)
    fh.write(';\n')
print('floors', {k: len(v) for k, v in plan['floors'].items()})
