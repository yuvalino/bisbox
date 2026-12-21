"""Private helpers for :mod:`bisbox.depbo.p3d`: binary reader, LZSS/LZO
decompression and the binarised (ODOL) model reader.

Nothing in here is part of the public API.
"""
from __future__ import annotations

import struct
from dataclasses import dataclass, field
from typing import Callable, List, Optional, Tuple

Vec3 = Tuple[float, float, float]

# ---------------------------------------------------------------------------
# error plumbing
# ---------------------------------------------------------------------------


class P3dError(Exception):
    """An engine error carrying a DeP3d return code."""

    def __init__(self, code: int, message: str = ""):
        super().__init__(message or f"p3d error {code}")
        self.code = code
        self.message = message


class P3dTextError(Exception):
    """An engine error with a text only: reported as ``"\\n<file>: <text>\\n"``, code 11."""


# ---------------------------------------------------------------------------
# reader
# ---------------------------------------------------------------------------

_U32 = struct.Struct("<I")
_I32 = struct.Struct("<i")
_U16 = struct.Struct("<H")
_F32 = struct.Struct("<f")
_V3 = struct.Struct("<3f")


def _faulty(data: bytes, pos: int, count: int) -> bool:
    """True when one of ``count`` floats is faulty: NaN, infinity or a value so
    small that the top seven exponent bits are clear (denormal-ish)."""
    for bits in struct.unpack_from("<%dI" % count, data, pos):
        mag = bits & 0x7FFFFFFF
        if mag and not bits & 0x7F000000:
            return True
        if mag >= 0x7F800000:
            return True
    return False


class Reader:
    """Little-endian cursor over an in-memory file."""

    __slots__ = ("data", "pos", "size")

    def __init__(self, data: bytes):
        self.data = data
        self.pos = 0
        self.size = len(data)

    # -- position helpers
    def eof(self) -> bool:
        return self.pos >= self.size

    def remaining(self) -> int:
        return self.size - self.pos

    def _need(self, n: int) -> int:
        p = self.pos
        if n < 0 or p + n > self.size:
            raise P3dError(12)
        self.pos = p + n
        return p

    def skip(self, n: int) -> None:
        self._need(n)

    def bytes(self, n: int) -> bytes:
        p = self._need(n)
        return self.data[p:p + n]

    # -- scalars
    def u8(self) -> int:
        return self.data[self._need(1)]

    def u16(self) -> int:
        return _U16.unpack_from(self.data, self._need(2))[0]

    def u32(self) -> int:
        return _U32.unpack_from(self.data, self._need(4))[0]

    def i32(self) -> int:
        return _I32.unpack_from(self.data, self._need(4))[0]

    def u64(self) -> int:
        return struct.unpack_from("<Q", self.data, self._need(8))[0]

    def f32(self, name: Optional[str] = None) -> float:
        p = self._need(4)
        if name is not None and _faulty(self.data, p, 1):
            raise P3dError(1, f"{name} is not a float\r\n")
        return _F32.unpack_from(self.data, p)[0]

    def bool8(self, name: Optional[str] = None) -> bool:
        # (bools are not range checked: a byte other than 0 and 1 is kept as
        # it is, and written back as that)
        value = self.u8()
        return value if value > 1 else bool(value)

    def vec3(self, name: Optional[str] = None) -> Vec3:
        p = self._need(12)
        if name is not None and _faulty(self.data, p, 3):
            raise P3dError(1, f"{name} is not a float\r\n")
        return _V3.unpack_from(self.data, p)

    def floats(self, n: int) -> Tuple[float, ...]:
        return struct.unpack_from(f"<{n}f", self.data, self._need(4 * n))

    def asciiz(self) -> str:
        end = self.data.find(b"\0", self.pos)
        if end < 0:
            raise P3dError(12)
        raw = self.data[self.pos:end]
        self.pos = end + 1
        return raw.decode("latin-1")

    def fixed_str(self, n: int) -> str:
        raw = self.bytes(n)
        return raw.split(b"\0", 1)[0].decode("latin-1")

    def mime(self) -> str:
        return self.bytes(4).decode("latin-1")


# ---------------------------------------------------------------------------
# decompression
# ---------------------------------------------------------------------------


def lzss_decompress(data: bytes, pos: int, out_len: int) -> Tuple[bytes, int]:
    """BIS LZSS.  Returns ``(payload, bytes consumed incl. the 4 byte checksum)``."""
    out = bytearray()
    ip = pos
    n = len(data)
    try:
        while len(out) < out_len:
            flags = data[ip]
            ip += 1
            for _ in range(8):
                if len(out) >= out_len:
                    break
                if flags & 1:
                    out.append(data[ip])
                    ip += 1
                else:
                    b1 = data[ip]
                    b2 = data[ip + 1]
                    ip += 2
                    length = (b2 & 0x0F) + 3
                    offset = b1 + ((b2 & 0xF0) << 4)
                    if offset == 0:
                        raise P3dTextError("lzss compression error")
                    length = min(length, out_len - len(out))
                    start = len(out) - offset
                    for i in range(length):
                        src = start + i
                        out.append(0x20 if src < 0 else out[src])
                flags >>= 1
    except IndexError:
        raise P3dTextError("lzss compression error") from None
    if ip + 4 > n:
        raise P3dTextError("lzss compression error")
    want = _U32.unpack_from(data, ip)[0]
    unsigned_sum = sum(out) & 0xFFFFFFFF
    if unsigned_sum != want:
        signed_sum = sum(b - 256 if b > 127 else b for b in out) & 0xFFFFFFFF
        if signed_sum != want:
            raise P3dTextError("lzss compression error")
    return bytes(out), ip + 4 - pos


def lzo1x_decompress(data: bytes, pos: int, out_len: int) -> Tuple[bytes, int]:
    """LZO1X block decoder.  Returns ``(payload, bytes consumed)``."""
    out = bytearray()
    ip = pos

    def copy_match(dist: int, length: int) -> None:
        start = len(out) - dist
        if start < 0 or dist <= 0:
            raise P3dTextError("lzo compression error")
        if dist >= length:
            out.extend(out[start:start + length])
        else:
            for i in range(length):
                out.append(out[start + i])

    try:
        t = data[ip]
        # state: 0 = expect a literal-run/match token, 1 = just copied a long
        # literal run, 2 = just copied 1..3 trailing literals
        state = 0
        if t > 17:
            ip += 1
            t -= 17
            if t < 4:
                out.extend(data[ip:ip + t])
                ip += t
                state = 2
            else:
                out.extend(data[ip:ip + t])
                ip += t
                state = 1
        while True:
            t = data[ip]
            ip += 1
            if t < 16:
                if state == 0:
                    # literal run
                    if t == 0:
                        while data[ip] == 0:
                            t += 255
                            ip += 1
                        t += 15 + data[ip]
                        ip += 1
                    t += 3
                    out.extend(data[ip:ip + t])
                    ip += t
                    state = 1
                    continue
                if state == 1:
                    dist = 0x801 + (t >> 2) + (data[ip] << 2)
                    ip += 1
                    copy_match(dist, 3)
                else:
                    dist = 1 + (t >> 2) + (data[ip] << 2)
                    ip += 1
                    copy_match(dist, 2)
            elif t >= 64:
                dist = 1 + ((t >> 2) & 7) + (data[ip] << 3)
                ip += 1
                copy_match(dist, (t >> 5) + 1)
            elif t >= 32:
                length = t & 31
                if length == 0:
                    while data[ip] == 0:
                        length += 255
                        ip += 1
                    length += 31 + data[ip]
                    ip += 1
                dist = 1 + ((data[ip] | (data[ip + 1] << 8)) >> 2)
                ip += 2
                copy_match(dist, length + 2)
            else:  # 16..31
                dist = (t & 8) << 11
                length = t & 7
                if length == 0:
                    while data[ip] == 0:
                        length += 255
                        ip += 1
                    length += 7 + data[ip]
                    ip += 1
                dist += (data[ip] | (data[ip + 1] << 8)) >> 2
                ip += 2
                if dist == 0:
                    break  # end of stream marker
                copy_match(dist + 0x4000, length + 2)
            # trailing literals encoded in the low two bits of the previous byte
            t = data[ip - 2] & 3
            if t:
                out.extend(data[ip:ip + t])
                ip += t
                state = 2
            else:
                state = 0
    except IndexError:
        raise P3dTextError("lzo compression error") from None
    if len(out) != out_len or ip > len(data):
        raise P3dTextError("lzo compression error")
    return bytes(out), ip - pos


# compressed-array flag bits (see read_array)
CA_LZO = 0x01
CA_LZSS = 0x02
CA_COUNT_LONG = 0x20
CA_COUNT_SHORT = 0x40
CA_FILL = 0x80
CA_EXPLICIT = 0x800


def read_array(r: Reader, elsize: int, flags: int, count: int = 0) -> Tuple[bytes, int]:
    """The all-purpose array reader.  Returns ``(raw bytes, count)``."""
    if flags & CA_COUNT_SHORT:
        count = r.u16()
    if flags & CA_COUNT_LONG:
        count = r.i32() & 0xFFFFFFFFFFFFFFFF      # sign extended, then used unsigned
    if (flags & 3) and (flags & CA_FILL):
        fill = r.u8()
        if fill:
            if fill != 1:
                raise P3dTextError("compressed array: fill byte not zero or 1")
            if not count:
                return b"", 0
            if elsize * count >= 0x80000000:
                raise P3dError(2)
            return r.bytes(elsize) * count, count
    if not count:
        return b"", 0
    size = elsize * count
    compressed = False
    if flags & CA_EXPLICIT:
        b = r.u8()
        if b:
            if b != 2:
                raise P3dTextError("internal error:v64 compression flag")
            compressed = True
    elif (flags & 0xF) and size >= 0x400:
        compressed = True
    if not compressed:
        return r.bytes(size), count
    if size >= 0x80000000:
        raise P3dError(2)       # the output buffer cannot be allocated
    if flags & CA_LZO:
        out, used = lzo1x_decompress(r.data, r.pos, size)
    elif flags & CA_LZSS:
        out, used = lzss_decompress(r.data, r.pos, size)
    else:
        raise P3dTextError("unknown compression type")
    r.skip(used)
    return out, count


def _unpack(fmt: str, raw: bytes, count: int):
    return list(struct.unpack(f"<{count}{fmt}", raw)) if count else []


def _vec3s(raw: bytes, count: int) -> List[Vec3]:
    return [t for t in struct.iter_unpack("<3f", raw)] if count else []


MAP_TYPE_NAMES = (
    "tree", "small tree", "bush", "building", "house", "forest border (ofp only)",
    "forest triangle (ofp only)", "forest square (ofp only)", "church", "chapel", "cross",
    "rock", "bunker", "fortress", "fountain", "view-tower", "lighthouse", "quay",
    "fuelstation", "hospital", "fence", "wall", "hide", "busstop", "road", "forest squares",
    "transmitter", "stack", "ruin", "tourism", "watertower", "track", "main road",
    "rock squares", "power lines", "railway", "powersolar/dayz icon1",
    "powerwave/dayz ship_medium_front", "powerwind/dayz icon3",
    "shipwreck/dayz trailsign_wolf", "town/dayz monument", "new rock squares/dayz pump",
    "new forest squares/dayz policestation", "new new forest squares or dayzstore", "river",
)

_SB_SOURCE_NAMES = ("SBS0_Visual", "SBS1_ShadowVolume", "SBS2_Explicit", "SBS3_None", "visualex")

_FLT_MAX = 3.4028234663852886e38


class MinMaxVectors:
    """An axis aligned box held as ``min``/``max`` vectors."""

    __slots__ = ("min", "max")

    def __init__(self, vmin: Optional[Vec3] = None, vmax: Optional[Vec3] = None):
        # an empty box starts with min = FLT_MAX, max = -125.0
        self.min: Vec3 = tuple(vmin) if vmin is not None else (_FLT_MAX,) * 3
        self.max: Vec3 = tuple(vmax) if vmax is not None else (-125.0,) * 3

    def SetMinMax(self, v: Vec3) -> None:
        """Grow the box to include point ``v``."""
        self.min = (min(self.min[0], v[0]), min(self.min[1], v[1]), min(self.min[2], v[2]))
        self.max = (max(self.max[0], v[0]), max(self.max[1], v[1]), max(self.max[2], v[2]))

    def get_dimensions(self) -> Tuple[float, float]:
        """The footprint ``(x extent, z extent)``."""
        return (self.max[0] - self.min[0], self.max[2] - self.min[2])

    def rw(self, reading: bool, io, name: Optional[str] = None) -> "MinMaxVectors":
        """Read (``reading``) or write the 24 byte box from/to a binary stream.

        ``io`` is anything with ``read(n)`` / ``write(bytes)``.  A named read
        checks that all six floats are finite.
        """
        if reading:
            raw = io.read(24)
            if len(raw) != 24:
                raise P3dError(12)
            v = struct.unpack("<6f", raw)
            if _faulty(raw, 0, 6):
                raise P3dError(1, f"{name or ''} is not a float\r\n")
            self.min, self.max = v[:3], v[3:]
        else:
            io.write(struct.pack("<6f", *self.min, *self.max))
        return self

    def __iter__(self):
        yield self.min
        yield self.max

    def __eq__(self, other):
        return (isinstance(other, MinMaxVectors)
                and tuple(self.min) == tuple(other.min) and tuple(self.max) == tuple(other.max))

    def __repr__(self):
        return f"MinMaxVectors(min={self.min!r}, max={self.max!r})"


# ---------------------------------------------------------------------------
# ODOL data model
# ---------------------------------------------------------------------------


@dataclass
class OdolSkeletonBone:
    name: str
    parent: str


@dataclass
class OdolSkeleton:
    name: str = ""
    is_discrete: bool = False
    bones: List[OdolSkeletonBone] = field(default_factory=list)
    pivots_name_obsolete: int = 0


@dataclass
class OdolAnimClass:
    type: int
    name: str
    source: str
    data: bytes
    min_value: float = 0.0
    max_value: float = 0.0
    min_phase: float = 0.0
    max_phase: float = 0.0
    source_address: int = 0
    anim_period: float = 0.0     # v56+
    init_phase: float = 0.0      # v56+
    wide: bool = False           # v56+ record layout

    @property
    def params(self) -> bytes:
        """The type specific tail (angles, offsets, hide value, ...)."""
        return self.data[28 if self.wide else 20:]


@dataclass
class OdolAnimBone:
    bone_index: int
    axis_pos: Optional[Vec3] = None
    axis_dir: Optional[Vec3] = None


@dataclass
class OdolAnimations:
    classes: List[OdolAnimClass] = field(default_factory=list)
    #: per resolution, per skeleton bone: indices of the animation classes
    bones2anims: List[List[List[int]]] = field(default_factory=list)
    #: per resolution, per animation class
    anims2bones: List[List[OdolAnimBone]] = field(default_factory=list)


@dataclass
class OdolStageTexture:
    filter: int
    texture: str
    stage_id: int
    use_world_env_map: bool = False


@dataclass
class OdolMaterial:
    name: str = ""
    type: int = 0
    emissive: Tuple[float, ...] = ()
    ambient: Tuple[float, ...] = ()
    diffuse: Tuple[float, ...] = ()
    forced_diffuse: Tuple[float, ...] = ()
    specular: Tuple[float, ...] = ()
    specular2: Tuple[float, ...] = ()
    specular_power: float = 0.0
    pixel_shader: int = 0
    vertex_shader: int = 0
    main_light: int = 0
    fog_mode: int = 0
    surface_file: str = ""
    n_render_flags: int = 0
    render_flags: int = 0
    stage_textures: List[OdolStageTexture] = field(default_factory=list)
    stage_transforms: List[bytes] = field(default_factory=list)
    #: stage_textures followed by the trailing "dummy" stage (type >= 10)
    all_stages: List[OdolStageTexture] = field(default_factory=list)
    dayz: dict = field(default_factory=dict)


@dataclass
class LodProxy:
    name: str
    transform: Tuple[float, ...]
    sequence_id: int
    named_selection_index: int
    bone_index: int = -1
    section_index: int = -1

    def prx_get_bounds(self) -> None:
        """Always returns None."""
        return None


@dataclass
class OdolSection:
    face_lower_index: int = 0
    face_upper_index: int = 0
    min_bone_index: int = 0
    bones_count: int = 0
    common_points_user_value: int = 0
    common_texture_index: int = 0
    common_face_flags: int = 0
    material_index: int = -1
    material_byte: int = 0
    area_over_tex: List[float] = field(default_factory=list)
    v67_data: bytes = b""


@dataclass
class LodNamedSelection:
    name: str = ""
    faces: List[int] = field(default_factory=list)
    always0: int = 0
    v7_longs: List[int] = field(default_factory=list)
    is_sectional: bool = False
    sections: List[int] = field(default_factory=list)
    vertices: List[int] = field(default_factory=list)
    weights: bytes = b""

    def ns_get_face_indices(self, p3d_type: int = 0) -> List[int]:
        """Indices of the faces in the selection."""
        return self.faces

    def ns_get_point_indices(self, p3d_type: int = 0) -> List[int]:
        """Indices of the vertices in the selection."""
        return self.vertices

    def ns_get_section_indices(self) -> List[int]:
        """Indices of the sections the selection covers."""
        return self.sections

    def ns_get_texture_weights(self) -> bytes:
        """Per-vertex selection weights (one byte each)."""
        return self.weights

    def ns_get_v7_longs(self) -> List[int]:
        """Extra index table only present in ODOL v7."""
        return self.v7_longs


@dataclass
class OdolFrame:
    time: float
    points: List[Vec3]


@dataclass
class OdolUVSet:
    min_u: float = 0.0
    min_v: float = 0.0
    max_u: float = 0.0
    max_v: float = 0.0
    raw: bytes = b""
    count: int = 0
    packed: bool = False
    header: bytes = b""           # the four range floats, bit exact

    def coords(self) -> List[Tuple[float, float]]:
        """Decoded (u, v) pairs."""
        if not self.count:
            return []
        if not self.packed:
            return [t for t in struct.iter_unpack("<2f", self.raw)]
        # single precision arithmetic, step by step
        n = 2 * self.count
        rnd = struct.Struct("<%df" % n)
        su = _F32.unpack(_F32.pack(self.max_u - self.min_u))[0] / 65536.0
        sv = _F32.unpack(_F32.pack(self.max_v - self.min_v))[0] / 65536.0
        raw = struct.unpack("<%dh" % n, self.raw)
        scaled = [(x + 32767) * (sv if i & 1 else su) for i, x in enumerate(raw)]
        scaled = rnd.unpack(rnd.pack(*scaled))
        mins = (self.min_u, self.min_v)
        out = rnd.unpack(rnd.pack(*[x + mins[i & 1] for i, x in enumerate(scaled)]))
        return list(zip(out[0::2], out[1::2]))


def unpack_normal(packed: int) -> Vec3:
    """Decode a 10:10:10 packed normal (ODOL >= 45)."""
    def comp(v: int) -> int:
        v &= 0x3FF
        return v - 1024 if v > 511 else v
    k = -1.0 / 511.0
    x, y, z = comp(packed), comp(packed >> 10), comp(packed >> 20)
    # (zero x and y stay +0.0; z is only filled in when x is non-zero, and
    # is then -0.0 for a zero component)
    return (x * k if x else 0.0, y * k if y else 0.0, z * k if x else 0.0)


@dataclass
class OdolLod:
    index: int = 0                 # logical index into the resolutions table
    resolution: float = 0.0
    version: int = 0
    proxies: List[LodProxy] = field(default_factory=list)
    items: List[int] = field(default_factory=list)
    bone_links: List[List[int]] = field(default_factory=list)
    vertex_count: int = 0
    face_area: float = 0.0
    face_area_raw: int = 0           # the same word, bit exact
    hints: int = 0
    bbox_min: Vec3 = (0.0, 0.0, 0.0)
    bbox_max: Vec3 = (0.0, 0.0, 0.0)
    bcenter: Vec3 = (0.0, 0.0, 0.0)
    bradius: float = 0.0
    textures: List[str] = field(default_factory=list)
    materials: List[OdolMaterial] = field(default_factory=list)
    point_to_vertex: List[int] = field(default_factory=list)
    vertex_to_point: List[int] = field(default_factory=list)
    face_alloc_size: int = 0
    faces: List[Tuple[int, ...]] = field(default_factory=list)
    n_triangles: int = 0
    n_quads: int = 0
    sections: List[OdolSection] = field(default_factory=list)
    named_selections: List[LodNamedSelection] = field(default_factory=list)
    properties: List[Tuple[str, str]] = field(default_factory=list)
    frames: List[OdolFrame] = field(default_factory=list)
    icon_color: int = 0
    selected_color: int = 0
    special: int = 0
    vertex_bone_ref_is_simple: int = 0
    vertex_table_size: int = 0
    clip_flags: List[int] = field(default_factory=list)
    uv_sets: List[OdolUVSet] = field(default_factory=list)
    points: List[Vec3] = field(default_factory=list)
    normals: List[Vec3] = field(default_factory=list)
    points_raw: bytes = b""          # the stored tables, bit exact
    normals_raw: bytes = b""
    minmax_raw: bytes = b""
    minmax_count: int = 0
    vertex_bone_refs: bytes = b""
    neighbor_bone_refs: bytes = b""
    end_zero: int = 0
    end_bool: bool = False


@dataclass
class OdolFaceIndicator:
    use_default: bool = True
    face_count: int = 0
    data: bytes = b""


@dataclass
class ModelInfo:
    index: int = 0
    mem_lod_sphere: float = 0.0
    geo_lod_sphere: float = 0.0
    remarks: int = 0
    and_hints: int = 0
    or_hints: int = 0
    aiming_center: Vec3 = (0.0, 0.0, 0.0)
    map_icon_color: int = 0
    map_selected_color: int = 0
    view_density: float = 0.0
    bbox_min: Vec3 = (0.0, 0.0, 0.0)
    bbox_max: Vec3 = (0.0, 0.0, 0.0)
    lod_density_coef: float = 0.0
    draw_importance: float = 0.0
    #: only stored from v52 on; older files keep the "empty box" defaults
    bbox_visual_min: Vec3 = (_FLT_MAX, _FLT_MAX, _FLT_MAX)
    bbox_visual_max: Vec3 = (-125.0, -125.0, -125.0)
    bounding_center: Vec3 = (0.0, 0.0, 0.0)
    geometry_center: Vec3 = (0.0, 0.0, 0.0)
    center_of_mass: Vec3 = (0.0, 0.0, 0.0)
    inv_inertia: Tuple[float, ...] = ()
    auto_center: bool = False
    lock_auto_center: bool = False
    can_occlude: bool = False
    can_be_occluded: bool = False
    disable_cover: bool = False
    thermal: Tuple[float, ...] = ()
    #: DayZ: the raw word in front of the thermal block; it is the
    #: ``drawimportance`` float (``draw_importance`` is filled from it for 55/56)
    thermal_extra: int = 0
    min_lod: int = 0                  #: DayZ 1.30 (56): the ``minLOD`` property
    force_not_alpha_model: bool = False
    sb_source: int = 0
    prefer_shadow_volume: bool = False
    shadow_offset: float = 0.0
    animated: bool = False
    skeleton: OdolSkeleton = field(default_factory=OdolSkeleton)
    map_type: int = 0
    mass_array: List[float] = field(default_factory=list)
    mass: float = 0.0
    inv_mass: float = 0.0
    armor: float = 0.0
    inv_armor: float = 0.0
    explosion_shielding: float = 0.0
    byte_indices: bytes = b""
    min_shadow: int = 0
    can_blend: bool = False
    class_type: str = ""
    destruct_type: str = ""
    frequent: bool = False
    avoid_grass_update: bool = False  #: DayZ 1.29+ (55, 56): ``avoidGrassUpdate``
    always0: int = 0
    preferred_shadow_lods: List[Tuple[int, int, int]] = field(default_factory=list)

    def p3dinfo_get_bounding_box_visual_minmax(self) -> "MinMaxVectors":
        return MinMaxVectors(self.bbox_visual_min, self.bbox_visual_max)

    def p3dinfo_get_byte_indices_table(self) -> List[int]:
        """The special-LOD index bytes (255 = absent)."""
        return list(self.byte_indices)

    def p3dinfo_get_density_coefficient(self) -> float:
        return self.lod_density_coef

    def p3dinfo_get_draw_importance(self) -> float:
        return self.draw_importance

    def p3dinfo_get_explosion_shielding(self) -> float:
        return self.explosion_shielding

    def p3dinfo_get_mapinfo_type_str(self) -> str:
        if 0 <= self.map_type < len(MAP_TYPE_NAMES):
            return MAP_TYPE_NAMES[self.map_type]
        return "unknown"

    def p3dinfo_get_source_str(self) -> str:
        """Name of the shadow buffer source."""
        if 0 <= self.sb_source < len(_SB_SOURCE_NAMES):
            return _SB_SOURCE_NAMES[self.sb_source]
        return "unknown"


@dataclass
class OdolModel:
    version: int = 0
    dayz: bool = False            #: DayZ lineage (53..56)
    resolutions: List[float] = field(default_factory=list)
    info: ModelInfo = field(default_factory=ModelInfo)
    has_anims: bool = False
    animations: OdolAnimations = field(default_factory=OdolAnimations)
    lod_start: List[int] = field(default_factory=list)
    lod_end: List[int] = field(default_factory=list)
    face_indicators: List[OdolFaceIndicator] = field(default_factory=list)
    lods: List[OdolLod] = field(default_factory=list)   # physical (file) order
    residue: bytes = b""
    undecodable: int = 0


#: versions that only DayZ uses (56 is shared: see OdolReader._is_dayz_56)
_DAYZ = (53, 54, 55)
_KNOWN_MATERIAL_TYPES = (9, 10, 11, 13, 15, 16, 18, 19, 20)
_TEXTURE_EXTS = (".paa", ".pac")

WarnFn = Callable[[int, str], None]
MsgFn = Callable[[str], None]


class OdolReader:
    """Reads everything after the ``ODOL`` header for versions 40 and up."""

    def __init__(self, r: Reader, version: int, n_lods: int,
                 warn: WarnFn, errmsg: MsgFn, add_common_error: Callable[[int], None],
                 dayz: Optional[bool] = None):
        self.r = r
        self.version = version
        #: DayZ lineage (53, 54, 55 and the DayZ flavour of 56)
        self.dayz = (version in _DAYZ) if dayz is None else bool(dayz)
        #: DayZ 1.29 / 1.30 (55, 56): values the older formats refuse as
        #: unknown are taken as plain data
        self.recent_dayz = self.dayz and version >= 55
        self.n_lods = n_lods
        self.warn = warn
        self.errmsg = errmsg
        self.add_common_error = add_common_error
        self._probing = False
        if version < 64:
            self.flags = CA_COUNT_LONG | (CA_LZSS if version <= 43 else CA_LZO)
        else:
            self.flags = CA_EXPLICIT | CA_COUNT_LONG | CA_LZO
        if dayz is None and version == 56:
            self.dayz = self._is_dayz_56()
            self.recent_dayz = self.dayz

    # -- top level ---------------------------------------------------------
    def _is_dayz_56(self) -> bool:
        """Tell the two formats stamped ``ODOL 56`` apart.

        DayZ 1.30 re-used the number of an early Arma 3 format.  Their headers
        are identical, but the model info differs in size, so only the right
        layout brings the reader to a LOD address table that describes the
        file: the first LOD starts right behind the tables and the last one
        ends with the file.  The DayZ layout is tried; a miss means Arma.
        """
        r = self.r
        start = r.pos
        callbacks = (self.warn, self.errmsg, self.add_common_error)
        self.warn = self.errmsg = self.add_common_error = lambda *args: None
        self.dayz = self._probing = True
        try:
            m = OdolModel(version=self.version)
            if self._prologue(m):
                return False
            if not self.n_lods:
                return r.eof()
            return (min(m.lod_start) == r.pos and max(m.lod_end) == len(r.data)
                    and all(a < b for a, b in zip(m.lod_start, m.lod_end)))
        except (P3dError, P3dTextError, struct.error, IndexError, ValueError):
            return False
        finally:
            r.pos = start
            self._probing = False
            self.warn, self.errmsg, self.add_common_error = callbacks

    def read(self) -> Tuple[int, OdolModel]:
        r, ver, n = self.r, self.version, self.n_lods
        m = OdolModel(version=ver, dayz=self.dayz)
        rc = self._prologue(m)
        if rc:
            return rc, m
        done = 0
        while done < n:
            try:
                j = m.lod_start.index(r.pos)
            except ValueError:
                break
            lod = OdolLod(index=j, resolution=m.resolutions[j], version=ver)
            m.lods.append(lod)
            rc = self._lod(lod)
            if rc:
                return rc, m
            done += 1
        if ver < 55 or self.dayz:
            if not r.eof():
                self.errmsg("%d bytes\n" % r.remaining())
                return 7, m
        else:
            # (these files end with a few more bytes; having none is an error)
            if r.eof():
                raise P3dError(12)
            m.residue = r.data[r.pos:]
        return 0, m

    def _prologue(self, m: OdolModel) -> int:
        """Everything in front of the first LOD."""
        r, ver, n = self.r, self.version, self.n_lods
        if n:
            m.resolutions = list(r.floats(n))
            if _faulty(r.data, r.pos - 4 * n, n):
                raise P3dError(1, "lod Resolution is not a float\r\n")
        rc = self._model_info(m.info)
        if rc:
            return rc
        m.has_anims = r.bool8("Animations.exist")
        if m.has_anims:
            self._animations(m.animations)
        if n:
            m.lod_start = list(struct.unpack(f"<{n}I", r.bytes(4 * n)))
            m.lod_end = list(struct.unpack(f"<{n}I", r.bytes(4 * n)))
            use_default = r.bytes(n)
            extra = 21 if ver >= 52 else 13
            for i in range(n):
                fi = OdolFaceIndicator(use_default=bool(use_default[i]))
                if not fi.use_default:
                    fi.face_count = r.u32()
                    fi.data = r.bytes(extra)
                m.face_indicators.append(fi)
        return 0

    # -- model info --------------------------------------------------------
    def _model_info(self, mi: ModelInfo) -> int:
        r, ver = self.r, self.version
        mi.index = r.u32()
        mi.mem_lod_sphere = r.f32("ModelInfo.MemSphere")
        mi.geo_lod_sphere = r.f32("ModelInfo.geo_sphere")
        mi.remarks = r.u32()
        mi.and_hints = r.u32()
        mi.or_hints = r.u32()
        mi.aiming_center = r.vec3("ModelInfo.geo offset")
        mi.map_icon_color = r.u32()
        mi.map_selected_color = r.u32()
        mi.view_density = r.f32("ModelInfo.view_density")
        mi.bbox_min = r.vec3("ModelInfo.bounding_box")
        mi.bbox_max = r.vec3("ModelInfo.bounding_box")
        if ver >= 70:
            mi.lod_density_coef = r.f32("ModelInfo.v70_lodDensityCoef")
        if ver >= 71:
            mi.draw_importance = r.f32("ModelInfo.v71_drawImportance")
        if ver >= 52:
            mi.bbox_visual_min = r.vec3("ModelInfo.visual_bounds")
            mi.bbox_visual_max = r.vec3("ModelInfo.visual_bounds")
        mi.bounding_center = r.vec3("ModelInfo.boundingCenter")
        mi.geometry_center = r.vec3("ModelInfo.geometryCenter")
        mi.center_of_mass = r.vec3("ModelInfo.centerOfMass")
        mi.inv_inertia = r.vec3("") + r.vec3("") + r.vec3("")
        mi.auto_center = r.bool8("ModelInfo.AutoCenter")
        mi.lock_auto_center = r.bool8("ModelInfo.lockAutoCenter")
        mi.can_occlude = r.bool8("ModelInfo.canOcclude")
        mi.can_be_occluded = r.bool8("ModelInfo.canBeOccluded")
        if self.dayz or ver >= 73:
            mi.disable_cover = r.bool8("ModelInfo.disableCover")
        if ver >= 41:
            if self.dayz:
                # the "drawimportance" property (1.0 when absent), as a float
                mi.thermal_extra = r.u32()
                if self.recent_dayz:
                    mi.draw_importance = _F32.unpack(_U32.pack(mi.thermal_extra))[0]
                if ver >= 56:
                    mi.min_lod = r.i32()            # the "minLOD" property
            mi.thermal = (r.f32(), r.f32(), r.f32("ModelInfo.afMax"), r.f32("ModelInfo.mfMax"),
                          r.f32("ModelInfo.mFact"), r.f32("ModelInfo.tBody"))
        mi.force_not_alpha_model = r.bool8("ModelInfo.forceNotAlphaModel")
        mi.sb_source = r.u32()
        if mi.sb_source > 4:
            raise P3dTextError("modelinfo: sbsource out of range")
        mi.prefer_shadow_volume = r.bool8("ModelInfo.prefershadowvolume")
        if ver >= 48:
            mi.shadow_offset = r.f32("ModelInfo.shadowOffset")
        mi.animated = r.bool8("ModelInfo.allowAnimation")
        self._skeleton(mi.skeleton)
        mi.map_type = r.u8()
        if mi.map_type > 44:
            self.warn(0x2000, "modelinfo.maptype = %d is unknown" % mi.map_type)
        raw, cnt = read_array(r, 4, self.flags)
        mi.mass_array = _unpack("f", raw, cnt)
        mi.mass = r.f32("ModelInfo.Mass")
        mi.inv_mass = r.f32("ModelInfo.p3dinfo_invMass")
        mi.armor = r.f32("ModelInfo.Armor")
        mi.inv_armor = r.f32("ModelInfo.invArmor")
        n_idx = 12
        if ver >= 72:
            mi.explosion_shielding = r.f32("ModelInfo.explosionshielding")
            n_idx = 14
        elif ver >= 56:
            n_idx = 14
        if self.dayz and ver >= 54:
            n_idx = 13
        mi.byte_indices = r.bytes(n_idx)
        mi.min_shadow = r.u32()
        mi.can_blend = r.bool8("ModelInfo.canBlend")
        mi.class_type = r.asciiz()
        mi.destruct_type = r.asciiz()
        mi.frequent = r.bool8("ModelInfo.frequent")
        if self.dayz and ver >= 55:
            mi.avoid_grass_update = r.bool8("ModelInfo.avoidGrassUpdate")
        mi.always0 = r.u32()
        if mi.always0 and not self._probing:
            self.errmsg("\r\nnon zero in modelinfo\r\n")
            return 13
        if ver >= 58 and not self.dayz and self.n_lods:
            raw = r.bytes(12 * self.n_lods)
            mi.preferred_shadow_lods = [t for t in struct.iter_unpack("<3i", raw)]
        return 0

    def _skeleton(self, sk: OdolSkeleton) -> None:
        r = self.r
        sk.name = r.asciiz()
        if not sk.name:
            return
        sk.is_discrete = r.bool8("Skeleton.discrete")
        for _ in range(r.u32()):
            name = r.asciiz()
            parent = r.asciiz()
            sk.bones.append(OdolSkeletonBone(name, parent))
        if self.version >= 43:
            sk.pivots_name_obsolete = r.u8()
            if sk.pivots_name_obsolete:
                raise P3dTextError("Skeleton 'always zero' is not")

    # -- animations --------------------------------------------------------
    def _animations(self, an: OdolAnimations) -> None:
        r, ver = self.r, self.version
        wide = ver >= 56 and not self.dayz
        for _ in range(r.i32()):
            typ = r.u32()
            name = r.asciiz()
            source = r.asciiz()
            if typ == 8:
                size = 60 if wide else 52
            elif typ == 9:
                size = 36 if wide else 24
            else:
                size = 36 if wide else 28
            data = r.bytes(size)
            ac = OdolAnimClass(typ, name, source, data, wide=wide)
            ac.min_value, ac.max_value, ac.min_phase, ac.max_phase = struct.unpack_from("<4f", data)
            if wide:
                ac.anim_period, ac.init_phase, ac.source_address = struct.unpack_from("<2fI", data, 16)
            else:
                ac.source_address = struct.unpack_from("<I", data, 16)[0]
            an.classes.append(ac)
        for _ in range(r.u32()):
            bones = []
            for _ in range(r.u32()):
                raw, cnt = read_array(r, 4, CA_COUNT_LONG)
                bones.append(_unpack("I", raw, cnt))
            an.bones2anims.append(bones)
        for _ in range(self.n_lods):
            row = []
            for ac in an.classes:
                idx = r.i32()
                ab = OdolAnimBone(idx)
                if idx != -1 and ac.type < 8:
                    ab.axis_pos = r.vec3()
                    ab.axis_dir = r.vec3()
                row.append(ab)
            an.anims2bones.append(row)

    # -- one LOD -----------------------------------------------------------
    def _lod(self, lod: OdolLod) -> int:
        r, ver, flags = self.r, self.version, self.flags
        for _ in range(r.i32()):
            name = r.asciiz()
            transform = r.floats(12)
            seq = r.u32()
            nsi = r.u32()
            bone = r.i32()
            sect = r.i32()
            lod.proxies.append(LodProxy(name, transform, seq, nsi, bone, sect))
        raw, cnt = read_array(r, 4, CA_COUNT_LONG)
        lod.items = _unpack("I", raw, cnt)
        for _ in range(r.i32()):
            raw, cnt = read_array(r, 4, CA_COUNT_LONG)
            lod.bone_links.append(_unpack("I", raw, cnt))
        if ver == 50:
            lod.vertex_count = r.u32()
        elif ver >= 52:
            lod.vertex_count = r.u32()
            lod.face_area_raw = r.u32()
            lod.face_area = _F32.unpack(_U32.pack(lod.face_area_raw))[0]
        else:
            raw, cnt = read_array(r, 4, flags | CA_FILL)
            lod.clip_flags = _unpack("I", raw, cnt)
            lod.vertex_count = cnt
        lod.hints = r.u64()
        lod.bbox_min = r.vec3("vertex bounds")
        lod.bbox_max = r.vec3("vertex bounds")
        lod.bcenter = r.vec3("auto centre pos")
        lod.bradius = r.f32("odol sphere")
        for _ in range(r.i32()):
            lod.textures.append(r.asciiz())
        for _ in range(r.u32()):
            mat = OdolMaterial()
            lod.materials.append(mat)
            if not self._material(mat):
                return 42
        # edges
        if self.dayz:
            if r.i32() or r.i32():
                raise P3dTextError("edges not used in dayz\n")
        else:
            es, fmt = (2, "H") if ver < 69 else (4, "I")
            raw, cnt = read_array(r, es, flags)
            lod.point_to_vertex = _unpack(fmt, raw, cnt)
            raw, cnt = read_array(r, es, flags)
            lod.vertex_to_point = _unpack(fmt, raw, cnt)
        # faces
        n_faces = r.i32()
        lod.face_alloc_size = r.u32()
        if r.u16():
            raise P3dTextError("face struct short is non-zero")
        wide = ver >= 69
        data = r.data
        pos = r.pos
        faces = lod.faces
        try:
            for _ in range(n_faces):
                nv = data[pos]
                pos += 1
                if nv == 3:
                    lod.n_triangles += 1
                elif nv == 4:
                    lod.n_quads += 1
                else:
                    r.pos = pos
                    raise P3dError(1, "\nbad facetype is %d. Needs to be either a 3(triangle), "
                                      "or 4(square)\n" % nv)
                if wide:
                    faces.append(struct.unpack_from("<%dI" % nv, data, pos))
                    pos += 4 * nv
                else:
                    faces.append(struct.unpack_from("<%dH" % nv, data, pos))
                    pos += 2 * nv
        except (struct.error, IndexError):
            raise P3dError(12) from None
        r.pos = pos
        # sections
        for _ in range(r.i32()):
            s = OdolSection()
            (s.face_lower_index, s.face_upper_index, s.min_bone_index, s.bones_count,
             s.common_points_user_value, s.common_texture_index, s.common_face_flags,
             s.material_index) = struct.unpack("<5IhIi", r.bytes(30))
            if s.material_index == -1:
                s.material_byte = r.u8()
            raw, cnt = read_array(r, 4, CA_COUNT_LONG)
            if cnt != 2:
                raise P3dTextError("section resolution not 2")
            s.area_over_tex = _unpack("f", raw, cnt)
            if ver >= 67:
                s.v67_data, _ = read_array(r, 44, CA_COUNT_LONG)
            lod.sections.append(s)
        # named selections
        idx_es, idx_fmt = (2, "H") if ver < 69 else (4, "I")
        for _ in range(r.i32()):
            ns = LodNamedSelection()
            ns.name = r.asciiz()
            if ns.name.endswith(" "):
                self.add_common_error(1)
                self.warn(4096, "indexed lod %d: Named selection '%s' has trailing space(s)"
                          % (lod.index, ns.name))
                ns.name = ns.name.strip(" ")
            raw, cnt = read_array(r, idx_es, flags)
            ns.faces = _unpack(idx_fmt, raw, cnt)
            ns.always0 = r.u32()
            ns.is_sectional = r.bool8()
            raw, cnt = read_array(r, 4, flags)
            ns.sections = _unpack("I", raw, cnt)
            raw, cnt = read_array(r, idx_es, flags)
            ns.vertices = _unpack(idx_fmt, raw, cnt)
            ns.weights, _ = read_array(r, 1, flags)
            lod.named_selections.append(ns)
        # every proxy must be mirrored by a "proxy:" named selection
        for p in lod.proxies:
            if p.named_selection_index >= len(lod.named_selections):
                raise P3dError(29, "missing 'proxy' in named selection %s\n" % "")
            sel = lod.named_selections[p.named_selection_index].name
            if sel[:6].lower() != "proxy:":
                raise P3dError(29, "missing 'proxy' in named selection %s\n" % sel)
            want = _remove_ext(sel)
            want = want[want.index(":") + 1:]
            if want.startswith("\\"):
                want = want[1:]
            have = p.name[1:] if p.name.startswith("\\") else p.name
            if have.lower() != want.lower():
                raise P3dError(29, "proxy mismatch.\r\nnamed selection=%s\r\nproxy=%s\r\n"
                               % (sel, p.name))
        # properties
        for _ in range(r.i32()):
            k = r.asciiz()
            v = r.asciiz()
            if k.endswith(" ") or v.endswith(" "):
                self.add_common_error(1)
                self.warn(4096, "indexed lod %d: trailing space(s) detected in property "
                                "'%s' = '%s'\r\n" % (lod.index, k, v))
            # stored through a TokenPair, which trims both strings
            lod.properties.append((k.strip(" "), v.strip(" ")))
        # frames
        expect = None
        for i in range(r.i32()):
            t = r.f32()
            raw, cnt = read_array(r, 12, CA_COUNT_LONG)
            if i == 0:
                expect = cnt
            elif cnt != expect:
                return 27
            lod.frames.append(OdolFrame(t, _vec3s(raw, cnt)))
        lod.icon_color = r.u32()
        lod.selected_color = r.u32()
        lod.special = r.u32()
        lod.vertex_bone_ref_is_simple = r.u8()
        table_start = r.pos
        lod.vertex_table_size = r.u32()
        rc = self._vertex_table(lod)
        if rc:
            return rc
        if r.pos - table_start != lod.vertex_table_size:
            raise P3dTextError("internal error: lod size mismatch")
        if ver >= 67:
            lod.end_zero = r.u32()
            if lod.end_zero:
                raise P3dTextError("v67/8 endlod not zero")
            if ver >= 68:
                lod.end_bool = r.bool8("v68 endlod not bool")
        return 0

    def _vertex_table(self, lod: OdolLod) -> int:
        r, ver, flags = self.r, self.version, self.flags
        expect = lod.vertex_count

        def arr(elsize: int, fl: int, strict: bool) -> Tuple[bytes, int]:
            raw, cnt = read_array(r, elsize, fl)
            if (strict or cnt) and cnt != expect:
                raise P3dError(28)
            return raw, cnt

        if ver >= 50:
            raw, cnt = arr(4, flags | CA_FILL, True)
            lod.clip_flags = _unpack("I", raw, cnt)

        def uvset() -> OdolUVSet:
            uv = OdolUVSet()
            if ver > 43:
                uv.header = r.data[r.pos:r.pos + 16]
                uv.min_u, uv.min_v, uv.max_u, uv.max_v = r.floats(4)
                uv.packed = True
                uv.raw, uv.count = arr(4, flags | CA_FILL, True)
            else:
                uv.raw, uv.count = arr(8, flags | CA_FILL, True)
            return uv

        lod.uv_sets.append(uvset())
        n_uv = r.u32()
        if n_uv == 2:
            lod.uv_sets.append(uvset())
        elif n_uv > 2:
            return 28
        raw, cnt = arr(12, flags, True)
        lod.points = _vec3s(raw, cnt)
        lod.points_raw = raw
        if flags & CA_LZO:
            raw, cnt = arr(4, flags | CA_FILL, True)
            lod.normals_raw = raw
            lod.normals = [unpack_normal(v) for v in _unpack("I", raw, cnt)]
            lod.minmax_raw, lod.minmax_count = arr(8, flags, False)
        else:
            raw, cnt = arr(12, flags | CA_FILL, True)
            lod.normals_raw = raw
            lod.normals = _vec3s(raw, cnt)
            lod.minmax_raw, lod.minmax_count = arr(24, flags, False)
        lod.vertex_bone_refs, _ = arr(12, flags, False)
        lod.neighbor_bone_refs, _ = arr(32, flags, False)
        return 0

    # -- materials ---------------------------------------------------------
    def _material(self, m: OdolMaterial) -> bool:
        r, ver = self.r, self.version
        m.name = r.asciiz()
        m.type = t = r.u32()
        if t not in _KNOWN_MATERIAL_TYPES:
            raise P3dTextError("baked-in rvmat %s has an unknown STinfo type %d \n" % (m.name, t))
        m.emissive = r.floats(4)
        m.ambient = r.floats(4)
        m.diffuse = r.floats(4)
        m.forced_diffuse = r.floats(4)
        m.specular = r.floats(4)
        dayz = self.dayz
        if dayz:
            m.dayz["specular_a"] = r.floats(4)
            m.dayz["specular_b"] = r.floats(4)
        m.specular2 = r.floats(4)
        m.specular_power = r.f32("SpecularPower")

        def classic(check_bool: bool) -> None:
            m.pixel_shader = r.u32()
            m.vertex_shader = r.u32()
            m.fog_mode = r.u32()
            m.main_light = r.i32()
            m.surface_file = r.asciiz()
            m.n_render_flags = r.u32()
            if check_bool and m.n_render_flags > 1:
                raise P3dError(1, "arma1_longbool is not a bool A\r\n")
            m.render_flags = r.u32()

        if not dayz:
            classic(True)
        elif t < 16:
            self._dayz_tail(m)
        else:
            m.dayz["specular_c"] = r.floats(4)
            m.dayz["specular_power_a"] = r.f32("dz_SpecularPower")
            m.dayz["specular_power_b"] = r.f32("dz_SpecularPower2")
            if t == 16:
                classic(True)
            if t >= 18:
                m.dayz["long_a"] = r.u32()
                m.dayz["long_b"] = r.u32()
                for key in ("projection_a", "projection_b"):
                    ind = r.i32()
                    vec = r.vec3("dz_projectionVector") if t > 18 else None
                    m.dayz[key] = (ind, vec)
                    if ind not in (-1, 0) and not self.recent_dayz:
                        self.errmsg("dz indicator=%d unknown\n" % ind)
                        return False
                if t >= 19:
                    m.dayz["long_c"] = r.u32()
                    if t == 20:
                        m.dayz["long_d"] = r.u32()
            if t != 16:
                self._dayz_tail(m)
        if not self._stages(m):
            return False
        if m.pixel_shader == 0x8000:
            self.errmsg(" the rvmat shader can only be used on terrains\n")
            self.errmsg("Error: %s: Pixel Shader id=0x%08X\r\n" % (m.name, m.vertex_shader))
            return False
        return True

    def _dayz_tail(self, m: OdolMaterial) -> None:
        r = self.r
        m.pixel_shader = r.u32()
        m.vertex_shader = r.u32()
        if m.type < 18:
            m.main_light = r.i32()
            m.fog_mode = r.u32()
        else:
            m.fog_mode = r.u32()
            m.main_light = r.i32()
        m.surface_file = r.asciiz()
        m.n_render_flags = r.u32()
        m.render_flags = r.u32()

    def _stages(self, m: OdolMaterial) -> bool:
        r = self.r
        n_tex = r.u32()
        n_tran = r.u32()
        for _ in range(n_tex):
            st = self._stage(m.type, m.type >= 11)
            if st is None:
                return False
            m.stage_textures.append(st)
            m.all_stages.append(st)
        for _ in range(n_tran):
            m.stage_transforms.append(r.bytes(52))
        if m.type != 9:
            st = self._stage(m.type, m.type != 10)
            if st is None:
                return False
            m.all_stages.append(st)
        return True

    def _stage(self, mat_type: int, with_env: bool) -> Optional[OdolStageTexture]:
        r = self.r
        st = OdolStageTexture(r.u32(), r.asciiz(), r.u32())
        if with_env:
            st.use_world_env_map = r.bool8()
        tex = st.texture
        if tex:
            if tex[0] != "#" and not tex.lower().endswith(_TEXTURE_EXTS):
                if self.recent_dayz:
                    # the game itself ships a few models whose rvmat had a junk
                    # texture name; the record is well formed, so say so and go on
                    self.errmsg("note: stage texture '%s' is not a paa or #arg\n" % tex)
                    return st
                self.errmsg("tYPE %d stage texture is not a paa or #arg\n" % mat_type)
                return None
            if st.filter > 3:
                self.errmsg("Texture= %s\n" % tex)
                self.errmsg("rvmat TextureFilter =%u. must be <=3\n" % st.filter)
                return None
        return st


def _remove_ext(path: str) -> str:
    """Drop the extension of the last path element."""
    cut = max(path.rfind("\\"), path.rfind("/"))
    dot = path.rfind(".")
    if dot > cut:
        return path[:dot]
    return path


# ---------------------------------------------------------------------------
# writer
# ---------------------------------------------------------------------------


def _compress(raw: bytes, flags: int) -> bytes:
    if flags & CA_LZO:
        from ._lz import lzo1x_999_compress
        return lzo1x_999_compress(raw)
    if flags & CA_LZSS:
        from .pbo import lzss_compress
        return lzss_compress(raw)
    raise P3dTextError("unknown compression type")


def write_array(out: bytearray, raw: bytes, elsize: int, flags: int) -> None:
    """The all-purpose array writer (the inverse of :func:`read_array`).

    An array of identical elements is stored as one element when the flags
    allow a fill byte; a block of 1024 bytes or more is compressed (from v64
    on any block, but only when that makes it smaller)."""
    count = len(raw) // elsize if elsize else 0
    if flags & CA_COUNT_SHORT:
        out += _U16.pack(count & 0xFFFF)
    if flags & CA_COUNT_LONG:
        out += _U32.pack(count & 0xFFFFFFFF)
    if flags & CA_FILL:
        if count and raw == raw[:elsize] * count:
            out.append(1)
            out += raw[:elsize]
            return
        out.append(0)
    if not count:
        return
    if flags & 3:
        if flags & CA_EXPLICIT:
            packed = _compress(raw, flags)
            if len(packed) < len(raw):
                out.append(2)
                out += packed
            else:
                out.append(0)
                out += raw
            return
        if len(raw) >= 0x400:
            out += _compress(raw, flags)
            return
    out += raw


def _asciiz(text: str) -> bytes:
    return text.encode("latin-1", "replace") + b"\0"


def _floats(values) -> bytes:
    return struct.pack("<%df" % len(values), *values)


def _ints(fmt: str, values) -> bytes:
    if fmt == "H":
        return struct.pack("<%dH" % len(values), *[v & 0xFFFF for v in values])
    return struct.pack("<%dI" % len(values), *[v & 0xFFFFFFFF for v in values])


class OdolWriter:
    """Writes what :class:`OdolReader` reads: everything behind the header."""

    def __init__(self, version: int, dayz: bool = False):
        self.version = version
        self.dayz = bool(dayz)
        if version < 64:
            self.flags = CA_COUNT_LONG | (CA_LZSS if version <= 43 else CA_LZO)
        else:
            self.flags = CA_EXPLICIT | CA_COUNT_LONG | CA_LZO

    def write(self, out: bytearray, m: OdolModel) -> None:
        """Append the model to ``out`` (which already holds the file header:
        the lod address tables are file offsets)."""
        ver = self.version
        n = len(m.resolutions)
        out += _floats(m.resolutions)
        self._model_info(out, m.info, n)
        out.append(int(m.has_anims) & 0xFF)
        if m.has_anims:
            self._animations(out, m.animations)
        tables = len(out)
        starts = list(m.lod_start) + [0] * (n - len(m.lod_start))
        ends = list(m.lod_end) + [0] * (n - len(m.lod_end))
        if n:
            out += bytes(8 * n)
            out += bytes(int(fi.use_default) & 0xFF for fi in m.face_indicators)
            for fi in m.face_indicators:
                if not fi.use_default:
                    out += _U32.pack(fi.face_count)
                    out += fi.data
        for lod in m.lods:
            if 0 <= lod.index < n:
                starts[lod.index] = len(out)
            self._lod(out, lod)
            if 0 <= lod.index < n:
                ends[lod.index] = len(out)
        if ver >= 56:
            out += m.residue
        if n:
            out[tables:tables + 8 * n] = _ints("I", starts[:n]) + _ints("I", ends[:n])

    # -- model info --------------------------------------------------------
    def _model_info(self, out: bytearray, mi: ModelInfo, n_lods: int) -> None:
        ver = self.version
        out += _U32.pack(mi.index)
        out += _floats((mi.mem_lod_sphere, mi.geo_lod_sphere))
        out += struct.pack("<3I", mi.remarks, mi.and_hints, mi.or_hints)
        out += _floats(mi.aiming_center)
        out += struct.pack("<2I", mi.map_icon_color, mi.map_selected_color)
        out += _floats((mi.view_density,))
        out += _floats(mi.bbox_min) + _floats(mi.bbox_max)
        if ver >= 70:
            out += _floats((mi.lod_density_coef,))
        if ver >= 71:
            out += _floats((mi.draw_importance,))
        if ver >= 52:
            out += _floats(mi.bbox_visual_min) + _floats(mi.bbox_visual_max)
        out += _floats(mi.bounding_center) + _floats(mi.geometry_center)
        out += _floats(mi.center_of_mass) + _floats(mi.inv_inertia)
        out += bytes((int(mi.auto_center) & 0xFF, int(mi.lock_auto_center) & 0xFF,
                      int(mi.can_occlude) & 0xFF, int(mi.can_be_occluded) & 0xFF))
        if self.dayz or ver >= 73:
            out.append(int(mi.disable_cover) & 0xFF)
        if ver >= 41:
            if self.dayz:
                out += _U32.pack(mi.thermal_extra)
                if ver >= 56:
                    out += _I32.pack(mi.min_lod)
            out += _floats(mi.thermal)
        out.append(int(mi.force_not_alpha_model) & 0xFF)
        out += _U32.pack(mi.sb_source)
        out.append(int(mi.prefer_shadow_volume) & 0xFF)
        if ver >= 48:
            out += _floats((mi.shadow_offset,))
        out.append(int(mi.animated) & 0xFF)
        sk = mi.skeleton
        out += _asciiz(sk.name)
        if sk.name:
            out.append(int(sk.is_discrete) & 0xFF)
            out += _U32.pack(len(sk.bones))
            for bone in sk.bones:
                out += _asciiz(bone.name) + _asciiz(bone.parent)
            if ver >= 43:
                out.append(sk.pivots_name_obsolete & 0xFF)
        out.append(mi.map_type & 0xFF)
        write_array(out, _floats(mi.mass_array), 4, self.flags)
        out += _floats((mi.mass, mi.inv_mass, mi.armor, mi.inv_armor))
        if ver >= 72:
            out += _floats((mi.explosion_shielding,))
        out += mi.byte_indices
        out += _U32.pack(mi.min_shadow)
        out.append(int(mi.can_blend) & 0xFF)
        out += _asciiz(mi.class_type) + _asciiz(mi.destruct_type)
        out.append(int(mi.frequent) & 0xFF)
        if self.dayz and ver >= 55:
            out.append(int(mi.avoid_grass_update) & 0xFF)
        out += _U32.pack(mi.always0)
        if ver >= 58 and not self.dayz and n_lods:
            for entry in mi.preferred_shadow_lods:
                out += struct.pack("<3i", *entry)

    def _animations(self, out: bytearray, an: OdolAnimations) -> None:
        out += _I32.pack(len(an.classes))
        for ac in an.classes:
            out += _U32.pack(ac.type) + _asciiz(ac.name) + _asciiz(ac.source) + ac.data
        out += _U32.pack(len(an.bones2anims))
        for bones in an.bones2anims:
            out += _U32.pack(len(bones))
            for indices in bones:
                write_array(out, _ints("I", indices), 4, CA_COUNT_LONG)
        for row in an.anims2bones:
            for ab, ac in zip(row, an.classes):
                out += _I32.pack(ab.bone_index)
                if ab.bone_index != -1 and ac.type < 8:
                    out += _floats(ab.axis_pos) + _floats(ab.axis_dir)

    # -- one LOD -----------------------------------------------------------
    def _lod(self, out: bytearray, lod: OdolLod) -> None:
        ver, flags = self.version, self.flags
        out += _I32.pack(len(lod.proxies))
        for p in lod.proxies:
            out += _asciiz(p.name) + _floats(p.transform)
            out += struct.pack("<2I2i", p.sequence_id, p.named_selection_index,
                               p.bone_index, p.section_index)
        write_array(out, _ints("I", lod.items), 4, CA_COUNT_LONG)
        out += _I32.pack(len(lod.bone_links))
        for links in lod.bone_links:
            write_array(out, _ints("I", links), 4, CA_COUNT_LONG)
        if ver == 50:
            out += _U32.pack(lod.vertex_count)
        elif ver >= 52:
            out += struct.pack("<2I", lod.vertex_count, lod.face_area_raw)
        else:
            write_array(out, _ints("I", lod.clip_flags), 4, flags | CA_FILL)
        out += struct.pack("<Q", lod.hints)
        out += _floats(lod.bbox_min) + _floats(lod.bbox_max) + _floats(lod.bcenter)
        out += _floats((lod.bradius,))
        out += _I32.pack(len(lod.textures))
        for name in lod.textures:
            out += _asciiz(name)
        out += _U32.pack(len(lod.materials))
        for mat in lod.materials:
            self._material(out, mat)
        if self.dayz:
            out += bytes(8)
        else:
            es, fmt = (2, "H") if ver < 69 else (4, "I")
            write_array(out, _ints(fmt, lod.point_to_vertex), es, flags)
            write_array(out, _ints(fmt, lod.vertex_to_point), es, flags)
        out += struct.pack("<iIH", len(lod.faces), lod.face_alloc_size, 0)
        fmt = "I" if ver >= 69 else "H"
        parts = []
        for face in lod.faces:
            parts.append(bytes((len(face),)))
            parts.append(_ints(fmt, face))
        out += b"".join(parts)
        out += _I32.pack(len(lod.sections))
        for s in lod.sections:
            out += struct.pack("<5IhIi", s.face_lower_index, s.face_upper_index,
                               s.min_bone_index, s.bones_count, s.common_points_user_value,
                               s.common_texture_index, s.common_face_flags, s.material_index)
            if s.material_index == -1:
                out.append(s.material_byte & 0xFF)
            write_array(out, _floats(s.area_over_tex), 4, CA_COUNT_LONG)
            if ver >= 67:
                write_array(out, s.v67_data, 44, CA_COUNT_LONG)
        idx_es, idx_fmt = (2, "H") if ver < 69 else (4, "I")
        out += _I32.pack(len(lod.named_selections))
        for ns in lod.named_selections:
            out += _asciiz(ns.name)
            write_array(out, _ints(idx_fmt, ns.faces), idx_es, flags)
            out += _U32.pack(ns.always0)
            out.append(int(ns.is_sectional) & 0xFF)
            write_array(out, _ints("I", ns.sections), 4, flags)
            write_array(out, _ints(idx_fmt, ns.vertices), idx_es, flags)
            write_array(out, ns.weights, 1, flags)
        out += _I32.pack(len(lod.properties))
        for key, value in lod.properties:
            out += _asciiz(key) + _asciiz(value)
        out += _I32.pack(len(lod.frames))
        for frame in lod.frames:
            out += _floats((frame.time,))
            raw = b"".join(_V3.pack(*p) for p in frame.points)
            write_array(out, raw, 12, CA_COUNT_LONG)
        out += struct.pack("<3I", lod.icon_color, lod.selected_color, lod.special)
        out.append(lod.vertex_bone_ref_is_simple & 0xFF)
        table = len(out)
        out += bytes(4)
        self._vertex_table(out, lod)
        out[table:table + 4] = _U32.pack(len(out) - table)
        if ver >= 67:
            out += _U32.pack(lod.end_zero)
            if ver >= 68:
                out.append(int(lod.end_bool) & 0xFF)

    def _vertex_table(self, out: bytearray, lod: OdolLod) -> None:
        ver, flags = self.version, self.flags
        if ver >= 50:
            write_array(out, _ints("I", lod.clip_flags), 4, flags | CA_FILL)

        def uvset(uv: OdolUVSet) -> None:
            if ver > 43:
                out.extend(uv.header or _floats((uv.min_u, uv.min_v, uv.max_u, uv.max_v)))
                write_array(out, uv.raw, 4, flags | CA_FILL)
            else:
                write_array(out, uv.raw, 8, flags | CA_FILL)

        uvset(lod.uv_sets[0] if lod.uv_sets else OdolUVSet())
        # (a stored count of 0 is read as 1, and written back as that)
        out += _U32.pack(max(len(lod.uv_sets), 1))
        if len(lod.uv_sets) == 2:
            uvset(lod.uv_sets[1])
        write_array(out, lod.points_raw, 12, flags)
        if flags & CA_LZO:
            write_array(out, lod.normals_raw, 4, flags | CA_FILL)
            write_array(out, lod.minmax_raw, 8, flags)
        else:
            write_array(out, lod.normals_raw, 12, flags | CA_FILL)
            write_array(out, lod.minmax_raw, 24, flags)
        write_array(out, lod.vertex_bone_refs, 12, flags)
        write_array(out, lod.neighbor_bone_refs, 32, flags)

    # -- materials ---------------------------------------------------------
    def _material(self, out: bytearray, m: OdolMaterial) -> None:
        t = m.type
        out += _asciiz(m.name) + _U32.pack(t)
        out += _floats(m.emissive) + _floats(m.ambient) + _floats(m.diffuse)
        out += _floats(m.forced_diffuse) + _floats(m.specular)
        dayz = self.dayz
        if dayz:
            out += _floats(m.dayz["specular_a"]) + _floats(m.dayz["specular_b"])
        out += _floats(m.specular2) + _floats((m.specular_power,))

        def classic() -> None:
            out.extend(struct.pack("<3Ii", m.pixel_shader, m.vertex_shader, m.fog_mode,
                                   m.main_light))
            out.extend(_asciiz(m.surface_file))
            out.extend(struct.pack("<2I", m.n_render_flags, m.render_flags))

        def dayz_tail() -> None:
            out.extend(struct.pack("<2I", m.pixel_shader, m.vertex_shader))
            if t < 18:
                out.extend(struct.pack("<iI", m.main_light, m.fog_mode))
            else:
                out.extend(struct.pack("<Ii", m.fog_mode, m.main_light))
            out.extend(_asciiz(m.surface_file))
            out.extend(struct.pack("<2I", m.n_render_flags, m.render_flags))

        if not dayz:
            classic()
        elif t < 16:
            dayz_tail()
        else:
            out += _floats(m.dayz["specular_c"])
            out += _floats((m.dayz["specular_power_a"], m.dayz["specular_power_b"]))
            if t == 16:
                classic()
            if t >= 18:
                out += struct.pack("<2I", m.dayz["long_a"], m.dayz["long_b"])
                for key in ("projection_a", "projection_b"):
                    ind, vec = m.dayz[key]
                    out += _I32.pack(ind)
                    if t > 18:
                        out += _floats(vec)
                if t >= 19:
                    out += _U32.pack(m.dayz["long_c"])
                    if t == 20:
                        out += _U32.pack(m.dayz["long_d"])
            if t != 16:
                dayz_tail()
        out += struct.pack("<2I", len(m.stage_textures), len(m.stage_transforms))
        for st in m.stage_textures:
            self._stage(out, st, t >= 11)
        for raw in m.stage_transforms:
            out += raw
        if t != 9 and len(m.all_stages) > len(m.stage_textures):
            self._stage(out, m.all_stages[-1], t != 10)

    @staticmethod
    def _stage(out: bytearray, st: OdolStageTexture, with_env: bool) -> None:
        out += _U32.pack(st.filter) + _asciiz(st.texture) + _U32.pack(st.stage_id)
        if with_env:
            out.append(int(st.use_world_env_map) & 0xFF)
