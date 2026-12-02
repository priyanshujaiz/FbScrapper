"""Helpers for Facebook GraphQL response bodies."""
from __future__ import annotations

import json
from typing import Any


def parse_graphql_body(text: str) -> list[dict[str, Any]]:
    """Split a GraphQL response body into its JSON objects.

    FB streams @defer fragments as extra newline-separated JSON objects in the
    same body: the first object is the main result, later ones carry
    ``label`` + ``path`` pointing into it.
    """
    if text.startswith("for (;;);"):
        text = text[len("for (;;);"):]
    return [json.loads(line) for line in text.splitlines() if line.strip()]


def friendly_name(post_data: str | None) -> str:
    from urllib.parse import parse_qs
    return parse_qs(post_data or "").get("fb_api_req_friendly_name", ["unknown"])[0]


class GraphQLCollector:
    """Attach to a page and keep GraphQL bodies whose friendly name matches.

    Usage:
        col = GraphQLCollector(page, {"ProfileCometAboutAppSectionQuery"})
        ... interact ...
        for name, body in col.drain(): ...
    """

    def __init__(self, page, names: set[str] | None = None, on_body=None):
        self.names = names
        self.on_body = on_body
        self.items: list[tuple[str, str]] = []
        self.page = page
        page.on("response", self._on_response)

    def _on_response(self, resp) -> None:
        if "/api/graphql" not in resp.url:
            return
        name = friendly_name(resp.request.post_data)
        if self.names is not None and name not in self.names:
            return
        try:
            body = resp.text()
        except Exception:
            return
        self.items.append((name, body))
        if self.on_body:
            self.on_body(name, body)

    def drain(self) -> list[tuple[str, str]]:
        out, self.items = self.items, []
        return out

    def close(self) -> None:
        self.page.remove_listener("response", self._on_response)
