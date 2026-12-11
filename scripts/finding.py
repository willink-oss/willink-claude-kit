#!/usr/bin/env python3
"""finding.py — consumer で出た「ハーネスの課題」を記録し、正本へ持ち帰る台帳エンジン
（単一ファイル・標準ライブラリのみ・Python 3.9+）

なぜ在るか:
  ハーネスは consumer（実案件）で使われて初めて壊れ方が分かる。だが作業中に気づいた
  「ゲートの誤検知」「見逃し」「標準の抜け」は、その場で書き留めないと消える。
  書き留めた先が consumer の中に閉じていると正本に還流しない。
  このエンジンは **記録（consumer）→ 持ち帰り（正本の台帳へ PR）→ triage → 昇格** の
  最初の 2 段を機械化し、台帳の整合を決定論で検査する。

consumer 側（作業中に 1 行ずつ）:
  python3 <engines>/finding.py add --kind false-positive --component pre-commit-shell-lint.sh \\
      --summary "..." --evidence "<コマンド> → exit N" [--stage ios] [--severity block]
  python3 <engines>/finding.py list [--status open] [--json]
  python3 <engines>/finding.py stats [--json]
  python3 <engines>/finding.py check [--check]                 台帳の整合（schema / id 重複 / URL 禁止）
  python3 <engines>/finding.py sync [--harness <正本の clone>] [--apply | --push]
      --harness が無ければ .claude/settings.json の marketplace（source=git）の url から正本を
      一時 clone する（consumer の Claude が clone 無しで --push まで回せる・2026-09-17）
  python3 <engines>/finding.py pull [--harness <正本の clone>] [--apply] [--check]
      正本側の triage（status / resolution）を consumer の同 id へ写す（sync は片方向だった）。
      正本で付け替えた id（origin_id）は consumer の id も付け替え、正本だけにある同じ consumer の行も写す
      （consumer の次の id が正本の行とぶつからないように）。--check は写すものが 1 件でもあれば exit 1

正本側:
  python3 scripts/finding.py check --file findings/consumer-findings.jsonl --check
  python3 scripts/finding.py triage --file findings/consumer-findings.jsonl \\
      --id <consumer>/<id> --status fixed --pr 26
  python3 scripts/finding.py intake [--apply] [--json]   consumer が push した learn/findings-* を
      1 つにまとめる（台帳だけを変えたブランチの、main に無い行を足す。CI の findings-intake が回す・2026-10-20）
  python3 scripts/finding.py intake --from-ledger <consumer の clone>/.claude/harness-findings.jsonl \
      [--apply] [--check]   consumer の台帳を正本側から直接読む（consumer からの sync が分類器に外部書込として
      止められる時の正規の道・2026-11-10）。id が正本の別の行とぶつかれば付け替えて origin_id に元の id を残し、
      読み替え表を出す。正本の判定が consumer に写っていない行（status のずれ）も数える
  python3 scripts/finding.py --self-test                hermetic（tmp のみ・実源に触れない）

台帳の 1 行（JSON Lines）:
  id            f-YYYY-MM-DD-NNN（consumer 内で一意。正本では consumer/id が鍵）
  consumer      コードネーム（org/repo のパスや URL は書けない）
  at            UTC ISO-8601
  kind          false-positive | missed | gap | friction | standards | bug-pattern | docs | security
                （security は開発標準 §19-4 の上限で数える: open の 5% 以下・重い 1 件は 14 日以内に直す）
  component     どのゲート / skill / engine / 標準の節か（例: pre-commit-shell-lint.sh, install.sh, §8）
  summary       1 行・200 字以内
  evidence      コマンドと exit code、または観測できた事実。false-positive / missed / bug-pattern では必須
  stage         design | api | ios | web | ci | ops（任意）
  severity      block | warn | info（既定 warn）
  status        open | triaged | fixed | promoted | wontfix
  resolution    {pr, promoted_to, note}（正本側の triage で入る）
  harness_commit  記録時の .claude/willink-kit/SOURCE.md の commit（取れなければ「不明」）
  synced_at     正本へ持ち帰った UTC 日時（consumer 側だけ）。**ある行は正本の main に無くても再度持ち帰らない**
  pulled_at     正本の triage を pull で写した UTC 日時（consumer 側だけ）
  origin_id     取り込みで id を付け替えた時の consumer の元の id（f-YYYY-MM-DD-NNN・任意）
  card          ナレッジのカードの種類（2026-11-10・任意・無ければ harness-issue）:
                incident（障害）| known-issue（既知の課題）| runbook（操作手順）| pitfall（実装の落とし穴）
                | harness-issue（ハーネスの課題）| decision（決定・adr が要る）
  adr           決定のカードが指す ADR（例 ADR-NNN か docs/adr/0001-x.md・URL は書けない）
  raw_ref       顧客名・URL・金額を含む生の記録の在処（各リポの docs/knowledge/<id>・id で指すだけ）

Exit（check）: 0 = 違反なし / 1 = 違反あり（--check 時） / 2 = 台帳が無い（--allow-missing で 0）
"""
import argparse
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
from datetime import datetime, timezone

KINDS = ("false-positive", "missed", "gap", "friction", "standards", "bug-pattern", "docs", "security")
STATUSES = ("open", "triaged", "fixed", "promoted", "wontfix")
SEVERITIES = ("block", "warn", "info")
STAGES = ("design", "api", "ios", "web", "ci", "ops")
EVIDENCE_REQUIRED = {"false-positive", "missed", "bug-pattern"}
# ナレッジのカード（運営側の決定 2026-10-19・2026-11-10 の P1）。台帳の 1 行を広げた形で、同じ check で守る。card の無い行は harness-issue と読む
CARDS = ("incident", "known-issue", "runbook", "pitfall", "harness-issue", "decision")
CARD_EVIDENCE_REQUIRED = {"incident"}          # 障害は観測した事実が無いとカードにしない
ADR_RE = re.compile(r"^(ADR-\d{2,4}|[A-Za-z0-9_][A-Za-z0-9_./-]*\.md)$")
RAW_REF_RE = re.compile(r"^(docs/knowledge/)?[A-Za-z0-9][A-Za-z0-9_.-]*$")
ID_RE = re.compile(r"^f-\d{4}-\d{2}-\d{2}-\d{3}$")
URL_RE = re.compile(r"https?://", re.I)
REPO_PATH_RE = re.compile(r"\b[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+\.git\b|\bgithub\.com\b", re.I)
CRED_RE = re.compile(r"gh[pousr]_[A-Za-z0-9]{16,}|github_pat_[A-Za-z0-9_]{20,}|sk-[A-Za-z0-9]{20,}|sbp_[a-f0-9]{20,}")
SUMMARY_MAX = 200
HARNESS_LEDGER = os.path.join("findings", "consumer-findings.jsonl")
CONSUMER_LEDGER = os.path.join(".claude", "harness-findings.jsonl")
SOURCE_MD = os.path.join(".claude", "willink-kit", "SOURCE.md")


# ───────────────────────── 基本 ─────────────────────────

def now_utc():
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def git_toplevel(cwd=None):
    """git の toplevel。無ければ None（推測しない）。"""
    r = subprocess.run(["git", "rev-parse", "--show-toplevel"], cwd=cwd,
                       capture_output=True, text=True, check=False)
    if r.returncode != 0:
        return None
    return r.stdout.strip() or None


def resolve_root(opts):
    root = getattr(opts, "root", None) or os.environ.get("PH_TARGET_ROOT")
    if root:
        return os.path.abspath(root)
    return git_toplevel() or os.getcwd()


def resolve_file(opts, root):
    """--file > PH_FINDINGS_FILE > 正本の台帳（在れば） > consumer の台帳。"""
    if getattr(opts, "file", None):
        return os.path.abspath(opts.file)
    if os.environ.get("PH_FINDINGS_FILE"):
        return os.path.abspath(os.environ["PH_FINDINGS_FILE"])
    h = os.path.join(root, HARNESS_LEDGER)
    if os.path.isfile(h):
        return h
    return os.path.join(root, CONSUMER_LEDGER)


def read_ledger(path):
    """(rows, parse_errors)。rows は (lineno, dict)。壊れた行は errors に回し、読める行は活かす。"""
    rows, errors = [], []
    if not os.path.isfile(path):
        return rows, errors
    with open(path, encoding="utf-8") as f:
        for i, line in enumerate(f, 1):
            s = line.strip()
            if not s:
                continue
            try:
                obj = json.loads(s)
            except ValueError as e:
                errors.append((i, "JSON として読めない: {}".format(e)))
                continue
            if not isinstance(obj, dict):
                errors.append((i, "オブジェクトでない"))
                continue
            rows.append((i, obj))
    return rows, errors


def write_ledger(path, objs):
    os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        for o in objs:
            f.write(json.dumps(o, ensure_ascii=False, sort_keys=True) + "\n")
    os.replace(tmp, path)


def append_ledger(path, objs):
    os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
    with open(path, "a", encoding="utf-8") as f:
        for o in objs:
            f.write(json.dumps(o, ensure_ascii=False, sort_keys=True) + "\n")


def key_of(o):
    return "{}/{}".format(o.get("consumer", "?"), o.get("id", "?"))


def harness_commit_from_source(root):
    """consumer の SOURCE.md から commit を読む。無ければ「不明」（空欄にしない）。"""
    p = os.path.join(root, SOURCE_MD)
    if not os.path.isfile(p):
        return "不明"
    with open(p, encoding="utf-8") as f:
        for line in f:
            m = re.match(r"^\|\s*commit\s*\|\s*`?([0-9a-f]{40}|不明[^|`]*)`?\s*\|", line.strip())
            if m:
                return m.group(1)
    return "不明"


# ───────────────────────── 検査 ─────────────────────────

def validate(o):
    """1 行の違反を list で返す（空なら OK）。"""
    v = []
    for k in ("id", "consumer", "at", "kind", "component", "summary", "status"):
        if not str(o.get(k, "")).strip():
            v.append("{} が空".format(k))
    if o.get("id") and not ID_RE.match(str(o["id"])):
        v.append("id の形式が f-YYYY-MM-DD-NNN でない: {}".format(o["id"]))
    c = str(o.get("consumer", ""))
    if "/" in c or URL_RE.search(c) or " " in c:
        v.append("consumer はコードネームだけ（/・空白・URL 不可）: {}".format(c))
    if o.get("kind") not in KINDS:
        v.append("kind が語彙外: {}".format(o.get("kind")))
    if o.get("status") not in STATUSES:
        v.append("status が語彙外: {}".format(o.get("status")))
    if o.get("severity", "warn") not in SEVERITIES:
        v.append("severity が語彙外: {}".format(o.get("severity")))
    if o.get("stage") is not None and o.get("stage") not in STAGES:
        v.append("stage が語彙外: {}".format(o.get("stage")))
    s = str(o.get("summary", ""))
    if len(s) > SUMMARY_MAX:
        v.append("summary が {} 字（上限 {}）".format(len(s), SUMMARY_MAX))
    if "\n" in s:
        v.append("summary に改行")
    if o.get("kind") in EVIDENCE_REQUIRED and not str(o.get("evidence", "")).strip():
        v.append("kind={} は evidence 必須（コマンドと exit code）".format(o.get("kind")))
    card = o.get("card")
    if card is not None and card not in CARDS:
        v.append("card が語彙外: {}（{}）".format(card, " | ".join(CARDS)))
    if card == "decision" and not str(o.get("adr", "") or "").strip():
        v.append("card=decision は adr 必須（ADR へのリンクだけを持つ）")
    if card in CARD_EVIDENCE_REQUIRED and not str(o.get("evidence", "")).strip():
        v.append("card={} は evidence 必須（観測した事実）".format(card))
    if o.get("adr") is not None and not ADR_RE.match(str(o.get("adr"))):
        v.append("adr は ADR-NNN か リポ内の .md のパス: {}".format(o.get("adr")))
    if o.get("raw_ref") is not None and not RAW_REF_RE.match(str(o.get("raw_ref"))):
        v.append("raw_ref は docs/knowledge/<id> か <id>（生の記録は各リポに置き id で指す）: {}".format(o.get("raw_ref")))
    if o.get("origin_id") is not None:
        if not ID_RE.match(str(o.get("origin_id"))):
            v.append("origin_id の形式が f-YYYY-MM-DD-NNN でない: {}".format(o.get("origin_id")))
        elif o.get("origin_id") == o.get("id"):
            v.append("origin_id が id と同じ（付け替えていないなら書かない）")
    for k in ("summary", "evidence", "expected", "actual", "component", "adr", "raw_ref"):
        t = str(o.get(k, "") or "")
        if URL_RE.search(t):
            v.append("{} に URL（台帳にリンクを置かない・場所が漏れる）".format(k))
        if REPO_PATH_RE.search(t):
            v.append("{} にリポジトリのパス（org/repo は書かない）".format(k))
        if CRED_RE.search(t):
            v.append("{} に認証情報らしき文字列".format(k))
    st = o.get("status")
    res = o.get("resolution") or {}
    if st in ("fixed", "promoted") and not (res.get("pr") or res.get("promoted_to")):
        v.append("status={} は resolution.pr か promoted_to が要る".format(st))
    return v


def check_ledger(path, allow_missing=False):
    """dict: {exists, total, parse_errors, violations[], dup_keys[]}"""
    rows, perr = read_ledger(path)
    out = {"file": path, "exists": os.path.isfile(path), "total": len(rows),
           "parse_errors": [{"line": i, "issue": m} for i, m in perr],
           "violations": [], "dup_keys": []}
    seen, seen_origin = {}, {}
    for i, o in rows:
        k = key_of(o)
        if k in seen:
            out["dup_keys"].append({"key": k, "lines": [seen[k], i]})
        else:
            seen[k] = i
        if o.get("origin_id"):
            ok_ = "{}/{}".format(o.get("consumer", "?"), o["origin_id"])
            if ok_ in seen_origin:      # 1 つの元の id を 2 行へ付け替えると、consumer へ逆写しする先が決まらない
                out["dup_keys"].append({"key": "origin " + ok_, "lines": [seen_origin[ok_], i]})
            else:
                seen_origin[ok_] = i
        for issue in validate(o):
            out["violations"].append({"line": i, "key": k, "issue": issue})
    out["n_issues"] = len(out["violations"]) + len(out["parse_errors"]) + len(out["dup_keys"])
    return out


def cmd_check(opts):
    root = resolve_root(opts)
    path = resolve_file(opts, root)
    r = check_ledger(path)
    if opts.json:
        print(json.dumps(r, ensure_ascii=False, indent=2))
    else:
        if not r["exists"]:
            print("❗ 台帳が無い: {}（0 件ではなく未作成）".format(path))
        else:
            print("[finding check] {}".format(path))
            print("  走査 {} 行 / 読めない {} / id 重複 {} / 違反 {}".format(
                r["total"], len(r["parse_errors"]), len(r["dup_keys"]), len(r["violations"])))
            for e in r["parse_errors"]:
                print("  ❌ L{}: {}".format(e["line"], e["issue"]))
            for d in r["dup_keys"]:
                print("  ❌ 重複 {} (L{} / L{})".format(d["key"], *d["lines"]))
            for v in r["violations"]:
                print("  ❌ L{} {}: {}".format(v["line"], v["key"], v["issue"]))
            if r["n_issues"] == 0:
                print("  ✅ 違反なし（{} 行を検査）".format(r["total"]) if r["total"] else "  ℹ️  0 行（ファイルは存在）")
    if not r["exists"]:
        return 0 if opts.allow_missing else 2
    if opts.check and r["n_issues"] > 0:
        return 1
    return 0


# ───────────────────────── add / list / stats ─────────────────────────

def next_id(rows, day):
    prefix = "f-{}-".format(day)
    n = 0
    for _, o in rows:
        i = str(o.get("id", ""))
        if i.startswith(prefix):
            try:
                n = max(n, int(i[len(prefix):]))
            except ValueError:
                pass
    return "{}{:03d}".format(prefix, n + 1)


def main_checkout_name(root):
    """worktree なら主 checkout の dir 名（git の共通の .git の親）。git でなければ None。"""
    r = subprocess.run(["git", "rev-parse", "--path-format=absolute", "--git-common-dir"], cwd=root,
                       capture_output=True, text=True, check=False)
    common = r.stdout.strip() if r.returncode == 0 else ""
    if not common or os.path.basename(common.rstrip(os.sep)) != ".git":
        return None                     # bare や別の置き方は推測しない
    return os.path.basename(os.path.dirname(common.rstrip(os.sep))) or None


def default_consumer(root, rows):
    """(名, どこから)。--consumer / PH_CONSUMER が無い時の既定。
    worktree（例 ~/.cache/<repo>-wt-x）で add すると dir 名が consumer 名になり、台帳の名とずれた（f-2026-09-14-002）。
    台帳に既にある名が 1 つならそれ、無ければ主 checkout の dir 名、それも取れなければ dir 名。"""
    names = sorted({str(o.get("consumer")) for _, o in rows if o.get("consumer")})
    if len(names) == 1:
        return names[0], "台帳の既存の名"
    m = main_checkout_name(root)
    if m:
        return m, "主 checkout の dir 名"
    return os.path.basename(root.rstrip(os.sep)), "dir 名"


def cmd_add(opts):
    root = resolve_root(opts)
    path = resolve_file(opts, root)
    rows, perr = read_ledger(path)
    if perr:
        print("❗ 台帳に読めない行が {} 件ある。先に check で直す: {}".format(len(perr), path), file=sys.stderr)
        return 1
    if opts.consumer or os.environ.get("PH_CONSUMER"):
        consumer, why = opts.consumer or os.environ.get("PH_CONSUMER"), "指定"
    else:
        consumer, why = default_consumer(root, rows)
    at = now_utc()
    o = {
        "id": next_id(rows, at[:10]),
        "consumer": consumer,
        "at": at,
        "kind": opts.kind,
        "component": opts.component,
        "summary": opts.summary.strip(),
        "evidence": (opts.evidence or "").strip(),
        "severity": opts.severity,
        "status": "open",
        "harness_commit": harness_commit_from_source(root),
        "synced_at": None,
    }
    if opts.stage:
        o["stage"] = opts.stage
    if opts.expected:
        o["expected"] = opts.expected.strip()
    if opts.actual:
        o["actual"] = opts.actual.strip()
    for f in ("card", "adr", "raw_ref"):
        if getattr(opts, f, None):
            o[f] = getattr(opts, f).strip()
    issues = validate(o)
    if issues:
        print("❌ 記録しない（違反 {} 件）:".format(len(issues)), file=sys.stderr)
        for i in issues:
            print("   - " + i, file=sys.stderr)
        return 1
    append_ledger(path, [o])
    print("✅ 記録した {}  → {}（台帳 {} 行・consumer 名は{}）".format(key_of(o), path, len(rows) + 1, why))
    return 0


def cmd_list(opts):
    root = resolve_root(opts)
    path = resolve_file(opts, root)
    rows, _ = read_ledger(path)
    objs = [o for _, o in rows if not opts.status or o.get("status") == opts.status]
    if opts.json:
        print(json.dumps(objs, ensure_ascii=False, indent=2))
        return 0
    print("[finding list] {}  {} 行中 {} 件{}".format(
        path, len(rows), len(objs), "（status={}）".format(opts.status) if opts.status else ""))
    for o in objs:
        print("  {:<9} {:<14} {:<28} {}".format(o.get("status", "?"), o.get("kind", "?"),
                                              str(o.get("component", "?"))[:28], o.get("summary", "")))
        # synced の印は consumer の台帳にだけ意味がある（正本の行は synced_at 自体を持たない）
        mark = ("synced" if o.get("synced_at") else "unsynced") if "synced_at" in o else ""
        print("           {}  {}".format(key_of(o), mark).rstrip())
    return 0


def tally(objs, field):
    d = {}
    for o in objs:
        k = str(o.get(field, "-"))
        d[k] = d.get(k, 0) + 1
    return dict(sorted(d.items(), key=lambda kv: (-kv[1], kv[0])))


def cmd_stats(opts):
    root = resolve_root(opts)
    path = resolve_file(opts, root)
    rows, perr = read_ledger(path)
    objs = [o for _, o in rows]
    r = {"file": path, "total": len(objs), "parse_errors": len(perr),
         "by_status": tally(objs, "status"), "by_kind": tally(objs, "kind"),
         "by_consumer": tally(objs, "consumer"), "by_component": tally(objs, "component"),
         "unsynced": sum(1 for o in objs if not o.get("synced_at"))}
    if opts.json:
        print(json.dumps(r, ensure_ascii=False, indent=2))
        return 0
    print("[finding stats] {}".format(path))
    if not objs:
        print("  0 件（{}）".format("ファイルあり" if os.path.isfile(path) else "ファイル無し"))
        return 0
    print("  合計 {} 件 / 未同期 {} / 読めない行 {}".format(r["total"], r["unsynced"], r["parse_errors"]))
    for name, d in (("status", r["by_status"]), ("kind", r["by_kind"]),
                    ("consumer", r["by_consumer"]), ("component", r["by_component"])):
        print("  {}: ".format(name) + ", ".join("{} {}".format(k, v) for k, v in d.items()))
    return 0


# ───────────────────────── sync / triage ─────────────────────────

def harness_url(root):
    """正本の git URL。PH_HARNESS_URL → .claude/settings.json / settings.local.json の
    extraKnownMarketplaces（source=git）。consumer は plugin を取るためにこれを必ず持っている。"""
    env = os.environ.get("PH_HARNESS_URL")
    if env:
        return env
    found = []
    for name in ("settings.json", "settings.local.json"):
        p = os.path.join(root, ".claude", name)
        if not os.path.isfile(p):
            continue
        try:
            with open(p, encoding="utf-8") as f:
                d = json.load(f)
        except (OSError, ValueError):
            continue
        mk = d.get("extraKnownMarketplaces")
        for mname, m in (mk.items() if isinstance(mk, dict) else []):
            src = m.get("source") if isinstance(m, dict) else None
            if isinstance(src, dict) and src.get("source") == "git" and src.get("url"):
                found.append((mname, src["url"]))
    for mname, url in found:          # 名前に harness を含むものを優先
        if "harness" in mname:
            return url
    return found[0][1] if found else None


def clone_harness(url):
    """正本を一時ディレクトリへ shallow clone する。(path, error)。"""
    d = tempfile.mkdtemp(prefix="harness-clone-")
    r = subprocess.run(["git", "clone", "-q", "--depth", "1", "--branch", "main", url, d],
                       capture_output=True, text=True, check=False)
    if r.returncode != 0:
        return None, "git clone が exit {}: {}".format(r.returncode, r.stderr.strip()[:300])
    return d, None


def strip_consumer_only(o):
    o = dict(o)
    o.pop("synced_at", None)
    return o


def sync_plan(consumer_path, harness_path):
    crows, cerr = read_ledger(consumer_path)
    hrows, herr = read_ledger(harness_path)
    have = {key_of(o) for _, o in hrows}
    # synced_at のある行は持ち帰り済み。正本の PR がまだ open で main に無くても新規に数えない
    # （数えると PR が merge されるまで毎回もう 1 本 PR が立つ・2026-09-17）。
    new = [o for _, o in crows if key_of(o) not in have and not o.get("synced_at")]
    in_flight = sum(1 for _, o in crows if key_of(o) not in have and o.get("synced_at"))
    return {"consumer_total": len(crows), "harness_total": len(hrows), "new": new,
            "already": len(crows) - len(new), "in_flight": in_flight,
            "consumer_errors": cerr, "harness_errors": herr}


def append_to_harness(harness_path, plan):
    """正本の台帳へ追記する（consumer 側は触らない）。"""
    append_ledger(harness_path, [strip_consumer_only(o) for o in plan["new"]])


def mark_synced(consumer_path, plan):
    """consumer 側に synced_at を入れる。**正本へ届いた後**に呼ぶ（--apply は追記直後、--push は push 成功後）。
    push 前に入れると、push が落ちた行が synced_at 付きのまま main に無く、以後の sync が新規に数えず
    永久に持ち帰られない（2026-09-17 レビュー指摘）。"""
    crows, _ = read_ledger(consumer_path)
    keys = {key_of(o) for o in plan["new"]}
    ts = now_utc()
    objs = []
    for _, o in crows:
        if key_of(o) in keys:
            o = dict(o)
            o["synced_at"] = ts
        objs.append(o)
    write_ledger(consumer_path, objs)


def apply_sync(consumer_path, harness_path, plan):
    """--apply: 正本の clone へ追記し、consumer 側に synced_at を入れる。"""
    append_to_harness(harness_path, plan)
    mark_synced(consumer_path, plan)


def cmd_sync(opts):
    root = resolve_root(opts)
    consumer_path = resolve_file(opts, root)
    given = opts.harness or os.environ.get("PH_HARNESS_ROOT", "")
    tmp_clone = None
    if given:
        harness = os.path.abspath(given)
        if not os.path.isdir(os.path.join(harness, "findings")):
            print("❗ 正本の clone を --harness で指す（findings/ が在ること）: '{}'".format(harness), file=sys.stderr)
            return 2
    else:
        url = harness_url(root)
        if not url:
            print("❗ 正本の在処が分からない: --harness <clone> か、.claude/settings.json の "
                  "extraKnownMarketplaces（source=git の url）か、PH_HARNESS_URL", file=sys.stderr)
            return 2
        if opts.apply:
            print("❗ clone 無しの --apply は意味が無い（一時 clone に書いても消える）。--push を使う", file=sys.stderr)
            return 2
        harness, err = clone_harness(url)
        if err:
            print("❗ 正本を取得できない（❓ 持ち帰り不能・0 件ではない）: {}".format(err), file=sys.stderr)
            return 2
        tmp_clone = harness
        if not os.path.isdir(os.path.join(harness, "findings")):
            # marketplace の url が正本でない（findings/ を持たない別リポ）なら、そこへ台帳を作って PR を立てない
            shutil.rmtree(tmp_clone, ignore_errors=True)
            print("❗ clone した先に findings/ が無い（正本ではない）: {}".format(url), file=sys.stderr)
            return 2
        print("[finding sync] 正本を一時 clone した（{}）".format(url))
    try:
        return _sync_with(opts, consumer_path, harness)
    finally:
        if tmp_clone:
            shutil.rmtree(tmp_clone, ignore_errors=True)


def _sync_with(opts, consumer_path, harness):
    harness_path = os.path.join(harness, HARNESS_LEDGER)
    plan = sync_plan(consumer_path, harness_path)
    if plan["consumer_errors"]:
        print("❗ consumer の台帳に読めない行が {} 件。先に check".format(len(plan["consumer_errors"])), file=sys.stderr)
        return 1
    bad = []
    for o in plan["new"]:
        bad += [(key_of(o), i) for i in validate(o)]
    if bad:
        print("❌ 持ち帰れない（正本の検査で落ちる行がある）:", file=sys.stderr)
        for k, i in bad:
            print("   - {}: {}".format(k, i), file=sys.stderr)
        return 1
    print("[finding sync] consumer {} 件 / 正本 {} 件 / 新規 {} / 既に有り {}{}".format(
        plan["consumer_total"], plan["harness_total"], len(plan["new"]), plan["already"],
        "（うち持ち帰り済みで main 未反映 {} — PR が open なら待つ。PR が merge されず消えたなら"
        " その行の synced_at を消せば再送する）".format(plan["in_flight"]) if plan.get("in_flight") else ""))
    for o in plan["new"]:
        print("  + {}  {}  {}".format(key_of(o), o.get("kind"), o.get("summary")))
    if not plan["new"]:
        print("  持ち帰るものは無い")
        return 0
    if not (opts.apply or opts.push):
        print("  （preview — --apply で正本の clone に追記 / --push で worktree → commit → push → PR）")
        return 0
    if opts.apply:
        apply_sync(consumer_path, harness_path, plan)
        print("  ✅ 追記した → {}（commit と PR は手で）".format(harness_path))
        return 0
    return push_sync(consumer_path, harness, plan)


def push_sync(consumer_path, harness, plan):
    """origin/main から一時 worktree を切り、追記 → commit → push。PR は開かない。
    正本の CI（findings-intake）が learn/findings-* をまとめて 1 本の PR にする。PR を consumer ごとに開くと
    全部が同じ jsonl の末尾に足すので 1 本 merge するたびに残りが競合し、11 本が open のまま滞留した。
    gh pr create は GraphQL で、クラウドの Claude Code では 403 になる（2026-10-20・mittela）。"""
    consumer = plan["new"][0].get("consumer", "consumer")
    # 時刻と行の鍵の短い hash まで入れる（日付だけだと同じ日の 2 回目が「既に在る」で落ちた・f-2026-10-05-003）
    stamp = now_utc().replace("-", "").replace(":", "").replace("T", "-").rstrip("Z")
    digest = hashlib.sha1("\n".join(sorted(key_of(o) for o in plan["new"])).encode("utf-8")).hexdigest()[:6]
    branch = "learn/findings-{}-{}-{}".format(consumer, stamp, digest)
    wt = tempfile.mkdtemp(prefix="findings-wt-")
    steps = [
        ["git", "-C", harness, "fetch", "-q", "origin", "main"],
        ["git", "-C", harness, "worktree", "add", "-q", "-b", branch, wt, "origin/main"],
    ]
    for c in steps:
        r = subprocess.run(c, capture_output=True, text=True, check=False)
        if r.returncode != 0:
            print("❌ {} → exit {}\n{}".format(" ".join(c[3:]), r.returncode, r.stderr.strip()), file=sys.stderr)
            return 1
    try:
        hp = os.path.join(wt, HARNESS_LEDGER)
        plan2 = sync_plan(consumer_path, hp)     # worktree の main を基準に取り直す
        if not plan2["new"]:
            print("  origin/main には既に全て有る（持ち帰るものは無い）")
            return 0
        append_to_harness(hp, plan2)
        msg = "learn(findings): {} から {} 件を持ち帰る\n\n".format(consumer, len(plan2["new"]))
        msg += "\n".join("- {} [{}] {}".format(o["id"], o["kind"], o["summary"]) for o in plan2["new"])
        msg += "\n\n検査: python3 scripts/finding.py check --file findings/consumer-findings.jsonl --check\n"
        for c in (["git", "-C", wt, "add", HARNESS_LEDGER],
                  ["git", "-C", wt, "commit", "-q", "-m", msg],
                  ["git", "-C", wt, "push", "-q", "-u", "origin", branch]):
            r = subprocess.run(c, capture_output=True, text=True, check=False)
            if r.returncode != 0:
                print("❌ {} → exit {}（consumer 側の synced_at は入れていない。次の sync で再送する）\n{}".format(
                    c[3], r.returncode, r.stderr.strip()), file=sys.stderr)
                return 1
        mark_synced(consumer_path, plan2)   # push が origin に届いてから
        print("  ✅ push した（branch: {}）。正本の findings-intake がまとめて 1 本の PR にする（PR は開かなくてよい）".format(branch))
        return 0
    finally:
        subprocess.run(["git", "-C", harness, "worktree", "remove", "--force", wt],
                       capture_output=True, text=True, check=False)


# ───────────────────────── intake（正本側・持ち帰りブランチをまとめる） ─────────────────────────

INTAKE_PREFIX = "learn/findings-"
INTAKE_BRANCH = "learn/findings-intake"


def _git(root, *args):
    r = subprocess.run(["git", "-C", root] + list(args), capture_output=True, text=True, check=False)
    return r.returncode, r.stdout, r.stderr


def _ledger_at(root, ref):
    """ref の時点の台帳。(rows, errors)。ファイルが無ければ ([], ["無い"])。"""
    rc, out, err = _git(root, "show", "{}:{}".format(ref, HARNESS_LEDGER))
    if rc != 0:
        return [], ["{} に台帳が無い".format(ref)]
    rows, errors = [], []
    for i, line in enumerate(out.splitlines(), 1):
        if not line.strip():
            continue
        try:
            o = json.loads(line)
        except ValueError as e:
            errors.append("{} 行目が JSON でない: {}".format(i, e))
            continue
        if isinstance(o, dict):
            rows.append(o)
        else:
            errors.append("{} 行目がオブジェクトでない".format(i))
    return rows, errors


def intake_plan(root, remote="origin", base=None):
    """remote の learn/findings-* を走査し、main に無い行を集める。
    取り込むのは **台帳 1 ファイルだけを変えたブランチ**の、**main に鍵が無い行**だけ。
    同じ鍵で中身が違う行（triage の書き換え等）は衝突として取り込まない（持ち帰りの口で status を変えさせない）。"""
    base = base or "{}/main".format(remote)
    main_rows, main_err = _ledger_at(root, base)
    if main_err:
        return {"error": "; ".join(main_err), "base": base}
    have = {key_of(o): o for o in main_rows}
    rc, out, err = _git(root, "for-each-ref", "--format=%(refname:short)", "refs/remotes/{}/{}".format(remote, "learn/"))
    refs = sorted(r for r in out.split() if r.startswith("{}/{}".format(remote, INTAKE_PREFIX))
                  and r != "{}/{}".format(remote, INTAKE_BRANCH))
    branches = []
    for ref in refs:
        b = {"ref": ref, "branch": ref[len(remote) + 1:], "new": [], "conflicts": [], "status": "pending", "_rows": []}
        rc, mb, err = _git(root, "merge-base", base, ref)
        if rc != 0:
            b.update(status="unknown", reason="merge-base が取れない（shallow なら fetch を深く）")
            branches.append(b)
            continue
        rc, names, err = _git(root, "diff", "--name-only", mb.strip(), ref)
        files = [n for n in names.split("\n") if n]
        if files != [HARNESS_LEDGER.replace(os.sep, "/")]:
            b.update(status="skipped", reason="台帳以外も変えている（持ち帰りでなく通常の PR として扱う）: "
                     + ", ".join(files[:5]))
            branches.append(b)
            continue
        rows, errs = _ledger_at(root, ref)
        if errs:
            b.update(status="skipped", reason="; ".join(errs[:3]))
            branches.append(b)
            continue
        # ブランチ自身が足した / 変えた行だけを見る（分岐点の後に main 側で triage された行を衝突と数えない）
        at_fork = {key_of(o): o for o in _ledger_at(root, mb.strip())[0]}
        for o in rows:
            k = key_of(o)
            if k in at_fork:
                if at_fork[k] != o:
                    b["conflicts"].append(k)      # 既存の行の書き換え（持ち帰りの口で status を変えさせない）
                continue
            if k in have:
                if have[k] != o:
                    b["conflicts"].append(k)
                continue
            issues = validate(o)
            if issues:
                b["conflicts"].append("{}（{}）".format(k, "; ".join(issues)))
                continue
            b["new"].append(k)
            b["_rows"].append(o)
        if not b["new"] and not b["conflicts"]:
            b["status"] = "absorbed"      # 行は全部 main に在る → PR を閉じてブランチを消してよい
        elif b["conflicts"]:
            b["status"] = "conflict"      # 1 行でも衝突したブランチは、新しい行も含めて取り込まない
        branches.append(b)
    # 取り込み候補の中で同じ鍵の中身が食い違う（別ブランチ同士・同じブランチの 2 行）なら、どれかを選ばずに
    # 関わるブランチをまとめて conflict にする（先に来た方を黙って採らない）
    cand = {}
    for b in branches:
        if b["status"] == "pending":
            for o in b["_rows"]:
                cand.setdefault(key_of(o), []).append((b, o))
    for k, hits in cand.items():
        if any(o != hits[0][1] for _, o in hits[1:]):
            for b, _ in hits:
                b["status"] = "conflict"
                if k not in b["conflicts"]:
                    b["conflicts"].append(k)
    new, seen = [], set()
    for b in branches:
        rows = b.pop("_rows")
        if b["status"] != "pending":
            continue
        for o in rows:
            if key_of(o) not in seen:
                seen.add(key_of(o))
                new.append(o)
    return {"base": base, "main_total": len(main_rows), "branches": branches, "new_rows": new}


CONSUMER_ONLY_FIELDS = ("synced_at", "pulled_at")
REMAP_FLOOR = 100      # 付け替えた id は 101 から（consumer が自分で振る 001〜 と見分けられるように）


def remap_id(consumer, old_id, taken):
    """old_id と同じ日の、どちらの台帳でも使っていない番号（REMAP_FLOOR より上）。taken は consumer/id の集合。"""
    day = old_id[2:12]
    n = REMAP_FLOOR
    for k in taken:
        c, _, i = k.partition("/")
        if c == consumer and i.startswith("f-{}-".format(day)):
            try:
                n = max(n, int(i[-3:]))
            except ValueError:
                pass
    return "f-{}-{:03d}".format(day, n + 1)


def ledger_import_plan(hobjs, cobjs):
    """consumer の台帳（正本側から直に読む）を正本の台帳と突き合わせる。
    new = 正本に無い行 / same = 同じ行 / collisions = 同じ鍵で中身（summary）が違う行（付け替え先つき）/
    drift = 正本の判定（status / resolution）が consumer に写っていない行 / invalid = 正本の検査で落ちる行。"""
    direct, origin = harness_index(hobjs)
    taken = set(direct) | {key_of(o) for o in cobjs}
    plan = {"new": [], "same": 0, "collisions": [], "drift": [], "invalid": []}
    for o in cobjs:
        k = key_of(o)
        h = match_harness(o, direct, origin)
        if h is not None and h.get("summary") == o.get("summary"):
            plan["same"] += 1
            d = [f for f in PULL_FIELDS if f in h and h.get(f) != o.get(f)]
            if d or h.get("id") != o.get("id"):
                plan["drift"].append({"key": k, "harness_key": key_of(h), "consumer_status": o.get("status"),
                                      "harness_status": h.get("status")})
            continue
        row = {f: v for f, v in o.items() if f not in CONSUMER_ONLY_FIELDS}
        if h is not None:                  # 鍵が同じで中身が違う → 付け替える（元の id は origin_id に残す）
            nid = remap_id(o.get("consumer", "?"), o["id"], taken)
            taken.add("{}/{}".format(o.get("consumer", "?"), nid))
            row = dict(row, id=nid, origin_id=o["id"])
            plan["collisions"].append({"key": k, "to": key_of(row), "harness_summary": h.get("summary", "")[:60]})
        issues = validate(row)
        if issues:
            plan["invalid"].append({"key": k, "issues": issues})
            continue
        plan["new"].append(row)
    return plan


def cmd_intake_ledger(opts, root):
    src = os.path.abspath(opts.from_ledger)
    if not os.path.isfile(src):
        print("❗ consumer の台帳が無い: {}（❓ 0 件ではない）".format(src), file=sys.stderr)
        return 2
    path = os.path.abspath(opts.file) if opts.file else os.path.join(root, HARNESS_LEDGER)
    hrows, herr = read_ledger(path)
    crows, cerr = read_ledger(src)
    if not os.path.isfile(path) or herr or cerr:
        print("❗ 台帳を読めない（正本 {} 行の読めない行 {} / consumer の読めない行 {}）: {}".format(
            len(hrows), len(herr), len(cerr), path), file=sys.stderr)
        return 2
    plan = ledger_import_plan([o for _, o in hrows], [o for _, o in crows])
    print("[finding intake --from-ledger] consumer {} 行 / 正本 {} 行 → 新規 {}（うち付け替え {}）/ 同じ {} / "
          "判定のずれ {} / 検査で落ちる {}".format(len(crows), len(hrows), len(plan["new"]), len(plan["collisions"]),
                                             plan["same"], len(plan["drift"]), len(plan["invalid"])))
    for r in plan["new"]:
        if not r.get("origin_id"):
            print("  + {}  {}".format(key_of(r), r.get("summary", "")[:60]))
    if plan["collisions"]:
        print("  読み替え表（consumer の id → 正本の id・consumer では pull --apply で付け替わる）:")
        for c in plan["collisions"]:
            print("    {} → {}   （正本の {} は別の中身: {}）".format(c["key"], c["to"], c["key"], c["harness_summary"]))
    for d in plan["drift"]:
        print("  ~ {}  consumer {} / 正本 {}{}".format(d["key"], d["consumer_status"], d["harness_status"],
                                                      "（正本では {}）".format(d["harness_key"])
                                                      if d["harness_key"] != d["key"] else ""))
    if plan["drift"]:
        print("  ❗ consumer の台帳が正本の判定より古い {} 件 — consumer で finding.py pull --apply".format(len(plan["drift"])))
    for v in plan["invalid"]:
        print("  ❌ {}: {}".format(v["key"], "; ".join(v["issues"])))
    if opts.json:
        print(json.dumps({"new": [key_of(r) for r in plan["new"]], "collisions": plan["collisions"],
                          "drift": plan["drift"], "invalid": plan["invalid"], "same": plan["same"]}, ensure_ascii=False))
    if opts.apply and plan["new"]:
        append_ledger(path, plan["new"])
        print("  ✅ {} 行を足した → {}".format(len(plan["new"]), path))
    pending = len(plan["drift"]) + len(plan["invalid"]) + (0 if opts.apply else len(plan["new"]))
    if opts.check and pending:
        return 1
    return 0


def cmd_intake(opts):
    root = resolve_root(opts)
    if getattr(opts, "from_ledger", None):
        return cmd_intake_ledger(opts, root)
    plan = intake_plan(root, opts.remote, opts.base)
    if plan.get("error"):
        print("❗ 基準の台帳を読めない（❓ 0 件ではない）: {}".format(plan["error"]), file=sys.stderr)
        return 2
    bs = plan["branches"]
    tally_ = {}
    for b in bs:
        tally_[b["status"]] = tally_.get(b["status"], 0) + 1
    print("[finding intake] 基準 {}（{} 行）/ 走査ブランチ {} 本 → 取り込む行 {} / {}".format(
        plan["base"], plan["main_total"], len(bs), len(plan["new_rows"]),
        " ".join("{} {}".format(k, v) for k, v in sorted(tally_.items())) or "ブランチ無し"))
    for b in bs:
        extra = b.get("reason") or (("衝突: " + ", ".join(b["conflicts"][:3])) if b["conflicts"] else "")
        print("  {:<9} {}  新規 {}{}".format(b["status"], b["branch"], len(b["new"]), "  " + extra if extra else ""))
    if opts.json:
        print(json.dumps({"base": plan["base"], "main_total": plan["main_total"],
                          "new_rows": [key_of(o) for o in plan["new_rows"]],
                          "branches": bs}, ensure_ascii=False))
    if opts.apply and plan["new_rows"]:
        path = os.path.join(root, HARNESS_LEDGER)
        append_ledger(path, plan["new_rows"])
        print("  ✅ {} 行を足した → {}".format(len(plan["new_rows"]), path))
    return 0


PULL_FIELDS = ("status", "resolution")


def harness_index(hrows):
    """正本の行を consumer の鍵から引く表。付け替えた行（origin_id）は元の鍵でも引け、直の鍵より優先する
    （consumer の f-…-012 が正本では f-…-101 に載り、正本の f-…-012 は別の中身、という衝突・f-2026-11-10-012〜014）。"""
    direct = {key_of(o): o for o in hrows}
    origin = {"{}/{}".format(o.get("consumer", "?"), o["origin_id"]): o for o in hrows if o.get("origin_id")}
    return direct, origin


def match_harness(o, direct, origin):
    """consumer の行 o に当たる正本の行。付け替え（origin）と直の鍵の両方に候補があれば summary が同じ方を採る
    （pull で写した後の consumer には、付け替えた行と、正本だけに在った同じ番号の別の行が並ぶ）。
    どちらとも summary が違えば、付け替えの候補を優先して返す（collision の判定は呼ぶ側）。"""
    k = key_of(o)
    cands = [h for h in (origin.get(k), direct.get(k)) if h is not None]
    for h in cands:
        if h.get("summary") == o.get("summary"):
            return h
    return cands[0] if cands else None


def pull_plan(consumer_path, harness_path):
    """正本の triage を consumer へ写す計画。
    updates = (consumer の鍵, 今の status, 正本の status, 差分, 正本の id)。差分に id の付け替えも入る。
    harness_only = 正本にだけある、この consumer の名の行（consumer の次の id がぶつからないよう写す）。"""
    crows, cerr = read_ledger(consumer_path)
    hrows, herr = read_ledger(harness_path)
    hobjs = [o for _, o in hrows]
    direct, origin = harness_index(hobjs)
    updates, same, missing, matched = [], 0, 0, set()
    for _, o in crows:
        k = key_of(o)
        h = match_harness(o, direct, origin)
        if h is None:
            missing += 1
            continue
        matched.add(key_of(h))
        diff = {f: h[f] for f in PULL_FIELDS if f in h and h.get(f) != o.get(f)}
        if h.get("id") != o.get("id"):
            diff["id"] = h["id"]
        if diff:
            updates.append((k, o.get("status"), h.get("status"), diff, h.get("id")))
        else:
            same += 1
    names = {o.get("consumer") for _, o in crows if o.get("consumer")}
    harness_only = [h for h in hobjs if h.get("consumer") in names and len(names) == 1 and key_of(h) not in matched]
    return {"updates": updates, "same": same, "missing": missing, "harness_only": harness_only,
            "consumer_total": len(crows), "harness_total": len(hrows), "errors": cerr + herr}


def apply_pull(consumer_path, harness_path, plan):
    crows, _ = read_ledger(consumer_path)
    hrows, _ = read_ledger(harness_path)
    direct, origin = harness_index([o for _, o in hrows])
    keys = {u[0] for u in plan["updates"]}
    ts = now_utc()
    objs = []
    for _, o in crows:
        k = key_of(o)
        if k in keys:
            h = match_harness(o, direct, origin)
            o = dict(o)
            for f in PULL_FIELDS:
                if f in h:
                    o[f] = h[f]
            if h.get("id") != o.get("id"):      # 正本の付け替えを consumer にも写す（元の id は origin_id に残す）
                o["origin_id"] = o["id"]
                o["id"] = h["id"]
            o["pulled_at"] = ts
        objs.append(o)
    for h in plan.get("harness_only", []):
        o = dict(h)
        o["synced_at"] = ts                       # 正本に在るので持ち帰らない
        o["pulled_at"] = ts
        objs.append(o)
    write_ledger(consumer_path, objs)


def cmd_pull(opts):
    """正本側の triage（status / resolution）を consumer の同 id へ写す。sync は片方向で戻らなかった。"""
    root = resolve_root(opts)
    consumer_path = resolve_file(opts, root)
    if not os.path.isfile(consumer_path):
        print("❗ consumer の台帳が無い: {}（写す先が無い）".format(consumer_path), file=sys.stderr)
        return 2
    given = opts.harness or os.environ.get("PH_HARNESS_ROOT", "")
    tmp_clone = None
    if given:
        harness = os.path.abspath(given)
    else:
        url = harness_url(root)
        if not url:
            print("❗ 正本の在処が分からない: --harness か settings.json の marketplace url か PH_HARNESS_URL", file=sys.stderr)
            return 2
        harness, err = clone_harness(url)
        if err:
            print("❗ 正本を取得できない（❓ 0 件ではない）: {}".format(err), file=sys.stderr)
            return 2
        tmp_clone = harness
    try:
        harness_path = os.path.join(harness, HARNESS_LEDGER)
        if not os.path.isfile(harness_path):
            print("❗ 正本の台帳が無い（url が正本でないか、clone に失敗）: {}".format(harness_path), file=sys.stderr)
            return 2
        plan = pull_plan(consumer_path, harness_path)
        if plan["errors"]:
            print("❗ 読めない行が {} 件。先に check".format(len(plan["errors"])), file=sys.stderr)
            return 1
        print("[finding pull] consumer {} 件 / 正本 {} 件 → 更新 {} / 同じ {} / 正本に無い {} / 正本だけに在る {}".format(
            plan["consumer_total"], plan["harness_total"], len(plan["updates"]), plan["same"], plan["missing"],
            len(plan["harness_only"])))
        for k, s_from, s_to, diff, hid in plan["updates"]:
            print("  ~ {}  {} → {}{}{}".format(k, s_from, s_to,
                                               "  id → {}".format(hid) if "id" in diff else "",
                                               "  note: " + str((diff.get("resolution") or {}).get("note", ""))[:60]
                                               if "resolution" in diff else ""))
        for h in plan["harness_only"]:
            print("  + {}  {}（正本だけに在る・consumer の次の id とぶつからないよう写す）".format(key_of(h), h.get("status")))
        if opts.json:
            print(json.dumps({"updates": [u[0] for u in plan["updates"]], "same": plan["same"],
                              "missing": plan["missing"], "harness_only": [key_of(h) for h in plan["harness_only"]]},
                             ensure_ascii=False))
        n = len(plan["updates"]) + len(plan["harness_only"])
        if not n:
            return 0
        if not opts.apply:
            print("  （preview — --apply で consumer の台帳に書く）")
            if opts.check:
                print("❗ consumer の台帳が正本の判定より古い（{} 件）。直し方: finding.py pull --apply".format(n))
                return 1
            return 0
        apply_pull(consumer_path, harness_path, plan)
        print("  ✅ {} 件を書いた → {}".format(n, consumer_path))
        return 0
    finally:
        if tmp_clone:
            shutil.rmtree(tmp_clone, ignore_errors=True)


def cmd_triage(opts):
    root = resolve_root(opts)
    path = resolve_file(opts, root)
    rows, perr = read_ledger(path)
    if perr:
        print("❗ 読めない行が {} 件。先に check".format(len(perr)), file=sys.stderr)
        return 1
    hit = None
    objs = []
    for _, o in rows:
        if key_of(o) == opts.id:
            o = dict(o)
            o["status"] = opts.status
            res = dict(o.get("resolution") or {})
            if opts.pr:
                res["pr"] = opts.pr
            if opts.promoted_to:
                res["promoted_to"] = opts.promoted_to
            if opts.note:
                res["note"] = opts.note
            res["at"] = now_utc()
            o["resolution"] = res
            issues = validate(o)
            if issues:
                print("❌ 更新しない: " + "; ".join(issues), file=sys.stderr)
                return 1
            hit = o
        objs.append(o)
    if hit is None:
        print("❗ 見つからない: {}（鍵は consumer/id）".format(opts.id), file=sys.stderr)
        return 1
    write_ledger(path, objs)
    print("✅ {} → status={}".format(opts.id, opts.status))
    return 0


# ───────────────────────── self-test ─────────────────────────

def _run(argv, cwd):
    r = subprocess.run([sys.executable, os.path.abspath(__file__)] + argv, cwd=cwd,
                       capture_output=True, text=True, check=False)
    return r.returncode, r.stdout + r.stderr


def self_test():
    results = []

    def case(name, ok, detail=""):
        results.append((name, bool(ok), detail))

    with tempfile.TemporaryDirectory() as T:
        # consumer: git リポ（basename が consumer 名になる）と SOURCE.md
        c = os.path.join(T, "sample-app-test")
        os.makedirs(os.path.join(c, ".claude", "willink-kit"))
        subprocess.run(["git", "init", "-q", c], check=False)
        with open(os.path.join(c, SOURCE_MD), "w", encoding="utf-8") as f:
            f.write("| commit | `{}` |\n".format("a" * 40))
        # 正本: findings/ を持つ git リポ
        h = os.path.join(T, "harness")
        os.makedirs(os.path.join(h, "findings"))
        subprocess.run(["git", "init", "-q", h], check=False)
        hl = os.path.join(h, HARNESS_LEDGER)
        open(hl, "w").close()

        # 1. add → id / consumer / harness_commit
        rc, out = _run(["add", "--kind", "gap", "--component", "install.sh",
                        "--summary", "skill は同名スキップなので更新が届かない"], c)
        case("add が exit 0", rc == 0, out)
        rows, _ = read_ledger(os.path.join(c, CONSUMER_LEDGER))
        o = rows[0][1] if rows else {}
        case("id が f-YYYY-MM-DD-001", ID_RE.match(o.get("id", "")) and o["id"].endswith("-001"), o.get("id"))
        case("consumer が dir 名", o.get("consumer") == "sample-app-test", o.get("consumer"))
        case("harness_commit を SOURCE.md から読む", o.get("harness_commit") == "a" * 40, o.get("harness_commit"))
        rc, out = _run(["add", "--kind", "false-positive", "--component", "pre-commit-shell-lint.sh",
                        "--summary", "grep の \\s を落とした", "--evidence", "git commit → exit 1", "--stage", "ios"], c)
        case("2 件目の連番が -002", rc == 0 and read_ledger(os.path.join(c, CONSUMER_LEDGER))[0][1][1]["id"].endswith("-002"), out)

        # 2. block 側: evidence 必須 / URL / 語彙外 は記録しない
        rc, out = _run(["add", "--kind", "missed", "--component", "x", "--summary", "y"], c)
        case("missed で evidence 無しは拒否", rc == 1 and "evidence 必須" in out, out)
        rc, out = _run(["add", "--kind", "docs", "--component", "x", "--summary", "see https://example.invalid/x"], c)
        case("URL 入りは拒否", rc == 1 and "URL" in out, out)
        rc, out = _run(["add", "--kind", "bogus", "--component", "x", "--summary", "y"], c)
        case("kind 語彙外は拒否（argparse）", rc != 0, out)
        rc, out = _run(["add", "--kind", "docs", "--component", "x", "--summary", "y", "--consumer", "org/repo"], c)
        case("consumer に / は拒否", rc == 1 and "consumer" in out, out)

        # 3. check pass / block
        rc, out = _run(["check", "--check"], c)
        case("正しい台帳は check exit 0", rc == 0 and "違反なし" in out, out)
        p = os.path.join(c, CONSUMER_LEDGER)
        with open(p, "a", encoding="utf-8") as f:
            f.write("{not json\n")
            f.write(json.dumps({"id": "f-2026-01-01-001", "consumer": "sample-app-test", "at": "x", "kind": "gap",
                                "component": "c", "summary": "s", "status": "open"}) + "\n")
            f.write(json.dumps({"id": "f-2026-01-01-001", "consumer": "sample-app-test", "at": "x", "kind": "gap",
                                "component": "c", "summary": "s", "status": "fixed"}) + "\n")
        rc, out = _run(["check", "--check"], c)
        case("壊れた行 + 重複 + fixed に pr 無し → exit 1", rc == 1 and "読めない 1" in out and "重複 1" in out
             and "resolution.pr" in out, out)
        rc, out = _run(["check", "--check", "--json"], c)
        case("--json でも exit 1", rc == 1 and '"n_issues"' in out, out[:200])
        # 直す（壊れた 3 行を落とす）
        rows, _ = read_ledger(p)
        write_ledger(p, [o for _, o in rows if o.get("at") != "x"])
        rc, out = _run(["check", "--check"], c)
        case("直せば exit 0", rc == 0, out)

        # 4. 台帳が無い
        e = os.path.join(T, "empty")
        os.makedirs(e)
        subprocess.run(["git", "init", "-q", e], check=False)
        rc, out = _run(["check"], e)
        case("台帳無しは exit 2（0 件と言わない）", rc == 2 and "未作成" in out, out)
        rc, out = _run(["check", "--allow-missing"], e)
        case("--allow-missing なら exit 0", rc == 0, out)

        # 5. stats / list
        rc, out = _run(["stats"], c)
        case("stats に合計と未同期", rc == 0 and "合計 2 件 / 未同期 2" in out, out)
        rc, out = _run(["list", "--status", "open", "--json"], c)
        case("list --json が 2 件", rc == 0 and len(json.loads(out)) == 2, out[:200])

        # 6. sync: preview → apply → 再 apply で 0
        rc, out = _run(["sync", "--harness", h], c)
        case("sync preview は書かない", rc == 0 and "新規 2" in out and os.path.getsize(hl) == 0, out)
        rc, out = _run(["sync", "--harness", h, "--apply"], c)
        hrows, _ = read_ledger(hl)
        case("--apply で正本に 2 行", rc == 0 and len(hrows) == 2, out)
        case("正本の行に synced_at が無い", all("synced_at" not in o for _, o in hrows))
        crows, _ = read_ledger(p)
        case("consumer 側に synced_at が入る", all(o.get("synced_at") for _, o in crows))
        rc, out = _run(["sync", "--harness", h, "--apply"], c)
        case("再 apply は新規 0", rc == 0 and "新規 0" in out and len(read_ledger(hl)[0]) == 2, out)
        rc, out = _run(["sync", "--harness", os.path.join(T, "nowhere")], c)
        case("findings/ の無い場所は exit 2", rc == 2, out)
        # synced_at のある行は、正本の main にまだ無くても新規に数えない（open な PR に載っている）
        h2 = os.path.join(T, "harness-main-behind")
        os.makedirs(os.path.join(h2, "findings")); open(os.path.join(h2, HARNESS_LEDGER), "w").close()
        rc, out = _run(["sync", "--harness", h2], c)
        case("持ち帰り済み（synced_at あり）の行は main に無くても新規 0・in-flight 2", rc == 0 and "新規 0" in out and "main 未反映 2" in out, out)
        rc, out = _run(["check", "--check"], h)
        case("正本側の check が台帳を自動で見つけ exit 0", rc == 0 and HARNESS_LEDGER in out, out)

        # 7. triage
        k = key_of(hrows[0][1])
        rc, out = _run(["triage", "--id", k, "--status", "fixed"], h)
        case("fixed に pr 無しは拒否", rc == 1, out)
        rc, out = _run(["triage", "--id", k, "--status", "fixed", "--pr", "26"], h)
        hrows2, _ = read_ledger(hl)
        t = [o for _, o in hrows2 if key_of(o) == k][0]
        case("triage で status と pr が入る", rc == 0 and t["status"] == "fixed" and t["resolution"]["pr"] == 26, out)
        rc, out = _run(["triage", "--id", "nobody/f-2000-01-01-001", "--status", "wontfix"], h)
        case("無い鍵は exit 1", rc == 1, out)

        # 8. pull: 正本の triage が consumer へ戻る（sync は片方向だった・2026-09-17）
        rc, out = _run(["pull", "--harness", h], c)
        case("pull preview: 更新 1（fixed）・同じ 1・書かない", rc == 0 and "更新 1 / 同じ 1" in out
             and all(o.get("status") == "open" for _, o in read_ledger(p)[0]), out)
        rc, out = _run(["pull", "--harness", h, "--apply"], c)
        crows, _ = read_ledger(p)
        pulled = [o for _, o in crows if key_of(o) == k][0]
        case("pull --apply で status と resolution が写り pulled_at が入る",
             rc == 0 and pulled["status"] == "fixed" and pulled.get("resolution", {}).get("pr") == 26 and pulled.get("pulled_at"), out)
        rc, out = _run(["check", "--check"], c)
        case("写した後の consumer 台帳が check exit 0", rc == 0, out)
        rc, out = _run(["pull", "--harness", h], c)
        case("再 pull は更新 0", rc == 0 and "更新 0 / 同じ 2" in out, out)
        with open(p, "a", encoding="utf-8") as f:
            f.write(json.dumps({"id": "f-2026-02-02-001", "consumer": "sample-app-test", "at": now_utc(), "kind": "docs",
                                "component": "c", "summary": "正本に無い行", "status": "open"}) + "\n")
        rc, out = _run(["pull", "--harness", h], c)
        case("正本に無い行は数えるだけで触らない", rc == 0 and "正本に無い 1" in out, out)
        rc, out = _run(["pull", "--harness", os.path.join(T, "nowhere")], c)
        case("正本の台帳が無ければ exit 2", rc == 2, out)

        # 9. --harness 無し: settings.json の marketplace url（source=git）から正本を引く。
        #    URL の代わりに bare repo（ローカル）を origin にする（hermetic）。gh は GraphQL 403 を返す偽物にし、
        #    PR を開かなくても push だけで持ち帰りが終わることを確かめる（クラウドの Claude Code の実際・2026-10-20）。
        bare = os.path.join(T, "harness.git")
        subprocess.run(["git", "init", "-q", "--bare", "-b", "main", bare], check=False)
        subprocess.run(["git", "-C", h, "add", "-A"], check=False)
        subprocess.run(["git", "-C", h, "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-q", "-m", "init"], check=False)
        subprocess.run(["git", "-C", h, "branch", "-M", "main"], check=False)
        subprocess.run(["git", "-C", h, "remote", "add", "origin", bare], check=False)
        subprocess.run(["git", "-C", h, "push", "-q", "origin", "main"], check=False)
        bare_url = "file://" + bare        # file:// なら --depth 1 が効く（ローカルパスだと無視される）
        with open(os.path.join(c, ".claude", "settings.json"), "w", encoding="utf-8") as f:
            json.dump({"extraKnownMarketplaces": {"my-harness": {"source": {"source": "git", "url": bare_url}}},
                       "enabledPlugins": {"some-plugin@my-harness": True}}, f)
        case("settings.json の marketplace url を見つける", harness_url(c) == bare_url, str(harness_url(c)))
        # push 失敗（origin を一時的に読めなくする）→ consumer の synced_at は入らず、次の sync で再送できる
        os.rename(bare, bare + ".off")
        with open(os.path.join(c, ".claude", "settings.json"), "w", encoding="utf-8") as f:
            json.dump({"extraKnownMarketplaces": {"my-harness": {"source": {"source": "git", "url": bare_url}}}}, f)
        r = subprocess.run([sys.executable, os.path.abspath(__file__), "sync", "--push"], cwd=c,
                           capture_output=True, text=True, check=False)
        case("origin に届かないと exit 2 で『取得できない』（黙って 0 件にしない）", r.returncode == 2 and "取得できない" in r.stdout + r.stderr, r.stdout + r.stderr)
        unsynced_before = [o for _, o in read_ledger(p)[0] if not o.get("synced_at")]
        case("失敗した行は synced_at 無しのまま（再送できる）", len(unsynced_before) == 1, str(len(unsynced_before)))
        os.rename(bare + ".off", bare)
        # clone は通るが push が拒否される（origin の pre-receive が exit 1）→ commit 後でも synced_at は入れない
        hook = os.path.join(bare, "hooks", "pre-receive")
        with open(hook, "w", encoding="utf-8") as f:
            f.write("#!/bin/sh\necho rejected-by-test >&2\nexit 1\n")
        os.chmod(hook, 0o755)
        r = subprocess.run([sys.executable, os.path.abspath(__file__), "sync", "--push"], cwd=c,
                           env=dict(os.environ, GIT_AUTHOR_NAME="t", GIT_AUTHOR_EMAIL="t@t",
                                    GIT_COMMITTER_NAME="t", GIT_COMMITTER_EMAIL="t@t"),
                           capture_output=True, text=True, check=False)
        case("push が拒否されると exit 1 で『再送する』と言う", r.returncode == 1 and "再送する" in r.stdout + r.stderr, r.stdout + r.stderr)
        case("push 拒否後も synced_at は入っていない（次の sync で新規に数える）",
             len([o for _, o in read_ledger(p)[0] if not o.get("synced_at")]) == 1)
        os.remove(hook)
        fake_bin = os.path.join(T, "bin")
        os.makedirs(fake_bin)
        with open(os.path.join(fake_bin, "gh"), "w", encoding="utf-8") as f:
            f.write("#!/bin/sh\necho 'HTTP 403: GitHub GraphQL is not available' >&2\nexit 1\n")
        os.chmod(os.path.join(fake_bin, "gh"), 0o755)
        env = dict(os.environ, PATH=fake_bin + os.pathsep + os.environ.get("PATH", ""),
                   GIT_AUTHOR_NAME="t", GIT_AUTHOR_EMAIL="t@t", GIT_COMMITTER_NAME="t", GIT_COMMITTER_EMAIL="t@t")
        r = subprocess.run([sys.executable, os.path.abspath(__file__), "sync", "--push"], cwd=c, env=env,
                           capture_output=True, text=True, check=False)
        out = r.stdout + r.stderr
        case("--harness 無しの sync --push が settings の url（file://・shallow）から clone して push まで通る",
             r.returncode == 0 and "一時 clone" in out and "findings-intake" in out, out)
        case("push 成功後に consumer の synced_at が入る", all(o.get("synced_at") for _, o in read_ledger(p)[0]))
        br = subprocess.run(["git", "-C", bare, "branch", "--list", "learn/findings-*"], capture_output=True, text=True).stdout
        case("origin（bare）に learn/findings-* ブランチが出来ている", "learn/findings-sample-app-test-" in br, br)
        pushed = subprocess.run(["git", "-C", bare, "show", br.strip().lstrip("* ").split()[0] + ":" + HARNESS_LEDGER],
                                capture_output=True, text=True).stdout
        case("push された台帳に正本に無かった行が入っている", "f-2026-02-02-001" in pushed, pushed[-200:])
        r = subprocess.run([sys.executable, os.path.abspath(__file__), "sync", "--apply"], cwd=c, env=env,
                           capture_output=True, text=True, check=False)
        case("clone 無しの --apply は exit 2（意味が無いと言う）", r.returncode == 2 and "--push" in r.stdout + r.stderr, r.stdout + r.stderr)
        r = subprocess.run([sys.executable, os.path.abspath(__file__), "pull"], cwd=c, env=env,
                           capture_output=True, text=True, check=False)
        case("--harness 無しの pull も url から clone して読む", r.returncode == 0 and "[finding pull]" in r.stdout, r.stdout + r.stderr)
        with open(os.path.join(c, ".claude", "settings.json"), "w", encoding="utf-8") as f:
            json.dump({"enabledPlugins": {}}, f)
        r = subprocess.run([sys.executable, os.path.abspath(__file__), "sync", "--push"], cwd=c, env=env,
                           capture_output=True, text=True, check=False)
        case("url が見つからなければ exit 2（黙って 0 件にしない）", r.returncode == 2 and "在処" in r.stdout + r.stderr, r.stdout + r.stderr)
        # url が正本でない（findings/ を持たない別リポ）→ そこに台帳を作らない
        other = os.path.join(T, "other.git")
        subprocess.run(["git", "init", "-q", "--bare", "-b", "main", other], check=False)
        ow = os.path.join(T, "other-wt"); os.makedirs(ow)
        subprocess.run(["git", "-C", ow, "init", "-q", "-b", "main"], check=False)
        open(os.path.join(ow, "README"), "w").close()
        subprocess.run(["git", "-C", ow, "add", "-A"], check=False)
        subprocess.run(["git", "-C", ow, "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-q", "-m", "x"], check=False)
        subprocess.run(["git", "-C", ow, "push", "-q", other, "main"], check=False)
        with open(os.path.join(c, ".claude", "settings.json"), "w", encoding="utf-8") as f:
            json.dump({"extraKnownMarketplaces": {"my-harness": {"source": {"source": "git", "url": "file://" + other}}}}, f)
        with open(p, "a", encoding="utf-8") as f:
            f.write(json.dumps({"id": "f-2026-02-02-002", "consumer": "sample-app-test", "at": now_utc(), "kind": "docs",
                                "component": "c", "summary": "別リポへ行くか", "status": "open"}) + "\n")
        r = subprocess.run([sys.executable, os.path.abspath(__file__), "sync", "--push"], cwd=c, env=env,
                           capture_output=True, text=True, check=False)
        case("url の先に findings/ が無ければ exit 2 で止め、台帳を作らない", r.returncode == 2 and "findings/ が無い" in r.stdout + r.stderr, r.stdout + r.stderr)
        br2 = subprocess.run(["git", "-C", other, "branch", "--list"], capture_output=True, text=True).stdout
        case("別リポに learn/findings-* ブランチが出来ていない", "learn/findings" not in br2, br2)

        # 10. intake（正本側）: push された learn/findings-* を 1 つにまとめる
        genv = dict(os.environ, GIT_AUTHOR_NAME="t", GIT_AUTHOR_EMAIL="t@t", GIT_COMMITTER_NAME="t", GIT_COMMITTER_EMAIL="t@t")

        def g(cwd, *a):
            return subprocess.run(["git", "-C", cwd] + list(a), capture_output=True, text=True, env=genv, check=False)

        with open(os.path.join(c, ".claude", "settings.json"), "w", encoding="utf-8") as f:
            json.dump({"extraKnownMarketplaces": {"my-harness": {"source": {"source": "git", "url": bare_url}}}}, f)
        # 同じ日の 2 回目の sync も別ブランチで push できる（日付だけの名前で落ちた f-2026-10-05-003）
        r = subprocess.run([sys.executable, os.path.abspath(__file__), "sync", "--push"], cwd=c, env=env,
                           capture_output=True, text=True, check=False)
        nb = [x for x in g(bare, "branch", "--list", "learn/findings-*").stdout.split() if x != "*"]
        case("同じ日の 2 回目の sync --push も通り、ブランチが 2 本になる", r.returncode == 0 and len(nb) == 2,
             r.stdout + r.stderr + str(nb))
        hw = os.path.join(T, "harness-intake")
        g(T, "clone", "-q", bare, hw)
        g(hw, "fetch", "-q", "origin", "+refs/heads/learn/*:refs/remotes/origin/learn/*")
        # 台帳以外も変えたブランチ（通常の PR）と、既存の行を書き換えたブランチ（status を持ち帰りの口で変える）
        g(hw, "checkout", "-q", "-b", "learn/findings-mixed", "origin/main")
        with open(os.path.join(hw, "README.md"), "w") as f:
            f.write("x\n")
        with open(os.path.join(hw, HARNESS_LEDGER), "a", encoding="utf-8") as f:
            f.write(json.dumps({"id": "f-2026-03-03-001", "consumer": "x", "at": now_utc(), "kind": "docs",
                                "component": "c", "summary": "混ざったブランチ", "status": "open"}) + "\n")
        g(hw, "add", "-A"); g(hw, "commit", "-q", "-m", "mixed"); g(hw, "push", "-q", "origin", "learn/findings-mixed")
        g(hw, "checkout", "-q", "-b", "learn/findings-rewrite", "origin/main")
        hrows = [o for _, o in read_ledger(os.path.join(hw, HARNESS_LEDGER))[0]]
        hrows[0] = dict(hrows[0], status="wontfix")
        write_ledger(os.path.join(hw, HARNESS_LEDGER), hrows)
        g(hw, "commit", "-q", "-am", "rewrite"); g(hw, "push", "-q", "origin", "learn/findings-rewrite")
        # 書き換えと新しい行を両方持つブランチ（新しい行だけ取り込まれてはいけない）
        g(hw, "checkout", "-q", "-b", "learn/findings-rewrite-plus", "origin/main")
        hrows = [o for _, o in read_ledger(os.path.join(hw, HARNESS_LEDGER))[0]]
        hrows[0] = dict(hrows[0], status="wontfix")
        hrows.append({"id": "f-2026-04-04-001", "consumer": "y", "at": now_utc(), "kind": "docs",
                      "component": "c", "summary": "書き換えに混ぜた新しい行", "status": "open"})
        write_ledger(os.path.join(hw, HARNESS_LEDGER), hrows)
        g(hw, "commit", "-q", "-am", "rewrite+new"); g(hw, "push", "-q", "origin", "learn/findings-rewrite-plus")
        # 同じ鍵で中身の違う行を足す 2 本（どちらも黙って採らない）
        for name, summ in (("learn/findings-dup-a", "版 A"), ("learn/findings-dup-b", "版 B")):
            g(hw, "checkout", "-q", "-B", name, "origin/main")
            with open(os.path.join(hw, HARNESS_LEDGER), "a", encoding="utf-8") as f:
                f.write(json.dumps({"id": "f-2026-05-05-001", "consumer": "z", "at": "2026-05-05T00:00:00Z",
                                    "kind": "docs", "component": "c", "summary": summ, "status": "open"}) + "\n")
            g(hw, "commit", "-q", "-am", name); g(hw, "push", "-q", "origin", name)
        g(hw, "checkout", "-q", "--detach", "origin/main")
        g(hw, "fetch", "-q", "origin", "+refs/heads/learn/*:refs/remotes/origin/learn/*")
        rc, out = _run(["intake", "--root", hw, "--json"], hw)
        js = json.loads(out.strip().splitlines()[-1]) if rc == 0 else {}
        st = {b["branch"]: b["status"] for b in js.get("branches", [])}
        case("intake: 書き換えを含むブランチは新しい行も取り込まない",
             st.get("learn/findings-rewrite-plus") == "conflict" and "y/f-2026-04-04-001" not in js.get("new_rows", []), out)
        case("intake: 同じ鍵で中身の違う 2 本はどちらも conflict・どちらの版も取り込まない",
             st.get("learn/findings-dup-a") == "conflict" and st.get("learn/findings-dup-b") == "conflict"
             and "z/f-2026-05-05-001" not in js.get("new_rows", []), out)
        case("intake: 持ち帰りの 2 本は pending・新しい行は重複なく 2 行", rc == 0 and len(js.get("new_rows", [])) == 2
             and sum(1 for k, v in st.items() if k.startswith("learn/findings-sample-app-test-") and v == "pending") == 2, out)
        case("intake: 台帳以外も変えたブランチは取り込まない（skipped）", st.get("learn/findings-mixed") == "skipped", out)
        case("intake: 既存の行を書き換えたブランチは衝突（conflict）で取り込まない", st.get("learn/findings-rewrite") == "conflict", out)
        rc, out = _run(["intake", "--root", hw, "--apply"], hw)
        rc2, out2 = _run(["check", "--file", os.path.join(hw, HARNESS_LEDGER), "--check"], hw)
        case("intake --apply の後も台帳の check は exit 0", rc == 0 and rc2 == 0 and "2 行を足した" in out, out + out2)
        # まとめた結果が main に入ると、元のブランチは absorbed（閉じてよい）になる
        g(hw, "checkout", "-q", "-B", "main", "origin/main")
        g(hw, "checkout", "-q", "--", ".")
        _run(["intake", "--root", hw, "--apply"], hw)
        g(hw, "commit", "-q", "-am", "intake"); g(hw, "push", "-q", "origin", "main")
        g(hw, "fetch", "-q", "origin")
        rc, out = _run(["intake", "--root", hw, "--json"], hw)
        js = json.loads(out.strip().splitlines()[-1]) if rc == 0 else {}
        st = {b["branch"]: b["status"] for b in js.get("branches", [])}
        case("main に入った後、持ち帰りブランチは absorbed・新しい行 0",
             rc == 0 and not js.get("new_rows") and
             all(v == "absorbed" for k, v in st.items() if k.startswith("learn/findings-sample-app-test-")), out)
        g(hw, "push", "-q", "origin", "HEAD:refs/heads/" + INTAKE_BRANCH)
        g(hw, "fetch", "-q", "origin", "+refs/heads/learn/*:refs/remotes/origin/learn/*")
        rc, out = _run(["intake", "--root", hw, "--json"], hw)
        case("intake 自身のブランチは走査しない", rc == 0 and INTAKE_BRANCH + " " not in out and
             INTAKE_BRANCH + '"' not in out, out)
        rc, out = _run(["intake", "--root", hw, "--base", "origin/nowhere"], hw)
        case("基準の台帳が読めなければ exit 2（0 件と言わない）", rc == 2, out)

        # 11. add の consumer 名の既定（worktree の dir 名でずれた・f-2026-09-14-002）
        am = os.path.join(T, "app-main")
        os.makedirs(am)
        g(am, "init", "-q", "-b", "main")
        open(os.path.join(am, "README"), "w").close()
        g(am, "add", "-A"); g(am, "commit", "-q", "-m", "init")
        wt = os.path.join(T, "app-main-wt-feature")
        g(am, "worktree", "add", "-q", "-b", "feat", wt)
        rc, out = _run(["add", "--kind", "docs", "--component", "x", "--summary", "worktree から記録"], wt)
        o = (read_ledger(os.path.join(wt, CONSUMER_LEDGER))[0] or [(0, {})])[0][1]
        case("worktree で add すると consumer 名は主 checkout の dir 名（worktree の dir 名でない）",
             rc == 0 and o.get("consumer") == "app-main" and "主 checkout" in out, out)
        nd = os.path.join(T, "renamed-dir")
        os.makedirs(os.path.join(nd, ".claude"))
        with open(os.path.join(nd, CONSUMER_LEDGER), "w", encoding="utf-8") as f:
            f.write(json.dumps({"id": "f-2026-01-01-001", "consumer": "realname", "at": now_utc(), "kind": "docs",
                                "component": "c", "summary": "既存", "status": "open"}) + "\n")
        rc, out = _run(["add", "--root", nd, "--kind", "docs", "--component", "x", "--summary", "2 件目"], nd)
        case("台帳に名が 1 つだけ在ればその名を使う", rc == 0 and read_ledger(os.path.join(nd, CONSUMER_LEDGER))[0][-1][1]
             .get("consumer") == "realname" and "台帳の既存の名" in out, out)

        # 12. ナレッジのカード（P1）: 台帳の 1 行を広げた形を同じ check で守る
        base = {"id": "f-2026-06-06-001", "consumer": "k", "at": now_utc(), "kind": "docs", "component": "c",
                "summary": "s", "status": "open"}
        case("card 無しの行（従来の形）は通る", validate(base) == [])
        case("card=decision で adr 無しは拒否", any("adr 必須" in v for v in validate(dict(base, card="decision"))))
        case("card=decision で adr があれば通る", validate(dict(base, card="decision", adr="docs/adr/0001-cards.md")) == [])
        case("card=incident で evidence 無しは拒否", any("evidence 必須" in v for v in validate(dict(base, card="incident"))))
        case("card の語彙外は拒否", any("card が語彙外" in v for v in validate(dict(base, card="memo"))))
        case("raw_ref に URL は拒否（生の記録は id で指す）",
             any("raw_ref" in v for v in validate(dict(base, card="runbook", raw_ref="https://example.invalid/x"))))
        case("raw_ref が docs/knowledge/<id> なら通る", validate(dict(base, card="runbook", raw_ref="docs/knowledge/rb-001")) == [])
        rc, out = _run(["add", "--card", "decision", "--kind", "docs", "--component", "x", "--summary", "決めた"], wt)
        rc2, out2 = _run(["add", "--card", "decision", "--adr", "docs/adr/0001-cards.md", "--kind", "docs", "--component", "x",
                          "--summary", "決めた"], wt)
        case("add --card decision は --adr 無しで exit 1・案内どおり --adr を足せば exit 0", rc == 1 and rc2 == 0, out + out2)

        # 13. intake --from-ledger（正本側から consumer の台帳を直に読む・id の衝突の付け替え・判定のずれ）
        h3 = os.path.join(T, "h3")
        os.makedirs(os.path.join(h3, "findings"))
        hl3 = os.path.join(h3, HARNESS_LEDGER)
        row = {"consumer": "ura", "at": "2026-11-10T00:00:00Z", "kind": "gap", "component": "c"}
        write_ledger(hl3, [dict(row, id="f-2026-11-10-001", summary="同じ行", status="fixed",
                                resolution={"pr": 1}),
                           dict(row, id="f-2026-11-10-012", summary="正本の 012（別の中身）", status="open")])
        cl3 = os.path.join(T, "ura-ledger.jsonl")
        write_ledger(cl3, [dict(row, id="f-2026-11-10-001", summary="同じ行", status="open", synced_at=now_utc()),
                           dict(row, id="f-2026-11-10-012", summary="手元の 012", status="open", synced_at=now_utc()),
                           dict(row, id="f-2026-11-10-013", summary="新しい行", status="open", synced_at=None)])
        rc, out = _run(["intake", "--from-ledger", cl3, "--file", hl3, "--check"], h3)
        case("from-ledger --check: 未取り込み・衝突・判定のずれがあれば exit 1（書かない）",
             rc == 1 and "新規 2（うち付け替え 1）" in out and "判定のずれ 1" in out and len(read_ledger(hl3)[0]) == 2, out)
        case("from-ledger: 読み替え表に 012 → 101 を出す", "ura/f-2026-11-10-012 → ura/f-2026-11-10-101" in out, out)
        rc, out = _run(["intake", "--from-ledger", cl3, "--file", hl3, "--apply"], h3)
        h3rows = {key_of(o): o for _, o in read_ledger(hl3)[0]}
        rem = h3rows.get("ura/f-2026-11-10-101", {})
        case("from-ledger --apply: 衝突した行は 101 に付け替え origin_id に元の id・正本の 012 は触らない",
             rc == 0 and rem.get("origin_id") == "f-2026-11-10-012" and rem.get("summary") == "手元の 012"
             and h3rows["ura/f-2026-11-10-012"]["summary"].startswith("正本の 012") and "synced_at" not in rem, out)
        rc, out = _run(["check", "--file", hl3, "--check"], h3)
        case("取り込んだ後の正本の台帳は check exit 0", rc == 0, out)
        rc, out = _run(["intake", "--from-ledger", cl3, "--file", hl3, "--check"], h3)
        case("取り込んだ後も consumer の判定が古ければ from-ledger --check は exit 1", rc == 1 and "判定のずれ" in out, out)
        rc, out = _run(["pull", "--file", cl3, "--harness", h3, "--check"], h3)
        case("consumer 側 pull --check: 正本の判定が写っていなければ exit 1（逆写しの漏れ・C-036）",
             rc == 1 and "pull --apply" in out, out)
        rc, out = _run(["pull", "--file", cl3, "--harness", h3, "--apply"], h3)
        crow3 = {key_of(o): o for _, o in read_ledger(cl3)[0]}
        case("pull --apply: 付け替えを consumer にも写し、正本だけの 012 も写す",
             rc == 0 and crow3.get("ura/f-2026-11-10-101", {}).get("origin_id") == "f-2026-11-10-012"
             and crow3.get("ura/f-2026-11-10-012", {}).get("summary", "").startswith("正本の 012")
             and crow3.get("ura/f-2026-11-10-001", {}).get("status") == "fixed", out)
        rc, out = _run(["pull", "--file", cl3, "--harness", h3, "--check"], h3)
        rc2, out2 = _run(["intake", "--from-ledger", cl3, "--file", hl3, "--check"], h3)
        case("案内どおり pull --apply した後は pull --check も from-ledger --check も exit 0", rc == 0 and rc2 == 0, out + out2)
        rc, out = _run(["check", "--file", cl3, "--check"], h3)
        case("写した後の consumer の台帳も check exit 0", rc == 0, out)
        with open(hl3, "a", encoding="utf-8") as f:
            f.write(json.dumps(dict(row, id="f-2026-11-10-102", origin_id="f-2026-11-10-012", summary="二重",
                                    status="open")) + "\n")
        rc, out = _run(["check", "--file", hl3, "--check"], h3)
        case("1 つの元の id を 2 行へ付け替えたら check exit 1", rc == 1 and "origin ura/f-2026-11-10-012" in out, out)
        rc, out = _run(["intake", "--from-ledger", os.path.join(T, "nope.jsonl"), "--file", hl3], h3)
        case("consumer の台帳が無ければ exit 2（0 件と言わない）", rc == 2, out)

    n_ok = sum(1 for _, ok, _ in results if ok)
    for name, ok, detail in results:
        print("  {} {}".format("✅" if ok else "❌", name))
        if not ok and detail:
            print("     " + detail.strip().replace("\n", "\n     ")[:600])
    print("\nself-test: {}/{} passed".format(n_ok, len(results)))
    return 0 if n_ok == len(results) else 1


# ───────────────────────── CLI ─────────────────────────

def build_parser():
    p = argparse.ArgumentParser(prog="finding.py", description="ハーネスの課題を記録し正本へ持ち帰る台帳")
    p.add_argument("--self-test", action="store_true", help="hermetic な自己検査")
    sub = p.add_subparsers(dest="cmd")

    def common(sp):
        sp.add_argument("--file", help="台帳のパス（既定: 正本なら findings/consumer-findings.jsonl、consumer なら .claude/harness-findings.jsonl）")
        sp.add_argument("--root", help="リポジトリのルート（既定: git toplevel）")
        sp.add_argument("--json", action="store_true")

    a = sub.add_parser("add", help="1 件記録する"); common(a)
    a.add_argument("--kind", required=True, choices=KINDS)
    a.add_argument("--component", required=True, help="ゲート / skill / engine / 標準の節")
    a.add_argument("--summary", required=True)
    a.add_argument("--evidence", help="コマンドと exit code（false-positive / missed / bug-pattern は必須）")
    a.add_argument("--stage", choices=STAGES)
    a.add_argument("--severity", choices=SEVERITIES, default="warn")
    a.add_argument("--expected"); a.add_argument("--actual")
    a.add_argument("--consumer", help="コードネーム（既定: PH_CONSUMER → 台帳の既存の名 → 主 checkout の dir 名 → dir 名）")
    a.add_argument("--card", choices=CARDS, help="ナレッジのカードの種類（既定は付けない = harness-issue）")
    a.add_argument("--adr", help="card=decision の指す ADR（ADR-NNN か .md のパス）")
    a.add_argument("--raw-ref", help="生の記録の在処（docs/knowledge/<id>）")

    l = sub.add_parser("list"); common(l); l.add_argument("--status", choices=STATUSES)
    s = sub.add_parser("stats"); common(s)
    c = sub.add_parser("check"); common(c)
    c.add_argument("--check", action="store_true", help="違反があれば exit 1")
    c.add_argument("--allow-missing", action="store_true", help="台帳が無くても exit 0（consumer の CI 向け）")
    y = sub.add_parser("sync", help="正本へ持ち帰る"); common(y)
    y.add_argument("--harness", help="正本の clone（PH_HARNESS_ROOT でも可。無ければ settings.json の marketplace url から一時 clone）")
    y.add_argument("--apply", action="store_true", help="正本の clone に直接追記（commit / PR は手で）")
    y.add_argument("--push", action="store_true", help="一時 worktree → commit → push（PR は正本の findings-intake がまとめる）")
    u = sub.add_parser("pull", help="正本側の triage（status / resolution）を consumer の同 id へ写す"); common(u)
    u.add_argument("--harness", help="正本の clone（無ければ settings.json の marketplace url から一時 clone）")
    u.add_argument("--apply", action="store_true", help="consumer の台帳に書く（既定は preview）")
    u.add_argument("--check", action="store_true", help="写すもの（判定・付け替え・正本だけの行）が 1 件でもあれば exit 1")
    i = sub.add_parser("intake", help="正本側で learn/findings-* の新しい行を 1 つにまとめる"); common(i)
    i.add_argument("--remote", default="origin")
    i.add_argument("--base", help="基準（既定: <remote>/main）")
    i.add_argument("--apply", action="store_true", help="作業ツリーの台帳に足す（既定は preview）")
    i.add_argument("--from-ledger", help="consumer の台帳（consumer の clone の .claude/harness-findings.jsonl）を直に読む")
    i.add_argument("--check", action="store_true",
                   help="--from-ledger で、取り込んでいない行・判定のずれ・検査で落ちる行が 1 件でもあれば exit 1")
    t = sub.add_parser("triage", help="正本側で status を更新"); common(t)
    t.add_argument("--id", required=True, help="consumer/id")
    t.add_argument("--status", required=True, choices=STATUSES)
    t.add_argument("--pr", type=int); t.add_argument("--promoted-to"); t.add_argument("--note")
    return p


def main(argv=None):
    p = build_parser()
    opts = p.parse_args(argv)
    if opts.self_test:
        return self_test()
    if not opts.cmd:
        p.print_help()
        return 2
    return {"add": cmd_add, "list": cmd_list, "stats": cmd_stats, "check": cmd_check,
            "sync": cmd_sync, "pull": cmd_pull, "triage": cmd_triage,
            "intake": cmd_intake}[opts.cmd](opts)


if __name__ == "__main__":
    sys.exit(main())
