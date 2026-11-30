"""yt-dlp service for searching YouTube audio tracks and resolving ad-free audio streams."""

from __future__ import annotations

import asyncio
import base64
import os
import tempfile
import time
from typing import Any
from pydantic import BaseModel
import yt_dlp


class TrackItem(BaseModel):
    """Normalized track metadata returned by search and trending endpoints."""

    id: str
    title: str
    artist: str
    duration: int | None = None
    thumbnail: str


class StreamInfo(BaseModel):
    """Resolved direct audio-only stream URL and metadata."""

    id: str
    title: str
    artist: str
    duration: int | None = None
    thumbnail: str
    stream_url: str
    ext: str
    abr: float | None = None
    expires_in: int


class _TTLCache:
    """Simple in-memory key-value cache with per-entry expiration."""

    def __init__(self, ttl_seconds: int) -> None:
        self._ttl = ttl_seconds
        self._store: dict[str, tuple[float, Any]] = {}

    def get(self, key: str) -> Any | None:
        entry = self._store.get(key)
        if not entry:
            return None
        expires_at, value = entry
        if time.time() >= expires_at:
            self._store.pop(key, None)
            return None
        return value

    def set(self, key: str, value: Any) -> None:
        self._store[key] = (time.time() + self._ttl, value)


STREAM_CACHE_TTL = int(os.getenv("STREAM_CACHE_TTL_SECONDS", "14400"))  # 4 hours
SEARCH_CACHE_TTL = int(os.getenv("SEARCH_CACHE_TTL_SECONDS", "900"))    # 15 minutes

_stream_cache = _TTLCache(STREAM_CACHE_TTL)
_search_cache = _TTLCache(SEARCH_CACHE_TTL)


def _get_cookiefile() -> str | None:
    """Return path to cookies.txt from YTDLP_COOKIES_PATH or YTDLP_COOKIES_B64."""
    explicit_path = os.getenv("YTDLP_COOKIES_PATH")
    if explicit_path and os.path.exists(explicit_path):
        return explicit_path

    raw = os.getenv("YTDLP_COOKIES_B64", "").strip()
    if not raw:
        return None

    cookie_path = os.path.join(tempfile.gettempdir(), "yt_cookies.txt")
    if raw.startswith("# Netscape") or raw.startswith("# HTTP Cookie"):
        data = raw.encode("utf-8")
    else:
        data = base64.b64decode("".join(raw.split()))

    with open(cookie_path, "wb") as f:
        f.write(data)
    return cookie_path


def _best_thumbnail(entry: dict[str, Any], video_id: str) -> str:
    """Pick the highest-resolution thumbnail or fall back to standard YouTube URL."""
    thumbs = entry.get("thumbnails") or []
    if thumbs:
        # Prefer the last thumbnail (usually highest resolution in yt-dlp)
        url = thumbs[-1].get("url")
        if url:
            return url
    if entry.get("thumbnail"):
        return str(entry["thumbnail"])
    return f"https://i.ytimg.com/vi/{video_id}/hqdefault.jpg"


def _extract_search_sync(query: str, limit: int) -> list[TrackItem]:
    """Run yt-dlp flat search synchronously (intended for asyncio.to_thread)."""
    ydl_opts = {
        "quiet": True,
        "no_warnings": True,
        "extract_flat": True,
        "skip_download": True,
        "default_search": f"ytsearch{limit}",
    }
    with yt_dlp.YoutubeDL(ydl_opts) as ydl:
        info = ydl.extract_info(f"ytsearch{limit}:{query}", download=False)

    results: list[TrackItem] = []
    for entry in (info or {}).get("entries") or []:
        video_id = entry.get("id")
        if not video_id:
            continue
        results.append(
            TrackItem(
                id=video_id,
                title=entry.get("title") or "Unknown Title",
                artist=entry.get("uploader") or entry.get("channel") or "YouTube Music",
                duration=int(entry["duration"]) if entry.get("duration") else None,
                thumbnail=_best_thumbnail(entry, video_id),
            )
        )
    return results


def _extract_stream_sync(video_id: str) -> StreamInfo:
    """Resolve a direct audio-only stream URL (.m4a/.opus) via yt-dlp."""
    url = f"https://www.youtube.com/watch?v={video_id}"
    ydl_opts: dict[str, Any] = {
        "quiet": True,
        "no_warnings": True,
        "skip_download": True,
        "noplaylist": True,
        # Prefer m4a (AAC) first for universal iOS/Android compatibility, then bestaudio/mp4
        "format": "bestaudio[ext=m4a]/bestaudio/best[ext=mp4]/best",
        "extractor_args": {
            "youtube": {
                "skip": ["dash", "hls"],
            }
        },
    }
    cookiefile = _get_cookiefile()
    if cookiefile:
        ydl_opts["cookiefile"] = cookiefile
    with yt_dlp.YoutubeDL(ydl_opts) as ydl:
        info = ydl.extract_info(url, download=False)

    if not info or not info.get("url"):
        raise ValueError(f"Could not resolve audio stream for video_id={video_id}")

    return StreamInfo(
        id=video_id,
        title=info.get("title") or "Unknown Title",
        artist=info.get("uploader") or info.get("channel") or "YouTube Music",
        duration=int(info["duration"]) if info.get("duration") else None,
        thumbnail=_best_thumbnail(info, video_id),
        stream_url=info["url"],
        ext=info.get("ext") or "m4a",
        abr=info.get("abr"),
        expires_in=STREAM_CACHE_TTL,
    )


async def search_tracks(query: str, limit: int = 15) -> list[TrackItem]:
    """Search YouTube for music tracks with caching."""
    cache_key = f"{query.strip().lower()}::{limit}"
    cached = _search_cache.get(cache_key)
    if cached is not None:
        return cached

    tracks = await asyncio.to_thread(_extract_search_sync, query, limit)
    _search_cache.set(cache_key, tracks)
    return tracks


async def get_stream_url(video_id: str) -> StreamInfo:
    """Get a cached or fresh direct audio-only stream URL for a YouTube video ID."""
    cached = _stream_cache.get(video_id)
    if cached is not None:
        return cached

    stream = await asyncio.to_thread(_extract_stream_sync, video_id)
    _stream_cache.set(video_id, stream)
    return stream
