import { api, busy, confirm, group, h, slot, toast, when } from '../dom.js';

const STATUS = {
  idle: '尚未检测',
  unknown: '无法确认连接',
  offline: '校园网未登录',
  online: '校园网已登录',
  other: '账号不一致',
  connecting: '正在认证',
};

// 单独的表单，不进入可转发到服务器的设置草稿。刷新连接状态时也不重建输入框。
export default function campusLogin(root, actions) {
  const container = h('div');
  const status = h('div', { class: 'campus-status', role: 'status' });
  const report = slot(status);
  const tools = h('div', { class: 'row' });
  const controls = slot(tools, { class: 'row' });
  const editor = h('div');
  const section = group('校园网认证', status, tools, editor);
  root.append(container);

  async function change(body, message) {
    const data = await api('campus', { method: body ? 'PUT' : 'DELETE', body });
    editor.replaceChildren();
    tools.hidden = false;
    draw(data);
    toast(message);
    await actions.refresh();
  }

  async function detect() {
    await api('campus/check', { method: 'POST' });
    toast('已开始检测校园网连接');
    setTimeout(actions.refresh, 1200);
  }

  function edit(current) {
    const username = h('input', { required: true, maxlength: 128, autocomplete: 'off', autocapitalize: 'off', spellcheck: 'false', placeholder: '学工号' });
    const password = h('input', { type: 'password', required: true, maxlength: 256, autocomplete: 'new-password' });
    const remember = h('input', { type: 'checkbox', required: true });
    const enabled = h('input', { type: 'checkbox', checked: current.enabled });
    const cancel = () => {
      password.value = '';
      editor.replaceChildren();
      tools.hidden = false;
      tools.querySelector('button')?.focus();
    };
    const form = h('form', { class: 'campus-form', autocomplete: 'off' },
      h('div', { class: 'fields' },
        h('label', null, h('span', null, '校园网账号'), username),
        h('label', null, h('span', null, '校园网密码'), password),
      ),
      h('div', { class: 'checks' },
        h('label', null, remember, '把校园网账号和密码加密保存在本机'),
        h('label', null, enabled, '检测到本机校园网掉线时自动登录'),
      ),
      h('p', { class: 'hint' }, '仅在本机面板运行时生效。不会注销其他账号。认证被拒绝时立即暂停，半小时内最多提交三次。'),
      h('div', { class: 'row' },
        h('button', { type: 'submit', class: 'primary' }, '保存校园网凭据'),
        h('button', { type: 'button', onclick: cancel }, '取消'),
      ),
    );
    form.addEventListener('submit', (event) => event.preventDefault());
    form.addEventListener('submit', busy(async () => {
      if (!form.reportValidity()) return;
      const body = { username: username.value.trim(), password: password.value, enabled: enabled.checked, remember: remember.checked };
      password.value = '';
      await change(body, body.enabled ? '已保存并开启校园网自动登录' : '已保存，自动登录未开启');
    }));
    tools.hidden = true;
    editor.replaceChildren(form);
    username.focus();
  }

  function draw(data) {
    const { account, enabled, saved, damaged, pause, status: phase, page, checked_at: checked, retry_at: retry, problem } = data;
    report(data, () => [
      h('div', { class: 'row' },
        h('strong', null, STATUS[phase]),
        saved && h('span', { class: 'badge' }, enabled ? (pause ? '自动登录已暂停' : '自动登录已开启') : '自动登录已关闭'),
        checked > 0 && h('span', { class: 'hint' }, `${when(checked)} 检测`),
      ),
      h('p', { class: 'hint' }, saved ? `已在本机保存 ${account}。修改时请重新输入账号和密码。` : '校园网账号单独保存，不使用教务系统的密码，也不随查分迁移到服务器。'),
      (damaged || (enabled && pause)) && h('p', { class: 'problem' }, pause),
      problem && phase !== 'offline' && !pause && h('p', { class: 'hint' }, problem),
      !window.isSecureContext && h('p', { class: 'problem' }, '请在这台电脑的本机面板或通过 HTTPS 管理凭据。'),
      retry > 0 && h('p', { class: 'hint' }, `最早在 ${when(retry)} 再试。等待期间不会重复提交。`),
    ]);
    controls([saved, account, enabled, damaged, page], () => [
      window.isSecureContext && !damaged && h('button', { type: 'button', onclick: () => edit(data) }, saved ? '修改校园网凭据' : '添加校园网账号'),
      window.isSecureContext && saved && h('button', { type: 'button', onclick: busy(async () => {
        if (!enabled && !await confirm('开启校园网自动登录？', ['检测到这台电脑连接校园网但未认证时，将使用已保存的凭据登录。'], '开启')) return;
        await change({ enabled: !enabled }, enabled ? '已关闭校园网自动登录' : '已开启校园网自动登录');
      }) }, enabled ? '关闭自动登录' : '开启自动登录'),
      window.isSecureContext && (saved || damaged) && h('button', { type: 'button', onclick: busy(async () => {
        if (await confirm('删除校园网凭据？', ['本机将停止自动认证并删除保存的校园网账号和密码。当前连接不受影响。'], '删除')) {
          await change(null, '校园网凭据已删除');
        }
      }) }, '删除校园网凭据'),
      h('button', { type: 'button', onclick: busy(detect) }, '立即检测'),
      h('a', { href: page, target: '_blank', rel: 'noreferrer' }, '校园网登录页 ↗'),
    ]);
  }

  return (data) => {
    if (!data) {
      editor.replaceChildren();
      container.replaceChildren();
      return;
    }
    if (!section.isConnected) container.replaceChildren(section);
    draw(data);
  };
}
