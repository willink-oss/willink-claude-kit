#!/usr/bin/env python3
"""ui-dod-gate.py — UI の「反映済み」を 3 段（HTTP と class → CSS に定義 → スクリーンショット）と、別の検証役の判定で確かめる。

なぜ在るか:
  HTML に class の文字列が出ていることだけで「反映済み」とし、本番の見た目が全面的に崩れた事故がある
  （Tailwind v4 の @source の漏れで、class は HTML にあるのに CSS のバンドルに定義が 1 つも無かった）。
  「定義済」と「適用済」は別。3 段を順に機械で確かめ、見た目の良し悪しだけは別の検証役に判定させ、
  その判定の行を機械で照らす。

  ① HTTP 200 と、HTML に class の文字列がある
  ② HTML の <link rel=stylesheet> を辿った CSS のバンドルに、その class の定義がある（.md\\:flex のような
     エスケープも読む）
  ③ スクリーンショットが撮れて、最小の大きさ以上（白紙の疑いを止める）。playwright の CLI で撮る
  ④（任意）検証役の判定のファイルに `VERDICT: PASS` の行がある（無い・FAIL は止める）

使い方:
  python3 ui-dod-gate.py --url https://example.com/x --class hero --class cta [--screenshot shot.png]
  python3 ui-dod-gate.py ... --verdict verdict.txt     # 検証役の判定まで含めて止める
  python3 ui-dod-gate.py ... --skip-visual             # ①② だけ（出力と最後の行に「部分」と出る）
  python3 ui-dod-gate.py --self-test                   # 手元の HTTP の見本で block / pass を確かめる

exit 0 = 通る（--skip-visual のときは「部分」と明記）/ 1 = どこかの段で止まった
playwright が無い時は止める（撮れないことを合格にしない）。
"""
import argparse
import contextlib
import functools
import http.server
import io
import os
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path


class Stop(Exception):
    pass


def say(msg):
    print(f"[ui-dod] {msg}")


def fetch(url, timeout=60):
    req = urllib.request.Request(url, headers={"User-Agent": "ui-dod-gate"})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return r.status, r.read().decode("utf-8", "replace")
    except urllib.error.HTTPError as e:
        return e.code, ""
    except (urllib.error.URLError, OSError) as e:
        raise Stop(f"取得できない: {url}（{e}）")


def css_links(html, base):
    out = []
    for tag in re.findall(r"<link\b[^>]*>", html, re.I):
        if not re.search(r"rel\s*=\s*[\"']?stylesheet", tag, re.I):
            continue
        m = re.search(r"href\s*=\s*[\"']?([^\"' >]+)", tag, re.I)
        if m:
            out.append(urllib.parse.urljoin(base, m.group(1)))
    return out


def class_defined(css, cls):
    """CSS の中では : [ ] などがバックスラッシュでエスケープされる（.md\\:flex / .w-\\[10px\\]）。"""
    pat = "".join(ch if re.match(r"[A-Za-z0-9_-]", ch) else r"\\?" + re.escape(ch) for ch in cls)
    return re.search(r"\." + pat + r"(?![A-Za-z0-9_-])", css) is not None


def shoot(url, out):
    if os.environ.get("UI_DOD_FAKE_SHOT") == "1":
        say("⚠️ ③ UI_DOD_FAKE_SHOT=1 — playwright を起動せず既存のファイルを検査（自己試験だけの道・実際の描画は未検証）")
        return True
    npx = shutil.which("npx")
    if not npx:
        raise Stop("③ npx が無い — playwright を実行できない（①② だけなら --skip-visual を明示）")
    if subprocess.run([npx, "--no-install", "playwright", "--version"], capture_output=True).returncode:
        raise Stop("③ playwright が無い — 'npm i -D playwright && npx playwright install chromium' の後に回し直す")
    r = subprocess.run([npx, "--no-install", "playwright", "screenshot", "--wait-for-timeout=3000", url, str(out)],
                       capture_output=True)
    if r.returncode:
        raise Stop(f"③ スクリーンショットが撮れない（URL={url}）")
    return False


def gate(url, classes, css_urls=(), screenshot=None, min_bytes=4096, verdict=None, skip_visual=False):
    if not classes:
        raise Stop("--class を 1 つ以上（反映を確かめる class）")
    code, html = fetch(url)
    if code != 200:
        raise Stop(f"① HTTP {code}（URL={url}）")
    for c in classes:
        if c not in html:
            raise Stop(f"① HTML に class '{c}' が無い（反映されていないか、名前が違う）")
    say(f"✅ ① HTTP 200・HTML に {len(classes)} 個の class")

    css_urls = list(css_urls) or css_links(html, url)
    if not css_urls:
        raise Stop("② stylesheet が見つからない（<link rel=stylesheet> が無い・--css-url で明示する）")
    css = []
    for cu in css_urls:
        cc, body = fetch(cu)
        if cc != 200:
            raise Stop(f"② CSS が取れない HTTP {cc}（{cu}）")
        css.append(body)
    css = "\n".join(css)
    for c in classes:
        if not class_defined(css, c):
            raise Stop(f"② CSS のバンドルに .{c} の定義が無い（HTML にあっても見た目は付かない・「定義済」と「適用済」は別）")
    say(f"✅ ② CSS のバンドル {len(css_urls)} 本に全部の class の定義")

    partial = False
    if skip_visual:
        partial = True
        say("⚠️ ③ --skip-visual — スクリーンショットの段を飛ばした（①② だけの部分の判定。完了とは言えない）")
    else:
        out = Path(screenshot) if screenshot else Path(tempfile.mkdtemp()) / "shot.png"
        out.parent.mkdir(parents=True, exist_ok=True)
        partial = shoot(url, out)
        if not out.is_file():
            raise Stop(f"③ スクリーンショットのファイルが無い: {out}")
        size = out.stat().st_size
        if size < min_bytes:
            raise Stop(f"③ スクリーンショットが {size}B < {min_bytes}B（白紙か描画の失敗の疑い）")
        say(f"✅ ③ スクリーンショット {size}B ≥ {min_bytes}B（{out}）")

    if verdict:
        vp = Path(verdict)
        if not vp.is_file():
            raise Stop(f"④ 判定のファイルが無い: {verdict}（検証役がまだ見ていない）")
        lines = vp.read_text(encoding="utf-8", errors="replace").splitlines()
        if not any(re.match(r"^VERDICT:\s*PASS\s*$", ln) for ln in lines):
            head = next((ln for ln in lines if ln.startswith("VERDICT:")), "（VERDICT の行なし）")
            raise Stop(f"④ 検証役の判定が PASS でない: {head}")
        say(f"✅ ④ 検証役の判定 = PASS（{verdict}）")
    else:
        say("ℹ️ ④ --verdict なし — 見た目の合否は未判定（機械の 3 段だけ）")

    if partial:
        say(f"ui-dod-gate PASS（部分 — ③ の実際の描画は未検証）（url={url}・class {len(classes)}）")
    else:
        say(f"ui-dod-gate PASS（url={url}・class {len(classes)}）")
    return 0


def self_test():
    results = []
    with tempfile.TemporaryDirectory() as d:
        d = Path(d)
        (d / "index.html").write_text(
            '<!doctype html><html><head><link rel="stylesheet" href="style.css"></head>'
            '<body><div class="dod-hero dod-cta md:flex w-[10px]">hello</div></body></html>', encoding="utf-8")
        (d / "style.css").write_text(".dod-hero{color:red}\n.unrelated{margin:0}\n.md\\:flex{display:flex}\n"
                                     ".w-\\[10px\\]{width:10px}\n.dod-hero-x{}\n", encoding="utf-8")
        handler = functools.partial(http.server.SimpleHTTPRequestHandler, directory=str(d))

        class Quiet(handler.func):
            def log_message(self, *a):
                pass

        srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), functools.partial(Quiet, directory=str(d)))
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        base = f"http://127.0.0.1:{srv.server_address[1]}"
        big, small = d / "big.png", d / "small.png"
        big.write_bytes(b"\0" * 8192)
        small.write_bytes(b"tiny")
        (d / "v-pass.txt").write_text("VERDICT: PASS\nreason: 目標と一致\n", encoding="utf-8")
        (d / "v-fail.txt").write_text("VERDICT: FAIL\nreason: 見出しの色が基準と違う\n", encoding="utf-8")

        def rc(**kw):
            with contextlib.redirect_stdout(io.StringIO()):
                try:
                    return gate(**kw)
                except Stop:
                    return 1

        page = base + "/index.html"
        try:
            results.append(("pass: HTML と CSS の両方にある", 0, rc(url=page, classes=["dod-hero"], skip_visual=True)))
            results.append(("block: HTML に無い class", 1, rc(url=page, classes=["no-such"], skip_visual=True)))
            results.append(("block: HTML にあるが CSS に定義が無い（② の存在理由）", 1,
                            rc(url=page, classes=["dod-cta"], skip_visual=True)))
            results.append(("前方一致（.dod-hero の頭 dod-her）を定義と読まない", 1, rc(url=page, classes=["dod-her"], skip_visual=True)))
            results.append(("エスケープした選択子（.md\\:flex・.w-\\[10px\\]）を読む", 0,
                            rc(url=page, classes=["md:flex", "w-[10px]"], skip_visual=True)))
            results.append(("block: HTTP 404", 1, rc(url=base + "/missing.html", classes=["dod-hero"], skip_visual=True)))
            results.append(("案内どおり --css-url で明示しても読める", 0,
                            rc(url=page, classes=["dod-hero"], css_urls=[base + "/style.css"], skip_visual=True)))
            os.environ["UI_DOD_FAKE_SHOT"] = "1"
            results.append(("pass: スクリーンショットが十分な大きさ", 0, rc(url=page, classes=["dod-hero"], screenshot=big)))
            results.append(("block: スクリーンショットが小さすぎ（白紙の疑い）", 1,
                            rc(url=page, classes=["dod-hero"], screenshot=small)))
            results.append(("pass: 判定が PASS", 0, rc(url=page, classes=["dod-hero"], screenshot=big, verdict=d / "v-pass.txt")))
            results.append(("block: 判定が FAIL", 1, rc(url=page, classes=["dod-hero"], screenshot=big, verdict=d / "v-fail.txt")))
            results.append(("block: 判定のファイルが無い（検証役が見ていない）", 1,
                            rc(url=page, classes=["dod-hero"], screenshot=big, verdict=d / "none.txt")))
        finally:
            os.environ.pop("UI_DOD_FAKE_SHOT", None)
            srv.shutdown()
        # playwright が無い環境では撮れないことを合格にしない（PATH から npx を外して確かめる）
        old = os.environ.get("PATH", "")
        os.environ["PATH"] = str(d)
        try:
            with contextlib.redirect_stdout(io.StringIO()):
                try:
                    shoot("http://127.0.0.1:9/", d / "x.png")
                    got = 0
                except Stop:
                    got = 1
        finally:
            os.environ["PATH"] = old
        results.append(("block: npx が無いと撮れないことで止める", 1, got))

    fails = [r for r in results if r[1] != r[2]]
    for label, want, got in results:
        print(f"{'✓' if want == got else '❌'} {label}: 期待 {want}・結果 {got}", file=sys.stderr)
    print(f"ui-dod-gate --self-test: {len(results)} 件のうち不一致 {len(fails)} 件")
    return 1 if fails else 0


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--url")
    ap.add_argument("--class", dest="classes", action="append", default=[])
    ap.add_argument("--css-url", action="append", default=[])
    ap.add_argument("--screenshot")
    ap.add_argument("--min-bytes", type=int, default=4096)
    ap.add_argument("--verdict")
    ap.add_argument("--skip-visual", action="store_true")
    ap.add_argument("--self-test", action="store_true")
    a = ap.parse_args()
    if a.self_test:
        return self_test()
    if not a.url:
        ap.error("--url が要る")
    try:
        return gate(a.url, a.classes, a.css_url, a.screenshot, a.min_bytes, a.verdict, a.skip_visual)
    except Stop as e:
        print(f"[ui-dod] ❌ FAIL: {e}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
