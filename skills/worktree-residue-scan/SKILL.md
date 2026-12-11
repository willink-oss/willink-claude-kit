---
name: worktree-residue-scan
description: "成果の所在を主 checkout ではなく git worktree list を分母に走査し、別の worktree に残った未コミットと、どの remote にも無い未 push の commit を数える。救出したら blob hash の一致を確かめてから元を片付ける。トリガー語彙: worktree 走査, 未コミットの滞留, 未 push, 取り残し, stranded, unpushed, 成果が消える, 並行セッション, 主 checkout は clean, 救出"
---

# worktree-residue-scan — 主 checkout が clean でも成果が残っていないとは限らない

> エンジン: `scripts/worktree-residue-scan.py`（読むだけ。commit も push もしない）。

## なぜ

- 主 checkout は clean だったのに、並行セッションの調査が **別の worktree に未コミットのまま 6 時間** 残っていた
- 別の日、別のセッションがローカルのブランチに 8 commit 積んだまま push せずに終わっていた。`git status` は clean・未コミットの走査も 0 件・開始時の ahead/behind も 0/0 で、既存の検査をすべてすり抜けた

並行作業が起きうる checkout では、自分も worktree に入って作業する（主 checkout は読むだけ）。

## 手順

1. 走査する: `python3 scripts/worktree-residue-scan.py --repo .`
   - 分母は worktree の本数。`DIRTY`（未コミット）・`UNPUSHED`（どの remote にも無い commit）・`MISSING`（場所が無い）は救う候補（exit 1）
   - squash merge の運用では、merge 済みのブランチの commit が main の祖先にならない。PR の状態を取れる時だけ `gh pr list --state merged --json headRefName --jq '.[].headRefName' > merged.txt` を作って `--merged-branches merged.txt` で渡す（取れない時は渡さない。取れなかったことを安全側に倒さない）
2. 救う: その worktree で commit → push、か、別の場所へ写す。誰の作業かが分からないものは消さない
3. 写したら確かめる: `python3 scripts/worktree-residue-scan.py same-blob <元> <写した先>` が exit 0（blob hash が一致）になってから元を片付ける
4. セッションの始まりに自動で救出を強制する形（SessionStart の hook）は **まだ入れていない**。入れるなら、救出できる人がその端末にしかいない問題（取り残しを検知しても閉じない）を同時に決める

## 決定論 --check

```
python3 scripts/worktree-residue-scan.py --self-test
```
exit 0 = 一時のリポで「主 checkout は clean・別の worktree に未コミット」が赤、「commit だけで未 push」が赤、案内した代替手順（push する）で緑、`same-blob` の一致 / 1 バイト違い / 読めない、が期待どおり。

## 参照

- 主 checkout のブランチを固定する守り: `core/scripts/branch-pin-guard.sh`
