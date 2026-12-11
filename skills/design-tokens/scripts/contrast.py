#!/usr/bin/env python3
"""contrast.py — トークンの組（文字と地・部品と地）の明るさの比を、WCAG 2.2 の定義どおりに計算して止める。

なぜ在るか:
  トークンの usage に「bg と surface の上で 3:1 以上」「4.5:1 以上」と書いても、生成器も CI も比を
  計算していなければ、それは文章の約束にすぎない（値を 1 つ変えると黙って割れる）。
  ここでは tokens.json の `contrast` に**機械可読の組**（fg・bg・最小の比）を書き、1 組ずつ計算する。

計算（https://www.w3.org/TR/WCAG22/#dfn-contrast-ratio）:
  相対輝度 L = 0.2126 R + 0.7152 G + 0.0722 B（sRGB を線形に戻した値・境目 0.04045）
  比 = (明るい方の L + 0.05) / (暗い方の L + 0.05)
  値は #RRGGBB だけを受ける。読めない値は直さずに止める（黙って黒にしない）。

使い方:
  python3 contrast.py --tokens design/tokens.json          # 組を全部測る
  python3 contrast.py --tokens design/tokens.json --json
  python3 contrast.py --self-test

tokens.json の組の書き方（tokens.schema.json の `contrast`）:
  "contrast": [
    {"fg": "muted", "bg": ["bg", "surface"], "min": 4.5, "why": "副文字"},
    {"fg": "strong-line", "bg": "bg", "min": 3, "why": "部品の線（1.4.11）"}
  ]
  fg / bg はトークンの名前（color.tokens[].name）。bg は 1 つでも配列でもよい。

exit 0 = 全組が最小の比以上 / 1 = 足りない組がある / 3 = 測れない（組が 0 件・名前が無い・値が読めない）
組が 0 件を合格にしない（測っていないのに通る検査にしない）。
"""
import argparse
import copy
import json
import re
import sys
import tempfile
from pathlib import Path

HEX = re.compile(r"^#[0-9A-Fa-f]{6}$")


class ContrastError(Exception):
    pass


def parse_hex(v):
    if not isinstance(v, str) or not HEX.match(v):
        raise ContrastError(f"色は #RRGGBB の形で（今の値 {v!r}）")
    n = int(v[1:], 16)
    return (n >> 16) & 0xFF, (n >> 8) & 0xFF, n & 0xFF


def _lin(c):
    s = c / 255
    return s / 12.92 if s <= 0.04045 else ((s + 0.055) / 1.055) ** 2.4


def luminance(hexv):
    r, g, b = parse_hex(hexv)
    return 0.2126 * _lin(r) + 0.7152 * _lin(g) + 0.0722 * _lin(b)


def ratio(a, b):
    la, lb = luminance(a), luminance(b)
    hi, lo = max(la, lb), min(la, lb)
    return (hi + 0.05) / (lo + 0.05)


def load_pairs(tokens_path):
    try:
        t = json.loads(Path(tokens_path).read_text(encoding="utf-8"))
    except (OSError, ValueError) as e:
        raise ContrastError(f"tokens.json が読めない: {e}")
    try:
        colors = {c["name"]: c["value"] for c in t["color"]["tokens"]}
    except (KeyError, TypeError) as e:
        raise ContrastError(f"color.tokens の形が違う: {e!r}")
    pairs = t.get("contrast")
    if not isinstance(pairs, list) or not pairs:
        raise ContrastError("contrast の組が 0 件 — 何も測っていない（usage の文章ではなく組を書く）")
    out = []
    for i, p in enumerate(pairs):
        if not isinstance(p, dict):
            raise ContrastError(f"contrast[{i}] は object")
        fg, bgs, mn = p.get("fg"), p.get("bg"), p.get("min")
        if isinstance(bgs, str):
            bgs = [bgs]
        if not isinstance(bgs, list) or not bgs:
            raise ContrastError(f"contrast[{i}].bg が空")
        if isinstance(mn, bool) or not isinstance(mn, (int, float)) or not 1 <= mn <= 21:
            raise ContrastError(f"contrast[{i}].min は 1〜21 の数（今の値 {mn!r}）")
        for name in [fg] + bgs:
            if name not in colors:
                raise ContrastError(f"contrast[{i}]: トークン {name!r} が color.tokens に無い")
        for bg in bgs:
            out.append((fg, bg, float(mn), colors[fg], colors[bg], p.get("why", "")))
    return out


def run(tokens_path, as_json=False):
    pairs = load_pairs(tokens_path)
    rows = []
    for fg, bg, mn, fv, bv, why in pairs:
        r = ratio(fv, bv)
        # 表示の丸め（2 桁）で合否を変えない: 計算した値そのもので比べる
        rows.append({"fg": fg, "bg": bg, "min": mn, "ratio": round(r, 2), "ok": r >= mn, "why": why})
    bad = [r for r in rows if not r["ok"]]
    if as_json:
        print(json.dumps({"pairs": len(rows), "fail": len(bad), "rows": rows}, ensure_ascii=False))
    else:
        for r in rows:
            mark = "✅" if r["ok"] else "❌"
            print(f"  {mark} {r['fg']} / {r['bg']}: {r['ratio']}:1（最小 {r['min']:g}:1）{('・' + r['why']) if r['why'] else ''}")
        print(f"contrast: {len(rows)} 組のうち足りない組 {len(bad)}")
        if bad:
            print("直し方: 値は tokens.json の色で変える（生成物を手で直さない）。組の min を下げて通さない", file=sys.stderr)
    return 1 if bad else 0


def self_test():
    results = []

    def case(label, want, fn):
        try:
            got = fn()
        except ContrastError:
            got = 3
        results.append((label, want, got))

    # WCAG の定義の確かめ（知られた値）
    results.append(("黒と白は 21:1", True, abs(ratio("#000000", "#FFFFFF") - 21) < 1e-9))
    results.append(("#777777 と白は 4.48:1（4.5 に届かない）", True, abs(ratio("#777777", "#ffffff") - 4.478) < 0.01))
    results.append(("同じ色は 1:1", True, abs(ratio("#273E6A", "#273e6a") - 1) < 1e-9))

    base = {
        "color": {"themes": [{"id": "light"}], "tokens": [
            {"name": "bg", "value": "#FFFFFF"}, {"name": "ink", "value": "#1B1A18"},
            {"name": "muted", "value": "#56524C"}, {"name": "line", "value": "#86817A"},
        ]},
        "contrast": [
            {"fg": "ink", "bg": "bg", "min": 4.5}, {"fg": "muted", "bg": ["bg"], "min": 4.5},
            {"fg": "line", "bg": "bg", "min": 3},
        ],
    }
    with tempfile.TemporaryDirectory() as d:
        p = Path(d) / "tokens.json"

        def put(fn=None, raw=None):
            if raw is not None:
                p.write_text(raw, encoding="utf-8")
                return
            o = copy.deepcopy(base)
            if fn:
                fn(o)
            p.write_text(json.dumps(o), encoding="utf-8")

        def quiet():
            import io
            import contextlib
            with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
                return run(p)

        put()
        case("pass: 組が全部足りる", 0, quiet)
        put(lambda o: o["color"]["tokens"][2].__setitem__("value", "#9A958E"))
        case("block: 副文字を薄くすると 4.5 を割る", 1, quiet)
        put(lambda o: o["color"]["tokens"][2].__setitem__("value", "#56524C"))
        case("案内どおり tokens.json の色を直すと通る", 0, quiet)
        put(lambda o: o.__setitem__("contrast", []))
        case("組が 0 件は不明（合格にしない）", 3, quiet)
        put(lambda o: o.pop("contrast"))
        case("contrast が無いのも不明", 3, quiet)
        put(lambda o: o["contrast"].append({"fg": "accent", "bg": "bg", "min": 4.5}))
        case("無い名前は止める", 3, quiet)
        put(lambda o: o["color"]["tokens"][0].__setitem__("value", "white"))
        case("色の名前（white）は直さず止める", 3, quiet)
        put(lambda o: o["contrast"][0].__setitem__("min", True))
        case("min に true は止める", 3, quiet)
        put(raw="{")
        case("壊れた JSON は止める", 3, quiet)

    example = Path(__file__).resolve().parent.parent / "examples" / "tokens.json"
    if example.is_file():
        import io
        import contextlib
        with contextlib.redirect_stdout(io.StringIO()):
            try:
                got = run(example)
            except ContrastError:
                got = 3
        results.append(("同梱の見本（examples/tokens.json）の組は全部足りる", 0, got))
    else:
        results.append(("同梱の見本が在る", True, False))

    fails = [r for r in results if r[1] != r[2]]
    for label, want, got in results:
        print(f"{'✓' if want == got else '❌'} {label}: 期待 {want}・結果 {got}", file=sys.stderr)
    print(f"contrast --self-test: {len(results)} 件のうち不一致 {len(fails)} 件")
    return 1 if fails else 0


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--tokens")
    ap.add_argument("--json", action="store_true")
    ap.add_argument("--self-test", action="store_true")
    a = ap.parse_args()
    if a.self_test:
        return self_test()
    if not a.tokens:
        ap.error("--tokens が要る")
    try:
        return run(a.tokens, a.json)
    except ContrastError as e:
        print(f"❗ contrast: {e}", file=sys.stderr)
        return 3


if __name__ == "__main__":
    sys.exit(main())
