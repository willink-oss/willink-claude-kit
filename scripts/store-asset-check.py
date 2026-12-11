#!/usr/bin/env python3
"""store-asset-check.py — ストアに出す画像（アプリアイコン・店頭画像）を実ファイルで検品する（開発標準 §17）

「アイコンを差し替えました」「スクショを作りました」を自己申告で済ませない（原則 P1）。
画像生成（LLM）や書き出しツールのプレビューではなく、**保存された PNG の中身**を読む。
依存は標準ライブラリだけ（PNG を自前で decode する・Pillow を要求しない）。

usage:
  store-asset-check.py icon <AppIcon.png> [--json]
  store-asset-check.py screenshot <shot.png> [<shot.png> ...] [--json]
  store-asset-check.py --self-test

icon の検査（App Store の 1024 アイコン）:
  - PNG / 1024 × 1024 / 8bit / インターレースなし
  - **アルファチャンネルを持たない**（color type 2 = RGB。RGBA は不透明でも ASC が拒む）
  - **角丸・枠を描き込んでいない**（OS がマスクする。4 隅が同じ色で、内側と大きく違えば描き込みと判定）
screenshot の検査（店頭画像）:
  - PNG / アルファなし / 寸法が ASC の受け付けるサイズのどれか（縦・横）
  - 「素のキャプチャか、マーケティング画像か」は機械で判定しない（§17 のチェックリストで人が見る）

exit: 0 = すべて合格 / 1 = 不合格あり / 2 = 測れない（ファイルが無い・PNG でない・decode できない）
"""

from __future__ import annotations

import json
import os
import struct
import sys
import tempfile
import zlib

ICON_SIZE = (1024, 1024)
# ASC が受け付ける店頭画像の寸法（縦向き。横向きは入れ替えて許す）
SCREENSHOT_SIZES = {
    (1320, 2868): 'iPhone 6.9"',
    (1290, 2796): 'iPhone 6.9" (旧)',
    (1284, 2778): 'iPhone 6.5"',
    (1242, 2688): 'iPhone 6.5" (旧)',
    (2064, 2752): 'iPad 13"',
    (2048, 2732): 'iPad 12.9"',
}
# 角の描き込み判定: 4 隅の色差がこの値以下で揃い、かつ内側（辺の 6%）との差がこの値を超えたら描き込み
CORNER_UNIFORM = 12
CORNER_CONTRAST = 60

PNG_SIG = b"\x89PNG\r\n\x1a\n"


class Unmeasurable(Exception):
    """測れない（0 件・合格と言わない）"""


def read_png(path: str) -> dict:
    try:
        with open(path, "rb") as f:
            data = f.read()
    except OSError as e:
        raise Unmeasurable(f"読めない: {e}")
    if data[:8] != PNG_SIG:
        raise Unmeasurable("PNG ではない（マジックバイト不一致）")
    pos, ihdr, idat = 8, None, []
    while pos + 8 <= len(data):
        length, ctype = struct.unpack(">I4s", data[pos:pos + 8])
        body = data[pos + 8:pos + 8 + length]
        if ctype == b"IHDR":
            w, h, depth, color, _comp, _filt, interlace = struct.unpack(">IIBBBBB", body)
            ihdr = {"width": w, "height": h, "depth": depth, "color": color, "interlace": interlace}
        elif ctype == b"IDAT":
            idat.append(body)
        elif ctype == b"IEND":
            break
        pos += 12 + length
    if ihdr is None:
        raise Unmeasurable("IHDR が無い")
    ihdr["idat"] = b"".join(idat)
    return ihdr


def decode_rows(png: dict) -> list[bytes]:
    """8bit RGB / RGBA・非インターレースだけ decode する（それ以外は Unmeasurable）"""
    bpp = {2: 3, 6: 4}.get(png["color"])
    if png["depth"] != 8 or bpp is None or png["interlace"] != 0:
        raise Unmeasurable(f"decode 対象外（depth={png['depth']} color={png['color']} interlace={png['interlace']}）")
    try:
        raw = zlib.decompress(png["idat"])
    except zlib.error as e:
        raise Unmeasurable(f"IDAT を展開できない: {e}")
    w, h = png["width"], png["height"]
    stride = w * bpp
    if len(raw) < h * (stride + 1):
        raise Unmeasurable("IDAT が短い（切れている）")
    rows, prev = [], bytearray(stride)
    for y in range(h):
        off = y * (stride + 1)
        ftype, line = raw[off], bytearray(raw[off + 1:off + 1 + stride])
        for i in range(stride):
            a = line[i - bpp] if i >= bpp else 0
            b = prev[i]
            c = prev[i - bpp] if i >= bpp else 0
            if ftype == 1:
                line[i] = (line[i] + a) & 0xFF
            elif ftype == 2:
                line[i] = (line[i] + b) & 0xFF
            elif ftype == 3:
                line[i] = (line[i] + ((a + b) >> 1)) & 0xFF
            elif ftype == 4:
                p = a + b - c
                pa, pb, pc = abs(p - a), abs(p - b), abs(p - c)
                pred = a if pa <= pb and pa <= pc else (b if pb <= pc else c)
                line[i] = (line[i] + pred) & 0xFF
            elif ftype != 0:
                raise Unmeasurable(f"未知の filter {ftype}")
        rows.append(bytes(line))
        prev = line
    return rows


def pixel(rows: list[bytes], bpp: int, x: int, y: int) -> tuple[int, int, int]:
    r = rows[y]
    return r[x * bpp], r[x * bpp + 1], r[x * bpp + 2]


def dist(p: tuple[int, int, int], q: tuple[int, int, int]) -> int:
    return max(abs(p[i] - q[i]) for i in range(3))


def check_icon(path: str) -> dict:
    png = read_png(path)
    problems = []
    if (png["width"], png["height"]) != ICON_SIZE:
        problems.append(f"寸法 {png['width']}×{png['height']} ≠ 1024×1024")
    if png["depth"] != 8:
        problems.append(f"bit depth {png['depth']} ≠ 8")
    if png["color"] != 2:
        problems.append("アルファチャンネルを持つ（RGBA）。不透明でも ASC が拒む → RGB で書き出す" if png["color"] == 6
                        else f"color type {png['color']}（RGB = 2 のみ可）")
    if png["interlace"]:
        problems.append("インターレースあり")
    corners = None
    if png["depth"] == 8 and png["color"] in (2, 6) and not png["interlace"]:
        rows = decode_rows(png)
        bpp = 3 if png["color"] == 2 else 4
        w, h = png["width"], png["height"]
        k = max(2, int(min(w, h) * 0.06))
        pts = [(0, 0), (w - 1, 0), (0, h - 1), (w - 1, h - 1)]
        inner = [(k, k), (w - 1 - k, k), (k, h - 1 - k), (w - 1 - k, h - 1 - k)]
        cs = [pixel(rows, bpp, x, y) for x, y in pts]
        ins = [pixel(rows, bpp, x, y) for x, y in inner]
        uniform = max(dist(cs[0], c) for c in cs) <= CORNER_UNIFORM
        contrast = min(dist(c, i) for c, i in zip(cs, ins))
        corners = {"corners": cs, "inner": ins, "uniform": uniform, "contrast": contrast}
        if uniform and contrast > CORNER_CONTRAST:
            problems.append("4 隅が同じ色で内側と大きく違う = 角丸か枠を描き込んでいる（OS がマスクするのでフルブリードで描く）")
        if png["color"] == 6:
            alphas = [rows[y][x * 4 + 3] for x, y in pts]
            if min(alphas) < 255:
                problems.append("隅が透過している（角丸を透過で抜いている）")
    return {"file": path, "kind": "icon", "ok": not problems, "problems": problems,
            "size": [png["width"], png["height"]], "color_type": png["color"], "corners": corners}


def check_screenshot(path: str) -> dict:
    png = read_png(path)
    problems = []
    size = (png["width"], png["height"])
    label = SCREENSHOT_SIZES.get(size) or SCREENSHOT_SIZES.get((size[1], size[0]))
    if label is None:
        problems.append(f"寸法 {size[0]}×{size[1]} は ASC の受け付けるサイズに無い")
    if png["color"] == 6:
        problems.append("アルファチャンネルを持つ（RGB で書き出す）")
    return {"file": path, "kind": "screenshot", "ok": not problems, "problems": problems,
            "size": list(size), "device": label}


# ---------------------------------------------------------------- self-test


def write_png(path: str, w: int, h: int, color: int, fill) -> None:
    """fill(x, y) -> (r, g, b[, a])。filter 0 と 1 を交互に使う（decode の分岐も通す）"""
    bpp = 3 if color == 2 else 4
    raw = bytearray()
    for y in range(h):
        line = bytearray()
        for x in range(w):
            line.extend(fill(x, y)[:bpp])
        if y % 2:
            raw.append(1)
            sub = bytearray(line)
            for i in range(len(line) - 1, bpp - 1, -1):
                sub[i] = (line[i] - line[i - bpp]) & 0xFF
            raw.extend(sub)
        else:
            raw.append(0)
            raw.extend(line)

    def chunk(t: bytes, body: bytes) -> bytes:
        return struct.pack(">I", len(body)) + t + body + struct.pack(">I", zlib.crc32(t + body) & 0xFFFFFFFF)

    ihdr = struct.pack(">IIBBBBB", w, h, 8, color, 0, 0, 0)
    with open(path, "wb") as f:
        f.write(PNG_SIG + chunk(b"IHDR", ihdr) + chunk(b"IDAT", zlib.compress(bytes(raw))) + chunk(b"IEND", b""))


def self_test() -> int:
    ok = True
    brand = (217, 96, 58)

    def gradient(x, y):
        return (min(255, brand[0] + (x + y) // 64), brand[1] + (x + y) // 80, brand[2], 255)

    def rounded(x, y):
        r = 180
        if (x < r or x > 1023 - r) and (y < r or y > 1023 - r):
            cx = r if x < r else 1023 - r  # いちばん近い角の円だけを見る
            cy = r if y < r else 1023 - r
            if (x - cx) ** 2 + (y - cy) ** 2 > r * r:
                return (255, 255, 255, 255)
        return gradient(x, y)

    def transparent_corner(x, y):
        c = rounded(x, y)
        return (0, 0, 0, 0) if c[:3] == (255, 255, 255) else c

    cases = [
        # (名前, 種別, w, h, color, fill, 期待 ok)
        ("フルブリード RGB 1024 → 合格", "icon", 1024, 1024, 2, gradient, True),
        ("RGBA（不透明でも）→ 不合格", "icon", 1024, 1024, 6, gradient, False),
        ("角丸を白で描き込み → 不合格", "icon", 1024, 1024, 2, rounded, False),
        ("角丸を透過で抜いた RGBA → 不合格", "icon", 1024, 1024, 6, transparent_corner, False),
        ("512 → 不合格", "icon", 512, 512, 2, gradient, False),
        ("iPhone 6.9 縦 RGB → 合格", "screenshot", 1320, 2868, 2, gradient, True),
        ("iPad 13 横 RGB → 合格", "screenshot", 2752, 2064, 2, gradient, True),
        ("寸法違い → 不合格", "screenshot", 1179, 2556, 2, gradient, False),
    ]
    with tempfile.TemporaryDirectory() as td:
        for i, (name, kind, w, h, color, fill, want) in enumerate(cases):
            p = os.path.join(td, f"{i}.png")
            write_png(p, w, h, color, fill)
            got = (check_icon if kind == "icon" else check_screenshot)(p)
            mark = "✅" if got["ok"] == want else "❌"
            ok &= got["ok"] == want
            print(f"  {mark} {name}" + ("" if got["ok"] == want else f"  ← {got['problems']}"))
        # 測れない側: PNG でないものは Unmeasurable（合格と言わない）
        bad = os.path.join(td, "not.png")
        with open(bad, "wb") as f:
            f.write(b"GIF89a")
        try:
            check_icon(bad)
            print("  ❌ PNG でないものが測れてしまった")
            ok = False
        except Unmeasurable:
            print("  ✅ PNG でない → 測れない（exit 2 側）")
    print(f"store-asset-check self-test: {'PASS' if ok else 'FAIL'} ({len(cases) + 1} cases)")
    return 0 if ok else 1


def main(argv: list[str]) -> int:
    if "--self-test" in argv:
        return self_test()
    as_json = "--json" in argv
    args = [a for a in argv if a != "--json"]
    if len(args) < 2 or args[0] not in ("icon", "screenshot"):
        print(__doc__.strip().split("\n\n")[1], file=sys.stderr)
        return 2
    kind, files = args[0], args[1:]
    results, unmeasurable = [], []
    for f in files:
        try:
            results.append(check_icon(f) if kind == "icon" else check_screenshot(f))
        except Unmeasurable as e:
            unmeasurable.append({"file": f, "reason": str(e)})
    failed = [r for r in results if not r["ok"]]
    if as_json:
        print(json.dumps({"kind": kind, "files": len(files), "failed": len(failed), "unmeasurable": unmeasurable,
                          "results": results}, ensure_ascii=False, indent=2))
    else:
        for r in results:
            print(f"{'✅' if r['ok'] else '❌'} {r['file']} {r['size'][0]}×{r['size'][1]}"
                  + (f" {r.get('device')}" if r.get("device") else "")
                  + "".join(f"\n    - {p}" for p in r["problems"]))
        for u in unmeasurable:
            print(f"❓ {u['file']}: 測れない — {u['reason']}")
        print(f"store-asset-check: {kind} {len(files)} 件 / 不合格 {len(failed)} / 測れない {len(unmeasurable)}")
    if unmeasurable:
        return 2
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
