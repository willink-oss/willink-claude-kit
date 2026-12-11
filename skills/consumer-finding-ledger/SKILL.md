---
name: consumer-finding-ledger
description: "consumer（実案件）で出たハーネスの課題（ゲートの誤検知・見逃し・標準の抜け・不便）を作業中に 1 行ずつ台帳へ記録し、正本へ持ち帰る（sync → PR・intake --from-ledger・判定は pull で逆写し）。障害・操作手順・落とし穴・決定もカードとして同じ台帳で守る。check が整合を検査し、URL・org/repo パス・認証情報は入る手前で拒否する。トリガー語彙: 課題を記録, ハーネスの課題, ゲートの誤検知, 見逃した, 持ち帰り, finding sync, 台帳へ記録, harness finding, 誤検知を記録, ナレッジのカード, 障害カード, 操作手順カード, 逆写し, id の衝突"
---

# consumer-finding-ledger（consumer の課題を正本へ持ち帰る）

> ハーネスは consumer で使われて初めて壊れ方が分かる。作業中に気づいた課題を **その場で 1 行**書き、
> 区切りで **正本の台帳へ PR** する。正本側で triage し、fixture / hook / 標準へ昇格する。
> 「後でまとめて書く」は書かれない（原則 P1: 自己申告でなく記録に残った事実で判断する）。

## いつ使うか（consumer 側・作業中）

| 起きたこと | kind | evidence |
|---|---|---|
| ゲートが正しい変更を止めた | `false-positive` | 止めたコマンドと exit code（**必須**） |
| ゲートが通したが、後で問題だと分かった | `missed` | 通ったコマンドと、問題が分かった観測（**必須**） |
| 止めるべきだが、そもそもゲートが無い | `gap` | あれば |
| 動くが遅い・分かりにくい・手順が多い | `friction` | あれば |
| 開発標準がこのスタックで曖昧 / 誤り / 抜け | `standards` | 該当の節 |
| アプリのバグで、fixture にできる型 | `bug-pattern` | 再現手順と exit（**必須**） |
| 文書の誤り | `docs` | — |

**ゲートが止めたときに、ゲート側を緩めて通さない。** 記録して先へ進み、正本で直す。

## 実行手順（consumer 側）

1. 記録する（1 行・200 字以内・URL と org/repo パスは書けない）

   ```bash
   python3 .claude/willink-kit/engines/finding.py add \
     --kind false-positive --component pre-commit-shell-lint.sh --stage ios \
     --summary "grep の [[:space:]] 化の案内が BSD 互換の説明を欠く" \
     --evidence "git commit → exit 1（pre-commit-shell-lint）"
   ```

   台帳は `.claude/harness-findings.jsonl`（**コミットする**・オフラインでも書ける）。
   `consumer` の既定は `--consumer` → `PH_CONSUMER` → **台帳に既にある名（1 つだけなら）** → 主 checkout の
   ディレクトリ名 → ディレクトリ名。worktree（例 `~/.cache/<repo>-wt-x`）で打っても worktree の名にならない
   （2026-09-14: worktree の dir 名が consumer 名になり台帳でずれた）。**台帳は手で書かない**（必須項目と語彙を
   外す。2026-11-10: 手で書いた 9 行が 81 件の違反）— 必ず `add` を使う。

2. 整合を見る（CI にも入れる）

   ```bash
   python3 .claude/willink-kit/engines/finding.py check --check --allow-missing
   ```

3. 区切り（PR を出す前・セッションの終わり）で正本へ持ち帰る — **Claude が自分で打つ**（人に頼まない）

   ```bash
   python3 .claude/willink-kit/engines/finding.py sync            # preview（正本の clone 不要）
   python3 .claude/willink-kit/engines/finding.py sync --push     # 一時 clone → commit → push まで機械（PR は開かない）
   ```

   `--harness` を省くと `.claude/settings.json` の `extraKnownMarketplaces`（source=git の url・plugin を取るために
   consumer は必ず持っている）から正本を **一時 clone** して持ち帰る。clone がある端末では `--harness <clone>` でもよい。
   **push で終わり。** 正本の CI `findings-intake` が `learn/findings-*` を拾い、main に無い行だけを 1 本の PR
   （`learn/findings-intake`）にまとめ、merge 後に元のブランチを消す。consumer ごとに PR を開くと全部が同じ jsonl の
   末尾に足すので 1 本 merge するたびに残りが競合し、11 本が滞留した（2026-10-20）。`gh` も使わないので、
   GraphQL が 403 になるクラウドの Claude Code からも回せる。
   `synced_at` は **push が origin に届いてから**入る（push が落ちた行は入らず、次の sync で再送される）。
   `synced_at` の入った行は正本の main にまだ無くても再度持ち帰らない（「持ち帰り済みで main 未反映 N」と出る）。
   **ブランチが merge されずに消えた**ときだけ、その行の `synced_at` を消せば再送される。
   branch 名は `learn/findings-<consumer>-<YYYYMMDD-HHMMSS>-<hash>` なので、同じ日に何回打ってもよい。

   **ハーネスへの気づきを表や文章で書いたら、その行ごとに `add` する。** 表は正本へ届かない
   （2026-10-20: mittela の 5 件が表のまま台帳に入らず、人が手で運んだ）。表は PR 本文や報告に残してよいが、
   台帳の 1 行が正本で triage される唯一の入口になる。

   **sync が分類器に止められたら**（auto mode で「外部への書き込み」と判定される・2026-11-10）、consumer 側で
   回避しない。正規の道は **正本側から consumer の台帳を直に読む**こと（下の「正本側」の `intake --from-ledger`）。
   consumer は台帳をコミットしておくだけでよい。

4. 正本側の判定（fixed / wontfix / triaged と resolution）を **consumer の台帳へ写す**（sync は片方向）

   ```bash
   python3 .claude/willink-kit/engines/finding.py pull            # preview（更新 N / 同じ M / 正本に無い K / 正本だけに在る L）
   python3 .claude/willink-kit/engines/finding.py pull --apply    # 同 id の status / resolution を書き、pulled_at を入れる
   python3 .claude/willink-kit/engines/finding.py pull --check    # 写すものが 1 件でもあれば exit 1（逆写しの漏れを見張る）
   ```

   `pull` は 3 つを写す: 判定（status / resolution）・**正本で付け替えた id**（正本の行に `origin_id` があれば、
   consumer の行の id を正本の id にし、元の id を `origin_id` に残す）・**正本だけに在る同じ consumer の行**
   （consumer の次の id が正本の行とぶつからないように・`synced_at` 付きで足すので持ち帰り直さない）。
   2026-11-10 の実測: 正本では 7 行が fixed / triaged なのに、consumer の台帳は 42 行すべて open のまま
   （fixed になった免除を consumer が持ち続けた）。手順に書いてあっても打たれないので、`pull --check` を
   consumer の CI か区切りの検査に入れる。

   `harness-check` が「未同期 N 件」と言ったら 3.、正本の PR が merge されたら 4.。どちらも Claude が打ってよい
   （書くのは台帳 1 ファイルと正本の `learn/findings-*` ブランチだけ。main へは触らない）。

## 実行手順（正本側・triage）

```bash
python3 scripts/finding.py intake                 # learn/findings-* の新しい行（分母つき・preview）。CI の findings-intake も同じものを回す
python3 scripts/finding.py intake --from-ledger <consumer の clone>/.claude/harness-findings.jsonl   # consumer の台帳を直に読む（preview）
python3 scripts/finding.py intake --from-ledger <…> --apply   # 正本に無い行を足す（id の衝突は付け替え）
python3 scripts/finding.py intake --from-ledger <…> --check   # 未取り込み・判定のずれ・検査で落ちる行があれば exit 1
python3 scripts/finding.py list --status open
python3 scripts/finding.py triage --id <consumer>/<id> --status fixed --pr <PR 番号>
python3 scripts/finding.py triage --id <consumer>/<id> --status promoted --promoted-to fixtures/<name>
python3 scripts/finding.py stats
```

- 昇格先は 3 つ: **fixture**（`bug-pattern`）/ **hook・engine の修正**（`false-positive` `missed` `gap`）/ **標準の改訂**（`standards`）
- 昇格時は人が 1 件ずつ、顧客名・URL・金額・個人情報が無いことを確認する（fixture 昇格と同じ原則）
- `wontfix` にするときは `--note` に理由を残す
- **id の衝突**: 台帳の id は consumer の中でだけ一意で、`check` が見る重複は 1 ファイルの中だけ。正本側で
  手で足した行と consumer の手元の行が同じ番号を取ると、2 つの台帳をまたいでずれる（2026-11-10: consumer の
  012〜014 と正本の 012〜014 が別の中身）。`intake --from-ledger` は鍵が同じで summary が違う行を **101 番台に
  付け替え**、元の id を `origin_id` に残して読み替え表を出す。consumer では `pull --apply` が同じ付け替えを写す。
  1 つの `origin_id` を 2 行へ付け替えると `check` が落とす

## ナレッジのカード（P1・2026-11-10）

課題・障害・手順を、台帳の 1 行を広げた形で同じ台帳・同じ `check` で守る。`card` の無い行は `harness-issue`
（今までの行）と読む。

| card | 何を書くか | 追加で要るもの |
|---|---|---|
| `incident` | 障害（起きたこと・影響・戻し方） | `evidence`（観測した事実）**必須** |
| `known-issue` | 既知の課題（直していないが回避がある） | — |
| `runbook` | 操作手順 | 長い手順は `raw_ref` で指す |
| `pitfall` | 実装の落とし穴（バグの型） | fixture にできるなら `kind=bug-pattern` |
| `harness-issue` | ハーネスの課題（既定） | — |
| `decision` | 決定。**本文は持たず ADR へのリンクだけ** | `adr`（`ADR-NNN` か リポ内の `.md`）**必須** |

```bash
python3 .claude/willink-kit/engines/finding.py add --card incident --kind gap --component deploy \
  --summary "…" --evidence "<コマンド> → exit N" --raw-ref docs/knowledge/inc-2026-11-10-01
python3 .claude/willink-kit/engines/finding.py add --card decision --adr docs/adr/0001-cards.md --kind docs --component knowledge \
  --summary "カードの正本はハーネスに置く"
```

- **顧客名・URL・金額を含む生の記録は、各リポの `docs/knowledge/` にだけ置き**、カードからは `raw_ref` の id で指す
  （`raw_ref` に URL は書けない。台帳は将来 OSS に出るハーネスの正本に載る）
- 「滞留したら赤」のゲート（open 14 日超・2 案件以上で未昇格・昇格後の再発）は次の段（P2）。このカードの型の上に足す

## 決定論 --check（コマンドと exit の意味）

```
python3 scripts/finding.py check --file findings/consumer-findings.jsonl --check
```

- **exit 0** = 走査 N 行すべて schema に合致・id 重複なし・URL / org/repo / 認証情報なし
- **exit 1** = 違反あり（行番号と理由を列挙）
- **exit 2** = 台帳が無い（**0 件ではなく未作成**。consumer の CI では `--allow-missing`）

```
python3 scripts/finding.py --self-test
```

- **exit 0** = hermetic な tmp で add / check（block・pass）/ sync（preview・apply・再 apply・synced_at の二重防止）/ triage / pull（preview・apply・再 pull・正本に無い行）/ settings.json の url からの一時 clone → push（origin は file:// の bare repo・gh は偽物）／push 拒否で synced_at を入れない／findings/ の無い url に台帳を作らない、が期待どおり／同じ日の 2 回目の push／intake（pending・台帳以外も変えたブランチは skipped・既存の行の書き換えと同じ鍵の食い違いは conflict でブランチごと取り込まない・main に入った後は absorbed・基準が読めなければ exit 2）／add の consumer 名の既定（worktree・台帳の既存の名）／カードの検査（decision の adr・incident の evidence・raw_ref の URL・語彙外）／intake --from-ledger（--check の block・付け替えと読み替え表・apply 後の check）／pull --check の block と、案内どおり pull --apply した後の pass・付け替えの逆写し・正本だけの行／origin_id の二重、が期待どおり（79 ケース）

## 参照

- エンジン: `scripts/finding.py`
- 正本の台帳と運用: `findings/README.md`
- 昇格先: `fixtures/`（再現ケース）/ `core/hooks/`・`scripts/`（ゲート）/ `standards/development-standards.md`
- 姉妹 skill: `mistake-rule-distill`（ミス経緯 → ルール蒸留）/ `rule-promotion-extract`（advisory → blocking 昇格）
- 設計原則: 原則 P1（自己申告禁止・決定論ゲート）
