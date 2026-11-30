"""FastAPI micro-server providing ad-free YouTube audio search and stream resolution."""

from __future__ import annotations

import os
from fastapi import FastAPI, HTTPException, Query, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import StreamingResponse
import httpx

from ytdlp_service import StreamInfo, TrackItem, get_stream_url, search_tracks

app = FastAPI(
    title="MusicPlayer yt-dlp Micro-Server",
    version="1.1.0",
    description="Resolves and proxies ad-free YouTube audio-only streams via yt-dlp.",
)

cors_origins = os.getenv("CORS_ORIGINS", "*").split(",")
app.add_middleware(
    CORSMiddleware,
    allow_origins=[origin.strip() for origin in cors_origins],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

_proxy_client = httpx.AsyncClient(
    timeout=None,
    follow_redirects=True,
    limits=httpx.Limits(max_keepalive_connections=20, max_connections=50),
)

TRENDING_QUERIES: dict[str, str] = {
    "malayalam": "latest malayalam hit songs audio",
    "hindi": "latest bollywood hindi hit songs audio",
    "tamil": "latest tamil hit songs audio",
    "global": "top global pop hits music audio",
    "chill": "lofi chill beats music mix",
}


@app.get("/health")
async def health() -> dict[str, str]:
    """Simple liveness probe."""
    return {"status": "ok"}


@app.get("/search", response_model=list[TrackItem])
async def search(
    q: str = Query(..., min_length=1, description="Song name, artist, or YouTube query"),
    limit: int = Query(15, ge=1, le=30),
) -> list[TrackItem]:
    """Search YouTube for music tracks."""
    try:
        return await search_tracks(q, limit=limit)
    except Exception as exc:
        raise HTTPException(status_code=502, detail=f"Search failed: {exc}") from exc


@app.get("/trending", response_model=list[TrackItem])
async def trending(
    category: str = Query("malayalam", description="malayalam | hindi | tamil | global | chill"),
    limit: int = Query(12, ge=1, le=25),
) -> list[TrackItem]:
    """Return trending tracks for a given category."""
    query = TRENDING_QUERIES.get(category.lower(), f"{category} hit songs audio")
    try:
        return await search_tracks(query, limit=limit)
    except Exception as exc:
        raise HTTPException(status_code=502, detail=f"Trending fetch failed: {exc}") from exc


@app.get("/stream", response_model=StreamInfo)
async def stream(
    id: str = Query(..., min_length=5, max_length=32, description="YouTube video ID"),
) -> StreamInfo:
    """Resolve a fresh, ad-free audio-only stream URL for the given YouTube video ID."""
    try:
        return await get_stream_url(id)
    except ValueError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except Exception as exc:
        raise HTTPException(status_code=502, detail=f"Stream resolution failed: {exc}") from exc


@app.get("/proxy")
async def proxy_audio(
    request: Request,
    id: str = Query(..., min_length=5, max_length=32, description="YouTube video ID"),
) -> StreamingResponse:
    """Proxy audio bytes with Range support to avoid IP-mismatch 403 errors on mobile."""
    try:
        info = await get_stream_url(id)
    except ValueError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except Exception as exc:
        raise HTTPException(status_code=502, detail=f"Stream resolution failed: {exc}") from exc

    upstream_headers: dict[str, str] = {}
    range_header = request.headers.get("range")
    if range_header:
        upstream_headers["Range"] = range_header

    req = _proxy_client.build_request("GET", info.stream_url, headers=upstream_headers)
    resp = await _proxy_client.send(req, stream=True)

    passthrough_headers: dict[str, str] = {}
    for key in ("content-length", "content-range", "accept-ranges"):
        if key in resp.headers:
            passthrough_headers[key] = resp.headers[key]
    if "accept-ranges" not in passthrough_headers:
        passthrough_headers["Accept-Ranges"] = "bytes"

    media_type = resp.headers.get("content-type") or "audio/mp4"

    async def body_stream():
        try:
            async for chunk in resp.aiter_bytes(chunk_size=65536):
                yield chunk
        finally:
            await resp.aclose()

    return StreamingResponse(
        body_stream(),
        status_code=resp.status_code,
        headers=passthrough_headers,
        media_type=media_type,
    )
