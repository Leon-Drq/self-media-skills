"""Compare two saved WeChat draft/get snapshots locally. Does not contact WeChat."""
import argparse
from difflib import SequenceMatcher
import hashlib
import json
from pathlib import Path
import re
from urllib.parse import urlsplit

from lxml import html


def normal(s):
    return " ".join(s.replace("\u200b", "").split())


def media_key(url):
    # Compare WeChat image paths without storing signed query strings in the report.
    u = urlsplit(url)
    path = u.path
    if u.hostname in {"mmbiz.qpic.cn", "mmbiz.qlogo.cn"}:
        path = re.sub(r"/\d+$", "", path)
        key = (u.hostname or "") + path
    else:
        key = url  # On other services the query may identify a different image.
    return hashlib.sha256(key.encode()).hexdigest() if key else ""


def blocks(markup):
    root = html.fragment_fromstring(markup, create_parent="div")
    for el in root.xpath(".//script|.//style|.//mp-style-type|.//*[@hidden or @style]"):
        if (el.tag in {"script", "style", "mp-style-type"} or "hidden" in el.attrib
                or re.search(r"(?:^|;)\s*display\s*:\s*none\b", el.get("style", ""), re.I)):
            el.drop_tree()
    rows, buffer = [], []
    boundaries = {"p", "div", "section", "li", "blockquote", "figcaption", "h1", "h2", "h3", "h4"}

    def flush(kind):
        text = normal("".join(buffer))
        buffer.clear()
        if text:
            rows.append((kind, text))

    def walk(node, kind):
        if not isinstance(node.tag, str):
            return
        if node.tag == "img":
            flush(kind)
            identity = media_key(node.get("data-src") or node.get("src", ""))
            if not identity:
                raise ValueError("图片缺少可比较的地址，请人工核查")
            rows.append(("image", identity))
            return
        if node.tag == "br":
            buffer.append("\n")
            return
        if node.tag in boundaries:
            flush(kind)
            if node.tag in {"h1", "h2", "h3", "h4"}:
                kind = "heading"
            elif node.tag == "figcaption" or (
                    node.tag == "p" and any(normal(node.text_content()) == normal(em.text_content())
                                            for em in node.iterdescendants("em"))):
                kind = "caption"
        buffer.append(node.text or "")
        for child in node:
            walk(child, kind)
            buffer.append(child.tail or "")
        if node.tag in boundaries:
            flush(kind)

    walk(root, "body")
    return rows


def stats(rows):
    text = [value for kind, value in rows if kind == "body"]
    return dict(paragraphs=len(text), characters=sum(len("".join(t.split())) for t in text),
                headings=sum(k == "heading" for k, _ in rows),
                captions=sum(k == "caption" for k, _ in rows),
                images=sum(k == "image" for k, _ in rows))


def compare(before, after, index=0):
    if before.get("create_time") and after.get("create_time") and before["create_time"] != after["create_time"]:
        raise ValueError("创建时间不一致，请确认是否为同一草稿")
    if index < 0:
        raise ValueError("文章序号应从 0 开始")
    a, b = [x["news_item"][index] for x in (before, after)]
    old, new = blocks(a["content"]), blocks(b["content"])
    if not old or not new:
        raise ValueError("未找到图文内容")
    changes = []
    for op, x, y, m, n in SequenceMatcher(None, old, new, autojunk=False).get_opcodes():
        if op != "equal":
            changes.append(dict(op=op, old_offset=x, new_offset=m,
                                before=old[x:y], after=new[m:n]))
    meta = {k: [a.get(k), b.get(k)] for k in ("title", "author", "digest") if a.get(k) != b.get(k)}
    ca, cb = [media_key(i.get("thumb_url", "")) for i in (a, b)]
    return dict(index=index, metadata_changes=meta, before=stats(old), after=stats(new),
                update_times=[before.get("update_time"), after.get("update_time")],
                same_cover_path=(ca == cb) if ca and cb else None,
                same_image_order=([v for k, v in old if k == "image"] == [v for k, v in new if k == "image"]),
                changes=changes)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("before", type=Path)
    parser.add_argument("after", type=Path)
    parser.add_argument("--index", type=int, default=0)
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args()
    try:
        versions = [json.loads(p.read_text(encoding="utf-8-sig")) for p in (args.before, args.after)]
        report = compare(*versions, args.index)
        with args.out.open("x", encoding="utf-8") as f:
            json.dump(report, f, ensure_ascii=False, indent=2)
        print(json.dumps(dict(before=report["before"], after=report["after"],
                              groups=len(report["changes"]))))
    except (OSError, ValueError, IndexError, TypeError, KeyError) as exc:
        parser.exit(1, f"比较失败。{exc}\n")
