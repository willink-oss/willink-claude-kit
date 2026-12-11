---
name: freshness-sweep
description: "リポジトリの中の古い・不要・誤った情報（途中メモ、引き継ぎ、完了済みの計画、退役した道具や古いモデル名を前提にした記述、長く更新されない状態文書、どこからも参照されない文書）を週 1 回洗い出し、捨てる / 保管 / 直す / 残す（理由と期限つき）に振り分ける。git の履歴が保管庫なので、捨てるのは PR で行い履歴から戻せる。トリガー語彙: 鮮度, 棚卸し, 古い文書, 不要な文書, 文書の掃除, 引き継ぎの片付け, 退役した記述, stale docs, freshness, sweep"
allowed-tools: Bash, Read, Edit, Glob, Grep
---

# freshness-sweep — 古い・不要・誤った文書の定期棚卸し

> 実装: `skills/freshness-sweep/scripts/freshness-sweep.py`
> 台帳のひな形: `skills/freshness-sweep/freshness.example.json`（リポのルートに `.freshness.json` として写す）
>
> 道具は**候補を出すだけ**。捨てる・直すの判断と PR は人（と親セッション）が行う。

## なぜ

- エージェントは文書を信じて動く。古い記述は「間違った地図」になり、毎回の判断を静かに曲げる。
  誤った記憶（間違った地図・早すぎる「完了」）は、原典と突き合わせて直すと抜けられた
  （Anthropic "The components of agent memory"）
- 画面や環境を見れば分かる情報まで書き溜めると、量が増えるだけで成績は上がらない（同記事: 413 ファイル
  978K 字で 1 バッジ、戦略と検証済みの規則だけの 10 ファイル 43K 字で 4 バッジ）。要約の層が原典より
  大きくなるのは失敗の兆候
- 途中メモと引き継ぎは、目的を終えた瞬間から古くなる。人が気づいた時に消すのでは追いつかない
- 元を変えずに新しい案を作り、人が確かめてから採用か破棄を選ぶ（Claude Managed Agents の Dreams と同じ形）。
  ここでは git の履歴が元の保管庫で、削除 PR が「新しい案」にあたる

## いつ使う / 使わない

- ✅ 週 1 回の定期棚卸し（CI の週次 job と、その結果を受けた手作業）
- ✅ 大きな作業が終わった直後（引き継ぎ・途中メモ・計画の片付け）
- ✅ 道具やモデルを退役させた回（`retired_terms` に 1 行足して、前提にした記述を洗い出す）
- ❌ 文書の中身の正しさの判定（道具は名前・日付・語・参照しか見ない → 直すときは原典と live で確かめる）
- ❌ 自動で消す・自動で書き換える（候補には誤報が混ざる。消すのは人が見た PR だけ）

## 検出する 7 種類

| category | 何を見るか | 推奨 | --check |
|---|---|---|---|
| `wip_name` | ファイル名が `wip_name_patterns` に当たる（語の頭から当てる・下の注） | 捨てる / 保管 | ❗ 違反 |
| `retired_term` | `retired_terms` の正規表現が本文に当たる（行番号つき・既定は空） | 直す | ❗ 違反 |
| `keep_expired` | `keep` の `until` を過ぎた（期限切れの keep は盾にならず、元の候補も戻る） | 見直す | ❗ 違反 |
| `unreadable` | 中身を測れない文書（16MB 超・バイナリ・UTF-8 でない・名前が UTF-8 でない） | UTF-8 化 / 分割 / 除外 | ❗ 違反 |
| `stale` | git の最終 commit から `max_age_days` 超 | 直す / 保管 / keep | ⚠ 警告 |
| `stale_state` | 本文の `date_markers`（「最終更新」など）の直後の日付が `state_doc_max_age_days` 超、または基準日より先 | 測り直して直す | ⚠ 警告 |
| `unreferenced` | 他のどのテキストファイルにもファイル名が出てこない（README・CLAUDE・AGENTS・index は除外・台帳そのものは数えない） | リンク / 保管 | ⚠ 警告 |

- `wip_name` はパターンを名前の**語の頭**（先頭・区切り `- _ .` 空白・小文字→大文字・英字と数字の変わり目）から
  `re.match` で当てる。`SessionHandoff`・`handoffs`・`wip2` は当たり、`golden` の `old` は当たらない。`^` は名前の先頭
- 本文の日付は**印の直後の最初の日付**を採る（同じ行の「次回見直し 2026-12-31」は採らない）。`2026年01月10日` も読む
- 中身を測れない文書は検査を飛ばしたまま合格にしない（`unreadable` で exit 1）。参照の分母も本文を読めたファイルだけ
- 浅い clone・未 commit・git の外では最終 commit 日は**不明**（stale にしない・件数は「不明」で出す）
- 「最終更新」などの印があって日付が読めない文書も**不明**に数える（0 と混ぜない）
- 期限内の `keep` に当たる文書は候補から外し、外した件数だけ出す

## 手順（週 1 回）

1. **sweep する** — `python3 skills/freshness-sweep/scripts/freshness-sweep.py --root . --check`
   - 出力の分母（「走査した文書 N 件中 候補 M 件」）と「不明」の件数を先に読む。不明が多ければ、
     まず測れない理由（浅い clone など）を直す
2. **候補を振り分ける**（1 件ずつ、どれか 1 つ）
   - **捨てる** — PR で削除する。履歴に残るので戻せる。中身に残す価値があれば、先に正本の文書へ移す
   - **保管** — `archive/` へ移し、その索引に 1 行（何だったか・なぜ保管したか）を足す
   - **直す** — 原典（コード・設定・一次資料）と live（実際に動かした結果）に突き合わせて書き直す
   - **残す** — `keep` に `reason`（なぜ残すか）と `until`（いつ見直すか・基準日から 730 日以内）を書く
   - `unreadable` は **UTF-8 に直す・分割する**と中身の検査が効く。測らないと決めたものだけ `exclude_globs` へ
3. **誤った情報は消すより直す** — 他の文書が参照している文書を消すと、参照側が宙に浮く。
   `unreferenced` でない文書の誤りは直す（参照されていなければ、捨てるか保管でもよい）
4. **削除 PR は 1 PR 1 種類** — 「引き継ぎの片付け」「退役した道具の記述」のように種類で分け、
   commit に削除の理由（どの候補で、なぜ不要と判断したか）を書く。レビューはまとめて行う
5. **次の sweep で keep の期限切れを見直す** — `keep_expired` は延長（新しい理由と期限）か振り分けの二択

### やってはいけない

- **「最終更新」の日付だけ進めて黙らせない。** 鮮度は正しさではない。日付を進めるのは、中身を原典と
  突き合わせた時だけにし、その根拠（何と突き合わせたか）を commit か本文に残す
- **相手側に実体がある台帳は、日付ではなく実体の集合で突き合わせる**（K-022・2026-11-10）。案件の待ちの一覧・
  課題の台帳・資産の一覧のように、相手側（open issue の番号・稼働中の資産の ID）を実測できるものは、
  `python3 scripts/ledger-audit.py agreement --ledger <台帳> --external <実測した集合> --match mention` を
  同じ回に回す。この sweep の `date_markers`（`last_verified` ほか）は「古いか」しか測らず、日付を進めれば黙る
  （実例: 台帳が実態から外れていたのに、日付の経過を見る検知器 2 本がどちらも緑だった）。手順は `skills/ledger-agreement/SKILL.md`
- **`keep` を期限なし・理由なしで足さない**（道具が exit 2 で止める）。730 日より先の期限も exit 2、
  走査した文書をすべて覆う keep は ⚠ で出す
- **`stale` / `unreferenced` を機械的に消さない。** 古くて正しい文書（決定記録など）や、パスでなく
  見出しで参照される文書がある。警告は人が見て振り分ける

## 台帳（`.freshness.json`）

ひな形は `skills/freshness-sweep/freshness.example.json`。書いたキーは既定値を置き換える（足し合わせない）。

- `doc_globs` / `exclude_globs` — ルートからの相対パス全体に当てる glob（`**/` は 0 個以上のディレクトリ）
- `max_age_days`（既定 90）/ `state_doc_max_age_days`（既定 30）— 正の整数
- `exclude_globs` の既定は `node_modules`・`archive`・`vendor`・`CHANGELOG*.md`・`fixtures`・`testdata`
- `wip_name_patterns` — 正規表現（大文字小文字は無視・語の頭から当てる）。既定の `backup`・`-v[0-9]+\.` は
  `backup-strategy.md`・`api-v2.md` のような正当な名前にも当たる。当たったら keep か、リスト自体を絞る
- `retired_terms` — `{"pattern": 正規表現, "why": 理由}`。既定は空。古いモデル世代名・退役した道具名を足す
- `date_markers` — 状態文書の日付の印
- `keep` — `{"path": glob, "reason": 理由, "until": "YYYY-MM-DD"}`
- `unreferenced_exempt_names` — 名前で参照されなくても読まれる入口の文書（stem で比べる）

未知のキー・型の誤り・壊れた正規表現・理由か期限の無い keep は exit 2（書き間違いを既定値で通さない）。

## 決定論 --check（コマンドと exit の意味）

```bash
python3 skills/freshness-sweep/scripts/freshness-sweep.py [--root DIR] [--ledger FILE] \
  [--today YYYY-MM-DD] [--json] [--check]
```

- 対象ルート: `--root` > 環境変数 `PH_TARGET_ROOT` > `git rev-parse --show-toplevel` > cwd
- 台帳: `--ledger`（無ければ exit 2）> `<root>/.freshness.json` > 既定値
- **exit 0** = 違反なし（`stale` / `stale_state` / `unreferenced` は警告として件数だけ出す）
- **exit 1** = `keep_expired` / `unreadable` が 1 件以上、または `wip_name` / `retired_term` の未振り分けが 1 件以上
- **exit 2** = 使い方・台帳の誤り、または走査 0 件（対象なしを合格にしない）
- `--check` なしは報告だけ（違反があっても exit 0）。`--json` は候補の全件と分母を機械可読で出す

### 複数リポへ広げる

各リポに `.freshness.json` を置き、CI の週次 job で `--check` を回す。履歴が要るので浅い clone にしない。

```yaml
name: freshness-sweep
on:
  schedule: [{cron: "0 0 * * 1"}]   # 毎週月曜
  workflow_dispatch:
jobs:
  sweep:
    runs-on: ubuntu-latest
    steps:
      - uses: actions/checkout@v4
        with: {fetch-depth: 0}       # 浅い clone だと最終 commit 日が「不明」になる
      - run: python3 <skill の置き場>/scripts/freshness-sweep.py --root . --check
```

赤になったら、上の手順 2〜4 で振り分けて PR を出す（job は候補を出すだけで、自動では消さない）。

## self-test

```bash
python3 skills/freshness-sweep/scripts/freshness-sweep.py --self-test
```

hermetic（tempfile に git リポを作り、終われば消す）。block 側（`wip_name` / `retired_term` /
`keep_expired` / `unreadable` で exit 1）、pass 側（振り分け後に exit 0・警告は exit に効かない）、代替手順
（削除・保管・書き直し・期限つき keep・UTF-8 化と exclude_globs で通る）、不明の扱い（浅い clone・git の外・
日付の無い印・16MB 超・Shift_JIS・未来の日付・同じ行の複数日付・引用符つきの名前・root の外へのリンク）、
同梱のひな形がそのまま読めること、走査 0 件と台帳の誤りの exit 2 を確かめる。git が無い環境では
git に依存する検査を ❓ と出す。

## 参照

- 台帳を中身（相手側の実体）で突き合わせる: `skills/ledger-agreement/SKILL.md`
- Anthropic "The components of agent memory" — https://www.anthropic.com/research/components-of-agent-memory
- Claude Managed Agents: Dreams — https://platform.claude.com/docs/en/managed-agents/dreams
