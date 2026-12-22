import { api, busy, h, toast, when } from '../dom.js';

const DETAILS = {
  full: ['完整', '出分了：古代汉语 88'],
  course: ['只有课程名', '出分了：古代汉语'],
  minimal: ['只提示有更新', '有新的成绩动态'],
};
const METHODS = { wechat: '微信', password: '密码', token: '粘贴 token' };

export default function settings(root, actions) {
  let draft;
  let account;
  root.append(h('h1', null, '设置'));
  const accountBox = h('section', { class: 'panel' });
  const form = h('form', null, h('p', { class: 'loading' }, '正在读取'));
  root.append(accountBox, form, appearance());
  form.addEventListener('submit', (event) => event.preventDefault());
  load();

  async function load() {
    try {
      show(await api('settings'));
    } catch (error) {
      form.replaceChildren(h('p', { class: 'problem' }, error.message));
    }
  }

  function show(data) {
    draft = data;
    const catalog = Object.fromEntries(data.catalog.map((kind) => [kind.type, kind]));
    const channels = h('div', { class: 'channels' });
    const addChannel = (channel) => channels.append(channelForm(channel, catalog[channel.type], draft));
    draft.channels.forEach(addChannel);
    const add = (type) => {
      const channel = { id: null, type, detail: '', values: {} };
      draft.channels.push(channel);
      addChannel(channel);
      channels.lastElementChild.querySelector('input')?.focus();
    };
    const save = async () => {
      if (!form.reportValidity()) return;
      show(await api('settings', { method: 'PUT', body: draft }));
      toast('设置已保存');
      actions.refresh();
    };
    form.replaceChildren(
      h(
        'fieldset',
        { disabled: data.read_only },
        data.read_only &&
          h('p', { class: 'notice' }, '配置来自环境变量 RUC_SCORE_CONFIG，这里只能查看。'),
        h(
          'section',
          { class: 'panel' },
          h('h2', null, '通知渠道'),
          h('p', { class: 'hint' }, '出分时会同时发到下面所有渠道。登录过期时，登录链接也发到这里。'),
          data.env_channels.length > 0 &&
            h('p', { class: 'hint' }, `环境变量里还配置了：${data.env_channels.join('、')}`),
          channels,
          h(
            'div',
            { class: 'add' },
            h('span', null, '添加'),
            data.catalog.map((kind) => h('button', { type: 'button', onclick: () => add(kind.type) }, kind.label)),
          ),
        ),
        h(
          'section',
          { class: 'panel' },
          h('h2', null, '通知里写多少'),
          h('p', { class: 'hint' }, '通知会经过第三方服务器，不想让分数出现在上面就选后两种。'),
          h('div', { class: 'choices' }, Object.entries(DETAILS).map(([value, text]) => detailChoice(value, text))),
        ),
        h(
          'section',
          { class: 'panel' },
          h('h2', null, '监控'),
          h('label', { class: 'inline' }, '每隔', numberInput(draft.monitor, 'interval_minutes', 3, 720), '分钟查一次'),
          h('label', { class: 'inline' }, '只在', hours(0), '到', hours(1), '之间查分，其余时间只维持登录'),
          toggle('ranking', '同时查专业排名'),
          toggle('include_minor', '包括辅修、双学位课程'),
          toggle('include_graduate', '包括研究生课程'),
          h(
            'label',
            { class: 'inline' },
            '登录过期时，推送链接后等我',
            numberInput(draft.login, 'wait_minutes', 1, 60),
            '分钟；',
            numberInput(draft.login, 'cooldown_hours', 1, 72),
            '小时内不重复推送',
          ),
        ),
        h(
          'div',
          { class: 'save' },
          h('button', { class: 'primary', type: 'button', onclick: busy(save) }, '保存设置'),
          h('span', { class: 'hint' }, `保存在 ${data.path}`),
        ),
      ),
    );
  }

  // ---- 控件 ----

  function detailChoice(value, [name, sample]) {
    const input = h('input', { type: 'radio', name: 'detail', value, checked: draft.privacy.detail === value });
    input.addEventListener('change', () => (draft.privacy.detail = value));
    return h('label', null, input, h('span', null, name, h('small', null, `「${sample}」`)));
  }

  function toggle(key, text) {
    const input = h('input', { type: 'checkbox', checked: draft.monitor[key] });
    input.addEventListener('change', () => (draft.monitor[key] = input.checked));
    return h('label', { class: 'check' }, input, text);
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

  function showAccount() {
    const note = account
      ? `${account.name}（${account.id}），${when(account.login_at)} 用${METHODS[account.method] ?? account.method}登录`
      : '还没有登录';
    const expires = account?.expires_at && `，自动登录到 ${when(account.expires_at)} 为止`;
    accountBox.replaceChildren(
      h('h2', null, '教务系统账号'),
      h('p', null, note, expires),
      h(
        'p',
        { class: 'row' },
        h('button', { onclick: actions.login }, account ? '重新登录' : '登录'),
        account && h('button', { onclick: busy(actions.logout) }, '退出登录'),
      ),
      h('p', { class: 'hint' }, '退出只会清除本机保存的登录态，成绩记录还在。'),
    );
  }

  return (state) => {
    account = state.account;
    showAccount();
  };
}

function numberInput(target, key, min, max) {
  const input = h('input', { type: 'number', min, max, step: 1, required: true, value: target[key] });
  input.addEventListener('input', () => (target[key] = input.valueAsNumber));
  return input;
}

function channelForm(channel, kind, draft) {
  const box = h('details', { open: channel.id === null });
  const headline = h('summary', null, kind.label, h('small', null, identity(channel, kind)));
  const fields = kind.options.map((option) => {
    const input = h('input', {
      type: option.secret ? 'password' : 'text',
      autocomplete: option.secret ? 'new-password' : 'off',
      value: channel.values[option.name] || (option.default ? String(option.default) : ''),
      placeholder: option.placeholder,
      required: option.required,
    });
    input.addEventListener('input', () => (channel.values[option.name] = input.value.trim()));
    if (option.secret) input.addEventListener('focus', () => input.select());
    return h('label', null, option.label, !option.required && h('i', null, '选填'), input, option.help && h('small', null, option.help));
  });
  const detail = h(
    'select',
    null,
    h('option', { value: '' }, '跟随下面的设置'),
    Object.entries(DETAILS).map(([value, [name]]) => h('option', { value }, name)),
  );
  detail.value = channel.detail;
  detail.addEventListener('change', () => (channel.detail = detail.value));
  const test = async () => {
    await api('notify/test', { method: 'POST', body: channel });
    toast('已发送，去看看收到没有');
  };
  const remove = () => {
    draft.channels.splice(draft.channels.indexOf(channel), 1);
    box.remove();
  };
  box.append(
    headline,
    h('p', { class: 'hint' }, kind.guide),
    h('div', { class: 'fields' }, fields, h('label', null, '通知里写多少', detail)),
    h(
      'p',
      { class: 'row' },
      h('button', { type: 'button', onclick: busy(test) }, '发送测试'),
      h('button', { type: 'button', class: 'quiet', onclick: remove }, '删除'),
    ),
  );
  return box;
}

/** 折叠时显示在渠道名后面、用来区分多个同类渠道的信息。 */
function identity(channel, kind) {
  const open = kind.options.find((option) => !option.secret && channel.values[option.name]);
  return open ? channel.values[open.name] : '';
}

function appearance() {
  const names = { '': '跟随系统', light: '浅色', dark: '深色' };
  const select = h('select', { 'aria-label': '外观' }, Object.entries(names).map(([v, n]) => h('option', { value: v }, n)));
  select.value = localStorage.getItem('theme') ?? '';
  select.addEventListener('change', () => {
    if (select.value) {
      localStorage.setItem('theme', select.value);
      document.documentElement.dataset.theme = select.value;
    } else {
      localStorage.removeItem('theme');
      delete document.documentElement.dataset.theme;
    }
  });
  return h('section', { class: 'panel' }, h('h2', null, '外观'), h('p', null, select));
}
