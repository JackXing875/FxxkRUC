import { api, busy, choice, clauses, h, since, slot, tell, toast, when } from '../dom.js';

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
window.addEventListener('beforeunload', (event) => dirty() && event.preventDefault());

export default function settings(root, actions) {
  root.append(h('header', { class: 'page' }, h('h1', null, '设置')));
  const account = slot(root);
  const form = h('form', null, h('p', { class: 'loading' }, '正在读取'));
  root.append(group('外观', appearance()), form); // 上面两组改了马上生效，下面的要保存
  form.addEventListener('submit', (event) => event.preventDefault());
  let failed = false;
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
        draft.read_only && h('p', { class: 'locked' }, '配置来自环境变量 RUC_SCORE_CONFIG，这里只能查看。'),
        group(
          '通知',
          h('p', null, clauses('出分时会同时发到你添加的每个渠道。登录过期时，登录链接也发到那里。')),
          draft.env_channels.length > 0 && h('p', null, `环境变量里还配置了：${draft.env_channels.join('、')}。`),
          channels,
          !draft.read_only && [h('h3', null, '添加渠道'), directory(draft.catalog, add)],
          h('h3', null, '通知里写多少'),
          h('p', null, clauses('通知会经过第三方服务器，不想让分数出现在上面就选后两种。')),
          h('div', { class: 'samples', role: 'radiogroup', 'aria-label': '通知里写多少' }, Object.entries(DETAILS).map(detailChoice)),
        ),
        group(
          '查分',
          h('p', { class: 'fill' }, '每隔 ', numberInput(draft.monitor, 'interval_minutes', '分钟数', 3, 720), ' 分钟查一次。'),
          h('p', { class: 'fill' }, '只在北京时间 ', hours(0), ' 到 ', hours(1), ' 之间查分，其余时间只维持登录。'),
          h(
            'p',
            { class: 'fill' },
            '登录过期时推送链接，等你 ',
            numberInput(draft.login, 'wait_minutes', '等待分钟数', 1, 60),
            ' 分钟；',
            numberInput(draft.login, 'cooldown_hours', '间隔小时数', 1, 72),
            ' 小时内不重复推送。',
          ),
          h(
            'div',
            { class: 'checks' },
            toggle('ranking', '同时查专业排名'),
            toggle('include_minor', '包括辅修、双学位课程'),
            toggle('include_graduate', '包括研究生课程'),
          ),
        ),
        !draft.read_only &&
          h(
            'div',
            { class: 'save' },
            h('button', { class: 'primary', type: 'button', onclick: busy(save) }, '保存'),
            h('button', { type: 'button', class: 'discard', onclick: load }, '放弃修改'),
            unsaved,
            h('p', { class: 'path' }, `保存在 ${draft.path}`),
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
      return group('账号', h('h3', null, '还没有登录'), h('p', null, '登录教务系统之后才能查分。'), button('登录', actions.login));
    }
    const { expires_at: expires, id, login_at: at, major, method, name } = current;
    return group(
      '账号',
      h('h3', null, name),
      h('p', null, [id, major].filter(Boolean).join('，')),
      h('p', null, `${when(at)} 用${METHODS[method] ?? method}登录`, expires && `${since('，自动登录到', expires)} 为止`),
      h('div', { class: 'row' }, button('重新登录', actions.login), button('退出登录', busy(actions.logout))),
      h('p', null, clauses('退出只会清除本机保存的登录信息，成绩记录还在。')),
    );
  }

  return (state) => {
    account(state.account, () => showAccount(state.account));
    if (failed) { // 面板恢复了，重新读一次
      failed = false;
      load();
    }
  };
}

const group = (title, ...content) =>
  h('section', { class: 'group' }, h('h2', { class: 'upright' }, title), h('div', null, content));

function numberInput(target, key, label, min, max) {
  const input = h('input', { type: 'number', class: 'blank', min, max, step: 1, required: true, value: target[key], 'aria-label': label });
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
    h('p', null, `${kind.guide}。`),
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

function appearance() {
  const names = [['', '跟随系统'], ['light', '浅色'], ['dark', '深色']];
  return choice('外观', names, document.documentElement.dataset.theme ?? '', (theme) => {
    if (theme) document.documentElement.dataset.theme = theme;
    else delete document.documentElement.dataset.theme;
    try {
      if (theme) localStorage.setItem('theme', theme);
      else localStorage.removeItem('theme');
    } catch {} // 浏览器不让网站存数据时，只在这次打开期间有效
  });
}
