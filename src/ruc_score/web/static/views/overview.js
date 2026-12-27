import { distribution, trend } from '../charts.js';
import { badge, courseTable, pair, termName } from '../courses.js';
import { api, busy, clauses, count, fixed, gradePoint, h, plain, since, slot, when } from '../dom.js';
import agenda from './agenda.js';
import { deadline, now } from './homework.js';
import { lostContact } from './server.js';

const SCORE_PAGE = 'https://jw.ruc.edu.cn/Njw2017/index.html#/student/course-score-search/';
const LOG_SHOWN = 8;

let expanded = false; // 动态是否全部展开，切换页面后仍然保留

export default function overview(root, actions) {
  const top = h('div', { class: 'top' });
  root.append(top);
  const status = slot(top, { class: 'headline' });
  const news = slot(top, { class: 'news' });
  const daily = h('div', { class: 'agenda', hidden: true });
  top.append(daily);
  let showDay;
  const network = slot(top, { class: 'sub network' });
  const due = slot(top, { class: 'sub network next-due' });
  const totals = slot(top, { class: 'totals' });
  const notes = slot(root, { class: 'notes asides' });
  const courses = slot(root);
  const charts = slot(root, { class: 'charts section' });
  const log = slot(root, { class: 'log section' });

  return function render(state) {
    const { account, campus, demo, grades, history, monitor, scale, server, traffic } = state;
    const lost = lostContact(server);
    const away = !lost && server?.phase === 'there';
    const changes = unseen(history);
    const before = history.findLast((entry) => entry.unseen)?.gpa_before;
    const term = currentTerm(grades);
    const fresh = new Set(changes.map((one) => one.course.id));

    status([account?.id, monitor, changes, term, lost], () => headline(state, changes, term, actions, lost));
    // 日期也要比：过了零点，「16:42」得改成「昨天 16:42」
    const today = new Date().toDateString();
    news([changes, term?.name, today], () => changes.length > 0 && h('ol', null, changes.map((one) => newsItem(one, term))));
    network([traffic], () => traffic?.left && !traffic.low && ['校园网可用流量\u00a0', link(traffic.page, traffic.left)]);
    daily.hidden = !actions.mobile;
    if (actions.mobile) {
      showDay ??= agenda(daily, actions);
      daily.classList.toggle('first', !!account && !lost && !changes.length && !needsLogin(account, monitor));
      showDay(state);
    } else if (showDay) {
      daily.querySelector('dialog[open]')?.close();
    }
    const next = !actions.mobile && state.homework?.items.find((item) => !item.done && item.due > now());
    due([next, today], () => next && ['下次交作业　', link('#/timetable', [next.course, next.what, deadline(next.due)].filter(Boolean).join(' · '))]);
    totals([grades, before], () => grades?.courses.length > 0 && totalsCard(grades, before));
    const expired = account?.expires_at < Date.now() / 1000;
    const gradeChannels = monitor.channels + Number(!!monitor.phone_topics?.includes('grades'));
    const alone = away && gradeChannels === 1 && monitor.desktop;
    const both = server?.phase === 'left' && server.link === 'shared';
    notes([account, expired, today, demo, alone, away, both, gradeChannels, monitor.undelivered, grades?.evaluation_pending, traffic, campus?.enabled, campus?.pause, campus?.damaged], () => [
      account?.expiring && !lost && !needsLogin(account, monitor) && renewal(account, expired, away, actions),
      both && note('服务器上的也还在运行', '两边会互相挤掉登录，最好只留一边。', link('#/settings', '去处理')),
      grades?.evaluation_pending &&
        note('有课没评教', '成绩被教务系统藏起来了。', link(SCORE_PAGE, '去评教')),
      monitor.undelivered &&
        note('有渠道没收到上次的通知', `${monitor.undelivered}。`, link('#/settings', '检查设置')),
      account && !demo && !gradeChannels &&
        note('还没设置通知', '出分只会显示在这里。', link('#/settings', '设置通知')),
      (campus?.damaged || (campus?.enabled && campus.pause)) &&
        note('校园网自动登录已暂停', campus.pause, link('#/settings', '检查账号')),
      traffic?.low && note(`校园网流量还剩 ${traffic.left}`, `${[traffic.paid, traffic.spent].filter(Boolean).join('，')}。`, link(traffic.page, '去看看')),
      alone && note('手机上收不到通知', '现在只在电脑上弹，电脑关着就收不到。', link('#/settings', '加一个渠道')),
      demo && note('这是演示', '数据都是虚构的，点「立即检查」看看出分时的样子。'),
    ]);
    courses([account?.id, gradeChannels, changes, grades, away], () =>
      grades?.courses.length ? termSection(term, fresh) : steps(account, gradeChannels, away));
    const released = grades?.courses.filter((course) => course.score) ?? [];
    const named = { ids: fresh, name: changes.every((one) => kindOf(one) === 'scored') ? '新出的' : '有更新的' };
    // 第一个学期的课上面都列着，还用不着画图
    const enough = grades?.semesters.filter((one) => one.gpa != null).length > 1;
    charts([grades?.semesters, released, changes], () =>
      enough && [trend(grades.semesters, scale), released.some((course) => course.letter) && distribution(released, scale, named)]);
    const expand = () => {
      expanded = true;
      showLog();
      root.querySelector(`.log > ol > :nth-child(${LOG_SHOWN + 1})`).focus();
    };
    const showLog = () => log([grades && history, expanded, today], () => grades && timeline(history, expand));
    showLog();
  };
}

/** 念给读屏软件听的：「史料研读出分了，89。还差三门。」 */
export function announcement({ grades, history }) {
  const news = unseen(history);
  const say = (change) => {
    const { name, score } = change.course;
    const kind = kindOf(change);
    if (kind === 'removed') return `${name}的成绩被撤回`;
    if (kind === 'parts') return `${name}只出了分项成绩`;
    if (kind === 'edited') return `${name}的成绩信息变了`;
    return `${name}${KINDS[kind].word}了，${score}`;
  };
  return news.length ? `${news.map(say).join('；')}${remaining(currentTerm(grades))}` : '';
}

const link = (href, text) =>
  h('a', { href, ...(href.startsWith('#') ? {} : { target: '_blank', rel: 'noreferrer' }) }, text);

const note = (title, detail, action) => h('p', null, h('b', null, title), h('span', null, clauses(detail)), action);

/** 密码登录能用 7 天。到期后教务系统的登录还在，不会马上断，电脑睡一次就断了。 */
function renewal({ expires_at: expires }, expired, away, actions) {
  const title = expired ? '自动登录到期了' : '登录快到期了';
  const when = away ? '服务器重启过' : '电脑睡眠或关机久了';
  const detail = `${expired ? '现在还查得了' : since('自动登录到', expires)}，之后${when}，就要重新登录。`;
  return note(title, detail, h('button', { id: 'renew', class: 'quiet', onclick: actions.login }, '续期'));
}

const needsLogin = (account, { activity, status }) =>
  account && (activity === 'awaiting_login' || (status === 'login_required' && activity !== 'checking'));

// ---- 没看过的变动 ----

/** 「有一门」「两门」，后面接说明。 */
const some = (number) => (number > 1 ? '' : '有') + count(number);

/** 变动的种类，按好消息在前的顺序。title 是全是这一种时的标题，word 用来数「一门出分，一门改分」，tag 是标签。 */
const KINDS = {
  scored: { title: (n) => (n > 1 ? `${count(n)}出分了` : '出分了'), word: '出分', tag: '出分' },
  rescored: { title: (n) => `${some(n)}改分了`, word: '改分', tag: '改分' },
  edited: { title: (n) => `${some(n)}课信息变了`, word: '有变动', tag: '变动' },
  parts: { title: (n) => `出了${count(n)}的分项成绩`, word: '只出了分项', tag: '分项' },
  removed: { title: (n) => `${some(n)}成绩被撤回`, word: '被撤回', tag: '撤回' },
};

const finalOf = (fields) => fields.find((field) => field.label === '最终成绩');

function kindOf({ course, fields, kind }) {
  const final = finalOf(fields);
  if (kind === 'removed' || (final && !final.new)) return 'removed';
  if (!course.score) return fields.every(({ label, old }) => !old && label in course.items) ? 'parts' : 'edited';
  if (kind === 'new' || (final && !final.old)) return 'scored';
  return final ? 'rescored' : 'edited';
}

const isGood = (change) => kindOf(change) !== 'removed' && !change.course.failed;

/** 每门课只留最近的一条；不及格和撤回的排在最后。出分、改分以后又补了分项的，还是当成出分、改分。 */
export function unseen(history) {
  const latest = new Map();
  const changes = history.filter((entry) => entry.unseen).flatMap(({ at, changes }) => changes.map((one) => ({ ...one, at })));
  for (const change of changes) {
    const { id } = change.course;
    const newer = latest.get(id);
    if (!newer) latest.set(id, change);
    else if (newer.course.score && kindOf(newer) === 'edited' && ['scored', 'rescored'].includes(kindOf(change))) {
      latest.set(id, { ...change, course: newer.course });
    }
  }
  const order = Object.keys(KINDS);
  const rank = (change) => (isGood(change) ? order.indexOf(kindOf(change)) : order.length);
  return [...latest.values()].sort((a, b) => rank(a) - rank(b));
}

/** 最近的学期。上个学期还没出的也算上：夏季学期一开始，春季的成绩往往还没出齐。 */
function currentTerm(grades) {
  const [last, previous] = [-1, -2].map((i) => grades?.semesters.at(i));
  if (!last) return null;
  const courses = grades.courses.filter(({ score, semester }) => semester === last.name || (semester === previous?.name && !score));
  return { ...last, courses, pending: courses.filter((course) => !course.score).length };
}

const remaining = (term) => (!term ? '' : term.pending ? `，还差${count(term.pending)}` : '，这学期出齐了');

// ---- 一句话说清现状 ----

function headline({ account, monitor, server }, news, term, actions, lost) {
  const { active, activity, status } = monitor;
  const checking = activity === 'checking';
  const problem = ['busy', 'unreachable'].includes(status) && monitor.problem;
  // 不在查分时段时，下一次只是续登录，不说
  const next = active && monitor.next_at > Date.now() / 1000 ? since('，下次约', monitor.next_at) : '';
  const last = monitor.succeeded_at ? since('上次成功查分是', monitor.succeeded_at) : '还没有成功查过分';
  const main = news.length ? '' : 'primary';
  const login = (text) => h('button', { id: 'login', class: main, onclick: actions.login }, text);
  const check = h(
    'button',
    { id: 'check', 'aria-disabled': checking && 'true', onclick: busy(actions.check) },
    checking ? '正在检查' : '立即检查',
  );
  const again = async () => {
    await api('server/retry', { method: 'POST' });
    await actions.refresh();
  };
  const say = (title, detail, button) => [
    h('h1', { tabindex: -1 }, clauses(title)),
    h('p', { class: 'sub' }, clauses(detail)),
    h(
      'div',
      { class: 'row' },
      news.length > 0 && h('button', { id: 'seen', class: 'primary', onclick: busy(actions.markSeen) }, '已阅'),
      button,
    ),
  ];

  const tail = remaining(term);
  if (lost) {
    const retry = lost.retry && h('button', { id: 'retry', onclick: busy(again) }, '再试');
    return news.length ? say(newsTitle(news) + tail, [breakdown(news), `${lost.title}。${lost.detail}`], retry) : say(lost.title, lost.detail, retry);
  }
  const where = server?.phase === 'there' ? '在服务器上运行。' : '';
  const checked = !active
    ? `现在不在查分时段（北京时间 ${monitor.active_hours}），只维持登录。${last}。`
    : monitor.checked_at
      ? `${where}${since('上次检查', monitor.checked_at)}${next}。`
      : '马上开始第一次检查。';

  if (news.length) {
    const report = (detail, button) => say(newsTitle(news) + tail, [breakdown(news), detail], button);
    if (!account) return report('已经退出登录，查分停着。', login('登录'));
    if (activity === 'awaiting_login') return report('登录过期了，链接已经发到你的通知渠道，也可以直接在这里登录。', login('在这里登录'));
    if (needsLogin(account, monitor)) return report(`登录过期了，查分停着。${last}。`, login('重新登录'));
    return report(problem ? `${problem}${next}。` : checked, check);
  }
  if (!account) {
    return term
      ? say('已经退出登录，查分停着', `${last}。`, login('登录'))
      : say('登录后开始查分', '用微信扫一下就行，不用保存密码。', login('登录'));
  }
  if (activity === 'awaiting_login') {
    const detail = '登录链接已经发到你的通知渠道，看到的时候在微信里点开就行，不用赶时间；也可以直接在这里登录。';
    return say('登录过期了，等你在微信里确认', detail, login('在这里登录'));
  }
  if (needsLogin(account, monitor)) {
    return say('登录过期了，查分停着', `${lasted(account, monitor)}${last}。重新登录后会马上补查一次。`, login('重新登录'));
  }
  if (checking) {
    return monitor.succeeded_at
      ? say(`正在检查${tail}`, `${last}。`, check)
      : say('正在第一次查分', '一般几秒钟就好。', check);
  }
  if (status === 'busy') {
    return say('你正在用教务系统，先不查', `等你用完再查，免得把你挤下线${next}。`, check);
  }
  if (problem) return say('暂时查不到成绩', `${problem}。会自动重试${next}。`, check);
  if (term) return say(`没有新成绩${tail}`, checked, check);
  return say('还查不到课程', [monitor.succeeded_at && '教务系统里还没有你的课，有了会排在这里。', checked], check);
}

/** 学校没说登录能用多久，把这次实际维持的时间写出来。 */
function lasted({ login_at: from }, { succeeded_at: to }) {
  const hours = Math.round((to - from) / 3600);
  if (hours < 1) return '';
  return `这次登录维持了\u00a0${hours < 48 ? `${hours}\u00a0小时` : `${Math.round(hours / 24)}\u00a0天`}。`;
}

function newsTitle(news) {
  const [kind, ...others] = new Set(news.map(kindOf));
  return others.length ? `${count(news.length)}课有更新` : KINDS[kind].title(news.length);
}

/** 混在一起时数清楚：「一门出分，一门改分，一门被撤回。」 */
function breakdown(news) {
  const groups = Object.entries(KINDS)
    .map(([kind, { word }]) => [news.filter((change) => kindOf(change) === kind).length, word])
    .filter(([number]) => number);
  return groups.length > 1 && `${groups.map(([number, word]) => count(number) + word).join('，')}。`;
}

// ---- 新成绩 ----

/** 左边写什么时候、出分还是改分，中间是课，右边是分数。 */
function newsItem(change, term) {
  const { at, course, fields } = change;
  const kind = kindOf(change);
  const gone = kind === 'removed';
  const edits = editsOf(change);
  const old = finalOf(edits);
  const point = old && edits.find((field) => field.label === '绩点');
  const others = edits.filter((field) => field !== old && field !== point);
  const facts = [
    gone ? '已撤回' : course.score ? gradeNote(course) : '总评还没出',
    course.semester !== term?.name && course.term,
    course.teacher,
  ];
  return h(
    'li',
    { class: isGood(change) ? '' : 'plain' },
    h('p', null, badge(KINDS[kind].tag), timeOf(at)),
    h(
      'div',
      null,
      h('h2', null, course.name),
      h('p', null, clauses(facts.filter(Boolean).join('，'))),
      old && h('p', null, clauses(`原来\u00a0${old.old || '没有'}`, point?.old && `，绩点\u00a0${point.old}`)),
      !gone && h('p', null, others.length ? others.map(fieldChange) : Object.entries(course.items).map(pair)),
    ),
    h('strong', null, gone ? h('s', null, course.score || finalOf(fields)?.old) : course.score),
  );
}

const timeOf = (at) => h('time', { datetime: new Date(at * 1000).toISOString() }, when(at));

// ---- 总绩点 ----

function totalsCard({ gpa, average, credits, rank, semesters }, before) {
  const row = (label, value) => h('div', null, h('dt', null, label), h('dd', null, value));
  const change = gpa != null && (before == null ? compared(semesters, gpa) : moved(before, gpa));
  return [
    h('h2', null, '总绩点'),
    gpa == null ? h('p', null, credits > 0 ? '出分的课都不算绩点' : '还没有出分') : h('strong', null, fixed(gpa)),
    change && h('p', null, change),
    h(
      'dl',
      null,
      row('加权平均分', fixed(average, 1)),
      row('已出学分', plain(credits)),
      rank?.major && row('专业排名', rank.major),
      rank?.group && row('班级排名', rank.group),
    ),
  ];
}

const moved = (before, gpa) => (fixed(before) === fixed(gpa) ? '和之前一样' : `之前是 ${fixed(before)}`);

function compared(semesters, gpa) {
  const previous = semesters.filter((term) => term.cumulative != null).at(-2)?.cumulative;
  if (previous == null) return null;
  const delta = gpa - previous;
  return Math.abs(delta) < 0.005 ? '和上学期末一样' : `比上学期末${delta > 0 ? '高' : '低'} ${Math.abs(delta).toFixed(2)}`;
}

// ---- 这学期 ----

/** 没看过的已经写在最上面，这里列其余的，出了分的在前。 */
function termSection(term, fresh) {
  const rest = term.courses.filter((course) => !fresh.has(course.id));
  if (!rest.length) return null;
  const sorted = [...rest.filter((course) => course.score), ...rest.filter((course) => !course.score)];
  return h(
    'section',
    { class: 'section' },
    heading(rest.length < term.courses.length ? '这学期其他的课' : termName(term.short), link('#/transcript', '全部成绩 →')),
    courseTable(sorted, { withTerm: (course) => course.semester !== term.name }),
  );
}

const heading = (title, action) => h('div', { class: 'heading' }, h('h2', null, title), action);

/** 还没有成绩时，写着要做的三件事，做完一件淡下去一件。 */
function steps(account, channels, away) {
  const step = (done, title, text, action) =>
    h('li', { class: done ? 'done' : '' }, h('h3', null, title), h('p', null, h('span', null, text), action));
  return h(
    'ol',
    { class: 'asides section' },
    step(account, '微信扫码登录', [account && '已经登录。', '成绩和登录信息加密存在你自己的设备上。']),
    step(
      channels,
      '选好通知渠道',
      channels ? `已经设了${count(channels, '个')}。` : '微信、邮箱、钉钉、飞书都可以，发条测试看看收不收得到。',
      link('#/settings', '去设置'),
    ),
    step(false, '剩下的等它查', away ? '在服务器上运行，电脑关着也接着查，一出分就通知你。' : '只要程序开着、电脑没睡眠，关掉窗口也接着查，一出分就通知你。'),
  );
}

const gradeNote = ({ letter, point, credit }) =>
  [point === 0 && '不及格', letter, point != null && `绩点\u00a0${gradePoint(point)}`, credit && `${plain(credit)}\u00a0学分`]
    .filter(Boolean)
    .join('，');

/** 改了哪些地方。刚出分的不算，本来就都是新的。 */
const editsOf = (change) => (['rescored', 'edited'].includes(kindOf(change)) ? change.fields : []);

const fieldChange = ({ label, old, new: now }) => h('span', { class: 'pair' }, label, old && h('s', null, old), h('b', null, now || '无'));

// ---- 动态 ----

function timeline(history, expand) {
  const more = expanded ? 0 : history.length - LOG_SHOWN;
  return [
    heading('动态'),
    history.length
      ? h('ol', null, history.slice(0, expanded ? undefined : LOG_SHOWN).map(entryItem))
      : h('p', { class: 'hint' }, clauses('还没有变动。以后每次出分、改分都会记在这里。')),
    more > 0 && h('button', { onclick: expand }, `再看 ${more} 条`),
  ];
}

function entryItem({ at, changes, gpa_before: before, gpa_after: after }) {
  const shifted = before != null && after != null && fixed(before) !== fixed(after);
  return h(
    'li',
    { tabindex: -1 },
    timeOf(at),
    h('ul', null, changes.map(changeLine)),
    shifted && h('p', null, `总绩点 ${fixed(before)} → ${fixed(after)}`),
  );
}

function changeLine(change) {
  const { course, fields } = change;
  const kind = kindOf(change);
  const final = finalOf(fields);
  const others = editsOf(change).filter((field) => field !== final);
  const old = kind === 'removed' ? course.score || final?.old : kind === 'rescored' && final.old;
  const details = kind === 'parts' ? Object.entries(course.items).map(pair) : others.map(fieldChange);
  return h(
    'li',
    null,
    h('h3', null, course.name),
    kind !== 'parts' && h('p', null, old && h('s', null, old), kind === 'removed' ? '撤回' : h('b', null, course.score)),
    details.length > 0 && h('p', null, details),
  );
}
