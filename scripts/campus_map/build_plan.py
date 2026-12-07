"""Build static/map-plan.js (SDU main building, floors 1-3) for the campus map.

    python scripts/campus_map/build_plan.py

Inputs next to this script: rooms_trace.json (regions traced from the floor-1
plan of the SDU 3D tour, map units, 6167 wide) and footprint.json (the outer
outline). That plan ends in the middle of H: H's hall, the angled building across
it and block I come from the university's campus map (pic below). Wing rooms, the
upper floors and the named places are added from that map and from students.
Edit this file and run it again instead of editing the generated JSON.
"""
import json
import math
from pathlib import Path

HERE = Path(__file__).resolve().parent
trace = {r['id']: r for r in json.load(open(HERE / 'rooms_trace.json'))}
outline = json.load(open(HERE / 'footprint.json'))[0]['pts']
out_path = HERE.parent.parent / 'static' / 'map-plan.js'


def pic(px, py):
    """A point of the university's campus map (the picture students sent on 07.12.2026, 943 x 2000 px,
    block I at its top) in plan units. Fitted on 16 points of H that both plans show; error: 5-8 units."""
    return [7534.91 - 3.9572 * py, 3.9813 * px - 735.55]


IX = 886  # block I repeats H's wing this far east: 224 px on the campus map
assert [round(v) for v in outline[88]] == [6028, 2158] and [round(v) for v in outline[126]] == [5977, 1218]
# East of the 3D-tour plan: the angled building's far side, block I, and back to H's slanted row.
EAST = [pic(*p) for p in ((714.3, 387.1), (708.6, 376.1), (712.9, 371.9), (679, 322.9), (672.1, 327.1),
                          (662.1, 312.9), (662.1, 160.7), (495.6, 160.7), (495.6, 169.6))] + [
    [x + IX, y] for x, y in ((5925, 556), (5813, 554), (5803, 539), (5797, 465), (5685, 467), (5684, 542),
                             (5667, 560), (5485, 563), (5482, 1238))] + [[5980, 1238]]
outline = outline[:89] + EAST + outline[126:]

W, H = 6980, 2359


def flat(pts):
    return [int(round(v)) for p in pts for v in p]


def inset(points, wall=7.5):
    """The polygon moved inwards on every side. The campus map draws one line between two rooms;
    the plan leaves a wall there, as the traced rooms have."""
    n = len(points)
    turn = math.copysign(1, sum(points[i - 1][0] * points[i][1] - points[i][0] * points[i - 1][1] for i in range(n)))
    sides = []
    for (ax, ay), (bx, by) in zip(points, points[1:] + points[:1]):
        length = math.hypot(bx - ax, by - ay)
        ux, uy = (bx - ax) / length, (by - ay) / length
        sides.append((ax - uy * turn * wall, ay + ux * turn * wall, ux, uy))
    moved = []
    for (px, py, pu, pv), (qx, qy, qu, qv) in zip(sides[-1:] + sides[:-1], sides):
        cross = pu * qv - pv * qu
        step = ((qx - px) * qv - (qy - py) * qu) / cross if abs(cross) > 1e-6 else math.hypot(qx - px, qy - py)
        moved.append([px + pu * step, py + pv * step])
    return moved


def drawn(points, wall=7.5):
    return flat(inset([pic(*p) for p in points], wall))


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


def wing_corridor(block):
    x0, top, bottom = (WINGS[block][key] for key in ('x0', 'top', 'bottom'))
    return {'k': 'hall', 'b': block, 'p': flat([[x0 + 205, top - 40], [x0 + 300, top - 40],
                                                 [x0 + 347, bottom + 12], [x0 + 205, bottom + 12]])}


CANTEEN = [
    {'k': 'place', 'b': 'F', 'pl': 'canteen', 'p': flat(clip(region(27), 3440, 1575, 4047, 2300))},
    {'k': 'place', 'b': 'F', 'pl': 'canteen', 'p': flat(region(125))},
]


# ---- H's hall and block I, in pixels of the campus map (pic) ----

def round_hall(a, b, steps=10):
    """The wall of H's round hall from angle a to b (degrees)."""
    angles = [math.radians(a + (b - a) * i / steps) for i in range(steps + 1)]
    return [(661.9 + 27.5 * math.cos(t), 415.7 + 27.5 * math.sin(t)) for t in angles]


H_HALL = [(532.6, 512.6), (590, 512.6), (590, 509.3), (657.9, 509.3), (650.4, 497.1), (617.9, 455)] + round_hall(
    130, -108, 28) + [(641.4, 398.6), (622.9, 371.4), (635, 363.6), (623.6, 349), (623.6, 330), (530.4, 330),
                      (530.4, 411.6), (516, 427), (482, 430), (482, 465.6), (532.6, 465.6)]
H_EAST = [  # the angled building across the hall; its room numbers are not known yet
    [(623.6, 312.9), (662.1, 312.9), (671.5, 327.1), (623.6, 327.1)],
    [(623.6, 327.1), (672.5, 327.1), (676.4, 333.6), (635, 363.6), (623.6, 349)],
    [(635, 363.6), (653.3, 389), (641.4, 398.6), (622.9, 371.4)],
    [(635, 363.6), (676.4, 333.6), (714.3, 387.1)] + round_hall(-21, -108),
    [(714.3, 387.1), (745.7, 431.4), (705.7, 458.1)] + round_hall(32, -21),
    [(705.7, 458.1), (691.4, 468.6)] + round_hall(70, 32, 4),
    [(691.4, 468.6), (650.4, 497.1), (617.9, 455)] + round_hall(130, 70, 7),
    [(495.6, 302.4), (530.4, 302.4), (530.4, 386), (495.6, 386)],  # between the H and I wings
    [(495.6, 386), (530.4, 386), (530.4, 411.6), (516, 427), (495.6, 428.4)],  # the corner of the H wing
]
I_HALL = [(530.4, 322.4), (623.6, 322.4), (623.6, 312.9), (599.7, 312.9), (599.7, 160.7), (532, 160.7), (532, 187),
          (516.6, 202.4), (495.6, 203.6), (318.8, 216.4), (318.8, 242), (532.6, 242), (532.6, 294), (530.4, 294.4)]
# Across I's hall, from the far end to H: one room, a large one with two doors and two numbers, one room.
I_EAST = {1: ('I109', 'I110', 'I111', 'I112'), 2: ('I210', 'I211', 'I212', 'I213'), 3: ('I309', 'I310', 'I311', 'I312')}


def i_block(floor):
    """Block I: a wing like D-H, the hall and the rooms across it, the same on every floor.
    Numbers: the timetable ("I 110, I 111" is one room) and the door signs on photos of the block:
    I102, I105, I112, I202, I203, I204, I302. 01-03 are the straight row, 03 at the far end; 04 and up the
    slanted row, back to the hall. How the slanted row is divided is approximate ("ap")."""
    items = [{'k': 'hall', 'b': 'I', 'p': drawn(I_HALL, 5)},
             {'k': 'stair', 'b': 'I', 'p': flat(rect(5736 + IX, 545, 5788 + IX, 653))},
             {'k': 'room', 'b': 'I', 'p': drawn([(495.6, 242), (532.6, 242), (532.6, 294), (495.6, 294)])},  # toilets
             {'k': 'room', 'b': 'I', 'p': drawn([(495.6, 162), (532, 162), (532, 187), (516.6, 202.4), (495.6, 203.6)])}]
    for n, y0, y1 in ((3, 571, 699), (2, 714, 961), (1, 976, 1221)):
        items.append({'k': 'class', 'b': 'I', 'n': f'I{floor}{n:02d}', 'p': flat(rect(5492 + IX, y0, 5685 + IX, y1))})

    def wall(left, right, share):
        return tuple(a + (b - a) * share for a, b in zip(left, right))
    first, double, second, last = I_EAST[floor]
    count = int(first[2:]) - 4
    for i in range(count):
        a, b = i / count, (i + 1) / count
        inner, outer = ((324.8, 216), (495.6, 203.6)), ((324.8, 183), (495.6, 169.6))
        items.append({'k': 'class', 'b': 'I', 'n': f'I{floor}{i + 4:02d}', 'ap': 1,
                      'p': drawn([wall(*inner, a), wall(*outer, a), wall(*outer, b), wall(*inner, b)])})
    for names, y0, y1 in (({'n': first}, 160.7, 200.6), ({'n': double, 'n2': second}, 200.6, 276.6), ({'n': last}, 276.6, 312.9)):
        items.append({'k': 'class', 'b': 'I', **names, 'p': drawn([(599.7, y0), (662.1, y0), (662.1, y1), (599.7, y1)])})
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
    'H': [66, 87, 91, 99, 110, 116],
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
floor1.append({'k': 'hall', 'b': 'H', 'p': drawn(H_HALL, 5)})
floor1 += [{'k': 'room', 'b': 'H', 'p': drawn(points)} for points in H_EAST]
floor1 += i_block(1)

GALLERY = {'k': 'hall', 'b': 'E', 'p': flat(rect(1840, 1250, 6364, 1420))}  # into I's hall


def upper(floor):
    items = [GALLERY] + [wing_corridor(b) for b in WINGS]
    items += [{'k': 'stair', 'b': b, 'p': flat(region(i))} for i, b in STAIRS.items()]
    items += wing_rooms(floor)
    # The angled building near G keeps its footprint upstairs; its rooms are not known yet.
    items += [{'k': 'room', 'b': 'G', 'p': flat(region(i))} for i in (113, 118, 121)]
    # Students: the library spans floors 1-3, the canteen is in the same place on every floor.
    items.append({'k': 'place', 'b': 'B', 'pl': 'library', 'p': flat(region(40))})
    items += CANTEEN
    items += i_block(floor)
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
             '   Floor 1 was traced from a floor plan of the building, the east of H and block I from the\n'
             '   university\'s campus map; floors 2-3 repeat the wings (approximate). The canteen and library\n'
             '   upstairs come from students. Room numbers: the campus map, door signs, the timetable, students.\n'
             '   "n2": the second number of one large room; "ap": approximate. */\n')
    fh.write('window.SDU_PLAN = ')
    json.dump(plan, fh, separators=(',', ':'), ensure_ascii=False)
    fh.write(';\n')
print('floors', {k: len(v) for k, v in plan['floors'].items()})
