// 两张图：绩点走势（折线）和等级分布（柱）。都有悬停、键盘操作和表格视图。

import { fixed, h, s } from './dom.js';

const HEIGHT = 230;
const PAD = { top: 26, right: 20, bottom: 30, left: 40 };

/** 图和表格二选一显示的容器。 */
export function figure(title, legend, chart, table) {
  const view = h('div', { class: 'plot' }, chart);
  const toggle = h('button', { class: 'quiet', 'aria-pressed': 'false' }, '看表格');
  toggle.addEventListener('click', () => {
    const tabular = toggle.getAttribute('aria-pressed') === 'false';
    toggle.setAttribute('aria-pressed', String(tabular));
    toggle.textContent = tabular ? '看图' : '看表格';
    view.replaceChildren(tabular ? table() : chart);
  });
  return h(
    'figure',
    { class: 'panel' },
    h('figcaption', null, h('h2', null, title), legend, toggle),
    view,
  );
}

export function dataTable(head, rows) {
  return h(
    'table',
    { class: 'data' },
    h('thead', null, h('tr', null, head.map((cell) => h('th', { scope: 'col' }, cell)))),
    h('tbody', null, rows.map((row) => h('tr', null, row.map((cell) => h('td', null, cell))))),
  );
}

// ---- 绩点走势 ----

export function trend(semesters) {
  const points = semesters.filter((term) => term.gpa != null);
  const series = [
    { key: 'cumulative', name: '累计', class: 'context' },
    { key: 'gpa', name: '学期', class: 'main' },
  ];
  const legend = h(
    'ul',
    { class: 'legend' },
    [...series].reverse().map((line) => h('li', { class: line.class }, line.name)),
  );
  const chart = responsive((width) => draw(width));
  const table = () =>
    dataTable(
      ['学期', '学期绩点', '累计绩点', '加权均分', '学分'],
      points.map((t) => [t.name, fixed(t.gpa), fixed(t.cumulative), fixed(t.average, 1), t.credits]),
    );
  return figure('绩点走势', legend, chart, table);

  function draw(width) {
    const lowest = Math.min(...points.flatMap((t) => [t.gpa, t.cumulative]));
    const step = [0.1, 0.2, 0.5, 1].find((size) => (4 - lowest) / size <= 4) ?? 1;
    const floor = Math.max(0, Math.floor((lowest - step / 4) / step) * step);
    const inner = width - PAD.left - PAD.right;
    const bottom = HEIGHT - PAD.bottom;
    const x = (i) => PAD.left + (points.length > 1 ? (inner * (i + 0.5)) / points.length : inner / 2);
    const y = (value) => bottom - ((value - floor) / (4 - floor)) * (bottom - PAD.top);

    const grid = [];
    for (let tick = 4; tick > floor - step / 2; tick -= step) {
      grid.push(
        s('line', { class: 'grid', x1: PAD.left, x2: width - PAD.right, y1: y(tick), y2: y(tick) }),
        s('text', { class: 'tick', x: PAD.left - 8, y: y(tick) + 4, 'text-anchor': 'end' }, tick.toFixed(1)),
      );
    }
    const lines = series.map((line) =>
      s('polyline', { class: line.class, points: points.map((t, i) => `${x(i)},${y(t[line.key])}`).join(' ') }),
    );
    const dots = points.map((t, i) =>
      s('circle', { class: t.released < t.courses ? 'main partial' : 'main', cx: x(i), cy: y(t.gpa), r: 4.5 }),
    );
    const labels = points.map((t, i) =>
      s('text', { class: 'tick', x: x(i), y: HEIGHT - 8, 'text-anchor': 'middle' }, t.short),
    );
    const last = points.length - 1;
    const value = s(
      'text',
      { class: 'value', x: x(last), y: y(points[last].gpa) - 12, 'text-anchor': 'middle' },
      fixed(points[last].gpa),
    );
    const cross = s('line', { class: 'cross', y1: PAD.top, y2: bottom, hidden: true });

    const summary = points.map((t) => `${t.name} ${fixed(t.gpa)}`).join('，');
    const svg = s(
      'svg',
      { width, height: HEIGHT, role: 'img', tabindex: 0, 'aria-label': `学期绩点：${summary}` },
      grid, cross, lines, dots, value, labels,
    );
    return interactive(svg, points.length, {
      nearest: (px) => Math.round((points.length > 1 ? ((px - PAD.left) / inner) * points.length : 0.5) - 0.5),
      place: (i, box) => [x(i) - box.width / 2, Math.min(y(points[i].gpa), y(points[i].cumulative)) - box.height - 12],
      tip: (i) => [
        points[i].name + (points[i].released < points[i].courses ? '（未出全）' : ''),
        ['main', fixed(points[i].gpa), '学期绩点'],
        ['context', fixed(points[i].cumulative), '累计绩点'],
      ],
      focus(i) {
        cross.toggleAttribute('hidden', i == null);
        if (i != null) {
          cross.setAttribute('x1', x(i));
          cross.setAttribute('x2', x(i));
        }
        dots.forEach((dot, k) => dot.classList.toggle('on', k === i));
      },
    });
  }
}

// ---- 等级分布 ----

export function distribution(courses, scale) {
  const groups = scale.map(([, name]) => ({ name, list: courses.filter((c) => c.letter === name) }));
  const lowest = Math.max(...groups.map((group, i) => (group.list.length ? i : 0)));
  const bars = groups.slice(0, Math.max(lowest + 1, 7));
  const chart = responsive((width) => draw(width));
  const table = () =>
    dataTable(
      ['等级', '门数', '课程'],
      bars.map((b) => [b.name, b.list.length, b.list.map((c) => c.name).join('、')]),
    );
  return figure('等级分布', null, chart, table);

  function draw(width) {
    const most = Math.max(...bars.map((b) => b.list.length), 1);
    const step = (width - 16) / bars.length;
    const thick = Math.min(24, step * 0.6);
    const bottom = HEIGHT - PAD.bottom;
    const height = (count) => (count / most) * (bottom - PAD.top - 14);
    const x = (i) => 8 + step * (i + 0.5);
    const marks = bars.map((bar, i) => {
      const tall = height(bar.list.length);
      return [
        bar.list.length > 0 && s('path', { class: 'column', d: column(x(i) - thick / 2, bottom, thick, tall) }),
        bar.list.length > 0 &&
          s('text', { class: 'value', x: x(i), y: bottom - tall - 7, 'text-anchor': 'middle' }, bar.list.length),
        s('text', { class: 'tick', x: x(i), y: HEIGHT - 8, 'text-anchor': 'middle' }, bar.name),
      ];
    });
    const base = s('line', { class: 'base', x1: 0, x2: width, y1: bottom, y2: bottom });
    const summary = bars.filter((b) => b.list.length).map((b) => `${b.name} ${b.list.length} 门`).join('，');
    const svg = s(
      'svg',
      { width, height: HEIGHT, role: 'img', tabindex: 0, 'aria-label': `等级分布：${summary}` },
      marks, base,
    );
    const columns = marks.map(([path]) => path);
    return interactive(svg, bars.length, {
      nearest: (px) => Math.floor((px - 8) / step),
      place(i, box) {
        const right = x(i) + thick / 2 + 10;
        return [right + box.width <= width ? right : x(i) - thick / 2 - 10 - box.width, 0];
      },
      tip: (i) => [
        `${bars[i].name}，${bars[i].list.length} 门`,
        ...bars[i].list.slice(0, 8).map((c) => ['', c.score, c.name]),
        bars[i].list.length > 8 && ['', '', `还有 ${bars[i].list.length - 8} 门`],
      ],
      focus: (i) => columns.forEach((path, k) => path && path.classList.toggle('on', k === i)),
    });
  }
}

/** 顶端圆角、底边平直的柱子。 */
function column(x, bottom, width, height) {
  const r = Math.min(4, height);
  return `M${x} ${bottom}v${r - height}q0 ${-r} ${r} ${-r}h${width - 2 * r}q${r} 0 ${r} ${r}v${height - r}z`;
}

// ---- 公用 ----

/** 按容器实际宽度重画，文字不会跟着缩放。 */
function responsive(draw) {
  const box = h('div', { class: 'chart' });
  let width = 0;
  new ResizeObserver(([entry]) => {
    const now = Math.floor(entry.contentRect.width);
    if (now && now !== width) {
      width = now;
      box.replaceChildren(...draw(width));
    }
  }).observe(box);
  return box;
}

/** 悬停和方向键共用一套提示。 */
function interactive(svg, count, { nearest, place, tip, focus }) {
  const bubble = h('div', { class: 'tip', hidden: true });
  let current = null;
  const show = (index) => {
    current = index == null ? null : Math.min(Math.max(index, 0), count - 1);
    focus(current);
    bubble.hidden = current == null;
    if (current == null) return;
    const [title, ...rows] = tip(current).filter(Boolean);
    bubble.replaceChildren(
      h('p', null, title),
      ...rows.map(([key, value, name]) => h('p', { class: key }, h('b', null, value), ` ${name}`)),
    );
    const box = { width: bubble.offsetWidth, height: bubble.offsetHeight };
    const [x, y] = place(current, box);
    const left = Math.min(Math.max(x, 0), svg.clientWidth - box.width);
    bubble.style.transform = `translate(${left}px, ${Math.max(y, -40)}px)`;
  };
  svg.addEventListener('pointermove', (e) => show(nearest(e.clientX - svg.getBoundingClientRect().left)));
  svg.addEventListener('pointerleave', () => show(null));
  svg.addEventListener('focus', () => svg.matches(':focus-visible') && show(count - 1));
  svg.addEventListener('blur', () => show(null));
  svg.addEventListener('keydown', (e) => {
    const move = { ArrowLeft: -1, ArrowRight: 1 }[e.key];
    if (!move) return;
    e.preventDefault();
    show((current ?? count - 1) + move);
  });
  return [svg, bubble];
}
