---
name: merged-deployed-gate
description: "merge された commit が本当に deploy されたかを deploy の記録（GitHub Actions の run）から読み、merged だが本番に出ていない状態（自動ビルドの停止・連続 merge で deploy が cancel され両方とも出ない・bot の commit で起動しない）を赤にする。deploy は実行しない。トリガー語彙: merged deployed, merged は deployed ではない, 本番反映, deploy されていない, deploy が cancel, 連続 merge, concurrency, 反映確認, デプロイ確認"
---

# merged-deployed-gate — merge を「完了」と言う前に deploy を読む

> エンジン: `scripts/merged-deployed-check.py`（読むだけ。再 deploy のコマンドは印字するだけ）。

## なぜ

- hosting の自動ビルドが止まっていて、merge しても本番が変わらなかった
- deploy の workflow の `concurrency` で、続けて merge した 2 本目が 1 本目の deploy を cancel し、2 本目は app の変更が無い（paths の絞りで deploy が動かない）ので **どちらも本番に出なかった**。どちらの PR も merged・CI は緑
- bot の commit では deploy の workflow が起動しなかった

## 手順

1. 何を deploy とみなすかを決める（deploy の workflow のファイル名）。無関係な緑の check を deploy の成功と読まない
2. 読む: `python3 scripts/merged-deployed-check.py --gh <owner/name> --pr <N> --deploy-workflow deploy.yml --git-dir <main の checkout>`
   - `--git-dir` を渡すと「後の commit の deploy（success）に含まれているか」を git の祖先関係で見る（渡さなければ直接の一致だけ）
   - exit 0 = `DEPLOYED` / `PENDING` / `UNMERGED`・exit 1 = `NOT_DEPLOYED` / `CANCELLED`・exit 2 = 読めない
3. `CANCELLED` / `NOT_DEPLOYED` なら再 deploy する（冪等な再 deploy は内部で可逆。実行は人か運用の決まりに従う）。出したら同じ手順でもう一度読み、`DEPLOYED` を実測する
4. 最後に本番の URL を確かめる: 生きているかは `skills/liveness-verdict/SKILL.md`、新しい版かは版の文字列（build の hash など）を照合する。**ここまで済んでから「完了」と書く**
5. hosting 側の記録（AWS Amplify の job 一覧など）で deploy する構成は、この engine はまだ読まない。その記録を `--events` の形（`headSha`・`conclusion`・`status`）に直して渡す

## 決定論 --check

```
python3 scripts/merged-deployed-check.py --self-test
```
exit 0 = 一致の success・短い sha・実行中・記録なし・失敗だけ・cancel（後の success に含まれない）・後の success に含まれる・祖先でない success を数えない、と、一時のリポで「2 本目が skipped なら 1 本目は CANCELLED → 後の commit で deploy し直すと DEPLOYED」（案内した代替手順）が期待どおり。

## 参照

- 報告の型（完了と言うなら判定に使った証拠と、それが証明していないこと）: `skills/report-shape/SKILL.md`
