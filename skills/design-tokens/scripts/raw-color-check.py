#!/usr/bin/env python3
"""raw-color-check.py — 色を正本の 1 か所（tokens.json と、そこから作った生成物）にしか書かせない。

なぜ在るか:
  開発標準は「同じ色を 2 か所に手で書かない」「生の色を部品に書かない」と決めているが、
  決まりの文章だけでは、部品に #273E6A を直に書いても誰も止めない。正本を直しても写しが古いまま残り、
  見た目が静かにずれる。ここでは**トークンの値と同じ 16 進**（既定）か**どの 16 進も**（--any-hex）を、
  正本と生成物の外から探して止める。

使い方:
  python3 raw-color-check.py --tokens design/tokens.json --scan web/src --scan ios/App \\
      --allow web/styles/app-tokens.css --allow ios/App/Design/AppTokens.swift
  python3 raw-color-check.py ... --any-hex      # トークン以外の 16 進も止める（パレットの外の色）
  python3 raw-color-check.py --self-test

  --scan  は走査するファイルかディレクトリ（複数可）。拡張子 --ext（既定: css scss ts tsx js jsx swift kt html vue svelte）
  --allow は書いてよいファイル（生成物・正本）。tokens.json 自身は常に許す
  #RGB の短い形も #RRGGBB に広げて比べる。大文字と小文字は区別しない

直し方: 部品では生成物の名前（CSS の var(--tk-…)・Swift / Kotlin の型の定数）を使う。
        新しい色が要るなら tokens.json に足して作り直す（生成物を手で直さない）。

exit 0 = 外に書かれた色 0 / 1 = 外に書かれた色がある / 3 = 測れない（走査 0 ファイル・tokens が読めない・色 0 件）
走査 0 ファイルを合格にしない。
"""
import argparse
import io
import contextlib
import json
import os
import re
import sys
import tempfile
from pathlib import Path

DEFAULT_EXT = ("css", "scss", "ts", "tsx", "js", "jsx", "mjs", "swift", "kt", "html", "vue", "svelte")
HEXLIT = re.compile(r"(?<![0-9A-Za-z_&])#(?:[0-9A-Fa-f]{6}|[0-9A-Fa-f]{3})(?![0-9A-Za-z_-])")
SKIP_DIRS = {".git", "node_modules", "__pycache__", "dist", "build", ".next"}


class CheckError(Exception):
    pass


def norm(h):
    h = h.lower()
    if len(h) == 4:
        h = "#" + "".join(c * 2 for c in h[1:])
    return h


def token_colors(path):
    try:
        t = json.loads(Path(path).read_text(encoding="utf-8"))
        vals = {}
        for c in t["color"]["tokens"]:
            vals.setdefault(norm(c["value"]), []).append(c["name"])
    except (OSError, ValueError, KeyError, TypeError) as e:
        raise CheckError(f"tokens.json が読めない: {e!r}")
    if not vals:
        raise CheckError("tokens.json の色が 0 件")
    return vals


def files_under(scan, exts):
    for s in scan:
        p = Path(s)
        if p.is_file():
            yield p
        elif p.is_dir():
            for root, dirs, files in os.walk(p):
                dirs[:] = [d for d in dirs if d not in SKIP_DIRS]
                for f in sorted(files):
                    if f.rsplit(".", 1)[-1] in exts:
                        yield Path(root) / f


def run(tokens, scan, allow, any_hex=False, exts=DEFAULT_EXT, as_json=False):
    colors = token_colors(tokens)
    allowed = {Path(a).resolve() for a in allow} | {Path(tokens).resolve()}
    scanned, skipped, unreadable, hits = 0, 0, 0, []
    for f in files_under(scan, exts):
        if f.resolve() in allowed:
            skipped += 1
            continue
        try:
            text = f.read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError):
            unreadable += 1
            continue
        scanned += 1
        for n, line in enumerate(text.splitlines(), 1):
            for m in HEXLIT.finditer(line):
                h = norm(m.group(0))
                if h in colors:
                    hits.append({"file": str(f), "line": n, "hex": m.group(0), "token": colors[h]})
                elif any_hex:
                    hits.append({"file": str(f), "line": n, "hex": m.group(0), "token": None})
    if scanned == 0:
        raise CheckError(f"走査 0 ファイル（許したファイル {skipped}・読めない {unreadable}）— 何も測っていない")
    if as_json:
        print(json.dumps({"scanned": scanned, "allowed": skipped, "unreadable": unreadable, "hits": hits},
                         ensure_ascii=False))
    else:
        for h in hits:
            who = f"トークン {'・'.join(h['token'])} と同じ値" if h["token"] else "トークンに無い色"
            print(f"  ❌ {h['file']}:{h['line']}: {h['hex']}（{who}）")
        print(f"raw-color-check: 走査 {scanned} ファイル（許した {skipped}・読めない {unreadable}）のうち"
              f" 生の色 {len(hits)} 件")
        if hits:
            print("直し方: 部品では生成物の名前（var(--tk-…)・型の定数）を使う。新しい色は tokens.json に足して作り直す",
                  file=sys.stderr)
    if unreadable:
        print(f"❓ 読めないファイル {unreadable} 件は 0 件と数えていない", file=sys.stderr)
    return 1 if hits else 0


def self_test():
    results = []

    def case(label, want, fn):
        try:
            with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
                got = fn()
        except CheckError:
            got = 3
        results.append((label, want, got))

    with tempfile.TemporaryDirectory() as d:
        d = Path(d)
        tok = d / "tokens.json"
        tok.write_text(json.dumps({"color": {"tokens": [
            {"name": "accent", "value": "#273E6A"}, {"name": "bg", "value": "#FFFFFF"}]}}), encoding="utf-8")
        src = d / "src"
        src.mkdir()
        gen = d / "gen.css"
        gen.write_text(":root { --tk-accent: #273E6A; --tk-bg: #FFFFFF; }\n", encoding="utf-8")
        btn = src / "Button.css"

        btn.write_text(".btn { color: var(--tk-accent); }\n", encoding="utf-8")
        case("pass: 部品は var(--tk-…) だけ", 0, lambda: run(tok, [src, gen], [gen]))
        btn.write_text(".btn { color: #273e6a; }\n", encoding="utf-8")
        case("block: 部品にトークンと同じ 16 進（小文字でも）", 1, lambda: run(tok, [src, gen], [gen]))
        btn.write_text(".btn { background: #fff; }\n", encoding="utf-8")
        case("block: #RGB の短い形も広げて比べる", 1, lambda: run(tok, [src, gen], [gen]))
        btn.write_text(".btn { color: var(--tk-accent); }\n", encoding="utf-8")
        case("案内どおり var(--tk-…) に直すと通る", 0, lambda: run(tok, [src, gen], [gen]))
        case("生成物を許さないと生成物の色で赤", 1, lambda: run(tok, [src, gen], []))
        btn.write_text(".btn { color: #123456; }\n", encoding="utf-8")
        case("トークンに無い色は既定では見ない", 0, lambda: run(tok, [src], []))
        case("--any-hex ではトークンに無い色も止める", 1, lambda: run(tok, [src], [], any_hex=True))
        btn.write_text("/* issue#123abc・a#fff-x・&#123; は色ではない */ .x{}\n", encoding="utf-8")
        case("語の途中の #・数値の文字参照は色と読まない", 0, lambda: run(tok, [src], [], any_hex=True))
        empty = d / "empty"
        empty.mkdir()
        case("走査 0 ファイルは不明（合格にしない）", 3, lambda: run(tok, [empty], []))
        case("走査の対象が全部許したファイルでも不明", 3, lambda: run(tok, [gen], [gen]))
        bad = d / "bad.json"
        bad.write_text("{", encoding="utf-8")
        case("tokens.json が壊れていれば止める", 3, lambda: run(bad, [src], []))

    fails = [r for r in results if r[1] != r[2]]
    for label, want, got in results:
        print(f"{'✓' if want == got else '❌'} {label}: 期待 {want}・結果 {got}", file=sys.stderr)
    print(f"raw-color-check --self-test: {len(results)} 件のうち不一致 {len(fails)} 件")
    return 1 if fails else 0


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--tokens")
    ap.add_argument("--scan", action="append", default=[])
    ap.add_argument("--allow", action="append", default=[])
    ap.add_argument("--ext", help="走査する拡張子（カンマ区切り）")
    ap.add_argument("--any-hex", action="store_true")
    ap.add_argument("--json", action="store_true")
    ap.add_argument("--self-test", action="store_true")
    a = ap.parse_args()
    if a.self_test:
        return self_test()
    if not a.tokens or not a.scan:
        ap.error("--tokens と --scan が要る")
    exts = tuple(x.strip().lstrip(".") for x in a.ext.split(",")) if a.ext else DEFAULT_EXT
    try:
        return run(a.tokens, a.scan, a.allow, a.any_hex, exts, a.json)
    except CheckError as e:
        print(f"❗ raw-color-check: {e}", file=sys.stderr)
        return 3


if __name__ == "__main__":
    sys.exit(main())
