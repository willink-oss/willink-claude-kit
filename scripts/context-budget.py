#!/usr/bin/env python3
"""context-budget.py — 毎ターン載る文脈（常駐の文書と skill・agent の一覧）をトークンの近似で数え、上限を超えたら止める

なぜ要るか（2026-12-01・トークン消費を抑えつつ品質を保つ）:
  CLAUDE.md と、そこから `@` で読み込む文書と、paths の無い .claude/rules は、どのターンにも丸ごと載る。
  skill と agent の description も、セッションの頭に一覧で並ぶ。prompt caching で 2 回目からは安く読めるが、
  文脈の枠は毎回埋まり、キャッシュが切れた後の 1 回目と、サブエージェント・チームの 1 人ごとに満額が掛かる。
  既存の harness-lint の resident-slim は「行数」で数えるので、1 行が長い日本語の文書（例: 134 行で約 1.5 万字）を
  「閾値の内」と通してしまう。ここでは字数からトークンを近似し、`@` の読み込みも辿り、上限（予算）と比べる。

何を数えるか（--root からの相対）:
  always（毎ターン載る）:
    - CLAUDE.md と .claude/CLAUDE.md、そこから `@path` で読み込む文書（深さ 5 まで・コードの中の @ は数えない）
    - .claude/rules/**/*.md のうち frontmatter に paths の無いもの
  index（セッションの頭の一覧）:
    - .claude/skills/*/SKILL.md と .claude/agents/*.md の name と description
    - --plugin-dir で渡した plugin（その下の skills/*/SKILL.md と agents/*.md）の name と description
  scoped（触った時だけ載る・予算の外で数だけ出す）:
    - paths のある rules・下の階層の CLAUDE.md

トークンの近似: ASCII は 4 字で 1・それ以外（日本語など）は 1 字で 1（--ratio-nonascii で変える）。
  実際の数は API の count_tokens で測れるが、鍵と通信が要るのでここでは使わない（近似であることを出力に書く）。

予算（--budget FILE・JSON）:
  {"max_tokens": {"always": 8000, "index": 9000}, "raise_reason": ""}
  - 超えたら exit 1。直し方: 特定の作業だけの手順を skill か paths 付きの rules に移す・description を短くする。
  - --base-ref REF を付けると、REF の時点の予算と比べ、上げていて raise_reason が REF から変わっていなければ exit 1
    （上げる時は、人の判断を raise_reason に書く。下げるのは自由）。

usage:
  context-budget.py measure [--root DIR] [--plugin-dir DIR ...] [--json]
  context-budget.py check --budget FILE [--root DIR] [--plugin-dir DIR ...] [--base-ref REF] [--json]
  context-budget.py --self-test

exit: 0 = 予算の内（measure は常に 0） / 1 = 予算を超えた・理由なしに予算を上げた
      2 = 引数・予算ファイルの誤り / 3 = 測れていない（常駐の文書も一覧も 0 件）
"""
import glob
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile

FM = re.compile(r"\A---\n(.*?)\n---\n?", re.S)
IMPORT = re.compile(r"(?<![\w`])@((?:\.{1,2}/|~/)?[\w.\-/]+\.[A-Za-z0-9]+)")
MAX_DEPTH = 5


def est_tokens(text, ratio_nonascii=1.0):
    a = sum(1 for c in text if ord(c) < 128)
    return int(round(a / 4.0 + (len(text) - a) * ratio_nonascii))


def read(path):
    try:
        with open(path, encoding="utf-8") as fh:
            return fh.read()
    except (OSError, UnicodeDecodeError):
        return None


def strip_code(text):
    """``` の塊と `...` の中の @ は読み込みにならない。"""
    text = re.sub(r"```.*?```", "", text, flags=re.S)
    return re.sub(r"`[^`\n]*`", "", text)


def frontmatter(text):
    m = FM.match(text or "")
    return (m.group(1), text[m.end():]) if m else ("", text or "")


def fm_value(fm, key):
    """1 行の値か、続く行の折り返し（> / |・字下げ）を 1 つにまとめて返す。"""
    m = re.search(r"^%s:[ \t]*(.*)$" % re.escape(key), fm, re.M)
    if not m:
        return ""
    val = m.group(1).strip()
    rest = fm[m.end():].split("\n")[1:]
    if val in (">", "|", ">-", "|-", ""):
        lines = []
        for ln in rest:
            if ln.startswith((" ", "\t")):
                lines.append(ln.strip())
            else:
                break
        val = " ".join(lines)
    return val.strip().strip("'\"")


def resolve_imports(path, root, seen, depth, out, missing):
    text = read(path)
    if text is None:
        missing.append(os.path.relpath(path, root))
        return
    out.append(os.path.relpath(path, root))
    seen.add(os.path.realpath(path))
    if depth >= MAX_DEPTH:
        return
    for ref in IMPORT.findall(strip_code(text)):
        if ref.startswith("~/"):
            continue  # 利用者の手元の文書はリポの外（数えない・出力に出さない）
        target = os.path.normpath(os.path.join(os.path.dirname(path), ref))
        if not os.path.realpath(target).startswith(os.path.realpath(root)):
            continue
        if os.path.realpath(target) in seen:
            continue
        if not os.path.isfile(target):
            missing.append(ref)
            continue
        resolve_imports(target, root, seen, depth + 1, out, missing)


def sections(text, ratio):
    """CLAUDE.md を ## の見出しで切り、どこが重いかを出す（移す先を決める材料）。"""
    out, title, buf = [], "（冒頭）", []
    for ln in text.split("\n"):
        if ln.startswith("## "):
            out.append((title, est_tokens("\n".join(buf), ratio)))
            title, buf = ln[3:].strip(), []
        buf.append(ln)
    out.append((title, est_tokens("\n".join(buf), ratio)))
    return sorted([s for s in out if s[1] > 0], key=lambda s: -s[1])


def index_entries(base, label):
    rows = []
    for p in sorted(glob.glob(os.path.join(base, "skills", "*", "SKILL.md"))):
        fm, _ = frontmatter(read(p))
        if fm:
            rows.append((label, "skill", fm_value(fm, "name") or os.path.basename(os.path.dirname(p)), fm_value(fm, "description")))
    for p in sorted(glob.glob(os.path.join(base, "agents", "*.md"))):
        fm, _ = frontmatter(read(p))
        if fm:
            rows.append((label, "agent", fm_value(fm, "name") or os.path.basename(p)[:-3], fm_value(fm, "description")))
    return rows


def measure(root, plugin_dirs, ratio=1.0):
    root = os.path.abspath(root)
    always, missing, seen = [], [], set()
    for top in ("CLAUDE.md", os.path.join(".claude", "CLAUDE.md")):
        p = os.path.join(root, top)
        if os.path.isfile(p) and os.path.realpath(p) not in seen:
            resolve_imports(p, root, seen, 0, always, missing)
    scoped = []
    for p in sorted(glob.glob(os.path.join(root, ".claude", "rules", "**", "*.md"), recursive=True)):
        fm, _ = frontmatter(read(p))
        rel = os.path.relpath(p, root)
        if fm_value(fm, "paths") or re.search(r"^paths:", fm, re.M):
            scoped.append(rel)
        elif os.path.realpath(p) not in seen:
            resolve_imports(p, root, seen, 0, always, missing)
    for dirpath, dirs, names in os.walk(root):
        dirs[:] = [d for d in dirs if d not in (".git", "node_modules", ".claude", "dist", "build", ".next", "vendor")]
        if dirpath != root and "CLAUDE.md" in names:
            scoped.append(os.path.relpath(os.path.join(dirpath, "CLAUDE.md"), root))
    files = []
    for rel in always:
        t = read(os.path.join(root, rel)) or ""
        files.append({"path": rel, "chars": len(t), "tokens": est_tokens(t, ratio)})
    entries = index_entries(os.path.join(root, ".claude"), "repo")
    for d in plugin_dirs:
        entries += index_entries(os.path.abspath(d), os.path.basename(os.path.abspath(d).rstrip("/")))
    idx = [{"from": f, "kind": k, "name": n, "desc_chars": len(desc), "tokens": est_tokens(n + ": " + desc, ratio)}
           for f, k, n, desc in entries]
    top_md = os.path.join(root, "CLAUDE.md")
    secs = sections(read(top_md) or "", ratio) if os.path.isfile(top_md) else []
    return {
        "root": root,
        "estimate": "近似（ASCII 4 字=1・それ以外 1 字=%s）。実数は count_tokens で測る" % ratio,
        "always": {"tokens": sum(f["tokens"] for f in files), "files": files, "missing_imports": missing},
        "index": {"tokens": sum(e["tokens"] for e in idx), "count": len(idx),
                  "top": sorted(idx, key=lambda e: -e["tokens"])[:10]},
        "scoped": {"count": len(scoped), "files": scoped},
        "claude_md_sections": [{"title": t, "tokens": n} for t, n in secs[:8]],
    }


def render(r):
    out = ["[context-budget] %s" % r["estimate"],
           "  always（毎ターン）: 約 %d トークン / %d ファイル" % (r["always"]["tokens"], len(r["always"]["files"]))]
    for f in sorted(r["always"]["files"], key=lambda f: -f["tokens"]):
        out.append("    %6d  %s（%d 字）" % (f["tokens"], f["path"], f["chars"]))
    for m in r["always"]["missing_imports"]:
        out.append("    ❓ 読み込み先が無い: %s" % m)
    if r["claude_md_sections"]:
        out.append("  CLAUDE.md の重い節（移す候補・上位 %d）:" % len(r["claude_md_sections"]))
        for s in r["claude_md_sections"]:
            out.append("    %6d  ## %s" % (s["tokens"], s["title"]))
    out.append("  index（skill・agent の一覧）: 約 %d トークン / %d 本" % (r["index"]["tokens"], r["index"]["count"]))
    for e in r["index"]["top"]:
        out.append("    %6d  %s:%s（description %d 字）" % (e["tokens"], e["from"], e["name"], e["desc_chars"]))
    out.append("  scoped（触った時だけ）: %d ファイル（予算の外）" % r["scoped"]["count"])
    return "\n".join(out)


def load_budget(text, where):
    try:
        b = json.loads(text)
        mx = b["max_tokens"]
        assert isinstance(mx, dict) and all(k in ("always", "index") and isinstance(v, int) for k, v in mx.items())
        return b
    except (ValueError, KeyError, AssertionError, TypeError):
        raise SystemExit("❌ 予算ファイルの形が違う（%s）: {\"max_tokens\": {\"always\": N, \"index\": N}}" % where)


def check(r, budget, base_budget=None):
    fails = []
    for k, mx in budget["max_tokens"].items():
        got = r[k]["tokens"]
        if got > mx:
            hint = ("特定の作業の手順を skill か paths 付きの .claude/rules に移す（重い節は上の一覧）" if k == "always"
                    else "description を短くする（いつ使うかの 1 文と少しの語彙）・使わない plugin を外す")
            fails.append("%s が約 %d トークンで予算 %d を超えた。直し方: %s" % (k, got, mx, hint))
    if base_budget is not None:
        for k, mx in budget["max_tokens"].items():
            old = base_budget.get("max_tokens", {}).get(k)
            if isinstance(old, int) and mx > old and \
                    (budget.get("raise_reason") or "") in ("", base_budget.get("raise_reason") or ""):
                fails.append("%s の予算を %d → %d に上げたのに raise_reason が新しくない（上げるのは人の判断を書いた時だけ）" % (k, old, mx))
    return fails


def main(argv):
    if not argv or argv[0] in ("-h", "--help"):
        print(__doc__)
        return 0 if argv else 2
    if argv[0] == "--self-test":
        return self_test()
    sub, args = argv[0], argv[1:]
    if sub not in ("measure", "check"):
        print("❌ サブコマンドは measure / check", file=sys.stderr)
        return 2
    root, plugins, budget_path, base_ref, as_json, ratio = ".", [], None, None, False, 1.0
    i = 0
    while i < len(args):
        a = args[i]
        if a in ("--root", "--plugin-dir", "--budget", "--base-ref", "--ratio-nonascii") and i + 1 < len(args):
            v = args[i + 1]
            if a == "--root":
                root = v
            elif a == "--plugin-dir":
                plugins.append(v)
            elif a == "--budget":
                budget_path = v
            elif a == "--base-ref":
                base_ref = v
            else:
                ratio = float(v)
            i += 2
        elif a == "--json":
            as_json, i = True, i + 1
        else:
            print("❌ 知らない引数: %s" % a, file=sys.stderr)
            return 2
    for d in plugins:
        if not os.path.isdir(d):
            print("❌ --plugin-dir が無い: %s" % d, file=sys.stderr)
            return 2
    r = measure(root, plugins, ratio)
    measured = len(r["always"]["files"]) + r["index"]["count"]
    if sub == "measure":
        print(json.dumps(r, ensure_ascii=False, indent=1) if as_json else render(r))
        if measured == 0:
            print("観測継続: 常駐の文書も skill・agent の一覧も 0 件（測れていない・0 トークンではない）", file=sys.stderr)
        return 0
    if not budget_path:
        print("❌ check には --budget が要る", file=sys.stderr)
        return 2
    text = read(budget_path)
    if text is None:
        print("❌ 予算ファイルが読めない: %s" % budget_path, file=sys.stderr)
        return 2
    try:
        budget = load_budget(text, budget_path)
        base = None
        if base_ref:
            rel = os.path.relpath(os.path.abspath(budget_path), os.path.abspath(root))
            p = subprocess.run(["git", "-C", root, "show", "%s:%s" % (base_ref, rel)], capture_output=True, text=True)
            if p.returncode == 0:
                base = load_budget(p.stdout, "%s:%s" % (base_ref, rel))
    except SystemExit as e:
        print(str(e), file=sys.stderr)
        return 2
    if measured == 0:
        print("❌ 測れていない: 常駐の文書も一覧も 0 件（--root と --plugin-dir を確かめる）", file=sys.stderr)
        return 3
    fails = check(r, budget, base)
    if as_json:
        print(json.dumps({"result": r, "budget": budget["max_tokens"], "fails": fails}, ensure_ascii=False, indent=1))
    else:
        print(render(r))
        print("  予算: %s" % ", ".join("%s ≤ %d" % kv for kv in budget["max_tokens"].items()))
    for f in fails:
        print("❌ " + f, file=sys.stderr)
    if not fails:
        print("✅ 予算の内（%s）" % ", ".join("%s %d/%d" % (k, r[k]["tokens"], v) for k, v in budget["max_tokens"].items()))
    return 1 if fails else 0


# ---------------------------------------------------------------- self-test（本体を子プロセスで起動する）

def self_test():
    me = os.path.abspath(__file__)
    ok, n = True, 0

    def run(*a):
        p = subprocess.run([sys.executable, me] + list(a), capture_output=True, text=True)
        return p.returncode, p.stdout + p.stderr

    def expect(name, cond, detail=""):
        nonlocal ok, n
        n += 1
        if not cond:
            ok = False
            print("FAIL %s %s" % (name, detail[:400]), file=sys.stderr)

    def w(path, text):
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w", encoding="utf-8") as fh:
            fh.write(text)

    tmp = tempfile.mkdtemp(prefix="ctxb-")
    try:
        repo = os.path.join(tmp, "repo")
        heavy = "あ" * 3000
        w(os.path.join(repo, "CLAUDE.md"), "# t\n\n## 全体\n短い\n\n## リリースの手順\n%s\n\n@docs/extra.md\n\n`@docs/nope.md` と\n```\n@docs/nope2.md\n```\n" % heavy)
        w(os.path.join(repo, "docs", "extra.md"), "い" * 500 + "\n@../docs/loop.md\n")
        w(os.path.join(repo, "docs", "loop.md"), "う" * 100 + "\n続きは @extra.md\n")
        w(os.path.join(repo, ".claude", "rules", "always.md"), "え" * 200)
        w(os.path.join(repo, ".claude", "rules", "ios.md"), "---\npaths:\n  - \"ios/**\"\n---\n" + "お" * 900)
        w(os.path.join(repo, ".claude", "skills", "a", "SKILL.md"), "---\nname: a\ndescription: \"%s\"\n---\n本文は数えない%s" % ("か" * 300, "き" * 5000))
        w(os.path.join(repo, "ios", "CLAUDE.md"), "く" * 50)
        plug = os.path.join(tmp, "plug")
        w(os.path.join(plug, "skills", "b", "SKILL.md"), "---\nname: b\ndescription: >\n  %s\n  続き\n---\n" % ("け" * 100))
        w(os.path.join(plug, "agents", "r.md"), "---\nname: r\ndescription: 読む役\nmodel: haiku\n---\n")

        # 1. @ の読み込みを辿る・コードの中の @ は数えない・循環で止まる
        rc, out = run("measure", "--root", repo, "--plugin-dir", plug, "--json")
        r = json.loads(out.split("\n観測継続")[0]) if rc == 0 else {}
        paths = [f["path"] for f in r.get("always", {}).get("files", [])]
        expect("import-followed", "docs/extra.md" in paths and "docs/loop.md" in paths, out)
        expect("code-at-ignored", not any("nope" in m for m in r.get("always", {}).get("missing_imports", [])), out)
        expect("always-has-unscoped-rule", ".claude/rules/always.md" in paths, out)
        expect("scoped-rule-excluded", ".claude/rules/ios.md" not in paths and ".claude/rules/ios.md" in r.get("scoped", {}).get("files", []), out)
        expect("nested-claude-scoped", "ios/CLAUDE.md" in r.get("scoped", {}).get("files", []), out)
        # 日本語 3000+500+100+200 字 ≒ 3800 トークン以上（行数でなく字数で数える）
        expect("jp-counted-by-chars", r.get("always", {}).get("tokens", 0) >= 3800, str(r.get("always", {}).get("tokens")))
        expect("index-counts-plugin", r.get("index", {}).get("count") == 3, out)
        expect("folded-desc", any(e["name"] == "b" and e["desc_chars"] > 100 for e in r.get("index", {}).get("top", [])), out)
        expect("body-not-in-index", r.get("index", {}).get("tokens", 0) < 1000, str(r.get("index", {}).get("tokens")))
        expect("heavy-section-first", (r.get("claude_md_sections") or [{}])[0].get("title") == "リリースの手順", out)

        # 2. 予算を超えたら exit 1・内なら exit 0
        bud = os.path.join(repo, ".claude", "context-budget.json")
        w(bud, json.dumps({"max_tokens": {"always": 2000, "index": 5000}}))
        rc, out = run("check", "--root", repo, "--budget", bud)
        expect("over-budget-blocks", rc == 1 and "always" in out and "paths 付き" in out, out)
        w(bud, json.dumps({"max_tokens": {"always": 9000, "index": 5000}}))
        rc, out = run("check", "--root", repo, "--budget", bud)
        expect("within-budget-passes", rc == 0, out)

        # 3. 案内した直し方で通る: 重い節を paths 付きの rules へ移すと、予算 2000 の内になる
        w(bud, json.dumps({"max_tokens": {"always": 2000, "index": 5000}}))
        md = read(os.path.join(repo, "CLAUDE.md")).replace("## リリースの手順\n%s\n" % heavy, "")
        w(os.path.join(repo, "CLAUDE.md"), md)
        w(os.path.join(repo, ".claude", "rules", "release.md"), "---\npaths:\n  - \"release/**\"\n---\n## リリースの手順\n" + heavy)
        rc, out = run("check", "--root", repo, "--budget", bud)
        expect("advised-fix-passes", rc == 0, out)

        # 4. 予算を上げる: base より上げて理由が新しくなければ exit 1・理由を書けば 0・下げるのは自由
        subprocess.run(["git", "init", "-q", repo], check=True)
        g = ["git", "-C", repo, "-c", "user.email=selftest", "-c", "user.name=t"]
        subprocess.run(g + ["add", "-A"], check=True)
        subprocess.run(g + ["commit", "-qm", "base"], check=True)
        w(bud, json.dumps({"max_tokens": {"always": 3000, "index": 5000}}))
        rc, out = run("check", "--root", repo, "--budget", bud, "--base-ref", "HEAD")
        expect("raise-without-reason-blocks", rc == 1 and "raise_reason" in out, out)
        w(bud, json.dumps({"max_tokens": {"always": 3000, "index": 5000}, "raise_reason": "責任者 2026-12-01 了承"}))
        rc, out = run("check", "--root", repo, "--budget", bud, "--base-ref", "HEAD")
        expect("raise-with-reason-passes", rc == 0, out)
        w(bud, json.dumps({"max_tokens": {"always": 1900, "index": 5000}}))
        rc, out = run("check", "--root", repo, "--budget", bud, "--base-ref", "HEAD")
        expect("lowering-is-free", rc == 0, out)

        # 5. 測れていない（空のリポ）は 0 トークンと言わない: check は exit 3・measure は観測継続
        empty = os.path.join(tmp, "empty")
        os.makedirs(empty)
        rc, out = run("check", "--root", empty, "--budget", bud)
        expect("empty-check-exit3", rc == 3, out)
        rc, out = run("measure", "--root", empty)
        expect("empty-measure-observe", rc == 0 and "観測継続" in out, out)

        # 6. 誤り: 予算の形・無い plugin・知らない引数は exit 2
        w(bud, json.dumps({"max": 1}))
        rc, out = run("check", "--root", repo, "--budget", bud)
        expect("bad-budget-exit2", rc == 2, out)
        rc, out = run("measure", "--root", repo, "--plugin-dir", os.path.join(tmp, "nope"))
        expect("missing-plugin-exit2", rc == 2, out)
        rc, out = run("measure", "--bogus")
        expect("unknown-arg-exit2", rc == 2, out)
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
    print("context-budget self-test: %d 件 %s" % (n, "PASS" if ok else "FAIL"))
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
