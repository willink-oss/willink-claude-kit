---
name: codex-spark-delegate
description: "Claude Code または Codex から、完了条件が明確な小規模・局所・低リスクのコード編集、テスト追加、UI微調整、定型変換を GPT-5.3-Codex-Spark の独立 usage lane に委譲し、通常の Codex / Work 使用枠を温存する。トリガー語彙: Spark 委譲, Codex Spark, GPT-5.3-Codex-Spark, 軽量実装, 小規模修正, UI微調整, 別枠モデル, rate limit, レート制限, 通常枠を温存, 委譲の報告, head の照合, 上限の引き継ぎ, 既定モデルの確認"
allowed-tools: Bash, Read, Glob, Grep
---

# codex-spark-delegate

> 実装: `scripts/codex-spark.sh`
> OpenAI Docs: https://learn.chatgpt.com/docs/agent-configuration/speed
>
> Codex-Spark は Fast mode ではなく、独自の usage limits を持つ別モデル。親の品質責任を移さず、軽量な実行だけを別 lane に逃がす。

## 先に判定する

次の条件を**すべて**満たす独立スライスなら、通常モデルで直接実装する前に Spark 委譲を優先する。

- 完了条件、対象パス、焦点を絞った検証コマンドを自己完結した prompt に書ける
- 目安 1〜3 ファイルの小差分で、既存設計・API・データフローを変えない
- UI 微調整、単純なテスト追加、定型変換、ボイラープレート、明白な局所修正のいずれか
- 親が委譲後に `git diff` と実テストを再検証できる
- 同じファイルを別 agent / process が同時編集していない

次のどれかに当たれば**使わない**。

- 1〜2 回の Read / Grep だけで終わる（起動コストの方が大きい）
- 要件が曖昧、設計・ADR・事業判断・複雑なデバッグ・長期自走が必要
- security、認証、secret、権限、課金、法務、本番データ、deploy、外部 write を含む
- Level 3、破壊操作、広範なリファクタ、複数リポジトリ、画像入力を含む
- 現在の worker 自身が Spark（nested delegation は禁止）

## 実行手順

1. ユーザーへ Spark skill を使う理由と委譲範囲を短く伝える。
2. まず読み取り専用で足りるか判断する。編集が必要な場合だけ `--write` を付ける。
3. 対象ファイル、禁止事項、受け入れ条件、検証コマンドを prompt に明記して 1 回だけ実行する。
4. 親が `git status` / `git diff` を読み、検証コマンドを自分で再実行する。担当の報告は「結果の 1 行」と今の HEAD を照らしてから使う（下の「報告を head で照らす」）。
5. unavailable / quota / access error なら再試行ループにせず、親の現在モデルで継続する。通常 Codex 子プロセスへの自動 fallback は起動しない。

```bash
# 読み取り専用の提案・局所調査
scripts/codex-spark.sh --read-only -- \
  "対象: src/foo.ts。重複分岐を減らす最小パッチ案を提示。変更は禁止。検証: npm test -- foo"

# 小規模編集（親が後で diff と test を再検証する）
scripts/codex-spark.sh --write -- \
  "対象: src/foo.ts と src/foo.test.ts のみ。既存APIを変えず境界値テストを追加。検証: npm test -- foo。commit禁止。"
```

## 報告を head で照らす（push の前・委譲の全部に当てる）

背景の担当が、前の回の検査のログに残った exit 0 を今の回の結果と読み違え、検査が終わる前に push した実例がある。
「通った」の文ではなく、**どの commit の結果か**を 1 行で出させる。

```bash
# 担当への prompt に必ず書く: 検査の直後に、この形の行を報告の最後に出す（前の回の行を写さない）
make check; echo "check=make-check exit=$? head=$(git rev-parse HEAD)"
# 親は push の前に照らす（最後の結果の行・exit=0・head = 今の HEAD・commit していない変更なし）
python3 skills/codex-spark-delegate/scripts/report-head-check.py --report report.txt --repo .
```

exit 1（head のずれ・exit が 0 でない・未 commit の変更）なら、今の HEAD で検査を回し直してから push する。exit 3 は結果の行が無い（照らせない）。
この照合は Spark に限らず、`/oneshot` の担当・背景の subagent・別のモデルへの委譲の報告にも同じ形で当てる。

## 利用の上限に当たった時の引き継ぎ

主担当のモデルが数日で何度も利用の上限に当たり、担当を替えて引き継ぐことが続いた実例がある。上限は「そのうち起きる」前提で:

1. 担当には、区切りごとに作業中の変更を local commit させる（件名に `wip:`・push しない）。上限で止まっても途中が残る
2. 引き継ぐ時は、`git log --oneline <基>..HEAD` と最後の結果の行（上の `check=… head=…`）を次の担当の prompt に渡す。次の担当は頭で検査を回し直してから続ける（前の担当の「通った」を信じない）
3. 上限の告知の時刻（`try again at …`・`Resets in …`）を記録し、その時刻までは同じ lane を呼ばない（待ちの扱いは `skills/model-council/SKILL.md` の「利用枠と予算」と同じ）
4. 最後に WIP の commit を 1 つにまとめるかは PR の squash に任せ、履歴を書き換えない

## 呼ぶ前にモデルを確かめる

アカウントの種類によって、CLI の既定のモデルが `400 not supported` で使えず、使えるのは別名だけ、ということが起きた。
文書や前回の成功で判断せず、**呼ぶ前に 1 回小さく実測する**。

- この skill のラッパーはモデルを固定している（外からの指定を受けない）。固定のモデルが使えなければ unavailable として親のモデルで続ける
- 別のモデルを出し手として呼ぶ時（`skills/model-council/SKILL.md` の lane など）は、CLI の手元のモデル一覧（キャッシュのファイル）に名前があるかを見て、短い依頼を 1 回投げて応答の本文を読む（終了の値 0 で本文が空は失敗）
- 画像の生成のように CLI の組み込みの道具に頼る時は、その道具が今の版で出るかを先に 1 回確かめる。出ない時にモデルが別の連携（外部のサービス）へ逃げて承認で止まった実例がある。確かめられなければ使わない

## 安全境界

- ラッパーはモデルを `gpt-5.3-codex-spark`、bounded task の reasoning effort を `low` に固定し、外部からのモデル指定を受け付けない。
- 既定は `read-only`。編集は明示した `--write` の `workspace-write` だけ。
- `--ephemeral` で子セッションを保存せず、`CODEX_SPARK_ACTIVE=1` で再帰委譲を拒否する。
- Spark の返答や exit 0 は完成証拠ではない。差分・テスト・実ファイルを親が検証する。
- 使用枠削減量は自己申告しない。実際の残量は Codex の Usage 画面で確認する。

## 決定論 self-test

ネットワークやモデル枠を消費せず、モデル固定・sandbox・再帰ガードを検証する。

```bash
bash scripts/codex-spark.sh --self-test
```
