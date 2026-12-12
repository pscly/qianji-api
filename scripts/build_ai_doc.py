#!/usr/bin/env python
"""把 docs/AI接入指南.md 渲染成 qianji_api/static/ai.html。

这样 /ai 页面始终和 markdown 源一致，不用手工维护两份。
改完 md 跑一次这个脚本即可。
"""

from __future__ import annotations

import html
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SRC = ROOT / "docs" / "AI接入指南.md"
DST = ROOT / "qianji_api" / "static" / "ai.html"


def esc(s: str) -> str:
    return html.escape(s, quote=False)


def inline(s: str) -> str:
    """行内：`code`、**bold**、[text](url)。"""
    s = esc(s)
    s = re.sub(r"`([^`]+)`", r"<code>\1</code>", s)
    s = re.sub(r"\*\*([^*]+)\*\*", r"<strong>\1</strong>", s)
    s = re.sub(r"\[([^\]]+)\]\(([^)]+)\)", r'<a href="\2">\1</a>', s)
    return s


def render(md: str) -> str:
    out: list[str] = []
    code: list[str] = []
    in_code = False
    in_table = False
    in_ul = False
    table_rows = 0

    def close_table() -> None:
        nonlocal in_table, table_rows
        if in_table:
            out.append("</tbody></table>")
            in_table = False
            table_rows = 0

    def close_ul() -> None:
        nonlocal in_ul
        if in_ul:
            out.append("</ul>")
            in_ul = False

    for line in md.splitlines():
        if line.strip().startswith("```"):
            if in_code:
                out.append(f"<pre>{esc(chr(10).join(code))}</pre>")
                code = []
                in_code = False
            else:
                close_table()
                close_ul()
                in_code = True
            continue
        if in_code:
            code.append(line)
            continue

        if line.startswith("|"):
            close_ul()
            cells = [c.strip() for c in line.strip().strip("|").split("|")]
            if all(re.fullmatch(r":?-{2,}:?", c) for c in cells):
                continue
            if not in_table:
                out.append("<div class='tablewrap'><table>")
                in_table = True
                table_rows = 0
            tag = "th" if table_rows == 0 else "td"
            out.append("<tr>" + "".join(f"<{tag}>{inline(c)}</{tag}>" for c in cells) + "</tr>")
            table_rows += 1
            continue
        close_table()

        if not line.strip():
            close_ul()
            continue
        if line.strip() == "---":
            close_ul()
            out.append("<hr>")
            continue

        if line.startswith("- "):
            if not in_ul:
                out.append("<ul>")
                in_ul = True
            out.append(f"<li>{inline(line[2:])}</li>")
            continue
        close_ul()

        if line.startswith("# "):
            out.append(f"<h1>{inline(line[2:])}</h1>")
        elif line.startswith("## "):
            out.append(f"<h2>{inline(line[3:])}</h2>")
        elif line.startswith("### "):
            out.append(f"<h3>{inline(line[4:])}</h3>")
        elif re.match(r"^\d+\.\s", line):
            out.append(f"<p class='step'>{inline(line)}</p>")
        else:
            out.append(f"<p>{inline(line)}</p>")

    close_ul()
    close_table()
    if in_code:
        out.append(f"<pre>{esc(chr(10).join(code))}</pre>")
    return "\n".join(out)


TEMPLATE = """<!doctype html>
<html lang="zh-CN" data-theme="light">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<meta name="color-scheme" content="light dark">
<title>给 AI 的接入指南 · 钱迹账单</title>
<style>
:root{
  --bg:#fff; --text:#171a1f; --text-2:#4b525d; --muted:#818a97;
  --line:#e6e9ee; --chip:#f1f3f7; --brand:#3b5bdb; --brand-soft:#eef2ff;
  --code-bg:#f6f8fb; --code-line:#e3e8ef; --code-text:#24292f;
  --grad:linear-gradient(135deg,#4c6ef5 0%,#7950f2 100%);
}
html[data-theme="dark"]{
  --bg:#0e1116; --text:#e8ebef; --text-2:#b3bcc9; --muted:#8792a2;
  --line:#242c36; --chip:#1d242d; --brand:#7c93f5; --brand-soft:#1b2338;
  --code-bg:#11161d; --code-line:#222b35; --code-text:#d6dde6;
}
*{box-sizing:border-box}
html,body{margin:0;padding:0}
body{background:var(--bg); color:var(--text);
  font:15px/1.75 -apple-system,BlinkMacSystemFont,"Segoe UI","Noto Sans SC",sans-serif;
  -webkit-font-smoothing:antialiased}
.wrap{max-width:860px; margin:0 auto; padding:32px 24px 100px}
.top{display:flex; align-items:center; gap:12px; margin-bottom:26px;
  padding-bottom:16px; border-bottom:1px solid var(--line); flex-wrap:wrap}
.mark{width:34px;height:34px;border-radius:10px;background:var(--grad);color:#fff;
  display:grid;place-items:center;font-weight:700;flex:0 0 auto}
.top .t{font-weight:650; font-size:15px}
.top .grow{flex:1}
.top a{font-size:13px; color:var(--brand); text-decoration:none;
  border:1px solid var(--line); border-radius:99px; padding:5px 13px}
.top a:hover{border-color:var(--brand); background:var(--brand-soft)}
h1{font-size:27px; line-height:1.3; margin:0 0 18px; letter-spacing:-.5px}
h2{font-size:20px; margin:38px 0 12px; padding-top:16px;
  border-top:1px solid var(--line); letter-spacing:-.3px}
h2:first-of-type{border-top:none; padding-top:0}
h3{font-size:16px; margin:24px 0 8px}
p{margin:10px 0; color:var(--text-2)}
p.step{margin:6px 0; color:var(--text-2)}
strong{color:var(--text); font-weight:650}
hr{border:none; border-top:1px solid var(--line); margin:30px 0}
ul{margin:10px 0; padding-left:22px; color:var(--text-2)}
li{margin:5px 0}
a{color:var(--brand); text-decoration:none}
code{font-family:ui-monospace,SFMono-Regular,Menlo,Consolas,monospace;
  background:var(--chip); padding:1.5px 6px; border-radius:5px; font-size:12.5px;
  border:1px solid var(--line)}
pre{background:var(--code-bg); border:1px solid var(--code-line); border-radius:10px;
  padding:14px 16px; overflow:auto; font-size:12.8px; line-height:1.65; margin:12px 0;
  color:var(--code-text)}
pre code{background:none; border:none; padding:0; font-size:inherit}
.tablewrap{overflow-x:auto; margin:12px 0}
table{width:100%; border-collapse:collapse; font-size:13.5px}
th,td{padding:8px 12px; border-bottom:1px solid var(--line); text-align:left; vertical-align:top}
th{color:var(--muted); font-weight:650; font-size:12px; text-transform:uppercase; letter-spacing:.5px}
tr:last-child td{border-bottom:none}
@media (max-width:640px){
  .wrap{padding:20px 16px 80px}
  h1{font-size:22px}
  pre{font-size:12px; padding:12px}
}
</style>
</head>
<body>
<div class="wrap">
  <div class="top">
    <div class="mark">钱</div>
    <div class="t">给 AI 的接入指南</div>
    <div class="grow"></div>
    <a href="/api">API 参考</a>
    <a href="/">账单台</a>
  </div>
%%BODY%%
</div>
<script>
// 跟随系统主题；点 mark 切换
const root = document.documentElement;
const saved = localStorage.getItem("qj-theme");
if (saved) root.setAttribute("data-theme", saved);
else if (window.matchMedia("(prefers-color-scheme: dark)").matches) root.setAttribute("data-theme", "dark");
document.querySelector(".mark").style.cursor = "pointer";
document.querySelector(".mark").onclick = () => {
  const next = root.getAttribute("data-theme") === "dark" ? "light" : "dark";
  root.setAttribute("data-theme", next);
  localStorage.setItem("qj-theme", next);
};
</script>
</body>
</html>
"""


def main() -> None:
    md = SRC.read_text(encoding="utf-8")
    body = render(md)
    DST.write_text(TEMPLATE.replace("%%BODY%%", body), encoding="utf-8")
    print(f"已生成 {DST}（{len(body)} 字节正文）")


if __name__ == "__main__":
    main()
