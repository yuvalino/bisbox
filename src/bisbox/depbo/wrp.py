"""DeWrp: terrain (wrp) reader and writer.

Formats understood, by "version" number:

====== ======== ==========================================================
number magic    meaning
====== ======== ==========================================================
1      1WVR     unbinarised OFP demo (header, elevations, textures, plain
                objects, and road nets whose points become objects too)
2, 3   OPRW     binarised OFP CWC / Resistance (LZSS)
4      4WVR     unbinarised OFP
8      8WVR     unbinarised Arma
9      9WBV     unbinarised VBS
17-20  OPRW     Elite / Arma 1 (LZSS)
23-26  OPRW     VBS lite / Arma 2 / Arma 3 / early DayZ (LZO)
27     0WZD     DayZ: read as an OPRW 25 without an AppID, except that the
                files Terrain Builder 0.x wrote are 8WVR under another name
                and are read as such (version 8 once open)
28, 29 OPRW     DayZ standalone (LZO, 64 bit object ids)
32     OPRW     DayZ 1.x (LZO, ``ENFI`` cell image, 64 byte objects)
32, 33 OPRW     VBS 2 (LZO; a 273 byte table after the header and a raw
                block where the persistence and subdivision bytes are)
101    1WZD     unbinarised DayZ (Terrain Builder 1.x): 8WVR with one more
                dword per object
====== ======== ==========================================================

The number 101 is this module's own choice for ``1WZD``.

Big grids come back as :class:`array.array` (a compact list), tables of records
as lists or lazily decoded sequences, strings as ``str``.
"""

from __future__ import annotations

import enum
import itertools
import math
import os
import re
import struct
import sys
from array import array
from dataclasses import dataclass, field
from typing import Callable, Iterator, Optional, Sequence, Union

from ._lz import (LzError, lzo1x_compress_stored, lzo1x_decompress, lzss_compress,
                  lzss_decompress)

__all__ = ['DeWrp', 'WrpError', 'WrpFilenames', 'WrpVersion', 'WRP_Object', 'WRP_LayerFile',
           'WRP_ObjectFilename', 'WrpLandClass', 'RoadCell', 'RoadPart', 'MapInfo',
           'WrpCellImage', 'WVR1_RoadNet', 'WVR1_RoadSubnet', 'MAPINFO_TYPES', 'dayz_object_id',
           'dayz_object_id_parts']

PathOrBytes = Union[str, os.PathLike, bytes, bytearray, memoryview]
PrintCallback = Optional[Callable[[str], bool]]


class WrpError(enum.IntEnum):
    """Return codes of the wrp engine (0..12 are shared by every engine)."""
    OK = 0
    GENERIC = 1
    OUT_OF_MEMORY = 2
    BAD_FILE = 3
    DEBUG_TRAP = 4
    THROWN = 5
    CANNOT_WRITE = 6
    RESIDUAL_BYTES = 7
    UNKNOWN_EXCEPTION = 8
    USER_CANCELLED = 9
    WARNINGS_ARE_ERRORS = 10
    ERRORS_DETECTED = 11
    PREMATURE_EOF = 12
    BAD_MIME = 14
    CHECKSUM = 15
    BAD_OBJECT_INDEX = 16
    MODEL_ID_REGRESSIVE = 17
    BAD_OBJECT_SIZE = 18
    BAD_PACKED_GRID = 19
    COMPRESSION = 20
    CANNOT_CONVERT = 21
    NO_TEMPLATE = 22
    TEXTURE_ON_FIRST_ENTRY = 23
    TOO_MANY_PAX = 24
    PAX_NAME_TOO_LONG = 25
    ZERO_LENGTH_TEXTURE = 26
    RVMATS_CATENATED = 27
    ILLEGAL_LAYER_INDEX = 28
    UNUSED_TEXTURE_INDEX = 29
    VBS2_MULTI_LAYERS = 30
    NO_RVMATS = 31
    WRONG_ROAD_SIZES = 32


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

_WRP_ERRORS = {
    14: 'Invalid mime type',
    15: 'Wrp: Extract checksum',
    16: 'Wrp: Invalid object index in models',
    17: 'Wrp: Model id is regressive',
    18: 'Wrp: bad object size',
    19: 'Wrp packed grid bad decode',
    20: 'Wrp: compression error',
    21: 'Wrp: cannot convert wrp',
    22: 'wrp: no template exists for an object',
    23: 'unexpected texture on first entry',
    24: 'Too many pax files for 4wvr',
    25: 'pax file name exceeds 31 bytes for 4wvr',
    26: 'unexpected zero length on a texture',
    27: 'rvmat filenames are catenated',
    28: 'illegal index used in layers',
    29: 'Error: unused texture index',
    30: 'Unsupported vbs2 multi layers',
    31: 'no rvmats in layer to convert',
    32: 'wrong road sizes detected',
}


class WrpFilenames(enum.IntFlag):
    """Bits of the argument of :meth:`DeWrp.wrp_GetFilenames`.

    Any non-zero value restarts the walk; zero continues it.  The walk goes
    layer files (rvmats / textures), object templates (p3d), road parts (p3d),
    land classes (p3d).
    """
    RESTART = 0x01
    NO_LAND_CLASSES = 0x04   # stop after the road parts
    NO_LAYER_FILES = 0x08    # start at the object templates
    LAYER_FILES_ONLY = 0x10  # stop after the layer files


class WrpVersion(enum.IntEnum):
    WVR1 = 1
    OPRW2 = 2
    OPRW3 = 3
    WVR4 = 4
    WVR8 = 8
    WBV9 = 9
    OPRW17 = 17
    OPRW18 = 18
    OPRW20 = 20
    OPRW23 = 23
    OPRW24 = 24
    OPRW25 = 25
    OPRW26 = 26
    DAYZ_0WZD = 27
    OPRW28 = 28
    OPRW29 = 29
    OPRW32 = 32
    OPRW33 = 33
    DAYZ_1WZD = 101


_KNOWN_VERSIONS = frozenset(int(v) for v in WrpVersion)
#: versions :meth:`DeWrp.wrp_UnBinarised` calls unbinarised
_UNBINARISED = frozenset((1, 2, 3, 4, 8, 101))
#: versions with the 8WVR body: sized layer file names, sized object names
_WVR8_BODY = frozenset((8, 9, 101))

_VERSION_STRINGS = {
    1: 'unbinarised 1WVR (ofp demo)',
    2: 'OPRW2 binarised cwc ',
    3: 'OPRW3 binarised resistance',
    4: 'unbinarised 4WVR (ofp)',
    8: 'unbinarised 8WVR (arma)',
    9: 'unbinarised 9WBV (vbs)',
    17: 'OPRW17 binarised (elite xbox)',
    18: 'OPRW18 binarised (arma 1a)',
    20: 'OPRW20 binarised (arma 1b)',
    23: 'OPRW25 binarised (vbslite)',
    24: 'OPRW24 binarised (arma2 or dayz)',
    25: 'OPRW25 binarised (arma3)',
    26: 'OPWR26 dayz pre sa',
    27: 'binartsed dayz 0wD',
    28: 'OPRW28 binarised (dayzSA)',
    29: 'OPRW29 binarised (dayzSA)',
    32: 'OPRW32 binarised (vbs1.5)',     # also what DayZ 1.x writes
    33: 'OPRW33 binarised (vbs2)',
    101: 'unbinarised 1WZD (dayz)',
}

#: Names of the map-info (map drawing) types, by type number.
MAPINFO_TYPES = (
    'tree', 'small tree', 'bush', 'building', 'house', 'forest border (ofp only)',
    'forest triangle (ofp only)', 'forest square (ofp only)', 'church', 'chapel', 'cross',
    'rock', 'bunker', 'fortress', 'fountain', 'view-tower', 'lighthouse', 'quay',
    'fuelstation', 'hospital', 'fence', 'wall', 'hide', 'busstop', 'road', 'forest squares',
    'transmitter', 'stack', 'ruin', 'tourism', 'watertower', 'track', 'main road',
    'rock squares', 'power lines', 'railway', 'powersolar/dayz icon1',
    'powerwave/dayz ship_medium_front', 'powerwind/dayz icon3',
    'shipwreck/dayz trailsign_wolf', 'town/dayz monument', 'new rock squares/dayz pump',
    'new forest squares/dayz policestation', 'new new forest squares or dayzstore', 'river',
)

# byte size (type word included) of each map-info record layout
_MAPINFO_STRUCT_SIZE = {0: 8, 1: 12, 2: 16, 3: 24, 4: 28, 5: 40, 6: 44, 7: 32, 8: 33, 10: 76}

_IDENTITY = (1.0, 0.0, 0.0, 0.0, 1.0, 0.0, 0.0, 0.0, 1.0, 0.0, 0.0, 0.0)


# --------------------------------------------------------------------------------------
# records
# --------------------------------------------------------------------------------------

@dataclass
class WRP_LayerFile:
    """A ground texture (OFP ``.pac``/``.paa``) or layer material (``.rvmat``)."""
    name: str = ''
    flag: int = 0


@dataclass
class WRP_ObjectFilename:
    """An object template: the p3d a terrain object refers to."""
    name: str = ''


@dataclass
class WRP_Object:
    """One placed object. ``matrix`` is 12 floats: 3x3 orientation then position."""
    id: int = 0
    model_index: int = -1
    name: str = ''
    matrix: tuple = _IDENTITY
    flags: int = 0
    #: the extra dword of the DayZ formats.  In a 1WZD: the one between the name's
    #: length and the name (0x5FF500 in every record of the one export seen, most
    #: likely never initialised by Terrain Builder).  In a DayZ OPRW 32: the one
    #: after ``flags``; 0, or 1 for the objects of Livonia's underground bunker.
    extra: int = 0

    @property
    def position(self) -> tuple:
        return tuple(self.matrix[9:12])


@dataclass
class WrpLandClass:
    """A "classed model" (named building such as a fuel station) of an OPRW."""
    class_name: str = ''
    name: str = ''
    position: tuple = (0.0, 0.0, 0.0)
    object_id: int = 0


@dataclass
class RoadPart:
    positions: list = field(default_factory=list)   # connection points, (x, y, z) each
    types: bytes = b''                              # one byte per connection (OPRW 24+)
    object_id: int = 0
    name: str = ''
    matrix: tuple = _IDENTITY


@dataclass
class RoadCell:
    x: int = 0
    y: int = 0
    parts: list = field(default_factory=list)


@dataclass
class MapInfo:
    type: int = 0
    struct_type: int = -1
    data: bytes = b''          # the record, type word included

    @property
    def type_str(self) -> str:
        return MAPINFO_TYPES[self.type] if 0 <= self.type < len(MAPINFO_TYPES) else 'unknown'

    @property
    def object_id(self) -> Optional[int]:
        """Object id, for the record layouts that begin with one."""
        if self.struct_type in (0, 1, 2, 3, 4, 5, 6, 7, 10) and len(self.data) >= 8:
            return struct.unpack_from('<I', self.data, 4)[0]
        return None


@dataclass
class WVR1_RoadSubnet:
    """A point of a 1WVR road net; ``data`` is its 32 byte record."""
    x: float = 0.0          # in 50 m units, like the demo's objects
    z: float = 0.0
    data: bytes = b''


@dataclass
class WVR1_RoadNet:
    """A road net of a 1WVR; ``data`` is its 64 byte header (the name comes first)."""
    name: str = ''
    type: int = 0
    data: bytes = b''
    subnets: list = field(default_factory=list)


@dataclass
class WrpCellImage:
    """The ``ENFI`` block of a DayZ OPRW 32: a 4 bit number per map cell.

    It stands where older files have the clutter and texture-mapping bytes.  The
    numbers seen are 1..6 on land (a map with six ground surfaces) and one value
    for open sea, so it reads as "which surface of the cell's layer material";
    that meaning is inferred, not proven.  The image is cut into square tiles;
    a tile that is not stored has one value for all its cells.
    """
    version: int = 1
    width: int = 0
    height: int = 0
    tile_shift: int = 6           # a tile is 64 x 64 cells
    bits: int = 4
    tag: int = 0                  # 0x867F in every file seen
    tile_values: bytes = b''      # a byte per tile: 0xFF for stored tiles, else the fill
    tile_stored: bytes = b''      # a bit per tile, low bit first
    cells: Optional[array] = None  # width * height numbers, row by row; None if not decoded
    raw: bytes = b''              # the block as stored (after LZO)


class _Lazy(Sequence):
    """A read-only sequence decoding fixed records on demand."""

    def __init__(self, count: int, getter: Callable[[int], object]):
        self._count = count
        self._getter = getter

    def __len__(self) -> int:
        return self._count

    def __getitem__(self, index):
        if isinstance(index, slice):
            return [self._getter(i) for i in range(*index.indices(self._count))]
        if index < 0:
            index += self._count
        if not 0 <= index < self._count:
            raise IndexError(index)
        return self._getter(index)

    def __iter__(self) -> Iterator:
        getter = self._getter
        for i in range(self._count):
            yield getter(i)


# --------------------------------------------------------------------------------------
# reading helpers
# --------------------------------------------------------------------------------------

class _Thrown(Exception):
    """An error with a message: it is printed and the call returns 11."""


class _Code(Exception):
    """An error with a code: the call returns it."""

    def __init__(self, code: int):
        super().__init__(code)
        self.code = int(code)


class _Eof(Exception):
    pass


class _Reader:
    def __init__(self, data):
        self.data = data if isinstance(data, bytes) else bytes(data)
        self.pos = 0
        self.size = len(self.data)

    def remaining(self) -> int:
        return self.size - self.pos

    def need(self, n: int) -> int:
        pos = self.pos
        if n < 0 or pos + n > self.size:
            raise _Eof()
        self.pos = pos + n
        return pos

    def take(self, n: int) -> bytes:
        pos = self.need(n)
        return self.data[pos:pos + n]

    def u8(self) -> int:
        return self.data[self.need(1)]

    def u16(self) -> int:
        return struct.unpack_from('<H', self.data, self.need(2))[0]

    def u32(self) -> int:
        return struct.unpack_from('<I', self.data, self.need(4))[0]

    def i32(self) -> int:
        return struct.unpack_from('<i', self.data, self.need(4))[0]

    def u64(self) -> int:
        return struct.unpack_from('<Q', self.data, self.need(8))[0]

    def f32(self) -> float:
        return struct.unpack_from('<f', self.data, self.need(4))[0]

    def floats(self, n: int) -> tuple:
        return struct.unpack_from('<%df' % n, self.data, self.need(4 * n))

    def asciiz(self) -> str:
        end = self.data.find(b'\0', self.pos)
        if end < 0:
            raise _Eof()
        raw = self.data[self.pos:end]
        self.pos = end + 1
        return _text(raw)


def _text(raw: bytes) -> str:
    try:
        return raw.decode('utf-8')
    except UnicodeDecodeError:
        return raw.decode('latin-1')


def _ascii_lower(text: str) -> str:
    return ''.join(c.lower() if c.isascii() else c for c in text)


def _single(value: float) -> float:
    return struct.unpack('<f', struct.pack('<f', value))[0]


def _fixed(raw: bytes) -> str:
    end = raw.find(b'\0')
    return _text(raw if end < 0 else raw[:end])


_HIGH_BYTES = bytes(range(128, 256))


def _endless(count: int):
    """Such loops count down to zero: a negative count never gets there."""
    return range(count) if count >= 0 else itertools.count()


def _faulty(bits: int) -> bool:
    """Whether a float with these bits is rejected: denormal, infinite or NaN."""
    return bool(bits & 0x7FFFFFFF and not bits & 0x7F000000) or bits & 0x7F800000 == 0x7F800000


def _as_array(typecode: str, raw: bytes) -> array:
    out = array(typecode)
    out.frombytes(raw)
    if sys.byteorder != 'little' and out.itemsize > 1:
        out.byteswap()
    return out


def _compressed_array(r: _Reader, typecode: str, count: int, lzo: Optional[bool]) -> array:
    """An array that is packed when it is 1024 bytes or longer (``lzo`` None: never)."""
    size = array(typecode).itemsize * count
    if lzo is None or size < 1024:
        return _as_array(typecode, r.take(size))
    try:
        if lzo:
            raw, used = lzo1x_decompress(r.data, r.pos, size)
        else:
            raw, used = lzss_decompress(r.data, r.pos, size, verify=False)
            # the sum of the bytes, taken as unsigned or as signed: either will do
            stored = struct.unpack_from('<I', r.data, r.pos + used - 4)[0]
            total = sum(raw)
            high = len(raw) - len(raw.translate(None, _HIGH_BYTES))
            if stored not in (total & 0xFFFFFFFF, (total - 256 * high) & 0xFFFFFFFF):
                raise LzError('lzss: checksum mismatch')
    except LzError:
        raise _Thrown('lzo compression error' if lzo else 'lzss compression error') from None
    r.pos += used
    return _as_array(typecode, raw)


def _quadtree(r: _Reader, typecode: str, dim_x: int, dim_y: int) -> tuple:
    """Decode a packed grid. Returns ``(array, uniform_value_or_None)``.

    A zero flag byte means the whole grid repeats one 4 byte leaf.  Otherwise a
    16 bit mask says which of a node's 4x4 children are nodes themselves; the
    others are 4 byte leaves that tile the child's area.  A leaf holds 2x2 bytes,
    2x1 words or one dword.
    """
    itemsize = array(typecode).itemsize
    leaf_w, leaf_h = {1: (2, 2), 2: (2, 1), 4: (1, 1)}[itemsize]
    grid = array(typecode, bytes(dim_x * dim_y * itemsize))
    data = r.data

    def fill(x0: int, y0: int, w: int, h: int, raw: bytes) -> None:
        x1 = min(x0 + w, dim_x)
        y1 = min(y0 + h, dim_y)
        if x0 >= x1 or y0 >= y1:
            return
        vals = _as_array(typecode, raw)
        span = x1 - x0
        lines = [(vals[i * leaf_w:(i + 1) * leaf_w] * (span // leaf_w + 1))[:span]
                 for i in range(leaf_h)]
        for y in range(y0, y1):
            base = y * dim_x + x0
            grid[base:base + span] = lines[(y - y0) % leaf_h]

    if r.u8() == 0:
        raw = r.take(4)
        if raw != b'\0\0\0\0':
            fill(0, 0, dim_x, dim_y, raw)
        return grid, struct.unpack('<I', raw)[0]

    levels = 1
    while leaf_w * 4 ** levels < dim_x or leaf_h * 4 ** levels < dim_y:
        levels += 1

    def node(x0: int, y0: int, level: int) -> None:
        # ``level`` counts the node levels below this one
        mask = r.u16()
        cw = leaf_w * 4 ** level
        ch = leaf_h * 4 ** level
        for i in range(16):
            cx = x0 + cw * (i & 3)
            cy = y0 + ch * (i >> 2)
            if mask & (1 << i):
                if level == 0:
                    raise _Code(WrpError.BAD_PACKED_GRID)
                node(cx, cy, level - 1)
            else:
                pos = r.need(4)
                raw = data[pos:pos + 4]
                if raw != b'\0\0\0\0':
                    fill(cx, cy, cw, ch, raw)

    node(0, 0, levels - 1)
    return grid, None


_NIBBLE_LOW = bytes(i & 15 for i in range(256))
_NIBBLE_HIGH = bytes(i >> 4 for i in range(256))


def _read_enfi(r: _Reader) -> WrpCellImage:
    """The sized (and, from 1024 bytes, LZO packed) ``ENFI`` block of a DayZ OPRW 32."""
    size = r.u32()
    return _decode_enfi(_compressed_array(r, 'B', size, True).tobytes())


def _decode_enfi(raw: bytes) -> WrpCellImage:
    """Layout: ``ENFI``, version (1), width, height, tile shift (6), bits per cell
    (4), a word (0x867F), number of stored tiles, 8 zero bytes; then one byte per
    tile, one bit per tile (set: the tile is stored), and the stored tiles in tile
    order, each ``side * side`` cells, row by row, low nibble first.
    """
    if len(raw) < 32 or raw[:4] != b'ENFI':
        raise _Thrown('the cell image of this OPRW32 is not an ENFI block')
    version, width, height, shift, bits, tag, stored = struct.unpack_from('<3I2BHI', raw, 4)
    img = WrpCellImage(version, width, height, shift, bits, tag, raw=raw)
    if version != 1 or bits != 4 or not 1 <= shift <= 12 or not width or not height:
        return img          # a flavour not seen yet: kept raw, not decoded
    side = 1 << shift
    across = (width + side - 1) >> shift
    down = (height + side - 1) >> shift
    tiles = across * down
    mask_at = 32 + tiles
    data_at = mask_at + (tiles + 7) // 8
    tile_size = side * side // 2
    if len(raw) != data_at + stored * tile_size:
        raise _Thrown('ENFI cell image: %d bytes do not hold %d tiles' % (len(raw), stored))
    img.tile_values = raw[32:mask_at]
    img.tile_stored = raw[mask_at:data_at]
    cells = bytearray(width * height)
    row_bytes = side // 2
    pair = bytearray(side)
    at = data_at
    for tile in range(tiles):
        x0 = (tile % across) << shift
        y0 = (tile // across) << shift
        span = min(side, width - x0)
        rows = min(side, height - y0)
        if not img.tile_stored[tile >> 3] >> (tile & 7) & 1:
            fill = img.tile_values[tile] & 15
            if fill:
                line = bytes((fill,)) * span
                for y in range(y0, y0 + rows):
                    cells[y * width + x0:y * width + x0 + span] = line
            continue
        if at + tile_size > len(raw):
            raise _Thrown('ENFI cell image: more tiles are marked than are stored')
        for y in range(rows):
            packed = raw[at + y * row_bytes:at + (y + 1) * row_bytes]
            pair[0::2] = packed.translate(_NIBBLE_LOW)
            pair[1::2] = packed.translate(_NIBBLE_HIGH)
            base = (y0 + y) * width + x0
            cells[base:base + span] = pair[:span]
        at += tile_size
    if at != len(raw):
        raise _Thrown('ENFI cell image: fewer tiles are marked than are stored')
    img.cells = array('B', bytes(cells))
    return img


def dayz_object_id_parts(value: int) -> tuple:
    """Split the 64 bit object id of a DayZ land class or road part (OPRW 28+).

    Returns ``(cell_x, cell_z, low_id)``: the layer cell the object is filed under
    (the one it stands in; clamped for objects outside the map) and the low 23
    bits of the id its object record carries.  Bit 63 is always set.
    """
    return (value >> 23) & 0xFFFFF, (value >> 43) & 0xFFFFF, value & 0x7FFFFF


def dayz_object_id(cell_x: int, cell_z: int, object_id: int) -> int:
    """The 64 bit id DayZ gives the object ``object_id`` standing in a layer cell."""
    return ((1 << 63) | ((cell_z & 0xFFFFF) << 43) | ((cell_x & 0xFFFFF) << 23)
            | (object_id & 0x7FFFFF))


def _mapinfo_struct_type(type_id: int, state: list) -> int:
    """Record layout of a map-info type. ``state[0]`` is the id flavour of the file:
    0 plain, 1 DayZ (64 bit ids), 2 OPRW 23, 3 VBS 2; a type 44 switches it to 10."""
    mode = state[0]
    if type_id in (0, 1, 2, 10, 11, 12, 13, 14, 15, 16, 17, 22, 23, 26, 27, 30):
        return 2
    if type_id in (3, 4, 8, 9, 18, 19, 20, 21, 28, 29):
        return 6
    if type_id in (5, 7):
        return 0
    if type_id == 6:
        return 1
    if type_id in (24, 31, 32):
        return 5
    if type_id == 25:
        return 7 if mode == 3 else 4
    if type_id == 33:
        return 4
    if type_id == 34:
        return 3
    if type_id == 35:
        return 9 if mode in (2, 3) else 8
    if 36 <= type_id <= 40:
        return 2 if mode == 1 else 6
    if 41 <= type_id <= 43:
        return 6 if mode == 1 else 4
    if type_id == 44:
        state[0] = 10
        return 10
    return -1


def _is_path_char(c: int) -> bool:
    return 48 <= c <= 57 or 65 <= c <= 90 or 97 <= c <= 122 or c in (46, 92, 95)


class _Terrain:
    """Everything read from one wrp."""

    def __init__(self) -> None:
        self.version = 0
        self.app_id = 0
        self.layer_dims = (0, 0)
        self.map_dims = (0, 0)
        self.layer_res = 0.0
        self.map_res = 0.0
        self.is_dayz = 0
        self.dayz32 = False
        self.geography: Optional[array] = None
        self.env_sounds: Optional[array] = None
        self.peaks: list = []
        self.layer_indices: Optional[array] = None
        self.clutter: Optional[array] = None
        self.texture_mapping: Optional[array] = None
        self.elevations: Optional[array] = None
        self.layer_files: list = []
        self.models: list = []
        self.land_classes: list = []
        self.object_offsets: Optional[array] = None
        self.size_of_objects = 0
        self.map_offsets: Optional[array] = None
        self.size_of_mapinfo = 0
        self.persistent: Optional[array] = None
        self.subdivision_hints: Optional[array] = None
        self.max_object_id = 0
        self.road_cells: list = []
        self.objects: Sequence = []
        self.mapinfo: Sequence = []
        self.demo_roads_raw = b''
        self.demo_road_nets: list = []
        self.layers_flat = False                    # the layer indices are one repeated leaf
        self.vbs_block = b''                        # VBS 2: what stands for two of the tables
        self.cell_image: Optional[WrpCellImage] = None
        self.magic = b''
        self.object_tail: Optional[bytes] = None    # the closing record of an 8WVR body
        self.header_raw = b''                       # signature up to the first grid
        self.packed: dict = {}                      # packed grids as stored, by label


def _read_header(r: _Reader, t: _Terrain) -> bool:
    """Signature, version and dimensions. False when the file is no wrp."""
    magic = r.take(4)
    if magic == b'1WVR':
        version = 1
    elif magic == b'4WVR':
        version = 4
    elif magic == b'8WVR':
        version = 8
    elif magic == b'9WBV':
        version = 9
    elif magic == b'0WZD':
        version = 27
    elif magic == b'1WZD':
        version = 101
    elif magic == b'OPRW':
        version = r.u32()
    else:
        version = 0
    t.version = version
    t.magic = magic
    if version not in _KNOWN_VERSIONS:
        return False
    cell = 0.0
    if version in (1, 4):
        lx, ly = struct.unpack('<II', r.take(8))
        dims = (lx, ly, lx, ly)
        cell = 50.0
    elif version == 2:
        dims = (256, 256, 256, 256)
        cell = 50.0
    elif version == 3:
        dims = struct.unpack('<4I', r.take(16))
        cell = 50.0
    else:
        if version == 25:
            t.app_id = r.u32()
        elif version == 28:
            t.app_id = r.u64()
        elif version == 29:
            r.u8()
            t.app_id = r.u64()
        elif version == 32 and _looks_like_dayz32(r):
            # DayZ 1.x worlds (a 32 is otherwise VBS).  The eight bytes are the
            # text "0FNE" and a 1 in every file seen, the byte is 0.
            t.app_id = r.u64()
            r.u8()
            t.dayz32 = True
        dims = struct.unpack('<4I', r.take(16))
    if 0 in dims:
        raise _Thrown("Map's layer and/or mapsize is garbage")
    if cell == 0.0:
        cell = r.f32()
    t.layer_dims = dims[0:2]
    t.map_dims = dims[2:4]
    t.layer_res = cell
    ratio = dims[2] // dims[0]
    t.map_res = cell / ratio if ratio else 0.0
    t.header_raw = bytes(r.data[:r.pos])
    if version == 27:
        # Read on as an Arma 3 OPRW, unless the body is an 8WVR: the 0WZD files that
        # exist (Terrain Builder exports) are 8WVR in all but the signature.
        t.version = 8 if _has_wvr8_body(r.data, dims) else 25
    return True


def _has_wvr8_body(data: bytes, dims: tuple) -> bool:
    """Whether plain grids and a sized layer file table follow a 24 byte header."""
    lx, ly, mx, my = dims
    pos = 24 + 4 * mx * my + 2 * lx * ly
    size = len(data)
    if pos + 4 > size:
        return False
    count = struct.unpack_from('<I', data, pos)[0]
    pos += 4
    if count > 0x10000:
        return False
    for _ in range(count):
        if pos + 4 > size:
            return False
        length = struct.unpack_from('<I', data, pos)[0]
        pos += 4
        if length:
            pos += length
            if length > 1024 or pos + 4 > size or data[pos:pos + 4] != b'\0\0\0\0':
                return False
            pos += 4
    return True


def _looks_like_dayz32(r: _Reader) -> bool:
    """DayZ 1.x writes OPRW 32 as: id (8 bytes), a byte, the four dimensions, cell size."""
    raw = r.data[r.pos + 9:r.pos + 29]
    if len(raw) < 20:
        return False
    lx, ly, mx, my, cell = struct.unpack('<4If', raw)
    return (0 < lx <= 0x10000 and 0 < ly <= 0x10000 and lx <= mx <= 0x10000
            and ly <= my <= 0x10000 and mx % lx == 0 and 0.0 < cell < 10000.0)


def _info_str(t: _Terrain, source_version: int) -> str:
    if t.dayz32:
        out = ['OPRW32 binarised (dayz)\r\n']
    elif source_version == 27 and t.version == 8:
        out = ['unbinarised 0WZD (dayz)\r\n']
    else:
        out = ['%s\r\n' % _VERSION_STRINGS.get(source_version, 'unknown wrp version')]
    if source_version in (25, 28):
        out.append('AppID: 0x%x\r\n' % (t.app_id & 0xFFFFFFFF))
    out.append('Layers: %dx%d in %.1f meter cells\r\n' % (t.layer_dims[0], t.layer_dims[1], t.layer_res))
    out.append('Elevations: %dx%d in %.2f meter cells\r\n' % (t.map_dims[0], t.map_dims[1], t.map_res))
    out.append('WorldSize: %gkm\r\n' % (t.map_dims[1] * t.map_res / 1000.0))
    out.append('--------------------\r\n')
    return ''.join(out)


# --------------------------------------------------------------------------------------
# the engine
# --------------------------------------------------------------------------------------

class DeWrp:
    """Terrain reader and writer."""

    def __init__(self, dll=None) -> None:
        self._dll = dll
        self._t: Optional[_Terrain] = None
        self._source_version = 0
        self._name = ''
        self._callback: PrintCallback = None
        #: optional sink for error text; defaults to the print callback, then stderr
        self.err_callback: PrintCallback = None
        # state of the wrp_GetFilenames walk
        self._fn_stage = 4
        self._fn_iter: Optional[Iterator[str]] = None
        self._fn_no_land = False
        self._fn_layers_only = False
        self._fn_last = None
        self._io = None
        self._options = 0

    # -- plumbing ----------------------------------------------------------------------

    def GetIO(self):
        """The file IO object (the owning ``BisDLL``'s when there is one)."""
        getter = getattr(self._dll, 'GetIO', None)
        if callable(getter):
            return getter()
        if self._io is None:
            from .fileio import BisFileIO
            self._io = BisFileIO(self._dll)
        return self._io

    def _print(self, text: str) -> None:
        if self._callback is not None:
            self._callback(text)

    def _printerr(self, text: str) -> None:
        sink = self.err_callback or self._callback
        if sink is not None:
            sink(text)
            return
        getter = getattr(self._dll, 'GetIO', None)
        fn = getattr(getter(), 'io_callbackerr', None) if callable(getter) else None
        if callable(fn):
            fn(text)
        else:
            sys.stderr.write(text)

    def _warn(self, text: str) -> None:
        self._printerr('\n***warning***%s:%s\n' % (self._name, text))
        if self._options & 1:       # warnings are errors
            self._printerr('this warning is set as an error\n')
            raise _Code(WrpError.ERRORS_DETECTED)

    def ErrorString(self, code: int) -> str:
        """The message for an error code."""
        code = int(code)
        if code in _WRP_ERRORS:
            return _WRP_ERRORS[code]
        return _GENERIC_ERRORS.get(code, 'dll Unknown Error')

    def ExitMessage(self, name: str, code: int) -> int:
        """Report ``code`` for file ``name`` (silent for 0, -1, 11 and >= 100) and hand it back."""
        code = int(code)
        if code < 100 and code not in (0, -1, 11):
            self._printerr('\n%s DeWrp:%s\n' % (name, self.ErrorString(code)))
        return code

    def Close(self) -> None:
        """Forget the open terrain."""
        self._t = None
        self._fn_iter = None
        self._fn_last = None
        self._fn_stage = 4

    def _guard(self, name: str, body: Callable[[], int]) -> int:
        try:
            return body()
        except _Thrown as exc:
            self._printerr('\n%s: %s\n' % (name, exc))
            return 11
        except _Code as exc:
            return self.ExitMessage(name, exc.code)
        except _Eof:
            return self.ExitMessage(name, WrpError.PREMATURE_EOF)
        except MemoryError:
            return self.ExitMessage(name, WrpError.OUT_OF_MEMORY)
        except (struct.error, IndexError, ValueError, OverflowError):
            return self.ExitMessage(name, WrpError.UNKNOWN_EXCEPTION)

    @staticmethod
    def _load(source: PathOrBytes, name: Optional[str]) -> tuple:
        """Returns ``(data or None, display name)``; a name without extension gets .wrp."""
        if isinstance(source, (bytes, bytearray, memoryview)):
            return bytes(source), name or '<memory>'
        if callable(getattr(source, 'pbe_GetData', None)):      # a pbo_entry
            shown = name or source.pbe_GetFilename()
            unpack = getattr(getattr(source, '_parent', None), '_unpack', None)
            try:
                if source.pbe_mime_type() and (unpack is None or unpack(source, 0)):
                    return None, shown
            except Exception:
                return None, shown
            return bytes(source.pbe_GetData()), shown
        path = os.fspath(source)
        if not os.path.splitext(path)[1]:
            path += '.wrp'
        try:
            with open(path, 'rb') as fh:
                return fh.read(), name or path
        except OSError:
            return None, name or path

    # -- opening -----------------------------------------------------------------------

    def Open(self, source: PathOrBytes, options: int = 0, callback: PrintCallback = None) -> int:
        """Same as :meth:`wrp_Open`."""
        return self.wrp_Open(source, options, callback)

    def wrp_Open(self, source: PathOrBytes, options: int = 0, callback: PrintCallback = None,
                 *, name: Optional[str] = None) -> int:
        """``source`` is a path, the file's bytes or a ``pbo_entry``.  Bit 1 of
        ``options`` makes warnings errors: the open stops with 11 at the first one.
        Returns 0, or an error code (see :class:`WrpError`): 3 unreadable, 14 not a
        wrp, 7 bytes left over, 12 truncated, 11 a message was printed, ...
        """
        self.Close()
        self._callback = callback
        self._options = int(options or 0)
        data, shown = self._load(source, name)
        self._name = shown
        if data is None:
            self._printerr("\ncannot open '%s'\n" % shown)
            return self.ExitMessage(shown, WrpError.BAD_FILE)

        def body() -> int:
            r = _Reader(data)
            t = _Terrain()
            self._print('reading source\n')
            if not _read_header(r, t):
                return self.ExitMessage(shown, WrpError.BAD_MIME)
            self._source_version = 27 if data[:4] == b'0WZD' else t.version
            self._print(_info_str(t, self._source_version))
            self._t = t
            if t.version in (1, 4, 8, 9, 101):
                code = self._read_unbinarised(r, t)
            else:
                code = self._read_oprw(r, t)
            if not code and r.remaining():
                code = WrpError.RESIDUAL_BYTES
            return self.ExitMessage(shown, code)

        code = self._guard(shown, body)
        if code:
            self._t = None
        return code

    def wrp_UnBinarised(self, source: Optional[PathOrBytes] = None) -> int:
        """With a path: 1 if the file is an editable (unbinarised) terrain, 0 if it is
        binarised, -1 if it cannot be read or is no wrp; only the header is read and
        nothing stays open.  Without argument: the same answer for the open file.

        "Unbinarised" means version 1, 2, 3, 4, 8 or 101 (``1WZD``), and a
        ``0WZD`` that is laid out as an 8WVR.
        """
        if source is None:
            return int(self.wrp_GetVersion() in _UNBINARISED)
        data, shown = self._load(source, None)
        if data is None:
            return -1

        def body() -> int:
            t = _Terrain()
            if not _read_header(_Reader(data), t):
                return -1
            return int(t.version in _UNBINARISED)

        result = self._guard(shown, body)
        self.Close()
        return result

    # -- the two families of files -----------------------------------------------------

    def _read_unbinarised(self, r: _Reader, t: _Terrain) -> int:
        v = t.version
        mx, my = t.map_dims
        lx, ly = t.layer_dims
        self._print('Elevations...\r\n')
        if v in (1, 4):
            raw = _as_array('h', r.take(2 * mx * my))
            t.elevations = array('f', [h * 0.05 for h in raw])
        else:
            t.elevations = _as_array('f', r.take(4 * mx * my))
        self._print('layer indices...\n')
        t.layer_indices = _as_array('H', r.take(2 * lx * ly))
        code = self._read_layer_files(r, t)
        if code:
            return code
        self._print('Objects...\n')
        models: list = []
        lookup: dict = {}
        spelled: dict = {}
        objects: list = []

        def model_index(name: str) -> int:
            # Templates are told apart by the sum of the name's characters first and
            # only then without regard to case: "A.p3d" and "a.p3d" are two templates.
            idx = spelled.get(name)
            if idx is None:
                key = (sum(map(ord, name)), _ascii_lower(name))
                idx = lookup.get(key)
                if idx is None:
                    idx = lookup[key] = len(models)
                    models.append(WRP_ObjectFilename(name))
                spelled[name] = idx
            return idx

        def add(number: int, name: str, matrix: tuple, extra: int = 0) -> None:
            # an object is named by its template: the first spelling seen
            idx = model_index(name)
            objects.append(WRP_Object(number, idx, models[idx].name, matrix, 0, extra))

        if v == 4:
            while r.remaining():
                rec = r.take(128)
                add(struct.unpack_from('<I', rec, 48)[0], _fixed(rec[52:128]),
                    struct.unpack_from('<12f', rec, 0))
        elif v in _WVR8_BODY:
            # matrix, id, length of the name, (1WZD: a dword,) the name; a record
            # with no name closes the list.  Terrain Builder leaves that record's
            # matrix and id uninitialised, so it is kept for writing back.
            wide = v == 101
            unpack = struct.Struct('<12fII').unpack_from
            data = r.data
            if r.remaining():
                while True:
                    fields = unpack(data, r.need(56))
                    length = fields[13]
                    if not length:
                        t.object_tail = data[r.pos - 56:r.pos]
                        break
                    extra = r.u32() if wide else 0
                    add(fields[12], _fixed(r.take(length)), fields[:12], extra)
        elif r.remaining():   # 1WVR: x, y, z (in 50 m units), heading, name[48]
            number = 0
            while True:
                rec = r.take(64)
                if rec[16] == 0:
                    break
                x, y, z, heading = struct.unpack_from('<4f', rec, 0)
                add(number, _fixed(rec[16:64]), _heading_matrix(math.radians(-heading))
                    + (_single(x * 50.0), _single(y * 50.0), _single(z * 50.0)))
                number += 1
            start = r.pos
            t.demo_road_nets = _read_demo_road_nets(r)
            t.demo_roads_raw = bytes(r.data[start:r.pos])
            # every point of a road net becomes an object too, turned the way the
            # net runs from the point before it (from 0,0 for the first)
            for net in t.demo_road_nets:
                name = _replace_ext(net.name, 'p3d')[:24]
                before_x = before_z = 0.0
                for point in net.subnets:
                    turn = _heading_matrix(_slope_angle(point.x - before_x, point.z - before_z))
                    add(number, name, turn + (_single(point.x * 50.0), 0.0, _single(point.z * 50.0)))
                    before_x, before_z = point.x, point.z
                    number += 1
        t.models = models
        t.objects = objects
        return 0

    def _read_layer_files(self, r: _Reader, t: _Terrain) -> int:
        self._print('layer files...\n')
        v = t.version
        files: list = []
        if v in (1, 4):
            for _ in range(256 if v == 1 else 512):
                files.append(WRP_LayerFile(_fixed(r.take(32))))
        else:
            for _ in _endless(r.i32()):
                if v in _WVR8_BODY:
                    length = r.u32()
                    entry = WRP_LayerFile()
                    if length:
                        entry.name = _fixed(r.take(length))
                        if r.u32():
                            return WrpError.RVMATS_CATENATED
                    files.append(entry)
                else:
                    name = r.asciiz()
                    files.append(WRP_LayerFile(name, r.u8()))
        t.layer_files = files
        if v == 9 and r.u32():
            return WrpError.VBS2_MULTI_LAYERS
        count = len(files) & 0xFFFF
        indices = t.layer_indices
        if (count and indices is not None and len(indices) and not t.layers_flat
                and max(indices) > count):
            # the first index that is too high is the one reported
            for index in indices:
                if index > count and (v != 4 or index != 0xFFFF):
                    self._printerr('Max index is %u, this index is %u\n' % (count, index))
                    return WrpError.ILLEGAL_LAYER_INDEX
        return 0

    def _read_oprw(self, r: _Reader, t: _Terrain) -> int:
        v = t.version
        vbs = v in (32, 33) and not t.dayz32
        table = b''
        if vbs:
            # a table of 128 bytes, 136 more, two floats and a byte
            table = r.take(128)
            r.take(145)
            t.header_raw = bytes(r.data[:r.pos])
        lx, ly = t.layer_dims
        mx, my = t.map_dims
        lzo = v >= 24
        new = v >= 17

        def grid(label: str, typecode: str) -> array:
            # Normally one value per layer cell; newer files keep some of these
            # (the sound map) per map cell, which shows as a deeper tree.
            start = r.pos
            try:
                try:
                    values, uniform = _quadtree(r, typecode, lx, ly)
                except _Code:
                    if (mx, my) == (lx, ly):
                        raise
                    r.pos = start
                    values, uniform = _quadtree(r, typecode, mx, my)
            except _Code:
                # a bad offsets grid is 19, any other bad grid 20
                raise _Code(WrpError.BAD_PACKED_GRID if typecode == 'I'
                            else WrpError.COMPRESSION) from None
            t.packed[label] = bytes(r.data[start:r.pos])
            if label == 'layer indices':
                t.layers_flat = uniform is not None
            if uniform:
                self._warn('%s quadtree is uncompressed' % label)
            return values

        self._print('Geography flags...\n')
        if new:
            t.geography = array('I', grid('Geography flags', 'H'))
        else:
            t.geography = _compressed_array(r, 'I', lx * ly, lzo)
        self._print('EnvSounds...\n')
        if new:
            t.env_sounds = grid('EnvSounds', 'B')
        else:
            t.env_sounds = _compressed_array(r, 'B', lx * ly, lzo)
        self._print('peaks...\n')
        n = r.i32()
        if n < 0:
            raise _Eof()
        flat = r.floats(3 * n)
        t.peaks = [flat[i:i + 3] for i in range(0, 3 * n, 3)]
        self._print('layer indices...\n')
        if new:
            t.layer_indices = grid('layer indices', 'H')
        else:
            t.layer_indices = _compressed_array(r, 'H', lx * ly, lzo)
        self._print('cell image...\r\n' if t.dayz32 else 'clutter...\r\n')
        if t.dayz32:
            # one ENFI block instead of the clutter and texture-mapping bytes
            t.cell_image = _read_enfi(r)
        elif not new:
            t.clutter = _compressed_array(r, 'I', lx * ly, lzo)
        elif v < 24:
            t.clutter = _compressed_array(r, 'H', lx * ly, lzo)
        else:
            t.clutter = _compressed_array(r, 'B', mx * my, lzo)
        if v >= 18 and not t.dayz32:
            self._print('texture mapping...\n')
            t.texture_mapping = _compressed_array(r, 'B', mx * my, lzo)
        self._print('Elevations...\r\n')
        t.elevations = _compressed_array(r, 'f', mx * my, lzo)
        code = self._read_layer_files(r, t)
        if code:
            return code
        self._print('Object Templates...\n')
        t.models = models = []
        for _ in _endless(r.i32()):
            models.append(WRP_ObjectFilename(r.asciiz()))

        if not new:     # OFP: the objects run to the end, followed by -1
            size = r.remaining() - 4
            t.size_of_objects = size
            code = self._read_objects(r, t, size)
            if code:
                return code
            if r.u32() != 0xFFFFFFFF:
                raise _Thrown('ofp always1 not 1\n')
            return 0

        self._print('land classes...\n')
        mode = -1 if v == 24 else int(v in (28, 29) or t.dayz32)
        count = r.i32()
        if count == 1 and mode == -1:
            raise _Thrown('with no roads and only one land class present makes detection of a '
                          'dayz vs arma2 wrp impossible\n')
        for _ in _endless(count):
            entry = WrpLandClass(r.asciiz(), r.asciiz())
            try:
                raw = r.take(12)
                if any(map(_faulty, struct.unpack('<3I', raw))):
                    self._printerr('posn is not a float\r\n')
                    raise _Eof()
            except _Eof:
                self._printerr('\ncannot detect if wrp land classes are dayz or arma\n')
                raise _Code(WrpError.GENERIC) from None
            entry.position = struct.unpack('<3f', raw)
            entry.object_id, mode = _read_object_id(r, mode)
            t.land_classes.append(entry)

        self._print('ObjectOffsets ...\n')
        t.object_offsets = grid('ObjectOffsets', 'I')
        t.size_of_objects = r.u32()
        self._print('mapOffsets...\r\n')
        t.map_offsets = grid('mapOffsets', 'I')
        t.size_of_mapinfo = r.u32()
        if vbs:
            t.vbs_block = r.take(struct.unpack_from('<I', table, 124)[0])
        else:
            self._print('persistence table...\n')
            t.persistent = _compressed_array(r, 'B', lx * ly, lzo)
            self._print('subdivision hints...\n')
            t.subdivision_hints = _compressed_array(r, 'B', mx * my, lzo)
        t.max_object_id = r.u32()

        self._print('Road Network ...\n')
        size = r.u32()
        start = r.pos
        # Column by column.  The outer count is the second layer dimension, the
        # inner one the first (the same number in every terrain seen).
        for x in range(ly):
            for y in range(lx):
                nparts = r.i32()
                if not nparts:
                    continue
                cell = RoadCell(x, y)
                for _ in _endless(nparts):
                    part = RoadPart()
                    npos = r.u16()
                    flat = r.floats(3 * npos)
                    part.positions = [flat[i:i + 3] for i in range(0, 3 * npos, 3)]
                    if v >= 24:
                        part.types = r.take(npos)
                    part.object_id, mode = _read_object_id(r, mode)
                    part.name = r.asciiz()
                    part.matrix = r.floats(12)
                    if npos > 4:
                        # the cell is named inner index first
                        self._printerr('unusual number of connection Points (%d) in road cell @ '
                                       '%d,%d for %s\n' % (npos, y, x, part.name))
                        raise _Code(WrpError.GENERIC)
                    cell.parts.append(part)
                t.road_cells.append(cell)
        if r.pos - start != size:
            raise _Code(WrpError.WRONG_ROAD_SIZES)
        if mode == -1:
            mode = 0
        t.is_dayz = mode

        code = self._read_objects(r, t, t.size_of_objects)
        if code:
            return code
        self._read_mapinfo(r, t, 1 if mode == 1 else 2 if v == 23 else 3 if vbs else 0)
        return 0

    def _read_objects(self, r: _Reader, t: _Terrain, size: int) -> int:
        self._print('Objects...\n')
        if not r.remaining() or size <= 0:
            return 0
        record = 64 if t.dayz32 else 60 if t.version >= 17 else 56
        if size % record:
            return WrpError.BAD_OBJECT_SIZE
        base = r.need(size)
        data = r.data
        models = t.models
        unpack = struct.Struct('<II12f').unpack_from
        has_flags = record >= 60

        def get(i: int) -> WRP_Object:
            off = base + i * record
            fields = unpack(data, off)
            idx = fields[1]
            name = models[idx].name if idx < len(models) else ''
            flags = struct.unpack_from('<I', data, off + 56)[0] if has_flags else 0
            extra = struct.unpack_from('<I', data, off + 60)[0] if record == 64 else 0
            return WRP_Object(fields[0], idx, name, fields[2:], flags, extra)

        t.objects = _Lazy(size // record, get)
        return 0

    def _read_mapinfo(self, r: _Reader, t: _Terrain, mode: int) -> None:
        self._print('MapInfo...\n')
        left = r.remaining()
        if left != t.size_of_mapinfo:
            self._warn('MapInfoSize is incorrect\nIs %d, should be %d' % (left, t.size_of_mapinfo))
        if not left:
            return
        data = r.data
        state = [mode]
        offsets = array('Q')
        kinds = array('b')
        unpack = struct.Struct('<I').unpack_from
        sizes = _MAPINFO_STRUCT_SIZE
        pos = r.pos
        end = r.size
        while pos < end:
            if pos + 4 > end:
                raise _Eof()
            type_id = unpack(data, pos)[0]
            kind = _mapinfo_struct_type(type_id, state)
            if kind == 9:
                if pos + 52 > end:
                    raise _Eof()
                n = struct.unpack_from('<i', data, pos + 48)[0]
                at = pos + 52 + 8 * n
                if n < 0 or at + 4 > end:
                    raise _Eof()
                m = struct.unpack_from('<i', data, at)[0]
                size = at + 4 + 8 * m + 8 - pos
            elif kind < 0:
                self._warn('unknown map = type (%d) in the mapinfo structure\nThe remainder of '
                           'the file cannot be decoded (but causes no issues)' % type_id)
                offsets.append(pos)
                kinds.append(-1)
                pos = end
                break
            else:
                size = sizes[kind]
            if size < 4 or pos + size > end:
                raise _Eof()
            offsets.append(pos)
            kinds.append(kind)
            pos += size
        r.pos = end
        offsets.append(pos)

        def get(i: int) -> MapInfo:
            start = offsets[i]
            return MapInfo(unpack(data, start)[0], kinds[i], data[start:offsets[i + 1]])

        t.mapinfo = _Lazy(len(kinds), get)

    # -- writing -----------------------------------------------------------------------

    def Create(self, path: Union[str, os.PathLike], version: int = -1) -> int:
        """Same as :meth:`wrp_Create`."""
        return self.wrp_Create(path, version)

    def wrp_Create(self, path: Union[str, os.PathLike], version: int = -1) -> int:
        """Write the open terrain as ``version`` (-1: the version it was read as).
        ``.wrp`` is added to a name that does not end with it.
        The unbinarised targets are 4 (4WVR), 8 (8WVR), 101 (1WZD) and 27 (0WZD
        in its 8WVR layout); an 8WVR, 0WZD or 1WZD written back as itself is byte
        for byte the file that was read.  A binarised (OPRW) terrain can only be
        written as the version it was read as: its packed grids go out as they
        were stored, the other tables are packed again (without compression, so
        the file is valid but larger).  Any other target returns 21 ("cannot
        convert wrp").  Returns 0, 3 when the file cannot be created, 11 when
        nothing is open.
        """
        t = self._t
        shown = path = os.fspath(path)
        if os.path.splitext(path)[1].lower() != '.wrp':
            path += '.wrp'
        if t is None:
            self._printerr('\n%s: no wrp is open\n' % shown)
            return 11
        if version in (-1, 0):
            version = 27 if t.version == 8 and t.magic == b'0WZD' else t.version
        binarised = t.magic == b'OPRW' and version == t.version
        if version not in (4, 8, 27, 101) and not binarised:
            return self.ExitMessage(shown, WrpError.CANNOT_CONVERT)

        def body() -> int:
            if binarised:
                blob = _write_oprw(t)
            else:
                for label in ('Elevations...\r\n', 'layer indices...\n', 'layer files...\n', 'Objects...\n'):
                    self._print(label)
                blob = _write_unbinarised(t, version)
            try:
                with open(path, 'wb') as fh:
                    fh.write(blob)
            except OSError:
                return self.ExitMessage(shown, WrpError.BAD_FILE)
            return 0

        return self._guard(shown, body)

    def wrp_CreateFromPew(self, version: int, pew, callback: PrintCallback = None) -> int:
        """Make the open terrain an 8WVR built from a pew project: its heights, the
        first layer's material indexes and materials, and the valid objects.
        Nothing is written (see :meth:`wrp_Create`).  Returns 0, 1 when the
        project has no layer, 21 for a ``version`` other than 8 or a layer more
        than 32 times coarser than the heights, 22 for an object without template.

        The layer cell size is the grid size times the layer's coarseness; the
        first material (the sea) is left out and, when written, the one after it
        goes out as the blank entry, so the stored indexes point one material
        further than they did in the project; a first layer that has no
        materials gives all zero indexes and no layer files; the template names
        are made lower case in the project itself.
        """
        packet: list = []
        if not pew.pew_get_packet(packet):
            (self.err_callback or sys.stderr.write)('no pew layers exist\n')
            return 1
        self._callback = callback
        if version != 8:
            return int(WrpError.CANNOT_CONVERT)
        elevation = pew.pew_get_elevations()
        layer = pew.pew_get_layer()
        if layer is None or layer.shift > 5:
            return int(WrpError.CANNOT_CONVERT)
        lx, ly = packet[0].first, packet[0].second
        self._print('...Header\r\n')
        self.Close()
        t = _Terrain()
        t.version = 8
        t.magic = b'8WVR'
        t.layer_dims = (lx, ly)
        t.map_dims = (elevation.dims.first, elevation.dims.second)
        t.layer_res = _single(pew.pew_get_gridsize() * (1 << layer.shift))
        ratio = t.map_dims[0] // lx if lx else 0
        t.map_res = _single(t.layer_res / ratio) if ratio else 0.0
        self._t = t
        self._source_version = 8
        self._print('...Elevations\r\n')
        t.elevations = array('f', elevation.data)
        self._print('...layers\r\n')
        t.layer_indices = array('H', bytes(2 * lx * ly))
        if layer.default:
            # the project's grid is stored row by row, the terrain's the other way round
            source = layer.indexes
            target = t.layer_indices
            at = 0
            for row in range(ly):
                for column in range(lx):
                    target[row + ly * column] = source[at] & 0xFFFF
                    at += 1
            folder = pew.pew_get_data_path() or ''
            if folder:
                folder += '\\'
            t.layer_files = [WRP_LayerFile(_ascii_lower(folder + material.name))
                             for material in list(layer.materials)[1:]]
        self._print('...Objects\r\n')
        objects: list = []
        t.objects = objects
        node = pew.pew_get_objects().pewobject_GetFirstValid()
        while node is not None:
            template = pew.pew_get_template(int(node.template_id))
            if template is None:
                objects.append(WRP_Object(node.id, node.template_id, '', tuple(node.matrix._floats())))
                return int(WrpError.NO_TEMPLATE)
            template.filename = _ascii_lower(template.filename)
            objects.append(WRP_Object(node.id, node.template_id, template.filename,
                                      tuple(node.matrix._floats())))
            node = pew.pew_get_objects().pewobject_GetNextValid(node)
        return 0

    # -- header ------------------------------------------------------------------------

    def wrp_GetVersion(self) -> int:
        """The version number of the open terrain (0 when none is open)."""
        return self._t.version if self._t else 0

    def wrp_get_version_str(self, version: int = 0) -> str:
        """The name of a version (0: the open file)."""
        return _VERSION_STRINGS.get(version or self.wrp_GetVersion(), 'unknown wrp version')

    def wrp_info_str(self) -> str:
        """A description of the open terrain's header."""
        return _info_str(self._t, self._source_version) if self._t else ''

    def wrp_IsOFP(self) -> int:
        """1 for an OFP terrain (version 1 to 4)."""
        return int(self.wrp_GetVersion() in (1, 2, 3, 4))

    def wrp_IsOFPBinary(self) -> int:
        """1 for a binarised OFP terrain (version 2 or 3)."""
        return int(self.wrp_GetVersion() in (2, 3))

    def wrp_is_dayz(self) -> int:
        """1 when object ids are 64 bit."""
        return self._t.is_dayz if self._t else 0

    def wrp_GetLayerDimensionsPtr(self) -> tuple:
        """The size of the layer grid as (x, y)."""
        return tuple(self._t.layer_dims) if self._t else (0, 0)

    def wrp_GetMapDimensionsPtr(self) -> tuple:
        """The size of the elevation grid as (x, y)."""
        return tuple(self._t.map_dims) if self._t else (0, 0)

    def wrp_GetLayerResolution(self) -> float:
        """Metres per layer cell."""
        return self._t.layer_res if self._t else 0.0

    def wrp_GetMapResolution(self) -> float:
        """Metres per elevation cell."""
        return self._t.map_res if self._t else 0.0

    def wrp_MapToLayerRatio(self) -> int:
        """Elevation cells per layer cell, along one side."""
        t = self._t
        return t.map_dims[0] // t.layer_dims[0] if t and t.layer_dims[0] else 0

    # -- grids -------------------------------------------------------------------------

    def _grid(self, attr: str):
        return getattr(self._t, attr) if self._t else None

    def wrp_get_elevations(self) -> Optional[array]:
        """The heights: map_x * map_y metres, row by row."""
        return self._grid('elevations')

    def wrp_get_geography(self) -> Optional[array]:
        """The geography flags: one dword per layer cell."""
        return self._grid('geography')

    def wrp_get_cell_env_sounds(self) -> Optional[array]:
        """The environment sound grid."""
        return self._grid('env_sounds')

    def wrp_get_cluttermask(self) -> Optional[array]:
        """Random clutter: bytes per map cell (24+), words (17-23) or dwords (OFP) per
        layer cell.  None for a DayZ OPRW 32, which has :meth:`wrp_get_cell_image`
        instead of this and the texture mapping.
        """
        return self._grid('clutter')

    def wrp_get_cell_image(self) -> Optional[WrpCellImage]:
        """The ``ENFI`` block of a DayZ OPRW 32 (None for other files).

        ``.cells`` holds a 4 bit number per map cell, row by row like the elevations.
        """
        return self._t.cell_image if self._t else None

    def wrp_get_texture_mapping(self) -> Optional[array]:
        """The texture mapping, per map cell."""
        return self._grid('texture_mapping')

    def wrp_get_persistent_table(self) -> Optional[array]:
        """The persistence table, per layer cell."""
        return self._grid('persistent')

    def wrp_get_subdivision_hints(self) -> Optional[array]:
        """The subdivision hints, per map cell."""
        return self._grid('subdivision_hints')

    def wrp_get_object_offsets(self) -> Optional[array]:
        """The object offsets, per layer cell."""
        return self._grid('object_offsets')

    def wrp_get_map_offsets(self) -> Optional[array]:
        """The map info offsets, per layer cell."""
        return self._grid('map_offsets')

    def wrp_get_cell_ext_flags(self) -> Optional[array]:
        """The random-clutter dword grid of a binarised OFP terrain; None for other files.
        """
        t = self._t
        return t.clutter if t and t.version in (2, 3) else None

    def wrp_get_rvmat_indices(self) -> Optional[array]:
        """The layer file index of every layer cell."""
        return self._grid('layer_indices')

    def wrp_get_rvmat_indices_count(self) -> int:
        """The number of layer file indexes."""
        grid = self._grid('layer_indices')
        return len(grid) if grid is not None else 0

    def wrp_peaks_get_array(self) -> list:
        """The peaks, as [(x, y, z)]."""
        return list(self._t.peaks) if self._t else []

    def wrp_peaks_get_count(self) -> int:
        """The number of peaks."""
        return len(self._t.peaks) if self._t else 0

    # -- tables ------------------------------------------------------------------------

    def _table(self, attr: str, index: Optional[int]):
        seq = getattr(self._t, attr) if self._t else []
        if index is None:
            return seq
        return seq[index] if 0 <= index < len(seq) else None

    def wrp_get_rvmat(self, index: Optional[int] = None):
        """The layer files (rvmats, or textures in OFP files): the list, or one entry.
        """
        return self._table('layer_files', index)

    def wrp_get_rvmat_count(self) -> int:
        """The number of layer files."""
        return len(self._t.layer_files) if self._t else 0

    def wrp_get_object_index(self, index: Optional[int] = None):
        """The object templates (distinct p3d names): the list, or one entry.
        """
        return self._table('models', index)

    def wrp_get_object_index_count(self) -> int:
        """The number of object templates."""
        return len(self._t.models) if self._t else 0

    def wrp_get_object(self, index: Optional[int] = None):
        """One object, or (no argument) the sequence of all of them, decoded lazily.
        """
        return self._table('objects', index)

    def wrp_get_object_count(self) -> int:
        """The number of objects."""
        return len(self._t.objects) if self._t else 0

    def wrp_get_object_name(self, object_id: int) -> str:
        """The p3d of the first object with this id (not index); '' when there is none.
        """
        t = self._t
        if t is not None:
            for obj in t.objects:
                if obj.id == object_id:
                    index = obj.model_index
                    return t.models[index].name if 0 <= index < len(t.models) else ''
        return ''

    def wrp_get_land_class(self, index: Optional[int] = None):
        """The land classes: the list, or one entry."""
        return self._table('land_classes', index)

    def wrp_get_land_class_count(self) -> int:
        """The number of land classes."""
        return len(self._t.land_classes) if self._t else 0

    def wrp_get_roadxy(self) -> list:
        """The layer cells that hold roads."""
        return self._t.road_cells if self._t else []

    def wrp_get_road_count(self) -> int:
        """The number of road parts."""
        return sum(len(c.parts) for c in self._t.road_cells) if self._t else 0

    def wrp_get_demo_road_net(self) -> list:
        """The road nets of a 1WVR, as :class:`WVR1_RoadNet`.
        """
        return self._t.demo_road_nets if self._t else []

    def wrp_get_demo_road_net_count(self) -> int:
        """The number of road nets."""
        return len(self._t.demo_road_nets) if self._t else 0

    def wrp_get_mapinfo(self, index: Optional[int] = None):
        """The map info records: the list, or one entry."""
        return self._table('mapinfo', index)

    def wrp_get_mapinfo_count(self) -> int:
        """The number of map info records."""
        return len(self._t.mapinfo) if self._t else 0

    def wrp_get_mapinfo_max_type(self) -> int:
        """The number of map info types."""
        return len(MAPINFO_TYPES)

    def wrp_get_mapinfo_structype(self, type_id: int) -> int:
        """The record layout of a map info type; -1 when unknown."""
        version = self.wrp_GetVersion()
        mode = (1 if self.wrp_is_dayz() else 2 if version == 23
                else 3 if version in (32, 33) else 0)
        return _mapinfo_struct_type(type_id, [mode])

    def wrp_get_mapinfo_type_str(self, type_id: int) -> str:
        """The name of a map info type ('unknown' when out of range)."""
        return MAPINFO_TYPES[type_id] if 0 <= type_id < len(MAPINFO_TYPES) else 'unknown'

    # -- referenced files --------------------------------------------------------------

    def GetFilenames(self, index: int) -> Optional[str]:
        """Same as :meth:`wrp_GetFilenames`."""
        return self.wrp_GetFilenames(index)

    def wrp_GetFilenames(self, index: int) -> Optional[str]:
        """Walks the files the terrain refers to, one per call; None at the end.  A
        non-zero ``index`` (see :class:`WrpFilenames`) restarts the walk, zero
        continues it.  13 then 0 gives the object and road p3ds only.
        Use :meth:`wrp_filenames` for the whole list at once.
        """
        t = self._t
        if t is None:
            return None
        if index:
            self._fn_no_land = bool(index & 4)
            self._fn_layers_only = bool(index & 0x10)
            self._fn_stage = 1 if index & 8 else 0
            self._fn_iter = None
        self._fn_last = None
        while self._fn_stage <= 3:
            if self._fn_iter is None:
                self._fn_iter = self._names_of_stage(t, self._fn_stage)
            for record in self._fn_iter:
                self._fn_last = record
                return record.name
            self._fn_iter = None
            if self._fn_stage == 0 and self._fn_layers_only:
                self._fn_stage = 4
            elif self._fn_stage == 2 and self._fn_no_land:
                self._fn_stage = 4
            else:
                self._fn_stage += 1
        return None

    @staticmethod
    def _names_of_stage(t: _Terrain, stage: int) -> Iterator:
        """The records of one stage of the walk; each has the file in ``name``."""
        if stage == 0:
            return (f for f in t.layer_files if f.name)
        if stage == 1:
            return (m for m in t.models if m.name)
        if stage == 2:
            return (p for c in t.road_cells for p in c.parts if p.name)
        # land class p3d names are handed out without skipping empty ones
        return iter(t.land_classes)

    def wrp_SetFilename(self, name: str) -> bool:
        """Rename the file :meth:`wrp_GetFilenames` returned last.

        The layer splitter repoints the rvmats this way before writing the wrp.
        """
        record = self._fn_last
        if record is None:
            return False
        record.name = str(name)
        t = self._t
        if self._fn_stage == 1 and t is not None and isinstance(t.objects, list):
            # the objects of an unbinarised terrain carry their own copy of the name
            users = getattr(t, '_model_users', None)
            if users is None or users[0] != (len(t.models), len(t.objects)):
                by_model: dict = {}
                for obj in t.objects:
                    by_model.setdefault(obj.model_index, []).append(obj)
                users = t._model_users = ((len(t.models), len(t.objects)), by_model,
                                          {id(m): i for i, m in enumerate(t.models)})
            for obj in users[1].get(users[2].get(id(record), -1), ()):
                obj.name = record.name
        return True

    def wrp_filenames(self, flags: int = WrpFilenames.RESTART) -> list:
        """Every name :meth:`wrp_GetFilenames` yields for ``flags``."""
        out = []
        name = self.wrp_GetFilenames(int(flags) or 1)
        while name is not None:
            out.append(name)
            name = self.wrp_GetFilenames(0)
        return out

    # -- roadslib.cfg ------------------------------------------------------------------

    def wrp_validate_roads_lib(self, path: Union[str, os.PathLike], callback: PrintCallback = None,
                               *, root: Union[str, os.PathLike, None] = None) -> int:
        """Check a ``roadslib.cfg``.  Returns 1 when it is fine, 0 (with messages) when
        not.  Rules, in order, for ``class RoadTypesLibrary``:

        * it must exist and contain classes;
        * the n-th class must be called ``Road%04d`` (n from 1);
        * ``width`` and ``AIpathOffset`` must exist and be numbers, ``map`` must exist;
        * ``mainStrTex``, ``mainTerTex``, ``mainMat`` must exist, not be numbers, have
          no leading slash, be lower case, and (when they contain a folder) exist
          below the project drive; ``mainMat`` must be an ``.rvmat`` with a folder.

        ``root`` is where texture paths are looked up; the default is the root
        of the current drive.
        """
        self._callback = callback
        path = os.fspath(path)
        self._print('     validating %s\n' % path)
        try:
            with open(path, 'rb') as fh:
                raw = fh.read()
            if raw[:4] == b'\0raP':
                raise ValueError('rapified cfg is not supported here')
            classes = _parse_cfg(raw.decode('utf-8-sig', 'replace'))
        except OSError:
            self._printerr('roadslib.cfg: %s\n' % _GENERIC_ERRORS[3])
            return 0
        except ValueError as exc:
            self._printerr('roadslib.cfg: %s\n' % exc)
            return 0
        library = _cfg_find(classes, 'RoadTypesLibrary')
        if library is None:
            self._printerr('error: there is no class RoadTypesLibrary\n')
            return 0
        roads = [v for v in library.entries if isinstance(v, _CfgClass)]
        if not roads:
            self._printerr('error: RoadTypesLibrary has no road classes\n')
            return 0
        if root is None:
            root = os.path.splitdrive(os.getcwd())[0] + os.sep
        root = os.fspath(root)
        for number, road in enumerate(roads, 1):
            wanted = 'Road%04d' % number
            name = road.name
            if wanted.lower() != name.lower():
                self._printerr('error: should be class %s, is class%s\n' % (wanted, name))
                return 0
            for key in ('width', 'AIpathOffset'):
                entry = road.get(key)
                if entry is None:
                    self._printerr('error: class %s has missing %s=\n' % (name, key))
                    return 0
                if not entry.numeric:
                    self._printerr('error: class %s,%s= is not numeric\n' % (name, key))
                    return 0
            if road.get('map') is None:
                self._printerr('error: class %s has missing map=\n' % name)
                return 0
            for key in ('mainStrTex', 'mainTerTex', 'mainMat'):
                if not self._validate_road_file(road, key, root):
                    return 0
        self._print('     done\n')
        return 1

    def _validate_road_file(self, road: '_CfgClass', key: str, root: str) -> bool:
        entry = road.get(key)
        if entry is None:
            self._printerr('missing %s=\n' % key)
            return False
        value = entry.text
        if _NUMBER.fullmatch(value.strip() or 'x'):
            self._printerr('%s cannot be a number\n' % key)
            return False
        if value[:1] in ('/', '\\'):
            self._printerr('%s= cannot contain \\leading\\slash\n' % key)
            return False
        is_mat = key.lower() == 'mainmat'
        if '\\' not in value and '/' not in value:
            if is_mat:
                self._printerr('mainMat= must point to an rvmat file\n')
                return False
            return True
        if value != value.lower():
            self._printerr('%s must be lower case\n' % value)
            return False
        if is_mat and os.path.splitext(value)[1] != '.rvmat':
            self._printerr('mainMat= must point to an rvmat file\n')
            return False
        if not os.path.isfile(os.path.join(root, value)):
            self._printerr('\\%s: file does not exist\n' % value)
            return False
        return True


# --------------------------------------------------------------------------------------
# module helpers
# --------------------------------------------------------------------------------------

def _read_object_id(r: _Reader, mode: int) -> tuple:
    """An object id that is 32 bit (mode 0), 64 bit (mode 1) or to be found out (-1).

    Undecided files are probed: a 32 bit id is followed by a file name, so its next
    four bytes are path characters.  Returns ``(id, mode)``.
    """
    if mode == 0:
        return r.u32(), 0
    if mode == 1:
        return r.u64(), 1
    start = r.pos
    value = r.u32()
    probe = r.data[r.pos:r.pos + 4]
    if len(probe) == 4 and all(_is_path_char(c) for c in probe):
        return value, 0
    r.pos = start
    return r.u64(), 1


def _heading_matrix(angle: float) -> tuple:
    c, s = _single(math.cos(angle)), _single(math.sin(angle))
    return (c, 0.0, -s, 0.0, 1.0, 0.0, s, 0.0, c)


def _slope_angle(dx: float, dz: float) -> float:
    """atan(dx / dz) in single precision, a division by zero included."""
    dx, dz = _single(dx), _single(dz)
    if dz:
        return math.atan(_single(dx / dz))
    if not dx or dx != dx:
        return math.nan
    return math.atan(math.copysign(math.inf, dx) * math.copysign(1.0, dz))


def _replace_ext(name: str, ext: str) -> str:
    """Replace the extension; nothing is done to a name that ends in a slash."""
    if name[-1:] in ('\\', '/'):
        return name
    cut = max(name.rfind('\\'), name.rfind('/')) + 1
    dot = name.rfind('.', cut)
    return (name if dot < 0 else name[:dot]) + '.' + ext


def _read_demo_road_nets(r: _Reader) -> list:
    """The road nets of a 1WVR: 64 byte headers, each followed by 32 byte points up
    to one whose two coordinates are zero; a header named EndOfNets closes the list.

    The headers and points must carry one of a handful of known constants; anything
    else is refused.
    """
    nets: list = []
    while r.remaining():
        head = r.take(64)
        name = _fixed(head)
        if _ascii_lower(name) == 'endofnets':
            break
        words = struct.unpack('<16I', head)
        height = struct.unpack_from('<f', head, 52)[0]
        net = WVR1_RoadNet(name, words[11], head)
        nets.append(net)
        while True:
            rec = r.take(32)
            x, z, _, y = struct.unpack_from('<4f', rec, 0)
            if x == 0.0 and z == 0.0:
                break
            net.subnets.append(WVR1_RoadSubnet(x, z, rec))
            colours = struct.unpack_from('<2I', rec, 24)
            if colours[0] != 4625178 or colours[1] not in (7550816, 9963384):
                raise _Thrown('unknown wvr1 color value')
            if height != y:
                raise _Thrown('wvr1 tripletY not same')
        if words[6] not in (13472000, 13944320):
            raise _Thrown('Unknown wvr1 roadnet value')
        if words[7:11] != (12571648, 71, 0, 6945712):
            raise _Thrown('\r\nUnknown wvr1 roadnet value\r\n')
        if words[11] > 2:
            raise _Thrown('Unknown wvr1 roadnet type')
        if words[15] not in (1080033280, 1083179008, 1085276160):
            raise _Thrown('Unknown wvr1 roadnet int')
    return nets


def _write_unbinarised(t: _Terrain, version: int) -> bytes:
    mx, my = t.map_dims
    lx, ly = t.layer_dims
    out = bytearray()
    elevations = t.elevations if t.elevations is not None else array('f', bytes(4 * mx * my))
    indices = t.layer_indices if t.layer_indices is not None else array('H', bytes(2 * lx * ly))
    files = list(t.layer_files)
    if version == 4:
        if (lx, ly) != (mx, my):
            raise _Code(WrpError.CANNOT_CONVERT)
        if len(files) > 512:
            raise _Code(WrpError.TOO_MANY_PAX)
        out += b'4WVR' + struct.pack('<II', lx, ly)
        out += struct.pack('<%dh' % len(elevations),
                           *[max(-32768, min(32767, math.floor(e * 20.0))) for e in elevations])
        out += _le_bytes(indices)
        files += [WRP_LayerFile()] * (512 - len(files))
        for i, f in enumerate(files):
            name = f.name.encode('utf-8')
            if i == 0 and not name:
                name = b'data\\more_anim.01.pac'
            if len(name) >= 32:
                raise _Code(WrpError.PAX_NAME_TOO_LONG)
            out += name.ljust(32, b'\0')
        for obj in t.objects:
            name = obj.name.encode('utf-8')
            if len(name) >= 76:
                raise _Code(WrpError.CANNOT_CONVERT)
            out += struct.pack('<12fI', *obj.matrix, obj.id & 0xFFFFFFFF) + name.ljust(76, b'\0')
        return bytes(out)
    magic = {8: b'8WVR', 27: b'0WZD', 101: b'1WZD'}[version]
    out += magic + struct.pack('<4If', lx, ly, mx, my, t.layer_res)
    out += _le_bytes(elevations)
    out += _le_bytes(indices)
    out += struct.pack('<I', len(files))
    for i, f in enumerate(files):
        # an 8WVR's first layer file is the sea: it is written blank whatever it holds
        name = b'' if version == 8 and i == 0 else f.name.encode('utf-8')
        if name:
            out += struct.pack('<I', len(name)) + name + struct.pack('<I', 0)
        else:
            out += struct.pack('<I', 0)
    pack = struct.Struct('<12fII').pack
    if version == 101:
        dword = struct.Struct('<I').pack
        for obj in t.objects:
            name = obj.name.encode('utf-8')
            out += pack(*obj.matrix, obj.id & 0xFFFFFFFF, len(name))
            out += dword(obj.extra & 0xFFFFFFFF)
            out += name
    else:
        for obj in t.objects:
            name = obj.name.encode('utf-8')
            out += pack(*obj.matrix, obj.id & 0xFFFFFFFF, len(name))
            out += name
    tail = t.object_tail
    out += tail if tail is not None and len(tail) == 56 else bytes(56)
    return bytes(out)


def _pack_array(values: Optional[array], typecode: str, count: int, lzo: Optional[bool]) -> bytes:
    """The writing side of :func:`_compressed_array`."""
    raw = _le_bytes(values) if values is not None else b''
    size = array(typecode).itemsize * count
    if len(raw) != size:
        raise _Code(WrpError.CANNOT_CONVERT)
    if lzo is None or size < 1024:
        return raw
    return lzo1x_compress_stored(raw) if lzo else lzss_compress(raw)


def _asciiz(text: str) -> bytes:
    try:
        return text.encode('utf-8') + b'\0'
    except UnicodeEncodeError:
        return text.encode('latin-1', 'replace') + b'\0'


def _write_oprw(t: _Terrain) -> bytes:
    """A binarised terrain as the version it was read as (see :meth:`DeWrp.wrp_Create`)."""
    v = t.version
    lx, ly = t.layer_dims
    mx, my = t.map_dims
    lzo = v >= 24
    new = v >= 17
    u32 = struct.Struct('<I').pack
    wide = bool(t.is_dayz)
    out = bytearray(t.header_raw)

    def grid(label: str) -> bytes:
        raw = t.packed.get(label)
        if raw is None:
            raise _Code(WrpError.CANNOT_CONVERT)
        return raw

    def object_id(value: int) -> bytes:
        return struct.pack('<Q', value) if wide else u32(value & 0xFFFFFFFF)

    if new:
        out += grid('Geography flags') + grid('EnvSounds')
    else:
        out += _pack_array(t.geography, 'I', lx * ly, lzo)
        out += _pack_array(t.env_sounds, 'B', lx * ly, lzo)
    out += struct.pack('<i', len(t.peaks))
    for peak in t.peaks:
        out += struct.pack('<3f', *peak)
    out += grid('layer indices') if new else _pack_array(t.layer_indices, 'H', lx * ly, lzo)
    if t.dayz32:
        raw = t.cell_image.raw if t.cell_image is not None else b''
        out += u32(len(raw)) + _pack_array(array('B', raw), 'B', len(raw), True)
    elif not new:
        out += _pack_array(t.clutter, 'I', lx * ly, lzo)
    elif v < 24:
        out += _pack_array(t.clutter, 'H', lx * ly, lzo)
    else:
        out += _pack_array(t.clutter, 'B', mx * my, lzo)
    if v >= 18 and not t.dayz32:
        out += _pack_array(t.texture_mapping, 'B', mx * my, lzo)
    out += _pack_array(t.elevations, 'f', mx * my, lzo)
    out += struct.pack('<i', len(t.layer_files))
    for i, f in enumerate(t.layer_files):
        # from OPRW 17 on the first layer file goes out without its name
        out += (b'\0' if new and i == 0 else _asciiz(f.name)) + bytes((f.flag & 0xFF,))
    out += struct.pack('<i', len(t.models))
    for m in t.models:
        out += _asciiz(m.name)

    record = 64 if t.dayz32 else 60 if new else 56
    pack = struct.Struct('<II12f').pack
    objects = bytearray()
    for obj in t.objects:
        objects += pack(obj.id & 0xFFFFFFFF, obj.model_index & 0xFFFFFFFF, *obj.matrix)
        if record >= 60:
            objects += u32(obj.flags & 0xFFFFFFFF)
        if record == 64:
            objects += u32(obj.extra & 0xFFFFFFFF)
    if not new:
        return bytes(out + objects + u32(0xFFFFFFFF))

    out += struct.pack('<i', len(t.land_classes))
    for lc in t.land_classes:
        out += _asciiz(lc.class_name) + _asciiz(lc.name) + struct.pack('<3f', *lc.position)
        out += object_id(lc.object_id)
    mapinfo = b''.join(info.data for info in t.mapinfo)
    out += grid('ObjectOffsets') + u32(len(objects))
    out += grid('mapOffsets') + u32(len(mapinfo))
    if v in (32, 33) and not t.dayz32:
        out += t.vbs_block
    else:
        out += _pack_array(t.persistent, 'B', lx * ly, lzo)
        out += _pack_array(t.subdivision_hints, 'B', mx * my, lzo)
    out += u32(t.max_object_id)

    cells = {(c.x, c.y): c for c in t.road_cells}
    roads = bytearray()
    empty = u32(0)
    for x in range(ly):
        for y in range(lx):
            cell = cells.get((x, y))
            if cell is None:
                roads += empty
                continue
            roads += struct.pack('<i', len(cell.parts))
            for part in cell.parts:
                count = len(part.positions)
                roads += struct.pack('<H', count)
                for position in part.positions:
                    roads += struct.pack('<3f', *position)
                if v >= 24:
                    roads += bytes(part.types).ljust(count, b'\0')[:count]
                roads += object_id(part.object_id) + _asciiz(part.name)
                roads += struct.pack('<12f', *part.matrix)
    out += u32(len(roads)) + roads
    out += objects
    out += mapinfo
    return bytes(out)


def _le_bytes(values: array) -> bytes:
    if sys.byteorder != 'little' and values.itemsize > 1:
        values = array(values.typecode, values)
        values.byteswap()
    return values.tobytes()


# -- a small reader for the text config that describes road types ------------------------

_NUMBER = re.compile(r'[-+]?(\d+\.?\d*([eE][-+]?\d+)?|\.\d+([eE][-+]?\d+)?|0[xX][0-9a-fA-F]+)')


class _CfgValue:
    def __init__(self, text: str, quoted: bool, is_array: bool = False):
        self.text = text
        self.quoted = quoted
        self.is_array = is_array

    @property
    def numeric(self) -> bool:
        return (not self.quoted and not self.is_array
                and bool(_NUMBER.fullmatch(self.text.strip() or 'x')))


class _CfgClass:
    def __init__(self, name: str):
        self.name = name
        self.entries: list = []
        self.values: dict = {}

    def get(self, key: str) -> Optional[_CfgValue]:
        return self.values.get(key.lower())


def _cfg_find(classes: _CfgClass, name: str) -> Optional[_CfgClass]:
    for entry in classes.entries:
        if isinstance(entry, _CfgClass) and entry.name.lower() == name.lower():
            return entry
    return None


def _comment_start(line: str) -> int:
    in_str = False
    for i, c in enumerate(line):
        if c == '"':
            in_str = not in_str
        elif c == '/' and not in_str and line.startswith('//', i):
            return i
    return -1


def _parse_cfg(text: str) -> _CfgClass:
    """Parse class / name=value text (comments allowed, no preprocessor)."""
    text = re.sub(r'/\*.*?\*/', ' ', text, flags=re.S)
    lines = []
    for line in text.splitlines():
        cut = _comment_start(line)
        line = line if cut < 0 else line[:cut]
        if line.lstrip().startswith('#'):
            continue
        lines.append(line)
    src = '\n'.join(lines)
    pos = 0
    n = len(src)
    root = _CfgClass('')
    stack = [root]
    ident = re.compile(r'[A-Za-z_0-9]+')

    def skip() -> None:
        nonlocal pos
        while pos < n and src[pos].isspace():
            pos += 1

    def fail(what: str):
        raise ValueError('line %d: %s' % (src.count('\n', 0, pos) + 1, what))

    while True:
        skip()
        if pos >= n:
            break
        if src[pos] == '}':
            if len(stack) == 1:
                fail('unexpected }')
            stack.pop()
            pos += 1
            skip()
            if pos < n and src[pos] == ';':
                pos += 1
            continue
        if src[pos] == ';':
            pos += 1
            continue
        m = ident.match(src, pos)
        if not m:
            fail('unexpected character %r' % src[pos])
        word = m.group()
        pos = m.end()
        skip()
        if word.lower() == 'class':
            m = ident.match(src, pos)
            if not m:
                fail('class name expected')
            cls = _CfgClass(m.group())
            pos = m.end()
            skip()
            if pos < n and src[pos] == ':':
                pos += 1
                skip()
                m = ident.match(src, pos)
                if not m:
                    fail('base class name expected')
                pos = m.end()
                skip()
            stack[-1].entries.append(cls)
            if pos < n and src[pos] == ';':
                pos += 1
                continue
            if pos >= n or src[pos] != '{':
                fail('{ expected')
            pos += 1
            stack.append(cls)
            continue
        if word.lower() in ('delete', 'enum'):
            end = src.find(';', pos)
            pos = n if end < 0 else end + 1
            continue
        is_array = False
        if src.startswith('[]', pos):
            is_array = True
            pos += 2
            skip()
        if pos >= n or src[pos] != '=':
            fail('= expected after %s' % word)
        pos += 1
        skip()
        if is_array:
            depth = 0
            start = pos
            in_str = False
            while pos < n:
                c = src[pos]
                if c == '"':
                    in_str = not in_str
                elif not in_str:
                    if c == '{':
                        depth += 1
                    elif c == '}':
                        depth -= 1
                    elif c == ';' and depth <= 0:
                        break
                pos += 1
            value = _CfgValue(src[start:pos].strip(), False, True)
        elif pos < n and src[pos] == '"':
            pos += 1
            buf = []
            while True:
                if pos >= n:
                    fail('unterminated string')
                c = src[pos]
                if c == '"':
                    if src.startswith('""', pos):
                        buf.append('"')
                        pos += 2
                        continue
                    pos += 1
                    break
                buf.append(c)
                pos += 1
            value = _CfgValue(''.join(buf), True)
        else:
            start = pos
            while pos < n and src[pos] not in ';\n}':
                pos += 1
            value = _CfgValue(src[start:pos].strip(), False)
        skip()
        if pos < n and src[pos] == ';':
            pos += 1
        stack[-1].entries.append(value)
        stack[-1].values[word.lower()] = value
    if len(stack) != 1:
        raise ValueError('missing }')
    return root
