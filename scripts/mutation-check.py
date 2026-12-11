#!/usr/bin/env python3
"""mutation-check.py — 「守りを外すと試験が赤になる」を 1 件ずつ機械で確かめる（変異の確認）

なぜ在るか（2026-10-20・mittela）:
  守り（入力の検査・権限の確認・順序の制約）を足した PR では、その守りを外したら試験が赤になることを
  示して初めて「試験が守りを測っている」と言える。これを Codex も Claude も毎回手で行っていて、
  手間がかかるうえ PR ごとに書き方がばらついた。手で戻し忘れると、守りの無い版が commit される。
  このエンジンは **置き換え → 試験 → 元に戻す → 赤だったか** を 1 コマンドにし、戻したことを hash で確かめる。

usage:
  mutation-check.py --file <path> --from <元の文字列> --to <置き換え後> --cmd "<試験のコマンド>" [--nth N]
                    [--expect-stderr <正規表現>] [--json]
  mutation-check.py --self-test

  --from は file の中にちょうど 1 回だけ現れること（2 回以上なら --nth で何番目かを指す・1 始まり）。
  --cmd は shell で実行する（cwd は git の toplevel か、今の directory）。試験の timeout は --timeout 秒（既定 900）。
  変異の前に**元のままで --cmd を 1 回回し、緑であることを確かめる**（元から赤なら exit 2）。
  --expect-stderr（別名 --expect-output）: 変異で赤になった時の出力（stdout と stderr を合わせた全文）が
  この正規表現に当たることも求める。当たらなければ「別の理由で赤」として exit 1（2026-11-10 取り込み C-029 /
  L-015・mittela f-2026-10-24-001: CLI の負例が exit 1 だけを見ていて、狙った守りでなく引数の誤りで赤に
  なっていても killed と数えていた）。狙った守りの拒否の文面（例 'tenantId が違う'）を書く。

exit:
  0 = 変異が赤になった（守りを試験が測っている。--expect-stderr があれば理由の文面も当たった）
  1 = 変異が緑のまま（守りを外しても試験が通る＝試験が守りを測っていない）
      / --expect-stderr を付けて、赤だが理由の文面が当たらない（別の理由で赤＝狙った守りを測ったと言えない）
  2 = 測れない（file が無い・--from が見つからない / 複数・元のままで試験が赤・試験が時間切れ・元に戻せなかった）
      ※ 元に戻せなかった時は退避した元の内容の場所を印字する。0 件・合格とは言わない

PR 本文には --json か最後の 1 行（"mutation: ..."）をそのまま貼る（書き方を揃える）。
"""
import argparse
import hashlib
import json
import os
import re
import shutil
import signal
import subprocess
import sys
import tempfile


def sha(data):
    return hashlib.sha256(data).hexdigest()


def find_nth(text, needle, nth):
    """nth 番目（1 始まり）の出現位置。出現数も返す。"""
    pos, count, at = 0, 0, -1
    while True:
        i = text.find(needle, pos)
        if i < 0:
            break
        count += 1
        if count == nth:
            at = i
        pos = i + max(len(needle), 1)
    return at, count


def run_cmd(cmd, cwd, timeout, full=False):
    """(exit, 出力の末尾, 時間切れか)。full=True なら末尾でなく全文（理由の照合用）を返す。試験は自分の process group で起こし、時間切れなら group ごと止める
    （shell の子だけを止めると、背景に回った孫が戻した後の file を書き換えうる）。"""
    p = subprocess.Popen(cmd, shell=True, cwd=cwd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                         text=True, start_new_session=True)
    try:
        out, _ = p.communicate(timeout=timeout)
        if full:
            return p.returncode, out or "", False
        return p.returncode, (out or "").strip().splitlines()[-5:], False
    except subprocess.TimeoutExpired:
        try:
            os.killpg(p.pid, signal.SIGKILL)
        except (ProcessLookupError, PermissionError):
            pass
        p.communicate()
        return None, ("" if full else []), True


def root_dir():
    r = subprocess.run(["git", "rev-parse", "--show-toplevel"], capture_output=True, text=True, check=False)
    return r.stdout.strip() if r.returncode == 0 and r.stdout.strip() else os.getcwd()


def run(opts):
    expect = None
    if opts.expect:
        try:
            expect = re.compile(opts.expect)
        except re.error as e:
            return 2, {"file": opts.file, "from": opts.from_, "to": opts.to, "cmd": opts.cmd, "test_exit": None,
                       "result": "unmeasurable", "restored": None,
                       "reason": "--expect-stderr の正規表現が壊れている: {}".format(e)}
    res = {"file": opts.file, "from": opts.from_, "to": opts.to, "cmd": opts.cmd,
           "test_exit": None, "result": None, "restored": None, "reason": None}
    path = os.path.abspath(opts.file)
    if not os.path.isfile(path):
        res.update(result="unmeasurable", reason="file が無い")
        return 2, res
    with open(path, "rb") as f:
        original = f.read()
    try:
        text = original.decode("utf-8")
    except UnicodeDecodeError:
        res.update(result="unmeasurable", reason="UTF-8 で読めない")
        return 2, res
    if not opts.from_:
        res.update(result="unmeasurable", reason="--from が空")
        return 2, res
    at, count = find_nth(text, opts.from_, opts.nth or 1)
    res["occurrences"] = count
    if count == 0:
        res.update(result="unmeasurable", reason="--from が file に無い（変異を当てられない）")
        return 2, res
    if count > 1 and not opts.nth:
        res.update(result="unmeasurable", reason="--from が {} 回現れる。--nth で何番目かを指す".format(count))
        return 2, res
    if at < 0:
        res.update(result="unmeasurable", reason="--nth {} 番目が無い（出現 {} 回）".format(opts.nth, count))
        return 2, res
    cwd = opts.cwd or root_dir()
    # 元のままで試験が緑であることを先に確かめる。元から赤（依存不足・誤記・既存の失敗）だと、
    # 変異と無関係な赤を「守りを測っている」と数えてしまう
    base_rc, base_tail, base_to = run_cmd(opts.cmd, cwd, opts.timeout)
    res["baseline_exit"] = base_rc
    if base_to or base_rc != 0:
        res.update(result="unmeasurable", tail=base_tail,
                   reason="元のままで試験が{}（変異の前に緑にする）".format(
                       "時間切れ" if base_to else " exit {} で赤".format(base_rc)))
        return 2, res
    mutated = (text[:at] + opts.to + text[at + len(opts.from_):]).encode("utf-8")
    if mutated == original:
        # 置き換えが 0 文字（--from と --to が同じ・シェルの引用で 1 段外れた等）。緑のままを「見逃し」と
        # 数えると、試験が守りを測っていないと誤読する（運営側で踏んだ: 変異が当たっていないのに exit 1）
        res.update(result="unmeasurable", reason="置き換えても内容が変わらない（変異を作れなかった・見逃しと数えない）")
        return 2, res
    # 戻せなかった時の退避（同じ directory でなく tmp に置く・試験が拾わないように）
    backup = os.path.join(tempfile.mkdtemp(prefix="mutation-backup-"), os.path.basename(path))
    shutil.copy2(path, backup)

    def restore(*_a):
        with open(path, "wb") as f:
            f.write(original)

    old = {s: signal.getsignal(s) for s in (signal.SIGINT, signal.SIGTERM)}
    for s in old:
        signal.signal(s, lambda *_a: (restore(), sys.exit(2)))
    rc = None
    try:
        with open(path, "wb") as f:
            f.write(mutated)
        rc, full_out, timed_out = run_cmd(opts.cmd, cwd, opts.timeout, full=True)
        res["tail"] = full_out.strip().splitlines()[-5:]
        if timed_out:
            res["reason"] = "時間切れ（試験が {} 秒で終わらない）".format(opts.timeout)
    finally:
        restore()
        for s, h in old.items():
            signal.signal(s, h)
    with open(path, "rb") as f:
        res["restored"] = sha(f.read()) == sha(original)
    if not res["restored"]:
        res.update(result="unmeasurable", reason="元に戻せなかった。退避: {}".format(backup))
        return 2, res
    shutil.rmtree(os.path.dirname(backup), ignore_errors=True)
    res["test_exit"] = rc
    if rc is None:
        res["result"] = "unmeasurable"
        return 2, res
    if rc != 0:
        if expect is not None:
            res["expect"] = opts.expect
            if not expect.search(full_out):
                # 赤だが狙った拒否の文面が出ていない＝別の理由（引数の誤り・import の失敗など）で赤
                res.update(result="killed_other", reason="赤だが出力に --expect-stderr `{}` が無い（別の理由で赤）".format(opts.expect))
                return 1, res
        res["result"] = "killed"
        return 0, res
    res["result"] = "survived"
    return 1, res


def line_of(res):
    word = {"killed": "赤になった（守りを測っている）", "survived": "緑のまま（守りを測っていない）",
            "unmeasurable": "測れない", "killed_other": "赤だが理由が違う（狙った守りを測ったと言えない）"}.get(res["result"], "?")
    return "mutation: {} の `{}` → `{}` / 試験 `{}` exit {} / 元に戻した {} → {}{}".format(
        res["file"], res["from"], res["to"], res["cmd"],
        "?" if res["test_exit"] is None else res["test_exit"],
        {True: "✅", False: "❌", None: "-"}[res["restored"]], word,
        "（{}）".format(res["reason"]) if res.get("reason") else "")


# ───────────────────────── self-test ─────────────────────────

def self_test():
    results = []

    def case(name, ok, detail=""):
        results.append((name, bool(ok), detail))

    me = os.path.abspath(__file__)

    def cli(args, cwd):
        r = subprocess.run([sys.executable, me] + args, cwd=cwd, capture_output=True, text=True, check=False)
        return r.returncode, r.stdout + r.stderr

    with tempfile.TemporaryDirectory() as T:
        src = os.path.join(T, "guard.py")
        body = "def allowed(user):\n    if not user:\n        return False\n    return True\n"
        with open(src, "w", encoding="utf-8") as f:
            f.write(body)
        test = "{} -c \"import guard,sys; sys.exit(0 if guard.allowed('') is False else 1)\"".format(sys.executable)

        rc, out = cli(["--file", src, "--from", "return False", "--to", "return True", "--cmd", test, "--cwd", T], T)
        case("守りを外して試験が赤 → exit 0（killed）", rc == 0 and "赤になった" in out, out)
        with open(src, encoding="utf-8") as f:
            case("試験の後に元の内容へ戻っている", f.read() == body)

        weak = "{} -c \"import guard\"".format(sys.executable)
        rc, out = cli(["--file", src, "--from", "return False", "--to", "return True", "--cmd", weak, "--cwd", T], T)
        case("試験が守りを測っていない → exit 1（survived）", rc == 1 and "緑のまま" in out, out)
        with open(src, encoding="utf-8") as f:
            case("survived の後も元に戻っている", f.read() == body)

        rc, out = cli(["--file", src, "--from", "no-such-text", "--to", "x", "--cmd", test, "--cwd", T], T)
        case("--from が無い → exit 2（測れない・合格と言わない）", rc == 2 and "測れない" in out, out)

        rc, out = cli(["--file", src, "--from", "return", "--to", "pass  #", "--cmd", test, "--cwd", T], T)
        case("--from が複数回 → exit 2 で --nth を案内", rc == 2 and "--nth" in out, out)

        rc, out = cli(["--file", src, "--from", "return", "--to", "return not", "--nth", "1",
                       "--cmd", test, "--cwd", T, "--json"], T)
        js = json.loads(out.strip().splitlines()[-1]) if out.strip() else {}
        case("案内どおり --nth 1 を付けると当てられ、--json で結果が読める",
             rc == 0 and js.get("result") == "killed" and js.get("restored") is True, out)

        rc, out = cli(["--file", os.path.join(T, "nowhere.py"), "--from", "a", "--to", "b", "--cmd", "true"], T)
        case("file が無い → exit 2", rc == 2, out)

        slow = "{} -c \"import time; time.sleep(5)\"".format(sys.executable)
        rc, out = cli(["--file", src, "--from", "return False", "--to", "return True", "--cmd", slow,
                       "--cwd", T, "--timeout", "1"], T)
        with open(src, encoding="utf-8") as f:
            back = f.read() == body
        case("試験が時間切れ → exit 2 で、元に戻っている", rc == 2 and "時間" in out and back, out)

        # 試験が file を消しても元に戻す（戻ったかを hash で確かめる）
        rm = "! grep -q 'return False' guard.py && {{ rm -f guard.py; exit 1; }} || {}".format(test)
        rc, out = cli(["--file", src, "--from", "return False", "--to", "return True", "--cmd", rm, "--cwd", T], T)
        with open(src, encoding="utf-8") as f:
            case("試験が file を消しても元に戻し、hash 一致を確かめる", f.read() == body and "✅" in out, out)

        # 変異が 0 文字（--from == --to）を「緑のまま＝見逃し」と数えない
        rc, out = cli(["--file", src, "--from", "return False", "--to", "return False", "--cmd", weak, "--cwd", T], T)
        case("置き換えても内容が変わらない → exit 2（変異を作れなかった・exit 1 と混ぜない）",
             rc == 2 and "変異を作れなかった" in out, out)

        # 元から赤い試験は、変異の赤と混ぜない（依存不足・誤記・既存の失敗）
        rc, out = cli(["--file", src, "--from", "return False", "--to", "return True", "--cmd", "exit 3", "--cwd", T], T)
        case("元のままで試験が赤 → exit 2（killed と数えない）", rc == 2 and "元のままで" in out and "赤になった" not in out, out)
        # 時間切れの時は孫まで止める（戻した後に背景の孫が file を書き換えない）
        bg = ("! grep -q 'return False' guard.py && {{ ( sleep 2; echo tampered > guard.py ) >/dev/null 2>&1 & sleep 30 >/dev/null 2>&1; }} || {}"
              .format(test))
        rc, out = cli(["--file", src, "--from", "return False", "--to", "return True", "--cmd", bg,
                       "--cwd", T, "--timeout", "1"], T)
        import time
        time.sleep(3)
        with open(src, encoding="utf-8") as f:
            case("時間切れで process group ごと止め、背景の孫が戻した file を書き換えない",
                 rc == 2 and f.read() == body, out)

        # --expect-stderr（C-029）: 赤の理由の文面まで照合する。block（別の理由で赤）・pass（狙った理由で赤）・
        # 案内した代替（文面を正しく書き直すと通る）の 3 側
        why = ("{} -c \"import guard,sys; ok = guard.allowed('') is False; "
               "print('拒否: 空の利用者' if ok else '通して' + 'しまった: 空の利用者', file=sys.stderr); sys.exit(0 if ok else 1)\""
               .format(sys.executable))
        rc, out = cli(["--file", src, "--from", "return False", "--to", "return True", "--cmd", why, "--cwd", T,
                       "--expect-stderr", "通してしまった: 空の利用者"], T)
        case("--expect-stderr が当たる赤 → exit 0（狙った守りで赤）", rc == 0 and "赤になった" in out, out)
        # 別の理由で赤: 変異で import が壊れる（構文誤り）→ 赤だが文面が出ない（3.13 以降は traceback に -c の
        # 本文が出るので、期待の文面は連結で組み、本文の字面に当たらないようにしてある）
        rc, out = cli(["--file", src, "--from", "return False", "--to", "return (", "--cmd", why, "--cwd", T,
                       "--expect-stderr", "通してしまった: 空の利用者", "--json"], T)
        js = json.loads(out.strip().splitlines()[-1]) if out.strip() else {}
        case("赤でも理由の文面が当たらない → exit 1（killed_other・別の理由で赤）",
             rc == 1 and js.get("result") == "killed_other" and js.get("restored") is True, out)
        with open(src, encoding="utf-8") as f:
            case("killed_other の後も元に戻っている", f.read() == body)
        rc, out = cli(["--file", src, "--from", "return False", "--to", "return True", "--cmd", why, "--cwd", T,
                       "--expect-stderr", "存在しない文面"], T)
        case("文面を誤って書くと exit 1（緑扱いにしない）", rc == 1 and "理由が違う" in out, out)
        rc, out = cli(["--file", src, "--from", "return False", "--to", "return True", "--cmd", why, "--cwd", T,
                       "--expect-stderr", "("], T)
        case("壊れた正規表現 → exit 2（測れない）", rc == 2 and "正規表現" in out, out)

    n_ok = sum(1 for _, ok, _ in results if ok)
    for name, ok, detail in results:
        print("  {} {}".format("✅" if ok else "❌", name))
        if not ok and detail:
            print("     " + detail.strip().replace("\n", "\n     ")[:600])
    print("\nself-test: {}/{} passed".format(n_ok, len(results)))
    return 0 if n_ok == len(results) else 1


def main(argv=None):
    p = argparse.ArgumentParser(prog="mutation-check.py",
                                description="置き換え → 試験 → 元に戻す → 赤だったか を 1 件ずつ確かめる")
    p.add_argument("--self-test", action="store_true")
    p.add_argument("--file")
    p.add_argument("--from", dest="from_")
    p.add_argument("--to", default="")
    p.add_argument("--cmd")
    p.add_argument("--nth", type=int)
    p.add_argument("--cwd")
    p.add_argument("--timeout", type=int, default=900)
    p.add_argument("--expect-stderr", "--expect-output", dest="expect",
                   help="変異で赤になった出力（stdout+stderr）に当たるべき正規表現（拒否の理由の文面）")
    p.add_argument("--json", action="store_true")
    opts = p.parse_args(argv)
    if opts.self_test:
        return self_test()
    if not (opts.file and opts.from_ is not None and opts.cmd):
        p.error("--file と --from と --cmd が要る")
    rc, res = run(opts)
    print(line_of(res))
    if opts.json:
        print(json.dumps(res, ensure_ascii=False))
    return rc


if __name__ == "__main__":
    sys.exit(main())
