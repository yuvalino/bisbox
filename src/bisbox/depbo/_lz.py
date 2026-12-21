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
           'lzo1x_compress_stored', 'lzo1x_999_compress', 'rle_decompress']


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


_LZO_WINDOW = 0xBFFF     # farthest match distance
_LZO_LOOKAHEAD = 2048    # longest match
_LZO_BEST_OFF = 34       # lengths for which the nearest offset is remembered


def _lzo999_cost(m_len: int, m_off: int, lit: int) -> int:
    """Bytes a match takes once coded, or -1 when it cannot be coded."""
    if m_len < 2:
        return -1
    if m_len == 2:
        return 2 if m_off <= 0x400 and 0 < lit < 4 else -1
    if m_len <= 8 and m_off <= 0x800:
        return 2
    if m_len == 3 and m_off <= 0xC00 and lit >= 4:
        return 2
    if m_off <= 0x4000:
        extra = m_len - 33
    elif m_off <= 0xBFFF:
        extra = m_len - 9
    else:
        return -1
    if extra <= 0:
        return 3
    return 4 + (extra - 1) // 255


def _lzo999_shorten(m_len: int, m_off: int, best_off: list) -> tuple[int, int]:
    """Trade a byte or two of match length for a much nearer offset."""
    if m_len <= 3 or m_off <= 0x800:
        return m_len, m_off
    if m_len <= 9 and 0 < best_off[m_len - 1] <= 0x800:
        return m_len - 1, best_off[m_len - 1]
    if m_off > 0x4000:
        if m_len == 10 and 0 < best_off[8] <= 0x800:
            return 8, best_off[8]
        if 10 <= m_len <= 34 and 0 < best_off[m_len - 1] <= 0x4000:
            return m_len - 1, best_off[m_len - 1]
    return m_len, m_off


def lzo1x_999_compress(data: bytes) -> bytes:
    """LZO1X-999 (level 8) stream for ``data``, including the end marker."""
    src = bytes(data)
    n = len(src)
    out = bytearray()
    window = _LZO_WINDOW
    max_look = _LZO_LOOKAHEAD
    max_chain = 2048
    # Dictionary: positions sharing a 3-byte hash are chained newest first,
    # and the newest position of every byte pair is kept on its own.
    head3 = [-1] * 0x4000
    succ3 = [0] * n
    best3 = [0] * n          # best match length found when a position was searched
    head2 = [-1] * 0x10000
    no_best = [0] * _LZO_BEST_OFF
    best_off = no_best

    def insert(p: int) -> None:
        # the last two positions are never looked up again
        if p + 3 <= n:
            b0 = src[p]
            b1 = src[p + 1]
            key = ((40799 * ((((b0 << 5) ^ b1) << 5) ^ src[p + 2])) >> 5) & 0x3FFF
            succ3[p] = head3[key]
            head3[key] = p
            best3[p] = max_look + 1
            head2[b0 | (b1 << 8)] = p

    def search(bp: int, chain: int) -> tuple[int, int, int]:
        """Longest match at ``bp``: ``(length, offset, bytes left)``."""
        nonlocal best_off
        left = n - bp
        if left <= 1:
            if left == 1:
                best3[bp] = max_look + 1
            return left, 0, left
        look = left if left < max_look else max_look
        low = bp - window if bp > window else 0
        b0 = src[bp]
        b1 = src[bp + 1]
        pair = b0 | (b1 << 8)
        m_len = 1
        m_pos = bp
        best_off = offs = no_best[:]
        node = head2[pair]
        head2[pair] = bp
        if look >= 3:
            key = ((40799 * ((((b0 << 5) ^ b1) << 5) ^ src[bp + 2])) >> 5) & 0x3FFF
            first = succ3[bp] = head3[key]
            head3[key] = bp
        if node >= low:
            offs[2] = bp - node
            m_len = 2
            m_pos = node
            if look >= 3:
                node = first
                end1 = src[bp + 1]
                end0 = src[bp + 2]
                while chain > 0 and node >= low:
                    chain -= 1
                    if (src[node + m_len] == end0 and src[node + m_len - 1] == end1
                            and src[node] == b0 and src[node + 1] == b1):
                        # the hash guarantees the third byte
                        i = 3
                        d = bp - node
                        while i < look and src[i + node] == src[i + bp]:
                            i += 1
                        if i < _LZO_BEST_OFF and not offs[i]:
                            offs[i] = d
                        if i > m_len:
                            m_len = i
                            m_pos = node
                            if i == look or i >= max_look or i > best3[node]:
                                break
                            end1 = src[bp + i - 1]
                            end0 = src[bp + i]
                    node = succ3[node]
        best3[bp] = m_len
        return m_len, bp - m_pos, (left if left <= max_look else max_look + 1)

    def store_run(start: int, count: int) -> None:
        if not out and count <= 238:
            out.append(17 + count)
        elif count <= 3:
            out[-2] |= count
        elif count <= 18:
            out.append(count - 3)
        else:
            rest = count - 18
            out.append(0)
            while rest > 255:
                rest -= 255
                out.append(0)
            out.append(rest)
        out.extend(src[start:start + count])

    def store_match(m_len: int, m_off: int, run: int) -> None:
        # ``run`` is the length of the literal run in front of the match
        if m_len == 2:
            m_off -= 1
            out.append((m_off & 3) << 2)
            out.append(m_off >> 2)
        elif m_len <= 8 and m_off <= 0x800:
            m_off -= 1
            out.append(((m_len - 1) << 5) | ((m_off & 7) << 2))
            out.append(m_off >> 3)
        elif m_len == 3 and m_off <= 0xC00 and run >= 4:
            m_off -= 0x801
            out.append((m_off & 3) << 2)
            out.append(m_off >> 2)
        else:
            if m_off <= 0x4000:
                m_off -= 1
                marker = 0x20
                short = 33
            else:
                m_off -= 0x4000
                marker = 0x10 | ((m_off & 0x4000) >> 11)
                short = 9
            if m_len <= short:
                out.append(marker | (m_len - 2))
            else:
                rest = m_len - short
                out.append(marker)
                while rest > 255:
                    rest -= 255
                    out.append(0)
                out.append(rest)
            out.append((m_off << 2) & 0xFF)
            out.append((m_off >> 6) & 0xFF)

    pos = 0          # position the dictionary was last searched at
    lit = 0          # literals waiting in front of it
    run_start = 0
    c_len, c_off, c_look = search(0, max_chain)
    while c_look > 0:
        m_len = c_len
        m_off = c_off
        if lit == 0:
            run_start = pos
        if m_len < 2 or (not out and lit == 0):
            m_len = 0
        elif m_len == 2:
            if m_off > 0x400 or lit == 0 or lit >= 4 or not out:
                m_len = 0
        elif m_len == 3 and m_off > 0xC00 and lit >= 4:
            m_len = 0
        if m_len == 0:
            lit += 1
            pos += 1
            c_len, c_off, c_look = search(pos, max_chain)
            continue

        m_len, m_off = _lzo999_shorten(m_len, m_off, best_off)
        # Look one or two positions ahead for a match worth delaying for.
        ahead = 0
        if m_len >= 128:
            cost = 0
            max_ahead = 0
        else:
            cost = _lzo999_cost(m_len, m_off, lit)
            max_ahead = min(2, cost - 1)
        deferred = False
        while ahead < max_ahead and c_look > m_len:
            pos += 1
            c_len, c_off, c_look = search(pos, max_chain >> 2 if m_len >= 32 else max_chain)
            ahead += 1
            if c_len < m_len or (c_len == m_len and c_off >= m_off):
                continue
            c_len, c_off = _lzo999_shorten(c_len, c_off, best_off)
            next_cost = _lzo999_cost(c_len, c_off, lit + ahead)
            if next_cost < 0:
                continue
            # cost of covering the skipped bytes with a cut-down match instead
            stub_cost = _lzo999_cost(ahead, m_off, lit) if out else -1
            gain = ahead
            if lit <= 3:
                if lit + ahead > 3:
                    gain += 2
            elif lit <= 18:
                if lit + ahead > 18:
                    gain += 1
            gain += (next_cost - cost) * 2
            if stub_cost > 0:
                gain -= (ahead - stub_cost) * 2
            if gain < 0:
                gain = 0
            if c_len >= m_len + gain:
                if stub_cost > 0:
                    if lit:
                        store_run(run_start, lit)
                    store_match(ahead, m_off, lit)
                    lit = 0
                else:
                    lit += ahead
                deferred = True
                break
        if deferred:
            continue

        if lit:
            store_run(run_start, lit)
        store_match(m_len, m_off, lit)
        lit = 0
        nxt = pos + m_len - ahead
        for p in range(pos + 1, nxt):
            insert(p)
        pos = nxt
        c_len, c_off, c_look = search(pos, max_chain)

    if lit:
        store_run(run_start, lit)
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
