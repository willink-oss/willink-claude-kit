#!/usr/bin/env python3
"""ledger-gate.py — 課題の台帳（ナレッジ台帳）が滞留していないかを 3 つの条件で測るゲート

なぜ在るか（2026-11-10 取り込み P-029・ナレッジマネジメントの決定 2026-10-19）:
  課題の台帳は「記録 → 持ち帰り → triage → 昇格（標準・fixture・ゲート・skill へ）」で回す前提だが、
  実測で昇格 0 件のまま open が増え続けた（10/18 63 件中 open 50 → 11/2 98 件中 open 80）。
  「滞留したら赤」を機械で言うため、隔週の標準の見直しに 5 本目のゲートとして足す。
  強制は**知らせるだけ（advisory）**で始め、2 スプリント続けて漏れたら merge の前に止める（--check を配線する）。

赤の条件（どれも分母つきで印字する）:
  R1 stale       status=open のまま `at` から --max-open-days（既定 14）日を超えた
  R2 unpromoted  同じ型（--key・既定 kind と component）の未解決（open / triaged）が 2 つ以上の consumer に在る
                 ＝ 1 案件の事情でなく型なのに、まだ昇格していない
  R3 recurred    同じ型の行が promoted になった後に、新しい行が記録された（昇格した守りが効いていない）

usage:
  ledger-gate.py [--ledger findings/consumer-findings.jsonl ...] [--today YYYY-MM-DD] [--max-open-days 14]
                 [--key kind,component] [--check] [--json]
  ledger-gate.py --self-test
exit:
  0 = 知らせるだけ（既定）/ --check で赤 0 件
  1 = --check で赤が 1 件以上
  2 = 測れない（台帳が無い・読めない行がある・0 行）。0 件を合格と言わない
"""
import argparse
import json
import os
import subprocess
import sys
import tempfile
from datetime import date, datetime, timezone

UNRESOLVED = ("open", "triaged")


def _day(s):
    if not s:
        return None
    try:
        return datetime.fromisoformat(str(s).replace("Z", "+00:00")).astimezone(timezone.utc).date()
    except ValueError:
        try:
            return date.fromisoformat(str(s)[:10])
        except ValueError:
            return None


def load(paths):
    rows, bad, missing = [], [], []
    for p in paths:
        if not os.path.isfile(p):
            missing.append(p)
            continue
        with open(p, encoding="utf-8") as f:
            for i, line in enumerate(f, 1):
                if not line.strip():
                    continue
                try:
                    r = json.loads(line)
                except ValueError:
                    bad.append("{}:{}".format(p, i))
                    continue
                if not isinstance(r, dict) or not r.get("id") or _day(r.get("at")) is None:
                    bad.append("{}:{}（id か at が無い / 読めない）".format(p, i))
                    continue
                rows.append(r)
    return rows, bad, missing


def evaluate(rows, today, max_open_days=14, key=("kind", "component")):
    def k(r):
        return tuple(str(r.get(x) or "") for x in key)

    stale = []
    for r in rows:
        if r.get("status") == "open":
            age = (today - _day(r["at"])).days
            if age > max_open_days:
                stale.append({"id": r["id"], "consumer": r.get("consumer"), "age_days": age, "key": list(k(r))})
    groups = {}
    for r in rows:
        if r.get("status") in UNRESOLVED:
            groups.setdefault(k(r), []).append(r)
    unpromoted = []
    for kk, rs in sorted(groups.items()):
        cons = sorted({str(r.get("consumer") or "") for r in rs})
        if len(cons) >= 2:
            unpromoted.append({"key": list(kk), "consumers": cons, "ids": sorted(r["id"] for r in rs)})
    recurred = []
    for r in rows:
        if r.get("status") != "promoted":
            continue
        res = r.get("resolution") or {}
        pday = _day(res.get("at")) or _day(r.get("at"))
        later = sorted(x["id"] for x in rows
                       if x is not r and k(x) == k(r) and _day(x["at"]) > pday)
        if later:
            recurred.append({"promoted": r["id"], "promoted_to": res.get("promoted_to"), "key": list(k(r)),
                             "after": later})
    return {"rows": len(rows), "open": sum(1 for r in rows if r.get("status") == "open"),
            "promoted": sum(1 for r in rows if r.get("status") == "promoted"),
            "stale": stale, "unpromoted": unpromoted, "recurred": recurred,
            "red": len(stale) + len(unpromoted) + len(recurred)}


def render(res, o):
    out = ["# ledger-gate — 台帳 {} 行（open {} / promoted {}）・基準日 {}・open の上限 {} 日".format(
        res["rows"], res["open"], res["promoted"], o.today, o.max_open_days)]
    out.append("  R1 open のまま {} 日超: {} / open {} 件".format(o.max_open_days, len(res["stale"]), res["open"]))
    for s in sorted(res["stale"], key=lambda x: -x["age_days"])[:10]:
        out.append("    · {} {} 日（{}）".format(s["id"], s["age_days"], "/".join(s["key"])))
    out.append("  R2 2 案件以上で同じ型なのに未昇格: {} 型".format(len(res["unpromoted"])))
    for u in res["unpromoted"][:10]:
        out.append("    · {} — {} 案件・{} 件".format("/".join(u["key"]), len(u["consumers"]), len(u["ids"])))
    out.append("  R3 昇格した後に再発: {}".format(len(res["recurred"])))
    for r in res["recurred"][:10]:
        out.append("    · {}（→ {}）の後に {}".format(r["promoted"], r["promoted_to"] or "?", ", ".join(r["after"][:5])))
    mode = "止める（--check）" if o.check else "知らせるだけ（advisory）"
    out.append("{} 赤 {} 件 — {}".format("❌" if res["red"] and o.check else ("⚠️" if res["red"] else "✅"), res["red"], mode))
    if res["red"]:
        out.append("  → 出口を付ける: 標準の節・fixture・ゲート/lint・skill・手順カードのまま・やらない（wontfix）のどれかへ"
                   "（finding.py triage --status promoted --promoted-to <先> / --status wontfix --note <理由>）")
    return "\n".join(out)


def self_test():
    me = os.path.abspath(__file__)
    results = []

    def case(name, ok, detail=""):
        results.append((name, bool(ok), detail))

    def cli(args):
        r = subprocess.run([sys.executable, me] + args, capture_output=True, text=True, check=False)
        return r.returncode, r.stdout + r.stderr

    def write(p, rows):
        with open(p, "w", encoding="utf-8") as f:
            for r in rows:
                f.write((r if isinstance(r, str) else json.dumps(r, ensure_ascii=False)) + "\n")

    def row(i, cons, at, status="open", kind="gap", comp="install.sh", **kw):
        d = {"id": i, "consumer": cons, "at": at, "status": status, "kind": kind, "component": comp,
             "summary": "s", "evidence": "e", "severity": "warn", "harness_commit": "x"}
        d.update(kw)
        return d

    with tempfile.TemporaryDirectory() as T:
        L = os.path.join(T, "l.jsonl")
        write(L, [
            row("f-1", "a", "2026-10-01T00:00:00Z"),                          # R1: 40 日 open
            row("f-2", "b", "2026-11-05T00:00:00Z"),                          # R2: f-1 と同じ型・別の consumer
            row("f-3", "a", "2026-11-08T00:00:00Z", kind="docs", comp="x"),   # 新しく単独 → 赤にならない
            row("f-4", "a", "2026-09-01T00:00:00Z", status="promoted", kind="missed", comp="hook",
                resolution={"at": "2026-09-10T00:00:00Z", "promoted_to": "core/hooks/x.sh"}),
            row("f-5", "c", "2026-10-20T00:00:00Z", status="fixed", kind="missed", comp="hook",
                resolution={"pr": 1}),                                        # R3: 昇格の後に再発
        ])
        base = ["--ledger", L, "--today", "2026-11-10"]
        rc, out = cli(base + ["--json"])
        js = json.loads(out.strip().splitlines()[-1])
        case("既定は知らせるだけ → 赤があっても exit 0", rc == 0 and js["red"] == 3, out)
        case("R1: open のまま 14 日超を拾う（新しい open は拾わない）", [s["id"] for s in js["stale"]] == ["f-1"], js["stale"])
        case("R2: 同じ型が 2 案件で未解決なら拾う（単独は拾わない）",
             [u["ids"] for u in js["unpromoted"]] == [["f-1", "f-2"]], js["unpromoted"])
        case("R3: 昇格した後の同じ型の記録を再発として拾う",
             js["recurred"] and js["recurred"][0]["after"] == ["f-5"], js["recurred"])
        rc, out = cli(base + ["--check"])
        case("--check で赤があれば exit 1 と出口の手順を案内", rc == 1 and "出口を付ける" in out, out)
        # 代替手順: 案内どおり出口を付ける（promoted / wontfix）と赤が消える
        write(L, [
            row("f-1", "a", "2026-10-01T00:00:00Z", status="promoted",
                resolution={"at": "2026-11-09T00:00:00Z", "promoted_to": "standards §3"}),
            row("f-2", "b", "2026-11-05T00:00:00Z", status="wontfix", resolution={"note": "やらない理由"}),
            row("f-3", "a", "2026-11-08T00:00:00Z", kind="docs", comp="x"),
        ])
        rc, out = cli(base + ["--check"])
        case("案内どおり出口を付けると --check でも exit 0", rc == 0 and "赤 0 件" in out, out)
        case("--max-open-days を縮めると新しい open も拾う",
             cli(base + ["--check", "--max-open-days", "1"])[0] == 1)
        # 測れない側
        rc, out = cli(["--ledger", os.path.join(T, "none.jsonl"), "--check"])
        case("台帳が無い → exit 2", rc == 2 and "無い" in out, out)
        write(L, [row("f-1", "a", "2026-10-01T00:00:00Z"), "{壊れた行"])
        rc, out = cli(base)
        case("読めない行がある → exit 2（黙って飛ばさない）", rc == 2 and "読めない" in out, out)
        write(L, [])
        rc, out = cli(base)
        case("0 行 → exit 2（0 件を合格と言わない）", rc == 2, out)

    n_ok = sum(1 for _, ok, _ in results if ok)
    for name, ok, detail in results:
        print("  {} {}".format("✅" if ok else "❌", name))
        if not ok and detail:
            print("     " + str(detail).strip().replace("\n", "\n     ")[:600])
    print("\nself-test: {}/{} passed".format(n_ok, len(results)))
    return 0 if n_ok == len(results) else 1


def main(argv=None):
    p = argparse.ArgumentParser(prog="ledger-gate.py", description="課題の台帳の滞留（14 日超の open・型の未昇格・昇格後の再発）")
    p.add_argument("--self-test", action="store_true")
    p.add_argument("--ledger", action="append")
    p.add_argument("--today")
    p.add_argument("--max-open-days", type=int, default=14)
    p.add_argument("--key", default="kind,component")
    p.add_argument("--check", action="store_true")
    p.add_argument("--json", action="store_true")
    o = p.parse_args(argv)
    if o.self_test:
        return self_test()
    o.ledger = o.ledger or ["findings/consumer-findings.jsonl"]
    try:
        o.today = date.fromisoformat(o.today) if o.today else datetime.now(timezone.utc).date()
    except ValueError:
        print("❗ --today は YYYY-MM-DD", file=sys.stderr)
        return 2
    rows, bad, missing = load(o.ledger)
    if missing or bad or not rows:
        for m in missing:
            print("❓ 台帳が無い: {}".format(m))
        for b in bad[:10]:
            print("❓ 読めない行: {}".format(b))
        if not rows and not missing and not bad:
            print("❓ 台帳が 0 行（0 件を合格と言わない）")
        print("ledger-gate: 測れない（exit 2）— 台帳 {} 本・読めた {} 行・読めない {} 行".format(len(o.ledger), len(rows), len(bad)))
        return 2
    res = evaluate(rows, o.today, o.max_open_days, tuple(x for x in o.key.split(",") if x))
    print(render(res, o))
    if o.json:
        print(json.dumps(res, ensure_ascii=False))
    return 1 if (o.check and res["red"]) else 0


if __name__ == "__main__":
    sys.exit(main())
