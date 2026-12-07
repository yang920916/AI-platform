// 個人背景：在看板後面鋪一層「顏色／漸層／上傳的圖片」，並可調整透明度（與圖片的模糊）。
// 只影響本人的畫面；設定存在伺服器（跟著帳號走），這裡只負責把設定畫出來。
const HEX = /^#[0-9a-fA-F]{6}$/;

export const SOLID_PRESETS = ['#0f172a', '#1e293b', '#14532d', '#4c1d95', '#7c2d12', '#f1f5f9', '#fef3c7', '#dbeafe'];

export const GRADIENT_PRESETS = [
  { name: '晨霧', start: '#cfd9df', end: '#e2ebf0', angle: 180 },
  { name: '蜜桃', start: '#ff9a9e', end: '#fad0c4', angle: 135 },
  { name: '海洋', start: '#2193b0', end: '#6dd5ed', angle: 135 },
  { name: '森林', start: '#134e5e', end: '#71b280', angle: 135 },
  { name: '夜空', start: '#0f2027', end: '#2c5364', angle: 160 },
  { name: '薰衣草', start: '#a18cd1', end: '#fbc2eb', angle: 135 },
  { name: '暖陽', start: '#f6d365', end: '#fda085', angle: 135 },
  { name: '石墨', start: '#232526', end: '#414345', angle: 135 },
];

export const DEFAULT_BACKGROUND = {
  kind: 'none', color: '#1e293b', gradientStart: '#134e5e', gradientEnd: '#71b280', gradientAngle: 135, opacity: 100, blur: 0, imageVersion: null,
};

export const imageUrl = (version) => `/api/preferences/background/image?v=${Number(version) || 0}`;

// 伺服器沒有回傳（或欄位缺漏）時用預設補齊。
export function normalize(background) {
  return { ...DEFAULT_BACKGROUND, ...(background || {}) };
}

// 要寫進 PUT 的內容：imageVersion 是唯讀的（伺服器算出來的），不能送回去。
export function editable(background) {
  const { imageVersion, ...rest } = normalize(background);
  return rest;
}

export function gradientCss(start, end, angle) {
  return `linear-gradient(${Number(angle) || 0}deg, ${start}, ${end})`;
}

export function applyBackground(background) {
  const layer = document.getElementById('bg-layer');
  if (!layer) return;
  const bg = normalize(background);
  const root = document.documentElement;
  let css = '';
  if (bg.kind === 'color' && HEX.test(bg.color)) css = bg.color;
  else if (bg.kind === 'gradient' && HEX.test(bg.gradientStart) && HEX.test(bg.gradientEnd)) css = gradientCss(bg.gradientStart, bg.gradientEnd, bg.gradientAngle);
  else if (bg.kind === 'image' && Number.isInteger(bg.imageVersion)) css = `url("${imageUrl(bg.imageVersion)}") center / cover no-repeat`;
  if (!css) {
    layer.hidden = true;
    layer.style.cssText = '';
    root.removeAttribute('data-custom-bg');
    return;
  }
  const blur = bg.kind === 'image' ? Math.max(0, Math.min(20, Number(bg.blur) || 0)) : 0;
  layer.hidden = false;
  layer.style.background = css;
  layer.style.opacity = String(Math.max(0, Math.min(100, Number(bg.opacity))) / 100);
  layer.style.filter = blur ? `blur(${blur}px)` : '';
  layer.style.transform = blur ? 'scale(1.08)' : ''; // 模糊會讓邊緣變透明，放大一點把邊緣推到畫面外
  root.setAttribute('data-custom-bg', '1');
}
