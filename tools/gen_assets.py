"""T05 素材生成器：生成精绘 SVG 象棋素材包（棋盘 + 14 枚棋子）。

输出：
  web/assets/board.svg              木纹棋盘（含楚河漢界/九宫/兵炮位/网格）
  web/assets/pieces/<p>.svg         棋子（p 为棋子编码，如 rR / bC）

在线素材源（Wikimedia/GitHub）在当前网络不可达，按 SPEC 兜底条款
以 SVG 精绘一套同风格素材，并打包为本地离线资源。
"""

import os

ASSETS = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "web", "assets")
PIECES_DIR = os.path.join(ASSETS, "pieces")

CELL, PAD = 62, 40
BW = PAD * 2 + 8 * CELL   # 564
BH = PAD * 2 + 9 * CELL   # 626

NAMES = {
    "K": "帥", "A": "仕", "E": "相", "H": "馬", "R": "車", "C": "炮", "P": "兵",
    "k": "將", "a": "士", "e": "象", "h": "馬", "r": "車", "c": "砲", "p": "卒",
}

# Windows 文件系统大小写不敏感：文件名统一用 颜色前缀 + 大写棋子码
def file_name(p):
    return ("r" if p.isupper() else "b") + p.upper() + ".svg"


def piece_svg(p):
    red = p.isupper()
    ch = NAMES[p]
    if red:
        bg1, bg2, ring, charc = "#fff6df", "#e0bd7e", "#8f1f1a", "#a81f1a"
        rim = "#c9a05f"
    else:
        bg1, bg2, ring, charc = "#f5efe2", "#c9b98f", "#303030", "#191919"
        rim = "#a89a75"
    gid = "g" + p
    return f'''<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 100 100">
  <defs>
    <radialGradient id="{gid}" cx="35%" cy="28%" r="80%">
      <stop offset="0%" stop-color="{bg1}"/>
      <stop offset="100%" stop-color="{bg2}"/>
    </radialGradient>
    <filter id="s{p}" x="-30%" y="-30%" width="160%" height="160%">
      <feDropShadow dx="0" dy="2.5" stdDeviation="2.5" flood-opacity="0.45"/>
    </filter>
  </defs>
  <g filter="url(#s{p})">
    <circle cx="50" cy="50" r="44" fill="url(#{gid})" stroke="{ring}" stroke-width="4.5"/>
    <circle cx="50" cy="50" r="40" fill="none" stroke="{rim}" stroke-width="1.6" opacity=".8"/>
    <circle cx="50" cy="50" r="33" fill="none" stroke="{ring}" stroke-width="1.1" opacity=".55"/>
    <rect x="24" y="24" width="52" height="52" rx="8" fill="none"
          stroke="{ring}" stroke-width="1" opacity=".28"/>
    <text x="50" y="53" text-anchor="middle" dominant-baseline="central"
      font-size="46" font-weight="700" fill="{charc}"
      font-family="KaiTi, STKaiti, 'Microsoft YaHei', serif">{ch}</text>
  </g>
</svg>'''


def board_svg():
    X = lambda c: PAD + c * CELL
    Y = lambda r: PAD + r * CELL

    parts = []
    parts.append(f'''<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {BW} {BH}">
  <defs>
    <linearGradient id="wood" x1="0" y1="0" x2="1" y2="1">
      <stop offset="0%" stop-color="#d6a862"/>
      <stop offset="45%" stop-color="#b8843f"/>
      <stop offset="100%" stop-color="#8a5f2e"/>
    </linearGradient>
    <filter id="grain">
      <feTurbulence type="fractalNoise" baseFrequency="0.012 0.09"
                    numOctaves="3" seed="7" result="n"/>
      <feColorMatrix in="n" type="matrix"
        values="0 0 0 0 0.42   0 0 0 0 0.26   0 0 0 0 0.10   0 0 0 0.18 0"/>
    </filter>
    <filter id="soften"><feGaussianBlur stdDeviation="0.6"/></filter>
  </defs>
  <rect x="0" y="0" width="{BW}" height="{BH}" rx="8" fill="url(#wood)"/>
  <rect x="0" y="0" width="{BW}" height="{BH}" rx="8" filter="url(#grain)" opacity="0.55"/>
  <rect x="14" y="14" width="{BW-28}" height="{BH-28}" rx="4"
        fill="none" stroke="#5b3a1a" stroke-width="2.6"/>''')

    line = lambda x1, y1, x2, y2, w=1.6: (
        f'<line x1="{x1}" y1="{y1}" x2="{x2}" y2="{y2}" '
        f'stroke="#5b3a1a" stroke-width="{w}" opacity="0.9"/>')
    for r in range(10):
        parts.append(line(X(0), Y(r), X(8), Y(r)))
    for c in range(9):
        if c in (0, 8):
            parts.append(line(X(c), Y(0), X(c), Y(9)))
        else:
            parts.append(line(X(c), Y(0), X(c), Y(4)))
            parts.append(line(X(c), Y(5), X(c), Y(9)))
    # 九宫
    for top in (0, 7):
        parts.append(line(X(3), Y(top), X(5), Y(top + 2), 1.2))
        parts.append(line(X(5), Y(top), X(3), Y(top + 2), 1.2))
    # 兵炮位
    for r in (3, 6):
        for c in (1, 7):
            parts.append(f'<circle cx="{X(c)}" cy="{Y(r)}" r="3.4" fill="#5b3a1a"/>')
    for r in (4, 5):
        for c in (0, 2, 4, 6, 8):
            parts.append(f'<circle cx="{X(c)}" cy="{Y(r)}" r="3.4" fill="#5b3a1a"/>')
    # 楚河漢界
    parts.append(
        f'<text x="{X(1.7)}" y="{Y(4.5)}" text-anchor="end" dominant-baseline="central" '
        f'font-size="21" fill="#4a2f14" stroke="#a8793c" stroke-width="0.6" '
        f'paint-order="stroke" letter-spacing="8" '
        f'font-family="KaiTi, STKaiti, serif">楚　河</text>')
    parts.append(
        f'<text x="{X(7.3)}" y="{Y(4.5)}" text-anchor="start" dominant-baseline="central" '
        f'font-size="21" fill="#4a2f14" stroke="#a8793c" stroke-width="0.6" '
        f'paint-order="stroke" letter-spacing="8" '
        f'font-family="KaiTi, STKaiti, serif">漢　界</text>')
    parts.append("</svg>")
    return "\n".join(parts)


def main():
    os.makedirs(PIECES_DIR, exist_ok=True)
    with open(os.path.join(ASSETS, "board.svg"), "w", encoding="utf-8") as f:
        f.write(board_svg())
    for p, ch in NAMES.items():
        with open(os.path.join(PIECES_DIR, file_name(p)), "w", encoding="utf-8") as f:
            f.write(piece_svg(p))
    print("generated board.svg + %d piece svgs in %s" % (len(NAMES), ASSETS))


if __name__ == "__main__":
    main()
