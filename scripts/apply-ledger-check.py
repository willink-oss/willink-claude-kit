#!/usr/bin/env python3
"""apply-ledger-check.py — 一括で当てた設定が今も当たっているかを、台帳と実測の突き合わせで見る（読み取りのみ）。

なぜ要るか:
  全リポに当てた設定（merge の方式・必須チェック等）が翌日 1 本だけ戻り、5 日気づかなかった。
  新しく作ったリポが適用の対象に入らないまま動いていた。指標が 5 週間一度も測られていなかった。
  「一度適用した」を「今もそうである」と読まないために、適用の対象は機械可読の台帳に置き、
  実測と突き合わせ、台帳に無い対象（未分類）は exit 1 で落とす。

入力（どちらも JSON・中身は使う側のリポが持つ。この正本には対象の一覧を置かない）:
  --ledger   {"targets": {"<名前>": {"class": "<分類>", "expect": {"<キー>": <値>, ...}}, ...},
              "excluded": {"<名前>": "<理由>", ...}}
             class が "none"（当てない）なら expect は見ない。excluded は理由が必須
  --observed [{"name": "<名前>", "state": {"<キー>": <値>, ...}}, ...]
             実測の結果（例: gh api で各リポの設定を引いて並べたもの）。"-" で stdin
             1 件の state が null なら、その対象は「測れていない」（0 件や一致と混ぜない）

判定:
  drift      台帳の expect と実測の値が違う（黙って戻った） → exit 1
  unclassified 実測に在るのに台帳に無い（新しい対象が分母に無音で入った） → exit 1
  unmeasured 台帳に在るのに実測に無い・state が null → exit 1（測れていない）
  走査 0 件 → exit 2

定期の実測（いつ・何で引くか）は使う側の定期実行に置く。台帳を作った回に、その定期実行も作る。

usage:
  apply-ledger-check.py --ledger L.json --observed O.json [--json]
  apply-ledger-check.py --self-test
"""

import argparse
import json
import os
import subprocess
import sys
import tempfile


def evaluate(ledger, observed):
    """純関数。(rows, counts) を返す。"""
    targets = ledger.get("targets") or {}
    excluded = ledger.get("excluded") or {}
    obs = {}
    for o in observed:
        if isinstance(o, dict) and o.get("name"):
            obs[str(o["name"])] = o.get("state")
    rows = []
    for name in sorted(set(targets) | set(obs)):
        if name in excluded:
            rows.append({"name": name, "verdict": "excluded", "detail": excluded[name]})
            continue
        if name not in targets:
            rows.append({"name": name, "verdict": "unclassified", "detail": "台帳に無い（分類を決めて targets に足す）"})
            continue
        t = targets[name] or {}
        if name not in obs or obs[name] is None:
            rows.append({"name": name, "verdict": "unmeasured", "detail": "実測に無い・値が取れていない"})
            continue
        if t.get("class") == "none":
            rows.append({"name": name, "verdict": "ok", "detail": "当てない（class=none）"})
            continue
        state = obs[name] if isinstance(obs[name], dict) else {}
        diff = [f"{k}: 期待 {v!r} / 実測 {state.get(k, '（無い）')!r}"
                for k, v in sorted((t.get("expect") or {}).items()) if state.get(k, object()) != v]
        rows.append({"name": name, "verdict": "drift" if diff else "ok", "detail": "; ".join(diff)})
    counts = {k: sum(r["verdict"] == k for r in rows) for k in ("ok", "drift", "unclassified", "unmeasured", "excluded")}
    return rows, counts


def bad_excluded(ledger):
    return sorted(n for n, why in (ledger.get("excluded") or {}).items() if not str(why or "").strip())


def run(ledger_path, observed_path, as_json=False):
    try:
        ledger = json.load(open(ledger_path, encoding="utf-8"))
        observed = json.load(sys.stdin if observed_path == "-" else open(observed_path, encoding="utf-8"))
    except (OSError, ValueError) as e:
        print(f"❓ 台帳か実測が読めない（0 件ではなく不明）: {e}")
        return 2
    if not isinstance(ledger, dict) or not isinstance(observed, list):
        print("❓ 台帳は object・実測は配列で渡す")
        return 2
    bad = bad_excluded(ledger)
    if bad:
        print(f"❓ 理由の無い除外がある: {', '.join(bad)}")
        return 2
    rows, c = evaluate(ledger, observed)
    if not rows:
        print("❗ 走査 0 件（台帳も実測も空）— 正常系ではない")
        return 2
    rc = 1 if (c["drift"] or c["unclassified"] or c["unmeasured"]) else 0
    if as_json:
        print(json.dumps({"exit": rc, "counts": c, "rows": rows}, ensure_ascii=False))
        return rc
    print(f"# apply-ledger-check — 走査 {len(rows)} 件 / 一致 {c['ok']} / ずれ {c['drift']} / 未分類 {c['unclassified']}"
          f" / 測れていない {c['unmeasured']} / 除外 {c['excluded']}")
    mark = {"drift": "❌ ずれ", "unclassified": "❌ 未分類", "unmeasured": "❓ 測れていない"}
    for r in rows:
        if r["verdict"] in mark:
            print(f"  {mark[r['verdict']]}  {r['name']} — {r['detail']}")
    if rc:
        print("  → ずれは設定を当て直す（当て直しが L3 なら判断を仰ぐ）。未分類は台帳の targets に分類を足すか、"
              "excluded に理由つきで足す。測れていないのは実測の取り方を直す（0 件と読まない）")
    return rc


def self_test():
    ok = True

    def expect(name, cond):
        nonlocal ok
        print(("✅ " if cond else "❌ ") + name)
        ok = ok and cond

    ledger = {"targets": {"a": {"class": "app", "expect": {"squash_only": True}},
                          "b": {"class": "app", "expect": {"squash_only": True}},
                          "c": {"class": "none"}}, "excluded": {"z": "読み取り専用の写し"}}
    obs = [{"name": "a", "state": {"squash_only": True}}, {"name": "b", "state": {"squash_only": True}},
           {"name": "c", "state": {}}, {"name": "z", "state": {}}]
    rows, c = evaluate(ledger, obs)
    expect("全部一致なら ずれ 0・未分類 0", c["drift"] == 0 and c["unclassified"] == 0 and c["ok"] == 3)

    d = tempfile.mkdtemp()

    def files(led, ob):
        lp, op = os.path.join(d, "l.json"), os.path.join(d, "o.json")
        json.dump(led, open(lp, "w"))
        json.dump(ob, open(op, "w"))
        return lp, op

    me = os.path.abspath(__file__)

    def launch(led, ob):
        lp, op = files(led, ob)
        return subprocess.run([sys.executable, me, "--ledger", lp, "--observed", op], capture_output=True, text=True)

    reverted = [dict(o) for o in obs]
    reverted[1] = {"name": "b", "state": {"squash_only": False}}
    r = launch(ledger, reverted)
    expect("1 本だけ黙って戻ったら exit 1 で名前を出す", r.returncode == 1 and "ずれ  b" in r.stdout)
    new_repo = obs + [{"name": "new", "state": {"squash_only": False}}]
    r = launch(ledger, new_repo)
    expect("台帳に無い新しい対象は未分類で exit 1", r.returncode == 1 and "未分類  new" in r.stdout)
    led2 = json.loads(json.dumps(ledger))
    led2["targets"]["new"] = {"class": "app", "expect": {"squash_only": True}}
    r = launch(led2, new_repo[:-1] + [{"name": "new", "state": {"squash_only": True}}])
    expect("案内どおり台帳に分類を足し、設定を当て直すと exit 0", r.returncode == 0)
    r = launch(ledger, [o for o in obs if o["name"] != "a"] + [{"name": "a", "state": None}])
    expect("値が取れていない対象は「測れていない」で exit 1（一致と混ぜない）", r.returncode == 1 and "測れていない  a" in r.stdout)
    r = launch({"targets": {}, "excluded": {"z": ""}}, obs)
    expect("理由の無い除外は exit 2", r.returncode == 2)
    r = launch({"targets": {}}, [])
    expect("走査 0 件は exit 2", r.returncode == 2)
    print("self-test:", "OK" if ok else "NG")
    return 0 if ok else 1


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--ledger")
    ap.add_argument("--observed")
    ap.add_argument("--json", action="store_true")
    ap.add_argument("--self-test", action="store_true")
    a = ap.parse_args()
    if a.self_test:
        return self_test()
    if not a.ledger or not a.observed:
        ap.error("--ledger と --observed が要る")
    return run(a.ledger, a.observed, a.json)


if __name__ == "__main__":
    sys.exit(main())
