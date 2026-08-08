/* 棋盘差分纯函数单测（node 自带 test runner）：
 *   node --test tests/test_board_diff.js
 */
"use strict";
const { test } = require("node:test");
const assert = require("node:assert");
const { diffBoard } = require("../web/board_diff.js");

const EMPTY = ".";
function emptyBoard() {
  return Array.from({ length: 10 }, () => Array(9).fill(EMPTY));
}
function set(g, r, c, p) { g[r][c] = p; return g; }

test("单子移动", () => {
  const a = set(emptyBoard(), 0, 4, "K");
  const b = set(emptyBoard(), 1, 4, "K");
  const { moves, captures, added } = diffBoard(a, b);
  assert.deepStrictEqual(moves, [{ from: { r: 0, c: 4, p: "K" }, to: { r: 1, c: 4, p: "K" } }]);
  assert.deepStrictEqual(captures, []);
  assert.deepStrictEqual(added, []);
});

test("吃子：消失 2 格新增 1 格", () => {
  const a = set(set(emptyBoard(), 0, 0, "R"), 9, 4, "k");
  const b = set(emptyBoard(), 0, 4, "R");   // 车吃王
  const { moves, captures, added } = diffBoard(a, b);
  assert.strictEqual(moves.length, 1);
  assert.strictEqual(moves[0].from.r, 0); assert.strictEqual(moves[0].from.c, 0);
  assert.strictEqual(moves[0].to.r, 0);   assert.strictEqual(moves[0].to.c, 4);
  assert.deepStrictEqual(captures, [{ r: 9, c: 4, p: "k" }]);
  assert.deepStrictEqual(added, []);
});

test("同型吃子（车吃车，不同色→编码不同，不误配）", () => {
  const a = set(set(emptyBoard(), 0, 0, "R"), 9, 8, "r");
  const b = set(emptyBoard(), 9, 8, "R");  // 红车吃黑车
  const { moves, captures, added } = diffBoard(a, b);
  assert.strictEqual(moves.length, 1);
  assert.strictEqual(moves[0].from.r, 0); assert.strictEqual(moves[0].from.c, 0);
  assert.strictEqual(moves[0].to.r, 9);   assert.strictEqual(moves[0].to.c, 8);
  assert.deepStrictEqual(captures, [{ r: 9, c: 8, p: "r" }]);
  assert.deepStrictEqual(added, []);
});

test("一步区间内两子同时移动", () => {
  const a = set(set(emptyBoard(), 0, 0, "R"), 0, 8, "R");
  const b = set(set(emptyBoard(), 5, 0, "R"), 5, 8, "R");
  const { moves, captures, added } = diffBoard(a, b);
  assert.strictEqual(moves.length, 2);
  assert.strictEqual(captures.length, 0);
  assert.deepStrictEqual(added, []);
});

test("无变化", () => {
  const a = set(emptyBoard(), 0, 4, "K");
  const b = set(emptyBoard(), 0, 4, "K");
  const { moves, captures, added } = diffBoard(a, b);
  assert.deepStrictEqual(moves, []);
  assert.deepStrictEqual(captures, []);
  assert.deepStrictEqual(added, []);
});

test("reset 后子力变多：既有移动也有无配对新增格", () => {
  // 旧局：车 (0,0)、马 (2,2)；新局：马不动、车目标 (5,5)、又多出一辆车 (0,7)。
  // 同型双车时贪心配对次序与行主扫描有关，不假设"谁配谁"，只断言目标格全覆盖。
  const a = set(set(emptyBoard(), 0, 0, "R"), 2, 2, "H");
  const b = set(set(set(emptyBoard(), 5, 5, "R"), 2, 2, "H"), 0, 7, "R");
  const { moves, captures, added } = diffBoard(a, b);
  assert.strictEqual(moves.length, 1);
  assert.deepStrictEqual(captures, []);
  assert.strictEqual(added.length, 1);
  const covered = [...moves.map((m) => m.to), ...added]
    .map((p) => p.r * 9 + p.c).sort((a, b) => a - b);
  assert.deepStrictEqual(covered, [7, 50]);  // (0,7) 与 (5,5)
});

test("重置为全新开局：不同编码全部进 moves/captures/added，不丢子", () => {
  // 旧局只有一车一马，新局是空盘加一炮一象 → 车马被捕获、炮象进 added
  const a = set(set(emptyBoard(), 3, 3, "R"), 4, 4, "H");
  const b = set(set(emptyBoard(), 5, 5, "C"), 6, 6, "E");
  const { moves, captures, added } = diffBoard(a, b);
  assert.strictEqual(moves.length, 0);
  assert.deepStrictEqual(captures, [
    { r: 3, c: 3, p: "R" }, { r: 4, c: 4, p: "H" },
  ]);
  assert.deepStrictEqual(added, [
    { r: 5, c: 5, p: "C" }, { r: 6, c: 6, p: "E" },
  ]);
});
