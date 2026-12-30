#!/usr/bin/env python3
"""Attach a local wangliwrite editor to a new article. Never start the server.

Usage: python scripts/attach_editor.py ARTICLE_DIR --port 8850
The optional --editor-root should point to a trusted local wangliwrite install.
"""
import argparse
import html
import json
from html.parser import HTMLParser
from pathlib import Path
import re
import subprocess
import sys
import tempfile

SOURCE = ("文章.md", "公众号正文.html", "文章分析.json")
OUTPUT = ("editor.html", "editor_server.py", "编辑器连接.json", "在线编辑/文章分析.json")


class Pictures(HTMLParser):
    """Recover only safe dimensions since the editor drops inline styles."""
    def __init__(self, root):
        super().__init__()
        self.root = root
        self.rules = {}

    def handle_starttag(self, tag, attrs):
        if tag != "img":
            return
        attrs = dict(attrs)
        src = attrs.get("src") or ""
        path = self.root / src
        if (not re.fullmatch(r"配图/[\w .()/-]+\.(?i:jpe?g|webp|png|gif)", src)
                or any(part in ("", ".", "..") for part in src.split("/"))
                or not path.resolve().is_relative_to(self.root / "配图")
                or not path.is_file()):
            raise ValueError(f"配图文件缺失或路径不安全：{src}")
        sizes = {}
        for declaration in (attrs.get("style") or "").lower().split(";"):
            name, _, value = declaration.partition(":")
            name, value = name.strip(), value.strip()
            if name not in ("width", "max-width"):
                continue
            number = re.fullmatch(r"(\d{1,5}(?:\.\d{1,4})?)(%|px)", value)
            if number and 0 < float(number[1]) <= (100 if number[2] == "%" else 20000):
                sizes[name] = value
        if sizes:
            if sizes.get("width", "").endswith("px"):
                sizes["width"] = "min(100%," + sizes["width"] + ")"
            style = ";".join(f"{key}:{val}" for key, val in sorted(sizes.items()))
            if self.rules.setdefault(src, style) != style:
                raise ValueError(f"同一张配图有不同显示尺寸，请另存一份后再试：{src}")

    def css(self):
        return "".join(f'#body img[src="/{src}"]{{{style}}}\n'
                       for src, style in self.rules.items())


CSS = """
main{max-width:672px;padding:0 0 64px}
body{font-family:system-ui,"PingFang SC","Microsoft YaHei",sans-serif}
#title{__TITLE_ALIGN__margin:20px 16px;font-weight:700;font-family:inherit;
 font-size:24px;line-height:1.45;text-wrap:balance;overflow-wrap:anywhere}
#body,#body p,#body div{font-size:15px;color:#333;__BODY_TYPE__;text-align:left}
#body{padding:0 16px;overflow-wrap:anywhere}
#body p,#body div{margin:8px 0 16px}
#body h2,#body h2:first-of-type,#body h2:last-of-type,#body h2:has(+h3),#body h3,#body h4{
 color:#3fa080;font-size:18px;font-weight:700;line-height:1.55;__HEADING_TYPE__;margin:32px 0 14px}
#body h2+h3{margin-top:0}
#body a{letter-spacing:0;color:#286e59;border:0;text-decoration:underline;text-underline-offset:3px}
#body p>a:only-child{display:block;text-wrap:balance}
#body img{display:block;width:100%;max-width:640px;height:auto;border-radius:9px;margin:auto;box-sizing:border-box}
#body img[src$=".gif" i]{width:50%;max-width:260px}
#body p:has(>img){margin:18px 0 6px}
#body p:has(>em:only-child),#body p:has(>em:only-child) em{
 font:inherit;font-size:13px;line-height:1.65;color:#666;letter-spacing:.25px;text-align:center;font-style:normal}
#body p:has(>em:only-child){margin:6px 0 18px}
#body>section>section:last-child>p:first-child{margin-top:32px}
#viewMode,.tag,.paragraph-jump,.overview-section-title,.overview-brief h3{color:#24745c}
.overview-top,#viewMode{border-color:#3fa080}
#mobileAuthor{display:none}
body.reading{background:#f4f7f6}
body.reading .article-overview,body.reading .hint,body.reading header>:not(#viewMode){display:none}
body.reading header{justify-content:center}
body.reading main{max-width:390px;padding:1px 0 44px;margin:16px auto}
body.reading #mobileAuthor{display:block;font-size:14px;margin:0 16px 24px;color:#537998}
body.reading #title{font-size:22px}
@media(max-width:500px){header{gap:5px}header button{font-size:12px;padding:5px 7px}
 #title,body.reading #title{font-size:clamp(18px,5.6vw,22px)}body.reading main{margin:0 auto}}
"""
SWITCH = """
<script>
(() => {
 const toggle = document.getElementById("viewMode");
 const fields = ["title", "body"].map(id => document.getElementById(id));
 let editY = 0;
 toggle.onclick = async () => {
   if (fields[1].hidden || busy || uploading) return;
   if (dirty) { await save(); if (dirty) return; }
   const top = window.scrollY;
   const reading = document.body.classList.toggle("reading");
   if (reading) editY = top;

   fields.forEach(el => el.contentEditable = String(!reading));
   toggle.textContent = reading ? "返回编辑" : "手机预览";
   toggle.setAttribute("aria-pressed", String(reading));
   window.scrollTo(0, reading ? 0 : editY);
 };
 for (const event of ["drop", "paste"]) document.addEventListener(event, e => {
   if (document.body.classList.contains("reading")) { e.preventDefault(); e.stopPropagation(); }
 }, true);
})();
</script>
"""

TITLE = r"""
title.replaceChildren();
for (const part of data.title.split(/((?<![\w-])[a-zA-Z][a-zA-Z0-9]{0,7}-[0-9][a-zA-Z0-9.]{0,7})/).entries()){
  const [i, text] = part;
  if (i % 2 === 0) title.append(text);
  else {
    const span = document.createElement('span');
    span.style.whiteSpace = 'nowrap';
    span.textContent = text;
    title.append(span);
  }
}
"""


def once(text, before, after):
    if text.count(before) != 1:
        raise ValueError(f"本地编辑器模板不兼容，请核对版本。未能唯一定位 {before!r}")
    return text.replace(before, after)


def editor_css(account):
    qshu = account.strip() == "Q叔未来事务所"
    css = once(CSS, "__TITLE_ALIGN__", "text-align:left;" if qshu else "")
    css = once(css, "__BODY_TYPE__", "line-height:1.9;letter-spacing:1.7px" if qshu
               else "line-height:1.75;letter-spacing:1px")
    return once(css, "__HEADING_TYPE__", "letter-spacing:.35px;text-align:left" if qshu
                else "letter-spacing:.4px")


def attach(root, editor, account, port):
    root = root.resolve(strict=True)
    builder = editor.expanduser().resolve() / "scripts" / "build_editable_draft.py"
    if not builder.is_file():
        raise FileNotFoundError(f"未找到可选的本地编辑器构建脚本：{builder}")
    if not 1 <= port <= 65535 or not account.strip():
        raise ValueError("请填写账号名和 1 至 65535 的端口号")
    for name in (*OUTPUT, "在线编辑/正式稿"):
        if (root / name).exists() or (root / name).is_symlink():
            raise FileExistsError(f"已有编辑器或保存稿，拒绝覆盖：{name}")
    if (root / "在线编辑").resolve() != root / "在线编辑":
        raise ValueError("在线编辑目录不能指向外部路径")
    images = Pictures(root)
    images.feed((root / SOURCE[1]).read_text(encoding="utf-8-sig"))
    images.close()

    # Stage the stock build first. Incompatible templates leave the article untouched.
    with tempfile.TemporaryDirectory(prefix="article-editor-") as work:
        stage = Path(work)
        for name in SOURCE:
            (stage / name).write_bytes((root / name).read_bytes())
        subprocess.run([sys.executable, "-B", "-X", "utf8", str(builder),
                        "--article-dir", work, "--theme", "qshu", "--account", account,
                        "--port", str(port)], check=True, stdout=subprocess.DEVNULL)
        page, server, connection, analysis = [
            (stage / name).read_text(encoding="utf-8") for name in OUTPUT]
        # A single heading supplies the key. Only a numbered heading followed
        # by a subtitle should contribute a second component to the section.
        page = once(page, "title: numeric ? '' : text", "title: ''")
        page = once(page, "key: text, title: text, paragraphs:", "key: text, title: '', paragraphs:")
        page = page.replace("title.textContent=data.title;", TITLE, 1)
        page = once(page, "</style>", editor_css(account) + images.css() + "</style>")
        button = '<button type="button" id="viewMode" aria-pressed="false">手机预览</button>'
        page = once(page, '<button id="insertImage"', button + '<button id="insertImage"')
        byline = '<div id="mobileAuthor">' + html.escape(account) + '</div>'
        page = once(page, '<article id="body"', byline + '<article id="body"')
        page = once(page, "</body>", SWITCH + "</body>")
        server = once(server, "ROOT = Path(__file__)", "mimetypes.add_type('image/webp', '.webp')\nROOT = Path(__file__)")
        info = json.loads(connection)
        info.update(server=str(root / OUTPUT[1]), analysis_file=str(root / OUTPUT[3]))
        connection = json.dumps(info, ensure_ascii=False, indent=2)
        (root / "在线编辑").mkdir(exist_ok=True)
        for name, content in zip(OUTPUT, (page, server, connection, analysis)):
            with (root / name).open("x", encoding="utf-8", newline="\n") as dest:
                dest.write(content)
        print(connection)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("article_dir", type=Path)
    parser.add_argument("--port", required=True, type=int)
    parser.add_argument("--account", required=True)
    parser.add_argument("--editor-root", type=Path, default=Path.home()/".codex/skills/wangliwrite")
    args = parser.parse_args()
    try:
        attach(args.article_dir, args.editor_root, args.account, args.port)
    except (OSError, ValueError, subprocess.CalledProcessError) as error:
        parser.exit(1, f"{error}\n")
