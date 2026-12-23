"""Shows a file from a backup without downloading it.

Whatever is in a backup is untrusted. Text goes to the console as data, never as HTML, and a picture is sent only
when its first bytes say that it is one of a few plain formats. SVG is text here, because it can carry scripts.
"""

from __future__ import annotations

TEXT_LIMIT = 1 << 20
IMAGE_LIMIT = 30 << 20
MAGIC = [
    (b"\x89PNG\r\n\x1a\n", "image/png"), (b"\xff\xd8\xff", "image/jpeg"), (b"GIF87a", "image/gif"), (b"GIF89a", "image/gif"),
    (b"BM", "image/bmp"), (b"\x00\x00\x01\x00", "image/x-icon"),
]  # fmt: skip


def image_type(head: bytes) -> str:
    if head[:4] == b"RIFF" and head[8:12] == b"WEBP":
        return "image/webp"
    if head[:2] == b"BM" and head[6:10] != bytes(4):  # reserved bytes, zero in every bitmap
        return ""
    return next((t for m, t in MAGIC if head.startswith(m)), "")


def _utf16(data: bytes) -> str:
    """The byte order of UTF-16 without a mark: Windows logs and .reg exports are often like that."""
    part = data[:4000]
    odd, even = part[1::2].count(0), part[::2].count(0)
    n = max(1, len(part) // 2)
    return "utf-16-le" if odd > 0.6 * n and even < 0.1 * n else "utf-16-be" if even > 0.6 * n and odd < 0.1 * n else ""


def decode(data: bytes, cut_front: bool = False) -> str | None:
    """The file as text, or None when it is not text. ``cut_front``: the start was left out, maybe inside a character."""
    for mark, name in ((b"\xef\xbb\xbf", "utf-8"), (b"\xff\xfe", "utf-16-le"), (b"\xfe\xff", "utf-16-be")):
        if data.startswith(mark):
            return data[len(mark) :].decode(name, "replace")
    if name := _utf16(data):
        return data.decode(name, "replace")
    if b"\0" in data:
        return None
    skip = next((i for i, b in enumerate(data[:4]) if b & 0xC0 != 0x80), 0) if cut_front else 0
    try:
        return data[skip:].decode()
    except UnicodeDecodeError as e:
        if e.start >= len(data) - skip - 4 and e.reason == "unexpected end of data":  # cut inside the last character
            return data[skip:].decode("utf-8", "ignore")
    odd = sum(b < 32 and b not in b"\t\n\r\f\x1b" for b in data[:65536])
    return data.decode("cp1252", "replace") if odd <= len(data[:65536]) / 200 else None


def hexdump(data: bytes) -> str:
    rows = (data[i : i + 16] for i in range(0, len(data), 16))
    return "\n".join(f"{i * 16:08x}  {r.hex(' '):<47}  {''.join(chr(b) if 32 <= b < 127 else '.' for b in r)}" for i, r in enumerate(rows))


def describe(data: bytes, size: int, tail: bool) -> dict:
    """What the console needs to show this part of a file."""
    start = max(0, size - len(data)) if tail else 0
    if start == 0 and (kind := image_type(data[:16])):
        return {"kind": "image" if size <= IMAGE_LIMIT else "large-image", "type": kind, "size": size}
    if (text := decode(data, cut_front=start > 0)) is None:
        return {"kind": "binary", "size": size, "shown": min(len(data), 4096), "text": hexdump(data[:4096])}
    if start and "\n" in text[:10000]:
        text = text.split("\n", 1)[1]  # begin with a whole line
    return {"kind": "text", "size": size, "shown": len(data), "tail": tail, "text": text}
