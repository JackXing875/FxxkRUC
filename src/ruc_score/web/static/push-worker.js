// 不缓存页面，也不拦截请求。展示内容和跳转地址均来自本地，只有测试消息携带回执。
const notices = new Map([
  ['grades', ['有新的成绩动态', '打开面板查看成绩变化。', '#/']],
  ['day', ['作业即将截止', '有作业将在 24 小时内截止，请查看待交作业。', '#/timetable']],
  ['hour', ['作业即将截止', '有作业将在 1 小时内截止，请及时提交。', '#/timetable']],
  ['traffic', ['校园网流量不足', '剩余流量已低于设置的提醒值，请在电脑上查看。', '#/']],
  ['login', ['教务系统登录已失效', '打开设置重新登录，恢复后台查分。', '#/settings']],
  ['test', ['手机通知已开启', '这是 RUC-Score 发来的测试通知。', '#/settings']],
]);

self.addEventListener('install', (event) => event.waitUntil(self.skipWaiting()));
self.addEventListener('activate', (event) => event.waitUntil(self.clients.claim()));

self.addEventListener('push', (event) => {
  let message;
  try { message = event.data?.json(); } catch { /* 无法识别时也必须显示可见通知 */ }
  const topic = message?.topic;
  const [title, body] = notices.get(topic) ?? ['RUC-Score', '打开面板查看最新动态。'];
  event.waitUntil((async () => {
    await self.registration.showNotification(title, {
      body, icon: '/static/icon-192.png', lang: 'zh-CN', data: notices.has(topic) ? topic : '',
    });
    const receipt = message?.receipt;
    if (topic !== 'test' || typeof receipt !== 'string' || !/^[a-f0-9]{32}$/.test(receipt)) return;
    try {
      await self.fetch('/api/mobile/receipt', {
        method: 'POST', mode: 'same-origin', credentials: 'same-origin', redirect: 'error',
        cache: 'no-store', signal: self.AbortSignal?.timeout?.(6000),
        headers: { 'Content-Type': 'application/json', 'X-RUC-Score': '1' },
        body: JSON.stringify({ receipt }),
      });
    } catch { /* 离线时不重试，也不重复展示已经提交给系统的通知。 */ }
  })());
});

self.addEventListener('notificationclick', (event) => {
  event.notification.close();
  const hash = notices.get(event.notification.data)?.[2] ?? '#/';
  const url = new URL('/' + hash, self.location.origin);
  event.waitUntil((async () => {
    const windows = await self.clients.matchAll({ type: 'window' });
    const existing = windows.find((client) => new URL(client.url).origin === url.origin &&
      !new URL(client.url).hash.startsWith('#/pair/'));
    if (!existing) return self.clients.openWindow(url.href);
    await existing.focus();
    if (existing.url !== url.href) await existing.navigate(url.href);
  })());
});
