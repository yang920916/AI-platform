// 把常見的 LaTeX 數學式整理成人看得懂的文字（例如 \frac{a}{b} → (a)/(b)、x^2 → x²、\neq → ≠）。
// 純函式、不碰 DOM。這不是排版引擎：複雜的式子會保留原樣，只是不會再滿屏的反斜線和大括號。
// 要正式排版數學式需要另外放一套數學排版程式（例如 KaTeX），這一版刻意沒有。

const SYMBOLS = {
  "\\neq": "≠", "\\ne": "≠", "\\leq": "≤", "\\le": "≤", "\\geq": "≥", "\\ge": "≥", "\\times": "×", "\\div": "÷",
  "\\pm": "±", "\\mp": "∓", "\\cdot": "·", "\\approx": "≈", "\\equiv": "≡", "\\infty": "∞", "\\to": "→",
  "\\rightarrow": "→", "\\leftarrow": "←", "\\Rightarrow": "⇒", "\\Leftrightarrow": "⇔", "\\in": "∈", "\\notin": "∉",
  "\\subset": "⊂", "\\cup": "∪", "\\cap": "∩", "\\sum": "Σ", "\\prod": "Π", "\\int": "∫", "\\partial": "∂", "\\nabla": "∇",
  "\\alpha": "α", "\\beta": "β", "\\gamma": "γ", "\\delta": "δ", "\\Delta": "Δ", "\\epsilon": "ε", "\\theta": "θ",
  "\\lambda": "λ", "\\mu": "μ", "\\pi": "π", "\\rho": "ρ", "\\sigma": "σ", "\\Sigma": "Σ", "\\phi": "φ", "\\omega": "ω",
  "\\Omega": "Ω", "\\ldots": "…", "\\cdots": "⋯", "\\quad": " ", "\\qquad": "  ", "\\,": " ", "\\;": " ", "\\ ": " ",
};
const SUPERSCRIPT = { 0: "⁰", 1: "¹", 2: "²", 3: "³", 4: "⁴", 5: "⁵", 6: "⁶", 7: "⁷", 8: "⁸", 9: "⁹" };
const SUBSCRIPT = { 0: "₀", 1: "₁", 2: "₂", 3: "₃", 4: "₄", 5: "₅", 6: "₆", 7: "₇", 8: "₈", 9: "₉" };

const mapDigits = (digits, table) => [...digits].map((digit) => table[digit]).join("");

export function prettyMath(source) {
  let text = String(source).trim();
  text = text.replace(/\\\\/g, "\n").replace(/&/g, " ");
  text = text.replace(/\\(?:left|right)\s*/g, "");
  text = text.replace(/\\(?:text|mathrm|mathbf|mathit|operatorname)\{([^{}]*)\}/g, "$1");
  text = text.replace(/\\sqrt\{([^{}]*)\}/g, "√($1)");
  // 分數可能一層套一層：由內往外處理幾輪。
  for (let round = 0; round < 3; round += 1) {
    text = text.replace(/\\[dt]?frac\{([^{}]*)\}\{([^{}]*)\}/g, "($1)/($2)");
  }
  // 不認得的指令：把括號留成 \指令(內容)，不然拿掉大括號後指令名稱會和內容黏在一起。
  text = text.replace(/(\\[A-Za-z]+)\{([^{}]*)\}/g, "$1($2)");
  text = text.replace(/\\[A-Za-z]+|\\[,; ]/g, (command) => SYMBOLS[command] ?? command);
  text = text.replace(/\^\{?(\d+)\}?/g, (_match, digits) => mapDigits(digits, SUPERSCRIPT));
  text = text.replace(/_\{?(\d+)\}?/g, (_match, digits) => mapDigits(digits, SUBSCRIPT));
  text = text.replace(/\^\{([^{}]+)\}/g, "^($1)");
  return text.replace(/[{}]/g, "").replace(/[ \t]+/g, " ").replace(/ ?\n ?/g, "\n").trim();
}
