#!/usr/bin/env python3
"""claim-citation-check.py — 原稿の `> claim N: … → <出典>` の出典が本当に解決するか検査する

（運営リポから正本へ移した・2026-11-10。「報告書に書いた」という記憶を、報告書の今の状態として引用しない）

なぜ在るか（2026-09-10 の事故）:
  記事の原稿の claim 5 が「報告書 §6-2 に書いてある」と主張していたが、§6-2 を開くと
  別の記事の改稿事例しか無かった。**事実そのものは正しく、commit message には残っていた。**
  B 案の改稿で報告書のその節を書き換えたときに、記録だけが落ちていた。

  独立 checker が REFUTED を返して初めて分かった。書いた本人は「報告書に書いた」という
  記憶を、報告書の現在の状態として読んでいた（unverified-state の一種）。

  commit message は出典にならない。あとから引用元として開けないからである。

何を見るか（`> claim` 行の `→` の右側）:
  - `path/to/file.md`            … ファイルが実在するか
  - `path/to/file.md §6-2`       … **その §見出しが、直前に書かれたファイルに**実在するか
  - `path/to/file.py` の `NAME`  … その識別子がファイル中に在るか
  - `https://…`                  … URL 形式か（HTTP は叩かない。ネットワークに依存させない）
  - `同 §6-5`                    … 直前の claim のファイルを引き継ぐ（原稿で実際に使う書き方）
  出典を 1 つも書いていない claim も落とす（「→」が無い行）。

⚠️ **この検査は今回の事故そのものは捕まえられない。**
  2026-09-10 の claim 5 は「報告書 §6-2 に書いてある」と主張し、§6-2 という見出しは
  実在していた。消えていたのは節の**中身**だった。

  初版では「主張側の数字が引用先の節に出てくるか」まで見ようとしたが、実測して捨てた:
  「h2 が 9 本」の 9 や 8 は 1 桁で、どの節にもほぼ必ず出現する。**閾値を上げても
  1 桁の主張は永久に検出できない**。無理に通すと過検出だけが増え、使われなくなる。

  したがって本検査が守るのは「**開けない出典**」までである。
  「開けるが中身が主張を支えていない」は独立 checker（人 or 別コンテキストの AI）の仕事で、
  実際に 2026-09-10 はそちらが REFUTED を返して発覚した。**ここを機械の担当だと誤解しない。**

使い方:
  python3 scripts/claim-citation-check.py --file <md> [--root <repo root>]
  python3 scripts/claim-citation-check.py --self-test

Exit: 0 = 全 claim の出典が解決 / 1 = 解決しない出典あり / 2 = claim が 0 件（検査対象外）
  ⚠️ claim 0 件を「違反 0 件 = 合格」と読まない。exit 2 で「測っていない」と区別する。
"""
import argparse
import os
import re
import sys

CLAIM = re.compile(r"^>\s*claim\s*(\d+)\s*[:：]\s*(.+)$", re.M)
SECTION = re.compile(r"§\s*([0-9A-Za-z\-\.]+)")
# `path.ext` 形式（バッククォート有無どちらも）
PATHISH = re.compile(r"`([^`\s]+\.(?:md|py|sh|json|ya?ml|ts|tsx|jsonl))`|(?<![`\w/])([A-Za-z0-9_\-./]+\.(?:md|py|sh|json|ya?ml|ts|tsx|jsonl))")
IDENT = re.compile(r"`([A-Za-z_][A-Za-z0-9_\[\]\"'\(\), =\-]{2,60})`")
URL = re.compile(r"https?://[^\s、）)]+")


def split_claim(rhs):
    """`→` で主張と出典に割る。(主張, 出典)。出典が無ければ (主張, "")。"""
    if "→" not in rhs:
        return rhs, ""
    a, b = rhs.split("→", 1)
    return a, b


NUM = re.compile(r"\d[\d,]*(?:\.\d+)?%?")


def claim_numbers(lhs):
    """主張側の数字を、引用先で探す形へ正規化する（カンマ・% は落として桁だけ見る）"""
    out = []
    for m in NUM.findall(lhs):
        n = m.rstrip("%").replace(",", "")
        if n and n not in out and len(n) >= 1:
            out.append(n)
    return out


def section_text(text, label):
    """`§6-2` が指す節の本文を返す。見出しが無ければ None。"""
    lab = re.escape(label.rstrip("."))
    m = re.search(r"^(#{2,6})\s+" + lab + r"[.、\s]", text, re.M)
    if not m:
        return None
    level = len(m.group(1))
    rest = text[m.end():]
    nxt = re.search(r"^#{1," + str(level) + r"}\s", rest, re.M)
    return rest[: nxt.start()] if nxt else rest


def pair_sections(tgt, paths):
    """`a.md §1 / b.py の X` のように並ぶとき、§ を**直前に現れたパス**へ紐づける。

    総当たりで全パスに全 § を当てると、`.py` に `§6-2` が無いという誤検出が出る
    （2026-09-10 実測: その時の原稿で 6 件中 4 件がこの形の誤検出だった）。
    """
    marks = []
    for m in PATHISH.finditer(tgt):
        marks.append((m.start(), "path", m.group(1) or m.group(2)))
    for m in SECTION.finditer(tgt):
        marks.append((m.start(), "sec", m.group(1)))
    marks.sort()
    pairs, cur = [], (paths[0] if paths else None)
    for _, kind, val in marks:
        if kind == "path":
            cur = val
        elif cur:
            pairs.append((cur, val))
    return pairs


def check_claim(num, rhs, root, prev_paths=None):
    """1 claim を検査して (findings, 使ったパス) を返す（純関数・self-test 対象）"""
    out = []
    lhs, tgt = split_claim(rhs)
    if not tgt.strip():
        return [(num, "no-source", "出典が無い（`→ <file>` を書く）")], []
    paths = [a or b for a, b in PATHISH.findall(tgt)]
    # 「同 §6-5」= 直前の claim と同じファイル。原稿で実際に使う書き方なので拾う
    if not paths and re.search(r"同\s*§", tgt) and prev_paths:
        paths = list(prev_paths)
    urls = URL.findall(tgt)
    if not paths and not urls:
        return [(num, "no-source", "出典にファイルも URL も無い")], []

    def resolve(rel):
        full = os.path.join(root, rel)
        if not os.path.isfile(full):
            return None, (num, "missing-file", f"{rel} が無い")
        try:
            return open(full, encoding="utf-8", errors="replace").read(), None
        except OSError as e:
            # 読めないものを「解決した」と読まない
            return None, (num, "unreadable", f"{rel} を読めない: {e}")

    texts = {}
    for rel in paths:
        text, err = resolve(rel)
        if err:
            out.append(err)
        else:
            texts[rel] = text

    pairs = pair_sections(tgt, paths) if PATHISH.search(tgt) else [(paths[0], sec) for sec in SECTION.findall(tgt)] if paths else []
    for rel, sec in pairs:
        text = texts.get(rel)
        if text is None:
            continue
        if section_text(text, sec) is None:
            out.append((num, "missing-section", f"{rel} に §{sec} の見出しが無い"))

    for rel, text in texts.items():
        if rel.endswith((".py", ".sh", ".json", ".yml", ".yaml", ".ts", ".tsx")):
            for ident in IDENT.findall(tgt):
                if ident in (rel,) or "/" in ident or ident.endswith((".md", ".py", ".sh")):
                    continue
                # `considered()` は関数名の普通の書き方だが、実体は `def considered(var, body)`。
                # 素朴な部分一致だと必ず落ちる（2026-09-10 実測の誤検出）。末尾の () は外して探す。
                needle = ident[:-2] if ident.endswith("()") else ident
                if needle not in text:
                    out.append((num, "missing-ident", f"{rel} に `{ident}` が無い"))
    return out, paths


def run(path, root):
    try:
        src = open(path, encoding="utf-8").read()
    except OSError as e:
        print(f"❓ 読めない（0 件ではなく不明）: {e}", file=sys.stderr)
        return 2
    claims = CLAIM.findall(src)
    if not claims:
        print(f"❓ claim が 0 件（検査対象外・違反 0 件ではない）: {path}")
        return 2
    findings = []
    prev = []
    for num, rhs in claims:
        got, used = check_claim(num, rhs, root, prev)
        findings += got
        if used:
            prev = used
    print(f"── claim-citation ── {path}")
    print(f"  claim {len(claims)} 件 / 解決しない出典 {len(findings)} 件")
    for num, kind, why in findings:
        print(f"  ❌ claim {num} [{kind}] {why}")
    if findings:
        print("\n  出典が開けない claim は、書いた本人の記憶を出典として読んでいる状態です。")
        print("  commit message は出典になりません（あとから引用元として開けない）。")
        print("  → 参照先の文書に記録を書き戻すか、claim の出典を実在する場所へ差し替える。")
        return 1
    print("  ✅ 全 claim の出典が解決した")
    return 0


def self_test():
    import tempfile
    ok = True

    def check(name, cond):
        nonlocal ok
        print(("  ✅ " if cond else "  ❌ ") + name)
        ok = ok and cond

    IDENT_SAMPLE = '_rng("h2", 2, 8)'
    d = tempfile.mkdtemp()
    with open(os.path.join(d, "report.md"), "w", encoding="utf-8") as fh:
        fh.write("# R\n\n## 6. 結果\n\n本文\n\n"
                 "### 6-2. 改稿の実例\n\nh2 が 9 本で相場を超えていた\n\n"
                 "### 6-3. 別の話\n\n数字を含まない本文\n")
    with open(os.path.join(d, "gate.py"), "w", encoding="utf-8") as fh:
        fh.write('RULES = {"zenn/B": [_rng("h2", 2, 8)]}\n'
                 'def helper(a, b):\n    return a\n')

    def cc(n, rhs, prev=None):
        return check_claim(n, rhs, d, prev)[0]

    check("実在する §見出し + 数字が節に在れば通す",
          cc("1", "h2 が 9 本だった -> `report.md` §6-2".replace("->", "\u2192")) == [])
    r = cc("2", "y \u2192 `report.md` §9-9")
    check("実在しない §見出しを落とす", bool(r) and r[0][1] == "missing-section")
    # ⚠️ 「見出しは在るが中身が主張を支えない」は**この検査では捕まえない**（docstring 参照）
    check("見出しさえ在れば中身は問わない（捕まえられないことを明示する）",
          cc("3", "h2 が 9 本だった \u2192 `report.md` §6-3") == [])
    r = cc("4", "z \u2192 `nope.md`")
    check("実在しないファイルを落とす", bool(r) and r[0][1] == "missing-file")
    r = cc("5", "出典を書いていない主張")
    check("出典なしを落とす", bool(r) and r[0][1] == "no-source")
    ident_ok = "w \u2192 `gate.py` の `" + IDENT_SAMPLE + "`"
    check("識別子が在れば通す", cc("6", ident_ok) == [])
    ident_ng = "v \u2192 `gate.py` の `" + IDENT_SAMPLE.replace("8", "99") + "`"
    r = cc("7", ident_ng)
    check("識別子が無ければ落とす", bool(r) and r[0][1] == "missing-ident")
    check("URL のみの出典は通す（HTTP は叩かない）",
          cc("8", "u \u2192 https://example.com/a") == [])
    check("「同 §」は直前の claim のファイルを引き継ぐ",
          cc("9", "h2 が 9 本 \u2192 同 §6-2", ["report.md"]) == [])
    # 2026-09-10 実測の誤検出: `.py` に `§6-2` が無い、と言い出す形
    check("§ は直前のパスへ紐づける（.py に §6-2 を求めない）",
          cc("10", "x \u2192 `report.md` §6-2 ／ `gate.py` の " + "`" + IDENT_SAMPLE + "`") == [])
    r = cc("11", "y \u2192 `gate.py` §9-9")
    check("§ が直前パスに無ければ落とす", bool(r) and r[0][1] == "missing-section")
    check("`name()` 記法は末尾の () を外して探す（関数名の普通の書き方）",
          cc("12", "x \u2192 `gate.py` の `helper()`") == [])
    r = cc("13", "y \u2192 `gate.py` の `nosuchfunc()`")
    check("実在しない関数は落とす", bool(r) and r[0][1] == "missing-ident")

    # 本体を子プロセスで起動する通しのケース（block → 案内どおり直すと pass）
    import subprocess
    draft = os.path.join(d, "draft.md")
    with open(draft, "w", encoding="utf-8") as fh:
        fh.write("> claim 1: 改稿の実例がある \u2192 `report.md` §6-9\n")
    me = os.path.abspath(__file__)
    p = subprocess.run([sys.executable, me, "--file", draft, "--root", d], capture_output=True, text=True)
    check("本体: 開けない出典の claim は exit 1", p.returncode == 1 and "missing-section" in p.stdout)
    with open(os.path.join(d, "report.md"), "a", encoding="utf-8") as fh:
        fh.write("\n### 6-9. 改稿の実例（書き戻し）\n\n本文\n")
    p = subprocess.run([sys.executable, me, "--file", draft, "--root", d], capture_output=True, text=True)
    check("本体: 案内どおり参照先へ記録を書き戻すと exit 0", p.returncode == 0)

    empty = os.path.join(d, "empty.md")
    open(empty, "w").write("# no claims here\n")
    check("claim 0 件は exit 2（違反 0 件と混ぜない）", run(empty, d) == 2)

    print("self-test:", "PASS" if ok else "FAIL")
    return 0 if ok else 1


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--file")
    ap.add_argument("--root", default=os.getcwd(), help="出典のパスを解く起点（既定: いまの directory）")
    ap.add_argument("--self-test", action="store_true")
    a = ap.parse_args()
    if a.self_test:
        sys.exit(self_test())
    if not a.file:
        ap.error("--file か --self-test が要る")
    sys.exit(run(a.file, a.root))


if __name__ == "__main__":
    main()
