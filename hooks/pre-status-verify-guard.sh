#!/bin/bash
# =============================================================
# pre-status-verify-guard.sh — UserPromptSubmit hook
# 状態報告 / 進捗 / PR 状態 / 死活を要求するプロンプトを検出したら、
# live-state 実測チェックリストを additionalContext として Claude に注入する。
# 「文書ベースの状態推定」ミス (common-mistakes.md・8 例) の再発防止。
#
# 設計判断 (2026-06-01):
#   - Stop hook (post-message PR-state check) は block(exit 2) でしか model に
#     feedback できず、過検出でワークフローを止める risk が高い → 不採用。
#   - UserPromptSubmit + additionalContext は fail-open の advisory で、
#     over-fire しても「数行の reminder が context に入るだけ」= 副作用ほぼゼロ。
#     失敗が起きる瞬間 (= 状態を聞かれた時) に正確に発火する。
#
# Exit: 常に 0 (fail-open, advisory only — 絶対にブロックしない)
# Portable: macOS BSD grep ERE 互換 (-P / Perl エスケープ不使用)
# 2026-12-11: 拾う語を「状態の報告の依頼」だけに絞り、足す文を 1 行にした（uragawa #2726）
# =============================================================
set -uo pipefail

# --- Dependency check (fail-open) ---
if ! command -v jq >/dev/null 2>&1; then
  exit 0
fi

# --- self-test: 当たる側・当たらない側の両方を本体の判定で確かめる ---
if [ "${1:-}" = "--self-test" ]; then
  me="$0"; fail=0
  t() { # $1=期待(hit|miss) $2=prompt
    out=$(jq -nc --arg p "$2" '{prompt:$p}' | ADVISORY_LOG_FILE=/dev/null bash "$me")
    if [ -n "$out" ]; then got=hit; else got=miss; fi
    if [ "$got" = "$1" ]; then echo "ok   $1 $2"; else echo "NG   want=$1 got=$got $2"; fail=1; fi
  }
  t hit  "いまの進捗状況を教えて"
  t hit  "standup をお願い"
  t hit  "PR の状態は"
  t hit  "サーバー動いてる？"
  t hit  "#123 はどうなった"
  t miss "記事の下書きを書いて"
  t miss "料金プランのページを直して"
  t miss "残りのテストを足して"
  t miss "状態遷移の図を作って"
  t miss "フォロワー向けの投稿を作る"
  t miss ""
  [ "$fail" -eq 0 ] && echo "self-test: ok" || echo "self-test: NG"
  exit "$fail"
fi

# --- Read hook JSON from stdin ---
INPUT=$(cat)
PROMPT=$(printf '%s' "$INPUT" | jq -r '.prompt // empty' 2>/dev/null)

# 空プロンプトはスキップ
[ -z "$PROMPT" ] && exit 0

# --- 状態の報告を求めるプロンプトだけを拾う (BSD ERE 互換) ---
# 2026-12-11 に絞った（uragawa #2726・記事 "Unhobbling Agent Harnesses" の「確かめの儀式」）:
#   前は「状況・残り・下書き・料金・プラン・動いて…」の 50 語近くのどれか 1 つで発火し、
#   日本語の運用の依頼のほぼ全部に確かめの手順が足されていた。今のモデルは状態を答える前に自分で測るので、
#   毎回の念押しは読む量を増やすだけ。はっきり状態の報告を求める時だけに絞る:
#   - STRONG: それだけで状態の報告の依頼と分かる語（朝会・死活・PR の状態 など）
#   - WEAK:   状態を指す語（状況・進捗 など）で、かつ尋ねる・報告を求める形（教えて・報告・？ など）がある時
STRONG_RE='standup|スタンドアップ|朝会|週次報告|死活|uptime|デプロイ状態|公開状態|リリース状態|PR の状態|PR 一覧|open PR|どうなって|どうなった'
WEAK_RE='状況|状態|ステータス|進捗|稼働|動いてる|生きてる|マージ済|デプロイ済|公開済'
ASK_RE='教えて|報告|まとめて|知らせ|見せて|確認して|どう|\?|？'

matches() {
  printf '%s' "$1" | grep -qiE "$STRONG_RE" && return 0
  printf '%s' "$1" | grep -qiE "$WEAK_RE" && printf '%s' "$1" | grep -qiE "$ASK_RE" && return 0
  return 1
}

if matches "$PROMPT"; then
  REMINDER='[pre-status-verify-guard] 状態は文書でなく今の実物で答える（PR は gh、サービスは curl か gh api）。前に測った結果を写す時も測り直す。測れなかった物は 0 件と書かず「不明」にする。'
  "$(dirname "$0")/_advisory-log.sh" pre-status-verify-guard "live-state-required" || true
  # additionalContext は jq で構築 → JSON 妥当性を保証 (format 起因の握りつぶし防止)
  jq -nc --arg ctx "$REMINDER" \
    '{hookSpecificOutput:{hookEventName:"UserPromptSubmit",additionalContext:$ctx}}'
fi

exit 0
