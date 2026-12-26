// node --test tests/agenda.test.mjs。只用 Node 内置的测试工具和虚构的面板响应。
import assert from 'node:assert/strict';
import test from 'node:test';
import { lessonState, weekOf } from '../src/ruc_score/web/static/views/agenda.js';
import { dateOf, now, timeOf, upcoming } from '../src/ruc_score/web/static/views/homework.js';
import { classesOn, watchSchedule } from '../src/ruc_score/web/static/views/schedule.js';

test('北京周一零点换周，跨年时日期仍然连续', () => {
  const monday = Date.parse('2026-12-27T16:00:00Z') / 1000;
  assert.equal(timeOf(monday - 1), '23:59');
  assert.equal(weekOf(monday - 1).at(-1), '2026-12-27');
  assert.equal(dateOf(monday), '2026-12-28');
  assert.deepEqual(weekOf(monday), [
    '2026-12-28', '2026-12-29', '2026-12-30', '2026-12-31', '2027-01-01', '2027-01-02', '2027-01-03',
  ]);
});

test('按校历周次和星期排课，排除停开、会议和时间待定的条目', () => {
  const monday = { day: 1, weeks: [2, 4] };
  const all = { day: 1, weeks: [] };
  const lessons = [monday, all, { ...monday, day: 0 }, { ...monday, meeting: true }, { ...monday, suspended: true }];
  assert.deepEqual(classesOn(lessons, '2026-12-28', 2), [monday, all]);
  assert.deepEqual(classesOn(lessons, '2026-12-28', 3), [all]);
  assert.deepEqual(classesOn(lessons, '2026-12-29', 2), []);
  assert.deepEqual(classesOn(lessons, '2026-12-28', undefined), []);
});

test('上课和下课的分钟边界，缺少时间时不猜测上课状态', () => {
  const lesson = { starts: '08:00', ends: '09:30' };
  assert.equal(lessonState(lesson, '07:59', lesson), '下一节');
  assert.equal(lessonState(lesson, '08:00'), '上课中');
  assert.equal(lessonState(lesson, '09:30'), '已结束');
  assert.equal(lessonState({ starts: '', ends: '' }, '08:00'), '');
});

test('最近三项只数未完成且尚未截止的作业，不打乱原清单', () => {
  const items = [12, 9, 14, 13, 11, 10].map((due) => ({ due }));
  items.push({ due: 12, done: true }, { due: 8, done: true });
  const { next, total, past } = upcoming(items, 10);
  assert.deepEqual(next.map((one) => one.due), [11, 12, 13]);
  assert.equal(total, 4);
  assert.equal(past, 2);
  assert.equal(items[0].due, 12);
});

const state = { account: { id: 'a' }, homework: { items: [] }, monitor: {} };
const table = (name, age = 0) => ({ lessons: [{ name }], read_at: now() - age });

test('先显示缓存，过期后只更新一次，轮询不反复请求课表', async (t) => {
  const requests = [];
  t.mock.method(globalThis, 'fetch', async (path, { method, body }) => {
    requests.push([method, path]);
    if (method === 'POST') assert.deepEqual(JSON.parse(body), { semester: '', insist: false });
    return Response.json(method === 'GET' ? table('原课表', 43200) : table('新课表'));
  });
  const shown = [];
  const reader = watchSchedule({ isConnected: true }, (_, { names }) => shown.push(names));
  await reader.update(state);
  await reader.update(state);
  assert.deepEqual(requests, [['GET', '/api/timetable?semester='], ['POST', '/api/timetable']]);
  assert.deepEqual(shown.slice(0, 3), [[], ['原课表'], ['新课表']]);
});

test('读取失败保留课表，未登录、等待登录或服务器断开时不自动同步', async (t) => {
  const school = t.mock.method(globalThis, 'fetch', async (_, { method }) =>
    method === 'GET' ? Response.json(table('旧课', 86400)) : Response.json({ error: '无法更新' }, { status: 503 }));
  let current;
  const reader = watchSchedule({ isConnected: true }, (_, view) => { current = view; });
  await reader.update(state);
  assert.equal(current.problem, '无法更新');
  assert.deepEqual(current.names, ['旧课']);
  for (const changes of [{ account: null }, { monitor: { activity: 'awaiting_login' } },
    { account: { id: 'b' }, monitor: { status: 'login_required' } }, { server: { phase: 'there', link: 'lost' } }]) {
    await reader.update({ ...state, ...changes });
  }
  assert.equal(school.mock.calls.filter(({ arguments: args }) => args[1].method === 'POST').length, 1);
});

test('换账号后迟到的旧响应不会覆盖新课表，离开页面后不会发起同步', async (t) => {
  const host = { isConnected: true };
  const responses = [];
  t.mock.method(globalThis, 'fetch', () => new Promise((resolve) => responses.push(resolve)));
  let current;
  const reader = watchSchedule(host, (_, view) => { current = view; });
  const first = reader.update(state);
  const second = reader.update({ ...state, account: { id: 'b' } });
  responses[1](Response.json(table('乙')));
  await second;
  responses[0](Response.json(table('甲', 86400)));
  await first;
  assert.deepEqual(current.names, ['乙']);
  const last = reader.update(state);
  host.isConnected = false;
  responses[2](Response.json(table('甲', 86400)));
  await last;
  assert.equal(responses.length, 3);
});
