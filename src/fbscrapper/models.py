"""Output schemas (validated before anything is written to disk)."""
from __future__ import annotations

from datetime import datetime, timezone

from pydantic import BaseModel, Field


def utcnow() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


class Count(BaseModel):
    value: int | None = None          # best integer we have
    text: str | None = None           # as displayed, e.g. "87K followers"
    exact: bool = False               # True when value came from an exact number (e.g. "88,194")
    source: str | None = None         # "public_meta" | "header"


class Image(BaseModel):
    photo_id: str | None = None
    url: str | None = None            # full-resolution URL when available
    width: int | None = None
    height: int | None = None
    thumbnail_url: str | None = None
    local_path: str | None = None     # relative to the profile folder
    sha256: str | None = None


class AboutField(BaseModel):
    section: str                      # e.g. "directory_contact_info"
    field_type: str | None = None     # e.g. "profile_email", "category", "bio"
    value: str | None = None          # main text
    label: str | None = None          # sub-label, e.g. "Email address"
    link_url: str | None = None


class Profile(BaseModel):
    profile_id: str
    vanity: str | None = None
    name: str | None = None
    url: str
    is_verified: bool | None = None
    category: str | None = None
    bio: str | None = None
    location: str | None = None
    followers: Count | None = None
    following: Count | None = None
    likes: Count | None = None
    talking_about: Count | None = None
    profile_photo: Image | None = None
    cover_photo: Image | None = None
    about: list[AboutField] = Field(default_factory=list)
    about_sections_seen: list[str] = Field(default_factory=list)
    scraped_at: str = Field(default_factory=utcnow)
    warnings: list[str] = Field(default_factory=list)
