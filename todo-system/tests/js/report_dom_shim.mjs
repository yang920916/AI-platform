// 月報底稿文件畫面的最小 DOM：讓 Node 跑真正的 report-doc.js，並能觸發 input/change/click。
const VOID = new Set(['input', 'img', 'br', 'hr']);
const escapeText = (value) => String(value).replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;');
const escapeAttr = (value) => escapeText(value).replace(/"/g, '&quot;');

class Node {}

class Text extends Node {
  constructor(data) { super(); this.data = String(data); }
  get textContent() { return this.data; }
  get outerHTML() { return escapeText(this.data); }
}

class Element extends Node {
  constructor(tag) {
    super();
    this.localName = tag;
    this.attrs = new Map();
    this.childNodes = [];
    this.listeners = new Map();
    this.style = {};
    this.dataset = {};
    this.className = '';
    this.value = '';
    this.checked = false;
    this.disabled = false;
    this.hidden = false;
    this.scrollHeight = 64;
    this.classList = {
      toggle: (name, force) => {
        const names = new Set(this.className.split(/\s+/).filter(Boolean));
        const add = force === undefined ? !names.has(name) : force;
        if (add) names.add(name); else names.delete(name);
        this.className = [...names].join(' ');
      },
    };
  }
  setAttribute(name, value) { this.attrs.set(name, String(value)); }
  getAttribute(name) { return this.attrs.get(name) ?? null; }
  addEventListener(name, handler) {
    if (!this.listeners.has(name)) this.listeners.set(name, []);
    this.listeners.get(name).push(handler);
  }
  dispatch(name) { for (const handler of this.listeners.get(name) || []) handler({ target: this }); }
  append(...nodes) {
    for (const node of nodes) {
      const child = typeof node === 'string' ? new Text(node) : node;
      child.parentNode = this;
      this.childNodes.push(child);
    }
  }
  replaceChildren(...nodes) { this.childNodes = []; this.append(...nodes); }
  // 就地換掉自己（card-checklists.js 的編輯框收起來時只換這一個節點，不重畫整個視窗）。
  replaceWith(...nodes) {
    const parent = this.parentNode;
    const index = parent ? parent.childNodes.indexOf(this) : -1;
    if (index < 0) return;
    const added = nodes.map((node) => (typeof node === 'string' ? new Text(node) : node));
    added.forEach((node) => { node.parentNode = parent; });
    parent.childNodes.splice(index, 1, ...added);
    this.parentNode = null;
  }
  get childElementCount() { return this.childNodes.filter((node) => node instanceof Element).length; }
  get textContent() { return this.childNodes.map((node) => node.textContent).join(''); }
  get outerHTML() {
    const attrs = [];
    if (this.className) attrs.push(['class', this.className]);
    for (const [name, value] of this.attrs) attrs.push([name, value]);
    for (const [name, value] of Object.entries(this.dataset)) attrs.push([`data-${name}`, value]);
    if (this.hidden) attrs.push(['hidden', '']);
    if (this.checked) attrs.push(['checked', '']);
    if (this.disabled) attrs.push(['disabled', '']);
    const open = `<${this.localName}${attrs.map(([name, value]) => value === '' ? ` ${name}` : ` ${name}="${escapeAttr(value)}"`).join('')}>`;
    if (VOID.has(this.localName)) return open;
    return `${open}${this.childNodes.map((node) => node.outerHTML).join('')}</${this.localName}>`;
  }
}

globalThis.Node = Node;
globalThis.document = {
  createElement: (tag) => new Element(tag),
  createElementNS: (_namespace, tag) => new Element(tag),
  createTextNode: (text) => new Text(text),
  addEventListener: () => {}, // ime.js 會在載入時掛 compositionend
};

export function all(root) {
  const out = [];
  const visit = (node) => {
    if (node instanceof Element) {
      out.push(node);
      node.childNodes.forEach(visit);
    }
  };
  visit(root);
  return out;
}
