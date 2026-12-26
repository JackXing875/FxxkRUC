import { h, slot } from '../dom.js';
import { dateOf, dayName, homework, now, timeOf, weekday } from './homework.js';
import { classesOn, watchSchedule } from './schedule.js';
import { period, showLesson } from './timetable.js';

const monthDay = (date) => {
  const [, month, day] = date.split('-');
  return `${Number(month)}月${Number(day)}日`;
};

export function weekOf(seconds) {
  const monday = seconds - (weekday(dateOf(seconds)) - 1) * 86400;
  return Array.from({ length: 7 }, (_, i) => dateOf(monday + i * 86400));
}

export function lessonState(lesson, time, next) {
  if (lesson.ends && lesson.ends <= time) return '已结束';
  if (lesson.starts && lesson.starts <= time && lesson.ends) return '上课中';
  return lesson === next ? '下一节' : '';
}

function calendar(dates, selected, today, week, select) {
  const other = selected !== today;
  const heading = h('header', null,
    h('h2', null, monthDay(selected), h('span', null, dayName(weekday(selected)))),
    week > 0 && h('span', null, `第 ${week} 周`),
    other && h('button', { class: 'quiet', onclick: () => select(today) }, '回今天'));
  if (!dates.length) return heading;
  const days = h('div', { class: 'day-strip', role: 'group', 'aria-label': '本周日期' }, dates.map((date, i) =>
    h('button', {
      id: `day-${date}`, 'aria-pressed': String(date === selected), 'aria-current': date === today && 'date',
      'aria-label': `${monthDay(date)} ${dayName(i + 1)}`, onclick: () => select(date),
    }, dayName(i + 1)[1], h('b', null, Number(date.slice(-2))))));
  return [heading, days];
}

function courseRow(lesson, status, details) {
  const { starts, ends, name, place, teacher } = lesson;
  const style = status === '已结束' ? 'past' : status ? 'current' : '';
  return h('li', null, h('button', { class: style, onclick: () => details(lesson) },
    h('span', { class: 'hours' }, starts || period(lesson), ends && h('small', null, ends)),
    h('span', { class: 'course' }, h('b', null, name),
      h('small', null, [place, teacher].filter(Boolean).join(' · ') || period(lesson))),
    status && h('span', { class: 'lesson-status' }, status)));
}

function emptyDay(days, date, selectedDay) {
  if (!days.length) return '暂时没有校历，请在完整课表里查看周次。';
  if (date < days[0].date) return `学期从 ${monthDay(days[0].date)} 开始。`;
  if (date > days.at(-1).date) return '这个学期已经结束。';
  if (!selectedDay?.week) return '校历里没有这一天的周次。';
  return '没有排课。';
}

export default function agenda(root, actions) {
  const dates = slot(root);
  const list = slot(root, { class: 'day-classes', 'aria-live': 'polite' });
  const book = homework(root, actions, { compact: true });
  const reader = watchSchedule(root, draw);
  let lastIdentity, lastDate, selected, dialog;

  function select(date) {
    selected = date;
    reader.redraw();
  }

  function draw(state, { table, identity, names, blocked, loading, problem }) {
    const at = now();
    const today = dateOf(at);
    if (lastIdentity !== identity || lastDate !== today) {
      dialog?.close();
      lastIdentity = identity;
      lastDate = selected = today;
    }
    book.draw(state, names, blocked, identity);
    const { lessons, days, read_at: read } = table;
    const day = days.find((one) => one.date === selected);
    const isToday = today === selected;
    const classes = classesOn(lessons, selected, day?.week);
    const time = timeOf(at);
    const next = classes.find((lesson) => lesson.starts > time);
    const statuses = classes.map((lesson) => isToday ? lessonState(lesson, time, next) : '');
    const details = (lesson) => {
      dialog = showLesson(root, lesson, blocked || state.homework?.problem ? null : book.add);
    };
    dates([today, selected, day?.week, read], () => [
      calendar(read && days.length ? weekOf(at) : [], selected, today, day?.week, select),
      new Date().getTimezoneOffset() !== -480 && h('p', { class: 'hint' }, '课程和作业均为北京时间。'),
    ]);
    list([selected, isToday, day, classes, statuses, read, loading, blocked, problem, !!state.account, state.homework?.problem], () => {
      const title = isToday ? '今天的课' : `${dayName(weekday(selected))}的课`;
      const message = !state.account ? '登录后可以同步课表。' : '还没有读到这个学期的课表。';
      return [
        h('header', null, h('h2', null, title), day?.note && h('span', null, day.note),
          h('a', { href: '#/timetable' }, '完整课表', h('span', { 'aria-hidden': 'true' }, ' ›'))),
        problem && h('p', { class: 'hint' }, read ? '更新失败，显示的是已保存的课表。' : problem),
        !read && !problem && h('p', { class: 'hint' }, blocked ? '暂时无法读取课表。' : loading ? '正在读取课表…' : message),
        read > 0 && (classes.length
          ? h('ul', null, classes.map((lesson, i) => courseRow(lesson, statuses[i], details)))
          : h('p', { class: 'hint' }, emptyDay(days, selected, day))),
      ];
    });
  }

  return reader.update;
}
