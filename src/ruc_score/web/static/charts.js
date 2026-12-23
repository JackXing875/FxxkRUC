// 两张图：绩点走势和等级分布。和榜一样分成一列一列，悬停、点按、方向键都能看说明，也能换成表格。

import { count, fixed, h, s } from './dom.js';
import { byLetter } from './scale.js';

const FLOOR = 230; // 底线的高度
const FOOT = 50; // 底线下面留给两行小字
const SIDE = 44; // 走势图左边留给等级线的名字，右边留给线尾的数值

const tabular = new Set(); // 换成表格看的那几张，重画以后还是表格

/** 图和表格二选一显示的容器。 */
function chart(title, legend, plot, table, note) {
  const view = h('div', { class: 'plot' });
  const toggle = h('button', { class: 'quiet', id: `toggle-${title}` });
  const show = () => {
    const rows = tabular.has(title);
    toggle.textContent = rows ? '看图' : '看表格';
    toggle.setAttribute('aria-label', `${title}，${toggle.textContent}`);
    view.replaceChildren(...(rows ? [table()] : plot));
  };
  toggle.addEventListener('click', () => {
    if (!tabular.delete(title)) tabular.add(title);
    show();
  });
  show();
  return h('figure', null, h('figcaption', null, h('h2', null, title), legend, toggle), view, note);
}

function dataTable(head, rows) {
  const cells = ([first, ...rest]) => [h('th', { scope: 'row' }, first), rest.map((cell) => h('td', null, cell))];
  return h(
    'table',
    { class: 'data' },
    h('thead', null, h('tr', null, head.map((cell) => h('th', { scope: 'col' }, cell)))),
    h('tbody', null, rows.map((row) => h('tr', null, cells(row)))),
  );
}

// ---- 绩点走势 ----

/** 每学期一列：点是当学期的绩点，直接标出数字；贯穿各列的线是累计绩点。 */
export function trend(semesters, scale) {
  const points = semesters.filter((term) => term.gpa != null);
  const legend = h(
    'ul',
    { class: 'legend' },
    h('li', null, '学期绩点'),
    h('li', { class: 'running' }, '累计绩点'),
  );
  const table = () =>
    dataTable(
      ['学期', '学期绩点', '累计绩点', '加权平均分', '学分'],
      points.map((t) => [t.short, fixed(t.gpa), fixed(t.cumulative), fixed(t.average, 1), t.credits]),
    );
  return chart('绩点走势', legend, responsive(draw), table);

  function draw(width) {
    const last = points.length - 1;
    const room = (width - SIDE) / points.length;
    const step = room / 2 < SIDE ? (width - 2 * SIDE) / points.length : room; // 列窄时右边单独留出写数值的地方
    const x = (i) => SIDE + step * (i + 0.5);

    // 高度按实际范围拉开，但至少露出一条等级线，才看得出起伏有多大
    const values = points.flatMap((t) => [t.gpa, t.cumulative]);
    const [low, high] = [Math.min(...values), Math.max(...values)];
    const middle = (low + high) / 2;
    const nearest = Math.min(...scale.map(([, , point]) => Math.abs(point - middle)));
    const reach = Math.max((high - low) / 2, 0.1, nearest / 1.3);
    const y = (value) => FLOOR / 2 - ((value - middle) / reach) * (FLOOR / 2 - 38);
    const levels = scale.filter(([, , point]) => Math.abs(point - middle) <= reach * 1.31);
    const path = (key) => points.map((t, i) => `${x(i)},${y(t[key])}`).join(' ');

    // 列太窄时数字会挤在一起，只标最高、最低和最近的一学期
    const gpas = points.map((t) => t.gpa);
    const telling = new Set([gpas.indexOf(Math.max(...gpas)), gpas.indexOf(Math.min(...gpas)), last]);
    const labelled = (i) => step >= 44 || telling.has(i);
    const tick = ({ short }, i) => (step >= 44 || i % 2 === last % 2 ? short : '');

    // 数字标在点的哪一边（-1 是上面）：先背对累计线；那边有陡线经过、另一边又空着，就换过去
    const side = (t, i) => {
      const away = t.gpa >= t.cumulative ? -1 : 1;
      const gap = Math.abs(y(t.cumulative) - y(t.gpa));
      const crossed = (way) =>
        [points[i - 1], points[i + 1]].some((next) => next && ((y(next.gpa) - y(t.gpa)) * way) / step > 0.5);
      return crossed(away) && !crossed(-away) && (gap < 8 || gap > 34) ? -away : away;
    };

    const bands = points.map((_, i) => s('rect', { class: 'band', x: x(i) - step / 2, y: 0, width: step, height: FLOOR }));
    const svg = s(
      'svg',
      {
        width,
        height: FLOOR + FOOT,
        role: 'img',
        tabindex: 0,
        'aria-label': `学期绩点：${points.map((t) => `${t.name} ${fixed(t.gpa)}`).join('，')}`,
      },
      bands,
      rules(points.length, step, SIDE),
      levels.map(([, name, point]) => [
        s('line', { class: 'level', x1: SIDE, x2: SIDE + step * points.length, y1: y(point), y2: y(point) }),
        s('text', { class: 'small', x: 0, y: y(point) + 5 }, `${name} ${point.toFixed(1)}`),
      ]),
      s('polyline', { class: 'term', points: path('gpa') }),
      s('polyline', { class: 'running', points: path('cumulative') }),
      s('text', { x: x(last) + 14, y: y(points[last].cumulative) + 5 }, fixed(points[last].cumulative)),
      points.map((t, i) => [
        s('circle', { class: t.released < t.courses ? 'dot partial' : 'dot', cx: x(i), cy: y(t.gpa), r: 5 }),
        labelled(i) &&
          s('text', { class: 'value', x: x(i), y: y(t.gpa) + (side(t, i) < 0 ? -14 : 26), 'text-anchor': 'middle' }, fixed(t.gpa)),
        s('text', { x: x(i), y: FLOOR + 24, 'text-anchor': 'middle' }, tick(t, i)),
        t.released < t.courses &&
          s('text', { class: 'small', x: x(i), y: FLOOR + 43, 'text-anchor': 'middle' }, `还差${count(t.courses - t.released)}`),
      ]),
    );
    const columns = points.map((t, i) => ({ left: x(i) - step / 2, right: x(i) + step / 2, y: y(t.gpa) }));
    return interactive(svg, columns, bands, {
      first: last,
      tip: (i) => [
        points[i].name + (points[i].released < points[i].courses ? '（还没出齐）' : ''),
        [fixed(points[i].gpa), '学期绩点'],
        [fixed(points[i].cumulative), '累计绩点'],
      ],
    });
  }
}

// ---- 等级分布 ----

/** 每个等级一列，一门课一格，数得过来；没看过的那几门是红的，排在最上面。 */
export function distribution(courses, scale, fresh) {
  const isNew = (course) => fresh.ids.has(course.id);
  const named = (course) => course.name + (isNew(course) ? '（新）' : '');
  const bars = byLetter(courses, scale).map((bar) => ({ ...bar, list: [...bar.list].sort((a, b) => isNew(b) - isNew(a)) }));
  const most = Math.max(...bars.map((bar) => bar.list.length));
  // 一格连同缝隙的高度。取整，缝隙才会一样宽；图的高度跟着最高的一列走
  const cell = Math.max(Math.floor(Math.min(34, (FLOOR - 30) / most)), 2);
  const floor = Math.max(cell * most + 30, 120);
  const others = courses.filter((course) => !course.letter);
  const note =
    others.length > 0 &&
    h('p', { class: 'hint' }, `另有${count(others.length)}没有等级（${[...new Set(others.map((c) => c.score))].join('、')}）`);
  const table = () =>
    dataTable(
      ['等级', '分数', '门数', '课程'],
      bars.filter((bar) => bar.list.length).map((bar) => [bar.name, bar.range, bar.list.length, bar.list.map(named).join('、')]),
    );
  const legend = bars.some((bar) => bar.list.some(isNew)) && h('ul', { class: 'legend' }, h('li', { class: 'fresh' }, fresh.name));
  return chart('等级分布', legend, responsive(draw), table, note);

  function draw(width) {
    const step = width / bars.length;
    const gap = cell > 5 ? 2 : 1;
    const thick = Math.round(Math.min(30, step * 0.62));
    const x = (i) => step * (i + 0.5);
    const bands = bars.map((_, i) => s('rect', { class: 'band', x: step * i, y: 0, width: step, height: floor }));
    const svg = s(
      'svg',
      {
        width,
        height: floor + FOOT,
        role: 'img',
        tabindex: 0,
        'aria-label': `等级分布：${bars.filter((b) => b.list.length).map((b) => `${b.name} ${b.list.length} 门`).join('，')}`,
      },
      bands,
      rules(bars.length, step, 0, floor),
      bars.map(({ list, name, range }, i) => [
        list.map((course, k) =>
          s('rect', {
            class: isNew(course) ? 'cell fresh' : 'cell',
            x: Math.round(x(i) - thick / 2),
            y: floor - cell * (list.length - k),
            width: thick,
            height: cell - gap,
          }),
        ),
        list.length > 0 &&
          s('text', { class: 'value', x: x(i), y: floor - cell * list.length - 8, 'text-anchor': 'middle' }, list.length),
        s('text', { x: x(i), y: floor + 24, 'text-anchor': 'middle' }, name),
        s('text', { class: 'small', x: x(i), y: floor + 43, 'text-anchor': 'middle' }, step < 46 ? '' : range),
      ]),
    );
    const columns = bars.map((bar, i) => ({ left: step * i, right: step * (i + 1), y: floor - cell * bar.list.length }));
    return interactive(svg, columns, bands, {
      first: 0,
      tip: (i) => [
        `${bars[i].name}，${bars[i].list.length} 门`,
        ...bars[i].list.slice(0, 8).map((course) => [course.score, named(course)]),
        bars[i].list.length > 8 && ['', `还有 ${bars[i].list.length - 8} 门`],
      ],
    });
  }
}

// ---- 公用 ----

const rules = (columns, step, left = 0, floor = FLOOR) => [
  Array.from({ length: columns - 1 }, (_, i) => left + step * (i + 1)).map((x) => s('line', { x1: x, x2: x, y1: 0, y2: floor })),
  s('line', { class: 'base', x1: left, x2: left + step * columns, y1: floor, y2: floor }),
];

/** 按容器实际宽度重画，文字不会跟着缩放。量的是一条没有高度的线，画图撑高容器不会再惊动它。 */
function responsive(draw) {
  const [ruler, box] = [h('div'), h('div')];
  let width = 0;
  new ResizeObserver(([entry]) => {
    const now = Math.floor(entry.contentRect.width);
    if (!now || now === width) return;
    width = now;
    box.replaceChildren(...draw(width));
  }).observe(ruler);
  return [ruler, box];
}

let open = null; // 正开着说明的那张图。手指抬起后说明还留着，点别处才关
document.addEventListener('pointerdown', ({ target }) => open && !open.svg.contains(target) && open.close());

/** 悬停、点按和方向键共用一套说明，放在所指那一列的旁边，不挡住它；用键盘进来时先看第 first 列。 */
function interactive(svg, columns, bands, { first, tip }) {
  const bubble = h('div', { class: 'tip', role: 'status', hidden: true });
  let current = null;
  const show = (index) => {
    current = index == null ? null : Math.min(Math.max(index, 0), columns.length - 1);
    bands.forEach((band, i) => band.classList.toggle('on', i === current));
    bubble.hidden = current == null;
    open = current == null ? null : { svg, close: () => show(null) };
    if (current == null) return;
    const [title, ...rows] = tip(current).filter(Boolean);
    bubble.replaceChildren(h('p', null, title), ...rows.map(([value, name]) => h('p', null, value && h('b', null, value), name)));
    const { left, right, y } = columns[current];
    const [before, after] = [left - 8, svg.clientWidth - right - 8].map(Math.floor);
    bubble.style.maxWidth = `${Math.max(before, after, 130)}px`;
    const { offsetHeight: tall, offsetWidth: wide } = bubble;
    const x = wide <= after ? right + 8 : Math.max(before - wide, 0);
    bubble.style.transform = `translate(${x}px, ${Math.max(Math.min(y - tall / 2, svg.clientHeight - tall), 0)}px)`;
  };
  const point = ({ clientX }) => {
    const x = clientX - svg.getBoundingClientRect().left;
    show(columns.filter(({ right }) => right <= x).length);
  };
  svg.addEventListener('pointerdown', point);
  svg.addEventListener('pointermove', point);
  svg.addEventListener('pointercancel', () => show(null)); // 手指其实是在滚动页面
  svg.addEventListener('pointerleave', (event) => event.pointerType === 'touch' || show(null));
  svg.addEventListener('focus', () => svg.matches(':focus-visible') && show(first));
  svg.addEventListener('blur', () => show(null));
  svg.addEventListener('keydown', (event) => {
    const from = current ?? first;
    const moves = { ArrowLeft: from - 1, ArrowRight: from + 1, Home: 0, End: columns.length - 1, Escape: null };
    if (!(event.key in moves)) return;
    event.preventDefault();
    show(moves[event.key]);
  });
  return [svg, bubble];
}
