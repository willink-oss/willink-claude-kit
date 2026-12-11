#!/usr/bin/env bash
# =============================================================
# branch-pin-guard.sh — 自分が確認したブランチ以外へコミットさせない
#
# なぜ作ったか（2026-09-04）:
#   ある案件のカバー画像作業で、`git rev-parse --abbrev-ref HEAD` が `main` であることを
#   確認してから作業し、数分後に commit したところ、**別ブランチ
#   （`docs/some-slug-20260904`）に乗った**。原因は checkout の共有:
#   同じ主 checkout で並行セッションが `git switch` していた。
#   実測: 同日 `.claude/logs/2026-09-04-tools.jsonl` の 1,245 行に **4 本の実セッション**が
#   混在していた（＝共有 checkout の並行作業は例外ではなく常態）。
#
#   既存のゲートは、この形を止められなかった:
#     - `stale-base-guard.sh` … origin/main からの behind を見る。ブランチ**名**は
#       表示するだけ（実際 "docs/some-client-… は behind 0 / ahead 2" と正しく出していたが、
#       それは「土台は新しい」という緑の文脈で出るので、誰も異常と読まない）
#     - `session-main-sync.sh` … SessionStart の 1 回だけ。数分後の切替は見えない
#     - `pre-write-collision.sh` … 同一ファイルの衝突は見るが、HEAD の同一性は見ない
#   足りないのは通知ではなく、**「私が見たブランチ」と「いまの HEAD」を突き合わせる段**。
#
# 何を検査するか:
#   セッションごとに「このセッションが作業していたブランチ」を pin として持ち、
#   `git commit` の直前に現在の HEAD と比較する。
#   ⚠️ pin は **セッション単位**（`session_id`）。worktree 単位にすると、
#      並行セッションの switch が pin を上書きしてしまい検知できない。
#   ⚠️ 自分が意図して切り替えたときは pin を更新する（switch/checkout/worktree add を
#      PostToolUse で観測して再 pin）。つまり **自分以外が動かした HEAD だけが残る**。
#   ⚠️ rebase / cherry-pick / merge / bisect の最中は detached になるので skip。
#      （2026-09-04 の復旧手順そのものを塞がないため）
#   ⚠️ ネットワークを叩かない。
#
# usage:
#   printf '%s' "$HOOK_JSON" | scripts/branch-pin-guard.sh --check    # 合否 (exit 0/1)
#   printf '%s' "$HOOK_JSON" | scripts/branch-pin-guard.sh --record   # pin 記録/更新
#   scripts/branch-pin-guard.sh --pin [--session <id>]                # 現在の HEAD を明示的に pin
#   scripts/branch-pin-guard.sh --self-test                           # hermetic
#   BRANCH_PIN_ALLOW=1 で 1 回だけ通す（**理由を commit message に書くこと**）
# =============================================================
set -uo pipefail

# ---- 純粋ロジック（self-test と本番が同じコードパスを通る・原則 P1）----
# verdict <pinned> <current> <pin_exists 0|1> <inprogress 0|1> <allow 0|1>
verdict() {
  pinned="$1"; current="$2"; pin_exists="$3"; inprogress="$4"; allow="$5"
  # rebase/cherry-pick 中は detached が正常なので、pin 比較そのものが無意味
  if [ "$inprogress" = "1" ]; then
    echo "SKIP_INPROGRESS"; return 0
  fi
  if [ "$pin_exists" != "1" ]; then
    echo "SKIP_NO_PIN"; return 0
  fi
  # 測れていない = 通さない（空を「一致」と混ぜない）
  if [ -z "$current" ] || [ -z "$pinned" ]; then
    echo "UNKNOWN"; return 1
  fi
  if [ "$pinned" = "$current" ]; then
    echo "OK"; return 0
  fi
  if [ "$allow" = "1" ]; then
    echo "ALLOWED_OVERRIDE"; return 0
  fi
  echo "MISMATCH"; return 1
}

# ---- 実環境の観測 ----
# `git -C <path> commit` は **別 worktree** を対象にしうる。素朴に cwd の HEAD を
# 測ると「間違った対象を正しく測った」結果になるので、コマンド中の -C を尊重する。
# ⚠️ 配列 + "${arr[@]}" は macOS 標準の bash 3.2 で `set -u` と組み合わせると
#    空配列展開が unbound variable で落ちる。パス文字列 + ラッパ関数にする。
GIT_AT_PATH=""

# 引用符を剥がす。`git -C "/abs/path" commit` は素朴な抽出だと `"/abs/path"` になり
# -d に失敗して cwd へ落ちる（2026-09-08 実測: worktree で commit したのに
# 主 checkout の HEAD を測って block した）。**シェル変数は展開されないので解決できない**
# ——その場合は GIT_AT_PATH を空のままにして cwd を測る（推測しない）。
_strip_quotes() {
  printf '%s' "${1:-}" | sed -e 's/^"\(.*\)"$/\1/' -e "s/^'\(.*\)'\$/\1/"
}

set_git_at_from_cmd() {
  _cmd="${1:-}"
  # (a) `git -C <path>` — 引用の有無どちらも拾う
  _p=$(printf '%s' "$_cmd" | sed -n 's|.*git[[:space:]]\{1,\}-C[[:space:]]\{1,\}\(["'"'"']\{0,1\}[^[:space:]]\{1,\}\).*|\1|p' | head -1)
  _p=$(_strip_quotes "$_p")
  if [ -n "$_p" ] && [ -d "$_p" ]; then
    GIT_AT_PATH="$_p"
    return 0
  fi
  # (b) `cd <path> && git ...` — worktree で作業する正攻法がこの形。
  #     hook の cwd は $CLAUDE_PROJECT_DIR なので、cd を読まないと
  #     「別の checkout を正しく測った」ことになる（ガード自身の推奨手順が通らない原因）。
  _d=$(printf '%s' "$_cmd" | sed -n 's|^[[:space:]]*cd[[:space:]]\{1,\}\(["'"'"']\{0,1\}[^[:space:]&;|]\{1,\}\).*|\1|p' | head -1)
  _d=$(_strip_quotes "$_d")
  if [ -n "$_d" ] && [ -d "$_d" ]; then
    GIT_AT_PATH="$_d"
  fi
}

git_at() {
  if [ -n "$GIT_AT_PATH" ]; then
    git -C "$GIT_AT_PATH" "$@"
  else
    git "$@"
  fi
}

pin_dir() {
  # pin は **セッション単位**。--git-path は linked worktree では
  # `.git/worktrees/<name>/` を返すため、worktree で --pin すると
  # 別の場所に書かれて、主 checkout 側の --check が読まない
  # （2026-09-07 実測: --pin が成功と表示されたのに pin は変わっていなかった）。
  # common dir に固定して、どの worktree から見ても同じ 1 箇所を読む。
  _common=$(git_at rev-parse --path-format=absolute --git-common-dir 2>/dev/null)
  if [ -n "$_common" ]; then
    printf '%s/claude-branch-pin' "$_common"
    return 0
  fi
  git_at rev-parse --git-path claude-branch-pin 2>/dev/null
}

# セッション ID をファイル名に使える形へ（パス脱出を防ぐ）
sanitize() {
  printf '%s' "$1" | tr -c 'A-Za-z0-9._-' '_' | cut -c1-64
}

current_branch() {
  git_at rev-parse --abbrev-ref HEAD 2>/dev/null
}

# `BRANCH_PIN_ALLOW=1 git commit ...` のようにコマンド前置で渡された場合も認める。
# ドキュメントは「BRANCH_PIN_ALLOW=1 で 1 回だけ通す」と書いているのに、hook は
# 自分の環境しか見ないので前置は効かなかった（2026-09-08 実測）。**書いてある逃げ道が
# 効かないと、人は理由を書かずに別の抜け道を探す**ので、書いてあるとおりに動かす。
allow_from_cmd() {
  printf '%s' "${1:-}" | grep -qE '(^|[[:space:]]|;|&&)BRANCH_PIN_ALLOW=(1|true)([[:space:]]|$)'
}

# rebase / cherry-pick / merge / bisect の最中か
in_progress() {
  gitdir=$(git_at rev-parse --absolute-git-dir 2>/dev/null) || { echo 0; return; }
  for m in rebase-merge rebase-apply CHERRY_PICK_HEAD MERGE_HEAD BISECT_LOG REVERT_HEAD; do
    if [ -e "$gitdir/$m" ]; then echo 1; return; fi
  done
  echo 0
}

read_json_field() {
  # $1 = jq フィルタ, $2 = python の式（jq 不在時のフォールバック・SPOF を作らない）
  if command -v jq >/dev/null 2>&1; then
    printf '%s' "$JSON_INPUT" | jq -r "$1 // empty" 2>/dev/null
  elif command -v python3 >/dev/null 2>&1; then
    printf '%s' "$JSON_INPUT" | python3 -c "
import sys, json
try:
    d = json.load(sys.stdin)
except Exception:
    sys.exit(0)
print($2 or '')
" 2>/dev/null
  fi
}

# git のグローバルオプション列。`-C <path>` / `-c k=v` は **2 トークン**なので、
# 素朴な `(-[^[:space:]]+[[:space:]]+)*` では `git -C /tmp/x commit` を取り逃す
# （self-test が実際にこれを捕まえた）。pre-bash-safety.sh の同型 idiom に合わせる。
_GIT_OPTS='([[:space:]]+(-[Cc][[:space:]]+[^[:space:]]+|--[^[:space:]]+|-[^[:space:]]+))*'

# 「自分が意図してブランチを動かした」コマンドか
is_switch_cmd() {
  printf '%s' "$1" | grep -qE "git${_GIT_OPTS}[[:space:]]+(switch|checkout)([[:space:]]|\$)" && return 0
  is_worktree_add_cmd "$1" && return 0
  is_branch_rename_cmd "$1" && return 0
  return 1
}

# `git branch -m|--move <new>` か。
# 改名は HEAD を動かさないが **pin と名前がずれる**ので、追従しないと自分のブランチで
# block される（2026-09-08 実測: branch-name-check に従って改名した直後に発生）。
is_branch_rename_cmd() {
  printf '%s' "$1" | grep -qE "git${_GIT_OPTS}[[:space:]]+branch([[:space:]]+-[^[:space:]]+)*[[:space:]]+(-m|-M|--move)([[:space:]]|\$)"
}

# `git worktree add ...` か
is_worktree_add_cmd() {
  printf '%s' "$1" | grep -qE "git${_GIT_OPTS}[[:space:]]+worktree[[:space:]]+add"
}

# `git worktree add ... -b <branch> ...` の <branch> を取り出す。
# 取れない／曖昧な時は **空を返す**（呼び出し側は pin を据え置く = block を維持）。
# -b が 2 つ以上あるコマンドは意図を確定できないので空にする。
# 「最初を採る」等の推測をすると、間違ったブランチを pin して block を解除しうる。
worktree_add_branch() {
  _n=$(printf '%s' "$1" | grep -oE "[[:space:]]-[bB][[:space:]]" | wc -l | tr -d ' ')
  [ "$_n" = "1" ] || return 0
  printf '%s' "$1" | sed -nE "s/.*[[:space:]]-[bB][[:space:]]+([^[:space:]]+).*/\1/p" | head -1
}

# コミットしようとしているコマンドか
is_commit_cmd() {
  printf '%s' "$1" | grep -qE "git${_GIT_OPTS}[[:space:]]+commit([[:space:]]|\$)"
}

# heredoc の中身と引用文字列の中身を剥がす。record（PostToolUse）は生の command を受け取るので、
# 剥がさないと **説明文に書いた `worktree add -b <type>/<slug>` がコマンドとして読まれ、
# pin が文字どおり `<type>/<slug>` になる**（2026-09-08 実測: §10 の規定文を heredoc で書いた直後に発生）。
# check 側は pre-bash-safety.sh が剥がした --cmd を渡してくるので、record 側だけが素通しだった。
# ⚠️ awk は hook の隣（core/hooks/_strip-command.awk）にある。旧実装は `../.claude/hooks/` だけを
#    見ており、正本の layout（core/scripts → core/hooks）では**常に見つからず黙って生のまま**だった
#    （self-test「heredoc 内の worktree add を切替として読まない」が 2026-10-05 まで赤）。
#    正本 / 運用リポ（scripts → .claude/hooks）/ install.sh の配置（.claude/willink-kit/hooks）の順に探す。
strip_cmd() {
  _here="$(dirname "$0")"
  for _awk in "$_here/../hooks/_strip-command.awk" \
              "$_here/../.claude/hooks/_strip-command.awk" \
              "$_here/../.claude/willink-kit/hooks/_strip-command.awk"; do
    [ -f "$_awk" ] || continue
    _out=$(printf '%s' "${1:-}" | awk -f "$_awk" 2>/dev/null)
    [ -n "$_out" ] && { printf '%s' "$_out"; return 0; }
    break
  done
  printf '%s' "${1:-}"
}

run_record() {
  JSON_INPUT=$(cat)
  SESSION=$(read_json_field '.session_id' "d.get('session_id')")
  CMD=$(read_json_field '.tool_input.command' "d.get('tool_input',{}).get('command')")
  CMD=$(strip_cmd "$CMD")
  [ -n "$SESSION" ] || exit 0
  set_git_at_from_cmd "$CMD"
  DIR=$(pin_dir); [ -n "$DIR" ] || exit 0
  mkdir -p "$DIR" 2>/dev/null || exit 0
  # 古い pin を掃除（セッションは増え続けるので放置しない）
  find "$DIR" -type f -mtime +7 -exec rm -f {} + 2>/dev/null || true
  FILE="$DIR/$(sanitize "$SESSION")"
  BR=$(current_branch); [ -n "$BR" ] || exit 0
  # `git worktree add` は「いまの checkout の切り替え」ではない。
  # current_branch() は呼び出し元の checkout を測るので、そのまま記録すると
  # **作った worktree とは無関係のブランチ**（＝汚染されている側）が pin される。
  # 2026-09-07 実測: 本ガードが正しく block した直後、ガード自身が案内する復旧手順
  # （worktree add -b）で pin が汚染ブランチへ上書きされ、次の commit が無言で通った。
  # つまり推奨手順がガードを解除していた。-b の値が取れる時だけそれを記録し、
  # 取れない時は **記録しない**（pin を据え置いて block を維持する = fail-closed）。
  if [ -n "$CMD" ] && is_worktree_add_cmd "$CMD"; then
    NEWBR=$(worktree_add_branch "$CMD")
    if [ -n "$NEWBR" ]; then
      printf '%s\n' "$NEWBR" > "$FILE" 2>/dev/null || true
    fi
    exit 0
  fi
  if [ ! -f "$FILE" ] || { [ -n "$CMD" ] && is_switch_cmd "$CMD"; }; then
    printf '%s\n' "$BR" > "$FILE" 2>/dev/null || true
  fi
  exit 0
}

# 明示 re-pin: 「今の HEAD で作業する」と人が宣言する（env で緩めるより安全）
run_pin() {
  SESSION="${PIN_SESSION:-}"
  if [ -z "$SESSION" ] && [ ! -t 0 ]; then
    JSON_INPUT=$(cat)
    SESSION=$(read_json_field '.session_id' "d.get('session_id')")
  fi
  if [ -z "$SESSION" ]; then
    echo "❌ branch-pin-guard --pin: session_id が分かりません（--session <id> か hook JSON を渡してください）。" >&2
    exit 2
  fi
  DIR=$(pin_dir); [ -n "$DIR" ] || { echo "❌ branch-pin-guard --pin: git リポジトリではありません。" >&2; exit 2; }
  mkdir -p "$DIR" 2>/dev/null || true
  BR=$(current_branch)
  if [ -z "$BR" ]; then
    echo "❌ branch-pin-guard --pin: 現在のブランチを測れませんでした。" >&2; exit 2
  fi
  printf '%s\n' "$BR" > "$DIR/$(sanitize "$SESSION")"
  echo "✅ branch-pin-guard: このセッションの作業ブランチを ${BR} に固定しました。"
  exit 0
}

run_check() {
  JSON_INPUT=$(cat)
  SESSION=$(read_json_field '.session_id' "d.get('session_id')")
  # 対象コマンドの判定は 1 箇所に閉じる（呼び出し側で正規表現を二重管理しない）。
  # 呼び出し側が heredoc/クォート除去済みの文字列を持っているならそれを使う
  # （`echo "git commit"` のような文字列内の語で誤検知しないため）。
  CHECK_CMD="${CMD_OVERRIDE:-}"
  if [ -z "$CHECK_CMD" ]; then
    CHECK_CMD=$(read_json_field '.tool_input.command' "d.get('tool_input',{}).get('command')")
  fi
  # commit 以外は黙って通す（毎 Bash 呼び出しで警告を出さない）
  if [ -n "$CHECK_CMD" ] && ! is_commit_cmd "$CHECK_CMD"; then
    exit 0
  fi
  set_git_at_from_cmd "$CHECK_CMD"
  DIR=$(pin_dir)
  FILE=""
  PIN_EXISTS=0
  PINNED=""
  if [ -n "$SESSION" ] && [ -n "$DIR" ]; then
    FILE="$DIR/$(sanitize "$SESSION")"
    if [ -f "$FILE" ]; then
      PIN_EXISTS=1
      PINNED=$(head -1 "$FILE" 2>/dev/null)
    fi
  fi
  CURRENT=$(current_branch)
  INPROG=$(in_progress)
  ALLOW="${BRANCH_PIN_ALLOW:-0}"
  if [ "$ALLOW" != "1" ] && allow_from_cmd "$CHECK_CMD"; then
    ALLOW=1
  fi
  V=$(verdict "$PINNED" "$CURRENT" "$PIN_EXISTS" "$INPROG" "$ALLOW")
  case "$V" in
    OK|SKIP_INPROGRESS)
      exit 0 ;;
    SKIP_NO_PIN)
      echo "⚠️  branch-pin-guard: このセッションの pin がまだ無いため、ブランチ同一性を検査できません（skip）。" >&2
      echo "    これは『同じブランチである』という意味ではありません。" >&2
      exit 0 ;;
    ALLOWED_OVERRIDE)
      echo "⚠️  branch-pin-guard: BRANCH_PIN_ALLOW=1 で通しました（pin=${PINNED} / 現在=${CURRENT}）。" >&2
      echo "    なぜ別ブランチへコミットしてよいのかを commit message に書いてください。" >&2
      exit 0 ;;
    UNKNOWN)
      echo "❌ branch-pin-guard: ブランチを測れませんでした（空出力は一致ではない）。pin=${PINNED:-<空>} / 現在=${CURRENT:-<空>}" >&2
      exit 1 ;;
    *)
      cat >&2 <<EOF
❌ branch-pin-guard: 作業を始めたブランチと、いまの HEAD が違います

    このセッションが作業していたブランチ : ${PINNED}
    いまの HEAD                          : ${CURRENT}

  この checkout は他のセッションと共有です。あなたが switch していないなら、
  **別のセッションが切り替えました**。このままコミットすると、無関係なブランチ
  （＝他人の PR）に自分の変更が乗ります。

  対応（2026-09-04 に実際に使った復旧手順）:
    1) 自分の作業用 worktree を切る
         git worktree add -q <path> -b <type>/<slug> origin/main
    2) そこで作業/コミットする（既にコミット済みなら cherry-pick で移す）
         git -C <path> cherry-pick <sha>
    3) 相手のブランチに自分のコミットが乗ってしまった場合、未 push なら ref を戻す
         git update-ref refs/heads/<相手のブランチ> <origin の tip> <自分の sha>
       （force push・reset --hard は使わない）

  ⚠️ **worktree で作業しているのにこれが出た場合**、コマンドが対象を伝えられていません。
     ガードはコマンド文字列から対象を読むので、次のどちらかの形にしてください:
       git -C /絶対パス commit ...      ← シェル変数（"\$WT"）は展開されないので解決できない
       cd /絶対パス && git commit ...   ← 先頭の cd なら追従します

  いまの ${CURRENT} で作業するのが正しい場合（初回 pin が他セッションの切替先を
  拾ってしまった等）は、**明示的に宣言してから**コミットしてください:
      scripts/branch-pin-guard.sh --pin
  切替を Bash tool 経由で行った場合は pin が自動追従します。
  検査そのものを飛ばすなら BRANCH_PIN_ALLOW=1（理由を commit message に書く）。
EOF
      exit 1 ;;
  esac
}

# ---- self-test（block / pass 両方・実リポに触れない） ----
run_self_test() {
  pass=0; fail=0
  while IFS='|' read -r name pinned current pinx inprog allow want_v want_rc; do
    [ -z "$name" ] && continue
    got_v=$(verdict "$pinned" "$current" "$pinx" "$inprog" "$allow"); got_rc=$?
    if [ "$got_v" = "$want_v" ] && [ "$got_rc" = "$want_rc" ]; then
      pass=$((pass+1)); echo "  ✅ $name"
    else
      fail=$((fail+1)); echo "  ❌ $name: verdict=$got_v(want $want_v) rc=$got_rc(want $want_rc)"
    fi
  done <<'EOF'
同じブランチ → 通す|main|main|1|0|0|OK|0
別ブランチ（今回の事故）→ 落とす|main|docs/some-slug-20260904|1|0|0|MISMATCH|1
feature 同士の食い違い → 落とす|ops/a|ops/b|1|0|0|MISMATCH|1
pin 無し → skip（偽の緑にしないため理由は stderr）|"|main|0|0|0|SKIP_NO_PIN|0
rebase 中（detached）→ skip|main|HEAD|1|1|0|SKIP_INPROGRESS|0
cherry-pick 中は pin 不一致でも skip|main|ops/x|1|1|0|SKIP_INPROGRESS|0
override=1 なら通す（ただし警告）|main|docs/other|1|0|1|ALLOWED_OVERRIDE|0
override でも一致なら OK のまま|main|main|1|0|1|OK|0
現在ブランチが空 → UNKNOWN で落とす|main||1|0|0|UNKNOWN|1
pin が空 → UNKNOWN で落とす||main|1|0|0|UNKNOWN|1
in_progress は pin 無しより優先|main|HEAD|0|1|0|SKIP_INPROGRESS|0
pin 無しは override より優先（偽の緑を作らない）|main|docs/other|0|0|1|SKIP_NO_PIN|0
EOF
  echo
  echo "self-test(verdict): $pass passed / $fail failed / 分母 12"
  [ "$fail" -eq 0 ] || return 1

  # コマンド判定も block / pass 両側を検算する
  cpass=0; cfail=0
  check_cmd() { # <fn> <cmd> <want 0|1> <label>
    if "$1" "$2"; then got=0; else got=1; fi
    if [ "$got" = "$3" ]; then cpass=$((cpass+1)); echo "  ✅ $4"; else cfail=$((cfail+1)); echo "  ❌ $4 (got=$got want=$3)"; fi
  }
  check_cmd is_commit_cmd 'git commit -m "x"' 0 'git commit を検出'
  check_cmd is_commit_cmd 'git -C /tmp/x commit -m "x"' 0 'git -C ... commit を検出'
  check_cmd is_commit_cmd 'git commit' 0 'オプション無しの git commit を検出'
  check_cmd is_commit_cmd 'git log --oneline' 1 'git log は commit ではない'
  check_cmd is_commit_cmd 'echo commit' 1 'git 無しの commit 語は拾わない'
  check_cmd is_commit_cmd 'git commitx' 1 'commitx は拾わない（語境界）'
  check_cmd is_switch_cmd 'git switch main' 0 'git switch を検出'
  check_cmd is_switch_cmd 'git checkout -b ops/x' 0 'git checkout -b を検出'
  check_cmd is_switch_cmd 'git worktree add -q /tmp/w -b ops/y origin/main' 0 'git worktree add を検出'
  check_cmd is_switch_cmd 'git status' 1 'git status は switch ではない'
  check_cmd is_switch_cmd 'git switchover' 1 'switchover は拾わない（語境界）'
  check_cmd is_commit_cmd 'git -c user.name=x commit -m y' 0 'git -c k=v commit を検出'
  check_cmd is_switch_cmd 'git -C /tmp/x switch main' 0 'git -C ... switch を検出'
  check_cmd is_commit_cmd 'git --no-pager log' 1 'git --no-pager log は commit ではない'
  # -C の抽出も検算する（対象を取り違えると「間違った対象を正しく測る」ことになる）
  check_at() { # <cmd> <want path or empty> <label>
    GIT_AT_PATH=""; set_git_at_from_cmd "$1"
    got="$GIT_AT_PATH"
    if [ "$got" = "$2" ]; then cpass=$((cpass+1)); echo "  ✅ $3"; else cfail=$((cfail+1)); echo "  ❌ $3 (got='$got' want='$2')"; fi
  }
  check_at 'git commit -m x' '' '-C 無し → cwd を測る'
  check_at "git -C /nonexistent-dir-xyz commit -m x" '' '存在しない -C は採用しない（実在検査）'
  check_at "git -C /tmp commit -m x" '/tmp' '実在する -C を採用する'
  # 2026-09-08 の欠陥修正: worktree で作業する正攻法がどちらもガードを解除できなかった。
  # ①引用符つき -C が `"/tmp"` のまま -d に失敗して cwd へ落ちる ②先頭の cd を読まない。
  # 「推奨手順がガードを解除しない」（2026-09-07 の同型）の再発。
  check_at 'git -C "/tmp" commit -m x' '/tmp' '引用符つき -C を採用する（"…"）'
  check_at "git -C '/tmp' commit -m x" '/tmp' "引用符つき -C を採用する（'…'）"
  check_at 'git -C "$WT" commit -m x' '' 'シェル変数の -C は解決できないので cwd（推測しない）'
  check_at 'cd /tmp && git commit -m x' '/tmp' '先頭の cd を追従する'
  check_at 'cd "/tmp" && git commit -m x' '/tmp' '引用符つき cd を追従する'
  check_at 'cd /nonexistent-dir-xyz && git commit -m x' '' '存在しない cd は採用しない'
  check_at 'echo hi && cd /tmp && git commit -m x' '' '先頭でない cd は読まない（対象が確定しない）'
  GIT_AT_PATH=""
  # branch -m は HEAD を動かさないが pin と名前がずれる。追従しないと自分のブランチで block される
  check_cmd is_switch_cmd 'git branch -m docs/new-name' 0 'branch -m を切替として検出'
  check_cmd is_switch_cmd 'git branch --move docs/new-name' 0 'branch --move を検出'
  check_cmd is_switch_cmd 'git branch -M docs/new-name' 0 'branch -M を検出'
  check_cmd is_switch_cmd 'git branch -d docs/old' 1 'branch -d は切替ではない'
  check_cmd is_switch_cmd 'git branch --list' 1 'branch --list は切替ではない'
  # heredoc の中身をコマンドとして読まない（説明文に書いた手順で pin が汚染された 2026-09-08 の欠陥）
  _hd=$(printf 'cat > x.md <<'"'"'EOF'"'"'\ngit worktree add -q /tmp/w -b <type>/<slug> origin/main\nEOF\n')
  _stripped=$(strip_cmd "$_hd")
  if is_worktree_add_cmd "$_stripped"; then cfail=$((cfail+1)); echo "  ❌ heredoc 内の worktree add を切替として読まない"; else cpass=$((cpass+1)); echo "  ✅ heredoc 内の worktree add を切替として読まない"; fi
  _real='git worktree add -q /tmp/w -b docs/real origin/main'
  if [ "$(worktree_add_branch "$(strip_cmd "$_real")")" = "docs/real" ]; then cpass=$((cpass+1)); echo "  ✅ 剥がしても本物の worktree add -b は取れる"; else cfail=$((cfail+1)); echo "  ❌ 剥がしても本物の worktree add -b は取れる"; fi
  # BRANCH_PIN_ALLOW=1 の前置（ドキュメントに書いてある逃げ道が実際に効くこと）
  check_cmd allow_from_cmd 'BRANCH_PIN_ALLOW=1 git commit -m x' 0 'BRANCH_PIN_ALLOW=1 前置を認める'
  check_cmd allow_from_cmd 'cd /tmp && BRANCH_PIN_ALLOW=1 git commit -m x' 0 'cd の後の前置も認める'
  check_cmd allow_from_cmd 'git commit -m "BRANCH_PIN_ALLOW=1"' 1 'メッセージ内の文字列では認めない'
  check_cmd allow_from_cmd 'git commit -m x' 1 '前置が無ければ認めない'
  # worktree add の扱い（2026-09-07 の欠陥修正）。
  # ここが抜けていたので「推奨手順がガードを解除する」に気づけなかった。
  check_cmd is_worktree_add_cmd 'git worktree add -q /tmp/w -b ops/y origin/main' 0 'worktree add を検出'
  check_cmd is_worktree_add_cmd 'git -C /tmp/x worktree add /tmp/w' 0 'git -C ... worktree add を検出'
  check_cmd is_worktree_add_cmd 'git worktree list' 1 'worktree list は add ではない'
  check_cmd is_worktree_add_cmd 'git switch main' 1 'switch は worktree add ではない'
  check_wtb() { # <cmd> <want branch or empty> <label>
    got=$(worktree_add_branch "$1")
    if [ "$got" = "$2" ]; then cpass=$((cpass+1)); echo "  ✅ $3"; else cfail=$((cfail+1)); echo "  ❌ $3 (got='$got' want='$2')"; fi
  }
  check_wtb 'git worktree add -q /tmp/w -b ops/y origin/main' 'ops/y' '-b の値を取り出す'
  check_wtb 'git worktree add /tmp/w -B ops/z origin/main' 'ops/z' '-B（強制作成）の値も取り出す'
  check_wtb 'git worktree add /tmp/w existing-branch' '' '-b が無ければ空（＝pin を据え置く）'
  check_wtb 'git worktree add -q /tmp/w -b feat/a -b feat/b origin/main' '' '-b が 2 つなら曖昧なので空（推測して pin しない）'
  echo
  ctotal=$((cpass+cfail))
  echo "self-test(cmd): $cpass passed / $cfail failed / 分母 $ctotal"
  [ "$cfail" -eq 0 ] || return 1
  echo "  ✅ block 期待 / pass 期待 の両側を含む（分母は実行数から算出・ハードコードしない）"
  return 0
}

MODE="${1:---check}"
CMD_OVERRIDE=""
PIN_SESSION=""
case "${2:-}" in
  --cmd)     CMD_OVERRIDE="${3:-}" ;;
  --session) PIN_SESSION="${3:-}" ;;
esac

case "$MODE" in
  --check)     run_check ;;
  --record)    run_record ;;
  --pin)       run_pin ;;
  --self-test) run_self_test ;;
  *) echo "usage: $0 [--check|--record|--pin|--self-test] [--cmd <command>|--session <id>]" >&2; exit 2 ;;
esac
