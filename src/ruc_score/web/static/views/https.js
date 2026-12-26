import { api, choice, h, tell } from '../dom.js';

const request = (action, fields) => api('mobile/https', { method: 'POST', body: { action, ...fields } });
const hint = (...text) => h('p', { class: 'hint' }, text);
const cancel = (dialog, text = '取消') => h('button', { type: 'button', onclick: () => dialog.close() }, text);

export function certificate(info) {
  if (!info?.expires) return null;
  const date = (seconds) => new Date(seconds * 1000).toLocaleDateString('zh-CN');
  const left = Math.ceil((info.expires * 1000 - Date.now()) / 86400000);
  const status = left <= 0 ? '证书已过期' : `证书有效至 ${date(info.expires)} · 还剩 ${left} 天`;
  return h('div', { class: 'tls-info' },
    h('strong', { class: left < 14 ? 'problem' : '' }, status),
    hint(`${info.issuer || '可信证书'} · 上次验证 ${new Date(info.checked * 1000).toLocaleString('zh-CN', { hour12: false })}`));
}

function report(data, live) {
  const kinds = { free: '空闲', busy: '已占用', verify: '部署时确认占用程序', caddy: 'Caddy 使用中' };
  const lines = [
    ['域名解析', data.records.join('、') || '未解析'],
    ...Object.entries(data.ports).map(([port, usage]) =>
      [port.includes('/') ? port.replace('/udp', ' UDP') : `${port} TCP`, live && Number(port) >= 1024 && usage !== 'free' ? '手机入口使用中' : kinds[usage]]),
    ['Caddy', data.mode === 'shared' ? '保留原站点并重载' : data.installed ? '使用现有程序，独立运行' : '下载并校验官方安装包'],
  ];
  return h('ul', { class: 'steps tls-checks' }, lines.map(([key, value]) =>
    h('li', null, h('span', null, key), h('span', null, value))));
}

// 管理员凭据只在这次提交中使用，不放入设置草稿、轮询请求或浏览器存储。
export async function deploy(host, plan, live) {
  const dialog = h('dialog', { class: 'ask phone-dialog tls-dialog', 'aria-labelledby': 'tls-title' });
  const stage = h('div');
  const status = h('p', { class: 'hint', role: 'status' }, '正在检测域名、端口和 Caddy…');
  const problem = h('p', { class: 'problem', role: 'alert' });
  dialog.append(h('h2', { id: 'tls-title' }, '部署 HTTPS'),
    hint(`${host} · ${plan.origin}`), stage, status, problem);
  document.body.append(dialog);
  let result, timer;
  let running = false;
  const closed = new Promise((resolve) => {
    dialog.addEventListener('close', () => {
      clearTimeout(timer);
      dialog.remove();
      resolve(result);
    });
  });
  dialog.addEventListener('cancel', (event) => { if (running) event.preventDefault(); });
  dialog.showModal();
  stage.append(cancel(dialog));
  try {
    const data = await request('inspect', plan);
    if (!dialog.open) return;
    stage.replaceChildren(report(data, live));
    tell(status, '');
    if (data.problems.length) {
      tell(problem, data.problems.join('。'));
      dialog.append(cancel(dialog, '返回修改'));
    } else {
      stage.append(hint(data.mode === 'shared' ? '将添加手机站点并重载现有 Caddy。' :
        '将安装并启用独立的 Caddy 系统服务。', '请确保云防火墙已允许 TCP 80 和 443。证书或连接验证失败会回滚。'));
      login(data.mode);
    }
  } catch (error) {
    tell(status, '');
    tell(problem, error.message);
  }
  return closed;

  async function progress() {
    try {
      const data = await request('progress');
      if (running && data.note) tell(status, data.note + '…');
    } catch { /* 部署请求会报告最终结果 */ }
    if (running) timer = setTimeout(progress, 1600);
  }

  function login(mode) {
    const field = (type, required = true) => h('input', { type, required, autocomplete: 'off', spellcheck: 'false' });
    const user = field('text');
    user.value = 'root';
    const secret = h('div', { class: 'tls-secret' });
    let password, file, phrase;
    const pick = (key) => {
      password = file = phrase = null;
      if (key === 'password') {
        password = field('password');
        secret.replaceChildren(h('label', null, 'SSH 登录密码', password));
      } else {
        file = field('file');
        phrase = field('password', false);
        secret.replaceChildren(h('label', null, 'SSH 私钥文件', file),
          h('label', null, '私钥密码（可选）', phrase));
      }
    };
    pick('password');
    const submit = h('button', { class: 'primary' }, '确认并一键部署');
    const form = h('form', { autocomplete: 'off' },
      h('label', null, '管理员用户名', user),
      choice('管理员登录方式', [['password', '密码'], ['key', '私钥']], 'password', pick),
      secret, hint('使用 root 或可免密 sudo 的账号。沿用托管服务器指纹，凭据仅用于此次登录。'),
      h('div', { class: 'row' }, submit, cancel(dialog)));
    stage.append(form);
    form.addEventListener('submit', async (event) => {
      event.preventDefault();
      if (running) return;
      running = true;
      submit.disabled = true;
      tell(problem, '');
      try {
        const chosen = file?.files[0];
        if (chosen?.size > 65536) throw new Error('私钥文件不能超过 64 KB');
        const credentials = { user: user.value.trim(), password: password?.value,
          passphrase: phrase?.value, key: chosen && await chosen.text() };
        if (!dialog.open) return;
        form.reset();
        form.hidden = true;
        tell(status, '正在连接服务器，请保持电脑在线…');
        timer = setTimeout(progress, 1000);
        result = await request('deploy', { ...plan, mode, confirmed: true, ...credentials });
        dialog.close();
      } catch (error) {
        tell(status, '');
        tell(problem, error.message);
        form.remove();
        dialog.append(cancel(dialog, '返回设置'));
      } finally {
        clearTimeout(timer);
        running = false;
      }
    });
  }
}
