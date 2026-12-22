// 在页面画出来之前套用外观，避免闪一下
const theme = localStorage.getItem('theme');
if (theme) document.documentElement.dataset.theme = theme;
