#!/usr/bin/env python3
"""liveness-verdict.py — 「本番が落ちている」と言う前に通す判定（HTTP の数字だけで決めない）。

なぜ在るか:

  無人のエージェントが「本番が完全に停止（000 が 3 回・2 つの URL の両方）」と起票した。実際は、
  1 つ目は稼働中で、2 つ目は **存在しないホスト名**（エージェントが推測で足した）だった。
  DNS が解決できなくても、curl の `%{http_code}` は障害時と同じ **000** を返す。だから推測で対象を
  1 つ足すたびに「独立した裏付け」が 1 つ増えたように見える — **証拠の数が確度に化ける**。
  さらに、既にあったリトライ付きの検査を迂回して自前の curl で測ったので、対策そのものが無効になった。

  → 判定を 1 本の決定論の関数に閉じ込め、対象は allowlist から引く（自分で組み立てた対象は測らずに落とす）。
    判定は DNS の解決・リトライ・比較用の対照（別のドメイン）の 3 つで分ける。

判定:
  NO_SUCH_HOST  DNS が解決できない。**障害ではなく対象の誤り**（起票しない）
  TERMINAL_SIDE 全試行が接続で失敗し、対照も同時に失敗している。端末・回線の側
  UP            リトライ内で 2xx / 3xx が 1 回でも取れた（一過性の失敗は障害ではない）
  REACHABLE_ERR 4xx / 5xx が返った。**サーバは応答している**（404 は到達の証拠であって停止の証拠ではない）
  DOWN          DNS は解決・対照は健全・全試行が接続で失敗（000）。**赤の根拠になるのはこれだけ**
  UNKNOWN       測れていない（試行 0 件・DNS / 対照の結果が無い）。0 件と混ぜない
  OFF_ALLOWLIST 対象が allowlist に無い。**判定しない**（推測で足した対象が裏付けを自動生成するのを止める）

この engine はネットワークに触れない。観測（DNS の可否・HTTP の数字の列・対照の可否）は呼び出し側が測って
JSON で渡す（測り方は skills/liveness-verdict/SKILL.md）。判定だけを決定論にする。

usage:
  liveness-verdict.py --allowlist <hosts.json> --observations <obs.json> [--json]
  liveness-verdict.py --classify --dns 1 --codes "000 200" --control 1
  liveness-verdict.py --self-test

  hosts.json:   {"hosts": [{"host": "example.com"}, ...]}  ※ 完全一致のみ（サブドメインを親に一致させない）
  obs.json:     [{"url": "https://example.com/", "dns_ok": true, "codes": ["000","200"], "control_ok": true}, ...]

exit:
  0 = DOWN 0 件 / 1 = DOWN あり / 2 = 測れない（allowlist が読めない・空・観測 0 件・allowlist 外の対象がある）
"""
import argparse
import json
import os
import re
import subprocess
import sys
import tempfile

VERDICTS = ("NO_SUCH_HOST", "TERMINAL_SIDE", "UP", "REACHABLE_ERR", "DOWN", "UNKNOWN", "OFF_ALLOWLIST")


def classify(dns_ok, codes, control_ok):
    """純関数。dns_ok: True/False/None・codes: 文字列の列・control_ok: True/False/None。"""
    if dns_ok is False:
        return "NO_SUCH_HOST"
    if dns_ok is None or not codes:
        return "UNKNOWN"
    reachable = False
    for c in codes:
        c = str(c).strip()
        if re.fullmatch(r"[23]\d\d", c):
            return "UP"
        if c in ("000", ""):
            continue
        if re.fullmatch(r"[1-5]\d\d", c):
            reachable = True
        else:
            return "UNKNOWN"         # 数字でない値を 000 に読み替えない
    if reachable:
        return "REACHABLE_ERR"
    if control_ok is None:
        return "UNKNOWN"             # 対照を測っていなければ端末側か本番側か切り分けられない
    if control_ok is False:
        return "TERMINAL_SIDE"
    return "DOWN"


def host_of(url):
    h = re.sub(r"^[A-Za-z][A-Za-z0-9+.-]*://", "", str(url))
    h = re.split(r"[/?#]", h, maxsplit=1)[0]
    h = h.rsplit("@", 1)[-1]
    return h.split(":", 1)[0].lower()


def load_allowlist(path):
    """-> set。読めない・壊れている・空なら None（黙って「全部許可」に戻さない）。"""
    try:
        with open(path, encoding="utf-8") as fh:
            d = json.load(fh)
    except (OSError, ValueError):
        return None
    hs = d.get("hosts") if isinstance(d, dict) else None
    if not isinstance(hs, list):
        return None
    out = set()
    for h in hs:
        v = h.get("host") if isinstance(h, dict) else h
        if isinstance(v, str) and v.strip():
            out.add(v.strip().lower())
    return out or None


def evaluate(allow, observations):
    """純関数。-> (rc, rows)。"""
    rows = []
    for o in observations:
        url = o.get("url", "") if isinstance(o, dict) else ""
        host = host_of(url)
        if not host or host not in allow:
            v = "OFF_ALLOWLIST"
        else:
            codes = o.get("codes") or []
            if isinstance(codes, str):
                codes = codes.split()
            v = classify(o.get("dns_ok"), [str(c) for c in codes], o.get("control_ok"))
        rows.append({"url": url, "host": host, "verdict": v})
    if not rows or any(r["verdict"] == "OFF_ALLOWLIST" for r in rows):
        return 2, rows
    return (1 if any(r["verdict"] == "DOWN" for r in rows) else 0), rows


def _b(v):
    return {"1": True, "0": False}.get(str(v), None)


def self_test():
    fails, n = [], [0]

    def t(name, exp, got):
        n[0] += 1
        ok = exp == got
        print("  {} {}{}".format("✅" if ok else "❌", name, "" if ok else " — expected={} got={}".format(exp, got)))
        if not ok:
            fails.append(name)

    t("DNS 不能は障害ではなく対象の誤り", "NO_SUCH_HOST", classify(False, ["000", "000", "000"], True))
    t("全滅 + 対照健全 = DOWN（これだけが赤）", "DOWN", classify(True, ["000", "000", "000"], True))
    t("全滅だが対照も失敗 = 端末側", "TERMINAL_SIDE", classify(True, ["000", "000"], False))
    t("1 回目 000 → 2 回目 200 は UP", "UP", classify(True, ["000", "200"], True))
    t("3xx も UP", "UP", classify(True, ["301"], True))
    t("404 は到達している = DOWN ではない", "REACHABLE_ERR", classify(True, ["404", "404"], True))
    t("500 も到達している", "REACHABLE_ERR", classify(True, ["500"], True))
    t("000 と 404 の混在は到達側", "REACHABLE_ERR", classify(True, ["000", "404"], True))
    t("試行 0 件は UNKNOWN（0 件と混ぜない）", "UNKNOWN", classify(True, [], True))
    t("DNS を測っていなければ UNKNOWN", "UNKNOWN", classify(None, ["000"], True))
    t("対照を測っていなければ DOWN にしない", "UNKNOWN", classify(True, ["000"], None))
    t("数字でない値は UNKNOWN", "UNKNOWN", classify(True, ["timeout"], True))
    t("host_of: パスとポートを落とす", "example.com", host_of("https://Example.com:8443/healthz"))

    d = tempfile.mkdtemp()
    al = os.path.join(d, "hosts.json")
    with open(al, "w", encoding="utf-8") as fh:
        json.dump({"hosts": [{"host": "svc.example"}, {"host": "other.example"}]}, fh)
    allow = load_allowlist(al)
    t("allowlist を読める", {"svc.example", "other.example"}, allow)
    rc, rows = evaluate(allow, [{"url": "https://svc.example/", "dns_ok": True, "codes": ["000", "000"], "control_ok": True}])
    t("block: allowlist 内の DOWN は exit 1", 1, rc)
    rc, rows = evaluate(allow, [{"url": "https://svc.example/", "dns_ok": True, "codes": "000 200", "control_ok": True}])
    t("pass: リトライで取れたら exit 0", 0, rc)
    rc, rows = evaluate(allow, [{"url": "https://app.svc.example/", "dns_ok": False, "codes": ["000"], "control_ok": True},
                                {"url": "https://svc.example/", "dns_ok": True, "codes": ["000"], "control_ok": True}])
    t("サブドメインは親に一致しない → allowlist 外は exit 2（裏付けを自動生成させない）", 2, rc)
    t("allowlist 外の行は OFF_ALLOWLIST", "OFF_ALLOWLIST", rows[0]["verdict"])
    # 案内した代替手順: 対象を allowlist に登録してから測れば判定される
    with open(al, "w", encoding="utf-8") as fh:
        json.dump({"hosts": [{"host": "svc.example"}, {"host": "app.svc.example"}]}, fh)
    rc, rows = evaluate(load_allowlist(al), [{"url": "https://app.svc.example/", "dns_ok": False, "codes": ["000"], "control_ok": True}])
    t("代替手順: allowlist に登録すれば判定される（DNS 不能は NO_SUCH_HOST・exit 0）", (0, "NO_SUCH_HOST"), (rc, rows[0]["verdict"]))
    t("観測 0 件は exit 2", 2, evaluate(allow, [])[0])
    t("無い allowlist は None（全部許可に戻さない）", None, load_allowlist(os.path.join(d, "nope.json")))
    empty = os.path.join(d, "empty.json")
    with open(empty, "w", encoding="utf-8") as fh:
        fh.write('{"hosts": []}')
    t("空の allowlist も None", None, load_allowlist(empty))

    # 本体を子プロセスで起動して exit を確かめる（ファイルの読み込みと終了コードまで通す）
    me = os.path.abspath(__file__)
    ob = os.path.join(d, "obs.json")

    def cli(obs, allowlist=al):
        with open(ob, "w", encoding="utf-8") as fh:
            json.dump(obs, fh)
        return subprocess.run([sys.executable, me, "--allowlist", allowlist, "--observations", ob],
                              capture_output=True, text=True).returncode
    t("CLI block: allowlist 内の DOWN は exit 1", 1,
      cli([{"url": "https://svc.example/", "dns_ok": True, "codes": ["000", "000"], "control_ok": True}]))
    t("CLI pass: リトライで取れたら exit 0", 0,
      cli([{"url": "https://svc.example/", "dns_ok": True, "codes": "000 200", "control_ok": True}]))
    t("CLI: 空の allowlist は exit 2（全部許可に戻さない）", 2,
      cli([{"url": "https://svc.example/", "dns_ok": True, "codes": ["200"], "control_ok": True}], empty))

    print("liveness-verdict self-test: {} 件中 {} 件 NG".format(n[0], len(fails)))
    return 0 if not fails else 1


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--self-test", action="store_true")
    ap.add_argument("--allowlist")
    ap.add_argument("--observations")
    ap.add_argument("--classify", action="store_true")
    ap.add_argument("--dns")
    ap.add_argument("--codes", default="")
    ap.add_argument("--control")
    ap.add_argument("--json", action="store_true")
    a = ap.parse_args(argv)
    if a.self_test:
        return self_test()
    if a.classify:
        print(classify(_b(a.dns), a.codes.split(), _b(a.control)))
        return 0
    if not (a.allowlist and a.observations):
        print("--allowlist と --observations が要る（または --classify / --self-test）", file=sys.stderr)
        return 2
    allow = load_allowlist(a.allowlist)
    if allow is None:
        print("❓ allowlist が読めない・空 — 全部許可には戻さない: {}".format(a.allowlist))
        return 2
    try:
        with open(a.observations, encoding="utf-8") as fh:
            obs = json.load(fh)
    except (OSError, ValueError):
        print("❓ 観測が読めない: {}".format(a.observations))
        return 2
    if not isinstance(obs, list):
        print("❓ 観測は配列で渡す")
        return 2
    rc, rows = evaluate(allow, obs)
    if a.json:
        print(json.dumps({"rc": rc, "rows": rows}, ensure_ascii=False))
    else:
        down = sum(1 for r in rows if r["verdict"] == "DOWN")
        off = sum(1 for r in rows if r["verdict"] == "OFF_ALLOWLIST")
        print("走査 {} 件のうち DOWN {} 件・allowlist 外 {} 件".format(len(rows), down, off))
        for r in rows:
            print("  {:<14} {}".format(r["verdict"], r["url"]))
        if not rows:
            print("❗ 観測 0 件（走査 0 件は正常系ではない）")
        if off:
            print("❗ allowlist 外の対象は判定しない。測るなら先に allowlist へ登録する")
    return rc


if __name__ == "__main__":
    sys.exit(main())
