#!/usr/bin/env python3
"""authz-test-check.py — 他人の物を ID で読める・書ける穴（IDOR・BOLA）を、試験で塞いでいるかを見る（読み取りのみ）。

なぜ要るか（開発標準 §19-6）:
  外に出るシステムで一番多い事故は「ログインはしているが、他人の物の番号を入れると読める・書ける」こと
  （IDOR = Insecure Direct Object Reference・BOLA = Broken Object Level Authorization。OWASP API Security の 1 番目）。
  認証の試験（無しなら 401）だけでは見つからない。**入口を 1 つ足した時に、分類も試験も無いまま出る**のを機械で止める。

見るもの（台帳 = 既定は contract/authz-matrix.json）:
  A1 分類    … 走査で見つけた入口（約束のファイルの operation・コードのルート）が、全部台帳に載っている。
               台帳に在るのに走査に無い行（消した入口の残り）も落とす（台帳をコードに合わせ続ける）
  A2 理由    … 利用者の物を扱わない入口（public / caller / machine）には理由 why が要る
  A3 3 層    … 利用者の物を扱う入口（self / owner / role）には、単体 unit・結合 integration・通し e2e の
               3 層とも「他人・役の足りない人が断られる」試験が在る（file が在り、marker の文字が中に在る）。
               machine は unit だけ（資格の無い呼び出しが 401）
  A4 飛ばし  … marker の行が skip / todo / only の試験でない（書いたが回っていない試験を数えない）
  A5 例外    … 層を今は持てない時は waiver（理由 why と 30 日以内の期限 until）。期限切れ・理由なし・30 日より先は落とす

  access の語彙:
    public  誰でも呼べる（確かめ無し）            caller  正規のアプリ・自社のサーバーだけ（利用者の物は扱わない）
    machine 定期実行などの機械だけ                self    呼んだ本人の物だけ（だれの物かは資格から決め、要求の ID を使わない）
    owner   要求の ID で物を指す（持ち主かをサーバーが確かめる）   role  役で分ける（管理画面など）

判定は「ファイルが在る・文字が在る」までで、**試験の中身が正しいか・CI で回ったかは見ない**（中身はレビュー、実行は CI の結果で見る）。

exit: 0 = 全部そろっている / 1 = 欠けがある（走査 0 件も欠け） / 2 = 読めない（台帳・約束のファイルが無い）

usage:
  authz-test-check.py --repo <path> [--matrix contract/authz-matrix.json] [--today YYYY-MM-DD] [--json]
  authz-test-check.py --repo <path> --init [--openapi FILE] [--routes GLOB[=PREFIX] ...]   # 台帳の下書きを標準出力へ
  authz-test-check.py --self-test
"""

import argparse
import datetime
import glob
import json
import os
import re
import subprocess
import sys
import tempfile

DEFAULT_MATRIX = os.path.join("contract", "authz-matrix.json")
ACCESS = ("public", "caller", "machine", "self", "owner", "role")
NEED_WHY = ("public", "caller", "machine")
LAYERS = {"self": ("unit", "integration", "e2e"), "owner": ("unit", "integration", "e2e"),
          "role": ("unit", "integration", "e2e"), "machine": ("unit",)}
METHODS = ("get", "post", "put", "patch", "delete")
WAIVER_MAX_DAYS = 30
ROUTE_RX = re.compile(r"\b\w+\.(get|post|put|patch|delete)\(\s*[\"'`](/[^\"'`]*)[\"'`]")
SKIP_RX = re.compile(r"\b(?:x?it|test|describe)\.(?:skip|todo|only)\b|\bx(?:it|describe)\(|@Disabled|@Ignore|XCTSkip")


class Unreadable(Exception):
    pass


def norm(route):
    """比べる形。`:id` と `{id}` を同じに読み、名前の違いは見ない（約束とコードで名前が違ってよい）。"""
    method, _, path = route.strip().partition(" ")
    path = re.sub(r":[A-Za-z_]\w*|\{[^}]*\}", "{}", path.strip())
    if len(path) > 1:
        path = path.rstrip("/")
    return f"{method.upper()} {path}"


def show(route):
    method, _, path = route.strip().partition(" ")
    return f"{method.upper()} {re.sub(r':([A-Za-z_][A-Za-z0-9_]*)', r'{\1}', path.strip())}"


def load_openapi(path):
    if not os.path.isfile(path):
        raise Unreadable(f"約束のファイルが無い: {path}")
    text = open(path, encoding="utf-8").read()
    if path.endswith(".json"):
        try:
            doc = json.loads(text)
        except ValueError as e:
            raise Unreadable(f"約束のファイルを JSON として読めない: {path}（{e}）") from e
    else:
        try:
            import yaml  # noqa: PLC0415 — YAML の時だけ要る
        except ImportError as e:
            raise Unreadable("PyYAML が無いので YAML を読めない（pip install pyyaml か、JSON に変換した仕様を discover に書く）") from e
        try:
            doc = yaml.safe_load(text)
        except yaml.YAMLError as e:
            raise Unreadable(f"約束のファイルを YAML として読めない: {path}（{e}）") from e
    paths = doc.get("paths") if isinstance(doc, dict) else None
    if not isinstance(paths, dict):
        raise Unreadable(f"約束のファイルに paths が無い: {path}")
    out = []
    for p, ops in paths.items():
        if isinstance(ops, dict):
            out.extend(f"{m.upper()} {p}" for m in METHODS if m in ops)
    return out


def discover(repo, sources):
    """(見つけた入口の一覧, 走査したファイルの数)。同じ入口が 2 つの出所に在っても 1 つに数える。"""
    found, files = {}, 0
    for i, s in enumerate(sources):
        kind = s.get("kind") if isinstance(s, dict) else None
        if kind == "openapi":
            routes = load_openapi(os.path.join(repo, str(s.get("file", ""))))
            files += 1
        elif kind in ("routes", "regex"):
            hits = sorted(glob.glob(os.path.join(repo, str(s.get("glob", ""))), recursive=True))
            if not hits:
                raise Unreadable(f"discover[{i}] の glob に当たるファイルが無い: {s.get('glob')}（消したなら台帳からも外す）")
            routes = []
            if kind == "regex":
                try:
                    rx = re.compile(str(s.get("pattern", "")))
                except re.error as e:
                    raise Unreadable(f"discover[{i}] の pattern が正規表現として読めない（{e}）") from e
                if rx.groups != 1 or "{1}" not in str(s.get("format", "")):
                    raise Unreadable(f"discover[{i}]（regex）は、括弧 1 つの pattern と、{{1}} を含む format（例: \"CALL {{1}}\"）が要る")
            for f in hits:
                text = open(f, encoding="utf-8", errors="replace").read()
                files += 1
                if kind == "routes":
                    routes.extend(f"{m.upper()} {s.get('prefix', '')}{p}" for m, p in ROUTE_RX.findall(text))
                else:
                    routes.extend(str(s["format"]).replace("{1}", g) for g in rx.findall(text))
        else:
            raise Unreadable(f"discover[{i}] の kind は openapi・routes・regex のどれか: {kind!r}")
        for r in routes:
            found.setdefault(norm(r), show(r))
    return found, files


def check_waiver(w, today):
    """問題の文（無ければ None）。"""
    if not isinstance(w, dict) or not str(w.get("why", "")).strip():
        return "waiver に理由 why が無い"
    try:
        until = datetime.date.fromisoformat(str(w.get("until", "")))
    except ValueError:
        return "waiver の期限 until が YYYY-MM-DD でない"
    if until < today:
        return f"waiver の期限が切れた（{until}）。試験を足すか、理由を書き直して期限を延ばす"
    if (until - today).days > WAIVER_MAX_DAYS:
        return f"waiver の期限が {WAIVER_MAX_DAYS} 日より先（{until}）"
    return None


def check_layer(repo, tests, layer, today):
    """(状態, 問題の一覧)。状態は ok / waived / missing。"""
    spec = tests.get(layer) if isinstance(tests, dict) else None
    if isinstance(spec, dict) and "waiver" in spec:
        bad = check_waiver(spec["waiver"], today)
        return ("missing", [f"{layer}: {bad}"]) if bad else ("waived", [])
    if not isinstance(spec, list) or not spec:
        return "missing", [f"{layer}: 試験が書かれていない（{{\"file\": …, \"marker\": …}} を 1 つ以上。今は持てないなら waiver に理由と期限）"]
    problems = []
    for t in spec:
        file, marker = (str(t.get("file", "")), str(t.get("marker", ""))) if isinstance(t, dict) else ("", "")
        if not file or not marker.strip():
            problems.append(f"{layer}: file と marker の両方が要る")
            continue
        path = os.path.join(repo, file)
        if not os.path.isfile(path):
            problems.append(f"{layer}: 試験のファイルが無い: {file}")
            continue
        lines = [ln for ln in open(path, encoding="utf-8", errors="replace").read().splitlines() if marker in ln]
        if not lines:
            problems.append(f"{layer}: {file} に marker の文字が無い: {marker}")
        elif all(SKIP_RX.search(ln) for ln in lines):
            problems.append(f"{layer}: {file} の「{marker}」は飛ばしている試験（skip・todo・only）。回る試験にする")
    return ("missing", problems) if problems else ("ok", [])


def check(repo, matrix_path, today):
    """(exit, 行の一覧, 数)。"""
    if not os.path.isfile(matrix_path):
        return 2, [f"❓ 台帳が無い: {matrix_path}",
                   f"   下書きを作る: authz-test-check.py --repo {repo} --init --openapi <約束のファイル> > {DEFAULT_MATRIX}"], {}
    try:
        matrix = json.load(open(matrix_path, encoding="utf-8"))
    except ValueError as e:
        return 2, [f"❓ 台帳を JSON として読めない: {matrix_path}（{e}）"], {}
    sources, entries = matrix.get("discover"), matrix.get("entries")
    if not isinstance(sources, list) or not sources or not isinstance(entries, list):
        return 2, [f"❓ 台帳に discover（1 つ以上）と entries（配列）が要る: {matrix_path}"], {}
    try:
        found, files = discover(repo, sources)
    except Unreadable as e:
        return 2, [f"❓ {e}"], {}
    lines, bad = [], 0
    if not found:
        return 1, [f"❌ 走査したファイル {files} 本から入口が 1 つも見つからない（0 件は正常でなく異常。discover の書き方を確かめる）"], {}

    by_route, dup = {}, []
    for e in entries:
        key = norm(str(e.get("route", ""))) if isinstance(e, dict) else ""
        if key in by_route:
            dup.append(key)
        else:
            by_route[key] = e
    for key in sorted(set(dup)):
        bad += 1
        lines.append(f"❌ A1 {key} — 台帳に 2 行ある（1 つの入口は 1 行）")

    unclassified = sorted(k for k in found if k not in by_route)
    for key in unclassified:
        bad += 1
        lines.append(f"❌ A1 {found[key]} — 台帳に無い入口。entries に 1 行足し、access を {'・'.join(ACCESS)} から選ぶ")
    stale = sorted(k for k in by_route if k not in found)
    for key in stale:
        bad += 1
        lines.append(f"❌ A1 {key or '（route が空）'} — 台帳に在るが、走査では見つからない（消した入口なら行を消す）")

    guarded = complete = waived = 0
    for key in sorted(k for k in by_route if k in found):
        e, problems = by_route[key], []
        access = e.get("access")
        if access not in ACCESS:
            problems.append(f"access は {'・'.join(ACCESS)} のどれか（今: {access!r}）")
        elif access in NEED_WHY and not str(e.get("why", "")).strip():
            problems.append(f"access={access} には理由 why が要る（なぜ利用者の物を扱わないと言えるか）")
        if access in LAYERS:
            if access != "machine":
                guarded += 1
            states = []
            for layer in LAYERS[access]:
                state, ps = check_layer(repo, e.get("tests"), layer, today)
                states.append(state)
                problems.extend(ps)
            if access != "machine" and not problems:
                complete += 1
                waived += "waived" in states
        if problems:
            bad += 1
            lines.append(f"❌ {found[key]}（{access}）" + "".join(f"\n     - {p}" for p in problems))
    counts = {"files": files, "routes": len(found), "classified": len(found) - len(unclassified), "stale": len(stale),
              "guarded": guarded, "complete": complete, "waived": waived, "problems": bad}
    lines.append(f"{'❌' if bad else '✅'} 走査: ファイル {files} 本・入口 {len(found)} 個のうち台帳に在る {counts['classified']}・"
                 f"利用者の物を扱う入口（self・owner・role）{guarded} 個のうち 3 層そろい {complete}（うち期限つきの例外あり {waived}）・"
                 f"欠け {bad}")
    return (1 if bad else 0), lines, counts


def init(repo, openapi, routes):
    sources = ([{"kind": "openapi", "file": openapi}] if openapi else [])
    for r in routes:
        g, _, prefix = r.partition("=")
        sources.append({"kind": "routes", "glob": g, **({"prefix": prefix} if prefix else {})})
    if not sources:
        raise Unreadable("--init には --openapi か --routes が 1 つ以上要る")
    found, _ = discover(repo, sources)
    return {
        "_why": "入口ごとに「だれが呼べるか」と「他人が断られる試験」を持つ台帳（開発標準 §19-6）。"
                "access を TODO から public・caller・machine・self・owner・role に直す。判定は authz-test-check.py",
        "discover": sources,
        "entries": [{"route": found[k], "access": "TODO"} for k in sorted(found)],
    }


def self_test():
    ok = True

    def expect(name, cond):
        nonlocal ok
        print(("✅ " if cond else "❌ ") + name)
        ok = ok and cond

    def make(files):
        d = tempfile.mkdtemp()
        for p, body in files.items():
            os.makedirs(os.path.dirname(os.path.join(d, p)) or d, exist_ok=True)
            open(os.path.join(d, p), "w", encoding="utf-8").write(body if isinstance(body, str) else json.dumps(body, ensure_ascii=False))
        return d

    def launch(repo, *extra):
        return subprocess.run([sys.executable, os.path.abspath(__file__), "--repo", repo, "--today", "2026-11-17", *extra],
                              capture_output=True, text=True)

    spec = {"openapi": "3.1.0", "paths": {"/v1/meta": {"get": {}}, "/v1/me/records": {"get": {}, "post": {}},
                                         "/v1/orders/{orderId}": {"get": {}, "parameters": []}}}
    src = 'app.get("/v1/meta", h);\napp.get("/v1/orders/:id", h);\napp.post("/jobs/weekly", h);\n'
    admin = 'app.use("*", auth);\napp.get("/items", h);\napp.put("/items/:id/state", h);\n'
    t = {"unit": [{"file": "api/test/me.test.ts", "marker": "ほかの人の記録は読めない"}],
         "integration": [{"file": "api/test-emulator/store.test.ts", "marker": "人ごとに分かれている"}],
         "e2e": [{"file": "e2e/authz.spec.ts", "marker": "他人の注文の番号を入れても 404"}]}
    tests = {"api/test/me.test.ts": 'it("ほかの人の記録は読めない", () => {});\nit("資格の無い呼び出しは 401", () => {});\n',
             "api/test-emulator/store.test.ts": 'it("人ごとに分かれている", () => {});\n',
             "e2e/authz.spec.ts": 'test("他人の注文の番号を入れても 404", async () => {});\n'}
    discover_cfg = [{"kind": "openapi", "file": "contract/openapi.json"}, {"kind": "routes", "glob": "api/src/app.ts"},
                    {"kind": "routes", "glob": "api/src/admin.ts", "prefix": "/admin/v1"}]

    def entries(**over):
        base = {
            "GET /v1/meta": {"access": "caller", "why": "公開の中身だけ"},
            "GET /v1/me/records": {"access": "self", "tests": t},
            "POST /v1/me/records": {"access": "self", "tests": t},
            "GET /v1/orders/{orderId}": {"access": "owner", "tests": t},
            "POST /jobs/weekly": {"access": "machine", "why": "定期実行だけ",
                                  "tests": {"unit": [{"file": "api/test/me.test.ts", "marker": "資格の無い呼び出しは 401"}]}},
            "GET /admin/v1/items": {"access": "role", "tests": t},
            "PUT /admin/v1/items/{id}/state": {"access": "role", "tests": t},
        }
        base.update(over)
        return [{"route": r, **v} for r, v in base.items() if v is not None]

    def repo(ents, extra=None, cfg=None):
        files = {"contract/openapi.json": spec, "api/src/app.ts": src, "api/src/admin.ts": admin, **tests,
                 DEFAULT_MATRIX: {"discover": cfg or discover_cfg, "entries": ents}}
        files.update(extra or {})
        return make(files)

    good = launch(repo(entries()))
    expect("全部そろえば exit 0（本体を起動）", good.returncode == 0)
    expect("分母つきで出す（入口 7 個・利用者の物を扱う 5 個のうち 5）",
           "入口 7 個のうち台帳に在る 7" in good.stdout and "5 個のうち 3 層そろい 5" in good.stdout)
    expect("約束の {orderId} とコードの :id は同じ入口と読む（2 行を求めない）", "A1" not in good.stdout)

    r = launch(repo(entries(**{"POST /v1/me/records": None})))
    expect("台帳に無い入口は exit 1（入口を足して分類を忘れた）", r.returncode == 1 and "POST /v1/me/records — 台帳に無い入口" in r.stdout)
    r = launch(repo(entries(**{"DELETE /v1/gone": {"access": "public", "why": "x"}})))
    expect("走査に無い行（消した入口の残り）は exit 1", r.returncode == 1 and "走査では見つからない" in r.stdout)
    r = launch(repo(entries() + [{"route": "GET /v1/meta", "access": "public", "why": "x"}]))
    expect("同じ入口が 2 行あれば exit 1", r.returncode == 1 and "2 行ある" in r.stdout)
    r = launch(repo(entries(**{"GET /v1/meta": {"access": "caller"}})))
    expect("利用者の物を扱わない入口に理由が無ければ exit 1", r.returncode == 1 and "理由 why" in r.stdout)
    r = launch(repo(entries(**{"GET /v1/meta": {"access": "TODO"}})))
    expect("下書きの TODO のままは exit 1", r.returncode == 1 and "access は" in r.stdout)

    no_e2e = {k: v for k, v in t.items() if k != "e2e"}
    r = launch(repo(entries(**{"GET /v1/orders/{orderId}": {"access": "owner", "tests": no_e2e}})))
    expect("3 層のうち通し（e2e）が無ければ exit 1", r.returncode == 1 and "e2e: 試験が書かれていない" in r.stdout)
    r = launch(repo(entries(**{"GET /v1/orders/{orderId}": {"access": "owner"}})))
    expect("試験が 1 つも無ければ 3 層とも欠けと出す", r.returncode == 1 and r.stdout.count("試験が書かれていない") == 3)
    r = launch(repo(entries(), {"e2e/authz.spec.ts": 'test("別の試験", async () => {});\n'}))
    expect("marker の文字が試験に無ければ exit 1（試験を消した・名前を変えた）", r.returncode == 1 and "marker の文字が無い" in r.stdout)
    r = launch(repo(entries(), {"e2e/authz.spec.ts": 'test.skip("他人の注文の番号を入れても 404", async () => {});\n'}))
    expect("飛ばしている試験（skip）は数えない", r.returncode == 1 and "飛ばしている試験" in r.stdout)
    gone = repo(entries())
    os.remove(os.path.join(gone, "api/test-emulator/store.test.ts"))
    r = launch(gone)
    expect("試験のファイルが無ければ exit 1", r.returncode == 1 and "試験のファイルが無い" in r.stdout)
    r = launch(repo(entries(**{"POST /jobs/weekly": {"access": "machine", "why": "定期実行だけ"}})))
    expect("機械の入口は unit だけを求める（無ければ exit 1）", r.returncode == 1 and r.stdout.count("試験が書かれていない") == 1)

    def waived(until, why="画面がまだ無い"):
        w = {**no_e2e, "e2e": {"waiver": {"why": why, "until": until}}}
        return launch(repo(entries(**{"GET /v1/orders/{orderId}": {"access": "owner", "tests": w}})))

    r = waived("2026-12-10")
    expect("理由と 30 日以内の期限の例外は通る（例外ありと数える）", r.returncode == 0 and "期限つきの例外あり 1" in r.stdout)
    expect("期限の切れた例外は exit 1", waived("2026-11-16").returncode == 1)
    expect("30 日より先の期限は exit 1", waived("2026-12-18").returncode == 1)
    expect("理由の無い例外は exit 1", waived("2026-12-10", why=" ").returncode == 1)

    expect("台帳が無ければ exit 2（0 件と言わない）", launch(make({"api/src/app.ts": src})).returncode == 2)
    r = launch(repo([], cfg=[{"kind": "routes", "glob": "api/src/empty.ts"}], extra={"api/src/empty.ts": "// まだ無い\n"}))
    expect("走査して入口が 0 個は exit 1（異常）", r.returncode == 1 and "1 つも見つからない" in r.stdout)
    expect("glob に当たるファイルが無ければ exit 2", launch(repo(entries(), cfg=[{"kind": "routes", "glob": "nope/*.ts"}])).returncode == 2)
    expect("知らない kind は exit 2", launch(repo(entries(), cfg=[{"kind": "magic"}])).returncode == 2)

    fn = make({"functions/src/index.ts": "export const placeOrder = defineCallable(x);\nexport const getOrder = defineCallable(y);\n",
               **tests, DEFAULT_MATRIX: {
                   "discover": [{"kind": "regex", "glob": "functions/src/index.ts", "pattern": r"export const (\w+) = defineCallable",
                                 "format": "CALL {1}"}],
                   "entries": [{"route": "CALL placeOrder", "access": "self", "tests": t},
                               {"route": "CALL getOrder", "access": "owner", "tests": t}]}})
    expect("ルートでない入口（callable）も regex で数えられる", launch(fn).returncode == 0)

    # 止まった時の案内に従うと通る: 台帳が無い → --init で下書き → そのままは赤 → 分類と試験を書くと緑
    bare = make({"contract/openapi.json": spec, "api/src/app.ts": src, **tests})
    first = launch(bare)
    draft = launch(bare, "--init", "--openapi", "contract/openapi.json", "--routes", "api/src/app.ts")
    expect("台帳が無い時の案内に --init が出て、--init は下書きを出す",
           "--init" in first.stdout and draft.returncode == 0 and '"access": "TODO"' in draft.stdout)
    os.makedirs(os.path.join(bare, "contract"), exist_ok=True)
    open(os.path.join(bare, DEFAULT_MATRIX), "w", encoding="utf-8").write(draft.stdout)
    expect("下書きのままは exit 1（分類していない）", launch(bare).returncode == 1)
    m = json.loads(draft.stdout)
    fill = {e["route"]: e for e in entries()}
    m["entries"] = [fill[e["route"]] for e in m["entries"]]
    open(os.path.join(bare, DEFAULT_MATRIX), "w", encoding="utf-8").write(json.dumps(m, ensure_ascii=False))
    expect("案内どおり分類と試験を書くと exit 0", launch(bare).returncode == 0)
    expect("--init に出所が無ければ exit 2", launch(bare, "--init").returncode == 2)
    expect("--json で数を出す", json.loads(launch(repo(entries()), "--json").stdout)["counts"]["routes"] == 7)

    print("self-test: " + ("ok" if ok else "FAILED"))
    return 0 if ok else 1


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--repo")
    ap.add_argument("--matrix", help=f"台帳（既定: <repo>/{DEFAULT_MATRIX}）")
    ap.add_argument("--today", help="期限の判定に使う日（既定: 今日・試験用）")
    ap.add_argument("--init", action="store_true")
    ap.add_argument("--openapi")
    ap.add_argument("--routes", action="append", default=[], help="GLOB か GLOB=PREFIX")
    ap.add_argument("--json", action="store_true")
    ap.add_argument("--self-test", action="store_true")
    a = ap.parse_args()
    if a.self_test:
        return self_test()
    if not a.repo or not os.path.isdir(a.repo):
        print(f"❓ リポが無い: {a.repo}")
        return 2
    if a.init:
        try:
            print(json.dumps(init(a.repo, a.openapi, a.routes), ensure_ascii=False, indent=2))
        except Unreadable as e:
            print(f"❓ {e}", file=sys.stderr)
            return 2
        return 0
    try:
        today = datetime.date.fromisoformat(a.today) if a.today else datetime.date.today()
    except ValueError:
        print(f"❓ --today は YYYY-MM-DD: {a.today}")
        return 2
    rc, lines, counts = check(a.repo, a.matrix or os.path.join(a.repo, DEFAULT_MATRIX), today)
    if a.json:
        print(json.dumps({"exit": rc, "counts": counts, "lines": lines}, ensure_ascii=False))
    else:
        print("\n".join(lines))
    return rc


if __name__ == "__main__":
    sys.exit(main())
