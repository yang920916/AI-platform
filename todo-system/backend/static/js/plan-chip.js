// 企劃書色塊：卡片上的大代辦事項「【簡稱】V#-S# 階段名稱」依「版本＋簡稱」分組，每組一個色塊，文字寫 V#-簡稱
// （例：V1-獨立化、V2-部門權限、V3-獨立化優化）。一份企劃書一個色塊，所以同一個簡稱的不同版本不會混在一起。
// 卡片（card-checklists.js）與系統板的企劃書進度（systems-plan.js）共用這一份，兩邊的文字與顏色才會一樣。
// 同一個色塊文字永遠同一種顏色（不管哪張卡片、哪個畫面），所以用文字算色相，不是用出現的順序（算法見 hueOf）。
import { h } from './dom.js';

const SHORT_NAME = /^【([^】\n]{1,20})】\s*/;
const STAGE_AFTER = /^V(\d+)-S\d+(?![\d]|-\d)/;

export const shortOf = (title) => { const found = SHORT_NAME.exec(title || ''); return found ? found[1] : ''; };
export const withoutShort = (title) => ((title || '').replace(SHORT_NAME, '') || title || '');

// 色塊文字：「V3-獨立化優化」。版本與簡稱組合起來；名稱裡沒有 V#-S#（手動寫的【簡稱】清單）就只有簡稱。
export const versionLabel = (version, short) => `V${version}-${short}`;

// 一份待辦清單屬於哪個色塊：{ short, v, label }；沒有【簡稱】（手動建立的清單）回 null。
export function groupOf(title) {
  const short = shortOf(title);
  if (!short) return null;
  const stage = STAGE_AFTER.exec(withoutShort(title));
  const v = stage ? Number(stage[1]) : null;
  return { short, v, label: v === null ? short : versionLabel(v, short) };
}
export const groupLabelOf = (title) => { const group = groupOf(title); return group ? group.label : ''; };

// 色相 0～359。同一個簡稱的不同版本要一眼分得開（V1-部門權限、V2-部門權限不能是兩個差不多的粉紅色），所以色塊文字是「V#-簡稱」時，
// 簡稱決定起點、每高一版再轉 137.5 度（黃金角：連續幾個版本會均勻散開，最近的兩個也差 50 度以上）；沒有版本的（手寫的簡稱）就是文字本身的色相。
const GOLDEN_ANGLE = 137.508;
const hashHue = (text) => {
  let hash = 2166136261;
  for (const char of text) { hash ^= char.codePointAt(0); hash = Math.imul(hash, 16777619) >>> 0; }
  return hash % 360;
};
export function hueOf(name) {
  const versioned = /^V(\d+)-(.+)$/.exec(name || '');
  if (!versioned) return hashHue(name || '');
  return Math.round(hashHue(versioned[2]) + (Number(versioned[1]) - 1) * GOLDEN_ANGLE) % 360;
}

export function chipEl(name, { big = false } = {}) {
  const versioned = /^V\d+-/.test(name || '');
  const chip = h('span', {
    class: `plan-chip${name ? '' : ' none'}${big ? ' big' : ''}`, dataset: name ? { hue: String(hueOf(name)) } : {},
    title: name ? `企劃書${versioned ? '版本與簡稱' : '簡稱'}：${name}` : '沒有簡稱（手動建立的清單）',
  }, name || '其他');
  if (name && chip.style && typeof chip.style.setProperty === 'function') chip.style.setProperty('--chip-h', String(hueOf(name)));
  return chip;
}
