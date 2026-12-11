---
name: memory-dream
description: "エージェントの記憶ストア（索引 MEMORY.md と話題ファイル *.md）を、元を壊さずに整理する dreaming の手順と検査。注入層の予算・索引の質・孤児・リンク切れ・鮮度・揮発する状態の記述を測り、複製の上で整理し、消えた事実の候補を差分で出してから置き換える。トリガー語彙: dreaming, ドリーミング, 記憶の整理, メモリ整理, memory dream, 記憶ストア, MEMORY.md 予算, 記憶の棚卸し, 古い記憶, 誤った記憶"
allowed-tools: Bash, Read, Write, Edit, Glob, Grep
---

# memory-dream — 記憶ストアを元を壊さずに整理する

> 実装: `skills/memory-dream/scripts/memory-dream.py`（audit / stage / diff / apply）
> 索引と実体の突合だけなら `skills/memory-distill/SKILL.md` が軽い。こちらは整理（書き直し）まで含む 1 回の手順。

## 目的

記憶ストアは書き足すほど傷む。毎回読み込む索引が上限を超えて末尾が黙って落ちる、索引の行が本文になる、
どこからも辿れないファイルとリンク切れが溜まる、「〜待ち」「マージ中」が日付を過ぎても現在形で残る。
これを定期的に、**元を変えずに複製の上で**直し、消えた事実を確認してから置き換える。

なぜこの形か（出典は末尾の参照）:

- 記憶は「会話の記録 → メモ → wiki などの表現 → 毎回注入する文脈」の階層。注入層は小さい索引にする
  （Claude Code の auto memory は MEMORY.md の先頭 200 行か 25KB しか読まない）
- 画面や環境で見える情報は書かない。見える情報を書き溜めた例は 413 ファイル 978K 字で成果 1、
  戦略と検証済みの規則だけを書いた例は 10 ファイル 43K 字で成果 4
- 1 エンティティ 1 ページ 1 書き手。共有の表に複数が書くと 57 件中 41 件しか残らず、ページを分けると 57/57
- 誤った記憶（間違った地図・早すぎる DONE）は、オフラインで原典と突き合わせて直す（dreaming）と抜けられた
- 整理結果は元を変えずに別の場所へ作り、人が確認してから採用か破棄を選ぶ（Managed Agents の Dreams と同じ形）
- 「失敗だけ記録」のような固定の規則は強いモデルの成績を下げる。何を書くかはモデルに選ばせ、道具は壊れ方だけを測る

## いつ使う / 使わない

- ✅ 週 1 回の定期整理（既定）。揮発する話題（状態・待ち・期日）から先に
- ✅ audit で予算 70% 超・リンク切れ・再確認候補が出たとき
- ✅ 記憶どおりに動いたら現実と違っていた（誤った記憶の疑い）とき
- ❌ 記憶の中身を毎回の作業中に書き足すだけのとき（それは通常の記憶の更新）
- ❌ 原典（コード・設定・PR・会話の記録）を書き換えたいとき — 記憶は原典の写しではない
- ❌ 確かめる手段の無い記述を「消すため」の口実（確かめられないものは消さずに印をつける）

## 実行手順（dreaming の 1 回）

### 1. audit — 今の傷み方を測る

```bash
python3 skills/memory-dream/scripts/memory-dream.py audit --memory-dir <DIR>
```

①注入層の予算（索引の行数/200・バイト/25600。70% 超で警告・90% 超で違反。`--warn` / `--fail` で変更）
②200 字超の索引行とリンクの無い本文行の割合 ③孤児（`[[slug]]`・`(file.md)` のどちらでも参照されない話題）
④リンク切れ ⑤4KB 超のファイル ⑥鮮度（「最終確認: YYYY-MM-DD」か frontmatter の `metadata.modified` が 30 日超・無ければ不明）
⑦揮発する記述（「デプロイ中」のような漢字・カタカナ＋「中」、「待ち」「予定」「pending」「in progress」など＋日付が 7 日超前の行＝live で再確認する候補。
「途中」「最中」などは除く。「最終確認: 日付」は印の部分だけを除き、同じ行の残りは見る）。
年の無い MM/DD は今年と読む（今年で未来なら予定なので候補にしない）。前に「進捗・残り・うち・合計・計・全」、
後ろに「件・本・個・人・回・割・完了」などの数え方が付く M/N は分数として日付にしない。
`[[slug]]`・`[[slug.md]]` は frontmatter の `name` か basename で解く。`(<空白 入り.md>)`・`%20` も解き、
ストアの外（`../x.md`）は実在すれば「外へのリンク」と別に数える。コードの中の `[[ ]]` は数えない。`metadata:` 下の `type` も読む。
UTF-8 で読めないファイルは「不明」として件数を出す。

### 2. stage — 複製する（元は apply まで変えない）

```bash
python3 skills/memory-dream/scripts/memory-dream.py stage --memory-dir <DIR> --out <STAGING>
```

`<STAGING>` はストアの外。既に在って空でなければ止まる（前の整理を上書きしない）。

### 3. 整理する（`<STAGING>` の上だけで）

- 索引の本文行を話題ファイルへ移し、索引は 1 行 1 リンクにする（1 話題 1 ファイル・1 ファイル 1 書き手）
- 並行で整理するなら**話題ごとに担当を分ける**（同じファイルを 2 体で書かない）
- 重複するファイルは 1 つに統合し、参照元のリンクを張り替える
- 揮発する記述は live（git・PR の状態・原典）か会話の記録と突き合わせ、今の状態へ書き直して「最終確認: 日付」を付ける
- 確かめられないものは消さず「（YYYY-MM-DD 時点・未再確認）」と残す（audit は候補と分けて数える）
- 見ればわかる情報（リポのコード・設定・PR の状態そのもの）は書かず、参照先（パス・番号・URL）だけを書く
- 何を残すかを規則で縛りすぎない。迷ったら「次の自分が環境を見ても得られない判断と根拠か」で選ぶ

### 4. diff — 消えた事実を確かめる

```bash
python3 skills/memory-dream/scripts/memory-dream.py diff --memory-dir <DIR> --staging <STAGING>
```

追加・削除・変更のファイル数とバイト変化に加え、次を「消えた事実の候補」として出す。

- **トークン**: 元にあって整理後のどこにも無いもの（URL・`#番号`（桁数を問わない）・3 桁以上の数字・YYYY-MM-DD / MM-DD / MM/DD の日付・
  パス風の文字列・英数字の ID）。両側を同じ切り方で取り出し完全一致で比べる（`#12` が `#123` の中に在っても残った扱いにしない）
- **ファイル**: 整理後に無いファイル（拡張子を問わない）で、中身の行が整理後に行として無いもの（空白と箇条書きの印は問わない）
- 元の事実トークンが 0 件なら「❓ 不明」と出し、変更したファイルも行で比べる（✅ にはしない）
- 鮮度の印（「最終確認: 日付」と frontmatter の `modified:`）の日付は数えない（整理で進むのは正常）。

- 候補の一覧は**反証役（整理した本人でない別のエージェントか人）**に渡し、「消してよい / 戻す」を 1 件ずつ決めさせる
- 戻すものは `<STAGING>` へ書き戻して diff を回し直す
- 整理後のバイトが元より大きく増えたら整理の失敗を疑う（索引が wiki 化している・写しを書いている）

### 5. apply — 置き換える

```bash
python3 skills/memory-dream/scripts/memory-dream.py apply --memory-dir <DIR> --staging <STAGING> \
  [--backup <BDIR>] [--accept-lost]
```

消えた事実の候補が 0 件か `--accept-lost` のときだけ、元を `--backup`（無ければ一時ディレクトリ）へ写して検算し、
新しい中身をストアの隣に組み立てて検算してから、ディレクトリの rename で差し替える（途中で失敗しても元は空にならない。
失敗は exit 2 で元を戻す）。バックアップの場所は成功でも失敗でも出力に出る。置き換えたら 1 の audit を回し直す。

並行の書き込みについて（どこまで守れるか）:
- stage の時点の目録と今の元を比べ、stage 後に変わった・足されたファイルが整理後に同じ内容で無ければ `--accept-lost` でも exit 1
- バックアップを取ってから差し替えるまでの間に元へ書き込みがあれば、差し替え前の中身を消さずに残し、場所を出して exit 1
- 差し替えた後に古いパスへ開いたままのファイルに書く書き手は防げない。**apply の間は記憶へ書くセッションを止める**

## 決定論 --check（コマンドと exit の意味）

```bash
python3 skills/memory-dream/scripts/memory-dream.py audit --memory-dir <DIR> [--json]
python3 skills/memory-dream/scripts/memory-dream.py apply --memory-dir <DIR> --staging <STAGING>
```

- **exit 0** = 合格（audit は警告だけを含んでもよい・apply は置き換えた か 差分なし）
- **exit 1** = 違反あり（audit: 予算が `--fail` 超・リンク切れ ／ apply: 消えた事実の候補あり・stage 後の元の変更が整理後に無い・
  トークン 0 件で元の行が欠けた・バックアップ後に元へ書き込みがあった・置き換え後の検算不一致）
- **exit 2** = 使い方・入力の誤り（ストアが無い・MEMORY.md が無いか索引の本文 0 行で話題 0 件＝「対象なし」・`--out` が空でない・
  整理後に MEMORY.md が無い・stage で作っていない整理後・symlink や FIFO などの特殊ファイル・`--today` が読めない・
  置き換えの失敗）。走査 0 件を合格にしない
- 出力は分母つき（「リンク N 本中 M 本」「元の事実トークン N 件中 M 件」）。日付の無い鮮度は「不明」で 0 と混ぜない
- `--json` で機械可読。`--today YYYY-MM-DD` で今日を固定できる
- `--memory-dir` の相対パスは `--root` > 環境変数 `PH_TARGET_ROOT` > `git rev-parse --show-toplevel` > cwd から解く。
  省くと Claude Code の auto memory の置き場所を推定し、推定したことを stderr に出す

## self-test

```bash
python3 skills/memory-dream/scripts/memory-dream.py --self-test
```

hermetic（tempfile に記憶ストアの fixture を作り、終われば消す）。次を確かめる。

- block 側: リンク切れ・予算 95% で exit 1、消えた事実の候補（短い `#7`・長いトークンに含まれるだけの `#12` / `808`・
  文だけが消えたファイル・.md でないファイル）があれば apply が exit 1 で元を変えない、stage 後や差し替え直前の書き込みは消さない
- pass 側: リンク切れを直すと警告だけで exit 0、差分なしの apply は置き換えない、コードの中の `[[ ]]`・正当なリンクの形は誤報にしない
- 代替手順で通るケース: 索引の行を話題ファイルへ移すと予算内で合格／消えた事実や文を整理後へ戻すと apply が通り、
  元はバックアップと一致／`--accept-lost` で一時ディレクトリへ退避して置き換え／置き換えの途中失敗の後に同じ整理後で通る
- 入力の誤り: ストアが無い・MEMORY.md が無い・空の索引・symlink・FIFO・`--today` 不正・`--warn` > `--fail`・空でない `--out` は exit 2
- 通し: audit → stage → 整理 → diff → apply → audit を 1 回まわして合格になる

## 参照

- Anthropic, "The components of agent memory" — https://www.anthropic.com/research/components-of-agent-memory
- Claude Managed Agents, Dreams — https://platform.claude.com/docs/en/managed-agents/dreams
- Anthropic, "How we built our multi-agent research system"（並行の担当分け・成果はファイルに置き参照だけ返す）
  — https://www.anthropic.com/engineering/multi-agent-research-system
- Addy Osmani, "The Orchestration Tax is You"（人の確認は直列のボトルネック。機械で証明できる部分は機械に）
  — https://addyosmani.com/blog/orchestration-tax/
