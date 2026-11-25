'use strict';

// Выполняется до отрисовки, чтобы не было вспышки светлой темы.
(function () {
  var saved = null;
  try { saved = localStorage.getItem('cloud-theme'); } catch (e) { /* ignore */ }
  var theme = saved || (window.matchMedia && window.matchMedia('(prefers-color-scheme: dark)').matches ? 'dark' : 'light');
  document.documentElement.dataset.theme = theme;
})();
