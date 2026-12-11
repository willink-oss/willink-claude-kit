#!/usr/bin/env python3
"""maker-checker-relay.py — 実装する者（Maker）と確かめる者（Checker）を分けたループの「止めてよいか」の判定。

なぜ在るか:

  実装した本人が自分でレビューして「直った」と言う形は、自己申告と同じで採点に使えない。そこで
  Maker（実装）と Checker（読み取り専用のレビュー）を分け、「Maker のテストが緑」かつ「Checker の指摘 0」で
  止める形を使ってきた。しかし **テストは Maker が書く**。Checker は読むだけで、別の前提からテストを書かない。
  テストと実装を同じ者が書くと、**同じ誤解で両方とも緑になる**（緑は 1 つの性質しか証明しない）。
  → Checker が **仕様から** 反例のテストを 1 本以上書き、それも緑になるまで止めない。

止めてよい（exit 0）条件 — 全部を満たす時だけ:
  1. Maker のテスト（--test）が exit 0
  2. Checker が書いた反例テストのファイル（--checker-tests の glob）が 1 本以上ある
  3. その反例テスト（--checker-test）が exit 0
  4. Checker の指摘の記録（--review-out）があり、ブロッキングの行（--blocker-pattern・既定 BLOCKER）が 0 件
  どれかが欠けたら exit 1（もう 1 周）。どの段で止まったかを 1 行で出す。

回し方（試行の上限は goal-loop.sh が数える）:
  bash scripts/goal-loop.sh --goal "<説明>" --max 3 --state .relay.state \\
    --check "$(python3 scripts/maker-checker-relay.py --print-check --test '<Maker のテスト>' \\
               --checker-tests 'tests/checker/*' --checker-test '<反例テストの実行>' --review-out review.out)"

usage:
  maker-checker-relay.py --gate --test <cmd> --checker-tests <glob> --checker-test <cmd> [--review-out review.out] [--blocker-pattern BLOCKER]
  maker-checker-relay.py --print-check <同じ引数>
  maker-checker-relay.py --self-test

exit（--gate）: 0 = 止めてよい / 1 = もう 1 周 / 2 = 引数の誤り
"""
import argparse
import glob
import os
import re
import shlex
import subprocess
import sys
import tempfile


def _run(cmd, cwd=None):
    try:
        return subprocess.run(cmd, shell=True, cwd=cwd, capture_output=True, timeout=1800).returncode
    except (OSError, subprocess.TimeoutExpired):
        return None


def gate(test, checker_glob, checker_test, review_out, blocker_pattern, cwd=None):
    """-> (ok, stage, detail)。段の順に見て、最初に欠けた段を返す。"""
    if not test or not checker_glob or not checker_test:
        return False, "args", "--test・--checker-tests・--checker-test は全部要る"
    if _run(test, cwd) != 0:
        return False, "maker", "Maker のテストが緑でない"
    files = [f for f in glob.glob(os.path.join(cwd or ".", checker_glob)) if os.path.isfile(f) and os.path.getsize(f) > 0]
    if not files:
        return False, "checker-tests", "Checker の反例テストが 0 本（Checker が仕様から 1 本以上書く）"
    if _run(checker_test, cwd) != 0:
        return False, "checker-test", "Checker の反例テストが緑でない（Maker の誤解を突いている可能性）"
    rp = os.path.join(cwd or ".", review_out)
    try:
        with open(rp, encoding="utf-8") as fh:
            txt = fh.read()
    except OSError:
        return False, "review", "Checker の指摘の記録が無い（レビュー前に完了にしない）"
    n = len([l for l in txt.splitlines() if re.search(blocker_pattern, l)])
    if n:
        return False, "review", "ブロッキングの指摘が {} 件".format(n)
    return True, "done", "Maker {} ／ 反例テスト {} 本 緑 ／ 指摘 0".format("緑", len(files))


def print_check(a):
    me = os.path.abspath(__file__)
    parts = ["python3", me, "--gate", "--test", a.test or "", "--checker-tests", a.checker_tests or "",
             "--checker-test", a.checker_test or "", "--review-out", a.review_out, "--blocker-pattern", a.blocker_pattern]
    return " ".join(shlex.quote(p) for p in parts)


def self_test():
    fails, n = [], [0]

    def t(name, exp, got):
        n[0] += 1
        ok = exp == got
        print("  {} {}{}".format("✅" if ok else "❌", name, "" if ok else " — expected={} got={}".format(exp, got)))
        if not ok:
            fails.append(name)

    d = tempfile.mkdtemp()
    os.makedirs(os.path.join(d, "checker"))

    def w(p, s):
        with open(os.path.join(d, p), "w", encoding="utf-8") as fh:
            fh.write(s)

    def g(test="true", cg="checker/*", ct="true", ro="review.out"):
        return gate(test, cg, ct, ro, "BLOCKER", cwd=d)[:2]

    t("引数が欠けたら止めない", (False, "args"), gate("true", "", "true", "r", "BLOCKER", cwd=d)[:2])
    t("Maker が赤なら止めない", (False, "maker"), g(test="false"))
    t("block: Maker 緑でも Checker の反例テストが 0 本なら止めない（同じ誤解で両方緑を防ぐ）", (False, "checker-tests"), g())
    w("checker/test_counter.sh", "# 仕様: 0 件の入力は 2 を返す\n")
    t("反例テストが赤なら止めない", (False, "checker-test"), g(ct="false"))
    t("レビューの記録が無ければ止めない", (False, "review"), g())
    w("review.out", "nit: 名前\nBLOCKER: 空入力で 0 を返している\n")
    t("ブロッキングの指摘があれば止めない", (False, "review"), g())
    # 案内した代替手順: 指摘を直し、記録から BLOCKER が消えれば止めてよい
    w("review.out", "nit: 名前\n")
    t("pass: 全段そろえば止めてよい", (True, "done"), g())
    w("checker/test_counter.sh", "")
    t("空の反例テストは数えない", (False, "checker-tests"), g())

    class A:
        test, checker_tests, checker_test, review_out, blocker_pattern = "true", "checker/*", "true", "review.out", "BLOCKER"
    s = print_check(A())
    t("print-check は --gate を呼ぶ 1 行", True, "--gate" in s and "--checker-test" in s)

    # 本体を子プロセスで起動して exit を確かめる（--gate の配線と終了コードまで通す）
    me = os.path.abspath(__file__)

    def cli(*extra):
        return subprocess.run([sys.executable, me, "--gate", "--test", "true", "--checker-tests", "checker/*",
                               "--checker-test", "true"] + list(extra), cwd=d, capture_output=True, text=True).returncode
    w("checker/test_counter.sh", "# 仕様: 0 件の入力は 2 を返す\n")
    w("review.out", "BLOCKER: 空入力で 0 を返している\n")
    t("CLI block: ブロッキングの指摘が残れば exit 1", 1, cli())
    w("review.out", "nit: 名前\n")
    t("CLI pass: 全段そろえば exit 0", 0, cli())
    t("CLI: 引数が欠けたら exit 2", 2,
      subprocess.run([sys.executable, me, "--gate"], cwd=d, capture_output=True, text=True).returncode)

    print("maker-checker-relay self-test: {} 件中 {} 件 NG".format(n[0], len(fails)))
    return 0 if not fails else 1


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--self-test", action="store_true")
    ap.add_argument("--gate", action="store_true")
    ap.add_argument("--print-check", action="store_true")
    ap.add_argument("--test")
    ap.add_argument("--checker-tests")
    ap.add_argument("--checker-test")
    ap.add_argument("--review-out", default="review.out")
    ap.add_argument("--blocker-pattern", default="BLOCKER")
    a = ap.parse_args(argv)
    if a.self_test:
        return self_test()
    if a.print_check:
        print(print_check(a))
        return 0
    if not a.gate:
        ap.print_help()
        return 2
    ok, stage, det = gate(a.test, a.checker_tests, a.checker_test, a.review_out, a.blocker_pattern)
    if stage == "args":
        print("❗ " + det, file=sys.stderr)
        return 2
    print("{} [{}] {}".format("✅ 止めてよい" if ok else "🔁 もう 1 周", stage, det))
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
