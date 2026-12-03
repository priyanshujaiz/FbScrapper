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
    friends: Count | None = None      # personal profiles that show "N friends"
    talking_about: Count | None = None
    profile_photo: Image | None = None
    cover_photo: Image | None = None
    about: list[AboutField] = Field(default_factory=list)
    about_sections_seen: list[str] = Field(default_factory=list)
    scraped_at: str = Field(default_factory=utcnow)
    warnings: list[str] = Field(default_factory=list)


# ------------------------------------------------------------------ feed items
class VideoStreams(BaseModel):
    """Chosen DASH streams (short side <= cap, default 1080) + what the best one was."""
    video_url: str | None = None
    video_width: int | None = None
    video_height: int | None = None
    video_bandwidth: int | None = None
    video_codec: str | None = None
    audio_url: str | None = None
    best_width: int | None = None          # largest representation offered
    best_height: int | None = None


class Media(BaseModel):
    type: str                          # "photo" | "video"
    id: str
    url: str | None = None             # photo image URL, or video page URL
    width: int | None = None
    height: int | None = None
    duration_s: float | None = None
    thumbnail_url: str | None = None
    streams: VideoStreams | None = None
    local_path: str | None = None      # filled by the downloader
    thumbnail_path: str | None = None


class Reactions(BaseModel):
    total: int | None = None
    by_type: dict[str, int] = Field(default_factory=dict)


class Comment(BaseModel):
    id: str | None = None
    author_id: str | None = None
    author_name: str | None = None
    text: str | None = None
    reactions: int | None = None


class Post(BaseModel):
    post_id: str
    story_id: str | None = None
    url: str | None = None
    created_time: int | None = None    # unix seconds
    created_at: str | None = None      # ISO 8601 UTC
    author_id: str | None = None
    author_name: str | None = None
    text: str | None = None
    media: list[Media] = Field(default_factory=list)
    reactions: Reactions = Field(default_factory=Reactions)
    comment_count: int | None = None
    share_count: int | None = None
    view_count: int | None = None      # joined from the videos tab when available
    top_comments: list[Comment] = Field(default_factory=list)
    is_reshare: bool = False
    shared_post_id: str | None = None
    scraped_at: str = Field(default_factory=utcnow)


class Reel(BaseModel):
    video_id: str
    post_id: str | None = None
    url: str | None = None
    created_time: int | None = None
    created_at: str | None = None
    text: str | None = None
    duration_s: float | None = None
    width: int | None = None
    height: int | None = None
    thumbnail_url: str | None = None
    view_count_text: str | None = None     # "236K" (grid only shows rounded)
    view_count: int | None = None          # exact when joined from videos tab
    reaction_count: int | None = None
    comment_count: int | None = None       # joined from the matching post
    share_count: int | None = None         # joined from the matching post
    streams: VideoStreams | None = None
    local_path: str | None = None
    thumbnail_path: str | None = None
    scraped_at: str = Field(default_factory=utcnow)


class VideoItem(BaseModel):
    video_id: str
    url: str | None = None
    title: str | None = None
    text: str | None = None
    created_time: int | None = None
    created_at: str | None = None
    duration_s: float | None = None
    thumbnail_url: str | None = None
    view_count: int | None = None          # play_count (exact)
    post_view_count: int | None = None     # post_play_count
    reaction_count: int | None = None
    story_id: str | None = None
    local_path: str | None = None
    thumbnail_path: str | None = None
    scraped_at: str = Field(default_factory=utcnow)


class PhotoItem(BaseModel):
    photo_id: str
    url: str | None = None                 # photo page
    image_url: str | None = None
    width: int | None = None
    height: int | None = None
    alt_text: str | None = None
    local_path: str | None = None
    scraped_at: str = Field(default_factory=utcnow)
