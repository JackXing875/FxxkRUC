import { figure, sized, vertical } from '../board.js';
import { distribution, trend } from '../charts.js';
import { busy, clauses, count, fixed, gradePoint, h, plain, since, slot, when } from '../dom.js';

const SCORE_PAGE = 'https://jw.ruc.edu.cn/Njw2017/index.html#/student/course-score-search/';
const LOG_SHOWN = 8;

let expanded = false; // 动态是否全部展开，切换页面后仍然保留

export default function overview(root, actions) {
  const lead = slot(root, { class: 'lead' });
  const board = slot(root, { class: 'field' });
  const notes = slot(root, { class: 'notes' });
  const lower = h('div', { class: 'lower' });
  root.append(lower);
  const charts = slot(lower, { class: 'charts' });
  const log = slot(lower, { class: 'log' });

  return function render(state) {
    const { account, demo, grades, history, monitor, scale } = state;
    const news = unseen(history);
    const before = history.findLast((entry) => entry.unseen)?.gpa_before;
    const term = currentTerm(grades);

    lead([account?.id, monitor, news, term, before, grades?.gpa], () => headline(state, news, term, before, actions));
    board([account?.id, monitor.channels, news, grades, before], () =>
      grades?.courses.length ? fullBoard(news, term, grades, before) : steps(account, monitor.channels));
    notes([account?.id, demo, monitor.channels, monitor.undelivered, grades?.evaluation_pending], () => [
      grades?.evaluation_pending &&
        note('有课没评教', '成绩被教务系统藏起来了。', link(SCORE_PAGE, '去评教')),
      monitor.undelivered &&
        note('有渠道没收到上次的通知', `${monitor.undelivered}。`, link('#/settings', '检查设置')),
      account && !demo && !monitor.channels &&
        note('还没设置通知', '出分只会显示在这里。', link('#/settings', '设置通知')),
      demo && note('这是演示', '数据都是虚构的，点「立即检查」看看出分时的样子。'),
    ]);
    const released = grades?.courses.filter((course) => course.score) ?? [];
    const fresh = { ids: new Set(news.map((one) => one.course.id)), name: news.every((one) => kindOf(one) === 'scored') ? '新出的' : '有更新的' };
    charts([grades?.semesters, released, news], () => [
      grades?.semesters.filter((one) => one.gpa != null).length > 1 && trend(grades.semesters, scale),
      released.some((course) => course.letter) && distribution(released, scale, fresh),
    ]);
    const expand = () => {
      expanded = true;
      showLog();
      lower.querySelector(`.log > ol > :nth-child(${LOG_SHOWN + 1})`).focus();
    };
    // 日期也要比：过了零点，「16:42」得改成「昨天 16:42」
    const showLog = () => log([grades && history, expanded, new Date().toDateString()], () => grades && timeline(history, expand));
    showLog();
    lower.hidden = !grades;
  };
}

/** 页面的底色：news 铺红，stop 是墨色，等人登录；空的是平常。 */
export function mood({ account, history, monitor }) {
  const news = unseen(history);
  if (news.some(worthRed)) return 'news';
  return needsLogin(account, monitor) && !news.length ? 'stop' : '';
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

const note = (title, detail, action) => h('p', null, h('b', null, title), h('span', null, detail), action);

const needsLogin = (account, { activity, status }) =>
  account && (activity === 'awaiting_login' || (status === 'login_required' && activity !== 'checking'));

// ---- 没看过的变动 ----

/** 「有一门」「两门」，后面接说明。 */
const some = (number) => (number > 1 ? '' : '有') + count(number);

/** 变动的种类，按好消息在前的顺序。title 是全是这一种时的标题，word 用来数「一门出分，一门改分」。 */
const KINDS = {
  scored: { title: (n) => (n > 1 ? `${count(n)}出分了` : '出分了'), word: '出分' },
  rescored: { title: (n) => `${some(n)}改分了`, word: '改分' },
  edited: { title: (n) => `${some(n)}课信息变了`, word: '有变动' },
  parts: { title: (n) => `出了${count(n)}的分项成绩`, word: '只出了分项' },
  removed: { title: (n) => `${some(n)}成绩被撤回`, word: '被撤回' },
};

const finalOf = (fields) => fields.find((field) => field.label === '最终成绩');

function kindOf({ course, fields, kind }) {
  const final = finalOf(fields);
  if (kind === 'removed' || (final && !final.new)) return 'removed';
  if (!course.score) return fields.every(({ label, old }) => !old && label in course.items) ? 'parts' : 'edited';
  if (kind === 'new' || (final && !final.old)) return 'scored';
  return final ? 'rescored' : 'edited';
}

/** 只有不及格或者撤回的时候，不铺红。 */
const worthRed = (change) => kindOf(change) !== 'removed' && !change.course.failed;

/** 每门课只留最近的一条；不及格和撤回的排在最后。出分、改分以后又补了分项的，还是当成出分、改分。 */
export function unseen(history) {
  const latest = new Map();
  for (const change of history.filter((entry) => entry.unseen).flatMap((entry) => entry.changes)) {
    const { id } = change.course;
    const newer = latest.get(id);
    if (!newer) latest.set(id, change);
    else if (newer.course.score && kindOf(newer) === 'edited' && ['scored', 'rescored'].includes(kindOf(change))) {
      latest.set(id, { ...change, course: newer.course });
    }
  }
  const order = Object.keys(KINDS);
  const rank = (change) => (worthRed(change) ? order.indexOf(kindOf(change)) : order.length);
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

function headline({ account, grades, monitor }, news, term, before, actions) {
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
    { id: 'check', class: main, 'aria-disabled': checking && 'true', onclick: busy(actions.check) },
    checking ? '正在检查' : '立即检查',
  );
  const say = (title, detail, button) => [
    h('div', null, h('h1', { tabindex: -1 }, clauses(title)), h('p', null, clauses(gpaLine(before, grades?.gpa), detail))),
    h(
      'div',
      { class: 'row' },
      news.length > 0 && h('button', { id: 'seen', class: 'primary', onclick: busy(actions.markSeen) }, '已阅'),
      button,
    ),
  ];

  const tail = remaining(term);
  const checked = !active
    ? `现在不在查分时段（北京时间 ${monitor.active_hours}），只维持登录。${last}。`
    : monitor.checked_at
      ? `${since('上次检查', monitor.checked_at)}${next}。`
      : '马上开始第一次检查。';

  if (news.length) {
    const report = (detail, button) => say(newsTitle(news) + tail, [breakdown(news), detail], button);
    if (!account) return report('已经退出登录，查分停着。', login('登录'));
    if (activity === 'awaiting_login') return report('登录过期了，链接已经推送到你的通知渠道，也可以直接在这里登录。', login('在这里登录'));
    if (needsLogin(account, monitor)) return report(`登录过期了，查分停着。${last}。`, login('重新登录'));
    return report(problem ? `${problem}${next}。` : checked, check);
  }
  if (!account) {
    return term
      ? say('已经退出登录，查分停着', `${last}。`, login('登录'))
      : say('登录后开始查分', '用微信扫一下就行，不用保存密码。', login('登录'));
  }
  if (activity === 'awaiting_login') {
    const detail = '链接已经推送到你的通知渠道，在微信里点开并确认；也可以直接在这里登录。';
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

/** 手机上总绩点排在课程后面，第一屏看不到，所以在标题下面先说一句。 */
function gpaLine(before, gpa) {
  if (gpa == null) return null;
  const [old, now] = [fixed(before ?? gpa), fixed(gpa)];
  return h('b', { class: 'moved' }, before == null ? `总绩点 ${now}。` : old === now ? `总绩点还是 ${now}。` : `总绩点 ${old} → ${now}。`);
}

// ---- 榜 ----

function fullBoard(news, term, grades, before) {
  const fresh = new Set(news.map((one) => one.course.id));
  const rest = (term?.courses ?? []).filter((course) => !fresh.has(course.id));
  const board = h(
    'ol',
    { class: 'board', 'data-news': news.length },
    !news.length && term && h('li', { class: 'title' }, h('h2', { class: 'upright' }, vertical(fullName(term)))),
    news.map((one) => wide(one, term)),
    [...rest.filter((c) => c.score), ...rest.filter((c) => !c.score)].map((course) => narrow(course, term)),
    total(grades, before),
  );
  // 手机上一排最多放五列，多了就均匀分成几排
  board.style.setProperty('--tier', Math.ceil(rest.length / Math.ceil(rest.length / 5)) || 1);
  return board;
}

/** 还没有成绩时，榜上写着要做的三件事，做完一件淡下去一件。 */
function steps(account, channels) {
  const step = (done, title, text, action) =>
    h('li', { class: done ? 'done' : '' }, h('h2', { class: 'upright' }, title), h('p', null, h('span', null, text), action));
  return h(
    'ol',
    { class: 'board steps' },
    step(account, '微信扫码登录', [account && '已经登录。', '成绩和登录信息加密存在你自己的设备上。']),
    step(
      channels,
      '选好通知渠道',
      channels ? clauses(`已经设了${count(channels, '个')}。`) : '微信、邮箱、钉钉、飞书都可以，发条测试看看收不收得到。',
      link('#/settings', '去设置'),
    ),
    step(false, '剩下的等它查', '只要程序开着、电脑没睡眠，关掉网页也接着查，一出分就通知你。'),
  );
}

/** 竖着写学期，年份用汉字：「26 秋」→「二〇二六年秋季学期」。认不出的照原样。 */
function fullName({ name: raw, short }) {
  const [, year, season] = short.match(/^(\d\d) ([春夏秋])$/) ?? [];
  return year ? `二〇${[...year].map((digit) => '〇一二三四五六七八九'[digit]).join('')}年${season}季学期` : raw;
}

/** 没看过的：占一大列，分数是整页最大的字。不及格和撤回的不放大。 */
function wide(change, term) {
  const { course, fields } = change;
  const kind = kindOf(change);
  const gone = kind === 'removed';
  const items = Object.entries(course.items);
  const edits = editsOf(change);
  const old = finalOf(edits);
  const point = old && edits.find((field) => field.label === '绩点');
  const others = edits.filter((field) => field !== old && field !== point);
  const score = course.score || (gone && finalOf(fields)?.old);
  const where = [course.semester !== term?.name && course.term, course.teacher].filter(Boolean).join('，');
  const column = h(
    'li',
    { class: 'wide' },
    h(
      'article',
      { class: gone ? 'gone' : course.failed ? 'low' : '' },
      h('h2', { class: 'upright' }, vertical(course.name)),
      score
        ? h('div', { class: 'mark' }, figure(score, gone ? { tag: 's', hollow: true } : {}))
        : h('div', { class: 'mark parts' }, items.map(([label, value]) => h('p', null, label, figure(value, { hollow: true })))),
      h(
        'div',
        { class: 'info' },
        old && h('p', null, h('span', { class: 'clause' }, '原来', h('s', null, old.old), point?.old && '，'), point?.old && clauses(`绩点\u00a0${point.old}`)),
        h('p', null, clauses(gone ? '已撤回' : score ? gradeNote(course) : '总评还没出')),
        h('p', null, others.length ? others.map(fieldChange) : score && items.map(pair)),
        h('p', null, clauses(where)),
      ),
    ),
  );
  return sized(column, course.name);
}

function narrow(course, term) {
  const column = h(
    'li',
    { class: course.score ? '' : 'blank' },
    h('h3', { class: 'upright' }, vertical(course.name)),
    course.score
      ? h('p', null, figure(course.score), h('span', null, course.letter))
      : h('p', null, Object.entries(course.items).map(pair), course.semester !== term.name && h('span', null, course.term), h('span', null, '待公布')),
  );
  return sized(column, course.name);
}

function total({ gpa, average, credits, rank, semesters }, before) {
  const row = (label, value) => h('div', null, h('dt', null, label), h('dd', null, value));
  return h(
    'li',
    { class: 'total' },
    h(
      'article',
      null,
      h('h3', { class: 'upright' }, '总绩点'),
      h(
        'div',
        { class: 'mark' },
        gpa == null
          ? h('p', null, credits > 0 ? '出分的课都不算绩点' : '还没有出分')
          : [figure(fixed(gpa)), h('p', null, before == null ? compared(semesters, gpa) : moved(before, gpa))],
      ),
      h(
        'dl',
        null,
        row('加权平均分', fixed(average, 1)),
        row('已出分学分', plain(credits)),
        rank?.major && row('专业排名', rank.major),
        rank?.group && row('班级排名', rank.group),
      ),
    ),
  );
}

const moved = (before, gpa) => (fixed(before) === fixed(gpa) ? '和之前一样' : `之前是 ${fixed(before)}`);

function compared(semesters, gpa) {
  const previous = semesters.filter((term) => term.cumulative != null).at(-2)?.cumulative;
  if (previous == null) return null;
  const delta = gpa - previous;
  return Math.abs(delta) < 0.005 ? '和上学期末一样' : `比上学期末${delta > 0 ? '高' : '低'} ${Math.abs(delta).toFixed(2)}`;
}

const gradeNote = ({ letter, point, credit }) =>
  [point === 0 && '不及格', letter, point != null && `绩点\u00a0${gradePoint(point)}`, credit && `${plain(credit)}\u00a0学分`]
    .filter(Boolean)
    .join('，');

const pair = ([label, value]) => h('span', null, label, h('b', null, value));

/** 改了哪些地方。刚出分的不算，本来就都是新的。 */
const editsOf = (change) => (['rescored', 'edited'].includes(kindOf(change)) ? change.fields : []);

const fieldChange = ({ label, old, new: now }) => h('span', null, label, old && h('s', null, old), h('b', null, now || '无'));

// ---- 动态 ----

function timeline(history, expand) {
  const more = expanded ? 0 : history.length - LOG_SHOWN;
  return [
    h('h2', null, '动态'),
    history.length
      ? h('ol', null, history.slice(0, expanded ? undefined : LOG_SHOWN).map(entryItem))
      : h('p', { class: 'hint' }, clauses('还没有变动。以后每次出分、改分都会记在这里。')),
    more > 0 && h('button', { onclick: expand }, `再看 ${more} 条`),
  ];
}

function entryItem({ at, changes, gpa_before: before, gpa_after: after, unseen: fresh }) {
  const shifted = before != null && after != null && fixed(before) !== fixed(after);
  return h(
    'li',
    { class: fresh ? 'fresh' : '', tabindex: -1 },
    h('p', { class: 'when' }, h('time', { datetime: new Date(at * 1000).toISOString() }, when(at)), fresh && h('b', null, '新')),
    h('ul', null, changes.map(changeLine)),
    shifted && h('p', { class: 'shift' }, `总绩点 ${fixed(before)} → ${fixed(after)}`),
  );
}

/** 名字、分数、别的变化各占一格，从上往下扫就行。 */
function changeLine(change) {
  const { course, fields } = change;
  const kind = kindOf(change);
  const final = finalOf(fields);
  const others = editsOf(change).filter((field) => field !== final);
  const old = kind === 'removed' ? course.score || final?.old : kind === 'rescored' && final.old;
  return h(
    'li',
    null,
    h('h3', null, course.name),
    h('p', { class: 'grade' }, old && h('s', null, old), kind === 'removed' ? '撤回' : h('strong', null, course.score)),
    h('p', { class: 'hint' }, kind === 'parts' ? Object.entries(course.items).map(pair) : others.map(fieldChange)),
  );
}
