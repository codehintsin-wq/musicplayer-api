import http from 'node:http';
import { execFile } from 'node:child_process';
import path from 'node:path';
import { fileURLToPath } from 'node:url';
import { promisify } from 'node:util';

const execFileAsync = promisify(execFile);
const __dirname = path.dirname(fileURLToPath(import.meta.url));
const YTDLP_BIN = path.join(__dirname, 'yt-dlp');

const PORT = Number(process.env.PORT || 8000);
const HOST = process.env.HOST || '0.0.0.0';
const STREAM_CACHE_TTL_MS = Number(process.env.STREAM_CACHE_TTL_SECONDS || 14400) * 1000;
const SEARCH_CACHE_TTL_MS = Number(process.env.SEARCH_CACHE_TTL_SECONDS || 900) * 1000;

const TRENDING_QUERIES = {
  malayalam: 'latest malayalam hit songs audio',
  hindi: 'latest bollywood hindi hit songs audio',
  tamil: 'latest tamil hit songs audio',
  global: 'top global pop hits music audio',
  chill: 'lofi chill beats music mix',
};

class TTLCache {
  constructor(ttlMs) {
    this.ttlMs = ttlMs;
    this.store = new Map();
  }
  get(key) {
    const entry = this.store.get(key);
    if (!entry) return null;
    if (Date.now() >= entry.expiresAt) {
      this.store.delete(key);
      return null;
    }
    return entry.value;
  }
  set(key, value) {
    this.store.set(key, { expiresAt: Date.now() + this.ttlMs, value });
  }
}

const searchCache = new TTLCache(SEARCH_CACHE_TTL_MS);
const streamCache = new TTLCache(STREAM_CACHE_TTL_MS);

function bestThumbnail(entry, videoId) {
  const thumbs = entry?.thumbnails || [];
  if (thumbs.length > 0 && thumbs[thumbs.length - 1]?.url) {
    return thumbs[thumbs.length - 1].url;
  }
  if (entry?.thumbnail) return String(entry.thumbnail);
  return `https://i.ytimg.com/vi/${videoId}/hqdefault.jpg`;
}

async function searchTracks(query, limit = 15) {
  const cacheKey = `${query.trim().toLowerCase()}::${limit}`;
  const cached = searchCache.get(cacheKey);
  if (cached) return cached;

  const { stdout } = await execFileAsync(
    YTDLP_BIN,
    [
      '--dump-single-json',
      '--flat-playlist',
      '--no-warnings',
      '--quiet',
      `ytsearch${limit}:${query}`,
    ],
    { maxBuffer: 10 * 1024 * 1024 }
  );

  const info = JSON.parse(stdout);
  const tracks = (info.entries || [])
    .filter((entry) => entry?.id)
    .map((entry) => ({
      id: entry.id,
      title: entry.title || 'Unknown Title',
      artist: entry.uploader || entry.channel || 'YouTube Music',
      duration: entry.duration ? Math.round(Number(entry.duration)) : null,
      thumbnail: bestThumbnail(entry, entry.id),
    }));

  searchCache.set(cacheKey, tracks);
  return tracks;
}

async function resolveStream(videoId) {
  const cached = streamCache.get(videoId);
  if (cached) return cached;

  const { stdout } = await execFileAsync(
    YTDLP_BIN,
    [
      '--dump-single-json',
      '--no-warnings',
      '--quiet',
      '-f',
      'bestaudio[ext=m4a]/bestaudio/best',
      `https://www.youtube.com/watch?v=${videoId}`,
    ],
    { maxBuffer: 10 * 1024 * 1024 }
  );

  const info = JSON.parse(stdout);
  if (!info?.url) {
    throw new Error(`Could not resolve audio stream for video_id=${videoId}`);
  }

  const streamInfo = {
    id: videoId,
    title: info.title || 'Unknown Title',
    artist: info.uploader || info.channel || 'YouTube Music',
    duration: info.duration ? Math.round(Number(info.duration)) : null,
    thumbnail: bestThumbnail(info, videoId),
    stream_url: info.url,
    ext: info.ext || 'm4a',
    abr: info.abr ?? null,
    expires_in: Math.floor(STREAM_CACHE_TTL_MS / 1000),
  };

  streamCache.set(videoId, streamInfo);
  return streamInfo;
}

function sendJson(res, statusCode, payload) {
  res.writeHead(statusCode, {
    'Content-Type': 'application/json',
    'Access-Control-Allow-Origin': '*',
    'Access-Control-Allow-Methods': 'GET, OPTIONS',
    'Access-Control-Allow-Headers': '*',
  });
  res.end(JSON.stringify(payload));
}

const server = http.createServer(async (req, res) => {
  if (req.method === 'OPTIONS') {
    res.writeHead(204, {
      'Access-Control-Allow-Origin': '*',
      'Access-Control-Allow-Methods': 'GET, OPTIONS',
      'Access-Control-Allow-Headers': '*',
    });
    res.end();
    return;
  }

  const url = new URL(req.url || '/', `http://${req.headers.host || 'localhost'}`);

  try {
    if (url.pathname === '/health') {
      sendJson(res, 200, { status: 'ok', ytdlp: YTDLP_BIN });
      return;
    }

    if (url.pathname === '/search') {
      const q = (url.searchParams.get('q') || '').trim();
      const limit = Math.min(30, Math.max(1, Number(url.searchParams.get('limit') || 15)));
      if (!q) {
        sendJson(res, 400, { detail: 'Missing query parameter q' });
        return;
      }
      const tracks = await searchTracks(q, limit);
      sendJson(res, 200, tracks);
      return;
    }

    if (url.pathname === '/trending') {
      const category = (url.searchParams.get('category') || 'malayalam').toLowerCase();
      const limit = Math.min(25, Math.max(1, Number(url.searchParams.get('limit') || 12)));
      const query = TRENDING_QUERIES[category] || `${category} hit songs audio`;
      const tracks = await searchTracks(query, limit);
      sendJson(res, 200, tracks);
      return;
    }

    if (url.pathname === '/stream') {
      const id = (url.searchParams.get('id') || '').trim();
      if (!id) {
        sendJson(res, 400, { detail: 'Missing query parameter id' });
        return;
      }
      const streamInfo = await resolveStream(id);
      sendJson(res, 200, streamInfo);
      return;
    }

    sendJson(res, 404, { detail: 'Not found' });
  } catch (err) {
    sendJson(res, 502, { detail: err?.message || 'Internal server error' });
  }
});

server.listen(PORT, HOST, () => {
  console.log(`MusicPlayer yt-dlp server listening on http://${HOST}:${PORT}`);
});
