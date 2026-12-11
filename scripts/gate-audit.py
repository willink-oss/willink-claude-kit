#!/usr/bin/env python3
"""gate-audit.py — 検知器の検知器: 「作ったのに配線していないゲート」と「守りを消しても緑の self-test」を測る

なぜ在るか（2026-11-10 取り込み A-016・P-039。運営リポにだけ在った器具を汎用にして正本へ移した）:
  - **配線**: 「空虚なコミットメッセージ禁止」の検査器が self-test 13/13 緑のまま、git hook からも CI からも
    一度も呼ばれていなかった（運営リポ 2026-09-04）。self-test は「判定が正しいか」しか見ず、
    「呼ばれているか」は誰も見ていない。配線されていないゲートが守る件数は 0。
  - **self-test の深さ**: 純関数だけを突く self-test は、守りの本体を丸ごと消しても緑になる。
    運営リポの初回実測で、CI から呼ばれる python 57 本中 55 本がそうだった。全部を一度に赤にすると
    誰も merge できないので **ratchet**（基準の一覧に載っているものは許すが、一覧は減らす方向にしか動かさない）。

サブコマンド:
  wiring          --scan の各ディレクトリ直下で、名前が -check / -gate / -guard / -audit / -verify / -lint の
                  script を拾い、実行される場所（git hook・hook・workflow・settings・Makefile 等）から参照されて
                  いるかを照合する。配線済みの script から呼ばれるものも配線済み（推移的に 4 段まで）。
                  WIRED（必ず走る）/ SKILL_ONLY（skill からだけ・必要時だけ走る）/ ALLOWED（理由つきの除外）/
                  UNWIRED（守る件数 0）。--check で UNWIRED が 1 件でもあれば exit 1
  selftest-depth  実行される場所から呼ばれる script（python / sh）と hook について、self-test が**自分自身を
                  起動している**か（python: subprocess で __file__・sys.argv[0]・SELF・me を起動 / sh: "$0"・
                  "${BASH_SOURCE[0]}"・$SELF を起動）、hook は試験の script が "$<変数>/<名前>" で起動しているかを見る。
                  基準の一覧（--baseline）に無い未カバーが 1 件でもあれば exit 1。基準の一覧が無ければ exit 2

設定（--config・既定 <root>/.github/gate-audit.json。無ければ既定値で動く）:
  {"allowlist": [{"gate": "x-check.py", "reason": "手動でだけ回す（理由）"}],
   "selftest_depth_baseline": {"scripts": ["a.py"], "hooks": ["h.sh"]}}
  - allowlist の理由が空の行は**無効**として exit 1（判断の保留を無言にしない）
  - 基準の一覧は減らす方向にしか動かさない。--write-baseline は今の未カバーが既存の一覧の部分集合の時だけ
    書く（増やす書き換えは exit 1 で断る）。一覧から外れたものは印字する

usage:
  gate-audit.py wiring [--root R] [--scan scripts,scripts/engines] [--config F] [--check] [--json]
  gate-audit.py selftest-depth [--root R] [--config F] [--check] [--write-baseline] [--json]
  gate-audit.py --self-test
exit: 0 = 合格 / 1 = 未配線・新しい未カバー・設定の誤り / 2 = 測れない（走査 0 件・基準の一覧が無い・引数の誤り）
出力は必ず分母つき（走査 N 件のうち M 件）。
"""
import argparse
import json
import os
import re
import subprocess
import sys
import tempfile

GATE_NAME = re.compile(r"-(check|gate|guard|audit|verify|lint)\.(py|sh)$")
# 置き場は 2 つの形を両方読む: 正本の形（core/hooks・core/skills）と、配布先 kit の形（直下の hooks・skills）。
# export は本文の "skills/" を "skills/" に書き換えるので、片方だけだと kit で SKILL_ONLY を UNWIRED と誤る
# （2026-11-10 PR #184 の CI で kit 側の self-test が 14/16 に落ちた）。
# 決定論的に実行される場所（ここから呼ばれていれば必ず走る）
WIRING_DIRS = [".githooks", ".husky", ".claude/hooks", "core/hooks", "hooks", ".github/workflows"]
WIRING_FILES = [".claude/settings.json", "Makefile", "package.json", "scripts/verify.sh", "lefthook.yml",
                ".pre-commit-config.yaml"]
# 必要な時だけ呼ばれる場所（モデルが選んだ時だけ走る。advisory であってゲートではない）
ONDEMAND_DIRS = [".claude/skills", "core/skills", "skills"]
HOOK_DIRS = [".claude/hooks", "core/hooks", "hooks"]
DEFAULT_SCAN = ["scripts", "scripts/engines"]

SELF_PY = re.compile(
    r"subprocess\.(?:run|check_output|check_call|call|Popen)\((?:(?!\)\s*$).){0,400}?"
    r"(?:__file__|sys\.argv\[0\]|\bSELF\b|\bme\b)", re.S | re.M)
SELF_SH = re.compile(r"""(?:bash|sh)\s+"?(?:\$0|\$\{BASH_SOURCE\[0\]\}|\$\{?SELF\}?)"?|\$\(\s*"?\$\{?SELF\}?"?""")


def _read(p):
    try:
        with open(p, encoding="utf-8", errors="ignore") as f:
            return f.read()
    except OSError:
        return ""


def _read_dirs(root, dirs):
    parts = []
    for d in dirs:
        p = os.path.join(root, d)
        if not os.path.isdir(p):
            continue
        for base, _ds, fs in os.walk(p):
            for f in fs:
                parts.append(_read(os.path.join(base, f)))
    return "\n".join(parts)


def wiring_text(root):
    return _read_dirs(root, WIRING_DIRS) + "\n" + "\n".join(_read(os.path.join(root, f)) for f in WIRING_FILES)


def _ref(name):
    # 「baseline-check.py」が「ci-baseline-check.py」の部分に当たらないよう、前は名前の外側であることを求める
    return re.compile(r"(?<![\w.-])" + re.escape(name) + r"(?![\w.-])")


def scanned_scripts(root, scan):
    """{名前: 本文}（--scan の各ディレクトリの直下の .py / .sh）"""
    out = {}
    for d in scan:
        p = os.path.join(root, d)
        if not os.path.isdir(p):
            continue
        for f in sorted(os.listdir(p)):
            fp = os.path.join(p, f)
            if os.path.isfile(fp) and f.endswith((".py", ".sh")):
                out[f] = _read(fp)
    return out


def reached(names, wtext, texts, max_hops=4):
    """実行される場所から直接か、配線済みの script から推移的に参照される名前の集合"""
    got = {n for n in names if _ref(n).search(wtext)}
    for _ in range(max_hops):
        add = {n for n in names if n not in got and any(_ref(n).search(texts.get(r, "")) for r in got)}
        if not add:
            break
        got |= add
    return got


def load_config(path):
    if not path or not os.path.isfile(path):
        return {}, []
    try:
        d = json.load(open(path, encoding="utf-8"))
    except ValueError as e:
        return None, ["設定が JSON として読めない: {}".format(e)]
    errs = []
    for e in d.get("allowlist", []) or []:
        if not isinstance(e, dict) or not e.get("gate") or not str(e.get("reason") or "").strip():
            errs.append("allowlist の行に理由が無い（判断の保留を無言にしない）: {}".format(e))
    return d, errs


def evaluate_wiring(gates, wired, ondemand_text, allow):
    rows = []
    for g in sorted(gates):
        if g in allow:
            rows.append({"gate": g, "verdict": "ALLOWED", "reason": allow[g]})
        elif g in wired:
            rows.append({"gate": g, "verdict": "WIRED", "reason": ""})
        elif _ref(g).search(ondemand_text):
            rows.append({"gate": g, "verdict": "SKILL_ONLY", "reason": "skill からだけ呼ばれる（必要時だけ走る）"})
        else:
            rows.append({"gate": g, "verdict": "UNWIRED", "reason": "実行される場所から参照されていない（守る件数 0）"})
    return rows


def run_wiring(o):
    cfg, errs = load_config(o.config)
    if cfg is None:
        return 1, {"errors": errs}, "\n".join("❌ " + e for e in errs)
    allow = {e["gate"]: e["reason"] for e in (cfg.get("allowlist") or []) if isinstance(e, dict) and e.get("reason")}
    texts = scanned_scripts(o.root, o.scan)
    gates = [n for n in texts if GATE_NAME.search(n)]
    wired = reached(list(texts), wiring_text(o.root), texts)
    rows = evaluate_wiring(gates, wired, _read_dirs(o.root, ONDEMAND_DIRS), allow)
    c = {v: sum(1 for r in rows if r["verdict"] == v) for v in ("WIRED", "SKILL_ONLY", "ALLOWED", "UNWIRED")}
    lines = ["# gate-audit wiring — 走査 {} ゲート（{}）/ 必ず走る {} / skill のみ {} / 未配線 {} / 除外 {}".format(
        len(rows), ",".join(o.scan), c["WIRED"], c["SKILL_ONLY"], c["UNWIRED"], c["ALLOWED"])]
    for e in errs:
        lines.append("  ❌ " + e)
    if not rows:
        lines.append("  ❗ 走査したゲートが 0 件（正常系ではない — --scan と命名を確かめる）")
    for r in rows:
        mark = {"WIRED": "✅", "SKILL_ONLY": "🟡", "ALLOWED": "⏭", "UNWIRED": "❌"}[r["verdict"]]
        if r["verdict"] != "WIRED" or o.verbose:
            lines.append("  {} {:<10} {}{}".format(mark, r["verdict"], r["gate"], " — " + r["reason"][:70] if r["reason"] else ""))
    if c["UNWIRED"]:
        lines.append("  → self-test が緑でも守る件数は 0。配線する（git hook / workflow / settings / Makefile）か、"
                     "手動だけでよいなら設定の allowlist に理由つきで足す")
    res = {"rows": rows, "counts": c, "errors": errs}
    if not rows:
        return 2, res, "\n".join(lines)
    rc = 1 if (o.check and (c["UNWIRED"] or errs)) else 0
    return rc, res, "\n".join(lines)


def depth_uncovered(root, scan):
    """(scripts の未カバー [(名前, 理由)], hooks の未カバー [(名前, 理由)], 走査した script 数, hook 数)"""
    texts = scanned_scripts(root, scan)
    wired = reached(list(texts), wiring_text(root), texts)
    sc = []
    for n in sorted(wired):
        s = texts[n]
        if n.startswith("_") or n.startswith("test-"):
            continue  # 共有ライブラリと、試験の script そのもの（入口でも守りでもない）
        if "--self-test" not in s:
            sc.append((n, "self-test が無い"))
        elif not (SELF_PY.search(s) if n.endswith(".py") else SELF_SH.search(s)):
            sc.append((n, "純関数だけ（自分自身を起動していない）"))
    runners = []
    for d in HOOK_DIRS + ["scripts"]:
        p = os.path.join(root, d)
        if os.path.isdir(p):
            runners += [_read(os.path.join(p, f)) for f in os.listdir(p) if f.startswith("test-") and f.endswith(".sh")]
    rtext = "\n".join(runners)
    # 試験の script が `runhook() { bash "$HOOKS/$1"; }` のような helper で起動する形（名前は引数で渡る）
    dyn = re.search(r"\$\{?[A-Za-z_][A-Za-z0-9_]*\}?/\$\{?1\}?", rtext) is not None
    hk, n_hooks = [], 0
    for d in HOOK_DIRS:
        p = os.path.join(root, d)
        if not os.path.isdir(p):
            continue
        for f in sorted(os.listdir(p)):
            if not f.endswith(".sh") or f.startswith("_") or f.startswith("test-"):
                continue
            n_hooks += 1
            body = _read(os.path.join(p, f))
            own = "--self-test" in body and SELF_SH.search(body)
            ext = re.search(r"\$\{?[A-Za-z_][A-Za-z0-9_]*\}?/" + re.escape(f) + r"\b", rtext) or \
                (dyn and re.search(r"(?<![\w.-])" + re.escape(f) + r"(?![\w.-])", rtext))
            if not (own or ext):
                hk.append((f, "試験が hook の実体を起動していない"))
    return sc, hk, len(wired), n_hooks


def run_depth(o):
    cfg, errs = load_config(o.config)
    if cfg is None or errs and o.check:
        return 1, {"errors": errs}, "\n".join("❌ " + e for e in errs)
    sc, hk, n_sc, n_hk = depth_uncovered(o.root, o.scan)
    cur_s, cur_h = {n for n, _ in sc}, {n for n, _ in hk}
    base = (cfg or {}).get("selftest_depth_baseline")
    lines = ["# gate-audit selftest-depth — 実行される script {} 本のうち未カバー {} / hook {} 本のうち未カバー {}".format(
        n_sc, len(cur_s), n_hk, len(cur_h))]
    res = {"scripts": sc, "hooks": hk, "denominator": {"scripts": n_sc, "hooks": n_hk}}
    if n_sc == 0 and n_hk == 0:
        lines.append("  ❗ 走査 0 件（実行される script も hook も見つからない・正常系ではない）")
        return 2, res, "\n".join(lines)
    if o.write_baseline:
        old = None if base is None else (set(base.get("scripts", [])), set(base.get("hooks", [])))
        if old is not None and not (cur_s <= old[0] and cur_h <= old[1]):
            lines.append("  ❌ 基準の一覧は減らす方向にしか書き換えない（増える分: {}）".format(
                ", ".join(sorted((cur_s - old[0]) | (cur_h - old[1])))))
            return 1, res, "\n".join(lines)
        cfg = dict(cfg or {})
        cfg["selftest_depth_baseline"] = {"scripts": sorted(cur_s), "hooks": sorted(cur_h)}
        os.makedirs(os.path.dirname(os.path.abspath(o.config)), exist_ok=True)
        with open(o.config, "w", encoding="utf-8") as f:
            json.dump(cfg, f, ensure_ascii=False, indent=2)
            f.write("\n")
        lines.append("  ✅ 基準の一覧を書いた: {}（script {}・hook {}）".format(o.config, len(cur_s), len(cur_h)))
        return 0, res, "\n".join(lines)
    for n, why in sc + hk:
        lines.append("  · {:<36} {}".format(n, why))
    if base is None:
        lines.append("  ❓ 基準の一覧（{} の selftest_depth_baseline）が無い — 0 件と読まない。"
                     "初回は --write-baseline で今の未カバーを一覧にする".format(o.config))
        return (2 if o.check else 0), res, "\n".join(lines)
    al_s, al_h = set(base.get("scripts", [])), set(base.get("hooks", []))
    new = sorted((cur_s - al_s) | (cur_h - al_h))
    gone = sorted((al_s - cur_s) | (al_h - cur_h))
    res.update(new=new, gone=gone)
    lines.append("  基準の一覧: script {} / hook {}".format(len(al_s), len(al_h)))
    for n in new:
        lines.append("  ❌ {} — self-test が実体を起動していない（基準の一覧に無い）".format(n))
    if new:
        lines.append("  【代替】self-test で自分自身を subprocess で起動し、守りの block と pass を exit code で見る。"
                     "今は直せないなら理由を PR に書き、基準の一覧へ足す（一覧は人が review する）")
    if gone:
        lines.append("  ✅ {} 本が基準の一覧から外れた（--write-baseline で一覧を縮めてよい）: {}".format(len(gone), ", ".join(gone)))
    if not new:
        lines.append("✅ 新しい未カバーなし")
    return (1 if (o.check and new) else 0), res, "\n".join(lines)


# ───────────────────────── self-test ─────────────────────────

def self_test():
    me = os.path.abspath(__file__)
    results = []

    def case(name, ok, detail=""):
        results.append((name, bool(ok), detail))

    def cli(args):
        r = subprocess.run([sys.executable, me] + args, capture_output=True, text=True, check=False)
        return r.returncode, r.stdout + r.stderr

    def w(root, rel, body):
        p = os.path.join(root, rel)
        os.makedirs(os.path.dirname(p), exist_ok=True)
        with open(p, "w", encoding="utf-8") as f:
            f.write(body)

    with tempfile.TemporaryDirectory() as T:
        cfg = os.path.join(T, ".github", "gate-audit.json")
        deep = "import subprocess,sys\n# --self-test\nsubprocess.run([sys.executable, __file__, '--check'])\n"
        w(T, ".github/workflows/ci.yml", "run: python3 scripts/a-check.py --check\nrun: bash scripts/run-all.sh\n")
        w(T, "scripts/a-check.py", deep)
        w(T, "scripts/run-all.sh", "#!/bin/bash\npython3 scripts/c-gate.py\n")
        w(T, "scripts/c-gate.py", "# --self-test\ndef f(): pass\n")       # 推移的に配線済み・純関数だけ
        w(T, "scripts/b-check.py", deep)                                  # どこからも呼ばれない
        w(T, "scripts/ci-b-check.py", deep)                               # 名前の部分一致で b-check を配線済みにしない
        w(T, "skills/x/SKILL.md", "python3 scripts/ci-b-check.py\n")
        w(T, "scripts/e-check.py", deep)                                  # 配布先 kit の形（直下の skills/）からだけ呼ばれる
        w(T, "skills/y/SKILL.md", "python3 scripts/e-check.py\n")
        w(T, "core/hooks/h1.sh", "#!/bin/bash\nexit 0\n")
        w(T, "core/hooks/h2.sh", "#!/bin/bash\nexit 0\n")
        w(T, "scripts/test-hooks.sh", 'echo {} | bash "$HOOKS/h1.sh"\nrunhook() { bash "$HOOKS/$1"; }\nrunhook h3.sh\n')
        w(T, "core/hooks/h3.sh", "#!/bin/bash\nexit 0\n")                # helper の引数で起動される
        base = ["--root", T, "--config", cfg]

        rc, out = cli(["wiring", "--check", "--json"] + base)
        js = json.loads(out.strip().splitlines()[-1])
        v = {r["gate"]: r["verdict"] for r in js["rows"]}
        case("wiring: 呼ばれないゲート → UNWIRED で exit 1", rc == 1 and v.get("b-check.py") == "UNWIRED", out)
        case("wiring: workflow から直接 → WIRED", v.get("a-check.py") == "WIRED", v)
        case("wiring: 配線済みの script から呼ばれる → WIRED（推移的）", v.get("c-gate.py") == "WIRED", v)
        case("wiring: skill からだけ → SKILL_ONLY（WIRED と混ぜない）", v.get("ci-b-check.py") == "SKILL_ONLY", v)
        case("wiring: kit の形（直下の skills/）からだけ → SKILL_ONLY", v.get("e-check.py") == "SKILL_ONLY", v)
        # 代替手順: 案内どおり allowlist に理由つきで足すと通る / 理由が空なら通さない
        w(T, ".github/gate-audit.json", json.dumps({"allowlist": [{"gate": "b-check.py", "reason": ""}]}))
        rc, out = cli(["wiring", "--check"] + base)
        case("wiring: 理由の空の allowlist は無効 → exit 1", rc == 1 and "理由が無い" in out, out)
        w(T, ".github/gate-audit.json", json.dumps({"allowlist": [{"gate": "b-check.py", "reason": "手動でだけ回す"}]}))
        rc, out = cli(["wiring", "--check"] + base)
        case("wiring: 案内どおり理由つきで allowlist に足すと exit 0", rc == 0 and "未配線 0" in out, out)
        rc, out = cli(["wiring", "--check", "--root", os.path.join(T, "nope"), "--config", cfg])
        case("wiring: 走査 0 件 → exit 2（0 件を合格と言わない）", rc == 2 and "0 件" in out, out)

        rc, out = cli(["selftest-depth", "--check"] + base)
        case("depth: 基準の一覧が無い → exit 2（測れていない）", rc == 2 and "基準の一覧" in out, out)
        rc, out = cli(["selftest-depth", "--write-baseline"] + base)
        case("depth: 初回は --write-baseline で今の未カバーを一覧にする", rc == 0, out)
        d = json.load(open(cfg, encoding="utf-8"))
        bl = d.get("selftest_depth_baseline", {})
        case("depth: 純関数だけ・self-test 無しの script と、試験が起動しない hook を一覧にした",
             bl.get("scripts") == ["c-gate.py", "run-all.sh"] and bl.get("hooks") == ["h2.sh"] and d.get("allowlist"), d)
        rc, out = cli(["selftest-depth", "--check"] + base)
        case("depth: 一覧どおりなら exit 0", rc == 0 and "新しい未カバーなし" in out, out)
        # block: 配線された新しいゲートの self-test が純関数だけ
        w(T, ".github/workflows/ci.yml", "run: python3 scripts/a-check.py\nrun: bash scripts/run-all.sh\nrun: python3 scripts/d-check.py\n")
        w(T, "scripts/d-check.py", "# --self-test\ndef g(): return 1\n")
        rc, out = cli(["selftest-depth", "--check"] + base)
        case("depth: 一覧に無い純関数だけの self-test → exit 1 と代替を案内", rc == 1 and "d-check.py" in out and "【代替】" in out, out)
        rc, out = cli(["selftest-depth", "--write-baseline"] + base)
        case("depth: 一覧を増やす書き換えは断る → exit 1", rc == 1 and "減らす方向" in out, out)
        # 代替手順: 自分自身を起動する self-test にすると通る
        w(T, "scripts/d-check.py", deep)
        rc, out = cli(["selftest-depth", "--check"] + base)
        case("depth: 案内どおり自分自身を起動する self-test にすると exit 0", rc == 0, out)
        # sh の self-test が自分を起動する形も拾う
        w(T, "scripts/run-all.sh", '#!/bin/bash\n# --self-test\n[ "$1" = --self-test ] && bash "$0" x\npython3 scripts/c-gate.py\n')
        sc, _hk, _n, _m = depth_uncovered(T, DEFAULT_SCAN)
        case("depth: sh は bash \"$0\" で自分を起動していれば未カバーにしない", "run-all.sh" not in {n for n, _ in sc}, sc)
        # 一覧から外れたものを印字する（縮めてよい）
        w(T, "scripts/c-gate.py", deep)
        rc, out = cli(["selftest-depth", "--check"] + base)
        case("depth: 直って一覧から外れたものを印字", rc == 0 and "c-gate.py" in out and "外れた" in out, out)

    n_ok = sum(1 for _, ok, _ in results if ok)
    for name, ok, detail in results:
        print("  {} {}".format("✅" if ok else "❌", name))
        if not ok and detail:
            print("     " + str(detail).strip().replace("\n", "\n     ")[:600])
    print("\nself-test: {}/{} passed".format(n_ok, len(results)))
    return 0 if n_ok == len(results) else 1


def main(argv=None):
    p = argparse.ArgumentParser(prog="gate-audit.py", description="配線されていないゲートと浅い self-test を測る")
    p.add_argument("sub", nargs="?", choices=["wiring", "selftest-depth"])
    p.add_argument("--self-test", action="store_true")
    p.add_argument("--root", default=".")
    p.add_argument("--scan", default=",".join(DEFAULT_SCAN))
    p.add_argument("--config")
    p.add_argument("--check", action="store_true")
    p.add_argument("--write-baseline", action="store_true")
    p.add_argument("--verbose", action="store_true")
    p.add_argument("--json", action="store_true")
    o = p.parse_args(argv)
    if o.self_test:
        return self_test()
    if not o.sub:
        p.print_help()
        return 2
    o.root = os.path.abspath(o.root)
    o.scan = [s for s in o.scan.split(",") if s]
    o.config = o.config or os.path.join(o.root, ".github", "gate-audit.json")
    rc, res, text = (run_wiring if o.sub == "wiring" else run_depth)(o)
    print(text)
    if o.json:
        print(json.dumps(res, ensure_ascii=False))
    return rc


if __name__ == "__main__":
    sys.exit(main())
