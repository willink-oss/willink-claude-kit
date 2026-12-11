#!/usr/bin/env python3
"""security-backlog.py — セキュリティの課題を後回しにしない（開発標準 §19-4・2026-11-10）

「動くものを先に」で、セキュリティの課題が台帳に溜まり続けるのを止める。2 つの検査を持つ。

  ledger      課題の台帳（JSON Lines・finding.py と同じ形）を読み、次のどれかなら exit 1:
                - open（open / triaged）のうち kind=security が --max-ratio（既定 0.0099 = 1% 未満・開発標準 §22 J1）を超える
                - severity=block の security が --max-days（既定 14 日）を超えて open のまま
              比率は目安で、重い 1 件は比率に関係なく止める（比率が低くても重い穴 1 つで事故になる）。
  exceptions  依存の脆弱性検査の例外（osv-scanner.toml の [[IgnoredVulns]]）を全部読み、次のどれかなら exit 1:
                - reason が無い・空
                - ignoreUntil が無い・過去・--max-days（既定 30 日）より先
              「今すぐ直せないから例外」は期限つきでだけ許す。期限が来たら CI が赤になり、見直しを促す。

使い方:
  python3 scripts/security-backlog.py ledger [--file findings/consumer-findings.jsonl]
  python3 scripts/security-backlog.py exceptions [--root .]
  python3 scripts/security-backlog.py --self-test

exit 0 = 合格 / 1 = 違反あり / 2 = 測れない（台帳が無い・読めない・0 行）
出力は必ず分母つき（走査 N 件のうち M 件）。
"""
import argparse
import datetime as dt
import json
import os
import re
import sys
import tempfile

OPEN = ("open", "triaged")
SECURITY_KIND = "security"


def _date(s):
    """ISO-8601 の日付・日時から date を返す。読めなければ None。"""
    if isinstance(s, dt.datetime):
        return s.date()
    if isinstance(s, dt.date):
        return s
    m = re.match(r"(\d{4})-(\d{2})-(\d{2})", str(s or ""))
    if not m:
        return None
    try:
        return dt.date(int(m.group(1)), int(m.group(2)), int(m.group(3)))
    except ValueError:
        return None


def check_ledger(rows, today, max_ratio=0.0099, max_days=14):
    """純関数。違反の一覧と、分母の数を返す。"""
    opened = [r for r in rows if r.get("status") in OPEN]
    sec = [r for r in opened if r.get("kind") == SECURITY_KIND]
    out = []
    if opened and len(sec) / len(opened) > max_ratio:
        out.append("open の security が {}/{} 件（{:.1%}）で上限 {:.0%} を超える".format(
            len(sec), len(opened), len(sec) / len(opened), max_ratio))
    for r in sec:
        if r.get("severity") != "block":
            continue
        d = _date(r.get("at"))
        if d is None:
            out.append("{}: 記録日 at が読めない（重い security の滞留を測れない）".format(r.get("id", "?")))
        elif (today - d).days > max_days:
            out.append("{}: 重い security が {} 日 open のまま（上限 {} 日）".format(
                r.get("id", "?"), (today - d).days, max_days))
    return out, len(rows), len(opened), len(sec)


# osv-scanner.toml の [[IgnoredVulns]] だけを読む最小の読み方（tomllib が無い 3.10 以下でも動くように）
def _parse_ignored(text):
    try:
        import tomllib  # 3.11+
        return tomllib.loads(text).get("IgnoredVulns", []) or []
    except ModuleNotFoundError:
        pass
    items, cur = [], None
    for line in text.splitlines():
        s = line.split("#", 1)[0].strip() if not line.strip().startswith("reason") else line.strip()
        if s == "[[IgnoredVulns]]":
            cur = {}
            items.append(cur)
            continue
        if s.startswith("["):
            cur = None
            continue
        if cur is None or "=" not in s:
            continue
        k, v = (x.strip() for x in s.split("=", 1))
        cur[k] = v.strip('"')
    return items


def check_exceptions(files, today, max_days=30):
    """files は [(相対パス, 本文)]。違反の一覧と、例外の件数を返す。"""
    out, n = [], 0
    for rel, text in files:
        try:
            items = _parse_ignored(text)
        except Exception as e:  # 壊れた設定は黙って通さない
            out.append("{}: 読めない（{}）".format(rel, e))
            continue
        for it in items:
            n += 1
            vid = it.get("id", "?")
            if not str(it.get("reason", "")).strip():
                out.append("{}: {} に理由（reason）が無い".format(rel, vid))
            until = _date(it.get("ignoreUntil"))
            if until is None:
                out.append("{}: {} に期限（ignoreUntil）が無い".format(rel, vid))
            elif until < today:
                out.append("{}: {} の期限 {} が過ぎた（直ったかを見直す）".format(rel, vid, until))
            elif (until - today).days > max_days:
                out.append("{}: {} の期限 {} が {} 日より先".format(rel, vid, until, max_days))
    return out, n


def walk_exceptions(root):
    found = []
    for dp, dns, fns in os.walk(root):
        dns[:] = [d for d in dns if d not in (".git", "node_modules", "dist", ".venv")]
        for fn in fns:
            if fn == "osv-scanner.toml":
                p = os.path.join(dp, fn)
                with open(p, encoding="utf-8") as fh:
                    found.append((os.path.relpath(p, root), fh.read()))
    return sorted(found)


def run_ledger(path, today, max_ratio, max_days):
    if not os.path.isfile(path):
        print("❓ 台帳が無い: {}（0 件とは言わない）".format(path))
        return 2
    rows = []
    with open(path, encoding="utf-8") as fh:
        for i, line in enumerate(fh, 1):
            if not line.strip():
                continue
            try:
                rows.append(json.loads(line))
            except ValueError:
                print("❓ {}:{} が JSON として読めない".format(path, i))
                return 2
    if not rows:
        print("❓ 台帳が 0 行: {}（走査 0 件は正常系にしない）".format(path))
        return 2
    v, n, n_open, n_sec = check_ledger(rows, today, max_ratio, max_days)
    print("── security-backlog ledger: 走査 {} 行 / open {} 件のうち security {} 件".format(n, n_open, n_sec))
    for x in v:
        print("  ❌ " + x)
    print("❌ 違反 {} 件".format(len(v)) if v else "✅ 上限内（比率 {:.0%} 以下・重い security の滞留 {} 日以内）".format(max_ratio, max_days))
    return 1 if v else 0


def run_exceptions(root, today, max_days):
    files = walk_exceptions(root)
    v, n = check_exceptions(files, today, max_days)
    print("── security-backlog exceptions: osv-scanner.toml {} 本・例外 {} 件".format(len(files), n))
    for x in v:
        print("  ❌ " + x)
    print("❌ 違反 {} 件".format(len(v)) if v else "✅ 例外 {} 件はどれも理由と {} 日以内の期限を持つ".format(n, max_days))
    return 1 if v else 0


def self_test():
    T = dt.date(2026, 11, 10)
    cases = []
    def row(i, kind="gap", status="open", sev="warn", at="2026-11-09T00:00:00Z"):
        return {"id": "f-%d" % i, "kind": kind, "status": status, "severity": sev, "at": at}
    base = [row(i) for i in range(19)]
    # ledger: 通す側
    v, *_ = check_ledger([row(i) for i in range(199)] + [row(99, "security")], T)
    cases.append(("open 200 件のうち security 1 件（0.5%）は通す", v == []))
    v, *_ = check_ledger(base + [row(99, "security", status="fixed")] * 5, T)
    cases.append(("fixed の security は数えない", v == []))
    # ledger: 止める側
    v, *_ = check_ledger([row(i) for i in range(99)] + [row(99, "security")], T)
    cases.append(("open 100 件のうち security 1 件（1%）は止める（1% 未満が決まり）", len(v) == 1 and "上限" in v[0]))
    old = row(97, "security", sev="block", at="2026-10-20T00:00:00Z")
    v, *_ = check_ledger([row(i) for i in range(199)] + [old], T)
    cases.append(("比率 0.5% でも、重い security が 21 日 open なら止める", len(v) == 1 and "21 日" in v[0]))
    v, *_ = check_ledger(base + [row(96, "security", sev="block", at="not-a-date")], T)
    cases.append(("重い security の記録日が読めなければ止める（測れないを通さない）", any("読めない" in x for x in v)))
    # ledger: 案内どおりの直し方で通る
    fixed = dict(old, status="fixed")
    v, *_ = check_ledger([row(i) for i in range(99)] + [fixed], T)
    cases.append(("代替手順: 重い security を直して fixed にすれば通る", v == []))
    # run_ledger: 0 行・無い は 2
    with tempfile.TemporaryDirectory() as d:
        p = os.path.join(d, "l.jsonl")
        open(p, "w").close()
        cases.append(("台帳が 0 行なら exit 2", run_ledger(p, T, 0.05, 14) == 2))
        cases.append(("台帳が無ければ exit 2", run_ledger(os.path.join(d, "none.jsonl"), T, 0.05, 14) == 2))
    # exceptions
    ok = '[[IgnoredVulns]]\nid = "GHSA-x"\nignoreUntil = 2026-12-01T00:00:00Z\nreason = "直った版が無い"\n'
    v, n = check_exceptions([("a/osv-scanner.toml", ok)], T)
    cases.append(("理由と 30 日以内の期限を持つ例外は通す", v == [] and n == 1))
    v, _ = check_exceptions([("a/osv-scanner.toml", ok.replace('reason = "直った版が無い"\n', ""))], T)
    cases.append(("理由の無い例外は止める", len(v) == 1 and "理由" in v[0]))
    v, _ = check_exceptions([("a/osv-scanner.toml", ok.replace("ignoreUntil = 2026-12-01T00:00:00Z\n", ""))], T)
    cases.append(("期限の無い例外は止める", len(v) == 1 and "期限" in v[0]))
    v, _ = check_exceptions([("a/osv-scanner.toml", ok.replace("2026-12-01", "2026-11-01"))], T)
    cases.append(("期限の過ぎた例外は止める", len(v) == 1 and "過ぎた" in v[0]))
    v, _ = check_exceptions([("a/osv-scanner.toml", ok.replace("2026-12-01", "2027-06-01"))], T)
    cases.append(("30 日より先の期限は止める（実質の無期限を許さない）", len(v) == 1 and "より先" in v[0]))
    v, _ = check_exceptions([("a/osv-scanner.toml", ok.replace("2026-12-01", "2027-06-01"))], T, max_days=365)
    cases.append(("代替手順: 期限を 30 日以内に縮めれば通る（上限を変えた時の確認）", v == []))
    v, _ = check_exceptions([("a/osv-scanner.toml", "[[IgnoredVulns]\nbroken")], T)
    cases.append(("壊れた設定は通さない", len(v) >= 1))
    with tempfile.TemporaryDirectory() as d:
        os.makedirs(os.path.join(d, "x", "node_modules", "y"))
        with open(os.path.join(d, "x", "osv-scanner.toml"), "w") as fh:
            fh.write(ok)
        with open(os.path.join(d, "x", "node_modules", "y", "osv-scanner.toml"), "w") as fh:
            fh.write("garbage")
        cases.append(("node_modules の中は見ない・リポの設定は拾う", [r for r, _ in walk_exceptions(d)] == ["x/osv-scanner.toml"]))
    failed = [c for c, ok_ in cases if not ok_]
    for c, ok_ in cases:
        print("  {} {}".format("✅" if ok_ else "❌", c))
    print("{} self-test: {}/{} passed".format("✅" if not failed else "❌", len(cases) - len(failed), len(cases)))
    return 1 if failed else 0


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--self-test", action="store_true")
    sub = ap.add_subparsers(dest="cmd")
    a = sub.add_parser("ledger")
    a.add_argument("--file", default="findings/consumer-findings.jsonl")
    a.add_argument("--max-ratio", type=float, default=0.0099)
    a.add_argument("--max-days", type=int, default=14)
    a.add_argument("--today")
    b = sub.add_parser("exceptions")
    b.add_argument("--root", default=".")
    b.add_argument("--max-days", type=int, default=30)
    b.add_argument("--today")
    o = ap.parse_args(argv)
    if o.self_test:
        return self_test()
    if not o.cmd:
        ap.print_help()
        return 2
    today = _date(o.today) if getattr(o, "today", None) else dt.date.today()
    if o.cmd == "ledger":
        return run_ledger(o.file, today, o.max_ratio, o.max_days)
    return run_exceptions(o.root, today, o.max_days)


if __name__ == "__main__":
    sys.exit(main())
