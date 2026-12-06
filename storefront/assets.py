"""Pure-Python PNG icon & OpenGraph social card renderers plus PWA/SEO assets."""

from __future__ import annotations

from functools import lru_cache
import json
import struct
import zlib
from typing import Tuple

ICON_SVG = """<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 128 128">
  <defs>
    <linearGradient id="g" x1="0" y1="0" x2="1" y2="1">
      <stop offset="0%" stop-color="#00d632"/>
      <stop offset="100%" stop-color="#38bdf8"/>
    </linearGradient>
  </defs>
  <rect width="128" height="128" rx="28" fill="#070b14"/>
  <rect x="6" y="6" width="116" height="116" rx="22" fill="none" stroke="#1e293b" stroke-width="3"/>
  <line x1="34" y1="38" x2="94" y2="38" stroke="url(#g)" stroke-width="7" stroke-linecap="round"/>
  <line x1="34" y1="38" x2="64" y2="90" stroke="url(#g)" stroke-width="7" stroke-linecap="round"/>
  <line x1="94" y1="38" x2="64" y2="90" stroke="url(#g)" stroke-width="7" stroke-linecap="round"/>
  <circle cx="34" cy="38" r="12" fill="#00d632"/>
  <circle cx="94" cy="38" r="12" fill="#38bdf8"/>
  <circle cx="64" cy="90" r="12" fill="#f8fafc" stroke="url(#g)" stroke-width="5"/>
</svg>
"""

# Compact 5x7 pixel bitmap font for clean crisp OpenGraph headline rendering
_FONT_5X7 = {
    "A": ["01110", "10001", "10001", "11111", "10001", "10001", "10001"],
    "B": ["11110", "10001", "10001", "11110", "10001", "10001", "11110"],
    "C": ["01111", "10000", "10000", "10000", "10000", "10000", "01111"],
    "D": ["11110", "10001", "10001", "10001", "10001", "10001", "11110"],
    "E": ["11111", "10000", "10000", "11110", "10000", "10000", "11111"],
    "F": ["11111", "10000", "10000", "11110", "10000", "10000", "10000"],
    "G": ["01111", "10000", "10000", "10111", "10001", "10001", "01110"],
    "H": ["10001", "10001", "10001", "11111", "10001", "10001", "10001"],
    "I": ["11111", "00100", "00100", "00100", "00100", "00100", "11111"],
    "K": ["10001", "10010", "10100", "11000", "10100", "10010", "10001"],
    "L": ["10000", "10000", "10000", "10000", "10000", "10000", "11111"],
    "M": ["10001", "11011", "10101", "10101", "10001", "10001", "10001"],
    "N": ["10001", "11001", "10101", "10011", "10001", "10001", "10001"],
    "O": ["01110", "10001", "10001", "10001", "10001", "10001", "01110"],
    "P": ["11110", "10001", "10001", "11110", "10000", "10000", "10000"],
    "R": ["11110", "10001", "10001", "11110", "10100", "10010", "10001"],
    "S": ["01111", "10000", "10000", "01110", "00001", "00001", "11110"],
    "T": ["11111", "00100", "00100", "00100", "00100", "00100", "00100"],
    "U": ["10001", "10001", "10001", "10001", "10001", "10001", "01110"],
    "V": ["10001", "10001", "10001", "10001", "10001", "01010", "00100"],
    "W": ["10001", "10001", "10001", "10101", "10101", "11011", "10001"],
    "X": ["10001", "10001", "01010", "00100", "01010", "10001", "10001"],
    "Y": ["10001", "10001", "01010", "00100", "00100", "00100", "00100"],
    "Z": ["11111", "00001", "00010", "00100", "01000", "10000", "11111"],
    "0": ["01110", "10011", "10101", "10101", "11001", "10001", "01110"],
    "1": ["00100", "01100", "00100", "00100", "00100", "00100", "01110"],
    "2": ["01110", "10001", "00001", "00110", "01000", "10000", "11111"],
    "4": ["00010", "00110", "01010", "10010", "11111", "00010", "00010"],
    "8": ["01110", "10001", "10001", "01110", "10001", "10001", "01110"],
    "-": ["00000", "00000", "00000", "11111", "00000", "00000", "00000"],
    "+": ["00000", "00100", "00100", "11111", "00100", "00100", "00000"],
    ".": ["00000", "00000", "00000", "00000", "00000", "01100", "01100"],
    "/": ["00001", "00010", "00010", "00100", "01000", "01000", "10000"],
    ":": ["00000", "01100", "01100", "00000", "01100", "01100", "00000"],
    " ": ["00000", "00000", "00000", "00000", "00000", "00000", "00000"],
}


def _png_chunk(tag: bytes, data: bytes) -> bytes:
    crc = zlib.crc32(tag + data) & 0xFFFFFFFF
    return struct.pack("!I", len(data)) + tag + data + struct.pack("!I", crc)


def _encode_rgb_png(width: int, height: int, rgb_rows: list[bytearray]) -> bytes:
    raw = b"".join(b"\x00" + row for row in rgb_rows)
    ihdr = struct.pack("!IIBBBBB", width, height, 8, 2, 0, 0, 0)
    idat = zlib.compress(raw, level=6)
    return b"\x89PNG\r\n\x1a\n" + _png_chunk(b"IHDR", ihdr) + _png_chunk(b"IDAT", idat) + _png_chunk(b"IEND", b"")


def _draw_circle(
    rows: list[bytearray], width: int, height: int, cx: int, cy: int, radius: int, color: Tuple[int, int, int]
) -> None:
    r2 = radius * radius
    r, g, b = color
    for y in range(max(0, cy - radius), min(height, cy + radius + 1)):
        dy2 = (y - cy) ** 2
        row = rows[y]
        for x in range(max(0, cx - radius), min(width, cx + radius + 1)):
            if (x - cx) ** 2 + dy2 <= r2:
                off = x * 3
                row[off] = r
                row[off + 1] = g
                row[off + 2] = b


def _draw_thick_line(
    rows: list[bytearray],
    width: int,
    height: int,
    x0: int,
    y0: int,
    x1: int,
    y1: int,
    thickness: int,
    c0: Tuple[int, int, int],
    c1: Tuple[int, int, int],
) -> None:
    steps = max(abs(x1 - x0), abs(y1 - y0), 1)
    for i in range(steps + 1):
        t = i / steps
        x = int(round(x0 + (x1 - x0) * t))
        y = int(round(y0 + (y1 - y0) * t))
        col = (
            int(c0[0] + (c1[0] - c0[0]) * t),
            int(c0[1] + (c1[1] - c0[1]) * t),
            int(c0[2] + (c1[2] - c0[2]) * t),
        )
        _draw_circle(rows, width, height, x, y, thickness, col)


def _draw_text(
    rows: list[bytearray],
    width: int,
    height: int,
    x: int,
    y: int,
    text: str,
    scale: int,
    color: Tuple[int, int, int],
) -> None:
    r, g, b = color
    cursor_x = x
    for ch in text.upper():
        glyph = _FONT_5X7.get(ch, _FONT_5X7[" "])
        for gy, bits in enumerate(glyph):
            for gx, bit in enumerate(bits):
                if bit == "1":
                    px0 = cursor_x + gx * scale
                    py0 = y + gy * scale
                    for py in range(max(0, py0), min(height, py0 + scale)):
                        row = rows[py]
                        for px in range(max(0, px0), min(width, px0 + scale)):
                            off = px * 3
                            row[off] = r
                            row[off + 1] = g
                            row[off + 2] = b
        cursor_x += 6 * scale


@lru_cache(maxsize=4)
def render_icon_png(size: int) -> bytes:
    """Render an RGB PNG square icon for the PWA manifest and Apple Touch Icon."""
    s = max(64, int(size))
    bg = bytes((7, 11, 20))
    rows = [bytearray(bg * s) for _ in range(s)]

    # Subtle slate frame border
    frame_pad = max(3, s // 32)
    for y in range(frame_pad, s - frame_pad):
        if y < frame_pad + 3 or y >= s - frame_pad - 3:
            for x in range(frame_pad, s - frame_pad):
                off = x * 3
                rows[y][off : off + 3] = b"\x1e\x29\x3b"
        else:
            for bx in list(range(frame_pad, frame_pad + 3)) + list(range(s - frame_pad - 3, s - frame_pad)):
                off = bx * 3
                rows[y][off : off + 3] = b"\x1e\x29\x3b"

    x_left, x_right, x_mid = int(s * 0.27), int(s * 0.73), int(s * 0.50)
    y_top, y_bot = int(s * 0.30), int(s * 0.72)
    thick = max(3, s // 26)
    node_r = max(7, s // 10)
    emerald = (0, 214, 50)
    cyan = (56, 189, 248)
    white = (248, 250, 252)

    _draw_thick_line(rows, s, s, x_left, y_top, x_right, y_top, thick, emerald, cyan)
    _draw_thick_line(rows, s, s, x_left, y_top, x_mid, y_bot, thick, emerald, white)
    _draw_thick_line(rows, s, s, x_right, y_top, x_mid, y_bot, thick, cyan, white)

    _draw_circle(rows, s, s, x_left, y_top, node_r, emerald)
    _draw_circle(rows, s, s, x_right, y_top, node_r, cyan)
    _draw_circle(rows, s, s, x_mid, y_bot, node_r, white)

    return _encode_rgb_png(s, s, rows)


@lru_cache(maxsize=1)
def render_og_card_png() -> bytes:
    """Render a crisp 1200x630 OpenGraph / Twitter social preview PNG card."""
    w, h = 1200, 630
    rows: list[bytearray] = []
    for y in range(h):
        # Smooth dark navy vertical gradient with faint grid lines every 48px
        shade = int(7 + (y / h) * 9)
        is_hgrid = (y % 48) == 0
        row = bytearray(w * 3)
        for x in range(w):
            off = x * 3
            if is_hgrid or (x % 48) == 0:
                row[off] = 17
                row[off + 1] = 27
                row[off + 2] = 46
            else:
                row[off] = shade
                row[off + 1] = shade + 5
                row[off + 2] = shade + 16
        rows.append(row)

    # Top accent gradient stripe
    for y in range(0, 8):
        row = rows[y]
        for x in range(w):
            t = x / w
            off = x * 3
            row[off] = int(0 + 56 * t)
            row[off + 1] = int(214 + (189 - 214) * t)
            row[off + 2] = int(50 + (248 - 50) * t)

    # Right-side mesh triangle constellation
    emerald = (0, 214, 50)
    cyan = (56, 189, 248)
    white = (248, 250, 252)
    muted = (148, 163, 184)
    _draw_thick_line(rows, w, h, 860, 190, 1080, 190, 8, emerald, cyan)
    _draw_thick_line(rows, w, h, 860, 190, 970, 410, 8, emerald, white)
    _draw_thick_line(rows, w, h, 1080, 190, 970, 410, 8, cyan, white)
    _draw_circle(rows, w, h, 860, 190, 26, emerald)
    _draw_circle(rows, w, h, 1080, 190, 26, cyan)
    _draw_circle(rows, w, h, 970, 410, 26, white)

    # Crisp bitmap typography
    _draw_text(rows, w, h, 72, 118, "LOOM FABRIC", 11, white)
    _draw_text(rows, w, h, 72, 232, "INVISIBLE AI MESH", 7, cyan)
    _draw_text(rows, w, h, 72, 312, "FOR GAMERS + TEAMS", 7, emerald)
    _draw_text(rows, w, h, 72, 416, "ZERO FPS DROP  /  PII AIRLOCK  /  PORT 8088", 3, muted)
    _draw_text(rows, w, h, 72, 470, "FREE COMMUNITY EDITION  +  CASH APP PAY", 3, emerald)

    return _encode_rgb_png(w, h, rows)


def build_manifest(base_url: str) -> dict:
    """Build the installable Web App Manifest for Loom Fabric Storefront."""
    clean_base = (base_url or "").rstrip("/")
    start_url = f"{clean_base}/" if clean_base else "/"
    return {
        "name": "Loom Fabric — Invisible AI Mesh & Enterprise Gateway",
        "short_name": "Loom Fabric",
        "description": "Zero-FPS-drop local AI mesh for gamers and zero-trust PII airlock gateway for teams.",
        "start_url": start_url,
        "scope": "/",
        "display": "standalone",
        "background_color": "#070b14",
        "theme_color": "#070b14",
        "icons": [
            {"src": "/icon-192.png", "sizes": "192x192", "type": "image/png", "purpose": "any maskable"},
            {"src": "/icon-512.png", "sizes": "512x512", "type": "image/png", "purpose": "any maskable"},
            {"src": "/icon.svg", "sizes": "any", "type": "image/svg+xml", "purpose": "any"},
        ],
    }


SERVICE_WORKER_JS = """/* Loom Fabric Storefront PWA Service Worker */
const CACHE_NAME = 'loom-storefront-v2';
const SHELL_URLS = ['/', '/manifest.webmanifest', '/icon-192.png', '/icon-512.png', '/icon.svg'];

self.addEventListener('install', (event) => {
  event.waitUntil(
    caches.open(CACHE_NAME).then((cache) => cache.addAll(SHELL_URLS)).catch(() => null)
  );
  self.skipWaiting();
});

self.addEventListener('activate', (event) => {
  event.waitUntil(
    caches.keys().then((keys) =>
      Promise.all(keys.filter((k) => k !== CACHE_NAME).map((k) => caches.delete(k)))
    )
  );
  self.clients.claim();
});

self.addEventListener('fetch', (event) => {
  if (event.request.method !== 'GET') return;
  const url = new URL(event.request.url);
  if (url.pathname.startsWith('/api/') || url.pathname.startsWith('/webhooks/') || url.pathname === '/health') {
    event.respondWith(fetch(event.request));
    return;
  }
  event.respondWith(
    fetch(event.request)
      .then((res) => {
        if (res && res.status === 200) {
          const clone = res.clone();
          caches.open(CACHE_NAME).then((cache) => cache.put(event.request, clone)).catch(() => null);
        }
        return res;
      })
      .catch(() => caches.match(event.request))
  );
});
"""


def build_robots_txt(base_url: str) -> str:
    clean_base = (base_url or "").rstrip("/")
    sitemap_line = f"Sitemap: {clean_base}/sitemap.xml\n" if clean_base else ""
    return f"User-agent: *\nAllow: /\nDisallow: /api/orders/\nDisallow: /webhooks/\n{sitemap_line}"


def build_sitemap_xml(base_url: str) -> str:
    clean_base = (base_url or "").rstrip("/")
    loc = f"{clean_base}/" if clean_base else "/"
    return (
        '<?xml version="1.0" encoding="UTF-8"?>\n'
        '<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">\n'
        f"  <url><loc>{loc}</loc><changefreq>weekly</changefreq><priority>1.0</priority></url>\n"
        "</urlset>\n"
    )
