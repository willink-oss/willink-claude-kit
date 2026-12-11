#!/usr/bin/env python3
"""skill-candidate-count.py — 1 つのセッションでモデルが選ぶ skill の候補の数を数える

なぜ要るか（単一ループのハーネス設計の決定から）:
  skill は description がセッションの頭に並び、モデルはそこから選ぶ。候補が増えすぎると、
  選び間違いと「モデルの力の不足」が区別できなくなる。新しいモデルで通しの評価を回す時、
  合否と一緒に「その時に候補が何本あったか」を残さないと、結果を比べられない。
  目安は 1 セッション 30〜50 本。超えたら畳む候補を探す。

何を数えるか:
  引数のディレクトリの下の `*/SKILL.md`（plugin の skills/・consumer の .claude/skills/・利用者の ~/.claude/skills/）。
  同じ name が 2 か所にある時は 1 本と数え、重なりとして別に出す（どちらが選ばれるかは読み込みの順で決まる）。
  description が無い SKILL.md は候補に並ばないので数えず、別に出す（書き忘れの検出）。

usage:
  skill-candidate-count.py <dir> [<dir> ...] [--max 50] [--json]
  skill-candidate-count.py --self-test

exit: 0 = 候補が --max 以下 / 1 = 超えた（畳む候補を探す） / 2 = 測れない（ディレクトリが無い・SKILL.md が 0 本）
"""
import json
import os
import re
import subprocess
import sys
import tempfile

FM = re.compile(r"^---\n(.*?)\n---", re.S)


def read_skill(path):
    try:
        with open(path, encoding="utf-8") as fh:
            text = fh.read(8000)
    except (OSError, UnicodeDecodeError):
        return None
    m = FM.match(text)
    if not m:
        return {"name": "", "description": ""}
    fm = m.group(1)
    name = re.search(r"^name:\s*['\"]?(.*?)['\"]?\s*$", fm, re.M)
    desc = re.search(r"^description:\s*(.+)$", fm, re.M)
    return {"name": name.group(1).strip() if name else "", "description": desc.group(1).strip() if desc else ""}


def count(dirs):
    """純関数に近い（読むだけ）。結果の dict を返す。"""
    seen, dup, nodesc, unreadable, missing, files = {}, [], [], [], [], 0
    for d in dirs:
        if not os.path.isdir(d):
            missing.append(d)
            continue
        for root, subdirs, names in os.walk(d):
            subdirs[:] = [s for s in subdirs if s not in (".git", "node_modules")]
            if "SKILL.md" not in names:
                continue
            p = os.path.join(root, "SKILL.md")
            files += 1
            info = read_skill(p)
            if info is None:
                unreadable.append(p)
                continue
            if not info["description"]:
                nodesc.append(p)
                continue
            name = info["name"] or os.path.basename(root)
            if name in seen:
                dup.append((name, seen[name], p))
            else:
                seen[name] = p
    return {"candidates": len(seen), "files": files, "duplicates": dup, "no_description": nodesc,
            "unreadable": unreadable, "missing_dirs": missing}


def verdict(r, max_n):
    if r["missing_dirs"] or r["files"] == 0 or r["unreadable"]:
        return 2
    return 1 if r["candidates"] > max_n else 0


def main(argv):
    if "--self-test" in argv:
        return self_test()
    max_n, as_json, dirs = 50, "--json" in argv, []
    it = iter(argv)
    for a in it:
        if a == "--max":
            try:
                max_n = int(next(it, ""))
            except ValueError:
                print("--max は整数", file=sys.stderr)
                return 2
        elif a != "--json":
            dirs.append(a)
    if not dirs:
        print(__doc__)
        return 2
    r = count(dirs)
    code = verdict(r, max_n)
    if as_json:
        print(json.dumps(dict(r, max=max_n, exit=code), ensure_ascii=False))
        return code
    print("── skill-candidate-count ── 候補 {} 本（SKILL.md {} 本・同じ名前の重なり {}・description 無し {}・読めず {}）/ 目安の上限 {}".format(
        r["candidates"], r["files"], len(r["duplicates"]), len(r["no_description"]), len(r["unreadable"]), max_n))
    for d in r["missing_dirs"]:
        print("  ❓ ディレクトリが無い（0 本ではなく不明）: {}".format(d))
    for name, a, b in r["duplicates"]:
        print("  ⚠️ 同じ name '{}': {} / {}".format(name, a, b))
    for p in r["no_description"]:
        print("  ⚠️ description が無い（候補に並ばない）: {}".format(p))
    if code == 1:
        print("  ❌ 候補が上限を超えた。続けて呼ばれる組・同じファイルに触る組を畳む候補として探す（trigger-vocab-dedup・subagent-usage-analyzer）")
    elif code == 2:
        print("  ❓ 測れない（分母が欠けている）")
    else:
        print("  ✅ 上限の中")
    return code


def self_test():
    cases = []

    def check(name, cond):
        cases.append((name, bool(cond)))

    def mk(root, name, desc=True):
        d = os.path.join(root, name)
        os.makedirs(d, exist_ok=True)
        with open(os.path.join(d, "SKILL.md"), "w", encoding="utf-8") as fh:
            fh.write("---\nname: {}\n{}---\n# x\n".format(name, "description: d\n" if desc else ""))

    with tempfile.TemporaryDirectory() as td:
        a, b = os.path.join(td, "a"), os.path.join(td, "b")
        for i in range(3):
            mk(a, "s{}".format(i))
        mk(b, "s0")                 # 重なり
        mk(b, "nodesc", desc=False)  # description 無し
        r = count([a, b])
        check("pass: 重なりは 1 本・description 無しは数えない（候補 3）", r["candidates"] == 3 and len(r["duplicates"]) == 1
              and len(r["no_description"]) == 1)
        check("pass: 上限以下なら exit 0", verdict(r, 3) == 0)
        check("block: 上限を超えたら exit 1", verdict(r, 2) == 1)
        check("ディレクトリが無ければ exit 2（0 本と読まない）", verdict(count([os.path.join(td, "none")]), 50) == 2)
        empty = os.path.join(td, "empty")
        os.makedirs(empty)
        check("SKILL.md が 0 本なら exit 2", verdict(count([empty]), 50) == 2)
        # 入口（main）も同じ経路で通す: 文字の出力・JSON・引数の誤り
        check("main: 上限を超えると exit 1（文字の出力）", main([a, b, "--max", "2"]) == 1)
        check("main: --json でも同じ exit", main([a, b, "--json"]) == 0)
        check("main: 無いディレクトリは exit 2", main([os.path.join(td, "none")]) == 2)
        check("main: --max が整数でなければ exit 2", main([a, "--max", "x"]) == 2)
        check("main: 引数なしは exit 2", main([]) == 2)
        # 本体を子プロセスで起動する（関数だけ突くと、入口や __main__ の配線を消しても緑のまま）
        me = os.path.abspath(__file__)

        def cli(*args):
            return subprocess.run([sys.executable, me] + list(args), capture_output=True, text=True)

        p = cli(a, b, "--max", "2")
        check("子プロセス: 上限を超えると exit 1 で ❌ を出す", p.returncode == 1 and "❌" in p.stdout)
        p = cli(a, b, "--json")
        try:
            js = json.loads(p.stdout)
        except ValueError:
            js = {}
        check("子プロセス: --json は候補 3・exit 0", p.returncode == 0 and js.get("candidates") == 3 and js.get("exit") == 0)
        p = cli(os.path.join(td, "none"))
        check("子プロセス: 無いディレクトリは exit 2（0 本と読まない）", p.returncode == 2)
        # 案内した代替の手順で通る: 畳んで（1 本消して）上限の中に戻す
        os.remove(os.path.join(a, "s2", "SKILL.md"))
        check("代替: 畳んで本数を減らすと exit 0", verdict(count([a, b]), 2) == 0)
        check("子プロセス: 畳んだ後は同じ --max 2 で exit 0", cli(a, b, "--max", "2").returncode == 0)

    for name, ok in cases:
        print("  {} {}".format("✅" if ok else "❌", name))
    passed = sum(1 for _, ok in cases if ok)
    print("self-test: {} passed / {} failed / 分母 {}".format(passed, len(cases) - passed, len(cases)))
    return 0 if passed == len(cases) else 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
