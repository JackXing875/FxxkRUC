import { api } from '../dom.js';
import { now, weekday } from './homework.js';
import { lostContact } from './server.js';

const FRESH = 12 * 3600;
const empty = () => ({ semester: '', semesters: [], periods: [], lessons: [], days: [], read_at: 0 });

export const inWeek = (lesson, week) => !week || !lesson.weeks.length || lesson.weeks.includes(week);

export function classesOn(lessons, date, week) {
  if (!week) return []; // 缺少校历时，不能把整个学期的课都当作当天的课
  const day = weekday(date);
  return lessons.filter((lesson) => lesson.day === day && inWeek(lesson, week) && !lesson.suspended && !lesson.meeting);
}

export function watchSchedule(host, render) {
  let table = empty();
  let state, identity, problem = '', loading = false, turn = 0;

  function draw() {
    const lost = lostContact(state.server);
    const blocked = lost ? `${lost.title}。${lost.detail}` : !state.homework ? '服务器还不支持课表和作业，请先更新服务器。' : '';
    const courses = table.lessons.filter((lesson) => !lesson.meeting && !lesson.suspended);
    const names = [...new Set(courses.map((lesson) => lesson.name))];
    render(state, { identity, table, names, blocked, problem, loading });
  }

  // 先显示加密缓存。仅打开页面、换学期和手动刷新时向学校请求，轮询只更新作业。
  async function load(semester = '', insist = false) {
    const ticket = ++turn;
    const current = () => ticket === turn && host.isConnected;
    const path = `timetable?semester=${encodeURIComponent(semester)}`;
    loading = true;
    problem = '';
    if (!insist) {
      table = { ...empty(), semesters: table.semesters, semester };
    }
    draw();
    try {
      if (!insist) {
        const cached = await api(path);
        if (!current()) return;
        table = cached;
        draw();
        const age = now() - table.read_at;
        if (table.read_at && age >= 0 && age < FRESH) return;
        if (!state.account || lostContact(state.server) || state.monitor.activity === 'awaiting_login' ||
          state.monitor.status === 'login_required') return;
      }
      const result = await api('timetable', { method: 'POST', body: { semester, insist } });
      if (current()) table = result;
    } catch (error) {
      if (!current()) return;
      problem = error.message;
      // 学校可能只给了学期列表，没开放这个学期的课表。
      const cached = await api(path).catch(() => null);
      if (current() && cached) table = cached;
    } finally {
      if (current()) {
        loading = false;
        draw();
      }
    }
  }

  function update(updated) {
    state = updated;
    const key = JSON.stringify([state.account?.id, state.account?.login_at, state.grades?.student, state.server?.phase, !!lostContact(state.server), !!state.homework]);
    if (identity === key) return draw();
    identity = key;
    table = empty();
    if (state.homework) return load();
    turn++;
    loading = false;
    problem = '';
    draw();
  }

  return { load, update, redraw: draw };
}
