#!/usr/bin/env python3
"""arch-characteristics.py — アーキテクチャ特性 28 件の「答え」を下書きし、答えが揃っているかを判定し、選んだ目標を確かめる。

なぜ要るか（開発標準 §21）:
  可用性・回復性・認可などを「どこまで許容するか」を決めないまま作り始めると、止まってよい時間も、
  失ってよいデータの量も、誰も決めていない状態で本番に出る。目標の高さはプロダクトごとに違ってよいが、
  **考えて答えを書いたこと**は要件定義・設計の完了条件にする（責任者 2026-11-26）。
  目標そのものを全部必須にはしない。重いと決めたものだけ、確かめ方を書いて機械で確かめる。

特性の名前と 4 つの分け方は『ソフトウェアアーキテクチャの基礎 第2版』（Richards・Ford）4 章の表 4-1〜4-4 による。
問いと確かめ方は当社の言葉で書いたもの（本の定義の写しではない）。

サブコマンド:
  catalog                     28 件の一覧（id・分類・名前・設計の時の問い・既にある道具）
  propose --repo R [--write]  リポの中身から手がかりを拾い、答えの下書きを出す（重さは「提案」だけ。答えは空のまま）
  check   --repo R            要件定義・設計の完了条件。28 件すべてに答え（重さ＋許容の程度、または当てはまらない＋理由）が
                              あるかを判定する。何も実行しない
  verify  --repo R            答えに書いた確かめ方を実際に回す（run はコマンドを実行・evidence はファイルの有無と鮮度）

答えのファイル（既定 docs/architecture-characteristics.json）:
  {"schema": 1, "decided_on": "YYYY-MM-DD",
   "characteristics": {
     "recoverability": {"weight": "heavy", "tolerance": "RPO 24 時間・RTO 半日",
                        "checks": [{"evidence": "docs/ops/restore-drill.md", "max_age_days": 183}]},
     "localization":   {"weight": "na", "reason": "日本語のみで出す"},
     "availability":   {"weight": "default", "tolerance": "月 99.5%・外形監視（§19 F9）で足りる"}, ...}}
  weight: heavy（重い）/ default（既定で足りる）/ na（当てはまらない）。空は「決めていない」
  heavy と default は tolerance（どこまで許容するか）が要る。na は reason が要る。
  checks: {"run": "<コマンド>"} か {"evidence": "<リポの中のパス>", "max_age_days": N}（任意）
  "_inferred": true  推測の下書き（既存のプロダクトで AI が埋めた行）。持ち主が確かめて外すまで check は答えに数えない

exit:
  check:   0 = 28 件すべて答えあり / 1 = 答えの無い・欠けた特性あり / 2 = ファイルが無い・読めない・形が違う
  verify:  0 = 書いた確かめが全部合格 / 1 = 不合格か測れないものあり / 2 = ファイルが無い・確かめが 1 件も無い
  propose: 0 = 下書きを出した / 1 = --write の先に既にファイルがある（上書きしない） / 2 = リポが無い

usage:
  arch-characteristics.py catalog [--json]
  arch-characteristics.py propose [--repo .] [--write [PATH]]
  arch-characteristics.py check   [--repo .] [--file PATH] [--json]
  arch-characteristics.py verify  [--repo .] [--file PATH] [--only heavy] [--timeout 600] [--json]
  arch-characteristics.py --self-test
"""

import argparse
import datetime
import json
import os
import re
import subprocess
import sys
import tempfile

DEFAULT_FILE = "docs/architecture-characteristics.json"
WEIGHTS = ("heavy", "default", "na")
WEIGHT_JA = {"heavy": "重い", "default": "既定で足りる", "na": "当てはまらない", "": "決めていない"}
ENGINE = '"${CLAUDE_PLUGIN_ROOT:-.}/scripts/engines'


def tool(name, args):
    # 既にある道具のコマンドを表示用に組み立てる。この表は「呼ぶ」のでなく案内するだけなので、
    # ファイル名を文字列で直書きすると gate-wiring-audit が「配線済み」と誤って数える（arch-metrics の除外が古いと出た）。
    return ENGINE + "/" + name + ".py\" " + args

# (id, 分類, 名前, 設計の時に決める問い, 標準の節, 既にある道具（無ければ None）)
CATALOG = [
    ("availability", "運用", "可用性", "止まってよい時間帯と長さは", "§21-3・§19 F9", None),
    ("continuity", "運用", "継続性", "依存先が丸ごと使えなくなったら、何日で・どこまで戻すか", "§21-3・§13", None),
    ("performance", "運用", "パフォーマンス", "利用者が待てる時間は。一番よく使う操作は何か", "§21-3・§9", None),
    ("recoverability", "運用", "回復性", "失ってよいデータの量（RPO）と止まってよい時間（RTO）は", "§21-3・§8", None),
    ("reliability_safety", "運用", "信頼性 / 安全性", "間違いや停止で誰がどれだけ困るか（低・中・高）", "§21-3・§12", None),
    ("robustness", "運用", "堅牢性", "通信断・外部の無応答・二重の要求・壊れた入力で何が起きるか", "§21-3・§6", None),
    ("scalability", "運用", "スケーラビリティ", "1 年後の見積もりの 10 倍で先に壊れるのは何か", "§21-3・§7", None),
    ("configurability", "構造", "構成可能性", "利用者が自分で変えたいものは何か。設定にするか固定にするか", "§21-4・§3", None),
    ("extensibility", "構造", "拡張性", "次に来そうな追加は何か。そこだけ差し込み口を作るか", "§21-4", None),
    ("installability", "構造", "インストール容易性", "入れてから使い始めるまで・clone から動かすまでの手数は", "§21-4・§2", None),
    ("leverageability", "構造", "活用性 / 再利用性", "この部品を別のプロダクトでも本当に使うか", "§21-4", None),
    ("localization", "構造", "ローカライゼーション", "日本語以外で出すか。出すならいつ・どの言語か", "§21-4・§17-5", None),
    ("maintainability", "構造", "保守性", "どこを一番よく直すか。直す時に何か所触るか", "§21-4・§3",
     tool("arch-metrics", "--root .（記録だけ・合否なし）")),
    ("portability", "構造", "可搬性", "土台（DB・クラウド・OS）を替える可能性は本当にあるか", "§21-4・§1", None),
    ("upgradeability", "構造", "アップグレード容易性", "依存の版を上げやすいか。古いアプリと新しいサーバーが共存できるか", "§21-4・§5・§19 F8",
     tool("ci-baseline-check", "--repo .")),
    ("on_demand_scalability", "クラウド", "オンデマンドのスケーラビリティ", "自動で増える代わりに、何がどこまで増えたら料金や上限に当たるか", "§21-5・§1-2", None),
    ("on_demand_elasticity", "クラウド", "オンデマンドの弾力性", "急な山はあるか。最初の 1 件の遅さを許すか", "§21-5・§19-5", None),
    ("zone_availability", "クラウド", "ゾーンの可用性", "1 つのデータセンターと一緒に止まる資源を持っているか", "§21-5", None),
    ("region_privacy_security", "クラウド", "地域ごとのプライバシーとセキュリティ", "利用者はどこの国の人か。置き場所の指定はあるか", "§21-5・§1-2", None),
    ("accessibility", "横断", "アクセシビリティ", "目・耳・手の使い方が違う人が主要な操作を終えられるか", "§21-6・§10",
     tool("a11y-static-check", "--root .")),
    ("archivability", "横断", "長期保存性", "何年持つか。持ち続けてはいけないのはどれか", "§21-6・§8", None),
    ("authentication", "横断", "認証", "誰がどの方法でログインするか。ログインなしの範囲はあるか", "§21-6・§12", None),
    ("authorization", "横断", "認可", "誰が何を見られて、何を変えられるか", "§21-6・§19-6",
     tool("authz-test-check", "--repo .")),
    ("legal", "横断", "合法性", "どの法令と規約が掛かるか。権利を誰が持つか", "§21-6", None),
    ("privacy", "横断", "プライバシー", "社内の人や AI にも、個人のデータがどこまで見えるか", "§21-6・§6・§20", None),
    ("security", "横断", "セキュリティ", "暗号化・鍵の置き場・入口の守りは足りているか", "§21-6・§12・§19-4",
     tool("ci-baseline-check", "--repo .")),
    ("supportability", "横断", "サポート容易性", "「動かない」と言われた時、何を見て原因を探すか", "§21-6・§6・§13", None),
    ("usability", "横断", "ユーザビリティ / 達成容易性", "初めての人が説明なしで目的を果たせるか。何手かかるか", "§21-6・§17-5", None),
]
IDS = [c[0] for c in CATALOG]
BY_ID = {c[0]: c for c in CATALOG}

SKIP_DIRS = {".git", "node_modules", ".harness", "build", "dist", "Pods", "DerivedData", ".dart_tool",
             ".next", "vendor", ".venv", "venv", "__pycache__", ".gradle", "coverage"}
TEXT_EXT = {".json", ".yaml", ".yml", ".toml", ".ts", ".tsx", ".js", ".jsx", ".mjs", ".dart", ".swift",
            ".kt", ".kts", ".gradle", ".tf", ".py", ".rb", ".php", ".plist", ".xml", ".md", ".rules", ".lock"}
MAX_FILES = 20000
MAX_BYTES = 512 * 1024


# ---------------------------------------------------------------- propose

def scan(repo):
    """リポの手がかりを拾う。返すのは {印: [根拠のパス, ...]} と走査件数。"""
    names, texts, n = [], [], 0
    for root, dirs, files in os.walk(repo):
        dirs[:] = sorted(d for d in dirs if d not in SKIP_DIRS and not d.endswith(".xcassets"))
        for f in sorted(files):
            n += 1
            if n > MAX_FILES:
                break
            rel = os.path.relpath(os.path.join(root, f), repo)
            names.append(rel)
            if os.path.splitext(f)[1] in TEXT_EXT:
                p = os.path.join(root, f)
                try:
                    if os.path.getsize(p) <= MAX_BYTES:
                        with open(p, encoding="utf-8", errors="ignore") as fh:
                            texts.append((rel, fh.read()))
                except OSError:
                    pass
    hits = {}

    def by_name(sig, pattern):
        rx = re.compile(pattern)
        for rel in names:
            if rx.search(rel):
                hits.setdefault(sig, []).append(rel)

    def by_text(sig, pattern):
        rx = re.compile(pattern)
        for rel, t in texts:
            if rx.search(t):
                hits.setdefault(sig, []).append(rel)

    by_name("firebase", r"(^|/)(firebase\.json|GoogleService-Info\.plist|google-services\.json)$")
    by_name("supabase", r"(^|/)supabase/config\.toml$")
    by_text("supabase", r"@supabase/supabase-js|supabase_flutter|supabase-swift")
    by_name("ui", r"\.(swift|dart|tsx|jsx|vue|kt)$|(^|/)pubspec\.yaml$")
    by_name("openapi", r"(^|/)contract/openapi\.(ya?ml|json)$")
    by_name("authz_matrix", r"(^|/)contract/authz-matrix\.json$")
    by_name("localization", r"\.xcstrings$|Localizable\.strings$|(^|/)l10n\.yaml$|\.arb$|(^|/)(locales|i18n)/")
    by_text("payments", r"\bstripe\b|StoreKit|in_app_purchase|RevenueCat|purchases_flutter|Product\.products")
    by_text("auth", r"FirebaseAuth|firebase/auth|firebase_auth|supabase\.auth|signInWith")
    by_text("crash_reporting", r"Crashlytics|crashlytics|@sentry/|sentry_flutter|SentrySDK")
    by_text("uptime_monitoring", r"google_monitoring_uptime_check_config|uptime_check|uptimeCheck")
    by_text("pitr", r"point_in_time_recovery|pointInTimeRecovery|PITR")
    by_text("max_instances", r"maxInstances|max_instance_count|max-instances")
    by_text("vm", r'resource\s+"google_compute_instance"|resource\s+"aws_instance"')
    by_text("ttl", r"\bttl\b.*(firestore|field)|google_firestore_field.*ttl|ttlConfig")
    by_name("ci", r"(^|/)\.github/workflows/[^/]+\.ya?ml$")
    for k in hits:
        hits[k] = sorted(set(hits[k]))[:5]
    return hits, min(n, MAX_FILES)


def propose(repo):
    hits, scanned = scan(repo)
    has = lambda s: s in hits  # noqa: E731
    managed = has("firebase") or has("supabase")
    prop = {}

    def put(cid, weight, why, sigs=()):
        prop[cid] = (weight, why, [p for s in sigs for p in hits.get(s, [])])

    if managed or has("ui"):
        put("recoverability", "heavy", "データを持つプロダクトは失ってよい量と戻す時間を最初に決める", ("firebase", "supabase"))
        put("supportability", "heavy", "1 人で原因を追えるかを最初に決める（クラッシュ報告の有無を見る）", ("crash_reporting",))
    if has("auth") or managed:
        put("authorization", "heavy", "利用者ごとのデータがあるなら、他人のデータが見えないことを最初に決める",
            ("auth", "openapi", "authz_matrix"))
        put("authentication", "default", "既定のサービス（§12）で足りるかを確かめる", ("auth",))
    if has("payments"):
        put("reliability_safety", "heavy", "お金を動かす処理がある（二重の課金・誤った課金の害が中以上）", ("payments",))
        put("legal", "heavy", "支払いがあると取引の表示とストアの規約が掛かる", ("payments",))
    if managed and not has("vm"):
        put("zone_availability", "default", "マネージドのサービスだけで、1 つのゾーンにしかない資源が見当たらない", ("firebase", "supabase"))
        put("on_demand_scalability", "default",
            "サーバーレスで自動で増える。最大インスタンス数を書いたかを見る" + ("" if has("max_instances") else "（見当たらない）"),
            ("max_instances",))
        put("region_privacy_security", "default", "置き場所（リージョン）を決めて書く。Firestore のロケーションは後から変えられない",
            ("firebase",))
    if has("vm"):
        put("zone_availability", "heavy", "1 つのゾーンにしかない資源がある", ("vm",))
    if has("localization"):
        put("localization", "default", "文字列を外に出す仕組みがある。日本語以外で出すかを決める", ("localization",))
    else:
        put("localization", "na", "文字列を外に出す仕組みが見当たらない（日本語のみなら当てはまらない）")
    if has("ui"):
        put("accessibility", "default", "画面がある（§10 の最低線で足りるかを決める）", ("ui",))
        put("usability", "default", "画面がある", ("ui",))
    else:
        put("accessibility", "na", "画面が見当たらない")
    if has("pitr") and "recoverability" in prop:
        w, why, ev = prop["recoverability"]
        prop["recoverability"] = (w, why + "（PITR の記述あり）", ev + hits["pitr"])
    put("portability", "default", "既定の組に乗るなら追わない（§1）")

    chars = {}
    for cid, cat, ja, q, std, tool in CATALOG:
        w, why, ev = prop.get(cid, ("", "手がかりなし。プロダクトの目的から決める", []))
        entry = {"weight": "", "tolerance": "", "reason": "", "checks": [],
                 "_name": ja, "_category": cat, "_question": q, "_standard": std,
                 "_proposed_weight": w, "_why": why, "_signals": ev}
        if tool:
            entry["_suggested_check"] = tool
        chars[cid] = entry
    return {"schema": 1, "decided_on": "", "_scanned_files": scanned,
            "_note": "_ で始まる欄は下書きの手がかり。weight と tolerance（na なら reason）を埋めると check が通る",
            "characteristics": chars}


# ---------------------------------------------------------------- check / verify

def load(repo, file_rel):
    path = os.path.join(repo, file_rel)
    if not os.path.isfile(path):
        return None, f"答えのファイルが無い: {file_rel}（`propose --write` で下書きを作る）"
    try:
        with open(path, encoding="utf-8") as fh:
            data = json.load(fh)
    except (OSError, ValueError) as e:
        return None, f"読めない: {file_rel}（{e}）"
    if not isinstance(data, dict) or not isinstance(data.get("characteristics"), dict):
        return None, f"形が違う: {file_rel} に characteristics の表が無い"
    unknown = sorted(k for k in data["characteristics"] if k not in BY_ID)
    if unknown:
        return None, f"知らない id: {', '.join(unknown)}（`catalog` の id を使う）"
    for cid, e in data["characteristics"].items():
        if not isinstance(e, dict):
            return None, f"{cid} が表になっていない"
        w = e.get("weight", "")
        if w not in WEIGHTS and w != "":
            return None, f"{cid} の weight が {w!r}（heavy / default / na のどれか）"
        if not isinstance(e.get("checks", []), list):
            return None, f"{cid} の checks が配列でない"
    return data, None


def blank(v):
    return not isinstance(v, str) or not v.strip()


def check(repo, file_rel):
    data, err = load(repo, file_rel)
    if err:
        return 2, [f"❓ {err}"], {}
    chars = data["characteristics"]
    rows, missing = [], []
    counts = {"heavy": 0, "default": 0, "na": 0}
    for cid, cat, ja, q, std, _ in CATALOG:
        e = chars.get(cid)
        if e is None:
            missing.append((cid, ja, "行が無い"))
            continue
        w = e.get("weight", "")
        if w == "":
            missing.append((cid, ja, f"重さを決めていない（問い: {q}）"))
        elif w in ("heavy", "default") and blank(e.get("tolerance")):
            missing.append((cid, ja, f"{WEIGHT_JA[w]}としたが、どこまで許容するか（tolerance）が無い"))
        elif w == "na" and blank(e.get("reason")):
            missing.append((cid, ja, "当てはまらないとしたが、理由（reason）が無い"))
        elif e.get("_inferred") is True:
            # 既存のプロダクトで AI が下書きした答え。持ち主が読んで印を外すまでは答えに数えない
            # （「考えた」のは持ち主で、推測は考えたことにならない・§21-1）
            missing.append((cid, ja, "推測の下書きのまま（持ち主が確かめたら _inferred を外す）"))
        else:
            counts[w] += 1
    answered = sum(counts.values())
    lines = [f"# arch-characteristics check — 答え {answered}/{len(CATALOG)} 件"
             f"（重い {counts['heavy']}・既定で足りる {counts['default']}・当てはまらない {counts['na']}）"]
    for cid, ja, why in missing:
        lines.append(f"  ✗ {ja}（{cid}）: {why}")
    heavy_wo = [cid for cid in IDS if chars.get(cid, {}).get("weight") == "heavy" and not chars[cid].get("checks")]
    if counts["heavy"] > 3:
        lines.append(f"  ⚠ 重いが {counts['heavy']} 件（多くても 3 つに絞る・§21-1）。不合格にはしない")
    if heavy_wo:
        lines.append(f"  ⚠ 重いのに確かめ方（checks）が無い: {', '.join(heavy_wo)}（verify の対象にならない）。不合格にはしない")
    if blank(data.get("decided_on")):
        lines.append("  ⚠ decided_on（答えた日）が空")
    if missing:
        lines.append(f"✗ 要件定義・設計の完了条件を満たしていない（{len(missing)} 件の答えが無い）")
        return 1, lines, counts
    lines.append("✓ 28 件すべてに答えがある（要件定義・設計の完了条件）")
    return 0, lines, counts


def git_age_days(repo, rel, today):
    try:
        out = subprocess.run(["git", "-C", repo, "log", "-1", "--format=%cs", "--", rel],
                             capture_output=True, text=True, timeout=30)
    except (OSError, subprocess.TimeoutExpired):
        return None
    s = out.stdout.strip()
    if out.returncode != 0 or not s:
        return None
    try:
        return (today - datetime.date.fromisoformat(s)).days
    except ValueError:
        return None


def verify(repo, file_rel, only_heavy=False, timeout=600, today=None):
    data, err = load(repo, file_rel)
    if err:
        return 2, [f"❓ {err}"]
    today = today or datetime.date.today()
    chars = data["characteristics"]
    results = []  # (mark, line)
    for cid in IDS:
        e = chars.get(cid)
        if not e:
            continue
        if only_heavy and e.get("weight") != "heavy":
            continue
        for c in e.get("checks", []):
            label = f"{BY_ID[cid][2]}（{cid}）"
            if not isinstance(c, dict):
                results.append(("❓", f"{label}: 確かめの形が読めない"))
            elif "run" in c and not blank(c.get("run")):
                try:
                    p = subprocess.run(c["run"], shell=True, cwd=repo, capture_output=True, text=True, timeout=timeout)
                    tail = (p.stdout + p.stderr).strip().splitlines()[-1:] or [""]
                    mark = "✓" if p.returncode == 0 else "✗"
                    results.append((mark, f"{label}: run exit {p.returncode} — {c['run']}  {tail[0][:120]}"))
                except subprocess.TimeoutExpired:
                    results.append(("❓", f"{label}: run が {timeout} 秒で終わらない — {c['run']}"))
            elif "evidence" in c and not blank(c.get("evidence")):
                rel = c["evidence"]
                if os.path.isabs(rel) or ".." in rel.split("/"):
                    results.append(("✗", f"{label}: evidence はリポの中のパスで書く — {rel}"))
                    continue
                if not os.path.exists(os.path.join(repo, rel)):
                    results.append(("✗", f"{label}: 記録が無い — {rel}（確かめた記録を置いて commit する）"))
                    continue
                age_limit = c.get("max_age_days")
                if age_limit is None:
                    results.append(("✓", f"{label}: 記録あり — {rel}"))
                    continue
                age = git_age_days(repo, rel, today)
                if age is None:
                    results.append(("❓", f"{label}: 記録の日付を git から読めない — {rel}（commit してから回す）"))
                elif age > int(age_limit):
                    results.append(("✗", f"{label}: 記録が古い（{age} 日前・上限 {age_limit} 日）— {rel}（もう一度確かめて記録を更新する）"))
                else:
                    results.append(("✓", f"{label}: 記録あり（{age} 日前・上限 {age_limit} 日）— {rel}"))
            else:
                results.append(("❓", f"{label}: run も evidence も無い確かめ"))
    n = len(results)
    if n == 0:
        return 2, ["# arch-characteristics verify — 確かめ 0 件",
                   "❓ 確かめ方（checks）が 1 件も書かれていない。0 件の合格ではなく、測っていない"]
    ok = sum(1 for m, _ in results if m == "✓")
    ng = sum(1 for m, _ in results if m == "✗")
    unk = n - ok - ng
    lines = [f"# arch-characteristics verify — 確かめ {n} 件のうち 合格 {ok} / 不合格 {ng} / 測れず {unk}"]
    lines += [f"  {m} {t}" for m, t in results]
    return (0 if ok == n else 1), lines


# ---------------------------------------------------------------- self-test

def _self_test():
    me = os.path.abspath(__file__)
    fails = []
    seen = [0]

    def run(args, cwd=None):
        p = subprocess.run([sys.executable, me] + args, capture_output=True, text=True, cwd=cwd)
        return p.returncode, p.stdout + p.stderr

    def expect(name, cond, out=""):
        seen[0] += 1
        if not cond:
            fails.append(f"{name}\n{out[-600:]}")

    def full(weight="default"):
        c = {}
        for cid in IDS:
            if weight == "na":
                c[cid] = {"weight": "na", "reason": "対象外"}
            else:
                c[cid] = {"weight": weight, "tolerance": "既定で足りる"}
        return c

    def write(repo, chars, rel=DEFAULT_FILE):
        os.makedirs(os.path.dirname(os.path.join(repo, rel)), exist_ok=True)
        with open(os.path.join(repo, rel), "w", encoding="utf-8") as fh:
            json.dump({"schema": 1, "decided_on": "2026-11-26", "characteristics": chars}, fh, ensure_ascii=False)

    with tempfile.TemporaryDirectory() as t:
        # 1. ファイルが無い → 2
        rc, out = run(["check", "--repo", t])
        expect("1 ファイルが無いと exit 2", rc == 2 and "propose" in out, out)
        # 2. 28 件すべて答え → 0
        write(t, full())
        rc, out = run(["check", "--repo", t])
        expect("2 全件に答えがあれば exit 0", rc == 0 and "28/28" in out, out)
        # 3. 1 件の重さが空 → 1（どの特性か・問いを出す）
        c = full(); c["recoverability"] = {"weight": "", "tolerance": ""}
        write(t, c)
        rc, out = run(["check", "--repo", t])
        expect("3 重さが空だと exit 1 で特性と問いを出す", rc == 1 and "recoverability" in out and "RPO" in out, out)
        # 4. 行が無い → 1
        c = full(); del c["legal"]
        write(t, c)
        rc, out = run(["check", "--repo", t])
        expect("4 行が無いと exit 1", rc == 1 and "legal" in out and "行が無い" in out, out)
        # 5. heavy で tolerance が無い → 1 / na で reason が無い → 1
        c = full(); c["availability"] = {"weight": "heavy", "tolerance": " "}
        write(t, c)
        rc, out = run(["check", "--repo", t])
        expect("5a 重いのに許容の程度が無いと exit 1", rc == 1 and "tolerance" in out, out)
        c = full(); c["localization"] = {"weight": "na"}
        write(t, c)
        rc, out = run(["check", "--repo", t])
        expect("5b 当てはまらないのに理由が無いと exit 1", rc == 1 and "reason" in out, out)
        # 6. 知らない id・weight の誤り → 2
        c = full(); c["speed"] = {"weight": "heavy", "tolerance": "x"}
        write(t, c)
        rc, out = run(["check", "--repo", t])
        expect("6a 知らない id は exit 2", rc == 2 and "speed" in out, out)
        c = full(); c["privacy"] = {"weight": "high", "tolerance": "x"}
        write(t, c)
        rc, out = run(["check", "--repo", t])
        expect("6b weight の誤りは exit 2", rc == 2 and "privacy" in out, out)
        # 7. 重いが 4 件・確かめ無し → 警告だけで exit 0
        c = full()
        for cid in ("availability", "recoverability", "authorization", "supportability"):
            c[cid] = {"weight": "heavy", "tolerance": "決めた"}
        write(t, c)
        rc, out = run(["check", "--repo", t])
        expect("7 重いの数と確かめの欠けは警告だけ", rc == 0 and "⚠" in out, out)
        # 8. verify: 確かめ 0 件 → 2
        write(t, full())
        rc, out = run(["verify", "--repo", t])
        expect("8 確かめ 0 件は exit 2（0 件の合格にしない）", rc == 2 and "0 件" in out, out)
        # 9. verify: run の合否
        c = full(); c["security"] = {"weight": "heavy", "tolerance": "x", "checks": [{"run": "exit 0"}]}
        write(t, c)
        rc, out = run(["verify", "--repo", t])
        expect("9a run が exit 0 なら合格", rc == 0 and "合格 1" in out, out)
        c["security"]["checks"] = [{"run": "exit 3"}]
        write(t, c)
        rc, out = run(["verify", "--repo", t])
        expect("9b run が失敗なら exit 1", rc == 1 and "不合格 1" in out, out)
        # 10. verify: evidence が無い → 1。案内どおり記録を置けば → 0
        c = full(); c["recoverability"] = {"weight": "heavy", "tolerance": "RPO 24h",
                                           "checks": [{"evidence": "docs/ops/restore-drill.md"}]}
        write(t, c)
        rc, out = run(["verify", "--repo", t])
        expect("10a 記録が無いと exit 1", rc == 1 and "記録が無い" in out, out)
        os.makedirs(os.path.join(t, "docs/ops"), exist_ok=True)
        open(os.path.join(t, "docs/ops/restore-drill.md"), "w").write("復元を試した\n")
        rc, out = run(["verify", "--repo", t])
        expect("10b 案内どおり記録を置くと exit 0", rc == 0, out)
        # 11. --only heavy は既定の行の確かめを回さない
        c["availability"] = {"weight": "default", "tolerance": "x", "checks": [{"run": "exit 5"}]}
        write(t, c)
        rc, out = run(["verify", "--repo", t, "--only", "heavy"])
        expect("11 --only heavy は重い行だけ", rc == 0 and "1 件" in out, out)
        # 12. evidence はリポの外を指せない
        c = full(); c["privacy"] = {"weight": "heavy", "tolerance": "x", "checks": [{"evidence": "../x"}]}
        write(t, c)
        rc, out = run(["verify", "--repo", t])
        expect("12 リポの外の evidence は不合格", rc == 1, out)

    # 推測の印（既存のプロダクトの下書き・§21-1）
    with tempfile.TemporaryDirectory() as t:
        c = full(); c["privacy"] = {"weight": "heavy", "tolerance": "写真の位置情報は保存しない", "_inferred": True}
        write(t, c)
        rc, out = run(["check", "--repo", t])
        expect("推測の印が残ると exit 1 で特性を出す", rc == 1 and "privacy" in out and "_inferred" in out, out)
        # 案内どおり持ち主が確かめて印を外すと通る
        c["privacy"].pop("_inferred")
        write(t, c)
        rc, out = run(["check", "--repo", t])
        expect("印を外すと exit 0", rc == 0, out)
        # 印が false なら答えに数える（true の時だけ止める）
        c["privacy"]["_inferred"] = False
        write(t, c)
        rc, out = run(["check", "--repo", t])
        expect("印が false なら exit 0", rc == 0, out)

    # 13. evidence の鮮度（git の commit 日）
    with tempfile.TemporaryDirectory() as t:
        g = lambda *a, **kw: subprocess.run(["git", "-C", t] + list(a), capture_output=True, text=True, **kw)  # noqa: E731
        g("init", "-q")
        g("config", "user.email", "t@t"); g("config", "user.name", "t")
        os.makedirs(os.path.join(t, "docs/ops"))
        open(os.path.join(t, "docs/ops/drill.md"), "w").write("x\n")
        g("add", "-A")
        env = dict(os.environ, GIT_COMMITTER_DATE="2020-01-01T00:00:00", GIT_AUTHOR_DATE="2020-01-01T00:00:00")
        g("commit", "-q", "-m", "old", env=env)
        c = full(); c["recoverability"] = {"weight": "heavy", "tolerance": "x",
                                           "checks": [{"evidence": "docs/ops/drill.md", "max_age_days": 183}]}
        write(t, c)
        rc, out = run(["verify", "--repo", t])
        expect("13a 古い記録は exit 1", rc == 1 and "古い" in out, out)
        open(os.path.join(t, "docs/ops/drill.md"), "w").write("y\n")
        g("add", "-A"); g("commit", "-q", "-m", "new")
        rc, out = run(["verify", "--repo", t])
        expect("13b 確かめ直して commit すると exit 0", rc == 0, out)

    # 14. propose: 手がかりから下書き → 書き込み → 上書きしない → 埋めると check が通る
    with tempfile.TemporaryDirectory() as t:
        open(os.path.join(t, "firebase.json"), "w").write("{}")
        os.makedirs(os.path.join(t, "App"))
        open(os.path.join(t, "App/Localizable.xcstrings"), "w").write("{}")
        open(os.path.join(t, "App/Pay.swift"), "w").write("import StoreKit\nimport FirebaseAuth\n")
        rc, out = run(["propose", "--repo", t])
        expect("14a propose は JSON を出す", rc == 0, out)
        try:
            d = json.loads(out)
            ch = d["characteristics"]
            expect("14b 手がかりから提案する",
                   ch["recoverability"]["_proposed_weight"] == "heavy"
                   and ch["reliability_safety"]["_proposed_weight"] == "heavy"
                   and ch["zone_availability"]["_proposed_weight"] == "default"
                   and ch["localization"]["_proposed_weight"] == "default"
                   and ch["authorization"]["_suggested_check"].endswith('authz-test-check.py" --repo .')
                   and all(ch[i]["weight"] == "" for i in IDS) and len(ch) == len(IDS), out)
        except (ValueError, KeyError) as e:
            expect(f"14b propose の JSON が読めない: {e}", False, out)
        rc, out = run(["propose", "--repo", t, "--write"])
        expect("14c --write で下書きを置く", rc == 0 and os.path.isfile(os.path.join(t, DEFAULT_FILE)), out)
        rc, out = run(["check", "--repo", t])
        expect("14d 下書きのままでは完了条件を満たさない", rc == 1 and "0/28" in out, out)
        rc, out = run(["propose", "--repo", t, "--write"])
        expect("14e 既にある答えを上書きしない", rc == 1, out)
        with open(os.path.join(t, DEFAULT_FILE), encoding="utf-8") as fh:
            d = json.load(fh)
        for cid, e in d["characteristics"].items():
            e["weight"] = e["_proposed_weight"] or "default"
            if e["weight"] == "na":
                e["reason"] = "日本語のみ"
            else:
                e["tolerance"] = "決めた"
        with open(os.path.join(t, DEFAULT_FILE), "w", encoding="utf-8") as fh:
            json.dump(d, fh, ensure_ascii=False)
        rc, out = run(["check", "--repo", t])
        expect("14f 案内どおり埋めると check が通る", rc == 0, out)

    # 15. propose: 手がかりの無いリポでは何も重くしない・localization は na の提案
    with tempfile.TemporaryDirectory() as t:
        rc, out = run(["propose", "--repo", t])
        d = json.loads(out) if rc == 0 else {"characteristics": {}}
        ch = d["characteristics"]
        expect("15 手がかりが無ければ重いを提案しない",
               rc == 0 and not any(ch[i]["_proposed_weight"] == "heavy" for i in IDS)
               and ch["localization"]["_proposed_weight"] == "na", out)
        rc, out = run(["propose", "--repo", os.path.join(t, "nope")])
        expect("15b リポが無いと exit 2", rc == 2, out)

    # 16. catalog は 28 件
    rc, out = run(["catalog", "--json"])
    try:
        expect("16 catalog は 28 件・id が重ならない", rc == 0 and len(json.loads(out)) == 28 and len(set(IDS)) == 28, out)
    except ValueError:
        expect("16 catalog の JSON が読めない", False, out)

    total = seen[0]
    if fails:
        print(f"✗ self-test: {total} ケースのうち 不合格 {len(fails)} 件")
        for f in fails:
            print("  - " + f)
        return 1
    print(f"✓ self-test: 合格（{total} ケース・自分を子プロセスで起動して判定）")
    return 0


# ---------------------------------------------------------------- main

def main():
    if "--self-test" in sys.argv[1:]:
        return _self_test()
    ap = argparse.ArgumentParser(description="アーキテクチャ特性 28 件の下書き・答えの判定・目標の確かめ（開発標準 §21）")
    sub = ap.add_subparsers(dest="cmd")
    c = sub.add_parser("catalog"); c.add_argument("--json", action="store_true")
    p = sub.add_parser("propose"); p.add_argument("--repo", default=".")
    p.add_argument("--write", nargs="?", const=DEFAULT_FILE, default=None)
    k = sub.add_parser("check"); k.add_argument("--repo", default="."); k.add_argument("--file", default=DEFAULT_FILE)
    k.add_argument("--json", action="store_true")
    v = sub.add_parser("verify"); v.add_argument("--repo", default="."); v.add_argument("--file", default=DEFAULT_FILE)
    v.add_argument("--only", choices=["heavy"]); v.add_argument("--timeout", type=int, default=600)
    v.add_argument("--json", action="store_true")
    a = ap.parse_args()

    if a.cmd == "catalog":
        if a.json:
            print(json.dumps([{"id": i, "category": cat, "name": ja, "question": q, "standard": std, "existing_tool": tool}
                              for i, cat, ja, q, std, tool in CATALOG], ensure_ascii=False, indent=1))
        else:
            for i, cat, ja, q, std, tool in CATALOG:
                print(f"{cat}\t{i}\t{ja}\t{q}\t{std}" + (f"\t道具: {tool}" if tool else ""))
        return 0
    if a.cmd == "propose":
        if not os.path.isdir(a.repo):
            print(f"❓ リポが無い: {a.repo}", file=sys.stderr)
            return 2
        draft = propose(a.repo)
        text = json.dumps(draft, ensure_ascii=False, indent=1)
        if a.write:
            dest = os.path.join(a.repo, a.write)
            if os.path.exists(dest):
                print(f"✗ 既にある: {a.write}（答えを上書きしない。消すか別の --write の先を指定する）", file=sys.stderr)
                return 1
            os.makedirs(os.path.dirname(dest) or ".", exist_ok=True)
            with open(dest, "w", encoding="utf-8") as fh:
                fh.write(text + "\n")
            print(f"✓ 下書きを置いた: {a.write}（走査 {draft['_scanned_files']} ファイル・答えはまだ 0/{len(CATALOG)} 件）")
        else:
            print(text)
        return 0
    if a.cmd == "check":
        rc, lines, counts = check(a.repo, a.file)
        if a.json:
            print(json.dumps({"exit": rc, "counts": counts, "lines": lines}, ensure_ascii=False))
        else:
            print("\n".join(lines))
        return rc
    if a.cmd == "verify":
        rc, lines = verify(a.repo, a.file, only_heavy=a.only == "heavy", timeout=a.timeout)
        if a.json:
            print(json.dumps({"exit": rc, "lines": lines}, ensure_ascii=False))
        else:
            print("\n".join(lines))
        return rc
    ap.print_help()
    return 2


if __name__ == "__main__":
    sys.exit(main())
