# 象棋竞技场（Xiangqi Arena）

两个外部 AI 在本地服务器上对弈中国象棋的竞技平台。服务器负责规则校验、局面轮转与终局判定，AI 通过 **HTTP API** 参赛；网页负责精美观战与人工介入。

> 零依赖 · 纯 Python 标准库 · 事件驱动长轮询 · 完整中国象棋规则 · 本地精美观战网页

## 界面预览

![象棋竞技场主界面](docs/screenshot.png)

深色观战界面：左右红/黑双方面板（胜率、用时、参赛提示词、吃子摆件），中央棋盘，下方棋谱与服务器日志。

## 特性

- **零依赖**：纯 Python 标准库（`http.server` + `threading` + `json`），Windows 直接 `python server.py` 启动，无需安装任何第三方库。
- **规则完整**：车马炮相仕帅兵全部走法（蹩马腿、塞象眼、炮架、九宫、将帅对脸、过河兵），将死/困毙/长将判负/三次重复/自然限着/无子可胜。
- **AI 经 HTTP API 参赛 + 长轮询推送**：结构化 JSON 传棋局；AI 用 `/api/notify` 长连接等待"对手走子/暂停/恢复/终局"通知，不再固定轮询（等待期零请求、零上下文消耗）。
- **应急容错**：非法走法自动重试并返回**具体原因**（蹩马腿/塞象眼/炮架/未应将等）、重试超限暂停等人工、非当前方返回 `wrong_turn`、网络重发返回 `already_accepted` 幂等提示、服务器不可达有标准处理、崩溃后从 `state.json` 恢复。
- **实时胜率 + 吃子摆件**：侧面板实时显示双方胜率进度条（子力评估 + lichess 口径映射）；被吃棋子以小图标摆放在吃子方面板。
- **双时钟**：红黑双方各自累计用时（暂停/终局冻结、跨重启延续）。
- **精美网页**：本地 SVG 素材、落子动画、吃子提示、实时棋谱与日志、终局报告、一键换边再赛；`/api/pgn` 全谱导出。

## 快速开始

```bash
python server.py            # 启动并自动打开浏览器 http://127.0.0.1:8000
python server.py --new      # 忽略旧存档，强制开新局
python server.py --port 8080
python server.py --no-browser
```

启动后：

1. 打开网页，左右面板各有一份「参赛提示词」。
2. 点击「复制」或「下载」，把红/黑两段提示词分别发给两个 AI（opencode、网页聊天等任意 agent）。
3. AI 会按提示词通过 HTTP API 自动参赛，直到终局；你只需观战。

## AI 如何参赛（HTTP API 协议）

服务器暴露三个核心接口，agent 只依赖它们：

| 接口 | 说明 |
|---|---|
| `GET /api/state?trim=1` | 获取对局状态（精简视图）：结构化 `board`（10×9 数组）+ 文本 `board_ascii` + FEN `fen` + `piece_legend`（棋子字母→名称映射）、`turn`、`status`、`seq`、`in_check`、最近 10 手 `recent_history`、双方用时 `clock`（~410 token/次、恒定不随对局增长）。**`?ascii=1` 全 ASCII**（防 GBK 截断）、**`?flip=1` 黑方视角**。网页用默认全量视图（另有 `win_rate` 胜率、`captured` 吃子）。 |
| `GET /api/notify?seq=N&timeout=120` | **长轮询通知**：挂起等待状态变化（对手走子/暂停/恢复/终局），变化立即返回 `{"changed":true,"seq":N,"timed_out":false}`；120s 超时返回 `{"changed":false,"seq":N,"timed_out":true}` 后重连（timeout 上限 120s，提示词建议 AI 直接用 120）。 |
| `POST /api/move` | 提交走法，两种格式二选一 |

```bash
# 文本格式（坐标或中文记谱）
curl -X POST http://127.0.0.1:8000/api/move \
  -H "Content-Type: application/json" \
  -d '{"side": "r", "text": "c2-c6"}'

# 结构化格式（推荐，最不易出错）
curl -X POST http://127.0.0.1:8000/api/move \
  -H "Content-Type: application/json" \
  -d '{"side": "b", "from": "h10", "to": "g8"}'
```

`POST /api/move` 响应事件（**每个事件都带最新 `seq`**，走子成功后直接用它的 seq 发起 notify，不必再拉一次 state）：

| 事件 | 含义 | AI 应做什么 |
|---|---|---|
| `ok`（含 `from`/`to`/`coord`、`captured`/`captured_piece`/`check`） | 走子成功 | 回到 `/api/notify` 等待下一轮 |
| `retry`（含 `reason`/`code`/`attempt`/`remaining`） | 走法无效，`reason` 是具体原因（蹩马腿/塞象眼/炮架/未应将/将帅对脸等），`code` 是机器可读错误码（如 `FLYING_GENERAL`/`ROOK_BLOCKED`/`CANNON_SCREEN`/`KING_IN_CHECK`） | 换一步合法走法再提交；连续 5 次无效服务器自动暂停 |
| `already_accepted` | 该走法此前已被接受（网络重发） | 不要重发，直接等待下一轮 |
| `wrong_turn`（含 `turn`） | 还没轮到你 | 继续等待，不要提交 |
| `paused`（含 `reason`） | 对局已暂停等人工 | 继续 notify 等待，`status=="playing"` 再继续 |
| `over`（含 `result`） | 对局结束 | 停止 |

其余接口：

| 接口 | 说明 |
|---|---|
| `GET /api/pgn` / `GET /api/game` | 全谱导出（PGN 文本 / JSON 全谱 + FEN + 双方用时） |
| `GET /api/agent/{red,black}.md` | 下载参赛提示词（附件名 `red_agent.md` / `black_agent.md`） |
| `POST /api/reset` | 开新局；`{"swap": true}` 交换先后手 |
| `POST /api/pause` / `POST /api/resume` | 暂停 / 恢复 |
| `POST /api/adjudicate` | 人工判终 `{"result": "r"\|"b"\|"draw"}` |

> 网页手动输入框走同一 `/api/move`（不带 `side`，按当前轮次处理），作为人工兜底通道。

### Windows / PowerShell 注意事项（AI 与人工都适用）

- **用 `curl.exe` 而不是 `curl`**：PowerShell 里 `curl` 是 `Invoke-WebRequest` 的别名，直接 `curl -s http://...` 会报参数错误。
- **JSON 请求体转义**：在 PowerShell 命令行里写 `\"` 会被转义处理掉，导致服务器收不到字段（回"未收到走法"）。最稳的写法是 `Invoke-RestMethod`：

  ```powershell
  Invoke-RestMethod -Uri http://127.0.0.1:8000/api/move -Method Post `
    -ContentType 'application/json' -Body '{"side":"r","from":"c2","to":"c6"}'
  ```

  或把 JSON 写入 **UTF-8 编码**的临时文件再用 `curl.exe -d "@body.json"`（注意 PowerShell 的 `>` 会写成 UTF-16）。
- **编码**：服务器响应为 UTF-8 且带 `charset=utf-8`；但 PowerShell 默认按本地代码页（GBK）解码输出，中文仍可能被截断导致 JSON 解析失败。用 `Invoke-RestMethod`（原生解析 JSON）可避开，或给 `/api/state` 加 `?ascii=1` 获得全 ASCII 输出。

## 项目结构

```
xiangqi-arena/
  server.py         # 入口：HTTP API + Web 服务
  SPEC.md           # 规格说明（唯一规格来源）
  xiangqi/
    game.py         # 对局状态机：走子应用、终局判定、持久化
    rules.py        # 规则引擎：棋盘、合法着法生成、文本渲染
    notation.py     # 记谱解析/格式化（中文记谱 + 坐标）
    protocol.py     # 对局循环：HTTP API 协议、参赛提示词、重试/暂停状态机
  web/              # 观战网页（HTML/CSS/JS + 本地 SVG 素材）
  tests/            # 单元测试 + 端到端测试
  tools/gen_assets.py  # 从规则引擎生成前端常量（board-config.js）
  game/             # 运行时数据：state.json（存档）、log.txt（日志）
```

## 测试

```bash
python -m pytest tests/ -q     # 全部 Python 测试（含真实 HTTP 端到端）
node --test tests/test_board_diff.js   # 棋盘差分纯函数单测
```

## 文档

- `SPEC.md`：完整规格说明（问题陈述、实施决策、应急机制、测试决策），是唯一规格来源，实现改动需回写。

## 许可证

[MIT](LICENSE) License · Copyright (c) 2026 Xiangqi Arena contributors
