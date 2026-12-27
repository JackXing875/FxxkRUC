// node --test tests/push.test.mjs。用浏览器事件和本地窗口替身，不请求系统通知权限。
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import test from 'node:test';
import { runInNewContext } from 'node:vm';

const source = readFileSync(new URL('../src/ruc_score/web/static/push-worker.js', import.meta.url), 'utf8');
const origin = 'https://score.example.com';

function worker(windows = []) {
  const handlers = {};
  const shown = [];
  const opened = [];
  const self = {
    location: { origin },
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
  return { handlers, fire, shown, opened };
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
