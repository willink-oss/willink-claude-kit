#!/usr/bin/env python3
"""worktree-residue-scan.py — 「まだ origin に無い成果」を、主 checkout ではなく全 worktree を分母に数える。

なぜ在るか:

  - 主 checkout は clean だったのに、並行セッションの調査が **別の worktree に未コミットのまま 6 時間** 残っていた。
  - 別の日には、別セッションが **ローカルのブランチに 8 commit 積んだまま push せず** 終わっていた。
    `git status` は clean（commit 済み）、worktree の未コミット走査も 0 件、開始時の ahead/behind も 0/0 —
    既存の検査をすべてすり抜け、端末が飛べば復元できない状態が 2.5 時間続いた。
  → 成果の所在は `git worktree list` を分母にし、worktree ごとに「未コミット」と「未 push」の両方を数える。
    救出したら、移した先と元が **blob hash で一致** することを確かめてから元を片付ける。

判定（worktree ごと）:
  DIRTY     未コミットの変更がある（追跡外のファイルも数える・ignore は数えない）
  UNPUSHED  HEAD に、どの remote にも無い commit がある（squash で merge 済みなら --merged-branches で SAFE にできる）
  SAFE      未コミットも未 push も無い
  MISSING   worktree の場所が無い（prunable）。中身は失われている可能性がある
  UNKNOWN   git が答えなかった（0 件と読み替えない）

usage:
  worktree-residue-scan.py [--repo .] [--merged-branches <file>] [--json]
  worktree-residue-scan.py same-blob <file-a> <file-b>      # 救出の確かめ（git hash-object の一致）
  worktree-residue-scan.py --self-test

  --merged-branches: PR が MERGED のブランチ名を 1 行 1 件（gh pr list --state merged --json headRefName で作る）。
                     squash merge では merge 済みの commit が main の祖先にならないので、ここで SAFE に倒す。
                     PR の状態が取れないなら渡さない（取れなかったことを SAFE に倒さない）。

exit:
  0 = 全部 SAFE / 1 = DIRTY・UNPUSHED・MISSING あり / 2 = 測れない（git が無い・worktree list が失敗・UNKNOWN あり）
  same-blob: 0 = 一致 / 1 = 不一致 / 2 = 読めない
"""
import argparse
import json
import os
import subprocess
import sys
import tempfile


def _git(cwd, *args):
    try:
        p = subprocess.run(["git", "-C", cwd] + list(args), capture_output=True, text=True, timeout=60)
    except (OSError, subprocess.TimeoutExpired):
        return None
    return p.stdout if p.returncode == 0 else None


def parse_worktrees(porcelain):
    """純関数。git worktree list --porcelain -> [{path, branch, prunable}]。"""
    out, cur = [], None
    for line in porcelain.splitlines():
        if line.startswith("worktree "):
            cur = {"path": line[len("worktree "):], "branch": None, "prunable": False, "bare": False}
            out.append(cur)
        elif cur is None:
            continue
        elif line.startswith("branch "):
            b = line[len("branch "):]
            cur["branch"] = b[len("refs/heads/"):] if b.startswith("refs/heads/") else b
        elif line.startswith("prunable"):
            cur["prunable"] = True
        elif line == "bare":
            cur["bare"] = True
    return out


def classify(exists, dirty, unpushed, branch, merged):
    """純関数。dirty / unpushed は数か None（不明）。"""
    if not exists:
        return "MISSING"
    if dirty is None or unpushed is None:
        return "UNKNOWN"
    if dirty > 0:
        return "DIRTY"
    if unpushed > 0 and not (branch and branch in merged):
        return "UNPUSHED"
    return "SAFE"


def scan(repo, merged):
    raw = _git(repo, "worktree", "list", "--porcelain")
    if raw is None:
        return None
    rows = []
    for w in parse_worktrees(raw):
        if w["bare"]:
            continue
        exists = os.path.isdir(w["path"]) and not w["prunable"]
        dirty = unpushed = None
        if exists:
            st = _git(w["path"], "status", "--porcelain")
            dirty = None if st is None else len([l for l in st.splitlines() if l.strip()])
            cnt = _git(w["path"], "rev-list", "--count", "HEAD", "--not", "--remotes")
            unpushed = int(cnt.strip()) if cnt and cnt.strip().isdigit() else None
        rows.append({"path": w["path"], "branch": w["branch"], "dirty": dirty, "unpushed": unpushed,
                     "verdict": classify(exists, dirty, unpushed, w["branch"], merged)})
    return rows


def rc_of(rows):
    if rows is None or not rows or any(r["verdict"] == "UNKNOWN" for r in rows):
        return 2
    return 1 if any(r["verdict"] != "SAFE" for r in rows) else 0


def same_blob(a, b):
    def h(p):
        try:
            p = subprocess.run(["git", "hash-object", "--", p], capture_output=True, text=True, timeout=60)
        except (OSError, subprocess.TimeoutExpired):
            return None
        return p.stdout.strip() if p.returncode == 0 and p.stdout.strip() else None
    ha, hb = h(a), h(b)
    if ha is None or hb is None:
        return 2, ha, hb
    return (0 if ha == hb else 1), ha, hb


def self_test():
    fails, n = [], [0]

    def t(name, exp, got):
        n[0] += 1
        ok = exp == got
        print("  {} {}{}".format("✅" if ok else "❌", name, "" if ok else " — expected={} got={}".format(exp, got)))
        if not ok:
            fails.append(name)

    por = "worktree /a\nHEAD x\nbranch refs/heads/main\n\nworktree /b\nHEAD y\nbranch refs/heads/feat/x\nprunable gitdir file points to non-existent location\n"
    ws = parse_worktrees(por)
    t("porcelain を読む", [("/a", "main", False), ("/b", "feat/x", True)], [(w["path"], w["branch"], w["prunable"]) for w in ws])
    t("未コミットは DIRTY", "DIRTY", classify(True, 2, 0, "x", set()))
    t("未 push は UNPUSHED", "UNPUSHED", classify(True, 0, 3, "x", set()))
    t("PR が MERGED のブランチは SAFE（squash の誤検出を避ける）", "SAFE", classify(True, 0, 3, "x", {"x"}))
    t("数が取れなければ UNKNOWN（0 件と読み替えない）", "UNKNOWN", classify(True, None, 0, "x", set()))
    t("場所が無ければ MISSING", "MISSING", classify(False, None, None, "x", set()))

    if _git(".", "--version") is None:
        print("  ❌ git が無い — self-test の実体の段を回せない")
        return 1
    root = tempfile.mkdtemp()
    origin, main = os.path.join(root, "origin.git"), os.path.join(root, "main")
    env_cfg = ["-c", "user.name=t", "-c", "user.email=selftest", "-c", "commit.gpgsign=false"]
    subprocess.run(["git", "init", "-q", "--bare", origin], check=True)
    subprocess.run(["git", "init", "-q", main], check=True)
    with open(os.path.join(main, "a.txt"), "w") as fh:
        fh.write("a\n")
    subprocess.run(["git", "-C", main] + env_cfg + ["add", "a.txt"], check=True)
    subprocess.run(["git", "-C", main] + env_cfg + ["commit", "-qm", "init"], check=True)
    subprocess.run(["git", "-C", main, "remote", "add", "origin", origin], check=True)
    subprocess.run(["git", "-C", main, "push", "-q", "origin", "HEAD:refs/heads/main"], check=True,
                   capture_output=True)
    subprocess.run(["git", "-C", main, "fetch", "-q", "origin"], check=True)
    rows = scan(main, set())
    t("pass: 主 checkout だけで clean・push 済みなら exit 0", 0, rc_of(rows))

    wt = os.path.join(root, "wt")
    subprocess.run(["git", "-C", main, "worktree", "add", "-q", "-b", "feat/x", wt], check=True, capture_output=True)
    with open(os.path.join(wt, "b.txt"), "w") as fh:
        fh.write("b\n")
    rows = scan(main, set())
    t("block: 主 checkout が clean でも別 worktree の未コミットで exit 1", (1, "DIRTY"),
      (rc_of(rows), [r for r in rows if r["branch"] == "feat/x"][0]["verdict"]))
    subprocess.run(["git", "-C", wt] + env_cfg + ["add", "b.txt"], check=True)
    subprocess.run(["git", "-C", wt] + env_cfg + ["commit", "-qm", "b"], check=True)
    rows = scan(main, set())
    t("block: commit しただけ（未 push）でも exit 1", (1, "UNPUSHED"),
      (rc_of(rows), [r for r in rows if r["branch"] == "feat/x"][0]["verdict"]))
    # 本体を子プロセスで起動して exit を確かめる（--repo の配線と終了コードまで通す）
    me = os.path.abspath(__file__)

    def cli(*args):
        return subprocess.run([sys.executable, me] + list(args), capture_output=True, text=True).returncode
    t("CLI block: 未 push の worktree があれば exit 1", 1, cli("--repo", main))
    # 案内した代替手順: push すれば通る
    subprocess.run(["git", "-C", wt, "push", "-q", "origin", "feat/x"], check=True, capture_output=True)
    t("代替手順: push すれば exit 0", 0, rc_of(scan(main, set())))
    t("CLI pass: push した後は exit 0", 0, cli("--repo", main))

    # same-blob（救出の確かめ）
    c = os.path.join(root, "copy.txt")
    with open(c, "w") as fh:
        fh.write("b\n")
    t("same-blob: 一致は 0", 0, same_blob(os.path.join(wt, "b.txt"), c)[0])
    with open(c, "w") as fh:
        fh.write("b \n")
    t("same-blob: 1 バイト違えば 1", 1, same_blob(os.path.join(wt, "b.txt"), c)[0])
    t("same-blob: 読めなければ 2", 2, same_blob(os.path.join(root, "nope"), c)[0])
    t("CLI same-blob: 1 バイト違えば exit 1", 1, cli("same-blob", os.path.join(wt, "b.txt"), c))
    t("git の無い場所は None（exit 2）", 2, rc_of(scan(os.path.join(root, "nope"), set())))

    print("worktree-residue-scan self-test: {} 件中 {} 件 NG".format(n[0], len(fails)))
    return 0 if not fails else 1


def main(argv=None):
    argv = sys.argv[1:] if argv is None else argv
    if argv[:1] == ["same-blob"]:
        if len(argv) != 3:
            print("same-blob <file-a> <file-b>", file=sys.stderr)
            return 2
        rc, ha, hb = same_blob(argv[1], argv[2])
        print("{} {}\n{} {}\n{}".format(ha, argv[1], hb, argv[2],
                                       {0: "✅ 一致", 1: "🔴 不一致（元を片付けない）", 2: "❓ 読めない"}[rc]))
        return rc
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--self-test", action="store_true")
    ap.add_argument("--repo", default=".")
    ap.add_argument("--merged-branches")
    ap.add_argument("--json", action="store_true")
    a = ap.parse_args(argv)
    if a.self_test:
        return self_test()
    merged = set()
    if a.merged_branches:
        try:
            with open(a.merged_branches, encoding="utf-8") as fh:
                merged = {l.strip() for l in fh if l.strip()}
        except OSError:
            print("❓ --merged-branches が読めない")
            return 2
    rows = scan(a.repo, merged)
    rc = rc_of(rows)
    if a.json:
        print(json.dumps({"rc": rc, "rows": rows}, ensure_ascii=False))
        return rc
    if rows is None:
        print("❓ git worktree list が失敗した（0 件ではなく不明）")
        return 2
    bad = [r for r in rows if r["verdict"] != "SAFE"]
    print("走査 worktree {} 本のうち 救う候補・不明 {} 本".format(len(rows), len(bad)))
    for r in rows:
        mark = {"SAFE": "✅", "UNKNOWN": "❓"}.get(r["verdict"], "🔴")
        print("  {} {:<8} {} [{}] 未コミット={} 未push={}".format(mark, r["verdict"], r["path"], r["branch"],
                                                                r["dirty"], r["unpushed"]))
    return rc


if __name__ == "__main__":
    sys.exit(main())
