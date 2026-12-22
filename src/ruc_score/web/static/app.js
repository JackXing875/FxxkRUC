import { ApiError, api, h, toast, when } from './dom.js';
import { openLogin } from './login.js';
import overview from './views/overview.js';
import settings from './views/settings.js';
import simulator from './views/simulator.js';
import transcript from './views/transcript.js';

const VIEWS = { '': overview, transcript, simulator, settings };
const main = document.getElementById('view');
const account = document.getElementById('account');

let state;
let update;
let timer;
let checkedBefore;

const actions = {
  login: () => openLogin(state.account, refresh),
  refresh,
  async check() {
    checkedBefore = state.monitor.checked_at ?? 0;
    await api('check', { method: 'POST' });
    state.monitor.activity = 'checking';
    draw();
    schedule(400);
  },
  async markSeen() {
    await api('seen', { method: 'POST' });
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
    main.classList.remove('stale');
    announce();
    draw();
  } catch (error) {
    if (error.status === 401) return askToken();
    if (!(error instanceof ApiError)) throw error;
    main.classList.add('stale');
    if (!state) main.replaceChildren(h('p', { class: 'loading' }, error.message));
  }
  const quiet = document.hidden || !state;
  schedule(quiet ? 30000 : state.monitor.activity === 'idle' ? 10000 : 1200);
}

function schedule(delay) {
  clearTimeout(timer);
  timer = setTimeout(refresh, delay);
}

/** 手动检查结束后说一声结果；有新成绩时页面本身就会变，不必再弹提示。 */
function announce() {
  const { activity, checked_at: checkedAt, status, problem } = state.monitor;
  if (checkedBefore === undefined || activity !== 'idle' || checkedAt === checkedBefore) return;
  checkedBefore = undefined;
  if (status === 'unchanged') toast('没有新成绩');
  else if (problem) toast(problem, status === 'busy' ? '' : 'bad');
}

// ---- 页面 ----

function draw() {
  const unseen = state.history.filter((entry) => entry.unseen).length;
  document.title = unseen ? `(${unseen}) RUC-Score` : 'RUC-Score';
  account.replaceChildren(...accountChip());
  update?.(state);
}

function accountChip() {
  if (!state.account) return [h('button', { onclick: actions.login }, '登录')];
  const { name, major, method, login_at: since } = state.account;
  const how = { wechat: '微信', password: '密码', token: 'token' }[method] ?? method;
  return [h('span', { title: `${when(since)} 用${how}登录` }, name, h('small', null, major))];
}

function navigate() {
  const name = location.hash.replace(/^#\/?/, '');
  const view = VIEWS[name] ?? overview;
  for (const link of document.querySelectorAll('.bar nav a')) {
    if (link.hash === `#/${name}`) link.setAttribute('aria-current', 'page');
    else link.removeAttribute('aria-current');
  }
  main.replaceChildren();
  main.className = `view-${name || 'overview'}`;
  update = view(main, actions);
  if (state) update(state);
  window.scrollTo(0, 0);
}

function askToken() {
  const input = h('input', { type: 'password', autocomplete: 'current-password', required: true });
  const form = h(
    'form',
    { class: 'gate' },
    h('h1', null, '输入访问口令'),
    h('p', null, '口令显示在启动面板时的日志里，也保存在数据目录的 web-token 文件中。'),
    h('label', null, '口令', input),
    h('button', { class: 'primary' }, '进入'),
  );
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
  main.replaceChildren(form);
  input.focus();
}

window.addEventListener('hashchange', navigate);
document.addEventListener('visibilitychange', () => document.hidden || refresh());
navigate();
refresh();
