#!/bin/bash
# =============================================================
# pre-bash-safety.sh — PreToolUse hook for Bash tool
# Reads Claude Code hook JSON from stdin, blocks dangerous commands.
# Exit: 0 = allow, 2 = block (fail-closed on parse error).
# Portable: macOS BSD grep compatible (no -P, no \s, no \x27).
#
# Pattern matching runs on a "normalized" version of the command
# (_strip-command.awk, shipped next to this hook): quoted strings are
# folded into one word, heredoc bodies are dropped, so commit messages and
# documentation that mention destructive commands as text do not match.
# Strings that are executed (`bash -c "…"`, `eval "…"`, `"$(…)"`, a heredoc
# fed to a shell) are expanded as separate segments instead of dropped, so
# `bash -c "rm -rf /"` IS detected.
#
# Self-test: bash pre-bash-safety.sh --self-test  (block / pass / 代替手順 / 回帰セット)
# =============================================================
set -uo pipefail

SCRIPT_DIR="$(cd "$(dirname "$0")" && pwd)"

# --- self-test（verify.sh が拾う。本番と同じコードパス = 自分を hook として起動する） ---
# 「ゲートを足したら self-test を書く」（CLAUDE.md）: 止める側・通す側に加えて、
# **このゲートが案内する代替手順で通る側**を必ず入れる。止める側は「main への直 push を
# 黙って通し始めた」ことを検出する回帰セットを兼ねる（件数を減らすと self-test が落ちる）。
# hermetic: 一時ディレクトリ（git リポジトリの外）を CLAUDE_PROJECT_DIR / cwd にし、
# HARNESS_DIRECT_PUSH_REPOS を空にする（例外 HARNESS_DIRECT_PUSH_REPOS の 5 件だけ一時リポに origin を立てて測る）。
_pbs_self_test() {
  _self="$SCRIPT_DIR/$(basename "$0")"
  _sh="${BASH:-bash}"
  _tmp=$(mktemp -d 2>/dev/null || mktemp -d -t pbs) || { echo "❗ 一時ディレクトリを作れない（検査不成立）" >&2; return 2; }
  # shellcheck disable=SC2064
  trap "rm -rf '$_tmp'" EXIT
  if command -v jq >/dev/null 2>&1; then
    _json() { jq -nc --arg c "$1" '{tool_name:"Bash",tool_input:{command:$c}}'; }
  elif command -v python3 >/dev/null 2>&1; then
    _json() { python3 -c 'import json,sys; print(json.dumps({"tool_name":"Bash","tool_input":{"command":sys.argv[1]}}))' "$1"; }
  else
    echo "❗ jq も python3 も無い — hook JSON を作れない（検査不成立）" >&2; return 2
  fi
  _run() { # <cwd> <allow-list> <command> → rc
    ( cd "$1" && _json "$3" | HARNESS_DIRECT_PUSH_REPOS="$2" CLAUDE_PROJECT_DIR="$1" "$_sh" "$_self" >/dev/null 2>&1 ); echo $?
  }
  _p=0; _f=0; _nb=0; _np=0; _na=0
  _chk() { # <side> <want> <label> <got>
    case "$1" in block) _nb=$((_nb+1)) ;; pass) _np=$((_np+1)) ;; alt) _na=$((_na+1)) ;; esac
    if [ "$4" = "$2" ]; then _p=$((_p+1)); echo "  ✅ [$1] $3"
    else _f=$((_f+1)); echo "  ❌ [$1] $3（期待 exit $2 / 実際 exit $4）"; fi
  }
  if [ -f "$SCRIPT_DIR/_strip-command.awk" ]; then _chk pass 0 "_strip-command.awk が hook の隣に在る" 0
  else _chk pass 0 "_strip-command.awk が hook の隣に在る（無いと黙って生走査に落ちる）" 1; fi
  # 表: <side> | <want> | <label> | <command>（コマンド中の改行は @@NL@@）
  #     ⚠️ label に「 | 」を書かない（最初の 3 つで切るので、コマンドは最後の欄として | を含んでよい）
  while IFS= read -r _line; do
    case "$_line" in ''|'#'*) continue ;; esac
    _side=${_line%% | *}; _rest=${_line#* | }
    _want=${_rest%% | *}; _rest=${_rest#* | }
    _label=${_rest%% | *}; _cmd=${_rest#* | }
    _cmd=${_cmd//@@NL@@/$'\n'}
    _chk "$_side" "$_want" "$_label" "$(_run "$_tmp" "" "$_cmd")"
  done <<'CASES'
# --- 止める側（Pattern 3 の回帰セット: main / master へ届く push は 1 件も通さない） ---
block | 2 | git push origin main | git push origin main
block | 2 | refspec HEAD:main（2026-10-05 まで exit 0 だった） | git push origin HEAD:main
block | 2 | refspec feat/x:main（2026-10-05 まで exit 0 だった） | git push origin feat/x:main
block | 2 | git push origin master | git push origin master
block | 2 | git push -u origin main | git push -u origin main
block | 2 | refspec HEAD:refs/heads/main | git push origin HEAD:refs/heads/main
block | 2 | 強制 refspec +HEAD:main | git push origin +HEAD:main
block | 2 | main の削除 :main | git push origin :main
block | 2 | --delete main | git push origin --delete main
block | 2 | refspec main:main | git push origin main:main
block | 2 | 後段のセグメントでも止める（cd && push） | cd repo && git push origin main
block | 2 | 後段のセグメントでも止める（; push） | git status; git push origin main
block | 2 | 後ろにパイプ（2>&1 → tail） | git push origin main 2>&1 | tail -5
block | 2 | git -C <dir> push | git -C /tmp/repo push origin main
block | 2 | git -c k=v push HEAD:main | git -c push.default=simple push origin HEAD:main
block | 2 | 環境変数の前置 | GIT_TRACE=1 git push origin main
block | 2 | 引用した push 先 "main" | git push origin "main"
block | 2 | 引用した refspec 'HEAD:main' | git push origin 'HEAD:main'
block | 2 | サブシェル ( … ) | (cd repo && git push origin main)
block | 2 | コマンド置換 $( … ) | x=$(git push origin HEAD:main)
block | 2 | 二重引用の中の $( … ) | echo "$(git push origin HEAD:main)"
block | 2 | bash -c "…" | bash -c "git push origin main"
block | 2 | sh -c '…' の refspec | sh -c 'git push origin HEAD:main'
block | 2 | eval "…" | eval "git push origin main"
block | 2 | シェルに渡す heredoc | bash <<'EOF'@@NL@@git push origin main@@NL@@EOF
block | 2 | 行継続 | git push origin \@@NL@@main
block | 2 | 算術 $((1<<2)) の << を heredoc と読んで次の行を落とさない | x=$((1<<2))@@NL@@git push origin main
block | 2 | force push（Pattern 2） | git push -f origin main
block | 2 | --force-with-lease（Pattern 2） | git push --force-with-lease origin main
# --- 止める側（正規化を入れた他パターンの回帰: 剥がしたことで緩めていない） ---
block | 2 | rm -rf / | rm -rf /
block | 2 | rm -rf ~ | rm -rf ~
block | 2 | bash -c "rm -rf /"（旧実装は素通し） | bash -c "rm -rf /"
block | 2 | シェルに渡す heredoc の rm -rf / | bash <<'EOF'@@NL@@rm -rf /@@NL@@EOF
block | 2 | heredoc をパイプで bash へ渡す reset --hard | cat <<'EOF' | bash@@NL@@git reset --hard@@NL@@EOF
block | 2 | git reset --hard | git reset --hard HEAD~1
block | 2 | git clean -fd | git clean -fd
block | 2 | fork bomb | :(){ :|:& };:
block | 2 | mkfs | mkfs.ext4 /dev/sda1
block | 2 | dd of=/dev/ | dd if=/dev/zero of=/dev/sda
block | 2 | git commit --no-verify | git commit --no-verify -m x
block | 2 | git push --no-verify | git push --no-verify origin feat/x
# Pattern 8 の短い形・まとめた形・前置オプション（2026-11-10 まで素通り）
block | 2 | git commit -n（短い形） | git commit -n -m x
block | 2 | git commit -nm（まとめた形） | git commit -nm x
block | 2 | git commit -anm（まとめた形） | git commit -anm x
block | 2 | 後ろに置いた -n | git commit -m 'x' -n
block | 2 | 長い形の先頭部分 --no-verif | git commit --no-verif -m x
block | 2 | git -C <dir> commit --no-verify | git -C /tmp/repo commit --no-verify -m x
block | 2 | git -c k=v commit -n | git -c user.name=x commit -n -m x
pass | 0 | 引用の中の -n は commit の引数でない | git commit -m "fix -n flag" -- a.sh
pass | 0 | -mn は -m "n"（n は本文） | git commit -mn
pass | 0 | --no-edit は --no-verify でない | git commit --amend --no-edit
pass | 0 | commit の後の push -n（dry-run） | git commit -m x && git push -n origin feat/x
# Pattern 8b: hooksPath の差し替え（2026-11-10）
block | 2 | git -c core.hooksPath=/dev/null commit | git -c core.hooksPath=/dev/null commit -m x
block | 2 | 大文字小文字を変えた -c core.HooksPath= | git -c core.HooksPath=/tmp/none commit -m x
block | 2 | -c の後ろに別の前置 | git -C repo -c core.hooksPath=/dev/null push origin feat/x
block | 2 | git config で別の場所へ | git config core.hooksPath /dev/null
block | 2 | 引用で包んだ -c 'core.hooksPath=…' | git -c 'core.hooksPath=/dev/null' commit -m x
block | 2 | 環境変数 GIT_CONFIG_PARAMETERS | GIT_CONFIG_PARAMETERS="'core.hooksPath=/dev/null'" git commit -m x
block | 2 | 環境変数 GIT_CONFIG_KEY_0 | GIT_CONFIG_COUNT=1 GIT_CONFIG_KEY_0=core.hooksPath GIT_CONFIG_VALUE_0=/dev/null git commit -m x
pass | 0 | commit の本文に書いた core.hooksPath= | git commit -m "core.hooksPath=/dev/null の抜け道を塞ぐ" -- a.sh
block | 2 | git config --local で空の dir へ | git config --local core.hooksPath /tmp/empty
pass | 0 | 正規の設定 .githooks | git config core.hooksPath .githooks
pass | 0 | 値を読むだけ | git config core.hooksPath
pass | 0 | --get で読む | git config --get core.hooksPath
alt | 0 | Pattern 8b の案内（.githooks に戻す） | git config core.hooksPath .githooks
alt | 0 | Pattern 8 の案内（指摘を直して hook を通して commit） | git commit -m "fix: x" -- a.sh
block | 2 | 承認状態の書き込み | echo x > .claude/logs/external-write-approvals/a.json
# --- 止める側（2026-10-06: 旧版・新版とも exit 0 で素通りしていた抜け道。PR #106 で緩んだのではなく元から） ---
# インタプリタの -c/-e の中で shell を起動する呼び出しの引数（os.system / subprocess / execSync / system）
block | 2 | python -c os.system の rm -rf / | python3 -c "import os; os.system('rm -rf /')"
block | 2 | python -c subprocess.run の list argv で push | python3 -c "import subprocess; subprocess.run(['git','push','origin','main'])"
block | 2 | python -c subprocess.run の shell=True で push | python3 -c "import subprocess; subprocess.run('git push origin main', shell=True)"
block | 2 | node -e execSync で push | node -e "require('child_process').execSync('git push origin main')"
block | 2 | perl -e system で push | perl -e 'system("git push origin main")'
block | 2 | ruby -e system で rm -rf ~ | ruby -e 'system("rm -rf ~")'
# シェルへ文字列を流す（パイプ / here-string）: heredoc→shell と同型
block | 2 | echo literal を bash へパイプ | echo "git push origin main" | bash
block | 2 | echo literal を sh へパイプ | echo "git push origin main" | sh
block | 2 | echo rm を sh へパイプ | echo 'rm -rf /' | sh
block | 2 | bash への here-string | bash <<< "git push origin main"
# 引用で的を囲った catastrophic rm（引用符ごと畳まれて素通りしていた）
block | 2 | rm -rf "/"（引用した /） | rm -rf "/"
block | 2 | rm -rf '~'（引用した ~） | rm -rf '~'
block | 2 | rm -rf $HOME（裸のホーム） | rm -rf $HOME
block | 2 | rm -rf ${HOME}（裸のホーム） | rm -rf ${HOME}
# gh api で main の ref を直書き（Pattern 3b・push を経由しない直 push）
block | 2 | gh api -X PUT refs/heads/main | gh api -X PUT repos/o/r/git/refs/heads/main
block | 2 | gh api --method DELETE refs/heads/master | gh api --method DELETE repos/o/r/git/refs/heads/master
# --- 通す側（上の塞ぎで誤検出を増やしていないことの確認。実行されない字面・shell でない受け手） ---
pass | 0 | python -c print は shell 実行でない | python3 -c "print('git push origin main')"
pass | 0 | node -e console.log は shell 実行でない | node -e "console.log('git push origin main')"
pass | 0 | echo だけ（shell へ流していない） | echo "git push origin main"
pass | 0 | echo を grep へパイプ（受け手が shell でない） | echo "git push origin main" | grep push
pass | 0 | subprocess.run の argv が echo（push は echo の 1 引数） | python3 -c "import subprocess; subprocess.run(['echo', 'git push origin main'])"
pass | 0 | echo の literal が無害で sh へ | echo "ls -la" | sh
pass | 0 | rm -rf "build/"（具体名・引用） | rm -rf "build/"
pass | 0 | rm -rf $HOME/sub（ホーム直下でなく部分木） | rm -rf $HOME/project/node_modules
pass | 0 | gh api は GET（読み取り） | gh api -X GET repos/o/r/git/refs/heads/main
pass | 0 | gh api は branch protection（refs/heads/main でない） | gh api repos/o/r/branches/main/protection -X PUT -f enabled=true
pass | 0 | gh api -X POST だが ref は feat/x | gh api -X POST repos/o/r/git/refs -f ref=refs/heads/feat/x
pass | 0 | heredoc 本文の gh api -X PUT refs/heads/main（字面） | git commit -F - <<'EOF'@@NL@@docs: gh api -X PUT refs/heads/main を止める@@NL@@EOF
# --- 通す側（台帳の偽陽性 4 件 = false-positive の evidence そのもの） ---
pass | 0 | 偽陽性 f-2026-09-14-004: push && gh pr create --base main | git push -u origin harness/x && gh pr create --base main
pass | 0 | 偽陽性 f-2026-09-15-002: push && gh pr create --base main --head | git push -q -u origin feat/entry-list && gh pr create --base main --head feat/entry-list
pass | 0 | 偽陽性 f-2026-09-11-007: push HEAD; gh pr create --fill --base main | git push -q origin HEAD; gh pr create --fill --base main
pass | 0 | 偽陽性 f-2026-09-16-001: --evidence の引用の中の push … main | python3 scripts/finding.py add --kind false-positive --evidence "git push -u origin docs/x && gh pr create --base main → BLOCKED"
pass | 0 | 偽陽性 f-2026-10-09-006（mittela）: push && gh pr create --base=main（= 付き） | git push -u origin feat/x && gh pr create --base=main --fill
pass | 0 | 偽陽性 f-2026-10-09-006 の別形: push && REST で PR（-f base=main） | git push -u origin fix/x && gh api repos/o/r/pulls -f head=fix/x -f base=main -F draft=true
# --- 通す側（同じ台帳 entry の別 evidence・hook の注釈にある形・heredoc） ---
pass | 0 | f-2026-09-14-004 の別形: push → tee; echo main | git push origin feature/x | tee log; echo main
pass | 0 | f-2026-09-11-007 の別形: push && echo … main | git push -u origin fix/x && echo merged into main
pass | 0 | 2026-08-25 の形: branch -f && push ; gh pr create --body "…main…" | git branch -f feat/new HEAD && git push -q -u origin feat/new ; gh pr create --body "... main ..."
pass | 0 | heredoc 本文の字面（f-2026-09-14-005） | git commit -F - <<'EOF'@@NL@@docs: git push origin main を止める@@NL@@EOF
pass | 0 | commit -m "$(cat <<'EOF' … EOF)" の本文 | git commit -m "$(cat <<'EOF'@@NL@@fix: git push origin main を止める@@NL@@@@NL@@Co-Authored-By: x@@NL@@EOF@@NL@@)"
pass | 0 | commit message の引用の中 | git commit -m "fix: git push origin main を止める" -- core/hooks/x.sh
pass | 0 | echo の引用の中 | echo "run git push origin main to deploy"
pass | 0 | コメント | git status # git push origin main
# --- 通す側（push 先が main / master でない） ---
pass | 0 | feature への push | git push -u origin feat/x
pass | 0 | push origin HEAD | git push origin HEAD
pass | 0 | main:feat/x（push 先は feat/x） | git push origin main:feat/x
pass | 0 | mainline（語境界） | git push origin mainline
pass | 0 | feat/main-fix（語境界） | git push origin feat/main-fix
pass | 0 | リダイレクト先 main.log は refspec ではない | git push origin feat/x > main.log 2>&1
pass | 0 | -o の値は refspec ではない | git push -o ci.skip=main origin feat/x
pass | 0 | git fetch origin main | git fetch origin main
pass | 0 | git pull --rebase origin main | git pull --rebase origin main
pass | 0 | git log origin/main..HEAD | git log origin/main..HEAD
pass | 0 | git push -n（dry-run） | git push -n origin feat/x
pass | 0 | git status | git status
pass | 0 | rm でも対象が具体名 | rm -rf build/tmp
pass | 0 | git reset --soft | git reset --soft HEAD~1
pass | 0 | echo の引用の中の rm -rf / | echo "never run rm -rf / here"
pass | 0 | heredoc 本文の reset --hard（ファイルへ書くだけ） | cat > notes.md <<'EOF'@@NL@@git reset --hard は使わない@@NL@@EOF
# --- 代替手順で通る側（このゲート自身が Alternative に書いている手順。下で実際の出力からも取り出して流す） ---
alt | 0 | Pattern 9 の案内（具体値） | git checkout -b fix/x && git push -u origin fix/x && gh pr create --base main --fill && gh pr merge --auto --squash
alt | 0 | Pattern 9 の案内（字面どおり <type>/<slug>） | git checkout -b <type>/<slug> && git push -u origin <type>/<slug> && gh pr create --base main --fill && gh pr merge --auto --squash
alt | 0 | Pattern 3 の案内（具体値） | git push -u origin fix/x && gh pr create --base main --fill
alt | 0 | Pattern 3 の案内（字面どおり <type>/<slug>） | git push -u origin <type>/<slug> && gh pr create --base main --fill
alt | 0 | Pattern 1 の案内（ファイル名を指定して消す） | rm path/to/file
alt | 0 | Pattern 4 の案内（git stash） | git stash
alt | 0 | Pattern 4 の案内（git revert） | git revert --no-edit HEAD
alt | 0 | Pattern 5 の案内（git clean -n） | git clean -n
alt | 0 | Pattern 10 の案内（自分の worktree を切る） | git worktree add -q ../wt -b fix/x origin/main
# --- Advisory A1（K-013）: タイトル検索で PR を選んで merge / close する形は止めない（注意だけ・下で出力も見る） ---
pass | 0 | A1 タイトル検索の結果を merge しても止めない（注意だけ） | gh pr merge "$(gh pr list --search 'fix typo in:title' --json number -q '.[0].number')" --squash
alt | 0 | A1 の案内: headRefName でブランチ名を照合して特定する | gh pr list --head fix/x --json number,headRefName -q '.[] | select(.headRefName=="fix/x") | .number'
CASES
  # A1 の注意が出る / 出ない（stdout の additionalContext を見る）
  _adv_of() { ( cd "$_tmp" && _json "$1" | HARNESS_DIRECT_PUSH_REPOS="" CLAUDE_PROJECT_DIR="$_tmp" "$_sh" "$_self" 2>/dev/null ) | grep -c 'headRefName' | tr -d ' '; }
  _chk pass 1 "A1: --search で選んだ PR の merge に headRefName の注意を返す" "$(_adv_of "gh pr merge \"\$(gh pr list --search 'x in:title' --json number -q '.[0].number')\" --squash")"
  _chk pass 0 "A1: 番号で指した merge には注意を返さない" "$(_adv_of "gh pr merge 12 --squash")"
  _chk alt 0 "A1: 案内どおり --head でブランチ名を照合すると注意を返さない" "$(_adv_of "gh pr close \"\$(gh pr list --head fix/x --json number,headRefName -q '.[0].number')\"")"
  # 案内文の取り違えを防ぐ: 実際に止めたときの Alternative から「open a PR: 」以降を取り出して流す
  # （表に手で写した手順と、hook が今出している手順がずれても気づける）
  _alt_of() {
    ( cd "$_tmp" && _json "$1" | HARNESS_DIRECT_PUSH_REPOS="" CLAUDE_PROJECT_DIR="$_tmp" "$_sh" "$_self" 2>&1 >/dev/null ) \
      | sed -n 's/^Alternative: .*open a PR: //p' | head -1
  }
  for _blk in "git push origin main" "git push --no-verify origin feat/x"; do
    _alt=$(_alt_of "$_blk")
    if [ -z "$_alt" ]; then _chk alt 0 "「$_blk」の Alternative から手順を取り出せない" 1
    else _chk alt 0 "「$_blk」が今出している手順そのもの: $_alt" "$(_run "$_tmp" "" "$_alt")"; fi
  done
  # 例外（HARNESS_DIRECT_PUSH_REPOS）: origin の URL に部分一致したリポだけ直 push を許す
  if git init -q "$_tmp/ops" 2>/dev/null && git -C "$_tmp/ops" remote add origin "https://example.invalid/acme/ops-docs.git" 2>/dev/null; then
    _chk pass 0 "HARNESS_DIRECT_PUSH_REPOS に一致するリポは直 push を許す" "$(_run "$_tmp/ops" "ops-docs" "git push origin main")"
    _chk block 2 "HARNESS_DIRECT_PUSH_REPOS に一致しないリポは止める" "$(_run "$_tmp/ops" "other-repo" "git push origin main")"
    # 直 push を許すリポでも force push は止める（ここは Pattern 2 だけが守る — 既定構成では Pattern 3 が先に拾う）
    _chk block 2 "HARNESS_DIRECT_PUSH_REPOS に一致するリポでも force push は止める（Pattern 2）" "$(_run "$_tmp/ops" "ops-docs" "git push -f origin main")"
    _chk block 2 "HARNESS_DIRECT_PUSH_REPOS に一致するリポでも --force-with-lease は止める（Pattern 2）" "$(_run "$_tmp/ops" "ops-docs" "git push --force-with-lease origin main")"
    _chk block 2 "HARNESS_DIRECT_PUSH_REPOS に一致するリポでもサブシェルの force push は止める（Pattern 2）" "$(_run "$_tmp/ops" "ops-docs" "(cd x && git push -f origin main)")"
  else
    _chk pass 0 "HARNESS_DIRECT_PUSH_REPOS の検査用リポを作れない（git 不在？）" 1
  fi
  _t=$((_p + _f))
  echo
  echo "self-test(pre-bash-safety): ${_t} 件のうち ${_p} 件 passed / ${_f} 件 failed（止める側 ${_nb} / 通す側 ${_np} / 代替手順 ${_na}）"
  # 分母ゼロを正常系にしない。回帰セットが痩せたら落とす（下限は 2026-11-10 の件数。足したら上げる・下げない）
  if [ "$_nb" -lt 77 ] || [ "$_np" -lt 55 ] || [ "$_na" -lt 15 ]; then
    echo "❌ 件数が下限を割った（止める側 ≥ 77 / 通す側 ≥ 55 / 代替手順 ≥ 15）— 表から消していないか確認" >&2
    return 1
  fi
  [ "$_f" -eq 0 ]
}
if [ "${1:-}" = "--self-test" ]; then
  _pbs_self_test
  exit $?
fi

# --- Dependency check: awk must be available (jq OR python3 for JSON parse) ---
if ! command -v awk >/dev/null 2>&1; then
  echo "BLOCKED: pre-bash-safety.sh requires awk (not installed)." >&2
  exit 2
fi

# --- Read hook JSON from stdin and extract the command ---
# Parse .tool_input.command with jq when available; otherwise fall back to
# python3 (ships with macOS Command Line Tools). Failing closed when neither
# exists keeps this a fail-closed security hook while removing the hard
# single-point-of-failure on jq (a missing jq previously blocked ALL Bash).
INPUT=$(cat)
if command -v jq >/dev/null 2>&1; then
  COMMAND=$(printf '%s' "$INPUT" | jq -r '.tool_input.command // empty' 2>/dev/null)
elif command -v python3 >/dev/null 2>&1; then
  COMMAND=$(printf '%s' "$INPUT" | python3 -c 'import sys, json
try:
    data = json.load(sys.stdin)
    ti = data.get("tool_input") or {}
    sys.stdout.write(ti.get("command") or "")
except Exception:
    pass' 2>/dev/null)
else
  echo "BLOCKED: pre-bash-safety.sh requires jq or python3 (neither installed)." >&2
  echo "Install: brew install jq" >&2
  exit 2
fi

if [ -z "$COMMAND" ]; then
  echo "BLOCKED: pre-bash-safety.sh could not parse tool_input.command from hook stdin." >&2
  echo "This is a hook bug — check hook wiring in .claude/settings.json." >&2
  exit 2
fi

# --- Normalize: fold quoted strings, drop heredoc bodies, expand executed strings ---
# 規約は _strip-command.awk の冒頭（引用は 1 語に畳む・heredoc 本文は落とす・
# bash -c / eval / "$(…)" / シェルに渡す heredoc の中身はコードとして別セグメントに展開する）。
# ⚠️ 2026-09-14〜16: この awk が正本にも配布物にも**無く**、`2>/dev/null` で空になって
#    黙って生のコマンドを走査していた（台帳 f-2026-09-14-005 / f-2026-09-16-017）。
#    無い・落ちた・大きすぎるときは**黙らずに 1 行出して**生のまま走査する（生の走査は過検出側）。
_STRIP_AWK="$SCRIPT_DIR/_strip-command.awk"
SCAN_CMD=""
if [ ! -f "$_STRIP_AWK" ]; then
  echo "[pre-bash-safety] ⚠️ _strip-command.awk が hook の隣に無い — 引用・heredoc を剥がさず生のコマンドを走査します（過検出側）。" >&2
elif [ "${#COMMAND}" -gt 1048576 ]; then
  echo "[pre-bash-safety] ⚠️ コマンドが 1M 文字を超えるので正規化を省き、生のまま走査します（過検出側）。" >&2
elif ! SCAN_CMD=$(printf '%s' "$COMMAND" | awk -f "$_STRIP_AWK" 2>/dev/null); then
  echo "[pre-bash-safety] ⚠️ _strip-command.awk が失敗 — 生のコマンドを走査します（過検出側）。" >&2
  SCAN_CMD=""
fi
if [ -z "$SCAN_CMD" ]; then
  # 空の正規化結果を「何も無い」と読まない（awk の不具合で全部素通しになるのを防ぐ）
  SCAN_CMD="$COMMAND"
fi

block() {
  echo "BLOCKED: $1" >&2
  if [ "${2:-}" != "" ]; then
    echo "Alternative: $2" >&2
  fi
  exit 2
}

# --- Pattern 0: customer / jointly operated repository write approval ---
# UserPromptSubmit records an exact, session-scoped grant. This PreToolUse
# check is fail-closed: a protected remote mutation cannot be inferred from
# requests such as "share the link" or "prepare the files".
# 検査対象のリポジトリ（= 利用者のプロジェクト）を解決する。
#
# ⚠️ plugin として配ると `$0` は **plugin のキャッシュ配下**になる（2026-09-10 実測）。
#    `dirname "$0"/../..` を「リポジトリのルート」として使うと、設定もログも
#    plugin の中を指す。設定は永久に見つからず、ログは全プロジェクトで共有される。
#    兄弟ファイル（`_advisory-log.sh` 等）を引くのに `$0` を使うのは正しい。
#    **プロジェクトを指したいときだけ**これを使う。
_project_dir() {
  if [ -n "${CLAUDE_PROJECT_DIR:-}" ]; then printf '%s' "$CLAUDE_PROJECT_DIR"; return; fi
  git rev-parse --show-toplevel 2>/dev/null || pwd
}

ROOT_DIR="$(_project_dir)"
EXTERNAL_WRITE_GUARD="$ROOT_DIR/scripts/external-repo-write-guard.py"

# Approval state is hook-owned. A model/tool command may not mint or edit it.
if printf '%s' "$SCAN_CMD" | grep -qE '(\.claude/logs/external-write-approvals|external-repo-write-guard\.py[[:space:]]+capture)'; then
  block "External-repository approval state is hook-owned and cannot be created from a tool command." \
        "Ask the user for a structured approval line in their next message."
fi
if printf '%s' "$SCAN_CMD" | grep -qE '(^|[|;&][[:space:]]*)(bash[[:space:]]+)?[^[:space:]]*pre-prompt-guard\.sh([[:space:]]|$)'; then
  block "UserPromptSubmit approval capture cannot be invoked from a tool command." \
        "Ask the user for a structured approval line in their next message."
fi

# ⚠️ 外部リポ write の判定には**リポ台帳が要る**（どれが顧客リポかを知らないと判定できない）。
#    台帳は各組織のもので配布物には入らないので、**guard が無い環境では
#    このパターンだけを skip する**。他のパターンは fail-closed のまま。
#    hook 全体を落とすと、受け取った側では Bash が 1 つも通らなくなる。
#    ⚠️ skip したことは**黙らずに 1 行出す**（免除が静かに恒久化しないように）。
if [ ! -f "$EXTERNAL_WRITE_GUARD" ]; then
  printf '%s\n' "[pre-bash-safety] 外部リポ write の判定を skip（リポ台帳が無いため）。" \
                 "  台帳を用意して scripts/external-repo-write-guard.py を置くと有効になります。" >&2
elif command -v python3 >/dev/null 2>&1; then
  _EXTERNAL_GUARD_OUT=$(printf '%s' "$INPUT" | python3 "$EXTERNAL_WRITE_GUARD" guard 2>&1)
  _EXTERNAL_GUARD_RC=$?
  if [ "$_EXTERNAL_GUARD_RC" -ne 0 ]; then
    printf '%s\n' "$_EXTERNAL_GUARD_OUT" >&2
    exit 2
  fi
elif printf '%s' "$SCAN_CMD" | grep -qE 'git[[:space:]]+([^[:space:]]+[[:space:]]+)*push|gh[[:space:]]+(api|pr|issue|release|repo|workflow)|curl[[:space:]].*(-X|--request)'; then
  block "python3 is required to classify remote write targets; remote mutation blocked fail-closed." \
        "Install python3, or perform read-only inspection only."
fi

# --- Pattern 1: Catastrophic rm (root/home/cwd/parent) ---
# Matches: rm -rf / | rm -rf /* | rm -rf ~ | rm -rf ~/ | rm -rf . | rm -rf ..
#          rm -rf $HOME | rm -rf ${HOME} | rm -rf $HOME/ （裸のホーム）
# ⚠️ 引用で的を囲うだけで素通りしていた（2026-10-06・rm -rf "/" / rm -rf '~' が exit 0）。
#    _strip-command.awk は本物の引数の引用符を残す（説明文と区別するため）ので、rm の的の判定だけ
#    引用符を外した写し（RM_SCAN）で見る。引用の外しは Pattern 1 に閉じる（他パターンは引用符を使う）。
RM_SCAN=$(printf '%s' "$SCAN_CMD" | LC_ALL=C tr -d '\042\047')   # " と ' を落とす
BAD_RM_PREFIX='(^|[[:space:]])rm[[:space:]]+([^[:space:]]+[[:space:]]+)*-[a-zA-Z]*[fF][a-zA-Z]*[[:space:]]+([^[:space:]]+[[:space:]]+)*'
BAD_RM_TARGETS='(/([[:space:]]|$|\*)|~([[:space:]]|$|/)|\$HOME([[:space:]]|$)|\$HOME/([[:space:]]|$)|\$\{HOME\}([[:space:]]|$)|\$\{HOME\}/([[:space:]]|$)|\.([[:space:]]|$)|\.\.([[:space:]]|$))'
if printf '%s ' "$RM_SCAN" | grep -qE "${BAD_RM_PREFIX}${BAD_RM_TARGETS}"; then
  block "Destructive rm targeting /, ~, \$HOME, ., or .. detected." "Remove specific files by name (e.g., rm path/to/file)."
fi

# Also catch --force variant
if printf '%s ' "$RM_SCAN" | grep -qE '(^|[[:space:]])rm[[:space:]]+([^[:space:]]+[[:space:]]+)*--force[[:space:]]+([^[:space:]]+[[:space:]]+)*'"$BAD_RM_TARGETS"; then
  block "Destructive rm --force targeting /, ~, \$HOME, ., or .. detected." "Remove specific files by name."
fi

# --- Pattern 2: Force push to main/master ---
# ⚠️ 2026-08-25 の過検出: 判定を **コマンド行全体** に対して行っていたため、
#    `git branch -f <新ブランチ> HEAD && git push -q -u origin <feature> ; gh pr create --body "... main ..."`
#    が「force flag(-f) あり + git push あり + main あり」で block された。
#    3 つの手がかりが **別々のコマンド** から集まっていた。機械が正常に切る操作を
#    人の語彙で審査すると、正常が毎回ブロックされ回避が常態化し、
#    回避されたゲートは本物の違反も素通しする（common-mistakes の既知パターン）。
#
# 直し方: 区切り（&& || ; | 改行）で **セグメントに分け、同じセグメントの中で**
#    force flag と git push と main/master が揃ったときだけ落とす。
#    リテラルのコマンドに対して検出力は落ちない（`git push -f origin main` も
#    `cd x && git push --force origin main` も同一セグメント内で揃う）。
_force_push_to_main() {
  # 全体に git push が無ければ、どのセグメントにも無い（判定は同じ・セグメントごとに grep を
  # 起こすと、heredoc の $(…) を多数含むコマンドで 10 秒を超えた — 2026-10-05 実測）
  printf '%s' "$1" | grep -qE 'git[[:space:]]+push' || return 1
  # tr は各区切り文字を改行へ写像する（BSD/GNU 共通）。&& / || は空セグメントになる。
  # ( ) ` も区切る（Pattern 3 と同じ切り方。`(git push -f origin main)` の `main)` を取り逃さない・2026-10-05）
  # ⚠️ printf は '%s\n' にすること。末尾に改行が無いと read が最後のセグメントを
  #    読まずに EOF で抜け、**1 件も検査されないまま素通り**する（実測で踏んだ）。
  # shellcheck disable=SC2020  # 6 種の区切りをすべて改行へ（語の置換ではない）
  printf '%s\n' "$1" | tr '&|;()`' '\n\n\n\n\n\n' | while IFS= read -r _seg; do
    printf '%s ' "$_seg" | grep -qE 'git[[:space:]]+push' || continue
    printf '%s ' "$_seg" | grep -qE '(main|master)([[:space:]]|$)' || continue
    if printf '%s ' "$_seg" | grep -qE '(--force([[:space:]]|=|$)|--force-with-lease|[[:space:]]-f([[:space:]]|$))'; then
      echo HIT
      break
    fi
  done | grep -q HIT
}
if _force_push_to_main "$SCAN_CMD"; then
  block "Force push to main/master is prohibited." "Open a PR from a feature branch instead."
fi

# --- Pattern 3: Direct push to main/master (non-force) ---
# 例外: 「main 直 push が正しい運用」のリポ（運用・文書リポなど）だけを許す。
#
# ⚠️ **リポ名をここに書かない**（2026-09-09 パラメータ化）。設定から読む。
#    ハードコードのまま配ると、受け取った側では例外が 1 つも効かず、
#    こちらのリポ名だけが特別扱いされた状態で出ていく。
#
#    HARNESS_DIRECT_PUSH_REPOS  カンマ区切り。origin の URL に**部分一致**したら許す。
#    既定は空 = **どのリポでも PR を要求する**（受け取った側で安全側に倒れる）。
#
# ⚠️ 2026-09-11〜16 の過検出（consumer 3 リポ・台帳 false-positive 4 件）: 判定を
#    **コマンド行全体への 1 本の正規表現** `git push ( 任意の語 )* main` で行っていたため、
#    語の並びが `&&` `;` `|` を越え、feature へ push した**後ろの** `gh pr create --base main` /
#    `echo … main` / `--evidence "…main…"` の main を拾った。このゲート自身が Pattern 9 で案内する
#    代替手順（push -u origin <type>/<slug> && gh pr create --base main …）も止めていた。
#    逆に push 先を `<src>:<dst>` で書く refspec（HEAD:main / feat/x:main）は main の前に空白が
#    無いので**素通りしていた**（止めるべき直 push が exit 0）。
#
# 直し方: Pattern 2 と同じく区切り（&& || ; | 改行 ( ) `）でセグメントに分け、**git push の
#    push 先だけ**を見る。引用の中身は _strip-command.awk が 1 語に畳んでいるので、説明文の中の
#    語はここに語として現れない（引用しただけの本物の引数 "main" は引用符を外して読む）。
#      - `git [-C <dir> | -c <k=v> | --opt …] push [opts] <repo> <refspec>…`
#      - 各語の先頭の + を外し、最後の : より後ろ（dst）を取り、refs/heads/ を外して main / master と比べる
#        （`:main` = main の削除も止める / `main:feat/x` は push 先が feat/x なので通す）
#      - リダイレクト（> main.log）と値を取るオプション（-o / --push-option / --repo …）の値は見ない
#      - 第 1 引数（リモート名）も比べる（`git push main` を従来どおり止める・安全側）
#    判定器（awk）自体が落ちたときは**止める側**に倒す（落ちた判定器を「該当なし」と読まない）。
#    ⚠️ `sub(/.*\//, …)` のような先頭 `.*` は長い語で二乗になる（50KB の引用 1 語で 5 秒・実測）。
#       「最後の / や : より後ろ」は index で切る。
_direct_push_to_main() {
  # shellcheck disable=SC2020  # 6 種の区切りをすべて改行へ（語の置換ではない）
  _dp_out=$(printf '%s\n' "$1" | tr '&|;()`' '\n\n\n\n\n\n' | awk -v q="'" '
    function clean(x) { gsub(q, "", x); gsub(/"/, "", x); return x }
    function after(x, c,   p) { while ((p = index(x, c)) > 0) x = substr(x, p + 1); return x }
    function base(x) { if (length(x) > 256) return ""; sub(/^\\/, "", x); return after(x, "/") }
    function tomain(r) {
      sub(/^\$/, "", r); sub(/^\+/, "", r); r = after(r, ":"); sub(/^refs\/heads\//, "", r)
      return (r == "main" || r == "master")
    }
    END { if (hit) print "HIT" }
    hit { next }
    {
      n = split($0, w, /[ \t]+/)
      for (k = 1; k <= n; k++) w[k] = clean(w[k])
      for (i = 1; i <= n; i++) {
        if (base(w[i]) != "git") continue
        j = i + 1
        while (j <= n && (w[j] == "" || w[j] ~ /^-/)) {
          if (w[j] ~ /^(-C|-c|--git-dir|--work-tree|--namespace|--config-env|--super-prefix)$/) j++
          j++
        }
        if (j > n || w[j] != "push") continue
        sk = 0; dd = 0
        for (k = j + 1; k <= n; k++) {
          t = w[k]
          if (t == "") continue
          if (sk) { sk = 0; continue }
          if (t ~ /^[0-9]*[<>]/) { if (t ~ /^[0-9]*[<>]+$/) sk = 1; continue }
          if (!dd && t == "--") { dd = 1; continue }
          if (!dd && t ~ /^-/) {
            if (t ~ /^(-o|--push-option|--repo|--receive-pack|--exec)$/) sk = 1
            continue
          }
          if (tomain(t)) { hit = 1; next }
        }
      }
    }') || {
    echo "[pre-bash-safety] ⚠️ Pattern 3（直 push）の判定器が失敗 — 安全側で止めます。" >&2
    return 0
  }
  [ "$_dp_out" = "HIT" ]
}
if _direct_push_to_main "$SCAN_CMD"; then
  _OPS_REMOTE=$(git remote get-url origin 2>/dev/null || true)
  _ALLOWED=0
  _ALLOW_LIST="${HARNESS_DIRECT_PUSH_REPOS:-}"
  if [ -n "$_ALLOW_LIST" ] && [ -n "$_OPS_REMOTE" ]; then
    _OLD_IFS="$IFS"; IFS=','
    for _pat in $_ALLOW_LIST; do
      [ -z "$_pat" ] && continue
      if printf '%s' "$_OPS_REMOTE" | grep -qF "$_pat"; then _ALLOWED=1; break; fi
    done
    IFS="$_OLD_IFS"
  fi
  if [ "$_ALLOWED" -eq 0 ]; then
    block "Direct push to main/master is prohibited." \
          "Push to a feature branch and open a PR: git push -u origin <type>/<slug> && gh pr create --base main --fill"
  fi
fi

# --- Pattern 3b: gh api で main/master の ref を直に書く（git push を経由しない直 push）---
# `gh api -X PUT|POST|PATCH|DELETE … refs/heads/{main,master}` は Pattern 3 と同じ「main 直書き」を
# push ではなく API で通す。本来は Pattern 0（external-repo-write-guard）が扱うが、guard はリポ台帳に
# 依存し配布物には入らない（guard 不在の既定構成では Pattern 0 は skip される）。ref 直書きだけは
# 台帳に依らず常に止める。読み取り（-X 無し / GET）は止めない。書く method + protected ref の
# 3 条件が揃ったときだけなので誤検出は小さい（HARNESS_DIRECT_PUSH_REPOS の例外はここでは見ない=安全側）。
if printf '%s' "$SCAN_CMD" | grep -qE '(^|[[:space:]])gh[[:space:]]' \
   && printf '%s' "$SCAN_CMD" | grep -qE '(^|[[:space:]])api([[:space:]]|$)' \
   && printf '%s' "$SCAN_CMD" | grep -qE '(-X|--method)[[:space:]]+(PUT|POST|PATCH|DELETE)' \
   && printf '%s' "$SCAN_CMD" | grep -qE 'refs/heads/(main|master)([^A-Za-z0-9_./-]|$)'; then
  block "Writing refs/heads/main|master directly via gh api bypasses the push gate." \
        "Push to a feature branch and open a PR: git push -u origin <type>/<slug> && gh pr create --base main --fill"
fi

# --- Pattern 4: git reset --hard ---
if printf '%s' "$SCAN_CMD" | grep -qE 'git[[:space:]]+reset[[:space:]]+.*--hard'; then
  block "git reset --hard discards committed changes." "Use git stash (save changes) or git revert (safe undo)."
fi

# --- Pattern 5: git clean -f (delete untracked files) ---
if printf '%s' "$SCAN_CMD" | grep -qE 'git[[:space:]]+clean[[:space:]]+(-[a-zA-Z]*f|--force)'; then
  block "git clean -f permanently deletes untracked files." "Run 'git clean -n' (dry run) first."
fi

# --- Pattern 6: Fork bomb ---
if printf '%s' "$SCAN_CMD" | grep -qE ':[[:space:]]*\([[:space:]]*\)[[:space:]]*\{[^}]*:[[:space:]]*\|[[:space:]]*:'; then
  block "Fork bomb pattern detected."
fi

# --- Pattern 7: Filesystem-destroying commands ---
if printf '%s' "$SCAN_CMD" | grep -qE '(^|[^a-zA-Z_])mkfs\.'; then
  block "mkfs (filesystem creation) is destructive." "If intentional, run manually outside Claude Code."
fi
if printf '%s' "$SCAN_CMD" | grep -qE '(^|[^a-zA-Z_])dd[[:space:]]+[^;|&]*of=/dev/'; then
  block "dd writing to /dev/ device is destructive." "If intentional, run manually outside Claude Code."
fi

# --- Pattern 8: Skip hooks / bypass signing ---
# --no-verify には短い形 -n があり（commit では -n = --no-verify。push の -n は dry-run で別物）、
# -nm "x" / -anm "x" のようにまとめても効く。長い形も一意な先頭部分（--no-verif 等）で通る。
# 2026-11-10 まで長い形だけを見ていて、`git commit -n` と `git -C <dir> commit --no-verify` は素通りだった。
# まとめた短い形は、引数を取る文字（-m -F -C -c -t 等）より前に n があるときだけ -n と読む（-mn は -m "n"）。
_GIT_PRE8='((-C|-c)[[:space:]]+[^[:space:]]+[[:space:]]+|-[^[:space:]]+[[:space:]]+)*'
if printf '%s' "$SCAN_CMD" | grep -qE "git[[:space:]]+${_GIT_PRE8}commit([[:space:]]+[^;|&]*)?[[:space:]](--no-veri[a-z]*|-[aeiopqsvz]*n[a-zA-Z]*)([[:space:]]|$)"; then
  block "git commit --no-verify bypasses the pre-commit quality gate." "Fix the issue the hook reports, don't bypass it."
fi

# --- Pattern 8b: hooksPath の差し替えで hook を丸ごと外す（2026-11-10・#157 に記録していた抜け道） ---
# `git -c core.hooksPath=/dev/null commit …` は --no-verify と同じく pre-commit / commit-msg / pre-push を 1 つの引数で無効にする。
# 1 回限りの -c も、`git config core.hooksPath <別の場所>` で常に外す形も止める。
# 案内している正規の設定 `git config core.hooksPath .githooks`（CLAUDE.md・クラウドのセッションの手順）だけは通す。
if printf '%s' "$SCAN_CMD" | grep -qiE "git[[:space:]]+([^;|&]*[[:space:]])?-c[[:space:]]*core\.hookspath="; then
  block "git -c core.hooksPath=… bypasses every git hook (same as --no-verify)." "Fix the issue the hook reports and commit normally."
fi
# 引用で包んだ -c 'core.hooksPath=…' と、環境変数で渡す形（GIT_CONFIG_PARAMETERS / GIT_CONFIG_KEY_n）は SCAN_CMD では引用が消えるので生の文字列で見る
if printf '%s' "$COMMAND" | grep -qiE -e "-c[[:space:]]+[\"']core\.hookspath=|GIT_CONFIG_PARAMETERS=[^[:space:]]*core\.hookspath|GIT_CONFIG_KEY_[0-9]+=[\"']?core\.hookspath"; then
  block "Overriding core.hooksPath (quoted -c or GIT_CONFIG_*) bypasses every git hook." "Fix the issue the hook reports and commit normally."
fi
if printf '%s' "$SCAN_CMD" | grep -iE "git[[:space:]]+([^;|&]*[[:space:]])?config[[:space:]]+([^;|&]*[[:space:]])?core\.hookspath([[:space:]]|$)" \
   | grep -viqE "core\.hookspath[[:space:]]+(\./)?\.githooks/?([[:space:]]|;|&|\||$)" \
   && ! printf '%s' "$SCAN_CMD" | grep -qiE "config[[:space:]]+(--get|--list|-l)([[:space:]]|$)|core\.hookspath[[:space:]]*($|;|&|\|)"; then
  block "Pointing core.hooksPath away from .githooks disables the repo's git hooks." "Use: git config core.hooksPath .githooks"
fi

# --- Pattern 9: git push --no-verify (bypasses .githooks/pre-push) ---
# standards/branch-and-release.md §3-3 は「main 直 push の強制は .githooks/pre-push が担う」と
# 定めるが、--no-verify はそのゲートを 1 フラグで丸ごと無効化する。リモート側も crew main は
# 管理者を保護から除外している構成では、直 push は CI でも
# 捕捉されない（＝この 1 フラグでゲート資産の無検査 merge が通る）。Pattern 8 の commit 形と対。
#
# 短縮形の注意: `git push -n` は --no-verify **ではなく --dry-run**（送信しない安全な確認）。
# 誤って block しないよう、ここでは長い形 --no-verify のみを見る。
# 既知の限界: Pattern 8 と同じく、コマンド文字列がクォート内にある場合（bash -c "...")は検出しない。
_GIT_GLOBAL_OPTS='(-c[[:space:]]+[^[:space:]]+[[:space:]]+|-[^[:space:]]+[[:space:]]+)*'
if printf '%s' "$SCAN_CMD" | grep -qE "git[[:space:]]+${_GIT_GLOBAL_OPTS}push[[:space:]]+[^;|&]*--no-verify"; then
  block "git push --no-verify bypasses the .githooks/pre-push gate (branch policy)." \
        "Read why the hook blocked it, then either split the commit into docs/ops-only changes (docs/ops 用のパスと prefix のみ), or push a feature branch and open a PR: git checkout -b <type>/<slug> && git push -u origin <type>/<slug> && gh pr create --base main --fill && gh pr merge --auto --squash"
fi

# --- Pattern 10: ブランチ同一性（共有 checkout で別ブランチへコミットさせない）---
# 2026-09-04: `git rev-parse --abbrev-ref HEAD` で main を確認して作業したのに、
# 数分後の commit が `docs/some-slug-20260904` に乗った。並行セッションが
# 同じ主 checkout を switch していた（同日のログに実セッション 4 本が混在）。
# 同型は 2026-07-10 にも起きている（偽 CAP 起票が main へ push・即 revert）。
# 判定は「私が作業していたブランチ（session 単位の pin）」と現在の HEAD の突合。
# ⚠️ script 不在時は **allow + 大声の警告**（全 commit を止めると self-lockout=L3 になる）。
BRANCH_PIN_GUARD="$ROOT_DIR/scripts/branch-pin-guard.sh"
if [ -x "$BRANCH_PIN_GUARD" ]; then
  # commit 以外は guard 側が黙って通す（対象判定を 1 箇所に閉じるため呼び出しは無条件）
  if ! _PIN_OUT=$(printf '%s' "$INPUT" | "$BRANCH_PIN_GUARD" --check --cmd "$SCAN_CMD" 2>&1); then
    block "$_PIN_OUT" \
          "自分の worktree を切ってそこでコミットしてください: git worktree add -q <path> -b <type>/<slug> origin/main"
  fi
  [ -n "$_PIN_OUT" ] && printf '%s\n' "$_PIN_OUT" >&2
elif printf '%s' "$SCAN_CMD" | grep -qE 'git([[:space:]]+(-[Cc][[:space:]]+[^[:space:]]+|--[^[:space:]]+|-[^[:space:]]+))*[[:space:]]+commit([[:space:]]|$)'; then
  echo "⚠️  pre-bash-safety: scripts/branch-pin-guard.sh が見つからないため、ブランチ同一性を検査できません。" >&2
  echo "    これは『同じブランチである』という意味ではありません（未検査のまま通しました）。" >&2
fi

# --- Advisory A1: PR をタイトル検索で特定して操作しない（2026-11-10 K-013・止めない） ---
# タイトル検索で選んだ PR を merge / close して、無関係な PR を操作した（事故台帳 E-4）。
# 同じコマンドの中で `gh pr list --search` / `in:title` の結果を merge / close / edit / ready に渡す形に、
# ブランチ名（headRefName）で照合する手順を返す。番号を知っている形・--head で引く形には何も出さない。
if printf '%s' "$COMMAND" | grep -qE 'gh[[:space:]]+pr[[:space:]]+(merge|close|edit|ready|reopen)' \
   && printf '%s' "$COMMAND" | grep -qE -e '(^|[[:space:]])(--search|-S)([[:space:]=]|$)|in:title'; then
  "$SCRIPT_DIR/_advisory-log.sh" pre-bash-safety "pr-by-title" || true
  _A1='[pre-bash-safety] PR をタイトル検索で選んで操作しようとしている。似た題の別の PR を merge / close した事故がある。ブランチ名で特定する: gh pr list --head <branch> --json number,headRefName（headRefName が自分のブランチと一致するものだけ）。番号を確かめたなら、その番号で指して打ち直す。'
  if command -v jq >/dev/null 2>&1; then
    jq -nc --arg c "$_A1" '{hookSpecificOutput:{hookEventName:"PreToolUse",additionalContext:$c}}'
  elif command -v python3 >/dev/null 2>&1; then
    python3 -c 'import json,sys; print(json.dumps({"hookSpecificOutput":{"hookEventName":"PreToolUse","additionalContext":sys.argv[1]}}, ensure_ascii=False))' "$_A1"
  fi
fi

# All checks passed — allow execution
exit 0
