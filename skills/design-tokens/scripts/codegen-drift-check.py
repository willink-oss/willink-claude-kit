#!/usr/bin/env python3
"""codegen-drift-check.py — 定義から作り直した生成物が、追跡中の生成物と差 0 かを、作業ツリーを変えずに確かめる。

なぜ在るか:
  生成物（トークンの Swift・Kotlin・CSS、API の型、OpenAPI のクライアント）を手で直す・定義だけ変えて
  作り直し忘れる、のどちらでも「生成物 = 定義」が崩れる。`<生成> && git diff --exit-code` は定番だが、
  (1) 新しく増えたファイルは git diff に出ない（`git add -N` が要る）、(2) 作業ツリーを書き換えたまま残る、
  (3) 作れない環境（例: Swift は Mac だけ）では比べられない。ここでは:
    - 宣言した生成物（ファイルかディレクトリ）を退避 → 生成 → 比べる → **必ず戻す**（非破壊）
    - ディレクトリの中で**新しく増えたファイル・消えたファイル**も差に数える（add -N と同じ効き目を git 無しで）
    - 差が出たら、統一形式の差分を gzip+base64 にして --patch-out に書ける。作れない環境では
      `base64 -d < p | gunzip | git apply` で当てる（**手で書き写さない**）
  生成器・定義を変えた PR で、その生成物を作る job も回るよう、CI の変更検知に生成器のパスを入れる（SKILL.md）。

使い方:
  python3 codegen-drift-check.py --config codegen.json [--patch-out drift.b64]
  python3 codegen-drift-check.py --cmd "python3 scripts/gen-tokens.py --tokens design/tokens.json --out ." \\
      --output ios/App/Design --output web/styles/app-tokens.css [--workdir .]
  python3 codegen-drift-check.py --self-test

  config: {"workdir": ".", "targets": [{"name": "tokens", "cmd": "...", "outputs": ["a.css", "gen/"], "workdir": "."}]}
  workdir の優先: target.workdir > config.workdir > --workdir > "."（outputs は target の workdir からの相対）

exit 0 = 全 target で差 0 / 1 = 差がある / 2 = 引数・config の形が違う / 3 = 測れない（生成が失敗・config が読めない）
不明を合格にしない。
"""
import argparse
import base64
import contextlib
import difflib
import gzip
import io
import json
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path


class ConfigError(Exception):
    pass


def snapshot(base, outputs):
    """宣言した生成物を {相対パス: bytes or None} で読む。ディレクトリは中のファイル全部。"""
    snap = {}
    for o in outputs:
        p = (base / o)
        if p.is_dir():
            for root, _dirs, files in os.walk(p):
                for f in files:
                    fp = Path(root) / f
                    snap[str(fp.relative_to(base))] = fp.read_bytes()
        elif p.is_file():
            snap[str(Path(o))] = p.read_bytes()
        else:
            snap[str(Path(o))] = None
    return snap


def restore(base, before, outputs):
    after = snapshot(base, outputs)
    for rel, data in before.items():
        p = base / rel
        if data is None:
            if p.is_file():
                p.unlink()
        else:
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_bytes(data)
    for rel in after:
        if rel not in before and (base / rel).is_file():
            (base / rel).unlink()  # 生成で増えた 1 ファイルだけ消す（ディレクトリごとは消さない）


def unified(before, after):
    out = []
    for rel in sorted(set(before) | set(after)):
        a, b = before.get(rel), after.get(rel)
        if a == b:
            continue
        al = (a or b"").decode("utf-8", "replace").splitlines(keepends=True)
        bl = (b or b"").decode("utf-8", "replace").splitlines(keepends=True)
        fa = "/dev/null" if a is None else "a/" + rel
        fb = "/dev/null" if b is None else "b/" + rel
        out.append(f"diff --git a/{rel} b/{rel}\n")
        if a is None:
            out.append("new file mode 100644\n")
        elif b is None:
            out.append("deleted file mode 100644\n")
        for ln in difflib.unified_diff(al, bl, fa, fb):
            out.append(ln if ln.endswith("\n") else ln + "\n\\ No newline at end of file\n")
    return "".join(out)


def check_target(workdir, cmd, outputs):
    """戻り値 (rc, diff_text, lines)。rc 0 = 差 0 / 1 = 差 / 3 = 生成の失敗。作業ツリーは必ず戻す。"""
    base = Path(workdir)
    before = snapshot(base, outputs)
    lines = []
    try:
        r = subprocess.run(cmd, shell=True, cwd=str(base), capture_output=True, text=True)
        if r.returncode != 0:
            tail = (r.stderr or r.stdout).strip().splitlines()[-3:]
            lines.append(f"  ❗ 生成コマンドが失敗（rc={r.returncode}）→ 測れない: {' / '.join(tail)}")
            return 3, "", lines
        after = snapshot(base, outputs)
        changed = sorted(k for k in set(before) | set(after) if before.get(k) != after.get(k))
        for k in changed:
            if before.get(k) is None:
                why = "作り直すと新しく増える（作り忘れ）"
            elif after.get(k) is None:
                why = "作り直すと消える（定義から消えたのに残っている）"
            else:
                why = "作り直すと中身が違う（手で直した跡か、作り忘れ）"
            lines.append(f"  ❌ {k}: {why}")
        n = len(set(before) | set(after))
        lines.append(f"  → {n} ファイルのうち差 {len(changed)}")
        return (1 if changed else 0), unified(before, after), lines
    finally:
        restore(base, before, outputs)


def load_config(path):
    try:
        cfg = json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError) as e:
        raise ConfigError(f"config が読めない: {e}")
    ts = cfg.get("targets") if isinstance(cfg, dict) else None
    if not isinstance(ts, list) or not ts:
        raise ValueError("config.targets が空か形が違う（1 つ以上）")
    out = []
    for i, t in enumerate(ts):
        if not isinstance(t, dict) or not str(t.get("cmd", "")).strip():
            raise ValueError(f"targets[{i}].cmd が要る")
        outs = t.get("outputs")
        if not isinstance(outs, list) or not outs or not all(isinstance(o, str) and o for o in outs):
            raise ValueError(f"targets[{i}].outputs は 1 つ以上の文字列")
        out.append((t.get("name") or f"target[{i}]", t.get("workdir") or cfg.get("workdir"), t["cmd"], outs))
    return out


def run(targets, default_wd, patch_out=None):
    n_ok = n_drift = n_err = 0
    patches = []
    for name, wd, cmd, outs in targets:
        wd = wd or default_wd or "."
        if not Path(wd).is_dir():
            raise ValueError(f"workdir が無い: {wd}")
        print(f"── {name}（workdir={wd}）: {cmd}")
        rc, diff, lines = check_target(wd, cmd, outs)
        print("\n".join(lines))
        if rc == 0:
            n_ok += 1
        elif rc == 1:
            n_drift += 1
            patches.append(diff)
        else:
            n_err += 1
    print(f"codegen-drift-check: {len(targets)} target のうち 差 0 が {n_ok}・差あり {n_drift}・測れない {n_err}")
    if patches and patch_out:
        blob = base64.b64encode(gzip.compress("".join(patches).encode("utf-8"), mtime=0)).decode("ascii")
        Path(patch_out).write_text(blob + "\n", encoding="utf-8")
        print(f"差分を {patch_out} に書いた。作れない環境では: base64 -d < {patch_out} | gunzip | git apply")
    if n_drift:
        print("直し方: 生成コマンドを回して生成物を作り直し commit する。生成物を手で直していたなら戻して、定義の方を直す",
              file=sys.stderr)
        return 1
    return 3 if n_err else 0


def self_test():
    results = []

    def case(label, want, got):
        results.append((label, want, got))

    def q(fn):
        with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
            try:
                return fn()
            except ValueError:
                return 2
            except ConfigError:
                return 3

    with tempfile.TemporaryDirectory() as d:
        d = Path(d)
        (d / "def.txt").write_text("A\n", encoding="utf-8")
        gen = d / "gen.py"
        # 定義 def.txt の各行から gen/<行>.txt を作る生成器（ディレクトリの増減を出せる）
        gen.write_text(
            "import pathlib, shutil\n"
            "out = pathlib.Path('gen'); shutil.rmtree(out, ignore_errors=True); out.mkdir()\n"
            "for w in pathlib.Path('def.txt').read_text().split():\n"
            "    (out / (w + '.txt')).write_text('value ' + w + '\\n')\n"
            "pathlib.Path('one.css').write_text(':root{--x:' + pathlib.Path('def.txt').read_text().strip() + '}\\n')\n",
            encoding="utf-8")
        cmd = f"{sys.executable} gen.py"
        subprocess.run(cmd, shell=True, cwd=d, check=True)
        outs = ["gen", "one.css"]
        tgt = [("t", str(d), cmd, outs)]

        case("pass: 作った直後は差 0", 0, q(lambda: run(tgt, ".")))
        (d / "gen" / "A.txt").write_text("hand edit\n", encoding="utf-8")
        case("block: 生成物を手で直すと赤", 1, q(lambda: run(tgt, ".")))
        case("非破壊: 赤の後も手で直した中身が残る（戻す）", "hand edit\n", (d / "gen" / "A.txt").read_text())
        subprocess.run(cmd, shell=True, cwd=d, check=True)
        (d / "def.txt").write_text("A B\n", encoding="utf-8")
        case("block: 定義に足して作り忘れると、増えるファイルで赤", 1, q(lambda: run(tgt, ".")))
        case("非破壊: 生成で増えた gen/B.txt は消して戻す", False, (d / "gen" / "B.txt").exists())
        pfile = d / "drift.b64"
        case("差分の patch を書く", 1, q(lambda: run(tgt, ".", str(pfile))))
        # 作れない環境の代わり: patch を当てる（git apply）→ 差 0（案内した代替手順で通る）
        subprocess.run(["git", "init", "-q"], cwd=d, check=True)
        raw = gzip.decompress(base64.b64decode(pfile.read_text()))
        ap = subprocess.run(["git", "apply", "-"], cwd=d, input=raw, capture_output=True)
        if ap.returncode:
            print(ap.stderr.decode("utf-8", "replace"), raw.decode("utf-8", "replace"), file=sys.stderr)
        case("案内どおり patch を当てると git apply が通る", 0, ap.returncode)
        case("patch を当てた後は差 0", 0, q(lambda: run(tgt, ".")))
        (d / "gen" / "Z.txt").write_text("stale\n", encoding="utf-8")
        case("block: 定義から消えたのに残るファイルで赤", 1, q(lambda: run(tgt, ".")))
        case("非破壊: 残っていた gen/Z.txt は戻る", True, (d / "gen" / "Z.txt").exists())
        (d / "gen" / "Z.txt").unlink()
        case("生成コマンドの失敗は測れない（3）", 3, q(lambda: run([("t", str(d), "exit 7", outs)], ".")))
        bad = d / "bad.json"
        bad.write_text("{", encoding="utf-8")
        case("壊れた config は測れない（3）", 3, q(lambda: run(load_config(bad), ".")))
        bad.write_text(json.dumps({"targets": [{"cmd": "x", "outputs": []}]}), encoding="utf-8")
        case("outputs が空の config は形の誤り（2）", 2, q(lambda: run(load_config(bad), ".")))
        good = d / "cfg.json"
        good.write_text(json.dumps({"workdir": str(d), "targets": [{"name": "t", "cmd": cmd, "outputs": outs}]}),
                        encoding="utf-8")
        case("config 経由でも差 0", 0, q(lambda: run(load_config(good), ".")))

    fails = [r for r in results if r[1] != r[2]]
    for label, want, got in results:
        print(f"{'✓' if want == got else '❌'} {label}: 期待 {want!r}・結果 {got!r}", file=sys.stderr)
    print(f"codegen-drift-check --self-test: {len(results)} 件のうち不一致 {len(fails)} 件")
    return 1 if fails else 0


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--config")
    ap.add_argument("--cmd")
    ap.add_argument("--output", action="append", default=[])
    ap.add_argument("--workdir", default=".")
    ap.add_argument("--patch-out")
    ap.add_argument("--self-test", action="store_true")
    a = ap.parse_args()
    if a.self_test:
        return self_test()
    try:
        if a.config and (a.cmd or a.output):
            raise ValueError("--config と --cmd/--output は一緒に使えない")
        if a.config:
            targets = load_config(a.config)
        elif a.cmd and a.output:
            targets = [("adhoc", None, a.cmd, a.output)]
        else:
            raise ValueError("--config か、--cmd と 1 つ以上の --output が要る")
        return run(targets, a.workdir, a.patch_out)
    except ValueError as e:
        print(f"❗ codegen-drift-check: {e}", file=sys.stderr)
        return 2
    except ConfigError as e:
        print(f"❗ codegen-drift-check: {e}", file=sys.stderr)
        return 3


if __name__ == "__main__":
    sys.exit(main())
