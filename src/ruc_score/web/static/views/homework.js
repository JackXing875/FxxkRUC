import { api, busy, confirm, h, slot, tell, toast } from '../dom.js';

const HOUR = 3600;
const DAY = 24 * HOUR;
export const now = () => Math.floor(Date.now() / 1000);
// 学校、服务器和浏览器可能在三个时区。日期输入框也一律按北京时间读写。
const beijing = (seconds) => new Date((seconds + 8 * HOUR) * 1000).toISOString();
export const dateOf = (seconds) => beijing(seconds).slice(0, 10);
export const timeOf = (seconds) => beijing(seconds).slice(11, 16);
export const weekday = (date) => new Date(date + 'T00:00:00Z').getUTCDay() || 7;
export const dayName = (day) => '周' + '一二三四五六日'[day - 1];

export function deadline(seconds) {
  const [year, month, day] = dateOf(seconds).split('-');
  const prefix = year === dateOf(now()).slice(0, 4) ? '' : year + '年';
  return `${prefix}${Number(month)}月${Number(day)}日 ${dayName(weekday(dateOf(seconds)))} ${timeOf(seconds)}`;
}

function remaining(seconds) {
  if (seconds <= 0) return '已截止';
  const minutes = Math.ceil(seconds / 60);
  const hours = Math.floor(minutes / 60);
  if (hours >= 24) return `还剩 ${Math.floor(hours / 24)} 天` + (hours % 24 ? ` ${hours % 24} 小时` : '');
  return '还剩 ' + [hours && `${hours} 小时`, minutes % 60 && `${minutes % 60} 分钟`].filter(Boolean).join(' ');
}

function nextAlert({ due, ahead, retrying }, monitor) {
  if (!monitor.channels) ahead = ahead.filter((lead) => monitor.phone_topics?.includes(lead === DAY ? 'day' : 'hour'));
  if (retrying) return '部分渠道发送失败，正在重试';
  if (!ahead.length) return '没有后续提醒';
  const at = due - ahead[0];
  if (at <= now()) return '已到提醒时间，等待发送';
  return `下次提醒 ${deadline(at)}`;
}

function plan(due) {
  const left = due - now();
  if (!Number.isFinite(left)) return '按北京时间填写，截止前 1 天和 1 小时各提醒一次。';
  if (left <= 0) return '截止时间已过，请检查日期和时间。';
  if (left < HOUR) return '离截止已不到 1 小时，这项作业不会再发提醒。';
  if (left < DAY) return `离截止已不到 1 天，只在 ${deadline(due - HOUR)} 提醒。`;
  return `将在 ${deadline(due - DAY)} 和 ${deadline(due - HOUR)} 提醒。`;
}

function advice({ demo, monitor, server }, blocked) {
  if (blocked) return blocked;
  if (demo) return '这是演示，作业只保留到退出，不会发送消息。';
  const settings = h('a', { href: '#/settings' }, '设置通知');
  const phone = monitor.phone_topics?.some((key) => key === 'day' || key === 'hour');
  if (!monitor.channels && !phone) return ['还没开启作业提醒。', settings];
  if (!phone && monitor.desktop && monitor.channels === 1) return ['目前只在电脑上提醒。可在手机上开启系统通知，也可添加微信、Bark 或邮件等渠道。', settings];
  if (server?.phase === 'there') return '服务器会按时发送提醒，电脑可以关机。';
  return ['提醒需要 RUC-Score 在运行。休眠或关机错过的提醒，会在恢复后、截止前补发。', h('a', { href: '#/settings' }, '放到服务器上')];
}

/** 总览先列未截止的三项。已截止但未勾选的仍可展开处理。 */
export function upcoming(items, at) {
  const pending = items.filter((item) => !item.done);
  const next = pending.filter((item) => item.due > at).sort((a, b) => a.due - b.due);
  return { next: next.slice(0, 3), total: next.length, past: pending.length - next.length };
}

function shortDeadline(due, at) {
  const date = dateOf(due);
  if (date === dateOf(at)) return '今天';
  if (date === dateOf(at + DAY)) return '明天';
  const [year, month, day] = date.split('-');
  const prefix = year === dateOf(at).slice(0, 4) ? '' : year + '年';
  return `${prefix}${Number(month)}月${Number(day)}日`;
}

export function homework(root, actions, { compact = false } = {}) {
  let expanded = false;
  let state, courses, blocked, identity;
  const title = h('h2', { tabindex: -1 }, '作业');
  const add = h('button', { class: compact ? 'quiet add-task' : 'primary', onclick: () => edit() },
    compact ? '＋ 记作业' : '记一项作业');
  const more = h('button', { class: 'quiet', onclick: () => {
    expanded = !expanded;
    draw(state, courses, blocked, identity);
  } });
  const section = h('section', { class: 'section homework' },
    h('div', { class: 'heading' }, title, compact && more, add));
  root.append(section);
  const hint = slot(section, { class: 'hint' });
  const editor = h('div');
  section.append(editor);
  const open = slot(section);
  const finished = h('details');
  section.append(finished);
  const completed = slot(finished);
  // summary 必须是 details 的第一个直接子节点。轮询更新时保留展开状态。
  const summary = h('summary');
  finished.prepend(summary);

  const jump = () => {
    title.focus({ preventScroll: true });
    section.scrollIntoView({ block: 'start' });
  };

  async function save(method, body) {
    await api('homework', { method, body });
    await actions.refresh();
  }

  function close() {
    editor.replaceChildren();
    add.hidden = false;
    if (compact) section.classList.remove('editing');
  }

  function edit(item = {}, course = item.course) {
    if (blocked) return;
    if (editor.firstChild) {
      editor.scrollIntoView({ block: 'center' });
      toast('请先保存或取消正在填写的作业');
      return;
    }
    add.hidden = true;
    if (compact) section.classList.add('editing');
    const cancel = () => {
      close();
      add.focus({ preventScroll: true });
    };
    const form = assignment(courses, course, item, cancel, async (body) => {
      if (blocked) throw new Error(blocked);
      await save(item.id ? 'PUT' : 'POST', body);
      if (!editor.contains(form)) return;
      cancel();
      toast('作业已保存');
    });
    editor.append(form);
    form.querySelector(course ? '[name=what]' : 'select:not(:disabled), [name=course]').focus({ preventScroll: true });
    form.scrollIntoView({ block: 'center' });
  }

  function task(item) {
    const { course, done, due, id, what } = item;
    const name = [course, what].filter(Boolean).join(' · ');
    const at = now();
    const left = due - at;
    const check = h('input', {
      type: 'checkbox', checked: done, disabled: !!blocked, id: `check-${id}`,
      'aria-label': `${done ? '标为未完成' : '标为完成'} ${name}`,
      async onchange() {
        check.disabled = true;
        try {
          await save('PUT', { id, done: check.checked });
        } catch (error) {
          check.checked = done;
          toast(error.message, 'bad');
        } finally {
          check.disabled = !!blocked;
        }
      },
    });
    if (compact && !expanded && !done) {
      return h('li', null, h('label', null, check),
        h('button', { class: 'task-summary', disabled: !!blocked, id: `edit-${id}`, onclick: () => edit(item) },
          h('span', null, h('b', null, course), what && h('small', null, what)),
          h('time', { class: left <= DAY ? 'soon' : '', datetime: beijing(due).slice(0, 16) + '+08:00' },
            shortDeadline(due, at), h('small', null, timeOf(due)))));
    }
    const remove = busy(async () => {
      if (!(await confirm('删除这项作业？', [name, `${deadline(due)} 截止`], '删除'))) return;
      await save('DELETE', { id });
      if (editor.firstChild?.dataset.id === id) close();
      toast('作业已删除');
    });
    return h('li', null, check,
      h('div', null, h('label', { for: check.id }, h('b', null, course), what && h('span', null, what)),
        h('p', { class: 'hint' }, h('time', { datetime: beijing(due).slice(0, 16) + '+08:00' }, deadline(due)),
          !done && left > 0 && !blocked && (state.monitor.channels > 0 || state.monitor.phone_topics?.length > 0) && h('span', null, nextAlert(item, state.monitor)))),
      !done && h('span', { class: left <= DAY ? 'remaining soon' : 'remaining' }, remaining(left)),
      !blocked && h('div', { class: 'task-actions' },
        h('button', { class: 'quiet', id: `edit-${id}`, onclick: () => edit(item) }, '修改'),
        h('button', { class: 'quiet', onclick: remove }, '删除')));
  }

  function draw(current, names, problem, key) {
    state = current;
    courses = names;
    blocked = problem || state.homework?.problem;
    if (identity !== key) {
      close();
      expanded = finished.open = false;
    }
    identity = key;
    add.disabled = !!blocked;
    if (compact) section.classList.toggle('blocked', !!blocked);
    const items = state.homework?.items ?? [];
    const preview = compact && !expanded;
    const at = now();
    const { next, total, past } = preview ? upcoming(items, at) : {};
    const todo = preview ? next : items.filter((item) => !item.done);
    if (compact) {
      section.classList.toggle('compact', preview);
      tell(title, preview ? '待交作业' : '全部作业');
      tell(more, expanded ? '收起' : total > 3 ? `全部 ${total} 项` : '全部');
      more.setAttribute('aria-expanded', String(expanded));
      more.hidden = !items.length && !expanded;
    }
    const done = items.filter((item) => item.done);
    hint([blocked, state.demo, state.monitor.channels, state.monitor.phone_topics, state.monitor.desktop, state.server?.phase], () => advice(state, blocked));
    open([todo, preview, past, blocked, state.monitor.channels, state.monitor.phone_topics, Math.floor(at / 60)], () => [
      todo.length ? h('ul', { class: preview ? 'upcoming' : 'tasks' }, todo.map(task)) :
        !blocked && h('p', { class: 'no-tasks' }, preview ? '没有待交的作业。' : '没有待完成的作业。'),
      preview && past > 0 && h('button', { class: 'quiet overdue', onclick: () => more.click() }, `${past} 项已截止，展开处理`),
    ]);
    finished.hidden = preview || !done.length;
    tell(summary, `已完成（${done.length}）`);
    completed(preview ? null : [done, blocked], () => !preview && h('ul', { class: 'tasks' }, done.map(task)));
  }

  return { draw, jump, add: (name) => edit({}, name) };
}

function assignment(courses, course, item, cancel, save) {
  const known = courses.includes(course);
  const picker = h('select', { 'aria-label': '课表中的课程', disabled: !courses.length },
    courses.map((name) => h('option', { value: name, selected: name === course }, name)),
    h('option', { value: '', selected: !known && !!course }, '手动输入课程'));
  const manual = h('input', { name: 'course', value: known ? '' : course ?? '', maxlength: 160, placeholder: '填写课程名', required: true });
  const other = h('label', null, '课程名', manual);
  const sync = () => { other.hidden = manual.disabled = !!picker.value; };
  picker.addEventListener('change', () => { sync(); if (!picker.value) manual.focus(); });
  sync();
  const what = h('input', { name: 'what', value: item.what ?? '', placeholder: '如第 3 章习题（选填）', maxlength: 500 });
  const date = h('input', { type: 'date', required: true, value: item.due ? dateOf(item.due) : '' });
  const time = h('input', { type: 'time', required: true, step: 60, value: item.due ? timeOf(item.due) : '23:59' });
  const due = () => date.value + 'T' + time.value;
  const planText = h('p', { class: 'hint', role: 'status' });
  const update = () => {
    const unchanged = item.due && due() === beijing(item.due).slice(0, 16);
    const text = unchanged && !item.done && item.due > now() ? nextAlert(item) : plan(Date.parse(due() + ':00+08:00') / 1000);
    tell(planText, item.done ? '已完成的作业不会发送提醒。' : text);
  };
  date.addEventListener('input', update);
  time.addEventListener('input', update);
  update();
  const submit = h('button', { class: 'primary', type: 'submit' }, '保存');
  const back = h('button', { type: 'button', onclick: cancel }, '取消');
  const form = h('form', { class: 'assignment', 'data-id': item.id },
    h('h3', null, item.id ? '修改作业' : '记一项作业'),
    h('div', { class: 'fields' }, h('label', { hidden: !courses.length }, '课程', picker), other, h('label', null, '作业内容', what)),
    h('div', { class: 'fields' }, h('label', null, '截止日期', date), h('label', null, '时间（北京）', time)),
    planText, h('div', { class: 'row' }, submit, back));
  form.addEventListener('submit', async (event) => {
    event.preventDefault();
    if (submit.disabled) return;
    submit.disabled = back.disabled = true;
    try {
      await save({ id: item.id, course: picker.value || manual.value, what: what.value, due: due() });
    } catch (error) {
      toast(error.message, 'bad');
    } finally {
      submit.disabled = back.disabled = false;
    }
  });
  return form;
}
