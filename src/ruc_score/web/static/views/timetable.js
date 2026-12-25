import { api, count, h, slot, tell } from '../dom.js';
import { dateOf, dayName, deadline, homework, now, timeOf, weekday } from './homework.js';
import { lostContact } from './server.js';

const SCHOOL = 'https://jw.ruc.edu.cn/Njw2017/index.html#/student/student-course-list/';
const FRESH = 12 * 3600;
const empty = () => ({ semester: '', semesters: [], periods: [], lessons: [], days: [], read_at: 0 });
const join = (...parts) => parts.filter(Boolean).join(' · ');
const hours = ({ starts, ends }) => [starts, ends].filter(Boolean).join('–');
const period = ({ first, last }) => (first === last ? `${first}` : `${first}–${last}`) + ' 节';
const shortDate = (date) => date.split('-').slice(1).map(Number).join('/');

export default function timetable(root, actions) {
  const status = h('p', { class: 'sub' });
  const header = h('header', { class: 'page' }, h('div', null, h('h1', null, '课表'), status));
  root.append(header);
  const commands = slot(header, { class: 'row table-commands' });
  const notice = slot(root, { class: 'schedule-note', role: 'status' });
  const controls = slot(root, { class: 'week-controls row' });
  const schedule = slot(root);
  const book = homework(root, actions);
  let table = empty();
  let state, identity, week, problem = '', loading = false, turn = 0;
  let dialog;

  function showWeek(value) {
    week = value;
    draw();
  }

  // 先显示加密缓存。仅打开页面、换学期和手动刷新时向学校请求，轮询只更新作业。
  async function load(semester = '', insist = false) {
    const ticket = ++turn;
    const current = () => ticket === turn && root.contains(header);
    const path = `timetable?semester=${encodeURIComponent(semester)}`;
    loading = true;
    problem = '';
    if (!insist) {
      week = undefined;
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
        if (!state.account || lostContact(state.server) || (table.read_at && age >= 0 && age < FRESH)) return;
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

  function draw() {
    if (!root.contains(header)) return;
    const { account, server, homework: tasks } = state;
    const lost = lostContact(server);
    const blocked = lost ? `${lost.title}。${lost.detail}` : !tasks ? '服务器还不支持课表和作业，请先更新服务器。' : '';
    const items = tasks?.items.filter((item) => !item.done) ?? [];
    const { lessons, days, read_at: read, semesters, semester } = table;
    const today = dateOf(now());
    const current = days.find((day) => day.date === today)?.week;
    const max = Math.max(0, ...days.map((day) => day.week), ...lessons.map((lesson) => lesson.weeks.at(-1) ?? 0));
    if (week > max) week = undefined;
    const chosen = week ?? current ?? 0;
    const names = [...new Set(lessons.filter((lesson) => !lesson.meeting && !lesson.suspended).map((lesson) => lesson.name))];
    book.draw(state, names, blocked, identity);
    const details = (lesson) => {
      dialog = showLesson(root, lesson, blocked || tasks?.problem ? null : book.add);
    };
    const refresh = () => load(semester, true);
    const open = items.filter((item) => item.due > now()).length;
    const summary = read ? todayText(table, today, current) : loading ? '正在读取课表…' :
      !account ? '登录后可以读取教务系统的课表。也可以直接在下面记作业。' : '还没有读到这个学期的课表。';
    tell(status, summary);
    commands([!!account, open, loading, blocked, semester, semesters], () => [
      h('button', { class: 'quiet', onclick: book.jump }, open ? `作业 ${open}` : '作业'),
      !account && !blocked && h('button', { class: 'primary', onclick: actions.login }, '登录'),
      account && h('button', { id: 'read-table', disabled: loading || !!blocked, onclick: refresh }, loading ? '读取中…' : '刷新课表'),
    ]);
    notice([blocked, problem, read], () => [
      (blocked || problem) && h('p', null, blocked || problem, read ? ' 下面显示的是已保存的课表。' : ''),
      new Date().getTimezoneOffset() !== -480 && h('p', { class: 'hint' }, '本页日期和时间均为北京时间。'),
    ]);
    controls([semester, semesters, chosen, current, max, today], () => [
      semesters.length > 0 && h('select', { id: 'semester', 'aria-label': '学期', onchange: (e) => load(e.target.value) },
        !semester && h('option', { value: '', selected: true, disabled: true }, '选择学期'),
        semesters.map(({ id, name }) => h('option', { value: id, selected: semester === id }, name || id))),
      max > 0 && weekPicker(chosen, current, max, showWeek),
    ]);
    schedule([table, chosen, today, items, blocked, tasks?.problem], () => [
      read > 0 && grid(table, chosen, today, items, details, book.jump),
      (read > 0 || !!problem) && h('div', { class: 'table-source hint' },
        h('span', null, read ? `${deadline(read)} 读取` : ''),
        h('a', { href: SCHOOL, target: '_blank', rel: 'noreferrer' }, '教务系统原课表 ↗')),
    ]);
  }

  return (updated) => {
    state = updated;
    const key = JSON.stringify([state.account?.id, state.account?.login_at, state.grades?.student, state.server?.phase, !!lostContact(state.server), !!state.homework]);
    if (identity === key) return draw();
    identity = key;
    dialog?.close();
    table = empty();
    if (state.homework) load();
    else {
      turn++;
      loading = false;
      problem = '';
      draw();
    }
  };
}

function weekPicker(chosen, current, max, show) {
  const weeks = Array.from({ length: max }, (_, i) => i + 1);
  return h('div', { class: 'week-picker row' },
    h('button', { id: 'prev-week', 'aria-label': '上一周', disabled: chosen <= 1, onclick: () => show(chosen - 1) }, '‹'),
    h('select', { id: 'week', 'aria-label': '周次', onchange: (e) => show(Number(e.target.value)) },
      h('option', { value: 0, selected: !chosen }, '整个学期'),
      weeks.map((n) => h('option', { value: n, selected: n === chosen }, `第 ${n} 周` + (n === current ? ' · 本周' : '')))),
    h('button', { id: 'next-week', 'aria-label': '下一周', disabled: chosen >= max, onclick: () => show(chosen + 1) }, '›'),
    current && chosen !== current && h('button', { class: 'quiet', onclick: () => show(undefined) }, '回本周'));
}

const inWeek = (lesson, week) => !week || !lesson.weeks.length || lesson.weeks.includes(week);

function todayText({ days, lessons }, today, current) {
  if (!days.length) return '没有读到校历，可以查看课程和周次。';
  if (today < days[0].date) return `这个学期还没开始，校历从 ${shortDate(days[0].date)} 开始。`;
  if (today > days.at(-1).date) return '这个学期已经结束。';
  if (!current) return '校历里没有今天的周次。';
  const time = timeOf(now());
  const classes = lessons.filter((lesson) => lesson.day === weekday(today) && inWeek(lesson, current) && !lesson.suspended && !lesson.meeting);
  const left = classes.filter((lesson) => !lesson.ends || lesson.ends > time);
  const first = left[0];
  const note = days.find((day) => day.date === today)?.note;
  const intro = `第 ${current} 周${note ? '，' + note : ''}，`;
  if (!first) return intro + (classes.length ? '今天的课上完了。' : '今天没有课。');
  const next = first.starts && first.starts <= time && first.ends ? '正在上' : first.starts;
  return `${intro}今天还有${count(left.length, '次课')}，${[next, first.name, first.place].filter(Boolean).join(' ')}。`;
}

/** 同一天的课按节次对齐。连上几节的跨行，落在相同格子的上下排列。 */
function grid({ days, periods, lessons }, week, today, items, details, jump) {
  const shown = lessons.filter((lesson) => inWeek(lesson, week));
  const dates = days.filter((one) => one.week === week);
  const columns = [];
  for (let day = 1; day <= 7; day++) {
    const date = dates.find((one) => weekday(one.date) === day);
    const classes = shown.filter((lesson) => lesson.day === day);
    const tasks = date ? items.filter((item) => dateOf(item.due) === date.date) : [];
    if (day <= 5 || classes.length || tasks.length) columns.push({ day, date, classes, tasks });
  }
  const due = columns.some(({ tasks }) => tasks.length);
  const fixed = shown.some((lesson) => lesson.day);
  const unplaced = shown.filter((lesson) => !lesson.day);
  const hint = !fixed && h('p', { class: 'hint no-lessons' }, week ? '这一周没有排课。' : '这个学期没有排课。');
  const other = unplaced.length > 0 && h('div', { class: 'row unplaced' }, '时间待定',
    unplaced.map((lesson) => h('button', { class: 'quiet', onclick: () => details(lesson) }, lesson.name)));
  if (!fixed && !due) return [hint, other];
  const last = Math.max(...shown.map((lesson) => lesson.last));
  const end = shown.map((lesson) => lesson.ends).sort().at(-1);
  const rows = fixed ? periods.filter((row) => row.first <= last || (row.starts && row.starts < end)) : [];
  const labels = h('div', { class: 'periods', 'aria-hidden': 'true' },
    h('div', null, '节次'),
    rows.map((row) => h('div', null, h('b', null, period(row)), h('small', null, row.starts), h('small', null, row.ends))),
    due && h('div', null, '截止'));
  const result = h('div', { class: 'week-grid' }, labels);
  result.style.setProperty('--days', columns.length);
  result.style.setProperty('--rows', rows.length + Number(due));
  for (const { day, date, classes, tasks } of columns) {
    const active = date?.date === today;
    const column = h('section', { class: active ? 'school-day today' : 'school-day' },
      h('h3', null, dayName(day), date && h('span', null, shortDate(date.date)), date?.note && h('small', null, date.note)));
    for (const group of clusters(rows, classes)) {
      const cell = h('div', { class: 'lesson-cell' }, group.lessons.map((lesson) => lessonButton(lesson, details, week)));
      cell.style.gridRow = `${group.from + 2} / span ${group.to - group.from + 1}`;
      column.append(cell);
    }
    if (tasks.length) {
      const cell = h('div', { class: 'lesson-cell deadlines' }, tasks.map((item) =>
        h('button', { class: 'lesson', onclick: jump },
          h('b', null, timeOf(item.due), ' 截止'), h('span', null, item.course), item.what && h('small', null, item.what))));
      cell.style.gridRow = String(rows.length + 2);
      column.append(cell);
    }
    if (!classes.length && !tasks.length && !date?.note) column.classList.add('empty-day');
    result.append(column);
  }
  return [hint, result, other];
}

function clusters(rows, lessons) {
  const groups = [];
  const slots = lessons.map((lesson) => {
    const actual = (row) => row.starts && row.ends && lesson.starts && lesson.ends && row.starts < lesson.ends && lesson.starts < row.ends;
    const meet = rows.some(actual) ? actual : (row) => row.first <= lesson.last && lesson.first <= row.last;
    return { lesson, from: rows.findIndex(meet), to: rows.findLastIndex(meet) };
  });
  for (const { lesson, from, to } of slots.sort((a, b) => a.from - b.from)) {
    const last = groups.at(-1);
    if (last && from <= last.to) {
      last.to = Math.max(last.to, to);
      last.lessons.push(lesson);
    } else {
      groups.push({ from, to, lessons: [lesson] });
    }
  }
  return groups;
}

function lessonButton(lesson, details, week) {
  const { name, place, suspended, span } = lesson;
  return h('button', { class: 'lesson' + (suspended ? ' suspended' : ''), onclick: () => details(lesson) },
    h('span', { class: 'lesson-time' }, hours(lesson) || period(lesson)),
    h('b', null, suspended && '停开 · ', name),
    place && h('span', null, place),
    span && (!week || /[单双]周/.test(span)) && h('small', null, span));
}

function showLesson(root, lesson, add) {
  const { name, day, title, teacher, assistant, span, place, campus, note, meeting, suspended } = lesson;
  const fields = [
    ['时间', day ? join(dayName(day), period(lesson), hours(lesson)) : '待定'],
    ['周次', span || lesson.weeks.join('、')],
    ['地点', join(campus, place)],
    ['班级', title !== name && title],
    ['教师', teacher],
    ['助教', assistant],
    ['备注', note],
  ];
  const dialog = h('dialog', { class: 'ask lesson-info', 'aria-labelledby': 'lesson-name' },
    h('h2', { id: 'lesson-name' }, suspended && '停开 · ', name),
    h('dl', null, fields.filter(([, text]) => text).map(([label, text]) => [h('dt', null, label), h('dd', null, text)])),
    h('div', { class: 'row' },
      add && !meeting && !suspended && h('button', { class: 'primary', onclick: () => { dialog.close(); add(name); } }, '记一项作业'),
      h('button', { onclick: () => dialog.close() }, '关闭')));
  root.append(dialog);
  dialog.addEventListener('close', () => dialog.remove());
  dialog.showModal();
  return dialog;
}
