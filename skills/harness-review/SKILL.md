---
name: harness-review
description: "ハーネス（hooks・rules・settings・skill・定期実行）の月次と四半期のレビューを、決定論の検査の実走から始めて回す。hook の健全性・advisory の昇格審査・Dead Weight（不要になった仕組み）・手放したものの棚卸し・持ち越しの判定。トリガー語彙: ハーネスレビュー, 月次レビュー, 四半期レビュー, harness review, フック健全性, Dead Weight, ルール棚卸し, 昇格審査, 手放したもの"
---

# harness-review — 月次と四半期のハーネスレビュー

> hook（`core/hooks/review-gate.sh`・`core/hooks/post-commit-verify.sh`）が「月次の /harness-review」へ回す集計の行き先。
> 記録先・定期実行の置き場・課題の起票先は **consumer の設定で受け取る**（このリポは運営の業務フローに依存しない）。
> 例: 記録先 = consumer の朝会・週報の文書 / 起票先 = consumer のリポの issue（ラベル `harness`）。

## サイクル

| サイクル | 頻度 | 内容 |
|---|---|---|
| 日常 | 都度 | ミスが起きたら経緯を事故の台帳に、1 行のルールを常駐のルールに。同じ型が 2 回目ならゲート化 |
| 月次 | 月 1 回 | 下のチェックリスト（A0 から順に） |
| 四半期 | 期末 | 全体の棚卸しと、**古いモデルの制約から生まれたルールの削除**（モデルが変わると要らなくなるものがある） |

## 月次チェックリスト

### A0. 決定論の検査を先に回す（赤を残したまま後半へ進まない）

- [ ] `bash scripts/verify.sh`（skill・engine・hook の self-test と参照の死活）
- [ ] `python3 scripts/govern.py kpi --json` を KPI の台帳に追記し、`python3 scripts/ledger-audit.py null-streak --file <台帳> --max 3` で **null が続く指標が無い** ことを確かめる（`skills/harness-kpi-ledger/SKILL.md`）
- [ ] 赤があれば `scripts/goal-loop.sh --check "<その検査>" --max 5` で全部緑にしてから後半へ。上限に達したら人に上げる
- [ ] 前回までに機械が起票した項目で未消化のものを、理由をつけて閉じるか統合する（積み上がりを構造的に禁じる）

### A. ミスの振り返り

- [ ] 事故の台帳に、ルール化していない新しいミスが無いか（`skills/mistake-rule-distill/SKILL.md`）
- [ ] 同じ型のミスが 2 回以上起きていないか（→ ゲート化。`skills/gate-forge/SKILL.md`）
- [ ] ゲート化したミスが再発していないか（→ ゲートの穴を直す）

### B. hook の健全性

- [ ] hook の self-test が全件通る（`bash scripts/test-plugin-hooks.sh` か consumer の hook のテスト）
- [ ] settings.json の hook の定義と実ファイルが一致し、有効なイベント名だけを使っている（`python3 scripts/hook-wiring-check.py`）
- [ ] 止める hook のメッセージが代替の手順を示している
- [ ] **advisory の昇格審査**: `python3 scripts/advisory-tally.py` で hook 別・警告別の発火を集計し、同じ型の当たりが 2 回以上なら止める hook へ昇格、外れが多いなら閾値を直す。発火の無い advisory は「観測継続」と書く（0 件と書かない）（`skills/rule-promote-audit/SKILL.md`）
- [ ] per-task の review-gate の記録（`.claude/logs/` の review-gate の行）を集計し、発火の頻度・時間・指摘の分布を残す
- [ ] 破壊系のコマンドが hook と deny の規則の両方で塞がっているか（`bash scripts/destructive-audit.sh`・`skills/destructive-env-guard/SKILL.md`）

### C. ルールの整合

- [ ] 常駐のルールと標準の文書が重複していない（`skills/rule-dedup-scan/SKILL.md`）
- [ ] skill の参照が死んでいない・引いた出典が解決する（`python3 scripts/citation-resolve.py --file <SKILL.md>`）

### D. セキュリティ

- [ ] secret の検出のパターンが新しい形式に追いついている（`skills/secret-scan-hardening/SKILL.md`）
- [ ] secret を使う workflow が静かに死んでいない（`skills/workflow-liveness/SKILL.md`）

### E. 生産性と Dead Weight

- [ ] **Dead Weight**: 前回足した仕組みで要らなくなったものは無いか（「何をやめられるか」を先に問う）。やめるなら PR で消す（履歴から戻せる）
- [ ] skill の description が短く、トリガー語が重複していない（`skills/trigger-vocab-dedup/SKILL.md`）
- [ ] 小さい作業で subagent を起動しすぎていない（`skills/subagent-usage-analyzer/SKILL.md`）
- [ ] hook の実行時間が許容範囲（1 本 2 秒が目安）

### F. 宣言と実体

- [ ] 一度適用した設定・常駐の資産が今もそうか（`skills/declared-live-drift/SKILL.md`）
- [ ] 全 worktree に未コミット・未 push が残っていないか（`skills/worktree-residue-scan/SKILL.md`）

### G. 手放したものの棚卸し（月 1 本）

> 仕組みが増えるほど、責任者が説明できない部分が静かに増える（理解の負債）。仕組みを変える必要が出たときに初めて表に出るので、月 1 本ずつ前もって表に出す。

- [ ] 先月以降に増えた・変わった仕組みから、責任者の判断や外部への到達に一番近いものを 1 本選ぶ
- [ ] 5 行で説明する: ①何をしているか ②止まると何が起きるか ③何を見れば動いていると分かるか ④責任者が手放したこと ⑤推奨（残す / 減らす / やめる）
- [ ] 責任者は 3 択だけ返す: 「わかる」「要らない（やめる）」「残す（説明は要らない）」。返事は consumer の判断の台帳に残す

## 持ち越し（次回に判定する項目）

判定を先送りしたものは、**合否を出せる形**（判定の基準と実行するコマンド）で consumer の記録に残す。判定したら行ごと消す（残すと毎月読む死荷重になる）。散文で「あとで考える」と書かない。

## ミス → ゲート化の流れ

1. ミスが起きる → 事故の台帳に経緯（何が起きたか・原因・対策）
2. 判断: 同じ型の 2 回目 → すぐゲート化 / 1 回目でも影響が大きい → すぐゲート化 / 軽くて 1 回限り → ルールの 1 行だけ
3. ゲートを作る: self-test に止める・通す・**案内した代替の手順で通る** の 3 種を入れ、その回に配線して止まることを実測する
4. 次の月次で効果を確かめる

## 決定論 --check

この skill は手順の束で、自分の engine を持たない。健全性は A0 の各コマンドの exit code で判定する（`bash scripts/verify.sh` が exit 0 で、全 engine の `--self-test` を回している）。

## 参照

- 原則: `docs/harness/principles.md`（自己申告を採点に使わない・測れていないを 0 件と書かない）
- 事故の台帳: `docs/harness/incidents.md`
