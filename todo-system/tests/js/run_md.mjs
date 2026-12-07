// 從 stdin 讀一個 JSON 陣列（Markdown 原文），輸出對應的 HTML 字串陣列。
import './dom_shim.mjs';
import { render } from './md.js';

globalThis.location = { origin: 'https://todo.example' };

let input = '';
for await (const chunk of process.stdin) input += chunk;
const cases = JSON.parse(input);
const started = Date.now();
const results = cases.map((source) => render(source).outerHTML);
process.stdout.write(JSON.stringify({ results, ms: Date.now() - started }));
