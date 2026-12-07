/* 由原始資料算出畫面需要的東西：需處理的原因、專案進度與健康度、到期文字、人員顏色與頭像。
 * 這裡只算不改：資料本身（tasks、projects…）在 state.js，儲存走 save()。 */

/* ---------------- 任務：到期與需處理 ---------------- */
// 需要處理的原因，依嚴重程度排序；一項任務可能同時有好幾個原因，歸類時取最前面的。
const ATTENTION_ORDER = ['overdue', 'blocked', 'unassigned', 'today', 'soon'];
const ATTENTION_LABELS = { overdue: '已逾期', blocked: '卡關', unassigned: '未指派', today: '今天到期', soon: '3 天內到期' };

function attentionReasons(t) {
  if (t.status === 'done') return [];
  const days = daysTo(t.due), reasons = [];
  if (days !== null && days < 0) reasons.push('overdue');
  if (t.status === 'blocked') reasons.push('blocked');
  if (!t.owner) reasons.push('unassigned');
  if (days === 0) reasons.push('today');
  else if (days !== null && days > 0 && days <= 3) reasons.push('soon');
  return reasons;
}
const needsAttention = t => attentionReasons(t).length > 0;
const mainReason = t => attentionReasons(t)[0] || null;

// 截止日的文字與色調：逾期紅、今天／3 天內橘、其他一般；已完成不再強調。
function dueInfo(t) {
  if (!t.due) return { text: '未設定', tone: 'muted', days: null };
  const days = daysTo(t.due);
  if (t.status === 'done') return { text: fmtMD(t.due), tone: 'muted', days };
  if (days < 0) return { text: `逾期 ${-days} 天`, tone: 'danger', days };
  if (days === 0) return { text: '今天', tone: 'warn', days };
  if (days === 1) return { text: '明天', tone: 'warn', days };
  if (days <= 3) return { text: `${days} 天後`, tone: 'warn', days };
  return { text: fmtMDW(t.due), tone: 'normal', days };
}

const isMine = t => !!me.memberName && t.owner === me.memberName;
const myTasks = () => tasks.filter(isMine);

/* ---------------- 專案 ---------------- */
const projectDate = p => p.deliveryDate || p.endDate || p.startDate || '';
const projectById = id => projects.find(p => p.id === id);
const projectByName = name => projects.find(p => p.name === name);
const tasksOf = p => tasks.filter(t => t.project === p.name);

function projectStats(p) {
  const list = tasksOf(p), n = list.length, done = list.filter(t => t.status === 'done').length;
  const progress = n ? Math.round(list.reduce((sum, t) => sum + (+t.progress || 0), 0) / n) : 0;
  const reasons = list.flatMap(attentionReasons);
  const count = r => reasons.filter(x => x === r).length;
  const open = list.filter(t => t.status !== 'done' && t.due).sort((a, b) => a.due.localeCompare(b.due));
  const days = p.startDate ? daysTo(p.startDate) : null, endDays = p.endDate ? daysTo(p.endDate) : null;
  const phase = !p.startDate && !p.endDate ? 'undated' : endDays !== null && endDays < 0 ? 'ended' : days !== null && days > 0 ? 'upcoming' : 'running';
  const overdue = count('overdue'), blocked = count('blocked'), unassigned = count('unassigned');
  const attention = list.filter(needsAttention).length;
  const health = !n ? 'empty' : done === n ? 'done' : overdue || blocked ? 'risk' : attention ? 'watch' : 'ok';
  return { tasks: list, total: n, done, progress, overdue, blocked, unassigned, attention, nextDue: open[0]?.due || '', phase, health, startsIn: days, endsIn: endDays };
}
const HEALTH_LABELS = { risk: '有風險', watch: '需留意', ok: '順利', done: '已完成', empty: '尚無任務' };

// 專案的時間狀態文字，例如「3 天後開始」「進行中・剩 2 天」「已結束」。
function phaseText(p, s = projectStats(p)) {
  if (s.phase === 'undated') return '日期待確認';
  if (s.phase === 'ended') return '已結束';
  if (s.phase === 'upcoming') return s.startsIn === 1 ? '明天開始' : `${s.startsIn} 天後開始`;
  if (s.endsIn === null) return '進行中';
  return s.endsIn === 0 ? '進行中・今天結束' : `進行中・剩 ${s.endsIn} 天`;
}

/* ---------------- 人員 ---------------- */
const PERSON_COLORS = ['#ff7657', '#7b61ff', '#1f94c7', '#6f7746', '#e0568c', '#d99a17', '#2f9e8f', '#5b6bd6'];
function personColor(name) {
  const profile = responsibilityProfiles.find(p => p.name === name);
  if (profile && profile.color) return profile.color;
  let h = 0;
  for (const ch of String(name || '')) h = (h * 31 + ch.charCodeAt(0)) >>> 0;
  return PERSON_COLORS[h % PERSON_COLORS.length];
}
const initialOf = name => { const c = String(name || '?').trim().slice(0, 1); return /[a-z]/i.test(c) ? c.toUpperCase() : c; };
function avatar(name, size = 'md') {
  if (!name) return `<span class="avatar av-${size} av-empty" title="未指派">?</span>`;
  return `<span class="avatar av-${size}" style="--c:${esc(personColor(name))}" title="${esc(name)}">${esc(initialOf(name))}</span>`;
}
const personChip = (name, size = 'sm') => name ? `<span class="person">${avatar(name, size)}<span class="person-name">${esc(name)}</span></span>` : '<span class="chip chip-danger">未指派</span>';

// 負責人下拉選單：只列有這項技能的人（伺服器也會檢查）。
function ownersForRole(role) { return [...new Set(members.filter(m => m.role === role).map(m => m.name))]; }

/* ---------------- 星星排行 ---------------- */
function starRanking() {
  const map = {};
  people.forEach(p => { map[p.name] = { name: p.name, stars: 0, early: 0, done: 0 }; }); // 沒有星星的人也列出來，才看得到自己在哪
  tasks.forEach(t => {
    if (!t.owner) return;
    const r = map[t.owner] || (map[t.owner] = { name: t.owner, stars: 0, early: 0, done: 0 });
    r.stars += t.stars || 0; if (t.stars) r.early += 1; if (t.status === 'done') r.done += 1;
  });
  const list = Object.values(map).sort((a, b) => b.stars - a.stars || b.done - a.done || a.name.localeCompare(b.name, 'zh-Hant'));
  let rank = 0, prev = null;
  list.forEach((r, i) => { if (r.stars !== prev) { rank = i + 1; prev = r.stars; } r.rank = rank; }); // 同分同名次
  return list;
}
const STAR_POINTS = 5; // 要跟伺服器（changes/tasks.py 的 EARLY_FINISH_STARS）一致
const totalStars = () => tasks.reduce((n, t) => n + (t.stars || 0), 0);
const myStars = () => tasks.filter(isMine).reduce((n, t) => n + (t.stars || 0), 0);
const starsOf = name => tasks.reduce((n, t) => n + (t.owner === name ? (t.stars || 0) : 0), 0);

/* ---------------- 篩選用的選項 ---------------- */
const COMPANIES = ['示範', '範例', '跨公司'];
const PRIORITIES = ['緊急', '高', '一般'];
const PROJECT_TYPES = ['參展活動', '參訪活動', '課程專案', '實作課程'];
const companyOf = p => p.company || '待分類';
const priorityOf = p => p.priority || '未設定';
