/* 象棋竞技场前端逻辑
 * 轮询 /api/state → 渲染棋盘（差分+动画）/状态/棋谱/日志/提示词
 */

// 错误陷阱（调试用）：把 JS 运行错误显示在页面底部的 manual-msg
window.addEventListener("error", (e) => {
  const el = document.getElementById("manual-msg");
  if (el) el.textContent = "JS错误: " + (e.message || e);
});
window.addEventListener("unhandledrejection", (e) => {
  const el = document.getElementById("manual-msg");
  if (el) el.textContent = "Promise拒绝: " + ((e.reason && e.reason.message) || e.reason);
});

const CELL = 62, PAD = 40;
const COLS = 9, ROWS = 10;
const BW = PAD * 2 + (COLS - 1) * CELL;
const BH = PAD * 2 + (ROWS - 1) * CELL;

const NAMES = {
  K: "帥", A: "仕", E: "相", H: "馬", R: "車", C: "炮", P: "兵",
  k: "將", a: "士", e: "象", h: "馬", r: "車", c: "砲", p: "卒",
};

const boardEl = document.getElementById("board");
let prevGrid = null;
let pieces = new Map();   // "r,c" -> DOM element
let hlEls = [];
let toastSeq = 0;         // 已处理的吃子提示序号
let lastState = null;     // 最近一次状态（供控制按钮判断）

/* ---------------- 棋盘底图（SVG） ---------------- */
function buildGridSVG() {
  const ns = "http://www.w3.org/2000/svg";
  const svg = document.createElementNS(ns, "svg");
  svg.setAttribute("class", "grid");
  svg.setAttribute("width", BW);
  svg.setAttribute("height", BH);
  svg.setAttribute("viewBox", `0 0 ${BW} ${BH}`);

  const stroke = "#5b3a1a";
  const lw = 1.6;

  const line = (x1, y1, x2, y2, w = lw) => {
    const el = document.createElementNS(ns, "line");
    el.setAttribute("x1", x1); el.setAttribute("y1", y1);
    el.setAttribute("x2", x2); el.setAttribute("y2", y2);
    el.setAttribute("stroke", stroke); el.setAttribute("stroke-width", w);
    svg.appendChild(el);
  };
  const X = (c) => PAD + c * CELL;
  const Y = (r) => PAD + r * CELL;   // r = 显示行-1，红底线 r=0 在下

  // 横线（10 条）
  for (let r = 0; r < ROWS; r++) {
    line(X(0), Y(r), X(COLS - 1), Y(r));
  }
  // 竖线（两侧连续，中部河界断开）
  for (let c = 0; c < COLS; c++) {
    if (c === 0 || c === COLS - 1) {
      line(X(c), Y(0), X(c), Y(ROWS - 1));
    } else {
      line(X(c), Y(0), X(c), Y(4));          // 上半（黑方）
      line(X(c), Y(5), X(c), Y(ROWS - 1));   // 下半（红方）
    }
  }
  // 九宫斜线
  const palace = (topRow) => {
    line(X(3), Y(topRow), X(5), Y(topRow + 2), 1.2);
    line(X(5), Y(topRow), X(3), Y(topRow + 2), 1.2);
  };
  palace(0);   // 红方九宫（r 0-2）
  palace(7);   // 黑方九宫（r 7-9）

  // 兵/炮位置点
  const dot = (cx, cy) => {
    const el = document.createElementNS(ns, "circle");
    el.setAttribute("cx", cx); el.setAttribute("cy", cy);
    el.setAttribute("r", 3.2); el.setAttribute("fill", stroke);
    svg.appendChild(el);
  };
  [3, 6].forEach((r) => { dot(X(1), Y(r)); dot(X(7), Y(r)); });
  [4, 5].forEach((r) => {
    for (const c of [0, 2, 4, 6, 8]) dot(X(c), Y(r));
  });

  // 楚河漢界
  const text = (x, t, anchor = "middle") => {
    const el = document.createElementNS(ns, "text");
    el.setAttribute("x", x); el.setAttribute("y", Y(4.5));
    el.setAttribute("text-anchor", anchor);
    el.setAttribute("dominant-baseline", "central");
    el.setAttribute("font-size", "20");
    el.setAttribute("fill", "#4a2f14");
    el.setAttribute("stroke", "#a8793c");
    el.setAttribute("stroke-width", "0.6");
    el.setAttribute("paint-order", "stroke");
    el.setAttribute("letter-spacing", "8");
    el.textContent = t;
    svg.appendChild(el);
  };
  text(X(1.6), "楚　河", "end");
  text(X(7.4), "漢　界", "start");

  return svg;
}

/* ---------------- 棋子 ---------------- */
function pieceSVG(p) {
  const red = p === p.toUpperCase();
  const ch = NAMES[p] || p;
  const fg = red ? "#a81f1a" : "#191919";
  const bg = red ? "#f6e7c8" : "#e8e0cd";
  const ring = red ? "#8f1f1a" : "#303030";
  const inner = red ? "#b03a30" : "#4a4a4a";
  return `<svg viewBox="0 0 100 100" width="54" height="54">
    <defs>
      <radialGradient id="g${p}" cx="35%" cy="30%" r="75%">
        <stop offset="0%" stop-color="${red ? '#fff6df' : '#f5efe2'}"/>
        <stop offset="100%" stop-color="${bg}"/>
      </radialGradient>
    </defs>
    <circle cx="50" cy="50" r="44" fill="url(#g${p})" stroke="${ring}" stroke-width="4"/>
    <circle cx="50" cy="50" r="39" fill="none" stroke="${inner}" stroke-width="1.4" opacity=".55"/>
    <text x="50" y="52" text-anchor="middle" dominant-baseline="central"
      font-size="44" font-weight="700" fill="${fg}"
      font-family="KaiTi, STKaiti, 'Microsoft YaHei', serif">${ch}</text>
  </svg>`;
}

function pieceEl(p) {
  const d = document.createElement("div");
  d.className = "piece";
  const img = document.createElement("img");
  // 素材文件名：颜色前缀(r/b) + 大写棋子码；Windows 文件名大小写不敏感
  img.src = `/assets/pieces/${p === p.toUpperCase() ? "r" : "b"}${p.toUpperCase()}.svg`;
  img.alt = NAMES[p] || p;
  img.width = 54;
  img.height = 54;
  // 兜底：素材加载失败时回退到内联 SVG
  img.onerror = () => { d.innerHTML = pieceSVG(p); };
  d.appendChild(img);
  return d;
}

function px(r, c) { return [PAD + c * CELL, PAD + (9 - r) * CELL]; }

/* ---------------- 渲染棋盘（差分+动画） ---------------- */
function ensureBoardImg() {
  if (!boardEl.querySelector("img.board-img")) {
    const img = document.createElement("img");
    img.className = "board-img";
    img.src = "/assets/board.svg";
    img.alt = "棋盘";
    boardEl.appendChild(img);
  }
}

function renderBoard(grid, noAnim) {
  ensureBoardImg();
  if (noAnim) { pieces.forEach((el) => el.classList.add("no-anim")); }

  if (prevGrid) {
    const { moves, captures } = diffGrids(prevGrid, grid);
    for (const cap of captures) {
      const el = pieces.get(cap.r + "," + cap.c);
      if (el) { el.remove(); pieces.delete(cap.r + "," + cap.c); }
    }
    for (const mv of moves) {
      const el = pieces.get(mv.from.r + "," + mv.from.c);
      if (!el) continue;
      const [x, y] = px(mv.to.r, mv.to.c);
      el.style.transform = `translate(${x}px, ${y}px)`;
      pieces.delete(mv.from.r + "," + mv.from.c);
      pieces.set(mv.to.r + "," + mv.to.c, el);
    }
    // 未被移动匹配的"新增"格：理论上不存在，防御性补建
    for (let r = 0; r < ROWS; r++) {
      for (let c = 0; c < COLS; c++) {
        const p = grid[r][c];
        if (p !== "." && !pieces.has(r + "," + c)) {
          const el = pieceEl(p);
          const [x, y] = px(r, c);
          el.style.transform = `translate(${x}px, ${y}px)`;
          el.classList.add("no-anim");
          boardEl.appendChild(el);
          pieces.set(r + "," + c, el);
        }
      }
    }
  } else {
    boardEl.querySelectorAll(".piece").forEach((e) => e.remove());
    pieces.clear();
    for (let r = 0; r < ROWS; r++) {
      for (let c = 0; c < COLS; c++) {
        const p = grid[r][c];
        if (p === ".") continue;
        const el = pieceEl(p);
        const [x, y] = px(r, c);
        el.style.transform = `translate(${x}px, ${y}px)`;
        el.classList.add("no-anim");
        boardEl.appendChild(el);
        pieces.set(r + "," + c, el);
      }
    }
  }
  if (noAnim) setTimeout(() => pieces.forEach((el) => el.classList.remove("no-anim")), 50);
  prevGrid = grid;
}

function diffGrids(a, b) {
  const removed = [], added = [];
  for (let r = 0; r < ROWS; r++) {
    for (let c = 0; c < COLS; c++) {
      const pa = a[r][c], pb = b[r][c];
      if (pa === pb) continue;
      if (pa !== ".") removed.push({ r, c, p: pa });
      if (pb !== ".") added.push({ r, c, p: pb });
    }
  }
  const used = new Set();
  const moves = [];
  for (const ad of added) {
    const idx = removed.findIndex((rm, i) => !used.has(i) && rm.p === ad.p);
    if (idx >= 0) { used.add(idx); moves.push({ from: removed[idx], to: ad }); }
  }
  const captures = removed.filter((_, i) => !used.has(i));
  return { moves, captures };
}

function highlightMove(state) {
  hlEls.forEach((e) => e.remove());
  hlEls = [];
  const h = state.history;
  if (!h || !h.length) return;
  const last = h[h.length - 1];
  const mk = (r, c) => {
    const d = document.createElement("div");
    d.className = "cell-hl";
    const [x, y] = px(r, c);
    d.style.transform = `translate(${x}px, ${y}px)`;
    boardEl.appendChild(d);
    hlEls.push(d);
  };
  mk(last.from[0], last.from[1]);
  mk(last.to[0], last.to[1]);
}

/* ---------------- 状态栏/面板 ---------------- */
function setPill(id, text, cls) {
  const el = document.getElementById(id);
  el.textContent = text;
  el.className = "pill" + (cls ? " " + cls : "");
}

function renderState(st) {
  // 状态徽章
  if (st.status === "over") {
    setPill("game-status", "终局", "over");
    setPill("turn-indicator", st.result || "", "over");
  } else if (st.status === "paused") {
    setPill("game-status", "已暂停", "paused");
    setPill("turn-indicator", "等待人工介入", "paused");
  } else {
    setPill("game-status", "对局进行中", "playing");
    setPill("turn-indicator", (st.turn === "r" ? "红方" : "黑方") + "走棋", "playing");
  }
  // 暂停/继续按钮文案
  const pbtn = document.getElementById("btn-pause");
  if (pbtn) {
    pbtn.textContent = st.status === "paused" ? "▶ 继续" : "⏸ 暂停";
  }
  document.getElementById("clock").textContent =
    "自然限着时钟 " + st.halfmove_clock + "/120";

  // 棋盘
  renderBoard(st.board);

  // 最近一步高亮（仅走子后刷新，避免闪烁）
  highlightMove(st);

  // AI 状态
  const sideState = (s) => {
    const el = document.getElementById("status-" + s);
    const zh = s === "r" ? "红方" : "黑方";
    const rc = st.retry_counts[s];
    if (st.status === "over") {
      el.textContent = "终局";
      el.className = "ai-status done";
    } else if (st.status === "paused") {
      el.textContent = "已暂停 · 等待人工";
      el.className = "ai-status paused";
    } else if (st.turn === s) {
      el.textContent = rc > 0 ? `轮到该方 · 重试 ${rc} 次后待走` : "轮到该方 · 等待走法…";
      el.className = "ai-status turn";
    } else if (!st.history.length) {
      el.textContent = "等待开局";
      el.className = "ai-status";
    } else {
      const last = st.history[st.history.length - 1];
      const txt = last && last.side === s
        ? `已走：${last.zh}（${last.coord}）`
        : "已走";
      el.textContent = txt;
      el.className = "ai-status done";
    }
    document.getElementById("retry-" + s).textContent =
      rc > 0 ? `⚠ 已重试 ${rc}/${5} 次` : "";
  };
  sideState("r");
  sideState("b");

  // 提示词（参赛提示词：发给 AI 的完整指令）
  for (const s of ["r", "b"]) {
    document.getElementById("prompt-" + s).textContent =
      (st.agent_prompts && st.agent_prompts[s]) || "（尚未生成参赛提示词）";
  }

  // 计时器
  const fmtClock = (sec) => {
    if (sec == null) return "--";
    if (sec < 60) return Math.round(sec) + "s";
    const m = Math.floor(sec / 60), s = Math.round(sec % 60);
    return m + "m " + s + "s";
  };
  for (const s of ["r", "b"]) {
    const t = st.times[s] || {};
    document.getElementById("time-" + s).textContent =
      "⏱ 本手 " + fmtClock(t.last) + " · 累计 " + fmtClock(t.total);
  }

  // 吃子提示：检测到新的吃子步 → 浮层提示"谁吃了谁"
  const lastMove = st.history.length ? st.history[st.history.length - 1] : null;
  if (lastMove && lastMove.captured && lastMove.captured_piece && toastSeq !== st.history.length) {
    toastSeq = st.history.length;
    showCaptureToast(lastMove);
  }

  // 棋谱（增量渲染 + 仅贴近底部时自动跟随滚动）
  const histEl = document.getElementById("history");
  const nearHistBottom = histEl.scrollHeight - histEl.scrollTop - histEl.clientHeight < 40;
  histEl.innerHTML = "";
  st.history.forEach((h, i) => {
    const li = document.createElement("li");
    const timeTxt = h.time != null ? " · " + Math.round(h.time) + "s" : "";
    li.innerHTML = `<span class="no">${i + 1}.</span>
      <span class="zh">${h.side === "r" ? "红" : "黑"} ${h.zh}</span>
      <span class="coord">${h.coord}</span><span class="t">${timeTxt}</span>`;
    histEl.appendChild(li);
  });
  if (nearHistBottom) histEl.scrollTop = histEl.scrollHeight;

  // 日志（用单调递增 log_seq 判断新日志，避免 200 条后冻结；仅贴近底部时跟随）
  const logsEl = document.getElementById("logs");
  if (logsEl.dataset.seq !== st.log_seq) {
    logsEl.dataset.seq = st.log_seq;
    const nearLogsBottom = logsEl.scrollHeight - logsEl.scrollTop - logsEl.clientHeight < 40;
    logsEl.textContent = st.logs.join("\n");
    if (nearLogsBottom) logsEl.scrollTop = logsEl.scrollHeight;
  }

  // 横幅
  const rb = document.getElementById("result-banner");
  if (st.status === "over") {
    document.getElementById("result-text").textContent = "🏁 " + (st.result || "对局结束");
    rb.classList.remove("hidden");
  } else {
    rb.classList.add("hidden");
  }
  const pb = document.getElementById("pause-banner");
  if (st.status === "paused") {
    document.getElementById("pause-text").textContent = "⏸ " + (st.pause_reason || "对局暂停");
    pb.classList.remove("hidden");
  } else {
    pb.classList.add("hidden");
  }
  lastState = st;
}

/* ---------------- 轮询 ---------------- */
async function poll() {
  try {
    const res = await fetch("/api/state");
    if (res.ok) renderState(await res.json());
  } catch (e) { /* 服务器未就绪时静默重试 */ }
  setTimeout(poll, 500);
}

/* ---------------- 交互 ---------------- */
async function post(path, data) {
  const res = await fetch(path, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(data || {}),
  });
  return res.json();
}

function msg(text, cls) {
  const el = document.getElementById("manual-msg");
  el.textContent = text;
  el.className = "manual-msg " + (cls || "");
}

async function copyPrompt(side) {
  try {
    const st = await fetch("/api/state").then((r) => r.json());
    const text = st.agent_prompts && st.agent_prompts[side];
    if (!text) return msg("参赛提示词尚未生成", "err");
    await navigator.clipboard.writeText(text);
    msg("已复制" + (side === "r" ? "红方" : "黑方") + "参赛提示词", "ok");
  } catch (e) {
    msg("复制失败（浏览器权限）", "err");
  }
}

function showCaptureToast(h) {
  const moverName = NAMES[h.piece] || h.piece;
  const capturedName = NAMES[h.captured_piece] || h.captured_piece;
  const sideZh = h.side === "r" ? "红方" : "黑方";
  const toast = document.getElementById("capture-toast");
  if (!toast) return;
  toast.textContent = "🩸 " + sideZh + " " + moverName + " 吃了 " + capturedName;
  toast.classList.remove("hidden");
  toast.classList.remove("show");
  void toast.offsetWidth; // 重启动画
  toast.classList.add("show");
  clearTimeout(toast._t);
  toast._t = setTimeout(() => toast.classList.add("hidden"), 2600);
}

async function submitManual() {
  const input = document.getElementById("manual-input");
  const text = input.value.trim();
  if (!text) return;
  const ev = await post("/api/move", { text });
  if (ev.event === "ok") {
    msg("✓ 走法已记录", "ok");
    input.value = "";
  } else if (ev.event === "retry") {
    msg("✗ 无效：" + (ev.reason || ""), "err");
  } else if (ev.event === "over") {
    msg("对局已终：" + (ev.result || ""), "ok");
  } else if (ev.event === "ignored") {
    msg("✗ 不是当前方的回合", "err");
  } else {
    msg("其他：" + JSON.stringify(ev), "err");
  }
}

async function forceMove() {
  const input = document.getElementById("force-input");
  const text = input.value.trim();
  if (!text) return;
  const ev = await post("/api/move", { text, force: true });
  if (ev.event === "ok" || ev.event === "over") {
    input.value = "";
    msg("✓ 人工走子已生效", "ok");
  } else {
    msg("✗ " + (ev.reason || JSON.stringify(ev)), "err");
  }
}

async function apiReset(swap) {
  await post("/api/reset", { swap });
  msg(swap
    ? "已开新局。交换先后手：请把红方/黑方参赛提示词对调发给两个 AI"
    : "已开新局", "ok");
}

async function togglePause() {
  if (!lastState) return;
  if (lastState.status === "paused") {
    const r = await post("/api/resume", {});
    msg(r.ok ? "对局已恢复" : "恢复失败（可能已终局）", r.ok ? "ok" : "err");
  } else {
    const r = await post("/api/pause", {});
    msg(r.ok ? "对局已暂停" : "暂停失败（可能已终局）", r.ok ? "ok" : "err");
  }
}

async function restartGame() {
  await post("/api/restart", {});
  msg("已重新开始对局", "ok");
}

function togglePrompt(side) {
  const box = document.querySelector("#side-" + side + " .prompt-box");
  if (!box) return;
  box.classList.toggle("collapsed");
  const btn = box.querySelector(".collapse-btn");
  if (btn) btn.textContent = box.classList.contains("collapsed") ? "▸" : "▾";
}

async function adjudicate(result) {
  const r = await post("/api/adjudicate", { result });
  msg(r.ok ? "已人工判终" : "判定失败（对局已终？）", r.ok ? "ok" : "err");
}

/* ---------------- 启动 ---------------- */
boardEl.style.width = BW + "px";
boardEl.style.height = BH + "px";
poll();
