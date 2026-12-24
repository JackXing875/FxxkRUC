import { badge } from '../courses.js';
import { api, busy, clauses, h, plain, slot, tell, toast, when } from '../dom.js';

const PACES = [15, 30, 60];
const SHOWN = 200; // 一类课可能有几百个班，太多了就请人搜

// 找课的那一块，切换页面后仍然保留，不用再问一遍学校
const blank = () => ({ open: false, loading: false, problem: '', rounds: [], round: '', categories: [], category: '', sections: null, text: '', vacant: false });
let finder = blank();
let owner; // 这些是谁能选的课

/** 想选的班放进清单，后台的程序盯着，有名额就选。这里只管清单，页面关了也照样选。 */
export default function picks(root, actions) {
  let state;
  const status = h('p', { class: 'sub' });
  const header = h('header', { class: 'page' }, h('div', null, h('h1', null, '选课'), status));
  root.append(header);
  const controls = slot(header, { class: 'row' });
  const list = slot(root);
  const options = slot(root, { class: 'row options' });
  const search = h('input', { type: 'search', placeholder: '课名、教师、周几', value: finder.text, 'aria-label': '搜索' });
  const vacant = h('input', { type: 'checkbox', checked: finder.vacant });
  const shelf = h('section', { class: 'section finder', hidden: true });
  root.append(shelf);
  const places = slot(shelf);
  const filters = h('div', { class: 'row tools' }, search, h('label', { class: 'check' }, vacant, '只看有名额的'), h('button', { onclick: () => look() }, '刷新人数'));
  shelf.append(filters);
  const found = slot(shelf);
  const notes = slot(root, { class: 'notes asides' });
  const log = slot(root, { class: 'log section' });

  const find = (event) => {
    if (event.isComposing) return; // 拼音还没上屏时先不搜
    finder.text = search.value.trim();
    results();
  };
  search.addEventListener('input', find);
  search.addEventListener('compositionend', find);
  vacant.addEventListener('change', () => {
    finder.vacant = vacant.checked;
    results();
  });

  // ---- 找课：先选轮次，再选类别 ----

  /** 去问学校。等的时候又换了别的，前一次的回答就不要了。没问成的话，可以从 again 那一步再来。 */
  async function ask(path, keep, again) {
    const asked = finder;
    const mine = (asked.turn = (asked.turn ?? 0) + 1);
    Object.assign(asked, { again, loading: true, problem: '' });
    draw();
    try {
      const answer = await api(path);
      if (mine !== asked.turn) return false;
      keep(answer);
    } catch (error) {
      if (mine === asked.turn) asked.problem = error.message;
      return false;
    } finally {
      if (mine === asked.turn) asked.loading = false;
      draw();
    }
    return true;
  }

  async function start() {
    finder.open = true;
    const read = await ask('courses/rounds', (rounds) => (finder.rounds = rounds.filter((round) => round.enterable)), start);
    if (!read) return;
    if (finder.rounds.length) await enter(finder.rounds[0].id);
    else finder.problem = '现在没有能进入的选课，等学校开放了再来。';
    draw();
  }

  async function enter(round) {
    Object.assign(finder, { round, categories: [], category: '', sections: null });
    await ask(`courses/categories?round=${encodeURIComponent(round)}`, (categories) => (finder.categories = categories), () => enter(round));
  }

  async function choose(category) {
    Object.assign(finder, { category, sections: null });
    if (category) await look();
  }

  const look = () =>
    ask(`courses/sections?round=${encodeURIComponent(finder.round)}&category=${encodeURIComponent(finder.category)}`, (sections) => (finder.sections = sections), look);

  async function add(section, agreed = []) {
    const body = { round: finder.round, category: finder.category, section: section.id, agreed };
    const { questions } = await api('picks', { method: 'POST', body });
    if (!questions.length) {
      await actions.refresh();
      toast(state.picks.on ? '加进清单了，有名额就替你选' : '加进清单了，点「开始」才会选');
    } else if (await confirm(`加入《${section.name}》？`, questions)) {
      await add(section, [...agreed, ...questions.map(({ key }) => key)]);
    }
  }

  // ---- 清单 ----

  const change = async (body) => {
    try {
      await api('picks', { method: 'PUT', body });
    } catch (error) {
      toast(error.message, 'bad');
    }
    await actions.refresh();
  };
  const edit = (path, method, id) =>
    busy(async () => {
      await api(path, { method, body: { id } });
      await actions.refresh();
    });

  function draw() {
    if (!state || !root.contains(header)) return;
    const { account, monitor, picks } = state;
    const { targets } = picks;
    const waiting = targets.filter((one) => one.status === 'waiting');
    const stuck = picks.on && waiting.length > 0 && picks.phase;
    tell(status, account ? sentence(picks, waiting) : '登录之后，把想选的班加进清单，有名额就自动替你选。');
    controls([account?.id, stuck, waiting.length > 0, picks.on], () => [
      (!account || stuck === 'login') && h('button', { id: 'relogin', class: 'primary', onclick: actions.login }, account ? '重新登录' : '登录'),
      ['aside', 'trouble'].includes(stuck) && h('button', { id: 'now', onclick: busy(() => api('picks/now', { method: 'POST' }).then(actions.refresh)) }, '现在就看'),
      waiting.length > 0 && h('button', { id: 'switch', class: picks.on ? '' : 'primary', onclick: busy(() => change({ on: !picks.on })) }, picks.on ? '暂停' : '开始'),
    ]);
    list([targets], () => targets.length > 0 && [h('h2', { class: 'spoken', tabindex: -1 }, '清单'), h('ol', { class: 'classes' }, targets.map(wanted))]);
    options([Boolean(account), finder.open, targets.length > 0, picks.interval, picks.limit], () => account && [
      !finder.open && h('button', { id: 'find', class: targets.length ? '' : 'primary', onclick: start }, targets.length ? '加一门课' : '找课'),
      targets.length > 0 && pace(picks),
    ]);
    shelf.hidden = !account || !finder.open;
    places([finder.rounds, finder.round, finder.categories, finder.category], shelves);
    results();
    notes([Boolean(account), monitor.channels], () => advice(account && !monitor.channels));
    log([picks.events, new Date().toDateString()], () => picks.events.length > 0 && [
      h('div', { class: 'heading' }, h('h2', null, '动态')),
      h('ol', null, picks.events.map(({ at, name, text }) => h('li', null, h('time', null, when(at)), h('p', null, h('b', null, name), text)))),
    ]);
  }

  const wanted = (one) => {
    const { at, closes, id, note, status: now } = one;
    const result = { selected: '选上了', stopped: '不等了' }[now];
    const over = closes && closes < Date.now() / 1000;
    return row(one, {
      note: note && h('p', { class: now === 'stopped' ? '' : 'blocked' }, clauses(`${note}。`)),
      side: result ? h('p', { class: `seats ${now}` }, result, h('small', null, when(at))) : seats(one),
      buttons: [
        now === 'stopped' && !over && h('button', { class: 'quiet', onclick: edit('picks/again', 'POST', id) }, '接着等'),
        h('button', { class: 'quiet', 'aria-label': `删除${one.name}`, onclick: edit('picks', 'DELETE', id) }, '删除'),
      ],
    });
  };

  function pace({ interval, limit }) {
    const paces = PACES.includes(interval) ? PACES : [...PACES, interval].sort((a, b) => a - b);
    const every = h('select', { 'aria-label': '多久看一次', onchange: () => change({ interval: Number(every.value) }) }, paces.map((n) => h('option', { value: n, selected: n === interval }, `${n} 秒`)));
    const enough = h('input', { type: 'number', min: 1, max: 20, placeholder: '不限', value: limit || '', 'aria-label': '选上几门就停', onchange: () => change({ limit: Number(enough.value) }) });
    return [h('p', { class: 'fill' }, '每隔 ', every, ' 看一次名额。'), h('p', { class: 'fill' }, '选上 ', enough, ' 门就停。')];
  }

  function shelves() {
    const round = h('select', { id: 'round', 'aria-label': '选课轮次', onchange: () => enter(round.value) }, finder.rounds.map(({ id, name, semester, stage }) => h('option', { value: id, selected: id === finder.round }, [name, stage, semester].filter(Boolean).join('，'))));
    const category = h('select', { id: 'category', 'aria-label': '课程类别', onchange: () => choose(category.value) }, h('option', { value: '' }, '选一类课'), finder.categories.map(({ key, name }) => h('option', { value: key, selected: key === finder.category }, name)));
    const close = () => {
      finder.open = false;
      draw();
      document.getElementById('find').focus();
    };
    return [
      h('div', { class: 'heading' }, h('h2', null, '找课'), h('button', { class: 'quiet', onclick: close }, '收起')),
      h('div', { class: 'row tools' }, finder.rounds.length > 0 && round, finder.categories.length > 0 && category),
    ];
  }

  function results() {
    const { loading, problem, sections, text, vacant: only } = finder;
    const listed = new Map(state.picks.targets.map((one) => [one.id, one.status]));
    filters.hidden = !sections;
    const wants = text.toLowerCase();
    const matching = sections?.filter((one) => (!only || one.free) && words(one).includes(wants));
    found([loading, problem, matching, matching?.map(({ id }) => listed.get(id))], () => {
      if (problem) return [h('p', { class: 'problem', role: 'alert' }, clauses(problem)), h('button', { id: 'retry', onclick: () => finder.again() }, '再试一次')];
      if (!sections) return loading && h('p', { class: 'loading' }, '正在问教务系统');
      return [
        h('p', { class: 'hint', role: 'status' }, summary(matching, sections, loading)),
        h('ul', { class: 'classes' }, matching.slice(0, SHOWN).map((one) => candidate(one, listed.get(one.id)))),
      ];
    });
  }

  const candidate = (one, listed) => {
    const known = { waiting: '在清单里', selected: '选上了' }[listed];
    const put = h('button', { id: `add-${one.id}`, 'aria-label': `加入${one.name}，${one.title}`, onclick: busy(() => add(one)) }, '加入');
    return row(one, {
      tags: [one.chosen && '已选', !one.chosen && one.clashing && '时间冲突'],
      side: seats(one),
      buttons: [known ? h('span', { id: `add-${one.id}`, class: 'hint', tabindex: -1 }, known) : put],
    });
  };

  return (latest) => {
    state = latest;
    if (owner !== state.account?.id) {
      finder = blank();
      owner = state.account?.id;
    }
    draw();
  };
}

// ---- 说些什么 ----

const clock = (seconds) => new Date(seconds * 1000).toLocaleTimeString('zh-CN', { hour12: false });

function sentence({ interval, limit, looked_at: looked, next_at: next, on, phase, problem, targets }, waiting) {
  const selected = targets.filter((one) => one.status === 'selected').length;
  if (!targets.length) return phase === 'trouble' ? `${problem}。` : '把想选的班加进清单，有名额就自动替你选。';
  if (!waiting.length) return '清单里的都有结果了。';
  if (!on) return limit && selected >= limit ? `选上 ${selected} 门，够了，不再选别的。` : '暂停了，有名额也不会选。';
  const before = looked ? `，上一次是 ${clock(looked)}` : '';
  return (
    {
      early: `${when(next)} 才能选，到时候自动开始。`,
      looking: '正在看名额。',
      watching: `每 ${interval} 秒看一次名额${before}。`,
      night: `夜里学校不放名额，每 10 分钟看一次${before}。`,
      aside: `你的账号刚在别处登录，先让一让，${when(next)} 接着看。`,
      login: '登录过期了，重新登录以后接着看。',
      trouble: `没能看到名额：${problem}。会自动再试。`,
    }[phase] ?? '马上开始看名额。'
  );
}

const summary = (matching, sections, loading) => {
  if (!sections.length) return '这一类没有能选的班。';
  if (loading) return '正在刷新人数';
  if (!matching.length) return '没有符合条件的班。';
  const vacant = matching.filter((one) => one.free).length;
  const more = matching.length > SHOWN ? `只列出前 ${SHOWN} 个，搜一下能找得更快。` : '';
  return `${matching.length} 个班，${vacant ? `${vacant} 个还有名额` : '都满了'}。${more}`;
};

const note = (title, detail, action) => h('p', null, h('b', null, title), h('span', null, detail), action);

const advice = (silent) => [
  silent && note('还没设置通知', '选上了只会显示在这里。', h('a', { href: '#/settings' }, '设置通知')),
  note('电脑要开着', '睡眠、关机、退出 RUC-Score，就没法看名额了。笔记本请插着电源，合上盖子多半会睡眠。'),
  note('别同时用官网', '两边登录会互相挤掉。要用官网，先点暂停，用完再点开始。'),
  note('只选课，不退课', '时间冲突的、要先退掉别的班的，只提醒你，不替你选。'),
];

// ---- 一个班占一行：是什么课，什么时候上，还剩多少 ----

const words = (one) => {
  const times = one.times.join(' ');
  return [one.name, one.title, one.teacher, one.code, one.campus, times, times.replaceAll('星期', '周')].join(' ').toLowerCase();
};

const seats = ({ capacity, free, taken }) =>
  h('p', { class: `seats ${free ? 'free' : ''}` }, free ? `剩 ${free} 个` : '满了', h('small', null, `${taken}/${capacity}`));

function row(one, { buttons, note: reason, side, tags = [] }) {
  const about = [one.title !== one.name && one.title, one.teacher, one.credit != null && `${plain(one.credit)} 学分`];
  const place = [one.place, one.campus].filter(Boolean).join('，');
  return h(
    'li',
    null,
    h('div', null, h('h3', null, h('span', null, one.name), tags.filter(Boolean).map(badge)), h('p', null, about.filter(Boolean).join('，')), reason),
    h('div', { class: 'time' }, (one.times.length ? one.times : ['没写上课时间']).map((time) => h('p', null, clauses(time))), place && h('p', null, place)),
    side,
    h('div', { class: 'act' }, buttons),
  );
}

/** 要本人点头的事。关掉窗口就是不要。 */
function confirm(title, questions) {
  return new Promise((resolve) => {
    const dialog = h(
      'dialog',
      { class: 'ask', 'aria-labelledby': 'ask' },
      h('h2', { id: 'ask' }, title),
      questions.map(({ text }) => h('p', null, clauses(text))),
      h('div', { class: 'row' }, h('button', { class: 'primary', onclick: () => dialog.close('yes') }, '加入'), h('button', { onclick: () => dialog.close('') }, '取消')),
    );
    dialog.addEventListener('close', () => {
      dialog.remove();
      resolve(dialog.returnValue === 'yes');
    });
    document.body.append(dialog);
    dialog.showModal();
  });
}
