// 课程表。总览上的这学期、成绩单里的每一组都用它。

import { gradePoint, h, plain } from './dom.js';

const HEADS = [['name', '课程'], ['items', '分项'], ['credit', '学分'], ['score', '成绩'], ['letter', '等级'], ['point', '绩点']];

export const badge = (text) => h('b', { class: 'badge' }, text);

/** 「平时 92」。 */
export const pair = ([label, value]) => h('span', { class: 'pair' }, label, h('b', null, value));

/** 「26 秋」→「2026 秋季学期」。认不出的照原样。 */
export const termName = (short) => short.replace(/^(\d\d) ([春夏秋])$/, '20$1 $2季学期');

/** 几张表共用的表头，滚动时停在最上面。读屏软件念的是每张表自己的，这一条只给眼睛看。 */
export const tableHead = () =>
  h('div', { class: 'heads', 'aria-hidden': 'true' }, HEADS.map(([key, name]) => h('span', { class: key }, name)));

/** fresh 是没看过的那几门；withTerm 决定一门课要不要写上是哪个学期的。 */
export function courseTable(courses, { fresh = new Set(), withTerm = () => false } = {}) {
  const row = (course) => {
    const { category, credit, id, items, letter, name, point, score, teacher, term } = course;
    const meta = [withTerm(course) && term, teacher, category].filter(Boolean).join('，');
    return h(
      'tr',
      { class: `${score ? '' : 'pending'} ${fresh.has(id) ? 'fresh' : ''}`.trim() },
      h('th', { class: 'name', scope: 'row' }, h('span', null, name), fresh.has(id) && badge('新'), special(course).map(badge), h('small', null, meta)),
      h('td', { class: 'items' }, Object.entries(items).map(pair)),
      h('td', { class: 'credit' }, plain(credit), unit(' 学分')),
      h('td', { class: 'score' }, score || '待公布'),
      h('td', { class: 'letter' }, letter),
      h('td', { class: 'point' }, point != null && [unit('绩点 '), gradePoint(point)]),
    );
  };
  return h(
    'table',
    { class: 'courses' },
    h('thead', null, h('tr', null, HEADS.map(([key, name]) => h('th', { class: key, scope: 'col' }, name)))),
    h('tbody', null, courses.map(row)),
  );
}

/** 手机上没有表头，单位写在数字旁边。 */
const unit = (text) => h('span', { class: 'unit' }, text);

/** 重修、辅修这类要特别注明的。 */
const special = ({ flag, program }) =>
  [flag && !['正常', '初修'].includes(flag) && flag, program !== '主修' && program].filter(Boolean);
