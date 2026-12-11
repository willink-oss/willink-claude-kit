#!/usr/bin/env python3
"""memory-dream.py — エージェントの記憶ストアを「元を壊さずに」整理する（dreaming）ための検査と道具。

なぜ在るか:
  記憶ストア（索引 MEMORY.md ＋ 話題ファイル *.md）は書き足すほど次の形で傷む。
    - 毎回注入される索引が膨らみ、読み込みの上限（先頭 200 行か 25KB）を超えた分が黙って落ちる
    - 索引の行が本文になり、索引として働かない（リンクの無い長い行が増える）
    - どこからも辿れない話題ファイル（孤児）とリンク切れが溜まる
    - 「〜待ち」「マージ中」のような状態の記述が、日付が過ぎても現在形のまま残る（誤った地図・早すぎる DONE）
  整理は元を直接書き換えると、消してはいけない事実（URL・番号・日付）が黙って消える。
  そこで「複製の上で整理 → 差分で消えた事実の候補を出す → 確認してから置き換える」を道具で持つ。
  元のストアは apply まで一切変えない。apply も元をバックアップし、新しい中身を隣で組み立てて検算してから
  ディレクトリの rename で差し替える（途中で失敗しても元は空にならない）。

サブコマンド:
  audit --memory-dir DIR      注入層の予算・索引の質・孤児・リンク切れ・大きいファイル・鮮度・揮発する記述
  stage --memory-dir DIR --out STAGING      ストアを丸ごと複製する（元は変えない・stage 時点の目録を残す）
  diff  --memory-dir DIR --staging STAGING  元と整理後の差分・stage 後に元で変わったファイル・「消えた事実の候補」
  apply --memory-dir DIR --staging STAGING [--accept-lost] [--backup BDIR]
        stage 後に元で変わったファイルが整理後に同じ内容で入っていて、消えた事実の候補が 0 件か
        --accept-lost のときだけ、元をバックアップしてから置き換える

symlink・特殊ファイル（FIFO など）がストアか整理後にあれば、辿るか写すかを決められないので exit 2 で止める。

対象の解決:
  --memory-dir の相対パスは対象ルート（--root > 環境変数 PH_TARGET_ROOT > git rev-parse --show-toplevel > cwd）
  から解く。--memory-dir を省くと、Claude Code の auto memory の置き場所
  （~/.claude/projects/<ルートの非英数字を - にした名前>/memory）を推定する。git worktree の中では
  リポ本体のルートを先に、worktree のルートを次に試し、在る方を使う（推定したことと候補を表示する）。

消えた事実の判定（決定論）:
  ① トークン: URL・#番号（桁数を問わない）・3 桁以上の数字・日付・パス・英数字の ID を、元と整理後の両方から
     同じ切り方で取り出し、集合の完全一致で比べる（#12 が #123 の中に在っても残った扱いにしない）
  ② ファイル: 整理後に無いファイル（拡張子を問わない）は、中身の行（空白をまとめ箇条書きの印を外した行・
     .md は frontmatter を除く本文と description）がすべて整理後のどこかに行として在るときだけ候補にしない
  ③ 元の事実トークンが 0 件なら ① は「不明」。変更したファイルも ② と同じ行の比較をし、元の行が欠けていれば止める

exit: 0 = 合格（警告だけを含む）/ 1 = 違反あり（audit: 予算 --fail 超・リンク切れ、apply: 消えた事実の候補・
      stage 後の元の変更が整理後に無い・トークン 0 件で元の行が欠けた・バックアップ後に元へ書き込みがあった）
      / 2 = 使い方・入力の誤り・対象なし・置き換えの失敗（元は変えずバックアップの場所を出す）
--json で機械可読出力。--today YYYY-MM-DD で今日を固定できる（self-test 用）。

usage:
  memory-dream.py audit --memory-dir DIR [--warn 70] [--fail 90] [--json]
  memory-dream.py stage --memory-dir DIR --out STAGING
  memory-dream.py diff  --memory-dir DIR --staging STAGING [--json]
  memory-dream.py apply --memory-dir DIR --staging STAGING [--accept-lost] [--backup BDIR]
  memory-dream.py --self-test
"""

import argparse
import datetime
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import urllib.parse

INDEX = "MEMORY.md"
INDEX_MAX_LINES = 200          # Claude Code の auto memory が読む索引の上限（行）
INDEX_MAX_BYTES = 25600        # 同（バイト・25KB）
MANIFEST = ".memory-dream-stage.json"   # stage が整理後の直下に置く目録（ストアの中身としては扱わない）
EXTERNAL = "<ストアの外>"


class UsageError(Exception):
    pass


class ApplyFailed(UsageError):
    def __init__(self, msg, backup):
        UsageError.__init__(self, msg)
        self.backup = backup


# ─── 対象の解決 ─────────────────────────────────────────────
def _git(args, cwd=None):
    try:
        out = subprocess.run(["git"] + args, capture_output=True, text=True, timeout=10, cwd=cwd)
        if out.returncode == 0 and out.stdout.strip():
            return out.stdout.strip()
    except (OSError, subprocess.SubprocessError):
        pass
    return None


def target_root(arg=None):
    if arg:
        return os.path.abspath(os.path.expanduser(arg))
    env = os.environ.get("PH_TARGET_ROOT")
    if env:
        return os.path.abspath(os.path.expanduser(env))
    top = _git(["rev-parse", "--show-toplevel"])
    return os.path.abspath(top) if top else os.path.abspath(os.getcwd())


def memory_roots(arg=None, cwd=None, use_env=True):
    """auto memory の置き場所を推定する元のルート（優先順）。worktree の中ならリポ本体を先にする。"""
    if arg or (use_env and os.environ.get("PH_TARGET_ROOT")):
        return [target_root(arg)]
    base = os.path.abspath(cwd or os.getcwd())
    roots = []
    common = _git(["rev-parse", "--git-common-dir"], cwd)
    if common:
        common = os.path.normpath(os.path.join(base, common))
        if os.path.basename(common) == ".git":
            roots.append(os.path.dirname(common))
    top = _git(["rev-parse", "--show-toplevel"], cwd)
    if top:
        roots.append(os.path.abspath(top))
    if not roots:
        roots.append(base)
    out = []
    for r in roots:
        if r not in out:
            out.append(r)
    return out


def resolve_dir(path, root):
    path = os.path.expanduser(path)
    if not os.path.isabs(path):
        path = os.path.join(root, path)
    return os.path.abspath(path)


def guess_memory_dir(root):
    slug = re.sub(r"[^A-Za-z0-9]", "-", root)
    return os.path.join(os.path.expanduser("~"), ".claude", "projects", slug, "memory")


def memory_dir_of(args):
    """(DIR, 推定したか, 推定の候補)。"""
    if args.memory_dir:
        return resolve_dir(args.memory_dir, target_root(getattr(args, "root", None))), False, []
    cands = [guess_memory_dir(r) for r in memory_roots(getattr(args, "root", None))]
    for c in cands:
        if os.path.isdir(c):
            return c, True, cands
    return cands[0], True, cands


# ─── 読み込み ───────────────────────────────────────────────
def scan_tree(d):
    """(通常ファイルの相対パス, 扱えないもの [(相対パス, 理由)])。symlink は辿らず扱えないものに入れる。"""
    files, bad = [], []

    def walk(cur, rel):
        with os.scandir(cur) as it:
            ents = sorted(it, key=lambda e: e.name)
        for e in ents:
            r = os.path.join(rel, e.name) if rel else e.name
            if not rel and e.name == MANIFEST:
                continue
            if e.is_symlink():
                bad.append((r, "symlink"))
            elif e.is_dir(follow_symlinks=False):
                walk(e.path, r)
            elif e.is_file(follow_symlinks=False):
                files.append(r)
            else:
                bad.append((r, "通常ファイルでない"))
    walk(d, "")
    return files, bad


def list_all(d, what="記憶ストア"):
    files, bad = scan_tree(d)
    if bad:
        raise UsageError("%s に symlink か通常ファイルでないものがある（辿るか写すかを決められないので止める・"
                         "実体のファイルに置き換えるか外へ出す）: %s" % (
                             what, ", ".join("%s（%s）" % b for b in bad[:10])))
    return files


def md_only(files):
    """*.md（隠しディレクトリの中は見ない）。"""
    return [f for f in files if f.endswith(".md") and not any(p.startswith(".") for p in f.split(os.sep)[:-1])]


def read_text(p):
    """(本文, バイト数, UTF-8 で読めたか)。読めないものは置換文字で読み、False を返す（黙って合格にしない）。"""
    with open(p, "rb") as fh:
        raw = fh.read()
    ok = True
    try:
        text = raw.decode("utf-8")
    except UnicodeDecodeError:
        ok, text = False, raw.decode("utf-8", errors="replace")
    if "\x00" in text:
        ok = False
    if text.startswith("﻿"):
        text = text[1:]
    return text, len(raw), ok


def fm_end_of(lines):
    """frontmatter の閉じ --- の行番号（0 始まり）。無ければ None。"""
    if not lines or lines[0].strip() != "---":
        return None
    for i in range(1, len(lines)):
        if lines[i].strip() == "---":
            return i
    return None


def parse_frontmatter(text):
    """先頭の --- ... --- を 1 段のネストまで読む（metadata: の下の type / modified など）。"""
    fm = {}
    lines = text.split("\n")
    end = fm_end_of(lines)
    if end is None:
        return fm, text
    parent = None
    for ln in lines[1:end]:
        if not ln.strip() or ln.lstrip().startswith("#"):
            continue
        m = re.match(r"^(\s*)([A-Za-z0-9_.-]+)\s*:\s*(.*)$", ln)
        if not m:
            continue
        indent, key, val = m.group(1), m.group(2), m.group(3).strip()
        if len(val) >= 2 and val[0] == val[-1] and val[0] in "\"'":
            val = val[1:-1]
        if indent and parent is not None:
            fm.setdefault(parent, {})
            if isinstance(fm[parent], dict):
                fm[parent][key] = val
            continue
        if val == "":
            fm[key] = {}
            parent = key
        else:
            fm[key] = val
            parent = None
    return fm, "\n".join(lines[end + 1:])


def fm_get(fm, key):
    """top-level か metadata 配下の値（metadata 配下を優先）。"""
    md = fm.get("metadata")
    if isinstance(md, dict) and md.get(key):
        return md[key]
    v = fm.get(key)
    return v if isinstance(v, str) and v else None


def load_store(d):
    if not os.path.isdir(d):
        raise UsageError("記憶ストアが無い: %s" % d)
    if not os.path.isfile(os.path.join(d, INDEX)) or os.path.islink(os.path.join(d, INDEX)):
        raise UsageError("対象なし: %s に %s が無い（記憶ストアとして読めない）" % (d, INDEX))
    files = {}
    for rel in md_only(list_all(d)):
        text, size, ok = read_text(os.path.join(d, rel))
        fm, body = parse_frontmatter(text)
        files[rel] = {"text": text, "bytes": size, "fm": fm, "body": body, "utf8": ok}
    return files


# ─── リンク ─────────────────────────────────────────────────
WIKI_RE = re.compile(r"\[\[([^\]\|#]+)(?:#[^\]\|]*)?(?:\|[^\]]*)?\]\]")
MDLINK_RE = re.compile(r"\]\(\s*(?:<([^<>\n]+?\.md)(?:#[^<>\n]*)?>|([^\s()<>]+?\.md)(?:#[^\s()]*)?)\s*(?:\"[^\"]*\")?\s*\)")
FENCE_RE = re.compile(r"^\s{0,3}(`{3,}|~{3,})")
INLINE_CODE_RE = re.compile(r"(`+)(.+?)\1")


def code_free_lines(text):
    """コードフェンスの中は空行に、インラインコードは空白にした行の列（リンクの抽出に使う）。"""
    out, fence = [], None
    for ln in text.split("\n"):
        m = FENCE_RE.match(ln)
        if fence:
            if m and m.group(1)[0] == fence[0] and len(m.group(1)) >= len(fence):
                fence = None
            out.append("")
            continue
        if m:
            fence = m.group(1)
            out.append("")
            continue
        out.append(INLINE_CODE_RE.sub(lambda mm: " " * len(mm.group(0)), ln))
    return out


def build_resolver(files):
    by = {}
    for rel, f in files.items():
        base = os.path.splitext(os.path.basename(rel))[0]
        for k in {base, base.lower(), os.path.splitext(rel)[0], os.path.splitext(rel)[0].lower()}:
            by.setdefault(k, rel)
        name = f["fm"].get("name")
        if isinstance(name, str) and name:
            by.setdefault(name, rel)
            by.setdefault(name.lower(), rel)
    return by


def resolve_slug(slug, resolver):
    for k in (slug, slug.lower()):
        if k in resolver:
            return resolver[k]
    if slug.lower().endswith(".md"):
        return resolve_slug(slug[:-3], resolver)
    return None


def links_of(rel, f, resolver, files, d):
    """(行番号, 種別, 書かれた値, 解決先 or EXTERNAL or None) の列。コードの中の [[ ]] は数えない。"""
    out = []
    here = os.path.dirname(rel)
    for i, ln in enumerate(code_free_lines(f["text"]), 1):
        for m in WIKI_RE.finditer(ln):
            slug = m.group(1).strip()
            out.append((i, "wiki", slug, resolve_slug(slug, resolver)))
        for m in MDLINK_RE.finditer(ln):
            href = m.group(1) or m.group(2)
            if re.match(r"^[a-z][a-z0-9+.-]*://", href, re.I):
                continue
            path = urllib.parse.unquote(href)
            p = os.path.normpath(path.lstrip("/") if path.startswith("/") else os.path.join(here, path))
            if p in files:
                tgt = p
            elif p == ".." or p.startswith(".." + os.sep):
                tgt = EXTERNAL if os.path.isfile(os.path.join(d, p)) else None
            else:
                tgt = None
            out.append((i, "md", href, tgt))
    return out


# ─── 日付 ───────────────────────────────────────────────────
ISO_RE = re.compile(r"(?<![0-9])(20[0-9]{2})[-/](0?[1-9]|1[0-2])[-/](0?[1-9]|[12][0-9]|3[01])(?![0-9])")
MD_RE = re.compile(r"(?<![0-9/\-])(0?[1-9]|1[0-2])/(0?[1-9]|[12][0-9]|3[01])(?![0-9/])")
CHECKED_RE = re.compile(r"最終確認\s*[:：]\s*(20[0-9]{2}[-/][0-9]{1,2}[-/][0-9]{1,2})")
VOL_WORD_RE = re.compile(r"待ち|予定|未マージ|未完了|未対応|pending|in[ -]progress|\bWIP\b|\bblocked\b|awaiting|waiting", re.I)
VOL_NAKA_RE = re.compile(r"([一-龥々ァ-ヶー]{1,8})中(?![一-龥々])")
# 「〜中」でも状態でないもの（途中・最中・世界中 など）
NAKA_STOP = ("途", "最", "集", "夢", "世界", "午前", "午後", "心", "背", "手", "空", "意", "胸", "水",
             "記事", "本文", "文", "一日", "一年", "年", "期間")
UNVERIFIED_RE = re.compile(r"時点[・･]?\s*未再確認")
FRACTION_BEFORE_RE = re.compile(r"(?:進捗|残り|うち|合計|計|全)\s*$")
FRACTION_AFTER_RE = re.compile(r"^\s*(?:件|本|個|人|回|問|割|名|台|枚|点|項|ページ|完了|終了)")


def is_volatile(line):
    if VOL_WORD_RE.search(line):
        return True
    return any(not m.group(1).endswith(NAKA_STOP) for m in VOL_NAKA_RE.finditer(line))


def to_date(y, m, d):
    try:
        return datetime.date(int(y), int(m), int(d))
    except ValueError:
        return None


def dates_in(line, today):
    out = []
    for m in ISO_RE.finditer(line):
        dt = to_date(m.group(1), m.group(2), m.group(3))
        if dt:
            out.append(dt)
    stripped = ISO_RE.sub(" ", line)
    for m in MD_RE.finditer(stripped):
        if FRACTION_BEFORE_RE.search(stripped[max(0, m.start() - 6):m.start()]) \
                or FRACTION_AFTER_RE.match(stripped[m.end():m.end() + 4]):
            continue                            # 「進捗 1/2」「3/5 件」は日付でなく分数
        # 年の無い日付は今年と読む。今年で未来なら未来の予定（候補にしない）・過去なら経過日数で測る。
        # 前年や翌年に寄せない（最も近い年に寄せると、10 か月前の「01/05 待ち」が来年の予定に化けて消える）
        dt = to_date(today.year, m.group(1), m.group(2))
        if dt:
            out.append(dt)
    return out


def parse_day(s):
    m = re.match(r"^\s*(20[0-9]{2})[-/]([0-9]{1,2})[-/]([0-9]{1,2})", str(s or ""))
    return to_date(*m.groups()) if m else None


# ─── audit ─────────────────────────────────────────────────
def audit(d, opts):
    files = load_store(d)
    today = opts["today"]
    idx = files[INDEX]
    resolver = build_resolver(files)
    topics = sorted(r for r in files if r != INDEX)

    # ① 注入層の予算
    idx_lines = idx["text"].split("\n")
    if idx_lines and idx_lines[-1] == "":
        idx_lines = idx_lines[:-1]
    n_lines, n_bytes = len(idx_lines), idx["bytes"]
    budget = []
    for label, val, cap in (("行", n_lines, INDEX_MAX_LINES), ("バイト", n_bytes, INDEX_MAX_BYTES)):
        pct = 100.0 * val / cap
        lvl = "fail" if pct > opts["fail"] else ("warn" if pct > opts["warn"] else "ok")
        budget.append({"unit": label, "value": val, "cap": cap, "pct": round(pct, 1), "level": lvl})

    # ② 索引の質（長すぎる行・リンクの無い本文行）
    long_lines, body_lines, nolink = [], 0, []
    raw = idx["text"].split("\n")
    cf = code_free_lines(idx["text"])
    end = fm_end_of(raw)
    for i in range(0 if end is None else end + 1, len(raw)):
        s = raw[i].strip()
        if len(s) > opts["max_line"]:
            long_lines.append({"line": i + 1, "chars": len(s)})
        if not s or s.startswith("#") or s.startswith(">") or s == "---":
            continue
        body_lines += 1
        c = cf[i]
        if not (WIKI_RE.search(c) or MDLINK_RE.search(c) or re.search(r"\]\([^)]+\)", c)):
            nolink.append(i + 1)
    if not topics and body_lines == 0:
        raise UsageError("対象なし: %s は索引の本文 0 行・話題ファイル 0 件（測るものが無い。合格にしない）" % d)

    # ③ 孤児 ④ リンク切れ
    referenced, broken, external = set(), [], []
    n_links = 0
    for rel in sorted(files):
        for (ln, kind, val, tgt) in links_of(rel, files[rel], resolver, files, d):
            n_links += 1
            if tgt is None:
                broken.append({"file": rel, "line": ln, "kind": kind, "target": val})
            elif tgt == EXTERNAL:
                external.append({"file": rel, "line": ln, "target": val})
            elif tgt != rel:
                referenced.add(tgt)
    orphans = [r for r in topics if r not in referenced]

    # ⑤ 大きいファイル
    big = [{"file": r, "bytes": files[r]["bytes"]} for r in sorted(files) if files[r]["bytes"] > opts["max_file_bytes"]]
    unreadable = [r for r in sorted(files) if not files[r]["utf8"]]

    # ⑥ 鮮度（話題ファイルだけ）
    fresh, stale, unknown = [], [], []
    for r in topics:
        f = files[r]
        cands = [parse_day(x) for x in CHECKED_RE.findall(f["body"])]
        cands.append(parse_day(fm_get(f["fm"], "modified")))
        cands = [c for c in cands if c]
        if not cands:
            unknown.append(r)
            continue
        last = max(cands)
        age = (today - last).days
        row = {"file": r, "last": last.isoformat(), "age_days": age}
        (stale if age > opts["stale_days"] else fresh).append(row)

    # ⑦ 揮発しやすい状態の記述（鮮度の印「最終確認: 日付」の部分だけを除いて同じ行の残りも見る）
    volatile, acknowledged, n_vol_lines = [], [], 0
    for r in sorted(files):
        for i, ln in enumerate(files[r]["text"].split("\n"), 1):
            rest = CHECKED_RE.sub(" ", ln)
            if not is_volatile(rest):
                continue
            ds = dates_in(rest, today)
            if not ds:
                continue
            n_vol_lines += 1
            last = max(ds)
            age = (today - last).days
            if age <= opts["volatile_days"]:
                continue
            row = {"file": r, "line": i, "date": last.isoformat(), "age_days": age, "text": ln.strip()[:160]}
            (acknowledged if UNVERIFIED_RE.search(ln) else volatile).append(row)

    types = {}
    for r in topics:
        t = fm_get(files[r]["fm"], "type") or "不明"
        types[t] = types.get(t, 0) + 1

    fails = []
    if any(b["level"] == "fail" for b in budget):
        fails.append("注入層の予算 %s%% 超" % opts["fail"])
    if broken:
        fails.append("リンク切れ %d 件" % len(broken))
    warns = []
    if not topics:
        warns.append("話題ファイル 0 件（孤児・鮮度は測っていない＝不明）")
    if any(b["level"] == "warn" for b in budget):
        warns.append("注入層の予算 %s%% 超" % opts["warn"])
    for cond, msg in ((long_lines, "長い索引行"), (orphans, "孤児"), (big, "大きいファイル"),
                      (unreadable, "UTF-8 で読めない（中身は不明）"),
                      (stale, "鮮度切れ"), (unknown, "鮮度不明"), (volatile, "揮発する記述の再確認候補")):
        if cond:
            warns.append("%s %d 件" % (msg, len(cond)))
    return {
        "memory_dir": d, "today": today.isoformat(),
        "files": len(files), "topics": len(topics), "types": types, "links": n_links,
        "budget": budget,
        "index": {"body_lines": body_lines, "no_link_lines": len(nolink),
                  "no_link_pct": round(100.0 * len(nolink) / body_lines, 1) if body_lines else None,
                  "long_lines": long_lines, "max_line": opts["max_line"]},
        "orphans": orphans, "broken_links": broken, "external_links": external, "big_files": big,
        "unreadable": unreadable,
        "freshness": {"fresh": len(fresh), "stale": stale, "unknown": unknown, "stale_days": opts["stale_days"]},
        "volatile": {"lines_with_date": n_vol_lines, "candidates": volatile, "acknowledged": acknowledged,
                     "volatile_days": opts["volatile_days"]},
        "violations": fails, "warnings": warns,
        "verdict": "fail" if fails else ("warn" if warns else "pass"),
    }


def render_audit(r):
    o = ["── memory-dream audit: %s（今日 %s）" % (r["memory_dir"], r["today"]),
         "  走査 %d ファイル（索引 1 + 話題 %d）/ リンク %d 本 / 種別 %s" % (
             r["files"], r["topics"], r["links"],
             ", ".join("%s %d" % kv for kv in sorted(r["types"].items())) or "—")]
    mark = {"ok": "✅", "warn": "⚠️", "fail": "❌"}
    for b in r["budget"]:
        o.append("  %s ① 注入層 %s: %d / %d（%.1f%%）" % (mark[b["level"]], b["unit"], b["value"], b["cap"], b["pct"]))
    ix = r["index"]
    o.append("  %s ② 索引の本文行 %d 行中 リンク無し %d 行（%s）/ %d 字超の行 %d 件" % (
        "⚠️" if ix["long_lines"] else "✅", ix["body_lines"], ix["no_link_lines"],
        "不明" if ix["no_link_pct"] is None else "%.1f%%" % ix["no_link_pct"], ix["max_line"], len(ix["long_lines"])))
    for x in ix["long_lines"][:10]:
        o.append("       %s:%d（%d 字）" % (INDEX, x["line"], x["chars"]))
    if r["topics"]:
        o.append("  %s ③ 孤児 話題 %d 件中 %d 件" % ("⚠️" if r["orphans"] else "✅", r["topics"], len(r["orphans"])))
    else:
        o.append("  ❓ ③ 孤児 不明（話題ファイル 0 件）")
    for x in r["orphans"][:20]:
        o.append("       %s" % x)
    o.append("  %s ④ リンク切れ リンク %d 本中 %d 本（ストアの外へのリンク %d 本は実在を確認済み）" % (
        "❌" if r["broken_links"] else "✅", r["links"], len(r["broken_links"]), len(r["external_links"])))
    for x in r["broken_links"][:20]:
        o.append("       %s:%d → %s" % (x["file"], x["line"], x["target"]))
    o.append("  %s ⑤ 4KB 超 %d ファイル中 %d 件 / UTF-8 で読めない %d 件（中身は不明）" % (
        "⚠️" if r["big_files"] or r["unreadable"] else "✅", r["files"], len(r["big_files"]), len(r["unreadable"])))
    for x in r["big_files"][:20]:
        o.append("       %s（%d バイト）" % (x["file"], x["bytes"]))
    for x in r["unreadable"][:20]:
        o.append("       %s（UTF-8 でない・不明）" % x)
    fr = r["freshness"]
    o.append("  %s ⑥ 鮮度 話題 %d 件中 %d 日以内 %d / 超過 %d / 不明 %d" % (
        "⚠️" if fr["stale"] or fr["unknown"] else ("✅" if r["topics"] else "❓"), r["topics"], fr["stale_days"],
        fr["fresh"], len(fr["stale"]), len(fr["unknown"])))
    for x in fr["stale"][:20]:
        o.append("       %s（最終 %s・%d 日前）" % (x["file"], x["last"], x["age_days"]))
    for x in fr["unknown"][:20]:
        o.append("       %s（日付なし＝不明）" % x)
    v = r["volatile"]
    o.append("  %s ⑦ 揮発する記述 日付つき %d 行中 %d 日超前 %d 行（live で再確認する候補）/ 未再確認と明示済み %d 行" % (
        "⚠️" if v["candidates"] else "✅", v["lines_with_date"], v["volatile_days"], len(v["candidates"]), len(v["acknowledged"])))
    for x in v["candidates"][:30]:
        o.append("       %s:%d（%s・%d 日前）%s" % (x["file"], x["line"], x["date"], x["age_days"], x["text"]))
    head = {"pass": "✅ 合格", "warn": "⚠️ 合格（警告あり）", "fail": "❌ 違反あり"}[r["verdict"]]
    o.append("%s — 違反: %s / 警告: %s" % (head, "、".join(r["violations"]) or "なし", "、".join(r["warnings"]) or "なし"))
    return "\n".join(o)


# ─── stage ─────────────────────────────────────────────────
def inside(child, parent):
    child, parent = os.path.realpath(child), os.path.realpath(parent)
    return child == parent or child.startswith(parent.rstrip(os.sep) + os.sep)


_copy1 = shutil.copy2           # self-test が途中失敗を再現するために差し替える
_before_swap = lambda d: None   # 同（差し替えの直前に元へ書き込む並行の書き手を再現する）


def copy_tree(src, dst, what="記憶ストア"):
    os.makedirs(dst, exist_ok=True)
    for rel in list_all(src, what):
        s, t = os.path.join(src, rel), os.path.join(dst, rel)
        os.makedirs(os.path.dirname(t), exist_ok=True)
        _copy1(s, t)


def file_hashes(d, what="記憶ストア"):
    out = {}
    for rel in list_all(d, what):
        with open(os.path.join(d, rel), "rb") as fh:
            out[rel] = hashlib.sha256(fh.read()).hexdigest()
    return out


def tree_digest(d, what="記憶ストア"):
    h = hashlib.sha256()
    hs = file_hashes(d, what)
    for rel in sorted(hs):
        h.update(rel.encode())
        h.update(bytes.fromhex(hs[rel]))
    return h.hexdigest(), len(hs)


def stage(d, out):
    d = os.path.realpath(d)
    load_store(d)
    if inside(out, d) or inside(d, out):
        raise UsageError("--out は記憶ストアの外に置く（入れ子は不可）: %s" % out)
    if os.path.exists(out) and (not os.path.isdir(out) or os.listdir(out)):
        raise UsageError("--out が既に在り空でない（前の整理を上書きしない）: %s" % out)
    hs = file_hashes(d)
    copy_tree(d, out)
    a, n = tree_digest(d)
    b, m = tree_digest(out, "整理後")
    if a != b:
        raise UsageError("複製の検算が合わない（%d / %d ファイル）" % (n, m))
    with open(os.path.join(out, MANIFEST), "w", encoding="utf-8") as fh:
        json.dump({"tool": "memory-dream", "source": d, "digest": a, "files": hs}, fh, ensure_ascii=False, indent=1)
    total = sum(os.path.getsize(os.path.join(d, x)) for x in hs)
    return {"memory_dir": d, "staging": out, "files": n, "bytes": total, "digest": a, "manifest": MANIFEST}


# ─── diff ──────────────────────────────────────────────────
TOKEN_RES = [
    ("url", re.compile(r"https?://[^\s<>()\[\]\"'`\x80-\U0010ffff]+")),
    ("date", re.compile(r"(?<![0-9])20[0-9]{2}[-/][0-9]{1,2}[-/][0-9]{1,2}(?![0-9])")),
    ("date", re.compile(r"(?<![0-9/\-])(?:0?[1-9]|1[0-2])[-/](?:0?[1-9]|[12][0-9]|3[01])(?![0-9/\-])")),
    ("path", re.compile(r"(?<![A-Za-z0-9_.~/-])(?:~|\.{1,2})?/?[A-Za-z0-9_.-]+(?:/[A-Za-z0-9_.-]+)+/?")),
    ("number", re.compile(r"#[0-9]+(?![0-9])")),
    ("id", re.compile(r"(?<![A-Za-z0-9_.-])(?=[A-Za-z0-9_.-]*[0-9])(?=[A-Za-z0-9_.-]*[A-Za-z])[A-Za-z0-9][A-Za-z0-9_.-]{3,}(?![A-Za-z0-9_-])")),
    ("number", re.compile(r"(?<![A-Za-z0-9_.])[0-9]{3,}(?![0-9])")),
]
MODIFIED_LINE_RE = re.compile(r"^\s*modified\s*:")


def tokens_of(text):
    """(種別, トークン, 行番号)。鮮度の印（「最終確認: 日付」と frontmatter の modified:）は見ない（整理で進むのは正常）。"""
    out = []
    lines = text.split("\n")
    end = fm_end_of(lines)
    for i, ln in enumerate(lines, 1):
        if end is not None and 1 < i <= end and MODIFIED_LINE_RE.search(ln):
            continue
        rest = CHECKED_RE.sub(" ", ln)
        for kind, rx in TOKEN_RES:
            for m in rx.finditer(rest):
                tok = m.group(0).rstrip(".,;:、。）)")
                if kind == "path" and not ("/" in tok and (tok[0] in "~./" or tok.count("/") >= 2 or "." in tok.rsplit("/", 1)[-1])):
                    continue
                if len(tok) >= 3 or (kind == "number" and len(tok) >= 2):   # #1〜#9 も数える
                    out.append((kind, tok, i))
            rest = rx.sub(lambda mm: " " * len(mm.group(0)), rest)
    return out


BULLET_RE = re.compile(r"^(?:[-*+]|[0-9]+[.)])\s+")


def _norm(s):
    """行の比較用: 鮮度の印を除き、空白を 1 つにまとめ、先頭の箇条書きの印（- * + 1.）を外す。"""
    return BULLET_RE.sub("", re.sub(r"\s+", " ", CHECKED_RE.sub(" ", s)).strip())


def content_lines(rel, text):
    """ファイルの中身の行（比較用に正規化・空行は除く）。.md は frontmatter を除いた本文と description。"""
    if not rel.endswith(".md"):
        return [x for x in (_norm(y) for y in text.split("\n")) if x]
    fm, body = parse_frontmatter(text)
    out = [x for x in (_norm(y) for y in body.split("\n")) if x]
    desc = fm.get("description")
    if isinstance(desc, str) and _norm(desc):
        out.append(_norm(desc))
    return out


def since_stage(d, staging, cur):
    """stage 後に元で変わったファイルと、それが整理後に今の内容で入っていないもの。"""
    p = os.path.join(staging, MANIFEST)
    if not os.path.isfile(p):
        return {"known": False, "changed": [], "unresolved": []}
    try:
        with open(p, encoding="utf-8") as fh:
            man = json.load(fh)
        old = man["files"]
        if not isinstance(old, dict):
            raise ValueError
    except (OSError, ValueError, KeyError, TypeError):
        raise UsageError("整理後の目録 %s が読めない — stage し直す" % MANIFEST)
    stg = file_hashes(staging, "整理後")
    changed = sorted(r for r in set(old) | set(cur) if old.get(r) != cur.get(r))
    unresolved = [r for r in changed if (r in cur and stg.get(r) != cur[r]) or (r not in cur and r in stg)]
    return {"known": True, "changed": changed, "unresolved": unresolved}


def diff(d, staging):
    load_store(d)
    if not os.path.isdir(staging):
        raise UsageError("整理後のディレクトリが無い: %s" % staging)
    cur = file_hashes(d)
    b_hash = file_hashes(staging, "整理後")
    a, b = set(cur), set(b_hash)
    added, removed = sorted(b - a), sorted(a - b)
    modified = sorted(r for r in a & b if cur[r] != b_hash[r])
    same = len(a & b) - len(modified)
    size = lambda root, xs: sum(os.path.getsize(os.path.join(root, x)) for x in xs)
    before, after = size(d, a), size(staging, b)
    # 整理後の側も同じ切り方でトークンにし、集合の完全一致で比べる（#12 が #123 の中に在っても残った扱いにしない）
    after_tokens, after_lines = set(), set()
    for rel in sorted(b):
        t = read_text(os.path.join(staging, rel))[0]
        after_tokens.update(tok for _, tok, _ in tokens_of(t))
        after_lines.update(_norm(x) for x in t.split("\n"))
    b_hashes = set(b_hash.values())
    seen, lost, file_lost, line_missing = set(), [], [], {}
    for rel in sorted(a):
        text, _, ok = read_text(os.path.join(d, rel))
        for kind, tok, ln in tokens_of(text):
            if tok in seen:
                continue
            seen.add(tok)
            if tok not in after_tokens:
                lost.append({"kind": kind, "token": tok, "file": rel, "line": ln})
        if rel in removed and cur[rel] in b_hashes:      # 名前だけ変えた（同じ中身が整理後に在る）
            continue
        if rel in removed or rel in modified:
            miss = [x for x in content_lines(rel, text) if x not in after_lines]
            line_missing[rel] = len(miss)
        why = None
        if (rel in removed or rel in modified) and not ok:
            why = "UTF-8 で読めず中身を追えない"
        elif rel in removed and line_missing[rel]:
            why = "整理後に無いファイル（拡張子を問わない）で、中身の行 %d 行が整理後のどこにも無い" % line_missing[rel]
        if why:
            file_lost.append({"kind": "file", "token": rel, "file": rel, "line": 0, "why": why})
    return {"memory_dir": d, "staging": staging,
            "files_before": len(a), "files_after": len(b),
            "added": added, "removed": removed, "modified": modified, "unchanged": same,
            "bytes_before": before, "bytes_after": after, "bytes_delta": after - before,
            "fact_tokens": len(seen), "lost_tokens": len(lost), "lost_files": len(file_lost),
            "lines_missing": {k: v for k, v in line_missing.items() if v},
            "lost": lost + file_lost, "since_stage": since_stage(d, staging, cur)}


def render_diff(r):
    o = ["── memory-dream diff: %s → %s" % (r["memory_dir"], r["staging"]),
         "  ファイル 元 %d → 整理後 %d（追加 %d / 削除 %d / 変更 %d / 同一 %d）" % (
             r["files_before"], r["files_after"], len(r["added"]), len(r["removed"]), len(r["modified"]), r["unchanged"]),
         "  バイト 元 %d → 整理後 %d（%+d）" % (r["bytes_before"], r["bytes_after"], r["bytes_delta"])]
    for lab, xs in (("追加", r["added"]), ("削除", r["removed"]), ("変更", r["modified"])):
        for x in xs[:30]:
            o.append("     %s %s" % (lab, x))
    ss = r["since_stage"]
    if not ss["known"]:
        o.append("  ❓ stage 後の元の変更: 不明（整理後に %s が無い＝stage で作っていない）" % MANIFEST)
    else:
        o.append("  %s stage 後に元で変わったファイル %d 件中 整理後に今の内容で無い %d 件（並行の書き込み）" % (
            "❌" if ss["unresolved"] else "✅", len(ss["changed"]), len(ss["unresolved"])))
        for x in ss["unresolved"][:30]:
            o.append("     %s" % x)
    if r["fact_tokens"]:
        o.append("  %s 消えた事実の候補: 元の事実トークン %d 件中 %d 件が整理後のどのファイルにも無い" % (
            "⚠️" if r["lost_tokens"] else "✅", r["fact_tokens"], r["lost_tokens"]))
    else:
        lm = r["lines_missing"]
        o.append("  ❓ 消えた事実の候補: トークンでは不明（元の事実トークン 0 件）— 代わりに行で比べると、"
                 "削除・変更したファイル %d 件中 元の行が整理後に無いもの %d 件（計 %d 行）" % (
                     len(r["removed"]) + len(r["modified"]), len(lm), sum(lm.values())))
        for k in sorted(lm)[:30]:
            o.append("     [line] %s（%d 行）" % (k, lm[k]))
    o.append("  %s 削除・変更したファイル %d 件中 中身を追えないもの %d 件" % (
        "⚠️" if r["lost_files"] else "✅", len(r["removed"]) + len(r["modified"]), r["lost_files"]))
    for x in r["lost"][:50]:
        if x["kind"] == "file":
            o.append("     [file] %s（%s）" % (x["file"], x["why"]))
        else:
            o.append("     [%s] %s（%s:%d）" % (x["kind"], x["token"], x["file"], x["line"]))
    return "\n".join(o)


# ─── apply ─────────────────────────────────────────────────
def apply(d, staging, accept_lost, backup):
    d, staging = os.path.realpath(d), os.path.realpath(staging)
    if inside(staging, d) or inside(d, staging):
        raise UsageError("--staging は記憶ストアの外に置く（入れ子は不可）")
    if not os.path.isfile(os.path.join(staging, INDEX)):
        raise UsageError("整理後に %s が無い — 置き換えると索引が消える" % INDEX)
    r = diff(d, staging)                  # ここで元と整理後の symlink・特殊ファイルも止める（何も変えない）
    r["applied"] = False
    r["backup"] = None
    ss = r["since_stage"]
    if not ss["known"]:
        raise UsageError("整理後に %s が無い（stage で作っていない）— stage 後の並行の書き込みを測れないので置き換えない" % MANIFEST)
    if ss["unresolved"]:
        r["reason"] = ("stage の後で元が変わった %d 件が整理後に今の内容で無い（並行の書き込みを消さない）— "
                       "整理後へ同じ内容で写すか stage し直す: %s" % (len(ss["unresolved"]), ", ".join(ss["unresolved"][:10])))
        return r, 1
    changes = r["added"] or r["removed"] or r["modified"]
    if r["lost"] and not accept_lost:
        r["reason"] = "消えた事実の候補 %d 件 — 整理後へ戻すか、確認のうえ --accept-lost" % len(r["lost"])
        return r, 1
    if changes and r["fact_tokens"] == 0 and r["lines_missing"] and not accept_lost:
        r["reason"] = ("元の事実トークン 0 件でトークンでは測れない。行で比べると元の行が整理後に無いファイル %d 件 — "
                       "行を整理後へ戻すか、確認のうえ --accept-lost" % len(r["lines_missing"]))
        return r, 1
    if not changes:
        r["reason"] = "差分なし — 置き換えない"
        return r, 0
    if backup:
        if inside(backup, d) or inside(backup, staging):
            raise UsageError("--backup は記憶ストアと整理後の外に置く")
        if os.path.exists(backup) and (not os.path.isdir(backup) or os.listdir(backup)):
            raise UsageError("--backup が既に在り空でない: %s" % backup)
    else:
        backup = tempfile.mkdtemp(prefix="memory-dream-backup-")
    try:
        copy_tree(d, backup)
        bk_digest = tree_digest(backup, "バックアップ")[0]
        ok_bk = tree_digest(d)[0] == bk_digest
    except (OSError, shutil.Error) as e:
        raise ApplyFailed("バックアップに失敗 — 置き換えない（元は変えていない）: %s" % e, backup)
    if not ok_bk:
        raise ApplyFailed("バックアップの検算が合わない — 置き換えない（元は変えていない）", backup)
    r["backup"] = backup
    parent = os.path.dirname(d)
    new = None
    try:                                  # 新しい中身を隣で組み立てて検算する（元にはまだ触らない）
        new = tempfile.mkdtemp(dir=parent, prefix=".memory-dream-new-")
        copy_tree(staging, new, "整理後")
        shutil.copystat(d, new)
        if tree_digest(new)[0] != tree_digest(staging, "整理後")[0]:
            raise OSError("組み立てた中身の検算が合わない")
    except (OSError, shutil.Error, UsageError) as e:
        if new:
            shutil.rmtree(new, ignore_errors=True)
        raise ApplyFailed("置き換えの準備に失敗 — 元は変えていない: %s" % e, backup)
    old = None
    _before_swap(d)                       # self-test が差し替えの直前の書き込みを再現する
    try:                                  # rename 2 回で差し替える（2 回目が失敗したら 1 回目を戻す）
        old = tempfile.mkdtemp(dir=parent, prefix=".memory-dream-old-")
        os.rename(d, old)
    except OSError as e:
        shutil.rmtree(new, ignore_errors=True)
        if old and os.path.isdir(old) and not os.listdir(old):
            os.rmdir(old)
        raise ApplyFailed("差し替えに失敗 — 元は変えていない: %s" % e, backup)
    try:
        os.rename(new, d)
    except OSError as e:
        try:
            os.rename(old, d)
        except OSError as e2:
            raise ApplyFailed("差し替えに失敗し、元へ戻すのにも失敗 — 元の中身は %s、整理後の中身は %s に在る: %s / %s"
                              % (old, new, e, e2), backup)
        shutil.rmtree(new, ignore_errors=True)
        raise ApplyFailed("差し替えに失敗 — 元に戻した: %s" % e, backup)
    # バックアップを取ってから差し替えるまでの間に元へ書き込みがあれば、旧の中身を消さずに残して止める
    try:
        same_old = tree_digest(old, "差し替え前の中身")[0] == bk_digest
    except (OSError, UsageError):
        same_old = False
    if not same_old:
        r["kept_old"] = old
        r["reason"] = ("バックアップの後で元に書き込みがあった（差し替え前の中身を消さずに %s に残した）— "
                       "バックアップとの差を確かめ、要るものを記憶ストアへ戻す" % old)
        return r, 1
    shutil.rmtree(old, ignore_errors=True)
    try:
        ok = tree_digest(d)[0] == tree_digest(staging, "整理後")[0]
    except (OSError, UsageError) as e:
        raise ApplyFailed("置き換え後の検算ができない: %s" % e, backup)
    r.update({"applied": ok, "reason": "置き換えた" if ok else "置き換え後の検算が合わない — バックアップから戻す"})
    return r, 0 if ok else 1


# ─── CLI ───────────────────────────────────────────────────
def build_parser():
    p = argparse.ArgumentParser(prog="memory-dream.py", description="記憶ストアの dreaming（検査・複製・差分・置換）")
    p.add_argument("--self-test", action="store_true")
    sub = p.add_subparsers(dest="cmd")

    def common(sp):
        sp.add_argument("--memory-dir")
        sp.add_argument("--root")
        sp.add_argument("--json", action="store_true")
        sp.add_argument("--today")
    a = sub.add_parser("audit")
    common(a)
    a.add_argument("--warn", type=float, default=70.0)
    a.add_argument("--fail", type=float, default=90.0)
    a.add_argument("--max-line", type=int, default=200)
    a.add_argument("--max-file-bytes", type=int, default=4096)
    a.add_argument("--stale-days", type=int, default=30)
    a.add_argument("--volatile-days", type=int, default=7)
    s = sub.add_parser("stage")
    common(s)
    s.add_argument("--out", required=True)
    df = sub.add_parser("diff")
    common(df)
    df.add_argument("--staging", required=True)
    ap = sub.add_parser("apply")
    common(ap)
    ap.add_argument("--staging", required=True)
    ap.add_argument("--accept-lost", action="store_true")
    ap.add_argument("--backup")
    return p


def main(argv):
    p = build_parser()
    args = p.parse_args(argv)            # 未知の引数は argparse が exit 2
    if args.self_test:
        return self_test()
    if not args.cmd:
        p.print_usage(sys.stderr)
        return 2
    try:
        today = datetime.date.today()
        if args.today:
            today = parse_day(args.today)
            if not today or not re.match(r"^\d{4}-\d{2}-\d{2}$", args.today):
                raise UsageError("--today は YYYY-MM-DD: %s" % args.today)
        d, guessed, cands = memory_dir_of(args)
        if guessed:
            print("ℹ️ --memory-dir 省略 — Claude Code の置き場所から推定: %s（候補 %d 件: %s）" % (
                d, len(cands), " / ".join(cands)), file=sys.stderr)
        root = target_root(args.root)
        if args.cmd == "audit":
            if not (0 < args.warn <= args.fail):
                raise UsageError("--warn と --fail は 0 < warn <= fail（百分率）")
            r = audit(d, {"today": today, "warn": args.warn, "fail": args.fail, "max_line": args.max_line,
                          "max_file_bytes": args.max_file_bytes, "stale_days": args.stale_days,
                          "volatile_days": args.volatile_days})
            print(json.dumps(r, ensure_ascii=False, indent=1) if args.json else render_audit(r))
            return 1 if r["violations"] else 0
        if args.cmd == "stage":
            r = stage(d, resolve_dir(args.out, root))
            print(json.dumps(r, ensure_ascii=False, indent=1) if args.json else
                  "✅ 複製した: %d ファイル（%d バイト）%s → %s（元は変えていない・検算一致・目録 %s）" % (
                      r["files"], r["bytes"], r["memory_dir"], r["staging"], MANIFEST))
            return 0
        if args.cmd == "diff":
            r = diff(d, resolve_dir(args.staging, root))
            print(json.dumps(r, ensure_ascii=False, indent=1) if args.json else render_diff(r))
            return 0
        if args.cmd == "apply":
            bk = resolve_dir(args.backup, root) if args.backup else None
            r, rc = apply(d, resolve_dir(args.staging, root), args.accept_lost, bk)
            if args.json:
                print(json.dumps(r, ensure_ascii=False, indent=1))
            else:
                print(render_diff(r))
                print("%s %s%s" % ("✅" if rc == 0 else "❌", r["reason"],
                                   "（バックアップ: %s）" % r["backup"] if r["backup"] else ""))
            return rc
    except ApplyFailed as e:
        print("❗ %s（バックアップ: %s）" % (e, e.backup), file=sys.stderr)
        return 2
    except UsageError as e:
        print("❗ %s" % e, file=sys.stderr)
        return 2
    except OSError as e:
        print("❗ 入出力の誤り: %s" % e, file=sys.stderr)
        return 2
    return 2


# ─── self-test（hermetic: tempfile に fixture を作り、終われば消す）──────────────
def _w(p, s):
    os.makedirs(os.path.dirname(p), exist_ok=True)
    with open(p, "w", encoding="utf-8") as fh:
        fh.write(s)


def self_test():
    import contextlib
    import io
    global _copy1, _before_swap
    cases = []

    def check(name, cond):
        cases.append((name, bool(cond)))

    def run(argv):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            try:
                rc = main(argv)
            except SystemExit as e:
                rc = e.code if isinstance(e.code, int) else 2
        return rc, out.getvalue() + err.getvalue()

    def js(o):
        try:
            return json.loads(o[o.index("{"):])
        except ValueError:
            return {}

    def store(path, files):
        for k, v in files.items():
            _w(os.path.join(path, k), v)
        return path

    T = ["--today", "2026-03-20"]
    tmp = tempfile.mkdtemp(prefix="memory-dream-st-")
    try:
        mem = os.path.join(tmp, "mem")
        _w(os.path.join(mem, "MEMORY.md"),
           "# 索引\n- [build](build.md) — ビルドの手順\n- [[deploy-notes]] — 配置の注意\n"
           "- [old](gone.md) — 消えた話題\n"
           "ここはリンクの無い本文の行で、索引ではなく本文になっている例。" + "あ" * 210 + "\n")
        _w(os.path.join(mem, "build.md"),
           "---\nname: build\ndescription: ビルド\nmetadata:\n  type: reference\n  modified: 2026-03-15\n---\n"
           "手順は scripts/build.sh。関連は [[deploy-notes]]。\n"
           "PR #42 レビュー待ち（03/01）\n"
           "PR #43 マージ中（2026-03-18）\n"
           "PR #44 確認中（2026-02-01 時点・未再確認）\n")
        _w(os.path.join(mem, "deploy.md"),
           "---\nname: deploy-notes\ndescription: 配置\nmetadata:\n  type: project\n---\n"
           "出典 https://example.com/runbook と run 9876543 の記録。最終確認: 2026-01-10\n")
        _w(os.path.join(mem, "lonely.md"),
           "---\nname: lonely\ntype: feedback\n---\n本文のみ\n" + "x" * 4200 + "\n")

        # audit — block 側（リンク切れ）と各検出
        rc, o = run(["audit", "--memory-dir", mem, "--json"] + T)
        r = js(o)
        check("audit: リンク切れがあれば exit 1", rc == 1 and len(r.get("broken_links", [])) == 1
              and r["broken_links"][0]["target"] == "gone.md")
        check("audit: 分母つき（索引 1 + 話題 3）", r.get("files") == 4 and r.get("topics") == 3)
        check("audit: [[slug]] を name で解決（deploy-notes → deploy.md は孤児でない）",
              "deploy.md" not in r.get("orphans", []))
        check("audit: どこからも参照されない話題を孤児に出す", r.get("orphans") == ["lonely.md"])
        check("audit: metadata: の下のネストした type と top-level の type を読む",
              r.get("types") == {"reference": 1, "project": 1, "feedback": 1})
        check("audit: 4KB 超のファイルを出す", [x["file"] for x in r.get("big_files", [])] == ["lonely.md"])
        ix = r.get("index", {})
        check("audit: 長すぎる索引行とリンクの無い本文行の割合", len(ix.get("long_lines", [])) == 1
              and ix.get("body_lines") == 4 and ix.get("no_link_lines") == 1)
        fr = r.get("freshness", {})
        check("audit: 鮮度 — 最終確認の日付で超過・日付なしは不明（0 と混ぜない）",
              fr.get("fresh") == 1 and [x["file"] for x in fr.get("stale", [])] == ["deploy.md"]
              and fr.get("unknown") == ["lonely.md"])
        v = r.get("volatile", {})
        cl = [x["line"] for x in v.get("candidates", [])]
        check("audit: 揮発する記述 — 7 日超前（03/01 は年を補う）だけ候補・2 日前は候補にしない",
              cl == [9] and v["candidates"][0]["date"] == "2026-03-01" and v.get("lines_with_date") == 3)
        check("audit: 「時点・未再確認」と明示した行は候補と分けて数える", len(v.get("acknowledged", [])) == 1)
        rc, o = run(["audit", "--memory-dir", mem] + T)
        check("audit: 人向け出力に分母と判定", "走査 4 ファイル" in o and "リンク %d 本中 1 本" % r.get("links", -1) in o
              and "❌ 違反あり" in o)

        # audit — pass 側（リンク切れを直すと警告だけで exit 0）
        _w(os.path.join(mem, "MEMORY.md"),
           "# 索引\n- [build](build.md) — ビルドの手順\n- [[deploy-notes]] — 配置の注意\n- [[lonely]]\n")
        rc, o = run(["audit", "--memory-dir", mem, "--json"] + T)
        check("audit: 違反が無ければ警告だけでも exit 0", rc == 0 and js(o).get("verdict") == "warn")

        # audit — 予算（90% 超は違反・70% 超は警告）
        big = os.path.join(tmp, "big")
        _w(os.path.join(big, "MEMORY.md"), "".join("- [[t]] 行 %d\n" % i for i in range(190)))
        _w(os.path.join(big, "t.md"), "---\nname: t\nmetadata:\n  modified: 2026-03-19\n---\n本文\n")
        rc, o = run(["audit", "--memory-dir", big, "--json"] + T)
        check("audit: 索引 190/200 行（95%）は違反 exit 1", rc == 1 and js(o)["budget"][0]["level"] == "fail")
        rc, o = run(["audit", "--memory-dir", big, "--json", "--fail", "96"] + T)
        check("audit: --fail で閾値を変えられる（96% なら警告で exit 0）", rc == 0 and js(o)["budget"][0]["level"] == "warn")

        # 代替手順: 索引の本文行を話題ファイルへ移す → 予算内で合格 → diff/apply まで通す
        st0 = os.path.join(tmp, "st0")
        rc, _ = run(["stage", "--memory-dir", big, "--out", st0])
        _w(os.path.join(st0, "MEMORY.md"), "- [[t]] 索引行の中身は t.md へ移した\n")
        _w(os.path.join(st0, "t.md"), "---\nname: t\nmetadata:\n  modified: 2026-03-19\n---\n本文\n"
           + "".join("行 %d\n" % i for i in range(190)))
        rc, o = run(["audit", "--memory-dir", st0, "--json"] + T)
        check("代替手順: 索引の行を話題ファイルへ移すと予算内で exit 0", rc == 0 and js(o)["budget"][0]["level"] == "ok")
        rc, o = run(["apply", "--memory-dir", big, "--staging", st0, "--backup", os.path.join(tmp, "bk0"), "--json"])
        rc2, o2 = run(["audit", "--memory-dir", big, "--json"] + T)
        check("代替手順: 移した整理を apply し audit を回し直すと予算内で exit 0",
              rc == 0 and js(o).get("applied") is True and rc2 == 0 and js(o2)["budget"][0]["level"] == "ok")

        # 入力の誤り
        rc, _ = run(["audit", "--memory-dir", os.path.join(tmp, "nope")] + T)
        check("audit: ストアが無ければ exit 2", rc == 2)
        os.makedirs(os.path.join(tmp, "noindex"))
        _w(os.path.join(tmp, "noindex", "a.md"), "x\n")
        rc, o = run(["audit", "--memory-dir", os.path.join(tmp, "noindex")] + T)
        check("audit: MEMORY.md が無ければ「対象なし」exit 2（0 件と混ぜない）", rc == 2 and "対象なし" in o)
        rc, _ = run(["audit", "--memory-dir", mem, "--today", "2026-13-01"])
        check("audit: --today が読めなければ exit 2", rc == 2)
        rc, _ = run(["audit", "--memory-dir", mem, "--warn", "95"] + T)
        check("audit: --warn > --fail は exit 2", rc == 2)
        os.makedirs(os.path.join(tmp, "rootx", "mm"))
        _w(os.path.join(tmp, "rootx", "mm", "MEMORY.md"), "- 空\n")
        old = os.environ.get("PH_TARGET_ROOT")
        os.environ["PH_TARGET_ROOT"] = os.path.join(tmp, "rootx")
        try:
            rc, o = run(["audit", "--memory-dir", "mm", "--json"] + T)
        finally:
            if old is None:
                os.environ.pop("PH_TARGET_ROOT", None)
            else:
                os.environ["PH_TARGET_ROOT"] = old
        r = js(o)
        check("audit: 相対の --memory-dir は PH_TARGET_ROOT から解く（話題 0 件は警告で不明と出す）",
              rc == 0 and r.get("files") == 1 and r.get("verdict") == "warn" and "話題ファイル 0 件" in r["warnings"][0])
        e1 = store(os.path.join(tmp, "e1"), {"MEMORY.md": ""})
        rc, o = run(["audit", "--memory-dir", e1] + T)
        check("audit: 空の索引・話題 0 件は「対象なし」exit 2（走査 0 件を合格にしない）", rc == 2 and "対象なし" in o)

        # stage
        before = tree_digest(mem)[0]
        stg = os.path.join(tmp, "stg")
        rc, o = run(["stage", "--memory-dir", mem, "--out", stg])
        check("stage: 丸ごと複製し元は変えない・目録を残す", rc == 0 and tree_digest(stg)[0] == before == tree_digest(mem)[0]
              and "4 ファイル" in o and os.path.isfile(os.path.join(stg, MANIFEST)))
        rc, _ = run(["stage", "--memory-dir", mem, "--out", stg])
        check("stage: 空でない --out は上書きしない exit 2", rc == 2)
        rc, _ = run(["stage", "--memory-dir", mem, "--out", os.path.join(mem, "inner")])
        check("stage: ストアの中への複製は exit 2", rc == 2 and not os.path.exists(os.path.join(mem, "inner")))

        # 整理（staging の上で）: lonely を消す・揮発行を書き直す・鮮度の日付を進める
        _w(os.path.join(stg, "MEMORY.md"), "# 索引\n- [build](build.md) — ビルドの手順\n- [[deploy-notes]] — 配置の注意\n")
        _w(os.path.join(stg, "build.md"),
           "---\nname: build\ndescription: ビルド\nmetadata:\n  type: reference\n  modified: 2026-03-20\n---\n"
           "手順は scripts/build.sh を見る。関連は [[deploy-notes]]。\n"
           "PR #42 は 03/05 にマージ済み（最終確認: 2026-03-20）\n"
           "PR #44 確認中（2026-02-01 時点・未再確認）\n")
        _w(os.path.join(stg, "deploy.md"),
           "---\nname: deploy-notes\ndescription: 配置\nmetadata:\n  type: project\n---\n"
           "出典 https://example.com/runbook。最終確認: 2026-03-20\n")
        os.remove(os.path.join(stg, "lonely.md"))
        rc, o = run(["diff", "--memory-dir", mem, "--staging", stg, "--json"])
        r = js(o)
        lost = {x["token"] for x in r.get("lost", []) if x["kind"] != "file"}
        check("diff: 追加/削除/変更の数", rc == 0 and r.get("removed") == ["lonely.md"] and len(r.get("modified", [])) == 3
              and r.get("added") == [])
        check("diff: バイト変化", r.get("bytes_delta", 0) < 0 and r.get("bytes_before", 0) > r.get("bytes_after", 0))
        check("diff: 消えた事実の候補（#番号・数字・日付）を出す",
              {"#43", "9876543", "03/01", "2026-03-18"} <= lost)
        check("diff: 残った事実（URL・パス・#42）と鮮度の印の日付は候補にしない",
              not ({"https://example.com/runbook", "scripts/build.sh", "#42", "2026-03-15", "2026-01-10"} & lost))
        check("diff: 事実トークンの無いファイルの削除も候補に出す（中身が整理後に無い）",
              [x["file"] for x in r.get("lost", []) if x["kind"] == "file"] == ["lonely.md"])
        rc, o = run(["diff", "--memory-dir", mem, "--staging", stg])
        check("diff: 人向け出力に分母", "元の事実トークン %d 件中 %d 件" % (r["fact_tokens"], len(lost)) in o
              and "削除・変更したファイル 4 件中 中身を追えないもの 1 件" in o)

        # apply — block 側
        rc, o = run(["apply", "--memory-dir", mem, "--staging", stg])
        check("apply: 消えた事実の候補があれば exit 1・元は変えない", rc == 1 and tree_digest(mem)[0] == before)

        # 代替手順: 消えた事実を整理後へ戻す（lonely は残す）→ 候補 0 で置き換え
        with open(os.path.join(stg, "build.md"), "a", encoding="utf-8") as fh:
            fh.write("PR #43 は 2026-03-18 時点でマージ中（2026-03-18 時点・未再確認）。run 9876543。"
                     "旧記述: PR #42 レビュー待ち（03/01）\n")
        shutil.copy2(os.path.join(mem, "lonely.md"), os.path.join(stg, "lonely.md"))
        bk = os.path.join(tmp, "bk")
        rc, o = run(["apply", "--memory-dir", mem, "--staging", stg, "--backup", bk, "--json"])
        r = js(o)
        check("代替手順: 消えた事実を戻すと apply exit 0・元はバックアップ済み",
              rc == 0 and r.get("applied") is True and not r.get("lost") and tree_digest(bk)[0] == before
              and tree_digest(mem)[0] == tree_digest(stg)[0])
        check("apply: 差し替えの作業ディレクトリを残さない",
              not [x for x in os.listdir(tmp) if x.startswith(".memory-dream-")])
        rc, o = run(["apply", "--memory-dir", mem, "--staging", stg])
        check("apply: 差分なしなら置き換えず exit 0", rc == 0 and "差分なし" in o)

        # apply --accept-lost（バックアップは一時ディレクトリ）
        stg2 = os.path.join(tmp, "stg2")
        run(["stage", "--memory-dir", mem, "--out", stg2])
        _w(os.path.join(stg2, "deploy.md"), "---\nname: deploy-notes\n---\n短くした\n")
        rc, o = run(["apply", "--memory-dir", mem, "--staging", stg2, "--json"])
        check("apply: URL が消えると exit 1", rc == 1 and any(x["kind"] == "url" for x in js(o).get("lost", [])))
        rc, o = run(["apply", "--memory-dir", mem, "--staging", stg2, "--accept-lost", "--json"])
        r = js(o)
        bkp = r.get("backup") or ""
        check("apply: --accept-lost なら一時ディレクトリへバックアップして置き換える",
              rc == 0 and r.get("applied") is True and os.path.isdir(bkp) and not inside(bkp, tmp)
              and os.path.isfile(os.path.join(bkp, "deploy.md")))
        if bkp and os.path.basename(bkp).startswith("memory-dream-backup-"):
            shutil.rmtree(bkp, ignore_errors=True)

        stg3 = os.path.join(tmp, "stg3")
        run(["stage", "--memory-dir", mem, "--out", stg3])
        os.remove(os.path.join(stg3, "MEMORY.md"))
        rc, _ = run(["apply", "--memory-dir", mem, "--staging", stg3, "--accept-lost"])
        check("apply: 整理後に MEMORY.md が無ければ exit 2（索引を消さない）", rc == 2
              and os.path.isfile(os.path.join(mem, "MEMORY.md")))
        hand = store(os.path.join(tmp, "hand"), {"MEMORY.md": "- [[build]] 手で作った\n"})
        rc, o = run(["apply", "--memory-dir", mem, "--staging", hand, "--accept-lost"])
        check("apply: stage で作っていない整理後は exit 2（並行の書き込みを測れない）", rc == 2 and MANIFEST in o)
        rc, _ = run(["bogus"])
        check("使い方の誤りは exit 2", rc == 2)

        # 置き換えの途中失敗: 元は空にならず exit 2・バックアップの場所を出す
        f2 = store(os.path.join(tmp, "f2"), {"MEMORY.md": "- [a](a.md)\n", "a.md": "PR #100 大事な事実\n"})
        fs2 = os.path.join(tmp, "fs2")
        run(["stage", "--memory-dir", f2, "--out", fs2])
        b2 = tree_digest(f2)[0]
        if hasattr(os, "mkfifo"):
            os.mkfifo(os.path.join(fs2, "0pipe"))
            rc, o = run(["apply", "--memory-dir", f2, "--staging", fs2])
            check("apply: 整理後に FIFO があれば何も変えず exit 2", rc == 2 and "通常ファイルでない" in o
                  and tree_digest(f2)[0] == b2)
            os.remove(os.path.join(fs2, "0pipe"))
        _w(os.path.join(fs2, "MEMORY.md"), "- [a](a.md) 改\n")
        real = _copy1

        def failing(s, t):
            if ".memory-dream-new-" in t:
                raise OSError("書き込みに失敗（再現）")
            return real(s, t)
        _copy1 = failing
        try:
            bk2 = os.path.join(tmp, "bk2")
            rc, o = run(["apply", "--memory-dir", f2, "--staging", fs2, "--backup", bk2])
        finally:
            _copy1 = real
        check("apply: 置き換えの途中で失敗しても元はそのまま・exit 2・バックアップの場所を出す",
              rc == 2 and tree_digest(f2)[0] == b2 and bk2 in o and tree_digest(bk2)[0] == b2
              and not [x for x in os.listdir(tmp) if x.startswith(".memory-dream-")])
        shutil.rmtree(bk2)
        rc, o = run(["apply", "--memory-dir", f2, "--staging", fs2, "--backup", bk2])
        check("代替手順: 失敗の原因が無くなれば同じ整理後で apply が通る", rc == 0
              and "改" in read_text(os.path.join(f2, "MEMORY.md"))[0])

        # stage 後に元へ書き足された話題（並行の書き込み）は消さない
        d1 = store(os.path.join(tmp, "d1"), {"MEMORY.md": "- [[a]]\n", "a.md": "---\nname: a\n---\nPR #11 メモ\n"})
        s1 = os.path.join(tmp, "s1")
        run(["stage", "--memory-dir", d1, "--out", s1])
        _w(os.path.join(s1, "a.md"), "---\nname: a\n---\nPR #11 メモ（整理済み）\n")
        with open(os.path.join(d1, "MEMORY.md"), "a", encoding="utf-8") as fh:
            fh.write("- [[b]]\n")
        _w(os.path.join(d1, "b.md"), "本番の前に必ず手元で再現を取る\n")
        rc, o = run(["apply", "--memory-dir", d1, "--staging", s1, "--accept-lost", "--json"])
        r = js(o)
        check("apply: stage 後に元へ足された話題が整理後に無ければ --accept-lost でも exit 1",
              rc == 1 and os.path.isfile(os.path.join(d1, "b.md"))
              and r.get("since_stage", {}).get("unresolved") == ["MEMORY.md", "b.md"])
        shutil.copy2(os.path.join(d1, "b.md"), os.path.join(s1, "b.md"))
        shutil.copy2(os.path.join(d1, "MEMORY.md"), os.path.join(s1, "MEMORY.md"))
        rc, o = run(["apply", "--memory-dir", d1, "--staging", s1, "--backup", os.path.join(tmp, "bk3")])
        check("代替手順: 足された話題を整理後へ同じ内容で写すと apply が通る", rc == 0
              and os.path.isfile(os.path.join(d1, "b.md")) and "整理済み" in read_text(os.path.join(d1, "a.md"))[0])

        # .md でないファイル・トークンの無いファイルの削除
        n1 = store(os.path.join(tmp, "n1"), {"MEMORY.md": "- [[a]]\n- [[c]]\n", "a.md": "#5 の件\n",
                                             "c.md": "手で確かめる手順だけを書いたメモ\n",
                                             "notes.json": "{\"k\": \"大事な値 98765\"}\n"})
        ns1 = os.path.join(tmp, "ns1")
        run(["stage", "--memory-dir", n1, "--out", ns1])
        os.remove(os.path.join(ns1, "notes.json"))
        os.remove(os.path.join(ns1, "c.md"))
        _w(os.path.join(ns1, "MEMORY.md"), "- [[a]]\n")
        rc, o = run(["apply", "--memory-dir", n1, "--staging", ns1, "--json"])
        r = js(o)
        lf = sorted(x["file"] for x in r.get("lost", []) if x["kind"] == "file")
        check("apply: .md でないファイル・トークンの無いファイルを消すと exit 1（中身の数字も候補）",
              rc == 1 and lf == ["c.md", "notes.json"] and "98765" in {x["token"] for x in r["lost"]}
              and os.path.isfile(os.path.join(n1, "notes.json")))
        _w(os.path.join(ns1, "a.md"), "#5 の件\n手で確かめる手順だけを書いたメモ\n")
        rc, o = run(["diff", "--memory-dir", n1, "--staging", ns1, "--json"])
        check("代替手順: 消したファイルの行を統合先へ移すとそのファイルは候補から外れる",
              [x["file"] for x in js(o).get("lost", []) if x["kind"] == "file"] == ["notes.json"])

        # トークンは統合先へ移したが、文（手順・判断）が消えたファイル
        m1 = store(os.path.join(tmp, "m1"), {"MEMORY.md": "- [[a]]\n- [[b]]\n", "a.md": "PR #61 の件\n",
                                             "b.md": "PR #62 は本番の前に必ず手元で再現を取る\n"})
        ms1 = os.path.join(tmp, "ms1")
        run(["stage", "--memory-dir", m1, "--out", ms1])
        os.remove(os.path.join(ms1, "b.md"))
        _w(os.path.join(ms1, "MEMORY.md"), "- [[a]]\n")
        _w(os.path.join(ms1, "a.md"), "PR #61 の件 / PR #62\n")
        rc, o = run(["apply", "--memory-dir", m1, "--staging", ms1, "--json"])
        r = js(o)
        check("apply: トークンが残っても、消したファイルの文が整理後に無ければ exit 1（ファイル単位の候補）",
              rc == 1 and r.get("lost_tokens") == 0 and [x["file"] for x in r.get("lost", [])] == ["b.md"]
              and os.path.isfile(os.path.join(m1, "b.md")))
        _w(os.path.join(ms1, "a.md"), "PR #61 の件\n- PR #62 は本番の前に必ず手元で再現を取る\n")
        rc, o = run(["apply", "--memory-dir", m1, "--staging", ms1, "--backup", os.path.join(tmp, "bkm1")])
        check("代替手順: 文を統合先へ移すと（箇条書きの印は問わない）apply が通る",
              rc == 0 and not os.path.exists(os.path.join(m1, "b.md")))

        # 短い番号と、より長いトークンに含まれるだけの消失
        t1 = store(os.path.join(tmp, "t1"), {"MEMORY.md": "- [[a]]\n", "a.md": "---\nname: a\n---\n"
                   "PR #7 は判断待ち / issue #12 / port 808 / https://example.com/a / scripts/x.sh / run 4711\n"})
        ts1 = os.path.join(tmp, "ts1")
        run(["stage", "--memory-dir", t1, "--out", ts1])
        _w(os.path.join(ts1, "a.md"), "---\nname: a\n---\n"
           "issue #123 / port 8080 / https://example.com/abc / scripts/x.sh.bak / 比 2.4711\n")
        rc, o = run(["apply", "--memory-dir", t1, "--staging", ts1, "--json"])
        lost = {x["token"] for x in js(o).get("lost", [])}
        check("apply: #7 と、#123・8080・…/abc・x.sh.bak・2.4711 に含まれるだけの #12・808・…/a・x.sh・4711 を消えた扱い（exit 1）",
              rc == 1 and {"#7", "#12", "808", "https://example.com/a", "scripts/x.sh", "4711"} <= lost)
        _w(os.path.join(ts1, "a.md"), "---\nname: a\n---\nPR #7 は判断待ち。issue #12（#123 へ）/ port 808（8080 へ）"
           "/ https://example.com/a → https://example.com/abc / scripts/x.sh → scripts/x.sh.bak / run 4711\n")
        rc, o = run(["diff", "--memory-dir", t1, "--staging", ts1, "--json"])
        check("代替手順: 元のトークンを残せば候補 0 件", rc == 0 and js(o).get("lost") == [])

        # symlink・リンク先の無い symlink は exit 2（辿るか写すかを決めない）
        ext = store(os.path.join(tmp, "ext", "sub"), {"inner.md": "---\nname: inner\n---\nPR #555\n"})
        l1 = store(os.path.join(tmp, "l1"), {"MEMORY.md": "- [[inner]]\n"})
        g1 = store(os.path.join(tmp, "g1"), {"MEMORY.md": "- [[a]]\n", "a.md": "x\n"})
        if hasattr(os, "symlink"):
            os.symlink(ext, os.path.join(l1, "linked"))
            os.symlink(os.path.join(tmp, "nowhere.md"), os.path.join(g1, "dead.md"))
            rc, o = run(["audit", "--memory-dir", l1] + T)
            rc2, _ = run(["stage", "--memory-dir", l1, "--out", os.path.join(tmp, "ls1")])
            check("audit/stage: symlink のディレクトリがあれば exit 2（リンク切れの誤報や消失にしない）",
                  rc == 2 and "symlink" in o and rc2 == 2 and not os.path.exists(os.path.join(tmp, "ls1", "MEMORY.md")))
            rc, o = run(["audit", "--memory-dir", g1] + T)
            rc2, _ = run(["stage", "--memory-dir", g1, "--out", os.path.join(tmp, "gs1")])
            check("audit/stage: リンク先の無い symlink は exit 2（トレースバックの exit 1 にしない）", rc == 2 and rc2 == 2)

        # コードの中の [[ ]] はリンクでない
        c1 = store(os.path.join(tmp, "c1"), {"MEMORY.md": "- [[s]]\n", "s.md": "---\nname: s\n---\n"
                   "```bash\nif [[ -f \"$X\" ]]; then echo ok; fi\n```\nインラインの `[[not-a-link]]` も数えない\n"})
        rc, o = run(["audit", "--memory-dir", c1, "--json"] + T)
        check("audit: コードフェンス・インラインコードの [[ ]] はリンク切れにしない", rc == 0 and js(o).get("broken_links") == [])

        # 正当なリンクの形（<空白入り>・%20・BOM・[[a.md]]・ストアの外の実在ファイル）
        _w(os.path.join(tmp, "outside", "spec.md"), "外の仕様\n")
        e3 = store(os.path.join(tmp, "e3"), {
            "MEMORY.md": "- [sp1](my%20file.md)\n- [sp2](<my file2.md>)\n- [[deploy-notes]]\n- [[k.md]]\n"
                         "- [spec](../outside/spec.md)\n",
            "my file.md": "a\n", "my file2.md": "b\n", "k.md": "k\n",
            "dn.md": "﻿---\nname: deploy-notes\n---\nx\n"})
        rc, o = run(["audit", "--memory-dir", e3, "--json"] + T)
        r = js(o)
        check("audit: <空白入り>・%20・BOM の name・[[a.md]]・ストアの外の実在ファイルを正しく解く",
              rc == 0 and r.get("broken_links") == [] and r.get("orphans") == [] and len(r.get("external_links", [])) == 1)
        with open(os.path.join(e3, "MEMORY.md"), "a", encoding="utf-8") as fh:
            fh.write("- [none](../outside/none.md)\n")
        rc, o = run(["audit", "--memory-dir", e3, "--json"] + T)
        check("audit: ストアの外でも実在しないリンクはリンク切れ exit 1",
              rc == 1 and [x["target"] for x in js(o).get("broken_links", [])] == ["../outside/none.md"])

        # 揮発する記述: 未来の年なし日付・分数・任意の「〜中」・最終確認と同じ行
        v1 = store(os.path.join(tmp, "v1"), {"MEMORY.md": "- [[v]]\n", "v.md": "---\nname: v\n---\n"
                   "12/25 リリース予定（来月）\n進捗 1/2 予定どおり\nデプロイ中（2026-10-01）\nテスト中 2026-10-01\n"
                   "最終確認: 2026-11-08 ただし PR #9 マージ中（2026-09-01）\n途中で止めた件（2026-09-01）\n"})
        rc, o = run(["audit", "--memory-dir", v1, "--json", "--today", "2026-11-09"])
        r = js(o)
        check("audit: 未来の 12/25・分数 1/2・途中 は候補にせず、デプロイ中・テスト中・最終確認と同じ行のマージ中を候補にする",
              rc == 0 and [x["line"] for x in r["volatile"]["candidates"]] == [6, 7, 8] and r["freshness"]["fresh"] == 1)
        v2 = store(os.path.join(tmp, "v2"), {"MEMORY.md": "- [[v]]\n", "v.md": "---\nname: v\n---\n"
                   "PR #8 レビュー待ち（01/05）\n"})
        rc, o = run(["audit", "--memory-dir", v2, "--json", "--today", "2026-11-09"])
        c = js(o)["volatile"]["candidates"]
        check("audit: 年の無い 01/05 は今年と読み 10 か月前の候補にする（来年の予定に化けさせない）",
              rc == 0 and len(c) == 1 and c[0]["date"] == "2026-01-05")
        _w(os.path.join(v2, "v.md"), "---\nname: v\n---\nPR #8 は 2026-01-05 にマージ済み（最終確認: 2026-11-09）\n")
        rc, o = run(["audit", "--memory-dir", v2, "--json", "--today", "2026-11-09"])
        check("代替手順: live で確かめて今の状態へ書き直すと候補 0", rc == 0 and js(o)["volatile"]["candidates"] == [])

        # 鮮度の印の別表記と、本文の modified: 行
        k1 = store(os.path.join(tmp, "k1"), {"MEMORY.md": "- [[a]]\n", "a.md": "---\nname: a\nmodified: 2026-01-01\n---\n"
                   "最終確認：2026/11/01\nmodified: 2026-02-02 に設定を変えた\n"})
        rc, o = run(["audit", "--memory-dir", k1, "--json", "--today", "2026-11-09"])
        check("audit: 「最終確認：YYYY/MM/DD」も鮮度の印として読む", rc == 0 and js(o)["freshness"]["unknown"] == []
              and js(o)["freshness"]["fresh"] == 1)
        ks1 = os.path.join(tmp, "ks1")
        run(["stage", "--memory-dir", k1, "--out", ks1])
        _w(os.path.join(ks1, "a.md"), "---\nname: a\nmodified: 2026-11-09\n---\n最終確認: 2026-11-09\n")
        rc, o = run(["diff", "--memory-dir", k1, "--staging", ks1, "--json"])
        lost = {x["token"] for x in js(o).get("lost", [])}
        check("diff: 本文の modified: 行の日付は数え、frontmatter の modified: は数えない",
              "2026-02-02" in lost and "2026-01-01" not in lost)

        # 事実トークン 0 件は「不明」で、apply は確認なしに通さない
        z1 = store(os.path.join(tmp, "z1"), {"MEMORY.md": "- [[a]]\n", "a.md": "---\nname: a\n---\nただの文章\n"})
        zs1 = os.path.join(tmp, "zs1")
        run(["stage", "--memory-dir", z1, "--out", zs1])
        _w(os.path.join(zs1, "a.md"), "---\nname: a\n---\nただの文章を短く\n")
        rc, o = run(["diff", "--memory-dir", z1, "--staging", zs1])
        rc2, o2 = run(["apply", "--memory-dir", z1, "--staging", zs1])
        check("diff/apply: 事実トークン 0 件は ✅ にせず不明・元の行が整理後に無ければ apply は exit 1", rc == 0
              and "トークンでは不明" in o and "✅ 消えた事実" not in o and "[line] a.md（1 行）" in o
              and rc2 == 1 and "測れない" in o2 and "ただの文章を短く" not in read_text(os.path.join(z1, "a.md"))[0])
        rc, o = run(["apply", "--memory-dir", z1, "--staging", zs1, "--accept-lost", "--backup", os.path.join(tmp, "bkz")])
        check("代替手順: 確認のうえ --accept-lost なら通る", rc == 0)
        z2 = store(os.path.join(tmp, "z2"), {"MEMORY.md": "- [[a]]\n", "a.md": "---\nname: a\n---\n二行目\n一行目\n"})
        zs2 = os.path.join(tmp, "zs2")
        run(["stage", "--memory-dir", z2, "--out", zs2])
        _w(os.path.join(zs2, "a.md"), "---\nname: a\n---\n- 一行目\n- 二行目\n足した行\n")
        rc, o = run(["apply", "--memory-dir", z2, "--staging", zs2, "--backup", os.path.join(tmp, "bkz2")])
        check("代替手順: 事実トークン 0 件でも元の行がすべて整理後に在れば --accept-lost なしで通る（❓ は出す）",
              rc == 0 and "❓" in o and "足した行" in read_text(os.path.join(z2, "a.md"))[0])

        # UTF-8 でないファイルは「不明」として出す
        u1 = store(os.path.join(tmp, "u1"), {"MEMORY.md": "- [[sj]]\n"})
        with open(os.path.join(u1, "sj.md"), "wb") as fh:
            fh.write("PR #321 ".encode() + "設定の手順".encode("shift_jis") + b"\n")
        rc, o = run(["audit", "--memory-dir", u1, "--json"] + T)
        check("audit: UTF-8 で読めないファイルを警告に出す（黙って合格にしない）",
              rc == 0 and js(o).get("unreadable") == ["sj.md"] and any("UTF-8" in w for w in js(o)["warnings"]))

        # dreaming の 1 回を通しで: audit → stage → 整理 → diff → apply → audit を回し直す
        ff = store(os.path.join(tmp, "ff"), {
            "MEMORY.md": "- [[t]] 手順\nリンクの無い本文の行 run 4242\n",
            "t.md": "---\nname: t\nmetadata:\n  type: project\n---\nPR #31 レビュー待ち（2026-03-01）\n"})
        rc1, o1 = run(["audit", "--memory-dir", ff, "--json"] + T)
        fs = os.path.join(tmp, "ffs")
        rc2, _ = run(["stage", "--memory-dir", ff, "--out", fs])
        _w(os.path.join(fs, "MEMORY.md"), "- [[t]] 手順\n")
        _w(os.path.join(fs, "t.md"), "---\nname: t\nmetadata:\n  type: project\n---\n"
           "PR #31 は 2026-03-01 に出し 2026-03-19 にマージ済み（最終確認: 2026-03-20）\nrun 4242 の記録\n")
        rc3, o3 = run(["diff", "--memory-dir", ff, "--staging", fs, "--json"])
        rc4, _ = run(["apply", "--memory-dir", ff, "--staging", fs, "--backup", os.path.join(tmp, "ffb")])
        rc5, o5 = run(["audit", "--memory-dir", ff, "--json"] + T)
        check("通し: audit（警告）→ stage → 整理 → diff（候補 0）→ apply → audit を回し直すと合格",
              rc1 == 0 and js(o1).get("verdict") == "warn" and js(o1)["index"]["no_link_lines"] == 1
              and rc2 == 0 and rc3 == 0 and js(o3).get("lost") == [] and rc4 == 0
              and rc5 == 0 and js(o5).get("verdict") == "pass")

        # バックアップの後・差し替えの直前に元へ書き込まれたら、差し替え前の中身を消さずに残して exit 1
        w1 = store(os.path.join(tmp, "win", "w1"), {"MEMORY.md": "- [[a]]\n", "a.md": "PR #71\n"})
        ws1 = os.path.join(tmp, "ws1")
        run(["stage", "--memory-dir", w1, "--out", ws1])
        _w(os.path.join(ws1, "a.md"), "PR #71（整理済み）\n")
        _before_swap = lambda d: _w(os.path.join(d, "late.md"), "差し替えの直前に書かれた事実 #72\n")
        try:
            rc, o = run(["apply", "--memory-dir", w1, "--staging", ws1, "--backup", os.path.join(tmp, "bkw1"), "--json"])
        finally:
            _before_swap = lambda d: None
        r = js(o)
        kept = r.get("kept_old") or ""
        check("apply: 差し替えの直前に元へ書き込まれた分は消さずに残して exit 1・バックアップの場所も出す",
              rc == 1 and os.path.isfile(os.path.join(kept, "late.md")) and r.get("backup") == os.path.join(tmp, "bkw1"))
        if kept:
            shutil.copy2(os.path.join(kept, "late.md"), os.path.join(w1, "late.md"))
            shutil.rmtree(kept)
        rc, o = run(["audit", "--memory-dir", w1, "--json"] + T)
        check("代替手順: 残した中身から要るものを戻すと記憶ストアに整理後と書き込みの両方が在る",
              "整理済み" in read_text(os.path.join(w1, "a.md"))[0] and os.path.isfile(os.path.join(w1, "late.md"))
              and js(o).get("files") == 3)

        # --memory-dir 省略時の推定: git worktree の中ではリポ本体を先に
        git = shutil.which("git")
        if git:
            repo, wt = os.path.join(tmp, "repo"), os.path.join(tmp, "wt")
            os.makedirs(repo)
            g = ["git", "-c", "core.hooksPath=/dev/null", "-c", "commit.gpgsign=false",
                 "-c", "user.name=t", "-c", "user.email=t@example.com"]
            subprocess.run(g + ["init", "-q"], cwd=repo, capture_output=True)
            subprocess.run(g + ["commit", "-q", "--allow-empty", "-m", "i"], cwd=repo, capture_output=True)
            subprocess.run(g + ["worktree", "add", "-q", "-b", "w", wt], cwd=repo, capture_output=True)
            if os.path.isdir(wt):
                roots = [os.path.realpath(x) for x in memory_roots(cwd=wt, use_env=False)]
                check("推定: worktree の中ではリポ本体のルートを先に・worktree のルートを次に",
                      roots == [os.path.realpath(repo), os.path.realpath(wt)])
    finally:
        _copy1 = shutil.copy2
        _before_swap = lambda d: None
        shutil.rmtree(tmp, ignore_errors=True)

    for name, ok in cases:
        print("  %s %s" % ("✅" if ok else "❌", name))
    passed = sum(1 for _, ok in cases if ok)
    print("%s memory-dream self-test: %d/%d passed" % ("✅" if passed == len(cases) else "❌", passed, len(cases)))
    return 0 if passed == len(cases) and cases else 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
