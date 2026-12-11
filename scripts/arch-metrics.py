#!/usr/bin/env python3
"""arch-metrics.py — モジュールの構造を測って記録する（結合度 Ca・Ce・不安定度 I・抽象度 A・距離 D・循環・コナーセンス）

なぜ在るか（2026-11-26）:
  依存の「向き」は architecture-parity-gate（kit）が見るが、「どれだけ絡んでいるか」を数える物が無かった。
  モノリスのままか・モジュールに分けるか・サービスに切り出すかを決める時、根拠が感覚になる。
  『ソフトウェアアーキテクチャの基礎』（Richards & Ford）の結合度の指標を、言語を問わず import 文から測る。
  **今は測って台帳に貯めるだけ**（既定は常に exit 0・合否を付けない）。良い値はプロジェクトの性質で変わるので、
  台帳に案件の文脈（config の "context"）を一緒に残し、知見が貯まってから案件の種類ごとに線を決める。
  ゲートにする時のために --gate（新しい循環で exit 1）だけ用意してあるが、既定では使わない。

定義（JDepend と同じくモジュール単位で数える）:
  Ca（求心性結合）= このモジュールに依存している**他の**モジュールの数
  Ce（遠心性結合）= このモジュールが依存している**他の**モジュールの数
  I（不安定度）   = Ce / (Ca + Ce)。0 = 安定（頼られるだけ）/ 1 = 不安定（頼るだけ）。Ca = Ce = 0 は null（孤立・0 ではない）
  循環            = モジュールの依存グラフの強連結成分のうち 2 モジュール以上のもの
  A（抽象度）     = 抽象の型の数 / 型の総数。型の宣言が 0 のモジュールは null（0 ではない）
  D（主系列からの距離）= |A + I − 1|。0 = 主系列の上（安定なほど抽象・不安定なほど具体）/ 1 = 端
                    D ≥ zone_d（既定 0.5・config の "zone_d" で変える）で A + I < 1 なら「苦痛ゾーン」
                    （頼られているのに具体で、変えにくい）、A + I > 1 なら「無駄ゾーン」（抽象なのに誰も使わない）
  同じモジュールの中の依存・外部パッケージ（npm・pub・標準ライブラリ）は数えない。

抽象の型の数え方（実体を作れない型を抽象とする。言語ごとの書き方に合わせる）:
  ts/js   抽象 = interface・abstract class   具体 = class・enum   （type の別名は数えない）
  dart    抽象 = abstract class・sealed class（abstract interface class も）   具体 = それ以外の class・enum
          （mixin は混ぜ物なので数えない）
  py      抽象 = ABC・ABCMeta・Protocol を継ぐ class   具体 = それ以外の class
  kotlin  抽象 = interface・abstract class・sealed class/interface   具体 = class・data class・enum class・object
          （companion object は数えない）
  php     抽象 = interface・abstract class   具体 = class・enum   （trait は混ぜ物なので数えない）
  swift   抽象 = protocol   具体 = class・struct・enum・actor   （extension は数えない）

コナーセンス（『ソフトウェアアーキテクチャの基礎』の切り口。機械で近似できる 2 種だけを観測で出す）:
  意味 CoM  識別子の形をした同じ文字列（コレクション名・イベント名・キーなど）が 2 つ以上のモジュールに出るもの。
            度合い = またがるモジュールの数。import の指定・鍵に見える値・言語の決まり文句（utf-8 など）は除く
  位置 CoP  呼ぶ側が順番で合わせる引数が position_params 個（既定 4）以上の関数の宣言。
            py は self と * の後・dart は { } [ ] の中・swift はラベルつきを数えない
  名前・型は import の依存（Ca・Ce）が近似している。アルゴリズム・実行順・タイミング・値・同一性はレビューの観点
  （config の "connascence": {"position_params": 4, "ignore_literals": [...]} で社内の線を変える。exit は変えない）

モジュールの決め方:
  --config の "modules"（または architecture-parity-gate と同じ "layers"）の roots（最長一致）。
  config が無ければ、--root からの相対パスの先頭 --depth 段のディレクトリ（既定 1）。直下のファイルは "(root)"。

言語と import の解き方（拡張子で自動判定・--lang で絞れる）:
  ts/js   import … from '…'・export … from '…'・import('…')・require('…')。相対パスと tsconfig.json の
          compilerOptions.paths（"@/*": ["./src/*"] の形）と config の "aliases" を解く。素の名前は外部
  dart    相対の import / export / part と package:<pubspec の name>/… を lib/ に解く。他の package: は外部
  py      from .x import y（相対）と import a.b / from a.b import c（--root の中に在るものだけ）
  kotlin  各ファイルの package 宣言を集め、import の先頭がそれに一致すれば依存（クラス名は落とす）
  php     各ファイルの namespace 宣言を集め、use の名前空間が一致すれば依存
  swift   ファイル単位の import が無いので、モジュール名（SPM の Sources/<target> など）を import した時だけ依存
  コメントの行（// ・ /* */ ・ #）の中の import は読まない。解けなかった相対の import は「解けない」として分母つきで出す。

案件の文脈（config の "context"）:
  {"context": {"kind": "mobile-app", "stack": "swiftui-firebase", "phase": "mvp", "team": 1}} のような文字列・数・真偽の
  object をそのまま台帳の行に写す。後で「この種類の案件ではこの値が普通」を出すための切り口（中身は案件側が決める）。

baseline（記録済みの循環との比較・既定では合否に使わない）:
  --baseline FILE を付けると、循環を「記録済み」と「記録に無い」に分けて出す。--update-baseline で今の循環を書く。
  記録に載っているのに今は無い循環は ⚠ で出す。
  --gate を付けた時だけ、記録に無い循環で exit 1、記録を増やす書き換えも断る（増やすなら --allow-baseline-growth）。
  ゲートにするかは案件ごとに後で決める（今はどの CI でも付けない）。

usage:
  arch-metrics.py [--root DIR] [--config F] [--lang ts,dart,py,kotlin,php,swift] [--depth N]
                  [--baseline F [--update-baseline [--allow-baseline-growth]]] [--gate] [--json] [--top N]
  arch-metrics.py --self-test
  --json は最後の 1 行に台帳の 1 行（JSON）を出す。`>> <KNOWLEDGE_DIR>/arch-metrics-ledger.jsonl` で貯める。
  リポの名前は出さない（台帳に書く側が足す）。

exit: 0 = 測れた（値に合否を付けない） / 2 = 引数・config・baseline の誤り / 3 = 走査 0 件（測れていない・不明）
      1 = --gate を付けた時だけ: 記録に無い循環・記録を増やす書き換え
"""
import argparse
import json
import os
import re
import subprocess
import sys
import tempfile

LANGS = {
    "ts": (".ts", ".tsx", ".js", ".jsx", ".mjs", ".cjs"),
    "dart": (".dart",),
    "py": (".py",),
    "kotlin": (".kt", ".kts"),
    "php": (".php",),
    "swift": (".swift",),
}
SKIP_DIRS = {"node_modules", ".git", ".next", "dist", "build", "out", "coverage", ".turbo", ".dart_tool",
             "Pods", ".build", "DerivedData", "vendor", "__pycache__", ".venv", "venv", ".gradle"}
TS_EXT_TRY = ("", ".ts", ".tsx", ".js", ".jsx", ".mjs", ".cjs", ".d.ts",
              "/index.ts", "/index.tsx", "/index.js", "/index.jsx")

RE_TS = re.compile(r"""(?:\bimport\s+(?:[^'";]*?\s+from\s+)?|\bexport\s+[^'";]*?\s+from\s+|\bimport\s*\(\s*|\brequire\s*\(\s*)['"]([^'"]+)['"]""")
RE_DART = re.compile(r"""^\s*(?:import|export|part)\s+['"]([^'"]+)['"]""", re.M)
RE_PY_FROM = re.compile(r"^\s*from\s+(\.*)([\w.]*)\s+import\s+([\w*, ()]+)", re.M)
RE_PY_IMPORT = re.compile(r"^\s*import\s+([\w.]+(?:\s*,\s*[\w.]+)*)", re.M)
RE_KT_PKG = re.compile(r"^\s*package\s+([\w.]+)", re.M)
RE_KT_IMPORT = re.compile(r"^\s*import\s+([\w.]+)", re.M)
RE_PHP_NS = re.compile(r"^\s*namespace\s+([\w\\]+)\s*[;{]", re.M)
RE_PHP_USE = re.compile(r"^\s*use\s+(?:function\s+|const\s+)?([\w\\]+)", re.M)
# 型の宣言（抽象度 A のため）。group(1) = 修飾子の並び、group(2) = 種類
RE_T_TS = re.compile(r"^[ \t]*(?:export[ \t]+)?(?:default[ \t]+)?(?:declare[ \t]+)?(abstract[ \t]+)?(class|interface|enum)\b", re.M)
RE_T_DART = re.compile(r"^[ \t]*((?:(?:abstract|sealed|base|final|interface|mixin)[ \t]+)*)(class|mixin|enum)[ \t]+\w", re.M)
RE_T_PY = re.compile(r"^[ \t]*class[ \t]+\w+[ \t]*(?:\(([^)]*)\))?[ \t]*:", re.M)
RE_T_KT = re.compile(r"^[ \t]*((?:(?:public|private|internal|protected|open|final|abstract|sealed|data|inner|value|annotation|enum|fun|expect|actual|companion)[ \t]+)*)(class|interface|object)\b", re.M)
RE_T_PHP = re.compile(r"^[ \t]*((?:(?:abstract|final|readonly)[ \t]+)*)(class|interface|enum|trait)[ \t]+\w", re.M)
RE_T_SWIFT = re.compile(r"^[ \t]*((?:(?:public|private|fileprivate|internal|open|final|indirect|package|@\w+)[ \t]+)*)(protocol|class|struct|enum|actor)[ \t]+(?!func\b|var\b|let\b|subscript\b|init\b)\w", re.M)
RE_SWIFT = re.compile(r"^\s*(?:@\w+(?:\([^)]*\))?\s+)*import\s+(?:(?:struct|class|enum|protocol|func|var|let|typealias)\s+)?(\w+)", re.M)


def strip_comments(src, lang):
    """コメントの中の import を読まないため。文字列の中の // は import の行では稀なので行単位で落とす"""
    if lang == "py":
        return "\n".join("" if l.lstrip().startswith("#") else l for l in src.split("\n"))
    src = re.sub(r"/\*.*?\*/", lambda m: "\n" * m.group(0).count("\n"), src, flags=re.S)
    return "\n".join("" if l.lstrip().startswith("//") else l for l in src.split("\n"))


def lang_of(path, langs):
    for lg in langs:
        if path.endswith(LANGS[lg]):
            return lg
    return None


def walk(root, langs, exclude):
    out = []
    for dp, dns, fns in os.walk(root):
        dns[:] = sorted(d for d in dns if d not in SKIP_DIRS and not d.startswith("."))
        for fn in sorted(fns):
            full = os.path.join(dp, fn)
            rel = os.path.relpath(full, root).replace(os.sep, "/")
            if any(x in rel for x in exclude):
                continue
            lg = lang_of(fn, langs)
            if lg:
                out.append((rel, lg))
    return out


def load_json_loose(path):
    """tsconfig はコメントや末尾のカンマを許すので、落としてから読む。読めなければ None"""
    try:
        with open(path, encoding="utf-8") as f:
            t = f.read()
    except OSError:
        return None
    t = re.sub(r"/\*.*?\*/", "", t, flags=re.S)
    t = re.sub(r'(?m)^\s*//.*$', "", t)
    t = re.sub(r",(\s*[}\]])", r"\1", t)
    try:
        return json.loads(t)
    except ValueError:
        return None


def ts_aliases(root, extra):
    """{"@/": "src/"} の形（接頭辞 → --root からの相対）"""
    al = dict(extra or {})
    tc = load_json_loose(os.path.join(root, "tsconfig.json"))
    if isinstance(tc, dict):
        co = tc.get("compilerOptions") or {}
        base = (co.get("baseUrl") or ".").strip("./")
        for k, v in (co.get("paths") or {}).items():
            if not (isinstance(v, list) and v and k.endswith("*") and str(v[0]).endswith("*")):
                continue
            tgt = os.path.normpath(os.path.join(base, v[0][:-1])).replace(os.sep, "/")
            al.setdefault(k[:-1], "" if tgt == "." else tgt.rstrip("/") + "/")
    return al


class Resolver:
    def __init__(self, root, files, cfg):
        self.root = root
        self.files = {rel for rel, _ in files}
        self.aliases = ts_aliases(root, cfg.get("aliases"))
        self.pub = None
        try:
            with open(os.path.join(root, "pubspec.yaml"), encoding="utf-8") as f:
                m = re.search(r"^name:\s*([\w]+)", f.read(), re.M)
                self.pub = m.group(1) if m else None
        except OSError:
            pass
        self.pkg = {}  # kotlin package / php namespace → [rel]
        self.swift_modules = set()

    def ts_try(self, base):
        base = os.path.normpath(base).replace(os.sep, "/")
        cands = [base]
        # ESM（NodeNext）は .ts を './x.js' と書く。拡張子を外した名前でも探す
        stem, ext = os.path.splitext(base)
        if ext in (".js", ".jsx", ".mjs", ".cjs"):
            cands.append(stem)
        for c in cands:
            for e in TS_EXT_TRY:
                if c + e in self.files:
                    return c + e
        # .json などソースでないファイルも、在れば行き先のモジュールは決まる
        if os.path.isfile(os.path.join(self.root, base)):
            return base
        return None

    def resolve(self, rel, lg, spec):
        """(解けた先の rel | None, 内部のつもりか)。外部は (None, False)"""
        d = os.path.dirname(rel)
        if lg == "ts":
            if spec.startswith("."):
                return self.ts_try(os.path.join(d, spec)), True
            for pre, tgt in sorted(self.aliases.items(), key=lambda kv: -len(kv[0])):
                if spec.startswith(pre):
                    return self.ts_try(tgt + spec[len(pre):]), True
            return None, False
        if lg == "dart":
            if spec.startswith("dart:"):
                return None, False
            if spec.startswith("package:"):
                if self.pub and spec.startswith("package:%s/" % self.pub):
                    t = "lib/" + spec[len("package:%s/" % self.pub):]
                    return (t if t in self.files else None), True
                return None, False
            t = os.path.normpath(os.path.join(d, spec)).replace(os.sep, "/")
            return (t if t in self.files else None), True
        return None, False

    def py_resolve(self, rel, dots, mod, names):
        out, internal = [], bool(dots)
        if dots:
            base = os.path.dirname(rel)
            for _ in range(len(dots) - 1):
                base = os.path.dirname(base)
            parts = [p for p in mod.split(".") if p]
        else:
            base, parts = "", mod.split(".")
        cands = []
        if parts:
            p = "/".join([base] + parts if base else parts)
            cands.append(p)
        else:
            for n in names:
                cands.append((base + "/" if base else "") + n)
        for c in cands:
            hit = None
            for t in (c + ".py", c + "/__init__.py"):
                if t in self.files:
                    hit = t
                    break
            if hit:
                out.append(hit)
                internal = True
        return out, internal


def count_types(text, lg):
    """(抽象の型の数, 型の総数)。抽象 = 実体を作れない型（interface / protocol / abstract・sealed class）"""
    ab = tot = 0
    if lg == "ts":
        for m in RE_T_TS.finditer(text):
            tot += 1
            ab += 1 if (m.group(2) == "interface" or m.group(1)) else 0
    elif lg == "dart":
        for m in RE_T_DART.finditer(text):
            mods = m.group(1).split()
            if m.group(2) == "mixin":
                continue  # mixin は単独の型でなく混ぜ物。数えない
            tot += 1
            ab += 1 if ("abstract" in mods or "sealed" in mods) else 0
    elif lg == "py":
        for m in RE_T_PY.finditer(text):
            tot += 1
            ab += 1 if re.search(r"\b(ABC|Protocol|ABCMeta)\b", m.group(1) or "") else 0
    elif lg == "kotlin":
        for m in RE_T_KT.finditer(text):
            mods = m.group(1).split()
            if m.group(2) == "object" and "companion" in mods:
                continue
            tot += 1
            ab += 1 if (m.group(2) == "interface" or "abstract" in mods or "sealed" in mods) else 0
    elif lg == "php":
        for m in RE_T_PHP.finditer(text):
            if m.group(2) == "trait":
                continue  # trait は混ぜ物。数えない
            tot += 1
            ab += 1 if (m.group(2) == "interface" or "abstract" in m.group(1).split()) else 0
    elif lg == "swift":
        for m in RE_T_SWIFT.finditer(text):
            tot += 1
            ab += 1 if m.group(2) == "protocol" else 0
    return ab, tot


# ── コナーセンス（機械で近似できる 2 種だけ。他はレビューの観点に回す）
RE_IMPORTISH = re.compile(r"^[ \t]*(?:import|export[^\n]*\bfrom|from[ \t]+\S+[ \t]+import|part|library|package|namespace|use|require_once|require|include)\b[^\n]*$", re.M)
RE_CALL_SPEC = re.compile(r"""\b(?:require|import)\s*\(\s*['"][^'"]*['"]\s*\)""")
RE_LITERAL = re.compile(r"""(['"])([A-Za-z_][\w.:/-]{2,39})\1""")
RE_TOKENISH = re.compile(r"(?=[A-Za-z0-9_-]*\d)(?=[A-Za-z0-9_-]*[A-Za-z])[A-Za-z0-9_-]{20,}")
# 言語やライブラリの決まり文句。社内のモジュール同士の取り決めではないので CoM に数えない（config で足せる）
COMMON_LITERALS = {"__main__", "__name__", "utf-8", "utf8", "UTF-8", "ascii", "store_true", "store_false", "append",
                   "node_modules", "application/json", "text/plain", "text/html", "GET", "POST", "PUT", "PATCH",
                   "DELETE", "true", "false", "null", "none", "None", "undefined", "string", "number", "boolean",
                   "object", "function", "default", "error", "replace", "strict", "ignore"}
KEYWORDS = {"if", "for", "while", "switch", "catch", "return", "function", "fun", "func", "def", "with", "when",
            "super", "this", "new", "await", "typeof", "sizeof", "assert", "print", "elif", "guard", "init", "constructor"}


def literals_of(text):
    """意味のコナーセンス（CoM）の候補: 識別子の形をした文字列リテラル。import の行と、鍵に見えるものは除く"""
    t = RE_CALL_SPEC.sub("", RE_IMPORTISH.sub("", text))
    out = []
    for m in RE_LITERAL.finditer(t):
        v = m.group(2)
        if v in COMMON_LITERALS or RE_TOKENISH.search(v):
            continue
        out.append(v)
    return out


def _close_paren(text, i):
    """text[i] == '(' の対の ')' の位置。見つからなければ -1"""
    depth = 0
    for j in range(i, min(len(text), i + 4000)):
        c = text[j]
        if c in "([{<" and not (c == "<" and text[j - 1:j] in (" ", "=")):
            depth += 1 if c in "([{" else 0
        if c in ")]}":
            depth -= 1
            if depth == 0:
                return j
    return -1


def _split_top(params):
    parts, depth, cur = [], 0, ""
    for c in params:
        if c in "([{<":
            depth += 1
        elif c in ")]}>":
            depth -= 1
        if c == "," and depth == 0:
            parts.append(cur.strip())
            cur = ""
        else:
            cur += c
    if cur.strip():
        parts.append(cur.strip())
    return parts


def positional_count(params, lg):
    """位置のコナーセンス（CoP）: 呼ぶ側が順番で合わせる引数の数"""
    if lg == "dart":
        params = re.split(r"[{\[]", params, maxsplit=1)[0]  # { } と [ ] の中は名前つき・省略可
    parts = _split_top(params)
    if lg == "py":
        n = 0
        for p in parts:
            name = p.split(":")[0].split("=")[0].strip()
            if name.startswith("*") or name == "/":
                if name.startswith("*"):
                    break
                continue
            if name in ("self", "cls"):
                continue
            n += 1
        return n
    if lg == "swift":
        return sum(1 for p in parts if p.startswith("_ "))  # ラベル無し（_）の引数だけが位置で合わせる
    return len(parts)


RE_FN = {
    "py": re.compile(r"^[ \t]*(?:async[ \t]+)?def[ \t]+(\w+)[ \t]*\(", re.M),
    "kotlin": re.compile(r"\bfun[ \t]+(?:<[^>]*>[ \t]*)?(?:[\w.]+\.)?(\w+)[ \t]*\(", re.M),
    "php": re.compile(r"\bfunction[ \t]+&?(\w+)[ \t]*\(", re.M),
    "swift": re.compile(r"\bfunc[ \t]+(\w+)[ \t]*(?:<[^>]*>)?[ \t]*\(", re.M),
    "ts": re.compile(r"(?:\bfunction[ \t]*\*?[ \t]*(\w+)[ \t]*(?:<[^>]*>)?[ \t]*\(|^[ \t]*(?:(?:export|public|private|protected|static|async|readonly|override|abstract|const|let)[ \t]+)*(\w+)[ \t]*(?:=[ \t]*(?:async[ \t]*)?)?(?:<[^>]*>)?\()", re.M),
    "dart": re.compile(r"^[ \t]*(?:[\w<>?,\[\] ]+[ \t]+)?(\w+)[ \t]*(?:<[^>]*>)?\(", re.M),
}


def positional_functions(text, lg, threshold):
    """引数を threshold 個以上、位置で受ける関数の (名前, 数)"""
    out = []
    for m in RE_FN[lg].finditer(text):
        name = next((g for g in m.groups() if g), None)
        if not name or name in KEYWORDS:
            continue
        o = m.end() - 1
        c = _close_paren(text, o)
        if c < 0:
            continue
        if lg in ("ts", "dart"):
            # 宣言だけを拾う（呼び出しを除く）: 閉じ括弧の後が本体・=>・型注釈
            after = text[c + 1:c + 200].lstrip()
            if not (after.startswith(("{", "=>", "async", ":")) or (lg == "dart" and after.startswith(";") and False)):
                continue
            if lg == "ts" and after.startswith(":") and not re.match(r":[^;=()]*?(\{|=>)", after):
                continue
        n = positional_count(text[o + 1:c], lg)
        if n >= threshold:
            out.append((name, n))
    return out


def module_of(rel, cfg_mods, depth):
    if cfg_mods:
        best, blen = None, -1
        for name, roots in cfg_mods.items():
            for r in roots:
                r = r.strip("/")
                if (rel == r or rel.startswith(r + "/")) and len(r) > blen:
                    best, blen = name, len(r)
        return best  # どの root にも当たらないファイルは数えない
    parts = rel.split("/")[:-1]
    return "/".join(parts[:depth]) if parts else "(root)"


def scan(root, langs, cfg, depth):
    exclude = cfg.get("exclude") or []
    files = walk(root, langs, exclude)
    res = Resolver(root, files, cfg)
    cfg_mods = None
    src_mods = cfg.get("modules") or cfg.get("layers")
    if src_mods:
        cfg_mods = {k: (v.get("roots") if isinstance(v, dict) else v) for k, v in src_mods.items()}
    texts = {}
    for rel, lg in files:
        try:
            with open(os.path.join(root, rel), encoding="utf-8", errors="replace") as f:
                texts[rel] = strip_comments(f.read(), lg)
        except OSError:
            texts[rel] = ""
        if lg == "kotlin":
            m = RE_KT_PKG.search(texts[rel])
            if m:
                res.pkg.setdefault(("kotlin", m.group(1)), []).append(rel)
        elif lg == "php":
            m = RE_PHP_NS.search(texts[rel])
            if m:
                res.pkg.setdefault(("php", m.group(1).strip("\\")), []).append(rel)
    mod = {rel: module_of(rel, cfg_mods, depth) for rel, _ in files}
    if "swift" in langs:
        # swift はモジュール名で import する。config のモジュール名か、Sources/<target> の target 名
        for rel, lg in files:
            if lg == "swift" and mod[rel]:
                res.swift_modules.add(mod[rel].split("/")[-1])
    edges = {}   # (from_mod, to_mod) → 件数（ファイル単位の import の数）
    n_imports, unresolved = 0, []

    def add(a, b):
        ma, mb = mod.get(a), mod.get(b)
        if ma and mb and ma != mb:
            edges[(ma, mb)] = edges.get((ma, mb), 0) + 1

    for rel, lg in files:
        t = texts[rel]
        if mod[rel] is None:
            continue
        if lg in ("ts", "dart"):
            for m in (RE_TS if lg == "ts" else RE_DART).finditer(t):
                n_imports += 1
                tgt, internal = res.resolve(rel, lg, m.group(1))
                if tgt:
                    add(rel, tgt)
                elif internal:
                    unresolved.append({"file": rel, "import": m.group(1)})
        elif lg == "py":
            for m in RE_PY_FROM.finditer(t):
                n_imports += 1
                names = [n.strip(" ()") for n in m.group(3).split(",") if n.strip(" ()") not in ("", "*")]
                hits, internal = res.py_resolve(rel, m.group(1), m.group(2), names)
                for h in hits:
                    add(rel, h)
                if internal and not hits:
                    unresolved.append({"file": rel, "import": m.group(1) + m.group(2)})
            for m in RE_PY_IMPORT.finditer(t):
                for name in m.group(1).split(","):
                    n_imports += 1
                    hits, _ = res.py_resolve(rel, "", name.strip(), [])
                    for h in hits:
                        add(rel, h)
        elif lg in ("kotlin", "php"):
            pat = RE_KT_IMPORT if lg == "kotlin" else RE_PHP_USE
            sep = "." if lg == "kotlin" else "\\"
            for m in pat.finditer(t):
                n_imports += 1
                name = m.group(1).strip("\\")
                parts = name.split(sep)
                for k in range(len(parts) - 1, 0, -1):
                    hit = res.pkg.get((lg, sep.join(parts[:k])))
                    if hit:
                        for h in hit:
                            add(rel, h)
                        break
        elif lg == "swift":
            for m in RE_SWIFT.finditer(t):
                n_imports += 1
                name = m.group(1)
                if name in res.swift_modules:
                    for other, olg in files:
                        if olg == "swift" and mod[other] and mod[other].split("/")[-1] == name:
                            add(rel, other)
                            break
    modules = sorted({m for m in mod.values() if m})
    types = {m: [0, 0] for m in modules}  # モジュール → [抽象, 総数]
    con = cfg.get("connascence") or {}
    threshold = con.get("position_params", 4)
    ignore = set(con.get("ignore_literals") or [])
    lit_mods, lit_n, cop = {}, {}, []
    for rel, lg in files:
        if mod[rel]:
            ab, tot = count_types(texts[rel], lg)
            types[mod[rel]][0] += ab
            types[mod[rel]][1] += tot
            for v in literals_of(texts[rel]):
                if v in ignore:
                    continue
                lit_mods.setdefault(v, set()).add(mod[rel])
                lit_n[v] = lit_n.get(v, 0) + 1
            for name, n in positional_functions(texts[rel], lg, threshold):
                cop.append({"module": mod[rel], "file": rel, "function": name, "positional": n})
    meaning = sorted(({"literal": v, "modules": sorted(ms), "degree": len(ms), "occurrences": lit_n[v]}
                      for v, ms in lit_mods.items() if len(ms) >= 2),
                     key=lambda x: (-x["degree"], -x["occurrences"], x["literal"]))
    conn = {"meaning": meaning, "position": sorted(cop, key=lambda x: (-x["positional"], x["file"], x["function"])),
            "position_params": threshold}
    return files, mod, modules, edges, n_imports, unresolved, types, conn


def zone_of(a, i, d, zone_d):
    if d is None or d < zone_d:
        return None
    return "pain" if a + i < 1 else "useless"


def metrics(modules, edges, types=None, zone_d=0.5):
    out_n = {m: set() for m in modules}
    in_n = {m: set() for m in modules}
    for (a, b) in edges:
        out_n[a].add(b)
        in_n[b].add(a)
    rows = []
    for m in modules:
        ca, ce = len(in_n[m]), len(out_n[m])
        i = round(ce / (ca + ce), 3) if ca + ce else None
        ab, tot = (types or {}).get(m, [0, 0])
        a = round(ab / tot, 3) if tot else None
        d = round(abs(a + i - 1), 3) if a is not None and i is not None else None
        rows.append({"name": m, "ca": ca, "ce": ce, "i": i, "types": tot, "abstract": ab, "a": a, "d": d,
                     "zone": zone_of(a, i, d, zone_d)})
    return rows, out_n


def cycles_of(modules, out_n):
    """Tarjan の強連結成分。2 モジュール以上のものを、名前の順に並べて返す"""
    idx, low, on, st, res, n = {}, {}, set(), [], [], [0]
    sys.setrecursionlimit(max(10000, len(modules) * 4))

    def sc(v):
        idx[v] = low[v] = n[0]
        n[0] += 1
        st.append(v)
        on.add(v)
        for w in sorted(out_n[v]):
            if w not in idx:
                sc(w)
                low[v] = min(low[v], low[w])
            elif w in on:
                low[v] = min(low[v], idx[w])
        if low[v] == idx[v]:
            comp = []
            while True:
                w = st.pop()
                on.discard(w)
                comp.append(w)
                if w == v:
                    break
            if len(comp) > 1:
                res.append(sorted(comp))

    for v in modules:
        if v not in idx:
            sc(v)
    return sorted(res)


def load_baseline(path):
    with open(path, encoding="utf-8") as f:
        b = json.load(f)
    cyc = b.get("cycles")
    if not isinstance(cyc, list) or not all(isinstance(c, list) for c in cyc):
        raise ValueError("cycles が配列の配列でない")
    return [sorted(c) for c in cyc]


def classify(cycles, base):
    """新しい循環（baseline のどれかの部分集合でない）と、もう無い baseline の循環"""
    new = [c for c in cycles if not any(set(c) <= set(b) for b in base)]
    stale = [b for b in base if not any(set(b) & set(c) for c in cycles)]
    return new, stale


def git_sha(root):
    try:
        r = subprocess.run(["git", "-C", root, "rev-parse", "--short", "HEAD"], capture_output=True, text=True, timeout=10)
        return r.stdout.strip() or None if r.returncode == 0 else None
    except (OSError, subprocess.SubprocessError):
        return None


def run(o):
    langs = [l for l in o.lang.split(",") if l]
    bad = [l for l in langs if l not in LANGS]
    if bad:
        print("❗ 知らない言語: {}（使える: {}）".format(",".join(bad), ",".join(LANGS)), file=sys.stderr)
        return 2
    if o.depth < 1:
        print("❗ --depth は 1 以上", file=sys.stderr)
        return 2
    if not os.path.isdir(o.root):
        print("❗ --root が無い: {}".format(o.root), file=sys.stderr)
        return 2
    if (o.update_baseline or o.allow_baseline_growth) and not o.baseline:
        print("❗ --update-baseline / --allow-baseline-growth は --baseline と一緒に使う", file=sys.stderr)
        return 2
    cfg = {}
    if o.config:
        try:
            with open(o.config, encoding="utf-8") as f:
                cfg = json.load(f)
            if not isinstance(cfg, dict):
                raise ValueError("最上位が object でない")
        except (OSError, ValueError) as e:
            print("❗ config が読めない: {}（{}）".format(o.config, e), file=sys.stderr)
            return 2
    ctx = cfg.get("context", {})
    if not isinstance(ctx, dict) or not all(isinstance(v, (str, int, float, bool)) for v in ctx.values()):
        print("❗ config の context は文字列・数・真偽だけの object", file=sys.stderr)
        return 2
    zone_d = cfg.get("zone_d", 0.5)
    if not isinstance(zone_d, (int, float)) or not 0 < zone_d <= 1:
        print("❗ config の zone_d は 0 より大きく 1 以下の数: {}".format(zone_d), file=sys.stderr)
        return 2
    con_cfg = cfg.get("connascence") or {}
    if not isinstance(con_cfg, dict) or not isinstance(con_cfg.get("position_params", 4), int) \
            or con_cfg.get("position_params", 4) < 2 or not isinstance(con_cfg.get("ignore_literals", []), list):
        print("❗ config の connascence は {\"position_params\": 2 以上の整数, \"ignore_literals\": [...]}", file=sys.stderr)
        return 2
    files, mod, modules, edges, n_imp, unresolved, types, conn = scan(o.root, langs, cfg, o.depth)
    if not files:
        print("❓ arch-metrics: 走査 0 件（{} の拡張子のファイルが無い・--root / --lang を確かめる）— 合格と言わない".format(",".join(langs)))
        return 3
    rows, out_n = metrics(modules, edges, types, zone_d)
    cop_by = {}
    for f in conn["position"]:
        cop_by[f["module"]] = cop_by.get(f["module"], 0) + 1
    com_by = {}
    for x in conn["meaning"]:
        for mname in x["modules"]:
            com_by[mname] = com_by.get(mname, 0) + 1
    for r in rows:
        r["con_meaning"] = com_by.get(r["name"], 0)
        r["con_position"] = cop_by.get(r["name"], 0)
    cycles = cycles_of(modules, out_n)
    counted = sum(1 for r in files if mod[r[0]])
    base, new, stale = None, cycles, []
    if o.baseline and not (o.update_baseline and not os.path.exists(o.baseline)):
        try:
            base = load_baseline(o.baseline)
        except (OSError, ValueError) as e:
            print("❗ baseline が読めない: {}（{}）— 「既知 0・新規 0」に倒さない".format(o.baseline, e), file=sys.stderr)
            return 2
        new, stale = classify(cycles, base)

    by_lang = {}
    for _, lg in files:
        by_lang[lg] = by_lang.get(lg, 0) + 1
    print("arch-metrics: 走査 {} ファイル（{}）のうちモジュールに属す {}・モジュール {} 個・import {} 件のうちモジュール間の依存 {} 本（{} 組）".format(
        len(files), ", ".join("{} {}".format(k, v) for k, v in sorted(by_lang.items())), counted, len(modules),
        n_imp, sum(edges.values()), len(edges)))
    top = sorted(rows, key=lambda r: (-(r["ca"] + r["ce"]), r["name"]))[:o.top]
    if top:
        f2 = lambda v: "-" if v is None else "{:.2f}".format(v)
        print("  {:<32} {:>4} {:>4} {:>6} {:>9} {:>6} {:>6}".format("module", "Ca", "Ce", "I", "型(抽象)", "A", "D"))
        for r in top:
            print("  {:<32} {:>4} {:>4} {:>6} {:>9} {:>6} {:>6}{}".format(
                r["name"][:32], r["ca"], r["ce"], f2(r["i"]), "{}({})".format(r["types"], r["abstract"]),
                f2(r["a"]), f2(r["d"]), {"pain": "  ⚠ 苦痛ゾーン", "useless": "  ⚠ 無駄ゾーン"}.get(r["zone"], "")))
        if len(rows) > len(top):
            print("  …ほか {} 個（--top で増やす・--json で全部）".format(len(rows) - len(top)))
    ds = [r["d"] for r in rows if r["d"] is not None]
    n_types = sum(r["types"] for r in rows)
    print("主系列からの距離 D: 測れたモジュール {} / {} 個（型 {} 個・うち抽象 {}）・平均 {}・苦痛ゾーン {} 個・無駄ゾーン {} 個（D ≥ {}）".format(
        len(ds), len(rows), n_types, sum(r["abstract"] for r in rows),
        "{:.2f}".format(sum(ds) / len(ds)) if ds else "-",
        sum(1 for r in rows if r["zone"] == "pain"), sum(1 for r in rows if r["zone"] == "useless"), zone_d))
    if not n_types:
        print("❓ 型の宣言が 0 個（抽象度 A は測れない・0 ではない）")
    print("コナーセンス（観測）: モジュールをまたぐ同じ値の文字列（意味）{} 種・位置で受ける引数が {} 個以上の関数（位置）{} 個".format(
        len(conn["meaning"]), conn["position_params"], len(conn["position"])))
    for x in conn["meaning"][:5]:
        print("  意味 '{}' — {} モジュール・{} か所（{}）".format(x["literal"], x["degree"], x["occurrences"], ", ".join(x["modules"][:4])))
    for f in conn["position"][:5]:
        print("  位置 {}:{} — 位置で受ける引数 {} 個".format(f["file"], f["function"], f["positional"]))
    for u in unresolved[:20]:
        print("❓ {} — 解けない import '{}'（内部のはずの参照・依存に数えていない）".format(u["file"], u["import"]))
    if unresolved:
        print("❓ 解けない import {} 件（依存の数が実際より少ない可能性）".format(len(unresolved)))
    for c in cycles:
        if base is None:
            mark = "❌ 循環" if o.gate else "· 循環"
        elif c in new:
            mark = "❌ 記録に無い循環" if o.gate else "· 記録に無い循環"
        else:
            mark = "· 記録済みの循環"
        print("{}: {}".format(mark, " ⇄ ".join(c)))
    for s in stale:
        print("⚠ baseline の循環がもう無い: {}（--update-baseline で刈る）".format(" ⇄ ".join(s)))
    print("循環 {} 個（モジュール {} 個に関わる）{}".format(
        len(cycles), len({m for c in cycles for m in c}),
        "・うち記録に無い循環 {} 個".format(len(new)) if base is not None else ""))
    if not o.gate:
        print("（測って記録するだけ。合否は付けない）")

    rc = 1 if new and o.gate else 0
    if o.update_baseline:
        old = base if base is not None else (load_baseline(o.baseline) if os.path.exists(o.baseline) else [])
        grow, _ = classify(cycles, old) if os.path.exists(o.baseline) else (cycles, [])
        if grow and os.path.exists(o.baseline) and o.gate and not o.allow_baseline_growth:
            print("❌ baseline を増やす書き換えは断る（新しい循環 {} 個）。循環を切るか、理由を PR に書いて --allow-baseline-growth".format(len(grow)))
            return 1
        with open(o.baseline, "w", encoding="utf-8") as f:
            json.dump({"version": 1, "cycles": cycles, "counts": {"cycles": len(cycles)}}, f, ensure_ascii=False, indent=2)
            f.write("\n")
        print("baseline を書いた: {}（循環 {} 個）".format(o.baseline, len(cycles)))
        rc = 0
    if o.json:
        print(json.dumps({
            "tool": "arch-metrics", "v": 4, "sha": git_sha(o.root), "langs": sorted(by_lang),
            "scanned": {"files": len(files), "in_modules": counted, "modules": len(modules), "imports": n_imp,
                        "edges": sum(edges.values()), "module_pairs": len(edges), "unresolved": len(unresolved),
                        "types": n_types, "modules_with_d": len(ds)},
            "zone_d": zone_d, "context": ctx, "gate": bool(o.gate),
            "connascence": {"meaning": conn["meaning"][:50], "meaning_total": len(conn["meaning"]),
                            "position": conn["position"][:50], "position_total": len(conn["position"]),
                            "position_params": conn["position_params"]},
            "cycles": cycles, "new_cycles": new, "modules": rows,
        }, ensure_ascii=False))
    return rc


def self_test():
    me = os.path.abspath(__file__)
    results = []

    def case(name, ok, detail=""):
        results.append((name, bool(ok), detail))

    def cli(args):
        p = subprocess.run([sys.executable, me] + args, capture_output=True, text=True, timeout=60)
        return p.returncode, p.stdout + p.stderr

    def ledger(out):
        return json.loads(out.strip().splitlines()[-1])

    def w(root, rel, text):
        full = os.path.join(root, rel)
        os.makedirs(os.path.dirname(full), exist_ok=True)
        with open(full, "w", encoding="utf-8") as f:
            f.write(text)

    with tempfile.TemporaryDirectory() as T:
        # ── TS: 非循環。ui → domain ← infra、相対・tsconfig の別名・外部パッケージ・コメントの中の import
        ts = os.path.join(T, "ts")
        w(ts, "tsconfig.json", '{\n  // コメント\n  "compilerOptions": {"baseUrl": ".", "paths": {"@/*": ["./src/*"]},},\n}\n')
        w(ts, "src/domain/user.ts", "export type User = { id: string };\n")
        w(ts, "src/domain/index.ts", "export * from './user';\n")
        w(ts, "src/infra/repo.ts", "import { User } from '../domain';\nimport fs from 'node:fs';\n// import x from '../ui/page';\n/* import y from '../ui/page' */\n")
        w(ts, "src/ui/page.tsx", "import type { User } from '@/domain/user';\nimport React from 'react';\nconst r = require('../infra/repo');\n")
        w(ts, "src/infra/esm.ts", "import { User } from '../domain/user.js';\nimport spec from '../domain/spec.json';\n")
        w(ts, "src/domain/spec.json", "{}\n")
        rc, out = cli(["--root", ts, "--depth", "2", "--json"])
        js = ledger(out)
        m = {r["name"]: r for r in js["modules"]}
        case("TS 非循環: 相対・tsconfig の別名・require・ESM の './x.js'・.json を解き、外部とコメントは数えない → exit 0",
             rc == 0 and js["cycles"] == [] and js["scanned"]["module_pairs"] == 3 and js["scanned"]["unresolved"] == 0, out)
        case("Ca / Ce / I（domain は頼られるだけ = 0、ui は頼るだけ = 1）",
             m["src/domain"]["ca"] == 2 and m["src/domain"]["ce"] == 0 and m["src/domain"]["i"] == 0
             and m["src/ui"]["i"] == 1 and m["src/infra"]["ca"] == 1 and m["src/infra"]["ce"] == 1
             and m["src/infra"]["i"] == 0.5, js["modules"])
        case("ファイル数・モジュール数を分母つきで出す",
             js["scanned"]["files"] == 5 and js["scanned"]["modules"] == 3 and "走査 5 ファイル" in out, out)
        # 解けない相対の import は「解けない」として出す（依存に数えない）
        w(ts, "src/ui/broken.ts", "import x from './nope';\n")
        rc, out = cli(["--root", ts, "--depth", "2", "--json"])
        case("解けない相対の import は ❓ と件数で出し、exit は変えない",
             rc == 0 and ledger(out)["scanned"]["unresolved"] == 1 and "./nope" in out, out)
        os.remove(os.path.join(ts, "src/ui/broken.ts"))

        # ── 循環: domain が ui を import すると ui → infra → domain → ui
        w(ts, "src/domain/bad.ts", "import { Page } from '../ui/page';\n")
        rc, out = cli(["--root", ts, "--depth", "2", "--json"])
        js = ledger(out)
        case("既定は測って記録するだけ: 循環を見つけても exit 0",
             rc == 0 and js["cycles"] == [["src/domain", "src/infra", "src/ui"]] and js["gate"] is False
             and "合否は付けない" in out and "❌" not in out, out)
        rc, out = cli(["--root", ts, "--depth", "2", "--gate"])
        case("--gate を付けた時だけ循環で exit 1（ゲートにする時の用意）", rc == 1 and "❌ 循環" in out, out)

        # ── baseline と ratchet
        bl = os.path.join(T, "arch-baseline.json")
        rc, out = cli(["--root", ts, "--depth", "2", "--baseline", bl])
        case("--baseline を指定して不在なら exit 2（既知 0 に倒さない）", rc == 2, out)
        rc, out = cli(["--root", ts, "--depth", "2", "--baseline", bl, "--update-baseline"])
        case("初回の --update-baseline は今ある循環を凍らせて exit 0", rc == 0 and os.path.exists(bl), out)
        rc, out = cli(["--root", ts, "--depth", "2", "--baseline", bl])
        case("baseline に載った循環は「記録済み」と出す", rc == 0 and "· 記録済みの循環" in out, out)
        w(ts, "src/lib/a.ts", "import b from '../tool/b';\n")
        w(ts, "src/tool/b.ts", "import a from '../lib/a';\n")
        rc, out = cli(["--root", ts, "--depth", "2", "--baseline", bl])
        case("記録に無い循環は既定では印だけ（exit 0）", rc == 0 and "· 記録に無い循環: src/lib ⇄ src/tool" in out, out)
        rc, out = cli(["--root", ts, "--depth", "2", "--baseline", bl, "--gate"])
        case("--gate なら記録に無い循環で exit 1", rc == 1 and "❌ 記録に無い循環" in out, out)
        rc, out = cli(["--root", ts, "--depth", "2", "--baseline", bl, "--update-baseline", "--gate"])
        case("--gate では記録を増やす書き換えを断る（exit 1）", rc == 1 and "断る" in out, out)
        rc, out = cli(["--root", ts, "--depth", "2", "--baseline", bl, "--update-baseline", "--gate", "--allow-baseline-growth"])
        with open(bl, encoding="utf-8") as f:
            grown = json.load(f)["counts"]["cycles"]
        case("--allow-baseline-growth を付ければ増やせる（痕跡が diff に残る）", rc == 0 and grown == 2, out)
        # 代替手順: 案内どおり循環を切れば通り、もう無い循環は ⚠ で刈るよう促す
        os.remove(os.path.join(ts, "src/domain/bad.ts"))
        os.remove(os.path.join(ts, "src/tool/b.ts"))
        rc, out = cli(["--root", ts, "--depth", "2", "--baseline", bl])
        case("案内どおり循環を切ると exit 0、もう無い循環は ⚠ で出す", rc == 0 and out.count("⚠ baseline の循環がもう無い") == 2, out)
        rc, out = cli(["--root", ts, "--depth", "2", "--baseline", bl, "--update-baseline"])
        with open(bl, encoding="utf-8") as f:
            shrunk = json.load(f)["counts"]["cycles"]
        case("減らす書き換えは許す", rc == 0 and shrunk == 0, out)
        w(T, "broken.json", "{")
        rc, out = cli(["--root", ts, "--baseline", os.path.join(T, "broken.json")])
        case("壊れた baseline は exit 2", rc == 2, out)

        # ── config のモジュール（architecture-parity-gate と同じ layers の形を読む）
        cfgp = os.path.join(T, "cfg.json")
        w(T, "cfg.json", json.dumps({"layers": {"core": {"roots": ["src/domain", "src/infra"]}, "app": {"roots": ["src/ui"]}},
                                     "exclude": ["/lib/"]}))
        rc, out = cli(["--root", ts, "--config", cfgp, "--json"])
        js = ledger(out)
        m = {r["name"]: r for r in js["modules"]}
        case("config の layers の roots でモジュールを決め、どれにも当たらないファイルは数えない",
             rc == 0 and sorted(m) == ["app", "core"] and m["app"]["ce"] == 1 and m["core"]["ca"] == 1
             and js["scanned"]["in_modules"] == 5, js)
        w(T, "bad-cfg.json", "[1]")
        rc, out = cli(["--root", ts, "--config", os.path.join(T, "bad-cfg.json")])
        case("object でない config は exit 2", rc == 2, out)

        # ── Dart: package:<自分>/ と相対を lib/ に解く。他の package: と dart: は外部
        dt = os.path.join(T, "dart")
        w(dt, "pubspec.yaml", "name: sample_app\n")
        w(dt, "lib/data/repo.dart", "import 'package:sample_app/domain/user.dart';\nimport 'package:http/http.dart';\n")
        w(dt, "lib/domain/user.dart", "import 'dart:core';\nimport '../data/repo.dart';\n")
        w(dt, "lib/ui/home.dart", "export '../domain/user.dart';\n")
        rc, out = cli(["--root", dt, "--depth", "2", "--json"])
        js = ledger(out)
        case("Dart: 自分の package: と相対を解き、data ⇄ domain の循環を見つける",
             rc == 0 and js["cycles"] == [["lib/data", "lib/domain"]] and js["scanned"]["module_pairs"] == 3, out)

        # ── Python: 相対の from と、--root の中の絶対 import
        py = os.path.join(T, "py")
        w(py, "app/__init__.py", "")
        w(py, "app/api/__init__.py", "")
        w(py, "app/api/routes.py", "from ..svc import billing\nimport os\n# from ..db import nope\n")
        w(py, "app/svc/__init__.py", "")
        w(py, "app/svc/billing.py", "from app.db.models import Invoice\n")
        w(py, "app/db/models.py", "import json\n")
        rc, out = cli(["--root", py, "--depth", "2", "--lang", "py", "--json"])
        m = {r["name"]: r for r in ledger(out)["modules"]}
        case("Python: 相対と --root の中の絶対 import を解き、標準ライブラリとコメントは数えない",
             rc == 0 and m["app/api"]["ce"] == 1 and m["app/svc"]["ca"] == 1 and m["app/svc"]["ce"] == 1
             and m["app/db"]["ca"] == 1, ledger(out)["modules"])

        # ── Kotlin: package 宣言と import の突き合わせ
        kt = os.path.join(T, "kt")
        w(kt, "feature/Home.kt", "package com.x.feature\nimport com.x.core.Repo\nimport androidx.compose.Foo\n")
        w(kt, "core/Repo.kt", "package com.x.core\nclass Repo\n")
        rc, out = cli(["--root", kt, "--lang", "kotlin", "--json"])
        m = {r["name"]: r for r in ledger(out)["modules"]}
        case("Kotlin: package 宣言に一致する import だけを依存にする",
             rc == 0 and m["feature"]["ce"] == 1 and m["core"]["ca"] == 1, ledger(out)["modules"])

        # ── PHP: namespace 宣言と use の突き合わせ
        php = os.path.join(T, "php")
        w(php, "src/Http/Controller.php", "<?php\nnamespace App\\Http;\nuse App\\Domain\\Order;\nuse Psr\\Log\\LoggerInterface;\n")
        w(php, "src/Domain/Order.php", "<?php\nnamespace App\\Domain;\nuse App\\Http\\Controller;\n")
        rc, out = cli(["--root", php, "--depth", "2", "--lang", "php", "--json"])
        case("PHP: namespace に一致する use を依存にし、Http ⇄ Domain の循環を見つける",
             rc == 0 and ledger(out)["cycles"] == [["src/Domain", "src/Http"]], out)

        # ── Swift: SPM の target 名を import した時だけ依存
        sw = os.path.join(T, "sw")
        w(sw, "Sources/Feature/HomeView.swift", "import SwiftUI\nimport Core\n@testable import Networking\n")
        w(sw, "Sources/Core/Model.swift", "import Foundation\n")
        w(sw, "Sources/Networking/Client.swift", "import Foundation\n")
        rc, out = cli(["--root", sw, "--depth", "2", "--lang", "swift", "--json"])
        m = {r["name"]: r for r in ledger(out)["modules"]}
        case("Swift: target 名の import だけを依存にし、SwiftUI / Foundation は数えない",
             rc == 0 and m["Sources/Feature"]["ce"] == 2 and m["Sources/Core"]["ca"] == 1
             and m["Sources/Networking"]["ca"] == 1, ledger(out)["modules"])

        # ── 抽象度 A と主系列からの距離 D（TS）: 頼られる core が具体だけ → 苦痛ゾーン、誰も使わない port が抽象だけ → 無駄ゾーン
        ab = os.path.join(T, "ab")
        w(ab, "core/money.ts", "export class Money {}\nexport enum Currency { JPY }\n")
        w(ab, "app/a.ts", "import { Money } from '../core/money';\nexport class A {}\n")
        w(ab, "app/b.ts", "import { Money } from '../core/money';\nimport { Port } from '../port/port';\n")
        w(ab, "port/port.ts", "import { Money } from '../core/money';\nexport interface Port {}\nexport abstract class Base {}\n// export class Fake {}\n")
        w(ab, "lone/x.ts", "export class X {}\n")
        rc, out = cli(["--root", ab, "--json"])
        m = {r["name"]: r for r in ledger(out)["modules"]}
        case("TS の A: interface と abstract class を抽象、class と enum を具体に数え、コメントは数えない",
             m["port"]["types"] == 2 and m["port"]["a"] == 1 and m["core"]["types"] == 2 and m["core"]["a"] == 0
             and m["app"]["a"] == 0, ledger(out)["modules"])
        case("D = |A + I − 1| とゾーン（安定で具体 = 苦痛・抽象で不安定 = 無駄）",
             m["core"]["i"] == 0 and m["core"]["d"] == 1 and m["core"]["zone"] == "pain"
             and m["port"]["i"] == 0.5 and m["port"]["d"] == 0.5 and m["port"]["zone"] == "useless"
             and m["app"]["d"] == 0 and m["app"]["zone"] is None and "苦痛ゾーン" in out, m)
        case("依存の無いモジュールは I も D も null（0 ではない）", m["lone"]["i"] is None and m["lone"]["d"] is None
             and ledger(out)["scanned"]["modules_with_d"] == 3, m["lone"])
        w(T, "zone.json", json.dumps({"zone_d": 0.6}))
        rc, out = cli(["--root", ab, "--config", os.path.join(T, "zone.json"), "--json"])
        m = {r["name"]: r for r in ledger(out)["modules"]}
        case("config の zone_d でゾーンの線を変えられる（0.6 なら D 0.5 の port はゾーン外）",
             rc == 0 and m["core"]["zone"] == "pain" and m["port"]["zone"] is None, m)
        w(T, "zone-bad.json", json.dumps({"zone_d": 3}))
        rc, out = cli(["--root", ab, "--config", os.path.join(T, "zone-bad.json")])
        case("範囲外の zone_d は exit 2", rc == 2, out)
        rc, out = cli(["--root", ts, "--depth", "2", "--lang", "ts", "--json"])
        case("型の宣言が 0 なら A は null で ❓ を出す（0 と言わない）",
             all(r["a"] is None for r in ledger(out)["modules"]) and "型の宣言が 0 個" in out, out)

        # ── 他の言語の A の数え方
        ax = os.path.join(T, "ax")
        w(ax, "d/x.dart", "abstract class Repo {}\nsealed class Result {}\nabstract interface class Port {}\nclass Impl {}\nfinal class F {}\nenum E { a }\nmixin M {}\n")
        w(ax, "p/x.py", "from abc import ABC\nfrom typing import Protocol\nclass Repo(ABC):\n    pass\nclass Port(Protocol):\n    pass\nclass Impl(Repo):\n    pass\nclass Plain:\n    pass\n")
        w(ax, "k/x.kt", "package k\ninterface Repo\nsealed interface R\nabstract class Base\nfun interface Cb { fun f() }\ndata class D(val x: Int) { companion object {} }\nenum class E { A }\nobject Single\nclass Impl\n")
        w(ax, "h/x.php", "<?php\nnamespace H;\ninterface Repo {}\nabstract class Base {}\nfinal class Impl {}\nenum E {}\ntrait T {}\n")
        w(ax, "s/x.swift", "public protocol Repo {}\nfinal class Impl { class func make() {} }\nstruct V {}\nenum E {}\nactor A {}\nextension V {}\n")
        rc, out = cli(["--root", ax, "--json"])
        m = {r["name"]: (r["abstract"], r["types"]) for r in ledger(out)["modules"]}
        case("Dart: abstract・sealed を抽象、mixin は数えない", m["d"] == (3, 6), m)
        case("Python: ABC・Protocol を継ぐ class を抽象", m["p"] == (2, 4), m)
        case("Kotlin: interface・sealed・abstract・fun interface を抽象、companion object は数えない", m["k"] == (4, 8), m)
        case("PHP: interface・abstract class を抽象、trait は数えない", m["h"] == (2, 4), m)
        case("Swift: protocol を抽象、class func と extension は数えない", m["s"] == (1, 5), m)

        # ── コナーセンス: 意味（CoM）= モジュールをまたぐ同じ値の文字列、位置（CoP）= 位置で受ける引数が多い関数
        cn = os.path.join(T, "cn")
        w(cn, "repo/user_repo.ts", "import { db } from '../infra/db';\nconst COL = 'users';\nexport function save(a, b, c, d) { return db(COL); }\nconst t = 'sk_" + "live_9f8e7d6c5b4a3f2e1d0c';\n")  # 鍵の形の見本は連結で切る（実在しない値）
        w(cn, "ui/list.ts", "import { save } from '../repo/user_repo';\nconst x = 'users';\nsave(1, 2, 3, 4);\nconst e = 'utf-8';\nconst only = 'ui-only-key';\n"
                            "class V {\n  async load(a: string, b: string, c: string, d: string): Promise<void> {\n    return p;\n  }\n}\n"
                            "export const opt = ({ a, b, c, d }) => a;\n")
        w(cn, "infra/db.ts", "export const db = (n) => n;\nconst e = 'utf-8';\nconst y = 'users';\n")
        rc, out = cli(["--root", cn, "--json"])
        con = ledger(out)["connascence"]
        lits = {x["literal"]: x for x in con["meaning"]}
        case("意味: 3 モジュールにまたがる 'users' を度合い 3 で出し、1 モジュールだけの値・import の指定・鍵に見える値・決まり文句は数えない",
             list(lits) == ["users"] and lits["users"]["degree"] == 3 and lits["users"]["occurrences"] == 3, con["meaning"])
        pos = sorted((f["function"], f["positional"]) for f in con["position"])
        case("位置（TS）: 宣言の function とメソッドを拾い、呼び出しと 1 つのオブジェクトで受ける関数は数えない",
             pos == [("load", 4), ("save", 4)], con["position"])
        w(T, "con.json", json.dumps({"connascence": {"ignore_literals": ["users"], "position_params": 5}}))
        rc, out = cli(["--root", cn, "--config", os.path.join(T, "con.json"), "--json"])
        con = ledger(out)["connascence"]
        case("config の ignore_literals と position_params で社内の線を変えられる",
             rc == 0 and con["meaning"] == [] and con["position"] == [] and con["position_params"] == 5, con)
        w(T, "con-bad.json", json.dumps({"connascence": {"position_params": 1}}))
        rc, out = cli(["--root", cn, "--config", os.path.join(T, "con-bad.json")])
        case("position_params が 2 未満の config は exit 2", rc == 2, out)
        cp = os.path.join(T, "cp")
        w(cp, "a/x.py", "def f(self, a, b, c, d):\n    pass\ndef g(a, b, *, c, d, e):\n    pass\n")
        w(cp, "a/x.dart", "void f(int a, int b, int c, int d) {}\nvoid g(int a, {required int b, int c = 0, int d = 0, int e = 0}) {}\nif (a == b) {}\n")
        w(cp, "a/x.kt", "fun f(a: Int, b: Int, c: Int, d: Int) {}\nfun g(a: Int) {}\n")
        w(cp, "a/x.php", "<?php\nfunction f($a, $b, $c, $d) {}\n")
        w(cp, "a/x.swift", "func f(_ a: Int, _ b: Int, _ c: Int, _ d: Int) {}\nfunc g(a: Int, b: Int, c: Int, d: Int) {}\n")
        rc, out = cli(["--root", cp, "--json"])
        pos = sorted((f["file"].split("/")[-1], f["function"], f["positional"]) for f in ledger(out)["connascence"]["position"])
        case("位置（他の言語）: py の self と * の後・dart の { } の中・swift のラベルつき引数は位置に数えない",
             pos == [("x.dart", "f", 4), ("x.kt", "f", 4), ("x.php", "f", 4), ("x.py", "f", 4), ("x.swift", "f", 4)], pos)

        # ── 案件の文脈を台帳に写す（後で案件の種類ごとに線を決めるため）
        w(T, "ctx.json", json.dumps({"context": {"kind": "mobile-app", "stack": "swiftui-firebase", "team": 1}}))
        rc, out = cli(["--root", ab, "--config", os.path.join(T, "ctx.json"), "--json"])
        case("config の context をそのまま台帳の行に写す",
             rc == 0 and ledger(out)["context"] == {"kind": "mobile-app", "stack": "swiftui-firebase", "team": 1}, out)
        w(T, "ctx-bad.json", json.dumps({"context": {"nested": {"x": 1}}}))
        rc, out = cli(["--root", ab, "--config", os.path.join(T, "ctx-bad.json")])
        case("入れ子の context は exit 2（台帳の行を平らに保つ）", rc == 2, out)

        # ── 測れない・引数の誤り
        os.makedirs(os.path.join(T, "empty"))
        rc, out = cli(["--root", os.path.join(T, "empty")])
        case("走査 0 件 → exit 3（不明・合格と言わない）", rc == 3 and "走査 0 件" in out, out)
        rc, out = cli(["--root", ts, "--lang", "cobol"])
        case("知らない言語 → exit 2", rc == 2, out)
        rc, out = cli(["--root", ts, "--update-baseline"])
        case("--baseline 無しの --update-baseline → exit 2", rc == 2, out)

    n_ok = sum(1 for _, ok, _ in results if ok)
    for name, ok, detail in results:
        print("  {} {}".format("✅" if ok else "❌", name))
        if not ok and detail:
            print("     " + str(detail).strip().replace("\n", "\n     ")[:800])
    print("\nself-test: {}/{} passed".format(n_ok, len(results)))
    return 0 if n_ok == len(results) else 1


def main(argv=None):
    p = argparse.ArgumentParser(prog="arch-metrics.py", description="モジュールの依存グラフ（Ca・Ce・I・循環）を測る")
    p.add_argument("--self-test", action="store_true")
    p.add_argument("--root", default=".")
    p.add_argument("--config")
    p.add_argument("--lang", default=",".join(LANGS))
    p.add_argument("--depth", type=int, default=1)
    p.add_argument("--baseline")
    p.add_argument("--update-baseline", action="store_true")
    p.add_argument("--allow-baseline-growth", action="store_true")
    p.add_argument("--gate", action="store_true", help="記録に無い循環で exit 1（今は使わない・案件ごとに後で決める）")
    p.add_argument("--json", action="store_true")
    p.add_argument("--top", type=int, default=15)
    o = p.parse_args(argv)
    if o.self_test:
        return self_test()
    return run(o)


if __name__ == "__main__":
    sys.exit(main())
