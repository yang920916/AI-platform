// 個人背景設定面板：預設／顏色／漸層／圖片，以及透明度。調整時畫面即時預覽，停手半秒後自動儲存到伺服器。
// 這是「自己的畫面」的偏好：只影響本人，TODO:user（唯讀）也可以設定。
import { api } from './api.js';
import { GRADIENT_PRESETS, SOLID_PRESETS, applyBackground, editable, gradientCss, imageUrl, normalize } from './background.js';
import { h } from './dom.js';
import { icon } from './icons.js';
import { openPopover } from './popover.js';
import { state } from './store.js';

const TABS = [['none', '預設'], ['color', '顏色'], ['gradient', '漸層'], ['image', '圖片']];
const SERVER_LIMIT = 3 * 1024 * 1024; // 跟伺服器預設的圖片上限一致
const SAVE_DELAY_MS = 500;
const ATTEMPTS = [[2000, 0.86], [1600, 0.75], [1280, 0.65], [960, 0.55]]; // [最長邊 px, JPEG 品質]

async function decode(file) {
  if (window.createImageBitmap) {
    try { return await createImageBitmap(file); } catch { /* 改用 <img> 試試 */ }
  }
  return new Promise((resolve, reject) => {
    const url = URL.createObjectURL(file);
    const image = new Image();
    image.onload = () => { URL.revokeObjectURL(url); resolve(image); };
    image.onerror = () => { URL.revokeObjectURL(url); reject(new Error('decode failed')); };
    image.src = url;
  });
}

// 先在瀏覽器縮小並壓成 JPEG 再上傳：檔案小、載入快，還會順便去掉照片裡的位置等 EXIF 資料。
export async function shrinkImage(file) {
  let source;
  try { source = await decode(file); } catch { throw new Error('這個檔案無法當成圖片讀取，請改用 JPG、PNG、WebP 或 GIF'); }
  const width = source.width || source.naturalWidth;
  const height = source.height || source.naturalHeight;
  for (const [maxSide, quality] of ATTEMPTS) {
    const scale = Math.min(1, maxSide / Math.max(width, height));
    const canvas = document.createElement('canvas');
    canvas.width = Math.max(1, Math.round(width * scale));
    canvas.height = Math.max(1, Math.round(height * scale));
    const context = canvas.getContext('2d');
    context.fillStyle = '#ffffff'; // 有透明的 PNG／GIF 以白底呈現
    context.fillRect(0, 0, canvas.width, canvas.height);
    context.drawImage(source, 0, 0, canvas.width, canvas.height);
    const blob = await new Promise((resolve) => canvas.toBlob(resolve, 'image/jpeg', quality));
    if (blob && blob.size <= SERVER_LIMIT) {
      if (source.close) source.close();
      return blob;
    }
  }
  throw new Error('這張圖片太大，壓縮後仍超過上限，請換一張較小的圖片');
}

export function openBackgroundPanel(anchor) {
  openPopover(anchor, '個人背景', (el) => build(el), { width: 360 });
}

function build(el) {
  let settings = normalize(state.background);
  let view = settings.kind;           // 面板正在顯示哪一種設定（還沒有圖片時，「圖片」只顯示上傳區，不會套用）
  let timer = null;

  const status = h('span', { class: 'bg-status' });
  const setStatus = (text, error = false) => { status.textContent = text; status.classList.toggle('error', error); };

  async function save() {
    try {
      state.background = await api.put('/api/preferences/background', editable(settings));
      setStatus('已儲存');
    } catch (error) {
      setStatus(`儲存失敗：${error.message}`, true);
    }
  }
  const scheduleSave = () => { setStatus('儲存中…'); clearTimeout(timer); timer = setTimeout(save, SAVE_DELAY_MS); };
  function commit(change) {
    settings = { ...settings, ...change };
    applyBackground(settings);
    refresh();
    scheduleSave();
  }

  // ── 各區塊 ──
  const tabs = h('div', { class: 'bg-tabs', role: 'tablist', 'aria-label': '背景種類' }, TABS.map(([kind, label]) => h('button', {
    class: 'bg-tab', type: 'button', role: 'tab', dataset: { kind },
    onClick: () => {
      view = kind;
      if (kind === 'image' && settings.imageVersion === null) refresh();
      else commit({ kind });
    },
  }, label)));

  const colorInput = h('input', { type: 'color', 'aria-label': '背景顏色', onInput: (event) => commit({ kind: 'color', color: event.target.value }) });
  const colorSwatches = SOLID_PRESETS.map((color) => h('button', {
    class: 'bg-swatch', type: 'button', title: color, 'aria-label': `顏色 ${color}`, style: { background: color }, dataset: { color },
    onClick: () => commit({ kind: 'color', color }),
  }));
  const colorSection = h('div', { class: 'bg-section', dataset: { view: 'color' } },
    h('div', { class: 'bg-label' }, '挑一個顏色'), h('div', { class: 'bg-swatches' }, colorSwatches, colorInput));

  const startInput = h('input', { type: 'color', 'aria-label': '漸層起點顏色', onInput: (event) => commit({ kind: 'gradient', gradientStart: event.target.value }) });
  const endInput = h('input', { type: 'color', 'aria-label': '漸層終點顏色', onInput: (event) => commit({ kind: 'gradient', gradientEnd: event.target.value }) });
  const angleOutput = h('output');
  const angleInput = h('input', { type: 'range', min: 0, max: 360, step: 5, 'aria-label': '漸層角度', onInput: (event) => commit({ kind: 'gradient', gradientAngle: Number(event.target.value) }) });
  const gradientSwatches = GRADIENT_PRESETS.map((preset) => h('button', {
    class: 'bg-swatch', type: 'button', title: preset.name, 'aria-label': `漸層 ${preset.name}`, dataset: { start: preset.start, end: preset.end, angle: preset.angle },
    style: { background: gradientCss(preset.start, preset.end, preset.angle) },
    onClick: () => commit({ kind: 'gradient', gradientStart: preset.start, gradientEnd: preset.end, gradientAngle: preset.angle }),
  }));
  const gradientSection = h('div', { class: 'bg-section', dataset: { view: 'gradient' } },
    h('div', { class: 'bg-label' }, '挑一個漸層'), h('div', { class: 'bg-gradients' }, gradientSwatches),
    h('div', { class: 'bg-label' }, '或自己調'),
    h('div', { class: 'bg-colors' }, h('label', null, '起點', startInput), h('label', null, '終點', endInput)),
    h('div', { class: 'bg-label' }, '角度', angleOutput), angleInput);

  const fileInput = h('input', { type: 'file', accept: 'image/jpeg,image/png,image/webp,image/gif', style: { display: 'none' }, onChange: () => { if (fileInput.files[0]) chooseFile(fileInput.files[0]); fileInput.value = ''; } });
  const upload = h('div', {
    class: 'bg-upload', role: 'button', tabIndex: 0, 'aria-label': '選擇背景圖片',
    onClick: () => fileInput.click(),
    onKeydown: (event) => { if (event.key === 'Enter' || event.key === ' ') { event.preventDefault(); fileInput.click(); } },
    onDragover: (event) => { event.preventDefault(); upload.classList.add('over'); },
    onDragleave: () => upload.classList.remove('over'),
    onDrop: (event) => { event.preventDefault(); upload.classList.remove('over'); const file = event.dataTransfer.files[0]; if (file) chooseFile(file); },
  }, icon('image'), h('span', null, '選擇圖片，或把圖片拖到這裡'), h('small', null, 'JPG、PNG、WebP、GIF；會先在你的瀏覽器縮小再上傳'));
  const thumb = h('img', { alt: '目前的背景圖片' });
  const removeButton = h('button', {
    class: 'btn sm danger', type: 'button',
    onClick: async () => {
      try {
        const background = await api.del('/api/preferences/background/image');
        state.background = background; settings = normalize(background); view = settings.kind; applyBackground(settings); refresh(); setStatus('已移除圖片');
      } catch (error) { setStatus(`移除失敗：${error.message}`, true); }
    },
  }, icon('trash'), '移除圖片');
  const thumbRow = h('div', { class: 'bg-thumb' }, thumb, removeButton);
  const blurOutput = h('output');
  const blurInput = h('input', { type: 'range', min: 0, max: 20, step: 1, 'aria-label': '圖片模糊', onInput: (event) => commit({ kind: 'image', blur: Number(event.target.value) }) });
  const imageSection = h('div', { class: 'bg-section', dataset: { view: 'image' } },
    upload, fileInput, thumbRow, h('div', { class: 'bg-label', dataset: { needsImage: 1 } }, '模糊', blurOutput), blurInput);

  const opacityOutput = h('output');
  const opacityInput = h('input', { type: 'range', min: 0, max: 100, step: 1, 'aria-label': '背景透明度', onInput: (event) => commit({ opacity: Number(event.target.value) }) });
  const opacityRow = h('div', { class: 'bg-section' }, h('div', { class: 'bg-label' }, '透明度（越低越淡）', opacityOutput), opacityInput);

  const resetButton = h('button', { class: 'btn ghost sm', type: 'button', onClick: () => { view = 'none'; commit({ kind: 'none' }); } }, '恢復預設');

  async function chooseFile(file) {
    if (file.size > 40 * 1024 * 1024) { setStatus('這個檔案太大了，請換一張較小的圖片', true); return; }
    try {
      setStatus('處理圖片中…');
      const blob = await shrinkImage(file);
      setStatus('上傳中…');
      const background = await api.upload('/api/preferences/background/image', blob);
      state.background = background; settings = normalize(background); view = 'image'; applyBackground(settings); refresh(); setStatus('已儲存');
    } catch (error) {
      setStatus(error.message, true);
    }
  }

  // ── 把目前狀態反映到畫面（就地更新，拖曳滑桿時不會重畫、不會失去焦點）──
  function refresh() {
    if (!el.isConnected) return;
    tabs.querySelectorAll('.bg-tab').forEach((tab) => { const on = tab.dataset.kind === view; tab.classList.toggle('active', on); tab.setAttribute('aria-selected', String(on)); });
    [colorSection, gradientSection, imageSection].forEach((section) => { section.hidden = section.dataset.view !== view; });
    colorInput.value = settings.color;
    colorSwatches.forEach((swatch) => swatch.classList.toggle('selected', settings.kind === 'color' && swatch.dataset.color.toLowerCase() === settings.color.toLowerCase()));
    startInput.value = settings.gradientStart;
    endInput.value = settings.gradientEnd;
    angleInput.value = settings.gradientAngle;
    angleOutput.textContent = `${settings.gradientAngle}°`;
    gradientSwatches.forEach((swatch) => swatch.classList.toggle('selected', settings.kind === 'gradient'
      && swatch.dataset.start === settings.gradientStart && swatch.dataset.end === settings.gradientEnd && Number(swatch.dataset.angle) === settings.gradientAngle));
    const hasImage = settings.imageVersion !== null;
    thumbRow.hidden = !hasImage;
    imageSection.querySelectorAll('[data-needs-image]').forEach((node) => { node.hidden = !hasImage; });
    blurInput.hidden = !hasImage;
    if (hasImage) thumb.src = imageUrl(settings.imageVersion);
    blurInput.value = settings.blur;
    blurOutput.textContent = `${settings.blur} px`;
    opacityRow.hidden = view === 'none';
    opacityInput.value = settings.opacity;
    opacityOutput.textContent = `${settings.opacity}%`;
  }

  el.classList.add('bg-panel');
  el.append(
    h('p', { class: 'bg-lead' }, '只有你自己看得到，不會影響其他人。'),
    tabs, colorSection, gradientSection, imageSection, opacityRow,
    h('div', { class: 'bg-footer' }, status, resetButton));
  refresh();
}
