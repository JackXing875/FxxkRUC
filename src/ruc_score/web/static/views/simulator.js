import { fixed, h, plain } from '../dom.js';

let rows; // 留在内存里，切换页面不会丢
let owner; // 这些课是谁的
let target = { gpa: '', credits: '' };

const compare = (delta) =>
  Math.abs(delta) < 0.0005 ? '和现在一样' : `比现在${delta < 0 ? '低' : '高'} ${Math.abs(delta).toFixed(3)}`;

export default function simulator(root) {
  let base, scale;
  const list = h('tbody');
  const result = h('div', { class: 'panel result', 'aria-live': 'polite' });
  const goal = h('p', { class: 'hint' });
  const number = (key, props) => {
    const input = h('input', { type: 'number', value: target[key], ...props });
    input.addEventListener('input', () => {
      target[key] = input.value;
      plan();
    });
    return input;
  };
  root.append(
    h('h1', null, '绩点模拟'),
    h('p', { class: 'lead' }, '填上预期成绩，看总绩点会变成多少。只在这里计算，不影响真实记录。'),
    h(
      'div',
      { class: 'split' },
      h(
        'section',
        { class: 'panel' },
        h(
          'table',
          { class: 'expect' },
          h('thead', null, h('tr', null, ['课程', '学分', '预期', ''].map((n) => h('th', { scope: 'col' }, n)))),
          list,
        ),
        h('button', { onclick: () => add({ name: '', credit: 3, point: '' }) }, '添加课程'),
      ),
      h(
        'div',
        null,
        result,
        h(
          'section',
          { class: 'panel' },
          h('h2', null, '定个目标'),
          h('label', { class: 'inline' }, '总绩点想到', number('gpa', { min: 0, max: 4, step: 0.05, placeholder: '3.80' })),
          h(
            'label',
            { class: 'inline' },
            '之后还要修',
            number('credits', { min: 1, max: 200, step: 1, placeholder: '30' }),
            '学分',
          ),
          goal,
        ),
      ),
    ),
  );

  function add(item) {
    rows.push(item);
    list.append(line(item));
    calculate();
  }

  function line(item) {
    const bind = (node, key) => {
      node.addEventListener('input', () => {
        item[key] = node.value;
        calculate();
      });
      return node;
    };
    const name = bind(h('input', { value: item.name, placeholder: '课程名（可不填）', 'aria-label': '课程名' }), 'name');
    const credit = bind(
      h('input', { type: 'number', min: 0.5, max: 20, step: 0.5, value: item.credit, 'aria-label': '学分' }),
      'credit',
    );
    const expected = bind(
      h(
        'select',
        { 'aria-label': '预期成绩' },
        h('option', { value: '' }, '暂不计入'),
        scale.map(([floor, letter, point], i) => {
          const top = i ? scale[i - 1][0] - 1 : 100;
          return h('option', { value: point }, `${letter}　${floor}–${top}`);
        }),
      ),
      'point',
    );
    expected.value = item.point;
    const remove = () => {
      rows.splice(rows.indexOf(item), 1);
      tr.remove();
      calculate();
    };
    const tr = h(
      'tr',
      null,
      [name, credit, expected].map((node) => h('td', null, node)),
      h('td', null, h('button', { class: 'quiet', 'aria-label': `移除${item.name}`, onclick: remove }, '✕')),
    );
    return tr;
  }

  function calculate() {
    const counted = rows.filter((row) => row.point !== '' && Number(row.credit) > 0);
    const extra = counted.reduce((sum, row) => sum + Number(row.credit), 0);
    const points = counted.reduce((sum, row) => sum + Number(row.credit) * Number(row.point), 0);
    const now = base.credits ? base.points / base.credits : null;
    const then = base.credits + extra ? (base.points + points) / (base.credits + extra) : null;
    const delta = now == null || then == null ? 0 : then - now;
    result.replaceChildren(
      h('h2', null, counted.length ? '预计总绩点' : '目前总绩点'),
      h('p', { class: 'big' }, fixed(then, 3)),
      h(
        'p',
        { class: 'hint' },
        counted.length
          ? `计入 ${counted.length} 门、${plain(extra)} 学分，${compare(delta)}`
          : `${plain(base.credits)} 学分参与计算。给课程选上预期成绩试试。`,
      ),
    );
    plan();
  }

  /** 把绩点翻译成等级：「相当于门门 A-」「介于 A- 和 A 之间」。 */
  function between(needed) {
    const above = scale.filter(([, , point]) => point >= needed - 1e-9).at(-1);
    const below = scale.find(([, , point]) => point < needed - 1e-9);
    return above[2] - needed < 0.005 || !below ? `相当于门门 ${above[1]}` : `介于 ${below[1]} 和 ${above[1]} 之间`;
  }

  function plan() {
    const wanted = Number(target.gpa);
    const credits = Number(target.credits);
    if (!wanted || !(credits > 0) || !base.credits) {
      goal.textContent = '填上这两个数，算算平均要拿多少。';
      return;
    }
    const needed = (wanted * (base.credits + credits) - base.points) / credits;
    const best = (base.points + 4 * credits) / (base.credits + credits);
    if (needed > 4 + 1e-9) goal.textContent = `就算全部拿 A，也只能到 ${fixed(best)}。`;
    else if (needed <= 0) goal.textContent = '已经稳了，之后怎么考都能达到。';
    else goal.textContent = `这些学分的平均绩点要到 ${fixed(needed)}，${between(needed)}。`;
  }

  return ({ grades, scale: table }) => {
    const courses = grades?.courses ?? [];
    const released = new Set(courses.filter((course) => course.score).map((course) => course.id));
    const switched = owner !== grades?.student;
    const outdated = !base || switched || rows.some((row) => released.has(row.id));
    const now = { credits: grades?.gpa_credits ?? 0, points: grades?.points ?? 0 };
    if (!outdated && now.credits === base.credits && now.points === base.points) return;
    base = now;
    scale = table;
    if (outdated) { // 平时不重画，免得冲掉正在填的内容
      if (switched || !rows) {
        rows = courses
          .filter((course) => !course.score && course.credit)
          .map(({ id, name, credit }) => ({ id, name, credit, point: '' }));
      }
      rows = rows.filter((row) => !released.has(row.id)); // 已经出分的，算在总绩点里了
      if (!rows.length) rows.push({ name: '', credit: 3, point: '' });
      owner = grades?.student;
      list.replaceChildren(...rows.map(line));
    }
    calculate();
  };
}
