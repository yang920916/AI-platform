(function () {
  // 「數據點」風格的背景：一群緩慢漂移的光點，靠近時用細線連起來，像資料
  // 節點網路的示意圖。跟滑鼠完全無關（沒有 mousemove 監聽），純背景動畫，
  // 不攔截任何互動（pointer-events:none）。
  const canvas = document.createElement("canvas");
  canvas.id = "fx-canvas";
  canvas.style.cssText =
    "position:fixed;inset:0;width:100vw;height:100vh;pointer-events:none;z-index:0;";
  document.body.prepend(canvas);
  const ctx = canvas.getContext("2d");
  const dpr = Math.min(window.devicePixelRatio || 1, 2);

  const LINK_DIST = 130;
  let particles = [];

  function isLightTheme() {
    return document.documentElement.dataset.theme === "light";
  }

  function setup() {
    const w = window.innerWidth;
    const h = window.innerHeight;
    canvas.width = w * dpr;
    canvas.height = h * dpr;
    ctx.setTransform(dpr, 0, 0, dpr, 0, 0);

    // 點的數量跟著畫面大小調整，避免小螢幕太擠、大螢幕太空。
    const count = Math.min(90, Math.max(35, Math.round((w * h) / 18000)));
    particles = Array.from({ length: count }, () => ({
      x: Math.random() * w,
      y: Math.random() * h,
      vx: (Math.random() - 0.5) * 0.25,
      vy: (Math.random() - 0.5) * 0.25,
      r: Math.random() * 1.6 + 0.8,
      orange: Math.random() < 0.28,
    }));
  }
  setup();
  window.addEventListener("resize", setup);

  function tick() {
    const w = window.innerWidth;
    const h = window.innerHeight;
    ctx.clearRect(0, 0, w, h);

    for (const p of particles) {
      p.x += p.vx;
      p.y += p.vy;
      if (p.x < 0) p.x = w;
      else if (p.x > w) p.x = 0;
      if (p.y < 0) p.y = h;
      else if (p.y > h) p.y = 0;
    }

    ctx.shadowBlur = 0;
    for (let i = 0; i < particles.length; i++) {
      for (let j = i + 1; j < particles.length; j++) {
        const a = particles[i];
        const b = particles[j];
        const dx = a.x - b.x;
        const dy = a.y - b.y;
        const dist = Math.sqrt(dx * dx + dy * dy);
        if (dist < LINK_DIST) {
          ctx.strokeStyle = isLightTheme()
            ? `rgba(75,86,118,${(1 - dist / LINK_DIST) * 0.11})`
            : `rgba(159,164,209,${(1 - dist / LINK_DIST) * 0.16})`;
          ctx.lineWidth = 1;
          ctx.beginPath();
          ctx.moveTo(a.x, a.y);
          ctx.lineTo(b.x, b.y);
          ctx.stroke();
        }
      }
    }

    for (const p of particles) {
      ctx.beginPath();
      ctx.arc(p.x, p.y, p.r, 0, Math.PI * 2);
      if (p.orange) {
        ctx.fillStyle = "rgba(235,103,14,0.55)";
        ctx.shadowBlur = 6;
        ctx.shadowColor = "rgba(235,103,14,0.55)";
      } else {
        ctx.fillStyle = isLightTheme() ? "rgba(68,78,108,0.18)" : "rgba(255,255,255,0.4)";
        ctx.shadowBlur = 3;
        ctx.shadowColor = isLightTheme() ? "rgba(68,78,108,0.1)" : "rgba(255,255,255,0.25)";
      }
      ctx.fill();
    }
    requestAnimationFrame(tick);
  }
  requestAnimationFrame(tick);
})();
