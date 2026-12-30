"""Render a reviewed story and its local assets. No network access or publication."""
import argparse
import base64
from datetime import date
import hashlib
from html import escape
import json
from pathlib import Path
import re
import tempfile
from urllib.parse import urlsplit
from zipfile import ZIP_DEFLATED, ZipFile

from PIL import Image, ImageChops, ImageSequence

BASE = "padding:0 16px;color:#333;font-size:15px;{};overflow-wrap:anywhere"
PARA = "margin:8px 0 16px"
HEADING = "margin:32px 0 14px;font-weight:700;color:#3fa080;font-size:18px;letter-spacing:.35px;line-height:1.55;text-wrap:balance"
CAPTION = "margin:6px 0 18px;text-align:center;color:#666;font-size:13px;letter-spacing:.25px;line-height:1.65"
CSS = """
*{box-sizing:border-box}body{margin:0;background:white;color:#232523;
font-family:system-ui,"PingFang SC","Microsoft YaHei",sans-serif}
main{max-width:672px;margin:auto;padding:26px 0 70px}
h1{margin:0 16px 12px;font-size:25px;line-height:1.45;text-wrap:balance;overflow-wrap:anywhere}
.by{margin:0 16px 24px;color:#537998;font-size:14px}time{color:#888;margin-left:12px;font-size:13px}
@media(max-width:520px){h1{font-size:clamp(17px,4.96vw,21px)}main{padding-top:18px}}
"""
EDITOR = """
<header style="position:fixed;bottom:0;left:0;right:0;padding:10px 2px;background:#eef7f2;text-align:center;font-size:12px">
改完请导出 <button id="toggle">手机预览</button> <button id="export">导出完整图文</button></header>
<script>
const main=document.querySelector("main"), toggle=document.getElementById("toggle");
function editing(on) {
  main.style.maxWidth=on?"":"390px";
  for(const el of main.querySelectorAll("h1,h2,p:not(:has(img,a))")){
    if(on) el.setAttribute("contenteditable","plaintext-only");
    else el.removeAttribute("contenteditable");
  }
  toggle.textContent=on?"手机预览":"继续编辑";
}
editing(true);
toggle.onclick=()=>editing(!main.querySelector("[contenteditable]"));
document.getElementById("export").onclick=()=>{
  const copy=document.documentElement.cloneNode(true);
  copy.querySelectorAll("header,script").forEach(el=>el.remove());
  copy.querySelector("main").removeAttribute("style");
  copy.querySelectorAll("[contenteditable]").forEach(el=>el.removeAttribute("contenteditable"));
  copy.querySelector("title").textContent=copy.querySelector("h1").textContent;
  const link=document.createElement("a");
  link.href=URL.createObjectURL(new Blob(["<!doctype html>",copy.outerHTML],{type:"text/html;charset=utf-8"}));
  link.download="修改后-完整图文.html";link.click();
  setTimeout(()=>URL.revokeObjectURL(link.href),30000);
};
</script>
"""
TYPES = {"JPEG": "jpg", "PNG": "png", "WEBP": "webp", "GIF": "gif"}


def required(item, key):
    value = item.get(key)
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"缺少非空文字字段 {key}")
    return value.strip()


def public_url(text):
    url = urlsplit(text)
    if (url.scheme not in ("https", "http") or not url.hostname or url.username is not None
            or re.search(r'\s|[<>\\]', text)):
        raise ValueError("网址须为无凭据的完整 HTTP(S) 地址")
    return text


def audit_sources(data):
    result = {}
    for entry in data["sources"]:
        key = required(entry, "id")
        if key in result:
            raise ValueError(f"来源编号重复 {key}")
        checked = date.fromisoformat(required(entry, "checked"))
        origin = public_url(entry["url"]) if entry.get("url") else required(entry, "local")
        result[key] = (f"### {key}　{required(entry, 'name')}\n\n{origin}\n\n"
                       f"核验于 {checked}。{required(entry, 'note')}")
    return result


def inspect_picture(root, item, key, sources):
    source, alt = required(item, "source"), required(item, "alt")
    if source not in sources:
        raise ValueError(f"未知图片来源 {source}")
    relative = Path(required(item, "image"))
    path = (root / relative).resolve(strict=True)
    if relative.is_absolute() or not path.is_relative_to(root) or not path.is_file():
        raise ValueError("只接受本期目录内的相对图片路径")
    with Image.open(path) as pic:
        ext = TYPES.get(pic.format)
        if not ext:
            raise ValueError(f"图片格式不支持 {path.name}")
        w, h = pic.size
        first = pic.convert("RGB")
        changed, duration = False, 0
        for frames, frame in enumerate(ImageSequence.Iterator(pic), 1):
            frame.load()
            duration += frame.info.get("duration", 0)
            if frames > 1 and not changed:
                changed = ImageChops.difference(first, frame.convert("RGB")).getbbox() is not None
        animated = ext == "gif" or frames > 1
        if animated and (not changed or duration <= 0 or key == "封面"):
            raise ValueError(f"请检查动画帧或改用静态封面 {path.name}")
    raw = path.read_bytes()
    meta = dict(file=f"{key}.{ext}", alt=alt, source=source, caption=item.get("caption", ""),
                width=w, height=h, frames=frames, duration_ms=duration, bytes=len(raw),
                sha256=hashlib.sha256(raw).hexdigest())
    if animated:
        meta["clip"] = required(item, "clip")
    return meta, raw


def picture_html(item, meta):
    animated = meta["frames"] > 1
    percent = item.get("width", 80 if animated else 100)
    cap = item.get("max_width", 480 if animated else 640)
    if not 0 < percent <= 100 or not 0 < cap <= 20000:
        raise ValueError("图片显示尺寸超出范围")
    style = f"width:{percent:g}%;max-width:{cap:g}px;display:block;height:auto;margin:auto;border-radius:9px"
    alt, filename, caption = meta["alt"], meta["file"], meta["caption"]
    tag = f'<img style="{style}" src="{filename}" alt="{escape(alt)}">'
    markup = f'<p style="margin:18px auto 6px">{tag}</p>'
    md = f"![{alt}]({filename})"
    if caption:
        markup += f'\n<p style="{CAPTION}"><em style="font-style:normal">{escape(caption)}</em></p>'
        md += f"\n\n*{caption}*"
    return markup, md


def paragraph(item, *, first_signoff=False):
    text = required(item, "p")
    if re.search(r"点赞数参考.{0,32}查阅|此处放图|待插图", text):
        raise ValueError("请去掉正文中的内部备注或占位符")
    if text.startswith(("https://", "http://")):
        value = escape(public_url(text))
        fmt = f'<a style="letter-spacing:0;color:#286e59;overflow-wrap:anywhere;text-wrap:balance;display:block" href="{value}" target="_blank" rel="noopener noreferrer">{value}</a>'
        plain = text
    else:
        if re.search(r'\[[^]]+\]\(https?://', text) or "**" in re.sub(r"\*\*(.+?)\*\*", "", text):
            raise ValueError("请使用完整可见网址或检查加粗标记")
        fmt = re.sub(r"\*\*(.+?)\*\*", r"<strong>\1</strong>", escape(text))
        plain = text.replace("**", "")
    info = dict(text=plain, role=required(item, "role"), gain=required(item, "gain"))
    style = PARA + (";margin-top:32px" if first_signoff else "")
    return f'<p style="{style}">{fmt}</p>', text, info


def picture_spacing(blocks):
    """Count prose runs before, between and after inline pictures for editorial review."""
    runs = [0]
    for block in blocks:
        if "image" in block:
            runs.append(0)
        elif "p" in block and not block.get("signoff"):
            runs[-1] += 1
    return {
        "before_first": runs[0],
        "longest": max(runs),
        "review": [
            {"after_image": index, "paragraphs": count}
            for index, count in enumerate(runs)
            if count > (2 if index == 0 else 3)
        ],
    }


def render(root, data, dest):
    title, account = required(data, "title"), data.get("account", "").strip() or "图文试稿"
    qshu = account == "Q叔未来事务所"
    typography = ("line-height:1.9;letter-spacing:1.7px;text-align:left" if qshu
                  else "line-height:1.75;letter-spacing:1px")
    heading_style = HEADING + (";text-align:left" if qshu else "")
    title_style = ' style="text-align:left"' if qshu else ""
    day = date.fromisoformat(required(data, "date"))
    sources = audit_sources(data)
    if not sources:
        raise ValueError("请提供核验来源")
    gains = data["reader_gains"]
    if not isinstance(gains, list) or not gains or not all(isinstance(s, str) and s.strip() for s in gains):
        raise ValueError("请写明读者整体收获")
    analysis = dict(title=title, thesis=required(data, "thesis"), reader_gains=gains, paragraphs=[])
    cover, raw = inspect_picture(root, data["cover"], "封面", sources)
    (dest / cover["file"]).write_bytes(raw)
    (dest / "配图").mkdir()
    pictures, body, markdown = [], [], ["# " + title]
    outline = [f"# {title}", analysis["thesis"], "## 读完这篇文章", *gains]
    section_count = 0
    case_count = 0
    in_signoff = False
    for i, item in enumerate(data["blocks"]):
        if len(set(item) & {"image", "h2", "p"}) != 1:
            raise ValueError(f"第 {i+1} 个内容块只能有一个类型")
        if "is_case" in item and ("h2" not in item or not isinstance(item["is_case"], bool)):
            raise ValueError("is_case 只能用于小标题，值为 true 或 false")
        signoff = item.get("signoff", False)
        if not isinstance(signoff, bool) or (signoff and "p" not in item):
            raise ValueError("signoff 只能用于文字段落，值为 true 或 false")
        if in_signoff and not signoff:
            raise ValueError("账号落款应连续放在文末")
        if "image" in item:
            meta, raw = inspect_picture(root, item, f"配图/{len(pictures)+1:02d}", sources)
            (dest / meta["file"]).write_bytes(raw)
            pictures.append(meta)
            markup, md = picture_html(item, meta)
            outline.append(f"- {meta['file']}　{meta['alt']}（{meta['source']}）")
        elif "h2" in item:
            heading, angle, refs = required(item, "h2"), required(item, "angle"), item["refs"]
            if not isinstance(refs, list) or not refs or not set(refs) <= sources.keys():
                raise ValueError(f"请核对本节依据 {heading}")
            likes = item.get("likes", item.get("likes_min"))
            if item.get("is_case", True):
                case_count += 1
                if "万赞" in title and (type(likes) is not int or likes < 10000):
                    raise ValueError(f"标题承诺万赞，请核对热度或改题 {heading}")
            section_count += 1
            markup, md = f'<h2 style="{heading_style}">{escape(heading)}</h2>', "## " + heading
            outline.extend([md, angle, "依据　" + "、".join(refs)])
            if "likes" in item:
                outline.append(f"点赞数　{item['likes']}，口径见核验记录")
            elif "likes_min" in item:
                outline.append(f"点赞数至少 {likes}，口径见核验记录")
        else:
            first_signoff = signoff and not in_signoff
            if first_signoff:
                if not analysis["paragraphs"]:
                    raise ValueError("落款前需要正文")
                body.append("<section>")
                in_signoff = True
            markup, md, note = paragraph(item, first_signoff=first_signoff)
            analysis["paragraphs"].append(note)
        body.append(markup)
        markdown.append(md)
    if in_signoff:
        body.append("</section>")
    if not pictures or not analysis["paragraphs"]:
        raise ValueError("需要正文和配图")
    if not section_count:
        outline.append("全文依据　" + "、".join(sources))
    if not case_count and "万赞" in title:
        likes = data.get("likes", data.get("likes_min"))
        if type(likes) is not int or likes < 10000:
            raise ValueError("请核对单篇点赞数据或改题")
    # An unsectioned story counts as one. Supplementary headings do not add cases.
    actual_cases = case_count if section_count else 1
    if data.get("expected_cases", actual_cases) != actual_cases:
        raise ValueError("案例数量与预期不符")

    def save(filename, content):
        if not isinstance(content, str):
            content = json.dumps(content, ensure_ascii=False, indent=2)
        (dest / filename).write_text(content, encoding="utf-8")

    def embed(match):
        path = dest / match[1]
        mime = "image/jpeg" if path.suffix == ".jpg" else "image/" + path.suffix[1:]
        encoded = base64.b64encode(path.read_bytes()).decode("ascii")
        return f'src="data:{mime};base64,{encoded}"'

    article = f'<section style="{BASE.format(typography)}">\n' + "\n".join(body) + "\n</section>"
    prefix = ('<!doctype html><html lang="zh-CN"><head><meta charset="utf-8">'
              '<meta name="viewport" content="width=device-width,initial-scale=1">'
              f'<title>{escape(title)}</title><style>{CSS}</style></head><body>')
    # Keep short product identifiers together without changing the title text.
    heading = re.sub(r'(?<![A-Za-z0-9_-])[A-Za-z][A-Za-z0-9]{0,7}-[A-Za-z0-9][A-Za-z0-9.]{0,7}(?![A-Za-z0-9_-])',
                     r'<span style="white-space:nowrap">\g<0></span>', escape(title))
    byline = (f'<main><h1{title_style}>{heading}</h1><div class="by">{escape(account)}'
              f'<time>{day.year}年{day.month}月{day.day}日</time></div>')
    end = '</main></body></html>'
    offline = re.sub(r'src="(配图/\d+\.[a-z]+)"', embed, article)
    if offline.count('src="data:image/') != len(pictures):
        raise ValueError("离线版图片数量不符")
    save("文章.md", "\n\n".join(markdown) + "\n")
    save("公众号正文.html", article)
    save("预览.html", prefix + byline + article + end)
    save("完整图文.html", prefix + byline + offline + end)
    save("编辑稿.html", prefix + byline + offline + "</main>" + EDITOR + "</body></html>")
    save("文章分析.json", analysis)
    save("选题与大纲.md", "\n\n".join(outline) + "\n")
    save("配图来源.json", [cover, *pictures])
    save("素材与核验.md", "# 素材与核验\n\n" + "\n\n".join(sources.values()) + "\n")
    files = ["预览.html", "文章.md", "公众号正文.html", "配图来源.json", "素材与核验.md",
             cover["file"], *[m["file"] for m in pictures]]
    with ZipFile(dest / "公众号图文与配图.zip", "x", ZIP_DEFLATED) as archive:
        for filename in files:
            archive.write(dest / filename, filename)
    return dict(sections=section_count, paragraphs=len(analysis["paragraphs"]),
                characters=sum(len("".join(p["text"].split())) for p in analysis["paragraphs"]),
                images=len(pictures), animations=sum(p["frames"] > 1 for p in pictures),
                picture_spacing=picture_spacing(data["blocks"]))


def build(source, out):
    source = source.resolve(strict=True)
    out = out.absolute()
    if out.exists() or out.is_symlink():
        raise FileExistsError(f"目标已存在。为保护编辑稿，请指定新目录 {out}")
    data = json.loads(source.read_text(encoding="utf-8-sig"))
    out.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=out.parent) as work:
        stage = Path(work) / "draft"
        stage.mkdir()
        stats = render(source.parent, data, stage)
        out.mkdir()
        for item in stage.iterdir():
            item.rename(out / item.name)
    return stats


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", type=Path)
    parser.add_argument("--out", required=True, type=Path)
    args = parser.parse_args()
    try:
        print(json.dumps(build(args.source, args.out)))
    except (OSError, ValueError, KeyError, TypeError, Image.DecompressionBombError) as error:
        parser.exit(1, f"生成失败。{error}\n")
