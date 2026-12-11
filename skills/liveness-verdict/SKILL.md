---
name: liveness-verdict
description: "「本番が落ちている」と書く前に、対象を allowlist から引き、DNS の解決・リトライ・比較用の対照ドメインの 3 つで 6 分類する決定論の判定（DOWN だけが赤の根拠）。推測で足した対象が障害の裏付けを自動生成するのを止める。トリガー語彙: 本番ダウン, 落ちている, 死活確認, 000, http_code, liveness, 生存確認, 障害の裏取り, curl で確認, DOWN 判定"
---

# liveness-verdict — 「落ちている」と言う前に通す判定

> エンジン: `scripts/liveness-verdict.py`（判定だけ・ネットワークに触れない）。

## なぜ

存在しないホストへの計測は、障害時と同じ `000` を返す。だから **推測で対象を 1 つ足すたびに「独立した裏付け」が 1 つ増えたように見える**（証拠の数が確度に化ける）。既にあるリトライ付きの検査を迂回して自前の `curl` で測ると、その対策も無効になる。

- 測る対象は **allowlist（台帳）から引く**。自分で組み立てた URL は判定しない（`OFF_ALLOWLIST` で exit 2）
- サブドメインを親に一致させない（`app.example.com` は `example.com` の登録では通らない）
- 判定は `%{http_code}` だけで決めない。DNS・リトライ・対照の 3 つで分ける

| 判定 | 意味 | 起票してよいか |
|---|---|---|
| `DOWN` | DNS は解決・対照は健全・全試行が接続で失敗 | **これだけが赤の根拠** |
| `NO_SUCH_HOST` | DNS が解決できない | 対象の誤り。起票しない |
| `TERMINAL_SIDE` | 対照も同時に失敗 | 端末・回線の側 |
| `REACHABLE_ERR` | 4xx / 5xx が返った | サーバは応答している（404 は到達の証拠） |
| `UP` | リトライ内で 2xx / 3xx | 一過性の失敗は障害ではない |
| `UNKNOWN` | 測れていない | 0 件と混ぜない |

## 手順

1. allowlist を用意する（consumer 側の台帳。例: `{"hosts": [{"host": "example.com"}]}`）。新しい面を測るなら **先に登録する**
2. 観測を測る（この手順は呼び出し側が行う）:
   ```bash
   host=example.com; url=https://example.com/
   getent hosts "$host" >/dev/null && dns=true || dns=false
   codes=$(for i in 1 2 3; do curl -o /dev/null -s -m 15 -w '%{http_code} ' -L "$url"; done)
   ctl=false; for u in https://github.com/ https://www.cloudflare.com/; do
     c=$(curl -o /dev/null -s -m 15 -w '%{http_code}' -L "$u"); case "$c" in 2??|3??) ctl=true; break;; esac; done
   ```
   これを `[{"url": "...", "dns_ok": true, "codes": ["000","200"], "control_ok": true}]` の形で JSON に書く
3. 判定する: `python3 scripts/liveness-verdict.py --allowlist hosts.json --observations obs.json`
   - exit 0 = DOWN 0 件 / exit 1 = DOWN あり（起票してよい）/ exit 2 = 測れない・allowlist 外（起票しない）
4. 報告には判定の表をそのまま貼る。「000 が 3 回」だけを根拠に書かない

## 決定論 --check

```
python3 scripts/liveness-verdict.py --self-test
```
exit 0 = 判定表（6 分類）・allowlist の完全一致・壊れた / 空の allowlist を「全部許可」に戻さないこと・案内した代替手順（登録してから測る）で通ること、が全部合う。

## 参照

- 「測れていない」を「0 件」と書かない: `docs/harness/principles.md`（P2）・`docs/harness/incidents.md`
- merge が本番に出たかは `skills/merged-deployed-gate/SKILL.md`
