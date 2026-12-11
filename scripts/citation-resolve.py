#!/usr/bin/env python3
"""citation-resolve.py — 文書が引いている出典（ファイル・行・節）が、書いた時点で本当に解決するかを確かめる。

なぜ在るか:

  - 引用先の節を後から書き換えたので、記録が「無い節」を指したまま残った。出典は付いているように見えるが、
    たどると何も無い。出典の **有無** を数える検査（citation-coverage）は、この形を緑にする。
  - ある修正の「元の形」を、直した **後** のコードのコメントから逆算して記事に書いた。読者が手元で試すと
    再現しなかった。決定論のゲートは全部緑で、独立の確かめ役が実際に実行するまで見えなかった。
  - commit message を出典にした。commit message は書いた人の主張であって、裏付けではない。

何を見るか（文書の中の `...` とリンク先 (...) にある参照）:
  - `path`               … ファイルが在るか
  - `path:N` / `path:N-M` … ファイルが在り、行 N（M）がファイルの行数の内側か
  - `path#見出し` / `path §見出し` … ファイルの見出し（# で始まる行）にその文字列を含む行があるか
  - 出典の行（「出典」「source」「根拠」で始まる・含む行）の参照が commit の hash だけ … NOT_A_SOURCE
  http(s):// の URL は見ない（ネットワークに触れない。外部の出典の死活は別の道具）。
  `<...>` `{...}` `*` を含む参照は「形」であって実在すべきパスではないので数えない。

usage:
  citation-resolve.py --file <doc.md> [--file ...] [--root <参照の起点>] [--json]
  citation-resolve.py --self-test

exit:
  0 = 全部解決 / 1 = 解決しない参照か commit hash だけの出典がある / 2 = 測れない（文書が読めない・参照 0 件）
"""
import argparse
import json
import os
import re
import subprocess
import sys
import tempfile

REF_IN_TICKS = re.compile(r"`([^`\s]+(?:\s§[^`]+)?)`")
REF_IN_LINK = re.compile(r"\]\(([^)\s]+)\)")
SOURCE_LINE = re.compile(r"(出典|根拠|source|Source|参照元)")
SHA_ONLY = re.compile(r"^[0-9a-f]{7,40}$")
PATHISH = re.compile(r"^[\w.\-/]+\.[A-Za-z0-9]{1,8}$|^[\w.\-]+/[\w.\-/]+$")


def parse_ref(s):
    """-> (path, kind, arg) か None（参照に見えない）。"""
    s = s.strip()
    if s.startswith(("http://", "https://", "mailto:")) or any(c in s for c in "<>{}*"):
        return None
    m = re.match(r"^(.+?)\s§(.+)$", s)
    if m:
        return m.group(1), "heading", m.group(2).strip()
    if "#" in s:
        p, h = s.split("#", 1)
        if p and PATHISH.match(p):
            return p, "heading", h.strip()
        return None
    m = re.match(r"^(.+?):(\d+)(?:-(\d+))?$", s)
    if m and PATHISH.match(m.group(1)):
        return m.group(1), "line", (int(m.group(2)), int(m.group(3) or m.group(2)))
    if PATHISH.match(s) and ("/" in s or "." in s):
        return s, "file", None
    return None


def resolve(root, ref):
    """-> (verdict, detail)。"""
    path, kind, arg = ref
    full = os.path.join(root, path)
    if not os.path.exists(full):
        return "MISSING_FILE", "ファイルが無い: {}".format(path)
    if kind == "file":
        return "OK", ""
    try:
        with open(full, encoding="utf-8") as fh:
            lines = fh.read().splitlines()
    except (OSError, UnicodeDecodeError):
        return "UNKNOWN", "読めない: {}".format(path)
    if kind == "line":
        a, b = arg
        if a < 1 or b < a or b > len(lines):
            return "MISSING_LINE", "{} は {} 行しか無い（指した行 {}-{}）".format(path, len(lines), a, b)
        return "OK", ""
    want = arg.lstrip("#").strip()
    heads = [l.lstrip("#").strip() for l in lines if l.startswith("#")]
    norm = lambda x: re.sub(r"[\s\-_]+", "", x).lower()
    if any(want in h or norm(want) in norm(h) for h in heads):
        return "OK", ""
    return "MISSING_HEADING", "{} に見出し「{}」が無い".format(path, want)


def scan_text(text, root):
    rows = []
    for i, line in enumerate(text.splitlines(), 1):
        cands = REF_IN_TICKS.findall(line) + REF_IN_LINK.findall(line)
        if SOURCE_LINE.search(line):
            toks = [c for c in cands] or re.findall(r"\b[0-9a-f]{7,40}\b", line)
            if toks and all(SHA_ONLY.match(t) for t in toks):
                rows.append({"line": i, "ref": " ".join(toks), "verdict": "NOT_A_SOURCE",
                             "detail": "出典が commit の hash だけ（commit message は裏付けにならない）"})
                continue
        for c in cands:
            ref = parse_ref(c)
            if ref is None:
                continue
            v, det = resolve(root, ref)
            rows.append({"line": i, "ref": c, "verdict": v, "detail": det})
    return rows


def rc_of(rows):
    if not rows or any(r["verdict"] == "UNKNOWN" for r in rows):
        return 2
    return 1 if any(r["verdict"] != "OK" for r in rows) else 0


def self_test():
    fails, n = [], [0]

    def t(name, exp, got):
        n[0] += 1
        ok = exp == got
        print("  {} {}{}".format("✅" if ok else "❌", name, "" if ok else " — expected={} got={}".format(exp, got)))
        if not ok:
            fails.append(name)

    root = tempfile.mkdtemp()
    os.makedirs(os.path.join(root, "docs"))
    with open(os.path.join(root, "docs", "guide.md"), "w", encoding="utf-8") as fh:
        fh.write("# 手引き\n\n## 3. 測り方\n本文\n")
    t("parse: path:N-M", ("docs/guide.md", "line", (2, 3)), parse_ref("docs/guide.md:2-3"))
    t("parse: path §見出し", ("docs/guide.md", "heading", "3. 測り方"), parse_ref("docs/guide.md §3. 測り方"))
    t("parse: URL は見ない", None, parse_ref("https://example.com/x"))
    t("parse: 形（<...>）は数えない", None, parse_ref("docs/<name>.md"))
    good = "根拠は `docs/guide.md:3` と `docs/guide.md#測り方` と [手引き](docs/guide.md)。\n"
    rows = scan_text(good, root)
    t("pass: 全部解決すれば exit 0（3 件）", (0, 3), (rc_of(rows), len(rows)))
    bad = "`docs/guide.md:40` と `docs/guide.md §5. 古い節` と `docs/gone.md`\n"
    rows = scan_text(bad, root)
    t("block: 範囲外の行・消えた節・無いファイルで exit 1",
      (1, ["MISSING_LINE", "MISSING_HEADING", "MISSING_FILE"]), (rc_of(rows), [r["verdict"] for r in rows]))
    rows = scan_text("出典: `a1b2c3d`\n", root)
    t("block: commit の hash だけの出典は NOT_A_SOURCE", (1, "NOT_A_SOURCE"), (rc_of(rows), rows[0]["verdict"]))
    # 案内した代替手順: 出典を、変更が載ったファイルと行に書き直せば通る
    rows = scan_text("出典: `docs/guide.md:3`（a1b2c3d で入った）\n", root)
    t("代替手順: ファイルと行を出典にすれば exit 0", 0, rc_of(rows))
    t("参照 0 件は exit 2（走査 0 件を正常系にしない）", 2, rc_of(scan_text("参照の無い文\n", root)))

    # 本体を子プロセスで起動して exit を確かめる（引数の配線と終了コードまで通す）
    me = os.path.abspath(__file__)

    def cli(text):
        doc = os.path.join(root, "doc.md")
        with open(doc, "w", encoding="utf-8") as fh:
            fh.write(text)
        return subprocess.run([sys.executable, me, "--file", doc, "--root", root],
                              capture_output=True, text=True).returncode
    t("CLI pass: 全部解決する文書は exit 0", 0, cli(good))
    t("CLI block: 解決しない参照のある文書は exit 1", 1, cli(bad))
    t("CLI: --file 無しは exit 2", 2, subprocess.run([sys.executable, me], capture_output=True, text=True).returncode)

    print("citation-resolve self-test: {} 件中 {} 件 NG".format(n[0], len(fails)))
    return 0 if not fails else 1


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--self-test", action="store_true")
    ap.add_argument("--file", action="append", default=[])
    ap.add_argument("--root", default=".")
    ap.add_argument("--json", action="store_true")
    a = ap.parse_args(argv)
    if a.self_test:
        return self_test()
    if not a.file:
        print("--file が要る", file=sys.stderr)
        return 2
    rows = []
    for f in a.file:
        try:
            with open(f, encoding="utf-8") as fh:
                txt = fh.read()
        except (OSError, UnicodeDecodeError):
            rows.append({"file": f, "line": 0, "ref": "", "verdict": "UNKNOWN", "detail": "文書が読めない"})
            continue
        for r in scan_text(txt, a.root):
            r["file"] = f
            rows.append(r)
    rc = rc_of(rows)
    if a.json:
        print(json.dumps({"rc": rc, "rows": rows}, ensure_ascii=False))
        return rc
    bad = [r for r in rows if r["verdict"] != "OK"]
    print("文書 {} 本・参照 {} 件のうち 解決しない・出典にならない {} 件".format(len(a.file), len(rows), len(bad)))
    for r in bad:
        print("  🔴 {}:{} {} — {}".format(r["file"], r["line"], r["verdict"], r["detail"]))
    if not rows:
        print("❗ 参照 0 件（走査 0 件は正常系ではない）")
    return rc


if __name__ == "__main__":
    sys.exit(main())
