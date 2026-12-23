import { figure, sized, vertical } from '../board.js';
import { clauses, count, fixed, gradePoint, h, plain, tell } from '../dom.js';
import { range } from '../scale.js';

let rows = []; // 留在内存里，切换页面不会丢
let owner; // 这些课是谁的
const dropped = new Set(); // 自己去掉的课，不再列出来
const target = { gpa: '', credits: '' };
let groups = 0; // 每门课的单选框要各有各的名字

const signed = (delta) => (Math.abs(delta) < 0.0005 ? '不变' : `${delta < 0 ? '−' : '+'}${Math.abs(delta).toFixed(3)}`);
const counts = (row) => row.point !== '' && Number(row.credit) > 0;

/** 一张答题卡：一门课一列，涂哪一格就按哪个等级算，再点一次擦掉。 */
export default function simulator(root) {
  let base, scale;
  let reached; // 上面显示的那个总绩点：已经出的，加上涂过的。定目标从这里往下算
  const effects = new Map(); // 课程 → 写着「+0.012」的那一格
  const result = h('div', { class: 'result', 'aria-live': 'polite' });
  const answer = h('p', { class: 'answer', 'aria-live': 'polite' });
  const number = (key, props) => {
    const input = h('input', { type: 'number', class: 'blank', value: target[key], ...props });
    input.addEventListener('input', () => {
      target[key] = input.value;
      plan();
    });
    return input;
  };
  const clear = h('button', { class: 'quiet', onclick: eraseAll }, '全部擦掉');
  const adder = h(
    'li',
    { class: 'adder' },
    h('button', { onclick: () => add({ name: '', credit: 3, point: '' }) }, h('span', { class: 'upright' }, '加一门课')),
    clear,
  );
  const total = h(
    'li',
    { class: 'total' },
    result,
    h(
      'section',
      { class: 'goal' },
      h('h2', null, '定个目标'),
      h('label', null, '总绩点达到', number('gpa', { min: 0, max: 4, step: 0.05, placeholder: '3.80' })),
      h('label', null, '之后还要修', number('credits', { min: 1, max: 200, step: 1, placeholder: '30' }), '学分'),
      answer,
    ),
  );
  const board = h('ol', { class: 'board answers' });
  root.append(
    h(
      'header',
      { class: 'page' },
      h('div', null, h('h1', null, '绩点模拟'), h('p', { id: 'how-to-fill' }, clauses('涂上每门课可能的等级，再点一次擦掉，空着的不算。只在这里算，不影响真实成绩。'))),
    ),
    h('div', { class: 'field' }, board),
  );

  function add(row) {
    rows.push(row);
    adder.before(column(row));
    calculate();
    adder.previousSibling.querySelector('input').focus();
  }

  function eraseAll() {
    for (const row of rows) row.point = '';
    for (const input of board.querySelectorAll(':checked')) input.checked = false;
    calculate();
    board.querySelector('.bubbles input').focus();
  }

  /** 最左一列说明每一行是什么。 */
  const keys = () =>
    h(
      'li',
      { class: 'keys', 'aria-hidden': 'true' },
      h('h2', { class: 'upright' }, '预期等级'),
      h('p', null, '学分'),
      h('div', { class: 'bubbles' }, scale.map(([, , point], i) => h('p', null, range(scale, i), h('b', null, gradePoint(point))))),
      h('p', null, '总绩点变化'),
    );

  function column(row) {
    const pick = (point) => {
      row.point = point;
      calculate();
    };
    const erase = () => {
      bubbles.querySelector(':checked').checked = false;
      pick('');
    };
    const group = `grade-${++groups}`;
    const bubble = ([, letter, point], i) =>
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
    const bubbles = h(
      'div',
      { class: 'bubbles', role: 'radiogroup', 'aria-describedby': 'how-to-fill' },
      scale.map(bubble),
    );
    bubbles.addEventListener('keydown', (event) => {
      if (!event.target.checked || ![' ', 'Backspace', 'Delete'].includes(event.key)) return;
      event.preventDefault();
      erase();
    });
    const effect = h('output', { 'aria-live': 'off' }); // 读屏软件只念总的结果，不把每一列都念一遍
    effects.set(row, effect);
    const remove = () => {
      rows.splice(rows.indexOf(row), 1);
      dropped.add(row.id);
      effects.delete(row);
      node.nextSibling.querySelector('button').focus();
      node.remove();
      calculate();
    };
    const drop = h('button', { class: 'quiet', onclick: remove }, '去掉');
    const rename = (name) => {
      row.name = name;
      bubbles.setAttribute('aria-label', `${name || '新加的课'}的预期等级`);
      drop.setAttribute('aria-label', `去掉${name || '这门课'}`);
    };
    const reweigh = ({ target: { value } }) => {
      row.credit = value;
      calculate();
    };
    rename(row.name);
    const node = h(
      'li',
      { class: 'course' },
      row.id
        ? h('h3', { class: 'upright' }, vertical(row.name))
        : h('input', { class: 'upright', value: row.name, placeholder: '课程名', 'aria-label': '课程名', oninput: ({ target }) => rename(target.value) }),
      h(
        'label',
        { class: 'credit' },
        h('input', { type: 'number', class: 'blank', min: 0.5, max: 20, step: 0.5, value: row.credit, 'aria-label': '学分', oninput: reweigh }),
        h('span', null, '学分'),
      ),
      bubbles,
      effect,
      drop,
    );
    return sized(node, row.name);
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
      h('h2', { class: 'upright' }, counted.length ? '预计' : '现在', h('wbr'), '总绩点'),
      then == null ? '' : figure(fixed(then, 3)),
      h('p', null, counted.length > 0 && now != null && h('b', null, compared(now, then)), clauses(described(counted.length, extra))),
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
    board.classList.toggle('aimed', possible);
    if (possible) {
      board.style.setProperty('--level', level(needed).toFixed(3));
      const words = clauses(example(needed, credits)); // 放不下时在顿号后面换行
      words.at(-1).append(h('i', null, '，见虚线'));
      answer.replaceChildren('平均要拿', h('strong', null, fixed(needed)), ...words);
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

  /** 这个绩点夹在哪两档之间：上面那一档是第几行，两档各是什么。 */
  function around(needed) {
    const row = scale.findLastIndex(([, , point]) => point >= needed - 1e-9);
    return [row, scale[row], scale[row + 1] ?? scale[row]];
  }

  /** 平均绩点落在答题卡的第几行，画成一条虚线；两行之间按比例算。 */
  function level(needed) {
    const [row, [, , high], [, , low]] = around(needed);
    return row + (high === low ? 0 : Math.max(high - needed, 0) / (high - low));
  }

  /** 把平均数换成做得到的事：「比如 17 学分拿 A、13 学分拿 A-」。 */
  function example(needed, credits) {
    const [, [, better, high], [, worse, low]] = around(needed);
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
      board.append(keys(), adder, total);
    }
    base = now;
    rows = [...kept, ...added.map(({ id, name, credit }) => ({ id, name, credit, point: '' }))];
    if (!rows.length) rows.push({ name: '', credit: 3, point: '' });
    // 只增减有变化的列，别的不动，免得打断正在填的内容
    for (const [row, effect] of effects) {
      if (rows.includes(row)) continue;
      effect.parentNode.remove();
      effects.delete(row);
    }
    for (const row of rows) if (!effects.has(row)) adder.before(column(row));
    calculate();
  };
}
