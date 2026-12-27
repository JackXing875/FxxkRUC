// 管理请求单独发送，不进入通用设置、草稿或 /api/state。搬到服务器后走原来的 SSH 通道。
import { api, busy, confirm, group, h, slot, tell, toast, when } from '../dom.js';

import { certificate, deploy } from './https.js';
import { checkSummary, pushChoices, pushSummary } from './push.js';

const hint = (...parts) => h('p', { class: 'hint' }, parts);
const row = (...parts) => h('div', { class: 'row' }, parts);
const button = (title, click, style = '') => h('button', { type: 'button', class: style, onclick: busy(click) }, title);
const guide = () => h('a', { href: 'https://github.com/JackXing875/FxxkRUC/blob/mobile-pwa/docs/mobile.md',
  target: '_blank', rel: 'noreferrer' }, '部署说明');

export default function mobileAccess(root) {
  const box = h('div', { class: 'phone-admin' });
  root.append(box);
  let place;
  return ({ demo, server }) => {
    const where = demo ? 'demo' : (server?.phase === 'left' ? 'here' : server?.phase ?? 'here');
    const next = where === 'there' && server.link !== 'ok' ? 'offline' : where;
    if (place === next) return;
    place = next;
    const panel = h('div');
    box.replaceChildren(panel);
    if (place === 'here' || place === 'there') manage(panel, place === 'there' ? server.host : '');
    else {
      const message = place === 'demo' ? '演示模式不启用手机入口。' :
        place === 'offline' ? '等电脑重新连上服务器，就能管理手机访问。' : '搬迁结束后可以管理手机访问。';
      panel.append(group('手机访问', hint(message, ' ', guide())));
    }
  };
}

function manage(panel, remote) {
  const title = h('div');
  const setup = slot(title);
  const identity = h('div');
  const showCertificate = slot(identity);
  const pairing = h('div');
  const devices = h('div');
  const list = slot(devices);
  const notice = h('p', { role: 'status', class: 'problem' });
  const tools = h('div');
  const options = slot(tools);
  panel.append(group('手机访问', title, identity, notice, pairing, devices, tools));

  let target, pending, timer, countdown;
  let working = false;
  let awaitingReceipt = false;
  let revision = 0;
  const refresh = () => run('status');

  function poll() {
    clearTimeout(timer);
    timer = setTimeout(() => {
      if (!panel.isConnected) return;
      if (document.hidden) poll();
      else refresh();
    }, pending || awaitingReceipt ? 2300 : 20000);
  }

  async function run(action, fields = {}) {
    if (!panel.isConnected) return;
    if (working) {
      if (action !== 'status') toast('正在处理上一次操作，请稍后再试');
      return;
    }
    const seq = ++revision;
    clearTimeout(timer);
    const probe = action === 'pair' || action === 'check';
    working = action !== 'status';
    if (probe) {
      notice.className = 'hint';
      tell(notice, '正在检查 HTTPS 证书和面板连接…');
    }
    try {
      const data = action === 'deploy'
        ? await deploy(remote, { target, origin: fields.origin, port: fields.port }, fields.live)
        : await api('mobile/manage', { method: 'POST', body: { action, target, ...fields } });
      if (!data) return;
      if (seq !== revision || !panel.isConnected) return;
      if (!data.target) throw new Error('请先把运行面板的程序更新到支持手机配对的版本。');
      if (action !== 'status' || target !== data.target || notice.className === 'problem') tell(notice, '');
      target = data.target;
      awaitingReceipt = data.devices?.some((device) => device.push?.check?.waiting);
      draw(data);
      if (probe) tell(notice, 'HTTPS 证书有效，已连到当前面板，未登录访问会被拦截。');
      if (action === 'deploy') {
        notice.className = 'hint';
        tell(notice, 'HTTPS 已部署并通过验证，请用手机相机扫码。');
        pairing.scrollIntoView({ block: 'center' });
      }
      if (action === 'config' && data.caddyfile) showSecret('Caddy 站点配置', data.caddyfile,
        '包含代理密钥。请将整段保存为 Caddyfile.mobile，按部署说明安装并重载 Caddy。不要分享或截图。');
      if (action === 'rotate' && data.code) showSecret('新的手机访问口令', data.code,
        '只显示这一次，请保存到密码管理器。旧口令、配对码和所有手机登录已失效。');
      if (action === 'disable') toast('手机入口已关闭，请同时移除 Caddy 中的站点');
      if (action === 'revoke') toast('已退出这台设备');
      if (action === 'push_rules') toast('已保存这台设备的通知范围');
      if (action === 'push_test') toast('推送服务已接受，请在这台设备上查看通知');
      if (action === 'push_remove') toast('已移除这台设备的推送订阅');
    } catch (error) {
      if (seq !== revision || !panel.isConnected) return;
      if (probe) showCertificate(null, () => hint('证书及代理状态待核对'));
      notice.className = 'problem';
      tell(notice, error.message);
      if (!target) setup('error', () => row(button('重新读取', refresh), guide()));
    } finally {
      if (seq === revision) {
        working = false;
        if (panel.isConnected && target) poll();
      }
    }
  }

  function draw(data) {
    const { origin, listening, broken, port } = data;
    showCertificate([data.certificate, listening], () => listening &&
      (certificate(data.certificate) || hint('证书尚未验证。点「检查连接」查看签发者和有效期。')));
    const disable = async () => {
      if (await confirm('关闭手机访问', ['所有手机会退出，旧口令和配对码失效。查分、作业提醒和教务系统登录不受影响。', '请同时移除 Caddy 中的站点。'], '关闭入口')) await run('disable');
    };
    setup([target, origin, listening, broken, port], () => {
      if (broken) return [hint('手机配置损坏，请清除后重新开启。'), button('清除手机配置', disable)];
      if (!origin) return setupForm(port, !!remote, run);
      return [
        row(h('strong', { class: 'phone-address' }, origin),
          h('span', { class: 'badge' }, listening ? '端口已就绪' : '未启动')),
        hint(`${remote ? '服务器' : '此电脑'} · 仅本机端口 ${port}。${remote ? '可通过 SSH 部署 HTTPS，也可手动配置。' : '首次使用请先部署 Caddy 配置，再检查连接。'} `, guide()),
        row(listening ? button('生成配对码', () => run('pair'), 'primary') : button('启动入口', () => run('start'), 'primary'),
          listening && button('检查连接', () => run('check')),
          remote && listening && button('部署 HTTPS', () => run('deploy', { origin, port, live: true })),
          button('查看 Caddy 配置', () => run('config'))),
      ];
    });
    if (pending && pending !== data.pending) {
      const phone = data.devices?.find((one) => one.id === pending);
      if (phone) tell(notice, `${phone.name} 已配对，可在下方修改设备名称。`);
      removeQR();
    }
    if (data.qr && data.pending) showQR(data);
    else if (data.pending && !pending) {
      // 另一窗口生成的码、刷新后丢失的码都不能再读出。
      pairing.replaceChildren(row(hint('有一组配对码等待使用。生成新码会替换它。'),
        button('取消配对', () => run('cancel', { id: data.pending }), 'quiet')));
    } else if (!data.pending) pairing.replaceChildren();
    list([target, data.devices], () => listening && deviceList(data.devices, run, refresh));
    options([target, origin], () => origin && row(button('重置手机口令', async () => {
      if (await confirm('重置手机访问口令', ['扫码无需口令。只有需要手动登录或旧口令泄露时，才需要重置。', '这会退出所有设备并取消待用的配对码，无需更改 Caddy。'], '生成新口令')) await run('rotate');
    }, 'quiet'), button('关闭手机访问', disable, 'quiet')));
  }

  function removeQR() {
    clearInterval(countdown);
    pairing.replaceChildren();
    pending = undefined;
  }

  function showQR({ qr, pending: id, seconds, pair_code: code }) {
    if (!/^data:image\/png;base64,[\w+/=]+$/.test(qr)) throw new Error('配对码格式有误，请重新生成');
    removeQR();
    pending = id;
    const expires = Date.now() + seconds * 1000;
    const time = h('strong');
    const cancel = () => run('cancel', { id });
    pairing.append(h('div', { class: 'pair-code' },
      h('img', { src: qr, alt: '一次性手机配对二维码', draggable: 'false' }),
      h('div', null, time, hint('用手机相机扫码，在打开的页面点「配对此设备」。只能用一次，请勿转发。'),
        code && h('details', { class: 'manual-pair' },
          h('summary', null, '手动输入配对码'),
          h('code', null, code),
          hint('主屏幕应用要求登录时，在手机上输入上方配对码。与二维码共用一次机会，无需重置口令。')),
        row(button('取消配对', cancel), button('换一张', () => run('pair'), 'quiet')))));
    const tick = () => {
      const remaining = Math.ceil((expires - Date.now()) / 1000);
      if (!panel.isConnected || remaining <= 0) {
        removeQR();
        if (panel.isConnected) refresh();
      } else tell(time, `等待配对 · ${remaining} 秒后失效`);
    };
    countdown = setInterval(tick, 1000);
    tick();
  }
  setup('loading', () => hint('正在读取手机入口…'));
  refresh();
}

function setupForm(port, remote, run) {
  const host = h('input', { required: true, placeholder: 'score.example.com', autocomplete: 'off', autocapitalize: 'off', spellcheck: 'false' });
  const local = h('input', { type: 'number', required: true, min: 1024, max: 65535, value: port });
  const address = () => {
    const site = host.value.trim();
    return { origin: site.includes('://') ? site : `https://${site}`, port: local.valueAsNumber };
  };
  const form = h('form', { class: 'phone-form', hidden: true },
    h('div', { class: 'fields' }, h('label', null, h('span', null, 'HTTPS 域名'), host), h('label', null, h('span', null, '本机端口'), local)),
    hint('使用自己的专用域名。端口只供同一台机器上的 Caddy 连接，请勿开放到公网。'),
    row(h('button', { class: 'primary' }, remote ? '检测并部署 HTTPS' : '开启入口'),
      remote && button('仅开启入口', () => form.reportValidity() && run('enable', address())),
      button('取消', () => {
      form.hidden = true;
      open.hidden = false;
      open.focus();
    })));
  form.addEventListener('submit', (event) => {
    event.preventDefault();
    run(remote ? 'deploy' : 'enable', address());
  });
  const open = button('配置手机访问', () => {
    open.hidden = true;
    form.hidden = false;
    host.focus();
  });
  return [hint(`尚未开启。在${remote ? '托管服务器' : '这台电脑'}上配置 HTTPS 后，即可扫码查看课表、成绩和作业。 `, guide()), open, form];
}

function deviceList(devices, run, refresh) {
  const revokeAll = async () => {
    if (await confirm('退出所有手机', ['已登录的设备和待用配对码全部失效。已有的手动登录口令仍然可用，如已泄露请改用「重置手机口令」。'], '全部退出')) await run('revoke_all');
  };
  return [
    row(h('h3', null, `已登录设备 · ${devices.length}`), button('刷新', refresh, 'quiet'),
      devices.length > 0 && button('全部退出', revokeAll, 'quiet')),
    devices.length ? h('ul', { class: 'phone-list' }, devices.map((device) => {
      const { id, name, login, last, paired, expires } = device;
      const method = device.manual ? '配对码' : paired ? '扫码' : '口令';
      const revoke = async () => {
        if (await confirm(`退出「${name}」`,
          [`${when(login)} ${method}登录。只有这一次登录会失效，其他设备仍可使用。`], '退出设备')) await run('revoke', { id });
      };
      return h('li', null, h('div', null, h('strong', null, name),
        hint(`${when(login)} ${method}登录 · 最近使用 ${when(last)}`),
        expires && hint(`如不再使用，将于 ${when(expires)} 退出`),
        device.push && hint(pushSummary(device.push)),
        device.push?.check && hint(checkSummary(device.push.check))),
        row(device.push && button('通知权限', () => permissions(device, run), 'quiet'),
          button('改名', () => rename(device, run), 'quiet'), button('退出', revoke, 'quiet')));
    })) : hint('暂无已登录的设备。每个浏览器单独计为一台。'),
  ];
}

function dialogBox(label, ...content) {
  const modal = h('dialog', { class: 'ask phone-dialog', 'aria-label': label }, h('h2', null, label), content);
  modal.addEventListener('close', () => modal.remove());
  document.body.append(modal);
  modal.showModal();
  return modal;
}

function permissions({ id, name, push }, run) {
  const modal = dialogBox('通知权限 · ' + name,
    hint('手机需要先同意系统授权。只发送两端都勾选的提醒，取消全部勾选即可暂停。'),
    push.sent ? hint('上次提交成功 · ' + when(push.sent)) : null,
    push.check && hint(checkSummary(push.check)),
    push.problem && h('p', { class: 'problem' }, push.problem),
    pushChoices(push, true, async (topics) => {
      modal.close();
      await run('push_rules', { id, topics });
    }),
    row(button('取消', () => modal.close()),
      push.subscribed && push.allowed.some((t) => push.wanted.includes(t)) &&
        button('发送测试通知', async () => {
          modal.close();
          await run('push_test', { id });
        }),
      push.subscribed && button('移除订阅', async () => {
        modal.close();
        if (await confirm('移除推送订阅', ['手机仍保持登录。恢复推送时，需要在手机上重新开启通知。'], '移除')) {
          await run('push_remove', { id });
        }
      }, 'quiet')));
}

function rename({ id, name }, run) {
  const field = h('input', { required: true, maxlength: 32, value: name, 'aria-label': '设备名称' });
  const form = h('form', null, field, row(h('button', { class: 'primary' }, '保存名称'), button('取消', () => modal.close())));
  const modal = dialogBox('修改设备名称', form);
  form.addEventListener('submit', (event) => {
    event.preventDefault();
    modal.close();
    run('rename', { id, name: field.value });
  });
  field.select();
}

function showSecret(label, text, message) {
  const content = h('pre', { class: 'code' }, text);
  const copy = async () => {
    try {
      await navigator.clipboard.writeText(text);
      toast('已复制，请妥善保管');
    } catch {
      getSelection().selectAllChildren(content);
      toast('已选中，请手动复制');
    }
  };
  const modal = dialogBox(label, hint(message), content, row(button('复制', copy, 'primary'), button('关闭', () => modal.close())));
}
