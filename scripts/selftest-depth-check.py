#!/usr/bin/env python3
"""selftest-depth-check.py — ゲートの self-test が「本体」を起動しているかを見る（読み取りのみ）。

なぜ要るか:
  純関数だけを突く self-test は、判定の本体（入力を読み、関数を呼び、exit を返す道筋）を丸ごと消しても
  緑のまま。運営側で、allowlist の照合関数への変異は 5/5 捕捉したのに、本体ループの分岐ごと消しても
  `exit 2` を消しても self-test は 26/26 緑だった。「判定ロジックが正しい」と「そのロジックが呼ばれている」
  は別なので、自分自身を子プロセスで起動する通しのケースを最低 1 本置く。

判定:
  python（scripts/*.py と scripts/*.py のうち --self-test を持つもの・_ で始まる部品は除く）
    … self-test が subprocess で**自分自身**（__file__・sys.argv[0]・__file__ から作った変数）を起動している
  hook（core/hooks/*.sh・_ で始まる部品は除く）
    … scripts/test-*.sh が名前で起動している（probe <名前> など）か、hook 自身の self-test が
      "$0"・$_self・BASH_SOURCE で自分を起動している

既に未カバーのものは baseline（scripts/selftest-depth-baseline.json）で許す ratchet。
**baseline に無い未カバーは exit 1**。baseline から外れた（直った）ものは ⚠ で出し、行を消すよう促す。

exit: 0 = 新しい未カバー 0 / 1 = baseline に無い未カバーあり / 2 = 走査が成立しない（分母 0・baseline が読めない）

usage:
  selftest-depth-check.py [--repo <path>] [--report] [--json]
  selftest-depth-check.py --self-test
"""

import argparse
import json
import os
import re
import subprocess
import sys
import tempfile

BASELINE_REL = "scripts/selftest-depth-baseline.json"
SUBPROC = re.compile(r"subprocess\.(?:run|check_output|check_call|call|Popen)\(()")
SELF_VAR = re.compile(r"^\s*(\w+)\s*=\s*[^\n]*__file__", re.M)
HOOK_SELF = re.compile(r'"\$0"|\$_self\b|\$\{?BASH_SOURCE')


def _read(p):
    try:
        with open(p, encoding="utf-8", errors="ignore") as fh:
            return fh.read()
    except OSError:
        return ""


def launches_self(src):
    """純関数。self-test の中で subprocess に自分自身を渡しているか。"""
    names = {"__file__", "sys.argv[0]"} | {m.group(1) for m in SELF_VAR.finditer(src)}
    for m in SUBPROC.finditer(src):
        # 呼び出しの括弧が閉じるところまでを引数とみなす（後ろの行の __file__ を拾わない）
        depth, end = 1, m.end(0) - len(m.group(1))
        start = end
        while end < len(src) and depth:
            depth += {"(": 1, ")": -1}.get(src[end], 0)
            end += 1
        args = src[start:end]
        if any(re.search(r"(?<![\w.])" + re.escape(n) + r"(?!\w)", args) for n in names):
            return True
    return False


def python_targets(root):
    out = []
    for d, rel in ((os.path.join(root, "scripts", "engines"), "scripts/"), (os.path.join(root, "scripts"), "scripts/")):
        if not os.path.isdir(d):
            continue
        for n in sorted(os.listdir(d)):
            p = os.path.join(d, n)
            if n.endswith(".py") and not n.startswith("_") and os.path.isfile(p) and "--self-test" in _read(p):
                out.append(rel + n)
    return out


def hook_targets(root):
    d = os.path.join(root, "core", "hooks")
    if not os.path.isdir(d):
        return []
    return [f"core/hooks/{n}" for n in sorted(os.listdir(d)) if n.endswith(".sh") and not n.startswith("_")]


def uncovered(root):
    py = [(p, "self-test が自分自身を子プロセスで起動していない（純関数だけ）")
          for p in python_targets(root) if p != "scripts/" + os.path.basename(__file__)
          and not launches_self(_read(os.path.join(root, p)))]
    tests = "\n".join(_read(os.path.join(root, "scripts", n)) for n in
                      (sorted(os.listdir(os.path.join(root, "scripts"))) if os.path.isdir(os.path.join(root, "scripts")) else [])
                      if n.startswith("test-") and n.endswith(".sh"))
    hk = []
    for p in hook_targets(root):
        name = os.path.basename(p)
        body = _read(os.path.join(root, p))
        if re.search(r"(?<![\w-])" + re.escape(name) + r"\b", tests):
            continue
        if "--self-test" in body and HOOK_SELF.search(body):
            continue
        hk.append((p, "試験のスクリプトからも自分の self-test からも起動されていない"))
    return py, hk


def check(root):
    pys, hooks = python_targets(root), hook_targets(root)
    if not pys and not hooks:
        return 2, [f"❗ 走査対象が 0 件: {root}"], {}
    bp = os.path.join(root, BASELINE_REL)
    try:
        base = json.loads(_read(bp)) if os.path.exists(bp) else None
    except ValueError:
        base = None
    if base is None:
        return 2, [f"❓ baseline が無いか読めない（0 件ではない）: {BASELINE_REL}"], {}
    allowed = set(base.get("python", [])) | set(base.get("hooks", []))
    py, hk = uncovered(root)
    cur = {p for p, _ in py + hk}
    new = sorted(cur - allowed)
    fixed = sorted(allowed - cur)
    lines = [f"# selftest-depth-check — python {len(pys)} 本 / hook {len(hooks)} 本 / 未カバー {len(cur)}"
             f"（baseline {len(allowed)}・新しい未カバー {len(new)}）"]
    for p in new:
        why = dict(py + hk)[p]
        lines.append(f"  ❌ {p} — {why}")
    for p in fixed:
        lines.append(f"  ⚠ {p} — baseline に在るが直った（または消えた）。{BASELINE_REL} から行を消す")
    if new:
        lines.append("  → self-test に、自分自身を子プロセスで起動して exit を確かめるケースを 1 本足す"
                     "（例: subprocess.run([sys.executable, os.path.abspath(__file__), ...])）。"
                     f"今は直せないなら理由を書いて {BASELINE_REL} に足す PR を出す（baseline は減らす方向にだけ動かす）")
    return (1 if new else 0), lines, {"uncovered": sorted(cur), "new": new, "fixed": fixed}


def self_test():
    ok = True

    def expect(name, cond):
        nonlocal ok
        print(("✅ " if cond else "❌ ") + name)
        ok = ok and cond

    expect("__file__ を subprocess に渡せば本体を起動している",
           launches_self("subprocess.run([sys.executable, os.path.abspath(__file__), '--x'])"))
    expect("__file__ から作った変数を渡しても数える",
           launches_self("me = os.path.abspath(__file__)\nr = subprocess.run([sys.executable, me] + args)"))
    expect("別のコマンドを起動するだけなら数えない",
           not launches_self("subprocess.run(['git', 'status'])\nX = __file__"))
    expect("純関数だけなら数えない", not launches_self("def f():\n    assert g(1) == 2\n"))

    def make(files):
        d = tempfile.mkdtemp()
        for p, body in files.items():
            os.makedirs(os.path.dirname(os.path.join(d, p)), exist_ok=True)
            with open(os.path.join(d, p), "w", encoding="utf-8") as fh:
                fh.write(body)
        return d

    def launch(repo):
        return subprocess.run([sys.executable, os.path.abspath(__file__), "--repo", repo], capture_output=True, text=True)

    deep = "# --self-test\nimport subprocess,sys\nsubprocess.run([sys.executable, __file__, '--x'])\n"
    shallow = "# --self-test\ndef f():\n    return 1\n"
    files = {"scripts/a.py": deep, "scripts/b.py": shallow,
             "core/hooks/h1.sh": "#!/bin/sh\n", "core/hooks/h2.sh": '#!/bin/sh\n# --self-test\nbash "$0" < x\n',
             "scripts/test-plugin-hooks.sh": "probe h1.sh '{}'\n"}
    r = launch(make({**files, BASELINE_REL: json.dumps({"python": [], "hooks": []})}))
    expect("baseline に無い純関数だけの self-test は exit 1（本体を起動して確かめる）",
           r.returncode == 1 and "scripts/b.py" in r.stdout and "engines/a.py" not in r.stdout)
    expect("試験スクリプトが起動する hook・自分を起動する hook は未カバーに入れない", "core/hooks/h" not in r.stdout)
    r = launch(make({**files, BASELINE_REL: json.dumps({"python": ["scripts/b.py"], "hooks": []})}))
    expect("案内どおり理由を書いて baseline に足せば exit 0", r.returncode == 0)
    r = launch(make({**files, "scripts/b.py": deep,
                     BASELINE_REL: json.dumps({"python": ["scripts/b.py"], "hooks": []})}))
    expect("案内どおり本体を起動するケースを足せば exit 0 で、古い baseline を ⚠ で出す",
           r.returncode == 0 and "直った" in r.stdout)
    expect("baseline が無ければ exit 2（0 件と書かない）", launch(make(files)).returncode == 2)
    expect("走査対象 0 件は exit 2", launch(make({"README.md": ""})).returncode == 2)
    print("self-test:", "OK" if ok else "NG")
    return 0 if ok else 1


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--repo", default=os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "..")))
    ap.add_argument("--report", action="store_true", help="未カバーを全部（baseline の分も）出す")
    ap.add_argument("--json", action="store_true")
    ap.add_argument("--self-test", action="store_true")
    a = ap.parse_args()
    if a.self_test:
        return self_test()
    if a.report:
        py, hk = uncovered(a.repo)
        for p, why in py + hk:
            print(f"  {p:50s} {why}")
        print(f"未カバー {len(py) + len(hk)} 本（python {len(python_targets(a.repo))}・hook {len(hook_targets(a.repo))} のうち）")
        return 0
    rc, lines, data = check(a.repo)
    print(json.dumps({"exit": rc, **data}, ensure_ascii=False) if a.json else "\n".join(lines))
    return rc


if __name__ == "__main__":
    sys.exit(main())
