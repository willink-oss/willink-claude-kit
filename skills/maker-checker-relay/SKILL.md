---
name: maker-checker-relay
description: "実装する者（Maker）と確かめる者（Checker）を分け、Maker のテスト緑・Checker が仕様から書いた反例テスト 1 本以上が緑・ブロッキングの指摘 0 の全部がそろうまで止めないループの判定。テストと実装を同じ者が書いて同じ誤解で両方緑になるのを防ぐ。トリガー語彙: Maker-Checker, maker checker relay, 実装とレビューを分ける, 反例テスト, generator verifier, 自己レビュー禁止, 同じ誤解で両方緑, relay"
---

# maker-checker-relay — Checker も仕様からテストを書く

> エンジン: `scripts/maker-checker-relay.py`（止めてよいかの判定）。試行の上限は `scripts/goal-loop.sh` が数える。

## なぜ

実装した本人が自分でレビューして「直った」と言う形は自己申告と同じ。そこで Maker と Checker を分け、「Maker のテストが緑」かつ「Checker の指摘 0」で止めてきた。しかし **テストは Maker が書いていた**。Checker は読むだけで、別の前提からテストを書かない。テストと実装を同じ者が書くと **同じ誤解で両方とも緑になる**（緑は 1 つの性質しか証明しない）。

## 役割

| 役 | やること | やらないこと |
|---|---|---|
| Maker（実装） | テストを 1 歩緑に近づける実装を 1 増分だけ | 自分の実装のレビュー・Checker のテストの書き換え |
| Checker（読み取り専用のレビュー + 反例テスト） | **仕様（実装ではなく）を読んで** 反例のテストを 1 本以上書く・diff を読んで指摘を `review.out` に書く（ブロッキングは 1 件 1 行に `BLOCKER`） | 実装の修正 |

Checker のテストは Checker の置き場（例: `tests/checker/`）に置き、Maker はそこを書かない（scope の hook か CODEOWNERS で縛れるなら縛る）。

## 手順

1. 判定のコマンドを作る:
   ```bash
   CHECK=$(python3 scripts/maker-checker-relay.py --print-check \
     --test "<Maker のテスト>" --checker-tests "tests/checker/*" \
     --checker-test "<反例テストの実行>" --review-out review.out)
   ```
2. 各周の始めに goal-loop で判定する:
   `bash scripts/goal-loop.sh --goal "<説明>" --check "$CHECK" --max 3 --state .relay.state`
   - exit 1（CONTINUE）: 判定の 1 行が、どの段で止まったか（maker / checker-tests / checker-test / review）を言う。その段の役が 1 歩進める
   - exit 0（GOAL MET）: 全段そろった。commit / PR へ
   - exit 2（CAP）: 上限。人に上げる
3. Checker の反例テストが赤のときは、Maker の実装か Checker の仕様の読みのどちらかが違う。どちらが正しいかは **仕様の文** に戻って決める（多数決や声の大きさで決めない）

## 決定論 --check

```
python3 scripts/maker-checker-relay.py --self-test
```
exit 0 = 引数の欠け・Maker 赤・**反例テスト 0 本（Maker 緑でも止めない）**・反例テスト赤・レビュー無し・BLOCKER あり・空の反例テストを数えない・全段そろえば止めてよい（案内した代替手順）・`--print-check` の形、が期待どおり。

## 参照

- 停止の仕組み: `scripts/goal-loop.sh`（0 = GOAL MET / 1 = CONTINUE / 2 = CAP）
- 読み取り専用の確かめ役: `core/agents/verifier.md`
