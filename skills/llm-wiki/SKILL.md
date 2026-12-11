---
name: llm-wiki
description: "エージェントが書いて育てる wiki（1 エンティティ＝製品・顧客案件・システム・方針などにつき 1 ページ・新しい情報で古いページを書き直す）の作り方と、索引・frontmatter・リンク・原典・鮮度・大きさ・重複 title を決定論で検査する wiki-check。時系列の記録や個別メモの上に置く「今どうなっているか」の地図。トリガー語彙: llm-wiki, LLM wiki, エンティティ wiki, 1 エンティティ 1 ページ, wiki 鮮度, wiki 点検, wiki-check, 今の状態の地図, gap-fill"
allowed-tools: Bash, Read, Write, Edit, Glob, Grep
---

# llm-wiki — エージェントが育てる「今の状態」の地図

> 実装: `skills/llm-wiki/scripts/wiki-check.py`（形・鮮度・大きさの決定論検査）
>
> ナレッジ（時系列の記録・個別メモ・会話の原文）は**原典**。wiki はその上に置く**地図**で、
> 1 エンティティにつき 1 ページ、「今どうなっているか」だけを書く。新しい情報が来たらページを書き直す（積み増さない）。

## なぜ（出典）

- 記憶は「原文 → メモ → wiki などの表現 → 毎回注入する文脈」の階層。注入する層は小さく索引にする
  （Claude Code の自動メモリは MEMORY.md の先頭 200 行か 25KB しか読まない）— Anthropic "The components of agent memory"
  （https://www.anthropic.com/research/components-of-agent-memory）
- 同じ出典の実測: 画面や環境で見える情報まで書いたモデルは 413 ファイル 978K 字で成果 1、戦略と検証済みの規則だけを書いたモデルは
  10 ファイル 43K 字で成果 4。共有の表に複数が書くと 57 件中 41 件しか残らず、ページを分けたら 57/57。
  wiki が原典より大きくなるのは失敗（原典 115KB に対し 1.77 倍）。誤った地図や早すぎる「完了」は、原典と突き合わせて直すと抜けられた。
  「失敗だけ記録」のような固定の規則は強いモデルの成績を下げる
- 元の記憶を変えずに新しい版を作り、人が確認してから採用か破棄を選ぶ — Claude Managed Agents の Dreams
  （https://platform.claude.com/docs/en/managed-agents/dreams）

## いつ使う / 使わない

- ✅ 複数の文書をまたいで**合成・判断・計算**が要る問いが多いとき（「この製品の今の状態は」「この方針は誰がいつ決めたか」）
- ✅ 同じエンティティについての記録が時系列に散らばり、読むたびに最新を組み立て直しているとき
- ❌ 1 文書を文字検索すれば足りる問い（→ 検索で十分。wiki は検索と併用し、置き換えない）
- ❌ 画面・環境・コマンドで見える情報（ファイル一覧・現在の設定値など）の写し（→ 書かない。その場で見る）
- ❌ 時系列の記録そのもの（→ 原典側に置く。wiki は経緯を 1 行で持ち、詳細は原典へリンクする）

## ページの形

```markdown
---
title: <エンティティ名>
kind: product|client|system|policy|person-role|topic   # 任意の語でもよいが空は不可
owner: wiki-writer:<slug>                               # このページの唯一の書き手の役割名
last_verified: YYYY-MM-DD
sources:
  - <原典のパスか URL（1 件以上必須）>
---
## 要約            3 行
## 今の状態        日付つき。last_verified の日の確認記録（差分か「変化なし」の根拠）をここに 1 行
## 決まりごと      誰がいつ決めたか
## 経緯            短く。詳細は原典へのリンク
## 未解決
## 関連ページ      [[slug]]
```

- 原典の重要な語や数値は**要約せず引用**する（要約を経るたび意味が変わる）
- ファイル名が slug（`wiki/<slug>.md`・下位ディレクトリなら `sub/<slug>`）。リンクは `[[slug]]` か相対の `.md` リンク
- 索引 `index.md`（無ければ `README.md`）に全ページを 1 行ずつ並べる。索引は小さく保つ（毎回読まれる層）

## 作る手順

1. **ページ一覧を先に決める**（エンティティの一覧 = slug の一覧）。索引を先に書く
2. **ページごとに書き手を 1 人**決め、`owner` に書く。並行で書かせるなら、各書き手に担当ページ以外を書かせない
   （共有ページに複数が書くと上書きで消える）
3. 各ページは原典を読んで書く。`sources` に読んだ原典を全部書く（書けないことは書かない）
4. 書き終えたら**別パスで gap-fill**: 存在しないページへのリンク（→ ページを足すか、リンクを外す）と、
   同じ文書を指す別ページ（→ 1 ページに統合し、片方は消して索引を直す）を直す
5. `wiki-check` を回して exit 0 にする

## 育て方

- 新しい情報が来たら、そのページの「今の状態」を**書き換える**。古い状態は「経緯」へ 1 行で落とす
- ログを積み増さない（積み増すと wiki が原典より大きくなる＝複写になる）
- 大きく書き換えるときは、元の wiki を残したまま**wiki-dir の外**（例 `wiki.next/`）に丸ごと複製して新しい版を書き、
  `wiki-check --wiki-dir wiki.next` を通してから人が確認して差し替える（wiki-dir の中に版を置くと重複 title・索引漏れで落ちる）

## 新しいまま保つ仕組み（4 つの段）

日付で古さを測るだけだと、原典が昨日変わっても 30 日は黙る。だから**原典の変化**で測り、直す人を毎日の段取りに組み込む。

1. **入口**: 常駐の文書（CLAUDE.md など）から索引へ 1 行で案内する。読まれない地図は直されない
2. **毎日の直し**: 朝の段取り（standup など）で `--source-drift-days 7` を回し、「直す順」の上から最大 3 ページを原典で読み直して書き直す。
   16 ページなら 1 週間で一回りする
3. **作業の終わり**: 作業がページのテーマを変えたら、同じ commit でそのページの「今の状態」を直す（wrapup など）
4. **機械の見張り**: PR の CI は形と原典の実在だけを見る（`--max-age-days` を大きくして、関係ない PR を古さで止めない）。
   毎日の定期実行は鮮度と原典の変化まで見て、猶予を超えたら赤にする。CI は `fetch-depth: 0` で履歴を全部取る
   （浅い clone だと原典の日付が取れず、全部不明なら exit 2）

## 点検（週 1 回）

1. `wiki-check` を回す
2. 鮮度切れのページは**原典を読み直し**、「今の状態」を直してから `last_verified` を更新する
3. **日付だけ進めない**: 本文に `last_verified` と同じ日付で、原典と突き合わせた差分か「変化なし」の根拠を 1 行書く
   （例: `- 2026-01-18 確認: 原典 notes/a.md の §2 と突き合わせ・変化なし`）。検査が見るのは**見出しでない 1 行に同じ日付と
   「確認」「突き合わせ」「突合」「照合」「変化なし」「差分」（英語は verified / checked / no change / diff）のどれかがあるか**だけ。
   日付だけの行・日付つき見出し・状態の日付だけでは落ちる。行の中身が本当かは機械には見えないので、原典の場所を書く
4. 比の警告が出たら、複写になっている節を原典へのリンクに置き換える

## 決定論 --check（コマンドと exit の意味）

```bash
python3 skills/llm-wiki/scripts/wiki-check.py --wiki-dir wiki --source-dirs notes,logs \
  [--source-root .] [--max-age-days 30] [--max-page-bytes 8000] [--max-ratio 1.0] [--warn-ratio 0.5] \
  [--today YYYY-MM-DD] [--source-drift-days N] [--root DIR] [--json]
```

| 検査 | 落ちる条件 |
|---|---|
| index | 索引に無いページ（索引漏れ）/ 索引にあるが実体が無い / 索引ファイルが無い。index.md があれば README.md と下位の index.md・README.md はページにしない（下位索引のリンク切れは見る） |
| frontmatter | title・owner・last_verified（YYYY-MM-DD）・sources 1 件以上のどれかが無い / kind が空 |
| links | `[[slug]]` か相対 `.md`（`[x](<名前に空白.md>)` も）のリンク切れ（曖昧な slug も）/ どこからも参照されない孤児。索引からだけ参照されるページは「弱い」として警告と件数。ページ以外の埋め込み `![[x.png]]` は件数だけ出して見ない |
| sources | ローカルパスが `--source-root`（既定は対象ルート）から実在するファイルでない（`path:12` `path#節` は可・空 `<>` やディレクトリ `.` は不可）/ URL の形が不正（URL は形だけ見る） |
| freshness | last_verified が `--max-age-days` 超 / 未来日付 / 本文に検証の根拠の行（点検 3）が無い |
| size | 1 ページが `--max-page-bytes` 超 / wiki 合計（wiki-dir 内の全ファイル。`.md` 以外も `.` で始まるディレクトリも）÷ `--source-dirs` 合計が `--max-ratio` 超（`--warn-ratio` 超は警告） |
| dup-title | 同じ title（大文字小文字・前後の空白・行末の `# コメント` は無視）が 2 ページ以上 |
| drift（`--source-drift-days N` の時だけ） | ローカルの原典の最後の commit 日（git log の `%cs`）が last_verified より後で、変わってから N 日を超えた（N 日以内は警告）。出力の「直す順」は原典が最初に変わった日の古い順。git の管理外・浅い clone の境界で見つかった日付は「不明」と数え、原典が全部不明なら exit 2 |

- 出力は分母つき（「3 ページ中 索引漏れ 1 件」「sources 4 件中 実在しない 1 件」など）。日付が読めないページは「日付不明」で、0 と混ぜない
- `--source-dirs` 未指定なら比は「不明」と出し、違反にしない。wiki ディレクトリが原典側の中にあっても原典の合計からは除く
- 対象ルートは `--root` > 環境変数 `PH_TARGET_ROOT` > `git rev-parse --show-toplevel` > cwd。相対パスはこのルートから読む
- コードブロック（インデントしたもの・閉じていないものは文末まで）と `インラインコード` の中のリンクは数えない
- ページは `.md`（大文字の `.MD` も）。UTF-8 で読み、先頭の BOM は外す。symlink のディレクトリは走査せず警告と件数で出す
- **exit 0** = 合格（警告は落とさない）/ **1** = 違反あり / **2** = 使い方・入力の誤り（wiki-dir や source-dirs が無い・日付や引数の形・
  読めないページ＝壊れた symlink・FIFO・UTF-8 でない）、またはページ 0 件・source-dirs の走査 0 件（走査 0 件を合格にしない）。`--json` なら誤りも `{error, exit}` で返す

## self-test

```bash
python3 skills/llm-wiki/scripts/wiki-check.py --self-test
```

tempfile に fixture を作り、終われば消す（hermetic）。合格する wiki・各検査の違反・警告だけのケース・exit 2 の入力誤り・
`PH_TARGET_ROOT` からのルート解決に加え、この SKILL.md の「育て方」「点検」の手順どおりに直せば通るケース
（日付だけ進めると落ち、根拠の行を書いて更新すると通る / 複写を原典へのリンクに置き換えると比が通る /
新しい版を wiki-dir の外に置くと新旧とも通る / 原典が変わったら猶予内は警告・超えたら違反で、原典を読み直して確認の行つきで
last_verified を進めると通る / 浅い clone で日付が取れなければ exit 2）と、`[` が連続する本文で止まらないことを確かめる。

## 参照

- Anthropic "The components of agent memory" — https://www.anthropic.com/research/components-of-agent-memory
- Claude Managed Agents: Dreams — https://platform.claude.com/docs/en/managed-agents/dreams
- 隣の skill: `memory-distill`（自動メモリの索引と実体の突合）・`knowledge-index-guard`（ナレッジ索引の整合）
