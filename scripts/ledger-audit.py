#!/usr/bin/env python3
"""ledger-audit.py — 台帳を「鮮度」ではなく「中身」で測る 2 つの検査。

なぜ在るか:

  1. **null が続くのは、一度も測れていない印**（null-streak）。
     KPI の台帳で、ある指標が 6 行・5 週続けて null のままだった。どの行も「観測継続」と書かれ、
     誰も異常と思わなかった。null は「0 件」ではなく「不明」だが、不明が続くこと自体は異常である。
     → 末尾から数えて N 行続けて null（または欠落）の指標があれば赤にする。

  2. **鮮度は同意ではない**（agreement）。
     台帳が実態から外れていたのに、検知器 2 本がどちらも緑だった。どちらも手書きの日付
     （last_verified・同期マーカー）の経過日数しか見ていなかったので、中身を直さず日付だけ進めれば黙る。
     「台帳を触るほど緑になる」向きの検査は、検知器として壊れている。
     → 相手側の実体（open issue の番号・稼働中の資産の ID など）の集合を分母にし、台帳がそれぞれに
       言及しているかを突き合わせる。**日付の欄は判定に一切使わない。**

usage:
  ledger-audit.py null-streak --file <ledger.jsonl> [--keys a,b] [--max 3] [--json]
  ledger-audit.py agreement --ledger <ledger.json> --external <ids.json>
                            [--items-key items] [--id-field id] [--match id|mention]
                            [--strict] [--allow-empty-external] [--json]
  ledger-audit.py --self-test

  null-streak:
    - 行の順は追記の順（古い → 新しい）とみなす。末尾から数えて値が null か欠落の行が --max 行以上続く指標を赤
    - --keys 省略時は、どこかの行に 1 度でも現れた全キー
    - 読めない行（JSON でない）は ❓ として数え、1 行でもあれば exit 2（壊れた台帳を緑にしない）
  agreement:
    - external: JSON 配列（id の文字列 / 数値、または {"id": ...} のオブジェクト）か {"ids": [...]}
    - ledger:   JSON 配列か、--items-key で指す配列を持つオブジェクト。各項目の --id-field を id とする
    - --match id      : external の id が台帳の id と一致すれば「言及あり」
    - --match mention : 台帳の項目のどこか（文字列の値）に id が語として現れれば「言及あり」（#12 と 123 は別）
    - external のうち台帳が言及していないもの = MISSING（赤）
    - 台帳にあって external に無いもの = EXTRA（既定は表示だけ・--strict で赤）

exit:
  0 = 合格 / 1 = 赤（null が続く・言及漏れ）/ 2 = 測れない（ファイルが無い・壊れている・走査 0 件）
"""
import argparse
import json
import os
import re
import subprocess
import sys
import tempfile

DATE_FIELDS = ("last_verified", "verified_at", "updated_at", "synced_at", "marker", "last_checked")


# ---------------------------------------------------------------------------
# null-streak
# ---------------------------------------------------------------------------
def read_jsonl(path):
    """-> (rows, n_bad)。ファイルが読めなければ None。"""
    try:
        with open(path, encoding="utf-8") as fh:
            lines = [l for l in fh.read().splitlines() if l.strip()]
    except OSError:
        return None
    rows, bad = [], 0
    for l in lines:
        try:
            v = json.loads(l)
        except ValueError:
            bad += 1
            continue
        if isinstance(v, dict):
            rows.append(v)
        else:
            bad += 1
    return rows, bad


def null_streaks(rows, keys=None):
    """純関数。rows（古い→新しい）から、指標ごとに末尾から続く null / 欠落の行数を返す。"""
    if keys is None:
        seen = []
        for r in rows:
            for k in r:
                if k not in seen:
                    seen.append(k)
        keys = seen
    out = {}
    for k in keys:
        n = 0
        for r in reversed(rows):
            if r.get(k) is None:
                n += 1
            else:
                break
        out[k] = n
    return out


def run_null_streak(path, keys, max_n):
    got = read_jsonl(path)
    if got is None:
        return 2, {"status": "inconclusive", "reason": "台帳が読めない: {}".format(path)}
    rows, bad = got
    rep = {"file": path, "rows": len(rows), "unreadable_rows": bad, "max": max_n}
    if bad:
        rep.update(status="inconclusive", reason="JSON でない行が {} 行（壊れた台帳を緑にしない）".format(bad))
        return 2, rep
    if not rows:
        rep.update(status="inconclusive", reason="行が 0 件（走査 0 件は正常系ではない）")
        return 2, rep
    streaks = null_streaks(rows, keys)
    if not streaks:
        rep.update(status="inconclusive", reason="指標が 0 個")
        return 2, rep
    red = {k: n for k, n in streaks.items() if n >= max_n}
    rep.update(streaks=streaks, red=sorted(red), status="fail" if red else "pass")
    return (1 if red else 0), rep


# ---------------------------------------------------------------------------
# agreement
# ---------------------------------------------------------------------------
def _load_json(path):
    try:
        with open(path, encoding="utf-8") as fh:
            return json.load(fh)
    except (OSError, ValueError):
        return None


def external_ids(doc):
    if isinstance(doc, dict):
        doc = doc.get("ids")
    if not isinstance(doc, list):
        return None
    out = []
    for x in doc:
        if isinstance(x, dict):
            x = x.get("id")
        if isinstance(x, bool) or x is None:
            return None          # 不正入力を正規化しない（True を 1 に化けさせない）
        out.append(str(x))
    return out


def ledger_items(doc, items_key):
    if isinstance(doc, dict):
        doc = doc.get(items_key)
    return doc if isinstance(doc, list) else None


def _strings(v, skip_dates=True):
    """項目の中の文字列（日付の欄は除く）を全部集める。"""
    if isinstance(v, dict):
        for k, x in v.items():
            if skip_dates and k in DATE_FIELDS:
                continue
            for s in _strings(x, skip_dates):
                yield s
    elif isinstance(v, list):
        for x in v:
            for s in _strings(x, skip_dates):
                yield s
    elif isinstance(v, (str, int)) and not isinstance(v, bool):
        yield str(v)


def mentions(text, ident):
    """ident が語として現れるか（#12 は #123 に一致しない・a-1 は a-10 に一致しない）。"""
    return re.search(r"(?<![0-9A-Za-z_-])" + re.escape(ident) + r"(?![0-9A-Za-z_-])", text) is not None


def agreement(items, ext, id_field="id", match="id"):
    """純関数。-> dict(missing, extra, matched)。日付の欄は判定に使わない。"""
    led_ids = [str(i.get(id_field)) for i in items if isinstance(i, dict) and i.get(id_field) is not None]
    blob = "\n".join(s for i in items for s in _strings(i))
    matched, missing = [], []
    for e in ext:
        hit = (e in led_ids) if match == "id" else (e in led_ids or mentions(blob, e))
        (matched if hit else missing).append(e)
    if match == "id":
        extra = [i for i in led_ids if i not in ext]
    else:
        extra = [i for i in led_ids if i not in ext and not any(mentions(i, e) for e in ext)]
    return {"matched": matched, "missing": missing, "extra": extra}


def run_agreement(a):
    ldoc, edoc = _load_json(a.ledger), _load_json(a.external)
    if ldoc is None or edoc is None:
        return 2, {"status": "inconclusive", "reason": "台帳か相手側の集合が読めない（JSON でない・無い）"}
    items, ext = ledger_items(ldoc, a.items_key), external_ids(edoc)
    if items is None or ext is None:
        return 2, {"status": "inconclusive", "reason": "形が違う（台帳は配列 / 相手側は id の配列）"}
    if not ext and not a.allow_empty_external:
        return 2, {"status": "inconclusive",
                   "reason": "相手側の集合が 0 件 — 本当に 0 件なら --allow-empty-external（取得失敗を 0 件と混ぜない）"}
    r = agreement(items, ext, a.id_field, a.match)
    red = bool(r["missing"]) or (a.strict and bool(r["extra"]))
    r.update(status="fail" if red else "pass", external=len(ext), ledger=len(items), match=a.match)
    return (1 if red else 0), r


# ---------------------------------------------------------------------------
# self-test
# ---------------------------------------------------------------------------
def self_test():
    fails = []
    n = [0]

    def t(name, cond):
        n[0] += 1
        print("  {} {}".format("✅" if cond else "❌", name))
        if not cond:
            fails.append(name)

    d = tempfile.mkdtemp()

    def w(name, text):
        p = os.path.join(d, name)
        with open(p, "w", encoding="utf-8") as fh:
            fh.write(text)
        return p

    # null-streak
    rows = [{"a": 1, "b": None}, {"a": 2, "b": None}, {"a": None, "b": None}]
    s = null_streaks(rows)
    t("末尾から続く null を数える（b=3・a=1）", s == {"a": 1, "b": 3})
    t("欠落も null と同じに数える", null_streaks([{"a": 1}, {}], ["a"]) == {"a": 1})
    t("0 は null ではない（0 件と不明を混ぜない）", null_streaks([{"a": None}, {"a": 0}], ["a"]) == {"a": 0})
    p = w("k.jsonl", "\n".join(json.dumps(r) for r in rows))
    rc, rep = run_null_streak(p, None, 3)
    t("block: 3 行続く null は赤（exit 1）", rc == 1 and rep["red"] == ["b"])
    rc, _ = run_null_streak(p, ["a"], 3)
    t("pass: 続いていない指標は緑（exit 0）", rc == 0)
    # 案内した代替手順: 値が取れた行を追記すると streak が切れて通る
    p2 = w("k2.jsonl", "\n".join(json.dumps(r) for r in rows + [{"a": 3, "b": 5}]))
    rc, _ = run_null_streak(p2, None, 3)
    t("代替手順: 実測値の行を足せば通る（exit 0）", rc == 0)
    rc, _ = run_null_streak(w("bad.jsonl", '{"a":1}\nnot json\n'), None, 3)
    t("壊れた行があれば exit 2", rc == 2)
    rc, _ = run_null_streak(w("empty.jsonl", ""), None, 3)
    t("0 行は exit 2（走査 0 件を正常系にしない）", rc == 2)
    rc, _ = run_null_streak(os.path.join(d, "nope.jsonl"), None, 3)
    t("無いファイルは exit 2", rc == 2)

    # agreement
    items = [{"id": "x1", "open_items": ["#12 先方の確認待ち"], "last_verified": "#123"}]
    r = agreement(items, ["12", "#123"], match="mention")
    t("mention: 本文の #12 は言及あり", "12" in r["matched"])
    t("mention: 日付の欄（last_verified）は判定に使わない", r["missing"] == ["#123"])
    t("mention: 12 は 123 に一致しない", not mentions("#123", "12"))
    r = agreement([{"id": "a"}, {"id": "b"}], ["a", "c"], match="id")
    t("id: 欠け（c）と余り（b）を分ける", r["missing"] == ["c"] and r["extra"] == ["b"])

    class A:
        pass

    a = A()
    a.ledger = w("l.json", json.dumps({"items": [{"id": "a", "note": "#7"}]}))
    a.external = w("e.json", json.dumps([{"id": "#7"}, {"id": "#8"}]))
    a.items_key, a.id_field, a.match, a.strict, a.allow_empty_external = "items", "id", "mention", False, False
    rc, rep = run_agreement(a)
    t("block: 言及の無い相手側の id があれば exit 1", rc == 1 and rep["missing"] == ["#8"])
    # 代替手順: 台帳の中身（日付ではなく本文）を直せば通る
    a.ledger = w("l2.json", json.dumps({"items": [{"id": "a", "note": "#7 と #8"}]}))
    rc, _ = run_agreement(a)
    t("代替手順: 台帳の本文に言及を足せば通る（exit 0）", rc == 0)
    # 日付だけ進めても通らない（触るほど緑になる向きの回帰）
    a.ledger = w("l3.json", json.dumps({"items": [{"id": "a", "note": "#7", "last_verified": "2099-01-01 #8"}]}))
    rc, _ = run_agreement(a)
    t("日付の欄だけ直しても赤のまま（鮮度は同意ではない）", rc == 1)
    a.external = w("e0.json", "[]")
    rc, _ = run_agreement(a)
    t("相手側 0 件は exit 2（取得失敗と混ぜない）", rc == 2)
    a.allow_empty_external = True
    rc, _ = run_agreement(a)
    t("--allow-empty-external なら 0 件でも測れたことにする", rc == 0)
    a.external = w("eb.json", "[true]")
    rc, _ = run_agreement(a)
    t("bool の id は正規化せず exit 2", rc == 2)

    # 本体を子プロセスで起動して exit を確かめる（サブコマンドの配線と終了コードまで通す）
    me = os.path.abspath(__file__)

    def cli(*args):
        return subprocess.run([sys.executable, me] + list(args), capture_output=True, text=True).returncode
    t("CLI block: null-streak で 3 行続く null は exit 1", cli("null-streak", "--file", p, "--max", "3") == 1)
    t("CLI pass: null-streak で値が取れた行があれば exit 0", cli("null-streak", "--file", p2, "--max", "3") == 0)
    el = w("cli-e.json", json.dumps([{"id": "#7"}, {"id": "#8"}]))
    t("CLI block: agreement で言及の無い id があれば exit 1",
      cli("agreement", "--ledger", w("cli-l1.json", json.dumps({"items": [{"id": "a", "note": "#7"}]})),
          "--external", el, "--match", "mention") == 1)
    t("CLI pass: agreement で全部言及があれば exit 0",
      cli("agreement", "--ledger", w("cli-l2.json", json.dumps({"items": [{"id": "a", "note": "#7 と #8"}]})),
          "--external", el, "--match", "mention") == 0)
    t("CLI: サブコマンド無しは exit 2", cli() == 2)

    print("ledger-audit self-test: {} 件中 {} 件 NG".format(n[0], len(fails)))
    return 0 if not fails else 1


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--self-test", action="store_true")
    sub = ap.add_subparsers(dest="cmd")
    p = sub.add_parser("null-streak")
    p.add_argument("--file", required=True)
    p.add_argument("--keys", default="")
    p.add_argument("--max", type=int, default=3)
    p.add_argument("--json", action="store_true")
    q = sub.add_parser("agreement")
    q.add_argument("--ledger", required=True)
    q.add_argument("--external", required=True)
    q.add_argument("--items-key", default="items")
    q.add_argument("--id-field", default="id")
    q.add_argument("--match", choices=("id", "mention"), default="id")
    q.add_argument("--strict", action="store_true")
    q.add_argument("--allow-empty-external", action="store_true")
    q.add_argument("--json", action="store_true")
    a = ap.parse_args(argv)
    if a.self_test:
        return self_test()
    if a.cmd == "null-streak":
        if a.max < 1:
            print("--max は 1 以上", file=sys.stderr)
            return 2
        keys = [k for k in a.keys.split(",") if k] or None
        rc, rep = run_null_streak(a.file, keys, a.max)
    elif a.cmd == "agreement":
        rc, rep = run_agreement(a)
    else:
        ap.print_help()
        return 2
    if a.json:
        print(json.dumps(rep, ensure_ascii=False))
    else:
        if a.cmd == "null-streak" and "streaks" in rep:
            print("走査 {} 行 / 指標 {} 個のうち、{} 行以上続けて null の指標 {} 個".format(
                rep["rows"], len(rep["streaks"]), rep["max"], len(rep["red"])))
            for k in rep["red"]:
                print("  🔴 {}: 末尾から {} 行続けて null（一度も測れていない疑い）".format(k, rep["streaks"][k]))
        elif a.cmd == "agreement" and "matched" in rep:
            print("相手側 {} 件のうち 台帳の言及あり {} 件 / 言及なし {} 件（台帳 {} 項目・余り {} 件）".format(
                rep["external"], len(rep["matched"]), len(rep["missing"]), rep["ledger"], len(rep["extra"])))
            for m in rep["missing"]:
                print("  🔴 言及なし: {}".format(m))
            for x in rep["extra"]:
                print("  {} 相手側に無い: {}".format("🔴" if a.strict else "⚠️", x))
        else:
            print("❓ {}".format(rep.get("reason", "")))
    return rc


if __name__ == "__main__":
    sys.exit(main())
