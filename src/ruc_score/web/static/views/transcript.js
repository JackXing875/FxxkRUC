import { fixed, gradePoint, h, plain, slot } from '../dom.js';

const ORDERS = {
  term: ['按学期', null],
  score: ['成绩从高到低', (a, b) => (parseFloat(b.score) || -1) - (parseFloat(a.score) || -1)],
  credit: ['学分从多到少', (a, b) => (b.credit ?? 0) - (a.credit ?? 0)],
};
const filter = { text: '', category: '', order: 'term' }; // 切换页面后仍然保留

export default function transcript(root) {
  let grades;
  const search = h('input', { type: 'search', placeholder: '课程或教师', value: filter.text, 'aria-label': '搜索' });
  const category = h('select', { 'aria-label': '类别' });
  const order = h(
    'select',
    { 'aria-label': '排序' },
    Object.entries(ORDERS).map(([key, [name]]) => h('option', { value: key }, name)),
  );
  order.value = filter.order;
  root.append(
    h('h1', null, '成绩单'),
    h(
      'div',
      { class: 'toolbar' },
      search,
      category,
      order,
      h('a', { class: 'button', href: '/api/export.csv', download: '' }, '导出 CSV'),
    ),
  );
  const table = slot(root);
  search.addEventListener('input', () => change('text', search.value.trim()));
  category.addEventListener('change', () => change('category', category.value));
  order.addEventListener('change', () => change('order', order.value));

  function change(key, value) {
    filter[key] = value;
    refresh();
  }

  function refresh() {
    if (!grades) return table('empty', () => h('p', { class: 'hint' }, '还没有成绩。登录并查过一次之后，成绩单会显示在这里。'));
    const text = filter.text.toLowerCase();
    const found = grades.courses.filter(
      (c) =>
        (!filter.category || c.category === filter.category) &&
        `${c.name} ${c.teacher}`.toLowerCase().includes(text),
    );
    table([found, filter.order], () => render(found));
  }

  function render(found) {
    if (!found.length) return h('p', { class: 'hint' }, '没有符合条件的课程。');
    const compare = ORDERS[filter.order][1];
    const groups = compare
      ? [[null, [...found].sort(compare)]]
      : bySemester(found).reverse();
    return h(
      'table',
      { class: 'panel transcript' },
      h(
        'thead',
        null,
        h('tr', null, ['课程', '分项', '学分', '成绩', '等级', '绩点'].map((n) => h('th', { scope: 'col' }, n))),
      ),
      groups.map(([semester, courses]) =>
        h('tbody', null, semester != null && groupRow(semester, courses), courses.map((c) => row(c, !semester))),
      ),
      h('tfoot', null, h('tr', null, h('td', { colspan: 6 }, `共 ${found.length} 门，${describe(found)}`))),
    );
  }

  function groupRow(semester, courses) {
    const term = grades.semesters.find((item) => item.name === semester);
    const whole = term && term.courses === courses.length && term.gpa != null;
    const note = whole ? `${plain(term.credits)} 学分，绩点 ${fixed(term.gpa)}` : describe(courses);
    return h(
      'tr',
      { class: 'group' },
      h('th', { colspan: 6, scope: 'rowgroup' }, h('span', null, semester || '未知学期'), h('span', null, note)),
    );
  }

  return (state) => {
    grades = state.grades;
    const names = [...new Set(grades?.courses.map((c) => c.category).filter(Boolean))];
    if (!names.includes(filter.category)) filter.category = '';
    category.replaceChildren(
      h('option', { value: '' }, '全部类别'),
      ...names.map((name) => h('option', { value: name }, name)),
    );
    category.value = filter.category;
    refresh();
  };
}

function row(course, withTerm) {
  const meta = [withTerm && course.term, course.teacher, course.category, course.program !== '主修' && course.program];
  const special = course.flag && !['正常', '初修'].includes(course.flag);
  return h(
    'tr',
    { class: course.score ? '' : 'pending' },
    h('th', { scope: 'row' }, course.name, special && h('em', null, course.flag), h('small', null, meta.filter(Boolean).join('，'))),
    h('td', { class: 'items' }, Object.entries(course.items).map(([k, v]) => h('span', null, k, h('b', null, v)))),
    h('td', { 'data-label': '学分' }, plain(course.credit)),
    h('td', { class: 'score' }, course.score || '待公布'),
    h('td', null, course.letter),
    h('td', { 'data-label': '绩点' }, course.point == null ? '' : gradePoint(course.point)),
  );
}

function bySemester(courses) {
  const groups = new Map();
  for (const course of courses) {
    if (!groups.has(course.semester)) groups.set(course.semester, []);
    groups.get(course.semester).push(course);
  }
  return [...groups];
}

/** 当前筛选结果的学分、均分和绩点。 */
function describe(courses) {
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
  const parts = [`${plain(credits)} 学分`];
  if (numeric) parts.push(`加权平均 ${fixed(weighted / numeric, 1)}`);
  if (graded) parts.push(`绩点 ${fixed(points / graded)}`);
  return parts.join('，');
}
