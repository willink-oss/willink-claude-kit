#!/usr/bin/env python3
"""council-run.py — 異種モデル協議（model-council）の 1 ラウンドを、設定した lane 群へ投げて集める。

なぜ在るか:
  単一モデルの結論は収束バイアスを持つ。系統の違うモデル（CLI の外部モデル・手元の Ollama）に
  同じブリーフを独立に読ませ、合意と相違を明文化する（統合は親が行い、判定は人が行う）。
  手で `codex exec …` / `grok -p …` / `agy …` / curl を叩くと、①失敗（利用枠の上限・タイムアウト）が
  黙って抜け、「3 体に聞いた」が実は 1 体だった、が起きる。②顧客名入りのブリーフを外部へ送る事故を
  止める口が無い。この 2 点を機械で持つ。

データの扱い（方針 a・上書きの口は無い）:
  送る前に、ブリーフ（Round 2 はダイジェストと設問を足した全文）を secrecy-check の `scan_text` /
  `corpus_pattern` で検査する（型と固有名の語彙をここに複製しない）。1 件でも当たれば
  **外部 lane（external: true・または loopback 以外の Ollama）は実行せず** `blocked` として記録する。
  印字するのは種別と件数だけで、当たった文字列は出さない。loopback の Ollama lane は走る。
  代替手順: ブリーフを伏せ字（例: 「顧客 A」「¥[金額]」）に書き換えて再実行する → 外部 lane も走る。
  SECRECY_CORPUS（固有名の語彙）が未設定なら固有名の検査は ❓（未計測）と明記し、型の検査が
  clean のときだけ外部へ送る。検査器そのものが見つからなければ外部 lane は全部止める（fail-closed）。

検査器の在処（上から順に最初に見つかったもの）:
  --secrecy-module PATH / 環境変数 COUNCIL_SECRECY_MODULE / このファイルから上へ辿った
  `scripts/secrecy-check.py`。明示したパスが読めなければ exit 2。

lane の設定（--lanes・JSON）: 例は同じ skill の lanes.example.json。
  {"lanes": [
    {"id": "codex", "kind": "cli", "argv": ["codex", "exec", "-s", "read-only", "-"],
     "prompt_via": "stdin", "external": true, "timeout": 900},
    {"id": "agy", "kind": "cli", "argv": ["agy", "--mode", "plan", "-p={prompt}"],
     "prompt_via": "arg", "external": true, "timeout": 900},
    {"id": "gemma4", "kind": "ollama", "base_url": "http://127.0.0.1:11434", "model": "gemma4:26b",
     "external": false, "timeout": 1500, "max_tokens": 3500}]}
  ホスト名・ユーザのホームは設定と環境変数から渡す（このファイルは持たない）。

出力（--out DIR・既に run.json が在る DIR は使わない＝前の記録を上書きしない）:
  <lane>.md 回答 / <lane>.err stderr・失敗の詳細 / <lane>.json Ollama の生応答（.generate.json は再試行分）
  run.json  {round, lanes_total, attempted, ok, failed[{lane,reason}], blocked[{lane,reason}], secrecy, …}

exit: 0 = 成功 lane 数 ≥ --min-ok（既定 2）/ 1 = 未満 / 2 = 使い方・設定の誤り
--probe: 各 lane が使えそうかを実測して表にする（PATH・endpoint・model の有無。認証と利用枠は
  実行するまで測れないので ❓）。exit 0 = 使えそうな lane ≥ --min-ok / 1 = 未満 / 2 = 設定の誤り。

usage:
  council-run.py --lanes lanes.json --brief brief.md --out out/r1 [--only a,b] [--min-ok 2]
  council-run.py --lanes lanes.json --brief brief.md --round 2 --digest digest.md --out out/r2
  council-run.py --lanes lanes.json --probe [--json]
  council-run.py --self-test
"""

import argparse
import concurrent.futures
import datetime
import errno
import fcntl
import hashlib
import importlib.util
import json
import os
import re
import shutil
import signal
import subprocess
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.parse
import urllib.request

ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$")
LOOPBACK = ("127.0.0.1", "::1", "localhost")
# 利用枠・容量の上限。**失敗の理由として必ず記録する**（黙って 1 体減らさない）。
CAPACITY_RE = re.compile(
    r"usage limit|rate limit|rate-limit|capacity|quota|too many requests|try again (?:at|in)|\b429\b|"
    r"上限|しばらくしてから", re.I)
PROMPT_TOKEN = "{prompt}"
R2_QUESTIONS = """## Round 2 の設問（全員共通）

あなたは参加者「{lane}」です。上のダイジェストは Round 1 の各参加者の見解（発言者名つき）で、
あなた自身の Round 1 の見解も含まれます。次の 4 点に、この順で答えてください。

① 自説の更新: 他者の見解を読んで、自分の見解のどこを変える／変えないか（理由つき）
② 支持: 最も支持する他者の提案（発言者名）とその理由
③ 反対: 明確に反対する点（発言者名）とその根拠
④ 未決点: 全員に残る未決点（実測で決めるべきこと）

制約: 与えた材料と一般知識だけを使う。不確かなことは「要確認」と明記する。事実を捏造しない。
収束は目的ではない。相違が残るならそのまま書く。
"""


class ConfigError(Exception):
    """使い方・設定の誤り（exit 2）。"""


# ─── 設定 ───────────────────────────────────────────────────────────────
def _host_of(url):
    return (urllib.parse.urlparse(url).hostname or "").lower()


def is_loopback(url):
    return _host_of(url) in LOOPBACK


def load_lanes(path):
    try:
        with open(path, encoding="utf-8") as fh:
            d = json.load(fh)
    except OSError as e:
        raise ConfigError("lane 設定を読めない: %s (%s)" % (path, e.strerror))
    except ValueError as e:
        raise ConfigError("lane 設定が JSON でない: %s (%s)" % (path, e))
    lanes = d.get("lanes") if isinstance(d, dict) else None
    if not isinstance(lanes, list) or not lanes:
        raise ConfigError("lane 設定に lanes（1 本以上の配列）が無い: %s" % path)
    seen = set()
    out = []
    for i, ln in enumerate(lanes):
        where = "lanes[%d]" % i
        if not isinstance(ln, dict):
            raise ConfigError("%s がオブジェクトでない" % where)
        lid = ln.get("id")
        if not isinstance(lid, str) or not ID_RE.match(lid):
            raise ConfigError("%s の id が不正（英数と . _ - の 64 字まで）: %r" % (where, lid))
        if lid in seen:
            raise ConfigError("lane id が重複: %s" % lid)
        seen.add(lid)
        where = "lane %s" % lid
        if not isinstance(ln.get("external"), bool):
            # 既定を置かない: 書き忘れた lane を「手元」と読むと、顧客名入りのブリーフが外へ出る
            raise ConfigError("%s に external（true / false）が無い — 既定は置かない" % where)
        t = ln.get("timeout")
        if isinstance(t, bool) or not isinstance(t, (int, float)) or t <= 0:
            raise ConfigError("%s の timeout（秒・正の数）が無い" % where)
        kind = ln.get("kind")
        lane = {"id": lid, "kind": kind, "external": ln["external"], "timeout": float(t)}
        b = ln.get("budget")
        if b is not None:
            mr = b.get("max_runs_per_day") if isinstance(b, dict) else None
            if isinstance(mr, bool) or not isinstance(mr, int) or mr < 1:
                raise ConfigError("%s の budget.max_runs_per_day（1 以上の整数）が不正: %r" % (where, b))
            lane["max_runs_per_day"] = mr
        if kind == "cli":
            argv = ln.get("argv")
            if not isinstance(argv, list) or not argv or not all(isinstance(a, str) and a for a in argv):
                raise ConfigError("%s の argv（空でない文字列の配列）が無い" % where)
            via = ln.get("prompt_via")
            n_tok = sum(a.count(PROMPT_TOKEN) for a in argv)
            if via == "stdin":
                if n_tok:
                    raise ConfigError("%s は prompt_via=stdin なのに argv に %s がある" % (where, PROMPT_TOKEN))
            elif via == "arg":
                if n_tok != 1:
                    raise ConfigError("%s は prompt_via=arg — argv に %s をちょうど 1 つ置く（今 %d）"
                                      % (where, PROMPT_TOKEN, n_tok))
            else:
                raise ConfigError("%s の prompt_via は stdin か arg: %r" % (where, via))
            lane.update(argv=argv, prompt_via=via)
        elif kind == "ollama":
            base = ln.get("base_url")
            model = ln.get("model")
            if not isinstance(base, str) or not re.match(r"^https?://", base):
                raise ConfigError("%s の base_url（http(s)://…）が無い" % where)
            if not isinstance(model, str) or not model:
                raise ConfigError("%s の model が無い" % where)
            mt = ln.get("max_tokens", 3500)
            if isinstance(mt, bool) or not isinstance(mt, int) or mt <= 0:
                raise ConfigError("%s の max_tokens が正の整数でない" % where)
            lane.update(base_url=base.rstrip("/"), model=model, max_tokens=mt,
                        temperature=float(ln.get("temperature", 0.7)))
            # loopback でない Ollama は、設定が何と言おうと外部として扱う（送り先が手元でない）
            if not is_loopback(base):
                lane["external"] = True
                lane["external_note"] = "loopback でない base_url なので外部として扱う"
        else:
            raise ConfigError("%s の kind は cli か ollama: %r" % (where, kind))
        out.append(lane)
    return out


# ─── 秘匿の検査（secrecy-check を再利用する・語彙を複製しない）────────────────────
def find_secrecy_module(explicit=None, env=None):
    """(path, how)。見つからなければ (None, None)。明示パスが無ければ ConfigError。"""
    env = os.environ if env is None else env
    for how, p in (("--secrecy-module", explicit), ("COUNCIL_SECRECY_MODULE", env.get("COUNCIL_SECRECY_MODULE"))):
        if p:
            if not os.path.isfile(p):
                raise ConfigError("%s に指定した検査器が無い: %s" % (how, p))
            return os.path.abspath(p), how
    d = os.path.dirname(os.path.abspath(__file__))
    while True:
        cand = os.path.join(d, "scripts", "secrecy-check.py")
        if os.path.isfile(cand):
            return cand, "上へ辿って発見"
        parent = os.path.dirname(d)
        if parent == d:
            return None, None
        d = parent


def load_secrecy(path):
    spec = importlib.util.spec_from_file_location("_council_secrecy", path)
    if spec is None or spec.loader is None:
        raise ConfigError("検査器を読み込めない: %s" % path)
    mod = importlib.util.module_from_spec(spec)
    try:
        spec.loader.exec_module(mod)
    except Exception as e:  # 読めない検査器で「違反 0」と読まない
        raise ConfigError("検査器の読み込みに失敗: %s (%s)" % (path, e))
    for fn in ("scan_text", "corpus_pattern"):
        if not callable(getattr(mod, fn, None)):
            raise ConfigError("検査器に %s が無い: %s" % (fn, path))
    return mod


def scan(mod, text, env=None):
    """種別ごとの件数だけを返す（当たった文字列は持ち出さない）。"""
    corpus = mod.corpus_pattern(os.environ if env is None else env)
    kinds = {}
    for f in mod.scan_text("<council-prompt>", text, corpus):
        kinds[f["kind"]] = kinds.get(f["kind"], 0) + 1
    n_types = len(getattr(mod, "PATTERNS", []) or [])
    return {"hits": sum(kinds.values()), "kinds": kinds,
            "corpus": "measured" if corpus is not None else "unmeasured",
            "type_patterns": n_types if n_types else None}


def fmt_kinds(kinds):
    return " / ".join("%s %d" % (k, kinds[k]) for k in sorted(kinds))


# ─── 実行 ───────────────────────────────────────────────────────────────
def strip_think(s):
    s = re.sub(r"<think>.*?</think>", "", s, flags=re.S)
    if "</think>" in s:              # 開きタグを出さない個体
        s = s.rsplit("</think>", 1)[1]
    if "<think>" in s:               # 閉じずに尽きた思考は回答ではない
        s = s.split("<think>", 1)[0]
    return s.strip()


def _write(path, text):
    with open(path, "w", encoding="utf-8") as fh:
        fh.write(text)


def _capacity_line(text, prompt=""):
    """上限の告知の行を返す。**送ったブリーフの写しの行は見ない**（2026-10-06 実測: codex は stderr にブリーフを
    そのまま出し、ブリーフの「週 15 時間が上限」が先に当たって、理由の欄にブリーフの 1 行が入った。
    別の理由で落ちた lane を capacity と誤って分類する穴でもある）。ERROR / Error を含む行を先に採る。"""
    echo = {ln.strip() for ln in (prompt or "").splitlines() if ln.strip()}
    hits = [ln.strip() for ln in text.splitlines()
            if ln.strip() and ln.strip() not in echo and CAPACITY_RE.search(ln)]
    if not hits:
        return None
    strong = [h for h in hits if re.search(r"\berror\b", h, re.I)]
    return (strong or hits)[0][:200]


def run_cli(lane, prompt, out):
    lid = lane["id"]
    argv = [a.replace(PROMPT_TOKEN, prompt) for a in lane["argv"]]
    if os.sep not in argv[0] and shutil.which(argv[0]) is None:
        _write(os.path.join(out, lid + ".err"), "%s が PATH に無い\n" % argv[0])
        return False, "absent: %s が PATH に無い" % argv[0], {}
    try:
        p = subprocess.Popen(argv, stdin=subprocess.PIPE if lane["prompt_via"] == "stdin" else subprocess.DEVNULL,
                             stdout=subprocess.PIPE, stderr=subprocess.PIPE, start_new_session=True)
    except OSError as e:
        _write(os.path.join(out, lid + ".err"), "起動できない: %s\n" % e)
        return False, "起動できない: %s" % (e.strerror or e), {}
    timed_out = False
    try:
        so, se = p.communicate(input=prompt.encode("utf-8") if lane["prompt_via"] == "stdin" else None,
                               timeout=lane["timeout"])
    except subprocess.TimeoutExpired:
        timed_out = True
        try:
            os.killpg(p.pid, signal.SIGKILL)   # 孫プロセス（node 等）ごと止める
        except OSError:
            p.kill()
        so, se = p.communicate()
    so_t = so.decode("utf-8", "replace")
    se_t = se.decode("utf-8", "replace")
    _write(os.path.join(out, lid + ".err"), se_t)
    meta = {"exit": None if timed_out else p.returncode, "stdout_bytes": len(so)}
    if timed_out:
        if so_t.strip():
            _write(os.path.join(out, lid + ".partial.md"), so_t)
        return False, "timeout (%gs)" % lane["timeout"], meta
    cap = _capacity_line(se_t + "\n" + so_t, prompt)
    if p.returncode != 0:
        if so_t.strip():
            _write(os.path.join(out, lid + ".stdout.txt"), so_t)
        if cap:
            return False, "capacity: %s" % cap, meta
        last = [x for x in se_t.splitlines() if x.strip()]
        return False, "exit %d: %s" % (p.returncode, (last[-1].strip()[:200] if last else "stderr 空")), meta
    body = so_t.strip()
    if not body:
        return False, "empty output (exit 0)", meta
    if len(body) < 400 and _capacity_line(body, prompt):
        # 上限の告知を stdout に出して exit 0 で終わる CLI がある。回答として数えない
        _write(os.path.join(out, lid + ".stdout.txt"), so_t)
        return False, "capacity: %s" % _capacity_line(body, prompt), meta
    _write(os.path.join(out, lid + ".md"), body + "\n")
    return True, None, meta


class LocalLock(object):
    """GPU を共有する lane を直列化する（並列推論は品質が黙って落ちる）。fcntl.flock は macOS と Linux の両方にある。"""

    def __init__(self, path, wait):
        self.path, self.wait, self.fh = path, wait, None

    def __enter__(self):
        self.fh = open(self.path, "a+")
        deadline = time.time() + self.wait
        while True:
            try:
                fcntl.flock(self.fh.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
                return self
            except OSError as e:
                if e.errno not in (errno.EAGAIN, errno.EACCES, errno.EWOULDBLOCK):
                    raise
            if time.time() >= deadline:
                self.fh.close()
                self.fh = None
                raise TimeoutError("lock wait timeout (%gs): %s" % (self.wait, self.path))
            time.sleep(0.2)

    def __exit__(self, *a):
        if self.fh is not None:
            fcntl.flock(self.fh.fileno(), fcntl.LOCK_UN)
            self.fh.close()


def _opener(url):
    # loopback へはプロキシを通さない（環境の http_proxy に手元の推論を流さない）
    return urllib.request.build_opener(urllib.request.ProxyHandler({})) if is_loopback(url) \
        else urllib.request.build_opener()


def _post(url, payload, timeout):
    req = urllib.request.Request(url, data=json.dumps(payload).encode("utf-8"),
                                 headers={"Content-Type": "application/json"})
    with _opener(url).open(req, timeout=timeout) as r:
        return json.loads(r.read().decode("utf-8"))


def _http_reason(e):
    if isinstance(e, urllib.error.HTTPError):
        try:
            body = e.read().decode("utf-8", "replace").strip()
        except Exception:
            body = ""
        return "HTTP %d: %s" % (e.code, body[:160] or e.reason)
    if isinstance(e, urllib.error.URLError):
        r = e.reason
        if isinstance(r, (TimeoutError,)) or "timed out" in str(r):
            return "timeout"
        return "unreachable: %s" % r
    if isinstance(e, (TimeoutError,)) or "timed out" in str(e):
        return "timeout"
    if isinstance(e, ValueError):
        return "応答が JSON でない"
    return "%s: %s" % (type(e).__name__, e)


def run_ollama(lane, prompt, out, lock_path, lock_wait):
    lid, base, model = lane["id"], lane["base_url"], lane["model"]
    notes = []
    meta = {}
    try:
        with LocalLock(lock_path, lock_wait):
            try:
                d = _post(base + "/v1/chat/completions", {
                    "model": model, "messages": [{"role": "user", "content": prompt}],
                    "max_tokens": lane["max_tokens"], "temperature": lane["temperature"]}, lane["timeout"])
            except Exception as e:
                r = _http_reason(e)
                _write(os.path.join(out, lid + ".err"), r + "\n")
                return False, ("timeout (%gs)" % lane["timeout"]) if r == "timeout" else r, meta
            _write(os.path.join(out, lid + ".json"), json.dumps(d, ensure_ascii=False))
            try:
                ch = d["choices"][0]
                msg = ch.get("message") or {}
            except (KeyError, IndexError, TypeError):
                _write(os.path.join(out, lid + ".err"), "choices が無い応答\n")
                return False, "応答に choices が無い", meta
            meta["finish_reason"] = ch.get("finish_reason")
            content = strip_think(msg.get("content") or "")
            if not content and (msg.get("reasoning") or "").strip():
                content = strip_think(msg.get("reasoning"))
                notes.append("content が空 → message.reasoning を回答として採った")
                meta["salvaged"] = "reasoning"
            if not content:
                notes.append("content 空（finish=%s）→ /api/generate を think:false で再試行" % meta["finish_reason"])
                try:
                    d2 = _post(base + "/api/generate", {
                        "model": model, "prompt": prompt, "think": False, "stream": False,
                        "options": {"num_predict": lane["max_tokens"], "temperature": lane["temperature"]}},
                        lane["timeout"])
                except Exception as e:
                    r = _http_reason(e)
                    notes.append("再試行も失敗: " + r)
                    _write(os.path.join(out, lid + ".err"), "\n".join(notes) + "\n")
                    return False, "empty content; /api/generate 再試行も失敗（%s）" % r, meta
                _write(os.path.join(out, lid + ".generate.json"), json.dumps(d2, ensure_ascii=False))
                content = strip_think(d2.get("response") or "")
                meta["salvaged"] = "api/generate"
    except TimeoutError as e:
        _write(os.path.join(out, lid + ".err"), str(e) + "\n")
        return False, str(e), meta
    if meta.get("finish_reason") == "length":
        notes.append("finish_reason=length — 回答が尻切れの可能性（max_tokens を増やすか設問を減らす）")
        meta["truncated"] = True
    _write(os.path.join(out, lid + ".err"), "\n".join(notes) + ("\n" if notes else ""))
    if not content:
        return False, "empty after fallbacks (finish=%s)" % meta.get("finish_reason"), meta
    _write(os.path.join(out, lid + ".md"), content + "\n")
    return True, None, meta


# ─── probe ─────────────────────────────────────────────────────────────
def _get_json(url, timeout):
    with _opener(url).open(url, timeout=timeout) as r:
        return json.loads(r.read().decode("utf-8"))


# ─── 利用枠と予算（2026-10-06・各 lane の利用上限や予算に合わせて使うかを判断する）────────
# 上限で落ちた lane は、告知の時刻まで呼ばない（呼んでも落ちる・時間とトークンの無駄）。1 日の予算を超えた lane も呼ばない。
# どちらも skipped として理由つきで残す（黙って 1 体減らさない）。状態は端末ごと（リポに置かない）。
DEFAULT_COOLDOWN_MIN = 60
_MONTHS = {m: i + 1 for i, m in enumerate(("jan", "feb", "mar", "apr", "may", "jun",
                                           "jul", "aug", "sep", "oct", "nov", "dec"))}


def now_local():
    """現在時刻（tz つき）。self-test は COUNCIL_NOW（ISO）で固定する。"""
    v = os.environ.get("COUNCIL_NOW")
    if v:
        d = datetime.datetime.fromisoformat(v)
        return d if d.tzinfo else d.astimezone()
    return datetime.datetime.now().astimezone()


def _clock(h, mi, ampm):
    h = int(h)
    mi = int(mi or 0)
    ap = (ampm or "").lower()
    if ap == "pm" and h < 12:
        h += 12
    if ap == "am" and h == 12:
        h = 0
    return h, mi


def parse_retry_time(text, now):
    """純関数。上限の告知から「再開できる時刻」を読む。読めなければ None。
    try again at Oct 10th, 2026 6:26 AM / try again at 3:15 PM / try again in 2 hours / resets Oct 12 at 3pm"""
    t = text or ""
    m = re.search(r"(?:try again at|resets?(?: at)?)\s+([A-Za-z]{3})[a-z]*\.?\s+(\d{1,2})(?:st|nd|rd|th)?,?\s*(\d{4})?"
                  r"(?:,?\s*(?:at\s+)?(\d{1,2})(?::(\d{2}))?\s*([AaPp][Mm])?)?", t, re.I)
    if m and m.group(1).lower()[:3] in _MONTHS:
        mon = _MONTHS[m.group(1).lower()[:3]]
        year = int(m.group(3)) if m.group(3) else now.year
        h, mi = _clock(m.group(4) or 0, m.group(5), m.group(6))
        d = now.replace(year=year, month=mon, day=int(m.group(2)), hour=h, minute=mi, second=0, microsecond=0)
        if not m.group(3) and d < now - datetime.timedelta(days=180):
            d = d.replace(year=year + 1)
        return d
    m = re.search(r"try again at\s+(\d{1,2})(?::(\d{2}))?\s*([AaPp][Mm])?", t, re.I)
    if m:
        h, mi = _clock(m.group(1), m.group(2), m.group(3))
        d = now.replace(hour=h, minute=mi, second=0, microsecond=0)
        return d if d > now else d + datetime.timedelta(days=1)
    m = re.search(r"try again in\s+(\d+)\s*(second|sec|minute|min|hour|hr|day)s?", t, re.I)
    if m:
        n, u = int(m.group(1)), m.group(2).lower()
        sec = n * {"second": 1, "sec": 1, "minute": 60, "min": 60, "hour": 3600, "hr": 3600, "day": 86400}[u]
        return now + datetime.timedelta(seconds=sec)
    return None


def default_state_path():
    return os.environ.get("COUNCIL_STATE") or os.path.expanduser("~/.local/state/model-council/state.json")


def load_state(path):
    try:
        with open(path, encoding="utf-8") as fh:
            d = json.load(fh)
        return d if isinstance(d, dict) and isinstance(d.get("lanes"), dict) else {"lanes": {}}
    except (OSError, ValueError):
        return {"lanes": {}}


def save_state(path, st):
    os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
    tmp = path + ".tmp"
    _write(tmp, json.dumps(st, ensure_ascii=False, indent=2) + "\n")
    os.replace(tmp, path)


def lane_gate(lane, st, now):
    """呼ぶ前の判断。(呼ぶか, 理由)。理由は skipped に残す。"""
    ls = st["lanes"].get(lane["id"]) or {}
    cu = ls.get("cooldown_until")
    if cu:
        try:
            until = datetime.datetime.fromisoformat(cu)
        except ValueError:
            until = None
        if until is not None and until > now:
            return False, "skipped: 利用枠の上限で %s まで呼ばない（前回: %s）" % (
                until.strftime("%Y-%m-%d %H:%M"), (ls.get("cooldown_reason") or "")[:120])
    mr = lane.get("max_runs_per_day")
    if mr:
        used = (ls.get("runs") or {}).get(now.strftime("%Y-%m-%d"), 0)
        if used >= mr:
            return False, "skipped: 1 日の予算 %d/%d 回を使い切った（%s）" % (used, mr, now.strftime("%Y-%m-%d"))
    return True, None


def record_outcome(st, lane_id, ok, reason, now):
    ls = st["lanes"].setdefault(lane_id, {})
    day = now.strftime("%Y-%m-%d")
    runs = ls.setdefault("runs", {})
    runs[day] = runs.get(day, 0) + 1
    for k in sorted(runs)[:-14]:          # 2 週間より古い日は捨てる
        del runs[k]
    if ok:
        ls.pop("cooldown_until", None)
        ls.pop("cooldown_reason", None)
    elif reason and reason.startswith("capacity:"):
        until = parse_retry_time(reason, now)
        guessed = until is None
        until = until or now + datetime.timedelta(minutes=DEFAULT_COOLDOWN_MIN)
        ls["cooldown_until"] = until.isoformat(timespec="minutes")
        ls["cooldown_reason"] = reason[:200] + ("（時刻を読めない — %d 分待つ）" % DEFAULT_COOLDOWN_MIN if guessed else "")


def probe_lane(lane, timeout=3.0):
    """state: present / ready / absent / model-missing / unreachable / unknown。"""
    if lane["kind"] == "cli":
        exe = lane["argv"][0]
        path = exe if os.sep in exe else shutil.which(exe)
        if path and os.path.isfile(path) and os.access(path, os.X_OK):
            return {"state": "present", "mark": "✅", "detail": "実行体あり（認証・利用枠は ❓ — 実行するまで測れない）"}
        return {"state": "absent", "mark": "❌", "detail": "%s が PATH に無い" % exe}
    try:
        d = _get_json(lane["base_url"] + "/api/tags", timeout)
    except Exception as e:
        r = _http_reason(e)
        if r.startswith("unreachable") or r == "timeout":
            return {"state": "unreachable", "mark": "❌", "detail": "endpoint に届かない（%s）" % r}
        return {"state": "unknown", "mark": "❓", "detail": "endpoint の応答を読めない（%s）" % r}
    names = set()
    for m in (d.get("models") or []) if isinstance(d, dict) else []:
        for k in ("name", "model"):
            if isinstance(m.get(k), str):
                names.add(m[k])
    if not names and not (isinstance(d, dict) and isinstance(d.get("models"), list)):
        return {"state": "unknown", "mark": "❓", "detail": "/api/tags に models が無い"}
    want = lane["model"]
    if want in names or (":" not in want and want + ":latest" in names):
        return {"state": "ready", "mark": "✅", "detail": "endpoint 到達・model あり（%d 個中）" % len(names)}
    return {"state": "model-missing", "mark": "❌", "detail": "endpoint 到達・model が無い（%d 個中）" % len(names)}


def do_probe(lanes, min_ok, as_json, state_path=None):
    rows = []
    st = load_state(state_path or default_state_path())
    now = now_local()
    for ln in lanes:
        r = probe_lane(ln)
        go, why = lane_gate(ln, st, now)
        if not go and r["state"] in ("present", "ready"):
            r = {"state": "waiting", "mark": "⏸", "detail": why.replace("skipped: ", "")}
        r.update(lane=ln["id"], kind=ln["kind"], external=ln["external"],
                 target=" ".join(ln["argv"][:1]) if ln["kind"] == "cli" else ln["base_url"],
                 model=ln.get("model", "—"))
        rows.append(r)
    usable = sum(1 for r in rows if r["state"] in ("present", "ready"))
    unknown = sum(1 for r in rows if r["state"] == "unknown")
    waiting = sum(1 for r in rows if r["state"] == "waiting")
    if as_json:
        print(json.dumps({"lanes_total": len(rows), "usable": usable, "unknown": unknown, "waiting": waiting,
                          "min_ok": min_ok, "rows": rows}, ensure_ascii=False, indent=2))
    else:
        print("── council-run --probe（%s）──" % datetime.datetime.now().strftime("%Y-%m-%d %H:%M"))
        print("| lane | kind | 外部 | 実行体 / endpoint | model | 判定 |")
        print("|---|---|---|---|---|---|")
        for r in rows:
            print("| %s | %s | %s | %s | %s | %s %s — %s |" % (
                r["lane"], r["kind"], "外部" if r["external"] else "手元", r["target"], r["model"],
                r["mark"], r["state"], r["detail"]))
        print("probe: %d lane 中 使えそう %d / 上限・予算で待ち %d / 無い %d / 不明 ❓ %d（必要 %d）" % (
            len(rows), usable, waiting, len(rows) - usable - unknown - waiting, unknown, min_ok))
    return 0 if usable >= min_ok else 1


# ─── 1 ラウンド ──────────────────────────────────────────────────────────
def build_prompt(rnd, brief, digest, lane_id):
    if rnd == 1:
        return brief
    return (brief.rstrip() + "\n\n---\n\n## Round 1 の見解ダイジェスト（発言者名つき）\n\n" + digest.strip()
            + "\n\n---\n\n" + R2_QUESTIONS.replace("{lane}", lane_id))


def run_round(args, lanes):
    try:
        with open(args.brief, encoding="utf-8") as fh:
            brief = fh.read()
    except (OSError, UnicodeDecodeError) as e:
        raise ConfigError("ブリーフを読めない: %s (%s)" % (args.brief, e))
    if not brief.strip():
        raise ConfigError("ブリーフが空: %s" % args.brief)
    digest = ""
    if args.round == 2:
        try:
            with open(args.digest, encoding="utf-8") as fh:
                digest = fh.read()
        except (OSError, UnicodeDecodeError) as e:
            raise ConfigError("ダイジェストを読めない: %s (%s)" % (args.digest, e))
        if not digest.strip():
            raise ConfigError("ダイジェストが空: %s" % args.digest)
    if os.path.exists(os.path.join(args.out, "run.json")):
        raise ConfigError("%s には既に run.json がある — 前の記録を上書きしない。別の --out を使う" % args.out)
    os.makedirs(args.out, exist_ok=True)

    sec_path, sec_how = find_secrecy_module(args.secrecy_module)
    mod = load_secrecy(sec_path) if sec_path else None
    common = build_prompt(args.round, brief, digest, "{lane}")
    if mod is not None:
        summary = scan(mod, common)
        summary.update(checker=sec_path, found_by=sec_how)
    else:
        summary = {"hits": None, "kinds": {}, "corpus": "unmeasured", "type_patterns": None,
                   "checker": None, "found_by": None}

    plan = []          # (lane, prompt) 実行するもの
    blocked = []
    skipped = []
    state_path = args.state or default_state_path()
    st = load_state(state_path)
    now = now_local()
    for ln in lanes:
        go, why = lane_gate(ln, st, now)
        if not go:
            skipped.append({"lane": ln["id"], "reason": why})
            continue
        prompt = build_prompt(args.round, brief, digest, ln["id"])
        if ln["external"]:
            if mod is None:
                blocked.append({"lane": ln["id"], "reason": "secrecy: 検査器が見つからない ❓ — 外部へは送らない"})
                continue
            s = scan(mod, prompt) if prompt != common else summary
            if s["hits"]:
                blocked.append({"lane": ln["id"], "reason": "secrecy: %d 件（%s）" % (s["hits"], fmt_kinds(s["kinds"]))})
                continue
        plan.append((ln, prompt))

    started = datetime.datetime.now().astimezone().isoformat(timespec="seconds")
    results = {}

    def one(item):
        ln, prompt = item
        t0 = time.time()
        if ln["kind"] == "cli":
            ok, reason, meta = run_cli(ln, prompt, args.out)
        else:
            ok, reason, meta = run_ollama(ln, prompt, args.out, args.lock, args.lock_wait)
        meta["seconds"] = round(time.time() - t0, 1)
        print("  %s %s%s" % ("✅" if ok else "❌", ln["id"], "" if ok else " — " + reason), file=sys.stderr)
        return ln["id"], ok, reason, meta

    if plan:
        with concurrent.futures.ThreadPoolExecutor(max_workers=len(plan)) as ex:
            for lid, ok, reason, meta in ex.map(one, plan):
                results[lid] = (ok, reason, meta)

    for lid, (ok, reason, _meta) in results.items():
        record_outcome(st, lid, ok, reason, now)
    try:
        save_state(state_path, st)
    except OSError as e:
        print("⚠️ 利用枠の状態を書けない（次回は上限の lane も呼ぶ）: %s" % e, file=sys.stderr)
    ok_ids = [ln["id"] for ln, _ in plan if results[ln["id"]][0]]
    failed = [{"lane": ln["id"], "reason": results[ln["id"]][1]} for ln, _ in plan if not results[ln["id"]][0]]
    run = {
        "round": args.round,
        "started_at": started,
        "finished_at": datetime.datetime.now().astimezone().isoformat(timespec="seconds"),
        "brief_sha256": hashlib.sha256(brief.encode("utf-8")).hexdigest(),
        "digest_sha256": hashlib.sha256(digest.encode("utf-8")).hexdigest() if digest else None,
        "lanes_total": len(lanes),
        "attempted": len(plan),
        "ok": ok_ids,
        "failed": failed,
        "blocked": blocked,
        "skipped": skipped,
        "min_ok": args.min_ok,
        "external": {ln["id"]: ln["external"] for ln in lanes},
        "lane_meta": {lid: results[lid][2] for lid in results},
        "secrecy": summary,
    }
    _write(os.path.join(args.out, "run.json"), json.dumps(run, ensure_ascii=False, indent=2) + "\n")

    # 印字（分母つき・当たった文字列は出さない）
    if mod is None:
        print("secrecy: ❓ 検査器（scripts/secrecy-check.py）が見つからない — 外部 lane は全部止めた。"
              "--secrecy-module か COUNCIL_SECRECY_MODULE で渡す")
    else:
        tp = summary["type_patterns"]
        line = "secrecy: 型の検査 %s 種 → 該当 %d 件%s" % (
            tp if tp else "❓", summary["hits"], "（%s）" % fmt_kinds(summary["kinds"]) if summary["hits"] else "")
        if summary["corpus"] == "unmeasured":
            line += " / 固有名（SECRECY_CORPUS）は ❓ 未計測（未設定）— 外部 lane は型の検査だけで判断した"
        else:
            line += " / 固有名（SECRECY_CORPUS）も検査済（語数は印字しない）"
        print(line)
        if blocked:
            print("  → 外部 lane %d 本を遮断（上書きの口は無い）。ブリーフを伏せ字に書き換えて再実行すれば外部 lane も走る"
                  % len(blocked))
    for f in failed:
        print("  失敗: %s — %s" % (f["lane"], f["reason"]))
    for b in blocked:
        print("  遮断: %s — %s" % (b["lane"], b["reason"]))
    for k in skipped:
        print("  スキップ: %s — %s" % (k["lane"], k["reason"]))
    verdict = len(ok_ids) >= args.min_ok
    print("council-run R%d: 設定 %d lane 中 試行 %d / 成功 %d / 失敗 %d / 遮断 %d / スキップ %d（必要 %d → %s）out=%s" % (
        args.round, len(lanes), len(plan), len(ok_ids), len(failed), len(blocked), len(skipped), args.min_ok,
        "OK" if verdict else "不足", args.out))
    return 0 if verdict else 1


def parse_args(argv):
    p = argparse.ArgumentParser(prog="council-run.py", description="model-council の 1 ラウンドを回す")
    p.add_argument("--lanes", help="lane 設定（JSON）")
    p.add_argument("--brief")
    p.add_argument("--out")
    p.add_argument("--round", type=int, choices=(1, 2), default=1)
    p.add_argument("--digest")
    p.add_argument("--min-ok", type=int, default=2)
    p.add_argument("--only", help="使う lane id（カンマ区切り）")
    p.add_argument("--secrecy-module")
    p.add_argument("--lock", default=os.environ.get("COUNCIL_LOCK")
                   or os.path.join(os.environ.get("TMPDIR") or "/tmp", "local-llm-work.lock"))
    p.add_argument("--lock-wait", type=float, default=3600.0)
    p.add_argument("--state", help="利用枠と予算の状態（既定 ~/.local/state/model-council/state.json・COUNCIL_STATE）")
    p.add_argument("--probe", action="store_true")
    p.add_argument("--json", action="store_true")
    p.add_argument("--self-test", action="store_true")
    return p.parse_args(argv)


def main(argv):
    args = parse_args(argv)          # 未知の引数は argparse が exit 2
    if args.self_test:
        return self_test()
    try:
        if not args.lanes:
            raise ConfigError("--lanes が要る")
        if args.min_ok < 1:
            raise ConfigError("--min-ok は 1 以上")
        lanes = load_lanes(args.lanes)
        if args.only:
            want = [x for x in args.only.split(",") if x]
            unknown = [x for x in want if x not in {ln["id"] for ln in lanes}]
            if unknown:
                raise ConfigError("--only に設定に無い lane: %s" % ", ".join(unknown))
            lanes = [ln for ln in lanes if ln["id"] in want]
        if args.min_ok > len(lanes):
            raise ConfigError("--min-ok %d > lane %d 本 — 成立しない" % (args.min_ok, len(lanes)))
        if args.probe:
            return do_probe(lanes, args.min_ok, args.json, args.state)
        if not args.brief or not args.out:
            raise ConfigError("--brief と --out が要る（--probe 以外）")
        if args.round == 2 and not args.digest:
            raise ConfigError("--round 2 には --digest が要る")
        if args.round == 1 and args.digest:
            raise ConfigError("--digest は --round 2 でだけ使う")
        return run_round(args, lanes)
    except ConfigError as e:
        print("❗ %s" % e, file=sys.stderr)
        return 2


# ─── self-test（hermetic: 偽の CLI と 127.0.0.1 の偽 Ollama・本物のモデルは呼ばない）──────
_STUB_SECRECY = '''
import os, re
PATTERNS = [("money", r"[\\u00a5\\uffe5]\\s?[0-9][0-9,]{3,}")]
_C = [(k, re.compile(p)) for k, p in PATTERNS]
def corpus_pattern(env=os.environ):
    w = [x for x in (env.get("SECRECY_CORPUS") or "").split() if x]
    return re.compile("|".join(re.escape(x) for x in w), re.I) if w else None
def scan_text(rel, text, corpus=None):
    rules = list(_C) + ([("corpus", corpus)] if corpus is not None else [])
    out = []
    for i, line in enumerate(text.splitlines(), 1):
        for k, rx in rules:
            if rx.search(line):
                out.append({"kind": k, "file": rel, "line": i, "hit": "x"})
    return out
'''


def _fake_ollama():
    import http.server
    state = {"active": 0, "max_active": 0, "requests": []}
    lock = threading.Lock()

    class H(http.server.BaseHTTPRequestHandler):
        def log_message(self, *a):
            pass

        def _send(self, code, obj):
            b = json.dumps(obj).encode("utf-8")
            self.send_response(code)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(b)))
            self.end_headers()
            self.wfile.write(b)

        def do_GET(self):
            if self.path == "/api/tags":
                self._send(200, {"models": [{"name": n} for n in
                                            ("m-ok:1b", "m-gemma:1b", "m-qwen:1b", "m-think:1b", "m-slow:1b")]})
            else:
                self._send(404, {"error": "not found"})

        def do_POST(self):
            body = json.loads(self.rfile.read(int(self.headers.get("Content-Length") or 0)) or b"{}")
            with lock:
                state["requests"].append((self.path, body))
                state["active"] += 1
                state["max_active"] = max(state["max_active"], state["active"])
            try:
                m = body.get("model")
                if self.path == "/api/generate":
                    ok = body.get("think") is False and body.get("stream") is False \
                        and isinstance((body.get("options") or {}).get("num_predict"), int)
                    self._send(200, {"response": "qwen generate answer" if ok else ""})
                    return
                if m == "m-slow:1b":
                    time.sleep(float(os.environ.get("_COUNCIL_SLOW", "0.4")))
                msg = {"m-ok:1b": {"content": "ok answer"},
                       "m-slow:1b": {"content": "slow answer"},
                       "m-gemma:1b": {"content": "", "reasoning": "answer in reasoning"},
                       "m-qwen:1b": {"content": "", "reasoning": ""},
                       "m-think:1b": {"content": "<think>hidden chain</think>\nfinal answer"}}.get(m)
                if msg is None:
                    self._send(404, {"error": "model '%s' not found" % m})
                    return
                fin = "length" if m == "m-qwen:1b" else "stop"
                self._send(200, {"choices": [{"message": dict(role="assistant", **msg), "finish_reason": fin}]})
            finally:
                with lock:
                    state["active"] -= 1

    srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), H)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return srv, state


def self_test():
    me = os.path.abspath(__file__)
    cases = []

    def check(name, cond):
        cases.append((name, bool(cond)))

    real_sec, _how = find_secrecy_module()
    tmp = tempfile.mkdtemp(prefix="council-st-")
    srv, st = _fake_ollama()
    base = "http://127.0.0.1:%d" % srv.server_address[1]
    try:
        bin_d = os.path.join(tmp, "bin")
        os.makedirs(bin_d)
        marker = os.path.join(tmp, "external-ran.txt")

        def fake(name, body):
            p = os.path.join(bin_d, name)
            _write(p, "#!/bin/sh\n" + body + "\n")
            os.chmod(p, 0o755)
            return p

        f_ok = fake("fake-ok", 'cat > /dev/null; echo "view from fake-ok"')
        f_echo = fake("fake-echo", "cat")
        f_arg = fake("fake-arg", 'printf "%s\\n" "$2"')
        f_cap = fake("fake-cap", "cat > /dev/null; echo \"ERROR: You've hit your usage limit. Try again at 3:15 PM.\" >&2; exit 1")
        f_cap0 = fake("fake-cap0", "cat > /dev/null; echo \"Usage limit reached. Try again at 3:15 PM.\"")
        # ブリーフを stderr にそのまま出す CLI（codex 実測）。ブリーフに「上限」が入っていても、それを理由にしない
        f_capecho = fake("fake-capecho", "cat >&2; echo \"ERROR: You've hit your usage limit. Try again at 6:26 AM.\" >&2; exit 1")
        f_echofail = fake("fake-echofail", "cat >&2; echo \"panic: unexpected EOF\" >&2; exit 3")
        f_slow = fake("fake-slow", "sleep 5; echo late")
        f_empty = fake("fake-empty", "cat > /dev/null")
        f_rec = fake("fake-rec", 'cat > "%s"; echo "external view"' % marker)

        stub = os.path.join(tmp, "stub_secrecy.py")
        _write(stub, _STUB_SECRECY)
        sec = real_sec or stub   # 正本では本物を使う（語彙を複製しない）。配布先で無ければ stub で配線だけを見る

        def cfg(name, lanes):
            p = os.path.join(tmp, name + ".json")
            _write(p, json.dumps({"lanes": lanes}))
            return p

        def cli(lid, path, ext=True, via="stdin", t=10, argv=None):
            return {"id": lid, "kind": "cli", "argv": argv or [path, "-"], "prompt_via": via, "external": ext, "timeout": t}

        def oll(lid, model, t=10, url=None, ext=False):
            return {"id": lid, "kind": "ollama", "base_url": url or base, "model": model, "external": ext, "timeout": t}

        n = [0]

        def run(args, env_extra=None, script=me):
            n[0] += 1
            env = dict(os.environ)
            env.pop("SECRECY_CORPUS", None)
            env.pop("COUNCIL_SECRECY_MODULE", None)
            env["COUNCIL_LOCK"] = os.path.join(tmp, "gpu.lock")
            # 利用枠の状態は実行ごとに別（本物の ~/.local/state を汚さない・前のケースの上限を持ち越さない）
            env["COUNCIL_STATE"] = os.path.join(tmp, "state-%d.json" % n[0])
            env.pop("COUNCIL_NOW", None)
            env.update(env_extra or {})
            p = subprocess.run([sys.executable, script] + args, capture_output=True, text=True, env=env, timeout=60)
            return p.returncode, p.stdout + p.stderr

        def out(tag):
            return os.path.join(tmp, "out-%s" % tag)

        def rj(tag):
            with open(os.path.join(out(tag), "run.json"), encoding="utf-8") as fh:
                return json.load(fh)

        def read(tag, name):
            try:
                with open(os.path.join(out(tag), name), encoding="utf-8") as fh:
                    return fh.read()
            except OSError:
                return None

        clean = os.path.join(tmp, "brief-clean.md")
        _write(clean, "# brief\n背景: 小さなチーム。\nQ1: どう設計する？\n制約: 事実を捏造しない。\n")
        hit = os.path.join(tmp, "brief-hit.md")
        _write(hit, "# brief\n見積りは ¥" + "350,000 で受けた。\nQ1: どう値付けする？\n")
        masked = os.path.join(tmp, "brief-masked.md")
        _write(masked, "# brief\n見積りは ¥[金額] で受けた。\nQ1: どう値付けする？\n")

        # 1. 成功: min-ok を満たす（外部 CLI 1 + 手元 Ollama 1）
        c1 = cfg("c1", [cli("ext", f_ok), oll("loc", "m-ok:1b")])
        rc, o = run(["--lanes", c1, "--brief", clean, "--out", out("1"), "--secrecy-module", sec])
        r = rj("1")
        check("pass: 2 lane 成功で exit 0（min-ok 2）", rc == 0 and sorted(r["ok"]) == ["ext", "loc"])
        check("pass: 回答は <lane>.md に・Ollama は生 json も残す",
              "fake-ok" in (read("1", "ext.md") or "") and "ok answer" in (read("1", "loc.md") or "")
              and read("1", "loc.json") is not None)
        check("分母つきの要約を印字（設定 2 lane 中 試行 2 / 成功 2）", "設定 2 lane 中 試行 2 / 成功 2" in o)
        check("run.json に attempted / ok / failed / blocked", r["attempted"] == 2 and r["failed"] == [] and r["blocked"] == [])
        rc, o = run(["--lanes", c1, "--brief", clean, "--out", out("1"), "--secrecy-module", sec])
        check("同じ --out の再利用は exit 2（前の記録を上書きしない）", rc == 2 and "run.json" in o)

        # 2. 利用枠の上限は理由つきで失敗に記録（黙って 1 体減らさない）
        c2 = cfg("c2", [cli("ext", f_ok), cli("cap", f_cap), cli("cap0", f_cap0), oll("loc", "m-ok:1b")])
        rc, o = run(["--lanes", c2, "--brief", clean, "--out", out("2"), "--secrecy-module", sec])
        r = rj("2")
        fr = {f["lane"]: f["reason"] for f in r["failed"]}
        check("block: 上限で落ちた lane は failed に capacity と理由（exit 1 でも）",
              fr.get("cap", "").startswith("capacity:") and "usage limit" in fr.get("cap", ""))
        check("block: exit 0 で上限の告知だけを出す CLI も成功に数えない",
              fr.get("cap0", "").startswith("capacity:") and read("2", "cap0.md") is None)
        check("pass: 2/4 成功なら min-ok 2 で exit 0・要約に失敗 2", rc == 0 and "失敗 2" in o and "失敗: cap" in o)
        rc, _ = run(["--lanes", c2, "--brief", clean, "--out", out("2b"), "--secrecy-module", sec, "--min-ok", "3"])
        check("block: 成功 2 < min-ok 3 は exit 1", rc == 1)
        # 2c. ブリーフの写しの行を理由にしない（2026-10-06 の実測の再現）
        cap_brief = os.path.join(tmp, "brief-cap.md")
        _write(cap_brief, "# ブリーフ\n- サービスにかけられる時間は週 15 時間が上限。\n- 設問: 境界の切り方\n")
        c2c = cfg("c2c", [cli("capecho", f_capecho), cli("echofail", f_echofail), cli("ext", f_ok), oll("loc", "m-ok:1b")])
        rc, o = run(["--lanes", c2c, "--brief", cap_brief, "--out", out("2c"), "--secrecy-module", sec])
        fr = {f["lane"]: f["reason"] for f in rj("2c")["failed"]}
        check("block: ブリーフの写しが stderr にあっても、理由は上限の告知の行（ブリーフの行を拾わない）",
              fr.get("capecho", "").startswith("capacity:") and "usage limit" in fr.get("capecho", "")
              and "週 15 時間" not in fr.get("capecho", ""))
        check("block: ブリーフに「上限」があるだけの失敗を capacity と誤分類しない（exit と最後の行）",
              fr.get("echofail", "").startswith("exit 3") and "panic" in fr.get("echofail", ""))

        # 2d. 利用枠と予算で使うかを判断する（2026-10-06）
        now0 = datetime.datetime(2026, 10, 6, 17, 0).astimezone()
        rt = parse_retry_time
        check("時刻: try again at Oct 10th, 2026 6:26 AM",
              rt("ERROR: … try again at Oct 10th, 2026 6:26 AM.", now0) == now0.replace(month=10, day=10, hour=6, minute=26))
        check("時刻: try again at 3:15 PM（過ぎていれば翌日）",
              rt("Try again at 3:15 PM.", now0) == now0.replace(day=7, hour=15, minute=15)
              and rt("Try again at 6:15 PM.", now0) == now0.replace(hour=18, minute=15))
        check("時刻: try again in 2 hours / resets Oct 12 at 3pm",
              rt("try again in 2 hours", now0) == now0 + datetime.timedelta(hours=2)
              and rt("You've hit your weekly limit · resets Oct 12 at 3pm", now0) == now0.replace(day=12, hour=15, minute=0))
        check("時刻: 読めない告知は None（呼び出し側が 60 分待つ）", rt("quota exceeded", now0) is None)
        shared = {"COUNCIL_STATE": os.path.join(tmp, "state-shared.json"), "COUNCIL_NOW": "2026-10-06T17:00:00"}
        c2d = cfg("c2d", [cli("capecho", f_capecho), cli("ext", f_ok), oll("loc", "m-ok:1b")])
        run(["--lanes", c2d, "--brief", cap_brief, "--out", out("2d1"), "--secrecy-module", sec], env_extra=shared)
        rc, o = run(["--lanes", c2d, "--brief", cap_brief, "--out", out("2d2"), "--secrecy-module", sec], env_extra=shared)
        r = rj("2d2")
        sk = {k["lane"]: k["reason"] for k in r["skipped"]}
        check("block: 上限で落ちた lane は、告知の時刻まで呼ばずに skipped（理由と時刻つき）",
              "capecho" in sk and "2026-10-07 06:26" in sk["capecho"] and r["attempted"] == 2
              and read("2d2", "capecho.err") is None and "スキップ 1" in o)
        rc, o = run(["--lanes", c2d, "--brief", cap_brief, "--out", out("2d3"), "--secrecy-module", sec, "--probe"],
                    env_extra=shared)
        rc, o = run(["--lanes", c2d, "--probe"], env_extra=shared)
        check("probe: 上限で待ちの lane は ⏸ waiting と時刻を出し、使えそうに数えない",
              "⏸ waiting" in o and "2026-10-07 06:26" in o and "上限・予算で待ち 1" in o)
        later = dict(shared, COUNCIL_NOW="2026-10-07T07:00:00")
        run(["--lanes", c2d, "--brief", cap_brief, "--out", out("2d4"), "--secrecy-module", sec], env_extra=later)
        check("代替手順: 告知の時刻を過ぎれば、案内どおり自動でまた呼ぶ（skipped にしない）",
              "capecho" not in {k["lane"] for k in rj("2d4")["skipped"]} and read("2d4", "capecho.err") is not None)
        cb = cfg("cb", [dict(cli("ext", f_ok), budget={"max_runs_per_day": 1}), oll("loc", "m-ok:1b"), cli("e2", f_ok)])
        bst = {"COUNCIL_STATE": os.path.join(tmp, "state-budget.json"), "COUNCIL_NOW": "2026-10-06T09:00:00"}
        run(["--lanes", cb, "--brief", clean, "--out", out("b1"), "--secrecy-module", sec], env_extra=bst)
        rc, o = run(["--lanes", cb, "--brief", clean, "--out", out("b2"), "--secrecy-module", sec], env_extra=bst)
        sk = {k["lane"]: k["reason"] for k in rj("b2")["skipped"]}
        check("block: 1 日の予算を使い切った lane は skipped（1/1 回）", "1/1" in sk.get("ext", "") and rc == 0)
        rc, o = run(["--lanes", cb, "--brief", clean, "--out", out("b3"), "--secrecy-module", sec],
                    env_extra=dict(bst, COUNCIL_NOW="2026-10-07T09:00:00"))
        check("pass: 翌日は予算が戻って呼ぶ", "ext" in rj("b3")["ok"])
        cbad = cfg("cbad", [dict(cli("ext", f_ok), budget={"max_runs_per_day": 0}), oll("loc", "m-ok:1b")])
        rc, o = run(["--lanes", cbad, "--probe"])
        check("budget.max_runs_per_day が 1 未満は exit 2（設定の誤り）", rc == 2 and "budget" in o)

        # 3. 秘匿に当たれば外部 lane を止め、手元は走らせる（種別と件数だけを印字）
        c3 = cfg("c3", [cli("ext", f_rec), oll("loc", "m-ok:1b"), oll("far", "m-ok:1b", url="http://192.0.2.1:11434")])
        rc, o = run(["--lanes", c3, "--brief", hit, "--out", out("3"), "--secrecy-module", sec, "--min-ok", "1"])
        r = rj("3")
        br = {b["lane"]: b["reason"] for b in r["blocked"]}
        check("block: 秘匿に当たると外部 lane は実行しない（偽 CLI が呼ばれていない）",
              not os.path.exists(marker) and br.get("ext", "").startswith("secrecy: 1 件") and "money 1" in br.get("ext", ""))
        check("block: loopback でない Ollama は external:false でも外部として止める", "far" in br)
        check("pass: 手元の Ollama lane は走る", r["ok"] == ["loc"] and rc == 0)
        whole = o + json.dumps(r, ensure_ascii=False)
        check("当たった文字列（金額）を印字しない・run.json にも残さない", "350,000" not in whole)
        check("代替手順（伏せ字で再実行）を案内する", "伏せ字" in o)
        rc, _ = run(["--lanes", c3, "--brief", hit, "--out", out("3b"), "--secrecy-module", sec])
        check("block: 遮断で成功 1 < 既定 min-ok 2 なら exit 1", rc == 1)

        # 4. 代替手順: 伏せ字に書き換えて再実行すると外部 lane も走る
        c4 = cfg("c4", [cli("ext", f_rec), oll("loc", "m-ok:1b")])
        rc, o = run(["--lanes", c4, "--brief", masked, "--out", out("4"), "--secrecy-module", sec])
        r = rj("4")
        check("代替手順: 伏せ字のブリーフなら外部 lane も実行され exit 0",
              rc == 0 and os.path.exists(marker) and r["blocked"] == [] and sorted(r["ok"]) == ["ext", "loc"])
        os.remove(marker)

        # 5. SECRECY_CORPUS 未設定は ❓ と書き、型が clean なら外部を通す / 設定すれば固有名で止める
        rc, o = run(["--lanes", c4, "--brief", clean, "--out", out("5"), "--secrecy-module", sec])
        r = rj("5")
        check("pass: 固有名は ❓ 未計測と印字し、型が clean なら外部 lane を通す",
              "❓ 未計測" in o and r["secrecy"]["corpus"] == "unmeasured" and "ext" in r["ok"])
        os.path.exists(marker) and os.remove(marker)
        rc, o = run(["--lanes", c4, "--brief", clean, "--out", out("5b"), "--secrecy-module", sec],
                    {"SECRECY_CORPUS": "zzfakeclient 小さなチーム"})
        r = rj("5b")
        check("block: SECRECY_CORPUS の固有名に当たれば外部を止める（corpus 1）",
              not os.path.exists(marker) and "corpus 1" in json.dumps(r["blocked"], ensure_ascii=False)
              and r["secrecy"]["corpus"] == "measured" and "小さなチーム" not in o)

        # 6. 検査器が見つからなければ外部は全部止める（fail-closed）
        lone = os.path.join(tmp, "lone", "council-run.py")
        os.makedirs(os.path.dirname(lone))
        shutil.copy(me, lone)
        rc, o = run(["--lanes", c4, "--brief", clean, "--out", out("6"), "--min-ok", "1"], script=lone)
        r = rj("6")
        check("block: 検査器が無ければ外部 lane は ❓ で止め、手元は走る",
              rc == 0 and r["ok"] == ["loc"] and "検査器が見つからない" in r["blocked"][0]["reason"])
        rc, o = run(["--lanes", c4, "--brief", clean, "--out", out("6b"), "--secrecy-module", os.path.join(tmp, "nope.py")])
        check("明示した検査器が無ければ exit 2", rc == 2)
        if real_sec:
            m = load_secrecy(real_sec)
            s = scan(m, "見積りは ¥" + "350,000")
            check("結合: 本物の secrecy-check の型（money）で当たる", s["hits"] == 1 and s["kinds"] == {"money": 1})
        else:
            print("  ❓ 本物の scripts/secrecy-check.py が見つからない — 結合の確認は未計測（stub で配線だけ確認）")

        # 7. Ollama の救済: gemma（reasoning）/ qwen（/api/generate think:false）/ <think> 除去
        c7 = cfg("c7", [oll("gemma", "m-gemma:1b"), oll("qwen", "m-qwen:1b"), oll("think", "m-think:1b")])
        rc, o = run(["--lanes", c7, "--brief", clean, "--out", out("7"), "--secrecy-module", sec])
        r = rj("7")
        check("gemma: content 空 → message.reasoning を回答に採る", "answer in reasoning" in (read("7", "gemma.md") or ""))
        check("qwen: content も reasoning も空 → /api/generate（think:false・stream:false・num_predict）で再試行",
              "qwen generate answer" in (read("7", "qwen.md") or "") and read("7", "qwen.generate.json") is not None
              and r["lane_meta"]["qwen"].get("truncated") is True)
        check("<think>…</think> を除いて回答だけを残す",
              (read("7", "think.md") or "").strip() == "final answer")
        check("strip_think: 開きタグ無し・閉じ無しの両方", strip_think("a</think>b") == "b" and strip_think("x<think>y") == "x")

        # 8. タイムアウト（CLI・Ollama）と、存在しない model / 空出力
        os.environ["_COUNCIL_SLOW"] = "3"
        c8 = cfg("c8", [cli("slow", f_slow, t=1), oll("oslow", "m-slow:1b", t=1), oll("miss", "m-nope:1b"),
                        cli("empty", f_empty), cli("absent", "", argv=["council-no-such-cli-zz", "-"])])
        rc, o = run(["--lanes", c8, "--brief", clean, "--out", out("8"), "--secrecy-module", sec, "--min-ok", "1"],
                    {"_COUNCIL_SLOW": "3"})
        os.environ.pop("_COUNCIL_SLOW", None)
        r = rj("8")
        fr = {f["lane"]: f["reason"] for f in r["failed"]}
        check("block: CLI のタイムアウトは timeout (1s) と記録", fr.get("slow") == "timeout (1s)")
        check("block: Ollama のタイムアウトも timeout と記録", fr.get("oslow", "").startswith("timeout"))
        check("block: 無い model は HTTP 404 と理由つき", fr.get("miss", "").startswith("HTTP 404"))
        check("block: exit 0 でも空出力は成功にしない", fr.get("empty") == "empty output (exit 0)")
        check("block: PATH に無い CLI は absent と記録", fr.get("absent", "").startswith("absent:"))
        check("全滅は exit 1（0 体成功を緑にしない）", rc == 1 and r["ok"] == [])

        # 9. GPU の直列化: 手元 lane は同時に 1 本だけ / lock が取れなければ理由つきで失敗
        t_end = time.time() + 10          # 前の段でタイムアウトさせた要求が偽サーバの中で寝終わるのを待つ
        while st["active"] and time.time() < t_end:
            time.sleep(0.1)
        st["max_active"] = 0
        c9 =cfg("c9", [oll("s1", "m-slow:1b"), oll("s2", "m-slow:1b"), oll("s3", "m-slow:1b")])
        rc, o = run(["--lanes", c9, "--brief", clean, "--out", out("9"), "--secrecy-module", sec])
        check("手元の Ollama lane は並列に投げない（同時 1 本）", rc == 0 and st["max_active"] == 1 and len(rj("9")["ok"]) == 3)
        lp = os.path.join(tmp, "held.lock")
        with LocalLock(lp, 1):
            rc, o = run(["--lanes", c9, "--brief", clean, "--out", out("9b"), "--secrecy-module", sec,
                         "--lock", lp, "--lock-wait", "0.5", "--only", "s1", "--min-ok", "1"])
        check("lock が取れなければ lock wait timeout として失敗に記録", rc == 1 and "lock wait timeout" in rj("9b")["failed"][0]["reason"])

        # 10. Round 2: ブリーフ + ダイジェスト + 4 つの設問 / 引数で渡す CLI
        dg = os.path.join(tmp, "digest.md")
        _write(dg, "- ext: 段階導入を推す。\n- loc: 先に計測を置く。\n")
        c10 = cfg("c10", [cli("echo", f_echo), cli("arg", f_arg, via="arg", argv=[f_arg, "-p", "{prompt}"])])
        rc, o = run(["--lanes", c10, "--brief", clean, "--round", "2", "--digest", dg, "--out", out("10"),
                     "--secrecy-module", sec])
        e10 = read("10", "echo.md") or ""
        check("R2: ダイジェストと 4 つの設問（①〜④）と自分の lane 名が入る",
              rc == 0 and "先に計測を置く" in e10 and all(x in e10 for x in "①②③④") and "参加者「echo」" in e10)
        check("R2: prompt_via=arg の CLI には引数で渡る", "参加者「arg」" in (read("10", "arg.md") or ""))
        dgh = os.path.join(tmp, "digest-hit.md")
        _write(dgh, "- ext: ¥" + "350,000 なら受ける。\n")
        rc, o = run(["--lanes", c10, "--brief", clean, "--round", "2", "--digest", dgh, "--out", out("10b"),
                     "--secrecy-module", sec])
        check("block: R2 はダイジェストも検査する（ブリーフが clean でも止める）",
              rc == 1 and len(rj("10b")["blocked"]) == 2)

        # 11. 使い方の誤りは exit 2
        rc, _ = run(["--no-such-flag"])
        check("未知の引数は exit 2", rc == 2)
        rc, _ = run(["--lanes", c10, "--brief", clean, "--round", "2", "--out", out("11")])
        check("--round 2 で --digest 無しは exit 2", rc == 2)
        rc, _ = run(["--lanes", c10, "--brief", clean, "--digest", dg, "--out", out("11b")])
        check("--round 1 に --digest は exit 2", rc == 2)
        bad = cfg("bad", [{"id": "x", "kind": "cli", "argv": ["x"], "prompt_via": "stdin", "timeout": 5}])
        rc, o = run(["--lanes", bad, "--brief", clean, "--out", out("11c")])
        check("external の書き忘れは exit 2（既定を置かない）", rc == 2 and "external" in o)
        bad2 = cfg("bad2", [cli("a", f_arg, via="arg", argv=[f_arg, "-p"])])
        rc, _ = run(["--lanes", bad2, "--brief", clean, "--out", out("11d"), "--min-ok", "1"])
        check("prompt_via=arg で {prompt} が無ければ exit 2", rc == 2)
        rc, _ = run(["--lanes", c1, "--brief", clean, "--out", out("11e"), "--min-ok", "3"])
        check("min-ok > lane 数は exit 2（成立しない）", rc == 2)
        rc, _ = run(["--lanes", c1, "--brief", clean, "--out", out("11f"), "--only", "zz"])
        check("--only に無い lane は exit 2", rc == 2)

        # 12. probe: 分母つき・認証と枠は ❓
        c12 = cfg("c12", [cli("here", f_ok), cli("gone", "", argv=["council-no-such-cli-zz"]),
                          oll("ready", "m-ok:1b"), oll("nomodel", "m-nope:1b"),
                          oll("down", "m-ok:1b", url="http://127.0.0.1:%d" % _closed_port())])
        rc, o = run(["--lanes", c12, "--probe"])
        check("probe: 5 lane 中 使えそう 2 / 無い 3 を印字し exit 0（min-ok 2）",
              rc == 0 and "5 lane 中 使えそう 2 / 上限・予算で待ち 0 / 無い 3 / 不明 ❓ 0" in o)
        check("probe: CLI は PATH の有無だけ・認証と枠は ❓ と書く", "認証・利用枠は ❓" in o)
        check("probe: model の無い endpoint と届かない endpoint を分ける", "model-missing" in o and "unreachable" in o)
        rc, o = run(["--lanes", c12, "--probe", "--only", "gone,down"])
        check("probe: 使えそうな lane が min-ok 未満なら exit 1", rc == 1)
        rc, o = run(["--lanes", c12, "--probe", "--json"])
        try:
            pj = json.loads(o[o.index("{"):])
        except ValueError:
            pj = {}
        check("probe --json は機械可読（lanes_total / usable）", pj.get("lanes_total") == 5 and pj.get("usable") == 2)
    finally:
        srv.shutdown()
        shutil.rmtree(tmp, ignore_errors=True)

    for name, ok in cases:
        print("  %s %s" % ("✅" if ok else "❌", name))
    passed = sum(1 for _, ok in cases if ok)
    print("%s council-run self-test: %d/%d passed%s" % (
        "✅" if passed == len(cases) else "❌", passed, len(cases),
        "" if real_sec else "（本物の検査器が無く stub で実行・結合は ❓）"))
    return 0 if passed == len(cases) else 1


def _closed_port():
    import socket
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()
    return port


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
