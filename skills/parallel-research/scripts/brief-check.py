#!/usr/bin/env python3
"""brief-check.py — 並行調査（parallel-research）の計画 JSON を、子を起動する前に決定論で検査する。

なぜ在るか:
  リードが問いを分解して子エージェントへ渡すとき、指示が短いと子どうしの作業が重なり、
  境界の無い子は同じ情報源を何度も引く。並行数を人の読める量より増やすと、成果が読まれないまま積もる
  （人の判断が直列のボトルネックになる）。この 2 点を「起動の前に」機械で止める。

検査（すべて計画 JSON の中だけを見る・ネットワークもモデルも使わない）:
  - 必須欄: question / complexity / decision_owner / review_capacity / out_dir / workers / verify / stop、
    各 worker の id / goal / output_format / sources / boundaries / out_file / max_tool_calls
  - 並行数と complexity: fact=1（2 体以上は違反・事実確認は並行の多数決で決めない）/ compare=2〜4 /
    complex=5 以上（compare・complex の外れは警告）。1 ラウンド 10 体超は違反（統合があっても上限を外さない）
  - 人が読む本数 > review_capacity は違反。synthesis.owner は役割の列挙 lead / decision_owner で書く
    （自由記述の名前は同一人物か判定できないので受けない）。lead なら人は統合後の 1 本、
    decision_owner か synthesis が無いなら workers の本数を読む
  - goal どうしのトークン Jaccard > 0.6 は重複（トークン = 英数字の語 + 英数字以外の文字の 2-gram）。
    対象ごとに分けた子は各自の target（goal に含まれる語）が互いに違えば重複と数えない
  - id / out_file の重複、out_file が out_dir の外、synthesis.output が子の out_file と同じ
  - 各 worker の max_tool_calls の合計 > stop.max_tool_calls_total は違反（計画が自己矛盾）
  - verify（method: refute / lens / cross-check、per_finding: 1 以上の整数）と stop が無ければ違反。
    stop を文で書くなら数値（回数・分・ラウンド）を含める（「なし」は止める条件でない）
  - 警告: max_tool_calls が目安の外（fact 3〜10 / compare 10〜15）、synthesis が無い、
    synthesis.output が out_dir の外
  型の誤り（bool を整数に数える等）は正規化しない。違反として名指す。

相対パス（out_dir / out_file）の基準ディレクトリ:
  --root > 環境変数 PH_TARGET_ROOT > git rev-parse --show-toplevel > cwd

exit: 0 = 違反 0（警告はあってよい）/ 1 = 違反あり / 2 = 使い方・入力の誤り（読めない・JSON でない・
  workers が 0 体・入れ子が深すぎる・対になっていないサロゲート）。想定外の例外も 1 と混ぜず 2 で返す

usage:
  brief-check.py --plan research-plan.json [--root DIR] [--json]
  brief-check.py --self-test
"""

import argparse
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile

COMPLEXITY = ("fact", "compare", "complex")
VERIFY_METHODS = ("refute", "lens", "cross-check")
WORKER_TEXT_FIELDS = ("goal", "output_format", "out_file")
STOP_KEYS = ("max_rounds", "max_minutes", "max_tool_calls_total", "max_tokens")
JACCARD_MAX = 0.6
MAX_WORKERS = 10          # 1 ラウンドの上限。統合で人が読む本数が 1 になっても並行数の上限は外さない
SYNTH_OWNERS = ("lead", "decision_owner")
STOP_TEXT_NUM = re.compile(r"[0-9０-９]")
# 1 体あたりの道具呼び出しの目安（fact は 3〜10 回・compare は 10〜15 回）。complex は目安を置かない
TOOL_BAND = {"fact": (3, 10), "compare": (10, 15)}


class InputError(Exception):
    """使い方・入力の誤り（exit 2）。"""


# ─── 基準ディレクトリ ────────────────────────────────────────────────────────
def target_root(explicit=None):
    if explicit:
        return os.path.abspath(os.path.expanduser(explicit)), "--root"
    env = os.environ.get("PH_TARGET_ROOT")
    if env:
        return os.path.abspath(os.path.expanduser(env)), "PH_TARGET_ROOT"
    try:
        out = subprocess.run(["git", "rev-parse", "--show-toplevel"],
                             capture_output=True, text=True, timeout=10)
        if out.returncode == 0 and out.stdout.strip():
            return os.path.abspath(out.stdout.strip()), "git"
    except (OSError, subprocess.SubprocessError):
        pass
    return os.path.abspath(os.getcwd()), "cwd"


# ─── 小道具 ─────────────────────────────────────────────────────────────────
def is_int(v):
    return isinstance(v, int) and not isinstance(v, bool)


def text_ok(v):
    return isinstance(v, str) and v.strip() != ""


def list_ok(v):
    """空でない文字列の一覧（1 件以上・空要素なし）。"""
    return isinstance(v, list) and len(v) > 0 and all(text_ok(x) for x in v)


def tokens(s):
    s = s.lower()
    toks = set(re.findall(r"[a-z0-9]+", s))
    for run in re.findall(r"[^\x00-\x7f\s、。・，．（）「」『』【】：；！？ー〜]+", s):
        if len(run) == 1:
            toks.add(run)
        else:
            toks.update(run[i:i + 2] for i in range(len(run) - 1))
    return toks


def jaccard(a, b):
    ta, tb = tokens(a), tokens(b)
    if not ta or not tb:
        return None
    return len(ta & tb) / float(len(ta | tb))


def resolve(root, p):
    return os.path.normpath(p if os.path.isabs(p) else os.path.join(root, p))


def inside(d, f):
    try:
        return f != d and os.path.commonpath([d, f]) == d
    except ValueError:
        return False


# ─── 検査本体（純関数）──────────────────────────────────────────────────────
def check_plan(plan, root):
    if not isinstance(plan, dict):
        raise InputError("計画の最上位が JSON オブジェクトでない")
    workers = plan.get("workers")
    if not isinstance(workers, list) or not workers:
        raise InputError("workers（1 体以上の配列）が無い — 走査 0 体では検査が成立しない")
    viol, warn = [], []

    def v(where, rule, msg):
        viol.append({"where": where, "rule": rule, "msg": msg})

    def w(where, rule, msg):
        warn.append({"where": where, "rule": rule, "msg": msg})

    for k in ("question", "decision_owner", "out_dir"):
        if not text_ok(plan.get(k)):
            v("plan", "missing-field", "%s が無い（空も不明として扱う）" % k)
    cx = plan.get("complexity")
    if cx not in COMPLEXITY:
        v("plan", "complexity-invalid", "complexity が fact / compare / complex のどれでもない: %r" % (cx,))
        cx = None
    cap = plan.get("review_capacity")
    if not is_int(cap) or cap < 1:
        v("plan", "review-capacity-invalid", "review_capacity が 1 以上の整数でない（不明）: %r" % (cap,))
        cap = None

    n = len(workers)
    out_dir = resolve(root, plan["out_dir"]) if text_ok(plan.get("out_dir")) else None
    seen_id, seen_out, goals = {}, {}, []
    bad_workers = 0
    for i, wk in enumerate(workers):
        where = "workers[%d]" % i
        if not isinstance(wk, dict):
            v(where, "worker-field", "オブジェクトでない")
            bad_workers += 1
            continue
        wid = wk.get("id")
        if text_ok(wid):
            where = "workers[%d] %s" % (i, wid)
            if wid in seen_id:
                v(where, "duplicate-id", "id が workers[%d] と同じ" % seen_id[wid])
            seen_id.setdefault(wid, i)
        missing = [k for k in ("id",) + WORKER_TEXT_FIELDS if not text_ok(wk.get(k))]
        if not list_ok(wk.get("sources")):
            missing.append("sources")
        b = wk.get("boundaries")
        if not (text_ok(b) or list_ok(b)):
            missing.append("boundaries")
        mt = wk.get("max_tool_calls")
        if not is_int(mt) or mt < 1:
            missing.append("max_tool_calls")
        if missing:
            v(where, "worker-field", "欠け: %s" % ", ".join(missing))
            bad_workers += 1
        if cx in TOOL_BAND and is_int(mt) and mt >= 1:
            lo, hi = TOOL_BAND[cx]
            if not lo <= mt <= hi:
                w(where, "tool-budget-band", "max_tool_calls %d は %s の目安 %d〜%d の外" % (mt, cx, lo, hi))
        if text_ok(wk.get("goal")):
            tg = wk.get("target")
            tg = tg.strip().lower() if text_ok(tg) and tg.strip().lower() in wk["goal"].lower() else None
            goals.append((where, wk["goal"], tg))
        of = wk.get("out_file")
        if text_ok(of):
            rf = resolve(root, of)
            if rf in seen_out:
                v(where, "duplicate-out-file", "out_file が %s と同じ: %s" % (seen_out[rf], of))
            seen_out.setdefault(rf, where)
            if out_dir is not None and not inside(out_dir, rf):
                v(where, "out-file-outside", "out_file が out_dir の外: %s" % of)

    for a in range(len(goals)):
        for c in range(a + 1, len(goals)):
            ta, tc = goals[a][2], goals[c][2]
            if ta and tc and ta != tc:
                continue          # 調べる対象で分けた子（対象が goal に書かれ、互いに違う）
            j = jaccard(goals[a][1], goals[c][1])
            if j is not None and j > JACCARD_MAX:
                v(goals[c][0], "duplicate-goal", "goal が %s とほぼ同じ（Jaccard %.2f > %.1f）"
                  "— 対象ごとに分けたなら各 worker に goal 中の語で target を書く" % (goals[a][0], j, JACCARD_MAX))

    if cx == "fact" and n >= 2:
        v("plan", "fact-parallel", "fact で %d 体 — 事実確認は 1 体で実測する（並行の多数決で決めない）" % n)
    elif cx == "compare" and not 2 <= n <= 4:
        w("plan", "concurrency-band", "compare で %d 体（目安 2〜4 体）" % n)
    elif cx == "complex" and n < 5:
        w("plan", "concurrency-band", "complex で %d 体（目安 5 体以上・足りなければ compare で足りる問いか見直す）" % n)

    if n > MAX_WORKERS:
        v("plan", "too-many-workers", "%d 体 > 1 ラウンドの上限 %d 体 — ラウンドを分けて計画を作り直す" % (n, MAX_WORKERS))

    syn = plan.get("synthesis")
    syn_ok = isinstance(syn, dict) and syn.get("owner") in SYNTH_OWNERS and text_ok(syn.get("output"))
    if syn is not None and not syn_ok:
        v("plan", "synthesis-invalid", "synthesis は owner（lead / decision_owner のどちらか・自由記述の名前は"
          "同一人物か判定できないので受けない）と output（空でない文字列）: owner=%r"
          % ((syn.get("owner") if isinstance(syn, dict) else syn),))
    if syn is None:
        w("plan", "synthesis-missing", "synthesis が無い — 人は %d 本を直接読む" % n)
    if syn_ok:
        so = resolve(root, syn["output"])
        if so in seen_out:
            v("plan", "synthesis-output-collision", "synthesis.output が %s の out_file と同じ（子の成果を上書きする）: %s"
              % (seen_out[so], syn["output"]))
        elif out_dir is not None and not inside(out_dir, so):
            w("plan", "synthesis-output-outside", "synthesis.output が out_dir の外: %s" % syn["output"])
    if syn_ok and syn["owner"] == "lead":
        shown, shown_why = 1, "lead が synthesis で 1 本に束ねる"
    elif syn_ok:
        shown, shown_why = n, "decision_owner 自身が統合する（%d 本を読む）" % n
    else:
        shown, shown_why = n, "統合が無いか不正（%d 本を読む）" % n
    if cap is not None and shown > cap:
        v("plan", "over-capacity", "人が読む本数 %d > review_capacity %d（%s）" % (shown, cap, shown_why))

    vf = plan.get("verify")
    if vf is None:
        v("plan", "verify-missing", "verify が無い — 主張ごとの反証を計画に入れる")
    elif not isinstance(vf, dict) or vf.get("method") not in VERIFY_METHODS \
            or not is_int(vf.get("per_finding")) or vf["per_finding"] < 1:
        v("plan", "verify-invalid", "verify は method（refute / lens / cross-check）と per_finding（1 以上の整数）")

    st = plan.get("stop")
    stop_ok = (text_ok(st) and STOP_TEXT_NUM.search(st) is not None) or \
        (isinstance(st, dict) and any(is_int(st.get(k)) and st[k] >= 1 for k in STOP_KEYS))
    if st is None:
        v("plan", "stop-missing", "stop が無い — 予算・時間・ラウンドのどれかで止める条件を書く")
    elif not stop_ok:
        v("plan", "stop-invalid", "stop は数値（回数・分・ラウンド）を含む文か、%s のどれかに 1 以上の整数: %r"
          % (" / ".join(STOP_KEYS), st))
    total = st.get("max_tool_calls_total") if isinstance(st, dict) else None
    if is_int(total) and total >= 1:
        per = [wk.get("max_tool_calls") for wk in workers if isinstance(wk, dict)]
        s_calls = sum(x for x in per if is_int(x) and x >= 1)
        if s_calls > total:
            v("plan", "tool-budget-over-total", "各 worker の max_tool_calls の合計 %d > stop.max_tool_calls_total %d"
              % (s_calls, total))

    return {"workers_total": n, "workers_with_gaps": bad_workers, "complexity": cx,
            "review_capacity": cap, "shown_to_human": shown, "shown_reason": shown_why,
            "violations": viol, "warnings": warn,
            "result": "pass" if not viol else "fail"}


def lone_surrogate(obj):
    """対になっていないサロゲートを含む文字列があれば、その文字列を返す（反復で辿る・再帰しない）。"""
    stack = [obj]
    while stack:
        x = stack.pop()
        if isinstance(x, str):
            if any("\ud800" <= ch <= "\udfff" for ch in x):
                return x
        elif isinstance(x, dict):
            stack.extend(x.keys())
            stack.extend(x.values())
        elif isinstance(x, list):
            stack.extend(x)
    return None


def load_plan(path):
    try:
        with open(path, encoding="utf-8-sig") as fh:     # BOM 付き（Windows のメモ帳など）も読む
            plan = json.load(fh)
    except OSError as e:
        raise InputError("計画を読めない: %s (%s)" % (path, e.strerror))
    except RecursionError:
        raise InputError("計画の入れ子が深すぎて読めない: %s" % path)
    except ValueError as e:              # JSONDecodeError と UnicodeDecodeError を含む
        raise InputError("計画が JSON（UTF-8）でない: %s (%s)" % (path, e))
    bad = lone_surrogate(plan)
    if bad is not None:
        raise InputError("計画に対になっていないサロゲート（\\ud800 など）を含む文字列がある: %s"
                         % bad.encode("utf-8", "backslashreplace").decode("ascii", "backslashreplace")[:80])
    return plan


def render(r, plan_path):
    cx = r["complexity"] or "不明"
    cap = r["review_capacity"] if r["review_capacity"] is not None else "不明"
    lines = ["brief-check: %s — worker %d 体を走査（欠けのある worker %d 体）" % (
        plan_path, r["workers_total"], r["workers_with_gaps"]),
        "  complexity=%s / 人が読む本数 %d（%s）/ review_capacity %s" % (cx, r["shown_to_human"], r["shown_reason"], cap)]
    for label, key in (("❌ 違反", "violations"), ("⚠️ 警告", "warnings")):
        if r[key]:
            lines.append("  %s %d 件" % (label, len(r[key])))
            lines += ["    - [%s] %s: %s" % (x["rule"], x["where"], x["msg"]) for x in r[key]]
    if r["violations"]:
        lines.append("判定: ❌ 違反 %d 件（worker %d 体を走査）" % (len(r["violations"]), r["workers_total"]))
    else:
        lines.append("判定: ✅ 合格（worker %d 体を走査・違反 0 件・警告 %d 件）" % (r["workers_total"], len(r["warnings"])))
    return "\n".join(lines)


def main(argv):
    for stream in (sys.stdout, sys.stderr):   # UTF-8 でない端末でも落ちずに出す（exit 1 と混ぜない）
        try:
            stream.reconfigure(errors="backslashreplace")
        except (AttributeError, ValueError):
            pass
    p = argparse.ArgumentParser(prog="brief-check.py", description="並行調査の計画 JSON を検査する")
    p.add_argument("--plan")
    p.add_argument("--root", help="out_dir / out_file の基準（既定: PH_TARGET_ROOT > git > cwd）")
    p.add_argument("--json", action="store_true")
    p.add_argument("--self-test", action="store_true")
    args = p.parse_args(argv)          # 未知の引数は argparse が exit 2
    if args.self_test:
        return self_test()
    try:
        if not args.plan:
            raise InputError("--plan が要る")
        root, how = target_root(args.root)
        r = check_plan(load_plan(args.plan), root)
    except (InputError, RecursionError, MemoryError) as e:
        return _error(args.json, str(e) or type(e).__name__)
    except Exception as e:             # 想定外でも traceback の exit 1（＝違反あり）にしない
        return _error(args.json, "想定外の例外で検査できない（入力か道具の不具合）: %s: %s" % (type(e).__name__, e))
    r.update({"plan": args.plan, "root": root, "root_from": how})
    print(json.dumps(r, ensure_ascii=False, indent=2) if args.json else render(r, args.plan))
    return 0 if r["result"] == "pass" else 1


def _error(as_json, msg):
    if as_json:
        print(json.dumps({"result": "error", "error": msg}, ensure_ascii=False))
    print("❗ %s" % msg, file=sys.stderr)
    return 2


# ─── self-test（hermetic: tempfile に計画を作り、終われば消す）──────────────────
def _base_plan(n=3, cx="compare"):
    goals = ["既製の予約サービス各社の料金と上限を公式の料金ページで集める",
             "自前で作る場合の保守の手間を公開されている事例から見積もる",
             "利用者の声として乗り換えた理由をレビューサイトで拾う",
             "個人情報の扱いに関する規約上の制約を公的な指針で確かめる",
             "決済の手数料体系を決済事業者のドキュメントで比べる",
             "スマホからの予約導線をデモ環境で実際に操作して記録する"]
    return {
        "question": "小さなチームの予約管理は既製品と自前のどちらが向くか",
        "complexity": cx, "decision_owner": "依頼者", "review_capacity": 2, "out_dir": "research/q1",
        "workers": [{"id": "w%d" % (i + 1), "goal": goals[i], "output_format": "表 + 要約 800 字",
                     "sources": ["WebSearch", "WebFetch"], "boundaries": "他の子の観点には踏み込まない",
                     "out_file": "research/q1/w%d.md" % (i + 1), "max_tool_calls": 12} for i in range(n)],
        "verify": {"method": "refute", "per_finding": 1},
        "synthesis": {"owner": "lead", "output": "research/q1/synthesis.md"},
        "stop": {"max_rounds": 2, "max_minutes": 60}}


def self_test():
    me = os.path.abspath(__file__)
    cases = []

    def check(name, cond):
        cases.append((name, bool(cond)))

    tmp = tempfile.mkdtemp(prefix="brief-check-st-")
    try:
        k = [0]

        def run(plan, extra=None, env_extra=None, raw=None, cwd=None, split=False):
            k[0] += 1
            path = os.path.join(tmp, "plan-%d.json" % k[0])
            with open(path, "w", encoding="utf-8", errors="surrogatepass") as fh:
                fh.write(raw if raw is not None else json.dumps(plan, ensure_ascii=False))
            env = {x: y for x, y in os.environ.items() if x != "PH_TARGET_ROOT" and not x.startswith("GIT_")}
            env.update(env_extra or {})
            args = [sys.executable, me, "--plan", path] + (extra if extra is not None else ["--root", tmp])
            pr = subprocess.run(args, capture_output=True, env=env, cwd=cwd or tmp, timeout=60)
            out = pr.stdout.decode("utf-8", "replace")
            err = pr.stderr.decode("utf-8", "replace")
            return (pr.returncode, out, err) if split else (pr.returncode, out + err)

        def rules(o):
            return set(re.findall(r"- \[([a-z-]+)\]", o))

        rc, o = run(_base_plan())
        check("pass: compare 3 体・synthesis あり → exit 0", rc == 0 and "worker 3 体を走査" in o)
        check("pass: 人が読むのは統合後の 1 本", "人が読む本数 1" in o)

        tpl = os.path.join(os.path.dirname(os.path.dirname(me)), "templates", "research-plan.example.json")
        if os.path.isfile(tpl):
            pr = subprocess.run([sys.executable, me, "--plan", tpl, "--root", tmp],
                                capture_output=True, text=True, timeout=30)
            check("pass: 同梱のひな形がそのまま合格する", pr.returncode == 0)
        else:
            check("pass: 同梱のひな形がそのまま合格する（ひな形が見つからない: %s）" % tpl, False)

        pl = _base_plan()
        del pl["workers"][1]["sources"]
        pl["workers"][1]["boundaries"] = ""
        rc, o = run(pl)
        check("block: sources と boundaries の欠けは exit 1", rc == 1 and "欠け: sources, boundaries" in o)

        rc, o = run(_base_plan(3, "fact"))
        check("block: fact で 3 体は違反（並行の多数決にしない）", rc == 1 and "fact-parallel" in rules(o))
        pl = _base_plan(1, "fact")
        pl["workers"][0]["max_tool_calls"] = 8
        rc, o = run(pl)
        check("代替: fact を 1 体に絞れば合格", rc == 0 and not rules(o))

        rc, o = run(_base_plan(1, "compare"))
        check("warn: compare 1 体は警告のみで exit 0", rc == 0 and "concurrency-band" in rules(o))
        pl = _base_plan(3, "complex")
        rc, o = run(pl)
        check("warn: complex 3 体は警告のみ", rc == 0 and "concurrency-band" in rules(o))

        pl = _base_plan(5, "complex")
        del pl["synthesis"]
        rc, o = run(pl)
        check("block: 統合なし 5 本 > review_capacity 2 は違反", rc == 1 and "over-capacity" in rules(o))
        check("warn: synthesis が無いと警告も出す", "synthesis-missing" in rules(o))
        pl["synthesis"] = {"owner": "decision_owner", "output": "research/q1/synthesis.md"}
        rc, o = run(pl)
        check("block: decision_owner 自身が統合するなら 5 本と数える", rc == 1 and "over-capacity" in rules(o))
        pl["synthesis"] = {"owner": "lead", "output": "research/q1/synthesis.md"}
        rc, o = run(pl)
        check("代替: lead が 1 本に統合すれば合格", rc == 0 and "over-capacity" not in rules(o))

        # 再現: 統合者を自由記述で書くと、同じ人の書き方の揺れで 1 本に数えられていた
        for dow, own in (("依頼者（結論を採る人）", "依頼者"), ("依頼者", "依頼者（本人）"), ("依頼者", "リード")):
            pl = _base_plan()
            pl["decision_owner"], pl["review_capacity"] = dow, 1
            pl["synthesis"] = {"owner": own, "output": "research/q1/synthesis.md"}
            rc, o = run(pl)
            check("block: synthesis.owner の自由記述 %r は受けない（同一人物か判定できない）" % own,
                  rc == 1 and {"synthesis-invalid", "over-capacity"} <= rules(o))

        # 再現: synthesis.output が子の out_file を上書きする計画
        pl = _base_plan()
        pl["synthesis"]["output"] = pl["workers"][0]["out_file"]
        rc, o = run(pl)
        check("block: synthesis.output が子の out_file と同じ", rc == 1 and "synthesis-output-collision" in rules(o))
        pl["synthesis"]["output"] = "docs/synthesis.md"
        rc, o = run(pl)
        check("warn: synthesis.output が out_dir の外は警告", rc == 0 and "synthesis-output-outside" in rules(o))

        # 再現: synthesis があると並行数と道具呼び出しの総量に上限が無かった
        pl = _base_plan(1, "complex")
        pl["review_capacity"] = 1
        pl["workers"] = [dict(pl["workers"][0], id="v%d" % i, target="対象%02d" % i,
                              goal="対象%02d について料金・上限・解約条件を公式の料金ページから集める" % i,
                              out_file="research/q1/v%d.md" % i, max_tool_calls=200) for i in range(40)]
        pl["stop"] = {"max_tool_calls_total": 60}
        rc, o = run(pl)
        check("block: 40 体・各 200 回は too-many-workers と tool-budget-over-total",
              rc == 1 and {"too-many-workers", "tool-budget-over-total"} <= rules(o))
        pl["workers"] = [dict(x, max_tool_calls=6) for x in pl["workers"][:10]]
        rc, o = run(pl)
        check("代替: 10 体・合計 60 回に収めれば合格", rc == 0 and not ({"too-many-workers", "tool-budget-over-total"} & rules(o)))

        # 再現: 対象ごとに 1 体の正当な分け方が duplicate-goal の誤報になっていた
        pl = _base_plan()
        for wk, name in zip(pl["workers"], ("予約サービスA", "予約サービスB", "予約サービスC")):
            wk["goal"] = "%s について、料金・予約数の上限・解約条件を公式の料金ページから集める" % name
        rc, o = run(pl)
        check("block: target なしで対象名だけ違う goal は重複（target を書く案内つき）",
              rc == 1 and "duplicate-goal" in rules(o) and "target" in o)
        for wk, name in zip(pl["workers"], ("予約サービスA", "予約サービスB", "予約サービスC")):
            wk["target"] = name
        rc, o = run(pl)
        check("代替: 各 worker に goal 中の target を書けば重複と数えない", rc == 0 and "duplicate-goal" not in rules(o))
        pl["workers"][2]["target"] = "goal に無い語"
        rc, o = run(pl)
        check("block: goal に含まれない target では重複を外さない", rc == 1 and "duplicate-goal" in rules(o))
        pl = _base_plan(2)
        pl["workers"][0].update(goal="Collect pricing for vendor A", target="vendor A")
        pl["workers"][1].update(goal="Collect pricing for vendor B", target="vendor B")
        rc, o = run(pl)
        check("代替: 英語の対象分けも target で通る", rc == 0)

        pl = _base_plan()
        pl["workers"][2]["goal"] = pl["workers"][0]["goal"].replace("集める", "まとめる")
        rc, o = run(pl)
        check("block: ほぼ同じ goal は重複（Jaccard > 0.6）", rc == 1 and "duplicate-goal" in rules(o))
        check("jaccard: 別の観点の goal は 0.6 以下",
              jaccard(_base_plan()["workers"][0]["goal"], _base_plan()["workers"][1]["goal"]) <= JACCARD_MAX)
        check("jaccard: 英語の同一文は 1.0", jaccard("Compare pricing pages", "compare PRICING pages") == 1.0)

        pl = _base_plan()
        pl["workers"][1]["out_file"] = pl["workers"][0]["out_file"]
        pl["workers"][2]["out_file"] = "research/q1/../w3.md"
        pl["workers"][2]["id"] = "w1"
        rc, o = run(pl)
        r = rules(o)
        check("block: out_file の重複・.. で out_dir の外・id の重複",
              rc == 1 and {"duplicate-out-file", "out-file-outside", "duplicate-id"} <= r)

        pl = _base_plan()
        del pl["verify"]
        del pl["stop"]
        rc, o = run(pl)
        check("block: verify と stop が無ければ違反", rc == 1 and {"verify-missing", "stop-missing"} <= rules(o))
        pl = _base_plan()
        pl["verify"] = {"method": "vote", "per_finding": 1}
        pl["stop"] = {"max_rounds": 0}
        rc, o = run(pl)
        check("block: verify の method が多数決系・stop が 0 は違反",
              rc == 1 and {"verify-invalid", "stop-invalid"} <= rules(o))
        pl["verify"] = {"method": "refute", "per_finding": 2}
        pl["stop"] = "なし"
        rc, o = run(pl)
        check("block: stop が数値を含まない文（「なし」）は違反", rc == 1 and "stop-invalid" in rules(o))
        pl["stop"] = "2 ラウンドか 60 分で止める"
        rc, o = run(pl)
        check("代替: stop は数値を含む文でも可", rc == 0)

        pl = _base_plan()
        pl["review_capacity"] = True
        pl["workers"][0]["max_tool_calls"] = True
        rc, o = run(pl)
        check("block: bool を整数として数えない（review_capacity / max_tool_calls）",
              rc == 1 and "review-capacity-invalid" in rules(o) and "max_tool_calls" in o and "review_capacity 不明" in o)
        pl = _base_plan(1, "fact")
        pl["workers"][0]["max_tool_calls"] = 30
        rc, o = run(pl)
        check("warn: fact で 30 回は道具呼び出しの目安の外", rc == 0 and "tool-budget-band" in rules(o))

        rc, o = run(_base_plan(), extra=["--root", tmp, "--json"])
        try:
            j = json.loads(o)
        except ValueError:
            j = {}
        check("--json は機械可読（workers_total / result / shown_to_human）",
              j.get("workers_total") == 3 and j.get("result") == "pass" and j.get("shown_to_human") == 1)

        envroot = os.path.join(tmp, "envroot")
        pl = _base_plan()
        for wk in pl["workers"]:
            wk["out_file"] = os.path.join(envroot, wk["out_file"])
        rc, o = run(pl, extra=[], env_extra={"PH_TARGET_ROOT": envroot})
        check("root: 引数が無ければ PH_TARGET_ROOT を基準にする", rc == 0)
        rc, o = run(pl, extra=["--root", tmp], env_extra={"PH_TARGET_ROOT": envroot})
        check("root: --root は PH_TARGET_ROOT より優先", rc == 1 and "out-file-outside" in rules(o))

        pl = _base_plan()
        pl["workers"] = []
        rc, o = run(pl)
        check("exit 2: workers が 0 体（走査 0 は正常系にしない）", rc == 2 and "0 体" in o)
        rc, o = run(None, raw="{not json")
        check("exit 2: JSON でない", rc == 2)
        rc, o = run(None, raw="[1, 2]")
        check("exit 2: 最上位がオブジェクトでない", rc == 2)

        # 再現: 入力の誤りが traceback の exit 1（＝違反あり）になっていた
        rc, out, err = run(None, raw="[" * 200000 + "]" * 200000, extra=["--root", tmp, "--json"], split=True)
        try:
            j = json.loads(out)
        except ValueError:
            j = {}
        check("exit 2: 入れ子が深すぎる JSON（--json でも JSON を 1 行返す）",
              rc == 2 and j.get("result") == "error" and "Traceback" not in err)
        pl = _base_plan(2)
        pl["workers"][0]["out_file"] = pl["workers"][1]["out_file"] = "research/q1/\ud800.md"
        rc, out, err = run(None, raw=json.dumps(pl), extra=["--root", tmp, "--json"], split=True)
        try:
            j = json.loads(out)
        except ValueError:
            j = {}
        check("exit 2: 対になっていないサロゲート（--json でも JSON を返す）",
              rc == 2 and j.get("result") == "error" and "Traceback" not in err)
        rc, o = run(None, raw="\ufeff" + json.dumps(_base_plan(), ensure_ascii=False))
        check("pass: UTF-8 の BOM 付きファイルも読む", rc == 0)
        rc, o = run(_base_plan(), env_extra={"PYTHONIOENCODING": "ascii"})
        check("pass: stdout が UTF-8 でなくても落ちない", rc == 0 and "Traceback" not in o)

        # SKILL.md 手順 2 と同じ経路（--root なし・git の最上位を基準）
        repo = os.path.join(tmp, "repo")
        sub = os.path.join(repo, "sub")
        os.makedirs(sub)
        has_git = shutil.which("git") is not None and subprocess.run(
            ["git", "init", "-q", repo], capture_output=True, timeout=30).returncode == 0
        rc, out, err = run(_base_plan(), extra=["--json"], cwd=sub, split=True)
        try:
            j = json.loads(out)
        except ValueError:
            j = {}
        want = ("git", os.path.realpath(repo)) if has_git else ("cwd", os.path.realpath(sub))
        check("root: --root なしは git の最上位（無ければ cwd）を基準に合格（%s）" % want[0],
              rc == 0 and j.get("root_from") == want[0] and os.path.realpath(j.get("root", "")) == want[1])
        pr = subprocess.run([sys.executable, me, "--plan", os.path.join(tmp, "nope.json")],
                            capture_output=True, text=True, timeout=30)
        check("exit 2: 計画ファイルが無い", pr.returncode == 2)
        pr = subprocess.run([sys.executable, me], capture_output=True, text=True, timeout=30)
        check("exit 2: --plan が無い", pr.returncode == 2)
    finally:
        shutil.rmtree(tmp, ignore_errors=True)

    for name, ok in cases:
        print("  %s %s" % ("✅" if ok else "❌", name))
    passed = sum(1 for _, ok in cases if ok)
    print("%s brief-check self-test: %d/%d passed" % ("✅" if passed == len(cases) else "❌", passed, len(cases)))
    return 0 if passed == len(cases) else 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
