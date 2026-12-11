#!/usr/bin/env python3
"""ci-cost-check.py — GitHub Actions の workflow に「無駄に runner を起こす形」が無いかを見る（読み取りのみ）。

なぜ要るか（開発標準 §19-5・2026-11-10）:
  CI の費用を上位プランの無料分の範囲に収めると決めたが、同じ PR の古い実行が走り続ける・止まらない job が
  上限まで回る・docs だけの変更で macOS（Linux の約 10 倍の単価）が起きる・push と pull_request で同じ commit を
  2 回回す、という形は workflow を書いた時点で入り、書いた人は気づかない。「気をつける」では止まらないので、
  workflow の形を機械で落とす。

見るもの（§19-5 の番号）:
  R1 concurrency が無い（workflow にも全 job にも無い）。pull_request で動くのに cancel-in-progress が無い・false も落とす
  R2 timeout-minutes が無い job（`uses:` で別の workflow を呼ぶ job は対象外。そちらに書く）
  R4 macOS の job が、paths の絞りも job の if（変更の判定 `needs.` か `github.event_name`）も無く pull_request / push で動く
  R6 push が branches / tags の絞り無しで、pull_request と併存している（同じ commit を 2 回回す）
  R7 1 時間より細かい cron（分の欄が 2 つ以上の値を取る）

  R3（変わった所だけ回す）・R5（キャッシュ）・R8（検査を外さない）は文字列の形では決まらないのでレビューで見る。

例外:
  workflow の中のコメント `# ci-cost-ok: <理由>` を、違反の行（またはその直前の行）に書くと通す。
  `# ci-cost-ok: R2 <理由>` のように番号を書けばその番号だけに効く。理由が空なら、それ自体を違反として落とす。
  違反の行: R1 は `on:` の行・R2 / R4 は job の名前の行・R6 は `push:` の行（無ければ `on:`）・R7 は cron の行。

exit: 0 = 違反なし / 1 = 違反あり / 2 = 測れない（workflow が 0 本・読めない）

usage:
  ci-cost-check.py [--repo <path>] [--json]     # <path>/.github/workflows/*.yml と *.yaml を読む
  ci-cost-check.py --self-test
"""

import argparse
import glob
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile

EXC_RE = re.compile(r"#\s*ci-cost-ok:(.*)$")
RULE_IDS_RE = re.compile(r"^\s*((?:R\d+[,\s]*)+)(.*)$")


# ---------------------------------------------------------------------------
# 小さな YAML の読み手（workflow に出る形だけ: block の mapping / list・flow の [] {}・block scalar）
# 標準ライブラリだけで動かす（配る先に PyYAML があるとは限らない）。各キーの行番号を持つ。
# ---------------------------------------------------------------------------
class Map(dict):
    def __init__(self):
        super().__init__()
        self.lines = {}


class Seq(list):
    def __init__(self):
        super().__init__()
        self.lines = []


def strip_comment(s):
    q = None
    for i, ch in enumerate(s):
        if q:
            if ch == q:
                q = None
        elif ch in "'\"":
            if i == 0 or s[i - 1] in " \t[{,:":
                q = ch
        elif ch == "#" and (i == 0 or s[i - 1] in " \t"):
            return s[:i].rstrip()
    return s.rstrip()


def unquote(s):
    s = s.strip()
    if len(s) >= 2 and s[0] == s[-1] and s[0] in "'\"":
        return s[1:-1]
    return s


def parse_flow(s):
    s = s.strip()
    if not s or s[0] not in "[{":
        return unquote(s)
    pos = [0]

    def ws():
        while pos[0] < len(s) and s[pos[0]] in " \t":
            pos[0] += 1

    def scalar(stops):
        ws()
        if pos[0] < len(s) and s[pos[0]] in "'\"":
            q = s[pos[0]]
            j = s.index(q, pos[0] + 1)
            v = s[pos[0] + 1:j]
            pos[0] = j + 1
            return v
        j = pos[0]
        depth = 0
        while j < len(s):
            c = s[j]
            if c == "$" and s[j:j + 3] == "${{":
                depth += 1
            elif c == "}" and depth and s[j:j + 2] == "}}":
                depth -= 1
                j += 2
                continue
            if not depth and (c in stops or (c == ":" and ":" in stops and j + 1 < len(s) and s[j + 1] in " ")):
                break
            j += 1
        v = s[pos[0]:j].strip()
        pos[0] = j
        return v

    def value(stops):
        ws()
        if pos[0] < len(s) and s[pos[0]] == "[":
            pos[0] += 1
            out = Seq()
            while True:
                ws()
                if s[pos[0]] == "]":
                    pos[0] += 1
                    return out
                out.append(value(",]"))
                out.lines.append(0)
                ws()
                if s[pos[0]] == ",":
                    pos[0] += 1
        if pos[0] < len(s) and s[pos[0]] == "{":
            pos[0] += 1
            out = Map()
            while True:
                ws()
                if s[pos[0]] == "}":
                    pos[0] += 1
                    return out
                k = scalar(":,}")
                ws()
                v = ""
                if s[pos[0]] == ":":
                    pos[0] += 1
                    v = value(",}")
                out[k] = v
                out.lines[k] = 0
                ws()
                if s[pos[0]] == ",":
                    pos[0] += 1
        return scalar(stops)

    try:
        return value("")
    except (IndexError, ValueError):
        return s


def _depth(s):
    """flow の括弧の開きの数（引用の中は数えない）。"""
    d, q = 0, None
    for ch in s:
        if q:
            if ch == q:
                q = None
        elif ch in "'\"":
            q = ch
        elif ch in "[{":
            d += 1
        elif ch in "]}":
            d -= 1
    return d


def split_key(content):
    """'key: value' → (key, value)。キーでなければ None。"""
    if content.startswith(("'", '"')):
        q = content[0]
        j = content.find(q, 1)
        if j > 0 and content[j + 1:j + 2] == ":" and (j + 2 == len(content) or content[j + 2] == " "):
            return content[1:j], content[j + 2:].strip()
        return None
    m = re.match(r"^([^\s:\[\]{},#][^:]*?):(?:\s+(.*))?$", content)
    if not m or content.startswith("${{"):
        return None
    return m.group(1).strip(), (m.group(2) or "").strip()


def load(text):
    raw = text.splitlines()
    lines = []  # [lineno(1 始まり), indent, content]
    i = 0
    while i < len(raw):
        r = raw[i]
        if r.strip() and not r.lstrip().startswith("#") and r.strip() != "---":
            c = strip_comment(r)
            if c.strip():
                lines.append([i + 1, len(r) - len(r.lstrip(" ")), c.strip()])
        i += 1
    rawmap = {ln: raw[ln - 1] for ln in range(1, len(raw) + 1)}
    pos = [0]

    def block_scalar(parent_indent, after_ln):
        # block scalar は生の行で読む（コメント記号も本文）。次の「親以下の字下げの行」まで飛ばす。
        while pos[0] < len(lines) and lines[pos[0]][1] <= parent_indent and lines[pos[0]][0] <= after_ln:
            pos[0] += 1
        start = pos[0]
        while pos[0] < len(lines) and lines[pos[0]][1] > parent_indent:
            pos[0] += 1
        body = [rawmap[lines[k][0]] for k in range(start, pos[0])]
        return "\n".join(body)

    def parse_value(v, indent, ln):
        if re.match(r"^[|>][-+0-9]*$", v):
            pos[0] += 1
            return block_scalar(indent, ln)
        pos[0] += 1
        if not v and pos[0] < len(lines) and lines[pos[0]][1] > indent and lines[pos[0]][2][:1] in "[{":
            # 次の行から始まる flow（`paths:` の下に `[` …）
            v = lines[pos[0]][2]
            pos[0] += 1
        if v:
            # 複数行にまたがる flow は括弧が閉じるまでつなぐ
            if v[:1] in "[{":
                while _depth(v) > 0 and pos[0] < len(lines) and lines[pos[0]][1] > indent:
                    v += " " + lines[pos[0]][2]
                    pos[0] += 1
            # plain scalar の続きの行（より深い字下げ）は値の一部として飛ばす
            val = parse_flow(v)
            while pos[0] < len(lines) and lines[pos[0]][1] > indent:
                pos[0] += 1
            return val
        if pos[0] < len(lines):
            nln, nind, nc = lines[pos[0]]
            if nind > indent or (nind == indent and (nc == "-" or nc.startswith("- "))):
                return parse_block(nind)
        return ""

    def parse_block(indent):
        if pos[0] >= len(lines):
            return ""
        first = lines[pos[0]][2]
        if first == "-" or first.startswith("- "):
            out = Seq()
            while pos[0] < len(lines) and lines[pos[0]][1] == indent and (
                    lines[pos[0]][2] == "-" or lines[pos[0]][2].startswith("- ")):
                ln, ind, c = lines[pos[0]]
                rest = c[1:].lstrip()
                out.lines.append(ln)
                if not rest:
                    pos[0] += 1
                    if pos[0] < len(lines) and lines[pos[0]][1] > indent:
                        out.append(parse_block(lines[pos[0]][1]))
                    else:
                        out.append("")
                    continue
                if split_key(rest) and not rest.startswith(("[", "{")):
                    # "- key: v" は、その位置から始まる mapping として読む
                    lines[pos[0]] = [ln, ind + (len(c) - len(rest)), rest]
                    out.append(parse_block(lines[pos[0]][1]))
                    continue
                out.append(parse_value(rest, indent, ln))
            return out
        out = Map()
        while pos[0] < len(lines) and lines[pos[0]][1] == indent:
            ln, ind, c = lines[pos[0]]
            if c == "-" or c.startswith("- "):
                break
            kv = split_key(c)
            if kv is None:
                pos[0] += 1
                continue
            k, v = kv
            out.lines[k] = ln
            out[k] = parse_value(v, indent, ln)
        return out

    if not lines:
        return Map()
    doc = parse_block(lines[0][1])
    # 読み残し（字下げが崩れた行）があれば読めなかったと言う
    if pos[0] != len(lines):
        raise ValueError(f"{lines[pos[0]][0]} 行目から先を読めない（字下げの形が想定外）")
    return doc


# ---------------------------------------------------------------------------
# 判定
# ---------------------------------------------------------------------------
def triggers(doc):
    """on: を {イベント名: 中身} にそろえる。"""
    on = doc.get("on", doc.get(True, ""))
    if isinstance(on, str):
        return {on: ""} if on else {}
    if isinstance(on, list):
        return {str(x): "" for x in on}
    if isinstance(on, dict):
        return dict(on)
    return {}


def has_paths(ev):
    return isinstance(ev, dict) and ("paths" in ev or "paths-ignore" in ev)


def cron_minute_values(expr):
    parts = expr.split()
    if not parts:
        return 0
    m = parts[0]
    if m == "*" or "/" in m or "-" in m:
        return 2
    return len(m.split(","))


def as_text(v):
    if isinstance(v, (dict, list)):
        return json.dumps(v, ensure_ascii=False)
    return str(v)


def check_workflow(path):
    with open(path, encoding="utf-8") as fh:
        text = fh.read()
    raw = text.splitlines()
    doc = load(text)
    if not isinstance(doc, dict):
        raise ValueError("先頭が mapping でない")
    on_ln = doc.lines.get("on", 1)
    ev = triggers(doc)
    pr = any(k in ev for k in ("pull_request", "pull_request_target"))
    push = "push" in ev
    jobs = doc.get("jobs") if isinstance(doc.get("jobs"), dict) else Map()
    v = []  # (rule, line, message)

    # R1
    wf_conc = doc.get("concurrency")
    job_concs = [j.get("concurrency") for j in jobs.values() if isinstance(j, dict)]
    if not wf_conc and not (job_concs and all(job_concs)):
        v.append(("R1", on_ln, "concurrency が無い（同じブランチ・PR の古い実行が走り続ける）"))
    elif pr:
        concs = [wf_conc] if wf_conc else job_concs
        for c in concs:
            cip = c.get("cancel-in-progress", "") if isinstance(c, dict) else ""
            if str(cip).strip().lower() in ("", "false"):
                v.append(("R1", on_ln, "pull_request で動くのに cancel-in-progress が無い・false（PR の古い実行を止めない）"))
                break

    # R2 / R4
    for name, job in jobs.items():
        if not isinstance(job, dict):
            continue
        ln = jobs.lines.get(name, 1)
        if "uses" not in job and "timeout-minutes" not in job:
            v.append(("R2", ln, f"job `{name}` に timeout-minutes が無い（止まらない job が上限の 6 時間まで回る）"))
        ro = as_text(job.get("runs-on", "")).lower()
        if "macos" in ro and (pr or push):
            cond = as_text(job.get("if", ""))
            gated = "needs." in cond or "github.event_name" in cond
            unfiltered = [e for e in ("pull_request", "pull_request_target", "push") if e in ev and not has_paths(ev[e])]
            if unfiltered and not gated:
                v.append(("R4", ln, f"macOS の job `{name}` が {'/'.join(unfiltered)} で絞り無しに動く（paths か変更の判定の if を付ける）"))

    # R6
    if push and pr:
        p = ev["push"]
        if not (isinstance(p, dict) and ("branches" in p or "tags" in p)):
            on = doc.get("on")
            pl = on.lines.get("push", on_ln) if isinstance(on, Map) else on_ln
            v.append(("R6", pl or on_ln, "push が branches の絞り無しで pull_request と併存（同じ commit を 2 回回す）"))

    # R7
    sched = ev.get("schedule")
    if isinstance(sched, list):
        for idx, item in enumerate(sched):
            cron = item.get("cron", "") if isinstance(item, dict) else ""
            if cron and cron_minute_values(cron) > 1:
                ln = sched.lines[idx] if isinstance(sched, Seq) and idx < len(sched.lines) else on_ln
                v.append(("R7", ln, f"cron '{cron}' は 1 時間より細かい"))

    # 例外
    out = []
    for rule, ln, msg in v:
        exc = None
        for cand in (ln, ln - 1):
            if 1 <= cand <= len(raw):
                m = EXC_RE.search(raw[cand - 1])
                if m:
                    body = m.group(1).strip()
                    ids = None
                    mm = RULE_IDS_RE.match(body)
                    if mm:
                        ids = set(re.findall(r"R\d+", mm.group(1)))
                        body = mm.group(2).strip()
                    if ids is None or rule in ids:
                        exc = (cand, body)
                        break
        if exc is None:
            out.append({"rule": rule, "line": ln, "msg": msg})
        elif not exc[1]:
            out.append({"rule": rule, "line": exc[0], "msg": f"例外 `# ci-cost-ok:` の理由が空（{msg}）"})
    return out


def check(repo):
    files = sorted(glob.glob(os.path.join(repo, ".github", "workflows", "*.yml"))
                   + glob.glob(os.path.join(repo, ".github", "workflows", "*.yaml")))
    results, unreadable = {}, {}
    for f in files:
        try:
            results[f] = check_workflow(f)
        except (OSError, ValueError, UnicodeDecodeError) as e:
            unreadable[f] = str(e)
    return files, results, unreadable


def main_check(repo, as_json):
    files, results, unreadable = check(repo)
    n_v = sum(len(x) for x in results.values())
    if as_json:
        print(json.dumps({"scanned": len(files), "violations": n_v, "unreadable": unreadable,
                          "results": {os.path.relpath(k, repo): x for k, x in results.items()}}, ensure_ascii=False))
    else:
        for f, vs in results.items():
            for x in vs:
                print(f"  ❌ {os.path.relpath(f, repo)}:{x['line']} {x['rule']} {x['msg']}")
        for f, e in unreadable.items():
            print(f"  ❗ {os.path.relpath(f, repo)} を読めない: {e}")
        print(f"ci-cost: 走査 {len(files)} 本・違反 {n_v} 件・読めない {len(unreadable)} 本")
    if not files:
        print("❗ workflow が 0 本（走査 0 件を正常系にしない）", file=sys.stderr)
        return 2
    if unreadable:
        return 2
    return 1 if n_v else 0


# ---------------------------------------------------------------------------
# self-test（本体を別プロセスで起動して exit code を見る）
# ---------------------------------------------------------------------------
GOOD = """name: ci
on:
  pull_request:
  push:
    branches: [main]
  schedule:
    - cron: '23 1 * * 1'
concurrency:
  group: ${{ github.workflow }}-${{ github.ref }}
  cancel-in-progress: ${{ github.event_name == 'pull_request' }}
jobs:
  test:
    runs-on: ubuntu-latest
    timeout-minutes: 10
    steps:
      - run: |
          echo "# not a comment"
          echo done
  changes:
    runs-on: ubuntu-latest
    timeout-minutes: 5
    outputs: { ios: "${{ steps.f.outputs.ios }}" }
    steps:
      - run: echo
  ios:
    needs: changes
    if: ${{ needs.changes.outputs.ios == 'true' || github.event_name == 'workflow_dispatch' }}
    runs-on: macos-26
    timeout-minutes: 30
    steps:
      - run: swift test
  call:
    uses: ./.github/workflows/other.yml
"""


def self_test():
    me = os.path.abspath(__file__)
    passed = failed = 0

    def run(files):
        d = tempfile.mkdtemp()
        try:
            os.makedirs(os.path.join(d, ".github", "workflows"))
            for name, body in files.items():
                with open(os.path.join(d, ".github", "workflows", name), "w", encoding="utf-8") as fh:
                    fh.write(body)
            p = subprocess.run([sys.executable, me, "--repo", d, "--json"], capture_output=True, text=True)
            try:
                data = json.loads(p.stdout.strip().splitlines()[-1]) if p.stdout.strip() else {}
            except json.JSONDecodeError:
                data = {}
            return p.returncode, data
        finally:
            shutil.rmtree(d, ignore_errors=True)

    def rules_of(data):
        return sorted(x["rule"] for vs in data.get("results", {}).values() for x in vs)

    def expect(name, files, code, rules=None):
        nonlocal passed, failed
        rc, data = run(files)
        got = rules_of(data)
        ok = rc == code and (rules is None or got == sorted(rules)) and (code == 2 or "scanned" in data)
        print(f"  {'✅' if ok else '❌'} {name}（exit {rc}・違反 {got}）")
        if ok:
            passed += 1
        else:
            failed += 1

    # 通す
    expect("pass: 全部そろった workflow", {"ci.yml": GOOD}, 0, [])
    expect("pass: on が文字列の push だけ・job に concurrency", {"a.yml": (
        "on: workflow_dispatch\njobs:\n  a:\n    runs-on: ubuntu-latest\n    timeout-minutes: 3\n"
        "    concurrency: { group: a, cancel-in-progress: false }\n    steps: [{ run: echo }]\n")}, 0, [])
    expect("pass: macOS でも push と pull_request の両方に paths", {"m.yml": GOOD.replace(
        "  pull_request:\n  push:\n    branches: [main]\n",
        "  pull_request:\n    paths: ['ios/**']\n  push:\n    branches: [main]\n    paths: ['ios/**']\n").replace(
        "    if: ${{ needs.changes.outputs.ios == 'true' || github.event_name == 'workflow_dispatch' }}\n", "")}, 0, [])
    # 落とす
    expect("block R1: concurrency が無い", {"ci.yml": GOOD.replace(
        "concurrency:\n  group: ${{ github.workflow }}-${{ github.ref }}\n"
        "  cancel-in-progress: ${{ github.event_name == 'pull_request' }}\n", "")}, 1, ["R1"])
    expect("block R1: PR の無い workflow（push と定期）でも concurrency が無ければ落とす", {"n.yml": (
        "on:\n  push:\n    branches: [main]\n  schedule:\n    - cron: '0 3 * * *'\njobs:\n  a:\n"
        "    runs-on: ubuntu-latest\n    timeout-minutes: 3\n    steps: [{ run: echo }]\n")}, 1, ["R1"])
    expect("block R1: pull_request で cancel-in-progress が false", {"ci.yml": GOOD.replace(
        "cancel-in-progress: ${{ github.event_name == 'pull_request' }}", "cancel-in-progress: false")}, 1, ["R1"])
    expect("block R2: timeout-minutes の無い job", {"ci.yml": GOOD.replace(
        "    runs-on: ubuntu-latest\n    timeout-minutes: 10\n", "    runs-on: ubuntu-latest\n")}, 1, ["R2"])
    expect("block R4: macOS の job に絞りが無い", {"ci.yml": GOOD.replace(
        "    if: ${{ needs.changes.outputs.ios == 'true' || github.event_name == 'workflow_dispatch' }}\n", "")},
        1, ["R4"])
    expect("block R4: if が変更の判定でない（is_template だけ）", {"ci.yml": GOOD.replace(
        "${{ needs.changes.outputs.ios == 'true' || github.event_name == 'workflow_dispatch' }}",
        "${{ !github.event.repository.is_template }}")}, 1, ["R4"])
    expect("block R6: push に branches が無い", {"ci.yml": GOOD.replace(
        "  push:\n    branches: [main]\n", "  push:\n")}, 1, ["R6"])
    expect("block R6: on が [push, pull_request]", {"ci.yml": GOOD.replace(
        "on:\n  pull_request:\n  push:\n    branches: [main]\n  schedule:\n    - cron: '23 1 * * 1'\n",
        "on: [push, pull_request]\n")}, 1, ["R6"])
    expect("block R7: 15 分おきの cron", {"ci.yml": GOOD.replace("'23 1 * * 1'", "'*/15 * * * *'")}, 1, ["R7"])
    # 例外で通る
    expect("例外: 理由つき ci-cost-ok で R7 を通す", {"ci.yml": GOOD.replace(
        "    - cron: '23 1 * * 1'", "    - cron: '*/15 * * * *'  # ci-cost-ok: 外部の締切を 15 分以内に拾う")}, 0, [])
    expect("例外: 直前の行の ci-cost-ok R2 で通す", {"ci.yml": GOOD.replace(
        "  test:\n", "  # ci-cost-ok: R2 job の中の各 step に timeout を持つ\n  test:\n").replace(
        "    runs-on: ubuntu-latest\n    timeout-minutes: 10\n", "    runs-on: ubuntu-latest\n")}, 0, [])
    expect("例外: 番号違いの ci-cost-ok では通らない", {"ci.yml": GOOD.replace(
        "  test:\n", "  # ci-cost-ok: R4 違う番号\n  test:\n").replace(
        "    runs-on: ubuntu-latest\n    timeout-minutes: 10\n", "    runs-on: ubuntu-latest\n")}, 1, ["R2"])
    expect("block: 理由が空の ci-cost-ok は落とす", {"ci.yml": GOOD.replace(
        "    - cron: '23 1 * * 1'", "    - cron: '*/15 * * * *'  # ci-cost-ok:")}, 1, ["R7"])
    # 測れない
    expect("exit 2: workflow が 0 本", {}, 2)

    total = passed + failed
    print(f"self-test: {total} 件のうち 合格 {passed}・不合格 {failed}")
    return 0 if failed == 0 and total > 0 else 1


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--repo", default=".")
    ap.add_argument("--json", action="store_true")
    ap.add_argument("--self-test", action="store_true")
    a = ap.parse_args()
    if a.self_test:
        return self_test()
    if not os.path.isdir(a.repo):
        print(f"❗ {a.repo} が無い", file=sys.stderr)
        return 2
    return main_check(a.repo, a.json)


if __name__ == "__main__":
    sys.exit(main())
