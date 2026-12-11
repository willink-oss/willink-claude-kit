#!/usr/bin/env python3
"""merged-deployed-check.py — merge された commit が、本当に deploy されたかを deploy の記録から読む（merged ≠ deployed）。

なぜ在るか:

  - hosting の自動ビルドが止まっていて、merge しても本番が変わらなかった。merge を「完了」と報告していた。
  - deploy の workflow に `concurrency`（同じ group の古い実行を止める）があり、app を変える PR を続けて 2 本
    merge したら、1 本目の deploy が 2 本目に cancel され、2 本目は app の変更が無い（paths の絞りで deploy が
    動かない）ので、**どちらも本番に出なかった**。どちらの PR も merged で、CI も緑。
  - snapshot の commit（bot の commit）では deploy の workflow が起動しなかった。

判定（merge の commit 1 つについて）:
  DEPLOYED     その commit（か、それを祖先に持つ後の commit）の deploy が success
  PENDING      その commit の deploy が実行中（まだ決まっていない）
  CANCELLED    その commit の deploy が cancel され、後の success にも含まれていない（連続 merge の事故）
  NOT_DEPLOYED 対応する deploy が無い・失敗だけ
  UNMERGED     PR が merge されていない（対象外）
  UNKNOWN      記録を読めなかった（0 件と混ぜない）

この engine は deploy を **実行しない**（読むだけ）。再 deploy のコマンドは印字するだけで、実行は人が決める。
ネットワークには触れない: 記録は --events <file> で渡すか、--gh で gh CLI に取らせる。
「後の success に含まれるか」は git の祖先関係で見る（--git-dir に merge 先の checkout を渡す。渡さなければ
直接の一致だけを見る）。

usage:
  merged-deployed-check.py --merge-sha <sha> --events <runs.json> [--git-dir <checkout>] [--json]
  merged-deployed-check.py --gh <owner/name> --pr <N> --deploy-workflow <file.yml> [--git-dir <checkout>]
  merged-deployed-check.py --self-test

  runs.json: [{"headSha": "...", "conclusion": "success|failure|cancelled|...", "status": "completed|in_progress|queued",
               "createdAt": "..."}]  （gh run list --json headSha,conclusion,status,createdAt の形のまま）

exit:
  0 = DEPLOYED / PENDING / UNMERGED / 1 = NOT_DEPLOYED / CANCELLED / 2 = 測れない（引数・記録が読めない・UNKNOWN）

本番の URL が新しい版を返しているかは別に確かめる（scripts/liveness-verdict.py と、版の文字列の照合）。
"""
import argparse
import json
import os
import subprocess
import sys
import tempfile


def _sha(e):
    return str(e.get("headSha") or e.get("head_sha") or e.get("commitId") or "").strip().lower()


def classify(merge_sha, events, is_ancestor=None):
    """純関数。is_ancestor(a, b) -> True/False/None（a が b の祖先か）。"""
    m = (merge_sha or "").strip().lower()
    if not m or events is None:
        return "UNKNOWN", "merge の commit か記録が無い"
    mine = [e for e in events if _sha(e) and (_sha(e).startswith(m) or m.startswith(_sha(e)))]
    if any(e.get("conclusion") == "success" for e in mine):
        return "DEPLOYED", "この commit の deploy が success"
    if any(e.get("status") in ("in_progress", "queued", "waiting", "pending", "requested") for e in mine):
        return "PENDING", "この commit の deploy が実行中"
    if is_ancestor is not None:
        for e in events:
            s = _sha(e)
            if e.get("conclusion") == "success" and s and s != m and is_ancestor(m, s) is True:
                return "DEPLOYED", "後の commit {} の deploy（success）に含まれる".format(s[:12])
    if any(e.get("conclusion") == "cancelled" for e in mine):
        return "CANCELLED", "deploy が cancel され、後の success にも含まれていない（連続 merge で両方とも出ていない疑い）"
    if mine:
        return "NOT_DEPLOYED", "この commit の deploy は {} だけ".format(
            ", ".join(sorted({str(e.get("conclusion")) for e in mine})))
    return "NOT_DEPLOYED", "この commit の deploy が無い（起動していない・paths で絞られた・自動ビルドが止まっている）"


def git_is_ancestor(git_dir):
    def f(a, b):
        try:
            p = subprocess.run(["git", "-C", git_dir, "merge-base", "--is-ancestor", a, b],
                               capture_output=True, timeout=60)
        except (OSError, subprocess.TimeoutExpired):
            return None
        return {0: True, 1: False}.get(p.returncode)
    return f


def rc_of(v):
    return {"DEPLOYED": 0, "PENDING": 0, "UNMERGED": 0, "NOT_DEPLOYED": 1, "CANCELLED": 1}.get(v, 2)


def _gh_json(args):
    try:
        p = subprocess.run(["gh"] + args, capture_output=True, text=True, timeout=60)
        return json.loads(p.stdout) if p.returncode == 0 else None
    except (OSError, ValueError, subprocess.TimeoutExpired):
        return None


def self_test():
    fails, n = [], [0]

    def t(name, exp, got):
        n[0] += 1
        ok = exp == got
        print("  {} {}{}".format("✅" if ok else "❌", name, "" if ok else " — expected={} got={}".format(exp, got)))
        if not ok:
            fails.append(name)

    A, B = "a" * 40, "b" * 40
    ok = lambda s, c="success", st="completed": {"headSha": s, "conclusion": c, "status": st}
    t("pass: 同じ commit の success は DEPLOYED", "DEPLOYED", classify(A, [ok(A)])[0])
    t("短い sha でも一致する", "DEPLOYED", classify(A[:7], [ok(A)])[0])
    t("実行中は PENDING", "PENDING", classify(A, [ok(A, None, "in_progress")])[0])
    t("block: 記録が無ければ NOT_DEPLOYED", "NOT_DEPLOYED", classify(A, [ok(B)])[0])
    t("block: 失敗だけなら NOT_DEPLOYED", "NOT_DEPLOYED", classify(A, [ok(A, "failure")])[0])
    anc = lambda a, b: (a, b) == (A, B)
    no = lambda a, b: False
    t("block: cancel され後の success に含まれない = CANCELLED（連続 merge の事故）", "CANCELLED",
      classify(A, [ok(A, "cancelled"), ok(B, "skipped")], no)[0])
    t("後の commit の success に含まれていれば DEPLOYED", "DEPLOYED", classify(A, [ok(A, "cancelled"), ok(B)], anc)[0])
    t("祖先でない後の success は数えない", "CANCELLED", classify(A, [ok(A, "cancelled"), ok(B)], no)[0])
    t("記録が読めなければ UNKNOWN（exit 2）", 2, rc_of(classify(A, None)[0]))
    t("exit: NOT_DEPLOYED は 1", 1, rc_of("NOT_DEPLOYED"))

    # 実体: git の祖先関係（案内した代替手順 = 後の commit で deploy し直して success にすれば通る）
    root = tempfile.mkdtemp()
    cfg = ["-c", "user.name=t", "-c", "user.email=selftest", "-c", "commit.gpgsign=false"]
    try:
        subprocess.run(["git", "init", "-q", root], check=True)
        for i in (1, 2):
            with open(os.path.join(root, "f"), "w") as fh:
                fh.write(str(i))
            subprocess.run(["git", "-C", root] + cfg + ["add", "f"], check=True)
            subprocess.run(["git", "-C", root] + cfg + ["commit", "-qm", str(i)], check=True)
        shas = subprocess.run(["git", "-C", root, "rev-list", "--reverse", "HEAD"], capture_output=True, text=True,
                              check=True).stdout.split()
        f = git_is_ancestor(root)
        ev = [ok(shas[0], "cancelled"), ok(shas[1], "skipped")]
        t("実体: 2 本目の deploy が skipped なら 1 本目は CANCELLED", "CANCELLED", classify(shas[0], ev, f)[0])
        ev.append(ok(shas[1]))
        t("代替手順: 後の commit で deploy し直して success なら DEPLOYED", "DEPLOYED", classify(shas[0], ev, f)[0])
    except (OSError, subprocess.CalledProcessError):
        t("git が使える", True, False)

    # 本体を子プロセスで起動して exit を確かめる（--events の読み込みと終了コードまで通す）
    me = os.path.abspath(__file__)
    evp = os.path.join(root, "events.json")

    def cli(events):
        with open(evp, "w", encoding="utf-8") as fh:
            json.dump(events, fh)
        return subprocess.run([sys.executable, me, "--merge-sha", A, "--events", evp],
                              capture_output=True, text=True).returncode
    t("CLI pass: 同じ commit の success は exit 0", 0, cli([ok(A)]))
    t("CLI block: deploy の記録が無ければ exit 1", 1, cli([ok(B)]))
    t("CLI: --events も --gh も無ければ exit 2", 2,
      subprocess.run([sys.executable, me, "--merge-sha", A], capture_output=True, text=True).returncode)

    print("merged-deployed-check self-test: {} 件中 {} 件 NG".format(n[0], len(fails)))
    return 0 if not fails else 1


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--self-test", action="store_true")
    ap.add_argument("--merge-sha")
    ap.add_argument("--events")
    ap.add_argument("--gh")
    ap.add_argument("--pr", type=int)
    ap.add_argument("--deploy-workflow")
    ap.add_argument("--git-dir")
    ap.add_argument("--limit", type=int, default=50)
    ap.add_argument("--json", action="store_true")
    a = ap.parse_args(argv)
    if a.self_test:
        return self_test()
    sha, events = a.merge_sha, None
    if a.gh:
        if not (a.pr and a.deploy_workflow):
            print("--gh には --pr と --deploy-workflow が要る（何を deploy とみなすかを明示する）", file=sys.stderr)
            return 2
        pr = _gh_json(["pr", "view", str(a.pr), "-R", a.gh, "--json", "state,mergeCommit"])
        if pr is None:
            print("❓ PR を読めない（0 件ではなく不明）")
            return 2
        if pr.get("state") != "MERGED":
            print("UNMERGED — PR #{} は {}（対象外）".format(a.pr, pr.get("state")))
            return 0
        sha = (pr.get("mergeCommit") or {}).get("oid")
        events = _gh_json(["run", "list", "-R", a.gh, "--workflow", a.deploy_workflow, "--limit", str(a.limit),
                           "--json", "headSha,conclusion,status,createdAt"])
    elif a.events:
        try:
            with open(a.events, encoding="utf-8") as fh:
                events = json.load(fh)
        except (OSError, ValueError):
            events = None
    else:
        print("--events か --gh が要る", file=sys.stderr)
        return 2
    v, det = classify(sha, events, git_is_ancestor(a.git_dir) if a.git_dir else None)
    rc = rc_of(v)
    if a.json:
        print(json.dumps({"verdict": v, "detail": det, "merge_sha": sha, "events": len(events or [])}, ensure_ascii=False))
        return rc
    print("deploy の記録 {} 件を読んだ — {}: {}".format(len(events or []), v, det))
    if rc == 1:
        print("  再 deploy の例（実行はしない・決めるのは人）: gh workflow run <deploy の workflow> -R <owner/name> --ref main")
    return rc


if __name__ == "__main__":
    sys.exit(main())
