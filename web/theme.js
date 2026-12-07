(() => {
  const labels = { system: '跟随系统', light: '日间模式', dark: '夜间模式' };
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
    if (!button) return;
    const icons = [...button.querySelectorAll('svg')];
    const monitor = document.createElementNS('http://www.w3.org/2000/svg','svg');
    for (const [k,v] of Object.entries({viewBox:'0 0 24 24',width:'14',height:'14',fill:'none',stroke:'currentColor','stroke-width':'1.75','stroke-linecap':'round','aria-hidden':'true'})) monitor.setAttribute(k,v);
    for (const [tag,attrs] of [['rect',{x:3,y:4,width:18,height:13,rx:2}],['path',{d:'M8 21h8m-4-4v4'}]]) {const el=document.createElementNS(monitor.namespaceURI,tag);for(const [k,v] of Object.entries(attrs))el.setAttribute(k,v);monitor.append(el)}
    button.append(monitor);
    const label=document.createElement('span');label.className='theme-label';button.append(label);
    const updateLabel = () => {
      icons[0].dataset.active=String(theme==='light');
      icons[1].dataset.active=String(theme==='dark');
      monitor.dataset.active=String(theme==='system');
      label.textContent=labels[theme];
      button.title = `主题：${labels[theme]}`;
      button.setAttribute('aria-label', `切换主题（当前：${labels[theme]}）`);
    };
    updateLabel();
    window.addEventListener('storage', e => {if(e.key==='radar.theme'){theme=Object.hasOwn(labels,e.newValue)?e.newValue:'system';root.dataset.theme=theme;updateLabel()}});
    button.addEventListener('click', () => {
      theme = next[theme];
      root.dataset.theme = theme;
      updateLabel();
      try { localStorage.setItem('radar.theme', theme); } catch {}
    });
  });
})();
