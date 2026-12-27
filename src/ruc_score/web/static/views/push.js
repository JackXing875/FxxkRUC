import { api, busy, group, h, tell, toast, when } from '../dom.js';

const TOPICS = [
  ['grades', '新成绩及成绩变动'],
  ['day', '作业截止前 1 天'],
  ['hour', '作业截止前 1 小时'],
  ['traffic', '校园网低流量'],
  ['login', '教务系统登录失效'],
];

const hint = (text) => h('p', { class: 'hint' }, text);
const row = (...items) => h('div', { class: 'row' }, items);
const button = (text, click, style = '') => h('button', { type: 'button', class: style, onclick: busy(click) }, text);
const call = (action, fields) => api('mobile/push', { method: 'POST', body: { action, ...fields } });

export function checkSummary(check) {
  if (check.confirmed) return '浏览器已确认测试通知 · ' + when(check.confirmed);
  if (check.waiting) return '正在等待手机确认测试通知，最多 2 分钟。';
  return '未收到 ' + when(check.started) + ' 的测试回执。请检查手机通知中心、网络和系统权限。';
}

export function pushSummary(info) {
  if (!info.allowed.length) return '电脑已暂停通知';
  if (!info.subscribed) return info.problem || '未开启手机通知';
  const count = info.allowed.filter((t) => info.wanted.includes(t)).length;
  return count ? '已开启 ' + count + ' 类提醒' : '已暂停全部提醒';
}

// 两套选择独立保存。电脑只能限制可用范围，不能替手机同意系统授权。
export function pushChoices(info, desktop, save) {
  const inputs = TOPICS.map(([name]) => h('input', {
    type: 'checkbox', value: name, checked: info.allowed.includes(name) && (desktop || info.wanted.includes(name)),
    disabled: !desktop && !info.allowed.includes(name),
  }));
  const apply = button(desktop ? '保存允许范围' : '保存提醒选择', async () => {
    // 暂时被电脑关闭的选项保留原来的手机偏好，以后重新允许时再恢复。
    await save(inputs.filter((box) => box.disabled ? info.wanted.includes(box.value) : box.checked).map((box) => box.value));
  }, 'primary');
  const choices = h('div', { class: 'push-choices' }, TOPICS.map(([, label], i) => {
    const input = inputs[i];
    const reason = input.disabled ? '电脑已关闭' :
      desktop && !info.wanted.includes(input.value) ? '手机已关闭' : '';
    return h('label', null, input, label, reason && h('small', null, reason));
  }));
  return h('div', { class: 'push-options' }, choices, row(apply));
}

const permission = () => window.Notification?.permission;
const bytes = (key) => Uint8Array.from(atob(key.replace(/-/g, '+').replace(/_/g, '/')), (c) => c.charCodeAt(0));
const matches = (sub, key) => {
  const sent = sub?.options?.applicationServerKey;
  if (!sent) return true;
  const expected = bytes(key);
  return sent.byteLength === expected.length && new Uint8Array(sent).every((n, i) => n === expected[i]);
};

export function phonePush(root, refresh) {
  const box = h('div', { class: 'push-panel' });
  const summary = h('div');
  const controls = h('div');
  const problem = h('p', { class: 'problem', role: 'alert' });
  const status = h('p', { class: 'hint', role: 'status' });
  box.append(summary, controls, status, problem);
  root.append(group('手机系统通知', box));

  const ios = /iPhone|iPod|iPad/.test(navigator.userAgent) ||
    (navigator.platform === 'MacIntel' && navigator.maxTouchPoints > 1);
  const installed = navigator.standalone || matchMedia('(display-mode: standalone)').matches;
  let manager, subscription, key, info, working, last, lastPermission;
  if (ios && !installed) {
    summary.append(h('h3', null, '请从主屏幕开启通知'),
      hint('在 Safari 点分享，选择「添加到主屏幕」。从新图标打开，再到这里开启通知。需要 iOS 或 iPadOS 16.4 及以上。'));
    return () => {};
  }
  if (!window.isSecureContext || !('serviceWorker' in navigator) || !window.Notification) {
    summary.append(h('h3', null, '当前浏览器不支持系统通知'),
      hint('请从手机的 HTTPS 地址访问，并使用支持 Web Push 的浏览器。其他通知渠道仍可使用。'));
    return () => {};
  }

  async function prepare() {
    if (working) return;
    working = true;
    tell(problem, '');
    tell(status, '正在检查这台设备的通知权限…');
    try {
      const data = await call('status');
      ({ key, ...info } = data);
      const worker = await navigator.serviceWorker.register('/push-worker.js', { scope: '/', updateViaCache: 'none' });
      if (!worker.pushManager) throw new Error('这个浏览器没有提供系统推送功能。');
      const ready = await navigator.serviceWorker.ready;
      manager = ready.pushManager;
      subscription = await manager.getSubscription();
      if (info.subscribed && (permission() !== 'granted' || !subscription || !matches(subscription, key))) {
        info = await call('unsubscribe');
      }
      draw();
    } catch (error) {
      tell(problem, error.message || '无法准备通知服务，请刷新后重试。');
      controls.replaceChildren(button('重新检查', prepare));
    } finally {
      working = false;
      tell(status, '');
    }
  }

  async function change(operation, success) {
    if (working) return;
    working = true;
    tell(problem, '');
    tell(status, '正在处理…');
    try {
      info = await operation();
      draw();
      toast(success);
    } catch (error) {
      tell(problem, permission() === 'denied' ? '通知权限已关闭。请在系统设置中允许通知，再回来重新检查。' :
        error.name === 'NotAllowedError' ? '尚未获得通知权限。请允许系统通知后再试。' : error.message);
    } finally {
      working = false;
      tell(status, '');
      refresh();
    }
  }

  function enable() {
    return change(async () => {
      // 直接在点击事件中调用订阅接口。预先准备好 worker 和公钥，避免丢掉 Safari 用户手势。
      const sub = await manager.subscribe({ userVisibleOnly: true, applicationServerKey: bytes(key) });
      subscription = sub;
      return call('subscribe', { key, subscription: sub.toJSON() });
    }, '已开启手机通知，可发送一条测试通知');
  }

  function disable() {
    return change(async () => {
      const data = await call('unsubscribe');
      try {
        await subscription?.unsubscribe();
        subscription = null;
      } catch {
        tell(problem, '面板已停止推送。请在系统设置中清除浏览器的旧订阅。');
      }
      return data;
    }, '已停止向这台设备推送');
  }

  const delivery = h('div', { role: 'status' });
  function drawDelivery() {
    delivery.replaceChildren();
    if (info.sent) delivery.append(hint('上次提交成功 · ' + when(info.sent)));
    if (info.check) delivery.append(hint(checkSummary(info.check)));
  }

  function draw() {
    lastPermission = permission();
    last = JSON.stringify(info);
    const active = info.subscribed && subscription && lastPermission === 'granted';
    const enabled = info.allowed.some((t) => info.wanted.includes(t));
    summary.replaceChildren(row(h('h3', null, pushSummary(info)),
      h('span', { class: 'badge' }, lastPermission === 'granted' ? '系统已允许' :
        lastPermission === 'denied' ? '系统已关闭' : '等待授权')),
      hint('锁屏只显示提醒类型。面板重启后会自动恢复通知。退出设备或登录到期后，需重新登录并开启通知。'));
    const nodes = [];
    if (info.problem && info.subscribed) nodes.push(h('p', { class: 'problem' }, info.problem));
    if (lastPermission === 'denied') {
      nodes.push(hint('请在系统通知设置中允许 RUC-Score，或在浏览器的网站设置中允许通知。'), button('重新检查', prepare));
    } else if (!matches(subscription, key) || (!info.subscribed && info.problem && subscription)) {
      nodes.push(hint('请先清除浏览器中的旧订阅，再重新开启通知。'), button('清除旧订阅', disable));
    } else if (!active && info.allowed.length) {
      nodes.push(button('开启手机通知', enable, 'primary'));
    }
    if (active) {
      nodes.push(pushChoices(info, false, (topics) => change(() => call('topics', { topics }), '提醒选择已保存')),
        hint('校园网低流量提醒需要校内电脑在线，并已设置流量阈值。'),
        row(enabled && button('发送测试通知', () => change(() => call('test'), '推送服务已接受，请查看系统通知')),
          button('关闭手机通知', disable, 'quiet')));
      drawDelivery();
      nodes.push(delivery);
    } else if (info.subscribed) nodes.push(button('关闭手机通知', disable, 'quiet'));
    controls.replaceChildren(...nodes);
  }

  prepare();
  return (current) => {
    if (!manager || working || !current) return;
    if (permission() !== lastPermission) return prepare();
    if (JSON.stringify(current) !== last) {
      // 只更新推送状态时，保留未保存的选择、焦点和滚动位置。
      const statusOnly = JSON.stringify({ ...info, sent: current.sent, check: current.check }) === JSON.stringify(current);
      info = current;
      if (statusOnly) {
        last = JSON.stringify(current);
        drawDelivery();
      } else draw();
    }
  };
}
