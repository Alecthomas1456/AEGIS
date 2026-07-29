"""Turning AEGIS imagery into something an agent can actually look at.

MCP carries images as base64 content blocks. Models have finite context, so
frames are downscaled and JPEG-recompressed before they are handed over: a
1080p still is ~2 MB, and a dozen of those will blow up a conversation for no
gain in what can be seen.
"""
from __future__ import annotations

import base64
import io
import logging

from mcp.server.fastmcp import Image

log = logging.getLogger("aegis.mcp.images")

# Long edge, in pixels. Enough to read a face, a logo or a plate region; small
# enough that a 16-frame review stays affordable.
MAX_EDGE = 768
JPEG_QUALITY = 78


def to_image(data: bytes, *, max_edge: int = MAX_EDGE) -> Image | None:
    """Downscale and re-encode, then wrap as an MCP image block."""
    if not data:
        return None
    shrunk = _shrink(data, max_edge)
    return Image(data=shrunk, format="jpeg")


def to_data_url(data: bytes, *, max_edge: int = MAX_EDGE) -> str:
    shrunk = _shrink(data, max_edge)
    return "data:image/jpeg;base64," + base64.b64encode(shrunk).decode("ascii")


def _shrink(data: bytes, max_edge: int) -> bytes:
    """Best-effort resize. Returns the original bytes if PIL is unavailable."""
    try:
        from PIL import Image as PILImage
    except ImportError:
        log.debug("Pillow unavailable — sending image at original size")
        return data

    try:
        with PILImage.open(io.BytesIO(data)) as im:
            im = im.convert("RGB")
            longest = max(im.size)
            if longest > max_edge:
                scale = max_edge / longest
                im = im.resize(
                    (max(1, int(im.width * scale)), max(1, int(im.height * scale))),
                    PILImage.LANCZOS,
                )
            out = io.BytesIO()
            im.save(out, format="JPEG", quality=JPEG_QUALITY, optimize=True)
            return out.getvalue()
    except (OSError, ValueError) as e:
        log.warning("could not re-encode image (%s) — sending as-is", e)
        return data
