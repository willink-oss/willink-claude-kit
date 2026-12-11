#!/usr/bin/env python3
"""ci-baseline-check.py — リポの CI に「既定で入れるべき検査」が配線されているかを見る（読み取りのみ）。

なぜ要るか（開発標準 §19）:
  受託プロダクト 3 本を点検したところ、テストの件数は多いのに、カバレッジの下限・鍵の混入検査・
  依存の脆弱性検査が 3 本とも CI に無く、そのことがどこにも書かれていなかった。
  「入れた」を自己申告で数えないよう、workflow の中身と自動更新の設定を機械で突き合わせる。

見るもの（§19 の項目番号）:
  F1 coverage  … カバレッジの下限で落とす設定（--coverage だけでは数えない。閾値・下限の記述が要る）
  F2 e2e       … 通しテストを CI で回している（integration_test / playwright / cypress / test:e2e / maestro /
                 名前に e2e を持つスクリプトの起動 `bash scripts/test-x-e2e.sh` 等）。
                 **モバイルの面（リポ直下か 1 段下の ios/・android/）があれば面ごとに数える**（§19-1 F2「モバイルは
                 エミュレータ上で最低 1 本の一周」）。Web の Playwright だけでは ios・android の通しテストと数えない
                 （2026-11-11 uragawa の設計レビュー quality-1: Web の Playwright でモバイルの穴が緑になった）。
                 ios = XCUITest（UITests の target・-only-testing:*UITests）/ maestro / detox / Flutter の integration_test
                 android = connectedAndroidTest（エミュレータ）/ Compose UI test・Espresso・Robolectric の名前 / maestro /
                 detox / integration_test。面を外すなら --allow e2e-ios=理由 / --allow e2e-android=理由
  F3 secrets   … 鍵の混入検査（gitleaks / trufflehog / detect-secrets）
  F4 deps      … 依存の脆弱性検査（npm|pnpm|yarn audit / osv-scanner / pip-audit / 台帳方式の自前検査）
  F4 updates   … lockfile のあるディレクトリが自動更新（.github/dependabot.yml / renovate）の対象に入っている。
                 Swift Package Manager（Package.swift の隣の Package.resolved）と Gradle（settings.gradle(.kts)・
                 gradle/libs.versions.toml の親・settings の無い単独の build.gradle(.kts)）も数える（2026-11-11 uragawa の
                 設計レビュー arch-19: iOS と Android の依存が自動更新と脆弱性の一覧の外にあった）。Xcode のプロジェクトの
                 中の Package.resolved（Package.swift が隣に無い）は Dependabot の swift が読めないので数えない

  F14 authz   … サーバーの入口（contract/openapi.*・直下の openapi.*・api/package.json・functions/package.json）が
                 在るリポは、他人の物を ID で読める・書ける穴（IDOR・BOLA）の試験の台帳を CI で検査している
                 （workflow が authz-test-check を呼ぶ・§19-6）。入口が無いリポは数えない。
                 **既にあるリポの CI を標準の改定の日に赤にしないよう、2026-12-01 までは欠けを ⚠️ で知らせるだけ**
                 （exit は変えない）。その日からは欠けとして落とす。外すなら --allow authz=理由

  R1 required … （--required / --protection を渡した時だけ）必須チェックの名前が workflow の job の
                 表示名（name: が無ければ job の id）に在る。名前を変えると、必須チェックは来ない結果を
                 待ち続け、PR が永久に BLOCKED になる（job の name を変えた PR が merge できなくなった）

判定は workflow の文字列の照合で、**実行されたかは見ない**（それは CI の結果で見る）。
対象外にしたい項目は --allow で理由つきに外す（例: --allow e2e="画面が無い"）。

exit: 0 = 全部ある（または理由つきで外した） / 1 = 欠けがある / 2 = 読めない（リポ・workflow が無い）

usage:
  ci-baseline-check.py --repo <path> [--allow ITEM=理由 ...] [--required NAME ...] [--protection FILE] [--json]
    --protection は `gh api repos/<owner>/<repo>/branches/<branch>/protection` の応答を保存した JSON
    （読むには管理者の権限が要る。取れない時は --required で名前を並べる）
  ci-baseline-check.py --self-test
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

ITEMS = {
    "coverage": ("F1", re.compile(
        r"coverageThreshold|coverage-floor|--cov-fail-under|fail_under|--coverage\.thresholds|"
        r"thresholds\s*:|min[-_]coverage|coverage[^\n]*(floor|threshold|minimum|下限)", re.I)),
    # 道具名に加えて「名前に e2e を持つスクリプトを起動している」も数える（画面の無いリポの通しテスト）。
    # e2e の語がコメントや step 名にあるだけでは数えない（起動の形 `bash|sh|python3|node <path>` を要る）
    "e2e": ("F2", re.compile(r"integration_test|playwright|cypress|test:e2e|maestro|detox|"
                             r"\b(?:bash|sh|python3?|node)\s+[^\s;|&]*e2e[^\s;|&/]*\.(?:sh|py|js|mjs|ts)\b", re.I)),
    "secrets": ("F3", re.compile(r"gitleaks|trufflehog|detect-secrets", re.I)),
    "deps": ("F4", re.compile(r"\b(npm|pnpm|yarn) audit\b|osv-scanner|pip-audit|dep-audit|govulncheck|cargo audit", re.I)),
}
# F14: サーバーの入口が在るリポだけに求める。猶予の日までは知らせるだけ（consumer は正本の main を読むので、足した日に全部の PR が止まる）
AUTHZ_RX = re.compile(r"authz-test-check")
AUTHZ_ENFORCE_FROM = datetime.date(2026, 12, 1)
SERVER_MARKS = ("contract/openapi.yaml", "contract/openapi.yml", "contract/openapi.json", "openapi.yaml", "openapi.yml",
                "openapi.json", "api/package.json", "functions/package.json")
LOCKFILES = ("package-lock.json", "pnpm-lock.yaml", "yarn.lock", "pubspec.lock", "requirements.txt",
             "poetry.lock", "go.sum", "Cargo.lock", "Gemfile.lock", "Package.resolved",
             "settings.gradle", "settings.gradle.kts", "libs.versions.toml", "build.gradle", "build.gradle.kts")
ECOSYSTEM = {"package-lock.json": "npm", "pnpm-lock.yaml": "npm", "yarn.lock": "npm", "pubspec.lock": "pub",
             "requirements.txt": "pip", "poetry.lock": "pip", "go.sum": "gomod", "Cargo.lock": "cargo",
             "Gemfile.lock": "bundler", "Package.resolved": "swift", "settings.gradle": "gradle",
             "settings.gradle.kts": "gradle", "libs.versions.toml": "gradle", "build.gradle": "gradle",
             "build.gradle.kts": "gradle"}
GRADLE_SETTINGS = ("settings.gradle", "settings.gradle.kts")
GRADLE_BUILD = ("build.gradle", "build.gradle.kts")
# 通しテスト（§19-1 F2）をモバイルの面ごとに数える。面は「リポ直下か 1 段下（apps/ios 等）の ios/・android/」で、
# 中に面の実体（Swift・Xcode・XcodeGen / Gradle・AndroidManifest）があるもの。2 段より深い所（雛形の写しなど）は数えない
MOBILE_E2E = {
    # UITests は大文字を区別する（XCUITest の target 名の慣習。小文字にすると Android の UiTest も拾う）
    "ios": re.compile(r"maestro|detox|integration_test|xcuitest|(?-i:\w*UITests?\b|XCUI)|-only-testing:\S*UITests", re.I),
    "android": re.compile(r"maestro|detox|integration_test|connected\w*AndroidTest|connectedCheck|android-emulator-runner|"
                          r"espresso|robolectric|compose[-_ ]?ui[-_ ]?test", re.I),
}
MOBILE_HINT = {"ios": "XCUITest（UITests の target）か maestro",
               "android": "エミュレータの connectedAndroidTest・Compose UI test（Robolectric）か maestro"}
MOBILE_MARK = {"ios": (".swift", ".xcodeproj", "project.yml", "Podfile"),
               "android": ("AndroidManifest.xml", "build.gradle", "build.gradle.kts")}
# .harness は CI が中に取り出す正本の checkout。その lockfile は相手のリポの物でない（2026-11-10 uragawa #17 で誤検知）
SKIP_DIRS = {"node_modules", ".git", "build", ".dart_tool", "vendor", "dist", ".next", "Pods", ".harness"}
# 手元のエージェントの worktree。中の lockfile は別ブランチの写しで、CI の checkout には無い（手元だけ F4 updates が欠けと出た）
SKIP_PATHS = (os.path.join(".claude", "worktrees"),)


def _skipped(repo, path):
    rel = os.path.relpath(path, repo)
    return any(p in SKIP_DIRS for p in rel.split(os.sep)) or \
        any(rel == sp or rel.startswith(sp + os.sep) for sp in SKIP_PATHS)


def workflow_text(repo):
    files = sorted(glob.glob(os.path.join(repo, ".github", "workflows", "*.y*ml")))
    texts = []
    for f in files:
        with open(f, encoding="utf-8", errors="replace") as fh:
            texts.append(fh.read())
    # 設定ファイル側に閾値を持つ形（jest.config の coverageThreshold・下限のファイル）も数える
    extra = []
    for pat in ("**/jest.config.*", "**/vitest.config.*", ".github/coverage-floor*", "**/.coveragerc", "**/pyproject.toml"):
        for f in glob.glob(os.path.join(repo, pat), recursive=True):
            if any(p in SKIP_DIRS for p in f.split(os.sep)) or _skipped(repo, f):
                continue
            with open(f, encoding="utf-8", errors="replace") as fh:
                extra.append(fh.read())
    return files, "\n".join(texts), "\n".join(extra)


def _rel_dir(repo, root):
    rel = os.path.relpath(root, repo)
    return "/" if rel == "." else "/" + rel.replace(os.sep, "/")


def lock_dirs(repo):
    """(dependabot の directory, ecosystem) の集合。Gradle は build の根（settings の在る所）に寄せる。"""
    out, gradle_roots, gradle_builds = set(), set(), []
    for root, dirs, names in os.walk(repo):
        dirs[:] = [d for d in dirs if d not in SKIP_DIRS and not _skipped(repo, os.path.join(root, d))]
        here = set(names)
        for n in names:
            if n not in LOCKFILES:
                continue
            d = _rel_dir(repo, root)
            if n == "Package.resolved" and "Package.swift" not in here:
                continue  # Xcode のプロジェクトの中の写し（Dependabot の swift は Package.swift の在る所しか読めない）
            if n in GRADLE_SETTINGS:
                gradle_roots.add(d)
            elif n == "libs.versions.toml":
                if os.path.basename(root) == "gradle":  # <根>/gradle/libs.versions.toml（版の一覧）は根の物
                    gradle_roots.add(_rel_dir(repo, os.path.dirname(root)))
                continue
            elif n in GRADLE_BUILD:
                gradle_builds.append(d)
                continue
            out.add((d, ECOSYSTEM[n]))
    for d in gradle_roots:
        out.add((d, "gradle"))
    for d in gradle_builds:  # settings の無い単独の build（根の下の app/ などは根に含まれる）
        if not any(d == r or d.startswith(r.rstrip("/") + "/") for r in gradle_roots):
            out.add((d, "gradle"))
    return out


def mobile_surfaces(repo):
    """リポ直下か 1 段下の ios/・android/ で、中に面の実体があるもの → {面: 相対パス}。"""
    found = {}
    cands = [repo] + [os.path.join(repo, d) for d in sorted(os.listdir(repo))
                      if os.path.isdir(os.path.join(repo, d)) and d not in SKIP_DIRS and not d.startswith(".")]
    for base in cands:
        for kind in ("ios", "android"):
            top = os.path.join(base, kind)
            if kind in found or not os.path.isdir(top):
                continue
            marks = MOBILE_MARK[kind]
            for root, dirs, names in os.walk(top):
                dirs[:] = [d for d in dirs if d not in SKIP_DIRS]
                if any(n.endswith(marks) or n in marks for n in names + dirs):
                    found[kind] = os.path.relpath(top, repo)
                    break
    return found


def update_targets(repo):
    """dependabot.yml の (directory, ecosystem)。renovate があれば全部対象とみなす。"""
    if glob.glob(os.path.join(repo, "renovate.json*")) or os.path.exists(os.path.join(repo, ".github", "renovate.json")):
        return None
    path = os.path.join(repo, ".github", "dependabot.yml")
    if not os.path.exists(path):
        return set()
    text = open(path, encoding="utf-8").read()
    targets, eco, in_list = set(), None, False

    def add(raw):
        d = raw.strip().strip("'\"").rstrip("/") or "/"
        if eco and d:
            targets.add((d if d.startswith("/") else "/" + d, eco))

    for line in text.splitlines():
        m = re.search(r'package-ecosystem:\s*"?([\w-]+)"?', line)
        if m:
            eco, in_list = m.group(1), False
        m = re.search(r'\bdirectory:\s*"?([^"\s#]+)"?', line)
        if m:
            add(m.group(1))
        # directories: ["/", "/admin"] と、次行からの - "/admin" の両方
        m = re.search(r'\bdirectories:\s*\[([^\]]*)\]', line)
        if m:
            for x in m.group(1).split(","):
                add(x)
            continue
        if re.search(r'\bdirectories:\s*$', line):
            in_list = True
            continue
        if in_list:
            m = re.match(r'\s*-\s*(\S+)', line)
            if m:
                add(m.group(1))
            else:
                in_list = False
    return targets


def job_names(repo):
    """workflow の job の表示名（name: が無ければ job の id）。matrix の ${{ }} は任意の文字列として扱う。"""
    names = []
    for f in sorted(glob.glob(os.path.join(repo, ".github", "workflows", "*.y*ml"))):
        in_jobs, cur_id, cur_name = False, None, None
        for line in open(f, encoding="utf-8", errors="replace").read().splitlines() + ["end:"]:
            if re.match(r"^\S", line):
                if cur_id:
                    names.append(cur_name or cur_id)
                cur_id, cur_name = None, None
                in_jobs = line.startswith("jobs:")
                continue
            if not in_jobs:
                continue
            m = re.match(r"^  ([\w-]+):\s*(#.*)?$", line)
            if m:
                if cur_id:
                    names.append(cur_name or cur_id)
                cur_id, cur_name = m.group(1), None
                continue
            m = re.match(r"^    name:\s*(.+?)\s*$", line)
            if m and cur_id and cur_name is None:
                cur_name = m.group(1).split(" #")[0].strip().strip("'\"")
    return names


def required_missing(required, names):
    """純関数。必須チェックの名前のうち、どの job の表示名にも当たらないもの。"""
    pats = []
    for n in names:
        parts = re.split(r"\$\{\{.*?\}\}", n)
        pats.append(re.compile("^" + ".+".join(re.escape(p) for p in parts) + "(?: \\(.+\\))?$"))
    return [r for r in required if not any(p.match(r) for p in pats)]


def required_from_protection(path):
    d = json.load(open(path, encoding="utf-8"))
    rsc = d.get("required_status_checks", d)
    out = set(rsc.get("contexts") or [])
    out |= {c["context"] for c in rsc.get("checks") or [] if isinstance(c, dict) and c.get("context")}
    return sorted(out)


def e2e_state(repo, wf, generic_hit, allow):
    """§19-1 F2 を面ごとに。面 = 全体（Web とその他）＋ 見つかったモバイルの面。どれか 1 つでも欠けて外していなければ missing。"""
    mobiles = mobile_surfaces(repo)
    mob_hit = {k: bool(MOBILE_E2E[k].search(wf)) for k in mobiles}
    if "e2e" in allow:
        return "allowed", f"⏭ F2 e2e — 対象外: {allow['e2e']}"
    rows = [("全体（Web とその他）", generic_hit or any(mob_hit.values()), None)]
    rows += [(f"{k}（{mobiles[k]}）", mob_hit[k], f"e2e-{k}") for k in sorted(mobiles)]
    miss = 0
    detail = []
    for name, ok, akey in rows:
        if ok:
            detail.append(f"     ✅ {name}")
        elif akey and akey in allow:
            detail.append(f"     ⏭ {name} — 対象外: {allow[akey]}")
        else:
            miss += 1
            hint = "" if akey is None else (
                f"（Web の Playwright はこの面の通しテストと数えない。{MOBILE_HINT[akey[4:]]} を CI で回すか、--allow "
                f"{akey}=理由）")
            detail.append(f"     ❌ {name}{hint}")
    state = "missing" if miss else "ok"
    head = f"{'❌' if miss else '✅'} F2 e2e — 面 {len(rows)} 個のうち通しテストの無い面 {miss}"
    return state, head + ("\n" + "\n".join(detail) if mobiles or miss else "")


def server_entrances(repo):
    return [m for m in SERVER_MARKS if os.path.isfile(os.path.join(repo, *m.split("/")))]


def authz_state(repo, wf, allow, today):
    marks = server_entrances(repo)
    if not marks:
        return "n/a", "⏭ F14 authz — サーバーの入口が無い（数えない）"
    if AUTHZ_RX.search(wf):
        return "ok", f"✅ F14 authz — 入口の目印 {len(marks)} 個（{'・'.join(marks)}）"
    if "authz" in allow:
        return "allowed", f"⏭ F14 authz — 対象外: {allow['authz']}"
    how = ("他人の物を ID で読める・書ける穴の試験の台帳（contract/authz-matrix.json）を作り、CI で "
           "`python3 <正本>/scripts/authz-test-check.py --repo .` を回す（開発標準 §19-6。下書きは同じ道具の --init）")
    if today < AUTHZ_ENFORCE_FROM:
        return "grace", f"⚠️ F14 authz — 未配線（{AUTHZ_ENFORCE_FROM} からは欠けとして落とす）。{how}"
    return "missing", f"❌ F14 authz — {how}"


def check(repo, allow, required=(), today=None):
    files, wf, extra = workflow_text(repo)
    if not files:
        return 2, [f"❓ workflow が無い: {repo}/.github/workflows"], {}
    result, lines = {}, []
    for key, (fid, rx) in ITEMS.items():
        src = wf + ("\n" + extra if key == "coverage" else "")
        hit = bool(rx.search(src))
        if key == "coverage" and hit and not re.search(r"coverage", wf, re.I):
            hit = False  # 閾値が設定にあっても、CI で coverage を走らせていなければ効かない
        if key == "e2e":
            state, line = e2e_state(repo, wf, hit, allow)
            result[key] = state
            lines.append(line)
            continue
        state = "ok" if hit else ("allowed" if key in allow else "missing")
        result[key] = state
        mark = {"ok": "✅", "allowed": "⏭", "missing": "❌"}[state]
        lines.append(f"{mark} {fid} {key}" + (f" — 対象外: {allow[key]}" if state == "allowed" else ""))
    result["authz"], line = authz_state(repo, wf, allow, today or datetime.date.today())
    lines.append(line)
    locks, targets = lock_dirs(repo), update_targets(repo)
    if targets is None:
        result["updates"] = "ok"
        lines.append("✅ F4 updates — renovate（全体を対象とみなす）")
    else:
        uncovered = sorted(d for d in locks if d not in targets)
        state = "ok" if not uncovered else ("allowed" if "updates" in allow else "missing")
        result["updates"] = state
        mark = {"ok": "✅", "allowed": "⏭", "missing": "❌"}[state]
        lines.append(f"{mark} F4 updates — lockfile {len(locks)} か所のうち自動更新の対象外 {len(uncovered)}"
                     + ("".join(f"\n     - {d} ({e})" for d, e in uncovered) if uncovered else ""))
    if required:
        names = job_names(repo)
        miss = required_missing(required, names)
        result["required"] = "missing" if miss else "ok"
        lines.append(("❌" if miss else "✅") + f" R1 required — 必須チェック {len(required)} 本のうち job に無い名前 {len(miss)}"
                     + "".join(f"\n     - {r}（PR が永久に BLOCKED になる。job の name を戻すか、必須チェックの設定を同じ PR で直す）"
                               for r in miss))
    lines.append(f"走査: workflow {len(files)} 本・項目 {len(result)} 個・欠け {sum(v == 'missing' for v in result.values())}")
    return (1 if "missing" in result.values() else 0), lines, result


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
            open(os.path.join(d, p), "w").write(body)
        return d

    def launch(repo, *extra):
        return subprocess.run([sys.executable, os.path.abspath(__file__), "--repo", repo, *extra],
                              capture_output=True, text=True)

    # F14: サーバーの入口が在るリポだけに求める。猶予の日までは知らせるだけ・その日からは落とす
    srv = {".github/workflows/ci.yml": "run: npx vitest run --coverage --coverage.thresholds.lines=80\nrun: npx playwright test\n"
                                      "run: gitleaks dir .\nrun: npm audit\n",
           ".github/dependabot.yml": 'updates:\n  - package-ecosystem: "npm"\n    directory: "/api"\n',
           "api/package.json": "{}", "api/package-lock.json": "{}", "contract/openapi.yaml": "openapi: 3.1.0\n"}
    r = launch(make(srv), "--today", "2026-11-30")
    expect("F14: 入口が在って未配線でも、猶予の日までは知らせるだけ（exit 0・⚠️）", r.returncode == 0 and "⚠️ F14 authz" in r.stdout)
    r = launch(make(srv), "--today", "2026-12-01")
    expect("F14: 猶予の日からは欠けとして落とす", r.returncode == 1 and "❌ F14 authz" in r.stdout and "--init" in r.stdout)
    wired = {**srv, ".github/workflows/ci.yml": srv[".github/workflows/ci.yml"]
             + "run: python3 .harness/scripts/authz-test-check.py --repo .\n"}
    expect("F14: 案内どおり CI で authz-test-check を回せば通る", launch(make(wired), "--today", "2026-12-01").returncode == 0)
    expect("F14: 理由つきで外せば通る（--allow authz=理由）",
           launch(make(srv), "--today", "2026-12-01", "--allow", "authz=外に出ない社内の道具").returncode == 0)
    no_srv = {k: v for k, v in srv.items() if k not in ("api/package.json", "contract/openapi.yaml")}
    r = launch(make(no_srv), "--today", "2026-12-01")
    expect("F14: サーバーの入口が無いリポは数えない", r.returncode == 0 and "⏭ F14 authz" in r.stdout)

    full = make({
        ".github/workflows/ci.yml": "run: flutter test --coverage && python3 .github/scripts/coverage-floor.py lcov 31\n"
                                   "run: flutter test integration_test\nrun: gitleaks dir .\nrun: npm audit --omit=dev\n",
        ".github/dependabot.yml": 'updates:\n  - package-ecosystem: "pub"\n    directory: "/"\n'
                                  '  - package-ecosystem: "npm"\n    directory: "/functions"\n',
        "pubspec.lock": "", "functions/package-lock.json": "{}",
    })
    expect("全部あれば exit 0（本体を起動）", launch(full).returncode == 0)

    bare = make({".github/workflows/ci.yml": "run: flutter test\n", "pubspec.lock": ""})
    r = launch(bare)
    expect("何も無ければ exit 1", r.returncode == 1)
    expect("欠けを項目名で出す", all(k in r.stdout for k in ("F1 coverage", "F3 secrets", "F4 deps")))

    only_flag = make({".github/workflows/ci.yml": "run: flutter test --coverage\nrun: gitleaks dir .\nrun: osv-scanner\nrun: playwright test\n",
                      ".github/dependabot.yml": 'updates:\n  - package-ecosystem: "pub"\n    directory: "/"\n', "pubspec.lock": ""})
    expect("--coverage だけでは下限ありと数えない", "❌ F1 coverage" in launch(only_flag).stdout)

    cfg = make({".github/workflows/ci.yml": "run: npx jest --coverage\nrun: gitleaks dir .\nrun: npm audit\nrun: npx playwright test\n",
                "functions/jest.config.js": "module.exports={coverageThreshold:{global:{lines:36}}}",
                ".github/dependabot.yml": 'updates:\n  - package-ecosystem: "npm"\n    directory: "/functions"\n',
                "functions/package-lock.json": "{}"})
    expect("jest.config の coverageThreshold は下限として数える", launch(cfg).returncode == 0)

    gap = make({".github/workflows/ci.yml": "run: x --coverage --cov-fail-under=60\nrun: gitleaks\nrun: pip-audit\nrun: playwright\n",
                ".github/dependabot.yml": 'updates:\n  - package-ecosystem: "pub"\n    directory: "/"\n',
                "pubspec.lock": "", "functions/package-lock.json": "{}"})
    r = launch(gap)
    expect("自動更新の対象外の lockfile を挙げる", r.returncode == 1 and "/functions (npm)" in r.stdout)

    multi = make({".github/workflows/ci.yml": "run: x --cov-fail-under=60 --coverage\nrun: gitleaks\nrun: npm audit\nrun: playwright\n",
                  ".github/dependabot.yml": 'updates:\n  - package-ecosystem: npm\n    directories: ["/", "/admin"]\n'
                                            '  - package-ecosystem: npm\n    directories:\n      - "/functions"\n    schedule: {}\n',
                  "package-lock.json": "{}", "admin/package-lock.json": "{}", "functions/package-lock.json": "{}"})
    expect("directories（配列・複数行）も対象として読む", launch(multi).returncode == 0)

    script_e2e = {".github/dependabot.yml": 'updates:\n  - package-ecosystem: "pip"\n    directory: "/"\n', "requirements.txt": "",
                  ".github/workflows/ci.yml": "run: coverage run x && coverage report --fail-under=60 # coverage floor\n"
                                              "run: gitleaks git .\nrun: osv-scanner scan source -r .\n"}
    words = make({**script_e2e, ".github/workflows/ci.yml": script_e2e[".github/workflows/ci.yml"]
                   + "# e2e は後で足す\n- name: e2e (todo)\n  run: bash scripts/unit.sh\n"})
    expect("e2e の語がコメントと step 名にあるだけでは数えない", "❌ F2 e2e" in launch(words).stdout)
    runs = make({**script_e2e, ".github/workflows/ci.yml": script_e2e[".github/workflows/ci.yml"]
                 + "run: bash scripts/test-oneshot-e2e.sh\n"})
    expect("名前に e2e を持つスクリプトの起動は通しテストとして数える", launch(runs).returncode == 0)

    nested = make({**script_e2e, ".github/workflows/ci.yml": script_e2e[".github/workflows/ci.yml"]
                   + "run: bash scripts/test-oneshot-e2e.sh\n",
                   ".harness/package-lock.json": "{}", ".harness/tools/package-lock.json": "{}"})
    expect("CI が中に取り出した正本（.harness/）の lockfile は数えない", launch(nested).returncode == 0)
    stray = make({**script_e2e, ".github/workflows/ci.yml": script_e2e[".github/workflows/ci.yml"]
                  + "run: bash scripts/test-oneshot-e2e.sh\n", "harness/package-lock.json": "{}"})
    expect("名前が似ているだけの harness/ の lockfile は数える", launch(stray).returncode == 1)

    wt = make({**script_e2e, ".github/workflows/ci.yml": script_e2e[".github/workflows/ci.yml"]
               + "run: bash scripts/test-oneshot-e2e.sh\n",
               ".claude/worktrees/agent-1/functions/package-lock.json": "{}"})
    expect("手元の .claude/worktrees/ の lockfile は数えない", launch(wt).returncode == 0)
    other = make({**script_e2e, ".github/workflows/ci.yml": script_e2e[".github/workflows/ci.yml"]
                  + "run: bash scripts/test-oneshot-e2e.sh\n", ".claude/tools/package-lock.json": "{}"})
    expect(".claude/ の worktrees 以外の lockfile は数える", launch(other).returncode == 1)

    jobs = make({**script_e2e, ".github/workflows/ci.yml": "on: push\njobs:\n  gates:\n    name: Gates\n    steps:\n"
                 "      - run: " + script_e2e[".github/workflows/ci.yml"].replace("\n", "\n      - run: ").rstrip("- run:")
                 + "      - run: bash scripts/test-oneshot-e2e.sh\n  build:\n    name: Build (${{ matrix.os }})\n"
                 "  lint:\n    runs-on: x\n"})
    expect("job の表示名・id・matrix の名前を読む",
           required_missing(["Gates", "Build (ubuntu)", "lint"], job_names(jobs)) == [])
    r = launch(jobs, "--required", "Gates", "--required", "Unit tests")
    expect("必須チェックの名前が job に無ければ exit 1 で名前を出す", r.returncode == 1 and "Unit tests" in r.stdout)
    expect("必須チェックの名前が job と一致すれば exit 0", launch(jobs, "--required", "Gates").returncode == 0)
    prot = os.path.join(jobs, "protection.json")
    open(prot, "w").write(json.dumps({"required_status_checks": {"contexts": ["Gates"], "checks": [{"context": "Gates"}]}}))
    expect("案内どおり protection の応答を保存して渡しても読める", launch(jobs, "--protection", prot).returncode == 0)

    # F4 updates: Swift Package Manager と Gradle（2026-11-11 uragawa の設計レビュー arch-19）。
    # ios/・android/ に置くとモバイルの面（F2）にもなるので、ここでは別の名前の dir に置いて F4 だけを見る
    base_wf = {".github/workflows/ci.yml": script_e2e[".github/workflows/ci.yml"] + "run: bash scripts/test-oneshot-e2e.sh\n"}
    dep_pip = 'updates:\n  - package-ecosystem: "pip"\n    directory: "/"\n'
    spm = make({**base_wf, "requirements.txt": "", ".github/dependabot.yml": dep_pip,
                "pkg/Kit/Package.swift": "// swift-tools-version: 6.0\n", "pkg/Kit/Package.resolved": "{}",
                "pkg/App.xcodeproj/project.xcworkspace/xcshareddata/swiftpm/Package.resolved": "{}"})
    r = launch(spm)
    expect("Package.swift の隣の Package.resolved を swift として数える", r.returncode == 1 and "/pkg/Kit (swift)" in r.stdout)
    expect("Xcode のプロジェクトの中の Package.resolved（Package.swift が隣に無い）は数えない", "xcodeproj" not in r.stdout)
    spm_ok = make({**base_wf, "requirements.txt": "", "pkg/Kit/Package.swift": "", "pkg/Kit/Package.resolved": "{}",
                   ".github/dependabot.yml": dep_pip + '  - package-ecosystem: "swift"\n    directory: "/pkg/Kit"\n'})
    expect("dependabot に swift を足せば通る（案内した直し方）", launch(spm_ok).returncode == 0)
    gradle = {**base_wf, "requirements.txt": "", "droid/settings.gradle.kts": "", "droid/build.gradle.kts": "",
              "droid/app/build.gradle.kts": "", "droid/gradle/libs.versions.toml": ""}
    r = launch(make({**gradle, ".github/dependabot.yml": dep_pip}))
    expect("Gradle は build の根 1 か所（settings の在る所）として数える",
           r.returncode == 1 and "/droid (gradle)" in r.stdout and "/droid/app" not in r.stdout
           and "/droid/gradle" not in r.stdout)
    expect("dependabot に gradle を足せば通る（案内した直し方）",
           launch(make({**gradle, ".github/dependabot.yml": dep_pip
                        + '  - package-ecosystem: "gradle"\n    directory: "/droid"\n'})).returncode == 0)
    lone = make({**base_wf, "requirements.txt": "", "tool/build.gradle": "", ".github/dependabot.yml": dep_pip})
    expect("settings の無い単独の build.gradle も数える", "/tool (gradle)" in launch(lone).stdout)

    # F2 e2e: モバイルの面ごと（2026-11-11 uragawa の設計レビュー quality-1）
    web_wf = "run: npx vitest run --coverage # coverage floor thresholds\nrun: gitleaks git .\nrun: npm audit\nrun: npx playwright test\n"
    mob = {".github/dependabot.yml": 'updates:\n  - package-ecosystem: "npm"\n    directory: "/web"\n', "web/package-lock.json": "{}",
           "ios/App/ContentView.swift": "", "android/app/src/main/AndroidManifest.xml": ""}
    r = launch(make({**mob, ".github/workflows/ci.yml": web_wf}))
    expect("Web の Playwright だけでは ios・android の通しテストと数えない（exit 1・面ごとに出す）",
           r.returncode == 1 and "面 3 個のうち通しテストの無い面 2" in r.stdout
           and "❌ ios（ios）" in r.stdout and "❌ android（android）" in r.stdout and "✅ 全体" in r.stdout)
    both = web_wf + "run: xcodebuild test -scheme App -only-testing:AppUITests\nrun: ./gradlew connectedDebugAndroidTest\n"
    expect("XCUITest と connectedAndroidTest を回せば通る（案内した直し方）",
           launch(make({**mob, ".github/workflows/ci.yml": both})).returncode == 0)
    ui_only = web_wf + "run: xcodebuild test -only-testing:AppUITests\n"
    r = launch(make({**mob, ".github/workflows/ci.yml": ui_only}))
    expect("iOS の UITests を Android の通しテストと数えない", r.returncode == 1 and "❌ android（android）" in r.stdout
           and "✅ ios（ios）" in r.stdout)
    expect("面を理由つきで外せば通る（--allow e2e-android=理由）",
           launch(make({**mob, ".github/workflows/ci.yml": ui_only}), "--allow", "e2e-android=画面がまだ無い").returncode == 0)
    deep = make({**script_e2e, ".github/workflows/ci.yml": script_e2e[".github/workflows/ci.yml"]
                 + "run: bash scripts/test-oneshot-e2e.sh\n", "templates/x/ios/A.swift": "", "templates/x/android/build.gradle": "",
                 ".github/dependabot.yml": script_e2e[".github/dependabot.yml"]
                 + '  - package-ecosystem: "gradle"\n    directory: "/templates/x/android"\n'})
    expect("2 段より深い ios/・android/（雛形の写し）は面と数えない", launch(deep).returncode == 0)
    r = launch(make({".github/dependabot.yml": mob[".github/dependabot.yml"], "web/package-lock.json": "{}",
                     "apps/ios/A.swift": "", ".github/workflows/ci.yml": web_wf}))
    expect("1 段下（apps/ios）も面として数える", r.returncode == 1 and "❌ ios（apps/ios）" in r.stdout)

    expect("理由つきで外せば通る（案内した代替手順）",
           launch(bare, "--allow", "coverage=x", "--allow", "e2e=x", "--allow", "secrets=x",
                  "--allow", "deps=x", "--allow", "updates=x").returncode == 0)
    expect("理由の無い --allow は受け付けない", launch(bare, "--allow", "coverage").returncode == 2)
    expect("workflow が無ければ exit 2（0 件と混ぜない）", launch(make({"README.md": ""})).returncode == 2)
    print("self-test:", "OK" if ok else "NG")
    return 0 if ok else 1


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--repo")
    ap.add_argument("--allow", action="append", default=[], help="ITEM=理由")
    ap.add_argument("--required", action="append", default=[], help="必須チェックの名前（job の表示名と照合）")
    ap.add_argument("--protection", help="gh api .../branches/<b>/protection の応答を保存した JSON")
    ap.add_argument("--json", action="store_true")
    ap.add_argument("--today", help="F14 の猶予の判定に使う日（既定: 今日・試験用）")
    ap.add_argument("--self-test", action="store_true")
    a = ap.parse_args()
    if a.self_test:
        return self_test()
    if not a.repo:
        ap.error("--repo が要る")
    try:
        today = datetime.date.fromisoformat(a.today) if a.today else datetime.date.today()
    except ValueError:
        print(f"❓ --today は YYYY-MM-DD: {a.today}")
        return 2
    allow = {}
    for x in a.allow:
        k, sep, why = x.partition("=")
        if not sep or not why.strip():
            print(f"❓ --allow は ITEM=理由 の形で書く（理由の無い除外は受け付けない）: {x}")
            return 2
        allow[k] = why.strip()
    required = list(a.required)
    if a.protection:
        try:
            required += required_from_protection(a.protection)
        except (OSError, ValueError, AttributeError) as e:
            print(f"❓ --protection を読めない: {e}")
            return 2
    rc, lines, result = check(a.repo, allow, sorted(set(required)), today)
    print(json.dumps({"exit": rc, "items": result}, ensure_ascii=False) if a.json else "\n".join(lines))
    return rc


if __name__ == "__main__":
    sys.exit(main())
