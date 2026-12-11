#!/usr/bin/env python3
"""advisory-tally.py — advisory 発火ログの hook 別 / warn 別集計（原則 P1 B3・crew #760）

`.claude/logs/advisory-fires.jsonl`（post-commit-verify.sh 等が append する
gitignore 済みローカルログ）を読み、hook 別・warn 別に発火件数を集計する。
月次 /harness-review の「advisory 昇格審査」の一次資料になる。

1 行の形式（JSON）:
  {"ts":..,"hook":..,"commit_type":..,"lines":..,"files":..,"warn":..}

重要（空≠ゼロ件）:
  ログファイルが無い / 空の場合を「advisory ゼロ件だった」と即断しない。
  ファイル未生成は「観測継続 (0 fires)」と明示し exit0 で返す（壊れではない）。

止めた記録と誤停止率（K-072・止めたことは事故を防いだことではない）:
  fail-closed の hook が止めた回を `kind=block` で同じログに書き（`_advisory-log.sh <hook> <理由> kind=block`）、
  後から人かエージェントが `verdict=false_stop`（止める必要が無かった）/ `verdict=true_stop` を足した行を
  書くと、hook 別に「止めた N 回・判定済み M 回のうち誤停止 K 回」を出す。誤停止が多いゲートは回避が
  当たり前になる。未判定は誤停止にも正しい停止にも数えない（分母は判定済みだけ）。
  --max-false-rate R（0〜1）を渡すと、判定済み --min-judged 回（既定 5）以上の hook で誤停止率が R を超えたら exit 1。

usage:
  advisory-tally.py                 # 人間可読の集計を表示
  advisory-tally.py --max-false-rate 0.3 [--min-judged 5]   # 誤停止率の上限で落とす
  advisory-tally.py --json          # 機械可読（JSON）で集計を表示
  advisory-tally.py --self-test     # 決定論セルフテスト（exit0=PASS / 非0=FAIL）

環境変数:
  ADVISORY_LOG_FILE   集計対象ログの差し替え（既定: <repo>/.claude/logs/advisory-fires.jsonl）
"""

import json
import os
import sys
import tempfile

import os as _os_ph
import sys as _sys_ph
_sys_ph.path.insert(0, _os_ph.path.dirname(_os_ph.path.abspath(__file__)))
import _phroot  # harness: 検査対象ルート解決

REPO_ROOT = _phroot.target_root()
DEFAULT_LOG = os.path.join(REPO_ROOT, ".claude", "logs", "advisory-fires.jsonl")


def log_path():
    return os.environ.get("ADVISORY_LOG_FILE", DEFAULT_LOG)


def tally(path):
    """ログを集計して結果 dict を返す。

    戻り値:
      {
        "log": <path>, "exists": bool,
        "total": int,            # 正常にパースできた発火行数
        "malformed": int,        # JSON パース不能だった行数（空行は除外）
        "by_hook": {hook: n},
        "by_warn": {warn: n},
      }
    exists=False（ファイル無し）でも例外を投げず total=0 で返す。
    """
    result = {
        "log": path,
        "exists": os.path.exists(path),
        "total": 0,
        "malformed": 0,
        "by_hook": {},
        "by_warn": {},
        "blocks": {},            # {hook: {"n", "false_stop", "true_stop", "unjudged"}}
    }
    if not result["exists"]:
        return result

    with open(path, "r", encoding="utf-8") as fh:
        for raw in fh:
            line = raw.strip()
            if not line:
                continue  # 空行はスキップ（malformed に数えない）
            try:
                rec = json.loads(line)
            except (ValueError, TypeError):
                result["malformed"] += 1
                continue
            if not isinstance(rec, dict):
                result["malformed"] += 1
                continue
            hook = rec.get("hook", "unknown") or "unknown"
            if rec.get("kind") == "block":
                b = result["blocks"].setdefault(hook, {"n": 0, "false_stop": 0, "true_stop": 0, "unjudged": 0})
                b["n"] += 1
                v = rec.get("verdict")
                b[v if v in ("false_stop", "true_stop") else "unjudged"] += 1
                continue
            result["total"] += 1
            warn = rec.get("warn", "unknown") or "unknown"
            result["by_hook"][hook] = result["by_hook"].get(hook, 0) + 1
            result["by_warn"][warn] = result["by_warn"].get(warn, 0) + 1
    return result


def _sorted_desc(counts):
    # 件数降順 → 同数はキー昇順で安定化
    return sorted(counts.items(), key=lambda kv: (-kv[1], kv[0]))


def false_rates(r, min_judged=5):
    """hook 別の誤停止率。判定済みが min_judged 未満は None（測れていない・0 と混ぜない）。"""
    out = {}
    for hook, b in r.get("blocks", {}).items():
        judged = b["false_stop"] + b["true_stop"]
        out[hook] = (b["false_stop"] / judged) if judged >= min_judged else None
    return out


def render_blocks(r, min_judged=5):
    if not r.get("blocks"):
        return ["止めた記録（kind=block）: 0 行（hook が記録を書いていないなら誤停止率は測れていない）"]
    lines = ["止めた記録（hook 別・誤停止 = 止める必要が無かった）:"]
    rates = false_rates(r, min_judged)
    for hook, b in sorted(r["blocks"].items()):
        judged = b["false_stop"] + b["true_stop"]
        rate = rates[hook]
        lines.append("  {}: 止めた {} 回・判定済み {} 回のうち誤停止 {} 回（{}）・未判定 {} 回".format(
            hook, b["n"], judged, b["false_stop"],
            "誤停止率 {:.0%}".format(rate) if rate is not None else "判定済み {} 回未満で率は出さない".format(min_judged),
            b["unjudged"]))
    return lines


def render_human(r):
    lines = []
    lines.append("advisory-fire-tally — {}".format(r["log"]))
    if not r["exists"]:
        lines.append("ログ未生成・観測継続 (0 fires)。集計対象なし（欠如≠ゼロ件）。")
        return "\n".join(lines)
    lines.append("total fires: {}".format(r["total"]))
    if r["malformed"]:
        lines.append("malformed lines (skipped): {}".format(r["malformed"]))
    if r["total"] == 0:
        lines.append("ファイルは存在するが有効な発火行なし・観測継続 (0 fires)。")
        return "\n".join(lines)
    lines.append("")
    lines.append("by hook:")
    for hook, n in _sorted_desc(r["by_hook"]):
        lines.append("  {:>4}  {}".format(n, hook))
    lines.append("")
    lines.append("by warn:")
    for warn, n in _sorted_desc(r["by_warn"]):
        lines.append("  {:>4}  {}".format(n, warn))
    return "\n".join(lines)


def self_test():
    """hermetic セルフテスト。temp fixture で集計正当性と欠如耐性を assert する。"""
    failures = []

    # --- fixture: warn 2 種・計 3 行（hook も 2 種混在させる） ---
    fd, tmp = tempfile.mkstemp(suffix=".jsonl", prefix="advisory-tally-test-")
    os.close(fd)
    try:
        rows = [
            {"ts": "2026-07-04T00:00:00Z", "hook": "post-commit-verify",
             "commit_type": "feat", "lines": 900, "files": 3, "warn": "WARN-A"},
            {"ts": "2026-07-04T01:00:00Z", "hook": "post-commit-verify",
             "commit_type": "refactor", "lines": 810, "files": 2, "warn": "WARN-A"},
            {"ts": "2026-07-04T02:00:00Z", "hook": "pre-status-verify-guard",
             "commit_type": "docs", "lines": 40, "files": 1, "warn": "WARN-B"},
        ]
        with open(tmp, "w", encoding="utf-8") as fh:
            # 空行・壊れ行も混ぜて頑健性を確認（total には数えない/ malformed=1）
            fh.write("\n")
            for r in rows:
                fh.write(json.dumps(r) + "\n")
            fh.write("{ this is not valid json }\n")

        got = tally(tmp)
        if got["total"] != 3:
            failures.append("total expected 3, got {}".format(got["total"]))
        if got["malformed"] != 1:
            failures.append("malformed expected 1, got {}".format(got["malformed"]))
        if got["by_warn"] != {"WARN-A": 2, "WARN-B": 1}:
            failures.append("by_warn mismatch: {}".format(got["by_warn"]))
        if got["by_hook"] != {"post-commit-verify": 2, "pre-status-verify-guard": 1}:
            failures.append("by_hook mismatch: {}".format(got["by_hook"]))
        if not got["exists"]:
            failures.append("exists expected True for present fixture")

        # 降順ソートの先頭が最多 warn/hook であること
        top_warn = _sorted_desc(got["by_warn"])[0][0]
        if top_warn != "WARN-A":
            failures.append("top warn expected WARN-A, got {}".format(top_warn))
    finally:
        os.remove(tmp)

    # --- 止めた記録と誤停止率（K-072）: 本体を子プロセスで起動して exit を見る ---
    import subprocess
    fd, blk = tempfile.mkstemp(suffix=".jsonl", prefix="advisory-tally-block-")
    os.close(fd)
    try:
        with open(blk, "w", encoding="utf-8") as fh:
            fh.write(json.dumps({"hook": "pre-bash-safety", "warn": "x", "kind": "block", "verdict": "false_stop"}) + "\n")
            fh.write(json.dumps({"hook": "pre-bash-safety", "warn": "x", "kind": "block", "verdict": "false_stop"}) + "\n")
            fh.write(json.dumps({"hook": "pre-bash-safety", "warn": "x", "kind": "block", "verdict": "true_stop"}) + "\n")
            fh.write(json.dumps({"hook": "pre-bash-safety", "warn": "x", "kind": "block"}) + "\n")
            fh.write(json.dumps({"hook": "post-commit-verify", "warn": "W"}) + "\n")
        g = tally(blk)
        b = g["blocks"].get("pre-bash-safety", {})
        if (b.get("n"), b.get("false_stop"), b.get("true_stop"), b.get("unjudged")) != (4, 2, 1, 1):
            failures.append("block tally mismatch: {}".format(b))
        if g["total"] != 1:
            failures.append("block 行を advisory の発火に数えた: total={}".format(g["total"]))
        if false_rates(g, 3)["pre-bash-safety"] is None or abs(false_rates(g, 3)["pre-bash-safety"] - 2 / 3) > 1e-9:
            failures.append("誤停止率は判定済みだけを分母にする（2/3）")
        if false_rates(g, 5)["pre-bash-safety"] is not None:
            failures.append("判定済みが足りないのに率を出した")
        me = os.path.abspath(__file__)
        env = dict(os.environ, ADVISORY_LOG_FILE=blk)
        run = lambda *a: subprocess.run([sys.executable, me] + list(a), env=env, capture_output=True, text=True)
        p = run("--max-false-rate", "0.5", "--min-judged", "3")
        if p.returncode != 1 or "誤停止 2 回" not in p.stdout:
            failures.append("誤停止率が上限を超えても exit 1 にならない: rc={}".format(p.returncode))
        if run("--max-false-rate", "0.7", "--min-judged", "3").returncode != 0:
            failures.append("上限の内なら exit 0（止めすぎを直した後は通る）")
        if run("--max-false-rate", "0.5").returncode != 0:
            failures.append("判定済みが既定 5 回未満でも落とした（測れていないのを赤にした）")
        if run("--max-false-rate", "x").returncode != 2:
            failures.append("読めない上限で exit 2 にならない")
    finally:
        os.remove(blk)

    # --- 欠如パス: 例外を投げず exists=False / total=0 で返る ---
    missing = os.path.join(tempfile.gettempdir(), "advisory-tally-nonexistent-xyz.jsonl")
    if os.path.exists(missing):
        os.remove(missing)
    try:
        got_missing = tally(missing)
    except Exception as exc:  # noqa: BLE001
        failures.append("missing path raised: {!r}".format(exc))
        got_missing = None
    if got_missing is not None:
        if got_missing["exists"] is not False:
            failures.append("missing exists expected False")
        if got_missing["total"] != 0:
            failures.append("missing total expected 0, got {}".format(got_missing["total"]))
        if "観測継続" not in render_human(got_missing):
            failures.append("missing render should state 観測継続")

    if failures:
        sys.stderr.write("advisory-tally self-test: FAIL\n")
        for f in failures:
            sys.stderr.write("  - {}\n".format(f))
        return 1
    sys.stdout.write("advisory-tally self-test: PASS (3-line fixture + missing-path)\n")
    return 0


def main(argv):
    args = argv[1:]
    if "--self-test" in args:
        return self_test()

    def opt(name, default):
        if name in args:
            i = args.index(name)
            return args[i + 1] if i + 1 < len(args) else ""
        return default

    try:
        max_rate = opt("--max-false-rate", None)
        max_rate = float(max_rate) if max_rate is not None else None
        min_judged = int(opt("--min-judged", "5"))
        if max_rate is not None and not 0 <= max_rate <= 1:
            raise ValueError
    except ValueError:
        sys.stderr.write("❓ --max-false-rate は 0〜1、--min-judged は整数\n")
        return 2
    r = tally(log_path())
    if "--json" in args:
        r["false_rates"] = false_rates(r, min_judged)
        sys.stdout.write(json.dumps(r, ensure_ascii=False) + "\n")
    else:
        sys.stdout.write(render_human(r) + "\n" + "\n".join(render_blocks(r, min_judged)) + "\n")
    if max_rate is None:
        # 集計は常に成功扱い（欠如は壊れではない・fail-open 観測ツール）
        return 0
    over = sorted(h for h, v in false_rates(r, min_judged).items() if v is not None and v > max_rate)
    for h in over:
        sys.stdout.write("❌ {} の誤停止率が上限 {:.0%} を超えた — 止める条件を絞るか、advisory に下げるかを決める\n".format(h, max_rate))
    return 1 if over else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
