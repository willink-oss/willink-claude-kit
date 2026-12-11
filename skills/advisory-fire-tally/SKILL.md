---
name: advisory-fire-tally
description: "advisory（止めない）hook の発火の記録（.claude/logs/advisory-fires.jsonl）を hook 別・警告別に集計し、過検出の観測と、止める hook への昇格の審査に使う。記録が無いことを 0 件と書かない。トリガー語彙: advisory 集計, advisory 昇格審査, 発火ログ, advisory-fires, 過検出率, hook 別集計, 昇格の材料"
---

# advisory-fire-tally — advisory の発火を数えて昇格を決める

> エンジン: `scripts/advisory-tally.py`。月次の `skills/harness-review/SKILL.md` B 項「advisory の昇格審査」の一次資料を作る。
> （A-013・2026-11-10: engine は正本にあったが、入口の skill が運営リポにしか無かった）

## なぜ

advisory の hook は止めない代わりに、発火のたびに `.claude/logs/advisory-fires.jsonl` へ 1 行を足す（書き手は `core/hooks/_advisory-log.sh`・gitignore の実行時の記録）。
数えずに放っておくと、当たりが何度も出ている警告を止める hook に上げる判断も、外ればかりの警告の閾値を直す判断もできない。

**記録が無い・空は「0 件だった」ではない。** ファイルが無ければ「観測継続（0 fires）」と書く（壊れとも 0 件とも書かない）。

## 手順

1. 集計する: `python3 scripts/advisory-tally.py`（`--json` で機械可読）
   - 既定の記録: `<repo>/.claude/logs/advisory-fires.jsonl`（`ADVISORY_LOG_FILE` で差し替え）
   - 出力: 総数・hook 別・警告別（件数の多い順）。壊れた行は飛ばして件数を出す
2. 月次のレビューに転記し、昇格の数を KPI に記録する（`skills/harness-kpi-ledger/SKILL.md`）
3. 判断: 同じ警告の当たりが 2 回以上 → 止める hook へ昇格する PR（`skills/gate-forge/SKILL.md` で雛形）／外れが多い → 閾値・パターンを直す

## 決定論 --check

```
python3 scripts/advisory-tally.py --self-test
```
exit 0 = 一時の記録（警告 2 種・計 3 行）の集計が期待どおりで、記録が無い時も例外を投げず「無い」と返す。

## 参照

- 昇格の候補の抽出: `skills/rule-promotion-extract/SKILL.md`
