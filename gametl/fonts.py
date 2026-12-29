"""Проверка, есть ли в шрифте кириллица (TTF, OTF, TTC, WOFF)."""

import struct
import zlib

FONT_EXT = (".ttf", ".otf", ".ttc", ".woff", ".woff2")
CYRILLIC = [*range(0x410, 0x450), 0x401, 0x451]


def _cmap(data: bytes) -> bytes | None:
    if data[:4] == b"wOFF":
        count = struct.unpack_from(">H", data, 12)[0]
        for i in range(count):
            tag, off, packed, size = struct.unpack_from(">4sIII", data, 44 + i * 20)
            if tag == b"cmap":
                raw = data[off:off + packed]
                return zlib.decompress(raw) if packed < size else raw
        return None
    start = struct.unpack_from(">I", data, 12)[0] if data[:4] == b"ttcf" else 0
    if data[start:start + 4] not in (b"\0\1\0\0", b"OTTO", b"true"):
        return None
    for i in range(struct.unpack_from(">H", data, start + 4)[0]):
        tag, _, off, size = struct.unpack_from(">4sIII", data, start + 12 + i * 16)
        if tag == b"cmap":
            return data[off:off + size]
    return None


def _has(sub: bytes, code: int) -> bool:
    fmt = struct.unpack_from(">H", sub)[0]
    if fmt == 4:
        n = struct.unpack_from(">H", sub, 6)[0] // 2
        ends = struct.unpack_from(f">{n}H", sub, 14)
        starts = struct.unpack_from(f">{n}H", sub, 16 + 2 * n)
        deltas = struct.unpack_from(f">{n}H", sub, 16 + 4 * n)
        ranges_at = 16 + 6 * n
        for i in range(n):
            if starts[i] <= code <= ends[i]:
                ro = struct.unpack_from(">H", sub, ranges_at + 2 * i)[0]
                if ro == 0:
                    return (code + deltas[i]) & 0xFFFF != 0
                at = ranges_at + 2 * i + ro + 2 * (code - starts[i])
                return at + 2 <= len(sub) and struct.unpack_from(">H", sub, at)[0] != 0
    elif fmt == 12:
        for i in range(struct.unpack_from(">I", sub, 12)[0]):
            a, b, _ = struct.unpack_from(">III", sub, 16 + i * 12)
            if a <= code <= b:
                return True
    return False


def has_cyrillic(data: bytes) -> bool | None:
    """None: формат не разобрали (например, woff2), надо проверить глазами."""
    try:
        cmap = _cmap(data)
        if cmap is None:
            return None
        subs = [cmap[struct.unpack_from(">HHI", cmap, 4 + i * 8)[2]:]
                for i in range(struct.unpack_from(">H", cmap, 2)[0])]
        return any(all(_has(s, c) for c in CYRILLIC) for s in subs)
    except (struct.error, zlib.error, IndexError):
        return None
