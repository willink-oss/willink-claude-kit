#!/usr/bin/env python3
"""render-gate.py — 描いた後に測った値（Chrome / Playwright の測定 JSON）を基準と照らし、1 つでも落ちたら exit 1。

なぜ在るか:
  静的な a11y 検査（名前・役割・状態）と、トークンの値の計算では見つからない誤りがある:
    - CSS の優先順位で負けて、主のボタンの白い字が濃い地に濃い字（1.49:1）になった（値の計算では通る）
    - フォーカスの面積の測定は通ったのに、線が字にかかっていた
    - 避けたい他社の色に近い・成功の緑と主の色が近い・タッチの端末でホバーが出る・数字の幅がそろわない
  これらは**描いた後**に測るしかない。測る道具（references/measure.mjs など）と判定を分け、判定はここで
  決定論にする（測定 JSON を保存すれば、同じ判定を誰でも再現できる）。

判定（config で基準を差し替える・references/config.example.json）:
  contrast  描いた後の色（getComputedStyle）の比。text は 4.5・ui は 3（WCAG 2.2 の式）
  avoid     ブランドの色と、避けたい参照の色の CIEDE2000（濃い色 12・明るい色 6 以上）。参照の色は
            verified（公式の配布物で確かめた値）か否かを書き、確かめていない値で落ちたら ❓ を添える
  states    主の色と状態の色（成功・注意・誤り）の ΔE00 と色相の差（12・30° 以上）
  focus     キーボードで移った前後で比 3 以上で変わった画素の面積が、2px の外周の面積以上（2.4.13 の考え方）
  overlap   線と字の画素の重なり 0
  hover     タッチの端末（hover: none）でホバーの変化 0 画素
  overflow  要素の右端が画面の幅を超えない
  tnum      数字の書体で 0〜9 の字幅の差 0（tabular-nums が効く）

使い方:
  python3 render-gate.py --config gate.json --measure measure.json [--json]
  python3 render-gate.py --self-test

exit 0 = 全部通る / 1 = 落ちた項目がある / 3 = 測れない（config の require にある項目の測定が無い・空・色が読めない）
測っていない項目を合格にしない。
"""
import argparse
import contextlib
import io
import json
import math
import re
import sys
import tempfile
from pathlib import Path

RGB = re.compile(r"^rgba?\(\s*(\d+(?:\.\d+)?)[,\s]+(\d+(?:\.\d+)?)[,\s]+(\d+(?:\.\d+)?)(?:\s*[,/]\s*([\d.]+%?))?\s*\)$")
HEX = re.compile(r"^#[0-9A-Fa-f]{6}$")
SECTIONS = ("contrast", "avoid", "states", "focus", "overlap", "hover", "overflow", "tnum")


class GateError(Exception):
    pass


def parse_color(v):
    if isinstance(v, str) and HEX.match(v):
        n = int(v[1:], 16)
        return (n >> 16) & 255, (n >> 8) & 255, n & 255
    m = RGB.match(v.strip()) if isinstance(v, str) else None
    if not m:
        raise GateError(f"色として読めない: {v!r}（#RRGGBB か rgb()）")
    if m.group(4) not in (None, "1", "100%"):
        raise GateError(f"半透明の色は重ねた後の色で測る: {v!r}")
    return tuple(int(round(float(m.group(i)))) for i in (1, 2, 3))


def _lin(c):
    s = c / 255
    return s / 12.92 if s <= 0.04045 else ((s + 0.055) / 1.055) ** 2.4


def luminance(rgb):
    r, g, b = (_lin(c) for c in rgb)
    return 0.2126 * r + 0.7152 * g + 0.0722 * b


def contrast(a, b):
    la, lb = luminance(a), luminance(b)
    return (max(la, lb) + 0.05) / (min(la, lb) + 0.05)


def to_lab(rgb):
    r, g, b = (_lin(c) for c in rgb)
    x = (0.4124564 * r + 0.3575761 * g + 0.1804375 * b) / 0.95047
    y = (0.2126729 * r + 0.7151522 * g + 0.0721750 * b) / 1.0
    z = (0.0193339 * r + 0.1191920 * g + 0.9503041 * b) / 1.08883

    def f(t):
        return t ** (1 / 3) if t > 216 / 24389 else (24389 / 27 * t + 16) / 116

    fx, fy, fz = f(x), f(y), f(z)
    return 116 * fy - 16, 500 * (fx - fy), 200 * (fy - fz)


def ciede2000(lab1, lab2):
    """Sharma・Wu・Dalal（2005）の式どおり（kL = kC = kH = 1）。"""
    L1, a1, b1 = lab1
    L2, a2, b2 = lab2
    C1, C2 = math.hypot(a1, b1), math.hypot(a2, b2)
    Cb = (C1 + C2) / 2
    G = 0.5 * (1 - math.sqrt(Cb ** 7 / (Cb ** 7 + 25 ** 7)))
    a1p, a2p = (1 + G) * a1, (1 + G) * a2
    C1p, C2p = math.hypot(a1p, b1), math.hypot(a2p, b2)
    h1p = math.degrees(math.atan2(b1, a1p)) % 360 if C1p else 0.0
    h2p = math.degrees(math.atan2(b2, a2p)) % 360 if C2p else 0.0
    dLp = L2 - L1
    dCp = C2p - C1p
    if C1p * C2p == 0:
        dhp = 0.0
    elif abs(h2p - h1p) <= 180:
        dhp = h2p - h1p
    elif h2p - h1p > 180:
        dhp = h2p - h1p - 360
    else:
        dhp = h2p - h1p + 360
    dHp = 2 * math.sqrt(C1p * C2p) * math.sin(math.radians(dhp / 2))
    Lbp = (L1 + L2) / 2
    Cbp = (C1p + C2p) / 2
    if C1p * C2p == 0:
        hbp = h1p + h2p
    elif abs(h1p - h2p) <= 180:
        hbp = (h1p + h2p) / 2
    elif h1p + h2p < 360:
        hbp = (h1p + h2p + 360) / 2
    else:
        hbp = (h1p + h2p - 360) / 2
    T = (1 - 0.17 * math.cos(math.radians(hbp - 30)) + 0.24 * math.cos(math.radians(2 * hbp))
         + 0.32 * math.cos(math.radians(3 * hbp + 6)) - 0.20 * math.cos(math.radians(4 * hbp - 63)))
    dtheta = 30 * math.exp(-(((hbp - 275) / 25) ** 2))
    Rc = 2 * math.sqrt(Cbp ** 7 / (Cbp ** 7 + 25 ** 7))
    Sl = 1 + (0.015 * (Lbp - 50) ** 2) / math.sqrt(20 + (Lbp - 50) ** 2)
    Sc = 1 + 0.045 * Cbp
    Sh = 1 + 0.015 * Cbp * T
    Rt = -math.sin(math.radians(2 * dtheta)) * Rc
    return math.sqrt((dLp / Sl) ** 2 + (dCp / Sc) ** 2 + (dHp / Sh) ** 2 + Rt * (dCp / Sc) * (dHp / Sh))


def de00(c1, c2):
    return ciede2000(to_lab(parse_color(c1)), to_lab(parse_color(c2)))


def hue(c):
    _L, a, b = to_lab(parse_color(c))
    return math.degrees(math.atan2(b, a)) % 360


def judge(cfg, meas):
    """[(section, id, ok, detail)] と、測れなかった項目の一覧を返す。"""
    rows, missing = [], []
    require = cfg.get("require") or list(SECTIONS)
    for sec in require:
        if sec not in SECTIONS:
            raise GateError(f"require に知らない項目: {sec}")
    for sec in require:
        if sec in ("avoid", "states"):
            continue  # config だけで測れる（色の値どうし）
        if not isinstance(meas.get(sec), list) or not meas.get(sec):
            missing.append(sec)
    th = cfg.get("contrast", {"text": 4.5, "ui": 3})
    if "contrast" in require:
        for m in meas.get("contrast") or []:
            need = th.get(m.get("kind", "text"))
            if need is None:
                raise GateError(f"contrast の kind が text / ui でない: {m}")
            r = contrast(parse_color(m["fg"]), parse_color(m["bg"]))
            rows.append(("contrast", m.get("id", "?"), r >= need, f"{r:.2f}:1（最小 {need}）"))
    brand = cfg.get("brand") or {}
    if "avoid" in require:
        av = cfg.get("avoid") or {}
        refs = av.get("refs") or []
        if not refs or not (brand.get("deep") or brand.get("light")):
            missing.append("avoid")
        for kind, mn in (("deep", av.get("min_deep", 12)), ("light", av.get("min_light", 6))):
            for c in brand.get(kind) or []:
                for ref in refs:
                    d = de00(c, ref["hex"])
                    note = "" if ref.get("verified") else "・❓ 参照の値は確かめていない"
                    rows.append(("avoid", f"{c} × {ref.get('name', ref['hex'])}", d >= mn, f"ΔE00 {d:.1f}（最小 {mn}）{note}"))
    if "states" in require:
        st = cfg.get("states") or {}
        colors = st.get("colors") or {}
        if not colors or not brand.get("deep"):
            missing.append("states")
        for c in brand.get("deep") or []:
            for name, sc in colors.items():
                d = de00(c, sc)
                dh = abs(hue(c) - hue(sc))
                dh = min(dh, 360 - dh)
                ok = d >= st.get("min_de", 12) and dh >= st.get("min_hue", 30)
                rows.append(("states", f"{c} × {name}", ok, f"ΔE00 {d:.1f}・色相の差 {dh:.0f}°"))
    if "focus" in require:
        for m in meas.get("focus") or []:
            ok = m["changed_px"] >= m["perimeter_px"] and m.get("ratio", 0) >= 3
            rows.append(("focus", m.get("id", "?"), ok, f"変わった面積 {m['changed_px']}px（外周 {m['perimeter_px']}px）・比 {m.get('ratio')}"))
    if "overlap" in require:
        for m in meas.get("overlap") or []:
            rows.append(("overlap", m.get("id", "?"), m["overlap_px"] == 0, f"線と字の重なり {m['overlap_px']}px"))
    if "hover" in require:
        for m in meas.get("hover") or []:
            rows.append(("hover", m.get("id", "?"), m["touch_changed_px"] == 0, f"タッチでの変化 {m['touch_changed_px']}px"))
    if "overflow" in require:
        for m in meas.get("overflow") or []:
            rows.append(("overflow", f"{m.get('id', '?')}@{m['viewport']}", m["right"] <= m["viewport"],
                         f"右端 {m['right']}px（画面 {m['viewport']}px）"))
    if "tnum" in require:
        for m in meas.get("tnum") or []:
            w = m["digit_widths"]
            if len(w) != 10:
                raise GateError(f"tnum の digit_widths は 0〜9 の 10 個（今 {len(w)} 個）")
            spread = max(w) - min(w)
            rows.append(("tnum", m.get("font", "?"), spread == 0, f"0〜9 の字幅の差 {spread}"))
    return rows, sorted(set(missing))


def run(cfg_path, meas_path, as_json=False):
    try:
        cfg = json.loads(Path(cfg_path).read_text(encoding="utf-8"))
        meas = json.loads(Path(meas_path).read_text(encoding="utf-8"))
    except (OSError, ValueError) as e:
        raise GateError(f"config か測定が読めない: {e}")
    try:
        rows, missing = judge(cfg, meas)
    except (KeyError, TypeError) as e:
        raise GateError(f"測定の形が違う: {e!r}")
    bad = [r for r in rows if not r[2]]
    if as_json:
        print(json.dumps({"checked": len(rows), "fail": len(bad), "missing": missing,
                          "rows": [{"section": s, "id": i, "ok": o, "detail": d} for s, i, o, d in rows]},
                         ensure_ascii=False))
    else:
        for s, i, o, d in rows:
            print(f"  {'✅' if o else '❌'} [{s}] {i}: {d}")
        for s in missing:
            print(f"  ❓ [{s}] 測定が無い（測っていない項目を合格にしない）")
        print(f"render-gate: {len(rows)} 件のうち落ちた {len(bad)}・測っていない項目 {len(missing)}")
    if bad:
        return 1
    return 3 if missing else 0


def self_test():
    results = []
    # CIEDE2000 の確かめ（Sharma らの試験データの組 1 と 17）
    results.append(("ΔE00 組 1 = 2.0425", True, abs(ciede2000((50, 2.6772, -79.7751), (50, 0, -82.7485)) - 2.0425) < 1e-4))
    results.append(("ΔE00 組 17 = 27.1492", True, abs(ciede2000((50, 2.5, 0), (73, 25, -18)) - 27.1492) < 1e-4))
    results.append(("比 黒と白 = 21", True, abs(contrast((0, 0, 0), (255, 255, 255)) - 21) < 1e-9))

    cfg = {
        "require": list(SECTIONS),
        "brand": {"deep": ["#273E6A"], "light": ["#E6EAF1"]},
        "avoid": {"refs": [{"name": "避けたい青", "hex": "#0078D4", "verified": True}], "min_deep": 12, "min_light": 6},
        "states": {"colors": {"success": "#1E7F4F"}, "min_de": 12, "min_hue": 30},
    }
    good = {
        "contrast": [{"id": "btn", "fg": "rgb(255, 255, 255)", "bg": "rgb(39, 62, 106)", "kind": "text"}],
        "focus": [{"id": "btn", "changed_px": 420, "perimeter_px": 400, "ratio": 4.1}],
        "overlap": [{"id": "nav", "overlap_px": 0}],
        "hover": [{"id": "card", "touch_changed_px": 0}],
        "overflow": [{"id": "hero", "viewport": 375, "right": 375}],
        "tnum": [{"font": "num", "digit_widths": [10] * 10}],
    }

    def go(c, m):
        with tempfile.TemporaryDirectory() as d:
            pc, pm = Path(d) / "c.json", Path(d) / "m.json"
            pc.write_text(json.dumps(c), encoding="utf-8")
            pm.write_text(json.dumps(m), encoding="utf-8")
            with contextlib.redirect_stdout(io.StringIO()):
                try:
                    return run(pc, pm)
                except GateError:
                    return 3

    def mod(base, path, value):
        o = json.loads(json.dumps(base))
        cur = o
        for k in path[:-1]:
            cur = cur[k]
        cur[path[-1]] = value
        return o

    results.append(("pass: 全項目が基準を満たす", 0, go(cfg, good)))
    results.append(("block: 描いた後に白い字が優先順位で負けて濃い地に濃い字", 1,
                    go(cfg, mod(good, ["contrast", 0, "fg"], "rgb(31, 50, 86)"))))
    results.append(("案内どおり描いた後の色を直すと通る", 0, go(cfg, mod(good, ["contrast", 0, "fg"], "#FFFFFF"))))
    results.append(("block: 避けたい青に近い主の色", 1, go(mod(cfg, ["brand", "deep"], ["#0A74CF"]), good)))
    results.append(("block: 成功の緑に近い主の色", 1, go(mod(cfg, ["brand", "deep"], ["#1E7A50"]), good)))
    results.append(("block: フォーカスの面積が外周に足りない", 1, go(cfg, mod(good, ["focus", 0, "changed_px"], 120))))
    results.append(("block: 線が字にかかる", 1, go(cfg, mod(good, ["overlap", 0, "overlap_px"], 6))))
    results.append(("block: タッチでホバーが出る", 1, go(cfg, mod(good, ["hover", 0, "touch_changed_px"], 300))))
    results.append(("block: 375px ではみ出す", 1, go(cfg, mod(good, ["overflow", 0, "right"], 391))))
    results.append(("block: 数字の幅がそろわない", 1, go(cfg, mod(good, ["tnum", 0, "digit_widths"], [10] * 9 + [11]))))
    results.append(("測定が無い項目は不明（3）", 3, go(cfg, {k: v for k, v in good.items() if k != "focus"})))
    results.append(("測定が空の項目も不明（3）", 3, go(cfg, mod(good, ["overlap"], []))))
    results.append(("require で外した項目は求めない", 0,
                    go(mod(cfg, ["require"], ["contrast", "overflow"]), {"contrast": good["contrast"], "overflow": good["overflow"]})))
    results.append(("色の名前（white）は直さず止める", 3, go(cfg, mod(good, ["contrast", 0, "fg"], "white"))))
    results.append(("半透明の色は止める（重ねた後で測る）", 3, go(cfg, mod(good, ["contrast", 0, "fg"], "rgba(0, 0, 0, 0.5)"))))

    fails = [r for r in results if r[1] != r[2]]
    for label, want, got in results:
        print(f"{'✓' if want == got else '❌'} {label}: 期待 {want}・結果 {got}", file=sys.stderr)
    print(f"render-gate --self-test: {len(results)} 件のうち不一致 {len(fails)} 件")
    return 1 if fails else 0


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--config")
    ap.add_argument("--measure")
    ap.add_argument("--json", action="store_true")
    ap.add_argument("--self-test", action="store_true")
    a = ap.parse_args()
    if a.self_test:
        return self_test()
    if not a.config or not a.measure:
        ap.error("--config と --measure が要る")
    try:
        return run(a.config, a.measure, a.json)
    except GateError as e:
        print(f"❗ render-gate: {e}", file=sys.stderr)
        return 3


if __name__ == "__main__":
    sys.exit(main())
