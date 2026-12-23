// 榜：一门课一列，课程名竖排，分数在下面。总览、成绩单、绩点模拟都用它。

import { h } from './dom.js';

/** 竖排的字：「大学英语4级」里的 4 立着写；整句英文顺着倒下去，不拆。 */
export function vertical(text) {
  if (/[A-Za-z]\s+[A-Za-z]/.test(text)) return [text];
  return text.split(/([\w+#.-]+)/).map((run, i) => (i % 2 && run.length < 3 ? h('span', { class: 'tcy' }, run) : run));
}

/** 文字有几个字宽，数字和字母按六成算。 */
const ems = (text) => [...text].reduce((sum, char) => sum + (char === '.' ? 0.3 : char < '\x7f' ? 0.6 : 1), 0);

/** 榜上的大字：分数、总绩点。字号由字宽决定，「100」和「免修」都不会撑破；空心的表示还不作数。 */
export function figure(text, { tag = 'strong', hollow = false } = {}) {
  const word = /\p{Script=Han}/u.test(text);
  const node = h(tag, { class: `figure${word ? ' word' : ''}${hollow ? ' hollow' : ''}` }, text);
  node.style.setProperty('--ems', Math.max(ems(text), 1.2).toFixed(1));
  return node;
}

/** 名字越长字越小，太长的折成几行：字数用来算字号，缩到最小时的行数用来保证列宽。 */
export function sized(column, name) {
  column.style.setProperty('--chars', name.length);
  column.style.setProperty('--lines', Math.ceil(ems(name) / 13) || 1);
  column.classList.toggle('long', ems(name) > 24);
  return column;
}
