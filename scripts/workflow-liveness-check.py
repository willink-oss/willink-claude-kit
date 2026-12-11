#!/usr/bin/env python3
"""workflow-liveness-check.py — secret を使う GitHub Actions の workflow が「静かに死んでいない」かを測る。

なぜ在るか:

  workflow が使う認証情報（Actions の secret に置いた token）が切れて、毎日の自動化が 10 日間・約 50 回
  連続で認証エラーで落ちていた。コードは何も変わっていないので diff にも CI の変更にも出ない。
  人が画面のボタンを押して初めて気づいた。証明書や外部 ID の「期限の台帳」はあったが、
  「今も認証に使えているか」は誰も測っていなかった。
  もう 1 つ: 同じ画面に赤が複数あったとき、1 つを説明できた理由で残りの赤も説明済みにした
  （1 つの原因を全部の原因に一般化した）。

何を測るか:
  - `.github/workflows/*.yml` のうち `secrets.<NAME>` を参照するもの（GITHUB_TOKEN は除く）を分母にする
  - run の履歴（gh run list の JSON）から **最後に成功した日** と **直近 N 件の結論** を読む
    schedule のある workflow: 最後の success から --max-gap-days を超えたら STALE・直近 N 件に success が無ければ ALL_FAILED
    手動だけの workflow    : 最後に結論の出た run が failure なら LAST_FAILED（成功で上書きされるまで赤）
    run が 0 件            : NO_RUNS（赤。動いた記録が無いものを生きているとは言わない）
    履歴を取れなかった     : UNMEASURED（赤にも緑にもしない。全部 UNMEASURED なら検査不成立）
  - secret ごとに、どの workflow が使っているかを出す（同じ secret の写しを別の保管庫に置いているなら、
    台帳の 1 行は **秘密の値ごとではなく保管場所ごと** に作り、更新するときは一緒に回す）
  - 赤は 1 行ずつ出す。1 行の理由で他の行を説明済みにしない

この engine は secret の値を読まない・更新しない（Level 3）。run の履歴だけを見る。
ネットワークには触れない: 履歴は --runs <file> で渡すか、--gh で gh CLI に取らせる（gh の認証は呼び出し側）。

usage:
  workflow-liveness-check.py --repo <checkout> --runs <runs.json> [--now 2026-11-10T00:00:00Z] [--json]
  workflow-liveness-check.py --repo <checkout> --gh <owner/name> [--limit 10]
  workflow-liveness-check.py --self-test

  runs.json: {"<workflow のファイル名>": [{"createdAt": "...Z", "conclusion": "success", "status": "completed"}, ...], ...}
             ファイル名の鍵が無い workflow は UNMEASURED

exit:
  0 = 全部 OK / 1 = 赤あり / 2 = 測れない（secret を使う workflow が 0 本・全部 UNMEASURED・引数誤り）
"""
import argparse
import json
import os
import re
import subprocess
import sys
import tempfile
from datetime import datetime, timezone

FAILURE = {"failure", "timed_out", "startup_failure"}
SECRET_RE = re.compile(r"secrets\.([A-Za-z_][A-Za-z0-9_]*)")


def scan_workflows(repo):
    """-> list of {file, secrets, schedule}。ディレクトリが読めなければ None。"""
    d = os.path.join(repo, ".github", "workflows")
    try:
        names = sorted(n for n in os.listdir(d) if n.endswith((".yml", ".yaml")))
    except OSError:
        return None
    out = []
    for n in names:
        try:
            with open(os.path.join(d, n), encoding="utf-8") as fh:
                txt = fh.read()
        except OSError:
            out.append({"file": n, "secrets": None, "schedule": None})
            continue
        sec = sorted({m for m in SECRET_RE.findall(txt) if m != "GITHUB_TOKEN"})
        if not sec:
            continue
        sched = re.search(r"^\s*schedule\s*:", txt, re.M) is not None
        out.append({"file": n, "secrets": sec, "schedule": sched})
    return out


def _ts(s):
    try:
        return datetime.strptime(s, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)
    except (TypeError, ValueError):
        return None


def judge(runs, schedule, now, max_gap_days=3, recent=5):
    """純関数。runs: 新しい順でなくてもよい。-> (verdict, detail)。"""
    if runs is None:
        return "UNMEASURED", "履歴を取れていない"
    done = [r for r in runs if r.get("status") == "completed" and r.get("conclusion")]
    done.sort(key=lambda r: r.get("createdAt") or "", reverse=True)
    if not runs:
        return "NO_RUNS", "run が 0 件"
    succ = [r for r in done if r.get("conclusion") == "success"]
    last_ok = _ts(succ[0]["createdAt"]) if succ else None
    if schedule:
        head = done[:recent]
        if head and not any(r.get("conclusion") == "success" for r in head):
            return "ALL_FAILED", "直近 {} 件に success が無い（最後の success: {}）".format(
                len(head), succ[0]["createdAt"] if succ else "記録なし")
        if last_ok is None:
            return "STALE", "success の記録が無い"
        gap = (now - last_ok).total_seconds() / 86400
        if gap > max_gap_days:
            return "STALE", "最後の success から {:.1f} 日（上限 {} 日）".format(gap, max_gap_days)
        return "OK", "最後の success: {}".format(succ[0]["createdAt"])
    if not done:
        return "UNMEASURED", "結論の出た run が無い（実行中だけ）"
    if done[0].get("conclusion") in FAILURE:
        return "LAST_FAILED", "最後の run が {}（{}）".format(done[0]["conclusion"], done[0].get("createdAt"))
    return "OK", "最後の run: {}".format(done[0].get("conclusion"))


def evaluate(wfs, runs_by_file, now, max_gap_days, recent):
    rows = []
    for w in wfs:
        if w["secrets"] is None:
            rows.append(dict(w, verdict="UNMEASURED", detail="workflow が読めない"))
            continue
        v, det = judge(runs_by_file.get(w["file"]), w["schedule"], now, max_gap_days, recent)
        rows.append(dict(w, verdict=v, detail=det))
    if not rows or all(r["verdict"] == "UNMEASURED" for r in rows):
        return 2, rows
    return (1 if any(r["verdict"] not in ("OK", "UNMEASURED") for r in rows) else 0), rows


def by_secret(rows):
    m = {}
    for r in rows:
        for s in r.get("secrets") or []:
            m.setdefault(s, []).append(r["file"])
    return m


def gh_runs(slug, wfs, limit):
    out = {}
    for w in wfs:
        try:
            p = subprocess.run(["gh", "run", "list", "-R", slug, "--workflow", w["file"], "--limit", str(limit),
                                "--json", "createdAt,conclusion,status,event"],
                               capture_output=True, text=True, timeout=60)
            out[w["file"]] = json.loads(p.stdout) if p.returncode == 0 else None
        except (OSError, ValueError, subprocess.TimeoutExpired):
            out[w["file"]] = None
    return out


def self_test():
    fails, n = [], [0]

    def t(name, exp, got):
        n[0] += 1
        ok = exp == got
        print("  {} {}{}".format("✅" if ok else "❌", name, "" if ok else " — expected={} got={}".format(exp, got)))
        if not ok:
            fails.append(name)

    now = datetime(2026, 1, 20, tzinfo=timezone.utc)

    def r(day, c):
        return {"createdAt": "2026-01-{:02d}T00:00:00Z".format(day), "conclusion": c, "status": "completed"}

    t("schedule: 最近の success は OK", "OK", judge([r(19, "success"), r(18, "failure")], True, now)[0])
    t("schedule: 直近 5 件が全部 failure は ALL_FAILED", "ALL_FAILED",
      judge([r(d, "failure") for d in range(15, 20)] + [r(1, "success")], True, now)[0])
    t("schedule: success から 3 日超は STALE", "STALE", judge([r(10, "success")], True, now)[0])
    t("run 0 件は NO_RUNS", "NO_RUNS", judge([], True, now)[0])
    t("履歴が取れていなければ UNMEASURED（赤に倒さない・0 件と混ぜない）", "UNMEASURED", judge(None, True, now)[0])
    t("手動: 最後が failure なら LAST_FAILED", "LAST_FAILED", judge([r(19, "failure"), r(10, "success")], False, now)[0])
    t("手動: 最後が success なら OK", "OK", judge([r(19, "success"), r(10, "failure")], False, now)[0])
    t("cancelled は failure に数えない", "OK", judge([r(19, "cancelled"), r(10, "success")], False, now)[0])

    root = tempfile.mkdtemp()
    wd = os.path.join(root, ".github", "workflows")
    os.makedirs(wd)
    with open(os.path.join(wd, "daily.yml"), "w") as fh:
        fh.write("on:\n  schedule:\n    - cron: '0 0 * * *'\njobs:\n  a:\n    env:\n      T: ${{ secrets.BOT_TOKEN }}\n")
    with open(os.path.join(wd, "pub.yml"), "w") as fh:
        fh.write("on: workflow_dispatch\njobs:\n  a:\n    env:\n      T: ${{ secrets.BOT_TOKEN }}\n      U: ${{ secrets.GITHUB_TOKEN }}\n")
    with open(os.path.join(wd, "ci.yml"), "w") as fh:
        fh.write("on: pull_request\njobs:\n  a:\n    env:\n      U: ${{ secrets.GITHUB_TOKEN }}\n")
    wfs = scan_workflows(root)
    t("分母は secret を使う workflow だけ（GITHUB_TOKEN だけのものは除く）", ["daily.yml", "pub.yml"], [w["file"] for w in wfs])
    t("schedule の有無を読む", [True, False], [w["schedule"] for w in wfs])
    t("secret ごとに使う workflow を出す（写しは保管場所ごとに回す）", {"BOT_TOKEN": ["daily.yml", "pub.yml"]},
      by_secret([dict(w, verdict="OK") for w in wfs]))
    rc, rows = evaluate(wfs, {"daily.yml": [r(d, "failure") for d in range(15, 20)], "pub.yml": [r(19, "success")]}, now, 3, 5)
    t("block: 1 本でも赤なら exit 1", 1, rc)
    t("赤は 1 行ずつ（他の行を説明済みにしない）", ["ALL_FAILED", "OK"], [x["verdict"] for x in rows])
    # 案内した代替手順: secret を直して再実行し、成功を実測すれば緑に戻る
    rc, _ = evaluate(wfs, {"daily.yml": [r(19, "success")] + [r(d, "failure") for d in range(15, 19)],
                           "pub.yml": [r(19, "success")]}, now, 3, 5)
    t("代替手順: 再実行して success を実測すれば exit 0", 0, rc)
    rc, _ = evaluate(wfs, {}, now, 3, 5)
    t("全部 UNMEASURED は exit 2（観測している顔をして一度も測っていない）", 2, rc)
    t("分母 0 本は exit 2", 2, evaluate([], {}, now, 3, 5)[0])
    t("workflows が無いリポは None", None, scan_workflows(os.path.join(root, "nope")))

    # 本体を子プロセスで起動して exit を確かめる（--runs の読み込みと終了コードまで通す）
    me = os.path.abspath(__file__)
    rp = os.path.join(root, "runs.json")

    def cli(runs):
        with open(rp, "w", encoding="utf-8") as fh:
            json.dump(runs, fh)
        return subprocess.run([sys.executable, me, "--repo", root, "--runs", rp, "--now", "2026-01-20T00:00:00Z"],
                              capture_output=True, text=True).returncode
    t("CLI block: schedule の直近が全部 failure なら exit 1", 1,
      cli({"daily.yml": [r(d, "failure") for d in range(15, 20)], "pub.yml": [r(19, "success")]}))
    t("CLI pass: 再実行して success を実測すれば exit 0", 0,
      cli({"daily.yml": [r(19, "success")], "pub.yml": [r(19, "success")]}))
    t("CLI: --runs も --gh も無ければ exit 2", 2,
      subprocess.run([sys.executable, me, "--repo", root], capture_output=True, text=True).returncode)

    print("workflow-liveness-check self-test: {} 件中 {} 件 NG".format(n[0], len(fails)))
    return 0 if not fails else 1


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--self-test", action="store_true")
    ap.add_argument("--repo", default=".")
    ap.add_argument("--runs")
    ap.add_argument("--gh")
    ap.add_argument("--limit", type=int, default=10)
    ap.add_argument("--max-gap-days", type=float, default=3)
    ap.add_argument("--recent", type=int, default=5)
    ap.add_argument("--now")
    ap.add_argument("--json", action="store_true")
    a = ap.parse_args(argv)
    if a.self_test:
        return self_test()
    if bool(a.runs) == bool(a.gh):
        print("--runs か --gh のどちらか 1 つを渡す", file=sys.stderr)
        return 2
    now = _ts(a.now) if a.now else datetime.now(timezone.utc)
    if now is None:
        print("--now は 2026-01-01T00:00:00Z の形", file=sys.stderr)
        return 2
    wfs = scan_workflows(a.repo)
    if wfs is None:
        print("❓ .github/workflows が読めない: {}".format(a.repo))
        return 2
    if a.runs:
        try:
            with open(a.runs, encoding="utf-8") as fh:
                runs = json.load(fh)
        except (OSError, ValueError):
            print("❓ --runs が読めない")
            return 2
    else:
        runs = gh_runs(a.gh, wfs, a.limit)
    rc, rows = evaluate(wfs, runs, now, a.max_gap_days, a.recent)
    if a.json:
        print(json.dumps({"rc": rc, "rows": rows, "by_secret": by_secret(rows)}, ensure_ascii=False))
        return rc
    red = [x for x in rows if x["verdict"] not in ("OK", "UNMEASURED")]
    unm = [x for x in rows if x["verdict"] == "UNMEASURED"]
    print("secret を使う workflow {} 本のうち 赤 {} 本・未計測 {} 本".format(len(rows), len(red), len(unm)))
    for x in rows:
        mark = {"OK": "✅", "UNMEASURED": "❓"}.get(x["verdict"], "🔴")
        print("  {} {:<11} {} — {}（secret: {}）".format(mark, x["verdict"], x["file"], x["detail"], ", ".join(x["secrets"] or [])))
    for s, fs in sorted(by_secret(rows).items()):
        print("  secret {} を使う workflow: {}".format(s, ", ".join(fs)))
    if rc == 2:
        print("❗ 検査が成立していない（分母 0 本か、全部未計測）")
    return rc


if __name__ == "__main__":
    sys.exit(main())
