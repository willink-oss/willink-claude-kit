#!/bin/bash
# =============================================================
# session-end-check.sh — SessionEnd hook・advisory（止めない）
#
# セッションの終わりに「取りこぼし」を 1 回だけ数えて知らせる:
#   1. 全 worktree の未 commit（dirty）
#   2. 全ローカルブランチの「どの remote にも無い commit」（未 push）
#   3. transcript の訂正の合図と hook の BLOCKED の数（ミスの記録の候補）
#
# なぜ在るか（2026-11-10 A-005・運営リポの post-session-check / unpushed-work-scan の汎用部）:
#   別セッションがローカルの main に 8 commit を積んだまま push せずに終わり、git status は clean、
#   worktree の未 commit の走査も 0 件、開始時の ahead/behind も 0/0 で、既存の検査 3 種を
#   すり抜けた。端末が飛べば戻せない状態が 2.5 時間続いた。
#
# 出し方: 分母つき（worktree N 本・ブランチ M 本のうち）。取得に失敗した値は 0 件にせず ❓ にする。
#   squash で merge したブランチは remote から消えると「未 push」に出る。消してよいかは PR の state で
#   確かめる（このフックは読むだけで、push も削除もしない）。
#   訂正の合図の語は SESSION_END_CORRECTION_RE で差し替えられる。
#
# Exit: 常に 0（SessionEnd は止められない・fail-open）
# Self-test: bash session-end-check.sh --self-test（出す側 / 出さない側 / 案内どおり push すると消える側）
# =============================================================
set -uo pipefail

SCRIPT_DIR="$(cd "$(dirname "$0")" && pwd)"

_project_dir() {
  if [ -n "${CLAUDE_PROJECT_DIR:-}" ]; then printf '%s' "$CLAUDE_PROJECT_DIR"; return; fi
  git rev-parse --show-toplevel 2>/dev/null || pwd
}

# 走査本体: <repo> → 報告を stdout へ（何も無ければ空）
_scan() {
  repo="$1"; transcript="${2:-}"
  git -C "$repo" rev-parse --git-dir >/dev/null 2>&1 || return 0
  report=""
  # 1. worktree ごとの未 commit
  wts=$(git -C "$repo" worktree list --porcelain 2>/dev/null | sed -n 's/^worktree //p')
  n_wt=0; dirty=""
  while IFS= read -r wt; do
    [ -n "$wt" ] || continue
    n_wt=$((n_wt+1))
    [ -d "$wt" ] || { dirty="${dirty}  ❓ ${wt}（ディレクトリが無い・prune 待ち？）"$'\n'; continue; }
    if ! st=$(git -C "$wt" status --porcelain 2>/dev/null); then
      dirty="${dirty}  ❓ ${wt}（status が取れない）"$'\n'; continue
    fi
    c=$(printf '%s' "$st" | grep -c . || true)
    [ "${c:-0}" -gt 0 ] && dirty="${dirty}  - ${wt}: 未 commit ${c} ファイル"$'\n'
  done <<EOF
$wts
EOF
  # 2. どの remote にも無い commit（ローカルブランチごと）
  brs=$(git -C "$repo" for-each-ref --format='%(refname:short)' refs/heads/ 2>/dev/null)
  n_br=0; unpushed=""
  while IFS= read -r b; do
    [ -n "$b" ] || continue
    n_br=$((n_br+1))
    if ! k=$(git -C "$repo" rev-list --count "refs/heads/$b" --not --remotes 2>/dev/null); then
      unpushed="${unpushed}  ❓ ${b}（数えられない）"$'\n'; continue
    fi
    [ "${k:-0}" -gt 0 ] && unpushed="${unpushed}  - ${b}: どの remote にも無い commit ${k} 本"$'\n'
  done <<EOF
$brs
EOF
  [ "$n_wt" -gt 0 ] || report="${report}  ❓ worktree を 1 本も数えられない（git worktree list の失敗）"$'\n'
  [ -n "$dirty" ] && report="${report}[未 commit]（worktree ${n_wt} 本のうち）"$'\n'"${dirty}"
  [ -n "$unpushed" ] && report="${report}[未 push]（ローカルブランチ ${n_br} 本のうち・squash で merge 済みなら PR の state で確かめてから消す）"$'\n'"${unpushed}"
  # 3. 訂正の合図と BLOCKED（transcript がある時だけ）
  if [ -n "$transcript" ] && [ -f "$transcript" ]; then
    re="${SESSION_END_CORRECTION_RE:-訂正|間違|違います|誤り|やり直|ではなく|そうじゃない}"
    corr=$(grep '"type":"user"' "$transcript" 2>/dev/null | grep -v 'tool_use_id' | grep -cE "$re" || true)
    blk=$(grep -c 'BLOCKED' "$transcript" 2>/dev/null || true)
    if [ "${corr:-0}" -ge 2 ] || [ "${blk:-0}" -ge 3 ]; then
      report="${report}[振り返り] 訂正の合図 ${corr:-0} 件・hook の BLOCKED ${blk:-0} 件 — 記憶が新しいうちにミスの記録とルールの候補を書く"$'\n'
    fi
  fi
  printf '%s' "$report"
}

_se_self_test() {
  SELF="$SCRIPT_DIR/$(basename "$0")"
  T=$(mktemp -d) || { echo "❗ 一時ディレクトリを作れない（検査不成立）" >&2; return 2; }
  # shellcheck disable=SC2064
  trap "rm -rf '$T'" EXIT
  _p=0; _f=0
  _t() { if [ "$2" = "$3" ]; then _p=$((_p+1)); echo "  ✅ $1"; else _f=$((_f+1)); echo "  ❌ $1（期待 $3 / 実際 $2）"; fi; }
  _run() { printf '{"transcript_path":"%s"}' "${2:-}" | ADVISORY_LOG_FILE="$T/adv.jsonl" CLAUDE_PROJECT_DIR="$1" bash "$SELF" 2>&1; }
  _has() { printf '%s' "$1" | grep -q -- "$2" && echo yes || echo no; }
  git init -q --bare "$T/origin.git"
  ( cd "$T" && git init -q -b main r && cd r && git config user.email t@example.invalid && git config user.name t \
    && git config commit.gpgsign false && echo a > a.txt && git add a.txt && git commit -qm init \
    && git remote add origin "$T/origin.git" && git push -q origin main ) >/dev/null 2>&1
  R="$T/r"
  # 出さない側
  out=$(_run "$R"); _t "[quiet] push 済み・clean なら何も出さない" "${out:-none}" "none"
  out=$(_run "$T/not-a-repo"); _t "[quiet] git でないディレクトリでは何も出さない" "${out:-none}" "none"
  # 出す側
  ( cd "$R" && git worktree add -q -b feat/x "$T/wt" ) >/dev/null 2>&1
  echo dirty > "$T/wt/new.txt"
  ( cd "$R" && echo b > b.txt && git add b.txt && git commit -qm local ) >/dev/null 2>&1
  out=$(_run "$R")
  _t "[warn] 別 worktree の未 commit を名指す" "$(_has "$out" "$T/wt: 未 commit 1")" "yes"
  _t "[warn] main の未 push の commit を名指す" "$(_has "$out" "main: どの remote にも無い commit 1")" "yes"
  _t "[warn] 分母（worktree 2 本）を出す" "$(_has "$out" "worktree 2 本のうち")" "yes"
  printf '{"type":"user","message":"違います"}\n{"type":"user","message":"訂正: ではなく"}\n' > "$T/tr.jsonl"
  out=$(_run "$R" "$T/tr.jsonl")
  _t "[warn] 訂正の合図 2 件で振り返りを出す" "$(_has "$out" "訂正の合図 2 件")" "yes"
  # 案内どおりの代替手順（commit と push をすると消える）
  ( cd "$R" && git push -q origin main && cd "$T/wt" && git add new.txt && git commit -qm wt && git push -q origin feat/x ) >/dev/null 2>&1
  out=$(_run "$R"); _t "[alt] commit と push をすると何も出さない" "${out:-none}" "none"
  _t "[exit] 何を出しても exit 0" "$(_run "$R" >/dev/null; echo $?)" "0"
  echo "self-test(session-end-check): $((_p+_f)) 件のうち ${_p} 件 passed / ${_f} 件 failed"
  [ $((_p+_f)) -ge 8 ] || { echo "❌ 件数が下限 8 を割った" >&2; return 1; }
  [ "$_f" -eq 0 ]
}
if [ "${1:-}" = "--self-test" ]; then
  _se_self_test
  exit $?
fi

INPUT=""
[ -t 0 ] || INPUT=$(cat 2>/dev/null || true)
TRANSCRIPT=""
if [ -n "$INPUT" ] && command -v python3 >/dev/null 2>&1; then
  TRANSCRIPT=$(printf '%s' "$INPUT" | python3 -c 'import json,sys
try: print(json.load(sys.stdin).get("transcript_path") or "")
except Exception: pass' 2>/dev/null)
fi
OUT=$(_scan "$(_project_dir)" "$TRANSCRIPT")
if [ -n "$OUT" ]; then
  "$SCRIPT_DIR/_advisory-log.sh" session-end-check "leftover" || true
  {
    echo "================================================"
    echo " [session-end-check] セッションの取りこぼし"
    echo "================================================"
    printf '%s' "$OUT"
    echo "================================================"
  } >&2
fi
exit 0
