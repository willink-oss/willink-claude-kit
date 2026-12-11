# Changelog

All notable changes follow [Keep a Changelog](https://keepachangelog.com/en/1.1.0/) and [SemVer](https://semver.org/).

## [Unreleased]

## [2.11.0] - 2026-12-11

**Status**: 毎ターン読み込む文脈を減らす仕組みと、念押しの hook の絞り込み。

### Added

- **`scripts/context-budget.py`・skill `token-diet`** — CLAUDE.md と `@` の読み込み・skill の一覧が毎ターンどれだけ載るかを近似のトークンで測り、予算を超えたら止める。
- **`hooks/pre-bash-trim-output.sh`** — テストやビルドの長い出力を、失敗の行と末尾に絞って返す（終了コードと全文は残す）。使う側が `.claude/token-diet.json` で有効にした時だけ動く。
- **`hooks/session-end-check.sh`** — セッションの終わりに、commit していない変更と push していない commit を数えて知らせる（止めない）。

### Changed

- **`hooks/pre-status-verify-guard.sh`** — 状態の報告の依頼の時だけ動くように絞り、足す文を 1 行にした。前は「状況・残り・下書き・料金」などの語のどれか 1 つで動き、ほぼ全部の依頼に確かめの手順を足していた。
- skill の description を短くした（一覧の読み込みを減らす）。
- `scripts/test/test_a11y_static_gate.sh` — 検査器が `gh`・`aws`・`git` を呼ばないことを見る形にした（self-test で自分自身を子プロセスで起こすのは許す）。

## [2.10.2] - 2026-10-02

**Status**: 公開用の開発標準に、社内の決定番号が 1 件残っていたのを取り除く。

### Fixed

- **`docs/standards/development-standards.md`** — 和文に続けて書いた社内の決定番号（`Firebase推奨ADR-001に基づく`）が残っていた。正本の検査が漢字を英字と同じ「単語の一部」として扱い、番号の切れ目を見落としていたため。正本の検査と公開用の変換を直し、テストを足した。
- **`scripts/govern.py`** — 承認印の語彙 `CEO承認` に、公開物に残す理由の注記を足した（動作は変わらない）。

## [2.10.1] - 2026-10-01

**Status**: 社内の販売文書が OSS に混ざっていたのを取り除き、開発標準を公開する。

### Removed

- **`docs/harness/product-readme.md` / `docs/harness/oss-vs-pro.md`** — 有料版の販売文書が、正本の export でディレクトリごと OSS に出ていた（v2.7.0 〜 v2.10.0）。中身も古く（「無料版は skill 17 本」など）、今の kit の実物と合っていなかった。正本では、公開してよいかをファイルごとに台帳で宣言し、宣言の無いファイルは出さない形にした。

### Added

- **`docs/standards/development-standards.md`** — 開発標準（汎用部）の公開用の版。社内の決定番号・役職名・社内のパスを落としてある。
- **`docs/harness/export-files.txt`** — 正本から export した全ファイルの一覧（次の export で、外したファイルを公開先からも消すのに使う）。

## [2.10.0] - 2026-09-26

**Status**: 細かく詰めた仕様 1 本から PR まで、人が外から見守る中で実装しきる **`/oneshot`** が入る。あわせて Claude Opus 5.5 の手引きに合わせた（途中報告で止まった手番を完了と扱わない・reviewer は merge を止める指摘だけ・`/build` の進め方）。

### Added

- **`skills/oneshot` — 契約して、見守る中で PR まで実装しきる。** 最初に利用者と対話して決定論の完了条件（新規・回帰・境界の 3 種・壊せば赤になる 1 手・予算）を `oneshot.yaml` に落とし、利用者が spec.md を見て「走らせてよい」と言ったら `/build` の phase を `goal-loop` で外側から回す。**完了は exit code だけ・PR を開いて止まる・merge しない。** 道具: `scripts/oneshot-spec.py`（候補出し・spec.md）/ `scripts/oneshot-preflight.py`（契約の検査・red-first・毎周の判定・予算と割り込み・mutation・state の更新）/ `scripts/oneshot-report.py`（分母つきの報告書）/ 共通部品 `scripts/_oneshot.py`。独立レビュー 3 回で「止めるべきものを通す」誤り 9 件を直してから入れた（rename で違反が見えない・commit 後に作業ツリーだけ戻す・自分で再開する経路 など）。柵が守る範囲と残る穴は `docs/harness/` の設計の §4.1 相当に明記（誤りへの柵で、意図して外すエージェントへの柵ではない）。
- **hooks 3 本（`oneshot/state.json` が無いリポでは何もしない）**: `pre-oneshot-scope.sh`（無人区間で scope 外・契約・gate 設定への書き込みと、merge / deploy / publish / 書き込み系 HTTP を止める・ツール経由の resume を止める）/ `stop-oneshot-continue.sh`（未完了の完了条件を名指しして、報告だけで手番を終えさせない・同じ未完了で 3 回まで）/ `post-oneshot-elapsed.sh`（経過 / 予算を渡す）。登録は 10 → **13 本**。
- **`skills/report-shape` + `scripts/report-shape-check.py` / `scripts/state-doc-shape-check.py`** — 報告と引き継ぎ文書の「形」（4 段・判断は 5 点で 3 件まで・件数は分母つき・状態文書の行数 floor）を機械で守る。
- **`scripts/consumer-check.sh` / `scripts/hook-wiring-check.py`** — consumer でハーネスが効いているかの検査（plugin 経路・fixture・git hook）と、hook の配線経路が 1 本か（plugin と inline の二重登録）の検査。`HARNESS_ROOT` が相対パスでも pre-commit の probe が hook を見つける（CI で exit 127 だった件）。

### Fixed

- **`scripts/check-kit-enabled.sh`（doctor）を今の kit の実物に合わせた。**
  - 古い表示「hooks は settings.json へ自動登録されない」をやめた（2.7.0 以降、hook は `hooks/hooks.json` で登録される）。代わりに hooks.json の登録本数と、参照先が実在して実行可能かを数える。hooks.json が無い・壊れている・参照先が欠けていれば NG。
  - 止める hook の実挙動を確かめる段を足した（`pre-file-protect.sh` に `.env` への Write を渡して exit 2、普通のファイルで exit 0）。入力を渡すだけで、ファイルは作らない。
  - `installed_plugins.json` を先頭の記録ではなく、このリポの project scope → user scope の順に引く。以前は先頭にあった別リポの古い project scope を拾い、効いている版を「旧版」と誤診することがあった。
  - 未インストール時の直し方を `claude plugin marketplace add willink-oss/willink-claude-kit` → `claude plugin install … --scope project` にした。まっさらな機では add を先に打たないと、install が「Plugin not found in marketplace」で失敗する（Claude Code 2.1.283 で実測）。
- **導入手順（`README.md`・`docs/adoption-guide.md`）。**
  - 各メンバーが clone 後に 1 回 `marketplace add` → `install` を打つ手順を足した。settings.json に書いても各自のマシンには入らない。
  - doctor を `willink-claude-kit/*/scripts/...` のグロブで実行させない形にした。cache に複数の版があると 2 つに展開されて壊れるため。
  - 回帰テスト（`test_doctor_version_and_hooks.sh` +17・`test_install_docs.sh` +4）で固定した。

- **`commands/build.md` — `/oneshot` の割り込みの受け口 `/build --from oneshot/state.json`。** 無人実行に人が割り込んだとき（`oneshot/STOP`・Ctrl-C・escalate）、worktree も途中の commit も捨てずに同じブランチで対話へ切り替える。state.json を 1 画面で要約し（未完了の dod・違反・blocker・割り込みの周と phase）、`phase` から再開する Phase を決める。無人用の常設指示は対話へ持ち込まない。
- adapter（`skills/codex-build` / `skills/antigravity-build`）を同じ内容に同期し、`test_build_guards.sh` に文言を固定した。

### Changed

- **`agents/dev-reviewer.md` — Findings は merge を止める指摘だけにする。** 各指摘に `file:line`・なぜ誤りか・**落ちることの示し方**（再現手順か赤くなるテスト）を必須にし、行頭に `BLOCKER` を付ける（`maker-checker-relay` が数える契約と揃う）。落ちることを示せないもの・改善提案は「Not blocking」へ回す。判定語彙 PASS / CONDITIONAL / FAIL は変えない。出典: Claude Opus 5.5 の使いこなしガイドの code review 例（「止める問題だけを、file:line・なぜ誤りか・落ちることの示し方つきで」）。
- **`commands/build.md` — 人がループの中にいる `/build` の進め方を明記。** 着手前に 1 行の計画、終わりに短いまとめ（変更・確認コマンドと exit code・人に必要なこと）、入力が要らない段では止まって確認を求めない。止まるのは人の判断なしに進めない時と取り返しのつかない操作の前だけ。「よく考えて」系の指示は足さない（Opus 5.5 では effort で制御する）。
- adapter（`skills/codex-build` / `skills/antigravity-build`）を同じ内容に同期し、回帰テスト（`test_agent_guards.sh` / `test_build_guards.sh`）に新しい規則の文言を固定した。

## [2.9.0] - 2026-09-17

**Status**: `cogload-dashboard` を**退役**する。読む人がいない観測器は観測の意味が無い（運営側は 9/16 に日次生成を止め、9/17 に kit からも外すと決めた）。役割は「報告の型」と引き継ぎ文書の 4 バケットに置き換わる。

### Removed

- **`skills/cogload-dashboard`** + `scripts/cogload-dashboard.py` + `examples/cogload/` + `scripts/test/test_cogload_dashboard.sh`（#63）。1 人が多数のエージェントを監督するときの「いま私に要るものは何か」を 1 画面に出す観測器だったが、実運用で読まれず、判断待ちの件数と状態は `/start` の 4 バケット（あなたの入力待ち / レビュー待ち / 進行中 / 完了）と `pulse` で足りた。設計の中で残す価値があったもの — probe 失敗は 0 でなく unknown・件数は分母つき・解決済みは畳む・認知負荷そのものは測らない — は kit の他の gate と `docs/harness/principles.md` が既に持っている。git 履歴（v2.8.0）から復元できる。
- README の「提供するもの」表と NOTICE の同系譜一覧から該当行を消した。

### 検査

check_sync PASS / regression-suite 21 ファイル 0 失敗（22 → 21・退役した回帰テスト分）/ verify-harness PASS（skill 28 本）。

## [2.8.0] - 2026-09-17

**Status**: 初めての人の入口 **`/start`** を足し、**skills CLI から 43 本中 40 本が見えていなかった**のを直す（#59）。正本からの export で hook 2 本・engine 2 本の実環境バグも直る。

### Added

- **`skills/start`** — 初めて kit を使う人向けの順序: 導入 → 測る → 決める → 作る → 出す。各段の「終わり」を文章でなく既存コマンドの exit code で確かめる（`check-kit-enabled.sh` → `pulse-precheck.sh` → `/build` の tester / reviewer PASS → `gh pr view`）。上から叩いて最初に印が出ない段が「いま居る段」。`/build` / `/goal-loop` / `maker-checker-relay` の使い分け表と、ゲートは観測 → CI → hook の順に昇格する手順を含む（#61）。
- **`skills/consumer-finding-ledger`** + **`scripts/finding.py`** — 実案件で出たハーネスの課題（ゲートの誤検知・見逃し・標準の抜け）を作業中に 1 行ずつ台帳へ記録し、正本へ持ち帰る。記録は決定論 check で整合を検査し、URL・org/repo パス・認証情報は入る手前で拒否する（#61）。
- README 冒頭に「初めての人は `/start`」の入口と、`npx skills add willink-oss/willink-claude-kit` の導入行（#60 / #61）。

### Fixed

- **SKILL.md の description が厳密な YAML パーサで読めなかった**（#59）。「Triggers: foo」の引用符なしの `: ` を厳密 YAML が nested mapping と読み、skills CLI（`npx skills add … --list`）と PyYAML で **43 本中 40 本が「存在しない扱い」**だった。Claude Code / Codex は寛容に読むので内側からは壊れて見えない。全 description を `"…"` で囲み、`harness-lint.py skill-desc` と `verify-harness.sh` §4b が厳密パーサで毎回検査する（PyYAML が無ければ `: ` の代理検査・不明を緑にしない）。正本側にも同じ検査を入れたので、次の export で巻き戻らない。
- **`hooks/pre-commit-silent-zero.sh`** — `mapfile` は bash 4+ で、macOS 標準の bash 3.2 では**このゲート自身が「エラーを出して exit 0」= silent zero** だった。`while read` に置き換えた（#61）。
- **`hooks/pre-commit-quality.sh`** — 右辺が環境変数への参照だけの行（`env(...)` / `${...}`）を秘匿の直書きとして止めていた（#61）。
- **`scripts/codex-spark.sh`** — self-test が呼び出し場所の git を前提にしていて、tarball から install すると git の外で落ちていた。自前の worktree を作る（#61）。
- **`scripts/eval-harness.py`** — self-test の間欠失敗（git 2.53 で `--since=@0` が「今」に解決され、commit と log が同じ秒に収まらないと 0 件）。固定の過去日付で決定論に（#61）。

### 検査

check_sync PASS / regression-suite ubuntu + macOS 0 失敗 / verify-harness 20 件 PASS（skill 28 本・厳密 YAML 28/28）。

## [2.7.0] - 2026-09-10

**Status**: 2.6.0 で同梱した hook **14 本が 1 本も登録されていなかった**のを直す。Claude Code の plugin は `hooks/hooks.json` を読んで登録する規約で、`hooks/*.sh` を置くだけでは効かない。本版で **10 本が実際に登録される**。

### Added

- **`hooks/hooks.json`** — 10 本を 5 イベントへ登録する。`PreToolUse`（`pre-bash-safety` / `pre-file-protect` / `pre-write-collision`）・`PostToolUse`（`post-commit-verify` / `post-file-eval` / `post-tool-log`）・`UserPromptSubmit`（`pre-status-verify-guard` / `review-gate`）・`PreCompact`（`pre-compact-snapshot`）・`InstructionsLoaded`（`instructions-loaded-log`）。
  - **同梱するが登録しない 4 本**: `pre-commit-quality.sh` / `pre-commit-shell-lint.sh` / `pre-commit-silent-zero.sh` は **git の pre-commit hook** で Claude Code のイベントには載らない（`.git/hooks/pre-commit` から呼ぶ）。`_advisory-log.sh` は共有ライブラリ。
  - **止めるのは PreToolUse の 3 本だけ**。残る 7 本は fail-open で、`review-gate` は設定ファイルが無ければ通す。直 push を許すリポは `HARNESS_DIRECT_PUSH_REPOS`（カンマ区切り・**既定は空 = 常に PR を要求**）。

### Fixed

- **plugin 配下で `$0` が plugin のキャッシュを指す問題**。`dirname "$0"/../..` を「リポジトリのルート」として使っていた 4 本を、`CLAUDE_PROJECT_DIR`（無ければ `git rev-parse --show-toplevel`、それも無ければ `pwd`）に統一した。従来は `review-gate` が**利用者の設定を永久に見つけず**、`pre-write-collision` のログと `pre-compact-snapshot` のスナップショットが**全プロジェクトで共有**され、`pre-bash-safety` が毎 commit で警告を出し続ける状態だった。兄弟ファイルを `$0` から引くのは正しい用途なのでそのまま。

### 検査

`docs/harness/wiring.md` に plugin 配布の節（登録表・止める 3 本の既定・パスの前提）を追加。正本リポ側に `scripts/test-plugin-hooks.sh`（11 件）が入り、登録漏れ・`$0` からのプロジェクト推測・スナップショットの置き場所を CI で止める。

## [2.6.1] - 2026-09-10

**Status**: `scripts/check-kit-enabled.sh`（doctor）が **hooks を数えず、旧版を HEALTHY と報告していた**のを直す。2.6.0 で hooks を初搭載したが、doctor は 162 行のうち hook への言及が 0 行だった。機能追加なし・破壊的変更なし。

### Fixed

- **doctor が「壊れている」と「古い」を別の診断として出すようになった。** 導入済み版数（`installed_plugins.json`）と marketplace のローカル複製が配っている版数を比べ、食い違えば `NG` にする。旧版は**それ自体としては健全**なので、比較しない限り doctor は HEALTHY を返す。実際に v2.5.0 のまま「skills 17 件・HEALTHY」と出しながら、公開済みの hook 14 本 / engine 13 本 / skill 26 本が 1 つも入っていない状態を観測した（`ref` を上げるまで配布は起きないため）。
  - 比較するのは**手元の 2 つ**だけで、ネットワークは見ない。marketplace の複製自体が古い場合は検出できないので、そう書いてある。読めなければ `??`（不明）で、**単独では落とさない** — 不明を OK とも NG とも書かない。
- **doctor が hooks を数えるようになった。** 本数に加えて**実行可能ビット**も見る（置いてあるだけの hook は効かない）。欠けていれば `chmod +x` を案内する。hooks が `settings.json` へ自動登録されないことも毎回 1 行出す。

### Added

- `scripts/test/test_doctor_version_and_hooks.sh`（13 assertion）— 版数一致で exit 0 / 旧版で exit 1 かつ HEALTHY と言わない / hooks の本数を出す / hooks 不在を検出 / `+x` 欠けで exit 1 かつ**案内どおり `chmod +x` すれば通る** / marketplace 不明は落とさない。変異試験で hooks の計数を消すと 1 件落ちることを確認済み。

## [2.6.0] - 2026-09-10

**Status**: 開発標準とハーネスの正本リポから **Core を export した最初のリリース**。skill **26 本** / hook **14 本** / 決定論エンジン **13 本** / ハーネス文書 **6 本** を追加する。hooks はこれが初搭載。破壊的変更なし（既存 17 skill と名前衝突 0・上書きは `scripts/goal-loop.sh` の 1 本だけで、正本側を正とする）。

本版は「**merged ≠ shipped**」の 2 度目の実例でもある。2.5.0 は同じ理由（main に merge 済みだが version を上げず marketplace の `source.ref` が旧タグに固定）で作った版で、今回も 68 ファイルを main に入れた時点では**どの導入先にも届いていなかった**。公開リポで見えることと配布されていることは別で、`ref` を上げるまで配布は起きない。

### Added

- **決定論エンジン 13 本**（`scripts/`）— 「エージェントの自己申告を採点に使わない」を実装する層。合否は exit code だけで決める。`eval-harness.py`（回帰の分母）/ `govern.py`（ミスの蒸留）/ `agentlog.py` / `harness-lint.py` / `secret-scan-audit.py`（既知 25 形式の鍵に対する検出網羅率）/ `rule-promotion.py` / `required-check-audit.sh` / `destructive-audit.sh` / `gate-forge.sh`（ミス 1 件から hook を起こす）/ `advisory-tally.py` / `regenerate-knowledge-index.py` / `codex-spark.sh` / `goal-loop.sh`。すべて Python3 標準ライブラリと POSIX shell のみで動き、**ネットワークを使わない**。
- **hook 14 本**（`hooks/`）— `pre-bash-safety.sh` / `pre-file-protect.sh` / `pre-write-collision.sh` / `pre-commit-quality.sh` / `pre-commit-shell-lint.sh` / `pre-commit-silent-zero.sh` / `pre-status-verify-guard.sh` / `post-commit-verify.sh` / `post-file-eval.sh` / `post-tool-log.sh` / `pre-compact-snapshot.sh` / `review-gate.sh` / `instructions-loaded-log.sh` / `_advisory-log.sh`。**settings.json への登録は行わない**（導入先の hook 設定を勝手に書き換えない）。13/14 が自己完結で、外部台帳に依存する 1 本は台帳が無ければ理由を 1 行出して skip する。
  - **環境依存を設定駆動にした** — 直 push を許すリポは `HARNESS_DIRECT_PUSH_REPOS`（既定は空 = 常に PR を要求）、レビューゲートの一覧は `.claude/review-gates.tsv` / `REVIEW_GATES_FILE`。`hooks/review-gates.example.tsv` を同梱。
- **skill 26 本**（`skills/`）— ハーネスの運用側。`gate-forge` / `mistake-rule-distill` / `eval-regression-guard` / `eval-dataset-build` / `secret-scan-hardening` / `destructive-env-guard` / `review-finding-repro` / `harness-kpi-ledger` / `hallucination-rate-meter` / `context-bloat-tracker` / `session-length-compact-audit` / `subagent-usage-analyzer` / `task-success-rate-track` / `retry-failure-classifier` / `prompt-ab-eval` / `commit-msg-quality-score` / `rule-promote-audit` / `rule-promotion-extract` / `rule-dedup-scan` / `trigger-vocab-dedup` / `knowledge-index-guard` / `knowledge-dedup-scan` / `knowledge-citation-coverage` / `memory-distill` / `ci-required-check-installer` / `codex-spark-delegate`。
- **ハーネス文書 6 本**（`docs/harness/`）— `principles.md` / `practices.md` / `wiring.md` / `incidents.md` / `oss-vs-pro.md` / `product-readme.md`。由来が分かるよう名前空間を切ってある。
- **`docs/harness/manifest.txt`** — 正本から export した資産の一覧（`<kind>\tpath`・53 行）。同梱の `scripts/verify-harness.sh` は**この manifest を分母にする**ので、導入先の既存ファイルを巻き込まずに「出した分」だけを検査する。glob で検査していた版は導入先の全 script を走査してタイムアウトし、自分自身を engine として再帰起動していた。
- **`CONTRIBUTING.md` / `CODEOWNERS` / `.github/pull_request_template.md` / `NOTICE.md`** — 外部からの貢献を受ける口。実装の変更は**正本リポへ**戻る一方向で、公開リポは配布物であることを明記した。

### Changed

- `scripts/goal-loop.sh` を正本側の版に置き換えた（唯一の上書き）。exit code 契約は同じで、`--reset` / `--state` の扱いと自己テストが増えている。

### Fixed

- **公開ドキュメントから社内記録へのポインタを除去**（`docs/known-stack-coverage.md` / `docs/verification-protocol.md`）。非公開リポの名前と、外部からは到達できない社内ファイルパスが計 4 行残っていた。一次記録が非公開であることは明記し、到達できるポインタだけ残した。

### 含まれないもの（3 段階配布の境界）

`fixtures/` `profiles/` `adapters/` は**入っていない**。OSS（無料 MIT）は Core の hook / skill / engine までで、fixture は実案件のバグ由来のため有料チャネルの差別化要素にあたる。境界は正本リポの CI が機械で検査しており、混ざると export が失敗する。

## [2.5.0] - 2026-08-06

**Status**: 2.4.0 以降 main に入っていた 2 skill（`codex-imagegen` / `cogload-dashboard`）を**実際に配布する**リリース。両者は main に merge 済みだったが `plugin.json` の version を上げていなかったため、marketplace の `source.ref` が v2.4.0 タグに固定されたまま = **導入先リポジトリのどこからもロードされていなかった**。「merged ≠ shipped」が plugin 配布にも当てはまることの実例で、本版はその解消が主目的。あわせて両 skill の実行例が repo-relative パス（`scripts/...`）を書いており、kit 以外の CWD では解決できなかったのを `${CLAUDE_PLUGIN_ROOT:-.}` に統一した（他 skill は既にこの規約）。破壊的変更なし。

### Added
- **`codex-imagegen` — Codex CLI の `image_gen` で画像を生成し、実ファイルを決定論的に検品する skill**（`skills/codex-imagegen/` + `scripts/codex-imagegen.sh`）。生成（非決定的・LLM）と検品（決定論・スクリプト）を分離する ADR-019「自己申告禁止」の画像版で、エージェントの「画像を作りました」ではなく**保存された実ファイル**だけを根拠にする。検品は `--out` のパスに対して マジックバイト（PNG は `IHDR` の存在まで）・実寸・最小バイト数を検査し、失敗すれば `--attempts` の範囲で再生成する。exit code は `0` = 生成 + 検品 pass / `1` = 検品 fail（試行使い切り）/ `2` = 引数誤り・`codex` 不在。
  - **認証は ChatGPT サブスクリプションで足りる** — 画像 API キー不要 = 追加課金なし。内部ツール名 `image_gen__imagegen` は Codex 組み込みで、MCP や plugin の追加登録も要らない。
  - **exit 0 は「妥当な画像ファイルである」までしか言わない** — 絵の内容が意図どおりかは保証しない。対外公開の前に人間（または別エージェントの Verifier）が実ファイルを目視する前提を skill 本文に明記した（API 検証における「200 ≠ 正しい」と同じ罠）。
  - `--effort` の既定は `low`。画像生成の品質は reasoning effort では上がらず、上げるとコストと時間だけ増える。
- **`cogload-dashboard` — 多エージェント運用の認知負荷を下げる single-pane 観測器**（`skills/cogload-dashboard/` + `scripts/cogload-dashboard.py` + `examples/cogload/cogload.config.example.json`）。1 人が多数の自走エージェントを監督すると、律速はスループットではなく**注意の配分**になる。一次研究が示す 4 つの制約に沿って設計した: ①**精査は信頼が高いほど低下する**（CHI 2025・n=319 で「AI がやれる」という確信と批判的思考は β=-0.69 の負相関）ため精査を自発性に任せない ②**持続的な受動監視は構造的に破綻する**（vigilance decrement）ため監視を文脈付きの離散的な意思決定に変換する ③**自己申告は較正が狂う**（METR RCT: 19% 遅くなった開発者が 20% 速いと信じていた）ため実測値のみを出す ④**認知作業は「検証・統合・スチュワードシップ」にシフトした**ため、進捗率やプロジェクト単位ではなくこの 3 レーンで画面を編成する。
  - **認知負荷そのものは表示しない** — 直接計装する 3 手法（行動テレメトリ / 質問紙 / 監視率）はいずれも敵対検証を通らなかった。代わりにアウトカム代理指標（滞留・実測済み率・コスト）を出し、人間を必要としないものは畳む。
  - **表示不変条件**（「改善」で壊さないこと）— probe 失敗は 0 でなく `unknown`（「何も見つからなかった」と「何も見ていない」を同じ見た目にしない）／カウントは必ず分母つき（`9` は事実でなく `9 / 走査 42` が事実）／打ち切りクエリは明示（`gh search` の既定 30 件は無言で completeness に見える）／決着済みは `<details>` へ畳む（context hygiene）／ページに出るのは表示時刻に実測したものだけ。
  - **exit code 契約**: `0` 描画 / `1` 出力失敗 / `2` 設定エラー / **`3` 何も測れなかった** — 3 を 0 と混同する呼び出し側は「無監視の系」を「正常」と報告してしまうため分離した。**ゲートではなく観測器**なので、probe が落ちても run は落とさない。
  - **設定駆動**（レーンは枠組み・probe はプラグイン）。probe 種は `git` / `github_prs` / `http` / `command` / `json_file` / `file_count` の 6 種で、`command` が任意コマンドを受ける逃がし口。**設定なしでも動く**（ローカル git tree を実測）。`json_file` は「全サンプル未計測なら値でなく unknown」を表現でき、`file_count` は**空マッチを 0 でなく unknown**にする（命名規則は静かにドリフトし、確信を持った 0 が最悪の出力になるため）。
  - **レーン 1 の振り分けは fail-safe** — 緊急 or「判断を求めている and 外部待ちでない and 決着済みでない」で上げる。ただし**外部待ち・決着済みの抑制を critical/high に適用しない**: 「自社の番」を「先方待ち」と誤読すると実作業が数週間静かに止まるため、見落としより過剰表示に倒す。規則を変更するときは**上げる側と下げる側の両方**にテストを足す（片側だけだと沈黙方向へドリフトし、その失敗は目に見えない）。
  - a11y: レーンは `aria-labelledby` 付き `<section>`、重要度は**色でなくテキスト**で符号化（WCAG 1.4.1・色は冗長符号）、指標は `<dl>/<dt>/<dd>` で値とラベルをプログラム的に対応付け、折り畳みはネイティブ `<details>`（expanded/collapsed が無償で公開される）、rem + `minmax()` で 200% 拡大でも横スクロールが出ない。生成 HTML は**自己完結**（外部フォント・スクリプト・画像ゼロ）でそのまま artifact として公開できる。
  - `scripts/test/test_cogload_dashboard.sh` — honesty invariant を回帰ロック（unknown が 0 に化けない・空スキャンが確信の 0 を出さない・何も測れないと exit 3）。ゲート自身の hermetic self-test は **29 checks**。

### Fixed
- **`codex-imagegen` / `cogload-dashboard` の実行例が導入先リポジトリで解決できなかった** — 両 skill は backing script を `scripts/codex-imagegen.sh` ・ `python3 scripts/cogload-dashboard.py` と **repo-relative** で書いていた。この形は kit の checkout で叩く分には通るが、plugin として導入した repo では CWD がその repo なので**存在しないパスを指す**。kit の他 skill が既に使っている `${CLAUDE_PLUGIN_ROOT:-.}/scripts/...` に統一した（plugin 導入時は `CLAUDE_PLUGIN_ROOT` が自動で入り、source から試すときだけ明示的に渡す）。**この不整合はテストではなく配布して初めて表面化する**（kit 自身の CI は常に kit の root で回るため、repo-relative でも緑になる）。
  - あわせて `codex-imagegen` の `--out` が**呼び出し元リポジトリからの相対パス**であること（スクリプトは CWD を変えない）を skill 本文に明記した。

## [2.4.0] - 2026-07-25

**Status**: アクセシビリティを「設計時の既定」にするリリース。「a11y に配慮する」という自然言語の指示は確率的で、しかも失敗が書いた本人に見えない（見た目はボタンのままなので気づけない）。本版は契約（`a11y-standards`）と exit code（`a11y-static-gate`）に分け、UI に触る変更で自動的に計画・レビュー・検証の対象になるよう4 agent と 5 phase フローに配線する。**既存リポは baseline + ratchet で段階導入できる**（現状を凍結し新規違反のみ落とす）。既存導入者への破壊的変更はなく、更新後に `python3 scripts/a11y-static-check.py --root .` を回すところから始められる。

### Added
- **アクセシビリティを「設計時の既定」にする 3 層** — 「a11y に配慮する」という自然言語の指示は確率的で、しかも失敗が書いた本人に見えない（見た目はボタンのままなので気づけない）。ハーネスの H1→H3 ラダーを UI 面にも適用する。
  - `skills/a11y-standards/SKILL.md`（H1・契約）— accessible name / role / state の三点セット + 文字拡大 200%（iOS AX5 ≒ 3.12x）+ コントラスト + ターゲットサイズ + キーボードを 10 行の DoD にし、Flutter / React(Next.js) / WordPress(PHP) の「正解と典型的な誤り」を対照で示す。**4 agent が preload** し、`/build` Phase 2 は UI 変更時に要素ごとの name/role/state を計画に書かせる（UI 非変更なら `a11y: N/A` を明示 — 空欄は「検討していない」と同じ）。対外的に「WCAG AA 準拠」と書ける条件（人手監査 + Level 3 承認）も線引きした。
  - `skills/a11y-static-gate/SKILL.md` + `scripts/a11y-static-check.py`（H3・決定論ゲート）— 括弧/タグのスタックと祖先チェーンを解析し、「この tappable を包む祖先にラベルがあるか」に正しく答える（行ウィンドウ grep は両方向に誤る）。rule 20 種（`A11Y-FLUTTER-NAME/ROLE/SYMBOL-LABEL/STATE/FIELD-NAME/TOGGLE-NAME/IMAGE-LABEL/SCALE-CLAMP/UNKNOWN-TAP-CTOR` ・ `A11Y-WEB-*` ・ `A11Y-MARKUP-*` ・ `A11Y-PROJ-*`）。stdlib python3 のみ・gh/aws/git に依存しない・**検出のみで修正も CI への自己配線もしない**。exit `0/1/2/3` で **3 = 走査 0 件 = UNKNOWN**（空スキャンを「違反ゼロ」に倒さない）。件数出力は常に分母（走査ファイル数・拡張子別・検査した操作要素数・rule 別・上位ファイル）を伴う。
  - **baseline + ratchet**（レガシー導入）— 違反が既にある repo で「違反 0」を要求するとゲートは翌日外されるので、現状を凍結し新規違反のみ落とす。fingerprint は内容ベース（行がずれても再発火しない）。`--update-baseline` は**件数が増える更新を拒否**し、増やすには `--allow-baseline-growth` が要る（`coverage-floor-lock` の「floor を下げる diff 自体が違反」と同じ規律）。抑制は**理由付きの `a11y-ignore: <理由>` のみ**有効で、裸の pragma は抑制せず件数として報告される。
  - `examples/a11y/flutter/a11y_smoke_test.dart` — 組込 4 ガイドライン + **組込では検出できない 2 つを塞ぐ自作ガイドライン**（`ButtonRoleGuideline` / `MeaningfulLabelGuideline`）+ iOS AX5（`53/17` ≒ 3.12・engine 実測値。3.0 では範囲上端を検査できない）と Android 200% での overflow 検査 + 読み上げ順アサート。**Flutter 3.44.2 で実走して検証**: 違反 fixture を fail（role 欠落 2 件 / 記号ラベル / タップ 24px / overflow 254px・64px）、修正 fixture を全 pass。
  - `examples/a11y/web/eslint-a11y.config.md` — jsx-a11y の**明示有効化と error 昇格**（`eslint-config-next` は一部ルールを warn で入れるだけなので exit 0 になる）・lint 設定自体の生存確認 fixture・axe（light/dark 2 周・`target-size` は既定 off・`incomplete` も出す）・320px/200% の reflow 検査。
  - `examples/ci/a11y-gate-pattern.md` ・ `examples/a11y/a11y-baseline.example.json` ・ `docs/a11y-guide.md`（新規/レガシーの導入手順、信用してはいけない指標、Apple の Accessibility Nutrition Labels と WordPress Accessibility Ready の要件）。
  - `scripts/test/test_a11y_static_gate.sh` — ゲートの exit code 契約・ratchet・baseline 成長拒否・走査 0 件 = UNKNOWN・境界（コードを書き換えない/CI に自己配線しない）を回帰ロック。ゲート自身の hermetic self-test は **46 checks**。

### Changed
- `skills/dev-standards/SKILL.md` に §3 アクセシビリティ（UI に触る全変更に適用・後付け禁止）を追加し、以降の節を採番し直した。
- `agents/dev-planner.md` — 出力に `## A11y plan`（要素ごとの name/role/state・拡大時の振る舞い・検証手段）を追加し、`a11y-standards` を preload。
- `agents/dev-reviewer.md` — レビュー観点に Accessibility を追加。**UI 差分での name/role 欠落は LOW ではなく CRITICAL** として扱う（読み上げられないコントロールは壊れたコントロールで、パターンが複製されると全画面の欠陥になる）。
- `agents/dev-tester.md` — UI 差分では a11y 静的ゲートと a11y テストも full run に含める（Flutter の overflow assert は release ビルドで消えるため debug 必須）。
- `agents/dev-explorer.md` — UI 領域では「既存の操作要素がどう名前を得ているか（共通ボタン Widget か画面ごとの手書きか）」を報告させる。a11y 修正が 1 ファイルか 50 ファイルかを決める情報。
- `commands/build.md` — Phase 2/4 に a11y を配線し、skip 表に「UI 追加/変更」行、失敗モードに「a11y の後付け」を追加。
- `skills/codex-build/SKILL.md` ・ `skills/antigravity-build/SKILL.md` — 上記を各プラットフォームの実行モデルに反映（正本追従）。
- `docs/harness-profile.md` — 決定論原則に「ユーザーに見える面も同じラダーに乗せる」を追加し、H1/H3 と採用チェックリスト・月次 KPI（baseline の `counts.error`）に a11y を追加。
- `docs/stack-specific-notes.md` ・ `examples/project-standards-template/SKILL.md` ・ `README.md` — a11y の節を追加。

### Fixed
- `skills/antigravity-build/SKILL.md` の dev-standards 参照が作者のローカル絶対パス（`file:///Users/…`）だった。public OSS リポで外部利用者には解決できないリンクなので相対パスに修正。

## [2.3.0] - 2026-07-18

**Status**: 導入手順の致命的な欠陥を塞ぐリリース。README / adoption-guide がバージョン pin 例として案内していた `enabledPlugins` の array 単独形式は、`/plugin` 上「有効」と表示されたままコマンド・4 サブエージェント・全スキルを一切ロードしない状態を招いていた（**エラーも警告も出ない**ため実環境で約 6 日間検知されず）。指示に従った導入者ほど確実に壊れる性質のため、docs 修正に加えて「インストール済みか」ではなく「実際にロードされているか」を検査する doctor と、危険なスニペットの docs 再混入を CI で止める回帰ロックを同梱する。**既存導入者は本版へ更新後、自身の `settings.json` の `enabledPlugins` が `["x.y.z"]` になっていないか確認し、`true` へ修正して再起動すること**（更新だけでは復旧しない）。

### Added
- **導入 doctor `scripts/check-kit-enabled.sh`** — 「インストール済み」と「実際にロードされているか」を区別して検査する自己診断。`enabledPlugins` の値型（boolean / array / string / false / 未宣言）・`installed_plugins.json` の登録と installPath 実在・plugin.json の JSON 妥当性・commands/agents/skills の件数を検査し、問題ごとに具体的な fix を出して exit 1。`/plugin` の「有効」表示は silently-disabled 状態を検出できないため、導入直後と kit 更新後はこれを正とする。`CLAUDE_CONFIG_DIR` を尊重し user / project / project-local の 3 scope を走査。python3 stdlib のみ。
- `scripts/test/test_install_docs.sh` — 導入ドキュメントが「kit を silently 無効化するスニペット」を再び配ることを CI で禁止する回帰ロック。README / adoption-guide には array 代入例と「必ず pin」の誤指示が現れないこと、警告と doctor への導線があること、failure-modes には逆に **NG ラベル付きで**同じ array 例が残ること（アンチパターンの教材を消さない）を検証。3 パターンの変異テストで rubber-stamp でないことを確認済み。
- `scripts/test/lib.sh` に `assert_not_contains` を追加（アンチパターンの不在をロックする用途）。
- `/build` 失敗モードガードの verbatim ロックテスト (`scripts/test/test_build_guards.sh`) — `commands/build.md` が early-victory / telephone-game / options-flooding / Generator-Verifier の各不変条件を保持しているか検証（agent 側の `test_agent_guards.sh` と対で、`/build` フロー自体の silent な弱体化も捕捉）。併せて `test_structure.sh` の構造保証を canonical plugin + downstream scaffold まで拡張。

### Changed
- docs ステータス整合 — README の Status を陳腐化した「v1.0 — partial Go」から現行の stable-surface 表記へ更新し、pre-1.0 のロードマップ（v0.1.x〜v1.0.0）を 2.x 到達後の実態（3 環境基盤完了 / Q3 stack promotion / 継続評価）へ差し替え。`model: inherit` 運用と矛盾する README の「Opus 4.7 前提」ハードコードを除去。`CLAUDE.md` の検証フェーズ節を完了済み 14 日検証 + 現フェーズ（Q3 promotion）表記に更新。`docs/known-stack-coverage.md` の as-of スナップショットが現行版でも有効である旨を明記

### Fixed
- **導入手順が kit を silently 無効化していた問題** — README / adoption-guide がバージョン pin 例として `"willink-claude-kit@iwillink": ["2.2.0"]`（array 単独）への置き換えを案内し、adoption-guide は「Phase B 検証中は **必ず pin** する」と誘導していた。この指示に従うと `/plugin` 上は「有効」と表示されたまま、コマンド（`/build` `/pulse` `/goal-loop`）・4 サブエージェント・全スキルが一切ロードされない状態になる（**エラーも警告も出ない**）。実環境で約 6 日間検知されなかった。有効化の値は boolean `true` に統一し（Claude Code 自身が有効化時に書き込む形式）、バージョン固定は marketplace の `source.ref`（tag）で行う方針へ変更。`docs/failure-modes.md` に #11 として症状・原因・復旧手順を追加し、#9 の「`enabledPlugins` で pin 推奨」という誤った対策記述も修正。
  > なお値型による有効化差異そのものは Claude Code 公式ドキュメント（settings reference / plugins reference / JSON schema, 2026-07 時点）には記載が無く、上記は実環境での観測に基づく。公式に確認できるのは「有効化時に Claude Code が `true` を書き込む」ことのみ。
- `docs/antigravity-adoption-guide.md` の SKILL.md リンクを machine-specific な絶対パス `file:///Users/...` から相対パスへ修正（OSS 配信で解決可能に）

## [2.2.0] - 2026-07-11

**Status**: 自走ハーネス層の一括リリース。ホーム org が本番運用する決定論ゲート群を OSS 化した 5 バンドル — read-only の `/pulse`（live-state 測定・probe 失敗は 0 でなく ❓）+ goal-loop 自律コア（達成をモデルが自己申告しない停止プリミティブ + Maker-Checker relay）+ commit/CI 品質ゲート 5 種 + 検証投票ゲート 3 種（refute/judge/fanout）+ live-state 監査ゲート + 事前 advisory。全ゲートが hermetic 自己テスト付き・別コンテキストの adversarial review 済（実バグ複数を検出→修正: fanout の arg-parser 無限 hang・live-state の bullet-list rubber-stamp 等）・de-brand 済（内部パス/承認 tier/日本語なし）・ubuntu+macos+CodeQL green。新エージェントは足さず既存 4 agent + `/build`/`/pulse` surface を維持。

### Added
- **live-state 監査ゲート + 事前 advisory** — 状態報告の「文書=plan/live=state」規律を機械強制する 2 点セット（H2/H3 層・read-only `/pulse` の事後監査版）。`live-state-verify-guard`（`scripts/live-state-audit.sh`・レポート本文を走査し状態断定句〔merged/deployed/published/released/done…〕に**同一セクション内で先行する** live 実測マーカ〔gh/git/aws/kubectl/curl/GitHub MCP〕があるか照合。先行実測なしの断定 1 件で exit 1・read-only〔検出のみ・是正は人手〕。空行/見出しでエビデンス scope を切り「冒頭 1 発で全体を検証済扱い」の rubber-stamp を防止。CLAIM/LIVE パターンは env `LSA_EXTRA_CLAIMS`/`LSA_EXTRA_LIVE` で拡張可・python3 stdlib のみ）+ `examples/hooks/pre-status-verify-guard.sh`（UserPromptSubmit・状態/PR 状態/死活を聞かれたら実測チェックリストを additionalContext 注入・**fail-open〔全経路 exit 0・絶対にブロックしない〕**・jq→python3 fallback で単一 CLI SPOF 回避・keyword は env `STATUS_GUARD_EXTRA_KEYWORDS` 拡張可）。前者は `scripts/test/test_live_state_audit.sh`（run.sh 自動 discover）、後者は `examples/hooks/test-hooks.sh` に block/pass 自己テスト追加。全て de-brand 済（org パス/ADR/日本語なし）・BSD grep 安全。
- **検証投票ゲート バンドル** — 多エージェント検証の採否を決定論集約する合議ゲート 3 種（H2/H3 層）。`adversarial-refute-vote`（`scripts/refute-vote.py`・1 主張を N 個の独立 refute 票にかけ strict majority 反証で採用停止=stop(1)/少数=adopt(0)/有効票 0・入力不正=abstain(2)〔adopt に倒さない〕）・`judge-rubric-vote`（`scripts/judge-vote.py`・複数 judge の verdict を多数決し agreement≥閾値〔default 0.66〕で pass(0)/未満は hung=fail(1)/有効票なし=observe(2)。大きな内部エンジンから該当サブのみ slice、standalone 化で observe を fail-open の 0 から 2 に変更し `&&` 誤読を防止・非有限スコアは --json から除外）・`fanout-verify-synth`（`scripts/fanout-verify-synth.sh`・fan-out claim 検証の verify.json を集約し ADOPT(0)/HOLD(1)/CONFLICT(2)/parse-error(3)。"verified" ラベルは自己申告として `--min-sources` 出典未満なら held に降格・値なし末尾フラグは fail-safe exit 3〔hang 回避〕）。各 skill + backing script + hermetic 自己テスト + CI 回帰テスト（`scripts/test/test_*`・run.sh 自動 discover）。adversarial review 済（refute 自己テストの exit-code 契約を実プロセスで検証 = rubber-stamp 化を排除）。全て de-brand 済（org パス/ADR/承認 tier/日本語なし）・python3 stdlib のみ・BSD grep 安全。
- **commit/CI 品質ゲート バンドル** — 決定論ゲート 5 種（H3/H4 層）。`coverage-floor-lock`（`scripts/coverage-floor-check.sh`・カバレッジ下限ゲート + floor 引き下げ diff = gaming 検出）・`token-codegen-gate`（`scripts/codegen-drift-check.sh`・config 駆動で生成物を再生成→差分ゼロを非破壊検証: design token/TS types/OpenAPI/protobuf）・`architecture-parity-gate`（`scripts/arch-parity-check.py`・config 宣言の依存方向 + レイヤ命名違反を検出・言語非依存 stdlib）・`commit-convention-gate`（`scripts/commit-convention-check.sh`・Conventional Commits prefix/空虚メッセージ/なぜ欠落を決定論検査）・`self-heal-ci`（`scripts/self-heal-ci.sh`・赤 CI を検知→修正→再検証を緑まで反復・`scripts/goal-loop.sh` の試行上限で必ず止まる・escalation は `--escalate-file` でパラメータ化）。各 skill + backing script + hermetic 自己テスト + CI 回帰テスト（`scripts/test/test_*`・run.sh 自動 discover）。config 駆動ゲートは `examples/` に雛形同梱。全て de-brand 済（org パス/ADR/承認 tier なし）・BSD grep 安全。
- **goal-loop 自律コア** — 決定論的な停止プリミティブ群。`scripts/goal-loop.sh`（`--check` の exit code のみで達成判定し `--max` で必ず止まる。**達成をモデルが自己申告しない**）+ `scripts/goal-loop-template.sh`（新指標向けに配線済みループ雛形を生成）+ `scripts/maker-checker-relay.sh`（Generator=実装 Maker ↔ Verifier=読取専用レビュー Checker〔kit の `dev-reviewer` agent / `/review` / 人〕を分離し「test 緑 かつ BLOCKER 指摘 0」の真理値表ゲートで完了判定）。`commands/goal-loop.md`（組み込み `/goal` を置き換えず決定論 `--check`+cap の規律を上乗せ）+ `skills/maker-checker-relay/`。`scripts/test/test_goal_loop.sh` が停止プリミティブの exit code 契約（0=MET/1=CONTINUE/2=CAP）+ 2 ラッパーの hermetic 自己テスト（生成→bash -n→配線 / 真理値表 7〔malformed pattern の fail-closed 含む〕+ print-check 2）を回帰ロック（ubuntu+macos）。de-brand 済（org パス/ADR/承認 tier なし）・BSD grep 安全。
- **`/pulse` — live-state status コマンド** — `commands/pulse.md`（6 phase）+ `scripts/pulse-precheck.sh`（read-only の live-state Verifier）。プロジェクト現況を deterministic な probe で実測し（git ahead/behind・未 commit WIP・open PR + review 状態・HEAD の CI 結論・tag..HEAD=merged≠deployed・cheap check・stale ブランチ・TODO/FIXME・依存 audit・prod fingerprint=green-while-broken・doc 鮮度）、状態表と上限 5 件の次アクションに落とす。中核不変条件: **文書=plan/live=state**・自己申告禁止（probe 行の裏付け無き状態表現を出さない）・**probe 失敗は `0` でなく `❓`**（"空出力 ≠ ゼロ"）。stack 自動検出（Node/Flutter/Go/Rust/PHP/Python/generic）・gh↔glab・BSD/GNU 両対応。既存 4 agent を再利用し 5 本目を足さない（Phase 4 で dev-explorer/dev-reviewer を read-only 借用）。`scripts/test/test_pulse_precheck.sh` が「probe 失敗→❓（0 でない）」を hermetic に自己テスト（fixture git repo + fake failing gh + `file://`）。`/build` と対の「測る」コマンド。
- **Tier-1 決定論ガードレールの雛形** — `examples/hooks/` に production 版の Claude Code hooks を追加: `pre-bash-safety.sh`（+ `_strip-command.awk`・破壊コマンド denylist・引用/heredoc を剥がしてから走査・jq→python3 fallback で単一 CLI SPOF 回避）・`pre-file-protect.sh`（`.env`/鍵/`.git`/settings ガード）・`post-build-eval.sh`（test/lint/build 失敗の Evaluator advisory）・`pre-compact-snapshot.sh`（/compact 直前の作業状態永続化）・`post-tool-log.sh`（tool 呼出を JSONL 記録＝"observe, then promote" の素材）。`examples/git-hooks/` に git pre-commit gate: `pre-commit-quality.sh`（secret/1MB/`.env` を history 到達前に block・`# pragma: allowlist secret` 逃し）・`pre-commit-shell-lint.sh`（BSD 非互換 `grep -P`/Perl エスケープ + `shellcheck` error を block・kit 自身の移植性ドクトリンを機械強制）+ dispatcher + README。全 hook が block+pass 自己テスト付き（`examples/hooks/test-hooks.sh` 23 assert・`examples/git-hooks/test-git-hooks.sh` 5 assert・CI は `scripts/test/test_hooks.sh` / `test_git_hooks.sh` / `test_pulse_precheck.sh` で ubuntu+macos matrix 実行）。`docs/session-hygiene.md` / `docs/subagent-guidelines.md`（H1 natural-language ルール）と `docs/hooks-guide.md` の "hard-won lessons" 節を追加。`docs/harness-profile.md` の adoption checklist を具体テンプレに接続。
- **harness プロファイル** — `docs/harness-profile.md`（決定論的ゲートの H1-H4 ラダー・deterministic-first 5 原則・導入チェックリスト・KPI）+ `examples/ci/all-checks-pass-pattern.md`（CI summary job を唯一の required status check にするパターン。path-filter monorepo での skipped=satisfied 挙動・`if: always()` の必然性・無料枠 branch protection JSON・実運用の落とし穴を含む。社内の 3 リポで実証済み）。ホーム org の ADR-019 に基づく。
- hook 雛形 + 自己テストハーネス + 規約ガイド (#22) — `examples/hooks/` に fail-closed な PreToolUse 例（危険コマンドを `exit 2` でブロック）と fail-open な Notification 例（エラー時は常に `exit 0`）を追加。両者とも stdin JSON を `jq` で解析し、BSD/GNU 両対応の POSIX ERE（`grep -E`、`grep -P` 不使用）。`examples/hooks/test-hooks.sh` が block/pass 両ケースを自己テスト（フォルダごとコピー可能な自己完結型）。`scripts/test/test_hooks.sh` で既存スイートに統合し、CI を ubuntu + **macos** matrix 化して BSD grep 移植性を実機で実証。規約は `docs/hooks-guide.md`（fail-open/closed・stdin JSON・grep 移植性・有効イベント名一覧）に集約。
- 回帰 / 整合テストスイート (`scripts/test/`) + runner (`run.sh`) を新設。kit の不変条件（adapter sync・plugin/marketplace manifest 妥当性・agent guard 句の verbatim 保持・repo 構造・release version pin）をロックする 4 テストファイル（計 43 アサーション）。`.github/workflows/test.yml` で push/PR 時に実行（`codex-sync.yml` は同期特化のまま棲み分け）。テスト常時改善・失敗→ソース改善 issue 化の自走ループ（crew `loop-test-cycle`）の土台。

## [2.1.0] - 2026-06-13

**Status**: ループ開発サイクル（ADR-009）が自律生成した初のリリース。dev サイクル 4 件（kit #13/#12/#11/#10）を Maker-Checker 分離 + 人間レビューで取り込み、deploy ステージで切り出した。docs 整合の徹底 + check_sync への release 整合性ガード追加が主軸。

### Added
- `scripts/check_sync.py` に release 整合性チェックを追加 (#10) — CHANGELOG 最新 release ヘッダと README / adoption docs のバージョン pin 例（`"willink-claude-kit@iwillink": ["x.y.z"]`）が plugin.json の version と一致するかを検証。既存 CI の `--check` がそのままガードする。過去 CHANGELOG エントリと array-vs-string の schema 反例（`["0.1.1"]` 等）は許容して false positive を回避

### Fixed
- `docs/adoption-guide.md` のバージョン pin 例が `0.1.1` のまま残っていた不整合を `2.0.0` に修正 (#10)

### Changed
- WordPress/PHP の対象スタック表現を整理 (#11) — `docs/known-stack-coverage.md` で WordPress+PHP を「explicitly out of scope」から「📝 documented, unverified」へ再定義し、利用者が期待できる支援レベル（agent 規約・dev-tester ゲート・standards は documented だが end-to-end 未検証 = best-effort）を明文化。`docs/stack-specific-notes.md` の WordPress 節冒頭に同 status の caveat を追記。coverage の SOP 参照に含まれていた内部パスは除去
- `docs/verification-protocol.md` を v1.0 後の継続評価手順に更新 (#13) — 0.1.x 採用判断の基準・フレームは「歴史的経緯」に凍結し、v1.1 繰り越し指標（MEMORY ≥ 5 / context 1.3x / 致命的失敗 0）と stack promotion の記録様式を現行化。promotion 基準の正本は `docs/known-stack-coverage.md` のまま（重複定義しない）
- dev-reviewer memory の path と auto-write 条件を実態に合わせて整理 (#12) — 正本は `.claude/agent-memory/dev-reviewer/MEMORY.md`（全プラットフォーム共有）のまま、plugin install 時の auto-write が plugin 名前空間付き `.claude/agent-memory/willink-claude-kit-dev-reviewer/` に着地する実測事実と発火条件（`/build` 内のみ・standalone `/agents` では発火しない = 既知制約）を README / agent prompt / adoption guides に明文化。consolidation 手順を adoption-guide §3.2 に追加

## [2.0.0] - 2026-06-11

**Status**: マルチプラットフォーム基盤へ — Claude Code (正本) / Codex / **Antigravity** の 3 環境対応。

### Added
- `skills/antigravity-build/` — Antigravity 向け 5 phase adapter skill
- `docs/antigravity-adoption-guide.md` — Antigravity 導入手順
- `scripts/check_sync.py` — adapter 同期チェックの汎用化 (プラットフォーム非依存)

### Changed
- README をマルチプラットフォーム前提に更新 (Claude Code plugin が正本・各環境は adapter で追従)
- `scripts/check_codex_sync.py` は後方互換 wrapper 化 (`check_sync.py` に委譲)

### Fixed
- 配布 metadata のバージョン不整合を解消 (#9) — plugin.json / marketplace ref / docs を 2.0.0 で統一


## [1.0.0] - 2026-05-10

**Status**: 🟡 **Partial Go** — verified production-ready on 2 of 4 target stacks. The remaining 2 stacks ship in install-only mode pending Q3 dogfood data.

### Summary

Graduates from **0.x unstable → 1.0** based on a 14-day verification across four internal products (two verified, two install-only). Full Go criteria were partially met: zero fatal failures, all six install-time pitfalls fixed upstream, and dev-reviewer's batch-triage output drove a real production merge. Two indicators (MEMORY ≥ 5 entries, context-budget extension ≥ 1.3×) remain unverified due to time constraints, not kit defects — they are deferred to v1.1 evaluation.

See `docs/known-stack-coverage.md` for the per-stack matrix.

### Added

- `docs/known-stack-coverage.md` — per-stack verification matrix (Flutter+Firebase / Next.js+pnpm verified; Flutter+Supabase / Next.js+Stripe install-only).
- v1.0 release note acknowledging the 14-day dogfood program (2026-04-26 → 2026-05-10).

### Verified during 0.1.x → 1.0

- **Stack-agnostic dev-reviewer baseline** matches manual-preload review on Firestore + Cloud Functions (HIGH-severity findings 100% overlap, LOW 75%).
- **Cross-cutting batch triage** value: dev-reviewer's recommended merge order across 4 dependabot PRs (`#1859 → #1858 → #1860 → #1857`) was followed verbatim during same-day production merges, capturing a lockfile ordering risk that single-PR review consistently misses.
- **`/build` full flow** completes a docs task end-to-end: Phase 1/2 auto-skip, Phase 4 dev-tester ∥ dev-reviewer truly parallel (~42% wall-clock reduction vs serial), Phase 5 commit succeeds.
- **MEMORY auto-write triggers inside `/build`** (3 entries created in `.claude/agent-memory/willink-claude-kit-dev-reviewer/`). Standalone `/agents` invocations do **not** trigger MEMORY writes — see `docs/verification-protocol.md` for the operational implication.
- **Co-existence with existing project agents**: in repos with prior agents (e.g. `architecture-validator`, `security-reviewer`), kit's `dev-*` family runs side-by-side without naming or hook collisions. Roles are complementary (kit = stack-agnostic / breadth, existing = stack-specific / depth).

### Fixed (install-time pitfalls — all surfaced by dogfood)

- `enabledPlugins` value typing: docs corrected to use the schema-valid `["1.0.0"]` array form (string `"0.1.0"` is rejected by Claude Code's `settings.json` validator).
- `.gitignore` collision: adoption guide step 3 now points consumers with a pre-existing `.claude/agent-memory/` ignore rule to `.claude/agent-memory-local/`.
- `marketplace.json source` schema: switched from `source: "."` (unsupported) to `source: "url"` (full-repo clone).
- `claude plugin tag` step required for `/agents` to discover kit-provided agents.
- `enabledPlugins: <plugin>: true` boolean form documented as the install trigger (vs array, which only pins).
- README adoption ordering and copy-paste blocks aligned with the working flow.

### Stability commitment

- The 4 standard agents (`dev-explorer`, `dev-planner`, `dev-tester`, `dev-reviewer`) and the 5-phase `/build` flow are the stable surface.
- `examples/project-standards-template/` continues to evolve; its shape may still change in 1.x minors.

### Known limitations carried into 1.0

- **Stack-specific lint / architecture rules are not in `dev-standards`.** Consumers must extend `project-standards/SKILL.md` to capture project-local conventions (e.g. Flutter Riverpod placement). kit's stack-agnostic baseline alone will not flag those.
- **MEMORY auto-write does not fire for standalone `/agents` invocations.** Enabled inside `/build` only. Tracked in `docs/verification-protocol.md` and pending upstream decision (intentional vs bug).
- **Two of the four target stacks (Flutter+Supabase, Next.js+Stripe) have not been exercised end-to-end yet.** They are install-only at 1.0; promotion to fully verified is gated on Q3 dogfood data.

### Migration from 0.1.x

- No code-side breaking changes. Bump `enabledPlugins["willink-claude-kit@iwillink"]` to `["1.0.0"]` (or `true` for floating).
- Repos that adopted 0.1.x with the documented array form continue to work without modification.



## [0.1.1] - 2026-05-06

### Added

- Codex plugin entrypoint (`.codex-plugin/plugin.json`) that mirrors Claude plugin core metadata.
- `skills/codex-build/` adapter skill for running the 5 phase build flow in Codex.
- Codex adoption guide and Claude-to-Codex sync check with CI workflow.

## [0.1.0] - 2026-04-24

### Added

- Initial scaffold: 4 standard agents (`dev-explorer`, `dev-planner`, `dev-tester`, `dev-reviewer`)
- `skills/dev-standards/` — stack-agnostic baseline
- `commands/build.md` — 5 phase build flow
- `examples/project-standards-template/` — domain-knowledge extension scaffold for downstream repos
- Plugin metadata (`.claude-plugin/plugin.json`, `marketplace.json`)
- MIT license

### Notes

- Status: **unstable**. Verification ongoing on internal products.
- Designed for Opus 4.7 (`model: inherit` throughout).
