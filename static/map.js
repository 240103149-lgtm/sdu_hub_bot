/* SDU Hub campus map: the main building, floors 1-3, from static/map-plan.js.

   Pan with a finger or the mouse, pinch / wheel / double-tap to zoom, search a
   room number ("D107", "Д107", "h 101"), a lecture-hall nickname ("A1") or a
   place ("library"). Classrooms that are free right now come from
   /api/rooms/now. Built with DOM calls only, no HTML strings.

   app.js loads this file the first time the Map tab opens and talks to it via
   window.SDUMap: mount(root, t), show(), relabel(), focus(query), knows(room). */
(() => {
  'use strict';
  const PLAN = window.SDU_PLAN;
  if (!PLAN) return;

  const NS = 'http://www.w3.org/2000/svg';
  const W = PLAN.w, H = PLAN.h;
  const FLOORS = ['1', '2', '3'];
  // Room letters typed on a Russian / Kazakh keyboard: "Д107" is D107.
  const CYRILLIC = { 'А': 'A', 'В': 'B', 'С': 'C', 'Д': 'D', 'Е': 'E', 'Ё': 'E', 'Ф': 'F', 'Г': 'G', 'Н': 'H', 'И': 'I', 'І': 'I', 'Һ': 'H' };
  const reducedMotion = () => window.matchMedia('(prefers-reduced-motion: reduce)').matches;

  let root = null, stage = null, svg = null, viewport = null, base = null, labelLayer = null;
  let t = () => '';
  let floor = '1', orient = 'h', scale = 1, tx = 0, ty = 0, fit = 1, fitted = false;
  let box = { width: 1, height: 1, left: 0, top: 0 };
  let labels = [], selected = null, free = null, freeOn = true, freeTimer = 0;
  const pointers = new Map();
  let gesture = null, lastTap = null, frame = 0, animation = 0;

  /* ------------------------------------------------------------ geometry -- */

  const pairs = (flat) => {
    const out = [];
    for (let i = 0; i + 1 < flat.length; i += 2) out.push([flat[i], flat[i + 1]]);
    return out;
  };
  const toView = ([x, y]) => (orient === 'h' ? [x, y] : [y, W - x]);
  const viewSize = () => (orient === 'h' ? [W, H] : [H, W]);
  const pointsAttr = (pts) => pts.map((p) => toView(p).map(Math.round).join(',')).join(' ');

  function bounds(pts) {
    const xs = pts.map((p) => p[0]), ys = pts.map((p) => p[1]);
    return [Math.min(...xs), Math.min(...ys), Math.max(...xs), Math.max(...ys)];
  }
  function inside([x, y], pts) {
    let hit = false;
    for (let i = 0, j = pts.length - 1; i < pts.length; j = i++) {
      const [xi, yi] = pts[i], [xj, yj] = pts[j];
      if ((yi > y) !== (yj > y) && x < ((xj - xi) * (y - yi)) / (yj - yi) + xi) hit = !hit;
    }
    return hit;
  }
  function centroid(pts) {
    let area = 0, cx = 0, cy = 0;
    pts.forEach(([x0, y0], i) => {
      const [x1, y1] = pts[(i + 1) % pts.length];
      const f = x0 * y1 - x1 * y0;
      area += f; cx += (x0 + x1) * f; cy += (y0 + y1) * f;
    });
    const [minX, minY, maxX, maxY] = bounds(pts);
    const middle = [(minX + maxX) / 2, (minY + maxY) / 2];
    if (Math.abs(area) < 1) return middle;
    const c = [cx / (3 * area), cy / (3 * area)];
    return inside(c, pts) ? c : middle;
  }

  /* ---------------------------------------------------------------- data -- */

  // Every drawable thing per floor, in plan coordinates.
  const shapes = Object.fromEntries(FLOORS.map((f) => [f, []]));
  let serial = 0;
  FLOORS.forEach((f) => {
    (PLAN.floors[f] || []).forEach((item) => {
      const pts = pairs(item.p);
      if (pts.length < 3) return;
      shapes[f].push({ id: 's' + serial++, floor: f, k: item.k, b: item.b, n: item.n || null, n2: item.n2 || null, pl: item.pl || null,
        pts, c: centroid(pts), bb: bounds(pts) });
    });
  });
  // The round lecture halls ("бочки"): A1 is D117 on floor 1, A2 is D218 on floor 2.
  const barrels = [];
  (PLAN.barrels || []).forEach((barrel) => {
    barrel.rooms.forEach((code, i) => {
      const f = String(i + 1);
      const shape = { id: 's' + serial++, floor: f, k: 'barrel', b: barrel.b, n: code, alias: barrel.id + (i + 1),
        barrel: barrel.id, cx: barrel.x, cy: barrel.y, r: barrel.r, c: [barrel.x, barrel.y],
        bb: [barrel.x - barrel.r, barrel.y - barrel.r, barrel.x + barrel.r, barrel.y + barrel.r] };
      barrels.push(shape);
      if (shapes[f]) shapes[f].push(shape);
    });
  });
  const outline = pairs(PLAN.outline || []);
  const allShapes = () => FLOORS.flatMap((f) => shapes[f]);

  const codeOf = (text) => String(text || '').toUpperCase().replace(/[А-ЯЁІҺ]/g, (c) => CYRILLIC[c] || c).replace(/[\s._\-–—·]/g, '');
  const placeName = (key) => (t('mapPlaces') || {})[key] || key;
  // One large room can have two numbers: "I110, I111", as in the timetable.
  const roomName = (s) => [s.n, s.n2].filter(Boolean).join(', ');

  /* Timetable rooms the plan does not draw, with where they are (room_finder.OFF_PLAN).
     Floor 0 is not drawn: the card says the floor, the map shows floor 1 of the block. */
  const OFF_PLAN = {
    H01: ['H', '0', 'mapHintOppositeH'], H02: ['H', '0', 'mapHintOppositeH'], H03: ['H', '0', 'mapHintOppositeH'],
    H111: ['H', '1', 'mapHintOppositeH'], SH5: ['H', '0', 'mapHintUnderH107'],
  };
  /* A room the plan does not draw (H01, H111): its block and floor. */
  function roughRoom(code) {
    if (OFF_PLAN[code]) {
      const [block, level, hint] = OFF_PLAN[code];
      return { code, block, floor: level, hint };
    }
    const match = /^([A-I])(\d{2,3})$/.exec(code);
    if (!match) return null;
    const level = match[2].length === 3 ? match[2][0] : match[2][0] === '0' ? '0' : '1';
    if (!FLOORS.includes(level) && level !== '0') return null;
    return { code, block: match[1], floor: level };
  }

  function search(query) {
    const code = codeOf(String(query || '').split(',')[0]);  // "I 110, I 111" in the timetable
    const text = String(query || '').trim().toLocaleLowerCase();
    if (!code && !text) return [];
    const hits = [];
    const seen = new Set();
    const add = (score, entry) => { if (!seen.has(entry.key)) { seen.add(entry.key); hits.push([score, entry]); } };
    allShapes().forEach((s) => {
      if (s.n) {
        const keys = [s.n, s.n2, s.alias].filter(Boolean);
        let score = 0;
        if (keys.includes(code)) score = 100;
        else if (code.length >= 2 && keys.some((k) => k.startsWith(code))) score = 60 - s.n.length;
        if (score) add(score, { key: s.n, shape: s });
      }
      if (s.pl && text.length >= 2) {
        const name = placeName(s.pl).toLocaleLowerCase();
        if (name.includes(text)) add(name.startsWith(text) ? 55 : 45, { key: s.pl + s.floor, shape: s });
      }
    });
    (PLAN.pois || []).forEach((poi) => {
      const name = placeName(poi.pl).toLocaleLowerCase();
      if (text.length >= 2 && name.includes(text)) add(name.startsWith(text) ? 55 : 45, { key: poi.pl, poi });
    });
    // A room the plan does not draw (H01, H111) only when nothing drawn matches.
    const rough = roughRoom(code);
    if (rough && !hits.length) add(70, { key: code, rough });
    return hits.sort((a, b) => b[0] - a[0] || a[1].key.localeCompare(b[1].key, 'en', { numeric: true }))
      .slice(0, 8).map(([, entry]) => entry);
  }

  /* -------------------------------------------------------------- render -- */

  const svgEl = (tag, attrs, parent) => {
    const node = document.createElementNS(NS, tag);
    Object.entries(attrs || {}).forEach(([key, value]) => node.setAttribute(key, value));
    if (parent) parent.append(node);
    return node;
  };

  function labelFor(s) {
    if (s.k === 'barrel') return s.alias;
    if (s.pl) return placeName(s.pl);
    if (s.k === 'class' || (s.k === 'room' && s.n)) return s.n;
    return '';
  }

  // Labels sit on their alphabetic baseline, moved down by half the height of a capital
  // (dy) so they are centred: Safari ignores dominant-baseline on a <tspan>, which used to
  // push a barrel's room code into its name.
  const CENTER = '0.35em';
  // Two lines, in px: the baseline of the first one, the distance to the second one.
  const BARREL_LINES = ['-1', '11'];  // "A1" and under it "D117"
  const ROOM_LINES = ['-2.5', '13'];  // "I110" and under it "I111"

  function addLabel(text, planPoint, size, options = {}) {
    const node = svgEl('text', { class: 'map-label' + (options.className ? ' ' + options.className : ''), 'text-anchor': 'middle', dy: CENTER }, labelLayer);
    node.textContent = text;
    const lines = options.ring ? BARREL_LINES : ROOM_LINES;
    let sub = null;
    if (options.sub) {
      sub = svgEl('tspan', { x: '0', dy: lines[1], class: 'map-sublabel' }, node);
      sub.textContent = options.sub;
      sub.style.display = 'none';
    }
    const [vx, vy] = toView(planPoint);
    const [w, h] = size;
    labels.push({ node, sub, subShown: false, firstLine: lines[0], at: [vx, vy], w, h, tw: text.length * (options.big ? 9 : 7.2) + 8, th: sub ? 28 : 16,
      ring: !!options.ring, always: !!options.always, shape: options.shape || null, block: options.block || null });
    return node;
  }

  function render() {
    base.replaceChildren();
    labelLayer.replaceChildren();
    labels = [];
    const [vw, vh] = viewSize();
    svg.setAttribute('data-orient', orient);
    svgEl('rect', { x: -4000, y: -4000, width: vw + 8000, height: vh + 8000, class: 'map-ground' }, base);
    svgEl('polygon', { points: pointsAttr(outline), class: 'map-outline' + (floor === '1' ? '' : ' ghost') }, base);
    const order = { hall: 0, stair: 1, room: 2, place: 3, class: 4, barrel: 5 };
    [...shapes[floor]].sort((a, b) => order[a.k] - order[b.k]).forEach((s) => {
      let node;
      if (s.k === 'barrel') {
        const [cx, cy] = toView([s.cx, s.cy]);
        node = svgEl('circle', { cx: Math.round(cx), cy: Math.round(cy), r: s.r, class: `map-shape k-barrel b-${s.b}` }, base);
      } else {
        node = svgEl('polygon', { points: pointsAttr(s.pts), class: `map-shape k-${s.k} b-${s.b}` }, base);
      }
      node.dataset.id = s.id;
      s.node = node;
      if (s.n || s.pl) node.classList.add('map-hit');
      const text = labelFor(s);
      if (text) {
        const [x0, y0, x1, y1] = s.bb;
        const size = orient === 'h' ? [x1 - x0, y1 - y0] : [y1 - y0, x1 - x0];
        s.label = addLabel(text, s.c, size, { shape: s, sub: s.k === 'barrel' ? s.n : s.n2, ring: s.k === 'barrel', className: 'k-' + s.k });
      } else s.label = null;
    });
    // On the upper floors the barrels' roofs, so the building still reads.
    if (floor === '3') barrels.filter((s) => s.floor === '1').forEach((s) => {
      const [cx, cy] = toView([s.cx, s.cy]);
      svgEl('circle', { cx: Math.round(cx), cy: Math.round(cy), r: s.r, class: 'map-shape k-roof' }, base);
    });
    Object.entries(PLAN.blocks || {}).forEach(([letter, point]) => {
      const [vx, vy] = toView(point);
      svgEl('circle', { cx: Math.round(vx), cy: Math.round(vy), r: 1, class: 'map-anchor' }, base);
      addLabel(letter, point, [0, 0], { always: true, big: true, className: 'map-block b-' + letter, block: letter });
    });
    (PLAN.pois || []).filter((poi) => String(poi.f) === floor).forEach((poi) => {
      addLabel('● ' + placeName(poi.pl), [poi.x, poi.y], [300, 120], { className: 'map-poi' });
    });
    paintFree();
    paintSelection();
    schedule();
  }

  function update() {
    frame = 0;
    viewport.setAttribute('transform', `translate(${tx.toFixed(1)} ${ty.toFixed(1)}) scale(${scale.toFixed(5)})`);
    const zoomedOut = scale < fit * 1.6;
    labels.forEach((label) => {
      const chosen = label.shape && selected && selected.shape === label.shape;
      let show, withSub = false;
      if (label.ring) {  // a barrel: "B1" whenever its circle holds it, "D116" under it when there is room
        const across = label.w * scale;
        show = chosen || across >= 16;
        withSub = chosen || across >= 44;
      } else {
        show = label.always || chosen || (label.w * scale >= label.tw && label.h * scale >= label.th);
        withSub = show;  // both numbers of a room, or none
      }
      if (label.block && !zoomedOut) show = scale < fit * 3.5;  // the block letters fade as rooms appear
      if (label.sub && withSub !== label.subShown) {
        label.subShown = withSub;
        label.sub.style.display = withSub ? '' : 'none';
        label.node.setAttribute('dy', withSub ? label.firstLine : CENTER);
      }
      label.node.style.display = show ? '' : 'none';
      if (show) label.node.setAttribute('transform', `translate(${(label.at[0] * scale + tx).toFixed(1)} ${(label.at[1] * scale + ty).toFixed(1)})`);
    });
    root.querySelector('.map-zoom-in').disabled = scale >= maxScale() - 1e-9;
    root.querySelector('.map-zoom-out').disabled = scale <= minScale() + 1e-9;
  }
  const schedule = () => { if (!frame) frame = requestAnimationFrame(update); };

  /* ------------------------------------------------------------ pan, zoom -- */

  const minScale = () => fit * 0.75;
  const maxScale = () => fit * 14;
  const clampScale = (value) => Math.min(maxScale(), Math.max(minScale(), value));
  function clampPan() {
    const [vw, vh] = viewSize();
    // Some of the building always crosses the middle of the screen.
    tx = Math.min(box.width / 2, Math.max(box.width / 2 - vw * scale, tx));
    ty = Math.min(box.height / 2, Math.max(box.height / 2 - vh * scale, ty));
  }
  function zoomAt(factor, sx = box.width / 2, sy = box.height / 2) {
    const next = clampScale(scale * factor);
    const ratio = next / scale;
    tx = sx - (sx - tx) * ratio;
    ty = sy - (sy - ty) * ratio;
    scale = next;
    clampPan();
    schedule();
  }
  function fitView(animate = false) {
    const [vw, vh] = viewSize();
    const area = visibleArea();
    const aw = area.right - area.left, ah = area.bottom - area.top;
    fit = Math.min(aw / vw, ah / vh) * 0.96;
    const target = fit, x = area.left + (aw - vw * fit) / 2, y = area.top + (ah - vh * fit) / 2;
    if (animate) animateTo(target, x, y); else { scale = target; tx = x; ty = y; schedule(); }
  }
  function animateTo(targetScale, targetX, targetY) {
    cancelAnimationFrame(animation);
    if (reducedMotion()) { scale = targetScale; tx = targetX; ty = targetY; schedule(); return; }
    const from = { scale, tx, ty }, started = performance.now(), duration = 420;
    const step = (now) => {
      const p = Math.min(1, (now - started) / duration);
      const e = 1 - Math.pow(1 - p, 3);
      scale = from.scale + (targetScale - from.scale) * e;
      tx = from.tx + (targetX - from.tx) * e;
      ty = from.ty + (targetY - from.ty) * e;
      update();
      if (p < 1) animation = requestAnimationFrame(step);
    };
    animation = requestAnimationFrame(step);
  }
  function lookAt(planBox, minimum = 2.6) {
    const [x0, y0, x1, y1] = planBox;
    const [a, b] = toView([x0, y0]), [c, d] = toView([x1, y1]);
    const w = Math.abs(c - a) || 1, h = Math.abs(d - b) || 1;
    const area = visibleArea(true);
    const aw = area.right - area.left, ah = area.bottom - area.top;
    // About a third of what is visible, so the corridor and the neighbouring rooms stay in view.
    const target = clampScale(Math.max(fit * minimum, Math.min(aw * 0.3 / w, ah * 0.3 / h, fit * 7)));
    const cx = (a + c) / 2, cy = (b + d) / 2;
    animateTo(target, (area.left + area.right) / 2 - cx * target, (area.top + area.bottom) / 2 - cy * target);
  }

  /* The part of the stage that the floating search, floor rail, tab bar (phones) and,
     with withSheet, the room card leave visible: stage pixels. */
  function visibleArea(withSheet = false) {
    const stageBox = stage.getBoundingClientRect();
    const area = { left: 12, top: 12, right: box.width - 12, bottom: box.height - 12 };
    const below = (selector) => {
      const node = root.querySelector(selector);
      return node && !node.hidden && node.getClientRects().length ? node.getBoundingClientRect() : null;
    };
    const search = below('.map-top');
    if (search) area.top = Math.max(area.top, search.bottom - stageBox.top + 10);
    const rail = below('.map-rail');
    if (rail) area.right = Math.min(area.right, rail.left - stageBox.left - 8);
    const bar = document.querySelector('.tabbar');
    const barBox = bar && bar.getClientRects().length && getComputedStyle(bar).display !== 'none' ? bar.getBoundingClientRect() : null;
    if (barBox && barBox.height) area.bottom = Math.min(area.bottom, barBox.top - stageBox.top - 10);
    const sheet = withSheet ? below('.map-sheet') : null;
    if (sheet && box.width < 700) area.bottom = Math.min(area.bottom, sheet.top - stageBox.top - 10);
    if (area.bottom - area.top < 120) area.top = Math.max(0, area.bottom - 120);  // a very short window
    if (area.right - area.left < 120) area.left = Math.max(0, area.right - 120);
    return area;
  }

  const local = (event) => [event.clientX - box.left, event.clientY - box.top];
  function measure() {
    const rect = stage.getBoundingClientRect();
    box = { width: rect.width || 1, height: rect.height || 1, left: rect.left, top: rect.top };
  }

  function onPointerDown(event) {
    if (event.target.closest('.map-ui') || event.button > 0) return;
    measure();
    stage.setPointerCapture(event.pointerId);
    pointers.set(event.pointerId, local(event));
    cancelAnimationFrame(animation);
    if (pointers.size === 1) {
      const [x, y] = local(event);
      gesture = { kind: 'pan', x, y, tx, ty, moved: false, started: performance.now(), hit: event.target.closest('.map-hit') };
    } else if (pointers.size === 2) startPinch();
  }
  function startPinch() {
    const [[ax, ay], [bx, by]] = [...pointers.values()];
    const mx = (ax + bx) / 2, my = (ay + by) / 2;
    gesture = { kind: 'pinch', distance: Math.hypot(ax - bx, ay - by) || 1, scale, point: [(mx - tx) / scale, (my - ty) / scale], moved: true };
  }
  function onPointerMove(event) {
    if (!pointers.has(event.pointerId) || !gesture) return;
    pointers.set(event.pointerId, local(event));
    if (gesture.kind === 'pinch' && pointers.size >= 2) {
      const [[ax, ay], [bx, by]] = [...pointers.values()];
      const mx = (ax + bx) / 2, my = (ay + by) / 2;
      scale = clampScale(gesture.scale * Math.hypot(ax - bx, ay - by) / gesture.distance);
      tx = mx - gesture.point[0] * scale;
      ty = my - gesture.point[1] * scale;
    } else if (gesture.kind === 'pan') {
      const [x, y] = local(event);
      if (Math.hypot(x - gesture.x, y - gesture.y) > 6) gesture.moved = true;
      tx = gesture.tx + (x - gesture.x);
      ty = gesture.ty + (y - gesture.y);
    }
    clampPan();
    schedule();
  }
  function onPointerUp(event) {
    if (!pointers.has(event.pointerId)) return;
    const point = local(event);
    pointers.delete(event.pointerId);
    if (pointers.size === 1) {  // one finger lifted from a pinch: carry on panning
      const [x, y] = [...pointers.values()][0];
      gesture = { kind: 'pan', x, y, tx, ty, moved: true, started: 0 };
      return;
    }
    if (pointers.size || !gesture) return;
    const tap = gesture.kind === 'pan' && !gesture.moved && performance.now() - gesture.started < 500;
    const hit = gesture.hit;
    gesture = null;
    if (!tap || event.type === 'pointercancel') return;
    const now = performance.now();
    if (lastTap && now - lastTap.time < 320 && Math.hypot(point[0] - lastTap.x, point[1] - lastTap.y) < 30) {
      lastTap = null;
      zoomAt(2, point[0], point[1]);
      return;
    }
    lastTap = { time: now, x: point[0], y: point[1] };
    const shape = hit && shapes[floor].find((s) => s.id === hit.dataset.id);
    if (shape) select({ shape }, false); else if (selected) clearSelection();
  }
  function onWheel(event) {
    event.preventDefault();
    measure();
    const [x, y] = local(event);
    const mouseWheel = event.deltaMode === 1 || (event.deltaX === 0 && Math.abs(event.deltaY) >= 40 && Number.isInteger(event.deltaY));
    if (event.ctrlKey || mouseWheel) zoomAt(Math.exp(-event.deltaY * (event.ctrlKey ? 0.01 : 0.0022)), x, y);
    else { tx -= event.deltaX; ty -= event.deltaY; clampPan(); schedule(); }
  }
  function onKey(event) {
    if (event.target !== stage) return;
    const moves = { ArrowLeft: [80, 0], ArrowRight: [-80, 0], ArrowUp: [0, 80], ArrowDown: [0, -80] };
    if (moves[event.key]) { tx += moves[event.key][0]; ty += moves[event.key][1]; clampPan(); schedule(); }
    else if (event.key === '+' || event.key === '=') zoomAt(1.4);
    else if (event.key === '-') zoomAt(1 / 1.4);
    else if (event.key === '0') fitView(true);
    else if (event.key === 'Escape') clearSelection();
    else return;
    event.preventDefault();
  }

  /* ------------------------------------------------------- floors, select -- */

  function setFloor(next, keepSelection = false) {
    if (!FLOORS.includes(next)) return;
    floor = next;
    if (!keepSelection && selected && selected.floor !== floor) clearSelection();
    root.querySelectorAll('.map-floor').forEach((button) => {
      const on = button.dataset.floor === floor;
      button.setAttribute('aria-checked', String(on));
      button.tabIndex = on ? 0 : -1;
    });
    root.querySelector('.map-rail').style.setProperty('--floor-index', String(FLOORS.length - FLOORS.indexOf(floor) - 1));
    render();
  }

  function clearSelection(closeSheet = true) {
    selected = null;
    paintSelection();
    if (closeSheet) setSheet(false);
    schedule();
  }
  function paintSelection() {
    base.querySelectorAll('.is-selected, .is-block').forEach((node) => node.classList.remove('is-selected', 'is-block'));
    if (!selected || selected.floor !== floor) return;
    if (selected.shape && selected.shape.node) selected.shape.node.classList.add('is-selected');
    if (selected.block) shapes[floor].filter((s) => s.b === selected.block && s.node).forEach((s) => s.node.classList.add('is-block'));
  }

  /* entry: {shape} | {rough: {code, block, floor}} | {poi} */
  function select(entry, move = true) {
    let target = null;  // [plan box, minimum zoom]
    if (entry.shape) {
      const s = entry.shape;
      if (s.floor !== floor) setFloor(s.floor, true);
      selected = { shape: s, floor: s.floor };
      if (move) target = [s.bb];
    } else if (entry.rough) {
      const { block, floor: level } = entry.rough;
      const shown = FLOORS.includes(level) ? level : '1';  // floor 0 is not drawn
      if (shown !== floor) setFloor(shown, true);
      selected = { block, floor: level, code: entry.rough.code, hint: entry.rough.hint };
      const members = shapes[shown].filter((s) => s.b === block);
      const anchor = (PLAN.blocks || {})[block];
      const boxes = members.length ? members.map((s) => s.bb) : anchor ? [[anchor[0] - 300, anchor[1] - 300, anchor[0] + 300, anchor[1] + 300]] : [];
      if (move && boxes.length) target = [[Math.min(...boxes.map((b) => b[0])), Math.min(...boxes.map((b) => b[1])),
        Math.max(...boxes.map((b) => b[2])), Math.max(...boxes.map((b) => b[3]))], 1.2];
    } else if (entry.poi) {
      const poi = entry.poi;
      if (String(poi.f) !== floor) setFloor(String(poi.f), true);
      selected = { poi, floor: String(poi.f), block: null };
      if (move) target = [[poi.x - 250, poi.y - 250, poi.x + 250, poi.y + 250]];
    }
    paintSelection();
    showSheet();
    if (target) lookAt(...target);
    schedule();
  }

  function freeState(code) {
    if (!free || !code || !['now', 'next'].includes(free.status)) return null;
    if (Object.prototype.hasOwnProperty.call(free.free, code)) {
      const until = free.free[code];
      return { free: true, text: until ? t('mapFreeUntil').replace('{time}', until) : t('mapFreeRest') };
    }
    if (free.rooms.has(code)) return { free: false, text: t('mapBusy') };
    return null;
  }

  function showSheet() {
    const sheet = root.querySelector('.map-sheet');
    const body = sheet.querySelector('.map-sheet-body');
    body.replaceChildren();
    if (!selected) { setSheet(false); return; }
    const add = (tag, className, text) => { const node = document.createElement(tag); if (className) node.className = className; node.textContent = text; body.append(node); return node; };
    const s = selected.shape;
    const block = s ? s.b : selected.poi ? selected.poi.b : selected.block;
    const level = selected.floor;
    let title = selected.code || '';
    if (s) title = s.pl ? placeName(s.pl) : roomName(s);
    if (selected.poi) title = placeName(selected.poi.pl);
    const badge = add('span', 'map-sheet-block b-' + block, block);
    badge.setAttribute('aria-hidden', 'true');
    add('h3', 'map-sheet-title', title);
    const facts = [t('mapBlock').replace('{block}', block), t('mapFloorN').replace('{floor}', level)];
    if (s && s.k === 'barrel') facts.push(t('mapBarrel').replace('{name}', s.alias));
    else if (s && s.pl && s.n) facts.push(s.n);
    add('p', 'map-sheet-facts', facts.join(' · '));
    const state = freeState(s ? s.n : selected.code);
    if (state) add('p', 'map-sheet-status ' + (state.free ? 'is-free' : 'is-busy'), state.text);
    if (selected.code && !s) {
      if (selected.hint) add('p', 'map-sheet-note', t(selected.hint));
      add('p', 'map-sheet-note', t('mapNotOnPlan').replace('{block}', block).replace('{floor}', level));
    }
    setSheet(true);
  }
  // On phones the open card spans the bottom, where the zoom buttons are: the CSS hides them meanwhile.
  function setSheet(open) {
    root.querySelector('.map-sheet').hidden = !open;
    root.classList.toggle('has-sheet', open);
  }

  /* ---------------------------------------------------------- free rooms -- */

  async function loadFree() {
    try {
      const response = await fetch('/api/rooms/now', { cache: 'no-store' });
      if (!response.ok) throw new Error();
      const data = await response.json();
      if (!data || typeof data.free !== 'object') throw new Error();
      free = { ...data, rooms: new Set(data.rooms || []) };
    } catch { free = null; }
    paintFree();
    if (selected) showSheet();
  }
  function paintFree() {
    const chip = root.querySelector('.map-free');
    const active = free && ['now', 'next'].includes(free.status);
    let count = 0;
    shapes[floor].forEach((s) => {
      if (!s.node) return;
      const state = active && freeOn ? freeState(s.n) : null;
      s.node.classList.toggle('is-free', !!(state && state.free));
      if (state && state.free) count++;
    });
    const total = active ? Object.keys(free.free).filter((code) => /^[A-I]\d/.test(code)).length : 0;
    chip.disabled = !active;
    chip.setAttribute('aria-pressed', String(!!(active && freeOn)));
    chip.querySelector('.map-free-text').textContent = !free ? t('mapFreeUnknown')
      : !active ? t('mapNoClasses')
      : (free.status === 'now' ? t('mapFreeNow') : t('mapFreeNext').replace('{time}', free.start)) + ' · ' + total;
    chip.title = active ? t('mapFreeHint').replace('{count}', String(count)) : '';
  }

  /* -------------------------------------------------------------- search -- */

  function renderResults(list, query) {
    const panel = root.querySelector('.map-results');
    panel.replaceChildren();
    const input = root.querySelector('.map-search input');
    if (!query.trim()) { panel.hidden = true; input.setAttribute('aria-expanded', 'false'); return; }
    if (!list.length) {
      const empty = document.createElement('p');
      empty.className = 'map-result-empty';
      empty.textContent = t('mapNoResults');
      panel.append(empty);
    }
    list.forEach((entry, i) => {
      const button = document.createElement('button');
      button.type = 'button';
      button.className = 'map-result';
      button.id = 'map-result-' + i;
      button.setAttribute('role', 'option');
      const s = entry.shape;
      const block = s ? s.b : entry.poi ? entry.poi.b : entry.rough.block;
      const level = s ? s.floor : entry.poi ? String(entry.poi.f) : entry.rough.floor;
      const mark = document.createElement('span');
      mark.className = 'map-result-block b-' + block;
      mark.textContent = block;
      const name = document.createElement('strong');
      name.textContent = s ? (s.k === 'barrel' ? s.n + ' · ' + s.alias : s.pl ? placeName(s.pl) : roomName(s)) : entry.poi ? placeName(entry.poi.pl) : entry.rough.code;
      const where = document.createElement('span');
      where.textContent = t('mapFloorN').replace('{floor}', level) + (entry.rough ? ' · ' + t('mapRough') : '');
      button.append(mark, name, where);
      button.addEventListener('click', () => {
        panel.hidden = true;
        input.setAttribute('aria-expanded', 'false');
        input.blur();
        select(entry);
      });
      panel.append(button);
    });
    panel.hidden = false;
    input.setAttribute('aria-expanded', 'true');
  }

  /* ---------------------------------------------------------------- mount -- */

  function chooseOrientation() {
    const next = box.width < box.height * 0.95 ? 'v' : 'h';
    if (next !== orient || !fitted) {
      orient = next;
      render();
      fitView();
      fitted = true;
      if (selected) {
        const s = selected.shape;
        if (s) lookAt(s.bb);
      }
    }
  }

  function mount(element, translate) {
    if (root) return;
    root = element;
    t = translate;
    stage = root.querySelector('.map-stage');
    svg = svgEl('svg', { class: 'map-svg', role: 'img' });
    viewport = svgEl('g', { class: 'map-viewport' }, svg);
    base = svgEl('g', {}, viewport);
    labelLayer = svgEl('g', { class: 'map-labels' }, svg);
    stage.prepend(svg);

    stage.addEventListener('pointerdown', onPointerDown);
    stage.addEventListener('pointermove', onPointerMove);
    stage.addEventListener('pointerup', onPointerUp);
    stage.addEventListener('pointercancel', onPointerUp);
    stage.addEventListener('wheel', onWheel, { passive: false });
    stage.addEventListener('keydown', onKey);

    root.querySelectorAll('.map-floor').forEach((button) => {
      button.addEventListener('click', () => setFloor(button.dataset.floor));
      button.addEventListener('keydown', (event) => {
        const step = { ArrowUp: 1, ArrowRight: 1, ArrowDown: -1, ArrowLeft: -1 }[event.key];
        if (!step) return;
        event.preventDefault();
        const next = FLOORS[Math.min(FLOORS.length - 1, Math.max(0, FLOORS.indexOf(floor) + step))];
        setFloor(next);
        root.querySelector(`.map-floor[data-floor="${next}"]`).focus();
      });
    });
    root.querySelector('.map-zoom-in').addEventListener('click', () => zoomAt(1.5));
    root.querySelector('.map-zoom-out').addEventListener('click', () => zoomAt(1 / 1.5));
    root.querySelector('.map-fit').addEventListener('click', () => fitView(true));
    root.querySelector('.map-free').addEventListener('click', () => { freeOn = !freeOn; paintFree(); });
    root.querySelector('.map-sheet-close').addEventListener('click', () => clearSelection());

    const input = root.querySelector('.map-search input');
    input.addEventListener('input', () => renderResults(search(input.value), input.value));
    input.addEventListener('focus', () => { if (input.value.trim()) renderResults(search(input.value), input.value); });
    input.addEventListener('keydown', (event) => {
      const options = [...root.querySelectorAll('.map-result')];
      if (event.key === 'Enter') {
        event.preventDefault();
        const first = search(input.value)[0];
        if (first) { renderResults([], ''); input.blur(); select(first); }
      } else if (event.key === 'ArrowDown' && options.length) {
        event.preventDefault();
        options[0].focus();
      } else if (event.key === 'Escape') {
        input.value = '';
        renderResults([], '');
      }
    });
    root.querySelector('.map-results').addEventListener('keydown', (event) => {
      const options = [...root.querySelectorAll('.map-result')];
      const i = options.indexOf(document.activeElement);
      if (event.key === 'ArrowDown' && i >= 0) { event.preventDefault(); (options[i + 1] || options[i]).focus(); }
      if (event.key === 'ArrowUp' && i >= 0) { event.preventDefault(); (i ? options[i - 1] : input).focus(); }
      if (event.key === 'Escape') { renderResults([], ''); input.focus(); }
    });
    document.addEventListener('pointerdown', (event) => {
      // The list is a sibling of the box: a press on a result must not hide it before its click.
      if (event.target.closest('.map-search, .map-results')) return;
      root.querySelector('.map-results').hidden = true;
      input.setAttribute('aria-expanded', 'false');
    });

    if ('ResizeObserver' in window) {
      new ResizeObserver(() => {
        if (!root.offsetParent) return;
        const before = box;
        measure();
        // Taller: the Telegram mini app was expanded. Only shorter: the on-screen keyboard, the map stays.
        if (!fitted || Math.abs(before.width - box.width) > 1 || box.height > before.height + 1) {
          const wasFit = Math.abs(scale - fit) < 1e-9;
          chooseOrientation();
          if (wasFit) fitView();
          else { clampPan(); schedule(); }
        }
      }).observe(stage);
    }
    setFloor('1');
    relabel();
  }

  function show() {
    if (!root) return;
    measure();
    chooseOrientation();
    if (!free) loadFree();
    clearInterval(freeTimer);
    freeTimer = setInterval(() => { if (root.offsetParent) loadFree(); else clearInterval(freeTimer); }, 5 * 60 * 1000);
  }

  function relabel() {
    if (!root) return;
    svg.setAttribute('aria-label', t('mapAria'));
    root.querySelectorAll('.map-floor').forEach((button) => button.setAttribute('aria-label', t('mapFloorN').replace('{floor}', button.dataset.floor)));
    render();
    if (selected) showSheet();
    const input = root.querySelector('.map-search input');
    if (input.value.trim()) renderResults(search(input.value), input.value);
  }

  function focus(query) {
    const [first] = search(query);
    if (!first) return false;
    select(first);
    return true;
  }

  window.SDUMap = { mount, show, relabel, focus, knows: (room) => search(codeOf(room)).length > 0 };
})();
