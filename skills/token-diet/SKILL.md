---
name: token-diet
description: "品質を落とさずにトークンを減らす入口。毎ターン載る文書と skill 一覧の予算、長い session と compact、重い出力の逃がし先を測って直す。トリガー語彙: トークン削減, token diet, context 予算, CLAUDE.md が重い, context 肥大, session 長, compact"
---

# token-diet（品質を保ってトークンを減らす）

> 2026-12-01 新設。旧 `context-bloat-tracker` と `session-length-compact-audit` をここへ畳んだ（skill の候補を 1 本減らす）。
> 削る順番は「**毎ターン載る物 → 1 回で大きい物 → 長く続く物**」。品質を守る線は「**検査（exit code）は減らさない・読む量だけ減らす**」。

## まず測る（自己申告で「軽くなった」と書かない）

| 何を | コマンド | 何が分かるか |
|---|---|---|
| 毎ターン載る文書と、skill・agent の一覧 | `python3 scripts/context-budget.py measure --root . --plugin-dir <plugin>...` | CLAUDE.md と `@` の読み込み・paths の無い rules をトークンの近似で。CLAUDE.md の重い節の順位も出す |
| 予算を超えたら止める（CI） | `context-budget.py check --budget .claude/context-budget.json --base-ref origin/main` | 超えたら exit 1。予算を上げる時は `raise_reason` に人の判断を書く（無ければ exit 1） |
| session の肥大 | `python3 scripts/agentlog.py context-bloat` | session 別のメッセージ数と近似の字数（msgs ≥ 200 か 40 万字で BLOAT） |
| session の長さと compact の回数 | `python3 scripts/agentlog.py session-hygiene` | 長すぎる session・compact の多発 |
| 常駐の文書を書き換えた回数（キャッシュを壊す） | `python3 scripts/harness-lint.py cache-churn` | 先頭の常駐文書を直すたびに prompt cache が作り直しになる |
| 1 本ずつの skill の大きさ | `python3 scripts/harness-lint.py skill-size` | description が 200 字を超える物・本文が 5000 字を超える物 |
| Claude Code の内訳 | `/usage`（skill・subagent・plugin・MCP ごとの割合と、直す提案）・`/context` | 実際の配分。提案の行は `f` で直せる物がある |

transcript や対象が無い時は「観測継続」（exit 0）。**0 件・0 トークンと書かない。**

## 直す順番（効く順・品質を落とさない物だけ）

1. **CLAUDE.md を薄くする**（毎ターン・全サブエージェントに載る）
   - 特定の作業だけの手順（リリース・ストア・面ごとの決まり）は `paths:` 付きの `.claude/rules/*.md` か skill へ移す。
     触った時だけ載る。`context-budget.py` の「重い節」の上から移す
   - 「絶対に守ること」と止まる規則は残す（品質の線）。移すのは手順と経緯と表
   - 経緯（「なぜ」の長い説明・日付の列）は ADR や docs に置き、CLAUDE.md には 1 行とリンクだけ
   - 「短く答えて」「トークンを節約して」を CLAUDE.md に書かない（調べ物や検証を省くようになる）
2. **skill の description を短くする**（全 skill が毎セッション一覧に並ぶ）。いつ使うかの 1 文と少しの語彙。手順は本文へ
3. **重い出力を本筋の文脈に入れない**
   - ログ・テストの出力・大きな検索は `log-reader` / `explorer`（haiku）に読ませ、場所と件数だけ受け取る
   - テスト・ビルドの長い出力は hook `pre-bash-trim-output`（kit 同梱・既定は切）で絞る。consumer の `.claude/token-diet.json` に
     `{"trim_output": {"commands": ["npm test", "pytest"], "tail": 80, "max_fail_lines": 40}}` を置くと、登録したコマンドだけ
     「失敗らしい行（行番号つき）+ 末尾 + 全文の在処」に書き換える。終了コードは元のまま。パイプや `&&` のあるコマンドは触らない
   - 手で打つ時も同じ形で絞る: `2>&1 | tail -n 80`、`grep -c`、`--reporter=dot`。全文はファイルに残して必要な所だけ読む
   - 型のある言語は LSP の plugin（公式 marketplace の `typescript-lsp` など）で、grep と複数ファイルの読みを 1 回の定義の照会に置き換える（端末の session だけ・クラウドでは動かない）
4. **モデルと考える量を作業に合わせる**: 調べ役・読み役は haiku、検証は sonnet。簡単な作業は `/effort` を下げる。サブエージェントは「結論だけ要る」時だけ（親が理由を持つ必要がある時は使わない）
5. **手元の LLM に逃がす**: 受入テストが決まっている小さな実装・要約・分類は `ops:local-delegate`（Ollama など・API の枠を使わない）か `codex-spark-delegate`。合否は親が決定論の検査で取る
6. **session を短く保つ**: 別の作業は新しい session（`/clear`）。続ける時は `/compact <残す物>`。キャッシュの寿命を越える長い休みの後の 1 回目は満額

## やらないこと（品質の線）

- 検査・試験・self-test を減らして軽くする（読む量を減らすのはよいが、走らせる検査は減らさない）
- 出力を切り詰めて失敗の行を見えなくする（切る時は失敗の行を grep で残し、全文の在処を書く）
- 予算を黙って上げる（`raise_reason` に人の判断を書く）

## 決定論の確かめ

```
python3 scripts/context-budget.py --self-test      # 21 件（@ の読み込み・paths の rules・予算の超過・上げ方・測れない時）
python3 scripts/agentlog.py context-bloat --self-test
python3 scripts/agentlog.py session-hygiene --self-test
bash core/hooks/pre-bash-trim-output.sh --self-test         # 16 件（書き換える・触らない・失敗の行が残る・終了コードと全文）
```

閾値（`agentlog.py` の `BLOAT_MSG_THRESHOLD=200` / `BLOAT_CHAR_THRESHOLD=400,000`）は緩める方向へ動かさない。

## 参照

- 実装: `scripts/context-budget.py`・`scripts/agentlog.py`（`context-bloat` / `session-hygiene`）・`scripts/harness-lint.py`（`resident-slim` / `cache-churn` / `skill-size`）
- 運用: `docs/harness/practices.md`（New task = new session・compact の hint）・`docs/harness/incidents.md`（空≠ゼロ件）
- 一次資料: Claude Code の文書「Manage costs effectively」（code.claude.com/docs/en/costs）
