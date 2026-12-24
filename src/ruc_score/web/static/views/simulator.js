import { clauses, count, fixed, gradePoint, h, plain, tell } from '../dom.js';
import { range } from '../scale.js';

let rows = []; // 留在内存里，切换页面不会丢
let owner; // 这些课是谁的
const dropped = new Set(); // 自己去掉的课，不再列出来
const target = { gpa: '', credits: '' };
let groups = 0; // 每门课的单选框要各有各的名字

const signed = (delta) => (Math.abs(delta) < 0.0005 ? '不变' : `${delta < 0 ? '−' : '+'}${Math.abs(delta).toFixed(3)}`);
const counts = (row) => row.point !== '' && Number(row.credit) > 0;

/** 一门课一行，选上一个等级就按它算，再点一次取消。右边的总绩点跟着变。 */
export default function simulator(root) {
  let base, scale;
  let reached; // 右边显示的那个总绩点：已经出的，加上选过的。定目标从这里往下算
  const effects = new Map(); // 课程 → 写着「+0.012」的那一格
  const result = h('div', { class: 'result', 'aria-live': 'polite' });
  const answer = h('p', { class: 'answer', 'aria-live': 'polite' });
  const number = (key, props) => {
    const input = h('input', { type: 'number', value: target[key], ...props });
    input.addEventListener('input', () => {
      target[key] = input.value;
      plan();
    });
    return input;
  };
  const clear = h('button', { class: 'quiet', onclick: eraseAll }, '全部清除');
  const adder = h('div', { class: 'row adder' }, h('button', { onclick: () => add({ name: '', credit: 3, point: '' }) }, '加一门课'), clear);
  const list = h('ol');
  const sheet = h('div', { class: 'guesses' }, list, adder);
  root.append(
    h(
      'header',
      { class: 'page' },
      h('div', null, h('h1', null, '绩点模拟'), h('p', { class: 'sub', id: 'how-to-fill' }, clauses('选上每门课可能的等级，再点一次取消，空着的不算。只在这里算，不影响真实成绩。'))),
    ),
    h(
      'div',
      { class: 'simulator' },
      sheet,
      h(
        'aside',
        null,
        result,
        h(
          'section',
          { class: 'goal' },
          h('h2', null, '定个目标'),
          h('label', null, '总绩点达到', number('gpa', { min: 0, max: 4, step: 0.05, placeholder: '3.80' })),
          h('label', null, '之后还要修', number('credits', { min: 1, max: 200, step: 1, placeholder: '30' }), '学分'),
          answer,
        ),
      ),
    ),
  );

  function add(row) {
    rows.push(row);
    list.append(line(row));
    calculate();
    list.lastChild.querySelector('input').focus();
  }

  function eraseAll() {
    for (const row of rows) row.point = '';
    for (const input of list.querySelectorAll(':checked')) input.checked = false;
    calculate();
    list.querySelector('.levels input').focus();
  }

  /** 最上面一行说明每个等级是多少分、多少绩点。 */
  const legend = () =>
    h(
      'div',
      { class: 'levels', 'aria-hidden': 'true' },
      scale.map(([, , point], i) => h('p', null, range(scale, i), h('br'), gradePoint(point))),
    );

  function line(row) {
    const pick = (point) => {
      row.point = point;
      calculate();
    };
    const erase = () => {
      levels.querySelector(':checked').checked = false;
      pick('');
    };
    const group = `grade-${++groups}`;
    const level = ([, letter, point], i) =>
      h(
        'label',
        null,
        h('input', {
          type: 'radio',
          name: group,
          value: point,
          checked: row.point === point,
          'aria-label': `${letter}，${range(scale, i)} 分`,
          onclick: () => row.point === point && erase(), // 点击先于 change，所以这时还是点之前的等级
          onchange: () => pick(point),
        }),
        h('span', null, letter, h('small', null, range(scale, i))),
      );
    const levels = h('div', { class: 'levels', role: 'radiogroup', 'aria-describedby': 'how-to-fill' }, scale.map(level));
    levels.addEventListener('keydown', (event) => {
      if (!event.target.checked || ![' ', 'Backspace', 'Delete'].includes(event.key)) return;
      event.preventDefault();
      erase();
    });
    const effect = h('output', { 'aria-live': 'off' }); // 读屏软件只念总的结果，不把每一行都念一遍
    effects.set(row, effect);
    const remove = () => {
      rows.splice(rows.indexOf(row), 1);
      dropped.add(row.id);
      effects.delete(row);
      (node.nextSibling ?? adder).querySelector('button').focus();
      node.remove();
      calculate();
    };
    const drop = h('button', { class: 'quiet', onclick: remove }, '去掉');
    const rename = (name) => {
      row.name = name;
      levels.setAttribute('aria-label', `${name || '新加的课'}的预期等级`);
      drop.setAttribute('aria-label', `去掉${name || '这门课'}`);
    };
    const reweigh = ({ target: { value } }) => {
      row.credit = value;
      calculate();
    };
    rename(row.name);
    const node = h(
      'li',
      null,
      row.id
        ? h('h3', null, row.name)
        : h('input', { class: 'name', value: row.name, placeholder: '课程名', 'aria-label': '课程名', oninput: ({ target }) => rename(target.value) }),
      h('label', null, h('input', { type: 'number', min: 0.5, max: 20, step: 0.5, value: row.credit, 'aria-label': '学分', oninput: reweigh }), '学分'),
      effect,
      drop,
      levels,
    );
    return node;
  }

  function calculate() {
    const counted = rows.filter(counts);
    const extra = counted.reduce((sum, row) => sum + Number(row.credit), 0);
    const points = counted.reduce((sum, row) => sum + row.credit * row.point, 0);
    const all = base.credits + extra;
    const now = base.credits ? base.points / base.credits : null;
    const then = all ? (base.points + points) / all : null;
    for (const row of rows) {
      const moves = now != null && counts(row);
      effects.get(row).textContent = moves ? signed((row.credit * (row.point - now)) / all) : '';
    }
    reached = { credits: all, points: base.points + points };
    clear.hidden = !rows.some((row) => row.point !== '');
    result.replaceChildren(
      h('h2', null, counted.length ? '预计总绩点' : '现在的总绩点'),
      h('strong', null, then == null ? '' : fixed(then, 3)),
      h('p', null, counted.length > 0 && now != null && h('span', null, compared(now, then)), h('span', null, described(counted.length, extra))),
    );
    plan();
  }

  /** 用四舍五入之后的数相减，和屏幕上的两个数对得上。 */
  const compared = (now, then) => {
    const [from, to] = [fixed(now, 3), fixed(then, 3)];
    if (from === to) return `和现在的\u00a0${from} 一样`;
    return `比现在的\u00a0${from} ${then < now ? '低' : '高'}\u00a0${Math.abs(to - from).toFixed(3)}`;
  };

  const described = (courses, extra) =>
    courses ? `计入${count(courses)}，${plain(extra)} 学分` : base.credits ? `已有 ${plain(base.credits)} 学分算在里面` : '还没有绩点';

  // ---- 目标 ----

  function plan() {
    const wanted = Number(target.gpa);
    const credits = Number(target.credits);
    const ready = wanted > 0 && credits > 0;
    const needed = ready ? (wanted * (reached.credits + credits) - reached.points) / credits : 0;
    const possible = needed > 0 && needed <= 4 + 1e-9;
    if (possible) {
      answer.replaceChildren('平均要拿 ', h('strong', null, fixed(needed)), '，', ...clauses(`${example(needed, credits)}。`));
    } else if (!ready) {
      tell(answer, '填上这两个数，算算平均要拿多少。');
    } else if (needed <= 0) {
      tell(answer, '已经稳了，之后怎么考都能达到。');
    } else {
      // 往下取：四舍五入以后可能正好等于目标，看着自相矛盾
      const best = Math.floor((1000 * (reached.points + 4 * credits)) / (reached.credits + credits) + 1e-6) / 1000;
      tell(answer, `就算全部拿 A，也只能到 ${fixed(best, 3)}。`);
    }
  }

  /** 把平均数换成做得到的事：「比如 17 学分拿 A、13 学分拿 A-」。 */
  function example(needed, credits) {
    const above = scale.findLastIndex(([, , point]) => point >= needed - 1e-9); // 夹在哪两档之间
    const [[, better, high], [, worse, low]] = [scale[above], scale[above + 1] ?? scale[above]];
    const amount = high - needed < 0.005 ? credits : Math.ceil((credits * (needed - low)) / (high - low) - 1e-9);
    return amount < credits
      ? `比如 ${plain(amount)} 学分拿 ${better}、${plain(credits - amount)} 学分拿 ${worse}`
      : `差不多要门门 ${better}`;
  }

  return ({ grades, scale: table }) => {
    const courses = grades?.courses ?? [];
    const main = courses.filter((course) => course.program === '主修'); // 只有主修算进总绩点；一门主修都没有时，就全都算
    const pending = (main.length ? main : courses).filter((course) => !course.score && course.credit);
    const switched = owner !== grades?.student;
    if (switched) {
      owner = grades?.student;
      rows = [];
      dropped.clear();
    }
    // 出了分的已经算在总绩点里，退掉的也不用留；新出现的补上
    const kept = rows.filter((row) => !row.id || pending.some(({ id }) => id === row.id));
    const added = pending.filter(({ id }) => !dropped.has(id) && !kept.some((row) => row.id === id));
    const outdated = !base || switched || added.length || kept.length < rows.length;
    const now = { credits: grades?.gpa_credits ?? 0, points: grades?.points ?? 0 };
    if (!outdated && now.credits === base.credits && now.points === base.points) return;
    if (!base) {
      scale = table;
      list.before(legend());
    }
    base = now;
    rows = [...kept, ...added.map(({ id, name, credit }) => ({ id, name, credit, point: '' }))];
    if (!rows.length) rows.push({ name: '', credit: 3, point: '' });
    // 只增减有变化的行，别的不动，免得打断正在填的内容
    for (const [row, effect] of effects) {
      if (rows.includes(row)) continue;
      effect.parentNode.remove();
      effects.delete(row);
    }
    for (const row of rows) if (!effects.has(row)) list.append(line(row));
    calculate();
  };
}
