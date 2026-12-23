import { api, busy, choice, clauses, h, tell, toast } from './dom.js';

const POLL = 2000;

/** 登录窗口。登录一律由本人完成：微信里确认，或亲自输入密码和验证码。 */
export function openLogin(account, onDone) {
  let timer;
  let turn = 0; // 换了登录方式，前一种迟到的回应就不要了
  const body = h('div');
  const dialog = h(
    'dialog',
    { class: 'login', 'aria-label': '登录教务系统' },
    h('h2', { class: 'upright' }, account ? '重新登录教务系统' : '登录教务系统'),
    h(
      'div',
      null,
      h(
        'header',
        null,
        choice('登录方式', [['wechat', '微信'], ['password', '密码']], 'wechat', show),
        h('button', { type: 'button', class: 'quiet', onclick: () => dialog.close() }, '关闭'),
      ),
      body,
    ),
  );
  dialog.addEventListener('close', () => {
    clearTimeout(timer);
    dialog.remove();
    // 窗口开着的时候页面重画过，原来的按钮就没了，焦点会掉回页面开头
    if (document.activeElement === document.body) document.getElementById('view').focus({ preventScroll: true });
  });
  document.body.append(dialog);
  dialog.showModal();
  show('wechat');

  function show(method, switching = false) {
    const mine = ++turn;
    const current = () => mine === turn && dialog.open;
    clearTimeout(timer);
    body.replaceChildren(h('p', { class: 'loading' }, '正在连接统一身份认证'));
    (method === 'wechat' ? wechat : password)(switching, current).catch((error) => current() && fail(error, method));
  }

  function finish(name) {
    dialog.close();
    toast(`登录成功，${name}。正在查成绩`);
    onDone();
  }

  function fail(error, method) {
    const mismatch = error.code === 'account_mismatch';
    const reason = mismatch
      ? `${error.message.split('。')[0]}。换账号会清空现在的成绩记录和动态。`
      : error.message.replace(/ ?`ruc-score login --password`/, '密码登录'); // 后端这句是写给命令行的
    body.replaceChildren(
      h('p', { class: 'problem', role: 'alert' }, reason),
      h(
        'div',
        { class: 'row' },
        h('button', { class: 'primary', onclick: () => show(method) }, mismatch ? '用原来的账号重试' : '重试'),
        mismatch && h('button', { onclick: () => show(method, true) }, '清空并换账号'),
      ),
    );
    if (!dialog.contains(document.activeElement)) body.querySelector('button').focus();
  }

  // ---- 微信 ----

  async function wechat(switching, current) {
    const { image, link } = await api('login/wechat', { method: 'POST', body: { switch: switching } });
    if (!current()) return;
    const problem = h('p', { class: 'problem', role: 'alert' });
    const copied = h('p', { role: 'status' }); // 窗口开着时，页面底部的提示条读屏软件读不到
    body.replaceChildren(
      h('img', { class: 'qrcode', src: image, alt: '微信登录二维码', width: 220, height: 220 }),
      h('p', null, clauses('用微信扫码，在手机上点确认。')),
      problem,
      h('p', { class: 'hint' }, '正在用手机看、扫不了码的，复制链接发到微信里点开，效果一样。'),
      h('div', { class: 'row' }, h('button', { type: 'button', onclick: () => copy(link, copied) }, '复制链接'), copied),
    );
    const poll = async () => {
      try {
        const result = await api('login/wechat');
        if (!current()) return;
        if (result.done) return finish(result.name);
        tell(problem, result.problem ? `${result.problem}，正在重试。` : '');
      } catch (error) {
        return current() && fail(error, 'wechat');
      }
      timer = setTimeout(poll, POLL);
    };
    timer = setTimeout(poll, POLL);
  }

  // ---- 密码 ----

  async function password(switching, current) {
    if (!window.isSecureContext) {
      const text = '这个页面没有加密，密码会在网络里明文传输。请用微信登录，或在运行面板的电脑上打开它。';
      body.replaceChildren(h('p', { class: 'problem' }, text));
      return;
    }
    const start = await api('login/password/start', { method: 'POST', body: { switch: switching } });
    if (!current()) return;
    const image = h('img', { src: start.captcha, alt: '验证码，点击换一张', height: 40 });
    const field = (label, props) => h('label', null, label, h('input', { required: true, ...props }));
    const problem = h('p', { class: 'problem', role: 'alert' });
    const reload = async () => {
      try {
        image.src = (await api('login/captcha', { method: 'POST' })).captcha;
      } catch (error) {
        tell(problem, error.message);
      }
    };
    const captcha = start.captcha && [
      field('验证码', { name: 'captcha', autocomplete: 'off', inputmode: 'numeric' }),
      h('button', { type: 'button', class: 'captcha', title: '换一张', onclick: busy(reload) }, image),
    ];
    const submit = h('button', { class: 'primary' }, '登录');
    const form = h(
      'form',
      null,
      field('学工号', { name: 'username', autocomplete: 'username' }),
      field('密码', { name: 'password', type: 'password', autocomplete: 'current-password' }),
      captcha && h('div', { class: 'row' }, captcha),
      problem,
      submit,
      h('p', { class: 'hint' }, '密码只用来提交这一次登录，不会保存。'),
    );
    form.addEventListener('submit', async (event) => {
      event.preventDefault();
      if (submit.getAttribute('aria-disabled')) return;
      submit.setAttribute('aria-disabled', 'true');
      problem.textContent = '';
      try {
        const values = Object.fromEntries(new FormData(form));
        finish((await api('login/password', { method: 'POST', body: values })).name);
      } catch (error) {
        if (error.code === 'account_mismatch') return fail(error, 'password');
        problem.textContent = error.message;
        if (start.captcha) {
          form.elements.captcha.value = '';
          form.elements.captcha.focus();
          await reload();
        }
      } finally {
        submit.removeAttribute('aria-disabled');
      }
    });
    body.replaceChildren(form);
    form.elements.username.focus();
  }
}

async function copy(text, done) {
  try {
    await navigator.clipboard.writeText(text);
    done.textContent = '已复制';
  } catch {
    window.prompt('复制这个链接：', text);
  }
}
