(() => {
  const labels = { system: '跟随系统', light: '浅色', dark: '深色' };
  const next = { system: 'light', light: 'dark', dark: 'system' };
  const root = document.documentElement;
  let theme = 'system';
  try {
    const saved = localStorage.getItem('radar.theme');
    if (Object.hasOwn(labels, saved)) theme = saved;
  } catch {}
  root.dataset.theme = theme;

  document.addEventListener('DOMContentLoaded', () => {
    const button = document.getElementById('theme-toggle');
    const updateLabel = () => {
      button.title = `主题：${labels[theme]}`;
      button.setAttribute('aria-label', `切换主题（当前：${labels[theme]}）`);
    };
    updateLabel();
    button.addEventListener('click', () => {
      theme = next[theme];
      root.dataset.theme = theme;
      updateLabel();
      try { localStorage.setItem('radar.theme', theme); } catch {}
    });
  });
})();
