import { distribution, trend } from '../charts.js';
import { busy, fixed, gradePoint, h, plain, s, since, slot, when } from '../dom.js';

const SCORE_PAGE = 'https://jw.ruc.edu.cn/Njw2017/index.html#/student/course-score-search/';
const drawn = new Set(); // 已经画过红线的成绩，不重复播放动画

export default function overview(root, actions) {
  const head = slot(root, { class: 'headline' });
  const notices = slot(root);
  const news = slot(root);
  const figures = slot(root);
  const charts = slot(root, { class: 'charts' });
  const lower = slot(root, { class: 'lower' });

  return ({ account, demo, grades, history, monitor, scale }) => {
    const unseen = history.filter((entry) => entry.unseen);
    head([account?.id, monitor, unseen, !grades], () => headline(account, monitor, unseen, actions));
    notices([demo, monitor.channels, monitor.undelivered, grades?.evaluation_pending], () => [
      demo && h('p', { class: 'notice' }, '这是演示，数据都是虚构的。点「立即检查」看看出分时的样子。'),
      grades?.evaluation_pending &&
        h('p', { class: 'notice warn' }, '有课程还没评教，教务系统隐藏了它们的成绩。', link(SCORE_PAGE, '去评教')),
      account && !demo && !monitor.channels &&
        h('p', { class: 'notice' }, '还没有设置通知，出分时只会显示在这里。', link('#/settings', '设置通知')),
      monitor.undelivered &&
        h('p', { class: 'notice warn' }, `有渠道没收到上次的通知。${monitor.undelivered}。`, link('#/settings', '检查设置')),
    ]);
    news(unseen, () => unseen.length > 0 && newGrades(unseen));
    if (!grades?.courses.length) {
      for (const part of [figures, charts, lower]) part(null, () => null); // 换了账号，旧的要清掉
      return;
    }
    const released = grades.courses.filter((course) => course.score);
    figures([grades.gpa, grades.average, grades.credits, grades.rank, grades.semesters], () => summary(grades));
    charts([grades.semesters, released], () => [
      grades.semesters.filter((term) => term.gpa != null).length > 1 && trend(grades.semesters),
      distribution(released, scale),
    ]);
    lower([grades.courses, history], () => [currentTerm(grades), timeline(history)]);
  };
}

const link = (href, text) =>
  h('a', { href, ...(href.startsWith('#') ? {} : { target: '_blank', rel: 'noreferrer' }) }, text);

// ---- 一句话说清现状 ----

function headline(account, monitor, unseen, actions) {
  const { activity, status, problem } = monitor;
  const checking = activity === 'checking';
  const next = monitor.next_at > Date.now() / 1000 ? since('，下次约', monitor.next_at) : '';
  const last = monitor.succeeded_at ? since('上次成功查分是', monitor.succeeded_at) : '还没有成功查过分';
  const login = (text) => h('button', { class: 'primary', onclick: actions.login }, text);
  const check = h(
    'button',
    { class: unseen.length ? '' : 'primary', disabled: checking, onclick: busy(actions.check) },
    checking ? '正在检查' : '立即检查',
  );
  const seen =
    unseen.length > 0 &&
    h('button', { class: status === 'login_required' ? '' : 'primary', onclick: busy(actions.markSeen) }, '已阅');
  const say = (title, detail, ...buttons) => [
    h('div', null, h('h1', null, title), h('p', null, detail)),
    h('div', { class: 'row' }, buttons),
  ];

  if (!account) return say('登录后开始监控成绩', '用微信扫一下就行，不需要保存密码。', login('登录'));
  if (activity === 'awaiting_login') {
    const detail = '链接已经推送到你的通知渠道，在微信里点开并确认；也可以直接在这里登录。';
    return say('登录已过期', detail, login('在这里登录'), seen);
  }
  if (status === 'login_required' && !checking) {
    return say('登录已过期，暂时查不了分', `${last}。重新登录后会马上补查一次。`, login('重新登录'), seen);
  }
  if (unseen.length) {
    const state = problem || since('上次检查', monitor.checked_at);
    return say(newsTitle(unseen), `${state}${next}。`, seen, check);
  }
  if (status === 'busy') {
    const detail = `账号正在别处登录，等你用完再查，免得把你挤下线${next}。`;
    return say('你正在使用教务系统', detail, check);
  }
  if (status === 'unreachable') {
    return say('暂时查不到成绩', `${problem}。会自动重试${next}。`, check);
  }
  if (!monitor.active && !checking) {
    const detail = `现在不在查分时段（${monitor.active_hours}），只维持登录。${last}。`;
    return say('暂时没有新成绩', detail, check);
  }
  const detail = monitor.checked_at ? `${since('上次检查', monitor.checked_at)}${next}。` : '马上开始第一次检查。';
  return say('暂时没有新成绩', detail, check);
}

function newsTitle(unseen) {
  const changes = unseen.flatMap((entry) => entry.changes);
  if (changes.length > 1) return `${changes.length} 条新的成绩动态`;
  const [{ kind, course }] = changes;
  if (kind === 'removed') return `${course.name}的成绩被撤回`;
  return kind === 'new' && course.score ? `${course.name}出分了` : `${course.name}有变动`;
}

// ---- 新成绩：老师的红笔 ----

function newGrades(unseen) {
  const rows = unseen.flatMap((entry) => entry.changes.map((change) => ({ ...change, at: entry.at })));
  return h('ul', { class: 'panel news' }, rows.map(newGrade));
}

function newGrade({ at, course, fields, kind }) {
  const key = `${at}|${course.id}`;
  const fresh = !drawn.has(key);
  drawn.add(key);
  const details = kind === 'changed' ? fields.map(fieldChange) : Object.entries(course.items).map(pair);
  return h(
    'li',
    null,
    h(
      'div',
      null,
      h('h2', null, course.name),
      h('p', { class: 'hint' }, [course.term, course.teacher].filter(Boolean).join('，')),
      details.length > 0 && h('p', { class: 'items' }, details),
    ),
    kind === 'removed'
      ? h('p', { class: 'withdrawn' }, '已撤回')
      : h(
          'div',
          { class: `mark ${fresh ? 'fresh' : ''}` },
          h('strong', null, course.score || '待公布'),
          underline(),
          h('span', null, gradeNote(course)),
        ),
  );
}

const underline = () =>
  s(
    'svg',
    { viewBox: '0 0 100 14', preserveAspectRatio: 'none', 'aria-hidden': 'true' },
    s('path', { pathLength: 1, d: 'M2 5.500C28 2.500 70 2 98 4' }),
    s('path', { pathLength: 1, d: 'M7 11.500C34 8.500 66 8.500 94 10' }),
  );

const gradeNote = ({ letter, point, credit }) =>
  [letter, point != null && `绩点 ${gradePoint(point)}`, credit && `${plain(credit)} 学分`].filter(Boolean).join('，');

const pair = ([name, value]) => h('span', null, name, h('b', null, value));

const fieldChange = ({ label, old, new: now }) =>
  h('span', null, label, h('s', null, old || '无'), h('b', null, now || '无'));

// ---- 汇总 ----

function summary({ gpa, average, credits, rank, semesters }) {
  const terms = semesters.filter((term) => term.cumulative != null);
  const previous = terms.at(-2)?.cumulative;
  const delta = previous != null && gpa != null ? gpa - previous : 0;
  const trendNote = Math.abs(delta) >= 0.005 && `比上学期末${delta > 0 ? '高' : '低'} ${Math.abs(delta).toFixed(2)}`;
  const figure = (label, value, note) =>
    h('div', null, h('dt', null, label), h('dd', null, value, note && h('small', null, note)));
  return h(
    'dl',
    { class: 'panel figures' },
    figure('总绩点', fixed(gpa), trendNote),
    figure('加权平均分', fixed(average, 1)),
    figure('已出分学分', plain(credits)),
    rank?.major && figure('专业排名', rank.major, rank.group && `班级第 ${rank.group}`),
  );
}

// ---- 本学期与动态 ----

function currentTerm({ courses, semesters }) {
  const term = semesters.at(-1);
  if (!term) return null;
  const list = courses.filter((course) => course.semester === term.name);
  const pending = term.courses - term.released;
  return h(
    'section',
    { class: 'panel' },
    h('header', null, h('h2', null, term.name), h('span', null, pending ? `还有 ${pending} 门没出` : '已全部出分')),
    h(
      'ul',
      { class: 'term' },
      list.map((course) =>
        h(
          'li',
          { class: course.score ? '' : 'pending' },
          h('span', null, course.name),
          h('span', null, course.score || '待公布'),
          h('span', null, course.letter),
        ),
      ),
    ),
  );
}

function timeline(history) {
  const items = history.slice(0, 12).map((entry) =>
    h(
      'li',
      null,
      h('time', { datetime: new Date(entry.at * 1000).toISOString() }, when(entry.at)),
      h('div', null, entry.changes.map((change) => h('p', null, sentence(change))), gpaChange(entry)),
    ),
  );
  return h(
    'section',
    { class: 'panel' },
    h('header', null, h('h2', null, '动态')),
    items.length
      ? h('ol', { class: 'timeline' }, items)
      : h('p', { class: 'hint' }, '开始监控之后的每次变动都会记在这里。'),
  );
}

function sentence({ course, fields, kind }) {
  if (kind === 'removed') return `${course.name} 的成绩被撤回`;
  if (kind === 'changed') return [`${course.name} `, fields.map(fieldChange)];
  return [`${course.name} 出分 `, h('b', null, course.score || '（分项）')];
}

function gpaChange({ gpa_before: before, gpa_after: after }) {
  if (before == null || after == null || fixed(before) === fixed(after)) return null;
  return h('p', { class: 'hint' }, `总绩点 ${fixed(before)} → ${fixed(after)}`);
}
