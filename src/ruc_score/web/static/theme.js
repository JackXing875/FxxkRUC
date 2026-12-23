// 在页面画出来之前套用外观，避免闪一下
try {
  const theme = localStorage.getItem('theme');
  if (theme) document.documentElement.dataset.theme = theme;
} catch {
  // 浏览器不让网站存数据，跟着系统的外观走
}
