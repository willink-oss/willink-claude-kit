#!/usr/bin/env python3
"""wiki-check.py — エージェントが書いて育てる wiki（1 エンティティ 1 ページ）の形・鮮度・大きさを決定論で検査する。

なぜ在るか:
  wiki は「今どうなっているか」の地図で、時系列の記録や個別メモ（原典）の上に置く。地図は
  ①索引から外れたページ・存在しないページへのリンクが溜まる ②書き手が複数いると上書きで消える
  ③鮮度が切れても見た目は正しい ④原典より大きく育つ（要約でなく複写になる）、の 4 つで黙って腐る。
  どれも目で見ても気づきにくいので、機械で数える。判定は exit code で返す（自己申告を使わない）。

  last_verified の日付だけを進めると鮮度の検査は黙る（鮮度は同意ではない）。だから本文に
  「検証の根拠の行」（見出しでない 1 行に、last_verified と同じ日付と、確認・突き合わせ・照合・変化なし・差分
  のどれかの語）が無いページは落とす。行の中身が本当かまでは機械は見られない（形だけを見る）。

何を見るか:
  index      index.md（無ければ README.md）が全ページを列挙しているか（索引漏れ / 索引にあるが実体なし）
  frontmatter title・owner・last_verified（YYYY-MM-DD）・sources 1 件以上。kind は書くなら空にしない
  links      [[slug]] と相対の .md リンクのリンク切れ / どこからも参照されない孤児 /
             索引からだけ参照される「弱い」ページ（警告・件数）。ページ以外の埋め込み ![[x.png]] は見ない
  sources    ローカルパスが --source-root（既定は対象ルート）から実在するファイルか。URL は形式だけ見る
  freshness  last_verified が --max-age-days 超（鮮度切れ）/ 未来日付 / 本文に検証の根拠の行が無い
  size       1 ページの上限（--max-page-bytes）/ wiki-dir 内の全ファイル合計 ÷ --source-dirs 合計 の比
             （--max-ratio 超は違反・--warn-ratio 超は警告・--source-dirs 未指定なら「不明」）
  dup-title  同じ title が 2 ページ以上（1 エンティティ 1 ページ違反）
  drift      （--source-drift-days N を付けた時だけ）原典の最後の commit 日が last_verified より後か。
             後なら「原典が変わったのに地図が追っていない」。変わってから N 日を超えたら違反・N 日以内は警告。
             日付は git log の commit 日。git の管理外・URL の原典は「不明」と数え、0 と混ぜない

対象ルート: --root > 環境変数 PH_TARGET_ROOT > git rev-parse --show-toplevel > cwd。
  --wiki-dir・--source-dirs・--source-root の相対パスはこのルートから読む。

usage:
  wiki-check.py --wiki-dir DIR [--source-dirs A,B,...] [--source-root DIR] [--max-age-days 30]
                [--max-page-bytes 8000] [--max-ratio 1.0] [--warn-ratio 0.5] [--today YYYY-MM-DD]
                [--source-drift-days N] [--root DIR] [--json]
  wiki-check.py --self-test   # hermetic（tempfile に fixture を作り、終われば消す）

exit: 0 = 合格（警告は落とさない）/ 1 = 違反あり /
      2 = 使い方・入力の誤り（読めないページ・UTF-8 でないページ・原典の走査 0 件を含む）、またはページ 0 件
"""
import argparse
import contextlib
import datetime
import io
import json
import os
import re
import shutil
import stat
import subprocess
import sys
import tempfile
import time
import urllib.parse

INDEX_NAMES = ("index.md", "readme.md")  # 小文字で比べる。index.md を優先
SKIP_DIRS = {".git", "node_modules", "__pycache__"}
DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
INLINE_CODE_RE = re.compile(r"`[^`\n]*`")
FENCE_OPEN_RE = re.compile(r"(`{3,}|~{3,})")
FENCE_CLOSE_RE = re.compile(r"(`{3,}|~{3,})\s*$")
URL_OK_RE = re.compile(r"^https?://[^\s/?#]+\.[^\s/?#]+(?:[/?#]\S*)?$")
LINE_SUFFIX_RE = re.compile(r":\d+(?:-\d+)?$")
COMMENT_RE = re.compile(r"(?:^|\s+)#.*$")
EVIDENCE_RE = re.compile(r"確認|突き合わせ|突合|照合|変化なし|差分|\b(?:verified|checked|no change|diff)\b", re.I)


class InputError(Exception):
    pass


class _Parser(argparse.ArgumentParser):
    def error(self, message):  # --json でも {error, exit} を返せるよう、usage を出さず例外にする
        raise InputError("引数の誤り: %s" % message)


# ─── 対象ルート（scripts/_phroot.py と同じ順・この skill だけ入れた環境でも動くよう複製）──
def target_root(arg=None):
    if arg:
        return os.path.abspath(os.path.expanduser(arg))
    env = os.environ.get("PH_TARGET_ROOT")
    if env:
        return os.path.abspath(os.path.expanduser(env))
    try:
        out = subprocess.run(["git", "rev-parse", "--show-toplevel"],
                             capture_output=True, text=True, timeout=10)
        if out.returncode == 0 and out.stdout.strip():
            return os.path.abspath(out.stdout.strip())
    except (OSError, subprocess.SubprocessError):
        pass
    return os.path.abspath(os.getcwd())


def _under(root, p):
    p = os.path.expanduser(p)
    return os.path.abspath(p if os.path.isabs(p) else os.path.join(root, p))


# ─── 読み取り ─────────────────────────────────────────────────────────────
def _scalar(v):
    """YAML の 1 値。引用は外す。引用の無い値は行末コメント（空白 + #…）を外す。"""
    v = v.strip()
    if v and v[0] in "\"'":
        e = v.find(v[0], 1)
        if e > 0:
            return v[1:e].strip()
        return v
    return COMMENT_RE.sub("", v).strip()


def parse_frontmatter(text):
    """先頭 --- … --- を読む。返り値 (dict or None, body)。sources などの list は '- item' と [a, b] を読む。"""
    lines = text.splitlines()
    if not lines or lines[0].strip() != "---":
        return None, text
    end = None
    for i in range(1, len(lines)):
        if lines[i].strip() == "---":
            end = i
            break
    if end is None:
        return None, text
    fm, cur = {}, None
    for ln in lines[1:end]:
        if not ln.strip() or ln.lstrip().startswith("#"):
            continue
        m = re.match(r"^([A-Za-z_][\w-]*)\s*:\s*(.*)$", ln)
        if m and not ln[:1].isspace():
            key, val = m.group(1), m.group(2).strip()
            bare = val if val[:1] in "\"'" else COMMENT_RE.sub("", val).strip()
            if bare.startswith("[") and bare.endswith("]"):
                fm[key] = [_scalar(x) for x in bare[1:-1].split(",") if _scalar(x)]
            else:
                fm[key] = _scalar(val)
            cur = key
            continue
        m = re.match(r"^\s*-\s*(.*)$", ln)
        if m and cur:
            if not isinstance(fm.get(cur), list):
                fm[cur] = [] if fm.get(cur) in (None, "") else [fm[cur]]
            item = _scalar(m.group(1))
            if item:
                fm[cur].append(item)
    return fm, "\n".join(lines[end + 1:])


def _strip_code(body):
    """フェンス（インデント可・閉じていなければ文末まで）とインラインコードを外す。行数は保つ。線形時間。"""
    out, fence = [], None
    for ln in body.split("\n"):
        s = ln.lstrip()
        if fence is None:
            m = FENCE_OPEN_RE.match(s)
            if m and not (m.group(1)[0] == "`" and "`" in s[len(m.group(1)):]):
                fence = m.group(1)
                out.append("")
                continue
            out.append(ln)
        else:
            m = FENCE_CLOSE_RE.match(s)
            if m and m.group(1)[0] == fence[0] and len(m.group(1)) >= len(fence):
                fence = None
            out.append("")
    return INLINE_CODE_RE.sub("", "\n".join(out))


def _wikilinks(line):
    """[[target#h|alias]] と ![[embed]] を線形時間で拾う → (target, embed?)。"""
    pos = 0
    while True:
        i = line.find("[[", pos)
        if i < 0:
            return
        j = line.find("]]", i + 2)
        if j < 0:
            return
        k = line.rfind("[[", i, j)  # いちばん内側の [[
        inner = line[k + 2:j]
        pos = j + 2
        if not inner or "[" in inner or "]" in inner:
            continue
        t = inner.split("|", 1)[0].split("#", 1)[0].strip()
        if t:
            yield t, k > 0 and line[k - 1] == "!"


def _mdlinks(line):
    """[text](dest "title") / [text](<dest with space>) の dest を線形時間で拾う。"""
    n, pos = len(line), 0
    while True:
        i = line.find("](", pos)
        if i < 0:
            return
        pos = i + 2
        j = pos
        while j < n and line[j] in " \t":
            j += 1
        if j < n and line[j] == "<":
            k = j + 1
            while k < n and line[k] not in "<>":
                k += 1
            if k >= n or line[k] != ">":
                continue
            dest, k = line[j + 1:k], k + 1
        else:
            k = j
            while k < n and line[k] not in " \t()[]<>\"'":
                k += 1
            dest = line[j:k]
        m = k
        while m < n and line[m] in " \t":
            m += 1
        if m < n and line[m] in "\"'":
            e = line.find(line[m], m + 1)
            if e < 0:
                continue
            m = e + 1
            while m < n and line[m] in " \t":
                m += 1
        if m < n and line[m] == ")" and dest.strip():
            pos = m + 1
            yield dest.strip()


def extract_links(body):
    """(wikilink の slug 群, 相対 .md リンクの target 群, ページ以外の埋め込み数)。コード内のリンクは数えない。"""
    wl, md, embeds = [], [], 0
    for line in _strip_code(body).split("\n"):
        for t, embed in _wikilinks(line):
            ext = os.path.splitext(t)[1].lower()
            if embed and ext and ext != ".md":
                embeds += 1  # 画像などの埋め込みはページへのリンクではない
                continue
            wl.append(t)
        for t in _mdlinks(line):
            if "://" in t or t.startswith(("#", "mailto:")):
                continue
            t = urllib.parse.unquote(t.split("#", 1)[0])
            if t.lower().endswith(".md"):
                md.append(t)
    return wl, md, embeds


def has_evidence(body, date_s):
    """見出しでない 1 行に、同じ日付と検証の語（確認・突き合わせ・照合・変化なし・差分 など）があるか。"""
    for ln in _strip_code(body).split("\n"):
        s = ln.strip()
        if not s or s.startswith("#") or date_s not in s:
            continue
        if EVIDENCE_RE.search(s.replace(date_s, " ")):
            return True
    return False


def _walk_files(d, exclude=None, skip_dot=True, symlink_dirs=None):
    for cur, dirs, files in os.walk(d):
        keep = []
        for x in sorted(dirs):
            if x in SKIP_DIRS or (skip_dot and x.startswith(".")):
                continue
            if os.path.islink(os.path.join(cur, x)):
                if symlink_dirs is not None:
                    symlink_dirs.append(os.path.relpath(os.path.join(cur, x), d).replace(os.sep, "/"))
                continue
            keep.append(x)
        dirs[:] = keep
        rc = os.path.realpath(cur)
        if exclude and (rc == exclude or rc.startswith(exclude + os.sep)):
            dirs[:] = []
            continue
        for f in sorted(files):
            yield os.path.join(cur, f)


def _read_text(p, rel, bad):
    """通常のファイルだけを UTF-8 で読む（BOM は外す）。読めなければ bad に理由を足して None。"""
    try:
        st = os.stat(p)
    except OSError as e:
        bad.append("%s: 読めない（%s）" % (rel, "壊れたシンボリックリンク" if os.path.islink(p) else e.strerror))
        return None, 0
    if not stat.S_ISREG(st.st_mode):
        bad.append("%s: 通常のファイルでない（FIFO・デバイスなど）" % rel)
        return None, 0
    try:
        with open(p, "rb") as fh:
            raw = fh.read()
    except OSError as e:
        bad.append("%s: 読めない（%s）" % (rel, e.strerror))
        return None, 0
    try:
        text = raw.decode("utf-8")
    except UnicodeDecodeError as e:
        bad.append("%s: UTF-8 でない（%d バイト目）— UTF-8 で保存し直す" % (rel, e.start))
        return None, len(raw)
    if text.startswith("﻿"):
        text = text[1:]
    return text, len(raw)


# ─── 検査本体 ──────────────────────────────────────────────────────────────
def _git_last_dates(source_root, paths):
    """→ {path: date or None}。git の commit 日（%cs）。git が無い・管理外は None（不明）。"""
    out = {}
    shallow = set()  # 浅い clone の境界の commit は「その前の履歴が無い」ので、そこで見つかった日付は不明
    try:
        r = subprocess.run(["git", "-C", source_root, "rev-parse", "--git-path", "shallow"],
                           capture_output=True, text=True, timeout=30)
        sp = r.stdout.strip()
        if r.returncode == 0 and sp:
            sp = sp if os.path.isabs(sp) else os.path.join(source_root, sp)
            if os.path.isfile(sp):
                with open(sp, encoding="utf-8") as fh:
                    shallow = {x.strip() for x in fh if x.strip()}
    except (OSError, subprocess.SubprocessError):
        pass
    for rel in paths:
        try:
            r = subprocess.run(["git", "-C", source_root, "log", "-1", "--format=%H %cs", "--", rel],
                               capture_output=True, text=True, timeout=30)
            parts = r.stdout.split() if r.returncode == 0 else []
            if len(parts) == 2 and parts[0] not in shallow and DATE_RE.match(parts[1]):
                out[rel] = datetime.date.fromisoformat(parts[1])
            else:
                out[rel] = None
        except (OSError, subprocess.SubprocessError, ValueError):
            out[rel] = None
    return out


def check(wiki_dir, root, source_root, source_dirs, max_age, max_page_bytes,
          max_ratio, warn_ratio, today, drift_days=None):
    if not os.path.isdir(wiki_dir):
        raise InputError("wiki-dir が無い: %s" % wiki_dir)
    wiki_real = os.path.realpath(wiki_dir)
    V, W = [], []

    def v(chk, page, detail):
        V.append({"check": chk, "page": page, "detail": detail})

    def w(chk, page, detail):
        W.append({"check": chk, "page": page, "detail": detail})

    top = {n.lower(): n for n in sorted(os.listdir(wiki_dir))
           if os.path.isfile(os.path.join(wiki_dir, n))}
    index_path = None
    for n in INDEX_NAMES:
        if n in top:
            index_path = os.path.join(wiki_dir, top[n])
            break
    symlink_dirs = []
    files = list(_walk_files(wiki_dir, symlink_dirs=symlink_dirs))
    for sd in symlink_dirs:
        w("index", sd, "シンボリックリンクのディレクトリは走査しない（中のページは数えない・実体を wiki-dir に置く）")
    pages, sub_indexes, bad = {}, [], []  # slug -> info / (rel, path, text)
    index_slugs = set()
    for p in files:
        if not p.lower().endswith(".md"):
            continue
        rel = os.path.relpath(p, wiki_dir).replace(os.sep, "/")
        slug = rel[:-3]
        if index_path and os.path.abspath(p) == os.path.abspath(index_path):
            index_slugs.add(slug)
            continue
        is_sub_index = os.path.basename(rel).lower() in INDEX_NAMES
        text, nbytes = _read_text(p, rel, bad)
        if text is None:
            continue
        if is_sub_index:
            index_slugs.add(slug)
            sub_indexes.append((rel, p, text))
            if "/" not in rel:
                w("index", rel, "%s は索引として読まず、ページとしても数えない（索引は %s）"
                  % (rel, os.path.basename(index_path)))
            continue
        fm, body = parse_frontmatter(text)
        pages[slug] = {"path": p, "bytes": nbytes, "fm": fm, "body": body}
    index_text = None
    if index_path:
        index_text, _ = _read_text(index_path, os.path.basename(index_path), bad)
    if bad:
        raise InputError("読めないファイル %d 件（wiki-dir の .md）: %s" % (len(bad), " / ".join(bad)))
    if not pages:
        raise InputError("ページが 0 件（%s・索引以外の .md が無い）— 走査 0 件は合格にしない" % wiki_dir)

    by_base = {}
    for s in pages:
        by_base.setdefault(s.rsplit("/", 1)[-1], []).append(s)
    abs_to_slug = {os.path.abspath(i["path"]): s for s, i in pages.items()}

    def resolve(from_path, wl=None, md=None):
        """→ (slug or None, ok, 理由)。索引自身を指すリンクは ok・slug None。"""
        if wl is not None:
            t = wl[:-3] if wl.lower().endswith(".md") else wl
            t = t.strip("/")
            if t in pages:
                return t, True, ""
            if t in index_slugs or (t.lower() in ("index", "readme") and index_path):
                return None, True, ""
            cands = by_base.get(t, [])
            if len(cands) == 1:
                return cands[0], True, ""
            if len(cands) > 1:
                return None, False, "[[%s]] が %d ページに当たる（曖昧）" % (wl, len(cands))
            return None, False, "[[%s]] のページが無い" % wl
        tgt = os.path.abspath(os.path.join(os.path.dirname(from_path), md))
        if tgt in abs_to_slug:
            return abs_to_slug[tgt], True, ""
        if os.path.isfile(tgt):
            return None, True, ""
        return None, False, "(%s) が無い" % md

    # links
    incoming = {s: set() for s in pages}
    n_links, n_embeds = 0, 0
    for s, info in pages.items():
        wl, md, emb = extract_links(info["body"])
        n_embeds += emb
        for x in [("wl", y) for y in wl] + [("md", y) for y in md]:
            n_links += 1
            t, ok, why = resolve(info["path"], **{x[0]: x[1]})
            if not ok:
                v("links", s, "リンク切れ: " + why)
            elif t and t != s:
                incoming[t].add(s)

    # index（トップの索引）と下位の索引（sub/index.md・sub/README.md）
    indexed, sub_indexed, n_index_entries = set(), set(), 0
    if index_path is None:
        v("index", "-", "索引（index.md / README.md）が無い — 全 %d ページが索引漏れ" % len(pages))
    for label, path, text, target in (
            ([(os.path.basename(index_path), index_path, index_text, indexed)] if index_path else [])
            + [(rel, p, t, sub_indexed) for rel, p, t in sub_indexes]):
        _, ibody = parse_frontmatter(text)
        wl, md, emb = extract_links(ibody)
        n_embeds += emb
        for x in [("wl", y) for y in wl] + [("md", y) for y in md]:
            n_index_entries += 1
            t, ok, why = resolve(path, **{x[0]: x[1]})
            if not ok:
                v("index", label, "索引にあるが実体なし: " + why)
            elif t:
                target.add(t)
    if index_path:
        for s in sorted(pages):
            if s not in indexed:
                v("index", s, "索引漏れ（%s に載っていない）" % os.path.basename(index_path))
    orphans, weak = [], []
    for s in sorted(pages):
        if incoming[s]:
            continue
        if s in indexed or s in sub_indexed:
            weak.append(s)
            w("links", s, "弱い参照: 索引からだけ参照される（関連ページから [[%s]] を張る）" % s)
        else:
            orphans.append(s)
            v("links", s, "孤児: どこからも参照されない")

    # frontmatter / sources / freshness / size
    n_sources, src_missing, src_badurl, src_empty, src_notfile = 0, 0, 0, 0, 0
    stale, future, no_evidence, date_unknown = 0, 0, 0, 0
    fm_bad_pages = set()
    oversize = 0
    titles = {}
    for s in sorted(pages):
        info = pages[s]
        fm = info["fm"]
        if fm is None:
            v("frontmatter", s, "frontmatter が無い（先頭の --- … ---）")
            fm_bad_pages.add(s)
            date_unknown += 1
            fm = {}
        else:
            for key in ("title", "owner", "last_verified"):
                val = fm.get(key)
                if not isinstance(val, str) or not val.strip():
                    v("frontmatter", s, "%s が無いか空" % key)
                    fm_bad_pages.add(s)
            if "kind" in fm and (not isinstance(fm["kind"], str) or not fm["kind"].strip()):
                v("frontmatter", s, "kind が空（書くなら語を入れる）")
                fm_bad_pages.add(s)
            srcs = fm.get("sources")
            if isinstance(srcs, str):
                srcs = [srcs] if srcs.strip() else []
            if not srcs:
                v("frontmatter", s, "sources が 1 件も無い")
                fm_bad_pages.add(s)
                srcs = []
            for raw_src in srcs:
                n_sources += 1
                src = raw_src.strip().strip("<>").strip()
                if "://" in src:
                    if not URL_OK_RE.match(src):
                        src_badurl += 1
                        v("sources", s, "URL の形が不正: %s" % src)
                    continue
                local = LINE_SUFFIX_RE.sub("", src.split("#", 1)[0]).strip()
                if not local:
                    src_empty += 1
                    v("sources", s, "sources の項目が空: %r" % raw_src)
                    continue
                full = _under(source_root, local)
                if os.path.isfile(full):
                    info.setdefault("local_sources", []).append(local)
                if not os.path.exists(full):
                    src_missing += 1
                    v("sources", s, "原典が無い: %s（--source-root %s から）" % (local, source_root))
                elif not os.path.isfile(full):
                    src_notfile += 1
                    v("sources", s, "原典がファイルでない（ディレクトリなど）: %s — 読んだファイルを書く" % local)
            lv = fm.get("last_verified")
            d = None
            if isinstance(lv, str) and DATE_RE.match(lv.strip()):
                try:
                    d = datetime.date.fromisoformat(lv.strip())
                except ValueError:
                    d = None
            if d is None:
                date_unknown += 1
                if isinstance(lv, str) and lv.strip():
                    v("frontmatter", s, "last_verified が YYYY-MM-DD でない: %s" % lv)
                    fm_bad_pages.add(s)
            else:
                info["lv"] = d
                age = (today - d).days
                if age < 0:
                    future += 1
                    v("freshness", s, "last_verified が未来日付（%s・基準日 %s）" % (d, today))
                elif age > max_age:
                    stale += 1
                    v("freshness", s, "鮮度切れ: %d 日前（上限 %d 日）— 原典を読み直す" % (age, max_age))
                if not has_evidence(info["body"], d.isoformat()):
                    no_evidence += 1
                    v("freshness", s, "検証の根拠なし: 見出しでない 1 行に %s と「確認」「突き合わせ」「変化なし」"
                      "「差分」などの語が無い — 日付だけ進めない" % d)
            t = fm.get("title")
            if isinstance(t, str) and t.strip():
                titles.setdefault(t.strip().casefold(), []).append(s)
        if info["bytes"] > max_page_bytes:
            oversize += 1
            v("size", s, "%d バイト（上限 %d）— 詳細は原典へのリンクにする" % (info["bytes"], max_page_bytes))
    dups = [sorted(ss) for ss in titles.values() if len(ss) > 1]

    # drift（原典が last_verified より後に変わったか）
    drift = {"enabled": drift_days is not None, "days": drift_days, "pages": len(pages), "checked": 0,
             "drifted_pages": 0, "overdue_pages": 0, "unknown_sources": 0, "due": []}
    if drift_days is not None:
        allsrc = sorted({x for i in pages.values() for x in i.get("local_sources", [])})
        dates = _git_last_dates(source_root, allsrc)
        for s in sorted(pages):
            info = pages[s]
            lv = info.get("lv")
            if lv is None:
                continue
            changed = []
            for x in info.get("local_sources", []):
                dd = dates.get(x)
                drift["checked"] += 1
                if dd is None:
                    drift["unknown_sources"] += 1
                elif dd > lv:
                    changed.append((dd, x))
            if not changed:
                continue
            changed.sort()
            first = changed[0][0]
            late = (today - first).days
            drift["drifted_pages"] += 1
            names = "、".join("%s（%s）" % (x, dd) for dd, x in changed[:3]) + (
                " ほか %d 件" % (len(changed) - 3) if len(changed) > 3 else "")
            msg = "原典が last_verified（%s）より後に変わった: %s — 原典を読み直してページを直す" % (lv, names)
            drift["due"].append({"page": s, "last_verified": lv.isoformat(), "first_change": first.isoformat(),
                                 "changed_sources": [x for _, x in changed], "overdue": late > drift_days})
            if late > drift_days:
                drift["overdue_pages"] += 1
                v("drift", s, "%s（変わってから %d 日・猶予 %d 日）" % (msg, late, drift_days))
            else:
                w("drift", s, "%s（猶予 %d 日のうち %d 日目）" % (msg, drift_days, late))
        drift["due"].sort(key=lambda x: (x["first_change"], x["page"]))
        if drift["checked"] and drift["unknown_sources"] == drift["checked"]:
            raise InputError("原典 %d 件の日付が 1 件も取れない（git の管理外か浅い clone・CI なら fetch-depth: 0）"
                             " — 測れていないので合格にしない" % drift["checked"])
    for ss in dups:
        v("dup-title", ss[0], "同じ title が %d ページ: %s（1 エンティティ 1 ページ）" % (len(ss), ", ".join(ss)))

    # ratio（wiki 側は wiki-dir 内の全ファイル。. で始まるディレクトリも数える＝複写の隠し場所を作らない）
    wiki_bytes, wiki_files, other_files, other_bytes = 0, 0, 0, 0
    for p in _walk_files(wiki_dir, skip_dot=False):
        try:
            st = os.stat(p)
        except OSError:
            continue
        if not stat.S_ISREG(st.st_mode):
            continue
        wiki_files += 1
        wiki_bytes += st.st_size
        if not p.lower().endswith(".md"):
            other_files += 1
            other_bytes += st.st_size
    ratio = {"wiki_bytes": wiki_bytes, "wiki_files": wiki_files, "wiki_non_md_files": other_files,
             "wiki_non_md_bytes": other_bytes, "source_bytes": None, "source_files": None, "value": None,
             "max": max_ratio, "warn": warn_ratio, "status": "不明", "note": ""}
    if not source_dirs:
        ratio["note"] = "--source-dirs 未指定"
    else:
        seen, total, nfiles = set(), 0, 0
        for sd in source_dirs:
            if not os.path.isdir(sd):
                raise InputError("source-dirs のディレクトリが無い: %s" % sd)
            n_here = 0
            for p in _walk_files(sd, exclude=wiki_real):
                rp = os.path.realpath(p)
                if rp in seen or rp.startswith(wiki_real + os.sep) or not os.path.isfile(rp):
                    continue
                seen.add(rp)
                n_here += 1
                total += os.path.getsize(rp)
            if n_here == 0:
                raise InputError("source-dirs の走査 0 件: %s（. で始まるディレクトリ・wiki-dir は数えない）"
                                 " — 走査 0 件を合格にしない" % sd)
            nfiles += n_here
        ratio["source_bytes"], ratio["source_files"] = total, nfiles
        if total == 0:
            raise InputError("source-dirs の原典 %d 件の合計が 0 バイト（比を出せない）" % nfiles)
        r = wiki_bytes / total
        ratio["value"] = round(r, 3)
        if r > max_ratio:
            ratio["status"] = "違反"
            v("size", "-", "wiki が原典より大きい: %d ÷ %d = %.2f（上限 %.2f）— 複写をやめ原典へリンクする"
              % (wiki_bytes, total, r, max_ratio))
        elif r > warn_ratio:
            ratio["status"] = "警告"
            w("size", "-", "wiki ÷ 原典 = %.2f（警告 %.2f 超）" % (r, warn_ratio))
        else:
            ratio["status"] = "合格"

    n = len(pages)
    summary = {
        "index": {"pages": n, "file": os.path.basename(index_path) if index_path else None,
                  "sub_indexes": len(sub_indexes), "entries": n_index_entries,
                  "unindexed": n - len(indexed & set(pages)) if index_path else n,
                  "missing_target": sum(1 for x in V if x["check"] == "index" and "実体なし" in x["detail"]),
                  "symlink_dirs_skipped": len(symlink_dirs)},
        "frontmatter": {"pages": n, "bad_pages": len(fm_bad_pages)},
        "links": {"links": n_links, "broken": sum(1 for x in V if x["check"] == "links" and "リンク切れ" in x["detail"]),
                  "orphans": len(orphans), "weak": len(weak), "embeds_skipped": n_embeds},
        "sources": {"sources": n_sources, "missing": src_missing, "bad_url": src_badurl,
                    "empty": src_empty, "not_file": src_notfile},
        "freshness": {"pages": n, "stale": stale, "future": future, "no_evidence": no_evidence,
                      "date_unknown": date_unknown, "max_age_days": max_age},
        "size": {"pages": n, "oversize": oversize, "max_page_bytes": max_page_bytes, "ratio": ratio},
        "dup_title": {"pages": n, "groups": len(dups)},
        "drift": drift,
    }
    return {"wiki_dir": wiki_dir, "root": root, "source_root": source_root, "today": today.isoformat(),
            "pages_total": n, "summary": summary, "violations": V, "warnings": W,
            "exit": 1 if V else 0}


def render(r):
    s = r["summary"]
    ra = s["size"]["ratio"]
    if ra["value"] is None:
        ratio_s = "不明（%s）" % ra["note"]
    else:
        ratio_s = "%d ÷ %d バイト = %.2f（wiki %d ファイル・原典 %d ファイル・警告 %.2f・上限 %.2f）→ %s" % (
            ra["wiki_bytes"], ra["source_bytes"], ra["value"], ra["wiki_files"], ra["source_files"],
            ra["warn"], ra["max"], ra["status"])
    ix = s["index"]
    out = [
        "wiki-check: %s（ページ %d 件・索引 %s・基準日 %s）" % (
            r["wiki_dir"], r["pages_total"], ix["file"] or "無し", r["today"]),
        "  索引        %d ページ中 索引漏れ %d 件 / 索引にあるが実体なし %d 件（索引のリンク %d 本・下位索引 %d・"
        "走査しない symlink ディレクトリ %d）" % (
            ix["pages"], ix["unindexed"], ix["missing_target"], ix["entries"], ix["sub_indexes"],
            ix["symlink_dirs_skipped"]),
        "  frontmatter %d ページ中 違反 %d ページ" % (s["frontmatter"]["pages"], s["frontmatter"]["bad_pages"]),
        "  リンク      %d 本中 切れ %d 本 / 孤児 %d ページ / 弱い参照（索引からだけ）%d ページ / 見ない埋め込み %d" % (
            s["links"]["links"], s["links"]["broken"], s["links"]["orphans"], s["links"]["weak"],
            s["links"]["embeds_skipped"]),
        "  原典        sources %d 件中 実在しない %d / ファイルでない %d / 空 %d / URL 形式不正 %d" % (
            s["sources"]["sources"], s["sources"]["missing"], s["sources"]["not_file"],
            s["sources"]["empty"], s["sources"]["bad_url"]),
        "  鮮度        %d ページ中 鮮度切れ %d（>%d 日）/ 未来日付 %d / 検証の根拠なし %d / 日付不明 %d" % (
            s["freshness"]["pages"], s["freshness"]["stale"], s["freshness"]["max_age_days"],
            s["freshness"]["future"], s["freshness"]["no_evidence"], s["freshness"]["date_unknown"]),
        "  大きさ      %d ページ中 上限 %d バイト超 %d 件 / wiki ÷ 原典 %s" % (
            s["size"]["pages"], s["size"]["max_page_bytes"], s["size"]["oversize"], ratio_s),
        "  重複 title  %d ページ中 %d 組" % (s["dup_title"]["pages"], s["dup_title"]["groups"]),
    ]
    dr = s["drift"]
    if dr["enabled"]:
        out.append("  原典の変化  %d ページ中 追っていない %d ページ（うち猶予 %d 日超 %d）/ 原典 %d 件中 日付不明 %d" % (
            dr["pages"], dr["drifted_pages"], dr["days"], dr["overdue_pages"], dr["checked"], dr["unknown_sources"]))
        for i, x in enumerate(dr["due"], 1):
            out.append("    直す順 %d: %s（原典の最初の変化 %s・last_verified %s）" % (
                i, x["page"], x["first_change"], x["last_verified"]))
    else:
        out.append("  原典の変化  不明（--source-drift-days 未指定）")
    for x in r["violations"]:
        out.append("  ✗ [%s] %s: %s" % (x["check"], x["page"], x["detail"]))
    for x in r["warnings"]:
        out.append("  ⚠ [%s] %s: %s" % (x["check"], x["page"], x["detail"]))
    out.append("→ 違反 %d 件 / 警告 %d 件 → exit %d" % (len(r["violations"]), len(r["warnings"]), r["exit"]))
    return "\n".join(out)


def parse_args(argv):
    p = _Parser(prog="wiki-check.py", description="llm-wiki の形・鮮度・大きさの決定論検査")
    p.add_argument("--wiki-dir")
    p.add_argument("--source-dirs", default="")
    p.add_argument("--source-root")
    p.add_argument("--root")
    p.add_argument("--max-age-days", type=int, default=30)
    p.add_argument("--max-page-bytes", type=int, default=8000)
    p.add_argument("--max-ratio", type=float, default=1.0)
    p.add_argument("--warn-ratio", type=float, default=0.5)
    p.add_argument("--today")
    p.add_argument("--source-drift-days", type=int)
    p.add_argument("--json", action="store_true")
    p.add_argument("--self-test", action="store_true")
    return p.parse_args(argv)


def _fail(e, as_json):
    if as_json:
        print(json.dumps({"error": str(e), "exit": 2}, ensure_ascii=False))
    else:
        print("wiki-check: 入力の誤り: %s → exit 2" % e, file=sys.stderr)
    return 2


def main(argv):
    try:
        args = parse_args(argv)
    except InputError as e:
        return _fail(e, "--json" in argv)
    if args.self_test:
        return self_test()
    try:
        if not args.wiki_dir:
            raise InputError("--wiki-dir が要る")
        if args.max_age_days < 0 or args.max_page_bytes <= 0:
            raise InputError("--max-age-days は 0 以上・--max-page-bytes は 1 以上")
        if args.source_drift_days is not None and args.source_drift_days < 0:
            raise InputError("--source-drift-days は 0 以上")
        if not (0 < args.warn_ratio <= args.max_ratio):
            raise InputError("0 < --warn-ratio <= --max-ratio にする")
        today = datetime.date.today()
        if args.today:
            if not DATE_RE.match(args.today):
                raise InputError("--today は YYYY-MM-DD")
            try:
                today = datetime.date.fromisoformat(args.today)
            except ValueError:
                raise InputError("--today が日付でない: %s" % args.today)
        root = target_root(args.root)
        srcs = [_under(root, x.strip()) for x in args.source_dirs.split(",") if x.strip()]
        r = check(_under(root, args.wiki_dir), root, _under(root, args.source_root or root), srcs,
                  args.max_age_days, args.max_page_bytes, args.max_ratio, args.warn_ratio, today,
                  args.source_drift_days)
    except (InputError, OSError) as e:
        return _fail(e, args.json)
    print(json.dumps(r, ensure_ascii=False, indent=2) if args.json else render(r))
    return r["exit"]


# ─── self-test（hermetic: tempfile に fixture を作り、終われば消す）────────────────
def _page(title, links="", lv="2026-01-10", owner="wiki-writer:x", sources=("src/notes/a.md",),
          extra_fm="", body_extra="", evidence=True):
    src = "".join("  - %s\n" % s for s in sources)
    ev = ("- %s 確認: 原典と突き合わせ・変化なし\n" % lv) if evidence is True else (evidence or "")
    return ("---\ntitle: %s\nkind: system\nowner: %s\nlast_verified: %s\n%ssources:\n%s---\n"
            "## 要約\n%s の地図。\n## 今の状態\n%s## 関連ページ\n%s\n%s"
            % (title, owner, lv, extra_fm, src, title, ev, links, body_extra))


def _write(path, text, enc="utf-8"):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding=enc) as fh:
        fh.write(text)


def _good_fixture(d):
    _write(os.path.join(d, "src/notes/a.md"), "x" * 4000)
    _write(os.path.join(d, "src/notes/b.md"), "y" * 4000)
    _write(os.path.join(d, "wiki/index.md"), "# 索引\n- [[alpha]]\n- [[beta]]\n- [Gamma](sub/gamma.md)\n")
    _write(os.path.join(d, "wiki/alpha.md"), _page("Alpha", "[[beta]] [Gamma](sub/gamma.md)"))
    _write(os.path.join(d, "wiki/beta.md"), _page("Beta", "[[alpha]]", sources=("src/notes/b.md:12",
                                                                               "https://example.com/doc")))
    _write(os.path.join(d, "wiki/sub/gamma.md"), _page("Gamma", "[Alpha](../alpha.md)"))


def _run(argv):
    buf = io.StringIO()
    with contextlib.redirect_stdout(buf), contextlib.redirect_stderr(io.StringIO()):
        rc = main(argv)
    return rc, buf.getvalue()


def self_test():
    cases = []

    def case(name, cond):
        cases.append((name, bool(cond)))

    d = tempfile.mkdtemp(prefix="wiki-check-st-")
    base = ["--root", d, "--today", "2026-01-20", "--json"]
    try:
        def fresh(sub):
            p = os.path.join(d, sub)
            shutil.rmtree(p, ignore_errors=True)
            os.makedirs(p)
            _good_fixture(p)
            return p

        def run_on(p, extra=(), wiki="wiki"):
            rc, out = _run(["--root", p, "--today", "2026-01-20", "--json", "--wiki-dir", wiki] + list(extra))
            try:
                return rc, json.loads(out)
            except ValueError:
                return rc, {"violations": [], "warnings": [], "_raw": out}

        def has(r, chk, frag):
            return any(x["check"] == chk and frag in x["detail"] for x in r.get("violations", []))

        def warned(r, chk, frag):
            return any(x["check"] == chk and frag in x["detail"] for x in r.get("warnings", []))

        A = "[[beta]] [Gamma](sub/gamma.md)"  # alpha の正しいリンク

        # pass 側
        p = fresh("pass")
        rc, r = run_on(p, ["--source-dirs", "src"])
        case("pass: 正しい wiki は exit 0・違反 0", rc == 0 and not r["violations"])
        case("pass: 分母（ページ 3 件・リンク・sources・原典ファイル数）が出る",
             r.get("pages_total") == 3 and r["summary"]["links"]["links"] == 4
             and r["summary"]["sources"]["sources"] == 4 and r["summary"]["size"]["ratio"]["source_files"] == 2)
        case("pass: 比が数値で出る（合格）", r["summary"]["size"]["ratio"]["status"] == "合格")
        rc, r = run_on(p)
        case("pass: --source-dirs 未指定なら比は「不明」で違反にしない",
             rc == 0 and r["summary"]["size"]["ratio"]["status"] == "不明" and r["summary"]["size"]["ratio"]["value"] is None)
        rc, txt = _run(["--root", p, "--today", "2026-01-20", "--wiki-dir", "wiki"])
        case("pass: テキスト出力に分母と exit が出る", rc == 0 and "ページ 3 件" in txt and "exit 0" in txt)

        # block 側
        p = fresh("idx")
        _write(os.path.join(p, "wiki/index.md"), "# 索引\n- [[alpha]]\n- [[beta]]\n- [[ghost]]\n")
        rc, r = run_on(p)
        case("block: 索引漏れ（gamma）", rc == 1 and has(r, "index", "索引漏れ"))
        case("block: 索引にあるが実体なし（ghost）", has(r, "index", "実体なし"))
        os.remove(os.path.join(p, "wiki/index.md"))
        rc, r = run_on(p)
        case("block: 索引ファイルが無い", rc == 1 and has(r, "index", "索引") and r["summary"]["index"]["unindexed"] == 3)

        p = fresh("fm")
        _write(os.path.join(p, "wiki/alpha.md"), _page("Alpha", "[[beta]] [[gamma]]", owner="", sources=()))
        _write(os.path.join(p, "wiki/beta.md"), "本文だけ [[alpha]]\n")
        rc, r = run_on(p)
        case("block: owner 空・sources 0 件", rc == 1 and has(r, "frontmatter", "owner") and has(r, "frontmatter", "sources"))
        case("block: frontmatter 無しは日付「不明」に数える（0 と混ぜない）",
             has(r, "frontmatter", "frontmatter が無い") and r["summary"]["freshness"]["date_unknown"] == 1)

        p = fresh("link")
        _write(os.path.join(p, "wiki/alpha.md"), _page("Alpha", "[[beta]] [[nowhere]] [x](missing.md) [Gamma](sub/gamma.md)"
                                                       "\n```\n[[in-code]]\n```\n`[[inline]]`"))
        _write(os.path.join(p, "wiki/lone.md"), _page("Lone"))
        rc, r = run_on(p)
        case("block: [[slug]] と相対 md のリンク切れ", rc == 1 and has(r, "links", "[[nowhere]]") and has(r, "links", "missing.md"))
        case("pass: コード内のリンクは数えない", not has(r, "links", "in-code") and not has(r, "links", "inline"))
        case("block: 孤児（どこからも参照されない）", has(r, "links", "孤児") and r["summary"]["links"]["orphans"] == 1)
        _write(os.path.join(p, "wiki/index.md"), "- [[alpha]]\n- [[beta]]\n- [[sub/gamma]]\n- [[lone]]\n")
        rc, r = run_on(p)
        case("warn: 索引からだけ参照されるページは「弱い」として件数が出る",
             r["summary"]["links"]["weak"] == 1 and not has(r, "links", "孤児"))

        # 閉じていない・インデントしたフェンスの中はコード（リンクを数えない）
        p = fresh("fence")
        _write(os.path.join(p, "wiki/alpha.md"), _page("Alpha", A, body_extra="  ```\n  [[ghost1]]\n  ```\n\n```\n[[ghost2]]\n"))
        rc, r = run_on(p)
        case("pass: 閉じていないフェンス・インデントしたフェンスの中のリンクは数えない", rc == 0 and not r["violations"])

        # 埋め込みと山括弧のリンク
        p = fresh("embed")
        _write(os.path.join(p, "wiki/diagram.png"), "png")
        _write(os.path.join(p, "wiki/alpha.md"), _page("Alpha", A + "\n![[diagram.png]]\n![[ghost-page]]"))
        rc, r = run_on(p)
        case("pass: 画像の埋め込み ![[diagram.png]] はページへのリンクにしない",
             not has(r, "links", "diagram.png") and r["summary"]["links"]["embeds_skipped"] == 1)
        case("block: ページの埋め込み ![[ghost-page]] はリンク切れを見る", rc == 1 and has(r, "links", "ghost-page"))
        p = fresh("angle")
        _write(os.path.join(p, "wiki/my page.md"), _page("My", "[[alpha]]"))
        _write(os.path.join(p, "wiki/index.md"), "# 索引\n- [[alpha]]\n- [[beta]]\n- [Gamma](sub/gamma.md)\n"
                                                 "- [My](<my page.md>)\n")
        _write(os.path.join(p, "wiki/alpha.md"), _page("Alpha", A + ' [My](<my page.md> "title")'))
        rc, r = run_on(p)
        case("pass: [x](<my page.md>) を読む（索引漏れ・孤児にしない）", rc == 0 and not r["violations"])

        # 二乗の照合で止まらない（'[' が連続する本文）
        p = fresh("slow")
        _write(os.path.join(p, "wiki/alpha.md"), _page("Alpha", A, body_extra="[" * 40000 + "\n" + "[[" * 10000
                                                       + "\n" + "](" * 20000 + "\n" + "](<" * 10000 + "\n"))
        t0 = time.monotonic()
        rc, r = run_on(p)
        case("pass: '[' 40000 個・'[[' 10000 個・'](' の連続でも 5 秒以内に返る（上限超は違反）",
             time.monotonic() - t0 < 5 and rc == 1 and has(r, "size", "上限 8000"))

        p = fresh("src")
        _write(os.path.join(p, "wiki/alpha.md"), _page("Alpha", A,
                                                       sources=("src/notes/none.md", "https://bad host/x", "https://example.com/ok")))
        rc, r = run_on(p)
        case("block: 原典のローカルパスが無い", rc == 1 and has(r, "sources", "none.md"))
        case("block: URL の形が不正", has(r, "sources", "URL"))
        case("pass: 正しい URL は形だけで通す", r["summary"]["sources"]["bad_url"] == 1)
        _write(os.path.join(p, "wiki/alpha.md"), _page("Alpha", A, sources=("<>", ".", "src/notes")))
        rc, r = run_on(p)
        case("block: sources の '<>'（空）・'.'・ディレクトリは原典にしない",
             rc == 1 and r["summary"]["sources"]["empty"] == 1 and r["summary"]["sources"]["not_file"] == 2)

        p = fresh("fresh")
        _write(os.path.join(p, "wiki/alpha.md"), _page("Alpha", A, lv="2025-11-01"))
        _write(os.path.join(p, "wiki/beta.md"), _page("Beta", "[[alpha]]", lv="2026-03-01"))
        rc, r = run_on(p)
        case("block: 鮮度切れ（>30 日）", rc == 1 and has(r, "freshness", "鮮度切れ"))
        case("block: 未来日付", has(r, "freshness", "未来日付"))
        # 点検 2〜3 の手順: 日付だけ進めても通らない / 原典と突き合わせた根拠を書けば通る
        _write(os.path.join(p, "wiki/beta.md"), _page("Beta", "[[alpha]]"))
        for label, ev in (("根拠の行なし", False), ("日付だけの行 (2026-01-18)", "(2026-01-18)\n"),
                          ("日付つき見出しだけ", "### 2026-01-18 確認\n"),
                          ("今の状態の日付だけ", "- 2026-01-18 時点: v2 が稼働\n")):
            _write(os.path.join(p, "wiki/alpha.md"), _page("Alpha", A, lv="2026-01-18", evidence=ev))
            rc, r = run_on(p)
            case("block: last_verified の日付だけ進めた（%s）" % label, rc == 1 and has(r, "freshness", "検証の根拠なし"))
        _write(os.path.join(p, "wiki/alpha.md"), _page("Alpha", A, lv="2026-01-18"))
        rc, r = run_on(p)
        case("点検の手順: 原典を読み直し根拠の行つきで last_verified を更新 → 通る", rc == 0 and not r["violations"])

        p = fresh("size")
        _write(os.path.join(p, "wiki/alpha.md"), _page("Alpha", A, body_extra="z" * 9000))
        rc, r = run_on(p, ["--source-dirs", "src"])
        case("block: 1 ページの上限超", rc == 1 and has(r, "size", "上限 8000"))
        case("block: wiki が原典より大きい（比 > 1.0）", has(r, "size", "原典より大きい") and r["summary"]["size"]["ratio"]["status"] == "違反")
        # 点検 4 の手順: 複写をやめて原典へのリンクにする → 通る
        _write(os.path.join(p, "wiki/alpha.md"), _page("Alpha", A, body_extra="詳細は原典 src/notes/a.md を読む。\n"))
        rc, r = run_on(p, ["--source-dirs", "src"])
        case("点検の手順: 詳細を原典へのリンクに置き換える → 通る", rc == 0 and not r["violations"])
        _write(os.path.join(p, "wiki/alpha.md"), _page("Alpha", A, body_extra="z" * 3500))
        rc, r = run_on(p, ["--source-dirs", "src"])
        case("warn: 比が warn-ratio 超・max-ratio 以下は警告だけで exit 0",
             rc == 0 and r["summary"]["size"]["ratio"]["status"] == "警告" and r["warnings"])
        p = fresh("size2")
        _write(os.path.join(p, "wiki/.copy/copy-of-src.txt"), "c" * 9000)
        rc, r = run_on(p, ["--source-dirs", "src"])
        case("block: wiki-dir の .md 以外（. で始まるディレクトリも）の複写も比に数える",
             rc == 1 and has(r, "size", "原典より大きい") and r["summary"]["size"]["ratio"]["wiki_non_md_files"] == 1)
        p = fresh("upper")
        _write(os.path.join(p, "wiki/Delta.MD"), _page("Delta", "[[alpha]]"))
        rc, r = run_on(p)
        case("block: 大文字の .MD もページとして検査する（索引漏れ）", rc == 1 and has(r, "index", "索引漏れ")
             and r["pages_total"] == 4)

        p = fresh("dup")
        _write(os.path.join(p, "wiki/beta.md"), _page("alpha ", "[[alpha]]"))
        rc, r = run_on(p)
        case("block: 同じ title が 2 ページ", rc == 1 and has(r, "dup-title", "2 ページ"))
        _write(os.path.join(p, "wiki/beta.md"), _page("alpha # same entity", "[[alpha]]"))
        rc, r = run_on(p)
        case("block: 行末コメントを外して title を比べる", rc == 1 and has(r, "dup-title", "2 ページ"))

        # 育て方 3 の手順: 新しい版は wiki-dir の外に置き、その版を wiki-check で通してから差し替える
        p = fresh("draft")
        shutil.copy(os.path.join(p, "wiki/alpha.md"), os.path.join(p, "wiki/alpha.draft.md"))
        rc, r = run_on(p)
        case("block: 新しい版を wiki-dir の中に置くと重複・索引漏れで落ちる", rc == 1 and has(r, "dup-title", "alpha.draft"))
        os.remove(os.path.join(p, "wiki/alpha.draft.md"))
        shutil.copytree(os.path.join(p, "wiki"), os.path.join(p, "wiki.next"))
        _write(os.path.join(p, "wiki.next/alpha.md"), _page("Alpha", A, body_extra="大きく書き換えた版。\n"))
        rc1, _ = run_on(p, wiki="wiki.next")
        rc2, _ = run_on(p)
        case("育て方の手順: 新しい版を wiki-dir の外（wiki.next）に置く → 新旧とも通る", rc1 == 0 and rc2 == 0)

        # 索引の選び方: index.md と README.md が両方 / 下位の index.md
        p = fresh("readme")
        _write(os.path.join(p, "wiki/README.md"), "# readme\n")
        _write(os.path.join(p, "wiki/sub/index.md"), "# sub\n- [[gamma]]\n")
        rc, r = run_on(p)
        case("pass: index.md があれば README.md と下位の index.md はページにしない（警告だけ）",
             rc == 0 and r["pages_total"] == 3 and warned(r, "index", "README.md"))

        # symlink のディレクトリは走査しないことを出力に出す
        p = fresh("symdir")
        _write(os.path.join(p, "outside/gamma2.md"), _page("Gamma2"))
        try:
            os.symlink(os.path.join(p, "outside"), os.path.join(p, "wiki/linked"))
            rc, r = run_on(p)
            case("warn: symlink のディレクトリを走査しないと警告と件数で出す",
                 warned(r, "index", "シンボリックリンク") and r["summary"]["index"]["symlink_dirs_skipped"] == 1)
        except (OSError, NotImplementedError):
            case("skip: symlink を作れない環境（symlink ディレクトリ）", True)

        # 入力の誤り / 0 件
        rc, _ = _run(base + ["--wiki-dir", "no-such"])
        case("exit 2: wiki-dir が無い", rc == 2)
        os.makedirs(os.path.join(d, "empty"), exist_ok=True)
        _write(os.path.join(d, "empty/index.md"), "# 索引\n")
        rc, out = _run(base + ["--wiki-dir", "empty"])
        case("exit 2: ページ 0 件は合格にしない", rc == 2 and "0 件" in out)
        rc, _ = _run(base + ["--wiki-dir", "pass/wiki", "--source-dirs", "pass/nope"])
        case("exit 2: source-dirs が無い", rc == 2)
        os.makedirs(os.path.join(d, "pass/srcempty"))
        _write(os.path.join(d, "pass/srchidden/.hidden/n.md"), "h" * 5000)
        for sd in ("pass/srcempty", "pass/srchidden"):
            rc, out = _run(base + ["--wiki-dir", "pass/wiki", "--source-dirs", "pass/src," + sd])
            case("exit 2: source-dirs の走査 0 件（%s）を合格にしない" % sd.split("/")[1],
                 rc == 2 and "走査 0 件" in json.loads(out)["error"])
        rc, _ = _run(["--root", d, "--today", "2026-13-40", "--wiki-dir", "pass/wiki"])
        case("exit 2: --today が日付でない", rc == 2)
        rc, _ = _run(["--root", d, "--wiki-dir", "pass/wiki", "--warn-ratio", "2", "--max-ratio", "1"])
        case("exit 2: warn-ratio > max-ratio", rc == 2)
        rc, _ = _run([])
        case("exit 2: --wiki-dir なし", rc == 2)
        rc, out = _run(["--wiki-dir", "x", "--max-age-days", "abc", "--json"])
        case("exit 2: 引数の型の誤りも --json なら JSON で返す", rc == 2 and json.loads(out).get("exit") == 2)

        # 読めないページは exit 2（違反の 1 と区別）・止まらない
        p = fresh("enc")
        with open(os.path.join(p, "wiki/alpha.md"), "rb") as fh:
            raw = fh.read()
        with open(os.path.join(p, "wiki/alpha.md"), "wb") as fh:
            fh.write(b"\xef\xbb\xbf" + raw)
        rc, r = run_on(p)
        case("pass: 先頭に UTF-8 BOM があっても frontmatter を読む", rc == 0 and not r["violations"])
        _write(os.path.join(p, "wiki/alpha.md"), _page("製品", A), enc="shift_jis")
        _write(os.path.join(p, "wiki/beta.md"), _page("価格", "[[alpha]]"), enc="shift_jis")
        rc, out = _run(["--root", p, "--today", "2026-01-20", "--json", "--wiki-dir", "wiki"])
        case("exit 2: UTF-8 でないページは入力の誤り（重複 title の誤報にしない）",
             rc == 2 and "UTF-8 でない" in json.loads(out)["error"] and "alpha.md" in json.loads(out)["error"])
        p = fresh("broken")
        try:
            os.symlink("nowhere.md", os.path.join(p, "wiki/dead.md"))
            rc, out = _run(["--root", p, "--today", "2026-01-20", "--json", "--wiki-dir", "wiki"])
            case("exit 2: 壊れたシンボリックリンクの .md は JSON つきで入力の誤り",
                 rc == 2 and "壊れたシンボリックリンク" in json.loads(out)["error"])
        except (OSError, NotImplementedError):
            case("skip: symlink を作れない環境（壊れたリンク）", True)
        if hasattr(os, "mkfifo"):
            p = fresh("fifo")
            os.mkfifo(os.path.join(p, "wiki/pipe.md"))
            t0 = time.monotonic()
            rc, out = _run(["--root", p, "--today", "2026-01-20", "--json", "--wiki-dir", "wiki"])
            case("exit 2: FIFO の .md で止まらず入力の誤り", rc == 2 and time.monotonic() - t0 < 5
                 and "通常のファイルでない" in json.loads(out)["error"])

        # drift: 原典が last_verified より後に commit されたか（git の fixture）
        p = fresh("drift")
        def git(*a, date=None):
            env = dict(os.environ, GIT_AUTHOR_NAME="t", GIT_AUTHOR_EMAIL="t@example.com",
                       GIT_COMMITTER_NAME="t", GIT_COMMITTER_EMAIL="t@example.com")
            if date:
                env["GIT_AUTHOR_DATE"] = env["GIT_COMMITTER_DATE"] = date + "T12:00:00+00:00"
            return subprocess.run(["git", "-C", p] + list(a), capture_output=True, text=True, env=env).returncode
        if git("init", "-q") == 0:
            git("add", "-A")
            git("commit", "-q", "-m", "init", date="2026-01-10")
            dbase = ["--root", p, "--json", "--wiki-dir", "wiki", "--source-drift-days", "7"]
            rc, out = _run(dbase + ["--today", "2026-01-20"])
            r = json.loads(out)
            case("pass: 原典が last_verified の日のままなら drift 0", rc == 0 and r["summary"]["drift"]["drifted_pages"] == 0
                 and r["summary"]["drift"]["unknown_sources"] == 0)
            _write(os.path.join(p, "src/notes/b.md"), "z" * 4000)
            git("commit", "-q", "-am", "b を変える", date="2026-01-15")
            rc, out = _run(dbase + ["--today", "2026-01-20"])
            r = json.loads(out)
            case("warn: 原典が変わって猶予内なら警告だけ（exit 0）", rc == 0 and r["summary"]["drift"]["drifted_pages"] == 1
                 and warned(r, "drift", "src/notes/b.md") and r["summary"]["drift"]["due"][0]["page"] == "beta")
            rc, out = _run(dbase + ["--today", "2026-01-25"])
            r = json.loads(out)
            case("block: 原典が変わって猶予を超えたら違反", rc == 1 and has(r, "drift", "猶予 7 日"))
            rc, out = _run(["--root", p, "--json", "--wiki-dir", "wiki", "--today", "2026-01-25"])
            r = json.loads(out)
            case("off: --source-drift-days 無しなら drift は見ない", rc == 0 and not r["summary"]["drift"]["enabled"])
            # 案内どおり直す: 原典を読み直して本文に確認の行を書き、last_verified を進めると通る
            _write(os.path.join(p, "wiki/beta.md"), _page("Beta", "[[alpha]]", lv="2026-01-25",
                                                         sources=("src/notes/b.md:12", "https://example.com/doc")))
            rc, out = _run(dbase + ["--today", "2026-01-25"])
            case("pass: 原典を読み直して確認の行つきで last_verified を進めると通る", rc == 0)
            _write(os.path.join(p, "src/notes/new.md"), "n")
            _write(os.path.join(p, "wiki/alpha.md"), _page("Alpha", "[[beta]] [Gamma](sub/gamma.md)",
                                                          sources=("src/notes/new.md",)))
            rc, out = _run(dbase + ["--today", "2026-01-25"])
            r = json.loads(out)
            case("unknown: git の管理外の原典は日付不明と数える（0 にしない）",
                 rc == 0 and r["summary"]["drift"]["unknown_sources"] == 1)
            rc, out = _run(dbase[:-1] + ["-1", "--today", "2026-01-25"])
            case("exit 2: --source-drift-days が負", rc == 2)
            # 浅い clone: 境界の commit で見つかった日付は不明。全部不明なら測れていない（exit 2）
            head = subprocess.run(["git", "-C", p, "rev-parse", "HEAD"], capture_output=True, text=True).stdout.strip()
            _write(os.path.join(p, ".git/shallow"), head + "\n")
            os.remove(os.path.join(p, "src/notes/new.md"))
            _write(os.path.join(p, "wiki/alpha.md"), _page("Alpha", "[[beta]] [Gamma](sub/gamma.md)"))
            rc, out = _run(dbase + ["--today", "2026-01-25"])
            case("exit 2: 浅い clone で原典の日付が全部不明なら測れていない", rc == 2 and "浅い clone" in json.loads(out)["error"])
        else:
            case("skip: git が無い環境（drift）", True)

        # 対象ルートの解決: --root 無しなら PH_TARGET_ROOT
        old = os.environ.get("PH_TARGET_ROOT")
        os.environ["PH_TARGET_ROOT"] = os.path.join(d, "pass")
        try:
            rc, _ = _run(["--today", "2026-01-20", "--wiki-dir", "wiki"])
        finally:
            if old is None:
                os.environ.pop("PH_TARGET_ROOT", None)
            else:
                os.environ["PH_TARGET_ROOT"] = old
        case("root: PH_TARGET_ROOT から wiki と原典を読む", rc == 0)
    finally:
        shutil.rmtree(d, ignore_errors=True)
    case("hermetic: fixture を消した", not os.path.exists(d))

    fails = [n for n, ok in cases if not ok]
    for n, ok in cases:
        print("  %s %s" % ("✓" if ok else "✗", n))
    print("%s wiki-check self-test: %d/%d passed" % ("✅" if not fails else "❌", len(cases) - len(fails), len(cases)))
    return 0 if not fails else 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
