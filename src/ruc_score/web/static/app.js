import { api, h, slot, tell, toast, when } from './dom.js';
import { openLogin } from './login.js';
import overview, { announcement, mood, unseen } from './views/overview.js';
import settings from './views/settings.js';
import simulator from './views/simulator.js';
import transcript from './views/transcript.js';

const VIEWS = { '': overview, transcript, simulator, settings };
const main = document.getElementById('view');
const account = slot(document.getElementById('account'));
const icon = document.getElementById('icon');
const offline = document.getElementById('offline');
const spoken = document.getElementById('spoken');
const unread = document.getElementById('unread');

let state;
let loadedAt;
let view;
let update;
let timer;
let checkedBefore;

const actions = {
  login: () => openLogin(state.account, () => schedule(400)), // 等后台开始查分，再来看新的状态
  refresh,
  async check() {
    checkedBefore = state.monitor.checked_at ?? 0;
    await api('check', { method: 'POST' });
    state.monitor.activity = 'checking';
    draw();
    schedule(400);
  },
  async markSeen() {
    // 只到页面上最晚的一条：刚查到、还没显示出来的，不算看过。电脑校过时的话，排在最前的不一定最晚
    await api('seen', { method: 'POST', body: { until: Math.max(...state.history.map((entry) => entry.at)) } });
    await refresh();
  },
  async logout() {
    await api('logout', { method: 'POST' });
    await refresh();
  },
};

// ---- 数据 ----

async function refresh() {
  clearTimeout(timer);
  try {
    state = await api('state');
    loadedAt = Date.now() / 1000;
    offline.hidden = true;
  } catch (error) {
    if (error.status === 401) return askToken();
    tell(offline, `${error.message}。${state ? `下面还是 ${when(loadedAt)} 的内容。` : ''}`);
    offline.hidden = false;
  }
  const quiet = document.hidden || !state;
  schedule(quiet ? 30000 : state.monitor.activity === 'idle' ? 10000 : 1200);
  if (!offline.hidden) return;
  announce();
  draw();
}

function schedule(delay) {
  clearTimeout(timer);
  timer = setTimeout(refresh, delay);
}

/** 手动检查结束后说一声结果；有新成绩时页面本身就会变，登录过期时总览上也写着，不必再弹提示。 */
function announce() {
  const { activity, checked_at: checkedAt, status, problem } = state.monitor;
  if (checkedBefore === undefined || activity !== 'idle' || checkedAt === checkedBefore) return;
  checkedBefore = undefined;
  if (status === 'unchanged') toast(unseen(state.history).length ? '没有别的新成绩' : '没有新成绩');
  else if (problem && !(status === 'login_required' && view === overview)) toast(problem, status === 'busy' ? '' : 'bad');
}

// ---- 页面 ----

/** 红榜出现时从上往下展开，收起时卷上去；只在这两个时刻动，轮询和切换页面都不会触发。 */
function draw() {
  const page = document.documentElement;
  const [before, after] = [document.body.dataset.mood, moodNow()];
  const still = matchMedia('(prefers-reduced-motion: reduce)').matches;
  if (before === after || ![before, after].includes('news') || !document.startViewTransition || still) return paint();
  page.dataset.roll = after === 'news' ? 'down' : 'up';
  const change = document.startViewTransition(paint);
  change.ready.catch(() => {}); // 页面在后台时浏览器会跳过动画，不算出错
  // 动画期间页面本身点不到：点一下就直接播完，再把这一下交给点到的按钮
  const pass = ({ clientX, clientY, target }) => {
    if (target !== page) return;
    change.skipTransition();
    document.elementFromPoint(clientX, clientY)?.closest('a, button')?.click();
  };
  window.addEventListener('click', pass);
  change.finished.finally(() => {
    window.removeEventListener('click', pass);
    delete page.dataset.roll;
  });
}

const moodNow = () => (view === overview ? mood(state) : '');

function paint() {
  const { body } = document;
  body.dataset.mood = moodNow();
  body.dataset.activity = state.monitor.activity;
  const fresh = unseen(state.history).length;
  const place = document.querySelector('.bar nav [aria-current]')?.firstChild.data;
  document.title = [fresh && `(${fresh})`, place && `${place} -`, 'RUC-Score'].filter(Boolean).join(' ');
  unread.textContent = fresh;
  unread.hidden = !fresh;
  unread.parentNode.setAttribute('aria-label', fresh ? `总览，${fresh} 门没看过` : '总览');
  // 标签页的图标也跟着变红，切到别的网页时一样看得到
  const face = mood(state) === 'news' ? '/static/icon-news.svg' : '/static/icon.svg';
  if (icon.getAttribute('href') !== face) icon.setAttribute('href', face);
  tell(spoken, announcement(state));
  account(state.account, accountChip);
  update(state);
  document.querySelector('meta[name="theme-color"]').content = getComputedStyle(document.querySelector('.bar')).backgroundColor;
}

function accountChip() {
  if (!state.account) return h('button', { onclick: actions.login }, '登录');
  const { name, major, method, login_at: since } = state.account;
  const how = { wechat: '微信', password: '密码', token: ' token ' }[method] ?? method;
  return h('span', { title: `${when(since)} 用${how}登录` }, name, major && h('small', null, major));
}

function navigate() {
  const asked = location.hash.replace(/^#\/?/, '');
  const name = Object.hasOwn(VIEWS, asked) ? asked : ''; // 不认识的地址就看总览
  view = VIEWS[name];
  for (const link of document.querySelectorAll('.bar nav a')) {
    if (link.hash === `#/${name}`) link.setAttribute('aria-current', 'page');
    else link.removeAttribute('aria-current');
  }
  main.replaceChildren();
  main.className = `view-${name || 'overview'}`;
  update = view(main, actions);
  if (state) paint();
  window.scrollTo(0, 0);
}

function askToken() {
  offline.hidden = true; // 能来问口令，说明面板连得上
  if (main.className === 'gate') return; // 已经在问了，别冲掉正在输入的口令
  state = undefined;
  const input = h('input', { type: 'password', autocomplete: 'current-password', required: true });
  const form = h('form', null, h('label', null, '访问口令', input), h('button', { class: 'primary' }, '进入'));
  form.addEventListener('submit', async (event) => {
    event.preventDefault();
    try {
      await api('auth', { method: 'POST', body: { token: input.value.trim() } });
      navigate();
      await refresh();
    } catch (error) {
      toast(error.message, 'bad');
    }
  });
  document.body.dataset.mood = '';
  main.className = 'gate';
  main.replaceChildren(
    h('h1', null, '输入访问口令'),
    h('p', null, '口令在启动面板时的日志里，也在那台机器的 ~/.ruc-score/web-token 里；自己设过的，就是 config.toml 里写的那个。'),
    form,
  );
  input.focus();
}

window.addEventListener('hashchange', () => {
  navigate();
  if (document.activeElement === document.body) main.focus({ preventScroll: true }); // 点的链接跟着旧页面一起没了
  if (!state) refresh();
});
document.addEventListener('visibilitychange', () => document.hidden || refresh());
navigate();
refresh();
