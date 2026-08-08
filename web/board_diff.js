/* 棋盘差分纯函数：两个局面 grid 之间推导"移动 / 吃子 / 新增"。
 * 无任何 DOM 依赖，可被 node 单测直接加载（tests/test_board_diff.js）。
 *
 * 返回 patch：{ moves, captures, added }
 * - moves    同一枚子的起点→终点（同编码消失格与新增格配对）；
 * - captures 没有对应新增的消失格（被吃）；
 * - added    没有对应消失的新增格（凭空出现的新棋子，如 reset 后子力变多）。
 *
 * 正确性前提（象棋单步语义）：同一帧内每步至多一个起点消失 + 一个终点新增；
 * 同型吃子时（车吃车等）吃子方与被吃方编码不同（大小写不同），贪心配对不会错配。
 */
(function (root) {
  "use strict";

  function diffBoard(a, b) {
    const rows = a.length;
    const cols = a[0].length;
    const removed = [];
    const added = [];
    for (let r = 0; r < rows; r++) {
      for (let c = 0; c < cols; c++) {
        const pa = a[r][c];
        const pb = b[r][c];
        if (pa === pb) continue;
        if (pa !== ".") removed.push({ r, c, p: pa });
        if (pb !== ".") added.push({ r, c, p: pb });
      }
    }
    // 把每个新增格匹配到同编码的消失格 → 走子；匹配不上的消失格 → 被吃
    const used = new Set();
    const moves = [];
    for (const ad of added) {
      const idx = removed.findIndex((rm, i) => !used.has(i) && rm.p === ad.p);
      if (idx >= 0) {
        used.add(idx);
        moves.push({ from: removed[idx], to: ad });
      }
    }
    const captures = removed.filter((_, i) => !used.has(i));
    // 未被配对的新增格 = 凭空出现的新棋子（moves 里 to 即 added 元素引用）
    const fresh = added.filter((ad) => !moves.some((m) => m.to === ad));
    return { moves, captures, added: fresh };
  }

  if (typeof module !== "undefined" && module.exports) {
    module.exports = { diffBoard };
  }
  root.diffBoard = diffBoard;
})(typeof window !== "undefined" ? window : globalThis);
