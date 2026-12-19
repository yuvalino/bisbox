"""DeTex / DePax: paa/pac textures and ``texHeaders.bin``.

``DePax`` reads one texture file (``.paa`` / ``.pac``)::

    u16   format tag      0xFF01..0xFF05 DXT1..5, 0x4444, 0x1555, 0x8080, 0x8888
                          (absent in the oldest files: they start with a tagg or
                          with the palette and are 8-bit indexed)
    taggs                 "GGAT" + 4 letters + u32 size + data, any order:
                          CGVA average colour, CXAM max colour, GALF flag,
                          SFFO 16 mipmap offsets, ZIWS channel swizzle,
                          CORP procedural-texture source text
    u16   palette size    then that many 3-byte colours
    mipmaps               u16 width (top bit: LZO), u16 height, u24 data size,
                          data;  a 1234 x 8765 pair before the real size marks an
                          indexed mipmap packed with LZSS instead of RLE
    u16 0, u16 0, u16 0   end marker

``DeTex`` reads and writes ``texHeaders.bin``, the per-addon summary of every
texture's header ("0DHT", version 1, then one record per texture) and knows
which file-name suffixes (``_co``, ``_nohq``, ``_smdi`` ...) name which kind of
texture.
"""

from __future__ import annotations

import enum
import os
import struct
import sys
from array import array
from typing import Callable, Iterable, NamedTuple, Optional, Union

from ._lz import LzError, lzo1x_decompress, lzss_decompress, rle_decompress

__all__ = ['DeTex', 'DePax', 'PaxFormat', 'PaxOptions', 'DePaxErrors', 'DtxOptions',
           'DeTexErrors', 'PaxSuffix', 'TexBody', 'TexMipMap', 'MipMap', 'mip_data',
           'PAX_SUFFIXES']

PrintCallback = Callable[[str], bool]
Source = Union[str, os.PathLike, bytes, bytearray, memoryview]

_GENERIC_ERRORS = {
    0: 'No Error(s)',
    1: 'Generic Error',
    2: 'Out of memory',
    3: 'invalid/faulty file',
    4: "debug trap (you shouldn't see this)",
    5: 'Internally generated throw. See stderr for msg',
    6: 'cannot write to file',
    7: 'residual bytes in file',
    8: 'the dll recieved an unknown exception trap',
    9: 'User cancelled',
    10: 'Warnings are errors',
    11: 'Error(s) detected',
    12: 'premature EOF',
}


class _Thrown(Exception):
    """An engine-internal ``throw "text"`` (code 11) or ``throw code``."""

    def __init__(self, code: int, text: str = ''):
        super().__init__(text)
        self.code = code
        self.text = text


class _Reader:
    """Little-endian cursor over a loaded file."""

    def __init__(self, data: bytes):
        self.data = data
        self.pos = 0

    def remaining(self) -> int:
        return len(self.data) - self.pos

    def take(self, size: int) -> bytes:
        if size < 0 or self.pos + size > len(self.data):
            raise _Thrown(12)
        chunk = self.data[self.pos:self.pos + size]
        self.pos += size
        return chunk

    def unpack(self, fmt: str):
        size = struct.calcsize(fmt)
        if self.pos + size > len(self.data):
            raise _Thrown(12)
        values = struct.unpack_from(fmt, self.data, self.pos)
        self.pos += size
        return values

    def u8(self) -> int:
        return self.unpack('<B')[0]

    def u16(self) -> int:
        return self.unpack('<H')[0]

    def u24(self) -> int:
        low, high = self.unpack('<HB')
        return low | (high << 16)

    def u32(self) -> int:
        return self.unpack('<I')[0]

    def asciiz(self) -> str:
        end = self.data.find(b'\0', self.pos)
        if end < 0:
            raise _Thrown(12)
        text = self.data[self.pos:end].decode('latin-1')
        self.pos = end + 1
        return text


class _Engine:
    """What DePax and DeTex share: callback plumbing and the exit protocol."""

    _class_name = ''
    _errors: dict = {}

    def __init__(self, dll=None):
        self._dll = dll
        self._callback: Optional[PrintCallback] = None

    def _out(self, text: str) -> None:
        """Informational output: only shown when a callback was supplied."""
        if self._callback is not None:
            self._callback(text)

    def _err(self, text: str) -> None:
        """Error output: the callback if there is one, else stderr."""
        if self._callback is not None:
            self._callback(text)
        else:
            sys.stderr.write(text)

    def ErrorString(self, code: int) -> str:
        text = self._errors.get(code)
        if text is None:
            text = _GENERIC_ERRORS.get(code, 'dll Unknown Error')
        return text

    def ExitMessage(self, name: str, code: int) -> int:
        if code < 100 and code not in (0, -1, 11):
            self._err('\n%s %s:%s\n' % (name, self._class_name, self.ErrorString(code)))
        return code

    def GetIO(self):
        getter = getattr(self._dll, 'GetIO', None)
        return getter() if callable(getter) else None

    def _guard(self, label: str, work: Callable[[], int]) -> int:
        """Run ``work`` and turn what it raises into a return code (every public
        entry point goes through here)."""
        try:
            code = work()
        except _Thrown as exc:
            if exc.code == 11 and exc.text:
                self._err('\n%s: %s\n' % (label, exc.text))
                return 11
            code = exc.code
        except MemoryError:
            code = 2
        except Exception:
            code = 8
        return self.ExitMessage(label, code)

    def _load(self, source: Source, name: Optional[str]) -> tuple:
        """(label, bytes or None)."""
        if isinstance(source, (bytes, bytearray, memoryview)):
            return name or '<memory>', bytes(source)
        label = os.fspath(source)
        try:
            with open(label, 'rb') as fh:
                return label, fh.read()
        except OSError:
            self._err("\ncannot open '%s'\n" % label)
            return label, None


# ============================================================================
#  DePax
# ============================================================================

class PaxFormat(enum.IntEnum):
    """The format tag of a paa/pac as :meth:`DePax.pax_get_format` returns it."""
    DEMO = 0          # no tag at all: 8-bit indexed, starts with the palette
    RGB5 = 0x1555     # ARGB1555
    RGB4 = 0x4444     # ARGB4444
    INDX = 0x4747     # no tag: 8-bit indexed, starts with a tagg
    GREY = 0x8080     # AI88
    RGB8 = 0x8888     # ARGB8888
    DXT1 = 0xFF01
    DXT2 = 0xFF02
    DXT3 = 0xFF03
    DXT4 = 0xFF04
    DXT5 = 0xFF05


class PaxOptions(enum.IntFlag):
    """``options`` of :meth:`DePax.pax_Open`: the formats the caller accepts.

    Zero accepts everything; otherwise a file of a format whose bit is not set
    makes ``pax_Open`` return -1 without a message.
    """
    ANY = 0
    INDX = 0x001
    DXT1 = 0x002
    DXT2 = 0x004
    DXT3 = 0x008
    DXT4 = 0x010
    DXT5 = 0x020
    RGB4 = 0x040
    RGB5 = 0x080
    RGB8 = 0x100
    GREY = 0x200
    DEMO = 0x400


_FORMAT_OPTION = {
    PaxFormat.INDX: PaxOptions.INDX, PaxFormat.DXT1: PaxOptions.DXT1,
    PaxFormat.DXT2: PaxOptions.DXT2, PaxFormat.DXT3: PaxOptions.DXT3,
    PaxFormat.DXT4: PaxOptions.DXT4, PaxFormat.DXT5: PaxOptions.DXT5,
    PaxFormat.RGB4: PaxOptions.RGB4, PaxFormat.RGB5: PaxOptions.RGB5,
    PaxFormat.RGB8: PaxOptions.RGB8, PaxFormat.GREY: PaxOptions.GREY,
    PaxFormat.DEMO: PaxOptions.DEMO,
}

_TYPE_STRINGS = {
    0x8888: 'RGB8', 0x1555: 'RGB5', 0x4444: 'RGB4', 0x4747: 'INDX', 0x8080: 'GREY',
    0xFF01: 'DXT1', 0xFF02: 'DXT2', 0xFF03: 'DXT3', 0xFF04: 'DXT4', 0xFF05: 'DXT5',
}


class DePaxErrors(enum.IntEnum):
    """Return codes of :meth:`DePax.pax_Open` beyond the shared 0..12."""
    FORMAT_NOT_WANTED = -1
    NO_ERROR = 0
    BAD_FILE = 3
    RESIDUAL_BYTES = 7
    ERRORS_DETECTED = 11
    PREMATURE_EOF = 12
    UNKNOWN_FORMAT = 13
    UNKNOWN_TAGG = 14
    INVALID_TAG = 15
    NO_OFFSET_TAGG = 16
    NO_ENDING_ZEROES = 17
    OFFSETS_EXCEEDED = 18
    OFFSETS_NOT_SAME = 19
    BAD_COMPRESSION = 20
    TAG_REPEATED = 21
    BAD_TAG_LENGTH = 22
    BAD_OFFSET_TAG_LENGTH = 23
    OFFSETS_EXTRA_NON_ZEROS = 24


_PAX_ERRORS = {
    13: 'Unknown io Format',
    14: 'Unknown Tagg',
    15: 'invalid tag',
    16: 'No Offset tagg supplied',
    17: 'No ending zeroes',
    18: 'DePax: MipMapOffsets.nMaps exceeded',
    19: 'MipMapOffsets not same',
    20: 'bad compression',
    21: 'tag repeated',
    22: 'bad tag length',
    23: 'bad offset tag length',
    24: 'mip map extra non zeros',
}

# tagg numbers
_TAGG_AVGC, _TAGG_FLAG, _TAGG_OFFS, _TAGG_MAXC, _TAGG_PROC, _TAGG_SWIZ = 1, 2, 3, 4, 5, 6
_TAGG_IDS = {b'ATCGVA': _TAGG_AVGC, b'ATGALF': _TAGG_FLAG, b'ATSFFO': _TAGG_OFFS,
             b'ATCXAM': _TAGG_MAXC, b'ATZIWS': _TAGG_SWIZ, b'ATCORP': _TAGG_PROC}

# how a mipmap's bytes are packed
_RAW, _LZO, _LZSS, _RLE = 'raw', 'lzo', 'lzss', 'pac index'


class mip_data(NamedTuple):
    """``struct mip_data``: what :meth:`DePax.pax_get_mip_data` returns."""
    w: int
    h: int
    offset: int


class MipMap:
    """One mipmap of a loaded paa/pac (a ``Chain`` node: ``next`` links them)."""

    __slots__ = ('w', 'h', 'lzo', 'marked', 'offset', 'compression', 'size',
                 'payload', 'next', '_decoded')

    def __init__(self):
        self.w = 0
        self.h = 0
        self.lzo = False          # top bit of the stored width
        self.marked = False       # preceded by the 1234 x 8765 pair
        self.offset = 0           # where the mipmap starts in the file
        self.compression = _RAW
        self.size = 0             # bytes the pixel data expands to
        self.payload = b''        # the stored (packed) bytes
        self.next: Optional['MipMap'] = None
        self._decoded: Optional[bytes] = None

    def __repr__(self) -> str:
        return 'MipMap(%dx%d @%#x %s)' % (self.w, self.h, self.offset, self.compression)


def _mip_bytes_expected(fmt: int, w: int, h: int) -> int:
    if fmt == 0x8888:
        return 4 * w * h
    if fmt in (0x1555, 0x4444, 0x8080):
        return 2 * w * h
    if fmt in (0, 0x4747) or 0xFF02 <= fmt <= 0xFF05:
        return w * h
    return (w * h) >> 1


def _mip_compression(fmt: int, lzo: bool, marked: bool) -> str:
    if lzo:
        return _LZO
    if fmt in (0x1555, 0x4444, 0x8080, 0x8888):
        return _LZSS
    if fmt == 0x4747:
        return _LZSS if marked else _RLE
    if fmt == 0:
        return _RLE
    return _RAW


_word_tables: dict = {}


def _word_table(fmt: int, exact: bool) -> list:
    """65536 BGRA pixels for the 16-bit formats."""
    key = (fmt, exact)
    table = _word_tables.get(key)
    if table is not None:
        return table
    table = []
    add = table.append
    if fmt == 0x4444:
        mul = 16 if exact else 17
        for v in range(65536):
            add(bytes(((v & 15) * mul, ((v >> 4) & 15) * mul,
                       ((v >> 8) & 15) * mul, (v >> 12) * mul)))
    elif fmt == 0x1555:
        for v in range(65536):
            b, g, r = v & 31, (v >> 5) & 31, (v >> 10) & 31
            if exact:
                # exact mode: the low bits stay clear, and the pixels *with*
                # the alpha bit are the transparent ones
                alpha = 0 if (v & 0x8000 or v == 0) else 255
                add(bytes((b << 3, g << 3, r << 3, alpha)))
            else:
                add(bytes((b << 3 | b >> 2, g << 3 | g >> 2, r << 3 | r >> 2,
                           255 if v & 0x8000 else 0)))
    else:   # 0x8080: first byte alpha, second byte intensity
        for v in range(65536):
            grey = v >> 8
            add(bytes((grey, grey, grey, v & 255)))
    _word_tables[key] = table
    return table


def _rgb565(c: int) -> tuple:
    return ((c & 31) << 3, ((c >> 5) & 63) << 2, (c >> 11) << 3)


def _decode_dxt(data: bytes, w: int, h: int, fmt: int, exact: bool) -> bytearray:
    """S3TC blocks to top-down BGRA.  ``exact`` selects the strict arithmetic
    (see :meth:`DePax.pax_get_rgba`)."""
    block = 8 if fmt == 0xFF01 else 16
    bw, bh = (w + 3) // 4, (h + 3) // 4
    stride = bw * 16
    blocks = min(bw * bh, len(data) // block)
    if exact:
        blocks = min(blocks, (w * h) // 16)
    explicit_alpha = fmt in (0xFF02, 0xFF03)
    interpolated_alpha = fmt in (0xFF04, 0xFF05)
    rows = [bytearray(stride) for _ in range(bh * 4)]
    unpack = struct.unpack_from
    pos = 0
    for index in range(blocks):
        by, bx = divmod(index, bw)
        x0 = bx * 16
        r0 = by * 4
        if block == 16:
            alpha_bits = int.from_bytes(data[pos:pos + 8], 'little')
            pos += 8
        c0, c1, bits = unpack('<HHI', data, pos)
        pos += 8
        b0, g0, r0c = _rgb565(c0)
        b1, g1, r1c = _rgb565(c1)
        p0 = bytes((b0, g0, r0c, 255))
        p1 = bytes((b1, g1, r1c, 255))
        if block == 16 or c0 > c1:
            p2 = bytes(((2 * b0 + b1) // 3, (2 * g0 + g1) // 3, (2 * r0c + r1c) // 3, 255))
            p3 = bytes(((b0 + 2 * b1) // 3, (g0 + 2 * g1) // 3, (r0c + 2 * r1c) // 3, 255))
        else:
            p2 = bytes(((b0 + b1) >> 1, (g0 + g1) >> 1, (r0c + r1c) >> 1, 255))
            p3 = b'\0\0\0\0'
        pal = (p0, p1, p2, p3)
        if bits == 0:
            quad = p0 * 4
            for k in range(4):
                rows[r0 + k][x0:x0 + 16] = quad
        else:
            for k in range(4):
                i = (bits >> (8 * k)) & 255
                rows[r0 + k][x0:x0 + 16] = (pal[i & 3] + pal[(i >> 2) & 3]
                                           + pal[(i >> 4) & 3] + pal[i >> 6])
        if explicit_alpha:
            for k in range(4):
                i = (alpha_bits >> (16 * k)) & 0xFFFF
                rows[r0 + k][x0 + 3:x0 + 16:4] = bytes(
                    ((i & 15) * 17, ((i >> 4) & 15) * 17, ((i >> 8) & 15) * 17, (i >> 12) * 17))
        elif interpolated_alpha:
            a0 = alpha_bits & 255
            a1 = (alpha_bits >> 8) & 255
            if a0 > a1:
                at = (a0, a1, (6 * a0 + a1) // 7, (5 * a0 + 2 * a1) // 7,
                      (4 * a0 + 3 * a1) // 7, (3 * a0 + 4 * a1) // 7,
                      (2 * a0 + 5 * a1) // 7, (a0 + 6 * a1) // 7)
            else:
                div = 7 if exact else 5     # exact mode divides by 7 here as well
                at = (a0, a1, (4 * a0 + a1) // div, (3 * a0 + 2 * a1) // div,
                      (2 * a0 + 3 * a1) // div, (a0 + 4 * a1) // div, 0, 255)
            i = alpha_bits >> 16
            if i == 0 and a0 == 255:
                continue        # opaque: already 255 everywhere
            for k in range(4):
                rows[r0 + k][x0 + 3:x0 + 16:4] = bytes(
                    (at[i & 7], at[(i >> 3) & 7], at[(i >> 6) & 7], at[(i >> 9) & 7]))
                i >>= 12
    out = bytearray()
    cut = w * 4
    for row in rows[:h]:
        out += row[:cut]
    return out


_INVERT = bytes(255 - i for i in range(256))


def _swizzle(pixels: bytearray, swiz: int) -> bytearray:
    """Apply a ZIWS tagg to BGRA pixels.

    One byte of the tagg per output channel (A, R, G, B from the low byte up):
    bits 0-1 pick the source channel (0 A, 1 R, 2 G, 3 B), bit 2 inverts it and
    bit 3 forces the channel to 255.
    """
    count = len(pixels) // 4
    source = (pixels[3::4], pixels[2::4], pixels[1::4], pixels[0::4])
    out = bytearray(len(pixels))
    for shift, target in ((0, 3), (8, 2), (16, 1), (24, 0)):
        code = (swiz >> shift) & 255
        if code & 8:
            channel = b'\xff' * count
        else:
            channel = source[code & 3]
            if code & 4:
                channel = channel.translate(_INVERT)
        out[target::4] = channel
    return out


class DePax(_Engine):
    """Reader (and re-writer) for ``.paa`` / ``.pac`` texture files.

    ``DePax(dll=None)``: ``dll`` is the owning ``BisDLL`` (optional).
    """

    _class_name = 'DePax'
    _errors = _PAX_ERRORS

    def __init__(self, dll=None):
        super().__init__(dll)
        # these two are kept across files (see pax_get_average_color)
        self._avg_value = 0
        self._swiz_value = 0
        self._clear()

    def _clear(self) -> None:
        self._filename = ''
        self._format = 0
        self._avg: Optional[int] = None
        self._max: Optional[int] = None
        self._swiz: Optional[int] = None
        self._flag: Optional[int] = None
        self._offsets: Optional[tuple] = None     # all 16 stored values
        self._n_offsets = 0
        self._proc: Optional[bytes] = None
        self._taggs: list = []                    # tagg numbers in file order
        self._palette_size = 0
        self._palette: Optional[bytes] = None
        self._mips: list = []
        self._dummy_offset = 0

    # ------------------------------------------------------------- public methods

    def Close(self) -> None:
        """Drop the file buffer.  The header values (format, colours, mipmap
        list) stay readable until the next ``pax_Open``.
        """
        for mip in self._mips:
            mip._decoded = None

    def ErrorString(self, code: int) -> str:
        """The message text of a return code."""
        return super().ErrorString(code)

    def ExitMessage(self, name: str, code: int) -> int:
        """Report ``code`` for ``name`` (silent for 0, -1, 11 and >= 100) and
        return it.
        """
        return super().ExitMessage(name, code)

    def GetIO(self):
        """The file I/O object of the owning ``BisDLL`` (``None`` without one)."""
        return super().GetIO()

    def pax_Create(self, filename: Union[str, os.PathLike], options: int = 0) -> int:
        """Write the loaded texture to ``filename`` (``.paa`` is added when the
        name has no extension): format tag, the taggs in the order they were
        read, palette, mipmaps, end marker, with the offsets tagg recomputed.
        ``options`` is unused.  Returns 0, or 3 when the file cannot be created.

        The mipmaps are written with the packed bytes they were read with.
        """
        label = os.fspath(filename)
        return self._guard(label, lambda: self._create(label))

    def pax_GetTypeStr(self, format: int) -> str:
        """Four letters for a format tag: DXT1..DXT5, RGB4, RGB5, RGB8, GREY,
        INDX, and DEMO for everything else.
        """
        return _TYPE_STRINGS.get(format, 'DEMO')

    def pax_Open(self, source: Source, options: int = 0,
                 callback: Optional[PrintCallback] = None,
                 *, name: Optional[str] = None, verify: bool = False) -> int:
        """Read a texture.  ``source`` is a path (when it ends in neither ``.paa``
        nor ``.pac``, ``name.paa`` and then ``name.pac`` are tried) or the
        file's content as ``bytes`` (a pbo entry; ``name`` labels it).

        ``options`` is a :class:`PaxOptions` mask of acceptable formats (0: all).
        Returns 0, -1 for a format that is not wanted, or an error code
        (:class:`DePaxErrors`).

        ``verify`` also unpacks every mipmap while reading; by default only
        the stored sizes are followed, which is much quicker, and a damaged
        mipmap then only shows when its pixels are asked for.
        """
        self._callback = callback
        if isinstance(source, (bytes, bytearray, memoryview)):
            label = name or '<memory>'
        else:
            label = os.fspath(source)
        return self._guard(label, lambda: self._open(source, options, name, verify))

    def pax_get_average_color(self) -> int:
        """The CGVA tagg (0xAARRGGBB).

        A file without the tagg does not reset the value: the colour of the
        texture this object read before shows through (0 on a fresh object).
        ``texHeaders.bin`` files carry such left-overs; ask
        :meth:`pax_has_average_color` when it matters.
        """
        return self._avg_value

    def pax_get_dummy_offset(self) -> int:
        """The offset just behind the end marker: the size of a well-formed file.
        """
        return self._dummy_offset

    def pax_get_flag(self) -> int:
        """The GALF tagg: 1 alpha is interpolated, 2 alpha is a 1-bit mask;
        0 without the tagg.
        """
        return (self._flag or 0) & 0xFF

    def pax_get_format(self) -> int:
        """The format tag (:class:`PaxFormat`)."""
        return self._format

    def pax_get_h(self, mip: int = 0) -> int:
        """Height of mipmap ``mip`` (0 when there is no such mipmap)."""
        return self._mips[mip].h if 0 <= mip < len(self._mips) else 0

    def pax_get_max_color(self) -> int:
        """The CXAM tagg, 0xFFFFFFFF without one."""
        return 0xFFFFFFFF if self._max is None else self._max

    def pax_get_max_color_valid(self) -> bool:
        """The file has a CXAM tagg."""
        return self._max is not None

    def pax_get_mip_data(self, mip: MipMap) -> mip_data:
        """``(w, h, offset)`` of a mipmap node."""
        return mip_data(mip.w, mip.h, mip.offset & 0xFFFFFFFF)

    def pax_get_mipmap(self) -> Optional[MipMap]:
        """The first mipmap; follow ``.next`` for the others."""
        return self._mips[0] if self._mips else None

    def pax_get_nMipMaps(self) -> int:
        """The number of mipmaps."""
        return len(self._mips)

    def pax_get_rgba(self, mip: int = 0, *, exact: bool = False) -> bytes:
        """The pixels of a mipmap as 32-bit values 0xAARRGGBB, little endian (so
        the bytes run B G R A), ``w * h`` of them, **bottom row first**, with
        the ZIWS swizzle undone.  ``len(result) // 4`` is the pixel count; the
        result is empty when the mipmap does not exist or cannot be decoded.

        ``exact=True`` selects a strict decoder: it only knows DXT1, DXT5,
        4444, 1555, 8080 and the indexed formats and has arithmetic of its
        own (no bit replication when widening 4444/1555, 1555 alpha bit
        inverted, DXT5 alpha ramp of the six-value mode divided by 7, mipmaps
        smaller than a DXT block left empty); the swizzle of the previously
        read texture is applied to one that has none.  The default decodes
        every format the usual way.
        """
        if not 0 <= mip < len(self._mips):
            return b''
        node = self._mips[mip]
        pixels = self._decode(node, exact)
        if pixels is None:
            return b''
        swiz = self._swiz_value if exact else self._swiz
        if swiz:
            if exact and node.size < len(pixels) // 4:
                # exact mode runs over as many pixels as the mipmap has
                # data bytes: only the top half of a DXT1 image
                pixels[:node.size * 4] = _swizzle(pixels[:node.size * 4], swiz)
            else:
                pixels = _swizzle(pixels, swiz)
        stride = node.w * 4
        if not stride:
            return b''
        return b''.join(pixels[at:at + stride]
                        for at in range(stride * (node.h - 1), -1, -stride))

    def pax_get_w(self, mip: int = 0) -> int:
        """Width of mipmap ``mip`` (0 when there is no such mipmap)."""
        return self._mips[mip].w if 0 <= mip < len(self._mips) else 0

    # ---------------------------------------------- helpers

    def pax_has_average_color(self) -> bool:
        """The file has a CGVA tagg of its own."""
        return self._avg is not None

    def pax_get_mipmaps(self) -> list:
        """All mipmap nodes as a list."""
        return list(self._mips)

    def pax_get_swizzle(self) -> int:
        """The ZIWS tagg, 0 without one."""
        return self._swiz or 0

    def pax_get_offsets(self) -> list:
        """The mipmap offsets of the SFFO tagg (the non-zero ones)."""
        if self._offsets is None:
            return []
        return [v for v in self._offsets if v]

    def pax_get_procedural(self) -> Optional[str]:
        """The text of the CORP tagg (procedural texture source)."""
        return None if self._proc is None else self._proc.decode('latin-1')

    def pax_get_palette(self) -> list:
        """The palette of an indexed texture as ``(b0, b1, b2)`` byte
        triplets in stored order."""
        pal = self._palette or b''
        return [tuple(pal[i:i + 3]) for i in range(0, len(pal), 3)]

    def pax_get_taggs(self) -> list:
        """The taggs in file order, by their four letters as stored
        (``'CGVA'``, ``'CXAM'``, ``'GALF'``, ``'SFFO'``, ``'ZIWS'``, ``'CORP'``)."""
        names = {_TAGG_AVGC: 'CGVA', _TAGG_FLAG: 'GALF', _TAGG_OFFS: 'SFFO',
                 _TAGG_MAXC: 'CXAM', _TAGG_PROC: 'CORP', _TAGG_SWIZ: 'ZIWS'}
        return [names[t] for t in self._taggs]

    def pax_get_mip_bytes(self, mip: int = 0) -> bytes:
        """The unpacked but still encoded data of a mipmap (DXT blocks,
        16-bit words, palette indices ...).  Raises ``ValueError`` when the
        packed data is damaged."""
        try:
            return self._unpack(self._mips[mip])
        except _Thrown as exc:
            raise ValueError(exc.text or self.ErrorString(exc.code)) from None

    def pax_get_pixels(self, mip: int = 0) -> bytes:
        """A mipmap as plain R G B A bytes, top row first (what image
        libraries expect); empty when the format cannot be decoded."""
        bgra = self.pax_get_rgba(mip)
        if not bgra:
            return b''
        stride = self._mips[mip].w * 4
        out = bytearray(b''.join(bgra[at:at + stride]
                                 for at in range(len(bgra) - stride, -1, -stride)))
        out[0::4], out[2::4] = out[2::4], out[0::4]
        return bytes(out)

    # ------------------------------------------------------------ internals

    def _resolve(self, path: str) -> Optional[str]:
        ext = os.path.splitext(path)[1].lower()
        if ext in ('.pac', '.paa'):
            return path
        if os.path.isfile(path + '.paa'):
            return path + '.paa'
        if os.path.isfile(path + '.pac'):
            return path + '.pac'
        return None

    def _open(self, source: Source, options: int, name: Optional[str], verify: bool) -> int:
        if isinstance(source, (bytes, bytearray, memoryview)):
            label, data = self._load(source, name)
        else:
            path = self._resolve(os.fspath(source))
            if path is None:
                return 3
            label, data = self._load(path, None)
        if data is None:
            return 3
        self._clear()
        self._filename = label
        rd = _Reader(data)

        fmt = rd.u16()
        if fmt == 0x4747:
            rd.pos = 0
        elif fmt not in _TYPE_STRINGS:
            fmt = 0
            rd.pos = 0
        self._format = fmt
        if options and not options & _FORMAT_OPTION[PaxFormat(fmt)]:
            return -1
        self._out('Type: %s\r\n' % self.pax_GetTypeStr(fmt))

        palette_size = self._read_taggs(rd)
        if palette_size:
            self._out('Pallete size %d RGBtriplets\r\n' % palette_size)
            self._palette_size = palette_size
            self._palette = rd.take(3 * palette_size)

        self._out('MipMaps\n')
        index = 0
        while True:
            start = rd.pos
            mip = self._read_mip(rd, fmt, verify)
            if mip is None:
                break
            if self._offsets is not None:
                if index >= self._n_offsets:
                    return 18
                if self._offsets[index] != start:
                    return 19
                index += 1
        if self._offsets is not None and index != self._n_offsets:
            return 18
        if rd.u16():
            return 17
        self._dummy_offset = rd.pos
        return 7 if rd.remaining() else 0

    def _read_taggs(self, rd: _Reader) -> int:
        """Read taggs up to the palette size, which is returned."""
        while True:
            word = rd.u16()
            if word == 0:
                return 0
            if word != 0x4747:
                # not a tagg: the palette size of an indexed texture
                if self._format not in (0, 0x4747):
                    raise _Thrown(14)
                return word
            tag = rd.take(6)
            kind = _TAGG_IDS.get(tag)
            if kind is None:
                self._err('GG%s\n' % tag.split(b'\0')[0].decode('latin-1'))
                raise _Thrown(14)
            self._taggs.append(kind)
            if kind == _TAGG_OFFS:
                if self._offsets is not None:
                    raise _Thrown(21)
                if rd.u32() != 64:
                    raise _Thrown(23)
                values = rd.unpack('<16I')
                # count the leading non-zero entries, never past 15;
                # everything behind the first zero must be zero
                count = 15
                for i, value in enumerate(values):
                    if not value:
                        count = i
                        break
                if any(values[count + 1:]):
                    raise _Thrown(24)
                self._offsets = values
                self._n_offsets = count
                self._out('OFFS: %d entries\r\n' % count)
            elif kind == _TAGG_PROC:
                if self._proc is not None:
                    raise _Thrown(21)
                size = rd.u32()
                if not size:
                    raise _Thrown(11, 'GenString::str_rw_sized_string no len')
                self._proc = rd.take(size)
                self._out('PROC:\r\n%s\r\n' % self._proc.split(b'\0')[0].decode('latin-1'))
            else:
                attr, label = {_TAGG_AVGC: ('_avg', 'AVGC'), _TAGG_MAXC: ('_max', 'MAXC'),
                               _TAGG_SWIZ: ('_swiz', 'SWIZ'), _TAGG_FLAG: ('_flag', None)}[kind]
                if getattr(self, attr) is not None:
                    raise _Thrown(21)
                if rd.u32() != 4:
                    raise _Thrown(22)
                value = rd.u32()
                setattr(self, attr, value)
                if kind == _TAGG_AVGC:
                    self._avg_value = value
                elif kind == _TAGG_SWIZ:
                    self._swiz_value = value
                if kind != _TAGG_FLAG:
                    self._out('%s: %08X\r\n' % (label, value))
                    continue
                self._out('AlphaFlag: %08X\r\n' % value)
                if value not in (1, 2):
                    self._err('%s: Error. AlphaFlag value is not 1 or 2. is %d\n'
                              % (self._filename, value))
                    self._err('This is caused by not converting png to 24bit\n')
                    raise _Thrown(11)

    def _read_mip(self, rd: _Reader, fmt: int, verify: bool) -> Optional[MipMap]:
        mip = MipMap()
        mip.offset = rd.pos
        w = rd.u16()
        mip.lzo = bool(w & 0x8000)
        w &= 0x7FFF
        h = rd.u16()
        if not w and not h:
            return None
        if w == 1234 and h == 8765:
            mip.marked = True
            w = rd.u16()
            h = rd.u16()
        mip.w, mip.h = w, h
        mip.compression = _mip_compression(fmt, mip.lzo, mip.marked)
        mip.size = _mip_bytes_expected(fmt, w, h)
        stored = rd.u24()
        start = rd.pos
        if mip.compression == _RAW or not verify:
            mip.payload = rd.take(stored)
            used = stored
        else:
            mip._decoded, used = self._expand(mip.compression, rd.data, start, mip.size)
            mip.payload = rd.take(used)
        self._out('%4d x %4d outsize 0x%X encodedsize 0x%X  disksize%8d'
                  % (w, h, 4 * h * w, mip.size, used + 3))
        if mip.compression != _RAW:
            self._out('(%s)' % mip.compression)
        self._out('\n')
        if self._mips:
            self._mips[-1].next = mip
        self._mips.append(mip)
        return mip

    @staticmethod
    def _expand(kind: str, data: bytes, offset: int, size: int) -> tuple:
        try:
            if kind == _LZO:
                return lzo1x_decompress(data, offset, size)
            if kind == _RLE:
                return rle_decompress(data, offset, size)
            try:
                return lzss_decompress(data, offset, size)
            except LzError:
                # either flavour of checksum is accepted
                return lzss_decompress(data, offset, size, signed_checksum=True)
        except LzError:
            raise _Thrown(11, {_LZO: 'lzo compression error',
                               _RLE: 'pac index compression error',
                               _LZSS: 'lzss pac compression error'}[kind]) from None

    def _unpack(self, mip: MipMap) -> bytes:
        if mip._decoded is None:
            if mip.compression == _RAW:
                mip._decoded = mip.payload
            else:
                mip._decoded = self._expand(mip.compression, mip.payload, 0, mip.size)[0]
        return mip._decoded

    def _decode(self, mip: MipMap, exact: bool) -> Optional[bytearray]:
        """A mipmap as top-down BGRA, or None when the format is not decodable."""
        fmt = self._format
        count = mip.w * mip.h
        if exact and fmt in (0xFF02, 0xFF03, 0xFF04, 0x8888):
            return None
        try:
            data = self._unpack(mip)
        except _Thrown:
            return None
        if 0xFF01 <= fmt <= 0xFF05:
            return _decode_dxt(data, mip.w, mip.h, fmt, exact)
        if fmt == 0x8888:
            out = bytearray(data[:count * 4])
        elif fmt in (0x4444, 0x1555, 0x8080):
            words = array('H', data[:count * 2])
            if sys.byteorder != 'little':
                words.byteswap()
            out = bytearray(b''.join(map(_word_table(fmt, exact).__getitem__, words)))
        else:
            pal = (self._palette or b'').ljust(768, b'\0')
            table = [pal[i:i + 3] + b'\xff' for i in range(0, 768, 3)]
            out = bytearray(b''.join(map(table.__getitem__, data[:count])))
        if len(out) < count * 4:
            out += bytes(count * 4 - len(out))
        return out

    def _create(self, label: str) -> int:
        path = label if os.path.splitext(label)[1] else label + '.paa'
        out = bytearray()
        self._out('Writing: %s\r\n' % self.pax_GetTypeStr(self._format))
        if self._format not in (0, 0x4747):
            out += struct.pack('<H', self._format)
        offsets_at = None
        for kind in self._taggs:
            if kind == _TAGG_AVGC and self._avg is not None:
                out += b'GGATCGVA' + struct.pack('<II', 4, self._avg)
            elif kind == _TAGG_FLAG and self._flag is not None:
                out += b'GGATGALF' + struct.pack('<II', 4, self._flag)
            elif kind == _TAGG_MAXC and self._max is not None:
                out += b'GGATCXAM' + struct.pack('<II', 4, self._max)
            elif kind == _TAGG_SWIZ and self._swiz is not None:
                out += b'GGATZIWS' + struct.pack('<II', 4, self._swiz)
            elif kind == _TAGG_PROC and self._proc is not None:
                out += b'GGATCORP' + struct.pack('<I', len(self._proc)) + self._proc
            elif kind == _TAGG_OFFS and self._offsets is not None:
                out += b'GGATSFFO' + struct.pack('<I', 64)
                offsets_at = len(out)
                out += struct.pack('<16I', *self._offsets)
        out += struct.pack('<H', self._palette_size)
        if self._palette is not None:
            out += self._palette
        starts = []
        for mip in self._mips:
            starts.append(len(out))
            if self._format == 0x4747 and mip.marked:
                out += struct.pack('<HH', 1234, 8765)
            out += struct.pack('<HH', mip.w | (0x8000 if mip.lzo else 0), mip.h)
            out += struct.pack('<I', len(mip.payload))[:3]
            out += mip.payload
        out += bytes(6)
        if offsets_at is not None:
            starts = starts[:16]
            struct.pack_into('<%dI' % len(starts), out, offsets_at, *starts)
        try:
            with open(path, 'wb') as fh:
                fh.write(out)
        except OSError:
            return 3
        return 0


# ============================================================================
#  DeTex
# ============================================================================

class DtxOptions(enum.IntFlag):
    """``options`` of :meth:`DeTex.dtx_Create`."""
    NONE = 0
    #: folder form: write the records already held (after ``dtx_Open``) to the
    #: given file name instead of scanning a folder
    WRITE_ONLY = 1
    #: pbo-entry form: do not print each texture name / texture details
    QUIET = 2


class DeTexErrors(enum.IntEnum):
    """Return codes of :meth:`DeTex.dtx_Open` beyond the shared 0..12."""
    NO_ERROR = 0
    GENERIC = 1
    BAD_FILE = 3
    DEBUG_TRAP = 4
    ERRORS_DETECTED = 11
    PREMATURE_EOF = 12
    NON_MIME = 13
    RESIDUAL_BYTES = 14
    ALWAYS0_NOT_ZERO = 15
    ALWAYS00_NOT_ZERO = 16
    ALWAYS1_NOT_ONE = 17
    ALWAYSDEFAULT_NOT_MINUS_ONE = 18
    NOT_LITTLE_ENDIAN = 19
    MIPMAP_NOT_0 = 20
    NMIPMAPS_NOT_SAME = 21
    MAXCOLOR = 22
    MIPMAP_TYPE_MISMATCH = 23


_TEX_ERRORS = {
    13: 'non mime',
    14: 'residual bytes at eof',
    15: "'Always0' not not zero",
    16: "'Always00' not not zero",
    17: "'Always1' not1",
    18: "'alwaysdefault' != -1",
    19: 'not little Endian ',
    20: 'DETEX_MIPMAP_NOT_0 ',
    21: 'nMipmaps not same',
    22: "'maxcolor'",
    23: 'mimmap type mismatch',
}


class PaxSuffix(enum.IntEnum):
    """Texture kinds a file-name suffix stands for (``TexBody.pax_suffix``)."""
    INVALID = -1
    DIFFUSE_SRGB = 0       # _co, _ca, some _lco
    DIFFUSE_LINEAR = 1     # _sky, _lco
    DETAIL_LINEAR = 2      # _detail, _cdt, _dt, _mco
    NORMAL_MAP = 3         # _no, _non, _nohq ...
    MACRO = 7              # _mc
    AMBIENT_SHADOW = 8     # _as
    SPECULAR = 9           # _sm, _smdi
    DETAIL_SPECULAR = 11   # _dtsmdi
    MASK = 12              # _mask
    THERMAL = 13           # _ti_ca


#: suffix -> kind.  ``_ca`` is :attr:`PaxSuffix.THERMAL` when the name ends in
#: ``_ti_ca``; ``_lco`` has a rule of its own (see ``dtx_valid_pax_suffix_int``).
PAX_SUFFIXES = {
    '_co': PaxSuffix.DIFFUSE_SRGB, '_ca': PaxSuffix.DIFFUSE_SRGB,
    '_sky': PaxSuffix.DIFFUSE_LINEAR, '_lco': PaxSuffix.DIFFUSE_LINEAR,
    '_detail': PaxSuffix.DETAIL_LINEAR, '_cdt': PaxSuffix.DETAIL_LINEAR,
    '_dt': PaxSuffix.DETAIL_LINEAR, '_mco': PaxSuffix.DETAIL_LINEAR,
    '_no': PaxSuffix.NORMAL_MAP, '_non': PaxSuffix.NORMAL_MAP,
    '_nopx': PaxSuffix.NORMAL_MAP, '_noex': PaxSuffix.NORMAL_MAP,
    '_nohq': PaxSuffix.NORMAL_MAP, '_novhq': PaxSuffix.NORMAL_MAP,
    '_nofhq': PaxSuffix.NORMAL_MAP, '_nof': PaxSuffix.NORMAL_MAP,
    '_nofex': PaxSuffix.NORMAL_MAP, '_ns': PaxSuffix.NORMAL_MAP,
    '_nsex': PaxSuffix.NORMAL_MAP, '_nshq': PaxSuffix.NORMAL_MAP,
    '_normalmap': PaxSuffix.NORMAL_MAP,
    '_mc': PaxSuffix.MACRO, '_mask': PaxSuffix.MASK, '_as': PaxSuffix.AMBIENT_SHADOW,
    '_sm': PaxSuffix.SPECULAR, '_smdi': PaxSuffix.SPECULAR,
    '_dtsmdi': PaxSuffix.DETAIL_SPECULAR,
}

_SUFFIX_TEXT = {
    0: 'Diffuse srgb: (_co,_ca, etc) diffuse color, SRGB color space',
    1: 'Diffuse Linear: (_sky, _lco) diffuse color, linear color space',
    2: 'detail Linear: (_detail,_cdt,_dt,_mco) detail texture, linear color space',
    3: 'normal map: (_nXXX)',
    7: "diffuse: (_mc) 'macro' object color, SRGB color space",
    8: 'ambient shadow: (_as) layer',
    9: 'Specular: (_sm, _smdi) amount of layer',
    11: 'detail specular: (_dtsmdi) amount of layer',
    12: 'mask: (_mask) used for texture selection in the multi-shader',
    13: 'Thermal Image: (_ti_ca) texture',
}

_FORMAT_TEXT = {
    0: 'P8 (paxfile=0x4747)?',
    1: 'AI88 (paxfile=0x8080 grey)',
    2: 'RGB565 (paxfile=)',
    3: 'ARGB1555 (paxfile=0x1555)',
    4: 'ARGB4444 (paxfile=0x4444)',
    5: 'ARGB8888 (paxfile=0x8888)',
    6: 'DXT1 (paxfile=0xFF01)',
    7: 'DXT2 (paxfile=0xFF02)',
    8: 'DXT3 (paxfile=0xFF03)',
    9: 'DXT4 (paxfile=0xFF04)',
    10: 'DXT5 (paxfile=0xFF05)',
}

# paa format tag -> format number in a texHeaders record
_HEADER_FORMAT = {0x4747: 0, 0x8080: 1, 0x1555: 3, 0x4444: 4, 0x8888: 5, 0: 6,
                  0xFF01: 6, 0xFF02: 7, 0xFF03: 8, 0xFF04: 9, 0xFF05: 10}


class TexMipMap(NamedTuple):
    """One 12-byte mipmap entry of a texHeaders record."""
    w: int
    h: int
    always0: int
    format: int
    always3: int
    offset: int


class TexBody:
    """One texture record of a ``texHeaders.bin`` (``next`` links them)."""

    def __init__(self):
        self.always1 = 1
        self.always0 = 0
        #: average colour as floats R, G, B, A
        self.color = (0.0, 0.0, 0.0, 0.0)
        self.average_color = 0          # the CGVA tagg
        self.max_color = 0xFFFFFFFF     # the CXAM tagg
        self.always00 = 0               # clamp flags
        self.alwaysdefault = 0xFFFFFFFF  # transparent colour
        self.has_max_color = False
        self.is_alpha = False           # GALF flag 1
        self.is_transparent = False     # GALF flag 2
        self.is_alpha_non_opaque = False
        self.n_mipmaps = 0
        self.pax_format = 0             # 0..10, see dtx_decode_pax_format
        self.little_endian = True
        self.is_paa = True              # False for a .pac
        self.filename = ''
        self.pax_suffix = 0             # see dtx_decode_pax_suffix
        self.mipmaps: list = []
        self.filesize = 0
        self.next: Optional['TexBody'] = None

    def __repr__(self) -> str:
        return 'TexBody(%r)' % self.filename


def _name_stem(name: str) -> str:
    """Last path component without its extension ('' for a folder name)."""
    if name.endswith(('\\', '/')):
        return ''
    leaf = name.replace('/', '\\').rsplit('\\', 1)[-1]
    dot = leaf.rfind('.')
    return leaf[:dot] if dot >= 0 else leaf


class DeTex(_Engine):
    """``texHeaders.bin`` reader/writer and texture-name suffix rules.

    ``DeTex(dll=None)``: ``dll`` is the owning ``BisDLL`` (optional).
    """

    _class_name = 'DeTex'
    _errors = _TEX_ERRORS

    def __init__(self, dll=None):
        super().__init__(dll)
        self._bodies: list = []
        self._cursor: Optional[TexBody] = None
        self._pax: Optional[DePax] = None

    # ------------------------------------------------------------- public methods

    def Close(self) -> None:
        """Forget all records."""
        self._bodies = []
        self._cursor = None

    def ErrorString(self, code: int) -> str:
        """The message text of a return code."""
        return super().ErrorString(code)

    def ExitMessage(self, name: str, code: int) -> int:
        """Report ``code`` for ``name`` (silent for 0, -1, 11 and >= 100) and
        return it.
        """
        return super().ExitMessage(name, code)

    def GetIO(self):
        """The file I/O object of the owning ``BisDLL`` (``None`` without one)."""
        return super().GetIO()

    def dtx_Create(self, source, options: int = 0,
                   callback: Optional[PrintCallback] = None,
                   outfile: Union[str, os.PathLike, None] = None,
                   prefix: Optional[str] = None) -> int:
        """Build a ``texHeaders.bin``.

        *Folder form* (``source`` is a path): every ``.paa`` / ``.pac`` below
        the folder is read and recorded under its lower-case path relative to
        the folder; the result goes to ``outfile`` or ``<folder>\\texHeaders.bin``
        (a stray ``texHeader.bin`` is removed).  Files are taken in
        case-insensitive name order, folders in line with the files.  A texture
        without a CGVA tagg is recorded with the average colour of the texture
        read before it.  Returns 0; 1 when the folder holds no textures, one of them cannot be read or the file cannot be
        written.  With :attr:`DtxOptions.WRITE_ONLY` nothing is scanned:
        the records already held are written to the file named ``source``.

        *Entry form* (``source`` is an iterable of ``(name, content)`` pairs,
        e.g. the files going into a pbo): the ``.paa`` / ``.pac`` entries are
        recorded under their lower-case names and written to ``outfile``
        (required, else 3).  A texture that cannot be read ends the run with
        its error code.  ``prefix``, when given, replaces the entry name for
        the suffix lookup.
        :attr:`DtxOptions.QUIET` suppresses the per-texture output.
        """
        self._callback = callback
        if isinstance(source, (str, os.PathLike)):
            label = os.fspath(source)
            target = None if outfile is None else os.fspath(outfile)
            return self._guard(label, lambda: self._create_folder(label, options, target))
        entries = list(source)
        label = entries[0][0] if entries else ''
        target = None if outfile is None else os.fspath(outfile)
        return self._guard(label, lambda: self._create_entries(entries, options, target, prefix))

    def dtx_GetFilenames(self, first: int = 0) -> Optional[str]:
        """Step through the texture names: a non-zero ``first`` restarts, each
        call returns the next name and ``None`` at the end.
        """
        node = self._bodies[0] if (first and self._bodies) else (None if first else self._cursor)
        if node is None:
            self._cursor = None
            return None
        self._cursor = node.next
        return node.filename

    def dtx_Open(self, source: Source, options: int = 0,
                 callback: Optional[PrintCallback] = None,
                 *, name: Optional[str] = None) -> int:
        """Read a ``texHeaders.bin`` (path; ``.bin`` is added to a name without
        extension; or the content as ``bytes``).  No option bits are defined.
        Returns 0 or an error code (:class:`DeTexErrors`).
        """
        self._callback = callback
        if isinstance(source, (bytes, bytearray, memoryview)):
            label = name or '<memory>'
        else:
            label = os.fspath(source)
        return self._guard(label, lambda: self._open(source, name))

    def dtx_decode_pax_format(self, body: Union[TexBody, int]) -> str:
        """``"10 //DXT5 (paxfile=0xFF05)"`` for a record (or a format number)."""
        value = body.pax_format if isinstance(body, TexBody) else int(body)
        if value >= 0x80000000:
            value -= 1 << 32
        return '%d //%s' % (value, _FORMAT_TEXT.get(value, 'dunno'))

    def dtx_decode_pax_suffix(self, body: Union[TexBody, int]) -> str:
        """The description of a record's texture kind (or of a kind number as
        ``dtx_valid_pax_suffix_int`` returns it); ``"unknown"`` otherwise.
        """
        value = body.pax_suffix if isinstance(body, TexBody) else int(body)
        return _SUFFIX_TEXT.get(value, 'unknown')

    def dtx_get_first_body(self) -> Optional[TexBody]:
        """The first record; follow ``.next``."""
        return self._bodies[0] if self._bodies else None

    def dtx_valid_pax_suffix_int(self, filename: Union[str, os.PathLike]) -> int:
        """The texture kind (:class:`PaxSuffix`) named by the last ``_xxx`` of a
        texture's file name (path and extension are ignored, case does not
        matter), or -1 when there is no underscore or the suffix is unknown.

        ``_ca`` is 13 when the name ends in ``_ti_ca``, else 0.  ``_lco`` is 1,
        except for a name of 12 or more characters whose last underscore sits
        at position 9 and which does not start with ``s_`` (terrain layer
        masks such as ``m_000_000_lco``): that is 0.
        """
        stem = _name_stem(os.fspath(filename)).lower()
        at = stem.rfind('_')
        if at < 0:
            return -1
        suffix = stem[at:]
        kind = PAX_SUFFIXES.get(suffix)
        if kind is None:
            return -1
        if suffix == '_ca':
            return 13 if stem.endswith('_ti_ca') else 0
        if suffix == '_lco':
            if len(stem) < 12 or at != 9 or stem.startswith('s_'):
                return 1
            return 0
        return int(kind)

    # ---------------------------------------------- helpers

    def dtx_get_bodies(self) -> list:
        """All records as a list."""
        return list(self._bodies)

    def dtx_body_from_pax(self, pax: DePax, filename: str,
                          suffix_name: Optional[str] = None) -> TexBody:
        """The record ``dtx_Create`` makes for an opened texture.
        ``filename`` is stored as given; the kind comes from ``suffix_name``
        or else from ``filename``."""
        body = TexBody()
        body.is_paa = os.path.splitext(filename)[1].lower() == '.paa'
        body.filename = filename
        avg = pax.pax_get_average_color()
        body.average_color = avg
        body.max_color = pax.pax_get_max_color()
        f32 = lambda v: struct.unpack('<f', struct.pack('<f', v / 255.0))[0]
        body.color = (f32((avg >> 16) & 255), f32((avg >> 8) & 255),
                      f32(avg & 255), f32(avg >> 24))
        body.has_max_color = pax.pax_get_max_color_valid()
        flag = pax.pax_get_flag()
        if flag == 1:
            body.is_alpha = True
            body.is_alpha_non_opaque = (avg & 0xFF000000) < 0x80000000
        elif flag == 2:
            body.is_transparent = True
        body.n_mipmaps = pax.pax_get_nMipMaps()
        body.pax_format = _HEADER_FORMAT.get(pax.pax_get_format(), 0xFFFFFFFF)
        kind = self.dtx_valid_pax_suffix_int(suffix_name or filename)
        body.pax_suffix = 0 if kind == -1 else kind
        node = pax.pax_get_mipmap()
        while node is not None:
            w, h, offset = pax.pax_get_mip_data(node)
            body.mipmaps.append(TexMipMap(w, h, 0, body.pax_format & 0xFF, 3, offset))
            node = node.next
        body.filesize = pax.pax_get_dummy_offset() & 0xFFFFFFFF
        return body

    def dtx_serialize(self) -> bytes:
        """The records held, as the content of a ``texHeaders.bin``."""
        out = bytearray(b'0DHT' + struct.pack('<II', 1, len(self._bodies)))
        for body in self._bodies:
            self._write_body(out, body)
        return bytes(out)

    # ------------------------------------------------------------ internals

    def _append(self, body: TexBody) -> None:
        if self._bodies:
            self._bodies[-1].next = body
        self._bodies.append(body)

    def _get_pax(self) -> DePax:
        getter = getattr(self._dll, 'dll_GetDePax', None)
        if callable(getter):
            try:
                pax = getter()
                if pax is not None:
                    return pax
            except Exception:
                pass
        if self._pax is None:
            self._pax = DePax(self._dll)
        return self._pax

    def _open(self, source: Source, name: Optional[str]) -> int:
        self.Close()
        if not isinstance(source, (bytes, bytearray, memoryview)):
            path = os.fspath(source)
            if not os.path.splitext(path)[1]:
                path += '.bin'
            source = path
        label, data = self._load(source, name)
        if data is None:
            return 3
        rd = _Reader(data)
        if rd.take(4) != b'0DHT' or rd.u32() != 1:
            return 13
        for _ in range(rd.u32()):
            body = TexBody()
            self._append(body)
            try:
                code = self._read_body(rd, body)
            except _Thrown:
                self._err('in texbody for %s\n' % body.filename)
                raise
            if code:
                self._err('in texbody for %s\n' % body.filename)
                return code
        return 14 if rd.remaining() else 0

    def _read_body(self, rd: _Reader, body: TexBody) -> int:
        body.always1, body.always0 = rd.unpack('<II')
        body.color = rd.unpack('<4f')
        (body.average_color, body.max_color, body.always00,
         body.alwaysdefault) = rd.unpack('<4I')
        (body.has_max_color, body.is_alpha, body.is_transparent,
         body.is_alpha_non_opaque) = (bool(v) for v in rd.unpack('<4B'))
        body.n_mipmaps, body.pax_format = rd.unpack('<II')
        little, paa = rd.unpack('<BB')
        body.little_endian, body.is_paa = bool(little), bool(paa)
        body.filename = rd.asciiz()
        if not body.filename:
            raise _Thrown(11, 'no paa file specified in texbody')
        if body.always0:
            return 15
        if body.always00:
            return 16
        if body.always1 != 1:
            return 17
        if body.alwaysdefault != 0xFFFFFFFF:
            return 18
        if not body.little_endian:
            return 19
        body.pax_suffix = rd.u32()
        if body.pax_suffix >= 14:
            raise _Thrown(11, 'unknown tex type')
        if rd.u32() != body.n_mipmaps:
            return 21
        for _ in range(body.n_mipmaps):
            body.mipmaps.append(TexMipMap(*rd.unpack('<HHHBBI')))
        for mip in body.mipmaps:
            if mip.always0:
                return 20
            if mip.always3 != 3:
                self._err("'Always3 not 3. is %d" % mip.always3)
                raise _Thrown(4)
            if mip.format != body.pax_format & 0xFF:
                return 23
        body.filesize = rd.u32()
        return 0

    @staticmethod
    def _write_body(out: bytearray, body: TexBody) -> None:
        out += struct.pack('<II4f4I4BIIBB', body.always1, body.always0, *body.color,
                           body.average_color, body.max_color, body.always00,
                           body.alwaysdefault, body.has_max_color, body.is_alpha,
                           body.is_transparent, body.is_alpha_non_opaque,
                           body.n_mipmaps, body.pax_format & 0xFFFFFFFF,
                           body.little_endian, body.is_paa)
        out += body.filename.encode('latin-1', 'replace') + b'\0'
        out += struct.pack('<I', body.pax_suffix)
        if body.pax_suffix >= 14:
            raise _Thrown(11, 'unknown tex type')
        out += struct.pack('<I', len(body.mipmaps))
        if len(body.mipmaps) != body.n_mipmaps:
            raise _Thrown(21)
        for mip in body.mipmaps:
            out += struct.pack('<HHHBBI', *mip)
        out += struct.pack('<I', body.filesize)

    def _write(self, path: str) -> int:
        try:
            fh = open(path, 'wb')
        except OSError:
            self._err('cannot write %s\n' % path)
            return 1
        try:
            # written record by record: a record that
            # cannot be written leaves a truncated file behind
            out = bytearray(b'0DHT' + struct.pack('<II', 1, len(self._bodies)))
            try:
                for body in self._bodies:
                    try:
                        self._write_body(out, body)
                    except _Thrown as exc:
                        self._err('in texbody for %s\n' % body.filename)
                        if exc.code != 11:
                            return exc.code
                        raise
            finally:
                fh.write(out)
        finally:
            fh.close()
        return 0

    def _create_folder(self, folder: str, options: int, outfile: Optional[str]) -> int:
        if options & DtxOptions.WRITE_ONLY:
            return self._write(folder)
        folder = folder.rstrip('\\/') or folder
        if not outfile:
            _unlink(os.path.join(folder, 'texHeader.bin'))
            outfile = os.path.join(folder, 'texHeaders.bin')
        _unlink(outfile)
        self.Close()
        if self._scan(folder, len(folder) + 1) != 1:
            return 1
        return self._write(outfile)

    def _scan(self, folder: str, skip: int) -> int:
        """1 textures found, 0 nothing here, -1 trouble."""
        try:
            entries = sorted(os.scandir(folder), key=lambda e: e.name.lower())
        except OSError:
            return -1
        found = 0
        pax = self._get_pax()
        for entry in entries:
            path = folder.rstrip('\\/') + '\\' + entry.name if os.name == 'nt' \
                else os.path.join(folder, entry.name)
            if entry.is_dir():
                result = self._scan(path, skip)
                if result == -1:
                    return -1
                if result == 1:
                    found = 1
                continue
            if os.path.splitext(entry.name)[1].lower() not in ('.paa', '.pac'):
                continue
            found = 1
            if pax.pax_Open(path, 0, None):
                return -1
            name = path[skip:].lower().replace('/', '\\')
            self._out('%s\n' % name)
            self._append(self.dtx_body_from_pax(pax, name))
        return found

    def _create_entries(self, entries: list, options: int, outfile: Optional[str],
                        prefix: Optional[str]) -> int:
        if not outfile:
            return 3
        quiet = bool(options & DtxOptions.QUIET)
        pax = self._get_pax()
        for entry in entries:
            name, content = entry[0], entry[1]
            if os.path.splitext(name)[1].lower() not in ('.paa', '.pac'):
                continue
            if not quiet:
                self._out('%s\n' % name)
            code = pax.pax_Open(content, 0, None if quiet else self._callback, name=name)
            if code:
                return code
            self._append(self.dtx_body_from_pax(pax, name.lower(), prefix or None))
        return self._write(outfile)


def _unlink(path: str) -> None:
    try:
        os.unlink(path)
    except OSError:
        pass
