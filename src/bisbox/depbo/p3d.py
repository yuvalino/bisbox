"""DeP3d: MLOD/ODOL model reader.

The ``DeP3d`` engine reads

* MLOD models: ``MLOD`` containers holding ``P3DM`` (Arma) or ``SP3X`` (OFP)
  LODs, and the bare single-LOD OFP demo files (``SP3X`` / ``SP3D``);
* ODOL models, versions 40 and up (Arma 1/2/OA/3, VBS ``10043`` and the DayZ
  53/54/55/56 variants).  ODOL v7 (OFP) is recognised but not decoded.

DayZ 1.29 (ODOL 55) and 1.30 (ODOL 56) are the 1.26 format (54) with
``ModelInfo.avoid_grass_update`` added in 55 and ``ModelInfo.min_lod`` in 56.
The number 56 was used first by an early Arma 3 format, which is told apart
from the DayZ one while reading (see :meth:`DeP3d.p3d_IsDayz`).

Conventions used throughout:

* a "lod" handle is the :class:`MlodLod` /
  ``OdolLod`` object returned by :meth:`DeP3d.p3d_get_lod`;
* tables come back as Python lists, vectors as tuples, names as ``str``;
* methods return integer codes (see :meth:`DeP3d.ErrorString`).
"""
from __future__ import annotations

import enum
import os
import struct
import sys
import time
from typing import Callable, Iterator, List, Optional, Tuple, Union
from . import brand

from ._p3d_odol import (
    MAP_TYPE_NAMES,
    LodNamedSelection,
    LodProxy,
    MinMaxVectors,
    ModelInfo,
    OdolAnimBone,
    OdolLod,
    OdolModel,
    OdolReader,
    OdolWriter,
    OdolSkeleton,
    P3dError,
    P3dTextError,
    Reader,
    _remove_ext,
    unpack_normal,
)

__all__ = [
    'ModelInfo', 'LodNamedSelection', 'LodProxy', 'MlodTagg', 'MinMaxVectors', 'DeP3d',
    'P3DType', 'P3dOpenFlags', 'P3dFilenameFlags', 'P3dWarning', 'TaggType',
    'MlodFace', 'MlodLod',
]

Vec3 = Tuple[float, float, float]
PrintCallback = Callable[[str], bool]
PathLike = Union[str, "os.PathLike[str]"]

_FLT_MAX = 3.4028234663852886e38
_FLT_MIN = 1.1754943508222875e-38


# ---------------------------------------------------------------------------
# constants
# ---------------------------------------------------------------------------

class P3DType(enum.IntEnum):
    """Values of :meth:`DeP3d.p3d_GetType`.  ODOL files report their version
    number (40..75); only the special values are named here."""
    MLOD = 0            #: MLOD container, LOD flavour not (yet) known
    MLOD_SP3X = 1       #: MLOD holding OFP ``SP3X`` LODs
    MLOD_P3DM = 2       #: MLOD holding Arma ``P3DM`` LODs
    DEMO_SP3X = 3       #: bare OFP demo ``SP3X`` LOD (no MLOD header)
    DEMO_SP3D = 4       #: bare OFP demo ``SP3D`` LOD
    ODOL_OFP = 7        #: ODOL v7 (Operation Flashpoint)
    ODOL_VBS = 41       #: VBS ``10043`` is reported as 41
    ODOL_DAYZ = 53
    ODOL_DAYZ_126 = 54
    ODOL_DAYZ_129 = 55
    #: DayZ 1.30.  The number is shared with an early Arma 3 format;
    #: :meth:`DeP3d.p3d_IsDayz` tells which of the two a model is.
    ODOL_DAYZ_130 = 56


class P3dOpenFlags(enum.IntFlag):
    """``options`` of :meth:`DeP3d.p3d_Open` (they are the BisFileIO options)."""
    NONE = 0
    #: passed by the WRP code; not inspected by the model reader
    GENERIC = 1
    #: files whose name starts with ``a3`` or ``dz`` (optionally after one
    #: back-slash) are BI content: skip the residue / duplicated LOD /
    #: property sanity checks for them
    BIS_FOLDER_EXEMPT = 2


class P3dFilenameFlags(enum.IntFlag):
    """``flags`` of :meth:`DeP3d.p3d_GetAsciizFilenames`."""
    NEXT = 0
    RESTART = 1                 #: begin a new enumeration (latches the other bits)
    NO_PROXIES = 4              #: stop before the proxy models
    INCLUDE_PROCEDURAL = 8      #: also return ``#(argb,...)`` style names


class P3dWarning(enum.IntFlag):
    """warn_and_error_class bits raised by the model reader."""
    RESIDUE = 0x400             #: "V7 residue" / "V7 truncated file"
    DUPLICATE_LODS = 0x800      #: two physical LODs share a resolution
    NAMES = 0x1000              #: trailing spaces / control chars in names
    MAP_TYPE = 0x2000           #: unknown modelinfo.maptype


#: the defaults of ``warn_and_error_class.set_hard_defaults()``
_DEFAULT_WARNINGS = 0x23F3FF65
_DEFAULT_ERRORS = 0x100BE560


class TaggType(enum.IntEnum):
    """Result of :meth:`MlodTagg.GetTaggType`."""
    UNKNOWN = -1
    END_OF_FILE = 0
    PROPERTY = 1
    MATERIAL_INDEX = 2
    SHARP_EDGES = 3
    MASS = 4
    UVSET = 5
    LOCK = 6
    SELECTED = 7
    HIDE = 8
    ANIMATION = 9
    NAMED_SELECTION = 10


_TAGG_NAMES = (
    ("#property#", 1), ("#sharpedges#", 3), ("#mass#", 4), ("#uvset#", 5), ("#endoffile#", 0),
    ("#selected#", 7), ("#hide#", 8), ("#animation#", 9), ("#lock#", 6), ("#materialindex#", 2),
)

_ERROR_STRINGS = {
    0: "No Error(s)",
    1: "Generic Error",
    2: "Out of memory",
    3: "invalid/faulty file",
    4: "debug trap (you shouldn't see this)",
    5: "Internally generated throw. See stderr for msg",
    6: "cannot write to file",
    7: "residual bytes in file",
    8: "the dll recieved an unknown exception trap",
    9: "User cancelled",
    10: "Warnings are errors",
    11: "Error(s) detected",
    12: "premature EOF",
    13: "P3D: compression error",
    14: "undecodable for origami",
    15: "cannot be converted to origami. There is no geolod",
    16: "odol cannot rea materials",
    17: "mlod taggs expected, not found",
    18: "mlod demo ss3d undecodable",
    19: "P3D: str exceeds 32",
    20: "P3D: wrong hdr type specified",
    21: "P3D: unknown tagg",
    22: "P3D: mass tagg not in correct lod",
    23: "P3D: mass tagg missing",
    24: "P3D: mass entered twice in same lod",
    25: "P3D: normals count mismatch",
    26: "P3D: Sharp edges repeated in same lod",
    27: "P3D: bad frame count",
    28: "P3D: P3DERR_VERTEX_MISCOUNT",
    29: "P3D: Proxyname mismatch",
    30: "P3D: edges miscount",
    31: "bad header",
    32: "P3D: excess bytes in V7modelinfo",
    33: "P3D: truncated bytes in V7modelinfo",
    34: "no lod found",
    35: "trailing spaces in named selection(s) and/or properties",
    36: "too many stage texgens max=8",
    37: "mlod cannot write header",
    38: "mlod cannot write lods",
    39: "duplicated lod",
    40: "no lod to delete",
    41: "geolod's mass weights are all zero",
    42: "undecodable materials",
    43: "encrypted p3d",
    100: "P3D: unknown odol format",
    101: "no change(s)",
}

#: resolution -> name, in table order
_LOD_TYPE_TABLE = (
    (1000.0, "ViewGunner"), (1100.0, "ViewPilot"), (1200.0, "ViewCargo"),
    (1201.0, "ViewCargo1"), (1202.0, "ViewCargo2"),
    (1.0e13, "Geometry"), (2.0e13, "Bouyancy"), (3.0e13, "Physx(old)"),
    (4.0e13, "Geometry Phys"), (1.0e15, "Memory"), (2.0e15, "LandContact"),
    (3.0e15, "Roadway"), (4.0e15, "Paths"), (5.0e15, "Hitpoints"),
    (6.0e15, "ViewGeometry"), (7.0e15, "FireGeometry"), (8.0e15, "ViewCargoGeometry"),
    (9.0e15, "ViewCargoFireGeometry (obsolete)"), (1.0e16, "ViewCommander (obsolete)"),
    (1.1e16, "ViewCommanderGeometry (obsolete)"),
    (1.2e16, "ViewCommanderFire Geometry (obsolete)"), (1.3e16, "ViewPilotGeometry"),
    (1.4e16, "ViewPilotFireGeometry (obsolete)"), (1.5e16, "ViewGunnerGeometry"),
    (1.6e16, "ViewGunnerFireGeometry (obsolete)"), (1.7e16, "Sub Parts (obsolete)"),
    (1.8e16, "ShadowVolumeViewCargo"), (1.9e16, "ShadowVolumeViewPilot"),
    (2.0e16, "ShadowVolumeViewGunner"), (2.1e16, "Wreck"),
)

#: geometry ``class=`` values that need a land class (CfgVehicles entry)
_LAND_CLASSES = ("house", "tower", "streetlamp", "housesimulated", "church", "vehicle")

_F32 = struct.Struct("<f")


def _f32(value: float) -> float:
    """Round a Python float to single precision (resolutions are compared that way)."""
    try:
        return _F32.unpack(_F32.pack(value))[0]
    except (OverflowError, struct.error):
        return float(value)


_GEOMETRY = _f32(1.0e13)
_LOD_TYPES = tuple((_f32(res), name) for res, name in _LOD_TYPE_TABLE)


def _float_to_str(value: float, bare_integers: bool = False) -> str:
    """The shortest ``%g`` text that round-trips the (single precision) float."""
    value = _f32(value)
    if value != value:
        raise P3dTextError("NAN detected in floating point value\n")
    if value in (float("inf"), float("-inf")):
        raise P3dTextError("Infinity detected in floating point number")
    text = "%.6g" % value
    for precision in range(6, 22):
        text = "%.*g" % (precision, value)
        if _f32(float(text)) == value:
            break
    if "e" not in text:
        if "." in text:
            while text.endswith("0") and not text.endswith(".0"):
                text = text[:-1]
        elif not bare_integers:
            text += ".0"
    return text


def _cstr(raw: bytes) -> str:
    return raw.split(b"\0", 1)[0].decode("latin-1")


def _add_ext(path: str, ext: str) -> str:
    """Append ``.ext`` unless the name already ends with it."""
    cut = max(path.rfind("\\"), path.rfind("/"))
    dot = path.rfind(".")
    current = path[dot + 1:] if dot > cut else ""
    if current.lower() == ext.lower():
        return path
    return path + "." + ext


def _replace_ext(path: str, ext: str) -> str:
    if path.endswith(("\\", "/")):
        return path
    return _remove_ext(path) + "." + ext


def _is_real_path(name: str) -> bool:
    """True for names with a folder part that is not a ``\\temp\\`` scratch path."""
    return bool(name) and "\\" in name and "\\temp\\" not in name.lower()


# ---------------------------------------------------------------------------
# IO state
# ---------------------------------------------------------------------------

class _P3dIO:
    """What :meth:`DeP3d.GetIO` returns: the engine's file/console state.

    It has the handful of ``BisFileIO`` members the model reader relies on,
    under the same method names, without depending on ``BisFileIO`` itself.
    """

    def __init__(self, dll=None):
        self._dll = dll
        self._options = 0
        self._callback: Optional[PrintCallback] = None
        self._err_callback: Optional[PrintCallback] = None
        self._common_errors = 0
        self._opened = ""
        self._filedate: Optional[float] = None
        self._data: Optional[bytes] = None

    # -- the BisFileIO members
    def io_GetDllParent(self):
        return self._dll

    def io_SetStdioCallBack(self, callback: Optional[PrintCallback]) -> None:
        """Install the print callback; it also receives errors (None: stderr)."""
        self._callback = callback
        self._err_callback = callback

    def io_set_options(self, options: int) -> int:
        self._options = int(options)
        return self._options

    def io_get_options(self, mask: int = -1) -> int:
        return self._options & mask

    def io_GetOpenedFileName(self, what: int = 0) -> str:
        """The opened file name; a non-zero ``what`` asks for name + extension only."""
        if what:
            name = self._opened
            return name[max(name.rfind("\\"), name.rfind("/")) + 1:]
        return self._opened

    def io_bis_folder(self, mask: int) -> bool:
        if not self._options & mask:
            return False
        name = self._opened
        if name[:1] == "\\":
            name = name[1:]
        return name[:2].lower() in ("a3", "dz")

    def io_add_common_error(self, count: int) -> None:
        self._common_errors = self._common_errors + count if count else 0

    def io_has_common_error(self) -> int:
        return self._common_errors

    @staticmethod
    def _crlf(text: str) -> str:
        # callbacks always get CR LF line ends, stderr bare LF
        return text.replace("\r\n", "\n").replace("\n", "\r\n")

    def io_callback(self, text: str) -> None:
        if self._callback is not None:
            self._callback(self._crlf(text))

    def io_callbackerr(self, text: str) -> None:
        if self._err_callback is not None:
            self._err_callback(self._crlf(text))
        else:
            sys.stderr.write(text.replace("\r", ""))

    def _masks(self) -> Tuple[int, int]:
        """(warnings | errors, errors) from the owning BisDLL, or the hard defaults."""
        try:
            wae = self._dll.dll_get_warnings_and_errors()
            return (int(wae.get_warnings_errors_or_both(3)), int(wae.get_warnings_errors_or_both(2)))
        except Exception:
            return (_DEFAULT_WARNINGS | _DEFAULT_ERRORS, _DEFAULT_ERRORS)

    def io_show_warning_or_error(self, mask: int, text: str) -> None:
        """Report ``text`` when ``mask`` is enabled as a warning or error and
        abort the open (code 11) when it is configured as an error."""
        both, errors = self._masks()
        if both & mask:
            self.io_callbackerr("\n***warning***%s:%s\n" % (self._opened, text))
            if errors & mask:
                raise P3dError(11, "this warning is set as an error\n")

    def io_write_file(self, name: str, text: str, bom: int = 0) -> int:
        """Write a text file (UTF-8, with a BOM when ``bom`` and not plain ASCII)."""
        from .strings import FileStringW
        return int(bool(FileStringW().fs_write_file(text, bom, name)))

    def io_Close(self) -> None:
        self._data = None


# ---------------------------------------------------------------------------
# MLOD data model
# ---------------------------------------------------------------------------

class MlodTagg:
    """One ``TAGG`` chunk of an MLOD LOD.

    ``name`` is the tagg name (``#Mass#``, ``#Property#`` ... or the name of a
    named selection) and ``data`` its payload without the length prefix.
    """

    __slots__ = ("name", "data", "count_is_points")

    def __init__(self, name: str = "", data: bytes = b"", count_is_points: bool = False):
        self.name = name
        self.data = data
        #: a malformed ``#Mass#`` tagg whose length field holds the point
        #: count instead of the byte count
        self.count_is_points = count_is_points

    def GetTaggType(self) -> int:
        """Classify the tagg by name (see :class:`TaggType`): the ``#...#``
        system names are matched case-insensitively, any other name starting
        with ``#`` is unknown (-1), everything else a named selection (10).
"""
        low = self.name.lower()
        for name, kind in _TAGG_NAMES:
            if low == name:
                return kind
        return -1 if self.name[:1] == "#" else 10

    # -- decoded views (helpers)
    def property(self) -> Tuple[str, str]:
        """``(name, value)`` of a ``#Property#`` tagg."""
        return _cstr(self.data[:64]), _cstr(self.data[64:128])

    def floats(self) -> List[float]:
        """The payload as floats (``#Mass#``)."""
        n = len(self.data) // 4
        return list(struct.unpack_from("<%df" % n, self.data)) if n else []

    def selection_weights(self, n_points: int) -> Tuple[bytes, bytes]:
        """``(point weights, face weights)`` of a named selection tagg."""
        return self.data[:n_points], self.data[n_points:]

    def __repr__(self):
        return "MlodTagg(%r, %d bytes)" % (self.name, len(self.data))


class MlodFace:
    """One MLOD face.

    ``vertices`` holds ``(point index, normal index, u, v)`` per corner
    (always four entries as stored in the file; only the first ``n`` count).
    """

    __slots__ = ("n", "vertices", "flags", "texture", "material")

    def __init__(self, n: int = 3, vertices=(), flags: int = 0, texture: str = "", material: str = ""):
        self.n = n
        self.vertices = list(vertices)
        self.flags = flags
        self.texture = texture
        self.material = material

    def __repr__(self):
        return "MlodFace(n=%d, texture=%r, material=%r)" % (self.n, self.texture, self.material)


class MlodLod:
    """One unbinarised LOD."""

    def __init__(self):
        self.type: int = 2                      #: 1 = SP3X, 2 = P3DM, 4 = SP3D
        self.flags: int = 0                     #: header flag bits
        self.points: List[Tuple[float, float, float, int]] = []   #: (x, y, z, flags)
        self.normals: List[Vec3] = []
        self.faces: List[MlodFace] = []
        self.n_triangles: int = 0
        self.n_quads: int = 0
        self.taggs: List[MlodTagg] = []         #: in file order, ``#EndOfFile#`` included
        self.resolution: float = 1.0
        self.ss3d: Optional[bytes] = None       #: OFP demo ``SS3D`` block
        self.ss3d_tags: Optional[bytes] = None  #: whatever follows the SS3D block

    # -- helpers
    @property
    def properties(self) -> List[Tuple[str, str]]:
        return [t.property() for t in self.taggs if t.GetTaggType() == 1]

    @property
    def named_selections(self) -> List[MlodTagg]:
        return [t for t in self.taggs if t.GetTaggType() == 10]

    def find_tagg(self, kind: int) -> Optional[MlodTagg]:
        for t in self.taggs:
            if t.GetTaggType() == kind:
                return t
        return None

    def __repr__(self):
        return "MlodLod(res=%s, points=%d, faces=%d, taggs=%d)" % (
            _float_to_str(self.resolution), len(self.points), len(self.faces), len(self.taggs))


class _Mlods:
    """The container of MLOD LODs plus the values derived from the geometry LOD."""

    def __init__(self):
        self.lods: List[MlodLod] = []
        self.default_path = ""
        self.bounds = MinMaxVectors()
        self.cog: Vec3 = (0.0, 0.0, 0.0)
        self.total_mass = 0.0
        self.offset: Vec3 = (0.0, 0.0, 0.0)
        #: mass weighted centre of the geometry LOD (before it is rebased)
        self.mass_centre: Vec3 = (0.0, 0.0, 0.0)


_FACE_P3DM = struct.Struct("<I" + "IIff" * 4 + "I")     # 72 bytes
_FACE_SP3X = struct.Struct("<I" + "IIff" * 4)           # 68 bytes


class _MlodReader:
    def __init__(self, r: Reader, io: _P3dIO):
        self.r = r
        self.io = io

    # -- container
    def read(self, n_lods: int, mlods: _Mlods) -> int:
        r = self.r
        geo: Optional[MlodLod] = None
        for _ in range(n_lods):
            lod = MlodLod()
            mlods.lods.append(lod)
            rc = self._lod(lod, len(mlods.lods) - 1)
            if rc:
                return rc
            if lod.resolution == _GEOMETRY:
                geo = lod
        if geo is not None:
            self._derive(mlods, geo)
        if r.eof():
            return 0
        mlods.default_path = _cstr(r.bytes(min(32, r.remaining())))
        return 0 if r.eof() else 7

    @staticmethod
    def _derive(mlods: _Mlods, geo: MlodLod) -> None:
        mass = geo.find_tagg(4)
        if mass is None:
            return
        n = len(geo.points)
        weights = list(struct.unpack_from("<%df" % n, mass.data.ljust(4 * n, b"\0")))
        total = 0.0
        for w in weights:
            total = _f32(total + w)
        mlods.total_mass = total
        cx = cy = cz = 0.0
        for w, p in zip(weights, geo.points):
            k = w / total if total else float("nan")
            cx += k * p[0]
            cy += k * p[1]
            cz += k * p[2]
        mlods.mass_centre = (cx, cy, cz)
        # the box starts at (FLT_MAX .. FLT_MIN): a maximum never drops below ~0
        lo = [_FLT_MAX] * 3
        hi = [_FLT_MIN] * 3
        for p in geo.points:
            for i in range(3):
                if p[i] > hi[i]:
                    hi[i] = p[i]
                if lo[i] > p[i]:
                    lo[i] = p[i]
        mlods.bounds = MinMaxVectors(tuple(lo), tuple(hi))
        # the centre of gravity and the offset are then rebased onto the box
        # maximum, which leaves both at the origin
        mlods.cog = (0.0, 0.0, 0.0)
        mlods.offset = (0.0, 0.0, 0.0)

    # -- one LOD
    def _header(self, lod: MlodLod) -> bool:
        r = self.r
        mime = r.mime().upper()
        if mime == "SP3D":
            lod.type = 4
            return True
        if r.u32() != 28:
            return False
        version = r.u32()
        if mime == "SP3X" and version == 153:
            lod.type = 1
            return True
        if mime == "P3DM" and version == 256:
            lod.type = 2
            return True
        return False

    def _lod(self, lod: MlodLod, index: int) -> int:
        r = self.r
        if not self._header(lod):
            return 20
        n_points = r.u32()
        n_normals = r.u32()
        n_faces = r.u32()
        if lod.type != 4:
            lod.flags = r.u32()
            raw = r.bytes(16 * n_points)
            lod.points = [t for t in struct.iter_unpack("<3fI", raw)]
        else:
            raw = r.bytes(12 * n_points)
            lod.points = [t + (0,) for t in struct.iter_unpack("<3f", raw)]
        raw = r.bytes(12 * n_normals)
        lod.normals = [t for t in struct.iter_unpack("<3f", raw)]
        self._faces(lod, n_faces)
        lod.resolution = 1.0
        if r.eof():
            return 0
        mime = r.mime().upper()
        if mime == "SS3D":
            start = r.pos
            if r.remaining() < 16:
                return 18
            a, b, c, d = struct.unpack_from("<4I", r.data, start)
            if d & 3:
                return 18
            total = a + b + c + d + 16
            if r.remaining() < total:
                return 18
            if n_points != a or n_normals != c or n_faces != b:
                return 18
            lod.ss3d = r.bytes(total)
            if not r.eof():
                lod.ss3d_tags = r.data[r.pos:]
            return 0
        if mime != "TAGG":
            return 17
        rc = self._taggs(lod, index)
        if rc > 0:
            return rc
        has_mass = rc == -1
        lod.resolution = r.f32()
        if lod.resolution == _GEOMETRY and not has_mass:
            raise P3dError(23, "Geolod has no mass masstagg\r\n")
        return 0

    def _faces(self, lod: MlodLod, n_faces: int) -> None:
        r = self.r
        data = r.data
        pos = r.pos
        faces = lod.faces
        kind = lod.type
        find = data.find
        try:
            for _ in range(n_faces):
                texture = material = ""
                if kind != 2:
                    texture = _cstr(data[pos:pos + 32])
                    pos += 32
                    f = _FACE_SP3X.unpack_from(data, pos)
                    pos += 68
                    flags = 0
                    if kind == 1:
                        flags = struct.unpack_from("<I", data, pos)[0]
                        pos += 4
                else:
                    f = _FACE_P3DM.unpack_from(data, pos)
                    pos += 72
                    flags = f[17]
                if kind != 1:
                    end = find(b"\0", pos)
                    end2 = find(b"\0", end + 1) if end >= 0 else -1
                    if end2 < 0:
                        raise IndexError
                    texture = data[pos:end].decode("latin-1")
                    material = data[end + 1:end2].decode("latin-1")
                    pos = end2 + 1
                n = f[0]
                if n == 3:
                    lod.n_triangles += 1
                elif n == 4:
                    lod.n_quads += 1
                else:
                    r.pos = min(pos, r.size)
                    raise P3dError(1, "\nbad facetype is %d. Needs to be either a 3(triangle), "
                                      "or 4(square)\n" % n)
                faces.append(MlodFace(n, (f[1:5], f[5:9], f[9:13], f[13:17]), flags, texture, material))
        except (struct.error, IndexError):
            raise P3dError(12) from None
        if pos > r.size:
            raise P3dError(12)
        r.pos = pos

    def _taggs(self, lod: MlodLod, index: int) -> int:
        """Returns -1 when a mass tagg was seen, 0 when not, else an error code."""
        r, io = self.r, self.io
        sharp = mass = False
        n_points = len(lod.points)
        while True:
            if lod.type == 2:
                if r.u8() != 1:
                    return 21
                name = r.asciiz()
            else:
                name = r.fixed_str(64)
            size = r.u32()
            data = r.bytes(size)
            tagg = MlodTagg(name, data)
            lod.taggs.append(tagg)
            kind = tagg.GetTaggType()

            def bad(text: str, *args) -> P3dError:
                return P3dError(3, text % ((name, size) + args))

            if kind == 0:
                if size:
                    raise bad("%s tagg has bad count (%d). it should be zero\r\n")
                return -1 if mass else 0
            if kind == 1:
                if size != 128:
                    raise bad("%s tagg has bad count (%d).  It should be 128\r\n")
                key, value = tagg.property()
                if key.endswith(" ") or value.endswith(" "):
                    io.io_add_common_error(1)
                    io.io_show_warning_or_error(
                        4096, "physical lod %d: tagg property '%s' = '%s' contains trailing "
                              "space(s)\nUse deP3d +fx to fix it" % (index, key, value))
                    # ... and both strings are trimmed in place
                    tagg.data = (key.strip(" ").encode("latin-1").ljust(64, b"\0")
                                 + value.strip(" ").encode("latin-1").ljust(64, b"\0"))
            elif kind == 2:
                if size & 0xF:
                    raise bad("%s tagg has bad count(%d).  It is not a multiple of %d\r\n", 16)
            elif kind == 3:
                if size & 7:
                    raise bad("%s tagg has bad count (%d). is not a multiple of 8 bytes\r\n")
                if sharp:
                    return 26
                sharp = True
            elif kind == 4:
                if size & 3:
                    raise bad("%s tagg has bad count (%d). is not a multiple of 4 bytes\r\n")
                if size >> 2 != n_points:
                    if size != n_points:
                        raise bad("%s tagg has bad count (%d). is not same as nPoints(%d)\r\n", n_points)
                    # the length field holds the point count: three more words per point follow
                    tagg.count_is_points = True
                    tagg.data = data + r.bytes(3 * size)
                if mass:
                    return 24
                mass = True
            elif kind == 5:
                if size & 3 or size < 4:
                    raise bad("%s tagg has bad count (%d). is not a multiple of 4 bytes\r\n")
                words = (size >> 2) - 1
                if words & 1:
                    raise P3dError(3, "%s tagg has bad count (%d). It has an even number of "
                                      "triangles\n" % (name, size >> 2))
                if words and words >> 1 != 3 * lod.n_triangles + 4 * lod.n_quads:
                    raise P3dError(3, "%s tagg has bad count (%d). nTriangles are %d and nQuads "
                                      "are %d\r\n" % (name, words >> 1, lod.n_triangles, lod.n_quads))
            elif kind in (6, 7, 8):
                if size != n_points + len(lod.faces):
                    raise bad("%s tagg has bad count(%d).  It is not the sum of nPoints(%d) + "
                              "nFaces(%d)\r\n", n_points, len(lod.faces))
            elif kind == 9:
                if size & 3 or size < 4:
                    raise bad("%s tagg has bad count (%d). is not a multiple of 4 bytes\r\n")
                body = size - 4
                if body % 12:
                    raise P3dError(3, "%s tagg has bad count (%d). is not a multiple of %d "
                                      "bytes\r\n" % (name, body, 12))
                if body // 12 != n_points:
                    raise P3dError(3, "%s tagg has bad count (%d). it should be same as "
                                      "nPoints(%d)\r\n" % (name, body // 12, n_points))
            else:
                if kind != 10:
                    raise P3dError(4, "unknown tagg name %s\r\n" % name)
                if name.endswith(" "):
                    io.io_add_common_error(1)
                    io.io_show_warning_or_error(
                        4096, "physical lod %d: named selection '%s' contains trailing space(s)\n"
                              "Use deP3d +fx to fix it\n" % (index, name))
                    tagg.name = name.strip(" ")


def _write_mlod_lod(out: bytearray, lod: MlodLod, target: int) -> int:
    kind = target or lod.type
    if kind not in (1, 2):
        return 20
    out += b"SP3X" if kind == 1 else b"P3DM"
    out += struct.pack("<2I", 28, 153 if kind == 1 else 256)
    out += struct.pack("<4I", len(lod.points), len(lod.normals), len(lod.faces), lod.flags)
    for p in lod.points:
        out += struct.pack("<3fI", *p)
    for n in lod.normals:
        out += struct.pack("<3f", *n)
    for f in lod.faces:
        corners = [c for v in (list(f.vertices) + [(0, 0, 0.0, 0.0)] * 4)[:4] for c in v]
        if kind == 1:
            # 32 raw bytes: no terminator when the name fills the field
            out += f.texture.encode("latin-1")[:32].ljust(32, b"\0")
            out += _FACE_SP3X.pack(f.n, *corners)
            out += struct.pack("<I", f.flags)
        else:
            out += _FACE_P3DM.pack(f.n, *corners, f.flags)
            out += f.texture.encode("latin-1") + b"\0" + f.material.encode("latin-1") + b"\0"
    out += b"TAGG"

    def put_name(name: str) -> bool:
        raw = name.encode("latin-1")
        if kind == 2:
            out.extend(b"\x01" + raw + b"\0")
            return True
        if len(raw) > 64:
            return False
        out.extend(raw.ljust(64, b"\0"))
        return True

    def put_blank_uvset() -> None:
        put_name("#UVSET#")
        out.extend(struct.pack("<2I", 32 * lod.n_quads + 24 * lod.n_triangles + 4, 0))
        for f in lod.faces:
            out.extend(bytes(32 if f.n == 4 else 24))

    if not lod.taggs:
        if kind == 2:
            put_blank_uvset()
        put_name("#EndOfFile#")
        out += struct.pack("<I", 0)
    else:
        if kind == 2 and lod.type != 2:
            put_blank_uvset()
        for t in lod.taggs:
            if not put_name(t.name):
                return 19
            size = len(t.data) // 4 if t.count_is_points else len(t.data)
            out += struct.pack("<I", size)
            out += t.data
    out += struct.pack("<f", lod.resolution)
    return 0


_DLL_VERSION = "10.21"

_ANIM_TYPES = ("rotation", "rotationX", "rotationY", "rotationZ", "translation", "translationX",
               "translationY", "translationZ", "direct", "hide")


def _token_sort(names: List[str]) -> List[str]:
    """The names in case-insensitive order."""
    return sorted(names, key=str.lower)


def _rad(value: float) -> str:
    return "%s;//rad %s" % (_float_to_str(value),
                            _float_to_str(_f32(value) * 180.0 / 3.141592653589793))


def _anim_class_text(anim, selection: str) -> str:
    """One class of the model.cfg ``Animations`` block."""
    t = "\t\t\t\t"
    out = ["\t\t\tclass %s\r\n\t\t\t{\r\n" % anim.name]
    if 0 <= anim.type < len(_ANIM_TYPES):
        out.append('%stype="%s";\r\n' % (t, _ANIM_TYPES[anim.type]))
    else:
        out.append("%stype=%d;\r\n//unknown" % (t, anim.type))
    out.append('%ssource="%s";\r\n' % (t, anim.source))
    if selection:
        out.append('%sselection="%s";\r\n' % (t, selection))
        if anim.type < 8:
            out.append('%saxis="%s_axis";//*probably*\r\n' % (t, selection))
    if anim.source_address == 0:
        out.append("//%ssourceAddress = clamp;// (default)\r\n" % t)
    elif anim.source_address == 1:
        out.append("%ssourceAddress = loop;\r\n" % t)
    elif anim.source_address == 2:
        out.append("%ssourceAddress = mirror;\r\n" % t)
    else:
        out.append("%ssourceAddress = %d;//unknown\r\n" % (t, anim.source_address))
    out.append("%sminValue = %s\r\n" % (t, _rad(anim.min_value)))
    out.append("%smaxValue = %s\r\n" % (t, _rad(anim.max_value)))
    if anim.max_value != anim.max_phase or anim.min_value != anim.min_phase:
        out.append("//%sminPhase = %s\r\n" % (t, _rad(anim.min_phase)))
        out.append("//%smaxPhase = %s\r\n" % (t, _rad(anim.max_phase)))
    params = anim.params
    floats = struct.unpack_from("<%df" % (len(params) // 4), params)
    if anim.type in (4, 5, 6, 7):
        out.append("%soffset0 = %s;\r\n" % (t, _float_to_str(floats[0])))
        out.append("%soffset1 = %s;\r\n" % (t, _float_to_str(floats[1])))
    elif anim.type == 8:
        if not anim.wide:
            def vec(v):
                return ",".join(_float_to_str(x) for x in v)
            out.append("/*'Office use only\t\t\tAxisPos[] = {%s};\r\n" % vec(floats[0:3]))
            out.append("%sAxisDir[] = {%s};\r\n" % (t, vec(floats[3:6])))
            out.append("%sangle = %s;\r\n" % (t, _float_to_str(floats[6])))
            out.append("%saxisOffset = %s;*/\r\n" % (t, _float_to_str(floats[7])))
    elif anim.type == 9:
        out.append("%shideValue = %s;\r\n" % (t, _float_to_str(floats[0])))
        if anim.wide:
            text = _float_to_str(floats[1])
            if floats[1] == -1.0:
                out.append("//%sunHideValue = %s;//(default)\r\n" % (t, text))
            else:
                out.append("%sunHideValue = %s;\r\n" % (t, text))
    else:
        out.append("%sangle0 = %s;\r\n" % (t, _rad(floats[0])))
        out.append("%sangle1 = %s;\r\n" % (t, _rad(floats[1])))
    if anim.wide:
        out.append("%sanimPeriod = %s;\r\n" % (t, _float_to_str(anim.anim_period)))
        out.append("%sinitPhase = %s;\r\n" % (t, _float_to_str(anim.init_phase)))
    elif anim.name.lower() == "user":
        out.append("%sanimPeriod = %d;//Unknown\r\n" % (t, 0))
    if anim.type != 9:
        if anim.type == 8:
            out.append("%smemory = 0;//(default assumed)\r\n" % t)
        else:
            out.append("//%smemory = true;//(default assumed)\r\n" % t)
    out.append("\t\t\t};\r\n")
    return "".join(out)


_MATERIAL_KINDS = {10: "Arma2/VBS2", 11: "Arma3/VBS2", 13: "Dayz", 15: "DayzSA-A", 16: "DayzSA-B",
                   18: "Dayz1.26a", 19: "Dayz1.26b", 20: "Dayz1.26c"}

_PIXEL_SHADERS = {
    0: "Normal", 1: "NormalDXTA", 2: "NormalMap", 3: "NormalMapThrough",
    4: "NormalMapSpecularDIMap", 5: "NormalMapDiffuse", 6: "Detail", 8: "Water",
    9: "WaterSimple", 10: "White", 12: "AlphaShadow", 13: "AlphaNoShadow", 15: "DetailMacroAS",
    16: "NormalMapMacroAS", 17: "NormalMapDiffuseMacroAS", 18: "NormalMapSpecularMap",
    19: "NormalMapDetailSpecularMap", 20: "NormalMapMacroASSpecularMap",
    21: "NormalMapDetailMacroASSpecularMap", 22: "NormalMapSpecularDIMap",
    23: "NormalMapDetailSpecularDIMap", 24: "NormalMapMacroASSpecularDIMap",
    25: "NormalMapDetailMacroASSpecularDIMap", 56: "Glass", 58: "NormalMapSpecularThrough",
    59: "Grass", 60: "NormalMapThroughSimple", 98: "Sprite", 102: "Super", 103: "Multi",
    107: "Tree", 110: "Skin", 111: "CalmWater", 114: "TreeAdv", 116: "TreeAdvTrunk",
    127: "unknown toh type", 129: "unknwon dayz type", 131: "SuperExt", 132: "SuperHair",
    135: "Refract", 136: "SpriteRefract", 138: "SuperAToC", 148: "TreeAdvTrans",
    150: "Collimator",
}

_VERTEX_SHADERS = {
    0: "Basic", 1: "NormalMap", 2: "NormalMapDiffuse", 3: "Grass", 6: "dayzv1.26", 7: "Water",
    8: "WaterSimple", 9: "Sprite", 11: "NormalMapThrough", 14: "BasicAS", 15: "NormalMapAS",
    17: "Glass", 18: "NormalMapSpecularThrough", 19: "NormalMapThroughNoFade",
    20: "NormalMapSpecularThroughNoFade", 23: "Super", 24: "Multi", 25: "Tree",
    26: "TreeNoFade", 29: "Skin", 30: "CalmWater", 31: "TreeAdv", 32: "TreeAdvTrunk",
    35: "Day2.16 something", 38: "SpriteOnSurface", 39: "TreeAdvModNormals", 42: "BasicFade",
    44: "TreeAdvNoFade", 102: "unlikely dayz1.26",
}

_RENDER_FLAGS = ((0x1, "AlwaysInShadow"), (0x2, "NoZWrite"), (0x10, "NoColorWrite"),
                 (0x20, "NoAlphaWrite"), (0x40, "AddBlend"), (0x80, "AlphaTest32"),
                 (0x100, "AlphaTest64"), (0x200, "AlphaTest128"), (0x400, "Road"),
                 (0x800, "NoTIWrite"), (0x1000, "NoReceiveShadow"), (0x2000, "NoLodBlend"))

_UV_SOURCES = ("None", "Tex", "TexWaterAnim", "Pos", "Norm", "Tex1", "WorldPos", "WorldNorm",
               "TexShoreAnim")

_IDENTITY_TRANSFORM = struct.pack("<12f", 1, 0, 0, 0, 1, 0, 0, 0, 1, 0, 0, 0)


def _material_text(mat) -> str:
    """The body of one extracted rvmat class."""
    def colour(label: str, values) -> str:
        return "%s[]= \t{%g,%g,%g,%g};\r\n" % ((label,) + tuple(values))

    out = ["//Type: %u (%s)\r\n" % (mat.type, _MATERIAL_KINDS.get(mat.type, "Arma1")),
           "//Arma1 flag= %d;\r\n" % mat.n_render_flags]
    if mat.main_light == 1:
        out.append("mainLight=1;//Sun;\r\n")
    elif mat.main_light:
        out.append("mainLight=%d;//(Unknown)\r\n" % mat.main_light)
    fog = mat.fog_mode
    if fog:
        known = {1: "ul_FogMode=l;//Fog\r\n", 2: "ul_FogMode=2;//Alpha;\r\n",
                 3: "ul_FogMode=4;//FogAlpha;\r\n", 4: "ul_FogMode=4;//FogSky;\r\n"}
        out.append(known.get(fog) or "ul_FogMode=%d;//(Unknown)\r\n" % fog)
    if mat.surface_file:
        out.append("surfaceInfo = %s;\r\n" % mat.surface_file)
    out.append(colour("Ambient", mat.ambient))
    out.append(colour("Diffuse", mat.diffuse))
    out.append(colour("Emmisive", mat.emissive))
    out.append(colour("ForcedDiffuse", mat.forced_diffuse))
    out.append(colour("Specular", mat.specular))
    out.append(colour("//Specular2", mat.specular2))
    zero4 = (0.0, 0.0, 0.0, 0.0)
    dayz = mat.dayz
    if mat.type >= 13:
        out.append(colour("//dz1 dz_Specular1", dayz.get("specular_a", zero4)))
        out.append(colour("//dz2 dz_Specular2", dayz.get("specular_b", zero4)))
        if mat.type == 15:
            out.append("//dz_SpecularPower=%g;\r\n" % dayz.get("specular_power_a", 0.0))
            out.append("//dz_SpecularPower1=%g;\r\n" % dayz.get("specular_power_b", 0.0))
        elif mat.type in (16, 18, 19, 20):
            out.append(colour("//dz_Specular3", dayz.get("specular_c", zero4)))
            if mat.type >= 18:
                for label, key in (("indicator1", "projection_a"), ("indicator2", "projection_b")):
                    ind, vec = dayz.get(key, (0, None))
                    out.append("//%s=%d\r\n" % (label, ind))
                    if mat.type > 18:
                        out.append("//  triplet= %g,%g,%g\r\n" % tuple(vec or (0.0, 0.0, 0.0)))
    out.append("SpecularPower=%g;\r\n" % mat.specular_power)
    name = _PIXEL_SHADERS.get(mat.pixel_shader, "")
    if name:
        out.append("PixelShaderId=%s;//%d%s\r\n"
                   % (name, mat.pixel_shader, "" if mat.pixel_shader else " (default)"))
    else:
        out.append("PixelShaderId=%d;//unknown\r\n" % mat.pixel_shader)
    name = _VERTEX_SHADERS.get(mat.vertex_shader, "")
    if name:
        out.append("VertexShaderId=%s;//%d%s\r\n"
                   % (name, mat.vertex_shader, "" if mat.vertex_shader else " (default)"))
    else:
        out.append("VertexShaderId=%d (0x%08X);//unknown\r\n" % (mat.vertex_shader, mat.vertex_shader))
    flags = mat.render_flags
    if flags:
        text = "//some unknown renderflags %04X\r\n" % flags if flags & 0xFFFFC00C else ""
        text += "renderFlags[] = {" + "".join(n + "," for bit, n in _RENDER_FLAGS if flags & bit)
        comma = text.rfind(",")
        if comma >= 0:
            text = text[:comma]
        out.append(text + "};\r\n")
    # texture coordinate generators, then the stages
    for i, raw in enumerate(mat.stage_transforms):
        source = struct.unpack_from("<I", raw)[0]
        out.append("class TegGen%d\r\n{\r\n" % i)
        if source < len(_UV_SOURCES):
            out.append("\tuvSource=%s;\r\n" % _UV_SOURCES[source])
        else:
            out.append("\tuvSource=%d;\r\n" % source)
        if source and raw[4:52] != _IDENTITY_TRANSFORM:
            m = struct.unpack_from("<12f", raw, 4)
            out.append("\tclass uvTransform\r\n\t{\r\n")
            for label, row in (("aside", m[0:3]), ("up", m[3:6]), ("dir", m[6:9]), ("pos", m[9:12])):
                out.append("\t\t%s[] =\t{%9.4f,%9.4f,%9.4f};\r\n" % ((label,) + tuple(row)))
            out.append("\t};\r\n")
        out.append("};\r\n")
    number = 1
    last = len(mat.all_stages) - 1
    for i, stage in enumerate(mat.all_stages):
        if not stage.texture:
            continue
        thermal = mat.type != 9 and i == last
        out.append("class stageTI\r\n{\r\n" if thermal else "class stage%d\r\n{\r\n" % number)
        if stage.use_world_env_map:
            out.append("\tuseWorldEnvMap=true;\r\n")
        texture_line = "\ttexture=\"%s\";\r\n" % stage.texture
        out.append(texture_line)
        if not thermal:
            filters = {0: "\tFilter=Point;\r\n", 1: "\tFilter=Linear;\r\n",
                       2: "\tFilter=TriLinear;\r\n", 3: ""}
            out.append(filters.get(stage.filter, texture_line))
            out.append("\tTexgen=%d;\r\n" % stage.stage_id)
        out.append("};\r\n")
        number += 1
    return "".join(out)


AnyLod = Union[MlodLod, OdolLod]
LodSelector = Union[int, float]


# ---------------------------------------------------------------------------
# the engine
# ---------------------------------------------------------------------------

class DeP3d:
    """The P3D model engine.

    ``DeP3d(dll=None)`` takes the owning ``BisDLL`` (used for the warning /
    error configuration); without one the hard defaults apply.
    """

    def __init__(self, dll=None):
        self._dll = dll
        self._io = _P3dIO(dll)
        self._type = 0
        self._n_lods = 0
        self._prefix = ""
        self._app_id = 0
        self._encryption = (0, 0)
        self._encrypted = False
        self._dayz = False
        self._undecodable = 0
        self._mlods: Optional[_Mlods] = None
        self._odol: Optional[OdolModel] = None
        self._lods: List[AnyLod] = []
        self._geolod: Optional[AnyLod] = None
        self._names: Optional[Iterator] = None
        self._name_flags = 0
        self._name_source: Optional[tuple] = None
        self._name_slot: Optional[tuple] = None
        self._selection_names: Optional[Iterator[str]] = None

    # -- life cycle ---------------------------------------------------------
    def Close(self) -> None:
        """Drop the loaded model."""
        self._mlods = None
        self._odol = None
        self._lods = []
        self._geolod = None
        self._names = None
        self._name_source = None
        self._selection_names = None
        self._io.io_Close()

    def GetIO(self) -> _P3dIO:
        """The engine's IO state (callbacks, options, opened file name)."""
        return self._io

    def ErrorString(self, code: int) -> str:
        """Text of a return code."""
        return _ERROR_STRINGS.get(code, "dll Unknown Error")

    def ExitMessage(self, path: str, code: int) -> int:
        """Report ``code`` on the error callback (silent for 0, -1, 11 and
        codes >= 100) and return it."""
        if code < 100 and code not in (0, -1, 11):
            self._io.io_callbackerr("\n%s DeP3d:%s\n" % (path, self.ErrorString(code)))
        return code

    def _guard(self, path: str, action: Callable[[], int]) -> int:
        """Run ``action`` and turn what it raises into a return code (shared by
        the public entry points)."""
        try:
            return self.ExitMessage(path, action())
        except P3dTextError as exc:
            self._io.io_callbackerr("\n%s: %s\n" % (path, exc))
            return 11
        except P3dError as exc:
            if exc.message:
                self._io.io_callbackerr(exc.message)
            return self.ExitMessage(path, exc.code)
        except (struct.error, IndexError, ValueError, OverflowError, MemoryError):
            return self.ExitMessage(path, 8)

    # -- opening ------------------------------------------------------------
    def Open(self, path: PathLike, options: int = 0, callback: Optional[PrintCallback] = None,
             data: Optional[bytes] = None, size: int = 0) -> int:
        """Same as :meth:`p3d_Open`.  ``data`` (optional) supplies the file
        content from memory instead of reading ``path`` (``size`` 0 = all of
        it)."""
        if data is not None and size:
            data = bytes(data[:size])
        return self._open(os.fspath(path), options, callback, data)

    def p3d_Open(self, path: PathLike, options: int = 0,
                 callback: Optional[PrintCallback] = None) -> int:
        """Load and validate a model; ``.p3d`` is appended when missing.

        ``options``: :class:`P3dOpenFlags`.  ``callback`` receives the progress
        text (type line, header prefix) and the warnings and errors; without
        it progress is dropped and warnings/errors go to stderr.

        Returns 0 or an error code: 3 unreadable/invalid file, 11 a warning
        configured as error (or a text exception), 43 encrypted, 42
        undecodable materials, 100 unknown ODOL version, ...
        ``path`` may also be a ``pbo_entry`` (anything with
        ``pbe_GetFilename()`` / ``pbe_GetData()``), read from memory.

        """
        if hasattr(path, "pbe_GetFilename"):
            # a pbo_entry: name and content come from the PBO entry
            return self._open(str(path.pbe_GetFilename()), options, callback,
                              bytes(path.pbe_GetData() or b""))
        return self._open(os.fspath(path), options, callback, None)

    def _open(self, path: str, options: int, callback: Optional[PrintCallback],
              data: Optional[bytes]) -> int:
        def action() -> int:
            io = self._io
            io.io_SetStdioCallBack(callback)
            self.Close()
            io.io_set_options(options)
            if not self._load(path, data):
                return 3
            return self._parse()
        return self._guard(path, action)

    def _load(self, path: str, data: Optional[bytes]) -> bool:
        if not path:
            return False
        io = self._io
        io._opened = _add_ext(path, "p3d")
        if data is None:
            try:
                with open(io._opened, "rb") as fh:
                    data = fh.read()
            except OSError:
                # this one is reported on stderr, whatever the callback
                sys.stderr.write("\ncannot open '%s'\n" % io._opened)
                return False
            try:
                io._filedate = os.path.getmtime(io._opened)
            except OSError:
                io._filedate = 0.0
        else:
            io._filedate = None
        io._data = bytes(data)
        return True

    def _read_header(self, r: Reader) -> int:
        self._prefix = ""
        self._app_id = 0
        self._encryption = (0, 0)
        self._encrypted = False
        self._dayz = False
        mime = r.mime().upper()
        self._type = -1
        if mime in ("SP3X", "SP3D"):
            self._type = 3 if mime == "SP3X" else 4
            self._n_lods = 1
            r.pos -= 4
            return 0
        if mime == "MLOD":
            self._type = 0
            version = r.u32()
            if version != 257 and struct.unpack_from("<f", r.data, 4)[0] != _f32(1.1):
                return 31
            self._n_lods = r.u32()
            return 0
        if mime != "ODOL":
            # The message does not show the whole header: what gets printed
            # is the tail of the four header characters, from the first one
            # that does not match "ODOL" (case ignored).
            raw = r.data[r.pos - 4:r.pos] + b"\0"
            at = 0
            while raw[at] and bytes((raw[at],)).lower() == b"odol"[at:at + 1]:
                at += 1
            raise P3dError(11, "\n%s: bad header\n" % _cstr(raw[at + 1:]))
        version = r.u32()
        self._type = version
        if version >= 58:
            if version == 10043:
                self._type = 41
            else:
                if version != 58:
                    self._app_id = r.u32()
                self._prefix = r.asciiz()
                if version >= 75:
                    self._encryption = (r.u32(), r.u32())
            if any(self._encryption):
                self._encrypted = True
                return 43
        self._n_lods = r.u32()
        return 0 if (self._type == 7 or self._type >= 40) else 100

    def _parse(self) -> int:
        io = self._io
        io.io_add_common_error(0)
        self._undecodable = 0
        r = Reader(io._data)
        rc = self._read_header(r)
        if rc:
            return rc
        if self._prefix:
            io.io_callback("Header Prefix: %s\r\n" % self._prefix)
        if self._app_id:
            io.io_callback("Header AppID: %d\r\n" % self._app_id)
        if self._type not in (0, 3, 4):
            reader = None
            if self._type != 7:
                # (built first: it settles which "ODOL 56" this is)
                reader = OdolReader(r, self._type, self._n_lods, io.io_show_warning_or_error,
                                    io.io_callbackerr, io.io_add_common_error)
                self._dayz = reader.dayz
            io.io_callback(self.p3d_GetTypeStr())
            if reader is None:
                io.io_callbackerr("ODOL v7 (ofp) is not decoded by this implementation\n")
                return 100
            rc, model = reader.read()
            self._odol = model
            self._lods = model.lods
            if rc:
                if rc == 42:
                    self._undecodable += 1
                return rc
        else:
            mlods = _Mlods()
            self._mlods = mlods
            self._lods = mlods.lods
            rc = _MlodReader(r, io).read(self._n_lods, mlods)
            if rc:
                if rc == 7 and self._type:
                    rc = 0
                io.io_callback(self.p3d_GetTypeStr())
                return rc
            if not self._type:
                self._type = mlods.lods[0].type if mlods.lods else -1
            io.io_callback(self.p3d_GetTypeStr())
        # which LOD stands in for the geometry LOD when there is none
        self._geolod = None
        if self._lods and not any(l.resolution == _GEOMETRY for l in self._lods):
            self._geolod = self._find_lod(min(l.resolution for l in self._lods))
        if not io.io_bis_folder(2):
            self._validate()
        return 0

    def _validate(self) -> None:
        io = self._io
        lods = self._lods
        if self._type != 7:
            # only the first clashing pair is reported
            # (LODs announced by the header but never read count as -1.0)
            res = [lod.resolution for lod in lods]
            res += [-1.0] * (self._n_lods - len(res))
            pair = next(((i, j) for i in range(len(res)) for j in range(i + 1, len(res))
                         if res[i] == res[j]), None)
            if pair is not None:
                io.io_show_warning_or_error(
                    2048, "%s: duplicated physical lods %d and %d, resolution %s" % (
                        io.io_GetOpenedFileName(0xC), pair[0], pair[1],
                        self.p3d_get_lodtype_str(float(res[pair[0]]))))
        for index, lod in enumerate(lods):
            # the properties are first copied into a token list which only
            # keeps the first entry of every (case insensitive) name
            seen = set()
            for key, value in lod.properties:
                key, value = key.strip(" "), value.strip(" ")
                if key.lower() in seen:
                    continue
                seen.add(key.lower())
                if any(ord(c) < 0x20 for c in key):
                    io.io_add_common_error(1)
                    io.io_show_warning_or_error(
                        4096, "physical lod %d: property has control chars '%s' = '%s'\r\n"
                        % (index, key, value))

    # -- classification ------------------------------------------------------
    def p3d_GetType(self) -> int:
        """:class:`P3DType` value or the ODOL version."""
        return self._type

    def p3d_GetTypeStr(self) -> str:
        """The one line description printed on open, e.g.
        ``"MLOD P3DM (arma) : nLods=9\\r\\n"``."""
        t = self._type
        if t == 3:
            return "OFP DEMO SP3X\r\n"
        if t == 4:
            return "OFP DEMO SP3D\r\n"
        if t == 0:
            text = "MLOD"
        elif t == 1:
            text = "MLOD SP3X (ofp)"
        elif t == 2:
            text = "MLOD P3DM (arma)"
        elif t == 7:
            text = "ODOL 7 (ofp):"
        else:
            text = "ODOL %d " % t
            if t == 53:
                text += "(Dayz)"
            elif t == 54:
                text += "(Dayz v1.26)"
            elif t == 55:
                text += "(Dayz v1.29)"
            elif t == 56 and self._dayz:
                text += "(Dayz v1.30)"
            elif t == 41:
                text += "(vbs lzss)"
            elif t >= 56:
                text += "(Arma3)"
            elif t >= 50:
                text += "(Arrowhead)"
            elif t >= 47:
                text += "(Arma2 lzo)"
            else:
                text += "(Arma2 lzss)"
        return "%s : nLods=%d\r\n" % (text, self._n_lods)

    def p3d_IsMlod(self) -> bool:
        """True for every unbinarised flavour (types 0..4)."""
        return 0 <= self._type <= 4

    def p3d_isBinarised(self) -> bool:
        return not self.p3d_IsMlod()

    def p3d_isUnBinarised(self) -> bool:
        return self.p3d_IsMlod()

    def p3d_IsArmaOdol(self, unused: int = 0) -> bool:
        """True for ODOL version 40 and up (not OFP's v7)."""
        return self._type >= 40

    def p3d_IsDayz(self) -> bool:
        """True for a binarised model of the DayZ lineage: ODOL 53, 54, 55 and
        the DayZ 1.30 flavour of 56 (the Arma 3 format with that number
        answers False)."""
        return self._dayz

    def o3d_isEncrypted(self) -> bool:
        """True when the ODOL header carries encryption words (v75+)."""
        return self._encrypted

    def p3d_is_undecodable(self) -> int:
        """Number of "undecodable materials" hits of the last open."""
        return self._undecodable

    def p3d_has_trailing_spaces(self) -> int:
        """Count of trailing-space / control-char findings of the last open."""
        return self._io.io_has_common_error()

    def p3d_get_header_prefix(self) -> str:
        """The ODOL v58+ header prefix string."""
        return self._prefix

    def p3d_UnBinarised(self, path: PathLike) -> int:
        """Peek at a file's header: 1 = MLOD, 0 = ODOL (also when encrypted or
        of an unknown version), -1 = unreadable / bad MLOD header, 11 = not a
        model at all.  The engine is left closed."""
        path = os.fspath(path)
        try:
            self.Close()
            if not self._load(path, None):
                return -1
            rc = self._read_header(Reader(self._io._data))
            if rc:
                return 0 if rc in (43, 100) else -1
            mlod = self.p3d_IsMlod()
            self.Close()
            return int(mlod)
        except P3dTextError as exc:
            self._io.io_callbackerr("\n%s: %s\n" % (path, exc))
            return 11
        except P3dError as exc:
            if exc.message:
                self._io.io_callbackerr(exc.message)
            return self.ExitMessage(path, exc.code)
        except (struct.error, IndexError, ValueError):
            return self.ExitMessage(path, 8)

    # -- LOD access -----------------------------------------------------------
    def p3d_GetLodCount(self) -> int:
        return self._n_lods

    def p3d_get_lod(self, index: int) -> Optional[AnyLod]:
        """Physical (file order) LOD ``index`` or None."""
        if 0 <= index < len(self._lods):
            return self._lods[index]
        return None

    def _find_lod(self, resolution: float) -> Optional[AnyLod]:
        for lod in self._lods:
            if lod.resolution == resolution:
                return lod
        return None

    def _lod_by_resolution(self, resolution: float) -> Optional[AnyLod]:
        if self._encrypted:
            return None
        resolution = _f32(resolution)
        lod = self._find_lod(resolution)
        if lod is None and resolution == _GEOMETRY:
            return self._geolod
        return lod

    def _select(self, lod: LodSelector) -> Optional[AnyLod]:
        """int = physical index, float = resolution."""
        if isinstance(lod, float):
            return self._lod_by_resolution(lod)
        return self.p3d_get_lod(int(lod))

    def p3d_get_mlod_type(self, lod: Optional[AnyLod] = None) -> int:
        """LOD flavour (1 SP3X, 2 P3DM, 4 SP3D) of ``lod`` or of the first
        LOD; -1 without LODs.  ODOL answers its version."""
        if self._mlods is None:
            return self._type
        if lod is None:
            lod = self._lods[0] if self._lods else None
        return lod.type if lod is not None else -1

    def p3d_get_lodtype_str(self, lod: LodSelector, unused: bool = False) -> str:
        """Readable resolution, e.g. ``"1e+13 (Geometry)"`` or ``"2.0"``.

        A float is a resolution, an int a physical LOD index.
"""
        if isinstance(lod, float):
            res = _f32(lod)
        else:
            res = self._lods[lod].resolution if 0 <= lod < len(self._lods) else -1.0
        name = ""
        for value, label in _LOD_TYPES:
            if res == value:
                name = label
                break
        if not name and res >= 10000.0:
            if res < 11000.0:
                name = "ShadowVolume %.0f" % (res - 10000.0)
            elif res < 20000.0:
                name = "ShadowBuffer %.0f" % (res - 11000.0)
            elif res < 30000.0:
                name = "Edit %.0f" % (res - 20000.0)
            else:
                name = "unknown res %g (%0X)" % (res, struct.unpack("<I", struct.pack("<f", res))[0])
        text = _float_to_str(res)
        return "%s (%s)" % (text, name) if name else text

    def p3d_get_lodtype_res(self, name: str) -> float:
        """Resolution of a special LOD by its (case insensitive) name; -1.0
        when unknown."""
        for value, label in _LOD_TYPES:
            if label.lower() == name.lower():
                return value
        return -1.0

    def p3d_delete_lod(self, index: int) -> int:
        """Remove physical LOD ``index`` of a binarised model (0, or 40 when
        there is nothing to delete; MLODs always answer 40)."""
        if self._odol is None or not 0 <= index < len(self._lods):
            return 40
        # the LOD is unlinked and the per-LOD tables lose its entry
        odol = self._odol
        gone = self._lods.pop(index).index
        self._n_lods -= 1
        count = len(odol.resolutions)
        tables = [odol.resolutions, odol.lod_start, odol.lod_end, odol.face_indicators,
                  odol.animations.anims2bones, odol.info.preferred_shadow_lods]
        for table in tables:
            if len(table) == count and 0 <= gone < count:
                del table[gone]
        for lod in self._lods:
            if lod.index > gone:
                lod.index -= 1
        return 0

    # -- properties ------------------------------------------------------------
    def p3d_get_property(self, name: str, lod: LodSelector = 1.0e13) -> Optional[str]:
        """Value of property ``name`` (case insensitive) in a LOD selected by
        resolution (float) or physical index (int); None when absent.

        Resolution ``1e13`` falls back to the LOD with the lowest resolution
        when the model has no Geometry LOD."""
        target = self._select(lod)
        if target is None:
            return None
        for key, value in target.properties:
            if key.lower() == name.lower():
                return value
        return None

    def p3d_get_properties_copy_of(self, lod: LodSelector = 1.0e13) -> Optional[List[Tuple[str, str]]]:
        """``(name, value)`` pairs of a LOD (first entry wins for repeated
        names); None when the LOD does not exist or has none.
"""
        target = self._select(lod)
        if target is None:
            return None
        out: List[Tuple[str, str]] = []
        seen = set()
        for key, value in target.properties:
            key, value = key.strip(" "), value.strip(" ")
            if key.lower() not in seen:
                seen.add(key.lower())
                out.append((key, value))
        return out or None

    def p3d_get_property_table(self, lod: AnyLod) -> List[Tuple[str, str]]:
        """All ``(name, value)`` properties of ``lod`` in file order."""
        return list(lod.properties)

    def p3d_set_property(self, name: str, value: Optional[str], lod: LodSelector = 1.0e13) -> int:
        """Add, change or (empty ``value``) delete a property.

        Returns 0 on change, 101 "no change(s)", 34 without such a LOD, 19
        when a string exceeds 63 characters.  Setting ``damage`` first drops
        any ``dammage``.  The value is stored trimmed of spaces.

        Note that for an MLOD, when the property exists under a name that
        differs only in letter case, the name is overwritten with the new
        *value*."""
        if not isinstance(lod, float) and lod >= self._n_lods:
            return 101
        target = self._select(lod)
        if name.lower() == "damage":
            self._set_property(target, "dammage", None)
        return self._set_property(target, name, (value or "").strip(" "))

    def _set_property(self, lod: Optional[AnyLod], name: str, value: Optional[str]) -> int:
        if lod is None:
            return 34
        if isinstance(lod, MlodLod):
            if len(name) > 63:
                return 19
            found = None
            for t in lod.taggs:
                if t.GetTaggType() == 1 and t.property()[0].lower() == name.lower():
                    found = t
                    break
            if not value:
                if found is None:
                    return 101
                lod.taggs.remove(found)
                return 0
            if len(value) > 63:
                return 19
            raw_value = value.encode("latin-1") + b"\0"
            if found is None:
                new = name.encode("latin-1").ljust(64, b"\0") + raw_value.ljust(64, b"\0")
                at = len(lod.taggs)
                if lod.taggs and lod.taggs[-1].GetTaggType() == 0:
                    at -= 1
                lod.taggs.insert(at, MlodTagg("#Property#", new))
                return 0
            old_name, old_value = found.property()
            data = bytearray(found.data.ljust(128, b"\0"))
            renamed = name != old_name
            if renamed:
                # when only the letter case of the name differs it is the
                # *value* that gets copied over the name
                data[0:len(raw_value)] = raw_value
            if value == old_value:
                found.data = bytes(data)
                return 0 if renamed else 101
            data[64:64 + len(raw_value)] = raw_value
            found.data = bytes(data)
            return 0
        # binarised
        rc = 101
        props = lod.properties
        for i, (key, old) in enumerate(props):
            if key.lower() == name.lower():
                if not value:
                    del props[i]
                    rc = 0
                elif old != value:
                    props[i] = (key, value)
                    rc = 0
                break
        else:
            if value:
                props.append((name, value))
                rc = 0
        if lod.resolution == _GEOMETRY or lod is self._geolod:
            info = self._odol.info
            low = name.lower()
            if low == "class":
                info.class_type = value or ""
            elif low == "damage":
                info.destruct_type = value or ""
            elif low == "map":
                wanted = (value or "hide").lower()
                if wanted in MAP_TYPE_NAMES:
                    info.map_type = MAP_TYPE_NAMES.index(wanted)
        return rc

    def p3d_needs_land_class(self) -> Optional[str]:
        """When the geometry LOD's ``class`` property is one of house, tower,
        streetlamp, housesimulated, church or vehicle return that canonical
        name (the model then needs a config land class), else None.
"""
        value = self.p3d_get_property("class", 1.0e13)
        if not value:
            return None
        for name in _LAND_CLASSES:
            if value.lower() == name:
                return name
        return None

    # -- referenced files -----------------------------------------------------------
    def _iter_names(self, flags: int) -> Iterator[Tuple[str, Optional[tuple]]]:
        lods = self._lods
        mlod = self.p3d_IsMlod()
        # 1. materials
        for lod in lods:
            if mlod:
                for face in lod.faces:
                    if face.material:
                        yield face.material, (face, "material", None)
            else:
                for mat in lod.materials:
                    if mat.name:
                        yield mat.name, (mat, "name", None)
        if not mlod:
            # 2. surface files and 3. the stage textures baked into the materials
            for lod in lods:
                for mat in lod.materials:
                    if mat.surface_file and mat.surface_file[0] != "#":
                        yield mat.surface_file, (mat, "surface_file", None)
            for lod in lods:
                for mat in lod.materials:
                    for stage in mat.all_stages:
                        if "\\" in stage.texture:
                            yield stage.texture, (stage, "texture", None)
        # 4. textures
        for lod in lods:
            if mlod:
                for face in lod.faces:
                    if "\\" in face.texture:
                        yield face.texture, (face, "texture", None)
            else:
                for i, tex in enumerate(lod.textures):
                    if "\\" in tex:
                        yield tex, (lod.textures, None, i)
        if mlod and self._mlods is not None and self._mlods.default_path:
            yield self._mlods.default_path, (self._mlods, "default_path", None)
        if flags & 4:
            return
        # 5. proxies
        if not mlod:
            for lod in lods:
                for proxy in lod.proxies:
                    if _is_real_path(proxy.name):
                        name = proxy.name + ".p3d"
                        if name[:1] in ("\\", "/"):
                            name = name[1:]
                        yield name, (proxy, "name")
        for lod in lods:
            selections = lod.taggs if mlod else lod.named_selections
            for sel in selections:
                name = sel.name
                if name[:6].lower() == "proxy:" and _is_real_path(name):
                    start = 7 if name[6:7] == "\\" else 6
                    yield _replace_ext(name[start:], "p3d"), (sel, "name")

    def p3d_GetGenStringFilenames(self, flags: int = 0) -> Optional[str]:
        """Step through the files the model references; None at the end.

        Pass :attr:`P3dFilenameFlags.RESTART` (1) on the first call and 0 after
        that.  Order: materials (rvmat), [ODOL: surface files, then the stage
        textures of the embedded materials], textures, [MLOD: the default
        path], proxies.  Names are returned exactly as stored (no
        lower-casing, duplicates included) with these rules:

        * empty names are skipped; textures and stage textures only count
          when they contain a back-slash;
        * names starting with ``#`` (procedural textures) are skipped unless
          :attr:`P3dFilenameFlags.INCLUDE_PROCEDURAL` (8) was given;
        * proxies (dropped entirely by :attr:`P3dFilenameFlags.NO_PROXIES`, 4)
          need a back-slash and must not sit below a ``\\temp\\`` folder; they
          come back without leading slash / ``proxy:`` prefix and with a
          ``.p3d`` extension (replacing the ``.NNN`` instance suffix).

"""
        if flags & 1:
            self._name_flags = flags
            self._names = self._iter_names(flags)
        if self._names is None:
            return None
        for name, source in self._names:
            if self._name_flags & 8 or name[:1] != "#":
                # two items: a proxy (only renamed through its normalised
                # name); three: a string stored in the model as returned
                self._name_slot = None
                if source is not None and len(source) == 2:
                    self._name_source = source
                else:
                    self._name_slot = source
                return name
        return None

    def _set_current_filename(self, name: str) -> None:
        """Store ``name`` over the file name the enumeration returned last
        (it is edited in place).  Proxies are left alone: what the
        enumeration returns for them is a copy."""
        slot = self._name_slot
        if slot is None:
            return
        obj, attr, index = slot
        if attr is None:
            obj[index] = name
        else:
            setattr(obj, attr, name)

    def p3d_GetAsciizFilenames(self, flags: int = 0) -> Optional[str]:
        """Same enumeration as :meth:`p3d_GetGenStringFilenames`."""
        return self.p3d_GetGenStringFilenames(flags) or None

    def GetFilenames(self, flags: int = 0) -> Optional[str]:
        """Alias of :meth:`p3d_GetGenStringFilenames`."""
        return self.p3d_GetGenStringFilenames(flags)

    def p3d_set_proxy_name_from_normalised(self, name: str) -> None:
        """Rename the proxy most recently returned by the file enumeration:
        ``name`` loses its extension, gains a leading back-slash and, for a
        ``proxy:`` selection, keeps the prefix and ``.NNN`` suffix.
"""
        if self._name_source is None:
            return
        obj, attr = self._name_source
        new = _remove_ext(name)
        if new[:1] not in ("\\", "/"):
            new = "\\" + new
        old = getattr(obj, attr)
        if old[:6].lower() == "proxy:":
            dot = old.rfind(".")
            new = "proxy:" + new + (old[dot:] if dot >= 0 else "")
        setattr(obj, attr, new)

    # -- model level values ----------------------------------------------------------
    def p3d_GetModelInfo(self) -> Optional[ModelInfo]:
        """The ODOL model info block (None for MLOD)."""
        return self._odol.info if self._odol is not None else None

    def p3d_GetSkeleton(self) -> Optional[OdolSkeleton]:
        """The ODOL skeleton, None when the model has none."""
        if self._odol is None or not self._odol.info.skeleton.name:
            return None
        return self._odol.info.skeleton

    def p3d_get_skelname(self) -> str:
        """Skeleton name ("" when there is none)."""
        sk = self.p3d_GetSkeleton()
        return sk.name if sk is not None else ""

    def p3d_get_skeleton_bone_name(self, index: int = 0) -> str:
        """Always returns "" (use :meth:`p3d_GetSkeleton`)."""
        return ""

    def p3d_get_amimation_classes(self) -> None:
        """Always returns None."""
        return None

    def p3d_get_anim_bones(self) -> Optional[List[OdolAnimBone]]:
        """Flat list of the animation -> bone links (per LOD, per animation
        class)."""
        if self._odol is None:
            return None
        return [bone for row in self._odol.animations.anims2bones for bone in row]

    def p3d_get_calculated_total_mass(self) -> float:
        """Sum of the geometry LOD's ``#Mass#`` weights (MLOD)."""
        return self._mlods.total_mass if self._mlods is not None else 0.0

    def p3d_get_calculated_bounds(self) -> Optional[MinMaxVectors]:
        """Bounding box of the geometry LOD's points (MLOD only)."""
        return self._mlods.bounds if self._mlods is not None else None

    def p3d_get_calculated_offset(self) -> Optional[Vec3]:
        return self._mlods.offset if self._mlods is not None else None

    def p3d_get_cog(self) -> Optional[Vec3]:
        """MLOD: the calculated centre of gravity (always the origin).
        ODOL: ``ModelInfo.boundingCenter``."""
        if self._mlods is not None:
            return self._mlods.cog
        if self._odol is not None:
            return self._odol.info.bounding_center
        return None

    def p3d_get_dimensions(self) -> Optional[Tuple[float, float]]:
        """``(x size, z size)`` of the model footprint: ODOL from the
        ModelInfo bounding box, MLOD from the calculated bounds."""
        if self._mlods is not None:
            return self._mlods.bounds.get_dimensions()
        if self._odol is not None:
            info = self._odol.info
            return MinMaxVectors(info.bbox_min, info.bbox_max).get_dimensions()
        return None

    def p3d_get_default_path(self) -> Optional[str]:
        """The 32 character texture path trailing an OFP MLOD."""
        return self._mlods.default_path if self._mlods is not None else None

    def p3d_get_ss3d(self) -> Optional[bytes]:
        """The raw ``SS3D`` block of an OFP demo model."""
        if self._mlods is None or not self._lods:
            return None
        return self._lods[0].ss3d

    def p3d_get_ss3d_tags(self) -> Optional[bytes]:
        """The bytes following the ``SS3D`` block."""
        if self._mlods is None or not self._lods:
            return None
        return self._lods[0].ss3d_tags

    def p3d_get_face_indicators(self, lod_index: int) -> Optional[Tuple[bytes, int]]:
        """``(raw defaults, face count)`` of an ODOL LOD whose face defaults
        are stored, None when it uses the defaults."""
        if self._odol is None or not 0 <= lod_index < len(self._odol.face_indicators):
            return None
        fi = self._odol.face_indicators[lod_index]
        if fi.use_default:
            return None
        return fi.data, fi.face_count

    def p3d_remove_obsolete_flags(self) -> int:
        """Clear the obsolete Arma 1 point/face flag bits of an MLOD; returns
        the number of faces changed."""
        if self._type == 7 or self._mlods is None:
            return 0
        changed = 0
        for lod in self._lods:
            for i, p in enumerate(lod.points):
                if p[3] & 0xFF01F0:
                    lod.points[i] = p[:3] + (p[3] & 0xFF00FE0F,)
            for face in lod.faces:
                if face.flags & 0xFE000000:
                    face.flags &= 0x1FFFFFF
                    changed += 1
        return changed

    # -- per LOD tables ---------------------------------------------------------------
    def p3d_get_nPoints(self, lod: AnyLod) -> int:
        return len(lod.points)

    def p3d_get_nTriangles(self, lod: AnyLod) -> int:
        return lod.n_triangles

    def p3d_get_nQuads(self, lod: AnyLod) -> int:
        return lod.n_quads

    def p3d_get_flagbits(self, lod: AnyLod) -> int:
        """The MLOD LOD header flags (0 for ODOL)."""
        return lod.flags if isinstance(lod, MlodLod) else 0

    def p3d_get_taggs(self, lod: AnyLod) -> List[MlodTagg]:
        """The taggs of an MLOD LOD (empty for ODOL)."""
        return list(lod.taggs) if isinstance(lod, MlodLod) else []

    def p3d_get_point_and_flags_table(self, lod: AnyLod) -> Optional[List[Tuple[float, float, float, int]]]:
        """MLOD points as ``(x, y, z, flags)``."""
        return list(lod.points) if isinstance(lod, MlodLod) else None

    def p3d_get_demo_points_table(self, lod: AnyLod) -> Optional[List[Vec3]]:
        """MLOD points as bare ``(x, y, z)`` (the OFP demo layout)."""
        return [p[:3] for p in lod.points] if isinstance(lod, MlodLod) else None

    def p3d_get_points_table(self, lod: AnyLod) -> List[Vec3]:
        """Point positions."""
        if isinstance(lod, MlodLod):
            return [p[:3] for p in lod.points]
        return list(lod.points)

    def p3d_get_pointflags_table(self, lod: AnyLod) -> List[int]:
        """Per point flags (ODOL: the clip flags)."""
        if isinstance(lod, MlodLod):
            return [p[3] for p in lod.points]
        return list(lod.clip_flags)

    def p3d_get_normals_table(self, lod: AnyLod) -> List[Vec3]:
        return list(lod.normals)

    def p3d_get_face_table(self, lod: AnyLod) -> list:
        """Faces: :class:`MlodFace` objects, or vertex index tuples for ODOL."""
        return list(lod.faces)

    def p3d_get_uvset_table(self, lod: AnyLod, index: int = 0) -> Optional[List[Tuple[float, float]]]:
        """``(u, v)`` pairs of UV set ``index``.  ODOL: one per vertex.  MLOD:
        one per face corner, from the faces (set 0) or the matching
        ``#UVSet#`` tagg."""
        if isinstance(lod, MlodLod):
            if index == 0:
                return [(v[2], v[3]) for f in lod.faces for v in f.vertices[:f.n]]
            for t in lod.taggs:
                if t.GetTaggType() == 5 and len(t.data) >= 4 and \
                        struct.unpack_from("<I", t.data)[0] == index:
                    body = t.data[4:4 + (len(t.data) - 4) // 8 * 8]
                    return [uv for uv in struct.iter_unpack("<2f", body)]
            return None
        if 0 <= index < len(lod.uv_sets):
            return lod.uv_sets[index].coords()
        return None

    def odol_get_minmax_table(self, lod: AnyLod) -> Optional[List[Tuple[Vec3, Vec3]]]:
        """The ODOL per-vertex min/max (ST coordinate) vectors."""
        if isinstance(lod, MlodLod) or not lod.minmax_count:
            return None
        if len(lod.minmax_raw) == 8 * lod.minmax_count:
            return [(unpack_normal(a), unpack_normal(b))
                    for a, b in struct.iter_unpack("<2I", lod.minmax_raw)]
        return [(t[:3], t[3:]) for t in struct.iter_unpack("<6f", lod.minmax_raw)]

    def p3d_get_texture_table(self, lod: AnyLod) -> List[str]:
        """Texture names: the ODOL texture list, or the distinct face
        textures of an MLOD LOD in first-use order."""
        if isinstance(lod, MlodLod):
            return list(dict.fromkeys(f.texture for f in lod.faces))
        return list(lod.textures)

    def p3d_get_texture_name(self, lod: AnyLod, index: int) -> str:
        """Name of texture ``index`` ("" when out of range or -1)."""
        table = self.p3d_get_texture_table(lod)
        return table[index] if 0 <= index < len(table) else ""

    def p3d_get_material(self, lod: AnyLod) -> list:
        """The ODOL embedded materials (``OdolMaterial``), or the distinct
        rvmat names used by an MLOD LOD."""
        if isinstance(lod, MlodLod):
            return list(dict.fromkeys(f.material for f in lod.faces if f.material))
        return list(lod.materials)

    def p3d_get_unknown_flags(self, lod: AnyLod) -> int:
        """The 64 bit hint flags of an ODOL LOD."""
        return 0 if isinstance(lod, MlodLod) else lod.hints

    def p3d_get_unknown_flag(self, lod: AnyLod) -> int:
        """The raw 32 bit word following the vertex count (ODOL v52+)."""
        return 0 if isinstance(lod, MlodLod) else lod.face_area_raw

    def p3d_get_item(self, lod: AnyLod) -> Optional[List[int]]:
        """The ODOL sub-skeleton index table."""
        return None if isinstance(lod, MlodLod) else list(lod.items)

    def p3d_get_bone_index(self, lod: AnyLod) -> Optional[List[List[int]]]:
        """The ODOL skeleton-to-subskeleton bone links."""
        return None if isinstance(lod, MlodLod) else [list(b) for b in lod.bone_links]

    def p3d_get_surface_property(self, lod: AnyLod) -> int:
        """The byte preceding the ODOL vertex table."""
        return 0 if isinstance(lod, MlodLod) else lod.vertex_bone_ref_is_simple

    def p3d_get_frame_table(self, lod: AnyLod) -> Optional[list]:
        """ODOL key frames (``time`` + ``points``)."""
        return None if isinstance(lod, MlodLod) else list(lod.frames)

    def p3d_get_section_table(self, lod: AnyLod) -> Optional[list]:
        """ODOL sections."""
        return None if isinstance(lod, MlodLod) else list(lod.sections)

    def p3d_get_named_selection_table(self, lod: AnyLod) -> list:
        """Named selections: :class:`LodNamedSelection` (ODOL) or the
        selection :class:`MlodTagg` objects (MLOD)."""
        return list(lod.named_selections)

    def p3d_get_proxy_table(self, lod: AnyLod) -> Optional[List[LodProxy]]:
        """ODOL proxies."""
        return None if isinstance(lod, MlodLod) else list(lod.proxies)

    def p3d_get_edges_table(self, lod: AnyLod, which: int = 0) -> Optional[List[int]]:
        """ODOL edge tables: 0 = point -> vertex, 1 = vertex -> point."""
        if isinstance(lod, MlodLod):
            return None
        return list(lod.vertex_to_point if which else lod.point_to_vertex)

    def p3d_get_vtx_property(self, lod: AnyLod) -> Optional[List[bytes]]:
        """ODOL per-vertex bone weights, one raw 12 byte record each."""
        if isinstance(lod, MlodLod):
            return None
        raw = lod.vertex_bone_refs
        return [raw[i:i + 12] for i in range(0, len(raw), 12)]

    def p3d_get_what_table(self, lod: AnyLod) -> Optional[List[bytes]]:
        """ODOL per-vertex neighbour bone data, one raw 32 byte record each."""
        if isinstance(lod, MlodLod):
            return None
        raw = lod.neighbor_bone_refs
        return [raw[i:i + 32] for i in range(0, len(raw), 32)]

    def p3d_get_minmax_vertices(self, lod: AnyLod) -> Optional[MinMaxVectors]:
        """Bounding box of an ODOL LOD."""
        if isinstance(lod, MlodLod):
            return None
        return MinMaxVectors(lod.bbox_min, lod.bbox_max)

    def p3d_get_map_icon_color(self, lod: AnyLod) -> int:
        return 0 if isinstance(lod, MlodLod) else lod.icon_color

    def p3d_get_map_selected_color(self, lod: AnyLod) -> int:
        return 0 if isinstance(lod, MlodLod) else lod.selected_color

    def p3d_get_residue(self, lod: AnyLod) -> int:
        """The third word after the ODOL LOD colours."""
        return 0 if isinstance(lod, MlodLod) else lod.special

    def p3d_auto_center(self, lod: AnyLod) -> Optional[Vec3]:
        """Bounding centre of an ODOL LOD."""
        return None if isinstance(lod, MlodLod) else lod.bcenter

    def p3d_get_sphere(self, lod: AnyLod) -> float:
        """Bounding radius of an ODOL LOD."""
        return 0.0 if isinstance(lod, MlodLod) else lod.bradius

    def p3d_get_name_selection_str(self, restart: bool, lod: Optional[AnyLod] = None) -> Optional[str]:
        """Step through named selection names: ``restart=True`` begins (in
        ``lod`` only, or in every LOD when None), ``False`` continues; None
        at the end."""
        if restart:
            lods = [lod] if lod is not None else list(self._lods)

            def walk() -> Iterator[str]:
                for item in lods:
                    for sel in item.named_selections:
                        yield sel.name
            self._selection_names = walk()
        if self._selection_names is None:
            return None
        return next(self._selection_names, None)

    # -- text extraction -------------------------------------------------------------
    def p3d_ExtractRvmats(self) -> str:
        """rvmat-like text for every distinct material baked into a binarised
        model (one ``class <name>//<path>`` block each, separated by a
        ``SEPARATE FILE`` marker), headed by the banner comment.

        "" for an MLOD and for an ODOL without materials."""
        if self._odol is None:
            return ""
        out: List[str] = []
        seen = set()
        for lod in self._lods:
            for mat in lod.materials:
                if not out:
                    out.append(self._banner("ExtractRvmats from %s"
                                            % self._io.io_GetOpenedFileName(0xC)))
                if mat.name.lower() in seen:
                    continue
                if seen:
                    out.append("/////////////////////////\r\n///SEPARATE FILE/////\r\n"
                               "/////////////////////////\r\n")
                seen.add(mat.name.lower())
                stem = _remove_ext(mat.name[max(mat.name.rfind("\\"), mat.name.rfind("/")) + 1:])
                out.append("class %s//%s\r\n{\r\n" % (stem, mat.name))
                out.append(_material_text(mat))
                out.append("//};end class %s\r\n" % stem)
        return "".join(out)

    def _banner(self, title: str) -> str:
        """The comment block heading generated text."""
        io = self._io
        try:
            version = str(self._dll.dll_GetVersionStr())
        except Exception:
            version = _DLL_VERSION
        bar = "/" * 68 + "\r\n"
        out = bar + "//%s\r\n" % title
        out += "//Produced from %s's Dos Tools Dll version %s\r\n" % (brand.BANNER_NAME, version)
        out += "//%s\r\n" % brand.URL
        if io._filedate is not None:
            fmt = "%a %b %d %H:%M:%S %Y"
            out += "//'now' is %s : 'file' last modified on %s\r\n" % (
                time.strftime(fmt), time.strftime(fmt, time.localtime(io._filedate)))
        return out + bar + "\r\n"

    def p3d_ExtractModelCfg(self) -> str:
        """model.cfg text reconstructed from a binarised model: the skeleton
        (``cfgSkeletons``) and, when the model has sectional selections or
        animations, a ``CfgModels`` class with ``sections[]``, the list of
        candidate axis selections and the ``Animations`` classes.

        "" for an MLOD and for an ODOL with none of these.  The text starts
        with the banner comment (which carries the current time).
"""
        odol = self._odol
        if odol is None:
            return ""
        io = self._io
        base = io.io_GetOpenedFileName(0xC)
        stem = _remove_ext(base)
        out = [self._banner("Extracted %s.cfg for %s" % (stem, base))]
        skeleton = self.p3d_GetSkeleton()
        if skeleton is not None:
            out.append("class cfgSkeletons\r\n{\r\n\tclass %s\r\n\t{\r\n" % skeleton.name)
            out.append("\t\tskeletonInherit = \"\";\r\n\t\tisDiscrete = %d;\r\n"
                       % skeleton.is_discrete)
            out.append("\t\tSkeletonBones[]=\r\n\t\t{\r\n")
            out.append(",\r\n".join("\t\t\t\"%s\"\t,\"%s\"" % (b.name, b.parent)
                                    for b in skeleton.bones))
            out.append("\r\n\t\t};\r\n\t};\r\n};\r\n")

        def unique(names):
            seen, result = set(), []
            for name in names:
                if name.lower() not in seen:
                    seen.add(name.lower())
                    result.append(name)
            return result

        sections = unique(sel.name for lod in self._lods for sel in lod.named_selections
                          if sel.is_sectional)
        classes = odol.animations.classes if odol.has_anims else []
        if not sections and not classes:
            return "".join(out) if skeleton is not None else ""
        out.append("class CfgModels\r\n{\r\n\tclass Default\r\n\t{\r\n\t\tsections[] = {};\r\n"
                   "\t\tsectionsInherit=\"\";\r\n\t\tskeletonName = \"\";\r\n\t};\r\n"
                   "\tclass %s:Default\r\n\t{\r\n" % stem)
        if skeleton is not None:
            out.append("\t\tskeletonName=\"%s\";\r\n" % skeleton.name)
        if sections:
            out.append("\t\tsections[]=\r\n\t\t{\r\n")
            out.append(",\r\n".join("\t\t\t\"%s\"" % name for name in sections))
            out.append("\r\n\t\t};\r\n")
        if classes:
            axes = unique(sel.name for lod in self._lods for sel in lod.named_selections
                          if not sel.name.lower().startswith(("component", "proxy:", "*")))
            out.append("/*<potential axis>\r\n")
            out.extend("%s\r\n" % name for name in _token_sort(axes))
            out.append("</potential axis>*/\r\n")
            # the bone each animation drives: first hit over the LODs
            selections = [""] * len(classes)
            if skeleton is not None:
                for row in odol.animations.anims2bones[:len(self._lods)]:
                    for i, link in enumerate(row):
                        if link.bone_index != -1 and not selections[i] and \
                                0 <= link.bone_index < len(skeleton.bones):
                            selections[i] = skeleton.bones[link.bone_index].name
            out.append("\t\tclass Animations\r\n\t\t{\r\n")
            for anim, selection in zip(classes, selections):
                out.append(_anim_class_text(anim, selection))
            out.append("\t\t};//</Animations>\r\n")
        out.append("\t};//</Modelclass>\r\n};//</CfgModels>\r\n")
        return "".join(out)

    # -- writing -----------------------------------------------------------------------
    def _origami(self, out: bytearray, target: int) -> int:
        """A binarised model as "origami": its Geometry LOD written twice as
        P3DM, once as LOD 1.0 and once as itself (without one, the lowest LOD
        up to 100 as itself and as Geometry).  Textures, materials and
        proxies are dropped (also from the loaded model)."""
        if target != 6:
            return 14
        lods = self._lods
        order = sorted(range(len(lods)), key=lambda i: lods[i].resolution)
        lod = next((lods[i] for i in order if lods[i].resolution == _GEOMETRY), None)
        if lod is not None:
            wanted = (1.0, lod.resolution)
        else:
            lod = next((lods[i] for i in order if lods[i].resolution <= 100.0), None)
            if lod is None:
                self._io.io_callbackerr("cannot be converted to origami. There is no geolod\r\n")
                return 14
            wanted = (lod.resolution, _GEOMETRY)
        del lod.proxies[:]
        del lod.textures[:]
        del lod.materials[:]
        for resolution in wanted:
            if not self._origami_lod(out, lod, resolution):
                return 14
        return 0

    def _origami_lod(self, out: bytearray, lod: OdolLod, resolution: float) -> bool:
        info = self._odol.info
        n_points = len(lod.points)
        n_faces = len(lod.faces)
        normals = lod.normals
        # (only the first normal decides whether there are any)
        n_normals = len(normals) if normals and any(c != 0.0 for c in normals[0]) else 0
        out += b"P3DM" + struct.pack("<6I", 28, 256, n_points, n_normals, n_faces, 0)
        cx, cy, cz = info.bounding_center
        clip = lod.clip_flags
        for i, (x, y, z) in enumerate(lod.points):
            flags = (clip[i] >> 8) & 0xFF if i < len(clip) else 0
            out += struct.pack("<3fI", _f32(x + cx), _f32(y + cy), _f32(z + cz), flags)
        for i in range(n_normals):
            out += struct.pack("<3f", *normals[i])
        uv_tables = []
        for uv in lod.uv_sets:
            table = uv.coords()
            if not table:
                break
            uv_tables.append(table)
        uv = uv_tables[0] if uv_tables else None
        offset = 0
        for face in lod.faces:
            if not any(s.face_lower_index <= offset < s.face_upper_index for s in lod.sections):
                raise P3dError(4, "something wrong in lodsections\r\n")
            offset += 8 if len(face) == 3 else 10
            if uv is None:
                return False
            out += struct.pack("<I", len(face))
            for v in reversed(face):
                out += struct.pack("<2I2f", v, v, uv[v][0], uv[v][1])
            if len(face) == 3:
                out += bytes(16)
            # flags, then the (dropped) texture and material names
            out += bytes(6)
        out += b"TAGG"

        def tagg(name: str, size: int) -> bool:
            out.append(1)
            out.extend(name.encode("latin-1", "replace") + b"\0")
            out.extend(struct.pack("<I", size & 0xFFFFFFFF))
            kind = MlodTagg(name).GetTaggType()
            if kind == 0:
                return size == 0
            if kind == 1:
                return size == 128
            if kind == 4:
                return not size & 3
            if kind == 5:
                return size >= 4 and not (size - 4) & 7
            return kind == 10

        if resolution == _GEOMETRY:
            if not tagg("#Mass#", 4 * n_points):
                return False
            if n_points:
                out += struct.pack("<f", _f32(info.mass / n_points)) * n_points
        for key, value in lod.properties:
            if not tagg("#Property#", 128):
                return False
            out += key.encode("latin-1", "replace")[:64].ljust(64, b"\0")
            out += value.encode("latin-1", "replace")[:64].ljust(64, b"\0")
        for sel in lod.named_selections:
            if sel.weights:
                if not tagg(sel.name, len(sel.weights)):
                    return False
                out += sel.weights
                continue
            if not tagg(sel.name, n_faces + n_points):
                return False
            marks = bytearray(n_points)
            for i in sel.vertices:
                marks[i] = 1
            out += marks
            marks = bytearray(n_faces)
            for i in sel.faces:
                marks[i] = 1
            out += marks
        for index, table in enumerate(uv_tables):
            if not tagg("#UVSet#", 32 * lod.n_quads + 24 * lod.n_triangles + 4):
                return False
            out += struct.pack("<I", index)
            for face in lod.faces:
                for v in reversed(face):
                    out += struct.pack("<2f", *table[v])
        if not tagg("#EndOfFile#", 0):
            return False
        out += struct.pack("<f", resolution)
        return True

    def Create(self, path: PathLike, p3d_type: int = -1) -> int:
        """Same as :meth:`p3d_Create`."""
        return self.p3d_Create(path, p3d_type)

    def p3d_Create(self, path: PathLike, p3d_type: int = -1) -> int:
        """Write the loaded model to ``path`` (``.p3d`` appended when missing).

        ``p3d_type``: -1 keeps the current type, 1 writes SP3X LODs, 2 P3DM
        LODs, 0 each LOD in its own flavour.  Returns 0, 3 (cannot create),
        19 (string too long for SP3X), 20 (an MLOD cannot be written as that
        type; this leaves a header-only file behind).

        A binarised model is written back as ODOL; type 6 is the ODOL -> MLOD
        "origami" conversion.

        ``path`` may be a ``pbo_entry`` (``pbe_load_entry_from_file``): the
        model then goes through a temporary file into the entry and the
        result is 0, 1 (could not write) or 11 (entry did not load it).
"""
        if hasattr(path, "pbe_load_entry_from_file"):
            import tempfile
            fd, temp = tempfile.mkstemp(suffix=".p3d")
            os.close(fd)
            try:
                if self.p3d_Create(temp, p3d_type):
                    return 1
                return 0 if path.pbe_load_entry_from_file(temp) else 11
            finally:
                try:
                    os.remove(temp)
                except OSError:
                    pass
        path = os.fspath(path)
        target = self._type if p3d_type == -1 else p3d_type

        def action() -> int:
            n = self._n_lods
            if target <= 2 or target == 6:
                out = bytearray(b"MLOD" + struct.pack("<2I", 257, 2 if target == 6 else n))
            elif target == 41:
                out = bytearray(b"ODOL" + struct.pack("<2I", 10043, n))
            else:
                out = bytearray(b"ODOL" + struct.pack("<I", target))
                if target >= 75:
                    out += struct.pack("<2I", *self._encryption)
                if target == 55 or target >= 59:
                    out += struct.pack("<I", self._app_id)
                if target == 55 or target >= 58:
                    out += self._prefix.encode("latin-1") + b"\0"
                out += struct.pack("<I", n)
            rc = 0
            if self._odol is not None:
                if target <= 2 or target == 6:
                    rc = self._origami(out, target)
                else:
                    OdolWriter(target, self._dayz).write(out, self._odol)
            for lod in (self._lods if self._mlods is not None else ()):
                rc = _write_mlod_lod(out, lod, target) if 0 <= target <= 2 else 20
                if rc:
                    break
            if not rc and target == 1 and self._mlods is not None:
                raw = self._mlods.default_path.encode("latin-1")
                if len(raw) > 31:
                    rc = 19
                else:
                    out += raw.ljust(32, b"\0")
            try:
                with open(_add_ext(path, "p3d"), "wb") as fh:
                    fh.write(out)
            except OSError:
                return 3
            return rc
        return self._guard(path, action)
