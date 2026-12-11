---
name: start
description: "初めて kit を使う人に、導入 → 測る → 決める → 作る → 出す の順序を示し、各段の「終わり」を既存の決定論コマンドの exit code で確かめさせる。/build・/goal-loop・maker-checker-relay・/oneshot・/mvp の使い分けと、/oneshot までに揃える 6 つの材料を含む（要件定義・設計の完了条件は arch-characteristics）。トリガー語彙: start, はじめに, 初めて使う, 使い方, どこから始める, getting started, onboarding, オンボーディング, 実装の流れ, oneshot までの手順, 受け取った仕様, 仕様の矛盾, 読み替え"
allowed-tools: Bash, Read, Glob, Grep
---

# start — 初めての人のための順序（導入 → 測る → 決める → 作る → 出す）

> この kit は「提供するもの」が多く、初めての人は**どの順で何をすれば実装が進むか**が読み取れない。
> この skill は順序だけを示す。各段の「終わり」は文章でなく**既存の決定論コマンドの exit code**で確かめる
> （自己申告を採点に使わない）。「入っている」と「動いている」は別（文書 = plan / live = state）。

## 0. いま居る段を測る

上から順に叩き、**最初に終わりの印が出ない段**が「いま居る段」。それより先を読まなくてよい。

| 段 | 確かめるコマンド | 終わりの印 |
|---|---|---|
| 1 導入 | `bash "${CLAUDE_PLUGIN_ROOT:-.}/scripts/check-kit-enabled.sh"`（kit 同梱） | exit 0。「入っている」でなく**ロードされている** |
| 2 測る | `bash "${CLAUDE_PLUGIN_ROOT:-.}/scripts/pulse-precheck.sh"`（kit 同梱・read-only） | stack / CI / open PR の probe 行が出る。`❓` は不明であって 0 ではない |
| 3 決める | §3 の表 | 進め方を 1 つ選べている |
| 4 作る | `/build` | dev-tester **PASS** かつ dev-reviewer **PASS** |
| 5 出す | `gh pr view --json statusCheckRollup` | PR が開いていて CI 緑。**merge は人が押す** |

## 1. 導入

- `.claude/settings.json` に `extraKnownMarketplaces` と `enabledPlugins` の 2 ブロック（README「導入方法」）。値は boolean の `true`。
- 終わりの印は `check-kit-enabled.sh` の exit 0。exit 1 なら印字された診断に従う（配列で書かれていて「有効」表示のまま何もロードされない事故が既知）。
- 任意: `.claude/skills/project-standards/SKILL.md`（雛形は `examples/project-standards-template/`）。無くても warning だけで動く。

## 2. 測る（`/pulse`）

作る前に **1 回** `/pulse`。理由は 2 つ:
- test / lint / typecheck / build の**実コマンド**と CI の required check が分かる。これが後で完了条件（DoD）の材料になる
- 状態表の `❓` は「測れていない」。0 件・完了と読まない。`/pulse` は一切 mutate しない

## 2.5 受け取った仕様を読む（発注者の文書がある時）

節ごとの実現性のレビューだけでは、**節と節の食い違い**が素通りする。実例では、同じ対象について述べた 4 か所のうち
1 か所が逆向きで、レビューも実装後の乖離の監査も通り、約 4 週間残った。記録する時に一次の発言を仕様の側へ
「〜と読む」と読み替え、質問にしなかったことも重なった。

1. **概念ごとの全言及の表を作る** — 要件の対象（並び順・向き・上限・単位・状態の移り方など）ごとに、仕様の全部の節・付録・
   一次の発言・合意の記録から言及を全部抜き出し、値を並べる。食い違う概念は確認事項（`Q-<数>`）にして発注者に聞く
2. **読み替えは確認事項に繋ぐ** — 記録に「〜と読む」「〜と解釈する」を書くなら、同じ行に確認事項の ID を書き、答えが出るまで
   その読みで実装しない
3. **監査は出典を全部挙げる** — 乖離の監査は「実装 vs 仕様の 1 節」でなく、表の全言及と照らす（1 節に忠実な実装は、
   仕様の側の矛盾を素通りさせる）

```bash
python3 skills/start/scripts/spec-reading-check.py mentions --table spec/concepts.json   # 食い違いを解いていない概念で exit 1
python3 skills/start/scripts/spec-reading-check.py readings --file notes/agreement.md     # 確認事項に繋いでいない読み替えで exit 1
```

言及が 1 つだけの概念は ❓ と出る（照らす相手が無い。他の節を探したかを確かめる）。概念 0 件・走査 0 ファイルは exit 3。

## 2.6 アーキテクチャ特性に答える（要件定義・設計の完了条件）

作る前に、可用性・回復性・認可など 28 の特性に「どこまで許容するか」を答える（開発標準 §21）。
**目標の高さは必須でない。答えたこと（考えたこと）が必須。** 答えが揃うまで作る段に進まない。

```bash
E="${CLAUDE_PLUGIN_ROOT:-.}/scripts/arch-characteristics.py"
python3 "$E" propose --repo . --write   # 手がかりから下書き（重さは提案だけ・答えは空）
python3 "$E" check --repo .             # 28 件すべてに答えがあれば exit 0。無い特性を名前と問いつきで出す
python3 "$E" verify --repo .            # 任意: 書いた確かめ方（run / evidence）を回す。確かめ 0 件は exit 2
```

1. `propose` の `_proposed_weight` と `_why` は手がかりで、答えではない。**止まってよい時間・失ってよいデータの量・害の大きさ・掛かる法令**はコードから決まらないので、プロダクトの持ち主に聞く（1 回に 1 問・問いは `catalog` の列）
2. 重いは多くても 3 つ。重いと既定で足りるには `tolerance`（どこまで許容するか）、当てはまらないには `reason` を書く
3. 持ち主が答えを読んだら `decided_on` に日付を入れ、`check` の exit 0 を確かめてから §3 へ

詳しい手順と確かめ方は `arch-characteristics` skill。

## 3. 決める（進め方の使い分け）

| 状況 | 使う | 人の位置 |
|---|---|---|
| 仕様を対話で詰めながら進めたい。各 phase に人が居られる | **`/build`**（基本形） | in the loop |
| 決定論のゴール（カバレッジ閾値・lint 0・特定テスト緑）を反復で詰めたい | **`/goal-loop`** | 停止は `--check` の exit code と `--max` |
| 実装とレビューを分けて「test 緑 **かつ** 指摘 0」まで回したい | **`maker-checker-relay`** | Checker は読取専用 |
| 仕様を細かく詰め終えていて、人はループの外から見守りたい | **`/oneshot`**（`skills/oneshot/SKILL.md`） | on the loop |
| 仕様が揺れたまま最小で速く | **`/mvp`** — 名称のみ・**未着手** | — |

未実装の 2 つは、今日は `/build` + `goal-loop.sh --check` で同じ規律を手で回す（§6）。

## 4. 作る（`/build` の 5 phase）

1. **探索** — 影響が 3 軸以上のときだけ dev-explorer（read-only・最大 3 並列）。1〜2 軸なら直接読む
2. **計画** — >1 file または >50 行のとき dev-planner。UI を触るなら accessible name / role / state をここで決める（UI 非変更なら「a11y: N/A」と書く。空欄は「検討していない」と同じ）
3. **実装** — メイン Claude が Edit / Write で書く。subagent に委譲しない
4. **検証** — dev-tester ∥ dev-reviewer を並列。両方 PASS まで「終わった」と言わない（速いことと終わったことは別）
5. **修正 / commit** — commit は「なぜ」を書く。パス束縛（`git commit -m ... -- <paths>`）

作業は worktree で行い、主 checkout の HEAD は動かさない。

## 5. 出す

PR を開いて止まる。merge は人が押す。報告は **4 段**（何を言われて何をやったか → 結論 → 詳細 → まとめ）で、件数は必ず分母つき（「走査 N 件のうち M 件」。「0 件」は走査した証拠と一緒に）、判断を仰ぐ項目は 5 点つきで 3 件まで。読む人はこの会話の経緯を覚えていない前提で、`scripts/report-shape-check.py` に通してから出す（`skills/report-shape/SKILL.md`）。

## 6. `/oneshot` までに揃える 6 つの材料

`/oneshot` は入口で利用者と契約（完了条件・触ってよい範囲・予算）を作ってから無人区間に入る。
契約を作る 6 問に**答えられる材料**が揃っているかを先に見る。1 つでも揃わなければ、まだ `/build` の段に居る。

| # | 問 | 揃っている印 |
|---|---|---|
| 1 | 何ができれば「終わり」か。**人が目で見る言い方を、コマンドで判定できる言い方に** | §2 で test の実コマンドが出ている。新規テストの置き場が決まっている |
| 2 | いま動いているもので、壊してはいけないものは何か | CI の required check が 1 つ以上ある |
| 3 | 触ってよい場所 / 触らない場所 | ディレクトリで言える |
| 4 | 画面を触るか | 触るなら `scripts/a11y-static-check.py` が回る（exit 3 = 走査 0 件 = 不明） |
| 5 | 新規の判定ごとに、**何を壊したら赤になるべきか** | 「壊す 1 手」を `sed` 等の決定論コマンドで言える |
| 6 | いつまでに要るか・途中を見たいか・失敗が続いたらどうしたいか | 答えから試行回数 / 時間 / トークンを導く。**機械が既定値を先に出さない** |

材料が揃ったら `/oneshot`（`skills/oneshot/SKILL.md`）へ。6 問は Phase −1 で利用者と一緒に埋め、`scripts/oneshot-spec.py` が候補を出し、`scripts/oneshot-preflight.py check` が exit 0 になるまで無人区間に入らない。

`/oneshot` を使わずに同じ規律だけを `/build` の外側で回すなら:

```sh
bash "${CLAUDE_PLUGIN_ROOT:-.}/scripts/goal-loop.sh" --reset --state .goal-loop-state
bash "${CLAUDE_PLUGIN_ROOT:-.}/scripts/goal-loop.sh" \
  --goal "<1 文>" --check "<test && lint && typecheck>" --max <N> --state .goal-loop-state
# exit 0 = 達成 / 1 = 続ける（1 歩だけ直す）/ 2 = 上限。上限に当たったら人へ
```

実装前に `--check` が**赤**であることを 1 回確かめる（red-first）。最初から緑なら、その検査は仕事をしていない。

## 7. 止める（ゲートは観測してから昇格）

段階 1 観測（数字だけ・2 週間）→ 段階 2 CI で落とす（可逆）→ 段階 3 hook（fail-closed・自己テスト必須）。
順序は `docs/harness/wiring.md`、原則は `docs/harness/principles.md`。**一度外したゲートは戻らない**ので、初日に全部 fail-closed にしない。

## セッション衛生

new task = new session。`/pulse` は作っている途中の作業とは別セッションで。同じ変更の 実装 → test → commit は同じセッションでよい（kit `docs/session-hygiene.md`）。
