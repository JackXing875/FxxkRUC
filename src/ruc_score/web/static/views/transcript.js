import { courseTable, tableHead, termName } from '../courses.js';
import { count, fixed, h, plain, slot, tell } from '../dom.js';
import { range } from '../scale.js';

const ORDERS = { term: '按学期', score: '成绩从高到低', credit: '学分从多到少' };
const filter = { text: '', category: '', order: 'term' }; // 切换页面后仍然保留

export default function transcript(root) {
  let grades, scale, fresh;
  const search = h('input', { type: 'search', placeholder: '课程或教师', value: filter.text, 'aria-label': '搜索' });
  const category = h('select', { 'aria-label': '类别' });
  const order = h('select', { 'aria-label': '排序' }, Object.entries(ORDERS).map(([key, name]) => h('option', { value: key }, name)));
  const summary = h('p', { class: 'sub', role: 'status' });
  const save = h('a', { class: 'button', href: '/api/export.csv', download: '' }, '导出 CSV');
  const tools = h('div', { class: 'row tools' }, search, category, order, save);
  root.append(h('header', { class: 'page' }, h('div', null, h('h1', null, '成绩单'), summary)), tools);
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
    tell(summary, found.length ? total(found) : '没有符合条件的课程。');
    list([found, filter.order, [...fresh]], () => render(found));
  }

  const total = (found) => {
    const sums = describe(found.length === grades.courses.length ? grades : summarize(found));
    return [`共 ${found.length} 门`, sums].filter(Boolean).join('，');
  };

  function render(found) {
    if (!found.length) return null;
    const options = { fresh, withTerm: () => filter.order !== 'term' };
    return [
      tableHead(),
      groups[filter.order](found).map(([key, courses]) =>
        h('section', { class: 'group' }, heads[filter.order](key, courses), courseTable(courses, options))),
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
      return groupHead(termName(courses[0].term) || '未知学期', [
        gpa != null && `绩点 ${fixed(gpa)}`,
        credits > 0 && `${plain(credits)} 学分`,
        byKey(others, (c) => c.program).map(([program, list]) => `${also}${program}${count(list.length)}`),
        pending > 0 && `还差${count(pending)}`,
      ]);
    },
    score(name, courses) {
      const level = scale.findIndex(([, letter]) => letter === name);
      const credits = courses.reduce((sum, { credit }) => sum + (credit ?? 0), 0);
      return groupHead(name, [level >= 0 && `${range(scale, level)} 分`, `${courses.length} 门`, `${plain(credits)} 学分`]);
    },
    credit: (credit, courses) => groupHead(`${plain(credit)} 学分`, [`${courses.length} 门`]),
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
    tools.hidden = !some;
    if (some) return refresh();
    tell(summary, '还没有成绩，查到以后会按学期排在这里。');
    list(null, () => null);
  };
}

const groupHead = (title, notes) =>
  h('header', null, h('h2', null, title), notes.flat().filter(Boolean).map((note) => h('p', null, note)));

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
