"""DeRtm: animation (``.rtm``) reader / writer.

RTM animations: the ``DeRtm`` class.  Two on-disk flavours exist:

* plain ``RTM_0101`` (optionally preceded by an ``RTM_MDAT`` property block):
  one absolute (model space) 4x3 matrix per bone per frame;
* binarised ``BMTR`` versions 3, 4 and 5: one packed quaternion + half-float
  position per bone per frame, *relative to the parent bone*, stored in
  compressed arrays (LZO1X).  Version 4 adds the property ("sound") block,
  version 5 additionally stores an explicit compression flag per array.

A binarised file does not contain the bone hierarchy, so turning it back into
a plain rtm needs a skeleton (``model.cfg`` or a binarised p3d), given as the
``skeleton`` argument of :meth:`DeRtm.rtm_Open`.

Matrices are returned as tuples of 12 floats: the 3x3 rotation row by row
followed by the position, exactly the 48 bytes the file stores.
"""

from __future__ import annotations

import enum
import math
import os
import re
import struct
import sys
from typing import Any, Callable, Iterable, Mapping, Optional, Sequence, Union

from ._lz import LzError, lzo1x_decompress

__all__ = ['DeRtm', 'RtmType', 'RtmError', 'CompressedArrayFlags', 'RTM_WARNING_MISSING_BONE']

PrintCallback = Optional[Callable[[str], bool]]
PathOrBytes = Union[str, os.PathLike, bytes, bytearray, memoryview]

#: warning-class bit used for "skeleton class is missing rtm bone" (rtm_validate_cfg)
RTM_WARNING_MISSING_BONE = 0x2000000


class RtmType(enum.IntEnum):
    """Value of :meth:`DeRtm.rtm_GetType` (``enum rtmTypes``)."""
    FAULTY = -1
    UNBINARISED = 0     # RTM_0101
    BINARISED_A2 = 3    # BMTR v3: lzo
    BINARISED_A3_A = 4  # BMTR v4: lzo + properties
    BINARISED_A3_B = 5  # BMTR v5: lzo with flag byte + properties


class RtmError(enum.IntEnum):
    """Return codes of the DeRtm methods (0..12 are the shared generic codes)."""
    NO_ERROR = 0
    GENERIC = 1
    OUT_OF_MEMORY = 2
    INVALID_FILE = 3
    DEBUG_TRAP = 4
    INTERNAL_THROW = 5
    CANNOT_WRITE = 6
    RESIDUAL_BYTES = 7
    UNKNOWN_EXCEPTION = 8
    USER_CANCELLED = 9
    WARNINGS_ARE_ERRORS = 10
    ERRORS_DETECTED = 11
    PREMATURE_EOF = 12
    NOT_VALID_STRUCTURE = 13
    UNKNOWN_SIGNATURE = 14
    INVALID_FRAME = 15
    BONE_DUPLICATE = 16
    CANT_CREATE_BINARY = 17
    NO_SKELETON = 18
    BAD_MODEL_CFG = 19
    BAD_P3D = 20
    P3D_UNBINARISED = 21
    BAD_SOUND_INFO = 22
    DECOMPRESSION = 23
    BONE_NAME_MISMATCH = 24


class CompressedArrayFlags(enum.IntFlag):
    """Option bits of the generic "compressed array" reader/writer.

    The rtm code uses ``LONG_COUNT | LZO | 0x80000`` and adds ``FLAG_BYTE``
    for BMTR v5.
    """
    LZO = 0x1            # payload is LZO1X when compressed
    LZSS = 0x2           # payload is BIS LZSS when compressed
    LZSS_PAC = 0x4       # LZSS, pac/paa flavour of the checksum
    PAC_INDEX = 0x8      # run-length scheme of indexed pac mipmaps
    TRIBYTE_COUNT = 0x10  # 24 bit element count, always compressed
    LONG_COUNT = 0x20    # 32 bit element count precedes the data
    SHORT_COUNT = 0x40   # 16 bit element count precedes the data
    FILL_BYTE = 0x80     # a bool precedes the data: 1 = one element repeated count times
    FLAG_BYTE = 0x800    # a byte precedes the data: 0 = raw, 2 = compressed
    UNKNOWN_80000 = 0x80000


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

_RTM_ERRORS = {
    13: 'RTM not valid structure',
    14: 'RTM unknown signature',
    15: 'RTM invalid frame',
    16: 'RTM invalid bone duplicate',
    17: "RTM can't create binary files",
    18: 'RTM there is no skeleton or it does not match the rtm bones',
    19: 'RTM model.cfg is faulty',
    20: 'RTM bad p3d',
    21: 'RTM p3d is unbinarised',
    22: 'RTM bad sound info in rtm',
    23: 'decompression error',
    24: 'bone name mismatch',
}

_TYPE_STRINGS = {
    -1: 'faulty',
    0: 'UNbinarised',
    3: "binarised 'A2' (lzo)",
    4: "binarised 'A3 Type A' (lzo+sounds)",
    5: "binarised 'A3 Type B' (lzo_flag+sounds)",
}

_BINARY_TYPES = (3, 4, 5)
_PACKED_BONE = struct.Struct('<4h3H')    # quaternion (x, y, z, w) / 16384, half-float position
_MATRIX = struct.Struct('<12f')
_F32 = struct.Struct('<f')


class _Abort(Exception):
    """Carries an error code: unwinds to the public method, which returns the code."""

    def __init__(self, code: int):
        super().__init__(code)
        self.code = code


class _Message(Exception):
    """Carries an error text: printed as ``\\n<file>: <text>\\n``, the public method returns 11."""


class _Reader:
    __slots__ = ('data', 'pos')

    def __init__(self, data: bytes):
        self.data = data
        self.pos = 0

    def remaining(self) -> int:
        return len(self.data) - self.pos

    def take(self, n: int) -> bytes:
        if n < 0 or self.pos + n > len(self.data):
            raise _Abort(RtmError.PREMATURE_EOF)
        chunk = self.data[self.pos:self.pos + n]
        self.pos += n
        return chunk

    def u8(self) -> int:
        return self.take(1)[0]

    def i32(self) -> int:
        return struct.unpack('<i', self.take(4))[0]

    def u32(self) -> int:
        return struct.unpack('<I', self.take(4))[0]

    def f32(self) -> float:
        return _F32.unpack(self.take(4))[0]

    def mime(self) -> bytes:
        return self.take(4)

    def asciiz(self) -> str:
        end = self.data.find(b'\0', self.pos)
        if end < 0:
            raise _Abort(RtmError.PREMATURE_EOF)
        text = self.data[self.pos:end]
        self.pos = end + 1
        return text.decode('latin-1')

    def fixed(self, n: int) -> str:
        return self.take(n).split(b'\0', 1)[0].decode('latin-1')

    def pascal(self) -> str:
        return self.take(self.u8()).decode('latin-1')


def _f32(value: float) -> float:
    try:
        return _F32.unpack(_F32.pack(value))[0]
    except OverflowError:
        return math.copysign(math.inf, value)


def _half(bits: int) -> float:
    """The position packing: sign, 5 bit exponent (bias 15), 10 bit mantissa.

    Like an IEEE half float except that exponent 31 is an ordinary power
    (no infinities / NaNs).
    """
    sign = -1.0 if bits & 0x8000 else 1.0
    mantissa = (bits & 0x3FF) / 1024.0
    exponent = (bits >> 10) & 0x1F
    if exponent:
        return sign * (1.0 + mantissa) * 2.0 ** (exponent - 15)
    return sign * mantissa * 2.0 ** -14


def _unpack_bone(raw: bytes, offset: int) -> tuple:
    """Turn one 14 byte packed transform into a 12 float matrix (parent space)."""
    qx, qy, qz, qw, px, py, pz = _PACKED_BONE.unpack_from(raw, offset)
    x, y, z, w = -qx / 16384.0, qy / 16384.0, -qz / 16384.0, qw / 16384.0
    norm = math.sqrt(x * x + y * y + z * z + w * w)
    if norm:
        scale = 1.0 / norm
        x, y, z, w = x * scale, y * scale, z * scale, w * scale
    else:  # a zero quaternion cannot be normalised: use the identity rotation
        x = y = z = 0.0
        w = 1.0
    # the operation order is fixed: it decides the last bit of the float32 results
    xx, yy, zz = x * x, y * y, z * z
    xy, xz, yz = x * y, z * x, z * y
    wx, wy, wz = w * x, w * y, z * w
    return tuple(_f32(v) for v in (
        1.0 - (yy + zz + yy + zz), (xy - wz) + (xy - wz), (xz + wy) + (xz + wy),
        (wz + xy) + (wz + xy), 1.0 - (xx + zz + xx + zz), (yz - wx) + (yz - wx),
        (xz - wy) + (xz - wy), (yz + wx) + (yz + wx), 1.0 - (xx + yy + xx + yy),
        -_half(px), _half(py), -_half(pz)))


def _mul(a: Sequence[float], b: Sequence[float]) -> tuple:
    """The 4x3 matrix product ``a * b`` (apply ``a`` first, then ``b``), in float32 steps."""
    f = _f32
    out = []
    for row in range(0, 12, 3):
        a0, a1, a2 = a[row], a[row + 1], a[row + 2]
        for col in range(3):
            value = f(f(f(a0 * b[col]) + f(a1 * b[3 + col])) + f(a2 * b[6 + col]))
            if row == 9:
                value = f(value + b[9 + col])
            out.append(value)
    return tuple(out)


def _lzo_stored(data: bytes) -> bytes:
    """A valid LZO1X stream holding ``data`` as one literal run (no matches)."""
    n = len(data)
    if n == 0:
        return b'\x11\x00\x00'
    if n <= 238:
        head = bytes((17 + n,))
    else:
        zeros, last = divmod(n - 18, 255)
        if last == 0:
            zeros -= 1
            last = 255
        head = b'\x00' + b'\x00' * zeros + bytes((last,))
    return head + data + b'\x11\x00\x00'


def _strip_comments(text: str) -> str:
    def keep_strings(match: 're.Match') -> str:
        token = match.group(0)
        return token if token.startswith('"') else ' '
    return re.sub(r'"(?:[^"\n]|"")*"|//[^\n]*|/\*.*?\*/', keep_strings, text, flags=re.S)


def _matching_brace(text: str, start: int) -> int:
    depth = 0
    in_string = False
    for pos in range(start, len(text)):
        ch = text[pos]
        if in_string:
            if ch == '"':
                in_string = False
        elif ch == '"':
            in_string = True
        elif ch == '{':
            depth += 1
        elif ch == '}':
            depth -= 1
            if depth == 0:
                return pos
    return -1


_CLASS_RE = re.compile(r'\bclass\s+(\w+)\s*(?::\s*\w+\s*)?\{', re.I)
_BONES_RE = re.compile(r'\bskeletonBones\s*\[\s*\]\s*=\s*\{', re.I)
_ITEM_RE = re.compile(r'"((?:[^"]|"")*)"|([^\s,;{}"]+)')


def _cfg_skeletons(text: str) -> Optional[list]:
    """Minimal model.cfg scan: ``[(class name, [bone, parent, ...]), ...]``.

    Only what the skeleton matcher needs: every class directly inside
    ``CfgSkeletons`` that has its own ``skeletonBones[]`` (inheritance is not
    followed).  Returns ``None`` without CfgSkeletons.
    """
    text = _strip_comments(text)
    top = re.search(r'\bclass\s+CfgSkeletons\s*(?::\s*\w+\s*)?\{', text, re.I)
    if not top:
        return None
    end = _matching_brace(text, top.end() - 1)
    body = text[top.end():end if end >= 0 else len(text)]
    classes = []
    pos = 0
    while True:
        match = _CLASS_RE.search(body, pos)
        if not match:
            break
        close = _matching_brace(body, match.end() - 1)
        if close < 0:
            close = len(body)
        inner = body[match.end():close]
        bones = _BONES_RE.search(inner)
        if bones:
            stop = _matching_brace(inner, bones.end() - 1)
            items = inner[bones.end():stop if stop >= 0 else len(inner)]
            flat = [m.group(1).replace('""', '"') if m.group(1) is not None else m.group(2)
                    for m in _ITEM_RE.finditer(items)]
            classes.append((match.group(1), flat))
        pos = close + 1
    return classes


def _text(item: Any) -> str:
    """Best effort "string value" of a config array element."""
    if isinstance(item, str):
        return item
    if isinstance(item, (bytes, bytearray)):
        return bytes(item).decode('latin-1')
    for attr in ('rpe_get_value', 'Get', 'value'):
        member = getattr(item, attr, None)
        if member is not None:
            try:
                return _text(member() if callable(member) else member)
            except TypeError:
                continue
    return str(item)


def _flat_pairs(array: Any) -> list:
    """Normalise a skeletonBones value to the flat ``[bone, parent, ...]`` list."""
    if array is None:
        return []
    if isinstance(array, Mapping):
        flat = []
        for bone, parent in array.items():
            flat += [_text(bone), _text(parent) if parent is not None else '']
        return flat
    if isinstance(array, (str, bytes)):
        return [_text(array)]
    items = list(array)
    if items and all(isinstance(i, (tuple, list)) and len(i) == 2 for i in items):
        flat = []
        for bone, parent in items:
            flat += [_text(bone), _text(parent) if parent is not None else '']
        return flat
    return [_text(i) for i in items]


def _cfg_class(cfg: Any) -> tuple:
    """``(class name, flat skeletonBones)`` from whatever describes a skeleton class."""
    if isinstance(cfg, Mapping):
        name = ''
        array = None
        first_array = None
        for key, value in cfg.items():
            low = str(key).lower()
            if low in ('name', 'classname', '_name') and isinstance(value, str):
                name = value
            elif low in ('skeletonbones', 'skeletonbones[]'):
                array = value
            elif first_array is None and isinstance(value, (list, tuple)):
                first_array = value
        return name, _flat_pairs(array if array is not None else first_array)
    if isinstance(cfg, (tuple, list)) and len(cfg) == 2 and isinstance(cfg[0], str) \
            and not isinstance(cfg[1], str):
        return cfg[0], _flat_pairs(cfg[1])
    if isinstance(cfg, (tuple, list)):
        return '', _flat_pairs(cfg)
    name = ''
    for attr in ('rpe_get_name', 'rpe_get_classname', 'name'):
        member = getattr(cfg, attr, None)
        if member is not None:
            try:
                name = _text(member() if callable(member) else member)
                break
            except TypeError:
                continue
    array = getattr(cfg, 'skeletonBones', None)
    if array is None:
        getter = getattr(cfg, 'rpe_get_array', None)
        if callable(getter):
            array = getter(None)
            contents = getattr(array, 'rpe_get_array_contents', None)
            if callable(contents):
                try:
                    array = contents()
                except TypeError:
                    pass
    return name, _flat_pairs(array)


class DeRtm:
    """Reads, inspects, edits and writes one ``.rtm`` animation.

    ``DeRtm(dll=None)``: ``dll`` is the owning ``BisDLL`` (optional).  It is
    only used for :meth:`GetIO`, for the warning / error class masks and to
    get at the p3d engine when a ``.p3d`` skeleton is given.

    Attribute ``err_callback``: where error text goes (``None``: the io
    object of the owning ``BisDLL`` when it can take it, else ``sys.stderr``).
    """

    def __init__(self, dll: Any = None):
        self._dll = dll
        self.err_callback: PrintCallback = None
        self._callback: PrintCallback = None
        self._options = 0
        self._name = ''
        self._type = 0
        self._vertex = (0.0, 0.0, 0.0)
        self._bone_flag = 0
        self._skeleton_matched = False
        self._bones: list = []        # [name, parent index]
        self._times: list = []
        self._frames: list = []       # per frame: list of 12-tuples (plain) or packed bytes (binary)
        self._cache: dict = {}        # frame index -> decoded model space matrices (binary)
        self._props: list = []        # (id, name, time, value)

    # ------------------------------------------------------------------ plumbing

    def _reset(self) -> None:
        self._bones = []
        self._times = []
        self._frames = []
        self._cache = {}
        self._props = []
        self._skeleton_matched = False

    def _out(self, text: str) -> None:
        if self._callback is not None:
            self._callback(text)

    def _err(self, text: str) -> None:
        if self.err_callback is not None:
            self.err_callback(text)
            return
        sink = getattr(self.GetIO(), 'io_callbackerr', None)
        if callable(sink):
            try:
                sink(text)
                return
            except TypeError:
                pass
        sys.stderr.write(text)

    def _warning_masks(self) -> tuple:
        """(shown mask, treated-as-error mask) of the owning ``BisDLL``, default: show all, none fatal."""
        getter = getattr(self._dll, 'dll_get_warnings_and_errors', None)
        if callable(getter):
            try:
                classes = getter()
                return (int(classes.get_warnings_errors_or_both(3)),
                        int(classes.get_warnings_errors_or_both(2)))
            except (AttributeError, TypeError, ValueError):
                pass
        return (-1, 0)

    def _warn(self, mask: int, text: str) -> None:
        shown, fatal = self._warning_masks()
        if not shown & mask:
            return
        self._err('\n***warning***%s:%s\n' % (self._name, text))
        if fatal & mask:
            self._err('this warning is set as an error\n')
            raise _Abort(RtmError.ERRORS_DETECTED)

    def _guard(self, name: str, work: Callable[[], int], exit_message: bool = True) -> int:
        try:
            code = work()
        except _Message as exc:
            self._err('\n%s: %s\n' % (name, exc))
            return int(RtmError.ERRORS_DETECTED)
        except _Abort as exc:
            return self.ExitMessage(name, exc.code)
        except (struct.error, IndexError, ValueError, OverflowError, MemoryError):
            return self.ExitMessage(name, RtmError.UNKNOWN_EXCEPTION)
        return self.ExitMessage(name, code) if exit_message else int(code)

    @staticmethod
    def _source(source: Any, name: Optional[str]) -> tuple:
        """``(display name, bytes or None)`` for a path / bytes / file-like source."""
        if isinstance(source, (bytes, bytearray, memoryview)):
            return name or '', bytes(source)
        reader = getattr(source, 'read', None)
        if callable(reader) and not isinstance(source, (str, os.PathLike)):
            return name or _text(getattr(source, 'name', '')), bytes(reader())
        path = os.fspath(source)
        if isinstance(path, bytes):
            path = os.fsdecode(path)
        candidates = [path]
        if not os.path.splitext(path)[1]:
            candidates.append(path + '.rtm')
        for candidate in candidates:
            try:
                with open(candidate, 'rb') as handle:
                    return name or path, handle.read()
            except OSError:
                continue
        return name or path, None

    # ------------------------------------------------------------------ generic methods

    def Close(self) -> None:
        """Forgets the loaded animation (the type of the last file is kept)."""
        self._reset()

    def ErrorString(self, code: int) -> str:
        """The text of an error code."""
        code = int(code)
        return _RTM_ERRORS.get(code) or _GENERIC_ERRORS.get(code, 'dll Unknown Error')

    def ExitMessage(self, name: str, code: int) -> int:
        """Prints ``\\n<name> DeRtm:<error text>\\n`` for error codes (not 0, -1,
        11 or codes >= 100) and hands the code back.
        """
        code = int(code)
        if code < 100 and code not in (0, -1, 11):
            self._err('\n%s DeRtm:%s\n' % (name, self.ErrorString(code)))
        return code

    def GetIO(self) -> Any:
        """The io object of the owning ``BisDLL`` when there is one, else ``None``."""
        getter = getattr(self._dll, 'GetIO', None)
        if callable(getter):
            try:
                return getter()
            except TypeError:
                return None
        return None

    # ------------------------------------------------------------------ reading

    def _read_header(self, r: _Reader) -> int:
        magic = r.mime()
        if magic == b'RTM_':
            tag = r.mime()
            if tag == b'MDAT':
                if not self._read_props(r, binary=False):
                    return -1
                if r.mime() != b'RTM_':
                    return -1
                tag = r.mime()
            if tag == b'0101':
                self._type = 0
                return 0
        elif magic == b'BMTR':
            version = r.i32()
            self._type = version
            if version in _BINARY_TYPES and r.u8() == 1:
                return version
        return -1

    def _read_props(self, r: _Reader, binary: bool) -> bool:
        self._props = []
        if r.u32():
            return False
        for _ in range(r.i32()):
            if binary:
                ident = r.u32()
                name = r.asciiz()
                when = r.f32()
                value = r.asciiz()
            else:
                ident = 0
                when = r.f32()
                name = r.pascal()
                value = r.pascal()
            self._props.append((ident, name, when, value))
        return True

    def _read_bones(self, r: _Reader, rtype: int, skeleton: Any) -> int:
        if rtype:
            flag = r.i32()
            self._bone_flag = flag
            if flag > 1:
                sys.stderr.write('%d\n' % flag)
                raise _Message('not a bool E')
        count = r.i32()
        if rtype and count != r.i32():
            return RtmError.BONE_DUPLICATE
        if count < 0:
            raise _Abort(RtmError.PREMATURE_EOF)
        for _ in range(count):
            self._bones.append([r.asciiz() if rtype else r.fixed(32), -1])
        self._skeleton_matched = False
        if rtype:
            return self._match_skeleton(skeleton)
        return 0

    def _read_array(self, r: _Reader, element: int, rtype: int) -> tuple:
        count = r.i32()
        if count == 0:
            return 0, b''
        if count < 0:
            raise _Abort(RtmError.PREMATURE_EOF)
        size = count * element
        if rtype == 5:
            flag = r.u8()
            if flag not in (0, 2):
                raise _Message('internal error:v64 compression flag')
            packed = flag == 2
        else:
            packed = size >= 1024
        if not packed:
            return count, r.take(size)
        try:
            data, used = lzo1x_decompress(r.data, r.pos, size)
        except LzError:
            raise _Message('lzo compression error') from None
        r.pos += used
        return count, bytes(data)

    def _read_frames(self, r: _Reader, rtype: int, nframes: int) -> int:
        nbones = len(self._bones)
        if rtype:
            count, raw = self._read_array(r, 4, rtype)
            if count != nframes:
                return RtmError.INVALID_FRAME
            self._times = list(struct.unpack('<%df' % count, raw))
            for _ in range(nframes):
                count, raw = self._read_array(r, _PACKED_BONE.size, rtype)
                if count != nbones:
                    return RtmError.DECOMPRESSION
                self._frames.append(raw)
            return 0
        if nframes < 0:
            raise _Abort(RtmError.PREMATURE_EOF)
        lowered = [bone[0].lower() for bone in self._bones]
        for _ in range(nframes):
            self._times.append(r.f32())
            frame = []
            for index in range(nbones):
                if r.fixed(32).lower() != lowered[index]:
                    return RtmError.BONE_NAME_MISMATCH
                frame.append(_MATRIX.unpack(r.take(48)))
            self._frames.append(frame)
        return 0

    # ------------------------------------------------------------------ skeleton matching

    def _parent_index(self, parent: str) -> int:
        if parent:
            low = parent.lower()
            for index, bone in enumerate(self._bones):
                if bone[0].lower() == low:
                    return index
        return -1

    def _match_cfg_classes(self, classes: Iterable) -> int:
        for _name, flat in classes:
            found = False
            for bone in self._bones:
                bone[1] = -1
                found = False
                low = bone[0].lower()
                for pos in range(0, len(flat) - 1, 2):
                    if flat[pos].lower() == low:
                        found = True
                        bone[0] = flat[pos]
                        bone[1] = self._parent_index(flat[pos + 1])
                        break
            # a class is accepted when it knows the *last* rtm bone
            if found:
                return 0
        self._err('none or not all rtm bones found in cfg\n')
        return RtmError.NO_SKELETON

    def _match_p3d_skeleton(self, skeleton: Any) -> int:
        finder = getattr(skeleton, 'tkn_find', None)
        table = None
        if not callable(finder):
            flat = _flat_pairs(skeleton)
            table = {flat[i].lower(): flat[i + 1] for i in range(0, len(flat) - 1, 2)}
        for bone in self._bones:
            bone[1] = -1
            if table is not None:
                if bone[0].lower() not in table:
                    return RtmError.NO_SKELETON
                parent = table[bone[0].lower()]
            else:
                pair = finder(bone[0], 0)
                if not pair:
                    return RtmError.NO_SKELETON
                parent = _text(pair[1]) if isinstance(pair, (tuple, list)) else _text(pair)
            bone[1] = self._parent_index(parent)
        return 0

    def _match_p3d_file(self, path: str) -> int:
        getter = getattr(self._dll, 'dll_GetDeP3d', None)
        if not callable(getter):
            self._err('p3d skeletons need a BisDLL with a p3d engine\r\n')
            return RtmError.BAD_P3D
        p3d = getter()
        code = p3d.p3d_Open(path, 0, None)
        if code:
            self._err('%s\r\n' % p3d.ErrorString(code))
            return RtmError.BAD_P3D
        try:
            if p3d.p3d_IsMlod():
                return RtmError.P3D_UNBINARISED
            skeleton = p3d.p3d_GetSkeleton()
            if not skeleton:
                return RtmError.NO_SKELETON
            return self._match_p3d_skeleton(skeleton)
        finally:
            p3d.Close()

    def _match_cfg_file(self, path: str) -> int:
        try:
            with open(path, 'rb') as handle:
                raw = handle.read()
        except OSError:
            self._err('%s\r\n' % _GENERIC_ERRORS[3])
            return RtmError.BAD_MODEL_CFG
        if raw.startswith(b'\0raP'):
            self._err('rapified model.cfg: derap it first (or pass the bone pairs)\r\n')
            return RtmError.BAD_MODEL_CFG
        classes = _cfg_skeletons(raw.decode('utf-8', 'replace'))
        if classes is None:
            return RtmError.NO_SKELETON
        return self._match_cfg_classes(classes)

    def _match_skeleton(self, skeleton: Any) -> int:
        self._skeleton_matched = False
        if skeleton is None or (isinstance(skeleton, (str, bytes)) and not skeleton):
            return 0
        if isinstance(skeleton, (str, os.PathLike)):
            path = os.fspath(skeleton)
            self._out('matching skeleton from %s...\n' % path)
            ext = os.path.splitext(path)[1].lower()
            if ext == '.p3d':
                code = self._match_p3d_file(path)
            elif ext == '.cfg':
                code = self._match_cfg_file(path)
            else:
                self._out('skelfile is not a cfg or p3d\n')
                code = RtmError.RESIDUAL_BYTES
        else:
            # the bone -> parent pairs themselves
            self._out('matching skeleton from %s...\n' % '<pairs>')
            code = self._match_cfg_classes([('', _flat_pairs(skeleton))])
        if not code:
            self._skeleton_matched = True
        self._out('failed\n' if code else 'ok\n')
        return int(code)

    # ------------------------------------------------------------------ open

    def _load(self, data: Optional[bytes], skeleton: Any) -> int:
        self._reset()
        if data is None:
            return RtmError.INVALID_FILE
        r = _Reader(data)
        rtype = self._read_header(r)
        if rtype == -1:
            return RtmError.UNKNOWN_SIGNATURE
        self._vertex = struct.unpack('<3f', r.take(12))
        nframes = r.i32()
        code = self._read_bones(r, rtype, skeleton)
        if code:
            return code
        if rtype in (4, 5) and not self._read_props(r, binary=True):
            return RtmError.BAD_SOUND_INFO
        code = self._read_frames(r, rtype, nframes)
        if code:
            return code
        return RtmError.RESIDUAL_BYTES if r.remaining() else 0

    def rtm_Open(self, source: PathOrBytes, options: int = 0, callback: PrintCallback = None,
                 skeleton: Any = None, *, name: Optional[str] = None) -> int:
        """Loads an animation.

        ``source`` is a path, or the file content as bytes (``name`` is then
        the name used in messages).  ``options`` are generic io options (no
        rtm specific bits exist).  ``skeleton`` is the path of a ``model.cfg``
        or binarised ``.p3d`` used to recover the bone hierarchy of a
        binarised rtm (ignored for plain ones); it may also be the
        bone/parent pairs themselves (mapping, list of 2-tuples or flat list).

        Returns 0, or 3 (unreadable), 14 (not RTM_0101 / BMTR 3-5), 15 (frame
        count mismatch), 16 (bone counts differ), 18-21 (skeleton problems),
        22 (bad property block), 23 (bad frame array), 24 (frame bone name
        differs from the bone table), 7 (trailing bytes), 12 (truncated),
        11 (a message was printed).
        """
        self._callback = callback
        self._options = int(options)
        shown, data = self._source(source, name)
        self._name = shown
        return self._guard(shown, lambda: self._load(data, skeleton))

    def rtm_UnBinarised(self, source: PathOrBytes) -> int:
        """Looks at the file header only: 1 = plain ``RTM_0101``, 0 = binarised
        ``BMTR`` (v3..v5), -1 = unreadable / not an rtm.  Whatever was loaded
        before is dropped.
        """
        self._reset()
        try:
            _shown, data = self._source(source, None)
            rtype = -1 if data is None else self._read_header(_Reader(data))
        except Exception:  # anything unreadable counts as "not an rtm"
            rtype = -1
        self._reset()
        return -1 if rtype == -1 else int(rtype == 0)

    # ------------------------------------------------------------------ accessors

    def rtm_GetType(self) -> int:
        """0 = plain, 3/4/5 = BMTR version (see :class:`RtmType`)."""
        return self._type

    def rtm_TypeStr(self) -> str:
        """The type of the loaded animation as text."""
        return _TYPE_STRINGS.get(self._type, 'unknown binary')

    def rtm_GetVertex(self) -> tuple:
        """The movement vector of the whole animation (x, y, z)."""
        return tuple(self._vertex)

    def rtm_GetFrameCount(self) -> int:
        """The number of frames."""
        return len(self._times)

    def rtm_GetFrameTime(self, frame: int) -> float:
        """Phase (0..1) of the given frame."""
        return self._times[frame]

    def rtm_GetBoneCount(self) -> int:
        """The number of bones."""
        return len(self._bones)

    def rtm_GetBoneName(self, bone: int) -> str:
        """The name of a bone; ``-1`` gives the empty string."""
        if bone in (-1, 0xFFFFFFFF):
            return ''
        return self._bones[bone][0]

    def rtm_GetBoneParentName(self, bone: int) -> str:
        """The name of a bone's parent.

        Empty unless a skeleton was matched while opening a binarised rtm.
        """
        parent = self._bones[bone][1]
        return '' if parent == -1 else self._bones[parent][0]

    def _decoded_frame(self, frame: int) -> list:
        cached = self._cache.get(frame)
        if cached is not None:
            return cached
        raw = self._frames[frame]
        count = len(self._bones)
        local = [_unpack_bone(raw, index * _PACKED_BONE.size) for index in range(count)]
        world: list = [None] * count

        def resolve(index: int, depth: int = 0) -> tuple:
            if world[index] is None:
                parent = self._bones[index][1]
                matrix = local[index]
                if parent != -1 and parent != index and depth <= count:
                    matrix = _mul(matrix, resolve(parent, depth + 1))
                world[index] = matrix
            return world[index]

        for index in range(count):
            resolve(index)
        if len(self._cache) > 64:
            self._cache.clear()
        self._cache[frame] = world
        return world

    def rtm_GetTransform(self, frame: int, bone: int) -> tuple:
        """The transform of one bone in one frame.

        12 floats (3x3 rotation rows, then position).  Plain files give what is
        stored; binarised ones are unpacked and chained through the parents
        found by the skeleton match (without a skeleton every bone is treated
        as a root, i.e. the result is the parent-relative transform).
        """
        if self._type:
            return self._decoded_frame(frame)[bone]
        return self._frames[frame][bone]

    def rtm_decode_property_values(self) -> tuple:
        """The properties as text.

        Returns ``(count, text)``: one ``name = `value` @ time`` line per
        property (CRLF separated, at most 256), or ``"none\\r\\n"``.
        """
        lines = ['%s = `%s` @ %.3f\r\n' % (name, value, when)
                 for _ident, name, when, value in self._props[:256]]
        if not lines:
            return 0, 'none\r\n'
        return len(lines), ''.join(lines)

    # ------------------------------------------------------------------ editing

    def rtm_remove_bone(self, bone: int) -> int:
        """Drops a bone and its transforms from every frame; 1 on success, 0 when
        there is no such bone.  Children of the removed bone become roots.
        """
        if not 0 <= bone < len(self._bones):
            return 0
        del self._bones[bone]
        for entry in self._bones:
            if entry[1] == bone:
                entry[1] = -1
            elif entry[1] > bone:
                entry[1] -= 1
        size = _PACKED_BONE.size
        for index, frame in enumerate(self._frames):
            if self._type:
                self._frames[index] = frame[:bone * size] + frame[(bone + 1) * size:]
            else:
                del frame[bone]
        self._cache = {}
        return 1

    # ------------------------------------------------------------------ writing

    def _props_blob(self, binary: bool) -> bytes:
        out = [struct.pack('<ii', 0, len(self._props))]
        for ident, name, when, value in self._props:
            raw_name = name.encode('latin-1', 'replace')
            raw_value = value.encode('latin-1', 'replace')
            if binary:
                out.append(struct.pack('<I', ident) + raw_name + b'\0'
                           + _F32.pack(when) + raw_value + b'\0')
            else:
                raw_name, raw_value = raw_name[:255], raw_value[:255]
                out.append(_F32.pack(when) + bytes((len(raw_name),)) + raw_name
                           + bytes((len(raw_value),)) + raw_value)
        return b''.join(out)

    @staticmethod
    def _array_blob(raw: bytes, count: int, rtype: int) -> bytes:
        head = struct.pack('<i', count)
        if count == 0:
            return head
        if rtype == 5:
            # flag byte 0: the array is stored raw
            return head + b'\0' + raw
        if len(raw) >= 1024:
            return head + _lzo_stored(raw)
        return head + raw

    def _serialise(self, rtype: int) -> bytes:
        out = []
        if rtype:
            out.append(b'BMTR' + struct.pack('<i', rtype) + b'\x01')
        else:
            if self._props:
                out.append(b'RTM_MDAT' + self._props_blob(binary=False))
            out.append(b'RTM_0101')
        out.append(struct.pack('<3f', *self._vertex))
        out.append(struct.pack('<i', len(self._times)))
        nbones = len(self._bones)
        if rtype:
            out.append(struct.pack('<iii', self._bone_flag, nbones, nbones))
            out += [bone[0].encode('latin-1', 'replace') + b'\0' for bone in self._bones]
            if rtype in (4, 5):
                out.append(self._props_blob(binary=True))
            out.append(self._array_blob(struct.pack('<%df' % len(self._times), *self._times),
                                        len(self._times), rtype))
            out += [self._array_blob(frame, nbones, rtype) for frame in self._frames]
        else:
            out.append(struct.pack('<i', nbones))
            names = [bone[0].encode('latin-1', 'replace')[:32].ljust(32, b'\0')
                     for bone in self._bones]
            out += names
            for index, when in enumerate(self._times):
                out.append(_F32.pack(when))
                for bone in range(nbones):
                    out.append(names[bone])
                    out.append(_MATRIX.pack(*self.rtm_GetTransform(index, bone)))
        return b''.join(out)

    def _create(self, path: Any, rtype: int) -> int:
        if rtype == -1:
            rtype = self._type
        elif rtype:
            if not self._type:
                return RtmError.CANT_CREATE_BINARY
        elif self._type and not self._skeleton_matched:
            return RtmError.NO_SKELETON
        if rtype and rtype not in _BINARY_TYPES:
            return RtmError.CANT_CREATE_BINARY
        blob = self._serialise(rtype)
        target = os.fspath(path)
        if not os.path.splitext(target)[1]:
            target += '.rtm'
        try:
            with open(target, 'wb') as handle:
                handle.write(blob)
        except OSError:
            return RtmError.INVALID_FILE
        return 0

    def rtm_Create(self, path: Union[str, os.PathLike], rtype: int = -1) -> int:
        """Writes the loaded animation.  ``rtype``: -1 = same flavour as loaded,
        0 = plain ``RTM_0101`` (+ ``RTM_MDAT`` when there are properties),
        3/4/5 = BMTR of that version.

        Returns 0, or 17 (binary output asked for but the loaded rtm is
        plain: binarising is not supported), 18 (plain output from a binarised
        rtm that was opened without a matching skeleton), 3 (cannot create
        the file).
        """
        name = os.fspath(path)
        return self._guard(name, lambda: self._create(path, int(rtype)), exit_message=False)

    # ------------------------------------------------------------------ model.cfg check

    def rtm_validate_cfg(self, cfg: Any, path: PathOrBytes) -> bool:
        """Opens the rtm at ``path`` and checks that every one of its bones is
        listed (case insensitively) as a bone -- the even elements -- of the
        skeleton class' ``skeletonBones[]``.  Each missing bone gives the
        warning ``skeleton class '<class>' is missing rtm bone '<bone>'``
        (warning class 0x2000000).

        ``cfg`` stands for one class of ``CfgSkeletons`` (pboProject passes
        the last one of the addon's model.cfg): its name and its bones.
        Accepted:

        * a mapping with ``skeletonBones`` (and optionally ``name``),
        * ``(class name, bones)``, or just the bones,
        * an object with ``name`` / ``rpe_get_name()`` and ``skeletonBones`` /
          ``rpe_get_array(None)``,

        where bones is the flat ``[bone, parent, bone, parent, ...]`` list, a
        list of ``(bone, parent)`` tuples or a ``{bone: parent}`` mapping.

        Returns False when the rtm cannot be opened (its error text is
        printed) or when the warning is configured as an error; True
        otherwise, missing bones included.
        """
        class_name, flat = _cfg_class(cfg)
        code = self.rtm_Open(path, 0, None, None)
        if code:
            self._err('%s\n' % self.ErrorString(code))
            return False
        known = {flat[pos].lower() for pos in range(0, len(flat), 2)}
        try:
            for bone in self._bones:
                if bone[0].lower() not in known:
                    self._warn(RTM_WARNING_MISSING_BONE,
                               "skeleton class '%s' is missing rtm bone '%s'\n"
                               % (class_name, bone[0]))
        except _Abort:
            return False
        return True
