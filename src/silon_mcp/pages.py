"""Minimal HTML pages of the sign-in flow.

Pages are Finnish, readable on a phone (viewport meta, scalable text) and never cached.
Callers pass fixed texts and allowlisted values only; every value is HTML-escaped here.
"""

from __future__ import annotations

from collections.abc import Mapping
from html import escape

from starlette.responses import HTMLResponse

NO_STORE = {"Cache-Control": "no-store"}

_STYLE = (
    "body{font-family:system-ui,sans-serif;line-height:1.5;margin:0 auto;padding:1rem;"
    "max-width:36rem;font-size:1rem}"
)


def html_page(
    status_code: int,
    title: str,
    body_html: str,
    *,
    headers: Mapping[str, str] | None = None,
) -> HTMLResponse:
    """Wrap ``body_html`` (already escaped by the caller) in the shared page template."""
    page = (
        "<!doctype html><html lang='fi'><head><meta charset='utf-8'>"
        "<meta name='viewport' content='width=device-width, initial-scale=1'>"
        f"<title>{escape(title)}</title><style>{_STYLE}</style></head>"
        f"<body><h1>{escape(title)}</h1>{body_html}</body></html>"
    )
    return HTMLResponse(page, status_code=status_code, headers={**NO_STORE, **(headers or {})})


def message_page(status_code: int, title: str, text: str) -> HTMLResponse:
    """A page with a heading and one paragraph of fixed text."""
    return html_page(status_code, title, f"<p>{escape(text)}</p>")
