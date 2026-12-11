---
name: workflow-liveness
description: "secret を使う GitHub Actions の workflow を分母に、最後に成功した日と直近の結論を run の履歴から読み、静かに死んでいる自動化（認証切れで毎日落ちている等）を赤にする。secret の値は読まない。トリガー語彙: workflow の死活, secret 切れ, token 切れ, PAT 失効, 認証エラーで落ち続ける, Actions が止まっている, 最後の成功, workflow liveness, 自動化が静かに死ぬ"
---

# workflow-liveness — secret を使う workflow が静かに死んでいないか

> エンジン: `scripts/workflow-liveness-check.py`（run の履歴を読むだけ。secret の値は読まない・更新しない）。

## なぜ

workflow が使う token が切れ、毎日の自動化が 10 日間・約 50 回連続で落ちていた。コードは変わっていないので diff にも CI の変更にも出ない。人が画面のボタンを押して初めて気づいた。期限の台帳はあっても「今も認証に使えているか」は誰も測っていなかった。

もう 1 つ: 同じ画面に赤が複数あったとき、**1 つを説明できた理由で残りも説明済みにした**。赤は 1 行ずつ、それぞれの理由で説明する。

## 手順

1. 実測する（どちらか）:
   - `python3 scripts/workflow-liveness-check.py --repo . --gh <owner/name>`（gh の認証は呼び出し側）
   - `python3 scripts/workflow-liveness-check.py --repo . --runs runs.json`（`gh run list --workflow <file> --json createdAt,conclusion,status,event` の結果を workflow のファイル名ごとにまとめた JSON）
2. 結果を読む:
   - `STALE` / `ALL_FAILED`（schedule のある workflow）・`LAST_FAILED`（手動だけ）・`NO_RUNS` = 赤（exit 1）
   - `UNMEASURED` = 履歴を取れていない。赤にも緑にもしない。全部 `UNMEASURED` なら検査不成立（exit 2）
3. 赤を直す: secret の更新は **Level 3**（人が行う）。直したら workflow を再実行し、**success を実測して** 緑に戻す（台帳の日付を進めて黙らせない）
4. 出力の「secret ごとに使う workflow」を見て、同じ secret の写しが別の保管庫（別のリポ・別の環境）にあるなら一緒に回す。**台帳の 1 行は秘密の値ごとではなく保管場所ごと** に作る

## 決定論 --check

```
python3 scripts/workflow-liveness-check.py --self-test
```
exit 0 = 分母の取り方（`GITHUB_TOKEN` だけの workflow は除く）・schedule / 手動の判定・未計測を赤にも 0 件にもしないこと・赤を 1 行ずつ出すこと・案内した代替手順（再実行して success を実測）で通ることが全部合う。

## 参照

- 外部の状態のずれを見る他の道具: `skills/declared-live-drift/SKILL.md`・`skills/ci-required-check-installer/SKILL.md`
