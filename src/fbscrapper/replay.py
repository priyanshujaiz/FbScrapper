"""Cursor replay: re-issue the page's own pagination request with a saved cursor.

The template (form body + x-fb headers) is captured from the page's natural
request in the *current* session, so tokens (fb_dtsg, lsd, ...) are always
fresh; only the cursor is persisted between runs. Requests are sent from inside
the page (same origin, cookies, headers), so they look like the page's own.
"""
from __future__ import annotations

import json
import logging
from dataclasses import dataclass
from urllib.parse import parse_qsl, urlencode

log = logging.getLogger(__name__)

_FETCH_JS = """async ([body, hdr]) => {
  const r = await fetch('/api/graphql/', {method: 'POST', credentials: 'include',
      headers: {'content-type': 'application/x-www-form-urlencoded', ...hdr}, body});
  return [r.status, await r.text()];
}"""


def _b36(n: int) -> str:
    chars = "0123456789abcdefghijklmnopqrstuvwxyz"
    s = ""
    while True:
        n, r = divmod(n, 36)
        s = chars[r] + s
        if n == 0:
            return s


@dataclass
class Template:
    form: dict[str, str]
    headers: dict[str, str]

    @classmethod
    def from_request(cls, post_data: str, headers: dict[str, str]) -> "Template | None":
        form = dict(parse_qsl(post_data or "", keep_blank_values=True))
        try:
            variables = json.loads(form.get("variables", ""))
        except ValueError:
            return None
        if "cursor" not in variables or not form.get("doc_id"):
            return None
        keep = {k: v for k, v in headers.items() if k.startswith("x-fb-") or k == "x-asbd-id"}
        return cls(form, keep)

    def build(self, cursor: str) -> str:
        """Form body for the next page: same query, new cursor, incremented __req."""
        form = dict(self.form)
        variables = json.loads(form["variables"])
        variables["cursor"] = cursor
        form["variables"] = json.dumps(variables, separators=(",", ":"))
        try:
            nxt = int(form.get("__req", "0"), 36) + 1
        except ValueError:
            nxt = 1
        form["__req"] = _b36(nxt)
        self.form["__req"] = form["__req"]      # keep counting up like the page does
        return urlencode(form)


def replay(page, template: Template, cursor: str) -> tuple[int, str]:
    status, body = page.evaluate(_FETCH_JS, [template.build(cursor), template.headers])
    return int(status), body
