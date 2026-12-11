# =============================================================
# _strip-command.awk — Bash コマンドを「判定にかける形」へ正規化する
#   使う側: pre-bash-safety.sh（SCAN_CMD）/ core/scripts/branch-pin-guard.sh（strip_cmd）
#   入力: Bash ツールに渡る command 文字列（複数行可）/ 出力: 正規化した文字列
#
# なぜ要るか（2026-09-14〜16 に consumer 3 件から持ち帰った偽陽性と、本ファイルの欠落）:
#   hook は「引用と heredoc の中身を除いてから走査する」設計だったが、本ファイルが
#   正本にも配布物にも無く、awk が空を返して**黙って生のコマンドを走査していた**。
#   commit message・gh pr create --body・finding.py --evidence に書いた
#   「git push … main」の字面が、そのまま直 push として止められていた。
#
# 出力の約束（各パターンの正規表現はこれを前提にする）:
#   1. 引用（'…' "…" $'…'）は**引用符ごと残し**、中の空白・改行・演算子（; & | ( ) < > `）を
#      `_` に置き換えて 1 語にする。
#      → 説明文の中の語が、独立した語・独立したコマンドとして読まれない
#      → 引用しただけの本物の引数（git push origin "main"）は語として残る（判定側が引用符を外す）
#      → 引用符そのものは消さない。`-m "BRANCH_PIN_ALLOW=1"` のように
#        「引用の中にあった」ことが判定に効く箇所がある（消すと前置の許可と区別できない）
#   2. heredoc の本文は落とす。ただし**実行される本文は残す**:
#      - 同じ行にシェルが居る（`bash <<EOF` / `cat <<EOF | bash`）→ 本文をコードとして出す
#      - 区切りが引用されていない本文の $(…) / `…` → その中身だけをコードとして出す
#   3. 実行される文字列は ` ; <正規化したコード> ; ` として**別セグメントに展開する**
#      （剥がすだけだと bash -c "rm -rf /" を見逃す側に倒れる）:
#      - <shell> … -c '<code>'（bash sh zsh dash ksh mksh fish su runuser script flock npx npm pnpm）
#      - eval / watch / ssh の後ろの語（連結してコードとして読む）
#      - "…$(<code>)…" / "…`<code>`…"
#      - <shell> <<< "<code>"（here-string の本体は shell に渡る＝コード・2026-10-06）
#      - echo/printf "<code>" | <shell>（literal を shell の stdin に流す＝コード・2026-10-06）
#      - <interpreter> -c/-e "<prog>" の中の、shell を起動する呼び出しの引数だけ
#        （python/perl/ruby/node/php …。os.system / subprocess.* / exec* / system(...) 等。
#         prog 全体を shell と読むと誤検出だらけになるので、**実行される引数の文字列**に限る・2026-10-06）
#   4. コメント（語頭の # から行末）を落とす
#   5. 引用の外の演算子・改行はそのまま残す（Pattern 2 / 3 はここで区切る）
#
# 移植性: POSIX awk（macOS の BSD awk / mawk / gawk）。[[:space:]] を使わない（古い mawk が読まない）。
# 状態は再帰の深さ d ごとに大域配列へ置く（awk に閉包が無いため。呼び出し中の深さは必ず異なる）。
# =============================================================
# ⚠️ 1 文字ずつの処理に**正規表現を使わない**。macOS の awk（20200816）は split / substr を
#    バイト単位で行うのに、正規表現は UTF-8 として読む。和文の 1 バイトに gsub をかけると
#    `towc: multibyte conversion failure` で落ちる（2026-10-05 実測・commit message の「→」で落ちた）。
#    1 文字の判定は表引き（NZ / ASC）で行い、分類用の語には ASCII だけを入れる。
#    （interpreter の引数抽出 pyexec は match()/split を**文字列全体**に当てる。1 バイト片には当てない。）
BEGIN {
  RS = "\001"; SQ = sprintf("%c", 39); MAXDEPTH = 32
  for (k = 32; k < 127; k++) ASC[sprintf("%c", k)] = 1
  NZ[" "] = NZ["\t"] = NZ["\n"] = NZ["\r"] = NZ[";"] = NZ["&"] = NZ["|"] = 1
  NZ["("] = NZ[")"] = NZ["<"] = NZ[">"] = NZ["`"] = 1
}
{ BUF = (NR == 1) ? $0 : BUF RS $0 }
END { if (NR > 0) { n = split(BUF, TOP, ""); lex(TOP, n, BUF, 1, 0, "", 1, 0) } }

function out(x, d) { if (EMIT[d]) printf "%s", x }

# 引用の中の 1 文字を、区切りとして読まれない形へ
function nzc(c) { return (c in NZ) ? "_" : c }

# 分類用（bash / -c / eval / VAR= の判定）の ASCII 版。長い文字列は分類に要らない
function asc(x,   A, m, k, r) {
  if (length(x) > 64) return "?"
  m = split(x, A, ""); r = ""
  for (k = 1; k <= m; k++) r = r ((A[k] in ASC) ? A[k] : "?")
  return r
}

function wstart(d) {
  INW[d] = 1; WBUF[d] = ""; CBUF[d] = ""
  # インタプリタの -c/-e の引数（= プログラム本文）。shell コードとしてではなく、
  # 中の「shell を起動する呼び出し」の引数だけを後で抽出する（pyexec）。
  ICW[d] = (ITP[d] && PREV[d] ~ /^(-c|-e|-E|-r|-p|-pe|--eval|--exec|--print)$/) ? 1 : 0
  # code として raw を集める語: eval 等の連結 / shell の -c / shell の here-string 本体 /
  #   interpreter のプログラム本文。
  #   （echo/printf の引数は CW にしない。通常処理のまま $(…) を展開し、Pattern 0 の的も出力に残す。
  #    stdin→shell 用の raw は ISECHO 中に別建てで ECHOARG に貯める＝パイプのときだけ実行する）
  CW[d] = (JN[d] || ICW[d] || \
           (SH[d] && (HERES[d] || PREV[d] ~ /^-[A-Za-z]*c[A-Za-z]*$/))) ? 1 : 0
}

# txt: 語の分類に使う文字（引用を外した形）/ raw: コード語のときに集める文字
function wadd(d, txt, raw) {
  if (length(WBUF[d]) < 200) WBUF[d] = WBUF[d] asc(txt)
  if (CW[d]) CBUF[d] = CBUF[d] raw
}

# 新しい文字列をコードとして正規化して出す（同じ文字列の続きは lex に配列ごと渡す＝再 split しない）
function sub_lex(code, d, hdcode,   A, m) {
  if (!EMIT[d]) return
  if (d + 1 > MAXDEPTH) { printf " ; %s ; ", code; return }   # 解析しきれない深さは生のまま出す
  m = split(code, A, "")
  printf " ; "; lex(A, m, code, 1, d + 1, "", 1, hdcode); printf " ; "
}

# --- interpreter（python/perl/ruby/node/php …）の -c/-e プログラムから、shell を起動する
#     呼び出しの引数だけを取り出してコードとして出す。prog 全体を shell として読まない。 ---
# 1 つの文字列リテラルを読む。P[p] が開き引用符。中身を PYS に入れ、閉じた次の添字を返す。
function pystr(P, pn, p,   q, c) {
  q = P[p]; p++; PYS = ""
  while (p <= pn) {
    c = P[p]
    if (c == "\\") { if (p < pn) PYS = PYS P[p + 1]; p += 2; continue }
    if (c == q) { p++; break }
    PYS = PYS c; p++
  }
  return p
}

# 呼び出しの ( から始まる rest（文字配列化して解析）から、実行される shell 行を組み立てる。
#   先頭引数が [ … ] の list（argv・shell を経由しない）→ 要素を 1 語ずつ（空白は _ に畳んで）並べる
#   それ以外（os.system('…') 等の shell 文字列）→ 先頭引数の文字列リテラルを連結する
function pyargline(rest,   P, pn, i, c, mode, depth, acc, elt, r, m, k, EA) {
  pn = split(rest, P, "")
  i = 2                                         # "(" を飛ばす
  while (i <= pn && (P[i] == " " || P[i] == "\t" || P[i] == "\n")) i++
  mode = (i <= pn && P[i] == "[") ? 2 : 1       # 2 = list（argv） / 1 = shell 文字列
  if (mode == 2) i++
  depth = 1; acc = ""
  while (i <= pn && depth > 0) {
    c = P[i]
    if (c == "'" || c == "\"") {
      i = pystr(P, pn, i)
      if (mode == 2) {                          # argv 要素は 1 語に保つ（echo "git push …" を割らない）
        elt = PYS; r = ""; m = split(elt, EA, "")
        for (k = 1; k <= m; k++) r = r ((EA[k] == " " || EA[k] == "\t" || EA[k] == "\n") ? "_" : EA[k])
        acc = acc r " "
      } else acc = acc PYS                      # shell 文字列は連結（'a '+'b' → ab）
      continue
    }
    if (c == "(" || c == "[" || c == "{") { depth++; i++; continue }
    if (c == ")" || c == "]" || c == "}") { depth--; i++; continue }
    if (mode == 1 && c == "," && depth == 1) break   # shell 文字列は先頭引数だけ
    i++
  }
  return acc
}

function pyexec(prog, d,   s, pos, rest, line) {
  if (length(prog) > 100000) return             # 異常に長い本文は見ない（過検出も過剰処理もしない）
  s = " " prog                                  # 語境界の番兵
  while (match(s, /[^A-Za-z0-9_](os\.system|os\.popen|subprocess\.[A-Za-z_]+|child_process\.[A-Za-z_]+|execFileSync|execSync|execFile|spawnSync|spawn|exec|shell_exec|passthru|system|popen|qx)[ \t]*[(]/)) {
    pos = RSTART + RLENGTH - 1                   # "(" の位置
    rest = substr(s, pos, 4000)
    line = pyargline(rest)
    if (line != "") sub_lex(line, d, 0)
    s = substr(s, pos + 1)                       # "(" の次から続ける（pos >= 1 なので必ず進む）
  }
}

function wend(d,   w, b, k) {
  if (!INW[d]) return
  INW[d] = 0
  if (CW[d]) {
    if (ICW[d]) pyexec(CBUF[d], d)
    else if (JN[d]) JBUF[d] = JBUF[d] CBUF[d] " "
    else {
      sub_lex(CBUF[d], d, 0)
      if (SH[d] && PREV[d] ~ /^-[A-Za-z]*c[A-Za-z]*$/) HADC[d] = 1   # shell -c はコードを引数で受けた（stdin は実行しない）
    }
  }
  w = WBUF[d]
  if (NW[d] == 0 && w ~ /^[A-Za-z_][A-Za-z0-9_]*=/) return   # 先頭の VAR=… は語数に入れない
  NW[d]++
  b = w; while ((k = index(b, "/")) > 0) b = substr(b, k + 1)   # basename（先頭 .* の正規表現は長い語で二乗）
  if (NW[d] == 1) FW[d] = b                                 # セグメントの先頭語（stdin→shell の判定に使う）
  if (b ~ /^(bash|sh|zsh|dash|ksh|mksh|fish|su|runuser|script|flock|npx|npm|pnpm)$/) { SH[d] = 1; LSH[d] = 1 }
  if (b ~ /^(eval|watch|ssh)$/) { JN[d] = 1; LSH[d] = 1 }
  if (b ~ /^(python|python2|python3|perl|ruby|node|nodejs|php|deno|bun)$/ || b ~ /^python[0-9][0-9.]*$/) ITP[d] = 1
  if (NW[d] == 1 && (b == "echo" || b == "printf")) ISECHO[d] = 1
  HERES[d] = 0                                              # here-string 本体は直後の 1 語だけ（次の語へ波及させない）
  PREV[d] = w
}

function send(d,   code) {
  wend(d)
  if (JN[d] && JBUF[d] != "") sub_lex(JBUF[d], d, 1)
  # echo/printf の literal を bare な shell（sh/bash/…）の stdin に流すパイプ → その literal を実行する。
  #   `echo "git push origin main" | bash` / `… | sh`。-c で受けた shell（HADC）や、
  #   shell でない受け手（grep 等）には流さない。
  if (ECHOARG[d] != "" && !HADC[d] && FW[d] ~ /^(bash|sh|zsh|dash|ksh|mksh)$/) {
    code = ECHOARG[d]; ECHOARG[d] = ""; sub_lex(code, d, 0)
  }
  NW[d] = 0; SH[d] = 0; JN[d] = 0; JBUF[d] = ""; PREV[d] = ""
  ITP[d] = 0; ICW[d] = 0; ISECHO[d] = 0; HERES[d] = 0; HADC[d] = 0; FW[d] = ""
}

# 二重引用の中身を i から読み、閉じ " の位置（無ければ n+1）を返す。
#   mode 1: 中身を `_` 化して出し、$(…) / `…` はコードとして展開する（DQTXT に分類用の文字）
#   mode 2: 中身を引用を外した形で DQRAW に集める（コード語の一部）
#   mode 3: heredoc 本文。文字は出さず $(…) / `…` だけをコードとして出す。閉じ " では止まらない
#   mode 2 は 1 文字ずつ連結せず「区間」で足す（長いコード文字列で二乗にならないように）
function dq(C, n, s, i, d, mode,   c, nx, j, rs) {
  rs = i
  while (i <= n) {
    c = C[i]
    if (c == "\"" && mode != 3) break
    if (c == "\\") {
      nx = (i < n) ? C[i + 1] : ""
      if (mode == 2) { DQRAW = DQRAW substr(s, rs, i - rs); rs = i + 2 }
      if (nx == "\n") { i += 2; continue }
      if (mode == 1) { out(nzc(nx), d); if (DQN < 200) { DQTXT = DQTXT asc(nx); DQN++ } }
      else if (mode == 2) DQRAW = DQRAW ((nx == "\"" || nx == "\\" || nx == "$" || nx == "`") ? nx : "\\" nx)
      i += 2; continue
    }
    if ((c == "$" && i < n && C[i + 1] == "(") || c == "`") {
      j = (c == "`") ? i + 1 : i + 2
      if (mode == 2) {
        j = lex(C, n, s, j, d + 1, (c == "`") ? "`" : ")", 0, 0)   # 終端を探すだけ（中身は後でコードとして読む）
      } else {
        out((mode == 1) ? "\" ; " : " ; ", d)
        j = lex(C, n, s, j, d + 1, (c == "`") ? "`" : ")", EMIT[d], HDCODE[d])
        out((mode == 1) ? " ; \"" : " ; \n", d)
      }
      i = j + 1; continue
    }
    if (mode == 1) { out(nzc(c), d); if (DQN < 200) { DQTXT = DQTXT asc(c); DQN++ } }
    i++
  }
  if (mode == 2) DQRAW = DQRAW substr(s, rs, ((i <= n) ? i : n + 1) - rs)
  return (i <= n) ? i : n + 1
}

# s（C[1..n] は s を 1 文字ずつ split したもの）の i 文字目から正規化して出す。
# 止まった位置（stopch の位置、無ければ n+1）を返す。
#   stopch: "" = 末尾まで / ")" = 対応する ) / "`" = 次の `
#   emit:   0 なら何も出さずに終端だけを探す / hdcode: 1 ならこの階層の heredoc 本文はすべてコード
function lex(C, n, s, i, d, stopch, emit, hdcode,
             HB, m, ch, nx, pd, j, k, e, h, dl, qd, dash, c2, bstart, bend, hit, body) {
  EMIT[d] = emit; HDCODE[d] = hdcode
  INW[d] = 0; CW[d] = 0; WBUF[d] = ""; CBUF[d] = ""; PREV[d] = ""
  NW[d] = 0; SH[d] = 0; JN[d] = 0; JBUF[d] = ""; LSH[d] = 0; HDN[d] = 0
  ITP[d] = 0; ICW[d] = 0; ISECHO[d] = 0; HERES[d] = 0; HADC[d] = 0; FW[d] = ""; ECHOARG[d] = ""
  pd = 0
  while (i <= n) {
    ch = C[i]
    if (stopch == ")" && ch == ")" && pd == 0) { send(d); return i }
    if (stopch == "`" && ch == "`") { send(d); return i }

    if (ch == "\\") {
      nx = (i < n) ? C[i + 1] : ""
      if (nx == "\n") { i += 2; continue }            # 行継続
      if (!INW[d]) wstart(d)
      if (CW[d]) wadd(d, nx, "\\" nx)
      else { out("\\" nx, d); wadd(d, nx, "") }
      i += 2; continue
    }

    # 算術 $(( … )) / (( … )): 中の `<<` はシフトで heredoc ではない。heredoc と読むと後続の行を
    # 本文として落とす（＝見逃す側）ので、対応する )) までを**生のまま**出す（演算子も残る＝過検出側）
    if ((ch == "$" && i + 2 <= n && C[i + 1] == "(" && C[i + 2] == "(") ||
        (ch == "(" && !INW[d] && i < n && C[i + 1] == "(")) {
      j = (ch == "$") ? i + 3 : i + 2; k = 2
      while (j <= n && k > 0) { if (C[j] == "(") k++; else if (C[j] == ")") k--; j++ }
      body = substr(s, i, j - i)
      if (ch == "(") send(d)
      if (!INW[d]) wstart(d)
      if (CW[d]) wadd(d, "0", body)
      else { out(body, d); wadd(d, "0", "") }
      if (ch == "(") wend(d)
      i = j; continue
    }

    if (ch == SQ || (ch == "$" && i < n && C[i + 1] == SQ)) {
      j = (ch == SQ) ? i + 1 : i + 2
      k = j
      while (k <= n && C[k] != SQ) { if (ch == "$" && C[k] == "\\") k++; k++ }
      body = substr(s, j, k - j)
      if (!INW[d]) wstart(d)
      if (CW[d]) wadd(d, body, body)
      else {
        out(((ch == SQ) ? "" : "$") SQ, d)
        for (e = j; e < k && e <= n; e++) out(nzc(C[e]), d)
        out(SQ, d); wadd(d, body, "")
      }
      if (ISECHO[d] && !CW[d]) ECHOARG[d] = ECHOARG[d] body " "   # echo の引数の raw（stdin→shell 用）
      i = k + 1; continue
    }

    if (ch == "\"") {
      if (!INW[d]) wstart(d)
      if (CW[d]) {
        DQRAW = ""; j = dq(C, n, s, i + 1, d, 2); CBUF[d] = CBUF[d] DQRAW
      } else {
        out("\"", d); DQTXT = ""; DQN = 0; j = dq(C, n, s, i + 1, d, 1); out("\"", d)
        if (length(WBUF[d]) < 200) WBUF[d] = WBUF[d] DQTXT
        # echo の引数の raw（$(…) は字面のまま入る＝パイプ時に sub_lex で再展開される。上で既に展開済）
        if (ISECHO[d]) ECHOARG[d] = ECHOARG[d] substr(s, i + 1, j - i - 1) " "
      }
      i = j + 1; continue
    }

    if (ch == "#" && !INW[d]) {                       # コメント（行末まで）
      while (i <= n && C[i] != "\n") i++
      continue
    }

    if (ch == " " || ch == "\t" || ch == "\r") { wend(d); out(ch, d); if (ISECHO[d]) ECHOARG[d] = ECHOARG[d] " "; i++; continue }

    if (ch == "\n") {
      send(d); ECHOARG[d] = ""; out("\n", d); i++
      if (HDN[d] > 0) {
        k = i
        for (h = 1; h <= HDN[d]; h++) {
          dl = HDL[d, h]; bstart = k; hit = 0
          while (k <= n) {
            e = k; while (e <= n && C[e] != "\n") e++
            j = k
            if (HDS[d, h]) while (j < e && C[j] == "\t") j++
            if (e - j == length(dl) && substr(s, j, e - j) == dl) { hit = 1; bend = k - 1; k = e + 1; break }
            k = e + 1
          }
          if (!hit) bend = n
          if (EMIT[d] && bend >= bstart) {
            body = substr(s, bstart, bend - bstart + 1)
            if (HDCODE[d] || LSH[d]) { sub_lex(body, d, 0); out("\n", d) }
            else if (!HDQ[d, h] && (index(body, "$(") || index(body, "`"))) {
              m = split(body, HB, ""); dq(HB, m, body, 1, d, 3)
            }
          }
        }
        HDN[d] = 0; i = k
      }
      LSH[d] = 0
      continue
    }

    if (ch == "|") {
      if (i < n && C[i + 1] == "|") { send(d); ECHOARG[d] = ""; out("||", d); i += 2; continue }  # 論理 OR
      send(d); out("|", d); i++; continue                                                          # パイプ: ECHOARG は残す
    }
    if (ch == ";" || ch == "&") { send(d); ECHOARG[d] = ""; out(ch, d); i++; continue }
    if (ch == "(") { send(d); ECHOARG[d] = ""; pd++; out(ch, d); i++; continue }
    if (ch == ")") { send(d); ECHOARG[d] = ""; if (pd > 0) pd--; out(ch, d); i++; continue }
    if (ch == "`") { send(d); ECHOARG[d] = ""; out(ch, d); i++; continue }

    if (ch == "<" && i + 2 <= n && C[i + 1] == "<" && C[i + 2] == "<") {   # here-string: 本体は受け手の stdin
      wend(d); out("<<<", d); HERES[d] = 1; i += 3; continue
    }
    if (ch == "<" && i < n && C[i + 1] == "<") {      # heredoc: 区切り語を読んで行末まで待つ
      wend(d)
      j = i + 2; dash = 0
      if (j <= n && C[j] == "-") { dash = 1; j++ }
      while (j <= n && (C[j] == " " || C[j] == "\t")) j++
      dl = ""; qd = 0
      while (j <= n) {
        c2 = C[j]
        if (c2 == " " || c2 == "\t" || c2 == "\n" || c2 == ";" || c2 == "&" || c2 == "|" || c2 == "(" || c2 == ")" || c2 == "<" || c2 == ">") break
        if (c2 == SQ) { qd = 1; j++; while (j <= n && C[j] != SQ) { dl = dl C[j]; j++ } j++; continue }
        if (c2 == "\"") { qd = 1; j++; while (j <= n && C[j] != "\"") { if (C[j] == "\\") j++; dl = dl C[j]; j++ } j++; continue }
        if (c2 == "\\") { qd = 1; j++; dl = dl C[j]; j++; continue }
        dl = dl c2; j++
      }
      out(substr(s, i, j - i), d)
      if (dl != "") { HDN[d]++; HDL[d, HDN[d]] = dl; HDS[d, HDN[d]] = dash; HDQ[d, HDN[d]] = qd }
      i = j; continue
    }
    if (ch == "<" || ch == ">") { wend(d); out(ch, d); i++; continue }

    if (!INW[d]) wstart(d)
    if (CW[d]) wadd(d, ch, ch)
    else { out(ch, d); wadd(d, ch, "") }
    if (ISECHO[d] && !CW[d]) ECHOARG[d] = ECHOARG[d] ch   # 引用無しの echo 引数の raw（stdin→shell 用）
    i++
  }
  send(d)
  return n + 1
}
