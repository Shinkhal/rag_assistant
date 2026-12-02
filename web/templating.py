"""Jinja environment and the render helper.

``render`` owns the CSRF cookie: it reuses the token already present in the
request, and sets a fresh one on the outgoing response when it is missing.
"""
import re
import secrets
from pathlib import Path

from fastapi import Request
from fastapi.templating import Jinja2Templates
from markupsafe import Markup, escape

from web.security import CSRF_COOKIE, CSRF_MAX_AGE, is_secure

BASE_DIR = Path(__file__).resolve().parent
STATIC_DIR = BASE_DIR / "static"

templates = Jinja2Templates(directory=str(BASE_DIR / "templates"))

CITATION = re.compile(r"\[S(\d+)\]")
INLINE_CODE = re.compile(r"`([^`\n]+)`")
BOLD = re.compile(r"\*\*([^*\n]+)\*\*")
ITALIC = re.compile(r"(?<!\*)\*([^*\n]+)\*(?!\*)")


def citations(text) -> Markup:
    """Escape the answer, then turn [S1] into a link to its footnote."""
    escaped = escape(str(text or ""))
    return Markup(CITATION.sub(r'<sup class="cite"><a href="#S\1">S\1</a></sup>', escaped))


templates.env.filters["citations"] = citations


def _inline_markdown(text: str) -> str:
    text = INLINE_CODE.sub(r"<code>\1</code>", text)
    text = BOLD.sub(r"<strong>\1</strong>", text)
    text = ITALIC.sub(r"<em>\1</em>", text)
    return text


def answer_markdown(text) -> Markup:
    """Render the small safe Markdown subset used by model answers.

    The input is escaped before any formatting is applied, so generated HTML
    or document content cannot become executable markup. Citations remain
    links to the source footnotes rendered beside the answer.
    """
    escaped = str(escape(str(text or "")))
    escaped = CITATION.sub(r'<sup class="cite"><a href="#S\1">S\1</a></sup>', escaped)
    lines = escaped.splitlines()
    output: list[str] = []
    paragraph: list[str] = []
    in_list = False

    def flush_paragraph():
        if paragraph:
            output.append(f"<p>{_inline_markdown('<br>'.join(paragraph))}</p>")
            paragraph.clear()

    for line in lines:
        if not line.strip():
            flush_paragraph()
            if in_list:
                output.append("</ul>")
                in_list = False
            continue
        heading = re.match(r"^(#{1,3})\s+(.+)$", line)
        bullet = re.match(r"^\s*[-*]\s+(.+)$", line)
        if heading:
            flush_paragraph()
            if in_list:
                output.append("</ul>")
                in_list = False
            level = len(heading.group(1))
            output.append(f"<h{level}>{_inline_markdown(heading.group(2))}</h{level}>")
        elif bullet:
            flush_paragraph()
            if not in_list:
                output.append('<ul class="answer-list">')
                in_list = True
            output.append(f"<li>{_inline_markdown(bullet.group(1))}</li>")
        else:
            if in_list:
                output.append("</ul>")
                in_list = False
            paragraph.append(line)
    flush_paragraph()
    if in_list:
        output.append("</ul>")
    return Markup("".join(output))


templates.env.filters["answer_markdown"] = answer_markdown

STATUS_LABELS = {"pending": "Queued", "processing": "Indexing",
                 "completed": "Ready", "failed": "Failed"}


def status_label(status: str) -> str:
    return STATUS_LABELS.get(status, (status or "").title())


templates.env.globals["status_label"] = status_label


def render(request: Request, name: str, context: dict | None = None, status_code: int = 200):
    token = request.cookies.get(CSRF_COOKIE) or secrets.token_urlsafe(32)
    data = {"request": request, "csrf_token": token, "user": None}
    data.update(context or {})
    response = templates.TemplateResponse(
        request=request, name=name, context=data, status_code=status_code
    )
    if request.cookies.get(CSRF_COOKIE) != token:
        response.set_cookie(
            CSRF_COOKIE,
            token,
            max_age=CSRF_MAX_AGE,
            httponly=False,
            secure=is_secure(request),
            samesite="lax",
            path="/",
        )
    return response
