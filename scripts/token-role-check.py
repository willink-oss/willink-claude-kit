#!/usr/bin/env python3
"""token-role-check.py — 部品用の色のトークン（線・ふち・区切り）を文字の色に使っていないかを静的に見る

なぜ在るか（2026-11-10 取り込み L-020 の一部）:
  独立した出し手 4 者が、部品の線の色（白の上 3.91:1・部品の 3:1 用）を 11〜12px の補助文字に指定した。
  トークン表に用途が書いてあっても、名前に役割が無いと選ばれてしまう。文字は 4.5:1 が要るので、
  **役割を名前に持たせ（文字用 / 部品用）、部品用を文字の色に使ったら止める**。
  描いた後の画素で測る検査（文字ごとのコントラスト・避けたい色との距離・フォーカスの面積と重なり）は
  別の段（描画の検査）で、この検査器は静的に分かる取り違えだけを落とす。

見るもの:
  .css / .scss / .tsx / .jsx / .ts の `color:` と `-webkit-text-fill-color:` の値（CSS と、style={{ color: ... }} の
  JS のオブジェクト）に、部品用の名前のトークン（既定: 名前に border / line / divider / outline / stroke /
  separator / ring を含む CSS 変数 `var(--…)`）が入っていたら違反。`border-color` などの部品の性質は見ない。
  例外は行に `token-role-ok: <理由>` を書く（理由が空なら例外にしない）。

usage:
  token-role-check.py [--root DIR] [--part-pattern REGEX] [--json]
  token-role-check.py --self-test
exit: 0 = 違反 0 / 1 = 違反あり / 2 = 走査 0 件（不明・合格と言わない）・引数の誤り
"""
import argparse
import json
import os
import re
import subprocess
import sys
import tempfile

EXTS = (".css", ".scss", ".tsx", ".jsx", ".ts")
SKIP_DIRS = {"node_modules", ".next", "dist", "build", "out", ".git", "coverage", ".turbo"}
DEFAULT_PART = r"(?:^|[-_])(?:border|line|divider|outline|stroke|separator|ring)(?:$|[-_])"
# 文字の色の性質（CSS の宣言と JS の style オブジェクトのキー）
TEXT_PROP = re.compile(r"(?<![\w-])(color|-webkit-text-fill-color|WebkitTextFillColor)\s*:\s*([^;}\n]+)")
VAR = re.compile(r"var\(\s*--([A-Za-z0-9_-]+)")
OK = re.compile(r"token-role-ok:\s*(\S.*)")


def check_file(path, part):
    out = []
    for i, line in enumerate(open(path, encoding="utf-8", errors="ignore"), 1):
        for m in TEXT_PROP.finditer(line):
            for v in VAR.finditer(m.group(2)):
                if part.search(v.group(1)):
                    ok = OK.search(line)
                    if ok and ok.group(1).strip():
                        continue
                    out.append({"file": path, "line": i, "prop": m.group(1), "token": "--" + v.group(1)})
    return out


def scan(root, part):
    files = []
    for base, ds, fs in os.walk(root):
        ds[:] = [d for d in ds if d not in SKIP_DIRS]
        files += [os.path.join(base, f) for f in fs if f.endswith(EXTS)]
    viol = []
    for f in sorted(files):
        viol += check_file(f, part)
    return files, viol


def self_test():
    me = os.path.abspath(__file__)
    results = []

    def case(name, ok, detail=""):
        results.append((name, bool(ok), detail))

    def cli(args):
        r = subprocess.run([sys.executable, me] + args, capture_output=True, text=True, check=False)
        return r.returncode, r.stdout + r.stderr

    def w(root, rel, body):
        p = os.path.join(root, rel)
        os.makedirs(os.path.dirname(p), exist_ok=True)
        with open(p, "w", encoding="utf-8") as f:
            f.write(body)

    with tempfile.TemporaryDirectory() as T:
        w(T, "a.css", ".note { font-size: 11px; color: var(--mt-strong-line); }\n"
                      ".card { border: 1px solid var(--mt-strong-line); color: var(--mt-text-muted); }\n")
        w(T, "b.tsx", "export const X = () => <p style={{ color: 'var(--border-subtle)' }}>注</p>;\n")
        rc, out = cli(["--root", T, "--json"])
        js = json.loads(out.strip().splitlines()[-1])
        toks = sorted(v["token"] for v in js["violations"])
        case("部品の線の色を文字に使う（CSS と style オブジェクト）→ exit 1・2 件",
             rc == 1 and toks == ["--border-subtle", "--mt-strong-line"], out)
        case("border の性質に部品の色を使うのは違反にしない・文字用の色は通す",
             all(v["line"] == 1 for v in js["violations"]), js["violations"])
        # 例外は理由つきだけ
        w(T, "b.tsx", "export const X = () => <p style={{ color: 'var(--border-subtle)' }}>注</p>; // token-role-ok:\n")
        rc, out = cli(["--root", T])
        case("理由の空の token-role-ok は例外にしない", rc == 1 and "--border-subtle" in out, out)
        # 代替手順: 案内どおり文字用のトークンへ替える / 理由つきで例外にすると通る
        w(T, "a.css", ".note { font-size: 11px; color: var(--mt-text-muted); }\n"
                      ".card { border: 1px solid var(--mt-strong-line); color: var(--mt-text); }\n")
        w(T, "b.tsx", "export const X = () => <p style={{ color: 'var(--border-subtle)' }}>注</p>; // token-role-ok: 24px の見出しで 3:1 を測った\n")
        rc, out = cli(["--root", T])
        case("案内どおり文字用のトークンへ替える（と理由つきの例外）→ exit 0", rc == 0 and "違反 0" in out, out)
        # 名前の決まりを差し替えられる
        w(T, "c.css", ".x { color: var(--hairline-gray); }\n")
        case("--part-pattern で部品用の名前の決まりを差し替えられる",
             cli(["--root", T, "--part-pattern", "hairline"])[0] == 1 and cli(["--root", T])[0] == 0)
        os.makedirs(os.path.join(T, "empty"))
        rc, out = cli(["--root", os.path.join(T, "empty")])
        case("走査 0 件 → exit 2（不明）", rc == 2 and "0 件" in out, out)

    n_ok = sum(1 for _, ok, _ in results if ok)
    for name, ok, detail in results:
        print("  {} {}".format("✅" if ok else "❌", name))
        if not ok and detail:
            print("     " + str(detail).strip().replace("\n", "\n     ")[:600])
    print("\nself-test: {}/{} passed".format(n_ok, len(results)))
    return 0 if n_ok == len(results) else 1


def main(argv=None):
    p = argparse.ArgumentParser(prog="token-role-check.py", description="部品用の色のトークンを文字の色に使っていないか")
    p.add_argument("--self-test", action="store_true")
    p.add_argument("--root", default=".")
    p.add_argument("--part-pattern", default=DEFAULT_PART)
    p.add_argument("--json", action="store_true")
    o = p.parse_args(argv)
    if o.self_test:
        return self_test()
    try:
        part = re.compile(o.part_pattern)
    except re.error as e:
        print("❗ --part-pattern が壊れている: {}".format(e), file=sys.stderr)
        return 2
    files, viol = scan(o.root, part)
    for v in viol:
        print("❌ {}:{} {} に部品用のトークン {}（文字は 4.5:1 が要る・文字用のトークンを使う）".format(
            v["file"], v["line"], v["prop"], v["token"]))
    print("token-role-check: 走査 {} ファイル / 違反 {}".format(len(files), len(viol)))
    if o.json:
        print(json.dumps({"files": len(files), "violations": viol}, ensure_ascii=False))
    if not files:
        print("❓ 走査 0 件（--root を確かめる）— 合格と言わない")
        return 2
    return 1 if viol else 0


if __name__ == "__main__":
    sys.exit(main())
