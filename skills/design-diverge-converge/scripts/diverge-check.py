#!/usr/bin/env python3
"""diverge-check.py — デザインの発散と収束の検討で、人が手で見つけていた 3 つを機械に移す。

なぜ在るか（実案件の振り返りから）:
  - 互いの案を見せない出し手を 3〜5 者使っても、**8 回の全部で 1 回目の答えが集まった**（コンセプトの言葉から
    一番まっすぐ出る形: 「送る」→紙の札・「まっすぐ届く」→一本の線・書体は全員同じ・色は全員青）。
    集まりを目で探すと見落とす。
  - 出し手が終了の値 0 で本文 0 バイトを返した（利用の上限・429）。黙って「案なし」と数えると、
    参加できなかった者が分母から消える。JSON の末尾のカンマ・閉じ括弧の繰り返しも手で直していた。
  - 依頼文の雛形の未決の事業条件の語（例: 料金の形）が依頼文と見本の文言に漏れた。日付の曜日を手で書いて誤った。

サブコマンド:
  collect  model-council の 1 ラウンドの出力（run.json と <lane>.md）から答えを取り出し answers.json を作る。
           空の答え・上限・打ち切りは理由つきで「失敗」に数え、「案なし」にしない。JSON は最後の {...} を読み、
           末尾のカンマだけは直して読んだことを記録する（中身は変えない）。同じ記号の長い繰り返しは壊れた答え
  converge answers.json の欄（モチーフの語・濃い色の色相の帯・見出しの書体・構図・動き）で、2 者以上が同じ所に
           来た「集まり」を出し、頼み直しの「避ける語」を出す。発散の回（--mode diverge）は集まりで exit 1、
           詰めの回（--mode converge）は記録だけで exit 0（具体的な指示に答えが一致するのは指示が効いた印）
  brief    依頼文と見本の文言に、設定した未決の語と、日付と曜日の食い違いがあれば exit 1

使い方:
  python3 diverge-check.py collect --run-dir <council の --out> --out answers.json
  python3 diverge-check.py converge --answers answers.json --mode diverge [--field motif=motif:words ...]
  python3 diverge-check.py brief --file request.md --file page.html --undecided 月額 --undecided 年額 --year 2026
  python3 diverge-check.py --self-test

exit 0 = 通る / 1 = 集まり（発散の回）・未決の語・曜日の誤り / 3 = 測れない（使える答えが 2 未満・走査 0 ファイル・読めない）
"""
import argparse
import colorsys
import contextlib
import datetime
import io
import json
import re
import sys
import tempfile
from pathlib import Path

REPEAT = re.compile(r"([^\w\s])\1{19,}")
DEFAULT_FIELDS = [
    "motif=motif:words",
    "accent=deep.accent_deep:hue",
    "heading_font=fonts.heading.family:text",
    "layout=layout:text",
    "motion=motion.verb:text",
]
WEEK = "月火水木金土日"


class Unmeasured(Exception):
    pass


# ---------------------------------------------------------------- collect
def last_json(body):
    """本文の最後の {...}（括弧の釣り合い）を取り出す。(obj, repaired[]) か例外。"""
    ends = [i for i, ch in enumerate(body) if ch == "}"]
    for end in reversed(ends):
        depth = 0
        for start in range(end, -1, -1):
            ch = body[start]
            if ch == "}":
                depth += 1
            elif ch == "{":
                depth -= 1
                if depth == 0:
                    chunk = body[start:end + 1]
                    try:
                        return json.loads(chunk), []
                    except ValueError:
                        fixed = re.sub(r",\s*([}\]])", r"\1", chunk)
                        try:
                            return json.loads(fixed), ["trailing-comma"]
                        except ValueError:
                            break
        # この } で釣り合う { が無い・直しても読めない → 1 つ前の } を試す
    raise ValueError("JSON の {...} が読めない")


def classify_failure(reason):
    r = (reason or "").lower()
    if r.startswith("capacity"):
        return "limit"
    if "empty output" in r:
        return "empty"
    if r.startswith("timeout"):
        return "timeout"
    return "failed"


def collect(run_dir):
    run_dir = Path(run_dir)
    try:
        run = json.loads((run_dir / "run.json").read_text(encoding="utf-8"))
    except (OSError, ValueError) as e:
        raise Unmeasured(f"run.json が読めない: {e}")
    answers = []
    for lid in run.get("ok", []):
        p = run_dir / f"{lid}.md"
        body = p.read_text(encoding="utf-8", errors="replace") if p.is_file() else ""
        if not body.strip():
            answers.append({"lane": lid, "status": "empty", "reason": "本文 0 バイト（上限の可能性・.err を読む）"})
            continue
        m = REPEAT.search(body)
        if m:
            answers.append({"lane": lid, "status": "broken", "reason": f"同じ記号 {m.group(1)!r} の繰り返し"})
            continue
        try:
            data, repaired = last_json(body)
        except ValueError as e:
            answers.append({"lane": lid, "status": "broken", "reason": str(e)})
            continue
        answers.append({"lane": lid, "status": "ok", "repaired": repaired, "data": data})
    for f in run.get("failed", []):
        answers.append({"lane": f.get("lane"), "status": classify_failure(f.get("reason")), "reason": f.get("reason")})
    for f in run.get("blocked", []) + run.get("skipped", []):
        answers.append({"lane": f.get("lane"), "status": "skipped", "reason": f.get("reason")})
    ok = [a for a in answers if a["status"] == "ok"]
    return {"lanes_total": run.get("lanes_total", len(answers)), "answers": answers, "ok": len(ok)}


# ---------------------------------------------------------------- converge
def dig(obj, path):
    cur = obj
    for k in path.split("."):
        if not isinstance(cur, dict) or k not in cur:
            return None
        cur = cur[k]
    return cur


def hue_band(hexv, width=30):
    m = re.match(r"^#([0-9A-Fa-f]{6})$", str(hexv or ""))
    if not m:
        return None
    n = int(m.group(1), 16)
    h, light, s = colorsys.rgb_to_hls(((n >> 16) & 255) / 255, ((n >> 8) & 255) / 255, (n & 255) / 255)
    if s < 0.12:
        return "無彩色"
    lo = int(h * 360 // width * width)
    return f"色相 {lo}〜{lo + width}°・{'暗い' if light < 0.4 else '明るい' if light > 0.7 else '中'}"


def norm_text(v):
    return re.sub(r"[\s\"'”“]+", " ", str(v)).strip().lower() if v not in (None, "") else None


def values(direction, path, kind):
    v = dig(direction, path)
    if v is None:
        return set()
    if kind == "hue":
        b = hue_band(v)
        return {b} if b else set()
    if kind == "words":
        items = v if isinstance(v, list) else [v]
        words = set()
        for it in items:
            for w in re.findall(r"[\w一-龥ぁ-んァ-ヶー]+", str(it)):
                if len(w) >= 1 and w.lower() not in {"the", "a", "of", "は", "である"}:
                    words.add(w.lower())
        return words
    t = norm_text(v)
    return {t} if t else set()


def converge(answers, fields, mode="diverge", min_share=2):
    by = {}
    for a in answers.get("answers", []):
        if a.get("status") != "ok":
            continue
        data = a.get("data") or {}
        dirs = data.get("directions") if isinstance(data.get("directions"), list) else [data]
        by[a["lane"]] = dirs
    if len(by) < 2:
        raise Unmeasured(f"使える答えが {len(by)} 者 — 集まりは 2 者以上で測る")
    clusters = []
    for spec in fields:
        name, rest = spec.split("=", 1)
        path, kind = (rest.rsplit(":", 1) + ["text"])[:2] if ":" in rest else (rest, "text")
        who = {}
        for lane, dirs in by.items():
            for d in dirs:
                for v in values(d, path, kind):
                    who.setdefault(v, set()).add(lane)
        for v, lanes in sorted(who.items()):
            if len(lanes) >= min_share:
                clusters.append({"field": name, "value": v, "lanes": sorted(lanes)})
    avoid = sorted({c["value"] for c in clusters})
    failed = [a for a in answers.get("answers", []) if a.get("status") != "ok"]
    return {"mode": mode, "proposers": len(by), "not_counted": [{"lane": a["lane"], "status": a["status"],
            "reason": a.get("reason")} for a in failed], "clusters": clusters, "avoid": avoid}


# ---------------------------------------------------------------- brief
DATE_MD = re.compile(r"(?:(\d{4})[/-])?(\d{1,2})[/-](\d{1,2})\s*[（(]([月火水木金土日])[）)]")
DATE_JA = re.compile(r"(?:(\d{4})年)?(\d{1,2})月(\d{1,2})日\s*[（(]([月火水木金土日])[）)]")


def brief(files, undecided, year):
    scanned, hits = 0, []
    for f in files:
        p = Path(f)
        if not p.is_file():
            continue
        text = p.read_text(encoding="utf-8", errors="replace")
        scanned += 1
        for n, line in enumerate(text.splitlines(), 1):
            for w in undecided:
                # 「『月額』とは書かない」のように、使わないことを言う行は止めない（依頼文の正しい直し方）
                meta = re.sub(r"[『「]" + re.escape(w) + r"[』」]\s*(?:とは|と|は)?\s*(?:書かない|使わない|言わない|しない)", "", line) if w else line
                if w and w in meta:
                    hits.append({"file": str(p), "line": n, "kind": "未決の語", "detail": w})
            for rx in (DATE_MD, DATE_JA):
                for m in rx.finditer(line):
                    y = int(m.group(1) or year)
                    try:
                        dt = datetime.date(y, int(m.group(2)), int(m.group(3)))
                    except ValueError:
                        hits.append({"file": str(p), "line": n, "kind": "無い日付", "detail": m.group(0)})
                        continue
                    want = WEEK[dt.weekday()]
                    if m.group(4) != want:
                        hits.append({"file": str(p), "line": n, "kind": "曜日の誤り",
                                     "detail": f"{m.group(0)} → {dt.isoformat()} は{want}曜"})
    if scanned == 0:
        raise Unmeasured("走査 0 ファイル — 何も測っていない")
    return scanned, hits


# ---------------------------------------------------------------- self-test
def self_test():
    results = []

    def case(label, want, got):
        results.append((label, want, got))

    with tempfile.TemporaryDirectory() as d:
        d = Path(d)
        run = d / "r1"
        run.mkdir()

        def ans(motif, accent, font, layout="左揃えの一列"):
            return {"directions": [{"motif": motif, "deep": {"accent_deep": accent},
                                    "fonts": {"heading": {"family": font}}, "layout": layout, "motion": {"verb": "送る"}}]}

        (run / "a.md").write_text("考え…\n```json\n" + json.dumps(ans(["紙", "札"], "#1F3A66", "Zen Kaku Gothic New"),
                                  ensure_ascii=False) + "\n```\n", encoding="utf-8")
        (run / "b.md").write_text(json.dumps(ans(["紙", "封筒"], "#203C70", "Zen Kaku Gothic New"),
                                             ensure_ascii=False).replace('"送る"}', '"送る",}'), encoding="utf-8")
        (run / "c.md").write_text("{" + "}" * 40, encoding="utf-8")
        (run / "d.md").write_text("", encoding="utf-8")
        (run / "run.json").write_text(json.dumps({
            "lanes_total": 6, "ok": ["a", "b", "c", "d"],
            "failed": [{"lane": "e", "reason": "empty output (exit 0)"},
                       {"lane": "f", "reason": "capacity: RESOURCE_EXHAUSTED (code 429) Resets in 27h"}],
            "blocked": []}), encoding="utf-8")
        got = collect(run)
        st = {a["lane"]: a["status"] for a in got["answers"]}
        case("collect: 使える答えは 2（a・b）", 2, got["ok"])
        case("collect: 末尾のカンマは直して読み、直したと記録する", ["trailing-comma"],
             next(a for a in got["answers"] if a["lane"] == "b")["repaired"])
        case("collect: 閉じ括弧の繰り返しは壊れた答え", "broken", st["c"])
        case("collect: exit 0 で本文 0 は『案なし』でなく empty", "empty", st["d"])
        case("collect: 上限（429）は limit", "limit", st["f"])
        case("collect: 6 者の全部を分母に残す（黙って減らさない）", 6, len(got["answers"]))

        conv = converge(got, DEFAULT_FIELDS, "diverge")
        fields = {c["field"] for c in conv["clusters"]}
        case("converge: 紙・青の帯・書体・構図・動きに集まりを出す", {"motif", "accent", "heading_font", "layout", "motion"}, fields)
        case("converge: 避ける語に『紙』が入る", True, "紙" in conv["avoid"])
        case("converge: 数えなかった出し手を理由つきで出す", 4, len(conv["not_counted"]))

        # 頼み直し（避ける語を足した答え）で集まりが解ける = 案内どおりの代替手順で通る
        redo = {"answers": [
            {"lane": "a", "status": "ok", "data": ans(["紙"], "#1F3A66", "Zen Kaku Gothic New")},
            {"lane": "b", "status": "ok", "data": ans(["石", "棚"], "#7A3B1F", "Shippori Mincho", "格子")},
        ]}
        redo["answers"][1]["data"]["directions"][0]["motion"]["verb"] = "積む"
        case("converge: 頼み直しで違う方向が出れば集まり 0", [], converge(redo, DEFAULT_FIELDS)["clusters"])
        try:
            converge({"answers": [a for a in got["answers"] if a["lane"] == "a"]}, DEFAULT_FIELDS)
            case("converge: 1 者だけは測れない", "3", "0")
        except Unmeasured:
            case("converge: 1 者だけは測れない", "3", "3")

        req = d / "request.md"
        req.write_text("受け取るのは月額の利用料だけ。締めは 2026-10-09（木）。\n", encoding="utf-8")
        _n, hits = brief([req], ["月額"], 2026)
        case("brief: 未決の語と曜日の誤り（10/09 は金曜）を出す", {"未決の語", "曜日の誤り"}, {h["kind"] for h in hits})
        req.write_text("受け取るのは利用料だけ。料金の形は未定なので『月額』とは書かない。締めは 10/09（金）・10月10日（土）。\n",
                       encoding="utf-8")
        _n, hits = brief([req], ["月額"], 2026)
        case("brief: 案内どおり直した依頼文（『月額』とは書かない）は 0 件", 0, len(hits))
        try:
            brief([d / "none.md"], ["月額"], 2026)
            case("brief: 走査 0 ファイルは測れない", "3", "0")
        except Unmeasured:
            case("brief: 走査 0 ファイルは測れない", "3", "3")

    # CLI の exit code（発散の回は集まりで 1・詰めの回は 0）
    with tempfile.TemporaryDirectory() as d:
        p = Path(d) / "answers.json"
        p.write_text(json.dumps(got, ensure_ascii=False), encoding="utf-8")
        with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
            case("CLI: 発散の回は集まりで exit 1", 1, main(["converge", "--answers", str(p), "--mode", "diverge"]))
            case("CLI: 詰めの回は記録だけで exit 0", 0, main(["converge", "--answers", str(p), "--mode", "converge"]))

    fails = [r for r in results if r[1] != r[2]]
    for label, want, gotv in results:
        print(f"{'✓' if want == gotv else '❌'} {label}: 期待 {want!r}・結果 {gotv!r}", file=sys.stderr)
    print(f"diverge-check --self-test: {len(results)} 件のうち不一致 {len(fails)} 件")
    return 1 if fails else 0


def main(argv=None):
    argv = sys.argv[1:] if argv is None else argv
    if argv[:1] == ["--self-test"]:
        return self_test()
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    sub = ap.add_subparsers(dest="cmd", required=True)
    c = sub.add_parser("collect")
    c.add_argument("--run-dir", required=True)
    c.add_argument("--out")
    v = sub.add_parser("converge")
    v.add_argument("--answers", required=True)
    v.add_argument("--mode", choices=("diverge", "converge"), default="diverge")
    v.add_argument("--field", action="append", help="名前=JSON の道[:words|hue|text]（既定はモチーフ・色相・書体・構図・動き）")
    v.add_argument("--json", action="store_true")
    b = sub.add_parser("brief")
    b.add_argument("--file", action="append", default=[])
    b.add_argument("--undecided", action="append", default=[])
    b.add_argument("--year", type=int, default=datetime.date.today().year)
    a = ap.parse_args(argv)
    try:
        if a.cmd == "collect":
            got = collect(a.run_dir)
            text = json.dumps(got, ensure_ascii=False, indent=2) + "\n"
            if a.out:
                Path(a.out).write_text(text, encoding="utf-8")
            else:
                sys.stdout.write(text)
            for x in got["answers"]:
                if x["status"] != "ok":
                    print(f"  ⚠️ {x['lane']}: {x['status']}（{x.get('reason')}）— 案なしとは数えない", file=sys.stderr)
            print(f"collect: {got['lanes_total']} 者のうち使える答え {got['ok']}", file=sys.stderr)
            return 0 if got["ok"] >= 2 else 3
        if a.cmd == "converge":
            ans = json.loads(Path(a.answers).read_text(encoding="utf-8"))
            r = converge(ans, a.field or DEFAULT_FIELDS, a.mode)
            if a.json:
                print(json.dumps(r, ensure_ascii=False))
            else:
                for cl in r["clusters"]:
                    print(f"  ● 集まり [{cl['field']}] {cl['value']}: {'・'.join(cl['lanes'])}")
                for x in r["not_counted"]:
                    print(f"  ⚠️ 数えていない {x['lane']}: {x['status']}（{x['reason']}）")
                print(f"converge（{a.mode}）: {r['proposers']} 者の答えのうち集まり {len(r['clusters'])} 件")
                if r["clusters"] and a.mode == "diverge":
                    print("頼み直し: 集まった者に、次の語に当たるモチーフ・素材・色相・形を避けて新しい方向を頼む"
                          "（他の者の案の中身は書かない）: " + "・".join(r["avoid"]), file=sys.stderr)
            return 1 if (r["clusters"] and a.mode == "diverge") else 0
        if a.cmd == "brief":
            n, hits = brief(a.file, a.undecided, a.year)
            for h in hits:
                print(f"  ❌ {h['file']}:{h['line']}: {h['kind']}: {h['detail']}")
            print(f"brief: {n} ファイルのうち問題 {len(hits)} 件")
            return 1 if hits else 0
    except Unmeasured as e:
        print(f"❗ diverge-check: {e}", file=sys.stderr)
        return 3
    except (OSError, ValueError) as e:
        print(f"❗ diverge-check: 読めない: {e}", file=sys.stderr)
        return 3
    return 2


if __name__ == "__main__":
    sys.exit(main())
