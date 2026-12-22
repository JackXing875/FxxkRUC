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

/** 数据没变就不重画，免得打断鼠标悬停和键盘焦点。 */
export function slot(parent, props) {
  const box = h('div', props);
  parent.append(box);
  let last;
  return (data, build) => {
    const now = JSON.stringify(data) ?? '';
    if (now === last) return;
    last = now;
    box.replaceChildren(...[build()].flat(Infinity).filter(Boolean));
  };
}

// ---- 格式 ----

export const fixed = (value, digits = 2) => (value == null ? '–' : value.toFixed(digits));
export const plain = (value) => (value == null ? '–' : String(Number(value.toFixed(2))));
/** 单门课的绩点：通常一位小数，写成 4.0 而不是 4。 */
export const gradePoint = (value) => fixed(value, Number.isInteger(Math.round(value * 1000) / 100) ? 1 : 2);

/** 时间，写法接得上前文：「上次检查 08:00」「上次检查昨天 08:00」。 */
export const since = (lead, seconds) => {
  const time = when(seconds);
  return /^[昨明]/.test(time) ? lead + time : `${lead} ${time}`;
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
    throw new ApiError('连不上面板，它可能已经停止运行', 'offline', 0);
  }
  const data = await response.json().catch(() => ({}));
  if (response.ok) return data;
  throw new ApiError(data.error || '面板内部出错，详情见终端里的日志', data.code, response.status);
}

/** 包装按钮的点击：执行期间禁用，失败时弹出原因。 */
export const busy = (action) => async (event) => {
  const button = event.currentTarget;
  button.disabled = true;
  try {
    await action();
  } catch (error) {
    toast(error.message, 'bad');
  } finally {
    button.disabled = false;
  }
};

// ---- 提示条 ----

export function toast(text, tone = '') {
  const note = h('p', { class: `toast ${tone}` }, text);
  document.getElementById('toasts').append(note);
  setTimeout(() => note.remove(), tone === 'bad' ? 9000 : 4000);
}
