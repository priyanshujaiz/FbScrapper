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
