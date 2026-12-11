---
name: ui-visual-verify
description: "UI・デザインシステムの変更を「反映済み」と言う前に、3 段（① HTTP 200 と HTML の class ② CSS のバンドルに定義 ③ スクリーンショット）を ui-dod-gate.py で機械に確かめ、見た目の合否だけは別の検証役の判定（VERDICT 行）で決める。トリガー語彙: UI の完了, 3 段, 視覚の検証, 見た目の確認, screenshot gate, ui-dod-gate, 反映済み, デプロイ後の見た目, CSS が効いていない, class はあるのに崩れた"
allowed-tools: Bash, Read, Glob, Grep
---

# ui-visual-verify — UI の完了は 3 段

> 実装: `skills/ui-visual-verify/scripts/ui-dod-gate.py`（`--self-test` は配布物の verify（1b2 の節）が回し、CI も同じ verify を回す）
> 事故: HTML に class の文字列が出ていることだけで「反映済み」とし、本番の見た目が全面的に崩れた
> （CSS のバンドルの生成元の指定が漏れ、class の定義が 1 つも出ていなかった）。「定義済」と「適用済」は別。

## いつ使う

- UI・デザインシステムの変更を「本番に反映した」と報告する前（merged ≠ deployed ≠ 見た目が正しい）
- 開発サーバで見えたことを、本番の確認と取り違えそうな時

## 手順

```bash
# 1) 機械の 3 段（① HTTP と class ② CSS に定義 ③ スクリーンショットの実在と大きさ）
python3 skills/ui-visual-verify/scripts/ui-dod-gate.py --url https://example.com/x \
  --class hero-band --class cta-primary --screenshot out/shot.png
# exit 0 = 機械の 3 段が通った（見た目の合否はまだ）

# 2) 別の検証役（読むだけ・実装の考えを渡さない）にスクリーンショットを見せる
#    渡す: スクリーンショット・目標の説明・デザインの基準だけ
#    渡さない: 実装の考えの道筋・差分の意図（自分の採点の偏りを断つ）
#    検証役は判定のファイルに書く:
#      VERDICT: PASS   （か FAIL）
#      reason: <目標・基準・前のスクリーンショットとの照らし>

# 3) 判定を含めて回し直す（判定のファイルが無い = 止める）
python3 skills/ui-visual-verify/scripts/ui-dod-gate.py --url https://example.com/x \
  --class hero-band --class cta-primary --screenshot out/shot.png --verdict out/verdict.txt
```

## 止まる所

- playwright が無い時は止める（`npm i -D playwright && npx playwright install chromium`）。①② だけ先に見るなら `--skip-visual`（出力に「部分」と出る・完了とは言わない）
- 判定が FAIL → 実装役へ戻す（どこがずれているかは reason の行）
- CSS を `<link rel=stylesheet>` で辿れない作り（inline・JS で差し込む）は `--css-url` でバンドルを明示する
- 描いた後の色・フォーカスの面積・はみ出しまで数で止めるなら `skills/design-render-gate/SKILL.md`

## 証明していないこと

- ③ は「撮れて白紙でない」まで。見た目の良し悪しは ④ の検証役が決める
- 自己試験はスクリーンショットを撮らずに既存のファイルで代える（`UI_DOD_FAKE_SHOT=1`・自己試験だけの道で、使うと出力に「部分」と出る）
