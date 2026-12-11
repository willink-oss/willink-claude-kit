#!/bin/bash
# =============================================================
# pre-bash-trim-output.sh — PreToolUse hook（Bash）・advisory（止めない）・consumer が opt-in
#
# テスト・ビルドのような長い出力のコマンドを、失敗らしい行と末尾だけを返す形に書き換える。
# 全文はファイルに残し、在処を出力の頭に書く。終了コードは元のまま（合否を変えない）。
#
# なぜ在るか（2026-12-01・トークン消費を抑えつつ品質を保つ・uragawa #2102）:
#   Bash の結果は丸ごと文脈に入り、その後の全ターンで読み直される。数千行のテストの出力の大半は
#   通った行で、要るのは失敗の行と要約だけ。Claude Code の文書（Manage costs effectively）も
#   PreToolUse の updatedInput でテストの出力を絞る形を勧めている。ただし末尾だけに切ると、
#   途中の失敗の行が消えて品質が落ちるので、失敗らしい行を先に残し、全文の在処を必ず書く。
#
# 有効にする（consumer）: <project>/.claude/token-diet.json
#   {"trim_output": {"commands": ["npm test", "npx vitest run", "pytest"], "tail": 80, "max_fail_lines": 40}}
#   ファイルが無ければ何もしない（既定は切）。
#
# 書き換える条件（全部を満たす時だけ）:
#   - コマンドが commands のどれかで始まる（その後は空白か終わり）
#   - シェルの区切りやつなぎ（; & | < > ` $( 改行）を含まない（自分で絞っているコマンド・複合のコマンドは触らない）
#   - 先頭が環境変数の代入でない
#
# Exit: 常に 0（advisory・fail-open）
# Self-test: bash pre-bash-trim-output.sh --self-test
# =============================================================
set -uo pipefail

SCRIPT_DIR="$(cd "$(dirname "$0")" && pwd)"

_project_dir() {
  if [ -n "${CLAUDE_PROJECT_DIR:-}" ]; then printf '%s' "$CLAUDE_PROJECT_DIR"; return; fi
  git rev-parse --show-toplevel 2>/dev/null || pwd
}

_rewrite() { # stdin = hook JSON, $1 = project dir → 書き換えた hook 出力 / 空
  # heredoc が python の stdin を使うので、hook の JSON は環境変数で渡す
  HOOK_INPUT="$(cat)" python3 - "$1" "$SCRIPT_DIR/_trim-run.sh" <<'PY' 2>/dev/null
import json, os, re, shlex, sys
proj, runner = sys.argv[1], sys.argv[2]
try:
    d = json.loads(os.environ.get("HOOK_INPUT", ""))
    cfg = json.load(open(os.path.join(proj, ".claude", "token-diet.json"), encoding="utf-8"))["trim_output"]
except Exception:
    sys.exit(0)
if d.get("tool_name") != "Bash":
    sys.exit(0)
ti = d.get("tool_input") or {}
cmd = (ti.get("command") or "").strip()
if not cmd or re.search(r"[;&|<>`\n]|\$\(", cmd) or "_trim-run.sh" in cmd:
    sys.exit(0)
prefixes = [p.strip() for p in cfg.get("commands", []) if isinstance(p, str) and p.strip()]
if not any(cmd == p or cmd.startswith(p + " ") for p in prefixes):
    sys.exit(0)
try:
    tail = max(10, int(cfg.get("tail", 80)))
    maxf = max(5, int(cfg.get("max_fail_lines", 40)))
except (TypeError, ValueError):
    sys.exit(0)
log_dir = os.path.join(proj, ".claude", "logs", "out")
new = "bash %s %s %d %d %s" % (shlex.quote(runner), shlex.quote(log_dir), tail, maxf, shlex.quote(cmd))
ti = dict(ti); ti["command"] = new
print(json.dumps({"hookSpecificOutput": {"hookEventName": "PreToolUse", "updatedInput": ti}}, ensure_ascii=False))
PY
}

_self_test() {
  _self="$SCRIPT_DIR/$(basename "$0")"
  command -v python3 >/dev/null 2>&1 || { echo "❗ python3 が無い — 判定できない（検査不成立）" >&2; return 2; }
  _tmp=$(mktemp -d); _p=0; _f=0
  mkdir -p "$_tmp/.claude"
  printf '%s' '{"trim_output":{"commands":["npm test","pytest"],"tail":10,"max_fail_lines":5}}' > "$_tmp/.claude/token-diet.json"
  _t() { # <label> <want: rewrite|keep> <json> [project]
    _out=$(printf '%s' "$3" | CLAUDE_PROJECT_DIR="${4:-$_tmp}" bash "$_self" 2>/dev/null); _rc=$?
    _got=keep; printf '%s' "$_out" | grep -q 'updatedInput' && _got=rewrite
    if [ "$_rc" = "0" ] && [ "$_got" = "$2" ]; then _p=$((_p+1)); echo "  ✅ $1"
    else _f=$((_f+1)); echo "  ❌ $1（期待 $2・exit 0 / 実際 $_got・exit $_rc）"; fi
  }
  _ok() { if [ "$2" = "1" ]; then _p=$((_p+1)); echo "  ✅ $1"; else _f=$((_f+1)); echo "  ❌ $1"; fi; }
  # 書き換える側
  _t "[rewrite] 登録したコマンドそのもの" rewrite '{"tool_name":"Bash","tool_input":{"command":"npm test"}}'
  _t "[rewrite] 登録したコマンドに引数" rewrite '{"tool_name":"Bash","tool_input":{"command":"pytest -q tests/test_a.py"}}'
  # 触らない側
  _t "[keep] 設定が無いリポ（既定は切）" keep '{"tool_name":"Bash","tool_input":{"command":"npm test"}}' "$_tmp/none"
  _t "[keep] 登録していないコマンド" keep '{"tool_name":"Bash","tool_input":{"command":"git status"}}'
  _t "[keep] 前方一致だけ（npm testing）は別物" keep '{"tool_name":"Bash","tool_input":{"command":"npm testing"}}'
  _t "[keep] 自分で絞っている（パイプ）" keep '{"tool_name":"Bash","tool_input":{"command":"npm test | tail -5"}}'
  _t "[keep] 複合のコマンド（&&）" keep '{"tool_name":"Bash","tool_input":{"command":"npm test && echo ok"}}'
  _t "[keep] 置換を含む" keep '{"tool_name":"Bash","tool_input":{"command":"pytest $(cat list)"}}'
  _t "[keep] Bash 以外" keep '{"tool_name":"Write","tool_input":{"command":"npm test"}}'
  _t "[keep] JSON でない入力でも止めない（exit 0）" keep 'not-json'
  # 書き換えた後のコマンドを本当に走らせる: 失敗の行は残り・終了コードは元のまま・全文が残る
  _gen="$_tmp/gen.sh"
  printf '%s\n' 'for i in $(seq 1 200); do echo "ok $i"; done; echo "FAIL test_x: AssertionError at line 3"; for i in $(seq 1 50); do echo "ok b$i"; done; exit 3' > "$_gen"
  _o=$(bash "$SCRIPT_DIR/_trim-run.sh" "$_tmp/logs" 10 5 "bash $_gen"); _rc=$?
  _ok "[run] 元の終了コード（3）をそのまま返す" "$([ "$_rc" = 3 ] && echo 1)"
  _ok "[run] 途中の失敗の行が残る（末尾だけに切らない）" "$(printf '%s' "$_o" | grep -q 'FAIL test_x' && echo 1)"
  _ok "[run] 通った行の大半は出さない（251 行 → 30 行未満）" "$([ "$(printf '%s\n' "$_o" | wc -l | tr -d ' ')" -lt 30 ] && echo 1)"
  _lf=$(printf '%s' "$_o" | sed -n 's/.*全文: \([^ ]*\.log\).*/\1/p' | head -1)
  _ok "[run] 全文がファイルに残り、在処を書く" "$([ -n "$_lf" ] && [ "$(wc -l < "$_lf" | tr -d ' ')" = 251 ] && echo 1)"
  # 案内どおり: 短い出力はそのまま全部出す（切らない）
  _o=$(bash "$SCRIPT_DIR/_trim-run.sh" "$_tmp/logs" 10 5 "echo one; echo two"); _rc=$?
  _ok "[alt] 短い出力は全部そのまま・exit 0" "$([ "$_rc" = 0 ] && [ "$_o" = "$(printf 'one\ntwo')" ] && echo 1)"
  # 書き換えたコマンドを bash で走らせても同じ結果（引用が壊れない）
  _cmd=$(printf '%s' '{"tool_name":"Bash","tool_input":{"command":"pytest -k \"a b\""}}' | CLAUDE_PROJECT_DIR="$_tmp" bash "$_self" | python3 -c 'import json,sys; print(json.load(sys.stdin)["hookSpecificOutput"]["updatedInput"]["command"])')
  mkdir -p "$_tmp/bin"; printf '#!/bin/sh\nprintf "%%s|" "$@"\n' > "$_tmp/bin/pytest"; chmod +x "$_tmp/bin/pytest"
  _o=$(PATH="$_tmp/bin:$PATH" bash -c "$_cmd")
  _ok "[run] 引用つきの引数がそのまま届く" "$([ "$_o" = "-k|a b|" ] && echo 1)"
  rm -rf "$_tmp"
  echo "self-test(pre-bash-trim-output): $((_p+_f)) 件のうち ${_p} 件 passed / ${_f} 件 failed"
  [ $((_p+_f)) -ge 16 ] || { echo "❌ 件数が下限 16 を割った" >&2; return 1; }
  [ "$_f" -eq 0 ]
}
if [ "${1:-}" = "--self-test" ]; then
  _self_test
  exit $?
fi

command -v python3 >/dev/null 2>&1 || exit 0
INPUT=$(cat)
OUT=$(printf '%s' "$INPUT" | _rewrite "$(_project_dir)")
[ -n "$OUT" ] || exit 0
"$SCRIPT_DIR/_advisory-log.sh" pre-bash-trim-output "trim-output" 2>/dev/null || true
printf '%s\n' "$OUT"
exit 0
