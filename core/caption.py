"""Captions with Telegram-compatible formatting.

Design: a caption is stored as (plain text, entities) - exactly what Telegram
itself uses internally. HTML is only an *input/display* format:

* html_to_entities()  - strict parser for the Bot-API HTML subset. Unsupported
                        tags / unbalanced tags raise CaptionError (Arabic message).
* entities_to_html()  - escapes text correctly and renders entities as HTML.

Because we never send raw HTML to Telegram, an invalid/hostile HTML string can
not break sending, and special characters (< > &) are always handled safely.
"""
from __future__ import annotations

import re
from html import escape
from html.parser import HTMLParser
from urllib.parse import urlparse

MAX_CAPTION_LEN = 1024

ALLOWED_TAGS_TEXT = "b, i, u, s, a, code, pre, blockquote, tg-spoiler"

# tag -> entity type
_SIMPLE = {
    "b": "bold", "strong": "bold",
    "i": "italic", "em": "italic",
    "u": "underline", "ins": "underline",
    "s": "strike", "strike": "strike", "del": "strike",
    "code": "code",
    "pre": "pre",
    "blockquote": "blockquote",
    "tg-spoiler": "spoiler",
}
_ALLOWED_SCHEMES = {"http", "https", "tg", "mailto"}
_TAG_NAME_RE = re.compile(r"</?\s*([a-zA-Z][\w:-]*)")
_ANY_TAG_RE = re.compile(r"</?\s*[a-zA-Z][\w:-]*(?:\s[^<>]*)?/?>")


class CaptionError(ValueError):
    """User-facing (Arabic) caption error."""


def utf16_len(s: str) -> int:
    return len(s.encode("utf-16-le")) // 2


class _Parser(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.out: list[str] = []
        self.pos = 0  # UTF-16 offset in output
        self.stack: list[dict] = []
        self.entities: list[dict] = []

    # -- text ---------------------------------------------------------
    def handle_data(self, data: str) -> None:
        self.out.append(data)
        self.pos += utf16_len(data)
        if self.stack and self.stack[-1]["tag"] == "pre":
            self.stack[-1]["has_text"] = True

    # -- tags ---------------------------------------------------------
    def handle_starttag(self, tag: str, attrs) -> None:
        attrs = dict(attrs)
        if tag == "br":
            raise CaptionError("الوسم <br> غير مدعوم في تيليجرام. للانتقال لسطر جديد اضغط Enter فقط.")
        if tag == "span":
            if "tg-spoiler" in (attrs.get("class") or ""):
                tag = "tg-spoiler"
            else:
                raise CaptionError("الوسم <span> غير مدعوم إلا مع class=\"tg-spoiler\".")
        if tag == "a":
            href = (attrs.get("href") or "").strip()
            if not href:
                raise CaptionError("الرابط <a> يحتاج href. مثال: <a href=\"https://example.com\">نص</a>")
            if urlparse(href).scheme.lower() not in _ALLOWED_SCHEMES:
                raise CaptionError("الرابط يجب أن يبدأ بـ https:// أو http:// أو tg:// أو mailto:")
            self.stack.append({"tag": "a", "start": self.pos, "url": href})
            return
        if tag == "code" and self.stack and self.stack[-1]["tag"] == "pre" and not self.stack[-1].get("has_text"):
            cls = attrs.get("class") or ""
            if cls.startswith("language-"):
                self.stack[-1]["language"] = cls[len("language-"):]
            self.stack.append({"tag": "code", "merged": True})
            return
        if tag not in _SIMPLE:
            raise CaptionError(
                f"الوسم <{tag}> غير مدعوم في تيليجرام.\nالمدعوم فقط: {ALLOWED_TAGS_TEXT}"
            )
        self.stack.append({"tag": tag, "start": self.pos})

    def handle_endtag(self, tag: str) -> None:
        if tag == "span":
            tag = "tg-spoiler"
        if not self.stack or self.stack[-1]["tag"] != tag:
            raise CaptionError(f"الوسم </{tag}> لا يطابق وسم فتح، أو الوسوم غير متداخلة بشكل صحيح.")
        node = self.stack.pop()
        if node.get("merged"):
            return
        length = self.pos - node["start"]
        if length <= 0:
            return
        if tag == "a":
            ent = {"type": "url", "offset": node["start"], "length": length, "url": node["url"]}
        else:
            ent = {"type": _SIMPLE[tag], "offset": node["start"], "length": length}
            if tag == "pre" and node.get("language"):
                ent["language"] = node["language"]
        self.entities.append(ent)

    def error(self, message):  # pragma: no cover
        raise CaptionError("تعذّر تحليل HTML.")


def looks_like_html(text: str) -> bool:
    return bool(_ANY_TAG_RE.search(text))


def html_to_entities(html: str) -> tuple[str, list[dict]]:
    p = _Parser()
    try:
        p.feed(html)
        p.close()
    except CaptionError:
        raise
    except Exception:
        raise CaptionError("تعذّر تحليل HTML. تأكد من إغلاق كل الوسوم.") from None
    if p.stack:
        open_tags = ", ".join(f"<{n['tag']}>" for n in p.stack)
        raise CaptionError(f"وسوم غير مغلقة: {open_tags}")
    text = "".join(p.out)
    ents = sorted(p.entities, key=lambda e: (e["offset"], -e["length"]))
    return text, ents


def validate(text: str) -> None:
    if not text.strip():
        raise CaptionError("الوصف فارغ.")
    if len(text) > MAX_CAPTION_LEN:
        raise CaptionError(
            f"الوصف طويل: {len(text)} حرف، والحد الأقصى في تيليجرام {MAX_CAPTION_LEN}. اختصره بمقدار {len(text) - MAX_CAPTION_LEN} حرف."
        )


def parse_user_caption(text: str, entities: list[dict] | None = None) -> tuple[str, list[dict]]:
    """Return (text, entities). Entities from the user's own formatting win;
    otherwise a message containing HTML tags is parsed strictly as HTML."""
    if entities:
        validate(text)
        return text, [e for e in entities if e.get("type") in _TYPES]
    if looks_like_html(text):
        text, ents = html_to_entities(text)
    else:
        ents = []
    validate(text)
    return text, ents


_TYPES = {"bold", "italic", "underline", "strike", "code", "pre", "url", "blockquote", "spoiler"}
_OPEN = {
    "bold": "<b>", "italic": "<i>", "underline": "<u>", "strike": "<s>", "code": "<code>",
    "blockquote": "<blockquote>", "spoiler": "<tg-spoiler>", "pre": "<pre>",
}
_CLOSE = {
    "bold": "</b>", "italic": "</i>", "underline": "</u>", "strike": "</s>", "code": "</code>",
    "blockquote": "</blockquote>", "spoiler": "</tg-spoiler>", "pre": "</pre>",
}


def entities_to_html(text: str, entities: list[dict]) -> str:
    """Render (text, entities) as Bot-API HTML with proper escaping."""
    opens: dict[int, list[dict]] = {}
    closes: dict[int, list[dict]] = {}
    for e in entities:
        if e["type"] not in _TYPES:
            continue
        opens.setdefault(e["offset"], []).append(e)
        closes.setdefault(e["offset"] + e["length"], []).append(e)

    def open_tag(e: dict) -> str:
        if e["type"] == "url":
            return f'<a href="{escape(e.get("url", ""), quote=True)}">'
        if e["type"] == "pre" and e.get("language"):
            return f'<pre><code class="language-{escape(e["language"], quote=True)}">'
        return _OPEN[e["type"]]

    def close_tag(e: dict) -> str:
        if e["type"] == "url":
            return "</a>"
        if e["type"] == "pre" and e.get("language"):
            return "</code></pre>"
        return _CLOSE[e["type"]]

    out: list[str] = []
    pos = 0
    for ch in text:
        for e in sorted(closes.get(pos, []), key=lambda x: x["length"]):
            out.append(close_tag(e))
        for e in sorted(opens.get(pos, []), key=lambda x: -x["length"]):
            out.append(open_tag(e))
        out.append(escape(ch, quote=False))
        pos += 2 if ord(ch) > 0xFFFF else 1
    for e in sorted(closes.get(pos, []), key=lambda x: x["length"]):
        out.append(close_tag(e))
    return "".join(out)
