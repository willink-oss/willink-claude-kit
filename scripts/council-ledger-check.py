#!/usr/bin/env python3
"""council-ledger-check.py — 協議台帳（model-council の統合結果）の形を決定論で検査する（読み取りのみ）

なぜ要るか:
  異種モデル協議の台帳は、統合者（親セッション）が書く。統合者は参加者の 1 人と同系統のモデルで、
  「3 体が合意した」「失敗は無かった」を自己申告で書けてしまう（原則: 自己申告を採点に使わない）。
  形を数えて、①参加者の分母と失敗の理由 ②合意は独立に 2 人以上 ③相違を多数決で潰していない
  ④未決点が実測タスクになっている ⑤採用した事実に出典がある ⑥統合者の系統を明記、を exit code で見る。
  --run で runner の run.json を渡すと、台帳の「成功」「失敗」を記録と突き合わせる（申告と記録のずれを落とす）。

台帳の形（skills/model-council/SKILL.md「協議台帳の形」と同じ）:
  参加者: 5 体中 4 体成功（codex, gemma4, qwen3.6, claude）
  失敗: grok（capacity: usage limit）          … N > M のとき N−M 件・各々に（理由）。全員成功なら「失敗: なし」
  統合者: claude — 参加者 claude と同系統       … 「同系」か「別系」を必ず書く
  ## 合意点   | 結論 | 独立に到達した参加者 |    … 参加者は成功した参加者から 2 人以上
  ## 相違点   | 論点 | 立場 | 根拠 |              … 根拠の列が空でない
  ## 未決点   | 事項 | 実測タスク |              … 実測（タスク）の列が空でない
  ## 採用した事実   - 主張 — 出典: URL か path:line   … 無ければ「- なし」
  表が空なら 1 行目の先頭のセルに「なし」と書く（空の表を 0 件と読まない）。

exit: 0 = 形が揃っている / 1 = 違反あり / 2 = 読めない（ファイル・run.json）

usage:
  council-ledger-check.py <ledger.md> [--run out/r1/run.json --run out/r2/run.json] [--json]
  council-ledger-check.py --self-test
"""

import argparse
import json
import os
import re
import sys
import tempfile

PART_RE = re.compile(r"^参加者[:：]\s*(\d+)\s*体中\s*(\d+)\s*体成功\s*[（(]([^）)]*)[）)]", re.M)
FAIL_LINE_RE = re.compile(r"^失敗[:：]\s*(.*)$", re.M)
FAIL_ITEM_RE = re.compile(r"([^\s,、（）()]+)\s*[（(]((?:[^（）()]|[（(][^（）()]*[）)])*)[）)]")  # 理由の中の括弧は 1 段まで（runner の「timeout (900s)」「secrecy: 1 件（money 1）」）
INTEGRATOR_RE = re.compile(r"^統合者[:：].*$", re.M)
FAMILY_MARKS = ("同系", "別系", "same family", "different family")
NAME_SPLIT = re.compile(r"[,、/・\s]+")
HEADING_RE = re.compile(r"^(#{1,6})\s+(.*)$")
NONE_CELLS = ("なし", "該当なし", "—", "-")
URL_RE = re.compile(r"https?://\S+")
PATHLINE_RE = re.compile(r"(?:[\w.-]+/)+[\w.-]+:\d+|[\w-][\w.-]*\.[A-Za-z0-9]+:\d+")

TABLES = (
    ("合意点", ("参加者", "到達", "発言者"), "独立に到達した参加者"),
    ("相違点", ("根拠",), "根拠"),
    ("未決点", ("実測", "タスク"), "実測タスク"),
)


def names_of(cell):
    return [x for x in NAME_SPLIT.split(cell.strip()) if x]


def sections(lines):
    """[(見出し, 本文の行の list)]。見出しの無い先頭は ('', …)。"""
    out = [("", [])]
    for ln in lines:
        m = HEADING_RE.match(ln)
        if m:
            out.append((m.group(2).strip(), []))
        else:
            out[-1][1].append(ln)
    return out


def first_table(body):
    """最初の markdown 表の (header cells, data rows)。無ければ None。"""
    rows = []
    started = False
    for ln in body:
        s = ln.strip()
        if s.startswith("|"):
            started = True
            rows.append([c.strip() for c in s.strip("|").split("|")])
        elif started:
            break
    if len(rows) < 2:
        return None
    header, data = rows[0], rows[1:]
    if data and all(re.match(r"^:?-{2,}:?$", c) for c in data[0] if c):
        data = data[1:]
    return header, data


def is_none_row(row):
    return bool(row) and row[0].strip().strip("*") in NONE_CELLS


def analyze(text, runs=None):
    fails = []
    lines = text.splitlines()

    # L1 参加者（分母つき）
    succ = []
    n_total = n_ok = None
    m = PART_RE.search(text)
    if not m:
        fails.append("L1 「参加者: N 体中 M 体成功（a, b, …）」の行が無い — 分母と成功した参加者を書く")
    else:
        n_total, n_ok = int(m.group(1)), int(m.group(2))
        succ = names_of(m.group(3))
        if n_ok > n_total or n_total < 1:
            fails.append("L1 参加者の数が成立しない（%d 体中 %d 体成功）" % (n_total, n_ok))
        if len(succ) != n_ok:
            fails.append("L1 成功 %d 体と書いたが括弧内の参加者は %d 人 — 数と名前をそろえる" % (n_ok, len(succ)))
        if len(set(succ)) != len(succ):
            fails.append("L1 成功した参加者に重複がある")

    # L2 失敗の理由
    failed = []
    fm = FAIL_LINE_RE.search(text)
    if fm:
        rest = fm.group(1).strip()
        items = FAIL_ITEM_RE.findall(rest)
        failed = [n for n, _r in items]
        for n, r in items:
            if not r.strip():
                fails.append("L2 失敗した %s の理由が空 — （timeout / capacity: … / secrecy で遮断 など）を書く" % n)
        stripped = FAIL_ITEM_RE.sub("", rest)
        if names_of(stripped.replace(",", " ").replace("、", " ")) and rest not in NONE_CELLS:
            fails.append("L2 失敗の行に理由（括弧）の無い参加者がある: %s — 名前（理由）の形で書く"
                         % ", ".join(names_of(stripped)))
    if n_total is not None and n_ok is not None and n_ok <= n_total:
        want = n_total - n_ok
        if want and not fm:
            fails.append("L2 %d 体中 %d 体成功なのに「失敗:」の行が無い — 失敗 %d 体の名前と理由を書く"
                         % (n_total, n_ok, want))
        elif fm and len(failed) != want:
            fails.append("L2 失敗の行は %d 件・分母から見た失敗は %d 件 — そろえる" % (len(failed), want))
    if set(failed) & set(succ):
        fails.append("L2 成功と失敗の両方に載っている参加者: %s" % ", ".join(sorted(set(failed) & set(succ))))

    # L3 統合者の系統
    im = INTEGRATOR_RE.search(text)
    if not im:
        fails.append("L3 「統合者: …」の行が無い — 統合者と、参加者と同系か別系かを書く")
    elif not any(k in im.group(0) for k in FAMILY_MARKS):
        fails.append("L3 統合者の行に系統（同系 / 別系）が書かれていない — 同系なら偏りを読む側に知らせる")

    # L4〜L6 3 つの表
    secs = sections(lines)
    for key, col_keys, col_label in TABLES:
        sec = next(((h, b) for h, b in secs if key in h), None)
        if sec is None:
            fails.append("L4 見出し「%s」が無い" % key)
            continue
        tb = first_table(sec[1])
        if tb is None:
            fails.append("L4 「%s」に表が無い — 該当が無ければ 1 行目に「なし」と書く" % key)
            continue
        header, data = tb
        if not data:
            fails.append("L4 「%s」の表に行が無い — 該当が無ければ「なし」と書く（空を 0 件と読まない）" % key)
            continue
        ci = next((i for i, h in enumerate(header) if any(k in h for k in col_keys)), None)
        if ci is None:
            fails.append("L4 「%s」の表に「%s」の列が無い" % (key, col_label))
            continue
        for ri, row in enumerate(data, 1):
            if is_none_row(row):
                continue
            cell = row[ci] if ci < len(row) else ""
            if key == "合意点":
                ns = list(dict.fromkeys(names_of(cell)))
                unknown = [x for x in ns if x not in succ]
                if len(ns) < 2:
                    fails.append("L5 合意点 %d 行目は参加者 %d 人 — 合意は独立に 2 人以上。1 人なら相違点か未決点へ移す"
                                 % (ri, len(ns)))
                if unknown:
                    fails.append("L5 合意点 %d 行目に成功した参加者に無い名前: %s" % (ri, ", ".join(unknown)))
            elif not cell.strip() or cell.strip() in NONE_CELLS:
                fails.append("L6 %s %d 行目の「%s」が空" % (key, ri, col_label))

    # L7 採用した事実の出典
    fsec = next(((h, b) for h, b in secs if "採用した事実" in h), None)
    n_facts = 0
    if fsec is None:
        fails.append("L7 見出し「採用した事実」が無い — 採用した事実が無ければ「- なし」と書く")
    else:
        items = [ln for ln in fsec[1] if re.match(r"^\s*[-*]\s+\S", ln)]
        tb = first_table(fsec[1])
        if tb:
            items += ["| " + " | ".join(r) for r in tb[1]]
        real = [x for x in items if re.sub(r"^[\s|*-]+", "", x).strip().strip("|").strip() not in NONE_CELLS]
        if not items:
            fails.append("L7 「採用した事実」が空 — 無ければ「- なし」と書く（空を 0 件と読まない）")
        for x in real:
            n_facts += 1
            if not (URL_RE.search(x) or PATHLINE_RE.search(x)):
                fails.append("L7 出典（URL か path:line）の無い事実: %s — 一次情報まで辿って出典を足すか、未決点へ移す"
                             % x.strip()[:60])

    # L8 runner の記録と突き合わせ（申告と記録のずれ）
    if runs:
        lanes, ok, bad = set(), set(), set()
        for r in runs:
            lanes |= set((r.get("external") or {}).keys())
            ok |= set(r.get("ok") or [])
            # skipped = 利用枠の上限・1 日の予算で呼ばなかった lane（2026-10-06）。これも失敗に理由つきで書く
            bad |= {x.get("lane") for x in (r.get("failed") or []) + (r.get("blocked") or []) + (r.get("skipped") or [])}
        bad -= ok
        missing = sorted(x for x in bad if x not in failed)
        if missing:
            fails.append("L8 記録（run.json）で失敗・遮断・スキップした lane が台帳の失敗に無い: %s" % ", ".join(missing))
        claimed = sorted(x for x in succ if x in lanes and x not in ok)
        if claimed:
            fails.append("L8 記録（run.json）で成功していない lane を成功に数えている: %s" % ", ".join(claimed))

    return {"participants_total": n_total, "participants_ok": n_ok, "succeeded": succ,
            "failed": failed, "facts": n_facts, "fails": fails}


def load_runs(paths):
    runs = []
    for p in paths or []:
        with open(p, encoding="utf-8") as fh:
            runs.append(json.load(fh))
    return runs


GOOD = """# 協議台帳: 料金体系（2026-10-06）

参加者: 4 体中 3 体成功（codex, gemma4, claude）
失敗: grok（capacity: usage limit — try again at 15:00）
統合者: claude（親セッション）— 参加者 claude と同系統。統合の偏りに注意して読む

## 合意点

| 結論 | 独立に到達した参加者 |
|---|---|
| 段階導入にする | codex, gemma4, claude |

## 相違点

| 論点 | 立場 | 根拠 |
|---|---|---|
| 無料枠の有無 | codex: 置く / gemma4: 置かない | codex: 導入の摩擦 / gemma4: 原価 |

## 未決点

| 事項 | 実測タスク |
|---|---|
| 継続率 | 2 週間の試験導入で週次継続率を測る |

## 採用した事実

- 現行の月間利用者は 120 人 — 出典: docs/metrics.md:14
- 競合の価格表 — 出典: https://example.com/pricing
"""


def self_test():
    cases = []

    def run(name, text, expect_ok, runs=None, must=None):
        r = analyze(text, runs)
        ok = (not r["fails"]) == expect_ok
        if ok and must:
            ok = any(must in f for f in r["fails"])
        cases.append((name, ok, r["fails"]))

    def sub(a, b, text=GOOD):
        assert a in text, a
        return text.replace(a, b)

    # pass
    run("pass: 形の揃った台帳", GOOD, True)
    run("pass: 全員成功は「失敗: なし」", sub("参加者: 4 体中 3 体成功（codex, gemma4, claude）\n失敗: grok（capacity: usage limit — try again at 15:00）",
                                         "参加者: 3 体中 3 体成功（codex, gemma4, claude）\n失敗: なし"), True)
    run("pass: 相違点が無ければ「なし」の行", sub("| 無料枠の有無 | codex: 置く / gemma4: 置かない | codex: 導入の摩擦 / gemma4: 原価 |",
                                            "| なし | — | — |"), True)
    run("pass: 採用した事実が無ければ「- なし」",
        sub("- 現行の月間利用者は 120 人 — 出典: docs/metrics.md:14\n- 競合の価格表 — 出典: https://example.com/pricing", "- なし"), True)

    # block
    run("block: 参加者の行が無い", sub("参加者: 4 体中 3 体成功（codex, gemma4, claude）\n", ""), False, must="L1")
    run("block: 成功数と名前の数が合わない", sub("3 体成功（codex, gemma4, claude）", "3 体成功（codex, claude）"), False, must="L1")
    run("block: 失敗の理由が空", sub("grok（capacity: usage limit — try again at 15:00）", "grok（）"), False, must="L2")
    run("block: 失敗の理由（括弧）が無い", sub("grok（capacity: usage limit — try again at 15:00）", "grok"), False, must="L2")
    run("block: 分母から見た失敗があるのに失敗の行が無い", sub("失敗: grok（capacity: usage limit — try again at 15:00）\n", ""), False, must="L2")
    run("block: 統合者の行が無い", sub("統合者: claude（親セッション）— 参加者 claude と同系統。統合の偏りに注意して読む\n", ""), False, must="L3")
    run("block: 統合者の系統を書いていない", sub("参加者 claude と同系統。", ""), False, must="L3")
    run("block: 合意点の見出しが無い", sub("## 合意点", "## 合意"), False, must="L4")
    run("block: 未決点の表が無い", sub("| 事項 | 実測タスク |\n|---|---|\n| 継続率 | 2 週間の試験導入で週次継続率を測る |\n", ""), False, must="L4")
    run("block: 空の表（行なし）を 0 件と読まない", sub("| 継続率 | 2 週間の試験導入で週次継続率を測る |\n", ""), False, must="L4")
    run("block: 合意点が 1 人だけ", sub("| 段階導入にする | codex, gemma4, claude |", "| 段階導入にする | codex |"), False, must="L5")
    run("block: 合意点に失敗した参加者の名前", sub("| 段階導入にする | codex, gemma4, claude |", "| 段階導入にする | codex, grok |"), False, must="L5")
    run("block: 相違点の根拠が空", sub("| codex: 導入の摩擦 / gemma4: 原価 |", "|  |"), False, must="L6")
    run("block: 未決点に実測タスクの列が無い", sub("| 事項 | 実測タスク |", "| 事項 | メモ |"), False, must="L4")
    run("block: 出典の無い事実", sub("— 出典: docs/metrics.md:14", "— 社内で聞いた"), False, must="L7")
    run("block: 時刻（15:00）は path:line と読まない", sub("— 出典: docs/metrics.md:14", "— 15:00 に聞いた"), False, must="L7")
    run("block: 採用した事実の見出しが無い", sub("## 採用した事実", "## メモ"), False, must="L7")
    rec = {"external": {"codex": True, "grok": True, "gemma4": False, "qwen": False},
           "ok": ["codex", "gemma4"], "failed": [{"lane": "grok", "reason": "capacity"}],
           "blocked": [{"lane": "qwen", "reason": "x"}]}
    run("block: 記録で失敗した lane が台帳の失敗に無い（--run）", GOOD, False, runs=[rec], must="L8")
    rec2 = {"external": {"codex": True, "grok": True, "gemma4": False}, "ok": ["codex"],
            "failed": [{"lane": "grok", "reason": "capacity"}, {"lane": "gemma4", "reason": "timeout"}], "blocked": []}
    run("block: 記録で成功していない lane を成功に数える（--run）", GOOD, False, runs=[rec2], must="L8")
    rec3 = {"external": {"codex": True, "grok": True, "gemma4": False}, "ok": ["codex", "gemma4"],
            "failed": [{"lane": "grok", "reason": "capacity"}], "blocked": []}
    run("pass: 記録と台帳が一致（--run・記録に無い claude は対象外）", GOOD, True, runs=[rec3])
    rec_sk = {"external": {"codex": True, "grok": True, "gemma4": False, "agy": True}, "ok": ["codex", "gemma4"],
              "failed": [{"lane": "grok", "reason": "capacity"}], "blocked": [],
              "skipped": [{"lane": "agy", "reason": "skipped: 利用枠の上限で 2026-10-10 06:26 まで呼ばない"}]}
    run("block: 上限・予算でスキップした lane が台帳の失敗に無い（--run）", GOOD, False, runs=[rec_sk], must="L8")
    run("代替手順: スキップした lane を理由つきで失敗に足すと通る（--run）",
        sub("参加者: 4 体中 3 体成功（codex, gemma4, claude）\n失敗: grok（capacity: usage limit — try again at 15:00）",
            "参加者: 5 体中 3 体成功（codex, gemma4, claude）\n失敗: grok（capacity: usage limit）, agy（skipped: 利用枠の上限で 2026-10-10 06:26 まで呼ばない）"),
        True, runs=[rec_sk])
    rec_r1 = {"external": {"codex": True, "grok": True, "gemma4": False}, "ok": ["gemma4"],
              "failed": [{"lane": "codex", "reason": "timeout"}, {"lane": "grok", "reason": "capacity"}], "blocked": []}
    run("pass: R1 で落ちても R2 で成功した lane は成功に数えてよい", GOOD, True, runs=[rec_r1, rec3])

    # 代替手順（エラーが案内する直し方）で通る
    one = sub("| 段階導入にする | codex, gemma4, claude |", "| なし | — |")
    one = one.replace("| 無料枠の有無 |", "| 段階導入にする | codex: 段階導入（単独） | 他は言及なし |\n| 無料枠の有無 |")
    run("代替手順: 1 人だけの合意を相違点へ移すと通る", one, True)
    nofact = sub("- 現行の月間利用者は 120 人 — 出典: docs/metrics.md:14\n", "")
    nofact = nofact.replace("| 継続率 | 2 週間の試験導入で週次継続率を測る |",
                            "| 継続率 | 2 週間の試験導入で週次継続率を測る |\n| 月間利用者 120 人の裏取り | 計測基盤から live で数える |")
    run("代替手順: 出典の無い事実を未決点（実測タスク）へ移すと通る", nofact, True)
    run("代替手順: 失敗の理由を書き足すと通る（L2）",
        sub("grok（capacity: usage limit — try again at 15:00）", "grok（timeout (900s)）"), True)
    run("代替手順: --run の失敗を台帳の失敗に足すと通る（L8）",
        sub("参加者: 4 体中 3 体成功（codex, gemma4, claude）\n失敗: grok（capacity: usage limit — try again at 15:00）",
            "参加者: 5 体中 3 体成功（codex, gemma4, claude）\n失敗: grok（capacity: usage limit）, qwen（secrecy: 1 件（money 1））"),
        True, runs=[rec])

    # CLI の終了コード（読めない = 2）
    import subprocess
    with tempfile.TemporaryDirectory() as t:
        good = os.path.join(t, "g.md")
        with open(good, "w", encoding="utf-8") as fh:
            fh.write(GOOD)
        empty = os.path.join(t, "e.md")
        open(empty, "w").close()
        me = os.path.abspath(__file__)
        rc = lambda *a: subprocess.run([sys.executable, me] + list(a), capture_output=True).returncode
        cases.append(("exit 0: 形の揃った台帳", rc(good) == 0, []))
        cases.append(("exit 2: 空のファイルを緑にしない", rc(empty) == 2, []))
        cases.append(("exit 2: 無いファイル", rc(os.path.join(t, "nope.md")) == 2, []))
        cases.append(("exit 2: 読めない run.json", rc(good, "--run", os.path.join(t, "nope.json")) == 2, []))

    for name, ok, fl in cases:
        print("  %s %s" % ("✅" if ok else "❌", name))
        if not ok:
            for f in fl:
                print("      %s" % f)
    passed = sum(1 for _, ok, _ in cases if ok)
    print("%s council-ledger-check self-test: %d/%d passed" % ("✅" if passed == len(cases) else "❌", passed, len(cases)))
    return 0 if passed == len(cases) else 1


def main(argv):
    p = argparse.ArgumentParser(prog="council-ledger-check.py")
    p.add_argument("ledger", nargs="?")
    p.add_argument("--run", action="append", default=[])
    p.add_argument("--json", action="store_true")
    p.add_argument("--self-test", action="store_true")
    a = p.parse_args(argv)
    if a.self_test:
        return self_test()
    if not a.ledger:
        print("❗ 台帳のパスが要る", file=sys.stderr)
        return 2
    try:
        with open(a.ledger, encoding="utf-8") as fh:
            text = fh.read()
    except (OSError, UnicodeDecodeError) as e:
        print("❗ 台帳を読めない（0 件ではなく不明）: %s (%s)" % (a.ledger, e), file=sys.stderr)
        return 2
    if not text.strip():
        print("❗ 台帳が空 — 検査が成立しない", file=sys.stderr)
        return 2
    try:
        runs = load_runs(a.run)
    except (OSError, ValueError) as e:
        print("❗ run.json を読めない: %s" % e, file=sys.stderr)
        return 2
    r = analyze(text, runs)
    if a.json:
        print(json.dumps(r, ensure_ascii=False, indent=2))
    else:
        print("── council-ledger-check: %s ──" % a.ledger)
        print("  参加者: %s 体中 %s 体成功 / 失敗の記載 %d 件 / 採用した事実 %d 件 / 突き合わせた run.json %d 本" % (
            r["participants_total"] if r["participants_total"] is not None else "❓",
            r["participants_ok"] if r["participants_ok"] is not None else "❓",
            len(r["failed"]), r["facts"], len(runs)))
        for f in r["fails"]:
            print("  ❌ " + f)
        print("%s 検査 8 項目（L1〜L8）で違反 %d 件" % ("✅" if not r["fails"] else "❌", len(r["fails"])))
    return 0 if not r["fails"] else 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
