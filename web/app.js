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

// 布局常量与棋子展示名来自 board-config.js（由 tools/gen_assets.py 从
// xiangqi/rules.PIECE_NAMES 单一来源编译生成）——请勿在本文件硬编码。
const { CELL, PAD, COLS, ROWS, BW, BH, NAMES } = window.BOARD_CONFIG;

const boardEl = document.getElementById("board");
let prevGrid = null;
let pieces = new Map();   // "r,c" -> DOM element
let hlEls = [];
let toastSeq = 0;         // 已处理的吃子提示序号
let renderedHistory = 0;  // 已渲染到第几手（棋谱增量 append 用）
let lastState = null;     // 最近一次状态（供控制按钮判断）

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

function renderBoard(grid, rebuild) {
  ensureBoardImg();
  if (rebuild) prevGrid = null;  // 新局：走全量构建，避免残局→开局棋子"飞越"动画
  const fresh = [];  // 本次新建的棋子元素（稍后移除 no-anim，恢复后续移动动画）

  if (prevGrid) {
    // diff 逻辑在 web/board_diff.js（纯函数，node 单测覆盖）
    const { moves, captures, added } = diffBoard(prevGrid, grid);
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
    // 新增棋子（reset 后子力变多等）：显式创建，替代旧的"防御性补建"全盘扫描
    for (const ad of added) {
      const el = pieceEl(ad.p);
      const [x, y] = px(ad.r, ad.c);
      el.style.transform = `translate(${x}px, ${y}px)`;
      el.classList.add("no-anim");
      boardEl.appendChild(el);
      pieces.set(ad.r + "," + ad.c, el);
      fresh.push(el);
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
        fresh.push(el);
      }
    }
  }
  // 新建棋子先以 no-anim 静默定位（防闪现），下一帧前移除，使后续移动恢复平滑动画。
  // （修复：原实现用 noAnim 参数触发清理，但调用方从不传 true → 动画从未生效）
  if (fresh.length) {
    setTimeout(() => fresh.forEach((el) => el.classList.remove("no-anim")), 60);
  }
  prevGrid = grid;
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

/* 棋谱增量渲染：只 append 新增的手数（历史缩短 = 新局 → 全量重建），
 * 避免每轮轮询对全部 N 手 innerHTML 重建；仅贴近底部时自动跟随滚动。 */
function renderHistory(st) {
  const histEl = document.getElementById("history");
  const nearBottom = histEl.scrollHeight - histEl.scrollTop - histEl.clientHeight < 40;
  if (st.history.length < renderedHistory) {
    histEl.innerHTML = "";
    renderedHistory = 0;
  }
  for (let i = renderedHistory; i < st.history.length; i++) {
    const h = st.history[i];
    const li = document.createElement("li");
    li.innerHTML = `<span class="no">${i + 1}.</span>
      <span class="zh">${h.side === "r" ? "红" : "黑"} ${h.zh}</span>
      <span class="coord">${h.coord}</span>`;
    histEl.appendChild(li);
  }
  renderedHistory = st.history.length;
  if (nearBottom) histEl.scrollTop = histEl.scrollHeight;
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

  // 棋盘（新局检测：历史缩短 → 全量重建）
  renderBoard(st.board, st.history.length < renderedHistory);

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
      el.textContent = "等待对方走棋";  // 开局首着前，非轮次方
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
  renderSideExtras(st);  // 胜率条 / 双方用时 / 吃子区

  // 提示词（参赛提示词：发给 AI 的完整指令）
  for (const s of ["r", "b"]) {
    document.getElementById("prompt-" + s).textContent =
      (st.agent_prompts && st.agent_prompts[s]) || "（尚未生成参赛提示词）";
  }

  updateGameClock();

  // 吃子提示：检测到新的吃子步 → 浮层提示"谁吃了谁"
  const lastMove = st.history.length ? st.history[st.history.length - 1] : null;
  if (lastMove && lastMove.captured && lastMove.captured_piece && toastSeq !== st.history.length) {
    toastSeq = st.history.length;
    showCaptureToast(lastMove);
  }

  // 棋谱（增量 append + 仅贴近底部时自动跟随滚动；新局时全量重建）
  renderHistory(st);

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

/* 侧面板附加信息：胜率条 / 双方用时 / 吃子区。
 * 吃子区用与 pieceEl 相同的素材命名规则渲染小图标，但不用 .piece class
 * （那是棋盘绝对定位样式）；tray 用 dataset.sig 做增量，避免每帧重建闪烁。 */
const capSig = {};
function fmtTime(sec) {
  const mm = String(Math.floor(sec / 60)).padStart(2, "0");
  const ss = String(sec % 60).padStart(2, "0");
  return mm + ":" + ss;
}
function capturedImg(p) {
  const img = document.createElement("img");
  img.className = "cap-img";
  img.src = `/assets/pieces/${p === p.toUpperCase() ? "r" : "b"}${p.toUpperCase()}.svg`;
  img.alt = NAMES[p] || p;
  img.title = NAMES[p] || p;
  return img;
}
function renderSideExtras(st) {
  for (const s of ["r", "b"]) {
    // 胜率
    const wr = st.win_rate && st.win_rate[s];
    const numEl = document.getElementById("wr-" + s);
    const fillEl = document.getElementById("wr-fill-" + s);
    if (numEl && wr != null) {
      numEl.textContent = "胜率 " + wr + "%";
      if (fillEl) fillEl.style.width = wr + "%";
    }
    // 双方用时
    const clk = st.clock && st.clock[s];
    const clkEl = document.getElementById("clock-" + s);
    if (clkEl && clk != null) clkEl.textContent = "用时 " + fmtTime(Math.floor(clk));
    // 吃子（增量渲染：仅当列表变化时重建）
    const tray = document.getElementById("captured-tray-" + s);
    if (!tray) continue;
    const list = (st.captured && st.captured[s]) || [];
    const sig = list.join(",");
    if (tray.dataset.sig === sig) continue;
    tray.dataset.sig = sig;
    tray.textContent = "";
    if (!list.length) tray.textContent = "（无）";
    for (const p of list) tray.appendChild(capturedImg(p));
  }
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

function togglePrompt(side) {
  const box = document.querySelector("#side-" + side + " .prompt-box");
  if (!box) return;
  box.classList.toggle("collapsed");
  const btn = box.querySelector(".collapse-btn");
  if (btn) btn.textContent = box.classList.contains("collapsed") ? "展开" : "收起";
}

async function restartGame() {
  // 复用 /api/reset 单端点（不再有独立的 /api/restart）
  await post("/api/reset", {});
  msg("已重新开始对局", "ok");
}

async function adjudicate(result) {
  const r = await post("/api/adjudicate", { result });
  msg(r.ok ? "已人工判终" : "判定失败（对局已终？）", r.ok ? "ok" : "err");
}

/* ---------------- 对局用时（累计用时 + 当前计时段；暂停/终局冻结） ---------------- */
function updateGameClock() {
  const el = document.getElementById("game-clock");
  if (!el || !lastState) return;
  let sec = lastState.clock_elapsed || 0;
  if (lastState.clock_running && lastState.game_started) {
    sec += Math.max(0, Date.now() / 1000 - lastState.game_started);
  }
  sec = Math.floor(sec);  // elapsed 为浮点累计值，整体取整再显示
  const mm = String(Math.floor(sec / 60)).padStart(2, "0");
  const ss = String(sec % 60).padStart(2, "0");
  el.textContent = "⏱ 对局用时 " + mm + ":" + ss;
}
setInterval(updateGameClock, 1000);

/* ---------------- 启动 ---------------- */
boardEl.style.width = BW + "px";
boardEl.style.height = BH + "px";
poll();
