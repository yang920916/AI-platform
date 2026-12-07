/* 星星排行：提前完成任務的獎勵。
 * 規則（伺服器計算，畫面只顯示）：在「截止日之前」（不含當天）把任務標為已完成，負責人獲得 5 顆星，
 * 只在「剛變成已完成」那一次加。這一頁讓每個人看到：我有幾顆、排第幾、誰最近提前完成了什麼、怎麼拿星星。
 * 另外任務上會顯示 ★ 數字（任務列、看板卡片、任務面板），工作台上方也有一張星星卡，點進來就是這一頁。 */
const MEDALS = ['🥇', '🥈', '🥉'];

function starLeaderboardHtml(list) {
  if (!list.length) return emptyState('還沒有成員', '主管建立成員後，這裡會顯示每個人的星星。');
  const nobody = !list.some(r => r.stars);
  return `<ol class="stars-list">${list.map(r => {
    const mine = r.name === me.memberName, top = r.stars && r.rank <= 3;
    return `<li class="${top ? 'top top-' + r.rank : ''} ${mine ? 'me' : ''} ${r.stars ? '' : 'zero'}"><span class="rank">${top ? MEDALS[r.rank - 1] : (r.stars ? r.rank : '—')}</span>${avatar(r.name, 'md')}<div class="s-name"><strong>${esc(r.name)}${mine ? '<em>你</em>' : ''}</strong><small>${r.early} 項提前完成・${r.done} 項已完成</small></div><b class="s-stars">★ ${r.stars}</b></li>`;
  }).join('')}</ol>${nobody ? `<p class="muted pad">還沒有人獲得星星。在截止日之前把任務標為「已完成」，負責人就會獲得 ${STAR_POINTS} 顆星。</p>` : ''}`;
}

function recentStarsHtml() {
  const list = tasks.filter(t => t.stars).sort((a, b) => (b.updatedAt || '').localeCompare(a.updatedAt || '')).slice(0, 8);
  if (!list.length) return '<p class="muted pad">還沒有任務獲得星星。</p>';
  return `<ul class="recent-stars">${list.map(t => `<li>${chip('★ ' + t.stars, 'star')}<div><button type="button" class="t-title" data-act="open-task" data-id="${esc(t.id)}">${esc(t.title)}</button><small>${esc(t.owner || '未指派')} ・ ${esc(t.project)} ・ ${esc((formatStamp(t.updatedAt) || '').slice(0, 10))}</small></div></li>`).join('')}</ul>`;
}

registerView('stars', {
  title: '星星排行',
  render(root) {
    const list = starRanking(), mineRow = list.find(r => r.name === me.memberName);
    // 還有機會爭取的：自己還沒完成、截止日在今天之後的任務（今天以後才完成不會有星星）
    const chance = (me.memberName ? myTasks() : tasks).filter(t => t.status !== 'done' && t.due && daysTo(t.due) > 0).length;
    const stat = (label, value, sub = '', cls = '') => `<div class="mstat ${cls}"><span>${label}</span><b>${value}</b>${sub ? `<small>${sub}</small>` : ''}</div>`;
    root.innerHTML = pageHeader('星星排行', `在截止日之前完成任務，負責人自動獲得 <b>${STAR_POINTS} 顆星</b>`)
      + `<section class="star-hero">
          ${stat('我的星星', me.memberName ? '★ ' + myStars() : '—', me.memberName ? (mineRow && mineRow.stars ? `目前第 ${mineRow.rank} 名` : '還沒有星星，加油！') : '你還沒有登錄在成員主檔', 'me')}
          ${stat('全課累計星星', '★ ' + totalStars(), `每項提前完成 +${STAR_POINTS}`)}
          ${stat('提前完成的任務', tasks.filter(t => t.stars).length + ' 項')}
          ${stat(me.memberName ? '還能爭取的任務' : '進行中的任務', chance + ' 項', '截止日還沒到、還沒完成')}
        </section>
        <div class="star-layout">
          <section class="card"><header class="card-head"><h3>排行榜</h3><span class="count">${list.length}</span></header><div class="pad">${starLeaderboardHtml(list)}</div></section>
          <div>
            <section class="card"><header class="card-head"><h3>最近獲得星星</h3></header>${recentStarsHtml()}</section>
            <section class="card"><header class="card-head"><h3>怎麼獲得星星</h3></header>
              <ol class="how-stars"><li>任務的<b>截止日還沒到</b>（不含當天）。</li><li>把狀態改成<b>「已完成」</b>（勾圓框、下拉選單或任務面板都可以）。</li><li>系統自動給負責人 <b>${STAR_POINTS} 顆星</b>，只在「剛變成已完成」那一次加。</li><li>截止日當天或之後才完成，不加星星。</li></ol>
            </section>
          </div>
        </div>`;
  },
});
