#!/bin/bash
# =============================================================
# pre-coordinate-click.sh — PreToolUse hook（computer use / ブラウザ操作）・advisory
#
# 座標でクリックしようとしている時に、押す前に 1 行の注意をモデルへ返す。止めない。
#
# なぜ在るか（2026-11-10 M-027 / K-030）:
#   記事の編集画面の「公開に進む」と、遷移先の公開設定画面の「投稿する」が同じ座標に
#   描かれていた。座標クリック 1 回で遷移と公開が続けて起き、人の承認の前に記事が公開された。
#   要素の ref（参照）で押していれば起きなかった。
#
# なぜ止めないか:
#   PreToolUse の hook は画面を見られない（その座標に何があるか・URL も分からない）。
#   止めると、外部に届かない普通のクリックまで全部止まり、回避が常態化する。
#   そこで「座標で押す」という指し方だけを見て、押す前に注意を返し、発火を数える
#   （_advisory-log.sh・advisory→blocking の昇格の判断材料）。post-tool-log.sh も
#   押した後の指し方（click_mode）を記録している。
#
# 対象: tool_name に computer を含むツール（claude-in-chrome の computer・computer use の
#   computer_*_click など）で、クリック系の操作に coordinate があり ref が無いもの。
#
# Exit: 常に 0（advisory・fail-open。hooks.json でも onFailure を block にしない）
# Self-test: bash pre-coordinate-click.sh --self-test（注意を出す側 / 出さない側 / 案内どおり ref で押す側）
# =============================================================
set -uo pipefail

SCRIPT_DIR="$(cd "$(dirname "$0")" && pwd)"

_judge() { # stdin = hook JSON → "coordinate" / ""
  python3 -c '
import json, sys
try:
    d = json.load(sys.stdin)
except ValueError:
    sys.exit(0)
name = d.get("tool_name") or ""
ti = d.get("tool_input") or {}
if "computer" not in name or not isinstance(ti, dict):
    sys.exit(0)
action = str(ti.get("action") or "")
is_click = "click" in action.lower() or name.lower().endswith("click")
has_ref = bool(ti.get("ref"))
has_coord = ti.get("coordinate") is not None or (ti.get("x") is not None and ti.get("y") is not None)
if is_click and has_coord and not has_ref:
    print("coordinate")
' 2>/dev/null
}

_cc_self_test() {
  _self="$SCRIPT_DIR/$(basename "$0")"
  command -v python3 >/dev/null 2>&1 || { echo "❗ python3 が無い — 判定できない（検査不成立）" >&2; return 2; }
  _p=0; _f=0
  _t() { # <label> <want: warn|quiet> <json>
    _out=$(printf '%s' "$3" | ADVISORY_LOG_FILE="${TMPDIR:-/tmp}/pcc-selftest-$$.jsonl" bash "$_self" 2>/dev/null); _rc=$?
    _got=quiet; printf '%s' "$_out" | grep -q 'additionalContext' && _got=warn
    if [ "$_rc" = "0" ] && [ "$_got" = "$2" ]; then _p=$((_p+1)); echo "  ✅ $1"
    else _f=$((_f+1)); echo "  ❌ $1（期待 $2・exit 0 / 実際 $_got・exit $_rc）"; fi
  }
  # 注意を出す側
  _t "[warn] Chrome の computer を座標で left_click" warn '{"tool_name":"mcp__claude-in-chrome__computer","tool_input":{"action":"left_click","coordinate":[640,410]}}'
  _t "[warn] computer use の computer_left_click を座標で" warn '{"tool_name":"mcp__remote-devices__computer_left_click","tool_input":{"coordinate":[10,20]}}'
  _t "[warn] double_click も座標なら注意" warn '{"tool_name":"mcp__claude-in-chrome__computer","tool_input":{"action":"double_click","coordinate":[1,2]}}'
  # 出さない側
  _t "[quiet] スクリーンショットは対象外" quiet '{"tool_name":"mcp__claude-in-chrome__computer","tool_input":{"action":"screenshot"}}'
  _t "[quiet] 文字入力は対象外" quiet '{"tool_name":"mcp__claude-in-chrome__computer","tool_input":{"action":"type","text":"x"}}'
  _t "[quiet] computer 以外のツール" quiet '{"tool_name":"Bash","tool_input":{"command":"echo click"}}'
  _t "[quiet] JSON でない入力でも止めない（exit 0）" quiet 'not-json'
  # 案内どおりの代替手順（ref で押す）
  _t "[alt] 案内どおり ref で押すと注意は出ない" quiet '{"tool_name":"mcp__claude-in-chrome__computer","tool_input":{"action":"left_click","ref":"ref_12"}}'
  _t "[alt] ref と座標の両方があれば ref で押すとみなす" quiet '{"tool_name":"mcp__claude-in-chrome__computer","tool_input":{"action":"left_click","ref":"ref_3","coordinate":[1,2]}}'
  rm -f "${TMPDIR:-/tmp}/pcc-selftest-$$.jsonl"
  echo "self-test(pre-coordinate-click): $((_p+_f)) 件のうち ${_p} 件 passed / ${_f} 件 failed"
  [ $((_p+_f)) -ge 9 ] || { echo "❌ 件数が下限 9 を割った" >&2; return 1; }
  [ "$_f" -eq 0 ]
}
if [ "${1:-}" = "--self-test" ]; then
  _cc_self_test
  exit $?
fi

command -v python3 >/dev/null 2>&1 || exit 0
INPUT=$(cat)
[ "$(printf '%s' "$INPUT" | _judge)" = "coordinate" ] || exit 0

"$SCRIPT_DIR/_advisory-log.sh" pre-coordinate-click "coordinate-click" || true
MSG='[pre-coordinate-click] 座標でクリックしようとしている。外部に届く画面（投稿・送信・公開・購入・削除）なら座標で押さない: find / read_page で要素の ref を取り、ref で押す。遷移の後に同じ座標へ不可逆のボタンが来ることがある。ネイティブの確認ダイアログは文面を読んで照合してから受け入れる。外部に届かない画面なら、このまま続けてよい。'
python3 -c 'import json,sys; print(json.dumps({"hookSpecificOutput":{"hookEventName":"PreToolUse","additionalContext":sys.argv[1]}}, ensure_ascii=False))' "$MSG"
exit 0
