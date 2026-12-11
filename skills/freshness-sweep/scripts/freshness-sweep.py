#!/usr/bin/env python3
"""freshness-sweep.py — リポジトリの中の「古い・不要・誤った情報」を洗い出し、振り分けの候補にする。

なぜ在るか:
  途中メモ・引き継ぎ・完了済みの計画・退役した道具や古いモデル名を前提にした記述は、書いた時点では
  正しくても、読まれ続けるうちに「間違った地図」になる。エージェントは文書を信じて動くので、
  古い記述は毎回の判断を静かに曲げる。人が気づいた時に消すのでは追いつかないので、定期的に機械で
  候補を出し、人（と親セッション）が 捨てる / 保管 / 直す / 残す（理由と期限つき）に振り分ける。
  git の履歴が保管庫なので、捨てるのは PR で行い、履歴から戻せる。

検出（各候補に category・推奨 action・根拠をつける）:
  wip_name      ファイル名が wip_name_patterns に当たる（途中メモ・引き継ぎ・版つきの写し）
                パターンは名前の「語の頭」から re.match で当てる（語の頭 = 名前の先頭・区切り - _ . 空白
                の位置とその直後・小文字→大文字・英字と数字の変わり目）。語の途中から始まる当たり
                （golden の old）は数えない。`^` は名前の先頭だけに当たる
  retired_term  retired_terms の正規表現が本文に当たる（行番号つき・既定は空）
  keep_expired  keep の until を過ぎた（残す理由を見直す時期）
  unreadable    中身を測れない文書（大きすぎる・バイナリ・UTF-8 でない・名前が UTF-8 でない）
                測っていない文書を合格にしない
  stale         git の最終 commit から max_age_days 超（取れない時は「不明」で stale にしない）
  stale_state   本文の date_markers の直後にある最初の日付が state_doc_max_age_days 超
                （同じ行の後ろの「次回見直し」の日付は採らない）。基準日より先の日付は書き損じとして出す
  unreferenced  リポ内の他のどのテキストファイルにもファイル名（basename）が出てこない
  期限内の keep に当たる文書は候補から外し、件数だけ出す。

台帳（--ledger・既定 <root>/.freshness.json・無ければ既定値）: 例は同じ skill の freshness.example.json。
  キーを書くと、そのキーの既定値を置き換える（足し合わせない）。`_` で始まるキーは注釈として読み飛ばす。
  未知のキー・型の誤り・壊れた正規表現・理由か期限の無い keep・期限が基準日から 730 日より先の keep は
  exit 2（黙って既定値に戻さない・遠い期限で全部を黙らせない）。
  glob はルートからの相対パス全体に当てる。`**/` は 0 個以上のディレクトリ、`*` は `/` を跨がない。

判定（--check）:
  exit 1 = keep_expired / unreadable が 1 件以上、または wip_name / retired_term の未振り分けが 1 件以上
  stale / stale_state / unreferenced は警告（件数は出すが exit に効かせない・誤報が多い種類のため）
  exit 0 = 違反なし / exit 2 = 使い方・入力の誤り、または走査 0 件（対象なしを合格にしない）
  --check なしは報告だけ（違反があっても exit 0・入力の誤りと走査 0 件は exit 2）

対象ルート: --root > 環境変数 PH_TARGET_ROOT > git rev-parse --show-toplevel > cwd

usage:
  freshness-sweep.py [--root DIR] [--ledger FILE] [--today YYYY-MM-DD] [--json] [--check]
  freshness-sweep.py --self-test
"""

import argparse
import copy
import datetime
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import urllib.parse

DEFAULTS = {
    "doc_globs": ["**/*.md"],
    "exclude_globs": ["**/node_modules/**", "**/archive/**", "**/vendor/**", "**/CHANGELOG*.md",
                      "**/fixtures/**", "**/testdata/**"],
    "max_age_days": 90,
    "state_doc_max_age_days": 30,
    "wip_name_patterns": ["handoff", "wip", "draft", "tmp", "scratch", "old", "backup", "-v[0-9]+\\."],
    "retired_terms": [],
    "date_markers": ["最終更新", "最終確認", "Last updated", "last_verified"],
    "keep": [],
    # 入口・索引の役の文書は、名前で参照されなくても読まれる（stem を大文字小文字無視で比べる）
    "unreferenced_exempt_names": ["README", "CLAUDE", "AGENTS", "index", "_index"],
}
DEFAULT_LEDGER = ".freshness.json"
WALK_SKIP = {".git", "node_modules", "__pycache__", ".venv", "venv"}
READ_CAP = 16 * 1024 * 1024
KEEP_MAX_DAYS = 730
DATE_RE = re.compile(r"(?<!\d)((?:19|20)\d{2})\s*(?:[-/.]|年)\s*(\d{1,2})\s*(?:[-/.]|月)\s*(\d{1,2})(?!\d)")
TOKEN_RE = re.compile(r"[A-Za-z0-9_.+@-]+")
SEP = "-_. "
LIST_CAP = 50

# category -> (重さ, 推奨 action, 人向けの推奨)
CATS = {
    "wip_name": ("block", "delete_or_archive", "捨てる（PR で削除）か保管（archive へ移し索引に 1 行）"),
    "retired_term": ("block", "fix", "直す（原典・live と突き合わせて書き直す）か、使われていなければ捨てる"),
    "keep_expired": ("block", "retriage", "keep を見直す（延長なら新しい理由と期限・さもなくば振り分ける）"),
    "unreadable": ("block", "convert_or_exclude", "測れる形に直す（UTF-8 化・分割・改名）か、測らないと決めて exclude_globs へ"),
    "stale": ("warn", "fix_or_archive", "原典と突き合わせて直すか保管・古くて正しいものは keep"),
    "stale_state": ("warn", "fix", "状態を live で測り直して書き直す（日付だけ進めない）"),
    "unreferenced": ("warn", "archive_or_link", "索引からリンクするか保管・要らなければ捨てる"),
}
ORDER = ["wip_name", "retired_term", "keep_expired", "unreadable", "stale", "stale_state", "unreferenced"]
BLOCK = [c for c in ORDER if CATS[c][0] == "block"]


class UsageError(Exception):
    pass


# ─── 入力 ────────────────────────────────────────────────────────────────

def resolve_root(arg):
    if arg:
        return os.path.abspath(os.path.expanduser(arg)), "--root"
    env = os.environ.get("PH_TARGET_ROOT")
    if env:
        return os.path.abspath(os.path.expanduser(env)), "PH_TARGET_ROOT"
    try:
        out = subprocess.run(["git", "rev-parse", "--show-toplevel"],
                             capture_output=True, text=True, timeout=10)
        if out.returncode == 0 and out.stdout.strip():
            return os.path.abspath(out.stdout.strip()), "git"
    except (OSError, subprocess.SubprocessError):
        pass
    return os.path.abspath(os.getcwd()), "cwd"


def glob_re(g):
    out, i, n = [], 0, len(g)
    while i < n:
        if g.startswith("**/", i):
            out.append("(?:[^/]+/)*")
            i += 3
        elif g.startswith("**", i):
            out.append(".*")
            i += 2
        elif g[i] == "*":
            out.append("[^/]*")
            i += 1
        elif g[i] == "?":
            out.append("[^/]")
            i += 1
        elif g[i] == "[" and g.find("]", i + 1) != -1:
            j = g.find("]", i + 1)
            body = g[i + 1:j]
            if body.startswith("!"):
                body = "^" + body[1:]
            out.append("[" + body.replace("\\", "\\\\") + "]")
            i = j + 1
        else:
            out.append(re.escape(g[i]))
            i += 1
    return re.compile("^" + "".join(out) + "$")


def parse_date(s, what):
    if not isinstance(s, str) or not re.fullmatch(r"\d{4}-\d{2}-\d{2}", s):
        raise UsageError("%s が YYYY-MM-DD でない: %r" % (what, s))
    try:
        return datetime.date.fromisoformat(s)
    except ValueError:
        raise UsageError("%s が日付として読めない: %r" % (what, s))


def _strlist(cfg, key, nonempty):
    v = cfg[key]
    if not isinstance(v, list) or not all(isinstance(x, str) and x for x in v):
        raise UsageError("%s は空でない文字列の配列にする" % key)
    if nonempty and not v:
        raise UsageError("%s が空（走査が成立しない）" % key)


def _posint(cfg, key):
    v = cfg[key]
    # bool は int の子なので先に弾く（True が 1 日に化けると検査が消える）
    if isinstance(v, bool) or not isinstance(v, int) or v <= 0:
        raise UsageError("%s は正の整数にする: %r" % (key, v))


def _compile(p, what, flags=0):
    try:
        return re.compile(p, flags)
    except re.error as e:
        raise UsageError("%s の正規表現が壊れている: %r（%s）" % (what, p, e))


def load_ledger(path, explicit, today):
    cfg = copy.deepcopy(DEFAULTS)
    if not os.path.exists(path):
        if explicit:
            raise UsageError("台帳が無い: %s" % path)
        data, path = {}, None
    elif not os.path.isfile(path):
        # ディレクトリなどを「台帳無し」として既定値で走らせない（書いたつもりの台帳が効かない）
        raise UsageError("台帳がファイルでない: %s" % path)
    else:
        try:
            with open(path, encoding="utf-8") as f:
                data = json.load(f)
        except (OSError, ValueError) as e:
            raise UsageError("台帳が読めない: %s（%s）" % (path, e))
    if not isinstance(data, dict):
        raise UsageError("台帳の最上位は object にする")
    for k, v in data.items():
        if k.startswith("_"):
            continue
        if k not in DEFAULTS:
            raise UsageError("台帳に未知のキー: %r（書き間違いを既定値で黙って通さない）" % k)
        cfg[k] = v
    for k in ("doc_globs", "date_markers"):
        _strlist(cfg, k, True)
    for k in ("exclude_globs", "wip_name_patterns", "unreferenced_exempt_names"):
        _strlist(cfg, k, False)
    for k in ("max_age_days", "state_doc_max_age_days"):
        _posint(cfg, k)
    for k in ("retired_terms", "keep"):
        if not isinstance(cfg[k], list) or not all(isinstance(x, dict) for x in cfg[k]):
            raise UsageError("%s は object の配列にする" % k)
    for i, t in enumerate(cfg["retired_terms"]):
        if not isinstance(t.get("pattern"), str) or not t["pattern"]:
            raise UsageError("retired_terms[%d] に pattern が無い" % i)
        if not isinstance(t.get("why"), str) or not t["why"].strip():
            raise UsageError("retired_terms[%d] に why（理由）が無い" % i)
        t["_rx"] = _compile(t["pattern"], "retired_terms[%d]" % i)
    for i, k in enumerate(cfg["keep"]):
        if not isinstance(k.get("path"), str) or not k["path"]:
            raise UsageError("keep[%d] に path が無い" % i)
        if not isinstance(k.get("reason"), str) or not k["reason"].strip():
            raise UsageError("keep[%d] に reason（残す理由）が無い" % i)
        k["_until"] = parse_date(k.get("until"), "keep[%d].until" % i)
        if (k["_until"] - today).days > KEEP_MAX_DAYS:
            raise UsageError("keep[%d].until %s が基準日から %d 日より先（遠い期限で黙らせない・見直せる期限にする）"
                             % (i, k["_until"], KEEP_MAX_DAYS))
        k["_rx"] = glob_re(k["path"])
    cfg["_wip"] = [(p, _compile(p, "wip_name_patterns", re.I)) for p in cfg["wip_name_patterns"]]
    cfg["_marker_rx"] = re.compile("|".join(re.escape(m) for m in cfg["date_markers"]), re.I)
    return cfg, path


# ─── 列挙と git ──────────────────────────────────────────────────────────

def _git(root, *args):
    try:
        r = subprocess.run(["git", "-C", root] + list(args), capture_output=True, timeout=120)
    except (OSError, subprocess.SubprocessError) as e:
        return 127, b"", str(e).encode()
    return r.returncode, r.stdout, r.stderr


def _inside(root_real, p):
    rp = os.path.realpath(p)
    return rp == root_real or rp.startswith(root_real + os.sep)


def list_files(root):
    """(ファイル一覧, 名前が UTF-8 でないもの（表示名）, root の外を指すリンク数, 列挙の方法, git の prefix)。"""
    root_real = os.path.realpath(root)
    bad, outside = [], 0
    rc, out, _ = _git(root, "rev-parse", "--show-prefix")
    prefix = out.decode("utf-8", "replace").strip() if rc == 0 else None
    raw, mode = [], "walk"
    if rc == 0:
        rc2, ls, _ = _git(root, "ls-files", "-co", "--exclude-standard", "-z")
        if rc2 == 0:
            raw = [p for p in ls.split(b"\0") if p]
            mode = "git"
            if not raw:
                mode = "walk（git の一覧が 0 件・ignore された場所か未登録）"
    if mode != "git":
        for d, dirs, names in os.walk(os.fsencode(root)):
            dirs[:] = [x for x in dirs if os.fsdecode(x) not in WALK_SKIP]
            for nm in names:
                raw.append(os.path.relpath(os.path.join(d, nm), os.fsencode(root)).replace(os.sep.encode(), b"/"))
    files = set()
    for b in raw:
        try:
            p = b.decode("utf-8")
        except UnicodeDecodeError:
            if os.path.isfile(os.path.join(os.fsencode(root), b)):
                bad.append(b.decode("utf-8", "replace"))
            continue
        full = os.path.join(root, p)
        if not os.path.isfile(full):
            continue
        if os.path.islink(full) and not _inside(root_real, full):
            outside += 1
            continue
        files.add(p)
    return sorted(files), sorted(bad), outside, mode, prefix


def git_dates(root, prefix):
    """{相対パス: 最終 commit 日}, 取れない理由（取れたら None）。"""
    if prefix is None:
        return {}, "git の外（履歴なし）"
    rc, sh, _ = _git(root, "rev-parse", "--git-path", "shallow")
    if rc == 0:
        p = sh.decode().strip()
        if os.path.isfile(p if os.path.isabs(p) else os.path.join(root, p)):
            return {}, "浅い clone（履歴が切れていて最終 commit 日が正しくない）"
    # -z: 名前を引用符で囲まない（" やタブを含む名前も ls-files の名前と一致させる）
    rc, out, err = _git(root, "log", "-z", "--format=@@@%ci", "--name-only", "--", ".")
    if rc != 0:
        msg = err.decode("utf-8", "replace").strip().splitlines()
        return {}, "git log が失敗（%s）" % (msg[0][:80] if msg else "rc=%d" % rc)
    dates, cur = {}, None
    for tok in out.split(b"\0"):
        tok = tok.lstrip(b"\n")
        if tok.startswith(b"@@@"):
            try:
                cur = datetime.date.fromisoformat(tok[3:13].decode("ascii"))
            except (ValueError, UnicodeDecodeError):
                cur = None
            continue
        if not tok or cur is None:
            continue
        try:
            line = tok.decode("utf-8")
        except UnicodeDecodeError:
            continue
        if prefix and not line.startswith(prefix):
            continue
        rel = line[len(prefix):] if prefix else line
        if rel not in dates or cur > dates[rel]:
            dates[rel] = cur
    if not dates:
        return {}, "履歴なし（commit が無い）"
    return dates, None


def read_text(path):
    """(本文 or None, 読めない理由)。UTF-8 でないものは置換で黙って読まず、読めないと言う。"""
    try:
        if os.path.getsize(path) > READ_CAP:
            return None, "大きすぎる（%d MB 超）" % (READ_CAP // (1024 * 1024))
        with open(path, "rb") as f:
            data = f.read()
    except OSError as e:
        return None, "読めない（%s）" % e.__class__.__name__
    if b"\0" in data[:8192]:
        return None, "バイナリ"
    try:
        t = data.decode("utf-8")
    except UnicodeDecodeError:
        return None, "UTF-8 でない"
    return (t[1:] if t.startswith("﻿") else t), None


# ─── 検出 ────────────────────────────────────────────────────────────────

def _word_starts(name):
    pos = {0}
    for i in range(1, len(name)):
        a, b = name[i - 1], name[i]
        if b in SEP or a in SEP or (a.islower() and b.isupper()) \
                or (a.isalpha() and b.isdigit()) or (a.isdigit() and b.isalpha()):
            pos.add(i)
    return sorted(pos)


def wip_hit(name, pats):
    """パターンを名前の語の頭から re.match で当てる。語の途中から始まる当たりは数えない。"""
    starts = _word_starts(name)
    for p, rx in pats:
        if any(rx.match(name, i) for i in starts):
            return p
    return None


def marker_dates(text, mrx):
    """(印ごとに、印の直後にある最初の日付のリスト, 印が在ったか)。"""
    out, seen = [], False
    for line in text.splitlines():
        for m in mrx.finditer(line):
            seen = True
            dm = DATE_RE.search(line, m.end())
            if not dm:
                continue
            try:
                out.append(datetime.date(int(dm.group(1)), int(dm.group(2)), int(dm.group(3))))
            except ValueError:
                continue
    return out, seen


def _empty_res(res):
    res.update({
        "text_files_referencing": 0, "ref_skipped": {}, "unreadable": {},
        "git_date": {"known": 0, "unknown": 0, "unknown_reason": None},
        "state_marker": {"dated": 0, "future": 0, "unknown": 0},
        "keep": {"total": 0, "active": 0, "expired": 0, "orphan": 0, "wide": 0,
                 "kept_files": 0, "suppressed_candidates": 0, "entries": []},
        "counts": {k: 0 for k in ORDER}, "candidates_total": 0, "violations": 0,
    })


def sweep(root, cfg, ledger_path, today):
    files, bad_names, outside, mode, prefix = list_files(root)
    led_rel = None
    if ledger_path:
        r = os.path.relpath(os.path.abspath(ledger_path), root).replace(os.sep, "/")
        led_rel = None if r.startswith("..") else r
    inc = [glob_re(g) for g in cfg["doc_globs"]]
    exc = [glob_re(g) for g in cfg["exclude_globs"]]

    def is_doc(f):
        return any(rx.match(f) for rx in inc), any(rx.match(f) for rx in exc)

    matched = [f for f in files + bad_names if is_doc(f)[0]]
    bad_docs = [f for f in bad_names if f in matched and not is_doc(f)[1]]
    docs = [f for f in matched if not is_doc(f)[1] and f not in bad_docs]
    res = {"root": root, "ledger": ledger_path, "today": today.isoformat(), "enum": mode,
           "files_total": len(files) + len(bad_names), "outside_links_skipped": outside,
           "docs_matched": len(matched), "docs_scanned": len(docs) + len(bad_docs)}
    res["docs_excluded"] = res["docs_matched"] - res["docs_scanned"]
    _empty_res(res)
    if not res["docs_scanned"]:
        res["git_date"]["unknown_reason"] = "走査 0 件"
        return res, []

    dates, date_why = git_dates(root, prefix)
    texts, unreadable, ref_skipped, ref_names = {}, {}, {}, []
    tok_owner = {}  # token -> 唯一のファイル or "*"（複数）
    docset = set(docs)
    needs_sub = any(not TOKEN_RE.fullmatch(os.path.basename(d)) for d in docs)
    for f in files:
        t, why = read_text(os.path.join(root, f))
        if t is None:
            if f in docset:
                unreadable[f] = why
            elif f != led_rel:
                ref_skipped[why] = ref_skipped.get(why, 0) + 1
            continue
        if f in docset or needs_sub:
            texts[f] = t
        if f == led_rel:
            continue
        ref_names.append(f)
        for tok in set(TOKEN_RE.findall(t)):
            for k in {tok, tok.rstrip(".-")}:
                o = tok_owner.get(k)
                tok_owner[k] = f if o is None or o == f else "*"
    for f in bad_docs:
        unreadable[f] = "名前が UTF-8 でない"
    # 分母は実際に本文を読んだファイルだけ（バイナリ・大きすぎる・UTF-8 でないものは数えない）
    ref_files = len(ref_names)

    cands = []

    def add(cat, path, evidence, **extra):
        c = {"category": cat, "path": path, "severity": CATS[cat][0], "action": CATS[cat][1],
             "evidence": evidence}
        c.update(extra)
        cands.append(c)

    known = unknown_date = marker_dated = marker_future = marker_unknown = 0
    exempt = {x.lower() for x in cfg["unreferenced_exempt_names"]}
    skipped_note = "（参照元から外した %d ファイルは見ていない）" % sum(ref_skipped.values()) if ref_skipped else ""
    for f in bad_docs:
        add("unreadable", f, "中身を測れない（名前が UTF-8 でない）・名前を UTF-8 に直す")
    for f in docs:
        base = os.path.basename(f)
        p = wip_hit(base, cfg["_wip"])
        if p:
            add("wip_name", f, "名前が %r に当たる" % p)
        d = dates.get(f)
        if d is None:
            unknown_date += 1
        else:
            known += 1
            age = (today - d).days
            if age > cfg["max_age_days"]:
                add("stale", f, "最終 commit %s（%d 日前 > %d 日）" % (d, age, cfg["max_age_days"]), days=age)
        if base.split(".", 1)[0].lower() not in exempt:
            self_cnt = 0 if f in unreadable else 1
            if TOKEN_RE.fullmatch(base):
                o = tok_owner.get(base)
                refd = o is not None and o != f
            else:
                forms = {base, urllib.parse.quote(base)}
                refd = any(any(x in texts[g] for x in forms) for g in ref_names if g != f)
            if not refd:
                add("unreferenced", f, "他の %d ファイルのどれにも %r が出てこない%s"
                    % (ref_files - self_cnt, base, skipped_note))
        t = texts.get(f)
        if t is None:
            add("unreadable", f, "中身を測れない（%s）・retired_term と本文の日付を見ていない" % unreadable[f])
            continue
        lines = t.splitlines()
        for term in cfg["retired_terms"]:
            hit = [i + 1 for i, ln in enumerate(lines) if term["_rx"].search(ln)]
            if hit:
                add("retired_term", f, "%r — %s" % (term["pattern"], term["why"]), lines=hit,
                    pattern=term["pattern"])
        mds, seen = marker_dates(t, cfg["_marker_rx"])
        fut = sorted(x for x in mds if x > today)
        past = [x for x in mds if x <= today]
        if fut:
            marker_future += 1
            add("stale_state", f, "本文の日付 %s が基準日 %s より先（書き損じ・測り直して直す）" % (fut[-1], today),
                future=fut[-1].isoformat())
        elif past:
            marker_dated += 1
            md = max(past)
            age = (today - md).days
            if age > cfg["state_doc_max_age_days"]:
                add("stale_state", f, "本文の日付 %s（%d 日前 > %d 日）" % (md, age, cfg["state_doc_max_age_days"]),
                    days=age)
        elif seen:
            marker_unknown += 1

    # keep: 期限内は候補から外す・期限切れは盾にならず keep_expired を出す
    kept_files, suppressed, keep_rows = set(), 0, []
    alldocs = docs + bad_docs
    for k in cfg["keep"]:
        hits = [f for f in alldocs if k["_rx"].match(f)]
        expired = k["_until"] < today
        keep_rows.append({"path": k["path"], "until": k["_until"].isoformat(), "reason": k["reason"],
                          "matched": len(hits), "expired": expired,
                          "wide": len(alldocs) >= 3 and len(hits) == len(alldocs)})
        if expired:
            add("keep_expired", k["path"], "until %s を過ぎた（理由: %s）・当たる文書 %d 件"
                % (k["_until"], k["reason"], len(hits)), until=k["_until"].isoformat())
        else:
            kept_files.update(hits)
    out = []
    for c in cands:
        if c["category"] != "keep_expired" and c["path"] in kept_files:
            suppressed += 1
        else:
            out.append(c)
    out.sort(key=lambda c: (ORDER.index(c["category"]), c["path"]))
    counts = {k: sum(1 for c in out if c["category"] == k) for k in ORDER}
    if date_why is None and unknown_date:
        date_why = "未 commit か、履歴の名前と一致しない %d 件" % unknown_date
    res.update({
        "text_files_referencing": ref_files,
        "ref_skipped": ref_skipped,
        "unreadable": unreadable,
        "git_date": {"known": known, "unknown": unknown_date, "unknown_reason": date_why},
        "state_marker": {"dated": marker_dated, "future": marker_future, "unknown": marker_unknown},
        "keep": {"total": len(keep_rows), "active": sum(1 for r in keep_rows if not r["expired"]),
                 "expired": sum(1 for r in keep_rows if r["expired"]),
                 "orphan": sum(1 for r in keep_rows if r["matched"] == 0),
                 "wide": sum(1 for r in keep_rows if r["wide"]),
                 "kept_files": len(kept_files), "suppressed_candidates": suppressed, "entries": keep_rows},
        "counts": counts,
        "candidates_total": len(out),
        "violations": sum(counts[k] for k in BLOCK),
    })
    return res, out


# ─── 出力 ────────────────────────────────────────────────────────────────

def render(res, cands, check):
    o = []
    led = os.path.relpath(res["ledger"], res["root"]) if res["ledger"] else "無し → 既定値"
    o.append("freshness-sweep — root: %s（台帳: %s・基準日 %s）" % (res["root"], led, res["today"]))
    if not res["docs_scanned"]:
        o.append("❗ 走査 0 件 — 列挙 %d ファイル中 doc_globs に当たった %d 件・除外後 0 件（対象なし・成立しない・列挙 %s）"
                 % (res["files_total"], res["docs_matched"], res["enum"]))
        return "\n".join(o)
    o.append("走査した文書 %d 件中 候補 %d 件（doc_globs に当たった %d 件 − 除外 %d 件・列挙 %s）"
             % (res["docs_scanned"], res["candidates_total"], res["docs_matched"], res["docs_excluded"], res["enum"]))
    sk = res["ref_skipped"]
    o.append("参照元のテキスト %d ファイル（台帳そのものは数えない）%s" % (
        res["text_files_referencing"],
        "・本文を読めず外した %d ファイル（%s）" % (sum(sk.values()), "・".join("%s %d" % kv for kv in sorted(sk.items())))
        if sk else ""))
    if res["outside_links_skipped"]:
        o.append("root の外を指すリンク %d 件は列挙から外した" % res["outside_links_skipped"])
    g = res["git_date"]
    o.append("git の最終 commit 日: 取れた %d / 不明 %d%s（不明は stale にしない）"
             % (g["known"], g["unknown"], "（%s）" % g["unknown_reason"] if g["unknown_reason"] else ""))
    s = res["state_marker"]
    o.append("本文の日付の印: 日付つき %d / 基準日より先 %d（書き損じ・警告に出す）/ 日付の読めない印 %d（不明）"
             % (s["dated"], s["future"], s["unknown"]))
    if res["unreadable"]:
        o.append("中身を測れない文書 %d 件（不明・--check で違反）: %s" % (
            len(res["unreadable"]), ", ".join("%s（%s）" % kv for kv in sorted(res["unreadable"].items())[:10])))
    k = res["keep"]
    o.append("keep %d 本（期限内 %d・期限切れ %d・何にも当たらない %d）— 期限内の keep で外した候補 %d 件（%d ファイル）"
             % (k["total"], k["active"], k["expired"], k["orphan"], k["suppressed_candidates"], k["kept_files"]))
    if k["wide"]:
        o.append("⚠ 走査した文書をすべて覆う keep が %d 本（全部を黙らせていないか見直す）" % k["wide"])
    o.append("")
    for cat in ORDER:
        rows = [c for c in cands if c["category"] == cat]
        if not rows:
            continue
        sev = CATS[cat][0]
        o.append("%s %s %d 件%s — 推奨: %s" % ("❗" if sev == "block" else "⚠", cat, len(rows),
                                               "" if sev == "block" else "（警告・exit に効かない）", CATS[cat][2]))
        for c in rows[:LIST_CAP]:
            ln = ":" + ",".join(str(x) for x in c["lines"][:10]) if c.get("lines") else ""
            o.append("   - %s%s — %s" % (c["path"], ln, c["evidence"]))
        if len(rows) > LIST_CAP:
            o.append("   …ほか %d 件（全件は --json）" % (len(rows) - LIST_CAP))
    if not cands:
        o.append("候補 0 件（走査 %d 件中）" % res["docs_scanned"])
    o.append("")
    c = res["counts"]
    detail = " / ".join("%s %d" % (x, c[x]) for x in BLOCK)
    if check:
        o.append("判定（--check）: %s（%s）" % ("❌ 違反 %d 件" % res["violations"] if res["violations"] else "✅ 違反 0 件",
                                             detail))
    else:
        o.append("（報告のみ・--check で判定）未振り分け %d 件（%s）" % (res["violations"], detail))
    return "\n".join(o)


def main(argv=None):
    ap = argparse.ArgumentParser(description="古い・不要・誤った文書の候補を洗い出す")
    ap.add_argument("--root")
    ap.add_argument("--ledger")
    ap.add_argument("--today")
    ap.add_argument("--json", action="store_true")
    ap.add_argument("--check", action="store_true")
    ap.add_argument("--self-test", action="store_true")
    a = ap.parse_args(argv)
    if a.self_test:
        return self_test()
    try:
        root, _how = resolve_root(a.root)
        if not os.path.isdir(root):
            raise UsageError("root がディレクトリでない: %s" % root)
        today = parse_date(a.today, "--today") if a.today else datetime.date.today()
        lp = os.path.abspath(a.ledger) if a.ledger else os.path.join(root, DEFAULT_LEDGER)
        cfg, used = load_ledger(lp, bool(a.ledger), today)
        res, cands = sweep(root, cfg, used, today)
    except UsageError as e:
        if a.json:
            print(json.dumps({"error": str(e)}, ensure_ascii=False))
        else:
            print("❗ 入力の誤り: %s" % e, file=sys.stderr)
        return 2
    rc = 2 if not res["docs_scanned"] else (1 if a.check and res["violations"] else 0)
    if a.json:
        res["candidates"] = cands
        res["check"] = {"enabled": a.check, "exit": rc}
        print(json.dumps(res, ensure_ascii=False, indent=2))
    else:
        print(render(res, cands, a.check))
    return rc


# ─── self-test（hermetic: tempfile に git リポを作り、終われば消す）──────────────

def self_test():
    me = os.path.abspath(__file__)
    example = os.path.join(os.path.dirname(os.path.dirname(me)), "freshness.example.json")
    cases, skipped = [], []
    tmp = tempfile.mkdtemp(prefix="freshness-st-")
    mail = "st" + chr(64) + "example.invalid"
    env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_") and k != "PH_TARGET_ROOT"}
    env.update({"HOME": tmp, "GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_SYSTEM": os.devnull,
                "GIT_CONFIG_NOSYSTEM": "1", "GIT_AUTHOR_NAME": "st", "GIT_COMMITTER_NAME": "st",
                "GIT_AUTHOR_EMAIL": mail, "GIT_COMMITTER_EMAIL": mail})

    def check(name, cond):
        cases.append((name, bool(cond)))

    def w(base, rel, body):
        p = os.path.join(base, rel)
        os.makedirs(os.path.dirname(p), exist_ok=True)
        with open(p, "wb" if isinstance(body, bytes) else "w", **({} if isinstance(body, bytes) else
                                                                   {"encoding": "utf-8"})) as f:
            f.write(body)

    def git(cwd, *args, date=None):
        e = dict(env)
        if date:
            e["GIT_AUTHOR_DATE"] = e["GIT_COMMITTER_DATE"] = date
        subprocess.run(["git"] + list(args), cwd=cwd, env=e, check=True, capture_output=True)

    def run(args, cwd=None, extra_env=None):
        e = dict(env)
        e.update(extra_env or {})
        r = subprocess.run([sys.executable, me] + args, cwd=cwd or tmp, env=e, capture_output=True, text=True)
        return r.returncode, r.stdout + r.stderr

    def runj(args, **kw):
        rc, o = run(args + ["--json"], **kw)
        try:
            return rc, json.loads(o[o.index("{"):])
        except ValueError:
            return rc, {}

    def cats(j, cat):
        return sorted(c["path"] for c in j.get("candidates", []) if c["category"] == cat)

    have_git = shutil.which("git") is not None
    try:
        a = os.path.join(tmp, "repo")
        ledger = {"_comment": "orphan.md はここで名前が出ても参照に数えない",
                  "retired_terms": [{"pattern": "\\bold-tool\\b", "why": "退役した道具"}]}
        w(a, ".freshness.json", json.dumps(ledger, ensure_ascii=False))
        w(a, "README.md", "- docs/guide.md\n- docs/golden.md\n- docs/status.md\n- docs/marker-only.md\n"
                          "- docs/ancient-note.md\n")
        w(a, "docs/guide.md", "# guide\nold-tool で動かす\n")
        w(a, "docs/golden.md", "golden\n")
        w(a, "docs/status.md", "Last updated: 2026-01-10\n")
        w(a, "docs/marker-only.md", "最終確認: 未定\n")
        w(a, "docs/HANDOFF.md", "引き継ぎ\n")
        w(a, "docs/plan-v2.md", "版つきの写し\n")
        w(a, "docs/orphan.md", "誰も指さない\n")
        w(a, "archive/legacy.md", "old-tool の昔話\n")
        w(a, "docs/ancient-note.md", "とても古い\n")
        if have_git:
            git(a, "init", "-q")
            git(a, "add", "docs/ancient-note.md")
            git(a, "commit", "-q", "-m", "old", date="2020-01-01T00:00:00+0000")
            git(a, "add", "-A")
            git(a, "commit", "-q", "-m", "rest", date="2026-05-30T00:00:00+0000")
        w(a, "docs/scratch.md", "未 commit の途中メモ\n")
        T = ["--root", a, "--today", "2026-06-01"]

        rc, j = runj(T + ["--check"])
        check("block: wip_name / retired_term があれば --check は exit 1", rc == 1)
        check("wip_name: handoff・-vN.・scratch に当たり、golden（old を含む語）は当たらない",
              cats(j, "wip_name") == ["docs/HANDOFF.md", "docs/plan-v2.md", "docs/scratch.md"])
        rt = [c for c in j.get("candidates", []) if c["category"] == "retired_term"]
        check("retired_term: 行番号つき・除外（archive）は見ない",
              [(c["path"], c["lines"]) for c in rt] == [("docs/guide.md", [2])])
        check("stale_state: 本文の日付が 30 日超・日付の無い印は不明に数える",
              cats(j, "stale_state") == ["docs/status.md"] and j.get("state_marker", {}).get("unknown") == 1)
        check("unreferenced: 誰も指さない文書を出す・README は除外・台帳の名前は参照に数えない",
              "docs/orphan.md" in cats(j, "unreferenced") and "README.md" not in cats(j, "unreferenced")
              and "docs/guide.md" not in cats(j, "unreferenced"))
        check("分母つき: 走査 10 件（除外 1 件）", j.get("docs_scanned") == 10 and j.get("docs_excluded") == 1)
        if have_git:
            check("stale: 最終 commit が 90 日超・未 commit は日付不明（理由つき）",
                  cats(j, "stale") == ["docs/ancient-note.md"] and j["git_date"]["unknown"] == 1
                  and "未 commit" in (j["git_date"]["unknown_reason"] or ""))
        rc, o = run(T)
        check("--check なしは報告だけ（exit 0）・分母を文で出す", rc == 0 and "走査した文書 10 件中" in o)

        # 代替手順: 捨てる（削除）/ 保管（archive へ）/ 直す（書き直す）/ 残す（keep に理由と期限）
        os.remove(os.path.join(a, "docs/HANDOFF.md"))
        os.makedirs(os.path.join(a, "archive"), exist_ok=True)
        os.rename(os.path.join(a, "docs/scratch.md"), os.path.join(a, "archive/scratch.md"))
        w(a, "docs/guide.md", "# guide\nnew-tool で動かす\n")
        ledger["keep"] = [{"path": "docs/plan-v2.md", "reason": "比較のため次の版が出るまで残す",
                           "until": "2026-12-31"}]
        w(a, ".freshness.json", json.dumps(ledger, ensure_ascii=False))
        rc, j = runj(T + ["--check"])
        check("pass: 振り分け後（削除・保管・書き直し・keep）は exit 0", rc == 0 and j.get("violations") == 0)
        check("keep: 期限内は候補から外し件数だけ出す",
              j.get("keep", {}).get("suppressed_candidates", 0) >= 1 and "docs/plan-v2.md" not in cats(j, "wip_name"))
        check("warn: stale_state / unreferenced は残っても exit に効かない",
              rc == 0 and cats(j, "stale_state") == ["docs/status.md"] and "docs/orphan.md" in cats(j, "unreferenced"))
        rc, j = runj(["--root", a, "--today", "2027-01-15", "--check"])
        check("block: keep の期限切れは exit 1・盾にならず元の候補も戻る",
              rc == 1 and cats(j, "keep_expired") == ["docs/plan-v2.md"] and "docs/plan-v2.md" in cats(j, "wip_name"))

        if have_git:
            rc, j = runj(["--root", os.path.join(a, "docs"), "--today", "2026-06-01"])
            check("サブディレクトリを root にしても git の日付を取れる", cats(j, "stale") == ["ancient-note.md"])
            sh = os.path.join(tmp, "shallow")
            git(a, "add", "-A")
            git(a, "commit", "-q", "-m", "triage", date="2026-06-01T00:00:00+0000")
            git(tmp, "clone", "-q", "--depth", "1", "file://" + a, sh)
            rc, j = runj(["--root", sh, "--today", "2026-06-01"])
            check("浅い clone: 最終 commit 日は不明・stale にしない",
                  rc == 0 and cats(j, "stale") == [] and "浅い" in (j.get("git_date", {}).get("unknown_reason") or ""))
            rc, j = runj(["--today", "2026-06-01"], cwd=tmp, extra_env={"PH_TARGET_ROOT": a})
            check("root の解決: 引数が無ければ PH_TARGET_ROOT", os.path.realpath(j.get("root", "")) == os.path.realpath(a))

            # git が引用符で囲む名前（" やタブ）も履歴の日付と一致させる
            q = os.path.join(tmp, "qrepo")
            w(q, 'q"uote.md', "x\n")
            w(q, "tab\there.md", "x\n")
            w(q, "README.md", 'q"uote.md tab\there.md\n')
            git(q, "init", "-q")
            git(q, "add", "-A")
            git(q, "commit", "-q", "-m", "old", date="2020-01-01T00:00:00+0000")
            rc, j = runj(["--root", q, "--today", "2026-06-01"])
            check("git: \" やタブを含む名前も最終 commit 日を取れる（不明 0）",
                  j.get("git_date", {}).get("unknown") == 0 and len(cats(j, "stale")) == 3)
            # gitignore された場所を root にしても「対象なし」と言わない
            ig = os.path.join(tmp, "igrepo")
            w(ig, ".gitignore", "build/\n")
            w(ig, "build/docs/a.md", "a\n")
            git(ig, "init", "-q")
            rc, j = runj(["--root", os.path.join(ig, "build/docs"), "--check"])
            check("ignore された場所: walk に戻して走査する（走査 0 件にしない）",
                  rc == 0 and j.get("docs_scanned") == 1 and j.get("enum", "").startswith("walk"))
        else:
            skipped.append("git が無い — stale・浅い clone・サブディレクトリ・引用符つきの名前・ignore の検査は ❓（未計測）")

        nog = os.path.join(tmp, "nogit")
        w(nog, "a.md", "a\n")
        w(nog, "b.md", "a.md\n")
        rc, j = runj(["--root", nog, "--today", "2026-06-01", "--check"])
        check("git の外: 日付は不明・stale 0・exit 0",
              rc == 0 and j.get("git_date", {}).get("unknown") == 2 and cats(j, "stale") == [])

        # 測れない文書: 大きすぎる・UTF-8 でない → --check は exit 1（不明を合格にしない）
        e = os.path.join(tmp, "edge")
        big = b"claude-2\n" + b"a" * (READ_CAP + 1)
        w(e, "README.md", "big.md sjis.md\n")
        w(e, "big.md", big)
        w(e, "sjis.md", "最終更新: 2026-01-10\nclaude-2\n".encode("cp932"))
        eled = {"retired_terms": [{"pattern": "claude-2", "why": "old"}]}
        w(e, ".freshness.json", json.dumps(eled))
        E = ["--root", e, "--today", "2026-06-01", "--check"]
        rc, j = runj(E)
        check("block: 大きすぎる・UTF-8 でない文書は unreadable で exit 1（✅ にしない）",
              rc == 1 and cats(j, "unreadable") == ["big.md", "sjis.md"] and j.get("violations") == 2)
        rc, o = run(E)
        check("判定行も ❌（測っていない文書を ✅ 違反 0 件と書かない）", rc == 1 and "✅" not in o and "unreadable 2" in o)
        # 代替手順: UTF-8 に直す（直すと中身の検査が効く）・測らないと決めたものは exclude_globs へ
        w(e, "sjis.md", "最終更新: 2026-01-10\n")
        eled["exclude_globs"] = ["big.md"]
        w(e, ".freshness.json", json.dumps(eled))
        rc, j = runj(E)
        check("pass: UTF-8 に直す + exclude_globs で exit 0・直した文書の日付が見える",
              rc == 0 and cats(j, "unreadable") == [] and cats(j, "stale_state") == ["sjis.md"])
        os.remove(os.path.join(e, "big.md"))

        # wip_name は語の頭から当てる（camelCase・複数形・数字つき・^ つき）
        wn = os.path.join(tmp, "wipnames")
        for n in ["SessionHandoff.md", "handoffs.md", "wip2.md", "tmpnotes.md", "golden.md", "template.md"]:
            w(wn, "docs/" + n, "x\n")
        w(wn, ".freshness.json", json.dumps({"wip_name_patterns": ["handoff", "wip", "^tmp", "old"]}))
        rc, j = runj(["--root", wn, "--check"])
        check("wip_name: SessionHandoff・handoffs・wip2・^tmp→tmpnotes に当たり、golden・template は当たらない",
              rc == 1 and cats(j, "wip_name") == ["docs/SessionHandoff.md", "docs/handoffs.md",
                                                  "docs/tmpnotes.md", "docs/wip2.md"])

        # 本文の日付: 印の直後の日付を採る・未来の日付は書き損じとして出す・和暦表記も読む
        md = os.path.join(tmp, "markers")
        w(md, "README.md", "same.md future.md jp.md\n")
        w(md, "same.md", "最終更新: 2026-01-10（次回見直し 2026-12-31）\n")
        w(md, "future.md", "Last updated: 2062-01-10\n")
        w(md, "jp.md", "最終更新: 2026年01月10日\n")
        rc, j = runj(["--root", md, "--today", "2026-11-09"])
        ss = {c["path"]: c for c in j.get("candidates", []) if c["category"] == "stale_state"}
        check("stale_state: 同じ行の後ろの先の日付は採らない・和暦も読む",
              ss.get("same.md", {}).get("days") == 303 and ss.get("jp.md", {}).get("days") == 303)
        check("stale_state: 基準日より先の日付は書き損じとして出し、日付つきに数えない",
              "future" in ss.get("future.md", {}) and j.get("state_marker", {}).get("future") == 1
              and j.get("state_marker", {}).get("dated") == 2)

        # 参照の分母: 読んだファイルだけ数える・大きい索引も読む・URL エンコードの参照も数える
        rf = os.path.join(tmp, "refs")
        w(rf, "docs/linked.md", "x\n")
        w(rf, "docs/my notes.md", "x\n")
        w(rf, "README.md", "[n](docs/my%20notes.md)\n")
        w(rf, "big-index.txt", b"linked.md\n" + b"a" * (3 * 1024 * 1024))
        w(rf, "img.png", bytes(range(256)) * 4)
        w(rf, "huge.txt", b"a" * (READ_CAP + 1))
        rc, j = runj(["--root", rf])
        check("unreferenced: 3MB の索引の参照を数える・URL エンコードの参照も数える",
              cats(j, "unreferenced") == [])
        check("参照の分母: 読めないファイル（バイナリ・大きすぎる）は数えず、外した件数を出す",
              j.get("text_files_referencing") == 4 and sum(j.get("ref_skipped", {}).values()) == 2)

        # root の外を指すリンクは列挙しない
        if hasattr(os, "symlink"):
            ln = os.path.join(tmp, "links")
            w(tmp, "outside/far.md", "x\n")
            w(ln, "a.md", "x\n")
            os.symlink(os.path.join(tmp, "outside/far.md"), os.path.join(ln, "far.md"))
            rc, j = runj(["--root", ln])
            check("root の外を指すリンクは列挙から外し件数を出す",
                  j.get("docs_scanned") == 1 and j.get("outside_links_skipped") == 1)

        # 同梱のひな形がそのまま読める（keep で現行の引き継ぎ 1 本を残し、fixtures は除外）
        ex = os.path.join(tmp, "exrepo")
        w(ex, "README.md", "docs/HANDOFF.md\n")
        w(ex, "docs/HANDOFF.md", "現行の引き継ぎ\n")
        w(ex, "tests/fixtures/handoff/HANDOFF.md", "fixture\n")
        rc, j = runj(["--root", ex, "--ledger", example, "--today", "2026-11-09", "--check"])
        check("ひな形 freshness.example.json が読め、keep と fixtures の除外で exit 0",
              rc == 0 and j.get("keep", {}).get("suppressed_candidates") == 1 and j.get("docs_excluded") == 1)

        empty = os.path.join(tmp, "empty")
        os.makedirs(empty)
        w(empty, "x.txt", "no docs\n")
        rc, o = run(["--root", empty, "--check"])
        check("走査 0 件は exit 2（対象なしを合格にしない）", rc == 2 and "走査 0 件" in o)
        rc, j = runj(["--root", empty, "--check"])
        check("走査 0 件の --json も counts / violations を持つ",
              rc == 2 and j.get("violations") == 0 and "wip_name" in j.get("counts", {}))
        bad = os.path.join(tmp, "bad")
        w(bad, "a.md", "a\n")
        for name, body in [("壊れた JSON", "{"), ("未知のキー", '{"max_age_day": 10}'),
                           ("bool の日数", '{"max_age_days": true}'),
                           ("期限の無い keep", '{"keep": [{"path": "a.md", "reason": "r"}]}'),
                           ("遠すぎる期限の keep", '{"keep": [{"path": "**", "reason": "r", "until": "9999-12-31"}]}'),
                           ("理由の無い retired_term", '{"retired_terms": [{"pattern": "x"}]}'),
                           ("壊れた正規表現", '{"retired_terms": [{"pattern": "(", "why": "w"}]}')]:
            w(bad, ".freshness.json", body)
            rc, _ = run(["--root", bad, "--today", "2026-06-01"])
            check("入力の誤り（%s）は exit 2" % name, rc == 2)
        os.remove(os.path.join(bad, ".freshness.json"))
        os.makedirs(os.path.join(bad, ".freshness.json"))
        rc, _ = run(["--root", bad])
        check("入力の誤り（台帳がディレクトリ）は exit 2（既定値で黙って走らない）", rc == 2)
        rc, _ = run(["--root", nog, "--ledger", os.path.join(tmp, "missing.json")])
        check("明示した --ledger が無ければ exit 2（既定値に黙って戻さない）", rc == 2)
        rc, _ = run(["--root", nog, "--today", "2026-13-01"])
        check("--today が日付でなければ exit 2", rc == 2)
    finally:
        shutil.rmtree(tmp, ignore_errors=True)

    for name, ok in cases:
        print("  %s %s" % ("✅" if ok else "❌", name))
    for s in skipped:
        print("  ❓ %s" % s)
    passed = sum(1 for _, ok in cases if ok)
    print("%s freshness-sweep self-test: %d/%d passed%s" % (
        "✅" if passed == len(cases) else "❌", passed, len(cases), "（❓ %d 件未計測）" % len(skipped) if skipped else ""))
    return 0 if passed == len(cases) and cases else 1


if __name__ == "__main__":
    sys.exit(main())
