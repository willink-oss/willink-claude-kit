---
name: design-render-gate
description: "デザインの見本や実装の画面を、描いた後に測った値（描いた後の色の比・避けたい他社の色との CIEDE2000・状態の色との分離・フォーカスの面積・線と字の重なり・タッチでのホバー・はみ出し・数字の tnum）で判定し、1 つでも落ちたら exit 1 で止める。静的な a11y 検査とトークンの値の計算では見つからない誤りを補う。トリガー語彙: 描画後の検査, render gate, 描いた後の色, computed style, CIEDE2000, ΔE00, 他社の色に近い, フォーカスの面積, 2.4.13, 線と字の重なり, はみ出し, tabular-nums, デザインの検査"
allowed-tools: Bash, Read, Write, Glob, Grep
---

# design-render-gate — 描いた後の画素と計算で止める

> 判定: `skills/design-render-gate/scripts/render-gate.py`（`--self-test` は配布物の verify（1b2 の節）が回し、CI も同じ verify を回す）
> 基準の見本: `skills/design-render-gate/references/config.example.json`
> 測る道具の見本: `skills/design-render-gate/references/measure.mjs`（Playwright・CI では回していない）

## なぜ要るか

値どうしの計算（`skills/design-tokens/scripts/contrast.py`）は「定義の色の組」までしか見ない。実際には:

- CSS の優先順位で主のボタンの白い字が負け、濃い地に濃い字になった（値の計算では通る）
- フォーカスの面積の測定は通ったのに、利用者のスクリーンショットで線が字にかかっていた
- 主の色が避けたい他社の色や、成功の緑に近かった（出し手の「ΔE は 13 以上」の自己申告は計算と合わなかった）

これらは**描いた後**に測るしかない。測る道具と判定を分け、判定を決定論にする（測定 JSON を保存すれば誰でも同じ判定を再現できる）。

## 手順

1. **基準を書く** — 見本を写して、ブランドの色・避けたい参照の色・状態の色・`require`（測る項目）を書く。
   参照の色は**公式の配布物で確かめた値**（`verified: true` と `source`）と、確かめていない値を分ける。
   確かめていない値で落ちた時は ❓ が付く（落ちた事実は変えないが、値そのものを先に確かめる）
2. **測る** — 描いた画面から測定 JSON を作る（`references/measure.mjs` は contrast・overflow・tnum を測る見本）。
   focus・overlap・hover は画素の差で測る（前後の 2 枚、線だけ消す / 字だけ消すの 3 枚の差・タッチの端末を模した画面）。
   測った道具と日時を JSON と一緒に残す
3. **判定する**
   ```bash
   python3 skills/design-render-gate/scripts/render-gate.py --config gate.json --measure measure.json
   ```
   exit 0 = 全部通る / 1 = 落ちた項目がある / 3 = `require` の項目の測定が無いか空・色が読めない
4. **落ちたら** — 描いた後の値を直す（CSS の優先順位・色の値・余白）。基準の数を下げて通さない。
   新しい測定を足したら、直しを外すと赤になることを 1 回確かめる

## 判定の中身

| 項目 | 基準（既定・config で差し替え） |
|---|---|
| contrast | 描いた後の字と地の比。text 4.5・ui 3（WCAG 2.2）。半透明の色は重ねた後の色で測る（そのままは exit 3） |
| avoid | ブランドの濃い色 ΔE00 12・明るい色 6 以上（Sharma・Wu・Dalal 2005 の式） |
| states | 主の色と状態の色で ΔE00 12 以上かつ色相の差 30° 以上。状態の色を主の色に使わない |
| focus | 比 3 以上で変わった面積 ≥ 2px の外周の面積（2.4.13 の考え方）。マウスで押した時は出ない（`:focus-visible`） |
| overlap | 線と字の画素の重なり 0 |
| hover | タッチの端末で変化 0 画素（`@media (hover: hover)` の中だけで効かせる） |
| overflow | 要素の右端 ≤ 画面の幅（320・375・1280px など） |
| tnum | 数字の書体で 0〜9 の字幅の差 0 |

## 関係する skill

- 値の組の比・生の 16 進・生成物のずれ: `skills/design-tokens/SKILL.md`
- デザインの検討の流れ（この検査を各段の終わりに回す）: `skills/design-diverge-converge/SKILL.md`
- 反映の 3 段（HTTP と class → CSS に定義 → スクリーンショット）: `skills/ui-visual-verify/SKILL.md`

## 証明していないこと

- `references/measure.mjs` は見本で、CI では回していない。focus・overlap・hover の画素の測定器はまだ無い（測定 JSON の形だけを決めた）
- 絵の良し悪しは判定しない（人が見る）
