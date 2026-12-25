import { api, busy, choice, clauses, confirm, group, h, since, slot, toast, when } from '../dom.js';

const KEY_LIMIT = 64 * 1024;
const SHUT_OUT = ['gone', 'refused', 'taken']; // 再试也没有用，要本人决定
const TROUBLE = { lost: '连不上服务器', down: '服务器上没有在运行', gone: '服务器上没有在运行', refused: '登录不了服务器', taken: '已经由另一台电脑接手' };

let filled = { address: '', user: 'root', port: '22' }; // 出了错回来，不用重新填
let found; // 填好地址以后，看到的服务器
let stage = ''; // 正在填：'address' 地址，'login' 密码或者私钥

/** 设置里的「在哪里运行」：这台电脑，或者一台自己的服务器。 */
export default function whereabouts(root, actions) {
  const box = slot(root);
  let state;

  const send = async (action, body) => {
    await api(`server/${action}`, { method: 'POST', body });
    await actions.refresh();
  };
  const button = (text, act, kind = '') => h('button', { type: 'button', id: `server-${text}`, class: kind, onclick: busy(act) }, text);
  const act = (text, action, kind) => button(text, () => send(action), kind);
  const go = (next) => {
    stage = next;
    draw();
    root.querySelector('.server input')?.focus();
  };

  function draw() {
    const { demo, monitor, server, setup } = state;
    if (stage && (setup || (server && server.phase !== 'here'))) stage = ''; // 在别的页面上开始搬了
    // 正在填的时候，别的变了也不重画，免得把填到一半的冲掉
    const shown = stage ? [stage, found] : [demo, setup, server, today(), monitor.channels, monitor.desktop, monitor.status];
    box(shown, () => !demo && group('在哪里运行', content()));
  }

  function content() {
    const { server, setup } = state;
    if (setup) return progress(setup);
    if (stage === 'address') return addressForm();
    if (stage === 'login') return loginForm();
    return server && server.phase !== 'here' ? away(server) : here(server?.problem);
  }

  const here = (problem) => [
    h('h3', null, '在这台电脑上'),
    h('p', { class: 'hint' }, clauses('电脑睡眠、关机，或者退出 RUC-Score，查分、选课和作业提醒就停了。有自己的 Linux 服务器的话，可以放到上面，全天都在运行。')),
    problem && h('p', { class: 'problem' }, clauses(`${problem}。`)),
    h('div', { class: 'row' }, button('放到服务器上', () => go('address'))),
  ];

  // ---- 填地址，再填密码 ----

  function form(content, submit, action, back) {
    const problem = h('p', { class: 'problem', role: 'alert' });
    const start = h('button', { class: 'primary' }, action);
    const node = h('form', { class: 'server' }, content, problem, h('div', { class: 'row' }, start, back));
    node.addEventListener('submit', async (event) => {
      event.preventDefault();
      if (start.getAttribute('aria-disabled')) return;
      start.setAttribute('aria-disabled', 'true');
      problem.textContent = '';
      try {
        await submit(Object.fromEntries(new FormData(node)));
      } catch (error) {
        problem.textContent = error.message;
      } finally {
        start.removeAttribute('aria-disabled');
      }
    });
    return node;
  }

  const field = (label, props) => h('label', null, label, h('input', { autocomplete: 'off', spellcheck: 'false', required: true, ...props }));

  function addressForm() {
    const submit = async (values) => {
      filled = values;
      found = await api('server/look', { method: 'POST', body: values });
      filled = { address: found.address, user: found.user, port: found.port };
      go('login');
    };
    return [
      h('h3', null, '填写服务器的地址'),
      h('p', { class: 'hint' }, clauses('腾讯云的 Ubuntu 用户名是 ubuntu，其他的大多是 root。刚买的服务器，要先在云控制台里点「重置密码」。')),
      form(
        h(
          'div',
          { class: 'address' },
          field('地址', { name: 'address', value: filled.address, placeholder: '例如 1.2.3.4' }),
          field('用户名', { name: 'user', value: filled.user }),
          field('端口', { name: 'port', value: filled.port, inputmode: 'numeric' }),
        ),
        submit,
        '连接',
        button('取消', () => go('')),
      ),
    ];
  }

  function loginForm() {
    const { address, fingerprint, kind, met } = found;
    const secret = h('div', { class: 'secret' });
    const file = h('input', { type: 'file', required: true });
    const ask = (way) =>
      secret.replaceChildren(
        ...(way === 'password'
          ? [field('密码', { name: 'password', type: 'password' })]
          : [h('label', null, '私钥文件', file), field('私钥的密码（没有就不填）', { name: 'passphrase', type: 'password', required: false })]),
      );
    ask('password');
    const along = h('input', { type: 'checkbox' });
    const submit = async (values) => {
      const [chosen] = secret.contains(file) ? file.files : [];
      if (chosen?.size > KEY_LIMIT) throw new Error('这个文件太大了，不是私钥');
      const key = chosen ? await chosen.text() : '';
      await api('server', { method: 'POST', body: { ...filled, ...values, fingerprint, key, with_password: along.checked } });
      stage = '';
      await actions.refresh();
    };
    return [
      h('h3', null, `登录 ${address}`),
      met === 'same'
        ? h('p', { class: 'hint' }, '这台电脑以前连过它，指纹没有变。')
        : [
            met === 'changed' &&
              h('p', { class: 'problem' }, clauses('这台电脑以前连过这个地址，但是指纹和那时不一样了。重装过系统，或者换过服务器，就会这样。都没有的话先不要继续，可能连到别人的机器上了。')),
            h('p', { class: 'hint' }, met === 'changed' ? '现在的指纹是' : clauses('第一次连接这台服务器，它的指纹是')),
            h('p', { class: 'hint code' }, fingerprint),
            h('p', { class: 'hint' }, clauses('想确认没有连错，可以在云控制台的网页终端里运行下面这行，看到的应该一样：')),
            h('p', { class: 'hint code' }, `ssh-keygen -lf /etc/ssh/ssh_host_${kind}_key.pub`),
          ],
      choice('登录方式', [['password', '密码'], ['key', '私钥文件']], 'password', ask),
      form(
        [
          secret,
          h('p', { class: 'hint' }, clauses('只在安装时用这一次，不保存。能管理这台服务器的人看得到上面的成绩和登录信息，不要用别人的服务器。')),
          state.account?.password_saved && [
            h('label', { class: 'check' }, along, '保存的学校密码也放到服务器上'),
            h('p', { class: 'hint' }, clauses('不勾的话，这台电脑上存的会删掉，下次续期要重新输入。')),
          ],
        ],
        submit,
        '开始安装',
        button('返回', () => go('address')),
      ),
    ];
  }

  // ---- 正在装 ----

  function progress({ at, error, host, note, question, running, steps }) {
    const step = (text, i) => {
      const now = i === at;
      const word = i < at ? '好了' : now && error ? '没有成功' : now && !question ? note || '正在进行' : '';
      return h('li', { class: i < at ? 'done' : now ? 'now' : '' }, text, h('small', null, word));
    };
    const again = async () => {
      await send('dismiss');
      go('address');
    };
    return [
      h('h3', null, error ? '没有装好' : `正在装到 ${host} 上`),
      h('ol', { class: 'steps' }, steps.map(step)),
      error && h('p', { class: 'problem', role: 'alert' }, clauses(`${error}。`)),
      question && h('p', null, clauses(question.text)),
      h(
        'div',
        { class: 'row' },
        question?.choices.map(({ key, label }) => button(label, () => send('answer', { choice: key }))),
        running ? at < steps.length - 1 && act('取消', 'dismiss') : [button('重新填写', again), act('关闭', 'dismiss')],
      ),
    ];
  }

  // ---- 在服务器上 ----

  function away({ behind, confirmed_at: confirmed, doing, host, link, phase, problem, stopped, user }) {
    const say = (title, texts, ...buttons) => [
      h('h3', { tabindex: '-1' }, title), // 点的按钮没有了，焦点就放到这里
      texts.filter(Boolean).map((text) => h('p', { class: 'hint' }, clauses(text))),
      h('div', { class: 'row' }, buttons),
    ];
    const last = confirmed ? `${since('最后一次确认在运行是', confirmed)}，之后怎么样不知道。` : '';
    const stuck = !['connecting', 'ok'].includes(link);
    const now = (otherwise) => (doing ? `${doing}。` : otherwise); // 正在做什么；没在做的话，说说怎么了
    const again = stuck ? `${problem}。会自动再试。` : '';
    const leave = button(link === 'lost' ? '服务器已经不用了' : '改回在这台电脑上运行', abandon);

    if (phase === 'moving') return say(`正在搬到 ${host} 上`, [now(again), halfway(link)], stuck && act('再试', 'retry'), stuck && leave);
    if (phase === 'leaving') return say('正在搬回这台电脑', [now(again), halfway(link)], stuck && act('再试', 'retry'), stuck && act('不搬了', 'stay'), stuck && leave);
    if (phase === 'left' && link === 'shared') return say('在这台电脑上', [now(`${problem}。`)], button('停掉服务器上的', stopThere), act('不用管它了', 'forget'));
    if (phase === 'left') {
      const there = stopped ? '服务器上的程序已经停了，还没有删掉。' : `${host} 上的程序可能还在运行，还会照着清单选课。`;
      const moot = link === 'refused' ? '已经在另一台电脑上搬走，或者服务器已经退掉' : '服务器已经退掉';
      const why = `${problem ? `${problem}。` : ''}会自动再试。${moot}的话，就不用管它。`;
      return say('在这台电脑上', [!(doing && stopped) && there, now(why)], act('再试', 'retry'), act('不用管它了', 'forget'));
    }
    if (link === 'ok') {
      const { monitor } = state;
      const alone = monitor.channels === 1 && monitor.desktop;
      const silent = '现在只设了在电脑上弹通知，电脑关着就收不到，最好再加一个手机上能收到的渠道。';
      return say('在服务器上', [`在 ${host} 上用 ${user} 这个用户运行，电脑关着也不影响。`, alone && silent], act('搬回这台电脑', 'back'));
    }
    if (SHUT_OUT.includes(link)) return say(TROUBLE[link], [now(`${problem}。`), link !== 'taken' && last], act('再试', 'retry'), leave);
    if (link === 'lost') return say(TROUBLE.lost, [now(again), last], act('再试', 'retry'), leave);
    if (link === 'down') {
      const both = `现在两边都没有在查${behind ? '' : '，可以先搬回来'}。`;
      return say(TROUBLE.down, [now(again), both], act('再试', 'retry'), behind ? leave : act('搬回这台电脑', 'back'));
    }
    if (['newer', 'older'].includes(link)) {
      const meanwhile = '上面的照常运行，只是这里看不到最新的情况。';
      return say('在服务器上', [now(`${problem}。`), meanwhile], act('再试', 'retry'), link === 'older' && act('搬回这台电脑', 'back'));
    }
    return say('在服务器上', [now(`正在连接 ${host}。`)]);
  }

  /** 不等那边了，直接在这台电脑上运行。 */
  async function abandon() {
    const { host, link, phase } = state.server;
    const both = '两边会互相挤掉登录，也可能各选各的课。';
    const unsure = `没法确定 ${host} 上的程序停了没有。如果它还在运行，${both}请先到云控制台把服务器关机或者退掉。`;
    const elsewhere = '如果是在另一台电脑上搬走的，请先退出那边的 RUC-Score。';
    const care = {
      down: ['服务器上的程序和数据会删掉。'],
      gone: [elsewhere],
      refused: [elsewhere, `不是的话，${unsure}`],
      taken: [`那边还在运行的话，${both}请先在那台电脑上停掉。`],
    }[link] ?? [unsure];
    const next = '会用这台电脑上留的一份接着运行，要重新登录一次。选课先停着，核对一下清单再点「开始」。';
    const texts = phase === 'moving' ? care : [...care, next]; // 还没搬完的话，登录和清单都还在这边
    if (await confirm('改回在这台电脑上运行？', texts, '在这台电脑上运行')) await send('give-up');
  }

  /** 另一台电脑也连着，本人还是要停掉它。 */
  async function stopThere() {
    const texts = ['上面的成绩、课表、作业、设置和选课清单都会删掉，只留这台电脑上的。', '连着它的另一台电脑会提示，服务器上的已经不能用了。'];
    if (await confirm('停掉服务器上的？', texts, '停掉')) await send('remove');
  }

  return (latest) => {
    state = latest;
    draw();
  };
}

const today = () => new Date().toDateString(); // 过了零点，「16:42」得改成「昨天 16:42」

const halfway = (link) => (['lost', 'gone', 'refused'].includes(link) ? '现在两边可能都没有在运行。' : '');

/** 搬好了、搬回来了，或者没有搬成，页面开着就说一声。 */
export function announceMove(before, after) {
  const [from, to] = [before, after].map((server) => (server && server.phase !== 'left' ? server.phase : 'here'));
  if (from === 'moving' && to === 'there') toast('搬好了，从现在起在服务器上运行');
  if (from === 'leaving' && to === 'here') toast('搬回来了，接着在这台电脑上运行');
  if (from === 'moving' && after?.phase === 'here' && after.problem) toast('没有搬成，还在这台电脑上运行', 'bad');
}

/** 总览上的一句话：连不上的时候，不能让人以为还在好好地运行。 */
export function lostContact(server) {
  if (!server || ['here', 'left'].includes(server.phase)) return null;
  if (server.phase === 'there' && server.link === 'ok') return null;
  const { confirmed_at: confirmed, doing, link, phase, problem } = server;
  const kept = '下面是这台电脑上留的一份，可能不是最新的。';
  const last = confirmed ? `${since('最后一次确认在运行是', confirmed)}。${kept}` : kept;
  const now = doing || problem ? `${doing || problem}。` : '';
  if (phase === 'moving') return { title: '正在搬到服务器上', detail: now + halfway(link) };
  if (phase === 'leaving') return { title: '正在搬回这台电脑', detail: now + halfway(link) };
  if (link === 'lost') return { title: TROUBLE.lost, detail: `${doing || '不知道查分还在不在运行'}。${last}`, retry: true };
  if (link in TROUBLE) return { title: TROUBLE[link], detail: now + last, retry: true };
  if (['newer', 'older'].includes(link)) return { title: '服务器上的版本不一样', detail: `${doing || problem}。上面的照常运行，只是这里看不到最新的情况。`, retry: true };
  return { title: link === 'updating' ? '正在更新服务器上的程序' : '正在连接服务器', detail: last };
}
