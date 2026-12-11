#!/usr/bin/env python3
"""report-head-check.py — 委譲した担当の「検査が通った」を、今の HEAD の結果かどうかで照らしてから push する。

なぜ在るか:
  背景で動かした担当が、前の回の make check のログに残った exit 0 を今の回の結果と読み違え、
  検査が終わる前に push した（後で同じ head で exit 0 を確かめたので実害は無かった）。
  「exit 0 だった」だけでは、どの commit の結果かが分からない。担当には結果を
    check=<コマンド> exit=<数> head=<sha>
  の 1 行で出させ、親は push の前にその head が今の HEAD と同じか、exit が 0 かをこの道具で照らす。

使い方:
  # 担当の側（終わりに必ず 1 行出す・ログの最後の行でなくてよい）
  make check; echo "check=make-check exit=$? head=$(git rev-parse HEAD)" >> report.txt
  # 親の側（push の前）
  python3 report-head-check.py --report report.txt [--repo .] [--check make-check]
  python3 report-head-check.py --self-test

  報告に結果の行が複数あれば**最後の行**を使う（前の回の行を読まない）。
exit 0 = 最後の結果の行が exit=0 で head が今の HEAD と同じ / 1 = 違う（head のずれ・exit が 0 でない）
     3 = 測れない（結果の行が無い・報告が読めない・git が読めない）
"""
import argparse
import contextlib
import io
import re
import subprocess
import sys
import tempfile
from pathlib import Path

LINE = re.compile(r"\bcheck=(\S+)\s+exit=(-?\d+)\s+head=([0-9a-f]{7,40})\b")


class Unmeasured(Exception):
    pass


def head(repo):
    r = subprocess.run(["git", "-C", str(repo), "rev-parse", "HEAD"], capture_output=True, text=True)
    if r.returncode:
        raise Unmeasured(f"git rev-parse HEAD が失敗: {r.stderr.strip()}")
    return r.stdout.strip()


def dirty(repo):
    r = subprocess.run(["git", "-C", str(repo), "status", "--porcelain", "--untracked-files=no"],
                       capture_output=True, text=True)
    return bool(r.stdout.strip())


def judge(report, repo, check=None):
    try:
        text = Path(report).read_text(encoding="utf-8", errors="replace")
    except OSError as e:
        raise Unmeasured(f"報告が読めない: {e}")
    rows = [m for m in LINE.finditer(text) if check is None or m.group(1) == check]
    if not rows:
        raise Unmeasured("結果の行（check=… exit=… head=…）が無い — 「通った」の文だけでは照らせない")
    name, code, sha = rows[-1].group(1), int(rows[-1].group(2)), rows[-1].group(3)
    now = head(repo)
    msgs = []
    if not now.startswith(sha):
        msgs.append(f"head がずれている: 報告 {sha[:12]}・今の HEAD {now[:12]}（前の回の結果か、後で commit した）")
    if code != 0:
        msgs.append(f"{name} の exit が {code}")
    if dirty(repo):
        msgs.append("追跡中のファイルに commit していない変更がある（結果はその変更を含まない）")
    return name, code, sha, now, msgs


def self_test():
    results = []

    def git(d, *a):
        subprocess.run(["git", "-C", str(d), *a], check=True, capture_output=True)

    def rc(rep, d, check=None):
        try:
            _n, _c, _s, _h, msgs = judge(rep, d, check)
            return 1 if msgs else 0
        except Unmeasured:
            return 3

    with tempfile.TemporaryDirectory() as d:
        d = Path(d)
        git(d, "init", "-q")
        git(d, "config", "user.email", "t@example.com")
        git(d, "config", "user.name", "t")
        (d / "a.txt").write_text("1\n")
        git(d, "add", "a.txt")
        git(d, "commit", "-qm", "one")
        h1 = head(d)
        rep = d.parent / (d.name + "-report.txt")
        rep.write_text(f"…\ncheck=make-check exit=0 head={h1}\n")
        results.append(("pass: 今の HEAD で exit 0", 0, rc(rep, d)))
        rep.write_text(f"check=make-check exit=2 head={h1}\n")
        results.append(("block: exit が 0 でない", 1, rc(rep, d)))
        (d / "a.txt").write_text("2\n")
        git(d, "commit", "-qam", "two")
        h2 = head(d)
        rep.write_text(f"check=make-check exit=0 head={h1}\n")
        results.append(("block: 前の回の exit 0（head がずれている）", 1, rc(rep, d)))
        rep.write_text(f"check=make-check exit=0 head={h1}\n…再実行…\ncheck=make-check exit=0 head={h2[:12]}\n")
        results.append(("案内どおり今の HEAD で回し直した最後の行で通る（短い sha でも）", 0, rc(rep, d)))
        rep.write_text(f"check=make-check exit=0 head={h2}\ncheck=make-check exit=1 head={h2}\n")
        results.append(("block: 最後の行を使う（後の回が赤）", 1, rc(rep, d)))
        rep.write_text(f"check=lint exit=0 head={h2}\ncheck=make-check exit=1 head={h1}\n")
        results.append(("--check で名前を選ぶ（lint は今の HEAD で 0）", 0, rc(rep, d, "lint")))
        rep.write_text(f"check=make-check exit=0 head={h2}\n")
        (d / "a.txt").write_text("3\n")
        results.append(("block: commit していない変更がある", 1, rc(rep, d)))
        git(d, "checkout", "-q", "--", "a.txt")
        rep.write_text("make check は通りました（exit 0）\n")
        results.append(("結果の行が無いのは測れない（文だけでは照らせない）", 3, rc(rep, d)))
        results.append(("報告が無いのは測れない", 3, rc(d / "none.txt", d)))
        rep.unlink()

    fails = [r for r in results if r[1] != r[2]]
    for label, want, got in results:
        print(f"{'✓' if want == got else '❌'} {label}: 期待 {want}・結果 {got}", file=sys.stderr)
    print(f"report-head-check --self-test: {len(results)} 件のうち不一致 {len(fails)} 件")
    return 1 if fails else 0


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--report")
    ap.add_argument("--repo", default=".")
    ap.add_argument("--check", help="使う結果の行の check= の名前（既定は最後の行）")
    ap.add_argument("--self-test", action="store_true")
    a = ap.parse_args()
    if a.self_test:
        return self_test()
    if not a.report:
        ap.error("--report が要る")
    try:
        name, code, sha, now, msgs = judge(a.report, a.repo, a.check)
    except Unmeasured as e:
        print(f"❗ report-head-check: {e}", file=sys.stderr)
        return 3
    for m in msgs:
        print(f"  ❌ {m}")
    if msgs:
        print("直し方: 今の HEAD で検査を回し直し、check=… exit=… head=$(git rev-parse HEAD) の行を足してから照らす",
              file=sys.stderr)
        return 1
    print(f"report-head-check: {name} exit=0・head {sha[:12]} = 今の HEAD {now[:12]}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
