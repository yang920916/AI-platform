/* 畫面上依權限顯示或隱藏功能。
 * 這只是讓介面乾淨：真正的權限檢查在伺服器（changes/），隱藏按鈕不代表安全。
 * 規則：主管全部可以；專案負責人管理自己專案的任務與行程（專案本身的資料不能改）；
 * 任務負責人只能更新自己任務的狀態、進度與目前重點；其他人只能看。 */
const isAdmin = () => !!me.isAdmin;
const isProjectOwner = name => { const p = projects.find(x => x.name === name); return !!(p && p.owner && me.memberName && p.owner === me.memberName); };
const canManageProject = name => isAdmin() || isProjectOwner(name);
const manageableProjects = () => projects.filter(p => canManageProject(p.name));
const canManageTask = t => canManageProject(t.project);
const canUpdateTask = t => canManageTask(t) || (!!t.owner && !!me.memberName && t.owner === me.memberName);
// 能不能新增任務／行程：主管，或至少是一個專案的負責人。
const isManager = () => isAdmin() || projects.some(p => isProjectOwner(p.name));
const canCreateTask = () => manageableProjects().length > 0;

function roleLabel() {
  if (isAdmin()) return '主管';
  return projects.some(p => isProjectOwner(p.name)) ? '專案負責人' : '成員';
}

// 畫面上顯示的「我」：綽號優先，沒有成員資料時用登入名稱。
const myName = () => me.memberName || me.displayName || me.username;
