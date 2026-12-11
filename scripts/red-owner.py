#!/usr/bin/env python3
"""red-owner.py — 全件を走査するゲートの赤に「誰の赤か」を付ける（読み取りのみ・ゲートを緩めない）。

なぜ要るか:
  main で期限が切れた 1 件が、無関係な PR 4 本を赤にした。全件を走査するゲートは、その PR が触って
  いない赤まで出すので、赤が別の PR の請求書になる。PR を書いた人は自分の変更を疑って時間を使う。
  同じゲートを base（既定 origin/main）でも回し、赤の行ごとに「この PR で増えた」か「main 由来」かを付ける。

使い方:
  red-owner.py --cmd "<ゲートのコマンド>" [--base origin/main] [--root R] [--red-pattern RE] [--timeout SEC]
    ゲートを今の作業ツリー（root）と、base を git archive で展開した一時コピーの両方で回す。
    赤の行は --red-pattern（既定: ❌・🔴・FAIL・ERROR で始まる行）に当たる行。一時コピーのパスは同じ形に直して比べる。

exit（**緩めない**: ゲートが赤なら必ず 0 以外）:
  0 = ゲートが緑
  1 = この PR で増えた赤がある（または base では緑だった）
  3 = ゲートは赤だが、赤の行はすべて base にも在る（main 由来。直すのは main 側の担当）
  2 = 測れない（base を展開できない・ゲートが時間切れ）
"""

import argparse
import os
import re
import subprocess
import sys
import tempfile

RED_DEFAULT = r"^\s*(?:❌|🔴|FAIL\b|ERROR\b)"


def run_gate(cmd, cwd, timeout):
    try:
        r = subprocess.run(["bash", "-c", cmd], cwd=cwd, capture_output=True, text=True, timeout=timeout)
        return r.returncode, r.stdout + r.stderr
    except subprocess.TimeoutExpired:
        return None, ""


def red_lines(text, pattern, root):
    """純関数。赤の行を、置き場所のパスを <root> に直して集合で返す。"""
    rx = re.compile(pattern)
    out = set()
    for ln in text.splitlines():
        if rx.search(ln):
            out.add(ln.replace(root, "<root>").strip())
    return out


def classify(head_rc, head_red, base_rc, base_red):
    """純関数。(exit, この PR の赤, main 由来の赤)。"""
    if head_rc == 0:
        return 0, [], []
    mine = sorted(head_red - base_red)
    inherited = sorted(head_red & base_red)
    if mine or base_rc == 0:
        return 1, mine, inherited
    return 3, mine, inherited


def materialize(root, rev, dest):
    arc = subprocess.run(["git", "-C", root, "archive", "--format=tar", rev], capture_output=True, timeout=120)
    if arc.returncode != 0:
        return arc.stderr.decode("utf-8", "replace").strip()[:200] or "git archive が失敗"
    tar = subprocess.run(["tar", "-x", "-C", dest], input=arc.stdout, capture_output=True, timeout=120)
    return None if tar.returncode == 0 else "tar の展開が失敗"


def main_run(a):
    root = os.path.abspath(a.root)
    head_rc, head_out = run_gate(a.cmd, root, a.timeout)
    if head_rc is None:
        print("❓ ゲートが時間切れ（今の作業ツリー）— 測れていない")
        return 2
    if head_rc == 0:
        print(f"✅ ゲートは緑（{a.cmd}）")
        return 0
    with tempfile.TemporaryDirectory() as d:
        err = materialize(root, a.base, d)
        if err:
            print(f"❓ base {a.base} を展開できない: {err}（赤の持ち主を決められない・ゲートは赤 exit {head_rc}）")
            return 2
        base_rc, base_out = run_gate(a.cmd, d, a.timeout)
        if base_rc is None:
            print(f"❓ ゲートが時間切れ（base {a.base}）— 赤の持ち主を決められない")
            return 2
        base_red = red_lines(base_out, a.red_pattern, d)
    head_red = red_lines(head_out, a.red_pattern, root)
    rc, mine, inherited = classify(head_rc, head_red, base_rc, base_red)
    print(f"# red-owner — ゲート exit {head_rc}（base {a.base} では exit {base_rc}）・赤の行 {len(head_red)} 件のうち"
          f" この PR {len(mine)} / main 由来 {len(inherited)}")
    for ln in mine:
        print(f"  🔴 この PR    {ln}")
    for ln in inherited:
        print(f"  ⚪ main 由来  {ln}")
    if rc == 1 and not mine:
        print("  → 赤の行は base にも在るが、base ではゲートが緑だった（行に出ない理由で赤い）。この PR の赤として扱う")
    if rc == 3:
        print("  → 赤はすべて main 由来。この PR の変更を疑う前に、main を直す PR を別に出す（ゲートは赤のまま）")
    return rc


def self_test():
    ok = True

    def expect(name, cond):
        nonlocal ok
        print(("✅ " if cond else "❌ ") + name)
        ok = ok and cond

    expect("緑なら 0", classify(0, set(), 1, {"❌ a"})[0] == 0)
    expect("増えた赤は 1", classify(1, {"❌ a", "❌ b"}, 1, {"❌ a"})[:2] == (1, ["❌ b"]))
    expect("全部 base にも在れば 3（0 にはしない）", classify(1, {"❌ a"}, 1, {"❌ a"})[0] == 3)
    expect("base で緑なら行が同じでも 1", classify(1, {"❌ a"}, 0, {"❌ a"})[0] == 1)
    expect("一時コピーのパスを揃えて比べる", red_lines("❌ /tmp/x/f.py", RED_DEFAULT, "/tmp/x") == {"❌ <root>/f.py"})

    with tempfile.TemporaryDirectory() as T:
        def git(*args):
            return subprocess.run(["git", "-C", T] + list(args), capture_output=True, text=True)
        git("init", "-q")
        git("config", "user.email", "t@t")
        git("config", "user.name", "t")
        gate = os.path.join(T, "gate.sh")
        with open(gate, "w") as fh:
            fh.write("rc=0\nfor f in *.expired; do [ -e \"$f\" ] || continue; echo \"❌ 期限切れ $f\"; rc=1; done\nexit $rc\n")
        with open(os.path.join(T, "old.expired"), "w") as fh:
            fh.write("")
        git("add", "-A")
        git("commit", "-q", "-m", "base")
        me = os.path.abspath(__file__)
        run = lambda: subprocess.run([sys.executable, me, "--cmd", "bash gate.sh", "--base", "HEAD", "--root", T],
                                     capture_output=True, text=True)
        r = run()
        expect("本体: main にだけ在る赤は exit 3 で「main 由来」と出す（0 にしない）",
               r.returncode == 3 and "main 由来" in r.stdout and "この PR 0" in r.stdout)
        with open(os.path.join(T, "mine.expired"), "w") as fh:
            fh.write("")
        r = run()
        expect("本体: この PR で増えた赤は exit 1 で「この PR」と出す", r.returncode == 1 and "この PR    ❌ 期限切れ mine.expired" in r.stdout)
        os.remove(os.path.join(T, "mine.expired"))
        os.remove(os.path.join(T, "old.expired"))
        r = run()
        expect("本体: 案内どおり main 側を直すと exit 0", r.returncode == 0)
        r = subprocess.run([sys.executable, me, "--cmd", "false", "--base", "no-such-rev", "--root", T],
                           capture_output=True, text=True)
        expect("本体: base を展開できなければ exit 2", r.returncode == 2)
    print("self-test:", "OK" if ok else "NG")
    return 0 if ok else 1


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--cmd")
    ap.add_argument("--base", default="origin/main")
    ap.add_argument("--root", default=os.getcwd())
    ap.add_argument("--red-pattern", default=RED_DEFAULT)
    ap.add_argument("--timeout", type=int, default=900)
    ap.add_argument("--self-test", action="store_true")
    a = ap.parse_args()
    if a.self_test:
        return self_test()
    if not a.cmd:
        ap.error("--cmd が要る")
    return main_run(a)


if __name__ == "__main__":
    sys.exit(main())
