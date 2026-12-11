---
name: ledger-agreement
description: "台帳（案件の待ち・課題・資産の一覧）を、手書きの日付（last_verified・同期マーカー）ではなく相手側の実体（open issue の番号・稼働中の資産の ID など）の集合と突き合わせ、言及漏れを赤にする。KPI 台帳で null が何行も続く指標も赤にする。トリガー語彙: 台帳の突き合わせ, ledger agreement, 鮮度は同意ではない, last_verified, 同期マーカー, 台帳が実態とずれる, null が続く, 一度も測れていない, KPI null"
---

# ledger-agreement — 台帳を中身で測る

> エンジン: `scripts/ledger-audit.py`（サブコマンド `agreement` と `null-streak`）。

## なぜ

- **鮮度は同意ではない。** 台帳が実態から外れていたのに、検知器 2 本がどちらも緑だった。どちらも手書きの日付の経過日数しか見ておらず、中身を直さず日付だけ進めれば黙る。**台帳を触るほど緑になる向き** の検査は、検知器として壊れている
- **null が続くのは、一度も測れていない印。** KPI の 1 指標が 6 行・5 週続けて null のまま「観測継続」と書かれ、誰も異常と思わなかった

## 手順

### 台帳と相手側の実体を突き合わせる（agreement）

1. 相手側の集合を **実測** して JSON の配列にする（例: `gh issue list -R <owner/name> --label <待ちのラベル> --state open --json number --jq '[.[].number|tostring|"#"+.]' > ext.json`）。取得に失敗したら突き合わせない（0 件と混ぜない）
2. `python3 scripts/ledger-audit.py agreement --ledger <台帳.json> --items-key items --external ext.json --match mention`
   - `--match mention`: 台帳の項目の本文のどこかに id が語として現れれば「言及あり」（`#12` は `#123` に一致しない）
   - `--match id`: 台帳の id 欄と完全一致
   - **日付の欄（`last_verified` ほか）は判定に使わない**
3. exit 1 = 言及の無い相手側の id がある → 台帳の **本文** を直す（日付だけ進めても赤のまま）。`--strict` で台帳にあって相手側に無い項目も赤
4. 相手側が本当に 0 件の時だけ `--allow-empty-external`（既定は 0 件を exit 2 にする）

### KPI 台帳の null の連続（null-streak）

```
python3 scripts/ledger-audit.py null-streak --file <ledger.jsonl> --max 3
```
- 末尾から数えて 3 行以上続けて null（か欠落）の指標を赤（exit 1）。直すのは「測れるようにする」こと。null を 0 に書き換えない
- 計測の名前（「全社」など）と、実際に走査した範囲がずれていないかも、同じ回に人が 1 回確かめる（ずれは数で出ない）

## 決定論 --check

```
python3 scripts/ledger-audit.py --self-test
```
exit 0 = null の数え方（0 は null ではない）・壊れた台帳と 0 行を exit 2 にすること・言及の判定（日付の欄を使わない・語の境界）・日付だけ進めても赤のままであること・案内した代替手順（実測値の行を足す・台帳の本文を直す）で通ること。

## 参照

- 鮮度の棚卸し: `skills/freshness-sweep/SKILL.md`（そちらは古さを見る。こちらは一致を見る）
- KPI の台帳: `skills/harness-kpi-ledger/SKILL.md`
