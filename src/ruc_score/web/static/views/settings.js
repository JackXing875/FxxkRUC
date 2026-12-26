import { api, busy, clauses, group, h, since, slot, tell, toast, when } from '../dom.js';
import campusLogin from './campus.js';
import whereabouts from './server.js';

const DETAILS = {
  full: ['完整', '出分了：古代汉语 88'],
  course: ['只有课程名', '出分了：古代汉语'],
  minimal: ['只提示有更新', '有新的成绩动态'],
};
const METHODS = { wechat: '微信', password: '密码', token: ' token ' };
// 按在哪里收到来分组；没列出来的（包括以后新增的）归到「其他」
const PLACES = [
  ['微信里收', ['pushplus', 'serverchan']],
  ['群里收', ['wecom', 'feishu', 'dingtalk']],
  ['手机、电脑弹出', ['bark', 'ntfy', 'telegram', 'desktop']],
];

let draft; // 正在改的设置。切换页面后还在，回来接着改
let saved; // 上次保存时的样子
function keep(data) {
  draft = data;
  saved = JSON.stringify(data);
}
const dirty = () => JSON.stringify(draft) !== saved;
export const unsaved = dirty;
window.addEventListener('beforeunload', (event) => dirty() && event.preventDefault());

// 桌面版关窗口之前会来问一声，因为那里没有浏览器的「要离开吗」
let warned = false;
window.mayClose = () => {
  if (!dirty() || warned) return true;
  warned = true;
  location.hash = '#/settings';
  toast('设置里有改动没保存。再点一次关闭，就不保存了', 'bad');
  return false;
};

function phoneSettings(root, actions) {
  const leave = busy(async () => {
    await api('mobile/logout', { method: 'POST' });
    location.reload();
  });
  const phone = slot(root);
  const account = slot(root);
  const notices = slot(root);
  return ({ mobile, account: student, monitor, server }) => {
    phone(mobile, () => group('手机访问',
      h('h3', null, '已连接到我的面板'),
      h('p', { class: 'hint phone-address' }, mobile.origin),
      h('p', { class: 'hint' }, '只结束这台设备的访问，教务系统仍保持登录，后台任务继续运行。'),
      h('div', { class: 'row' }, h('button', { onclick: leave }, '退出此设备'))));
    account(student, () => group('教务系统',
      h('h3', null, student ? [student.name, student.id].filter(Boolean).join(' · ') : '还没有登录'),
      h('p', { class: 'hint' }, server?.phase === 'there' ? '查分、选课和作业提醒在服务器上运行。' : '请保持运行面板的设备在线。'),
      h('div', { class: 'row' }, h('button', { onclick: actions.login }, student ? '重新登录教务系统' : '登录教务系统'))));
    notices([monitor.channels, monitor.desktop], () => group('通知和管理',
      h('h3', null, monitor.channels ? `已启用 ${monitor.channels} 个通知渠道` : '还没设置通知渠道'),
      monitor.desktop && monitor.channels === 1 && h('p', { class: 'hint' }, '目前只在电脑上提醒。'),
      h('p', { class: 'hint' }, '请在电脑端管理通知渠道、校园网账号和服务器。')));
  };
}

export default function settings(root, actions) {
  root.append(h('header', { class: 'page' }, h('h1', null, '设置')));
  if (actions.remote) return phoneSettings(root, actions);
  const account = slot(root);
  const phone = slot(root);
  const connection = campusLogin(root, actions);
  const place = whereabouts(root, actions);
  const form = h('form', null, h('p', { class: 'loading' }, '正在读取'));
  const campus = h('div', { role: 'status' });
  const network = slot(campus);
  const about = program(actions);
  root.append(form, about.node);
  form.addEventListener('submit', (event) => event.preventDefault());
  let failed = false;
  let away; // 设置是从哪里读来的：换了地方运行，要重新读
  if (dirty()) show();
  else load();

  async function load() {
    try {
      keep(await api('settings'));
      show();
    } catch (error) {
      failed = true;
      form.replaceChildren(h('p', { class: 'problem' }, error.message));
    }
  }

  function show() {
    const unsaved = h('p', { role: 'status' });
    const mark = () => {
      warned = false;
      form.classList.toggle('dirty', dirty());
      tell(unsaved, dirty() ? '有改动没保存' : '');
    };
    const catalog = Object.fromEntries(draft.catalog.map((kind) => [kind.type, kind]));
    const channels = h('div', { class: 'channels' });
    const addChannel = (channel) => {
      const box = channelForm(channel, catalog[channel.type], () => {
        draft.channels.splice(draft.channels.indexOf(channel), 1);
        const next = box.nextElementSibling?.querySelector('summary') ?? form.querySelector('.directory button');
        box.remove();
        next.focus();
        mark();
      });
      channels.append(box);
      return box;
    };
    draft.channels.forEach(addChannel);
    const add = (type) => {
      const channel = { id: null, type, detail: '', values: {} };
      draft.channels.push(channel);
      const box = addChannel(channel);
      box.scrollIntoView({ block: 'center' });
      box.querySelector('input, select').focus({ preventScroll: true });
      mark();
    };
    const save = async () => {
      // 折叠起来的地方，浏览器没法提示哪里没填对
      for (const field of form.querySelectorAll('details :invalid')) field.closest('details').open = true;
      if (!form.reportValidity()) return;
      const opened = [...channels.children].map((box) => box.open);
      keep(await api('settings', { method: 'PUT', body: draft }));
      show();
      form.querySelectorAll('details').forEach((box, i) => (box.open = opened[i]));
      toast('设置已保存');
      actions.refresh();
    };
    const working = form.contains(document.activeElement);
    form.oninput = form.onchange = mark;
    form.replaceChildren(
      h(
        'fieldset',
        { disabled: draft.read_only },
        draft.read_only && h('p', { class: 'hint locked' }, '配置来自环境变量 RUC_SCORE_CONFIG，这里只能查看。'),
        group(
          '通知',
          h('p', { class: 'hint' }, clauses('出分时会同时发到你添加的每个渠道。登录过期时，登录链接也发到那里。')),
          draft.env_channels.length > 0 && h('p', { class: 'hint' }, `环境变量里还配置了：${draft.env_channels.join('、')}。`),
          channels,
          !draft.read_only && [h('h3', null, '添加渠道'), directory(draft.catalog, add)],
          h('h3', null, '通知里写多少'),
          h('p', { class: 'hint' }, clauses('选后两种可以隐藏分数和作业内容。「只提示有更新」也会隐藏课程名和截止时间。')),
          h('div', { class: 'samples', role: 'radiogroup', 'aria-label': '通知里写多少' }, Object.entries(DETAILS).map(detailChoice)),
        ),
        group(
          '查分',
          h('p', { class: 'fill' }, '每隔 ', numberInput(draft.monitor, 'interval_minutes', '分钟数', 3, 720), ' 分钟查一次。'),
          h('p', { class: 'fill' }, '只在北京时间 ', hours(0), ' 到 ', hours(1), ' 之间查分，其余时间只维持登录。'),
          h(
            'p',
            { class: 'fill' },
            '登录过期时把登录链接发给你，过 ',
            numberInput(draft.login, 'cooldown_hours', '间隔小时数', 1, 72),
            ' 小时还没点，就再发一次。',
          ),
          h(
            'div',
            { class: 'checks' },
            toggle('ranking', '同时查专业排名'),
            toggle('include_minor', '包括辅修、双学位课程'),
            toggle('include_graduate', '包括研究生课程'),
          ),
        ),
        // 服务器上的程序旧一些的话，还没有这一项
        draft.traffic &&
          group(
            '校园网流量',
            h('p', { class: 'fill' }, '可用流量少于 ', numberInput(draft.traffic, 'remind_below', '流量少于多少 GB 时提醒', 0, 1000, 'any'), clauses(' GB 时提醒我，填 0 关闭提醒。自动登录单独设置。')),
            campus,
          ),
        !draft.read_only &&
          h(
            'div',
            { class: 'save' },
            h('button', { class: 'primary', type: 'button', onclick: busy(save) }, '保存'),
            h('button', { type: 'button', class: 'discard', onclick: load }, '放弃修改'),
            unsaved,
            h('p', { class: 'hint' }, `保存在 ${draft.path}`),
          ),
      ),
    );
    mark();
    if (working) form.querySelector('.save button').focus({ preventScroll: true });
  }

  // ---- 控件 ----

  function detailChoice([value, [name, sample]]) {
    const input = h('input', { type: 'radio', name: 'detail', value, checked: draft.privacy.detail === value });
    input.addEventListener('change', () => (draft.privacy.detail = value));
    return h('label', null, input, h('span', null, name), h('q', null, sample));
  }

  function toggle(key, text) {
    const input = h('input', { type: 'checkbox', checked: draft.monitor[key] });
    input.addEventListener('change', () => (draft.monitor[key] = input.checked));
    return h('label', null, input, text);
  }

  function hours(index) {
    const current = draft.monitor.active_hours.split('-')[index].trim();
    const whole = Array.from({ length: 24 }, (_, hour) => `${String(hour + index).padStart(2, '0')}:00`);
    const options = whole.includes(current) ? whole : [current, ...whole];
    const select = h(
      'select',
      { 'aria-label': index ? '结束时间' : '开始时间' },
      options.map((time) => h('option', { value: time }, time)),
    );
    select.value = current;
    select.addEventListener('change', () => {
      const range = draft.monitor.active_hours.split('-');
      range[index] = select.value;
      draft.monitor.active_hours = range.join('-');
    });
    return select;
  }

  // ---- 登录 ----

  function showAccount(current) {
    const button = (text, action) => h('button', { onclick: action }, text);
    if (!current) {
      return group('账号', h('h3', null, '还没有登录'), h('p', { class: 'hint' }, '登录教务系统之后才能查分。'), h('div', { class: 'row' }, button('登录', actions.login)));
    }
    const { expires_at: expires, id, login_at: at, major, method, name, password_saved: remembered } = current;
    return group(
      '账号',
      h('h3', null, name),
      h('p', { class: 'hint' }, [id, major].filter(Boolean).join('，')),
      h('p', { class: 'hint' }, `${when(at)} 用${METHODS[method] ?? method}登录`, expires && `${since('，自动登录到', expires)} 为止`),
      remembered && h('p', { class: 'hint' }, clauses('记住了密码，重新登录时只用填验证码。')),
      h(
        'div',
        { class: 'row' },
        button('重新登录', actions.login),
        button('退出登录', busy(actions.logout)),
        remembered && button('删除密码', busy(actions.forget)),
      ),
      h('p', { class: 'hint' }, clauses(`退出只会清除保存的登录信息${remembered ? '和密码' : ''}，成绩记录还在。`)),
    );
  }

  return (state) => {
    account(state.account, () => showAccount(state.account));
    phone(state.mobile_origin, () => group('手机访问',
      state.mobile_origin
        ? [h('h3', null, '手机入口已配置'), h('p', { class: 'phone-address' }, state.mobile_origin),
          h('p', { class: 'hint' }, '请在手机浏览器打开上面的网址，输入独立的手机访问口令。')]
        : h('p', { class: 'hint' }, '可在运行面板的服务器上配置独立的 HTTPS 入口。默认关闭。'),
      h('a', { href: 'https://github.com/JackXing875/FxxkRUC/blob/mobile-pwa/docs/mobile.md', target: '_blank', rel: 'noreferrer' }, '手机访问与口令管理说明')));
    connection(state.campus);
    place(state);
    about.update(state);
    network([state.traffic], () => state.traffic && flow(state.traffic));
    const now = state.server?.phase === 'there' && state.server.link === 'ok';
    const moved = away !== undefined && away !== now;
    away = now;
    if (failed || (moved && !dirty())) { // 面板恢复了，或者换了地方运行
      failed = false;
      load();
    }
  };
}

const LEVELS = { ok: '正常', todo: '待办', failed: '失败' };
const RELEASES = 'https://github.com/JackXing875/FxxkRUC/releases/latest';

/** 「程序」一栏：开机自启和自动更新（只有桌面版有）、检查更新、诊断。 */
function program(actions) {
  const startup = h('input', { type: 'checkbox' });
  startup.addEventListener('change', busy(async () => {
    await api('app/autostart', { method: 'PUT', body: { on: startup.checked } });
    actions.refresh();
  }));
  const toggle = h('div', { class: 'checks', hidden: true }, h('label', null, startup, '开机自动启动，不打开窗口，只在后台运行'));
  const answer = h('div', { role: 'status' });
  const upgrade = h('button', { class: 'primary', hidden: true, onclick: busy(actions.update) });
  const fresh = h('div', { role: 'status' });
  const news = slot(fresh);
  const look = h('button', { onclick: busy(update) }, '检查更新');
  let current;
  let automatic; // 能自己下载、自己装
  async function update() {
    const { version: newer } = await api('update', { method: 'POST' });
    answer.replaceChildren();
    if (!newer) answer.append(h('p', null, `${current} 已经是最新版。`));
    else if (automatic) await actions.refresh();
    else answer.append(h('p', null, `有新版本 ${newer}，`, download('去下载'), '。'));
  }
  const diagnose = async () => {
    answer.replaceChildren(h('p', { class: 'loading' }, '正在逐项检查'));
    try {
      answer.replaceChildren(...report(await api('doctor', { method: 'POST' })));
    } catch (error) {
      answer.replaceChildren();
      throw error;
    }
  };
  return {
    node: group(
      '程序',
      toggle,
      h('p', { class: 'hint' }, clauses('查不了成绩，或者收不到通知时，可以诊断一下，看看是哪里的问题。')),
      fresh,
      h('div', { class: 'row' }, upgrade, look, h('button', { onclick: busy(diagnose) }, '诊断')),
      answer,
    ),
    update({ autostart, update: found, version }) {
      toggle.hidden = autostart == null;
      if (!startup.hasAttribute('aria-disabled')) startup.checked = !!autostart;
      current = version;
      automatic = Boolean(found);
      upgrade.hidden = found?.phase !== 'ready';
      upgrade.textContent = `更新到 ${found?.version}`;
      look.hidden = Boolean(found?.version) && found.phase !== 'waiting';
      news(found, () => found?.version && progress(found, version));
    },
  };
}

const download = (text) => h('a', { href: RELEASES, target: '_blank', rel: 'noreferrer' }, text);

/** 新版本准备到哪一步了。 */
function progress({ done, phase, problem, version }, current) {
  if (phase === 'installing') return h('p', null, clauses('正在更新，这个窗口会关掉，装好以后自动打开。'));
  if (phase === 'downloading') return h('p', null, clauses(`有新版本 ${version}，正在下载，${Math.floor(done * 100)}%。`));
  if (phase === 'ready' && !problem) return h('p', null, clauses(`新版本 ${version} 已经下载好了。`));
  const what = phase === 'ready' ? `没有更新到 ${version}，现在还是 ${current}。` : `有新版本 ${version}，还没有下载好。`;
  const next = phase === 'ready' ? '。可以再试一次，也可以' : '，也可以';
  return h('p', { class: 'problem' }, clauses(`${what}${problem}${next}`), download('自己下载安装'), '。');
}

function report(found) {
  const text = found.map(({ detail, level, name }) => [LEVELS[level], `${name}：${detail}`].filter(Boolean).join(' ')).join('\n');
  const copy = async () => {
    await navigator.clipboard.writeText(text);
    toast('已复制，提问题时可以附上');
  };
  return [
    h('ul', { class: 'report' }, found.map(({ detail, level, name }) => h('li', { class: level }, h('b', null, name), h('span', null, detail), h('i', null, LEVELS[level])))),
    navigator.clipboard && h('button', { onclick: busy(copy) }, '复制结果'),
  ].filter(Boolean);
}

/** 校园网现在还剩多少。 */
function flow({ left, page, paid, plan, problem, spent }) {
  if (problem) return h('p', { class: 'hint' }, clauses(`现在查不到：${problem}。连上以后会自动接着查。`));
  if (!spent) return h('p', { class: 'hint' }, '正在查');
  const now = [left ? `现在还剩 ${left}` : '现在不限流量', paid, spent].filter(Boolean).join('，');
  return [
    h('p', { class: 'hint' }, clauses(`${now}。`), h('a', { href: page, target: '_blank', rel: 'noreferrer' }, '去看看')),
    plan && h('p', { class: 'hint' }, clauses(`套餐是「${plan}」。`)),
  ];
}

function numberInput(target, key, label, min, max, step = 1) {
  const input = h('input', { type: 'number', min, max, step, required: true, value: target[key], 'aria-label': label });
  input.addEventListener('input', () => (target[key] = input.valueAsNumber));
  return input;
}

function directory(catalog, add) {
  const rest = catalog.filter((kind) => !PLACES.some(([, types]) => types.includes(kind.type)));
  const groups = [
    ...PLACES.map(([place, types]) => [place, types.map((type) => catalog.find((kind) => kind.type === type)).filter(Boolean)]),
    ['其他', rest],
  ];
  return h(
    'dl',
    { class: 'directory' },
    groups.map(
      ([place, kinds]) =>
        kinds.length > 0 &&
        h(
          'div',
          null,
          h('dt', null, place),
          kinds.map((kind) => h('dd', null, h('button', { type: 'button', onclick: () => add(kind.type) }, kind.label))),
        ),
    ),
  );
}

function channelForm(channel, kind, onRemove) {
  const fields = kind.options.map((option) => {
    const input = h('input', {
      type: option.secret ? 'password' : 'text',
      autocomplete: option.secret ? 'new-password' : 'off',
      value: channel.values[option.name] || (option.default ? String(option.default) : ''),
      placeholder: option.placeholder,
      required: option.required,
    });
    input.addEventListener('input', () => {
      if (option.secret && input.value.includes('•')) input.value = input.value.replaceAll('•', ''); // 圆点只表示「填过」，一改就清掉
      channel.values[option.name] = input.value.trim();
    });
    return h('label', null, h('span', null, option.label, !option.required && '（选填）'), input, option.help && h('small', null, option.help));
  });
  const detail = h(
    'select',
    null,
    h('option', { value: '' }, '和其他渠道一样'),
    Object.entries(DETAILS).map(([value, [name]]) => h('option', { value }, name)),
  );
  detail.value = channel.detail;
  detail.addEventListener('change', () => (channel.detail = detail.value));
  const test = async () => {
    if (!fields.every((field) => field.querySelector('input').reportValidity())) return;
    await api('notify/test', { method: 'POST', body: channel });
    toast(dirty() ? '已发送，收到了就点「保存」' : '已发送，去看看收到没有');
  };
  return h(
    'details',
    { open: channel.id === null },
    h('summary', null, h('b', null, kind.label), h('span', null, identity(channel, kind))),
    h('p', { class: 'hint' }, `${kind.guide}。`),
    h('div', { class: 'fields' }, fields, h('label', null, h('span', null, '通知里写多少'), detail)),
    h(
      'div',
      { class: 'row' },
      h('button', { type: 'button', onclick: busy(test) }, '发送测试'),
      h('button', { type: 'button', onclick: onRemove }, '删除'),
    ),
  );
}

/** 折叠时显示在渠道名后面、用来区分多个同类渠道的信息。 */
function identity(channel, kind) {
  const open = kind.options.find((option) => !option.secret && channel.values[option.name]);
  return open ? channel.values[open.name] : '';
}
