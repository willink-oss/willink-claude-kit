---
name: design-tokens
description: "1 つの tokens.json（色・余白・角・大きさ・影・文字）から Swift・Kotlin・CSS を作り、値を直さずに止める生成器と、その周りの 3 つの検査（文字と地の比の計算・生の 16 進の禁止・生成物のずれ）。トリガー語彙: デザイントークン, design tokens, tokens.json, トークン生成, gen-tokens, コントラスト, contrast, 生の色, raw hex, パレットの外, 生成物のずれ, codegen drift, 生成し忘れ, 手で直した生成物"
allowed-tools: Bash, Read, Write, Edit, Glob, Grep
---

# design-tokens — 1 か所で定義し、3 面へ作り、機械で守る

> 実装: `skills/design-tokens/scripts/`（どれも `--self-test` を持ち、配布物の verify（1b2 の節）が回し、CI も同じ verify を回す）
> 入力の形: `skills/design-tokens/tokens.schema.json`・見本: `skills/design-tokens/examples/tokens.json`
>
> 開発標準 §17-3 は「1 か所で定義」「同じ色を 2 か所に手で書かない」「生の色を部品に書かない」
> 「文字と地の比は両方の表示で満たす」と決めている。決まりの文章だけでは、値を 1 つ変えた時に黙って割れる。
> この skill は、その 4 つを**決定論の exit code**に置き換える。

## いつ使う

- 新しいアプリ・サイトで色や文字の値を決めた時（最初の tokens.json を作る）
- 色を 1 つ変える PR・新しい色を足す PR（比と写しを機械で確かめる）
- 生成物（`*Tokens.swift`・`*Tokens.kt`・`*-tokens.css`）が差分に出ている PR

new-app の `native-web-hono` 雛形は、名前を埋めた `gen-tokens.py` の写し（雛形の `scripts/` の下）と `design/tokens.json` を最初から持つ。
雛形を使わないリポは、ここの道具をそのまま呼ぶ。

## 道具と exit code

| 道具 | 何を止めるか | exit |
|---|---|---|
| `skills/design-tokens/scripts/gen-tokens.py` | 読めない色・px でない長さ・太さに true・名前の重複・色や文字が 0 件・**夜のテーマを足すこと**（§17-3 の 2 段階）。`--check` は生成物と定義のずれ | 0 作った / 差 0・1 ずれ・3 定義が読めない |
| `skills/design-tokens/scripts/contrast.py` | tokens.json の `contrast` の組（fg・bg・最小の比）を WCAG 2.2 の定義どおりに計算し、足りない組 | 0・1 足りない・3 組が 0 件 / 名前が無い / 値が読めない |
| `skills/design-tokens/scripts/raw-color-check.py` | トークンと同じ 16 進が、正本と生成物の外（部品）に書かれていること。`--any-hex` でパレットの外の色も | 0・1 生の色・3 走査 0 ファイル |
| `skills/design-tokens/scripts/codegen-drift-check.py` | 作り直した生成物と、追跡中の生成物の差（中身の差・**新しく増える**ファイル・**消える**ファイル）。作業ツリーは必ず戻す | 0・1 差・2 形の誤り・3 生成が失敗 |

どれも「測れていない」を 0 件と書かない（走査 0 ファイル・組 0 件は exit 3）。

## 手順

1. **定義を書く** — 見本を写して値を変える。色には `usage`（役と、どの地の上で使うか）を書く。
   **値が同じでも役が違えば名前を分ける**（文字と線の `accent` と、塗りの `accent-fill`。後で片方だけ変える時に部品を探し直さない）。
2. **組を書く** — usage に「bg と surface の上で 4.5:1 以上」と書いたら、同じことを `contrast` に組で書く。
   文字は 4.5、24px 以上の字と部品の線は 3（WCAG 2.2 の 1.4.3・1.4.11）。
   ```bash
   python3 skills/design-tokens/scripts/contrast.py --tokens design/tokens.json
   ```
3. **作る** — 型名と置き場の名前は引数で渡す。
   ```bash
   python3 skills/design-tokens/scripts/gen-tokens.py --tokens design/tokens.json --out build/tokens \
     --prefix Shop --css-name shop --android-package com.example.shop
   ```
   生成物は手で直さない。直したいなら tokens.json を変えて作り直す。
4. **部品に生の色を書かせない**
   ```bash
   python3 skills/design-tokens/scripts/raw-color-check.py --tokens design/tokens.json \
     --scan web/src --scan ios/App --allow web/styles/shop-tokens.css --allow ios/App/Design/ShopTokens.swift
   ```
5. **ずれを CI で止める** — 生成コマンドと生成物（ファイルかディレクトリ）を config に書く。
   ```bash
   python3 skills/design-tokens/scripts/codegen-drift-check.py --config codegen.json --patch-out drift.b64
   ```
   - CI の変更検知（paths filter）に**定義だけでなく生成器のパス**も入れる（生成器を直した PR で、その生成物を作る job が回らないと、ずれが次の PR まで隠れる）
   - Mac でしか作れない生成物（Swift）は、Mac の job が `--patch-out` の中身を記録に出し、Mac の無い所では
     `base64 -d < drift.b64 | gunzip | git apply` で当てる。**差分を手で書き写さない**
   - git だけで済ませるなら、作り直してから `git add -N <置き場>` で新しいファイルも差に含め、`git diff --exit-code -- <置き場>`

## 守ること

- 値は直さずに止める。読めない値を黒や 0 にしない（黙って通る検査にしない）
- 組の `min` を下げて通さない。足りないなら色を変える（直した色で `contrast.py` を回し直す）
- 夜の表示は 2 段階目。最初に dark を足すと生成器が exit 3 で止める（§17-3）
- 生成物を許す `--allow` は生成物と正本だけ。部品のファイルを許して通さない

## 証明していないこと

- 描いた後の色（CSS の優先順位で負けた字の色など）は値の計算では見つからない。画面で測るのは `skills/design-render-gate/SKILL.md`
- `tokens.schema.json` は形の説明で、CI は生成器の検査（exit 3）で形を止めている（jsonschema での検証は CI に配線していない）
