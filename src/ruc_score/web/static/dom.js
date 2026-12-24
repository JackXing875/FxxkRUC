// 小工具：创建节点、格式化、请求接口、提示条。
// 课程名等文字一律以文本节点插入，不拼 HTML。

const SVG = 'http://www.w3.org/2000/svg';
const PROPERTIES = new Set(['value', 'checked', 'disabled', 'hidden', 'open', 'selected']);

export const h = (tag, props, ...children) => fill(document.createElement(tag), props, children);
export const s = (tag, props, ...children) => fill(document.createElementNS(SVG, tag), props, children);

function fill(node, props, children) {
  for (const [key, value] of Object.entries(props ?? {})) {
    if (value == null || value === false) continue;
    if (key.startsWith('on')) node.addEventListener(key.slice(2), value);
    else if (PROPERTIES.has(key) && key in node) node[key] = value;
    else node.setAttribute(key, value === true ? '' : value);
  }
  node.append(...children.flat(Infinity).filter((child) => child != null && child !== false));
  return node;
}

/**
 * 数据没变就不重画，免得打断鼠标悬停。
 * 重画时焦点留在 id 相同的按钮上；按钮没了，就放到标题上，不会掉回页面开头。
 */
export function slot(parent, props) {
  const box = h('div', props);
  parent.append(box);
  let last;
  return (data, build) => {
    const now = JSON.stringify(data) ?? '';
    if (now === last) return;
    last = now;
    const focused = box.contains(document.activeElement) && document.activeElement;
    box.replaceChildren(...[build()].flat(Infinity).filter(Boolean));
    if (!focused) return;
    const next = document.getElementById(focused.id) ?? box.querySelector('[tabindex="-1"]') ?? document.getElementById('view');
    next.focus({ preventScroll: true });
  };
}

/** 实时播报的地方，内容变了才写，否则读屏软件会反复念。 */
export function tell(node, words) {
  if (node.textContent !== words) node.textContent = words;
}

/** 几选一：并排的文字，选中的那个有下划线。选项是 [值, 名称]。 */
export function choice(label, options, current, onchange) {
  const name = `choice-${label}`;
  return h(
    'div',
    { class: 'choice', role: 'radiogroup', 'aria-label': label },
    options.map(([value, text]) =>
      h('label', null, h('input', { type: 'radio', name, value, checked: value === current, onchange: () => onchange(value) }), h('span', null, text)),
    ),
  );
}

/** 左边写是什么，右边是内容。 */
export const group = (title, ...content) =>
  h('section', { class: 'group' }, h('header', null, h('h2', null, title)), h('div', null, content));

/** 要本人点头的事。关掉窗口就是不要。 */
export function confirm(title, texts, yes) {
  return new Promise((resolve) => {
    const dialog = h(
      'dialog',
      { class: 'ask', 'aria-labelledby': 'ask' },
      h('h2', { id: 'ask' }, title),
      texts.map((text) => h('p', null, clauses(text))),
      h('div', { class: 'row' }, h('button', { class: 'primary', onclick: () => dialog.close('yes') }, yes), h('button', { onclick: () => dialog.close('') }, '取消')),
    );
    dialog.addEventListener('close', () => {
      dialog.remove();
      resolve(dialog.returnValue === 'yes');
    });
    document.body.append(dialog);
    dialog.showModal();
  });
}

// ---- 格式 ----

/**
 * 按标点分成小段，折行时先在段与段之间折，一段比一行还长才在段内折。
 * 不用 word-break: keep-all：Safari 里它会把句号甩到下一行行首。
 */
export const clauses = (...texts) => {
  const cut = (text) => text.match(/[^，。；、]*[，。；、]*[）」]*/g).filter(Boolean);
  const pieces = texts.flat(Infinity).filter(Boolean);
  return pieces.flatMap((piece) => (typeof piece === 'string' ? cut(piece).map((part) => h('span', { class: 'clause' }, part)) : piece));
};

export const fixed = (value, digits = 2) => (value == null ? '–' : value.toFixed(digits));
export const plain = (value) => (value == null ? '–' : String(Number(value.toFixed(2))));
/** 单门课的绩点：通常一位小数，写成 4.0 而不是 4。 */
export const gradePoint = (value) => fixed(value, Number.isInteger(Math.round(value * 1000) / 100) ? 1 : 2);

/** 门数写成汉字：「两门」「十二门」。 */
export function count(number, unit = '门') {
  const digits = '零一二三四五六七八九十';
  if (number === 2) return `两${unit}`;
  const [tens, ones] = [Math.floor(number / 10), number % 10];
  if (tens < 1) return digits[number] + unit;
  return `${tens > 1 ? digits[tens] : ''}十${ones ? digits[ones] : ''}${unit}`;
}

/** 时间，写法接得上前文：「上次检查 08:00」「上次检查昨天 08:00」。 */
export const since = (lead, seconds) => {
  const time = when(seconds);
  return /^[昨明]/.test(time) ? lead + time : `${lead}\u00a0${time}`;
};

export function when(seconds) {
  if (!seconds) return '';
  const date = new Date(seconds * 1000);
  const time = date.toLocaleTimeString('zh-CN', { hour: '2-digit', minute: '2-digit', hour12: false });
  const days = Math.round((midnight(new Date()) - midnight(date)) / 86400000);
  if (days === 0) return time;
  if (days === 1) return `昨天 ${time}`;
  if (days === -1) return `明天 ${time}`;
  const year = date.getFullYear() === new Date().getFullYear() ? '' : `${date.getFullYear()}年`;
  return `${year}${date.getMonth() + 1}月${date.getDate()}日 ${time}`;
}

const midnight = (date) => new Date(date.getFullYear(), date.getMonth(), date.getDate());

// ---- 接口 ----

export class ApiError extends Error {
  constructor(message, code, status) {
    super(message);
    this.code = code;
    this.status = status;
  }
}

export async function api(path, { method = 'GET', body } = {}) {
  let response;
  try {
    response = await fetch(`/api/${path}`, {
      method,
      headers: { 'X-RUC-Score': '1', 'Content-Type': 'application/json' },
      body: body && JSON.stringify(body),
    });
  } catch {
    throw new ApiError('连不上面板，它可能停了。停着就不查分，重新打开 RUC-Score 才会接着查', 'offline', 0);
  }
  const data = await response.json().catch(() => ({}));
  if (response.ok) return data;
  throw new ApiError(data.error || '面板内部出错，可以到「设置」最下面诊断一下', data.code, response.status);
}

/** 包装按钮的点击：执行期间再点不算数，失败时弹出原因。不用 disabled，那样键盘焦点会丢。 */
export const busy = (action) => async ({ currentTarget: button }) => {
  if (button.getAttribute('aria-disabled')) return;
  button.setAttribute('aria-disabled', 'true');
  try {
    await action();
  } catch (error) {
    toast(error.message, 'bad');
  } finally {
    button.removeAttribute('aria-disabled');
  }
};

// ---- 提示条 ----

export function toast(text, tone = '') {
  const box = document.getElementById('toasts');
  const note = h('p', { class: `toast ${tone}` }, text.replaceAll('`', '')); // 有些话也给命令行用，命令两边带反引号
  box.append(note);
  // 重新弹出一次，才不会被登录窗口盖住
  box.togglePopover?.(false);
  box.togglePopover?.(true);
  setTimeout(() => note.remove(), tone === 'bad' ? 9000 : 4000);
}
