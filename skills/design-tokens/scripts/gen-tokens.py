#!/usr/bin/env python3
"""デザイントークン（tokens.json）から Swift・Kotlin・CSS を作る（正本・design-tokens skill）。

  new-app の雛形（templates/native-web-hono/scripts/gen-tokens.py）は、この道具の名前を埋めた写し。
  ここでは名前を引数（--prefix / --css-name / --android-package）で受ける。

  作る:        python3 gen-tokens.py --tokens tokens.json --out out
  ずれの検査:  python3 gen-tokens.py --tokens tokens.json --out out --check
  自己試験:    python3 gen-tokens.py --self-test

exit 0 = 作った / 差 0。exit 1 = 生成物と定義がずれている。exit 3 = 定義が読めない・値が不正（不明を合格にしない）。
値は直さない。読めない値は名前つきで止める。夜の表示は作らない（開発標準 §17-3・最初は明るい表示で固定）。
"""
import argparse
import json
import re
import sys
import tempfile
from pathlib import Path

# 生成物の型名・置き場の名前。雛形では new-app が文字列で埋める所を、ここでは引数で受ける
NAMES = {"pascal": "App", "css": "app", "package": "com.example.app"}


def outputs():
    return {
        "swift": f"ios/{NAMES['pascal']}Tokens.swift",
        "kotlin": f"android/{NAMES['pascal']}Tokens.kt",
        "css": f"web/{NAMES['css']}-tokens.css",
    }


def named(text):
    """型名と package の印を、引数で受けた名前に置き換える。"""
    return text.replace("__PASCAL__", NAMES["pascal"]).replace("__PACKAGE__", NAMES["package"])
APP_GROUP = "アプリ"
WEB_GROUPS = ("Web", "メール")
# アプリに要らない大きさ（Web と動画だけの値）
APP_SKIP_SIZE = ("web-", "reel-", "reading-max")
SWIFT_WEIGHT = {400: ".regular", 500: ".medium", 600: ".semibold", 700: ".bold"}
ROLE = {"heading": "heading", "body": "body", "body-app": "body", "num": "num"}

HEX = re.compile(r"^#[0-9A-Fa-f]{6}$")
PX = re.compile(r"^(\d+(?:\.\d+)?)px$")
EM = re.compile(r"^(-?\d+(?:\.\d+)?)em$")
SHADOW = re.compile(
    r"^(-?\d+(?:\.\d+)?)(?:px)? (-?\d+(?:\.\d+)?)(?:px)? (\d+(?:\.\d+)?)(?:px)?(?: (-?\d+(?:\.\d+)?)(?:px)?)? "
    r"rgba\((\d+), (\d+), (\d+), (0|1|0?\.\d+)\)$"
)


class TokenError(Exception):
    pass


def num(x):
    """4.0 を 4 に、1.45 はそのまま。"""
    f = float(x)
    return str(int(f)) if f == int(f) else repr(f)


def px(name, value):
    if isinstance(value, bool) or not isinstance(value, str):
        raise TokenError(f"{name}: 長さは文字列の px で書く（今の値 {value!r}）")
    m = PX.match(value)
    if not m:
        raise TokenError(f"{name}: px の長さとして読めない（今の値 {value!r}）")
    return float(m.group(1))


def load(path):
    try:
        t = json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError) as e:
        raise TokenError(f"定義が読めない: {path}（{e}）")
    try:
        themes = [x["id"] for x in t["color"]["themes"]]
        if themes != ["light"]:
            raise TokenError(f"テーマは light だけにする（今は {themes}）。夜の表示は 2 段階目で足す")
        colors = []
        for c in t["color"]["tokens"]:
            v = c["value"]
            if not isinstance(v, str) or not HEX.match(v):
                raise TokenError(f"色 {c['name']}: #RRGGBB として読めない（今の値 {v!r}）")
            colors.append((c["name"], v.upper(), c.get("usage", "")))
        spaces = [(s["name"], px(s["name"], s["value"]), s.get("usage", "")) for s in t["spacing"]["tokens"]]
        radii = [(s["name"], px(s["name"], s["value"]), s.get("usage", "")) for s in t["radius"]["tokens"]]
        sizes = [(s["name"], px(s["name"], s["value"]), s.get("usage", "")) for s in t["size"]["tokens"]]
        shadows = []
        for s in t["shadow"]["tokens"]:
            layers = []
            for part in re.split(r",\s*(?![^()]*\))", s["value"]):
                m = SHADOW.match(part.strip())
                if not m:
                    raise TokenError(f"影 {s['name']}: 層として読めない（{part!r}）")
                x, y, blur, spread, r, g, b, a = m.groups()
                layers.append((float(x), float(y), float(blur), float(spread or 0), int(r), int(g), int(b), float(a)))
            shadows.append((s["name"], layers, s["value"], s.get("usage", "")))
        families = t["type"]["families"]
        groups = []
        for g in t["type"]["groups"]:
            styles = []
            for s in g["styles"]:
                fam = s.get("family", g.get("family"))
                if fam not in families:
                    raise TokenError(f"文字 {s['name']}: 書体の役 {fam!r} が families に無い")
                w = s["fontWeight"]
                if isinstance(w, bool) or w not in SWIFT_WEIGHT:
                    raise TokenError(f"文字 {s['name']}: 太さは 400・500・600・700 のどれか（今の値 {w!r}）")
                lh = s["lineHeight"]
                if isinstance(lh, bool) or not isinstance(lh, (int, float)) or not 0.8 <= lh <= 3:
                    raise TokenError(f"文字 {s['name']}: 行の高さは倍率で書く（今の値 {lh!r}）")
                ls = s.get("letterSpacing", "0em")
                m = EM.match(ls) if isinstance(ls, str) else None
                if not m:
                    raise TokenError(f"文字 {s['name']}: 字間は em で書く（今の値 {ls!r}）")
                styles.append({
                    "name": s["name"], "size": px(s["name"], s["fontSize"]), "lh": float(lh), "weight": w,
                    "family": fam, "ls": float(m.group(1)), "usage": s.get("usage", ""),
                })
            groups.append((g["name"], styles))
    except (KeyError, TypeError) as e:
        raise TokenError(f"定義の形が違う: {e!r}")
    names = [c[0] for c in colors] + [s[0] for s in spaces + radii + sizes] + [s[0] for s in shadows]
    dup = sorted({n for n in names if names.count(n) > 1})
    if dup:
        raise TokenError(f"同じ名前が 2 回ある: {dup}")
    if not colors or not groups:
        raise TokenError("色か文字が 0 件（定義が空）")
    return {
        "name": t.get("name", ""), "version": t.get("version", ""), "colors": colors, "spaces": spaces,
        "radii": radii, "sizes": sizes, "shadows": shadows, "families": families, "groups": groups,
    }


def camel(name, upper=False):
    parts = re.split(r"[-_.]", name)
    out = parts[0] + "".join(p[:1].upper() + p[1:] for p in parts[1:])
    return out[:1].upper() + out[1:] if upper else out


def short(name, prefix):
    """space-16 → s16、radius-2 → r2。"""
    return prefix + name.split("-", 1)[1]


def header(t, mark):
    return (
        f"{mark} 生成物。手で直さない。元は design/tokens.json（{t['name']} v{t['version']}）。\n"
        f"{mark} 作り直し: python3 gen-tokens.py --tokens tokens.json --out <置き場>\n"
        f"{mark} 表示は明るい表示で固定（開発標準 §17-3）。夜の表示の値は 2 段階目で足す。\n"
    )


def app_sizes(t, android=False):
    """アプリで使う大きさ。押せる大きさの下限は、iOS が tap-min、Android が tap-min-android を tapMin の名前で持つ。"""
    out = []
    for name, v, usage in t["sizes"]:
        if name.startswith(APP_SKIP_SIZE):
            continue
        if name == ("tap-min" if android else "tap-min-android"):
            continue
        out.append(("tap-min" if name == "tap-min-android" else name, v, usage))
    if "tap-min" not in [n for n, _, _ in out]:
        raise TokenError("押せる大きさの下限（tap-min / tap-min-android）が無い")
    return out


def app_styles(t):
    for name, styles in t["groups"]:
        if name == APP_GROUP:
            return styles
    raise TokenError(f"文字の組「{APP_GROUP}」が無い")


def gen_swift(t):
    o = [header(t, "//"), "import SwiftUI\n"]
    o.append("/// 色。値はすべて sRGB。色で当たり外れや良し悪しを分けない。\npublic enum __PASCAL__Color {")
    for name, v, usage in t["colors"]:
        r, g, b = (int(v[i:i + 2], 16) for i in (1, 3, 5))
        o.append(f"    /// {usage}（{v}）")
        o.append(f"    public static let {camel(name)} = Color(.sRGB, red: {r} / 255, green: {g} / 255, blue: {b} / 255, opacity: 1)")
    o.append("}\n\n/// 余白（pt）。\npublic enum __PASCAL__Space {")
    for name, v, usage in t["spaces"]:
        o.append(f"    /// {usage}\n    public static let {short(name, 's')}: CGFloat = {num(v)}")
    o.append("}\n\n/// 角の丸み（pt）。\npublic enum __PASCAL__Radius {")
    for name, v, usage in t["radii"]:
        o.append(f"    /// {usage}\n    public static let {short(name, 'r')}: CGFloat = {num(v)}")
    o.append("}\n\n/// 大きさ（pt）。\npublic enum __PASCAL__Size {")
    for name, v, usage in app_sizes(t):
        o.append(f"    /// {usage}\n    public static let {camel(name)}: CGFloat = {num(v)}")
    o.append("}\n")
    o.append("/// 書体の役。heading は Shippori Mincho、num は Geist、body は端末の標準。\n"
             "public enum __PASCAL__FontRole: Sendable { case heading, body, num }\n")
    o.append("/// 文字の 1 段。size は基準の大きさで、画面では Dynamic Type に合わせて拡大する。\n"
             "public struct __PASCAL__TextStyle: Sendable {\n"
             "    public let size: CGFloat\n    public let lineHeightMultiple: CGFloat\n    public let weightValue: Int\n"
             "    public let role: __PASCAL__FontRole\n    public let trackingEm: CGFloat\n\n"
             "    public var weight: Font.Weight {\n        switch weightValue {\n        case 700: return .bold\n"
             "        case 600: return .semibold\n        case 500: return .medium\n        default: return .regular\n        }\n    }\n}\n")
    o.append("/// アプリの文字。\npublic enum __PASCAL__Type {")
    for s in app_styles(t):
        o.append(f"    /// {s['usage']}")
        o.append(
            f"    public static let {camel(s['name'].removeprefix('app-'))} = __PASCAL__TextStyle("
            f"size: {num(s['size'])}, lineHeightMultiple: {num(s['lh'])}, weightValue: {s['weight']}, "
            f"role: .{ROLE[s['family']]}, trackingEm: {num(s['ls'])})"
        )
    o.append("}\n")
    o.append("/// 影の 1 層。SwiftUI の shadow は広がり（spread）を持たないので、値はそのまま持ち、描く側で扱う。\n"
             "public struct __PASCAL__ShadowLayer: Sendable {\n"
             "    public let x: CGFloat\n    public let y: CGFloat\n    public let blur: CGFloat\n    public let spread: CGFloat\n"
             "    public let color: Color\n}\n")
    o.append("/// 影。\npublic enum __PASCAL__Shadow {")
    for name, layers, _raw, usage in t["shadows"]:
        o.append(f"    /// {usage}\n    public static let {camel(name.removeprefix('shadow-'))}: [__PASCAL__ShadowLayer] = [")
        for x, y, blur, spread, r, g, b, a in layers:
            o.append(f"        __PASCAL__ShadowLayer(x: {num(x)}, y: {num(y)}, blur: {num(blur)}, spread: {num(spread)}, "
                     f"color: Color(.sRGB, red: {r} / 255, green: {g} / 255, blue: {b} / 255, opacity: {a!r})),")
        o.append("    ]")
    o.append("}")
    return "\n".join(o) + "\n"


def gen_kotlin(t):
    o = [header(t, "//"), "package __PACKAGE__.design\n",
         "import androidx.compose.ui.graphics.Color\nimport androidx.compose.ui.text.font.FontWeight\n"
         "import androidx.compose.ui.unit.Dp\nimport androidx.compose.ui.unit.TextUnit\n"
         "import androidx.compose.ui.unit.dp\nimport androidx.compose.ui.unit.em\nimport androidx.compose.ui.unit.sp\n"]
    o.append("/** 色。色で当たり外れや良し悪しを分けない。Dynamic Color は使わない。 */\nobject __PASCAL__Color {")
    for name, v, usage in t["colors"]:
        o.append(f"    /** {usage}（{v}） */\n    val {camel(name, True)} = Color(0xFF{v[1:]})")
    o.append("}\n\n/** 余白。 */\nobject __PASCAL__Space {")
    for name, v, usage in t["spaces"]:
        o.append(f"    /** {usage} */\n    val {short(name, 'S')}: Dp = {num(v)}.dp")
    o.append("}\n\n/** 角の丸み。 */\nobject __PASCAL__Radius {")
    for name, v, usage in t["radii"]:
        o.append(f"    /** {usage} */\n    val {short(name, 'R')}: Dp = {num(v)}.dp")
    o.append("}\n\n/** 大きさ。 */\nobject __PASCAL__Size {")
    for name, v, usage in app_sizes(t, android=True):
        o.append(f"    /** {usage} */\n    val {camel(name, True)}: Dp = {num(v)}.dp")
    o.append("}\n")
    o.append("/** 書体の役。Heading は Shippori Mincho、Num は Geist、Body は端末の標準。 */\n"
             "enum class __PASCAL__FontRole { Heading, Body, Num }\n")
    o.append("/** 文字の 1 段。size は sp なので端末の文字サイズの設定に追従する。 */\n"
             "data class __PASCAL__TextSpec(\n    val size: TextUnit,\n    val lineHeight: TextUnit,\n    val weight: FontWeight,\n"
             "    val role: __PASCAL__FontRole,\n    val letterSpacing: TextUnit,\n)\n")
    o.append("/** アプリの文字。 */\nobject __PASCAL__Type {")
    for s in app_styles(t):
        o.append(f"    /** {s['usage']} */")
        o.append(
            f"    val {camel(s['name'].removeprefix('app-'), True)} = __PASCAL__TextSpec("
            f"{num(s['size'])}.sp, {s['lh']!r}.em, FontWeight.W{s['weight']}, "
            f"__PASCAL__FontRole.{ROLE[s['family']].capitalize()}, {s['ls']!r}.em)"
        )
    o.append("}\n")
    o.append("/** 影の 1 層。Compose の shadow は層を重ねられないので、値はそのまま持ち、描く側で扱う。 */\n"
             "data class __PASCAL__ShadowLayer(val x: Dp, val y: Dp, val blur: Dp, val spread: Dp, val color: Color)\n")
    o.append("/** 影。 */\nobject __PASCAL__Shadow {")
    for name, layers, _raw, usage in t["shadows"]:
        o.append(f"    /** {usage} */\n    val {camel(name.removeprefix('shadow-'), True)} = listOf(")
        for x, y, blur, spread, r, g, b, a in layers:
            argb = f"0x{round(a * 255):02X}{r:02X}{g:02X}{b:02X}"
            o.append(f"        __PASCAL__ShadowLayer(({num(x)}).dp, ({num(y)}).dp, ({num(blur)}).dp, ({num(spread)}).dp, Color({argb})),")
        o.append("    )")
    o.append("}")
    return "\n".join(o) + "\n"


def gen_css(t):
    o = [header(t, "/*").replace("\n", " */\n"), ":root {", "  color-scheme: light;"]
    for name, v, usage in t["colors"]:
        o.append(f"  --tk-{name}: {v}; /* {usage} */")
    for role, stack in t["families"].items():
        o.append(f"  --tk-font-{role}: {stack};")
    for name, v, _ in t["spaces"] + t["radii"]:
        o.append(f"  --tk-{name}: {num(v)}px;")
    for name, v, _ in t["sizes"]:
        if name.startswith("reel-") or name == "tap-min-android":
            continue
        o.append(f"  --tk-size-{name}: {num(v)}px;")
    for name, _layers, raw, _ in t["shadows"]:
        o.append(f"  --tk-{name}: {raw};")
    o.append("}\n")
    for gname, styles in t["groups"]:
        if gname not in WEB_GROUPS:
            continue
        o.append(f"/* {gname} の文字 */")
        for s in styles:
            ls = f" letter-spacing: {s['ls']!r}em;" if s["ls"] else ""
            o.append(
                f".tk-text-{s['name']} {{ font-family: var(--tk-font-{s['family']}); font-size: {num(s['size'])}px; "
                f"line-height: {num(s['lh'])}; font-weight: {s['weight']};{ls} }}"
            )
        o.append("")
    return "\n".join(o).rstrip("\n") + "\n"


def render(tokens_path):
    t = load(tokens_path)
    files = {outputs()["swift"]: named(gen_swift(t)), outputs()["kotlin"]: named(gen_kotlin(t)), outputs()["css"]: gen_css(t)}
    app = len(app_styles(t))
    web = sum(len(s) for n, s in t["groups"] if n in WEB_GROUPS)
    summary = (f"色 {len(t['colors'])}・余白 {len(t['spaces'])}・角 {len(t['radii'])}・大きさ {len(t['sizes'])}・"
               f"影 {len(t['shadows'])}・文字 アプリ {app} と Web/メール {web}（全 {sum(len(s) for _, s in t['groups'])} 段のうち）")
    return files, summary


def write(tokens_path, out):
    files, summary = render(tokens_path)
    for rel, text in files.items():
        p = Path(out) / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(text, encoding="utf-8")
    print(f"gen-tokens: {len(files)} ファイルを作った（{summary}）")
    return 0


def check(tokens_path, out):
    files, summary = render(tokens_path)
    bad = []
    for rel, text in files.items():
        p = Path(out) / rel
        if not p.is_file():
            bad.append(f"{rel}: 生成物が無い")
        elif p.read_text(encoding="utf-8") != text:
            bad.append(f"{rel}: 定義から作り直すと差が出る（作り忘れか、手で直した跡）")
    if bad:
        for b in bad:
            print(f"❌ gen-tokens --check: {b}", file=sys.stderr)
        print(f"gen-tokens --check: {len(files)} ファイルのうち {len(bad)} ファイルがずれている。"
              f"直し方: 値は tokens.json で変え、--check を外して作り直す", file=sys.stderr)
        return 1
    print(f"gen-tokens --check: {len(files)} ファイルのうち差 0（{summary}）")
    return 0


def self_test(real_tokens):
    """block と pass の両側に加えて、案内どおり作り直すと通ることを確かめる。"""
    base = json.loads(Path(real_tokens).read_text(encoding="utf-8"))
    results = []

    def case(label, want, fn):
        try:
            got = fn()
        except TokenError:
            got = 3
        results.append((label, want, got))

    with tempfile.TemporaryDirectory() as d:
        d = Path(d)
        tok = d / "tokens.json"
        out = d / "out"

        def put(obj):
            tok.write_text(json.dumps(obj, ensure_ascii=False), encoding="utf-8")

        def mutated(fn):
            obj = json.loads(json.dumps(base))
            fn(obj)
            return obj

        put(base)
        case("作る", 0, lambda: write(tok, out))
        case("作った直後は差 0", 0, lambda: check(tok, out))
        (out / outputs()["css"]).write_text((out / outputs()["css"]).read_text(encoding="utf-8").replace("#273E6A", "#000000"), encoding="utf-8")
        case("生成物を手で直すと赤", 1, lambda: check(tok, out))
        case("案内どおり作り直す", 0, lambda: write(tok, out))
        case("作り直すと差 0", 0, lambda: check(tok, out))
        put(mutated(lambda o: o["color"]["tokens"][0].__setitem__("value", "#000000")))
        case("定義だけ変えて作り直さないと赤", 1, lambda: check(tok, out))
        (out / outputs()["swift"]).unlink()
        put(base)
        case("生成物が 1 つ無いと赤", 1, lambda: check(tok, out))
        put(mutated(lambda o: o["color"]["tokens"][0].__setitem__("value", "red")))
        case("色の名前は直さず止める", 3, lambda: check(tok, out))
        put(mutated(lambda o: o["type"]["groups"][0]["styles"][0].__setitem__("fontWeight", True)))
        case("太さに true は直さず止める", 3, lambda: check(tok, out))
        put(mutated(lambda o: o["color"]["themes"].append({"id": "dark", "name": "夜"})))
        case("夜のテーマを足すと止める", 3, lambda: check(tok, out))
        put(mutated(lambda o: o["color"].__setitem__("tokens", [])))
        case("色が 0 件は止める", 3, lambda: check(tok, out))
        tok.write_text("{", encoding="utf-8")
        case("壊れた JSON は止める", 3, lambda: check(tok, out))

    fails = [r for r in results if r[1] != r[2]]
    for label, want, got in results:
        print(f"{'✓' if want == got else '❌'} {label}: 期待 {want}・結果 {got}", file=sys.stderr)
    print(f"gen-tokens --self-test: {len(results)} 件のうち不一致 {len(fails)} 件")
    return 1 if fails else 0


def main():
    here = Path(__file__).resolve().parent
    ap = argparse.ArgumentParser()
    ap.add_argument("--tokens", default=str(here.parent / "examples" / "tokens.json"))
    ap.add_argument("--out", default=str(here / "out"))
    ap.add_argument("--check", action="store_true")
    ap.add_argument("--self-test", action="store_true")
    ap.add_argument("--prefix", default=NAMES["pascal"], help="Swift・Kotlin の型名の頭（例: Shop → ShopColor）")
    ap.add_argument("--css-name", default=NAMES["css"], help="CSS のファイル名の頭（例: shop → web/shop-tokens.css）")
    ap.add_argument("--android-package", default=NAMES["package"], help="Kotlin の package（末尾に .design を足す）")
    a = ap.parse_args()
    NAMES.update(pascal=a.prefix, css=a.css_name, package=a.android_package)
    try:
        if a.self_test:
            return self_test(a.tokens)
        return check(a.tokens, a.out) if a.check else write(a.tokens, a.out)
    except TokenError as e:
        print(f"❗ gen-tokens: {e}", file=sys.stderr)
        return 3


if __name__ == "__main__":
    sys.exit(main())
