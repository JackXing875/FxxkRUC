import { api, busy, confirm, h, slot, tell, toast, when } from './dom.js';
import { openLogin } from './login.js';
import overview, { announcement, unseen } from './views/overview.js';
import picks from './views/picks.js';
import { announceMove } from './views/server.js';
import settings, { unsaved } from './views/settings.js';
import simulator from './views/simulator.js';
import timetable from './views/timetable.js';
import transcript from './views/transcript.js';

const VIEWS = { '': overview, transcript, simulator, timetable, picks, settings };
const main = document.getElementById('view');
const narrow = matchMedia('(max-width: 720px)');
const corner = document.getElementById('account');
const account = slot(corner);
const icon = document.getElementById('icon');
const offline = document.getElementById('offline');
const spoken = document.getElementById('spoken');
const unread = document.getElementById('unread');
const upgrade = document.getElementById('update');
const version = document.getElementById('version');

let state;
let loadedAt;
let view;
let update;
let timer;
let checkedBefore;
let pairing = false;

const actions = {
  get mobile() { return narrow.matches && !document.documentElement.classList.contains('app'); },
  get remote() { return !!state?.mobile; },
  login: () => openLogin(state.account, state.server?.phase === 'there', () => schedule(400), !!state.mobile), // 等后台开始查分，再来看新的状态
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
  async forget() {
    await api('login/saved', { method: 'DELETE' });
    await refresh();
  },
  async update() {
    const { version: newer } = state.update;
    const texts = [
      'RUC-Score 会关掉十几秒，装好以后自动打开。成绩、登录、设置、课表、作业和选课清单都会保留。',
      unsaved() && '设置里有改动没有保存，更新以后就没有了。',
      [h('a', { href: `https://github.com/JackXing875/FxxkRUC/releases/tag/v${newer}`, target: '_blank', rel: 'noreferrer' }, '看看更新了什么')],
    ];
    if (!(await confirm(`更新到 ${newer}`, texts.filter(Boolean), '更新'))) return;
    await api('app/update', { method: 'POST' });
    await refresh();
  },
};
upgrade.addEventListener('click', busy(actions.update));

// ---- 数据 ----

async function refresh() {
  if (pairing) return;
  clearTimeout(timer);
  const before = state;
  try {
    const next = await api('state');
    if (pairing) return;
    state = next;
    loadedAt = Date.now() / 1000;
    offline.hidden = true;
  } catch (error) {
    if (pairing) return;
    if (before?.mobile && (error.status === 401 || error.code === 'mobile_closed')) {
      // 清除成绩、打开的对话框和未提交的表单，再显示新的访问口令页。
      document.body.replaceChildren();
      location.reload();
      return;
    }
    if (error.status === 401) return askToken(error.code === 'mobile_auth');
    const updating = state?.update?.phase === 'installing' && '正在更新，装好以后这里会自动恢复。';
    tell(offline, updating || `${error.message}。${state ? `下面还是 ${when(loadedAt)} 的内容。` : ''}`);
    offline.hidden = false;
  }
  schedule(pace());
  if (!offline.hidden) return;
  if (before && before.version !== state.version) location.reload(); // 程序更新过了，页面也要换成新的
  announce();
  report(before?.picks.targets ?? []);
  announceMove(before?.server, state.server);
  if (main.className === 'gate') navigate(); // 另一个标签页里已经通过了认证
  else draw();
}

function pace() {
  if (document.hidden || !state) return 30000;
  const { phase = 'here', doing } = state.server ?? {};
  const { activity } = state.monitor;
  const updating = ['downloading', 'installing'].includes(state.update?.phase);
  if (state.mobile?.push?.check?.waiting) return 3000;
  if (activity === 'checking' || updating || state.setup?.running || doing || ['moving', 'leaving'].includes(phase)) return 1200;
  return view === picks || activity === 'awaiting_login' ? 3000 : 10000;
}

function schedule(delay) {
  clearTimeout(timer);
  timer = setTimeout(refresh, delay);
}

/** 手动检查结束后说一声结果；有新成绩时页面本身就会变，登录过期时总览上也写着，不必再弹提示。 */
function announce() {
  const { activity, checked_at: checkedAt, status, problem } = state.monitor;
  if (checkedBefore === undefined || activity === 'checking' || checkedAt === checkedBefore) return;
  checkedBefore = undefined;
  if (status === 'unchanged') toast(unseen(state.history).length ? '没有别的新成绩' : '没有新成绩');
  else if (problem && !(status === 'login_required' && view === overview)) toast(problem, status === 'busy' ? '' : 'bad');
}

/** 等着的班有了结果，页面开着就说一声。 */
function report(before) {
  const waiting = new Set(before.filter((one) => one.status === 'waiting').map((one) => one.id));
  for (const { id, name, status } of state.picks.targets) {
    if (waiting.has(id) && status !== 'waiting') toast(`${status === 'selected' ? '选上了' : '不再等名额了'}：${name}`);
  }
}

// ---- 页面 ----

function draw() {
  document.body.dataset.activity = state.monitor.activity;
  const fresh = unseen(state.history).length;
  const place = document.querySelector('.bar nav [aria-current] > span')?.textContent;
  document.title = [fresh && `(${fresh})`, place && `${place} -`, 'RUC-Score'].filter(Boolean).join(' ');
  unread.textContent = fresh;
  unread.hidden = !fresh;
  unread.parentNode.setAttribute('aria-label', fresh ? `总览，${fresh} 门没看过` : '总览');
  // 标签页的图标也会变成砖红的，切到别的网页时一样看得到
  const face = fresh ? '/static/icon-news.svg' : '/static/icon.svg';
  if (icon.getAttribute('href') !== face) icon.setAttribute('href', face);
  tell(spoken, announcement(state));
  tell(version, state.version);
  upgrade.hidden = state.update?.phase !== 'ready';
  tell(upgrade, `更新到 ${state.update?.version}`);
  account(state.account, accountChip);
  corner.hidden = !state.account && view === overview; // 总览的标题下面已经有登录按钮
  update ??= view(main, actions); // 等认证通过再初始化，手机不会去读取电脑端的设置
  update(state);
}

function accountChip() {
  if (!state.account) return h('button', { onclick: actions.login }, '登录');
  const { name, method, login_at: since } = state.account;
  const how = { wechat: '微信', password: '密码', token: ' token ' }[method] ?? method;
  return h('span', { title: `${when(since)} 用${how}登录` }, name);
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
  update = undefined;
  if (state) draw();
  window.scrollTo(0, 0);
}

function askToken(remote) {
  offline.hidden = true;
  corner.hidden = true;
  if (main.className === 'gate') return;
  state = undefined;
  let manual = remote;
  const input = h('input', { required: true, spellcheck: 'false' });
  const submit = h('button', { class: 'primary' });
  const problem = h('p', { class: 'problem', role: 'alert' });
  const title = h('span');
  const mode = h('button', { type: 'button', class: 'quiet', onclick: () => {
    manual = !manual;
    prepare();
    input.focus();
  } });
  const form = h('form', null, h('label', null, title, input), problem, submit, remote && mode);
  function prepare() {
    input.value = '';
    input.type = manual ? 'text' : 'password';
    input.name = manual ? 'pair_code' : 'token';
    input.autocomplete = manual ? 'one-time-code' : 'current-password';
    input.setAttribute('autocapitalize', manual ? 'characters' : 'none');
    input.placeholder = manual ? 'XXXX-XXXX-XXXX-XXXX' : '';
    if (remote) input.maxLength = manual ? 24 : 64;
    tell(title, manual ? '一次性配对码' : remote ? '手机访问口令' : '访问口令');
    tell(submit, manual ? '配对此设备' : '进入');
    tell(mode, manual ? '改用手机访问口令' : '改用一次性配对码');
    tell(problem, '');
  }
  prepare();
  form.addEventListener('submit', async (event) => {
    event.preventDefault();
    if (submit.disabled) return;
    const value = input.value.trim();
    if (manual && !/^[A-HJ-NP-Z2-9]{16}$/i.test(value.replace(/[ -]/g, ''))) {
      tell(problem, '请输入电脑上显示的 16 位配对码，可省略短横线。');
      input.focus();
      return;
    }
    submit.disabled = mode.disabled = true;
    tell(problem, '');
    try {
      await api('auth', { method: 'POST', body: manual ? { pair_code: value } : { token: value } });
      input.value = '';
      navigate();
      await refresh();
    } catch (error) {
      tell(problem, error.message);
      input.select();
    } finally {
      submit.disabled = mode.disabled = false;
    }
  });
  main.className = 'gate';
  main.replaceChildren(
    h('h1', null, remote ? '访问我的面板' : '输入访问口令'),
    remote ? h('p', null, '在电脑「设置 → 手机访问」点「生成配对码」，展开「手动输入配对码」。也可以用手机相机直接扫码。') :
      h('p', null, '口令在启动面板时的日志里，也在那台机器的 ', h('span', null, '~/.ruc-score/web-token'), ' 里；自己设过的，就是 config.toml 里写的那个。'),
    form,
    remote && h('p', null, '配对后可以查看成绩、管理作业和操作选课。请只在自己的设备上使用。'),
  );
  input.focus();
}

// 相机打开的配对链接只在片段中带一次性凭据。先从地址栏移除，确认以后才提交。
function offerPairing() {
  if (!location.hash.startsWith('#/pair/')) return false;
  let ticket = location.hash.slice('#/pair/'.length);
  history.replaceState(null, '', '/');
  clearTimeout(timer);
  pairing = true;
  state = undefined;
  update = undefined;
  corner.hidden = offline.hidden = true;
  main.className = 'gate';
  const problem = h('p', { class: 'problem', role: 'alert' });
  const leave = () => {
    ticket = '';
    pairing = false;
    navigate();
    refresh();
  };
  const cancel = h('button', { onclick: leave }, '取消');
  const accept = h('button', { class: 'primary', onclick: busy(async () => {
    cancel.disabled = true;
    tell(problem, '');
    try {
      await api('auth', { method: 'POST', body: { pair: ticket } });
      leave();
    } catch (error) {
      if (error.code === 'pair_expired') expired();
      tell(problem, error.message);
      cancel.disabled = false;
    }
  }) }, '配对此设备');
  function expired() {
    ticket = '';
    accept.hidden = true;
    tell(cancel, '返回登录');
    tell(problem, '链接无效，请在电脑上重新生成二维码。');
  }
  main.replaceChildren(
    h('h1', null, '连接我的面板'),
    h('p', { class: 'phone-address' }, location.host),
    h('p', null, '确认后，这台设备就能查看成绩和课表、编辑作业并操作选课。请只扫描自己电脑上生成的二维码。'),
    h('div', { class: 'row' }, accept, cancel, problem),
  );
  if (location.protocol !== 'https:' || !/^[\w-]{43}$/.test(ticket)) expired();
  return true;
}

window.addEventListener('hashchange', () => {
  if (offerPairing()) return;
  pairing = false;
  navigate();
  if (document.activeElement === document.body) main.focus({ preventScroll: true }); // 点的链接跟着旧页面一起没了
  if (!state) refresh();
});
narrow.addEventListener('change', () => {
  if (state && view === overview) draw();
});
window.addEventListener('pageshow', (event) => {
  if (event.persisted && (pairing || state?.mobile)) location.reload();
});
document.addEventListener('visibilitychange', () => document.hidden || refresh());
if (!offerPairing()) {
  navigate();
  refresh();
}
