#!/bin/bash
# =============================================================
# _trim-run.sh — pre-bash-trim-output.sh が書き換えたコマンドの中身を走らせる補助（hook ではない）
#
# 使い方: bash _trim-run.sh <log_dir> <tail> <max_fail_lines> <command>
#   <command> を bash -c で走らせ、全出力を <log_dir>/<時刻>-<pid>.log に残す。
#   出力が tail + max_fail_lines 行以内なら全部をそのまま出す。超えたら
#     1) 失敗らしい行（error・fail・✗・Traceback など）を行番号つきで最大 max_fail_lines 行
#     2) 末尾の tail 行
#     3) 全文の在処と行数
#   を出す。終了コードは元のコマンドのまま返す（合否を変えない・品質の線）。
# =============================================================
set -u
LOG_DIR="$1"; TAIL="$2"; MAXF="$3"; CMD="$4"
mkdir -p "$LOG_DIR" 2>/dev/null || LOG_DIR="${TMPDIR:-/tmp}"
LOG="$LOG_DIR/$(date +%Y%m%d-%H%M%S)-$$.log"
bash -c "$CMD" >"$LOG" 2>&1
RC=$?
N=$(wc -l <"$LOG" | tr -d ' ')
if [ "$N" -le $((TAIL + MAXF)) ]; then
  cat "$LOG"
  rm -f "$LOG"
  exit "$RC"
fi
PAT='(^|[^A-Za-z])(ERROR|Error|error|FAIL|FAILED|Failed|failed|failing|panic|Traceback|Exception|AssertionError|✗|✘|×|❌|not ok)([^A-Za-z]|$)'
FAILN=$(grep -cE "$PAT" "$LOG" || true)
echo "[trim-output] 全 ${N} 行のうち、失敗らしい行（${FAILN} 行・最大 ${MAXF}）と末尾 ${TAIL} 行だけを出す。全文: ${LOG}"
if [ "${FAILN:-0}" -gt 0 ]; then
  echo "── 失敗らしい行（行番号: 中身）──"
  grep -nE "$PAT" "$LOG" | head -n "$MAXF"
  [ "$FAILN" -gt "$MAXF" ] && echo "…（ほか $((FAILN - MAXF)) 行。全文で grep -n する）"
fi
echo "── 末尾 ${TAIL} 行 ──"
tail -n "$TAIL" "$LOG"
echo "[trim-output] exit ${RC}（元のコマンドの終了コード）"
exit "$RC"
