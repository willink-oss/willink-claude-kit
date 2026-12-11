#!/bin/bash
# =============================================================
# pre-file-protect.sh — PreToolUse hook for Write/Edit tools (and Codex apply_patch)
# Reads hook JSON from stdin, blocks access to sensitive files.
# Exit: 0 = allow, 2 = block (fail-closed on parse error).
#
# 編集先の取り出し方（2026-11-10・f-2026-10-09-004 / f-2026-10-20-002）:
#   - Claude Code の Write / Edit / MultiEdit: tool_input.file_path（NotebookEdit は notebook_path）
#   - Codex の apply_patch: file_path が無く、パッチ本文（tool_input の input / command / patch 等・
#     文字列でも argv の配列でもよい）に `*** Add File: <path>` / `*** Update File: <path>` /
#     `*** Delete File: <path>` / `*** Move to: <path>` が並ぶ。**全部**を取り出して 1 本ずつ判定し、
#     1 本でも保護対象なら止める。
#   - どちらも取り出せない（file_path 無し・パッチの見出しが 0 本）は従来どおり fail-closed で止める。
#
# Self-test: bash pre-file-protect.sh --self-test  (block / pass / 代替手順)
# =============================================================
set -uo pipefail

SCRIPT_DIR="$(cd "$(dirname "$0")" && pwd)"

# --- self-test（verify.sh の 1b が拾う。本番と同じコードパス = 自分を hook として起動する） ---
_pfp_self_test() {
  _self="$SCRIPT_DIR/$(basename "$0")"
  _sh="${BASH:-bash}"
  if ! command -v jq >/dev/null 2>&1 && ! command -v python3 >/dev/null 2>&1; then
    echo "❗ jq も python3 も無い — hook JSON を作れない（検査不成立）" >&2; return 2
  fi
  _mk() { # <kind> <arg> → hook JSON。kind: path（Edit の file_path）/ patch（apply_patch の input）/ argv（command 配列）/ raw
    case "$1" in
      raw) printf '%s' "$2" ;;
      *) if command -v jq >/dev/null 2>&1; then
           case "$1" in
             path)  jq -nc --arg v "$2" '{tool_name:"Edit",tool_input:{file_path:$v}}' ;;
             patch) jq -nc --arg v "$2" '{tool_name:"apply_patch",tool_input:{input:$v}}' ;;
             argv)  jq -nc --arg v "$2" '{tool_name:"apply_patch",tool_input:{command:["apply_patch",$v]}}' ;;
           esac
         else
           python3 -c 'import json,sys
k,v=sys.argv[1],sys.argv[2]
ti={"path":{"file_path":v},"patch":{"input":v},"argv":{"command":["apply_patch",v]}}[k]
print(json.dumps({"tool_name":"Edit" if k=="path" else "apply_patch","tool_input":ti}))' "$1" "$2"
         fi ;;
    esac
  }
  # 既定は consumer（ハーネスの正本ではないリポ）として測る。hpath はハーネスの正本のリポとして測る（P-016）
  _tmpd=$(mktemp -d 2>/dev/null || mktemp -d -t pfp) || { echo "❗ 一時ディレクトリを作れない（検査不成立）" >&2; return 2; }
  # shellcheck disable=SC2064
  trap "rm -rf '$_tmpd'" EXIT
  mkdir -p "$_tmpd/consumer" "$_tmpd/harness/core/hooks"
  : > "$_tmpd/harness/core/hooks/pre-file-protect.sh"; : > "$_tmpd/harness/channels.json"
  _run() {
    _pd="$_tmpd/consumer"; _k="$1"; _ed=0
    [ "$_k" = "hpath" ] && { _pd="$_tmpd/harness"; _k=path; }
    [ "$_k" = "epath" ] && { _ed=1; _k=path; }
    _mk "$_k" "$2" | HARNESS_HOOKS_EDITABLE="$_ed" CLAUDE_PROJECT_DIR="$_pd" "$_sh" "$_self" >/dev/null 2>&1; echo $?
  }
  _p=0; _f=0; _nb=0; _np=0; _na=0
  _chk() { # <side> <want> <label> <got>
    case "$1" in block) _nb=$((_nb+1)) ;; pass) _np=$((_np+1)) ;; alt) _na=$((_na+1)) ;; esac
    if [ "$4" = "$2" ]; then _p=$((_p+1)); echo "  ✅ [$1] $3"
    else _f=$((_f+1)); echo "  ❌ [$1] $3（期待 exit $2 / 実際 exit $4）"; fi
  }
  # 表: <side> | <want> | <kind> | <label> | <arg>（arg 中の改行は @@NL@@）
  #     ⚠️ label に「 | 」を書かない
  while IFS= read -r _line; do
    case "$_line" in ''|'#'*) continue ;; esac
    _side=${_line%% | *}; _rest=${_line#* | }
    _want=${_rest%% | *}; _rest=${_rest#* | }
    _kind=${_rest%% | *}; _rest=${_rest#* | }
    _label=${_rest%% | *}; _arg=${_rest#* | }
    _arg=${_arg//@@NL@@/$'\n'}
    _chk "$_side" "$_want" "$_label" "$(_run "$_kind" "$_arg")"
  done <<'CASES'
# --- 止める側（Write / Edit） ---
block | 2 | path | .env | /r/.env
block | 2 | path | .env.local | /r/apps/web/.env.local
block | 2 | path | credentials.json | /r/credentials.json
block | 2 | path | 接頭辞つき（.freee-credentials.json） | /r/scripts/.freee-credentials.json
block | 2 | path | 実値の Secrets.xcconfig | /r/apps/ios/App/Config/Secrets.xcconfig
block | 2 | path | id_rsa | /home/u/.ssh/id_rsa
block | 2 | path | *.pem | /r/certs/server.pem
block | 2 | path | 雛形の名でも鍵の拡張子は止める（server.example.pem） | /r/certs/server.example.pem
block | 2 | path | .aws/credentials | /home/u/.aws/credentials
block | 2 | path | .claude/settings.json | /r/.claude/settings.json
block | 2 | path | .claude/review-gates.tsv | /r/.claude/review-gates.tsv
block | 2 | path | .git/config | /r/.git/config
block | 2 | path | 承認状態（hook 所有） | /r/.claude/logs/external-write-approvals/x.json
block | 2 | path | consumer の .claude/hooks の本体（P-016） | /r/.claude/hooks/pre-bash-safety.sh
block | 2 | path | consumer の .githooks/pre-commit（P-016） | /r/.githooks/pre-commit
block | 2 | path | consumer の .claude/willink-kit/hooks の本体（P-016） | /r/.claude/willink-kit/hooks/pre-commit-quality.sh
block | 2 | patch | consumer の .githooks をパッチで書く（P-016） | *** Begin Patch@@NL@@*** Update File: .githooks/commit-msg@@NL@@@@@NL@@-a@@NL@@+b@@NL@@*** End Patch
# --- 止める側（Codex apply_patch・f-2026-10-09-004 の修正で穴を開けていないこと） ---
block | 2 | patch | Update File: .env | *** Begin Patch@@NL@@*** Update File: .env@@NL@@@@ -1 +1 @@@@NL@@-A=1@@NL@@+A=2@@NL@@*** End Patch
block | 2 | patch | 2 本目だけが保護対象（Add 試験 + Update .env.local） | *** Begin Patch@@NL@@*** Add File: apps/web/test/x.test.ts@@NL@@+it('x')@@NL@@*** Update File: apps/web/.env.local@@NL@@@@@NL@@-A=1@@NL@@+A=2@@NL@@*** End Patch
block | 2 | patch | 相対パスの .git/config | *** Begin Patch@@NL@@*** Update File: .git/config@@NL@@@@@NL@@-a@@NL@@+b@@NL@@*** End Patch
block | 2 | patch | 相対パスの .claude/settings.json | *** Begin Patch@@NL@@*** Update File: .claude/settings.json@@NL@@@@@NL@@-a@@NL@@+b@@NL@@*** End Patch
block | 2 | patch | Move to: で保護対象へ改名 | *** Begin Patch@@NL@@*** Update File: notes.txt@@NL@@*** Move to: secrets.json@@NL@@@@@NL@@-a@@NL@@+b@@NL@@*** End Patch
block | 2 | patch | Delete File: id_rsa | *** Begin Patch@@NL@@*** Delete File: keys/id_rsa@@NL@@*** End Patch
block | 2 | argv | command 配列の形でも .env を止める | *** Begin Patch@@NL@@*** Update File: .env@@NL@@@@@NL@@-a@@NL@@+b@@NL@@*** End Patch
block | 2 | patch | Begin Patch だけで見出しが 0 本（解析できない）は fail-closed | *** Begin Patch@@NL@@*** End Patch
block | 2 | raw | file_path もパッチも無い（配線の bug）は fail-closed | {"tool_name":"Edit","tool_input":{}}
block | 2 | raw | JSON でない | not-json
# --- 通す側 ---
pass | 0 | path | 普通の画面ファイル | /r/apps/web/app/page.tsx
pass | 0 | path | .env.example | /r/.env.example
pass | 0 | path | 雛形 Secrets.example.xcconfig（f-2026-09-16-002・拡張子が後ろに付く形） | /r/apps/ios/App/Config/Secrets.example.xcconfig
pass | 0 | path | 雛形 secrets.sample.json | /r/config/secrets.sample.json
pass | 0 | path | 雛形 credentials.template.yaml | /r/config/credentials.template.yaml
pass | 0 | path | ディレクトリ名の secretary は対象外 | /r/secretary/notes.md
pass | 0 | path | hooks/review-gates.example.tsv | /r/.claude/willink-kit/hooks/review-gates.example.tsv
pass | 0 | patch | apply_patch の画面編集（f-2026-10-09-004） | *** Begin Patch@@NL@@*** Update File: apps/web/app/ops/templates/page.tsx@@NL@@@@@NL@@-a@@NL@@+b@@NL@@*** End Patch
pass | 0 | patch | apply_patch の新規試験（f-2026-10-20-002） | *** Begin Patch@@NL@@*** Add File: apps/web/test/posts.test.ts@@NL@@+import { it } from 'vitest'@@NL@@*** End Patch
pass | 0 | patch | 絶対パスの見出し | *** Begin Patch@@NL@@*** Update File: /r/apps/web/app/page.tsx@@NL@@@@@NL@@-a@@NL@@+b@@NL@@*** End Patch
pass | 0 | patch | 複数ファイル（Add + Update + Delete + Move to） | *** Begin Patch@@NL@@*** Add File: src/a.ts@@NL@@+a@@NL@@*** Update File: src/b.ts@@NL@@*** Move to: src/c.ts@@NL@@@@@NL@@-b@@NL@@+c@@NL@@*** Delete File: src/d.ts@@NL@@*** End Patch
pass | 0 | patch | 本文の行に .env と書いてあっても見出しでなければ対象外 | *** Begin Patch@@NL@@*** Update File: README.md@@NL@@@@@NL@@-x@@NL@@+copy .env.example to .env@@NL@@*** End Patch
pass | 0 | hpath | ハーネスの正本のリポでは .githooks を直してよい（P-016） | /r/.githooks/pre-commit
pass | 0 | hpath | ハーネスの正本のリポでは core の hook を直してよい | /r/core/hooks/pre-bash-safety.sh
pass | 0 | path | consumer の .claude/hooks に似た名の文書（docs/hooks.md）は対象外 | /r/docs/claude/hooks.md
pass | 0 | argv | command 配列の形の画面編集 | *** Begin Patch@@NL@@*** Update File: apps/web/app/page.tsx@@NL@@@@@NL@@-a@@NL@@+b@@NL@@*** End Patch
# --- 代替手順（止めたときの Alternative が案内する先で通る） ---
alt | 0 | path | .env の案内: .env.example を編集する | /r/.env.example
alt | 0 | patch | .env の案内: パッチでも .env.example なら通る | *** Begin Patch@@NL@@*** Update File: .env.example@@NL@@@@@NL@@-A=@@NL@@+B=@@NL@@*** End Patch
alt | 0 | path | Secrets.xcconfig の案内: 雛形 Secrets.example.xcconfig を編集する | /r/apps/ios/App/Config/Secrets.example.xcconfig
alt | 0 | hpath | hook の案内: ハーネスの正本のリポで直してから入れ直す | /r/core/hooks/pre-commit-quality.sh
alt | 0 | epath | 人が settings.json の env に HARNESS_HOOKS_EDITABLE=1 を書いたリポでは通す | /r/.claude/hooks/my-own-hook.sh
alt | 0 | path | 解析失敗の案内: file_path を明示した Edit で書く | /r/apps/web/test/posts.test.ts
alt | 0 | patch | 解析失敗の案内: 見出し（*** Update File: <path>）つきのパッチにする | *** Begin Patch@@NL@@*** Update File: apps/web/test/posts.test.ts@@NL@@@@@NL@@-a@@NL@@+b@@NL@@*** End Patch
CASES
  # CRLF のパッチ（表には CR を書けないので別に流す）
  _crlf=$(printf '*** Begin Patch\r\n*** Update File: .env\r\n@@\r\n-a\r\n+b\r\n*** End Patch\r\n')
  _chk block 2 "CRLF（本物の CR）のパッチでも .env を止める" "$(_run patch "$_crlf")"
  _t=$((_p + _f))
  echo
  echo "self-test(pre-file-protect): ${_t} 件のうち ${_p} 件 passed / ${_f} 件 failed（止める側 ${_nb} / 通す側 ${_np} / 代替手順 ${_na}）"
  # 分母ゼロを正常系にしない（下限は 2026-11-10 の件数。足したら上げる・下げない）
  if [ "$_nb" -lt 28 ] || [ "$_np" -lt 16 ] || [ "$_na" -lt 7 ]; then
    echo "❌ 件数が下限を割った（止める側 ≥ 28 / 通す側 ≥ 16 / 代替手順 ≥ 7）— 表から消していないか確認" >&2
    return 1
  fi
  [ "$_f" -eq 0 ]
}
if [ "${1:-}" = "--self-test" ]; then
  _pfp_self_test
  exit $?
fi

# --- Read hook JSON from stdin and extract the target path(s) ---
# Parse with jq when available; otherwise fall back to python3 (ships with
# macOS Command Line Tools). Failing closed when neither exists keeps this a
# fail-closed security hook while removing the hard single-point-of-failure on
# jq (a missing jq previously blocked ALL Write/Edit).
# FILE_PATH: tool_input.file_path（無ければ notebook_path）
# PATCH_TEXT: file_path が無いときだけ、tool_input 配下の文字列を全部つないだもの（apply_patch の本文）
INPUT=$(cat)
if command -v jq >/dev/null 2>&1; then
  FILE_PATH=$(printf '%s' "$INPUT" | jq -r '(.tool_input.file_path // .tool_input.notebook_path // empty) | strings' 2>/dev/null)
  PATCH_TEXT=""
  if [ -z "$FILE_PATH" ]; then
    PATCH_TEXT=$(printf '%s' "$INPUT" | jq -r '[(.tool_input // {}) | .. | strings] | join("\n")' 2>/dev/null)
  fi
elif command -v python3 >/dev/null 2>&1; then
  _py_get() { printf '%s' "$INPUT" | python3 -c 'import sys, json
mode = sys.argv[1]
def strings(x):
    if isinstance(x, str):
        yield x
    elif isinstance(x, dict):
        for v in x.values():
            yield from strings(v)
    elif isinstance(x, list):
        for v in x:
            yield from strings(v)
try:
    data = json.load(sys.stdin)
    ti = data.get("tool_input") or {}
    if mode == "path":
        v = ti.get("file_path") or ti.get("notebook_path") or ""
        sys.stdout.write(v if isinstance(v, str) else "")
    else:
        sys.stdout.write("\n".join(strings(ti)))
except Exception:
    pass' "$1" 2>/dev/null; }
  FILE_PATH=$(_py_get path)
  PATCH_TEXT=""
  [ -z "$FILE_PATH" ] && PATCH_TEXT=$(_py_get patch)
else
  echo "BLOCKED: pre-file-protect.sh requires jq or python3 (neither installed)." >&2
  echo "Install: brew install jq" >&2
  exit 2
fi

# apply_patch の見出しから編集先を全部取り出す（CR と行末の空白は落とす）
PATHS=""
if [ -n "$FILE_PATH" ]; then
  PATHS=$FILE_PATH
elif [ -n "$PATCH_TEXT" ]; then
  PATHS=$(printf '%s\n' "$PATCH_TEXT" | tr -d '\r' | sed -n \
    -e 's/^\*\*\* Add File: //p' \
    -e 's/^\*\*\* Update File: //p' \
    -e 's/^\*\*\* Delete File: //p' \
    -e 's/^\*\*\* Move to: //p' | sed 's/[[:space:]]*$//' | grep -v '^$')
  if [ -z "$PATHS" ]; then
    echo "BLOCKED: pre-file-protect.sh found no file_path and no '*** Add/Update/Delete File: <path>' header in the patch." >&2
    echo "Alternative: use an edit with an explicit file_path, or a patch whose every file has a '*** Update File: <path>' header." >&2
    exit 2
  fi
fi

if [ -z "$PATHS" ]; then
  echo "BLOCKED: pre-file-protect.sh could not parse tool_input.file_path (or an apply_patch body) from hook stdin." >&2
  echo "This is a hook bug — check hook wiring in .claude/settings.json." >&2
  exit 2
fi

block() {
  echo "BLOCKED: $1 (${FILE_PATH})" >&2
  if [ "${2:-}" != "" ]; then
    echo "Alternative: $2" >&2
  fi
  exit 2
}

check_path() {
FILE_PATH=$1
# 相対パス（apply_patch の見出し）は ./ を付けて */.git/config 等の照合に乗せる
case "$FILE_PATH" in
  /*|./*|../*) : ;;
  *) FILE_PATH="./$FILE_PATH" ;;
esac
FILENAME=$(basename "$FILE_PATH")

# --- Pattern 1: .env files (allow .env.example / .env.sample) ---
case "$FILENAME" in
  .env|.env.*)
    case "$FILENAME" in
      .env.example|.env.sample)
        : # allowed
        ;;
      *)
        block ".env files may contain secrets." "Edit .env.example (keys only, no values) and document in README."
        ;;
    esac
    ;;
esac

# --- Pattern 2: Credential / secret / key files (filename-based) ---
# Match by basename to avoid false positives like "secretary" in directory names.
# Case-insensitive shell globs via lowercased FILENAME.
# 雛形（basename に .example / .sample / .template を含む）は名前の行だけ対象外にする
# （2026-11-10・f-2026-09-16-002: Secrets.example.xcconfig のように拡張子が後ろに付く形）。
# 鍵の拡張子（*.pem 等）と id_rsa は雛形の名でも止める。
FN_LOWER=$(printf '%s' "$FILENAME" | tr '[:upper:]' '[:lower:]')
IS_TEMPLATE=0
case "$FN_LOWER" in
  *.example|*.sample|*.template|*.example.*|*.sample.*|*.template.*) IS_TEMPLATE=1 ;;
esac
case "$FN_LOWER" in
  id_rsa|id_rsa.*|id_ed25519|id_ed25519.*|id_ecdsa|id_ecdsa.*)
    block "Editing credential/secret/key files is prohibited." "Use AWS Secrets Manager, GitHub Secrets, or similar secure storage."
    ;;
  *.pem|*.p12|*.pfx|*.key)
    block "Editing credential/secret/key files is prohibited." "Use AWS Secrets Manager, GitHub Secrets, or similar secure storage."
    ;;
esac
if [ "$IS_TEMPLATE" -eq 0 ]; then
case "$FN_LOWER" in
  credential|credentials|credential.*|credentials.*|credential-*|credentials-*|credential_*|credentials_*)
    block "Editing credential/secret/key files is prohibited." "Use AWS Secrets Manager, GitHub Secrets, or similar secure storage. For a template, name it <name>.example.<ext>."
    ;;
  secret|secrets|secret.*|secrets.*|secret-*|secrets-*|secret_*|secrets_*)
    block "Editing credential/secret/key files is prohibited." "Use AWS Secrets Manager, GitHub Secrets, or similar secure storage. For a template, name it <name>.example.<ext>."
    ;;
  serviceaccountkey.json|firebase-adminsdk*.json)
    block "Editing credential/secret/key files is prohibited." "Use AWS Secrets Manager, GitHub Secrets, or similar secure storage."
    ;;
esac

# --- Pattern 2a: 接頭辞つきクレデンシャル名（2026-07-19 追加）---
# 上の case は全て「先頭一致」のため、{サービス}-credentials.json のような
# 接頭辞つきの実在命名を取りこぼしていた（本リポの scripts/.freee-credentials.json
# が実際に素通りしていた）。ここでは basename の「部分一致」で拾う。
# ただし *secret* を素で部分一致させると secret-scan-audit.py や
# external-credentials-registry.md 等の正当なドキュメント/ツールまで巻き込むため、
# **実際に秘密を格納しうる拡張子に限定**する（.md / .py / .sh 等は対象外）。
# .example / .sample / .template は雛形なので明示的に許可する（IS_TEMPLATE で外側から除外）。
case "$FN_LOWER" in
  *.md)
    : # ドキュメントは対象外
    ;;
  *credential*|*secret*|*apikey*|*api-key*|*api_key*|*token*)
    case "$FN_LOWER" in
      *.json|*.yaml|*.yml|*.txt|*.env|*.cfg|*.ini|*.conf|*.properties|*.toml)
        block "Editing credential/secret/key files is prohibited." "Use AWS Secrets Manager, GitHub Secrets, or similar secure storage."
        ;;
    esac
    ;;
esac
fi

# --- Pattern 2c: direnv (.envrc) — .env と同族だが従来の .env* 判定から漏れていた ---
case "$FN_LOWER" in
  .envrc|.envrc.*)
    block "Editing .envrc (direnv) is prohibited — it commonly holds secrets." "Use .env.example for templates, or store secrets in a secret manager."
    ;;
esac

# --- Pattern 2b: .aws/credentials (path-level, filename-agnostic) ---
case "$FILE_PATH" in
  */.aws/credentials|*/.aws/credentials.*)
    block "Editing credential/secret/key files is prohibited." "Use AWS Secrets Manager, GitHub Secrets, or similar secure storage."
    ;;
esac

# --- Pattern 3: Harness self-modification prevention ---
# review-gates.tsv は review-gate.sh が各行を eval する（= 実行される設定）。settings.json と同じく
# Claude の Write/Edit では触らせない（2026-09-17 consumer の自動レビュー指摘: 注入された 1 行が以後の全 prompt で走る）。
# 同梱の review-gates.example.tsv（hooks/ 配下の雛形）は eval されないので対象外。
case "$FILE_PATH" in
  *.claude/settings.json|*.claude/settings.local.json)
    block "Direct modification of .claude/settings.json is prohibited." "Use the /update-config skill or ask the 責任者 to edit manually."
    ;;
  *.claude/review-gates.tsv)
    block "Direct modification of .claude/review-gates.tsv is prohibited (review-gate.sh evals every line)." "Ask the 責任者 to edit it manually, or edit outside Claude Code."
    ;;
esac

# --- Pattern 3b: consumer では hook の本体を Claude に書かせない（2026-11-10 P-016）---
# pre-file-protect が守っていたのは settings.json と review-gates.tsv だけで、install.sh 経路の consumer では
# hook の本体（.claude/hooks/・.githooks/・.claude/willink-kit/hooks/）を Write / Edit で書き換えられた。
# 強いモデルほど、止められた時にハーネスの側を直して通そうとする。hook を直すのはハーネスの正本のリポで、
# そこでは止めない（正本 = プロジェクトに core/hooks/pre-file-protect.sh と channels.json が在る）。
# 雛形 *.example.tsv は eval されないので対象外。
# 自前の hook を育てているリポ（運営リポ等）は、人が .claude/settings.json の env に
# HARNESS_HOOKS_EDITABLE=1 を書いて外す（settings.json は Pattern 3 で Claude が書けないので、人の判断になる）。
if [ "$IS_HARNESS_REPO" -eq 0 ] && [ "${HARNESS_HOOKS_EDITABLE:-0}" != "1" ]; then
  case "$FILE_PATH" in
    *.example.tsv) : ;;
    */.claude/hooks/*|*/.githooks/*|*/.claude/willink-kit/hooks/*|*/.husky/harness-pre-commit.sh)
      block "Editing the harness hooks in a consumer repository is prohibited (the agent must not loosen its own gates)." \
            "Fix the code the hook reports. If the hook itself is wrong, fix it in the harness source repository (core/hooks/) and reinstall, or ask the 責任者 to edit it outside Claude Code (a repo that grows its own hooks: the 責任者 sets HARNESS_HOOKS_EDITABLE=1 in .claude/settings.json env)."
      ;;
  esac
fi

# --- Pattern 4: .git internal files ---
case "$FILE_PATH" in
  */.git/config|*/.git/HEAD|*/.git/objects/*|*/.git/refs/*|*/.git/index)
    block "Direct modification of .git internals is prohibited." "Use git commands (git config, git update-ref, etc.)."
    ;;
esac

# --- Pattern 5: external-repository approval state (hook-owned) ---
case "$FILE_PATH" in
  */.claude/logs/external-write-approvals/*)
    block "External-repository approval state is hook-owned." \
          "Ask the user for a structured approval line in their next message."
    ;;
esac
}

# ハーネスの正本のリポか（Pattern 3b）。プロジェクトは CLAUDE_PROJECT_DIR を優先する（$0 から推測しない）
_PD="${CLAUDE_PROJECT_DIR:-$(git rev-parse --show-toplevel 2>/dev/null || pwd)}"
IS_HARNESS_REPO=0
[ -f "$_PD/core/hooks/pre-file-protect.sh" ] && [ -f "$_PD/channels.json" ] && IS_HARNESS_REPO=1

# 1 本ずつ判定する（block は exit 2 で抜ける = 1 本でも保護対象なら全体を止める）
while IFS= read -r _p; do
  [ -n "$_p" ] || continue
  check_path "$_p"
done <<EOF
$PATHS
EOF

# All checks passed — allow execution
exit 0
