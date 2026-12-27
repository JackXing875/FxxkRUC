// node --test tests/push.test.mjs。用浏览器事件和本地窗口替身，不请求系统通知权限。
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import test from 'node:test';
import { runInNewContext } from 'node:vm';

const source = readFileSync(new URL('../src/ruc_score/web/static/push-worker.js', import.meta.url), 'utf8');
const origin = 'https://score.example.com';

function worker(windows = [], fetch) {
  const handlers = {};
  const shown = [];
  const opened = [];
  const self = {
    location: { origin }, fetch,
    addEventListener(name, handler) { handlers[name] = handler; },
    registration: { async showNotification(title, options) { shown.push({ title, ...options }); } },
    clients: {
      async matchAll() { return windows; },
      async openWindow(url) { opened.push(url); },
    },
  };
  runInNewContext(source, { self, URL });
  async function fire(name, data) {
    let job;
    handlers[name]({ ...data, waitUntil(promise) { job = promise; } });
    assert.ok(job);
    await job;
  }
  return { handlers, fire, shown, opened, registration: self.registration };
}

test('五类提醒和测试通知均立即可见，不接管网页请求，点按后只打开本站页面', async () => {
  const { handlers, fire, shown, opened } = worker();
  assert.equal(handlers.fetch, undefined);
  for (const [topic, route] of Object.entries({
    grades: '', login: 'settings', day: 'timetable', hour: 'timetable', traffic: '', test: 'settings',
  })) {
    await fire('push', { data: { json: () => ({ topic, title: '隐私数据', url: 'https://example.org/' }) } });
    const notification = shown.pop();
    assert.ok(notification.title && notification.body);
    assert.ok(!JSON.stringify(notification).includes('隐私数据'));
    assert.equal(notification.data, topic);
    let closed = false;
    await fire('notificationclick', { notification: { ...notification, close() { closed = true; } } });
    assert.ok(closed);
    assert.equal(opened.pop(), origin + '/#/' + route);
  }
});

test('损坏或未知的消息仍会显示安全提示，点击时不接受外部网址', async () => {
  const { fire, shown, opened } = worker();
  for (const data of [null, { json() { throw Error(); } }, { json: () => ({ topic: '__proto__' }) }]) {
    await fire('push', { data });
    assert.equal(shown.pop().title, 'RUC-Score');
  }
  await fire('notificationclick', { notification: { close() {}, data: 'https://evil.invalid' } });
  assert.deepEqual(opened, [origin + '/#/']);
});

test('优先回到打开的面板，保留扫码配对页面', async () => {
  const actions = [];
  const { fire, opened } = worker([
    { url: origin + '/#/pair/token' },
    { url: origin + '/', async focus() { actions.push('focus'); }, async navigate(url) { actions.push(url); } },
  ]);
  await fire('notificationclick', { notification: { close() {}, data: 'login' } });
  assert.deepEqual(actions, ['focus', origin + '/#/settings']);
  assert.deepEqual(opened, []);
});

test('只在测试通知展示请求成功后回传一次，使用本站登录且不接受外部目标', async () => {
  const receipt = 'af'.repeat(16);
  const sent = [];
  const { fire, shown, registration } = worker([], async (url, options) => {
    sent.push({ url, options, count: shown.length });
    throw new Error('模拟断网');
  });
  const push = (topic, code) => fire('push', { data: { json: () => ({ topic, receipt: code, url: 'https://bad.invalid/' }) } });
  await push('grades', receipt);
  await push('test', 'https://bad.invalid/');
  await push('test', receipt);
  assert.equal(shown.length, 3);
  assert.equal(shown[2].data, 'test');
  assert.ok(!JSON.stringify(shown).includes(receipt));
  assert.equal(sent.length, 1);
  const [{ url, options, count }] = sent;
  assert.equal(count, 3);
  assert.equal(url, '/api/mobile/receipt');
  assert.equal(options.credentials, 'same-origin');
  assert.equal(options.redirect, 'error');
  assert.equal(options.headers['X-RUC-Score'], '1');
  assert.equal(options.method, 'POST');
  assert.deepEqual(JSON.parse(options.body), { receipt });
  registration.showNotification = async () => { throw new Error('权限已关闭'); };
  await assert.rejects(push('test', receipt), /权限已关闭/);
  assert.equal(sent.length, 1);
});
