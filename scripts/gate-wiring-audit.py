#!/usr/bin/env python3
"""gate-wiring-audit.py — 「作ったのに、どこからも呼ばれていないゲート」を数える（読み取りのみ）。

なぜ要るか:
  --self-test が緑でも、hook・CI・git の hook のどこからも呼ばれていなければ、そのゲートが守る件数は 0。
  運営側で、空虚な commit を止める検査が self-test 13/13 緑のまま 2 か月どこからも呼ばれていなかった。
  self-test は「判定ロジックが正しいか」しか見ず、「呼ばれているか」は誰も見ていなかった。
  また、検査と記録が別のファイルにあり、記録側だけが所在を cwd（git rev-parse --show-toplevel）で
  解決していたため、worktree から叩くと記録だけが黙って死に、案内した直し方でも通らなかった。

何を数えるか（分母）:
  scripts/*.py|*.sh（_ で始まる部品は除く）・scripts/*-{check,gate,guard,audit,lint,verify}.py|sh・
  core/hooks/*.sh（_ で始まる部品は除く）。

「配線済み」（必ず走る場所から呼ばれている）:
  .github/workflows/* の行（ただし --self-test を含む行は数えない。self-test の実走は配線ではない）・
  core/hooks/hooks.json・.githooks/・templates/ と core/packaging/consumer/ の中身（consumer で走る）。
  配線済みのスクリプトから呼ばれるものも配線済み（推移的に 4 段まで）。
「skill のみ」: skills/・core/agents/ からだけ呼ばれる（モデルが選んだ時だけ走る。必ずではない）。
「未配線」: どこからも呼ばれていない。

除外は scripts/gate-wiring-allowlist.json に**理由つき**で書く（理由の無い除外は exit 2）。
除外したのに配線済みになったものは「古い除外」として ⚠ で出す（検知器を黙らせたままにしない）。

cwd 依存（advisory・exit に影響しない）:
  core/hooks/*.sh のうち、所在を `git rev-parse --show-toplevel` で解き、CLAUDE_PROJECT_DIR を一度も見ないもの。

exit: 0 = 未配線 0（除外を除く） / 1 = 未配線あり / 2 = 走査が成立しない（分母 0・除外の理由欠け）

usage:
  gate-wiring-audit.py [--repo <path>] [--json]
  gate-wiring-audit.py --self-test
"""

import argparse
import json
import os
import re
import subprocess
import sys
import tempfile

GATE_NAME = re.compile(r"-(check|gate|guard|audit|lint|verify)\.(py|sh)$")
ALLOWLIST_REL = "scripts/gate-wiring-allowlist.json"
WIRING_DIRS = (".githooks", "templates", "core/packaging/consumer")
WIRING_FILES = ("core/hooks/hooks.json",)
ONDEMAND_DIRS = ("core/skills", "core/agents")


def _read(path):
    try:
        with open(path, encoding="utf-8", errors="ignore") as fh:
            return fh.read()
    except OSError:
        return ""


def _walk_text(root, rel_dirs):
    parts = []
    for d in rel_dirs:
        base = os.path.join(root, d)
        for cur, dirs, names in os.walk(base):
            dirs[:] = [x for x in dirs if x not in ("node_modules", ".git")]
            for n in names:
                parts.append(_read(os.path.join(cur, n)))
    return "\n".join(parts)


def workflow_text(root):
    """workflow の行のうち、--self-test を含まない行だけ（self-test の実走は配線と数えない）。"""
    base = os.path.join(root, ".github", "workflows")
    keep = []
    if os.path.isdir(base):
        for n in sorted(os.listdir(base)):
            for line in _read(os.path.join(base, n)).splitlines():
                if "--self-test" not in line:
                    keep.append(line)
    return "\n".join(keep)


def gates_of(root):
    out = {}
    eng = os.path.join(root, "scripts", "engines")
    if os.path.isdir(eng):
        for n in sorted(os.listdir(eng)):
            if n.startswith("_") or not n.endswith((".py", ".sh")) or n == os.path.basename(__file__):
                continue
            out[n] = f"scripts/{n}"
    scr = os.path.join(root, "scripts")
    if os.path.isdir(scr):
        for n in sorted(os.listdir(scr)):
            if os.path.isfile(os.path.join(scr, n)) and GATE_NAME.search(n):
                out.setdefault(n, f"scripts/{n}")
    hk = os.path.join(root, "core", "hooks")
    if os.path.isdir(hk):
        for n in sorted(os.listdir(hk)):
            if n.endswith(".sh") and not n.startswith("_"):
                out.setdefault(n, f"core/hooks/{n}")
    return out


def resolve_transitive(script_texts, wiring_text, max_hops=4):
    """配線済みのスクリプトから呼ばれるものを配線済みに畳む。未配線のものから呼ばれても配線済みにしない。"""
    reached = {n for n in script_texts if n in wiring_text}
    for _ in range(max_hops):
        added = {n for n in script_texts if n not in reached
                 and any(n in script_texts[r] for r in reached if r != n)}
        if not added:
            break
        reached |= added
    return reached


def evaluate(gates, reached, ondemand_text, allowlist):
    """純関数。gates=名前の並び / reached=配線済みの名前の集合 / allowlist={名前: 理由}。"""
    rows = []
    for g in sorted(gates):
        wired = g in reached
        if g in allowlist:
            rows.append({"gate": g, "verdict": "ALLOWED", "reason": allowlist[g], "stale": wired})
        elif wired:
            rows.append({"gate": g, "verdict": "WIRED", "reason": ""})
        elif g in ondemand_text:
            rows.append({"gate": g, "verdict": "SKILL_ONLY", "reason": "skill / agent からのみ（必要時に走る）"})
        else:
            rows.append({"gate": g, "verdict": "UNWIRED", "reason": "必ず走る場所からも skill からも呼ばれていない"})
    return rows


def cwd_resolved_hooks(root):
    """所在を show-toplevel で解き、CLAUDE_PROJECT_DIR を一度も見ない hook（advisory）。"""
    out = []
    hk = os.path.join(root, "core", "hooks")
    if os.path.isdir(hk):
        for n in sorted(os.listdir(hk)):
            if not n.endswith(".sh") or n.startswith("_"):
                continue
            t = _read(os.path.join(hk, n))
            if "show-toplevel" in t and "CLAUDE_PROJECT_DIR" not in t:
                out.append(n)
    return out


def load_allowlist(root):
    p = os.path.join(root, ALLOWLIST_REL)
    if not os.path.exists(p):
        return {}, []
    data = json.loads(_read(p) or "{}")
    allow, bad = {}, []
    for e in data.get("allowed", []):
        if not str(e.get("reason", "")).strip():
            bad.append(e.get("gate", "?"))
        else:
            allow[e["gate"]] = e["reason"]
    return allow, bad


def audit(root):
    gates = gates_of(root)
    if not gates:
        return 2, [f"❗ 走査対象が 0 件: {root}（scripts/engines・core/hooks が無い）"], []
    allow, bad = load_allowlist(root)
    if bad:
        return 2, [f"❗ 理由の無い除外がある: {', '.join(bad)}（{ALLOWLIST_REL}）"], []
    script_texts = {n: _read(os.path.join(root, p)) for n, p in gates.items()}
    for n in os.listdir(os.path.join(root, "scripts")) if os.path.isdir(os.path.join(root, "scripts")) else []:
        p = os.path.join(root, "scripts", n)
        if os.path.isfile(p) and n.endswith((".sh", ".py")):
            script_texts.setdefault(n, _read(p))
    wiring = workflow_text(root) + "\n" + _walk_text(root, WIRING_DIRS) + "\n" + \
        "\n".join(_read(os.path.join(root, f)) for f in WIRING_FILES)
    reached = resolve_transitive(script_texts, wiring)
    rows = evaluate(list(gates), reached, _walk_text(root, ONDEMAND_DIRS), allow)
    count = {k: sum(r["verdict"] == k for r in rows) for k in ("WIRED", "SKILL_ONLY", "UNWIRED", "ALLOWED")}
    lines = [f"# gate-wiring-audit — 走査 {len(rows)} 本 / 必ず走る {count['WIRED']} / skill のみ {count['SKILL_ONLY']}"
             f" / 未配線 {count['UNWIRED']} / 除外 {count['ALLOWED']}"]
    for r in rows:
        if r["verdict"] == "UNWIRED":
            lines.append(f"  🔴 未配線    {gates[r['gate']]}")
    for r in rows:
        if r["verdict"] == "ALLOWED" and r["stale"]:
            lines.append(f"  ⚠ 古い除外  {gates[r['gate']]} — 配線済みになった。{ALLOWLIST_REL} から外す")
    cwd = cwd_resolved_hooks(root)
    for n in cwd:
        lines.append(f"  ⚠ cwd 依存  core/hooks/{n} — 所在を show-toplevel だけで解いている"
                     "（worktree から叩くと別の場所を見る。CLAUDE_PROJECT_DIR を先に見る）")
    if count["UNWIRED"]:
        lines.append("  → self-test が緑でも、呼ばれていないゲートが守る件数は 0。hooks.json・workflow・"
                     f"consumer の雛形のどれかに配線するか、手で回すだけなら {ALLOWLIST_REL} に理由つきで足す")
    return (1 if count["UNWIRED"] else 0), lines, rows


def self_test():
    ok = True

    def expect(name, cond):
        nonlocal ok
        print(("✅ " if cond else "❌ ") + name)
        ok = ok and cond

    # 純関数
    expect("配線されていれば WIRED", evaluate(["a.py"], {"a.py"}, "", {})[0]["verdict"] == "WIRED")
    expect("どこにも無ければ UNWIRED", evaluate(["a.py"], set(), "", {})[0]["verdict"] == "UNWIRED")
    expect("skill からだけなら SKILL_ONLY", evaluate(["a.py"], set(), "scripts/a.py", {})[0]["verdict"] == "SKILL_ONLY")
    expect("除外は理由つきで ALLOWED・配線済みなら古い除外", evaluate(["a.py"], {"a.py"}, "", {"a.py": "手動"})[0]["stale"])
    expect("推移的: 配線済みから呼ばれれば配線済み",
           "b.sh" in resolve_transitive({"a.sh": "bash b.sh", "b.sh": ""}, "run: bash a.sh"))
    expect("推移的: 未配線から呼ばれても配線済みにしない",
           "b.sh" not in resolve_transitive({"a.sh": "bash b.sh", "b.sh": ""}, "nothing"))

    def make(files):
        d = tempfile.mkdtemp()
        for p, body in files.items():
            os.makedirs(os.path.dirname(os.path.join(d, p)), exist_ok=True)
            with open(os.path.join(d, p), "w", encoding="utf-8") as fh:
                fh.write(body)
        return d

    def launch(repo):
        return subprocess.run([sys.executable, os.path.abspath(__file__), "--repo", repo],
                              capture_output=True, text=True)

    base = {
        "scripts/x-check.py": "--self-test\n",
        "core/hooks/pre-a.sh": 'ROOT="${CLAUDE_PROJECT_DIR:-$(git rev-parse --show-toplevel)}"\n',
        "core/hooks/hooks.json": '{"PreToolUse":[{"command":"core/hooks/pre-a.sh"}]}',
    }
    # block: self-test でしか呼ばれていない（本体を起動して確かめる）
    only_selftest = make({**base, ".github/workflows/ci.yml": "run: python3 scripts/x-check.py --self-test\n"})
    r = launch(only_selftest)
    expect("self-test の実走だけでは配線と数えず exit 1", r.returncode == 1 and "未配線    scripts/x-check.py" in r.stdout)
    # pass: 実際の検査として呼ばれている
    wired = make({**base, ".github/workflows/ci.yml": "run: python3 scripts/x-check.py --repo .\n"})
    r = launch(wired)
    expect("workflow から検査として呼ばれていれば exit 0", r.returncode == 0 and "未配線 0" in r.stdout)
    # 案内した代替手順 1: consumer の雛形に配線する
    via_tpl = make({**base, "templates/app/Makefile": "check:\n\tpython3 .harness/scripts/x-check.py --repo .\n"})
    expect("案内どおり consumer の雛形に配線すれば exit 0", launch(via_tpl).returncode == 0)
    # 案内した代替手順 2: 理由つきで除外する
    via_allow = make({**base, ALLOWLIST_REL: json.dumps({"allowed": [{"gate": "x-check.py", "reason": "手で回す監査"}]})})
    expect("案内どおり理由つきで除外すれば exit 0", launch(via_allow).returncode == 0)
    no_reason = make({**base, ALLOWLIST_REL: json.dumps({"allowed": [{"gate": "x-check.py", "reason": ""}]})})
    expect("理由の無い除外は exit 2", launch(no_reason).returncode == 2)
    expect("走査対象 0 件は exit 2（0 件と混ぜない）", launch(make({"README.md": ""})).returncode == 2)
    cwd = make({**base, "core/hooks/post-log.sh": 'LOG="$(git rev-parse --show-toplevel)/.claude/logs"\n',
                ".github/workflows/ci.yml": "run: python3 scripts/x-check.py --repo .\n"})
    r = launch(cwd)
    expect("所在を cwd だけで解く hook を ⚠ で出す（記録だけ死ぬ型）", "cwd 依存  core/hooks/post-log.sh" in r.stdout)
    expect("CLAUDE_PROJECT_DIR を先に見る hook は出さない", "pre-a.sh — 所在" not in r.stdout)
    print("self-test:", "OK" if ok else "NG")
    return 0 if ok else 1


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--repo", default=os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "..")))
    ap.add_argument("--json", action="store_true")
    ap.add_argument("--self-test", action="store_true")
    a = ap.parse_args()
    if a.self_test:
        return self_test()
    rc, lines, rows = audit(a.repo)
    print(json.dumps({"exit": rc, "rows": rows}, ensure_ascii=False) if a.json else "\n".join(lines))
    return rc


if __name__ == "__main__":
    sys.exit(main())
