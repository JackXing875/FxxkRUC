// 在页面画出来之前定好浅色还是深色，免得闪一下。没手动换过，就跟着系统走
(() => {
  const root = document.documentElement;
  const app = window.chrome?.webview; // 桌面版的窗口；在浏览器里没有
  root.classList.toggle('app', !!app);
  const system = matchMedia('(prefers-color-scheme: dark)');
  const ofSystem = () => (system.matches ? 'dark' : 'light');
  let chosen = null;
  try {
    chosen = localStorage.getItem('theme');
  } catch {} // 浏览器不让网站存数据时，换的颜色只在这次打开期间有效

  function apply() {
    const dark = (chosen ?? ofSystem()) === 'dark';
    root.dataset.theme = dark ? 'dark' : 'light';
    document.querySelector('meta[name="theme-color"]').content = dark ? '#252522' : '#faf9f5';
    const button = document.getElementById('theme');
    if (button) button.title = dark ? '换成浅色' : '换成深色';
    app?.postMessage(root.dataset.theme); // 标题栏也换成一样的颜色
  }

  function toggle() {
    const next = root.dataset.theme === 'dark' ? 'light' : 'dark';
    chosen = next === ofSystem() ? null : next; // 换回和系统一样的，就继续跟着系统
    try {
      if (chosen) localStorage.setItem('theme', chosen);
      else localStorage.removeItem('theme');
    } catch {}
    apply();
  }

  apply();
  system.addEventListener('change', apply);
  document.addEventListener('DOMContentLoaded', () => {
    apply();
    document.getElementById('theme').addEventListener('click', toggle);
  });
})();
