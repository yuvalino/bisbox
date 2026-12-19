"""Private decompression helpers shared by the small engines (wrp, rtm, tex).

Three schemes turn up in Bohemia's binary files:

* the "expand unknown input length" LZSS used everywhere before Arma 2 (a 4 KiB
  sliding window pre-filled with spaces, followed by an additive checksum),
* LZO1X-1, used from Arma 2 onwards (OPRW 23+, BMTR 4+, DXT mipmaps),
* the byte run-length scheme of the oldest indexed paa/pac mipmaps.

Everything here works on ``bytes``-like buffers and returns ``(data, consumed)``
so a caller reading a stream of unknown-length compressed blocks can carry on
after each one.
"""

from __future__ import annotations

import struct

__all__ = ['LzError', 'lzss_decompress', 'lzss_compress', 'lzo1x_decompress',
           'lzo1x_compress_stored', 'rle_decompress']


class LzError(ValueError):
    """Raised when a compressed block is damaged or truncated."""


def lzss_decompress(data, offset: int, expected: int, *, signed_checksum: bool = False,
                    verify: bool = True) -> tuple[bytes, int]:
    """Expand one BIS LZSS block of ``expected`` output bytes found at ``offset``.

    Returns ``(output, consumed)`` where ``consumed`` includes the 4 trailing
    checksum bytes.  The checksum is the plain sum of the output bytes
    (``signed_checksum`` sums them as signed chars, as pbo entries do).
    """
    out = bytearray()
    pos = offset
    end = len(data)
    try:
        while len(out) < expected:
            flags = data[pos]
            pos += 1
            for bit in range(8):
                if len(out) >= expected:
                    break
                if flags & (1 << bit):
                    out.append(data[pos])
                    pos += 1
                else:
                    b1 = data[pos]
                    b2 = data[pos + 1]
                    pos += 2
                    rpos = len(out) - (b1 | ((b2 & 0xF0) << 4))
                    rlen = min((b2 & 0x0F) + 3, expected - len(out))
                    if rpos < 0:
                        # the window starts out full of spaces
                        pad = min(-rpos, rlen)
                        out += b' ' * pad
                        rpos += pad
                        rlen -= pad
                    for _ in range(rlen):
                        out.append(out[rpos])
                        rpos += 1
    except IndexError:
        raise LzError('lzss: premature end of data') from None
    if pos + 4 > end:
        raise LzError('lzss: missing checksum')
    (stored,) = struct.unpack_from('<I', data, pos)
    pos += 4
    if verify:
        if signed_checksum:
            calc = sum(b - 256 if b > 127 else b for b in out) & 0xFFFFFFFF
        else:
            calc = sum(out) & 0xFFFFFFFF
        if calc != stored:
            raise LzError('lzss: checksum mismatch')
    return bytes(out), pos - offset


def lzss_compress(data: bytes) -> bytes:
    """Encode ``data`` as a valid (literal-only) BIS LZSS block with checksum.

    No matching is attempted: the output is 9/8 of the input.  It exists so
    tests and writers can produce blocks the reader (and the game) accepts.
    """
    out = bytearray()
    for i in range(0, len(data), 8):
        chunk = data[i:i + 8]
        out.append((1 << len(chunk)) - 1)
        out += chunk
    out += struct.pack('<I', sum(data) & 0xFFFFFFFF)
    return bytes(out)


def lzo1x_decompress(data, offset: int, expected: int) -> tuple[bytes, int]:
    """Expand one LZO1X block producing exactly ``expected`` bytes.

    Returns ``(output, consumed)``.  The stream carries its own end marker, so
    ``consumed`` is exact and the caller can continue reading behind it.
    """
    src = data
    ip = offset
    out = bytearray()
    # What an instruction byte below 16 means depends on what came before it:
    START, AFTER_LITERALS, AFTER_MATCH_LITERALS = 0, 1, 2
    try:
        mode = START
        t = src[ip]
        ip += 1
        if t > 17:
            t -= 17
            out += src[ip:ip + t]
            ip += t
            mode = AFTER_MATCH_LITERALS if t < 4 else AFTER_LITERALS
            t = src[ip]
            ip += 1
        while True:
            if t >= 64:
                m_pos = len(out) - 1 - ((t >> 2) & 7) - (src[ip] << 3)
                ip += 1
                length = (t >> 5) + 1
            elif t >= 32:
                length = t & 31
                if length == 0:
                    while src[ip] == 0:
                        length += 255
                        ip += 1
                    length += 31 + src[ip]
                    ip += 1
                length += 2
                m_pos = len(out) - 1 - ((src[ip] >> 2) + (src[ip + 1] << 6))
                ip += 2
            elif t >= 16:
                m_pos = len(out) - ((t & 8) << 11)
                length = t & 7
                if length == 0:
                    while src[ip] == 0:
                        length += 255
                        ip += 1
                    length += 7 + src[ip]
                    ip += 1
                length += 2
                m_pos -= (src[ip] >> 2) + (src[ip + 1] << 6)
                ip += 2
                if m_pos == len(out):
                    break  # end of stream marker
                m_pos -= 0x4000
            elif mode == START:
                # a run of literals
                if t == 0:
                    while src[ip] == 0:
                        t += 255
                        ip += 1
                    t += 15 + src[ip]
                    ip += 1
                t += 3
                out += src[ip:ip + t]
                ip += t
                mode = AFTER_LITERALS
                t = src[ip]
                ip += 1
                continue
            elif mode == AFTER_LITERALS:
                m_pos = len(out) - 0x801 - (t >> 2) - (src[ip] << 2)
                ip += 1
                length = 3
            else:
                m_pos = len(out) - 1 - (t >> 2) - (src[ip] << 2)
                ip += 1
                length = 2
            if m_pos < 0:
                raise LzError('lzo: look-behind overrun')
            if len(out) - m_pos >= length:
                out += out[m_pos:m_pos + length]
            else:  # the match overlaps what it produces
                for _ in range(length):
                    out.append(out[m_pos])
                    m_pos += 1
            # up to three literals ride in the low bits of the match
            t = src[ip - 2] & 3
            if t:
                out += src[ip:ip + t]
                ip += t
                mode = AFTER_MATCH_LITERALS
            else:
                mode = START
            t = src[ip]
            ip += 1
    except IndexError:
        raise LzError('lzo: premature end of data') from None
    if len(out) != expected:
        raise LzError(f'lzo: produced {len(out)} bytes, expected {expected}')
    return bytes(out), ip - offset


def lzo1x_compress_stored(data: bytes) -> bytes:
    """Wrap ``data`` in a valid LZO1X stream made of one literal run.

    No compression is attempted; used by tests and writers.
    """
    n = len(data)
    out = bytearray()
    if n == 0:
        pass
    elif n <= 238:
        out.append(n + 17)
    else:
        out.append(0)
        rest = n - 18
        while rest > 255:
            out.append(0)
            rest -= 255
        out.append(rest)
    out += data
    out += b'\x11\x00\x00'
    return bytes(out)


def rle_decompress(data, offset: int, expected: int) -> tuple[bytes, int]:
    """Expand the run-length scheme of old indexed paa/pac mipmaps.

    A control byte with the top bit set repeats the next byte ``(c - 0x80) + 1``
    times; otherwise ``c + 1`` literal bytes follow.
    """
    out = bytearray()
    pos = offset
    try:
        while len(out) < expected:
            c = data[pos]
            pos += 1
            if c & 0x80:
                out += bytes([data[pos]]) * (c - 0x80 + 1)
                pos += 1
            else:
                out += data[pos:pos + c + 1]
                pos += c + 1
    except IndexError:
        raise LzError('rle: premature end of data') from None
    return bytes(out[:expected]), pos - offset
