import { api, busy, h, toast } from './dom.js';

const POLL = 2000;

/** 登录窗口。登录一律由本人完成：微信里确认，或亲自输入密码和验证码。 */
export function openLogin(account, onDone) {
  let timer;
  const body = h('div');
  const tabs = [
    h('button', { type: 'button', role: 'tab', onclick: () => show(0) }, '微信'),
    h('button', { type: 'button', role: 'tab', onclick: () => show(1) }, '密码'),
  ];
  const dialog = h(
    'dialog',
    { class: 'login', 'aria-label': '登录教务系统' },
    h(
      'header',
      null,
      h('h2', null, account ? '重新登录教务系统' : '登录教务系统'),
      h('button', { type: 'button', class: 'quiet', 'aria-label': '关闭', onclick: () => dialog.close() }, '✕'),
    ),
    h('div', { class: 'tabs', role: 'tablist' }, tabs),
    body,
  );
  dialog.addEventListener('close', () => {
    clearTimeout(timer);
    dialog.remove();
  });
  document.body.append(dialog);
  dialog.showModal();
  show(0);

  function show(index, switching = false) {
    clearTimeout(timer);
    tabs.forEach((tab, i) => tab.setAttribute('aria-selected', String(i === index)));
    body.replaceChildren(h('p', { class: 'loading' }, '正在连接统一身份认证'));
    (index ? password : wechat)(switching).catch((error) => fail(error, index));
  }

  function finish(name) {
    dialog.close();
    toast(`登录成功，${name}。正在查成绩`);
    onDone();
  }

  function fail(error, index) {
    const mismatch = error.code === 'account_mismatch';
    const reason = mismatch
      ? `${error.message.split('。')[0]}。换账号会清空现在的成绩记录和动态。`
      : error.message;
    body.replaceChildren(
      h('p', { class: 'problem' }, reason),
      h(
        'p',
        { class: 'row' },
        mismatch && h('button', { class: 'danger', onclick: () => show(index, true) }, '清空并换账号'),
        h('button', { onclick: () => show(index) }, mismatch ? '用原来的账号重试' : '重试'),
      ),
    );
  }

  // ---- 微信 ----

  async function wechat(switching) {
    const { image, link } = await api('login/wechat', { method: 'POST', body: { switch: switching } });
    const problem = h('p', { class: 'problem', role: 'alert' });
    body.replaceChildren(
      h('img', { class: 'qrcode', src: image, alt: '微信登录二维码', width: 220, height: 220 }),
      h('p', null, '用微信扫码，在手机上点确认。'),
      problem,
      h(
        'p',
        { class: 'hint' },
        '在手机上打开的面板扫不了自己？把链接发到微信里点开，效果一样。',
        h('button', { type: 'button', onclick: () => copy(link) }, '复制链接'),
      ),
    );
    const poll = async () => {
      if (!dialog.open) return;
      try {
        const result = await api('login/wechat');
        if (result.done) return finish(result.name);
        problem.textContent = result.problem ? `${result.problem}，正在重试。` : '';
      } catch (error) {
        return fail(error, 0);
      }
      timer = setTimeout(poll, POLL);
    };
    timer = setTimeout(poll, POLL);
  }

  // ---- 密码 ----

  async function password(switching) {
    if (!window.isSecureContext) {
      const text = '这个页面没有加密，密码会在网络里明文传输。请用微信登录，或在运行面板的电脑上打开它。';
      body.replaceChildren(h('p', { class: 'problem' }, text));
      return;
    }
    const start = await api('login/password/start', { method: 'POST', body: { switch: switching } });
    const image = h('img', { src: start.captcha, alt: '验证码，点击换一张', height: 40 });
    const field = (label, props) => h('label', null, label, h('input', { required: true, ...props }));
    const reload = async () => {
      image.src = (await api('login/captcha', { method: 'POST' })).captcha;
    };
    const captcha = start.captcha && [
      field('验证码', { name: 'captcha', autocomplete: 'off', inputmode: 'numeric' }),
      h('button', { type: 'button', class: 'captcha', title: '换一张', onclick: busy(reload) }, image),
    ];
    const problem = h('p', { class: 'problem', role: 'alert' });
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
      submit.disabled = true;
      problem.textContent = '';
      try {
        const values = Object.fromEntries(new FormData(form));
        finish((await api('login/password', { method: 'POST', body: values })).name);
      } catch (error) {
        if (error.code === 'account_mismatch') return fail(error, 1);
        problem.textContent = error.message;
        if (start.captcha) {
          form.elements.captcha.value = '';
          form.elements.captcha.focus();
          await reload().catch(() => {});
        }
      } finally {
        submit.disabled = false;
      }
    });
    body.replaceChildren(form);
    form.elements.username.focus();
  }
}

async function copy(text) {
  try {
    await navigator.clipboard.writeText(text);
    toast('已复制');
  } catch {
    window.prompt('复制这个链接：', text);
  }
}
