#!/usr/bin/env python3
"""spec-reading-check.py — 受け取った仕様の読み方を、節ごとの読みでなく概念ごとの照らしで止める。

なぜ在るか（受託の実例）:
  - 発注者の仕様書で、同じ対象について述べた 4 か所のうち 1 か所（考え方の節）が、画面の節と逆向きだった。
    節ごとの実現性のレビューも、実装後の乖離の監査（96 件 ✅）も通り、約 4 週間残った。
  - 発注者の一次の発言が仕様と食い違うのに、記録する時に AI が「〜と読む」と仕様の側へ読み替え、質問にしなかった。
  - 監査は「実装 vs 仕様の 1 節」だけを照らし、同じ要件を述べる他の節・付録・合意の記録を見なかった。

サブコマンド:
  mentions  概念ごとの全言及の表（JSON）を読み、同じ概念の言及の値が食い違うのに確認事項 ID で解いていない
            概念を止める。表の形:
              {"concepts": [{"name": "並び順", "mentions": [
                  {"where": "§2 考え方", "value": "昇順"}, {"where": "§5 画面", "value": "降順"},
                  {"where": "付録 A 発言", "value": "昇順"}], "resolved_by": "Q-3"}]}
            言及が 1 つだけの概念は ❓ として数える（照らす相手が無い・他の節を探したかを確かめる）
  readings  記録（合意の記録・仕様の付録・議事のメモ）の中の読み替えの句（「と読む」「と解釈」「と読み替え」
            「とみなす」）を探し、同じ行に確認事項 ID（既定 Q-<数>）が無いものを止める。読み替えは質問にする

使い方:
  python3 spec-reading-check.py mentions --table concepts.json
  python3 spec-reading-check.py readings --file notes/agreement.md --file spec/appendix.md [--id-pattern 'Q-\\d+']
  python3 spec-reading-check.py --self-test

exit 0 = 通る / 1 = 解いていない食い違い・確認事項に繋いでいない読み替え / 3 = 測れない（概念 0 件・走査 0 ファイル・読めない）
"""
import argparse
import json
import re
import sys
import tempfile
from pathlib import Path

READING = re.compile(r"と(?:読む|読みます|読んだ|解釈する|解釈します|解釈した|読み替え|みなす|見なす)")


class Unmeasured(Exception):
    pass


def norm(v):
    return re.sub(r"\s+", "", str(v)).lower()


def mentions(table_path, id_pattern):
    try:
        t = json.loads(Path(table_path).read_text(encoding="utf-8"))
        concepts = t["concepts"]
    except (OSError, ValueError, KeyError, TypeError) as e:
        raise Unmeasured(f"概念の表が読めない: {e!r}")
    if not isinstance(concepts, list) or not concepts:
        raise Unmeasured("概念が 0 件 — 何も照らしていない")
    idre = re.compile(id_pattern)
    bad, single = [], []
    for c in concepts:
        ms = c.get("mentions") or []
        if len(ms) < 2:
            single.append(c.get("name"))
            continue
        vals = {norm(m.get("value")) for m in ms}
        if len(vals) > 1 and not idre.search(str(c.get("resolved_by") or "")):
            bad.append((c.get("name"), [f"{m.get('where')}={m.get('value')}" for m in ms]))
    return len(concepts), bad, single


def readings(files, id_pattern):
    idre = re.compile(id_pattern)
    scanned, found, bad = 0, 0, []
    for f in files:
        p = Path(f)
        if not p.is_file():
            continue
        scanned += 1
        for n, line in enumerate(p.read_text(encoding="utf-8", errors="replace").splitlines(), 1):
            if READING.search(line):
                found += 1
                if not idre.search(line):
                    bad.append((str(p), n, line.strip()[:120]))
    if scanned == 0:
        raise Unmeasured("走査 0 ファイル — 何も測っていない")
    return scanned, found, bad


def self_test():
    results = []
    pat = r"\bQ-\d+\b"
    with tempfile.TemporaryDirectory() as d:
        d = Path(d)
        tbl = d / "c.json"

        def put(obj):
            tbl.write_text(json.dumps(obj, ensure_ascii=False), encoding="utf-8")

        base = {"concepts": [{"name": "並び順", "mentions": [
            {"where": "§2 考え方", "value": "昇順"}, {"where": "§5 画面", "value": "降順"},
            {"where": "付録 A 発言", "value": "昇順"}]}]}
        put(base)
        _n, bad, _s = mentions(tbl, pat)
        results.append(("block: 節どうしの食い違いを解いていない", 1, len(bad)))
        base["concepts"][0]["resolved_by"] = "Q-3（発注者に確認・2 の向きで確定）"
        put(base)
        _n, bad, _s = mentions(tbl, pat)
        results.append(("案内どおり確認事項 ID で解くと通る", 0, len(bad)))
        put({"concepts": [{"name": "単位", "mentions": [{"where": "§1", "value": "円 "}, {"where": "§4", "value": "円"}]},
                          {"name": "上限", "mentions": [{"where": "§3", "value": "10"}]}]})
        _n, bad, single = mentions(tbl, pat)
        results.append(("pass: 空白だけの違いは同じ値", 0, len(bad)))
        results.append(("言及が 1 つの概念は ❓ として数える", ["上限"], single))
        put({"concepts": []})
        try:
            mentions(tbl, pat)
            results.append(("概念 0 件は測れない", 3, 0))
        except Unmeasured:
            results.append(("概念 0 件は測れない", 3, 3))

        rec = d / "agreement.md"
        rec.write_text("- 発言の「最初の状態」は、前の回が終わった状態と読む\n- 送料は別（合意）\n", encoding="utf-8")
        _s, found, bad = readings([rec], pat)
        results.append(("block: 読み替えを確認事項に繋いでいない", (1, 1), (found, len(bad))))
        rec.write_text("- 発言の「最初の状態」は、前の回が終わった状態と読む（Q-7 で確認中・答えまで実装しない）\n",
                       encoding="utf-8")
        _s, found, bad = readings([rec], pat)
        results.append(("案内どおり確認事項 ID に繋ぐと通る", (1, 0), (found, len(bad))))
        try:
            readings([d / "none.md"], pat)
            results.append(("走査 0 ファイルは測れない", 3, 0))
        except Unmeasured:
            results.append(("走査 0 ファイルは測れない", 3, 3))

    fails = [r for r in results if r[1] != r[2]]
    for label, want, got in results:
        print(f"{'✓' if want == got else '❌'} {label}: 期待 {want}・結果 {got}", file=sys.stderr)
    print(f"spec-reading-check --self-test: {len(results)} 件のうち不一致 {len(fails)} 件")
    return 1 if fails else 0


def main():
    if sys.argv[1:2] == ["--self-test"]:
        return self_test()
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    sub = ap.add_subparsers(dest="cmd", required=True)
    m = sub.add_parser("mentions")
    m.add_argument("--table", required=True)
    m.add_argument("--id-pattern", default=r"\bQ-\d+\b")
    r = sub.add_parser("readings")
    r.add_argument("--file", action="append", default=[])
    r.add_argument("--id-pattern", default=r"\bQ-\d+\b")
    a = ap.parse_args()
    try:
        if a.cmd == "mentions":
            n, bad, single = mentions(a.table, a.id_pattern)
            for name, ms in bad:
                print(f"  ❌ {name}: 言及が食い違う（{' / '.join(ms)}）— 確認事項 ID で解く")
            for name in single:
                print(f"  ❓ {name}: 言及が 1 つだけ（他の節・付録・合意の記録を探したか）")
            print(f"mentions: 概念 {n} 件のうち解いていない食い違い {len(bad)}・言及 1 つ {len(single)}")
            return 1 if bad else 0
        s, found, bad = readings(a.file, a.id_pattern)
        for f, n, line in bad:
            print(f"  ❌ {f}:{n}: 読み替えを確認事項に繋いでいない: {line}")
        print(f"readings: {s} ファイル・読み替えの句 {found} 件のうち繋いでいない {len(bad)}")
        return 1 if bad else 0
    except Unmeasured as e:
        print(f"❗ spec-reading-check: {e}", file=sys.stderr)
        return 3


if __name__ == "__main__":
    sys.exit(main())
