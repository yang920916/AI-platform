// 最小的假 DOM：只夠讓 static/js/dom.js 與 md.js 在 Node 裡跑，並把結果轉成 HTML 字串方便比對。
const VOID = new Set(['br', 'hr', 'input', 'img']);
const escapeText = (value) => String(value).replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;');
const escapeAttr = (value) => escapeText(value).replace(/"/g, '&quot;');

class Node {}

class Text extends Node {
  constructor(data) { super(); this.data = String(data); }
  get outerHTML() { return escapeText(this.data); }
}

class Element extends Node {
  constructor(tag) {
    super();
    this.localName = tag;
    this.attrs = new Map();
    this.childNodes = [];
    this.style = {};
    this.className = '';
    this.dataset = {};
  }
  setAttribute(name, value) { this.attrs.set(name, String(value)); }
  getAttribute(name) { return this.attrs.get(name) ?? null; }
  addEventListener() {}
  append(...nodes) {
    for (const node of nodes) this.childNodes.push(typeof node === 'string' ? new Text(node) : node);
  }
  get outerHTML() {
    const attrs = [];
    if (this.className) attrs.push(['class', this.className]);
    for (const [name, value] of this.attrs) attrs.push([name, value]);
    for (const [name, value] of Object.entries(this.dataset)) attrs.push([`data-${name}`, value]);
    const style = Object.entries(this.style).map(([key, value]) => `${key.replace(/[A-Z]/g, (c) => `-${c.toLowerCase()}`)}: ${value}`).join('; ');
    if (style) attrs.push(['style', style]);
    for (const flag of ['checked', 'disabled']) if (this[flag]) attrs.push([flag, '']);
    const open = `<${this.localName}${attrs.map(([name, value]) => (value === '' ? ` ${name}` : ` ${name}="${escapeAttr(value)}"`)).join('')}>`;
    if (VOID.has(this.localName)) return open;
    return `${open}${this.childNodes.map((node) => node.outerHTML).join('')}</${this.localName}>`;
  }
}

globalThis.Node = Node;
globalThis.document = {
  createElement: (tag) => new Element(tag),
  createTextNode: (text) => new Text(text),
};
