#!/usr/bin/env python3
"""declared-live-drift.py — 宣言（repo）と live（実際に動いている物）をバイト単位で突き合わせる。

なぜ在るか:

  - **「一度適用した」と「今もそうである」は別。** 一括で適用した設定が、翌日 1 本だけ元に戻っていた。
  - **live で動いている資産が repo に在るとは限らない。** 常駐で動いていたスクリプトと unit ファイルが、
    一度も commit されていなかった（端末が飛べば復元できない）。
  どちらも diff が出ないので、git log にも CI にも痕跡が残らない。live は正常に動き続けるので誰も困らない。
  文書には「導入した」と書いてあるので、読んだ人は入っていると思う。
  → 宣言の台帳（manifest）を正本にし、live を定期的に実測して突き合わせる。適用したら同じ回にこの検査を配線する。

判定（1 行ずつ）:
  OK            宣言と live が一致
  CONTENT_DRIFT 両方在るが中身が違う（live だけが更新された・live だけが戻った）
  UNTRACKED     live に在るのに、宣言した repo 側のファイルが無い（repo に入っていない）
  VANISHED      宣言に在るが live に無い（消した・改名した）
  UNCLASSIFIED  見張るディレクトリ（watch）に在るのに、どの宣言にも ignore にも無い（新しく作ったら書くまで赤）
  EXEMPT        理由を書いて対象外にした（理由が空なら manifest の誤りとして exit 2）
  UNKNOWN       読めなかった（空出力 ≠ 0 件）

manifest（JSON）:
  {
    "assets":  [{"id": "...", "repo": "<repo からの相対パス>", "live": "<live の絶対パス・~ 可>",
                 "exempt_reason": "<任意。書けば対象外>"}],
    "values":  [{"id": "...", "declared": <期待値>, "live_json": "<live の値を書き出した JSON>", "key": "a.b.c"}],
    "watch":   [{"dir": "<live のディレクトリ>", "suffixes": [".service", ".timer"],
                 "ignore": {"<ファイル名>": "<対象外の理由>"}}]
  }
  values の live 側は、呼び出し側が実測して JSON に書き出す（この engine はコマンドを実行しない・ネットワークに触れない）。

usage:
  declared-live-drift.py --manifest <m.json> [--repo-root .] [--json]
  declared-live-drift.py --self-test

exit:
  0 = 全部 OK / EXEMPT / 1 = ずれあり / 2 = 測れない（manifest が読めない・走査 0 件・UNKNOWN がある・理由の無い除外）
"""
import argparse
import hashlib
import json
import os
import subprocess
import sys
import tempfile


def _sha(path):
    try:
        with open(path, "rb") as fh:
            return hashlib.sha256(fh.read()).hexdigest()
    except FileNotFoundError:
        return False           # 無い
    except OSError:
        return None            # 読めない（不明）


def _expand(p):
    return os.path.expanduser(os.path.expandvars(p))


def _dig(doc, key):
    cur = doc
    for k in key.split(".") if key else []:
        if isinstance(cur, dict) and k in cur:
            cur = cur[k]
        else:
            return KeyError
    return cur


def check(manifest, repo_root):
    """純粋に近い関数（ファイルを読むだけ）。-> list of rows。"""
    rows = []
    declared_live = set()
    for a in manifest.get("assets", []) or []:
        aid = a.get("id") or a.get("live") or "?"
        live = _expand(a.get("live", ""))
        declared_live.add(os.path.abspath(live))
        if "exempt_reason" in a:
            reason = str(a.get("exempt_reason") or "").strip()
            rows.append({"id": aid, "verdict": "EXEMPT" if reason else "UNKNOWN",
                         "detail": reason or "exempt_reason が空（理由の無い除外は受けない）"})
            continue
        rs = _sha(os.path.join(repo_root, a.get("repo", ""))) if a.get("repo") else False
        ls = _sha(live) if live else False
        if rs is None or ls is None:
            v, det = "UNKNOWN", "読めない"
        elif ls is False:
            v, det = "VANISHED", "live に無い: {}".format(a.get("live"))
        elif rs is False:
            v, det = "UNTRACKED", "repo に無い: {}".format(a.get("repo"))
        elif rs != ls:
            v, det = "CONTENT_DRIFT", "sha256 repo={} live={}".format(rs[:12], ls[:12])
        else:
            v, det = "OK", ""
        rows.append({"id": aid, "verdict": v, "detail": det})

    for val in manifest.get("values", []) or []:
        vid = val.get("id", "?")
        try:
            with open(_expand(val.get("live_json", "")), encoding="utf-8") as fh:
                doc = json.load(fh)
        except (OSError, ValueError):
            rows.append({"id": vid, "verdict": "UNKNOWN", "detail": "live の値が読めない"})
            continue
        got = _dig(doc, val.get("key", ""))
        if got is KeyError:
            rows.append({"id": vid, "verdict": "VANISHED", "detail": "live に鍵が無い: {}".format(val.get("key"))})
        elif got != val.get("declared"):
            rows.append({"id": vid, "verdict": "CONTENT_DRIFT",
                         "detail": "宣言={} live={}".format(json.dumps(val.get("declared"), ensure_ascii=False),
                                                        json.dumps(got, ensure_ascii=False))})
        else:
            rows.append({"id": vid, "verdict": "OK", "detail": ""})

    for w in manifest.get("watch", []) or []:
        d = _expand(w.get("dir", ""))
        suf = tuple(w.get("suffixes") or ())
        ign = w.get("ignore") or {}
        try:
            names = sorted(os.listdir(d))
        except OSError:
            rows.append({"id": "watch:" + w.get("dir", ""), "verdict": "UNKNOWN", "detail": "ディレクトリが読めない"})
            continue
        for n in names:
            if suf and not n.endswith(suf):
                continue
            p = os.path.abspath(os.path.join(d, n))
            if p in declared_live:
                continue
            if n in ign:
                reason = str(ign[n] or "").strip()
                rows.append({"id": "watch:" + n, "verdict": "EXEMPT" if reason else "UNKNOWN",
                             "detail": reason or "ignore の理由が空"})
                continue
            rows.append({"id": "watch:" + n, "verdict": "UNCLASSIFIED", "detail": "宣言に無い live の資産: {}".format(p)})
    return rows


def rc_of(rows):
    if not rows or any(r["verdict"] == "UNKNOWN" for r in rows):
        return 2
    return 1 if any(r["verdict"] in ("CONTENT_DRIFT", "UNTRACKED", "VANISHED", "UNCLASSIFIED") for r in rows) else 0


def self_test():
    fails, n = [], [0]

    def t(name, exp, got):
        n[0] += 1
        ok = exp == got
        print("  {} {}{}".format("✅" if ok else "❌", name, "" if ok else " — expected={} got={}".format(exp, got)))
        if not ok:
            fails.append(name)

    root = tempfile.mkdtemp()
    repo, live = os.path.join(root, "repo"), os.path.join(root, "live")
    os.makedirs(os.path.join(repo, "ops"))
    os.makedirs(live)

    def w(p, s):
        with open(p, "w", encoding="utf-8") as fh:
            fh.write(s)

    w(os.path.join(repo, "ops", "a.service"), "A\n")
    w(os.path.join(live, "a.service"), "A\n")
    m = {"assets": [{"id": "a", "repo": "ops/a.service", "live": os.path.join(live, "a.service")}],
         "watch": [{"dir": live, "suffixes": [".service"]}]}
    rows = check(m, repo)
    t("pass: 宣言と live が一致なら exit 0", 0, rc_of(rows))

    w(os.path.join(live, "a.service"), "A changed on host\n")
    rows = check(m, repo)
    t("block: live だけ変わったら CONTENT_DRIFT（exit 1）", (1, "CONTENT_DRIFT"), (rc_of(rows), rows[0]["verdict"]))
    w(os.path.join(live, "a.service"), "A\n")

    w(os.path.join(live, "b.service"), "B\n")
    rows = check(m, repo)
    t("block: 見張る場所に宣言の無い資産があれば UNCLASSIFIED（exit 1）", (1, "UNCLASSIFIED"),
      (rc_of(rows), [r for r in rows if r["id"] == "watch:b.service"][0]["verdict"]))
    # 案内した代替手順 1: repo に入れて宣言すれば通る
    w(os.path.join(repo, "ops", "b.service"), "B\n")
    m["assets"].append({"id": "b", "repo": "ops/b.service", "live": os.path.join(live, "b.service")})
    t("代替手順: repo に入れて宣言すれば通る（exit 0）", 0, rc_of(check(m, repo)))
    # 案内した代替手順 2: 第三者製なら理由を書いて ignore
    w(os.path.join(live, "vendor.service"), "V\n")
    m["watch"][0]["ignore"] = {"vendor.service": "第三者製・パッケージ管理"}
    t("代替手順: 理由を書いた ignore は EXEMPT（exit 0）", 0, rc_of(check(m, repo)))
    m["watch"][0]["ignore"] = {"vendor.service": ""}
    t("理由の空な ignore は exit 2", 2, rc_of(check(m, repo)))
    m["watch"][0]["ignore"] = {"vendor.service": "第三者製"}

    m["assets"].append({"id": "c", "repo": "ops/c.service", "live": os.path.join(live, "c.service")})
    w(os.path.join(live, "c.service"), "C\n")
    rows = check(m, repo)
    t("block: live に在り repo に無ければ UNTRACKED", "UNTRACKED", [r for r in rows if r["id"] == "c"][0]["verdict"])
    os.remove(os.path.join(live, "c.service"))
    w(os.path.join(repo, "ops", "c.service"), "C\n")
    rows = check(m, repo)
    t("block: 宣言に在り live に無ければ VANISHED", "VANISHED", [r for r in rows if r["id"] == "c"][0]["verdict"])
    m["assets"].pop()

    lj = os.path.join(root, "live-values.json")
    w(lj, json.dumps({"protection": {"required": ["ci", "gate"]}}))
    m["values"] = [{"id": "req", "declared": ["ci", "gate"], "live_json": lj, "key": "protection.required"}]
    t("pass: 値が一致", 0, rc_of(check(m, repo)))
    w(lj, json.dumps({"protection": {"required": ["ci"]}}))
    t("block: 値が戻っていたら CONTENT_DRIFT", 1, rc_of(check(m, repo)))
    w(lj, "not json")
    t("live の値が読めなければ exit 2（0 件と混ぜない）", 2, rc_of(check(m, repo)))
    t("走査 0 件は exit 2", 2, rc_of(check({}, repo)))

    # 本体を子プロセスで起動して exit を確かめる（manifest の読み込みと終了コードまで通す）
    me = os.path.abspath(__file__)
    mp = os.path.join(root, "manifest.json")

    def cli(manifest):
        w(mp, json.dumps(manifest))
        return subprocess.run([sys.executable, me, "--manifest", mp, "--repo-root", repo],
                              capture_output=True, text=True).returncode
    m.pop("values", None)
    t("CLI pass: 宣言と live が一致なら exit 0", 0, cli(m))
    w(os.path.join(live, "a.service"), "A changed on host\n")
    t("CLI block: live だけ変わったら exit 1", 1, cli(m))
    w(os.path.join(live, "a.service"), "A\n")
    w(mp, "not json")
    t("CLI: 読めない manifest は exit 2", 2,
      subprocess.run([sys.executable, me, "--manifest", mp], capture_output=True, text=True).returncode)

    print("declared-live-drift self-test: {} 件中 {} 件 NG".format(n[0], len(fails)))
    return 0 if not fails else 1


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--self-test", action="store_true")
    ap.add_argument("--manifest")
    ap.add_argument("--repo-root", default=".")
    ap.add_argument("--json", action="store_true")
    a = ap.parse_args(argv)
    if a.self_test:
        return self_test()
    if not a.manifest:
        print("--manifest が要る", file=sys.stderr)
        return 2
    try:
        with open(a.manifest, encoding="utf-8") as fh:
            m = json.load(fh)
    except (OSError, ValueError):
        print("❓ manifest が読めない: {}".format(a.manifest))
        return 2
    if not isinstance(m, dict):
        print("❓ manifest はオブジェクトで書く")
        return 2
    rows = check(m, a.repo_root)
    rc = rc_of(rows)
    if a.json:
        print(json.dumps({"rc": rc, "rows": rows}, ensure_ascii=False))
        return rc
    bad = [r for r in rows if r["verdict"] not in ("OK", "EXEMPT")]
    print("走査 {} 件のうち ずれ・不明 {} 件".format(len(rows), len(bad)))
    for r in rows:
        mark = {"OK": "✅", "EXEMPT": "⚪", "UNKNOWN": "❓"}.get(r["verdict"], "🔴")
        print("  {} {:<13} {} {}".format(mark, r["verdict"], r["id"], r["detail"]))
    if not rows:
        print("❗ 走査 0 件（manifest に assets / values / watch が無い）")
    return rc


if __name__ == "__main__":
    sys.exit(main())
