"""Мини-разметка для редактора публикаций.

Свой парсер вместо библиотеки — по двум причинам: приложение не тянет
зависимостей и работает офлайн, а главное — исходный текст экранируется
целиком до разбора, поэтому вставить в статью произвольный HTML или скрипт
через редактор невозможно.

Поддерживается: заголовки, жирный, курсив, зачёркнутый, код и блоки кода,
ссылки, изображения, списки, цитаты, горизонтальная черта, абзацы.
"""

from __future__ import annotations

import html
import re

_INLINE_PATTERNS = [
    # Код обрабатывается первым: внутри него разметка не действует
    (re.compile(r"`([^`]+)`"), r"<code>\1</code>"),
    (re.compile(r"!\[([^\]]*)\]\(([^)\s]+)\)"),
     r'<img src="\2" alt="\1" loading="lazy">'),
    (re.compile(r"\[([^\]]+)\]\(([^)\s]+)\)"),
     r'<a href="\2" rel="noopener noreferrer">\1</a>'),
    (re.compile(r"\*\*([^*]+)\*\*"), r"<strong>\1</strong>"),
    (re.compile(r"(?<!\*)\*([^*\n]+)\*(?!\*)"), r"<em>\1</em>"),
    (re.compile(r"~~([^~]+)~~"), r"<del>\1</del>"),
]

_SAFE_SCHEMES = ("http://", "https://", "/", "data:image/")


def _inline(text: str) -> str:
    for pattern, replacement in _INLINE_PATTERNS:
        text = pattern.sub(replacement, text)
    return _drop_unsafe_urls(text)


def _drop_unsafe_urls(text: str) -> str:
    """Оставляет только http(s), относительные ссылки и картинки-данные."""

    def check(match: re.Match) -> str:
        attribute, url = match.group(1), match.group(2)
        if url.lower().startswith(_SAFE_SCHEMES):
            return f'{attribute}="{url}"'
        return f'{attribute}="#"'

    return re.sub(r'(href|src)="([^"]*)"', check, text)


def render(source: str) -> str:
    """Разметка → безопасный HTML."""
    if not source:
        return ""

    lines = html.escape(source, quote=False).replace("\r\n", "\n").split("\n")
    out: list[str] = []
    list_stack: list[str] = []
    in_code = False
    paragraph: list[str] = []

    def close_paragraph() -> None:
        if paragraph:
            out.append("<p>" + _inline(" ".join(paragraph)) + "</p>")
            paragraph.clear()

    def close_lists() -> None:
        while list_stack:
            out.append(f"</{list_stack.pop()}>")

    for raw in lines:
        line = raw.rstrip()

        if line.strip().startswith("```"):
            close_paragraph()
            close_lists()
            out.append("</pre>" if in_code else "<pre><code>")
            in_code = not in_code
            continue

        if in_code:
            out.append(raw)
            continue

        if not line.strip():
            close_paragraph()
            close_lists()
            continue

        heading = re.match(r"^(#{1,6})\s+(.*)$", line)
        if heading:
            close_paragraph()
            close_lists()
            level = min(6, len(heading.group(1)) + 1)  # h1 остаётся за заголовком статьи
            out.append(f"<h{level}>{_inline(heading.group(2).strip())}</h{level}>")
            continue

        if re.match(r"^\s*(-{3,}|\*{3,})\s*$", line):
            close_paragraph()
            close_lists()
            out.append("<hr>")
            continue

        if line.lstrip().startswith("&gt;"):
            close_paragraph()
            close_lists()
            out.append("<blockquote>" + _inline(line.lstrip()[4:].strip()) + "</blockquote>")
            continue

        bullet = re.match(r"^\s*[-*+]\s+(.*)$", line)
        ordered = re.match(r"^\s*\d+[.)]\s+(.*)$", line)
        if bullet or ordered:
            close_paragraph()
            tag = "ul" if bullet else "ol"
            if not list_stack:
                out.append(f"<{tag}>")
                list_stack.append(tag)
            elif list_stack[-1] != tag:
                out.append(f"</{list_stack.pop()}>")
                out.append(f"<{tag}>")
                list_stack.append(tag)
            content = (bullet or ordered).group(1)
            out.append("<li>" + _inline(content.strip()) + "</li>")
            continue

        close_lists()
        paragraph.append(line.strip())

    close_paragraph()
    close_lists()
    if in_code:
        out.append("</pre>")

    return "\n".join(out)


def to_plain(source: str, limit: int = 0) -> str:
    """Разметка → чистый текст для мессенджеров и мета-описаний."""
    text = source or ""
    text = re.sub(r"```.*?```", " ", text, flags=re.S)
    text = re.sub(r"!\[[^\]]*\]\([^)]*\)", " ", text)
    text = re.sub(r"\[([^\]]+)\]\([^)]*\)", r"\1", text)
    text = re.sub(r"[#>*_~`]+", "", text)
    text = re.sub(r"\s+", " ", text).strip()
    if limit and len(text) > limit:
        text = text[: limit - 1].rsplit(" ", 1)[0] + "…"
    return text
