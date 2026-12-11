---
name: parallel-research
description: "調査・戦略立案を orchestrator-worker（リードが問いを分解 → 子エージェントが並行で調べる → 主張ごとに反証 → 統合）で回すための計画の型と、子を起動する前に計画を決定論で検査する brief-check。各子に目的・出力形式・道具と情報源・境界の 4 点を渡し、並行数を人が読める量（review_capacity）に合わせて絞る。トリガー語彙: 並行調査, 並列調査, マルチエージェント調査, orchestrator-worker, リサーチ計画, 調査の分解, 子エージェント, サブエージェント並列, brief-check, backpressure, parallel research"
allowed-tools: Bash, Read, Write, Glob, Grep
---

# parallel-research — 分解して並行で調べ、反証してから 1 本に統合する

> 実装: `skills/parallel-research/scripts/brief-check.py`（計画 JSON の検査）/ ひな形: `skills/parallel-research/templates/research-plan.example.json`（写して書き換える）
> 目的は**速く広く調べること**ではなく、**人が判断できる 1 本**を作ること。並行は手段で、
> 人の判断（レビュー）が直列のボトルネックなので、並行数はその読める量に合わせて絞る。

## 目的と根拠

- 指示が短いと子どうしの作業が重なる。子には **目的・出力形式・使う道具と情報源・作業の境界** の 4 点を渡す
  （Anthropic "How we built our multi-agent research system"）
- 規模の目安: 単純な事実確認は 1 体で 3〜10 回、比較は 2〜4 体で各 10〜15 回、複雑な調査はそれ以上。
  3〜5 体の並列で時間は大きく縮むが、トークンは単体の対話の約 15 倍。**価値の高い問いだけ**に使う（同上）
- 子の成果はファイルに置き、親には参照と要約だけ返す（親の文脈を守る・同上）
- 人の判断が直列のボトルネック。並行数はレビューできる量（多くの人は一桁前半）に合わせ、
  レビューはまとめて行い、機械で証明できる部分は機械に証明させる（Addy Osmani "The Orchestration Tax is You"）

## いつ使う / 使わない

- ✅ 観点が独立に分けられる比較・戦略・市場の調査（情報源も観点も複数ある）
- ✅ 1 体だと文脈が溢れる量の一次情報を読む必要がある
- ❌ 単純な事実確認（1 体で実測する。並行させて多数決で事実を決めない）
- ❌ 決定論のゲートで合否が出る問い（そのゲートを回す）
- ❌ 観点が順に依存する作業（前の結果で次が決まる → 直列で回す）

## 実行手順

### 0. 本当に並行が要るかを決める

- 事実の確認なら 1 体で live に測る（`complexity: "fact"`・worker 1 体）。並行はトークンが単体の約 15 倍なので、
  結論が変わりうる問い・判断の材料になる問いだけに使う

### 1. リードが問いを分解し、計画 JSON を書く

ひな形を写して書き換える。計画はファイル（外部メモリ）に置く（長い調査で文脈が切れても計画が残る）。

| 欄 | 意味 |
|---|---|
| `question` / `complexity` | 問い / `fact`・`compare`・`complex` |
| `decision_owner` | 結論を採る人 |
| `review_capacity` | その人が一度に読める成果の本数（整数） |
| `out_dir` | 子の成果を置くディレクトリ |
| `workers[]` | `id`・`goal`（目的）・`output_format`（返す形と字数）・`sources`（道具と情報源の一覧）・`boundaries`（やらないこと・他の子との境界）・`out_file`（`out_dir` 配下）・`max_tool_calls`。調べる対象ごとに分けるなら `target`（goal に書いた対象名） |
| `verify` | `method`（`refute` 反証 / `lens` 観点別の点検 / `cross-check` 別の情報源での照合）・`per_finding`（主張 1 件あたりの検証回数） |
| `synthesis` | `owner`（統合する者の役割: `lead` か `decision_owner`。名前の自由記述は受けない）・`output`（成果物・子の `out_file` と別） |
| `stop` | 停止条件（`max_rounds` / `max_minutes` / `max_tool_calls_total` / `max_tokens` のどれか、または数値を含む文） |

### 2. brief-check を通す（起動の前に・違反 0 になるまで計画を直す）

```bash
python3 skills/parallel-research/scripts/brief-check.py --plan research-plan.json
```

### 3. 子を並行で起動する

- 各子への指示は計画の worker 1 体分をそのまま渡す（4 点 + `out_file` + `max_tool_calls`）
- 子は成果を `out_file` に書き、親には **要約 1,000〜2,000 字と参照（パス）だけ**返す
- 子が失敗・空振りしたら「N 体中 M 体成功・失敗の理由」を残す（黙って 1 体減らさない）

### 4. 主張ごとに反証する

- 要約から主張を抜き出し、主張ごとに別の子へ「これを崩せるか」を問う（`verify.per_finding` 回）
- **多数決で真実を決めない**。事実（数値・規約・仕様）は一次情報（URL か path:line）まで遡って実測する
- 崩れた主張・遡れない主張は「未決」に移す

### 5. 漏れを点検する

- どの子も実際には読んでいない `sources`・走らせていない観点（反対の立場・費用・運用・法的制約など）は無いか。
  漏れが判断を変えうるなら、子を 1 体足して 3 に戻る（`stop` の範囲で）

### 6. 統合する（人に見せるのは統合後の 1 本だけ）

統合の成果物（`synthesis.output`）は次の節を持つ。

- **合意**: 複数の子が独立に到達し、反証を通った主張（出典つき）
- **相違**: 子の間で割れた点と、それぞれの根拠
- **未決**: 反証で崩れた・遡れなかった主張と、決めるための実測タスク
- **推奨**と、**推奨が間違いになる条件**
- 分母: 「worker N 体中 M 体成功・主張 K 件中 J 件が反証を通過」

### 7. 評価を早く始める

約 20 件の実例（過去の問いと、人が確かめた答え）で統合の成果を LLM に採点させる（**事実・引用・網羅・
情報源の質・道具の使い方の効率**）。少数でも早く回すほど計画の型の直しどころが早く見つかる。

## Claude Code の Workflow / Agent ツールで回すとき

- 並列は **3〜5 体から**始める（増やすのは `stop` の予算の中で・1 ラウンド 10 体まで）
- worker 1 体 = Agent の呼び出し 1 回。プロンプトに 4 点と `out_file` と「親へは要約と参照だけ返す」を書く。
  子の結果は**ファイル**に置き（親の文脈に全文を戻さない）、親は要約を読んで要るときだけファイルを開く
- 反証（手順 4）は別の Agent に渡す。成果を書いた子自身に検証させない
- 子は会話の経緯を見ていない。背景（パス・制約・境界）は指示の中で完結させる

## 決定論 --check（コマンドと exit の意味）

```bash
python3 skills/parallel-research/scripts/brief-check.py --plan research-plan.json [--root DIR] [--json]
```

| exit | 意味 |
|---|---|
| 0 | 違反 0 件（警告はあってよい） |
| 1 | 違反あり（一覧を直してから子を起動する） |
| 2 | 使い方・入力の誤り（ファイルが無い・JSON でない・workers が 0 体・入れ子が深すぎる・対になっていないサロゲート）。想定外の例外も 2 |

出力は「worker N 体を走査」の分母つき。空の欄・型の違う値（`true` を整数に数える等）は「不明」として違反にする。
相対パスの基準は `--root` > 環境変数 `PH_TARGET_ROOT` > `git rev-parse --show-toplevel` > cwd。

| 規則 | 種別 | 内容 |
|---|---|---|
| `missing-field` | 違反 | 計画の `question`・`decision_owner`・`out_dir` の欠け |
| `complexity-invalid` / `review-capacity-invalid` | 違反 | complexity が 3 値のどれでもない / review_capacity が 1 以上の整数でない |
| `worker-field` | 違反 | 各 worker の `id`・`goal`・`output_format`・`sources`・`boundaries`・`out_file`・`max_tool_calls` の欠け |
| `fact-parallel` / `too-many-workers` | 違反 | `fact` で 2 体以上（事実確認は 1 体で実測する） / 1 ラウンド 10 体超 |
| `concurrency-band` | 警告 | `compare` が 2〜4 体の外、`complex` が 5 体未満 |
| `over-capacity` | 違反 | 人が読む本数 > `review_capacity` |
| `duplicate-goal` | 違反 | goal どうしのトークン Jaccard が 0.6 超（英数字の語 + それ以外の文字の 2-gram）。両方の `target` が goal に含まれ互いに違えば数えない |
| `duplicate-id` / `duplicate-out-file` / `out-file-outside` | 違反 | id・out_file の重複、out_file が `out_dir` の外（`..` で抜ける場合も） |
| `verify-missing` / `verify-invalid` | 違反 | verify が無い・method か per_finding が不正 |
| `stop-missing` / `stop-invalid` | 違反 | stop が無い・0・数値を含まない文（「なし」など） |
| `tool-budget-over-total` | 違反 | 各 worker の `max_tool_calls` の合計 > `stop.max_tool_calls_total` |
| `synthesis-missing` / `synthesis-invalid` | 警告 / 違反 | 統合が無い / owner が `lead`・`decision_owner` でない・output が空 |
| `synthesis-output-collision` / `synthesis-output-outside` | 違反 / 警告 | output が子の `out_file` と同じ（上書き） / `out_dir` の外 |
| `tool-budget-band` | 警告 | `max_tool_calls` が目安（fact 3〜10・compare 10〜15）の外 |

**人が読む本数の数え方（決めごと）**: `synthesis.owner` が `lead` なら **1 本**（統合後の 1 本だけを見せる）。
`decision_owner` か `synthesis` が無いなら **workers の本数**。名前で書くと同じ人の書き方の揺れで数え違うので役割で書く。
代替手順は「`lead` が統合する `synthesis` を足す」か「workers を `review_capacity` 以下に減らす」。
`lead` が統合すると人の側の上限は外れるので、並行数は `too-many-workers`（10 体）と `tool-budget-over-total` で抑える。

## self-test

```bash
python3 skills/parallel-research/scripts/brief-check.py --self-test
```

一時ディレクトリに計画を作って消す（hermetic）。合格・違反・警告のほか、代替手順で通るケース（fact を 1 体に
絞る・`lead` が統合する・対象分けに `target` を書く・stop を数値入りの文で書く）、同梱のひな形がそのまま合格すること
（無ければ不合格）、手順 2 と同じ `--root` なし（git の最上位）の経路、入力の誤りが exit 2 になることを確かめる。

## 参照

- Anthropic "How we built our multi-agent research system" — https://www.anthropic.com/engineering/multi-agent-research-system
- Addy Osmani "The Orchestration Tax is You" — https://addyosmani.com/blog/orchestration-tax/
- 異なるモデルに見解を出させて合意と相違を台帳にするなら `skills/model-council/SKILL.md`
