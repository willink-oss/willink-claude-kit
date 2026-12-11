---
name: declared-live-drift
description: "宣言（repo の台帳）と live（実際に動いている設定・常駐の資産）をバイト単位で突き合わせ、戻った設定・repo に入っていない稼働中の資産・宣言の無い新しい資産を赤にする。適用したら同じ回に維持の検査として配線する。トリガー語彙: drift, ドリフト, 宣言と実体, runtime asset, 稼働中なのに repo に無い, 設定が戻った, 適用したのに戻った, 一度適用した, 維持の検査, live と repo の差"
---

# declared-live-drift — 「一度適用した」を「今もそうである」と読まない

> エンジン: `scripts/declared-live-drift.py`（ファイルを読むだけ・コマンドもネットワークも使わない）。

## なぜ

- 一括で適用した設定が、翌日 1 本だけ元に戻っていた
- 常駐で動いていたスクリプトと unit ファイルが、一度も commit されていなかった（端末が飛べば復元できない）

どちらも **diff が出ない** ので git log にも CI にも痕跡が残らない。live は正常に動くので誰も困らない。文書には「導入した」とあるので、読んだ人は入っていると思う。同じ内容を運ぶ PR が全部 CLOSED になって、内容ごと消えることもある。

## 手順

1. 台帳（manifest）を consumer 側に置く。形はエンジンの先頭の説明のとおり:
   - `assets`: repo のファイル ↔ live のファイル（sha256 で比べる）。第三者製は `exempt_reason` に理由を書けば対象外
   - `values`: 宣言した値 ↔ live の値（live 側は呼び出し側が実測して JSON に書き出す。例: `gh api` で取った保護の設定）
   - `watch`: 見張る live のディレクトリ。宣言にも `ignore` にも無いファイルは `UNCLASSIFIED`（新しく作ったら書くまで赤）
2. 実測する: `python3 scripts/declared-live-drift.py --manifest <m.json> --repo-root .`
   - exit 0 = 全部一致 / exit 1 = ずれ（`CONTENT_DRIFT` `UNTRACKED` `VANISHED` `UNCLASSIFIED`）/ exit 2 = 測れない（読めない・走査 0 件・理由の無い除外）
3. **適用した回に、この検査を定期実行へ配線する**（一括適用と維持の検査は同じ PR）。配線したら 1 回わざとずらして赤になるのを確かめる
4. ずれを直すのは repo 側（宣言）か live 側のどちらか。どちらを正にするかは決めてから直す。live だけを直して台帳を放置しない

## 決定論 --check

```
python3 scripts/declared-live-drift.py --self-test
```
exit 0 = 一致・中身のずれ・宣言の無い資産・repo に無い・live に無い・値の戻り・理由の無い除外・案内した代替手順（repo に入れて宣言する／理由を書いて除外する）の各ケースが期待どおり。

## 参照

- 台帳の中身を相手側の実体と突き合わせる（日付ではなく）: `skills/ledger-agreement/SKILL.md`
- 「一度適用した ≠ 今もそう」: `docs/harness/principles.md`
