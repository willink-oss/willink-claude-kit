---
name: model-council
description: "戦略・設計・事業判断のテーマを、系統の違うモデル群（Codex・Grok・Antigravity などの CLI と手元の Ollama）にラウンド制で協議させ（初期見解 → 相互参照 → 統合）、合意点・相違点・未決点を台帳にする。競技（勝敗）ではなく協議。送る前に秘匿ゲートを通し、顧客名や秘匿の型が当たったブリーフは外部のモデルへ送らない。トリガー語彙: 協議, モデル協議, マルチモデル協議, 相互レビュー, 複数 AI, model council, カウンシル, セカンドオピニオン, 異種モデル"
allowed-tools: Bash, Read, Write, Glob, Grep
---

# model-council — 異種モデル協議

> 実装: `skills/model-council/scripts/council-run.py`（1 ラウンドを lane 群へ投げて集める）・`scripts/council-ledger-check.py`（台帳の形の検査）
> lane の設定例: `lanes.example.json`（手元に写して `--lanes` で渡す）
>
> 協議の目的は**視点を出し合い、合意と相違を明文化する**こと。判定と採択は人（と親セッション）が行う。
> モデルの多数決を結論にしない（多数決は真実ではない・自己申告を採点に使わない）。

## いつ使う / 使わない

- ✅ 事業判断・戦略・設計のように、正解が一意でなく、視点の多様性が価値になるテーマ
- ✅ 単一モデルの結論に収束の偏りが心配なとき
- ✅ 一次調査（live で測った事実）が揃っていて、その解釈を深めたいとき
- ❌ 事実の確認（協議しても事実は多数決で決まらない → 実測する）
- ❌ 決定論のゲートで合否を判定できるタスク（→ そのゲートを回す）
- ❌ 秘密・顧客データそのもの・承認が要る操作の実行（協議は判断材料を作るだけ）

## データの扱い（方針 a・上書きの口は無い）

`council-run.py` は送る前に、ブリーフ（Round 2 はダイジェストと設問を足した全文）を秘匿ゲート
（秘匿の検査器 secrecy-check.py の型と、環境変数 `SECRECY_CORPUS` の固有名）で検査する。
検査器は `--secrecy-module <path>` か環境変数 `COUNCIL_SECRECY_MODULE` で渡す（正本の中では自動で見つける）。
**検査器を渡さない環境（この skill だけを入れた環境など）では、外部の lane は常に止まる**（手元の lane だけで回る）。

- 1 件でも当たれば、**外部の lane（`external: true`）は実行しない**。`blocked` として種別と件数だけを記録する（当たった文字列は出さない）
- 手元（loopback）の Ollama lane は走る（データが端末の外に出ない）
- **代替手順**: ブリーフを伏せ字（「顧客 A」「¥[金額]」など）に書き換えて回し直す → 外部の lane も走る
- `SECRECY_CORPUS` が未設定なら、固有名の検査は ❓（未計測）と明記し、型の検査が clean のときだけ外部へ送る
- 検査器そのものが見つからなければ、外部の lane は全部止める（fail-closed）
- `external` は lane ごとに必ず書く（書き忘れを手元と読むと、顧客名入りのブリーフが外へ出る）

## 利用枠と予算（使うかを runner が判断する）

各 lane の利用上限と予算を見て、呼ぶかどうかを runner が判断する（呼んでも落ちる lane に時間とトークンを使わない）。

- 利用枠の上限で落ちた lane は、告知の時刻（`try again at …` / `try again in …` / `resets … at …`）まで呼ばない。読めない告知は 60 分待つ
- lane の設定に `"budget": {"max_runs_per_day": N}` を書くと、1 日 N 回を超えた lane は呼ばない
- どちらも `skipped` として理由と時刻つきで run.json に残す（台帳でも「失敗:」に理由つきで書く・黙って 1 体減らさない）
- 時刻が過ぎれば自動でまた呼ぶ。成功すれば待ちを解く
- 状態は端末ごと（`--state` か環境変数 `COUNCIL_STATE`、既定 `~/.local/state/model-council/state.json`）。`--probe` は待ちの lane を ⏸ と時刻で出す
- ログインが切れた lane（認証の失敗）は時刻が無いので待ちにしない。ログインし直してから回し直す

## 手順

### 0. lane の可否を実測する（文書で判断しない）

```bash
python3 skills/model-council/scripts/council-run.py --lanes <lanes.json> --probe
```

CLI は PATH の有無、Ollama は endpoint と model の有無を測る。認証と利用枠は実行するまで測れないので ❓ と書く。
使えそうな lane が `--min-ok`（既定 2）未満なら exit 1。

### 1. ブリーフを作る（協議の質はブリーフで決まる）

1 ファイルで完結する Markdown。手元のモデルの実効コンテキストを考えて 6〜8KB に収める。

- 背景（体制・資本・リーチなどの実数）
- 検討対象（現行案の骨子）
- **live で確かめた確定事実**（出典つき。未検証の推測を混ぜない）
- 既知の欠落・批判
- 設問 Q1..Qn（「弱点の指摘 → 再設計 → 制約の下での具体案 → 検証計画 → 推奨」の順が効く）
- 制約: 文字数と「**与えた材料と一般知識だけで答える・不確かなものは『要確認』と書く・事実を作らない**」

### 2. Round 1 — 独立の初期見解

```bash
python3 skills/model-council/scripts/council-run.py --lanes <lanes.json> --brief brief.md --out out/r1
```

- 各 lane の回答は `out/r1/<lane>.md`、失敗と遮断の理由は `out/r1/run.json`
- 手元の Ollama lane は 1 本ずつ流す（GPU の並列推論は品質が黙って落ちる・runner がロックで直列にする）
- Claude（親セッション）も 1 参加者として独立に見解を書く（他の回答を読む前に）

### 3. Round 2 — 相互参照

Round 1 の見解を、発言者名つきのダイジェスト（1 見解 3〜5 行）にまとめて再投入する。

```bash
python3 skills/model-council/scripts/council-run.py --lanes <lanes.json> --brief brief.md \
  --round 2 --digest digest.md --out out/r2
```

runner が「①自説の更新 ②最も支持する他者の提案と理由 ③明確に反対する点と根拠 ④全員に残る未決点」を足す。
収束が目的ではない。**相違が残ればそれ自体が成果**（判断する人の材料）。

### 4. 統合 — 協議台帳

親が全ラウンドを読み、次の形の台帳を書く。

```markdown
参加者: 5 体中 4 体成功（codex, agy, gemma4, claude）
失敗: grok（capacity: usage limit — try again at 15:00）
統合者: claude（親セッション）— 参加者 claude と同系統。統合の偏りに注意して読む

## 合意点
| 結論 | 独立に到達した参加者 |
## 相違点
| 論点 | 立場 | 根拠 |
## 未決点
| 事項 | 実測タスク |
## 採用した事実
- <事実> — 出典: <URL か path:line>
```

- 合意点は、独立に到達した参加者が 2 人以上のものだけ（1 人だけなら相違点へ）
- **採用前の裏取り**: モデルの発言にある事実（数値・法令・規約）を採るときは、一次情報（URL か path:line）まで親が遡る。遡れないものは未決点（実測タスク）へ移す
- 統合者が参加者と同系統なら、その旨を必ず書く

### 5. 台帳を検査する

```bash
python3 scripts/council-ledger-check.py ledger.md --run out/r1/run.json --run out/r2/run.json
```

分母と失敗の理由・3 つの表・合意点の発言者（2 人以上・成功した参加者のみ）・統合者の系統・事実の出典を見る。
`--run` を渡すと、runner の記録と台帳の申告のずれ（記録で失敗した lane を成功に数える など）も落とす。

### 6. 成果物

台帳と各参加者の原文をリポに残す（原文はサブディレクトリ）。参加者数・成功数・失敗した lane と理由を必ず残す
（**静かなゼロを作らない**: 「N 体中 M 体成功・失敗の理由」を明記する）。

## 既知の癖（モデル別）

- 回答が `message.reasoning` 側に入る個体がある（content が空）→ runner が reasoning を回答として救う
- 思考で全トークンを使い切って content が空になる個体がある（`finish_reason=length`）→ runner が `/api/generate` を `think:false` で再試行する
- 本文の中の `<think>…</think>` は runner が外す
- 出力が短く表層的になりがちな小さいモデルは、読むときの重みを下げる
- CLI は stdout だけを回答として採る（stderr にはセッションログが出る）
- 外部の CLI は利用枠の上限で一時的に使えなくなる → `failed` に理由（capacity など）として残る。黙って抜けない
- 手元のモデルの日本語は崩れることがある。骨子だけ拾い、文章として転載しない

## コスト

- 手元の lane: API のトークンは 0（GPU の時間だけ・1 モデル 3〜7 分が目安）
- 外部の CLI の lane: それぞれの事業者の利用枠を使う
- Claude: ブリーフ・ダイジェスト・統合だけ（協議の生成コストを Claude に載せない）
