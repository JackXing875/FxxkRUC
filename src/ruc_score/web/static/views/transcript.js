import { vertical } from '../board.js';
import { clauses, count, fixed, gradePoint, h, plain, slot, tell } from '../dom.js';
import { byLetter, range } from '../scale.js';

const ORDERS = { term: '按学期', score: '成绩从高到低', credit: '学分从多到少' };
const filter = { text: '', category: '', order: 'term' }; // 切换页面后仍然保留

export default function transcript(root) {
  let grades, scale, fresh;
  const search = h('input', { type: 'search', placeholder: '课程或教师', value: filter.text, 'aria-label': '搜索' });
  const category = h('select', { 'aria-label': '类别' });
  const order = h('select', { 'aria-label': '排序' }, Object.entries(ORDERS).map(([key, name]) => h('option', { value: key }, name)));
  const nothing = h('p', { hidden: true }, '还没有成绩，查到以后会按学期排在这里。');
  const summary = h('p', { class: 'spoken', role: 'status' }); // 合计写在表头那一行，读屏软件读不到，在这里念
  const tools = h('div', { class: 'row', hidden: true }, search, category, order, exportLink(), summary);
  root.append(h('header', { class: 'page' }, h('div', null, h('h1', null, '成绩单'), nothing), tools));
  const terms = slot(root, { class: 'field' });
  const list = slot(root, { class: 'sheet' });
  order.value = filter.order;
  const find = (event) => event.isComposing || change('text', search.value.trim()); // 拼音还没上屏时先不搜
  search.addEventListener('input', find);
  search.addEventListener('compositionend', find);
  category.addEventListener('change', () => change('category', category.value));
  order.addEventListener('change', () => change('order', order.value));

  function change(key, value) {
    filter[key] = value;
    refresh();
  }

  function refresh() {
    const text = filter.text.toLowerCase();
    const found = grades.courses.filter(
      (c) =>
        (!filter.category || c.category === filter.category) &&
        `${c.name} ${c.teacher}`.toLowerCase().includes(text),
    );
    root.classList.toggle('narrowed', found.length < grades.courses.length);
    tell(summary, found.length ? total(found) : '没有符合条件的课程。');
    terms([grades, found, [...fresh]], () => grades.semesters.length > 1 && termBoard(grades, scale, found, fresh, jump));
    list([found, filter.order, [...fresh]], () => render(found));
  }

  function jump(semester) {
    if (filter.order !== 'term') {
      order.value = 'term';
      change('order', 'term');
    }
    const group = document.getElementById(semester);
    group.scrollIntoView();
    group.focus({ preventScroll: true });
  }

  const total = (found) => {
    const sums = describe(found.length === grades.courses.length ? grades : summarize(found));
    return [`共 ${found.length} 门`, sums].filter(Boolean).join('，');
  };

  function render(found) {
    if (!found.length) return h('p', { class: 'hint' }, '没有符合条件的课程。');
    const row = (course) => courseRow(course, filter.order !== 'term', fresh.has(course.id));
    return [
      h(
        'div',
        { class: 'heads', 'aria-hidden': 'true' },
        h('span', null, clauses(total(found))),
        h('span', null, '学分'),
        h('span', { class: 'ruler' }, [60, 70, 80, 90, 100].map((mark) => h('i', null, mark))),
        ['成绩', '等级', '绩点'].map((head) => h('span', null, head)),
      ),
      groups[filter.order](found).map(([key, courses]) =>
        h('section', { class: 'group', id: key, tabindex: -1 }, heads[filter.order](key, courses), table(courses.map(row)))),
      exportLink(),
    ];
  }

  // 三种排法都是分组，左边一栏写这一组的小计
  const heads = {
    /** 没筛选时用教务系统的数，和总览一致；筛掉了一部分，就按剩下的算。 */
    term(semester, courses) {
      const term = grades.semesters.find((item) => item.name === semester);
      const whole = courses.length === term.courses;
      const { gpa, credits } = whole ? term : summarize(courses);
      const pending = courses.filter((course) => !course.score).length;
      const main = grades.courses.some((course) => course.program === '主修'); // 有主修时，别的课不算进绩点，单独数
      const others = whole && main ? courses.filter((course) => course.program !== '主修') : [];
      const also = others.length < courses.length ? '另有' : '';
      return groupHead(h('h2', { class: 'upright', title: semester }, vertical(courses[0].term || '未知学期')), [
        gpa != null && h('span', { class: 'gpa' }, h('strong', null, fixed(gpa)), '绩点'),
        credits > 0 && `${plain(credits)} 学分`,
        byKey(others, (c) => c.program).map(([program, list]) => `${also}${program}${count(list.length)}`),
        pending > 0 && `还差${count(pending)}`,
      ]);
    },
    score(name, courses) {
      const level = scale.findIndex(([, letter]) => letter === name);
      const credits = courses.reduce((sum, { credit }) => sum + (credit ?? 0), 0);
      return groupHead(h('h2', null, name), [level >= 0 && `${range(scale, level)} 分`, `${courses.length} 门`, `${plain(credits)} 学分`]);
    },
    credit: (credit, courses) => groupHead(h('h2', null, `${plain(credit)} 学分`), [`${courses.length} 门`]),
  };

  return (state) => {
    ({ grades, scale } = state);
    fresh = new Set(state.history.filter((e) => e.unseen).flatMap((e) => e.changes.map((one) => one.course.id)));
    const names = [...new Set(grades?.courses.map((c) => c.category).filter(Boolean))];
    if (!names.includes(filter.category)) filter.category = '';
    category.replaceChildren(
      h('option', { value: '' }, '全部类别'),
      ...names.map((name) => h('option', { value: name }, name)),
    );
    category.value = filter.category;
    const some = grades?.courses.length > 0;
    nothing.hidden = some;
    tools.hidden = !some;
    if (some) return refresh();
    terms(null, () => h('ol', { class: 'board vacant', 'aria-hidden': 'true' }, Array.from({ length: 7 }, () => h('li'))));
    list(null, () => null);
  };
}

const exportLink = () => h('a', { class: 'button', href: '/api/export.csv', download: '' }, '导出 CSV');

const groupHead = (title, notes) => h('header', null, title, h('div', null, notes.flat().filter(Boolean).map((note) => h('p', null, note))));

// ---- 学期 ----

/** 每学期一列，一门课一个点，按等级分行；点一下跳到那个学期。没搜到的课变淡。 */
function termBoard({ courses, semesters }, scale, found, fresh, jump) {
  const shown = new Set(found.map((course) => course.id));
  const plainScores = [...new Set(courses.filter((c) => c.score && !c.letter).map((c) => c.score))];
  const rows = [
    ...byLetter(courses, scale).map(({ name }) => [name, (c) => c.letter === name]),
    plainScores.length && [plainScores.length > 1 ? '其他' : plainScores[0], (c) => c.score && !c.letter],
    courses.some((c) => !c.score) && ['待公布', (c) => !c.score],
  ].filter(Boolean);
  const spot = (course) =>
    h('i', { class: `spot${course.score ? '' : ' blank'}${fresh.has(course.id) ? ' fresh' : ''}${shown.has(course.id) ? '' : ' faint'}` });
  const column = ({ credits, courses: all, gpa, name, released, short }) => {
    const own = courses.filter((course) => course.semester === name);
    const note = released < all ? `还差${count(all - released)}` : credits ? `${plain(credits)} 学分` : count(all);
    return h(
      'li',
      null,
      h(
        'button',
        { onclick: () => jump(name), disabled: !own.some((c) => shown.has(c.id)), 'aria-label': [name, gpa != null && `绩点 ${fixed(gpa)}`, note].filter(Boolean).join('，') },
        rows.map(([, belongs]) => h('span', { class: 'level' }, own.filter(belongs).map(spot))),
        h('strong', null, fixed(gpa)),
        h('span', null, short),
        h('small', null, note),
      ),
    );
  };
  const board = h('ol', { class: 'terms' }, h('li', { 'aria-hidden': 'true' }, rows.map(([name]) => h('span', { class: 'level' }, name))), semesters.map(column));
  board.style.setProperty('--levels', rows.length);
  board.style.setProperty('--terms', semesters.length);
  return board;
}

// ---- 课程 ----

const table = (rows) =>
  h(
    'table',
    null,
    h('thead', null, h('tr', null, ['课程', '分项', '学分', '', '成绩', '等级', '绩点'].map((n) => h('th', { scope: 'col' }, n)))),
    h('tbody', null, rows),
  );

function courseRow(course, withTerm, isNew) {
  const { credit, flag, items, letter, name, point, program, score, teacher } = course;
  const special = [flag && !['正常', '初修'].includes(flag) && flag, program !== '主修' && program].filter(Boolean);
  const meta = [withTerm && course.term, teacher, course.category].filter(Boolean).join('，');
  return h(
    'tr',
    { class: letter ? '' : score ? 'word' : 'blank' },
    h(
      'th',
      { scope: 'row' },
      isNew && h('b', { role: 'img', 'aria-label': '新成绩，' }, '新'),
      name,
      special.map((word) => h('em', null, word)),
      h('small', null, meta),
    ),
    h('td', null, Object.entries(items).map(([k, v]) => h('span', null, k, h('b', null, v)))),
    h('td', { 'data-unit': '学分' }, plain(credit)),
    h('td', null, letter && dot(Number(score))),
    h('td', null, score || '待公布'),
    h('td', null, letter),
    h('td', null, point == null ? '' : gradePoint(point)),
  );
}

/** 分数落在 60 到 100 的刻度上；不及格的停在最左边，画成空心。 */
function dot(score) {
  const node = h('i', { class: score < 60 ? 'dot low' : 'dot' });
  node.style.setProperty('--at', Math.min(Math.max((score - 60) / 40, 0), 1));
  return node;
}

// ---- 分组和小计 ----

const byKey = (courses, key) => {
  const found = new Map();
  for (const course of courses) found.set(key(course), [...(found.get(key(course)) ?? []), course]);
  return [...found];
};
/** 有等级的按分数排，然后是 P、免修这类，最后是待公布的。 */
const height = ({ letter, score }) => (letter ? Number(score) : score ? -1 : -2);

const groups = {
  term: (courses) => byKey(courses, (c) => c.semester).reverse(),
  score: (courses) => byKey([...courses].sort((a, b) => height(b) - height(a)), (c) => c.letter || c.score || '待公布'),
  credit: (courses) => byKey([...courses].sort((a, b) => (b.credit ?? 0) - (a.credit ?? 0)), (c) => c.credit),
};

const describe = ({ average, credits, gpa }) =>
  [credits > 0 && `已出 ${plain(credits)} 学分`, average != null && `加权平均分 ${fixed(average, 1)}`, gpa != null && `绩点 ${fixed(gpa)}`]
    .filter(Boolean)
    .join('，');

/** 筛选之后的学分、均分和绩点。 */
function summarize(courses) {
  let credits = 0, graded = 0, points = 0, weighted = 0, numeric = 0;
  for (const { credit, point, score } of courses) {
    if (!score || !credit) continue;
    credits += credit;
    const number = Number(score);
    if (Number.isNaN(number)) continue;
    weighted += number * credit;
    numeric += credit;
    if (point != null) {
      points += point * credit;
      graded += credit;
    }
  }
  return { credits, average: numeric ? weighted / numeric : null, gpa: graded ? points / graded : null };
}
