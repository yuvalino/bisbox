"""DePew: Visitor terrain projects (pew).

Formats understood (the number is the "pew type" of the ``POSEWnn`` signature):

====== ==========================================================================
type   meaning
====== ==========================================================================
28     OFP era project.  No file size, paths or grid size in the header (the
       grid is taken as 50 m); the elevation grid comes first and has no second,
       coarse, grid.
58-60  Xbox Elite / Arma / Arma 2 projects: full header, every section.
====== ==========================================================================

Sections, in file order: OFP textures, object templates, OFP terrains, OFP
forests, road net (roads and crossroads), elevations, objects, texture layers
(materials and the material index grid), named zones, road net blocks,
alternative named zones, key points, backgrounds, selections.

Data model
----------
* Every record is a :class:`~bisbox.depbo.chains.Chain` node with plain
  attributes (strings are ``str``, grids are :class:`array.array`, opaque
  tables are ``bytes``); every table is a :class:`~bisbox.depbo.chains.Chains`
  list, so ``len()``, iteration and indexing work next to ``GetFirst()`` /
  ``next_sibling()``.
* The count out-parameters are optional one element lists:
  ``n = [0]; first = pew.pew_get_template(n)``.
* ``pew_Open`` also takes the file's bytes instead of a name.
"""

from __future__ import annotations

import math
import struct
import sys
from array import array
from typing import Callable, Iterator, Optional

from . import brand
from .chains import Chain, Chains, uLongPair
from .fileio import BisFileIO
from .math3d import Matrix4, Vector3
from .strings import BisError, FileStringA, GenericErrors, generic_error_string, to_bytes, to_text

__all__ = ['DePew', 'PewAltNamedZones', 'PewArtificialObject', 'PewArtificialObjects', 'PewBackGrounds',
           'PewKeyPoints', 'PewLayers', 'PewNamedZones', 'PewOFPForests', 'PewOFPSurfaceTypes',
           'PewOFPTerrains', 'PewOFPTextures', 'PewObjectTemplates', 'PewObjects', 'PewRoadBlockFamilys',
           'PewRoadBlockModelLists', 'PewRoadBlockModels', 'PewRoadBlocks', 'PewRoadCurves',
           'PewRoadStraights', 'PewRoadTerminators', 'PewRoads', 'PewTerrainMaterials', 'PewXRoads',
           'PewSelections', 'PewAltNamedZone', 'PewBackGround', 'PewBounds', 'PewElevation', 'PewError',
           'PewKeyPoint', 'PewLayer', 'PewNamedZone', 'PewOFPForest', 'PewOFPSurfaceType', 'PewOFPTerrain',
           'PewOFPTexture', 'PewObject', 'PewObjectTemplate', 'PewRoad', 'PewRoadBlock',
           'PewRoadBlockFamily', 'PewRoadBlockModel', 'PewRoadBlockModelList', 'PewRoadCurve',
           'PewRoadStraight', 'PewRoadTerminator', 'PewSelection', 'PewTerrainMaterial', 'PewXRoad']

PrintCallback = Optional[Callable[[str], bool]]


class PewError:
    """Error codes of ``DePew`` (the generic ones are in ``GenericErrors``)."""
    CANNOT_DECODE = 13
    FILESIZE_CORRUPT = 14
    UNKNOWN_HEADER = 15
    DUPLICATE_TEMPLATE = 16
    OBJECT_ERROR = 17
    DUPLICATE_RVMAT_LAYER = 18
    MATERIAL_INDEX = 19
    BAD_CONFIG = 20
    NON_LINEAR_MODEL_INDEX = 21
    DUAL_OBJECT_ID = 22


_PEW_ERRORS = {
    13: 'Pew: cannot decode',
    14: 'Pew: filsize corrupt',
    15: 'Pew: unknown header',
    16: 'Pew: model name or id is duplicated in template',
    17: 'Pew: object error',
    18: 'Pew: duplicated rvmat layer detected',
    19: 'Pew Materials index exceeds nRvmats',
    20: 'Pew: Bad Config file',
    21: 'pew: unexpected (non linear) model index',
    22: 'Pew: dual instance of same objectID',
}

_SIGNATURES = {b'POSEW59': 59, b'POSEW60': 60, b'POSEW58': 58, b'POSEW28': 28}
_U32 = 0xFFFFFFFF


# low level helpers
# --------------------------------------------------------------------------------------

def _read_str(io) -> str:
    """A sized string: ``uint32`` length (counting the NUL), then the asciiz text."""
    length = io.io_ReadLong() & _U32
    raw = io.io_ReadAsciizBytes()
    if len(raw) + 1 != length:
        raise BisError('GenString::str_rw_sized_string bad len')
    return to_text(raw)


def _write_str(io, text: str) -> None:
    raw = to_bytes(text)
    io.io_WriteLong(len(raw) + 1)
    io.io_WriteBlock(raw + b'\0')


def _rw_str(read: bool, io, text: str) -> str:
    if read:
        return _read_str(io)
    _write_str(io, text)
    return text


def _read_block(io, size: int) -> bytes:
    """``size`` bytes of a fixed table (nothing is touched for an empty one)."""
    return io.io_GetAddressAndUpdate(size) if size else b''


def _read_counted(io, element: int) -> bytes:
    """A table with its ``int32`` element count in front."""
    return _read_block(io, (io.io_ReadLong() & _U32) * element)


def _le(data) -> bytes:
    """Little endian bytes of a ``bytes`` or :class:`array.array`."""
    if isinstance(data, array):
        if sys.byteorder != 'little':
            data = array(data.typecode, data)
            data.byteswap()
        return data.tobytes()
    return bytes(data)


def _write_block(io, data) -> None:
    if len(data):
        io.io_WriteBlock(_le(data))


def _write_counted(io, data: bytes, element: int) -> None:
    io.io_WriteLong(len(data) // element)
    _write_block(io, data)


def _write_fixed(io, data: bytes, size: int) -> None:
    """A block that is always ``size`` bytes in the file."""
    io.io_WriteBlock(bytes(data[:size]).ljust(size, b'\0'))


def _grid(typecode: str, raw: bytes) -> array:
    grid = array(typecode)
    grid.frombytes(raw)
    if sys.byteorder != 'little':
        grid.byteswap()
    return grid


def _s16(value: int) -> int:
    value &= 0xFFFF
    return value - 0x10000 if value & 0x8000 else value


def _rw_u16(read: bool, io, value: int) -> int:
    if read:
        return io.io_ReadShort() & 0xFFFF
    io.io_WriteShort(_s16(value))
    return value


def _rw_u32(read: bool, io, value: int) -> int:
    if read:
        return io.io_ReadLong() & _U32
    io.io_WriteLong(value & _U32)
    return value


def _f32(value: float) -> float:
    return struct.unpack('<f', struct.pack('<f', value))[0]


def _count_out(count, value: int) -> None:
    if isinstance(count, list):
        count[:] = [value]


def _atoi(text: str) -> int:
    text = (text or '').lstrip(' \t\r\n\v\f')
    end = 1 if text[:1] in ('+', '-') else 0
    while end < len(text) and text[end] in '0123456789':
        end += 1
    try:
        return int(text[:end])
    except ValueError:
        return 0


def _strtoul16(text: str) -> int:
    text = (text or '').lstrip(' \t\r\n\v\f')
    sign = 1
    if text[:1] in ('+', '-'):
        sign = -1 if text[0] == '-' else 1
        text = text[1:]
    if text[:2].lower() == '0x':
        text = text[2:]
    end = 0
    while end < len(text) and text[end] in '0123456789abcdefABCDEF':
        end += 1
    value = int(text[:end], 16) if end else 0
    if value > _U32:
        return _U32
    return (sign * value) & _U32


class PewBounds:
    """Two doubles, some with a flag word in front (the ``dblxy...`` values of a template)."""

    __slots__ = ('flag', 'a', 'b')

    def __init__(self, a: float = 0.0, b: Optional[float] = None, flag: int = 0):
        self.flag = flag
        self.a = a
        self.b = a if b is None else b

    def set(self, a: float, b: float) -> 'PewBounds':
        self.flag, self.a, self.b = 0, a, b
        return self

    def copy(self) -> 'PewBounds':
        return PewBounds(self.a, self.b, self.flag)

    def rw(self, read: bool, io, flagged: bool) -> None:
        if flagged:
            self.flag = _rw_u16(read, io, self.flag)
        if read:
            self.a = io.io_ReadDouble()
            self.b = io.io_ReadDouble()
        else:
            io.io_WriteDouble(self.a)
            io.io_WriteDouble(self.b)

    def __eq__(self, other) -> bool:
        return (isinstance(other, PewBounds) and
                (self.flag, self.a, self.b) == (other.flag, other.a, other.b))

    def __repr__(self) -> str:
        return 'PewBounds(%r, %r, flag=%r)' % (self.a, self.b, self.flag)


class _PewChains(Chains):
    """A table of records: ``int32 count`` then the records."""

    _record = None      # class of the records

    def AddChain(self, node=None):
        """Append ``node`` to the table."""
        if node is None:
            return None
        items = self._items
        if items:
            node._prev = items[-1]
            items[-1]._next = node
        else:
            node._prev = None
        node._next = None
        items.append(node)
        return node

    def GetChain(self, index: int = 0):
        """The record at ``index``."""
        return super().GetChain(index)

    def GetFirst(self):
        """The first record, or ``None``."""
        return self._items[0] if self._items else None

    def InsertChain(self, node=None, after=None):
        """Insert ``node`` into the table."""
        return super().InsertChain(node, after)

    def get_table(self, count=None) -> list:
        """The records, in order."""
        _count_out(count, len(self._items))
        return list(self._items)

    def last_child(self):
        """The last record."""
        return super().last_child()

    def rw(self, read: bool, io) -> bool:
        """Read or write the whole table."""
        if not read:
            io.io_WriteLong(len(self._items))
            for node in self._items:
                if not node._rw(False, io):
                    return False
            return True
        count = io.io_ReadLong() & _U32
        while count:
            count -= 1
            if not self.AddChain(self._record())._rw(True, io):
                return False
        return True


# OFP sections
# --------------------------------------------------------------------------------------

class PewOFPTexture(Chain):
    def __init__(self):
        super().__init__()
        self.id = 0
        self.name = ''
        self.name2 = ''
        self.name3 = ''
        self.data = b''          # 14 bytes
        self.unknown = 0

    def _rw(self, read: bool, io) -> bool:
        self.id = _rw_u32(read, io, self.id)
        self.name = _rw_str(read, io, self.name)
        self.name2 = _rw_str(read, io, self.name2)
        self.name3 = _rw_str(read, io, self.name3)
        if read:
            self.data = _read_block(io, 14)
        else:
            _write_block(io, self.data)
        self.unknown = _rw_u32(read, io, self.unknown)
        return True


class PewOFPTextures(_PewChains):
    """The OFP ground texture templates."""
    _record = PewOFPTexture


class PewOFPSurfaceType(Chain):
    def __init__(self):
        super().__init__()
        self.name = ''
        self.values = b''        # 4 dwords
        self.data = b''          # 16 bytes

    def _rw(self, read: bool, io) -> bool:
        self.name = _rw_str(read, io, self.name)
        if read:
            self.values = _read_block(io, 16)
            self.data = _read_block(io, 16)
        else:
            _write_block(io, self.values)
            _write_block(io, self.data)
        return True


class PewOFPSurfaceTypes(_PewChains):
    """The table of OFP surface types."""
    _record = PewOFPSurfaceType


class PewOFPTerrain(Chain):
    def __init__(self):
        super().__init__()
        self.name = ''
        self.data = b''          # 11 bytes
        self.surface_types = PewOFPSurfaceTypes()

    def _rw(self, read: bool, io) -> bool:
        self.name = _rw_str(read, io, self.name)
        if read:
            self.data = _read_block(io, 11)
        else:
            _write_block(io, self.data)
        self.surface_types.rw(read, io)
        return True


class PewOFPTerrains(_PewChains):
    """The table of OFP terrains."""
    _record = PewOFPTerrain


class PewOFPForest(Chain):
    def __init__(self):
        super().__init__()
        self.name = ''
        self.values = [0] * 7

    def _rw(self, read: bool, io) -> bool:
        self.name = _rw_str(read, io, self.name)
        self.values = [_rw_u32(read, io, v) for v in self.values]
        return True


class PewOFPForests(_PewChains):
    """The table of OFP forests."""
    _record = PewOFPForest


# road net templates
# --------------------------------------------------------------------------------------

class PewRoadTerminator(Chain):
    def __init__(self):
        super().__init__()
        self.name = ''
        self.value = 0

    def _rw(self, read: bool, io) -> bool:
        self.name = _rw_str(read, io, self.name)
        self.value = _rw_u32(read, io, self.value)
        return True


class PewRoadTerminators(_PewChains):
    """The table of road terminators."""
    _record = PewRoadTerminator


class PewRoadCurve(PewRoadTerminator):
    def __init__(self):
        super().__init__()
        self.type = 0            # -1 .. 3

    def _rw(self, read: bool, io) -> bool:
        PewRoadTerminator._rw(self, read, io)
        if read:
            self.type = io.io_ReadShort()
            if not -1 <= self.type <= 3:
                io.io_throw(4, 'curved road unknown type %d\r\n', self.type)
        else:
            io.io_WriteShort(_s16(self.type))
        return True


class PewRoadCurves(_PewChains):
    """The table of road curves."""
    _record = PewRoadCurve


class PewRoadStraight(PewRoadCurve):
    def __init__(self):
        super().__init__()
        self.can_change_angle = 0

    def _rw(self, read: bool, io) -> bool:
        PewRoadCurve._rw(self, read, io)
        self.can_change_angle = _rw_u16(read, io, self.can_change_angle)
        return True


class PewRoadStraights(_PewChains):
    """The table of road straights."""
    _record = PewRoadStraight


class PewRoad(Chain):
    def __init__(self):
        super().__init__()
        self.name = ''
        self.value1 = 0
        self.value2 = 0
        self.bounds = PewBounds()
        self.straights = PewRoadStraights()
        self.curves = PewRoadCurves()
        self.specials = PewRoadStraights()
        self.terminators = PewRoadTerminators()

    def _rw(self, read: bool, io) -> bool:
        self.name = _rw_str(read, io, self.name)
        self.value1 = _rw_u32(read, io, self.value1)
        self.value2 = _rw_u32(read, io, self.value2)
        self.bounds.rw(read, io, True)
        self.straights.rw(read, io)
        self.curves.rw(read, io)
        self.specials.rw(read, io)
        self.terminators.rw(read, io)
        return True


class PewRoads(_PewChains):
    """The table of roads."""
    _record = PewRoad


class PewXRoad(Chain):
    def __init__(self):
        super().__init__()
        self.name = ''
        self.flag = 0
        self.value = 0
        self.can_change = 0
        self.value2 = 0
        self.models = ['', '', '', '']

    def _rw(self, read: bool, io) -> bool:
        self.name = _rw_str(read, io, self.name)
        self.flag = _rw_u16(read, io, self.flag)
        self.value = _rw_u32(read, io, self.value)
        self.can_change = _rw_u16(read, io, self.can_change)
        self.value2 = _rw_u32(read, io, self.value2)
        self.models = [_rw_str(read, io, m) for m in self.models]
        return True


class PewXRoads(_PewChains):
    """The crossroad templates."""
    _record = PewXRoad


class _RoadNet:
    """``sbHasNoRoads`` and, when it is 0, the road and crossroad templates."""

    def __init__(self):
        self.absent = 1
        self.roads = PewRoads()
        self.xroads = PewXRoads()

    def rw(self, read: bool, io) -> None:
        self.absent = _rw_u16(read, io, self.absent)
        if not self.absent:
            self.roads.rw(read, io)
            self.xroads.rw(read, io)


# object templates
# --------------------------------------------------------------------------------------

class PewArtificialObject(Chain):
    """A named point list inside a template."""

    def __init__(self):
        super().__init__()
        self.name = ''
        self.unknown = 0
        self.points: list = []       # Vector3 each

    def create_array(self, count: int = 0) -> list:
        """Allocate ``count`` points; an error when there already are some."""
        if self.points:
            raise BisError(GenericErrors.NO_MEMORY)
        self.points = [Vector3() for _ in range(count)]
        return self.points

    def _rw(self, read: bool, io) -> bool:
        self.name = _rw_str(read, io, self.name)
        self.unknown = _rw_u32(read, io, self.unknown)
        if read:
            raw = _read_counted(io, 12)
            self.points = [Vector3.unpack(raw, i) for i in range(0, len(raw), 12)]
        else:
            _write_counted(io, b''.join(p.pack() for p in self.points), 12)
        return True


class PewArtificialObjects(_PewChains):
    """The table of artificial objects."""
    _record = PewArtificialObject


class PewObjectTemplate(Chain):
    """A model the objects refer to."""

    def __init__(self):
        super().__init__()
        self.filename = ''                       # strModelFilename
        self.name = ''                           # strModelName
        self.object_type = 1                     # 1 natural, 2 artificial, 3 roads
        self.outline_colour = _U32
        self.object_colour = _U32
        self.geometry_bounds = PewBounds()
        self.id = 0
        self.geometry_center = Vector3()
        self.resolution_bounds = PewBounds()
        self.resolution_center = Vector3()
        self.unknown_flag = 1
        self.random_scale = PewBounds(50.0)
        self.random_rotate = PewBounds(20.0)
        self.random_orientation = PewBounds(180.0)
        self.road_flag = 0
        self.road_matrix = Matrix4()
        self.xroad_matrix = Matrix4()
        self.artificial_objects = PewArtificialObjects()
        self.marker_type = 1                     # 0 rectangle, 1 ellipse
        self.cog = Vector3()                     # not stored: the model's centre

    def _rw(self, read: bool, io) -> bool:
        self.filename = _rw_str(read, io, self.filename)
        if io.io_has_common_error() & 1:
            sys.stdout.write('%s\n' % self.filename)
        self.name = _rw_str(read, io, self.name)
        self.object_type = _rw_u32(read, io, self.object_type)
        self.outline_colour = _rw_u32(read, io, self.outline_colour)
        self.object_colour = _rw_u32(read, io, self.object_colour)
        self.geometry_bounds.rw(read, io, False)
        self.id = _rw_u32(read, io, self.id)
        self.geometry_center.rw(read, io, None)
        self.resolution_bounds.rw(read, io, False)
        self.resolution_center.rw(read, io, 'ResolutionAutoCenterPos')
        self.unknown_flag = _rw_u16(read, io, self.unknown_flag)
        self.random_scale.rw(read, io, True)
        self.random_rotate.rw(read, io, True)
        self.random_orientation.rw(read, io, True)
        self.road_flag = _rw_u16(read, io, self.road_flag)
        if self.road_flag:
            self.road_matrix.rw(read, io, True)
            self.xroad_matrix.rw(read, io, True)
        self.artificial_objects.rw(read, io)
        self.marker_type = _rw_u32(read, io, self.marker_type)
        return True


class PewObjectTemplates(_PewChains):
    """The table of object templates."""
    _record = PewObjectTemplate

    def __init__(self, other=None):
        super().__init__(other)
        #: first element of ``class objects { colors[] = ... }`` of a pew config, or None
        self.colors = getattr(other, 'colors', None)
        #: returns the DeP3d used to measure models, or None
        self._dep3d: Callable[[], object] = getattr(other, '_dep3d', lambda: None)

    def GetPewObjectTemplate(self, template_id: int = 0) -> Optional[PewObjectTemplate]:
        """The template with this id, or ``None``."""
        template_id &= _U32
        for node in self._items:
            if node.id == template_id:
                return node
        return None

    def AddPewObjectTemplate(self, template_id: int = 0) -> PewObjectTemplate:
        """Append a new template with this id."""
        node = self.AddChain(PewObjectTemplate())
        node.id = template_id & _U32
        return node

    def AddPewObjectTemplateFromModelID(self, template_id: int, filename: str, object_type: int = 1,
                                        colour: int = -1) -> int:
        """Returns the id, or -1 when the model could not be opened (the template
        then stays in the list with its names only: no id, type or colour).
        """
        return self._fill(self.AddChain(PewObjectTemplate()), filename, template_id, object_type, colour)

    def AddPewObjectTemplateFromWrp(self, obj) -> int:
        """The template for a terrain object (made when its model index is new).
        Type and colour come from the first ``colors[]`` entry of the pew config
        whose path starts the model name.  Returns the template id (the model
        index), -1 for an unreadable model, 20 for a malformed config.
        """
        name = obj.name or ''
        if self.GetPewObjectTemplate(obj.model_index):
            return obj.model_index
        object_type, colour = 1, -1
        group = self.colors
        while group is not None:
            pair = group.rpe_get_entry(None, 4096)
            first = pair.rpe_get_entry(None, 4096)
            second = first.rpe_get_next_entry()
            if second is None:
                return PewError.BAD_CONFIG
            paths = pair.rpe_get_next_entry()
            if paths is None:
                return PewError.BAD_CONFIG
            path = paths.rpe_get_entry(None, 4096)
            while path is not None:
                prefix = path.rpe_get_value()
                if name[:len(prefix)].lower() == prefix.lower():
                    break
                path = path.rpe_get_next_entry()
            if path is not None:
                colour = _strtoul16(first.rpe_get_value())
                object_type = _atoi(second.rpe_get_value())
                break
            group = group.rpe_get_next_entry()
        node = self.AddChain(PewObjectTemplate())
        return self._fill(node, name or 'VoidModel.p3d', obj.model_index, object_type, colour)

    def _fill(self, node: PewObjectTemplate, filename: str, template_id: int, object_type: int,
              colour: int) -> int:
        node.filename = filename or ''
        path = FileStringA(filename or '')
        path.fs_prepend_slash()
        node.name = path.fs_Extract(4) or ''
        width, depth = 5.0, 10.0
        p3d = self._dep3d()
        if p3d is not None:
            if p3d.p3d_Open(str(path), 0, None):
                return -1
            dims = p3d.p3d_get_dimensions() or (0.0, 0.0)
            width, depth = _f32(dims[0]), _f32(dims[1])
            node.cog = Vector3(*(p3d.p3d_get_cog() or (0.0, 0.0, 0.0)))
            p3d.Close()
        node.geometry_bounds.set(width, depth)
        node.resolution_bounds.set(width, depth)
        if object_type == 1:
            node.object_type = 1
            node.marker_type = 1
        else:
            node.marker_type = 0
            node.object_type = 5 if object_type == 3 else 2
        node.object_colour = colour & _U32
        node.id = template_id & _U32
        return template_id

    def rw(self, read: bool, io) -> int:
        """Read or write the whole table.  Returns 0, or 16 for a duplicated id."""
        count = (io.io_ReadLong() & _U32) if read else len(self._items)
        io.io_callback('%d template offsets\n', count)
        if not read:
            io.io_WriteLong(count)
            for node in self._items:
                if not node._rw(False, io):
                    return PewError.DUPLICATE_TEMPLATE
            return 0
        while count:
            count -= 1
            self.AddChain(PewObjectTemplate())._rw(True, io)
        seen = set()
        for node in self._items:
            if node.id in seen:
                return PewError.DUPLICATE_TEMPLATE
            seen.add(node.id)
        return 0


# objects
# --------------------------------------------------------------------------------------

class PewObject(Chain):
    """A placed object.

    ``matrix`` rows are the orientation and, last, the position (x, height, z);
    ``valid`` 0 marks a deleted slot, which is stored as that one word only.
    """

    def __init__(self):
        super().__init__()
        self.valid = 0
        self.flags = 0
        self.id = 0
        self._matrix: Optional[Matrix4] = None
        self.scale = 0.0
        self.name = ''
        self.rel_height = 0.0
        self.outline_colour = 0
        self.object_colour = 0
        self.template_id = 0

    @property
    def matrix(self) -> Matrix4:
        if self._matrix is None:
            self._matrix = Matrix4()
        return self._matrix

    @matrix.setter
    def matrix(self, value: Matrix4) -> None:
        self._matrix = value

    def _rw(self, read: bool, io) -> bool:
        self.valid = _rw_u16(read, io, self.valid)
        if not self.valid:
            return False
        self.flags = _rw_u16(read, io, self.flags)
        self.id = _rw_u32(read, io, self.id)
        self.matrix.rw(read, io, True)
        if read:
            self.scale = io.io_ReadDouble()
        else:
            io.io_WriteDouble(self.scale)
        self.name = _rw_str(read, io, self.name)
        if read:
            self.rel_height = io.io_ReadFloat()
        else:
            io.io_WriteFloat(self.rel_height)
        self.outline_colour = _rw_u32(read, io, self.outline_colour)
        self.object_colour = _rw_u32(read, io, self.object_colour)
        self.template_id = _rw_u32(read, io, self.template_id)
        return True


class PewObjects(_PewChains):
    """The table of objects."""
    _record = PewObject

    def AddPewObject(self) -> PewObject:
        """Append a new, deleted, slot."""
        node = self.AddChain(PewObject())
        node.id = len(self._items) - 1
        return node

    def SetPewObject1(self, template_id: int, obj, pew: 'DePew', flat: bool = False) -> int:
        """Fill the slot of a terrain object's id.  Returns 0, or 22 when that
        slot is in use.  ``flat`` leaves the relative height at 0.
        """
        node = self.GetChain(obj.id)
        if node is None:
            raise BisError('internal error: PewObjects::setPewObject')
        if node.valid:
            return PewError.DUAL_OBJECT_ID
        node.valid = 1
        node.matrix = _matrix_of(obj.matrix)
        node.scale = 1.0
        node.name = ''
        node.template_id = template_id & _U32
        node.outline_colour = node.object_colour = _U32
        node.rel_height = 0.0 if flat else _relative_height(pew, template_id, node.matrix)
        return 0

    def pewobject_GetValid(self, node: Optional[PewObject] = None) -> Optional[PewObject]:
        """This or the next valid one."""
        while node is not None and not node.valid:
            node = node._next
        return node

    def pewobject_GetFirstValid(self) -> Optional[PewObject]:
        """The first valid object, or ``None``."""
        return self.pewobject_GetValid(self.GetFirst())

    def pewobject_GetNextValid(self, node: PewObject) -> Optional[PewObject]:
        """The next valid object after ``node``, or ``None``."""
        return self.pewobject_GetValid(node._next)

    def pewobject_GetInvalid(self, node: Optional[PewObject] = None) -> Optional[PewObject]:
        """This or the next deleted one."""
        while node is not None and node.valid:
            node = node._next
        return node

    def pewobject_GetFirstInvalid(self) -> Optional[PewObject]:
        """The first deleted slot, or ``None``."""
        return self.pewobject_GetInvalid(self.GetFirst())

    def pewobject_GetNextInvalid(self, node: PewObject) -> Optional[PewObject]:
        """The next deleted slot after ``node``, or ``None``."""
        return self.pewobject_GetInvalid(node._next)

    def pewobject_get_nValid(self) -> int:
        """The number of valid objects."""
        return sum(1 for node in self._items if node.valid)

    def pewobject_valid(self, template_id: int = 0) -> bool:
        """Does a valid object use this template?"""
        template_id &= _U32
        return any(node.valid and node.template_id == template_id for node in self._items)

    def pewobjects_DeleteObject(self, node: PewObject) -> Optional[PewObject]:
        """Remove a slot; the ones after it are renumbered from its id.  Returns the next slot.
        """
        index = self._index_of(node)
        number = node.id
        following = node._next
        if index >= 0:
            del self._items[index]
            if node._prev is not None:
                node._prev._next = following
            if following is not None:
                following._prev = node._prev
            node._next = node._prev = None
            for later in self._items[index:]:
                later.id = number
                number += 1
        return following

    def ReIndex(self) -> None:
        """Number the slots 0, 1, 2 ..."""
        for index, node in enumerate(self._items):
            node.id = index

    def GetInstanceName(self, node: PewObject) -> str:
        """The object's instance name."""
        return node.name

    def _delete_invalid(self) -> int:
        """Every deleted slot removed, as repeated ``pewobjects_DeleteObject`` leaves the list.

        Returns how many went.
        """
        items = self._items
        for first, node in enumerate(items):
            if not node.valid:
                break
        else:
            return 0
        number = items[first].id
        tail = items[first:]
        del items[first:]
        if items:
            items[-1]._next = None
        removed = 0
        for node in tail:
            node._next = node._prev = None
            if node.valid:
                node.id = number
                number += 1
                self.AddChain(node)
            else:
                removed += 1
        return removed

    def _used_templates(self) -> set:
        """Template ids of the valid objects (``pewobject_valid`` for every id at once)."""
        return {node.template_id for node in self._items if node.valid}

    def rw(self, read: bool, io, templates: Optional[PewObjectTemplates] = None) -> bool:
        """Read or write the whole table."""
        if read:
            known = {t.id for t in templates} if templates is not None else set()
            count = io.io_ReadLong() & _U32
            index = 0
            while count:
                count -= 1
                node = self.AddPewObject()
                if node._rw(True, io):
                    if node.id != index:
                        io.io_callbackerr('instance id is not sequential or unique')
                        return False
                    if node.template_id not in known:
                        io.io_callbackerr('Pew: an object has no corresponding template id')
                        return False
                index += 1
            return True
        io.io_WriteLong(len(self._items))
        for index, node in enumerate(self._items):
            if node._rw(False, io) and node.id != index:
                raise BisError('internal error: WritePewObjects: ID not same as count')
        return True


def _matrix_of(values) -> Matrix4:
    if isinstance(values, Matrix4):
        return values.copy()
    return Matrix4()._set_floats([_f32(v) for v in values])


def _elevation_at(elevation: 'PewElevation', x: float, z: float, grid: float) -> float:
    """Terrain height at a position (two triangles per cell; the grid is taken as square)."""
    width = elevation.dims.first
    data = elevation.data
    try:
        fx = math.fmod(x, grid) / grid
        fz = math.fmod(z, grid) / grid
        if fx == 0.0 and fz == 0.0:
            index = int(x / grid) + width * int(z / grid)
            return data[index] if index >= 0 else 0.0
        gx = _f32(_f32(x) / grid)
        gz = _f32(_f32(z) / grid)
        cells = [int(math.floor(gx)), int(math.ceil(gx)), int(math.floor(gz)), int(math.ceil(gz))]
        x0, x1, z0, z1 = [width - 1 if not 0 <= c < width else c for c in cells]
        low, high = z0 * width, z1 * width
        if fz + fx <= 1.0:
            base, a, b = data[low + x0], data[low + x1], data[high + x0]
        else:
            base, a, b = data[high + x1], data[high + x0], data[low + x1]
            fx, fz = 1.0 - fx, 1.0 - fz
        return (a - base) * fx + base + (b - base) * fz
    except (IndexError, ZeroDivisionError, ValueError, OverflowError):
        return 0.0      # outside the grid


def _relative_height(pew: 'DePew', template_id: int, matrix: Matrix4) -> float:
    """Height of an object above the terrain under its model's centre.

    Only worked out for templates whose geometry centre is away from the origin; 0 for the rest.
    """
    grid = pew.pew_get_gridsize()
    template = pew.pew_get_template(int(template_id))
    if template is None:
        return 0.0
    cx, cy, cz = template.geometry_center
    radius = math.sqrt(cx * cx + cz * cz)
    if radius == 0.0:
        return 0.0
    angle = math.atan2(cz, cx) - matrix.mtx4_GetOrientation()
    px, py, pz = matrix.mtx4_GetPosition()
    z = pz - math.sin(angle) * radius
    x = px - math.cos(angle) * radius
    height = py - (_elevation_at(pew.pew_get_elevations(), x, z, grid) + cy)
    if 0.01 > abs(height) + 0.005:
        return 0.0
    return _f32(height)


# elevations and layers
# --------------------------------------------------------------------------------------

class PewElevation:
    """The height grid.

    ``data`` holds ``dims.first * dims.second`` floats, row by row; ``coarse``
    is the quarter resolution grid stored after it (all zero in practice).
    """

    def __init__(self):
        self.dims = uLongPair(0, 0)
        self.data = array('f')
        self.coarse = array('f')
        self.unknown = 0

    def rw(self, read: bool, io, version: int) -> bool:
        if read:
            self.dims = io.io_ReadUlongPair()
        else:
            io.io_WriteUlongPair(self.dims)
        width, height = self.dims.first, self.dims.second
        if width and height:
            if read:
                self.data = _grid('f', _read_block(io, 4 * width * height))
            else:
                _write_block(io, self.data)
            if version != 28:
                if read:
                    self.coarse = _grid('f', _read_block(io, 4 * (width >> 2) * (height >> 2)))
                else:
                    _write_block(io, self.coarse)
        self.unknown = _rw_u32(read, io, self.unknown)
        return self.unknown == 0


class PewTerrainMaterial(Chain):
    def __init__(self):
        super().__init__()
        self.value = 0
        self.name = ''
        self.type = 0            # 0 .. 3

    def _rw(self, read: bool, io) -> bool:
        self.value = _rw_u32(read, io, self.value)
        self.name = _rw_str(read, io, self.name)
        self.type = _rw_u32(read, io, self.type)
        if self.type > 3:
            io.io_throw(4, 'Terrain material unknown type')
        return True


class PewTerrainMaterials(_PewChains):
    """The rvmats of a layer."""
    _record = PewTerrainMaterial

    def AddPewMaterial(self, name: str = '', value: int = 0) -> None:
        """Append a material."""
        node = self.AddChain(PewTerrainMaterial())
        node.value = value & _U32
        node.name = name or ''
        node.type = 0


class PewLayer(Chain):
    """A texture layer.

    Its grid is the elevation grid divided by ``2 ** shift``.  With ``default``
    set it has ``materials`` and one material index per cell in ``indexes``;
    otherwise three opaque grids.
    """

    def __init__(self):
        super().__init__()
        self.shift = 0
        self.name = ''
        self.default = 0
        self.materials = PewTerrainMaterials()
        self.indexes = array('I')
        self.grid1 = array('I')
        self.grid2 = array('I')
        self.grid3 = b''
        self.unknown = 0

    def _dimensions(self, pew: 'DePew') -> uLongPair:
        dims = pew._pew.elevation.dims
        return uLongPair(dims.first >> (self.shift & 31), dims.second >> (self.shift & 31))

    def _rw(self, read: bool, pew: 'DePew') -> bool:
        io = pew._io
        self.shift = _rw_u32(read, io, self.shift)
        self.name = _rw_str(read, io, self.name)
        if not read:
            io.io_WriteShort(_s16(self.default))
            if not self.default:
                _write_block(io, self.grid1)
                _write_block(io, self.grid2)
                _write_block(io, self.grid3)
                io.io_WriteShort(_s16(self.unknown))
            elif self.default == 1:
                self.materials.rw(False, io)
                _write_block(io, self.indexes)
            return True
        dims = self._dimensions(pew)
        cells = dims.first * dims.second
        self.default = io.io_ReadShort() & 0xFFFF
        if not self.default:
            self.grid1 = _grid('I', _read_block(io, 4 * cells))
            self.grid2 = _grid('I', _read_block(io, 4 * cells))
            self.grid3 = _read_block(io, (dims.second >> 1) * (dims.first >> 1))
            self.unknown = io.io_ReadShort() & 0xFFFF
            return True
        self.materials.rw(True, io)
        if not cells:
            return True
        self.indexes = _grid('I', _read_block(io, 4 * cells))
        return max(self.indexes) < len(self.materials)

    def _set_indexes(self, pew: 'DePew', indices) -> None:
        dims = self._dimensions(pew)
        if len(self.indexes):
            raise BisError(GenericErrors.NO_MEMORY)
        width, height = dims.first, dims.second
        if indices is None:
            self.indexes = array('I', bytes(4 * width * height))
            return
        self.indexes = array('I', [indices[row + height * column] & _U32
                                   for row in range(height) for column in range(width)])


class PewLayers(_PewChains):
    """The table of texture layers."""
    _record = PewLayer

    def __init__(self, other=None):
        super().__init__(other)
        self.selected_layer_name = getattr(other, 'selected_layer_name', '')

    def InitPewLayers(self, name: str = '', shift: int = 0) -> None:
        """Start with one layer holding the sea material."""
        self.selected_layer_name = name or ''
        layer = self.AddChain(PewLayer())
        layer.name = '%s%d' % (name or '', shift)
        layer.shift = shift & _U32
        layer.default = 1
        self.AddPewMaterial('--sea--', 1)

    def AddPewMaterial(self, name: str = '', value: int = 0) -> None:
        """Append a material to the first layer."""
        self._items[0].materials.AddPewMaterial(name, value)

    def AddPewMaterialIndexes(self, pew: 'DePew', indices=None) -> None:
        """Fill the first layer's index grid from a terrain's layer index grid
        (which is stored the other way round).
        """
        self._items[0]._set_indexes(pew, indices)

    def pew_get_layer_dimensions(self, pew: 'DePew', index: int = 0) -> uLongPair:
        """The grid size of the layer at ``index``; (0, 0) when there is none."""
        layer = self.GetChain(index)
        return layer._dimensions(pew) if layer is not None else uLongPair(0, 0)

    def rw(self, read: bool, pew: 'DePew') -> bool:
        """Read or write the whole table."""
        io = pew._io
        if read:
            count = io.io_ReadLong() & _U32
            self.selected_layer_name = _read_str(io)
            while count:
                count -= 1
                if not self.AddChain(PewLayer())._rw(True, pew):
                    return False
            return True
        io.io_WriteLong(len(self._items))
        _write_str(io, self.selected_layer_name)
        for layer in self._items:
            if not layer._rw(False, pew):
                return False
        return True


# zones, road blocks, key points, backgrounds, selections
# --------------------------------------------------------------------------------------

class _PewCommonNamedZone(Chain):
    def __init__(self):
        super().__init__()
        self.present = 0
        self.moveable = 0
        self.name = ''
        self.value1 = 0
        self.value2 = 0
        self.value3 = 0
        self.points = b''        # dwords, counted
        self.value4 = 0

    def _rw_common(self, read: bool, io) -> bool:
        self.present = _rw_u16(read, io, self.present)
        if not self.present:
            return False
        self.moveable = _rw_u16(read, io, self.moveable)
        if self.moveable:
            io.io_throw(1, 'sbMoveable can only be false')
        self.name = _rw_str(read, io, self.name)
        self.value1 = _rw_u32(read, io, self.value1)
        self.value2 = _rw_u32(read, io, self.value2)
        self.value3 = _rw_u32(read, io, self.value3)
        if read:
            self.points = _read_counted(io, 4)
        else:
            _write_counted(io, self.points, 4)
        self.value4 = _rw_u32(read, io, self.value4)
        return True


class PewNamedZone(_PewCommonNamedZone):
    def __init__(self):
        super().__init__()
        self.name2 = ''

    def _rw(self, read: bool, io) -> bool:
        if self._rw_common(read, io):
            self.name2 = _rw_str(read, io, self.name2)
            if self.name != self.name2:
                io.io_throw(1, 'strname1 and 2 must be same')
        return True


class PewNamedZones(_PewChains):
    """The table of named zones."""
    _record = PewNamedZone


class PewAltNamedZone(_PewCommonNamedZone):
    def __init__(self):
        super().__init__()
        self.visible = 0

    def _rw(self, read: bool, io) -> bool:
        if self._rw_common(read, io):
            self.visible = _rw_u32(read, io, self.visible)
        return True


class PewAltNamedZones(_PewChains):
    """The table of alternative named zones."""
    _record = PewAltNamedZone


class PewRoadBlockFamily(Chain):
    def __init__(self):
        super().__init__()
        self.values = b''        # 4 dwords
        self.name = ''

    def _rw(self, read: bool, io) -> bool:
        if read:
            self.values = _read_block(io, 16)
        else:
            _write_block(io, self.values)
        self.name = _rw_str(read, io, self.name)
        return True


class PewRoadBlockFamilys(_PewChains):
    """The table of road block families."""
    _record = PewRoadBlockFamily


class PewRoadBlockModel(Chain):
    def __init__(self):
        super().__init__()
        self.value = 0
        self.position = Vector3()
        self.angle = 0.0
        self.value2 = 0
        self.type = 0            # -1 .. 3
        self.name = ''
        self.data = b''          # 25 dwords
        self.flag = 0

    def _rw(self, read: bool, io) -> bool:
        self.value = _rw_u32(read, io, self.value)
        self.position.rw(read, io, None)
        if read:
            self.angle = io.io_ReadFloat()
            self.value2 = io.io_ReadLong() & _U32
            self.type = io.io_ReadShort()
        else:
            io.io_WriteFloat(self.angle)
            io.io_WriteLong(self.value2)
            io.io_WriteShort(_s16(self.type))
        if not -1 <= self.type <= 3:
            io.io_callbackerr('PewRoadBlockModel Type not 0..3\r\n')
            return False
        self.name = _rw_str(read, io, self.name)
        if read:
            self.data = _read_block(io, 100)
        else:
            _write_block(io, self.data)
        self.flag = _rw_u16(read, io, self.flag)
        return True


class PewRoadBlockModels(_PewChains):
    """The table of road block models."""
    _record = PewRoadBlockModel


class PewRoadBlockModelList(Chain):
    def __init__(self):
        super().__init__()
        self.models = PewRoadBlockModels()
        self.name = ''
        self.values = b''        # 4 dwords
        self.value1 = 0
        self.value2 = 0
        self.flag = 0
        self.values2 = b''       # 4 dwords

    def _rw(self, read: bool, io) -> bool:
        if not self.models.rw(read, io):
            return False
        self.name = _rw_str(read, io, self.name)
        if read:
            self.values = _read_block(io, 16)
        else:
            _write_block(io, self.values)
        self.value1 = _rw_u32(read, io, self.value1)
        self.value2 = _rw_u32(read, io, self.value2)
        self.flag = _rw_u16(read, io, self.flag)
        if read:
            self.values2 = _read_block(io, 16)
        else:
            _write_block(io, self.values2)
        return True


class PewRoadBlockModelLists(_PewChains):
    """The table of road block model lists."""
    _record = PewRoadBlockModelList


class PewRoadBlock(Chain):
    def __init__(self):
        super().__init__()
        self.present = 0
        self.flag = 0
        self.values = b''        # 12 dwords
        self.type = 0            # 0 .. 3
        self.name = ''
        self.name2 = ''
        self.value = 0
        self.flag2 = 0
        self.families = PewRoadBlockFamilys()
        self.values2 = b''       # 27 dwords
        self.model_lists = PewRoadBlockModelLists()

    def _rw(self, read: bool, io) -> bool:
        self.present = _rw_u16(read, io, self.present)
        if not self.present:
            return True
        self.flag = _rw_u16(read, io, self.flag)
        if read:
            self.values = _read_block(io, 48)
        else:
            _write_block(io, self.values)
        self.type = _rw_u16(read, io, self.type)
        if self.type > 3:
            io.io_callbackerr('PewRoadBlock has Type != 0..3\r\n')
            return False
        self.name = _rw_str(read, io, self.name)
        self.name2 = _rw_str(read, io, self.name2)
        self.value = _rw_u32(read, io, self.value)
        self.flag2 = _rw_u16(read, io, self.flag2)
        self.families.rw(read, io)
        # This table is read from the input even while writing, so a project
        # with a road net block cannot be written back.
        self.values2 = _read_block(io, 108)
        return self.model_lists.rw(read, io)


class PewRoadBlocks(_PewChains):
    """The table of road net blocks."""
    _record = PewRoadBlock


class PewKeyPoint(Chain):
    def __init__(self):
        super().__init__()
        self.present = 0
        self.name = ''
        self.value1 = 0
        self.value2 = 0
        self.value3 = 0
        self.flag = 0
        self.values = b''        # 4 dwords
        self.value4 = 0
        self.text1 = ''
        self.text2 = ''
        self.text3 = ''

    def _rw(self, read: bool, io) -> bool:
        if read:
            self.present = 1
            if not io.io_ReadShort():
                self.present = 0
                return True
            if io.io_ReadShort():
                return False
        else:
            if not self.present:
                io.io_WriteShort(0)
                return True
            io.io_WriteLong(self.present)
        self.name = _rw_str(read, io, self.name)
        self.value1 = _rw_u32(read, io, self.value1)
        self.value2 = _rw_u32(read, io, self.value2)
        self.value3 = _rw_u32(read, io, self.value3)
        self.flag = _rw_u16(read, io, self.flag)
        if read:
            self.values = bytes(io.io_ReadBlock(4, 4))
        else:
            _write_fixed(io, self.values, 16)
        self.value4 = _rw_u32(read, io, self.value4)
        self.text1 = _rw_str(read, io, self.text1)
        self.text2 = _rw_str(read, io, self.text2)
        self.text3 = _rw_str(read, io, self.text3)
        return True


class PewKeyPoints(_PewChains):
    """The table of key points."""
    _record = PewKeyPoint


class PewBackGround(Chain):
    def __init__(self):
        super().__init__()
        self.name = ''
        self.filename = ''
        self.values = b''        # 4 dwords
        self.value = 0
        self.visible = 0

    def _rw(self, read: bool, io) -> bool:
        self.name = _rw_str(read, io, self.name)
        self.filename = _rw_str(read, io, self.filename)
        if read:
            self.values = bytes(io.io_ReadBlock(4, 4))
        else:
            _write_fixed(io, self.values, 16)
        self.value = _rw_u32(read, io, self.value)
        self.visible = _rw_u16(read, io, self.visible)
        return True


class PewBackGrounds(_PewChains):
    """The table of backgrounds."""
    _record = PewBackGround


class PewSelection(Chain):
    def __init__(self):
        super().__init__()
        self.name = ''
        self.count = 0
        self.data = b''          # 12 bytes per entry

    def _rw(self, read: bool, io) -> bool:
        if read:
            self.name = to_text(io.io_GetAddressAndUpdate(io.io_ReadShort() & 0xFFFF))
            self.count = io.io_ReadLong() & _U32
            self.data = io.io_GetAddressAndUpdate(12 * self.count)
        else:
            raw = to_bytes(self.name)[:0xFFFF]
            io.io_WriteShort(_s16(len(raw)))
            if raw:
                io.io_WriteBlock(raw)
            io.io_WriteLong(self.count)
            if self.count:
                _write_fixed(io, self.data, 12 * self.count)
        return True


class PewSelections(_PewChains):
    """The selections: a dword, then the table."""
    _record = PewSelection

    def __init__(self, other=None):
        super().__init__(other)
        self.value = getattr(other, 'value', 4)

    def rw(self, read: bool, io) -> bool:
        self.value = _rw_u32(read, io, self.value)
        return super().rw(read, io)


# the project
# --------------------------------------------------------------------------------------

class _Pew:
    """Everything after the header."""

    def __init__(self, dep3d: Callable[[], object]):
        self.ofp_textures = PewOFPTextures()
        self.templates = PewObjectTemplates()
        self.templates._dep3d = dep3d
        self.no_ofp_terrains = 1
        self.ofp_terrains = PewOFPTerrains()
        self.no_ofp_forests = 1
        self.ofp_forests = PewOFPForests()
        self.roadnet = _RoadNet()
        self.objects = PewObjects()
        self.layers = PewLayers()
        self.elevation = PewElevation()
        self.named_zones = PewNamedZones()
        self.road_blocks = PewRoadBlocks()
        self.alt_named_zones = PewAltNamedZones()
        self.keypoints = PewKeyPoints()
        self.backgrounds = PewBackGrounds()
        self.selections = PewSelections()

    def rw(self, read: bool, pew: 'DePew', version: int) -> int:
        io = pew._io
        say = io.io_callback
        if version == 28:
            say('Reading Elevations...')
            if not self.elevation.rw(read, io, 28):
                return PewError.CANNOT_DECODE
            say('ok\r\n')
        say('Ofp texture Templates(if any)...')
        self.ofp_textures.rw(read, io)
        say('ok\r\n')
        say('Object templates...\n')
        code = self.templates.rw(read, io)
        if code:
            return code
        say('\n===================ok\r\n')
        self.no_ofp_terrains = _rw_u16(read, io, self.no_ofp_terrains)
        if not self.no_ofp_terrains:
            say('Ofp Terrain Templates...')
            self.ofp_terrains.rw(read, io)
            say('ok\r\n')
        self.no_ofp_forests = _rw_u16(read, io, self.no_ofp_forests)
        if not self.no_ofp_forests:
            say('Ofp Forest Templates...')
            self.ofp_forests.rw(read, io)
            say('ok\r\n')
        say('RoadNet Templates...')
        self.roadnet.rw(read, io)
        say('ok\r\nReading Elevations...')
        if not self.elevation.rw(read, io, version):
            return PewError.CANNOT_DECODE
        say("ok\r\nReading Objects (p3d's)...")
        if not self.objects.rw(read, io, self.templates):
            return PewError.OBJECT_ERROR
        say('ok\r\nReading Layers (rvmats)...')
        if not self.layers.rw(read, pew):
            return PewError.MATERIAL_INDEX
        say('ok\r\nReading NamedZones...')
        if not self.named_zones.rw(read, io):
            return PewError.CANNOT_DECODE
        say('ok\r\nReading Roadnet blocks...')
        if not self.road_blocks.rw(read, io):
            return PewError.CANNOT_DECODE
        say('ok\r\nReading AltNamedZones...')
        if not self.alt_named_zones.rw(read, io):
            return PewError.CANNOT_DECODE
        say('ok\r\nReading Keypoints...')
        if not self.keypoints.rw(read, io):
            return PewError.CANNOT_DECODE
        say('ok\r\nReading Backgrounds...')
        self.backgrounds.rw(read, io)
        say('ok\r\nReading Selections...')
        self.selections.rw(read, io)
        say('ok\r\n')
        if read:
            return GenericErrors.RESIDUAL_BYTES if io.io_RemainingBytes() else 0
        # the file size goes behind the signature (also for type 28, which has no such field)
        size = io.io_GetCurrentOffset(1)
        io.io_MoveTo(7, 1)
        io.io_WriteLong(size)
        return 0


class DePew:
    """Reader/writer of pew projects."""

    def __init__(self, dll=None) -> None:
        """``dll`` is the owning ``BisDLL`` (optional)."""
        self._dll = dll
        self._io = BisFileIO(dll)
        self._pew: Optional[_Pew] = None
        self._names: Optional[Iterator[tuple]] = None
        self._name_last: Optional[tuple] = None
        self._pewtype = 0
        self._signature = ''
        self._filesize = 0
        self._header_unknown = 0
        self._data_path = ''
        self._object_path = ''
        self._gridsize = 0.0
        self._segment_size = 0.0
        self._classname = ''

    # -- plumbing ----------------------------------------------------------------------

    def GetIO(self) -> BisFileIO:
        """The file IO object."""
        return self._io

    def _dep3d(self):
        getter = getattr(self._dll, 'dll_GetDeP3d', None)
        return getter() if callable(getter) else None

    def ErrorString(self, code: int = 0) -> str:
        """The message for an error code."""
        code = int(code) & 0xFF
        return _PEW_ERRORS.get(code) or generic_error_string(code)

    def ExitMessage(self, name: str, code: int) -> int:
        """Report ``code`` for file ``name`` (silent for 0, -1, 11 and >= 100) and hand it back."""
        code = int(code)
        if code < 100 and code not in (0, -1, 11):
            self._io.io_callbackerr('\n%s DePew:%s\n', name, self.ErrorString(code))
        return code

    def Close(self) -> None:
        """Close the file and forget the project."""
        self._io.io_Close()
        self._pew = None

    def _guard(self, name: str, body: Callable[[], int]) -> int:
        try:
            return self.ExitMessage(name, body())
        except BisError as exc:
            if exc.code == GenericErrors.INTERNAL_THROW:
                self._io.io_callbackerr('\n%s: %s\n', name, exc.message)
                return 11
            return self.ExitMessage(name, exc.code)
        except MemoryError:
            return self.ExitMessage(name, GenericErrors.NO_MEMORY)
        except (struct.error, IndexError, OverflowError):
            return self.ExitMessage(name, GenericErrors.UNKNOWN_EXCEPTION)

    # -- header ------------------------------------------------------------------------

    def _read_header(self) -> int:
        io = self._io
        raw = bytes(io.io_ReadBlock(7, 1)).split(b'\0', 1)[0]
        self._signature = to_text(raw)
        self._pewtype = _SIGNATURES.get(raw, 28)
        if raw not in _SIGNATURES:
            return PewError.UNKNOWN_HEADER
        if self._pewtype == 28:
            self._gridsize = 50.0
            self._segment_size = 480.0
            return 0
        self._filesize = io.io_ReadLong() & _U32
        if self._filesize != io.io_GetFileSize() & _U32:
            return PewError.FILESIZE_CORRUPT
        self._header_unknown = io.io_ReadLong() & _U32
        if self._header_unknown:
            raise BisError('ulUnknown in header is non zero\n')
        self._data_path = _read_str(io)
        self._object_path = _read_str(io)
        self._gridsize = io.io_ReadFloat()
        self._segment_size = io.io_ReadFloat()
        self._classname = _read_str(io)
        return 0

    def _write_header(self) -> None:
        io = self._io
        io.io_WriteAsciiz('POSEW%d' % self._pewtype, 1)
        if self._pewtype != 28:
            io.io_WriteLong(self._filesize)
            io.io_WriteLong(self._header_unknown)
        _write_str(io, self._data_path)
        _write_str(io, self._object_path)
        io.io_WriteFloat(self._gridsize)
        io.io_WriteFloat(self._segment_size)
        _write_str(io, self._classname)

    def _new_header(self, pewtype: int, gridsize: float) -> bool:
        self._pewtype = pewtype
        if pewtype not in (58, 59, 60):
            return False
        self._signature = 'POSEW%d' % pewtype
        self._filesize = self._header_unknown = 0
        self._data_path = self._object_path = self._classname = ''
        self._segment_size = 480.0
        self._gridsize = _f32(gridsize)
        return True

    def pew_show_header(self) -> None:
        """Print the header fields."""
        say = self._io.io_callback
        say('Pewtype %d\r\n', self._pewtype)
        say('GridSize %.2f\r\n', self._gridsize)
        say('SegmentSize %.2f\r\n', self._segment_size)
        say('RvmatPath=%s\r\n', self._data_path)
        if self._classname:
            say('classname=%s\r\n', self._classname)
        if self._object_path:
            say('P3dPath=%s\r\n', self._object_path)

    def pew_show_tail(self) -> None:
        """Print the sizes and counts of the tables."""
        pew = self._pew
        if pew is None:
            return
        say = self._io.io_callback
        say('Terrain Elevation Size %u x %u\r\n', pew.elevation.dims.first, pew.elevation.dims.second)
        say('nLayers %u\r\n', len(pew.layers))
        for index in range(len(pew.layers)):
            dims = pew.layers.pew_get_layer_dimensions(self, index)
            say('Texture layer %u   Size %u x %u\r\n', index, dims.first, dims.second)

    # -- opening and creating ----------------------------------------------------------

    def Open(self, name, options: int = 0, callback: PrintCallback = None, data=None, size: int = 0) -> int:
        """Same as :meth:`pew_Open`; the last two arguments are not used."""
        return self.pew_Open(name, options, callback)

    def pew_Open(self, name, options: int = 0, callback: PrintCallback = None) -> int:
        """``name`` is a file name (``.pew`` is added when missing) or the file's
        bytes.  Returns 0 or an error code (see :meth:`ErrorString`): 3
        unreadable, 7 bytes left over, 12 truncated, 13 undecodable section, 16
        duplicated template id, 17 bad object, 19 bad material index, 11 a
        message was printed.  What was read up to an error stays available.
        """
        shown = '<memory>' if isinstance(name, (bytes, bytearray, memoryview)) else name
        return self._guard(shown, lambda: self._open(name, options, callback))

    def _open(self, name, options: int, callback: PrintCallback) -> int:
        io = self._io
        io.io_SetStdioCallBack(callback)
        io.io_Close()
        self._pew = None
        self._names = self._name_last = None
        io.io_set_options(options)
        io.io_add_common_error(0)
        io.io_add_common_error(options)
        if isinstance(name, (bytes, bytearray, memoryview)):
            io.io_LoadBuffer(name, '<memory>')
        elif not io.io_LoadFile1(name, 'pew'):
            return GenericErrors.BAD_FILE
        self._read_header()         # the body is read whatever the header was
        self.pew_show_header()
        self._pew = _Pew(self._dep3d)
        code = self._pew.rw(True, self, self._pewtype)
        if not code:
            self.pew_show_tail()
        return code

    def Create(self, name, options: int = 0) -> int:
        """Same as :meth:`pew_Create`."""
        return self.pew_Create(name, options)

    def pew_Create(self, name, options: int = 0) -> int:
        """Write the project to ``name`` (``.pew`` is added when missing).  Returns 0 or an error code.
        """
        return self._guard(name, lambda: self._create(name))

    def _create(self, name) -> int:
        io = self._io
        if self._pew is None or not io.io_CreateFile(name, 'pew'):
            return GenericErrors.BAD_FILE
        try:
            self._write_header()
            code = self._pew.rw(False, self, self._pewtype)
        except BaseException:
            # the output stays open (and the partial file locked) until Close()
            out = getattr(io, '_out', None)
            if out is not None:
                out.flush()
            raise
        io.io_CloseOutput()
        return code

    def pew_binary(self) -> bytes:
        """The file :meth:`pew_Create` would write, as bytes."""
        io = self._io
        if self._pew is None or not io.io_CreateBuffer():
            raise BisError(GenericErrors.BAD_FILE)
        try:
            self._write_header()
            code = self._pew.rw(False, self, self._pewtype)
            if code:
                raise BisError(code, self.ErrorString(code))
            return io.io_GetOutData()
        finally:
            io.io_CloseOutput()

    # -- making a project from a terrain -----------------------------------------------

    def MakePew(self, name: str = '', pewtype: int = 60, wrp=None, callback: PrintCallback = None,
                config: Optional[str] = None) -> int:
        """Start an empty project of type 58, 59 or 60 for a terrain: header, one
        texture layer.  ``config`` names an optional pew config (its ``class
        objects { colors[] = ... }`` sets type and colour of the templates made
        later by :meth:`AddPewModels`).  Returns 0, 3 for another type, 20 for
        a bad config.  ``name`` is not used.
        """
        io = self._io
        io.io_SetStdioCallBack(callback)
        io.io_set_options(0)
        ratio = wrp.wrp_MapToLayerRatio()
        shift = {1: 0, 2: 1, 4: 2, 8: 3, 16: 4, 32: 5}.get(ratio)
        if shift is None:
            shift = ratio >> 1
            io.io_callback('texture & terrain size=%d (not x 1,2 or 4)\r\n', ratio)
        self._pew = _Pew(self._dep3d)
        self._names = None
        if config:
            getter = getattr(self._dll, 'dll_GetRap', None)
            if callable(getter):
                rap = getter()
            else:
                from .rap import Rapify
                rap = Rapify()
            code = rap.rap_CreateMeta(config, 0, None)
            if code:
                io.io_callbackerr('Config File: %s', rap.ErrorString(code))
                return PewError.BAD_CONFIG
            objects = rap.rap_get_class('objects')
            colors = objects.rpe_get_array('colors') if objects is not None else None
            if colors is None:
                io.io_callbackerr('Config File: has no class objects.colors[]=')
                return PewError.BAD_CONFIG
            self._pew.templates.colors = colors.rpe_get_entry(None, 4096)
        if not self._new_header(pewtype, wrp.wrp_GetMapResolution()):
            io.io_callback('unknown pose type\r\n')
            return GenericErrors.BAD_FILE
        self._pew.layers.InitPewLayers(brand.NAME, shift)
        return 0

    def AddPewModels(self, wrp) -> int:
        """One object slot per terrain object id, a template per model; models
        used by the terrain's road net become artificial.  Returns 0 or an
        error code (21: a model could not be measured).
        """
        io = self._io
        pew = self._pew
        flat = wrp.wrp_GetVersion() == 1
        objects = wrp.wrp_get_object()
        if not len(objects):
            return 0
        io.io_callback("...Generating new objectID's\r\n")
        highest = 0
        for obj in objects:
            if obj.id > highest:
                highest = obj.id
        for _ in range(highest + 1):
            pew.objects.AddPewObject()
        io.io_callback('...adding Objects\r\n')
        for obj in objects:
            template_id = pew.templates.AddPewObjectTemplateFromWrp(obj)
            if template_id == -1:
                return PewError.NON_LINEAR_MODEL_INDEX
            code = pew.objects.SetPewObject1(template_id, obj, self, flat)
            if code:
                if code != PewError.DUAL_OBJECT_ID:
                    return code
                slot = pew.objects.AddPewObject()
                # the message names the highest id so far, not the new one
                io.io_msg_warning_only('duplicated object id %d is replaced with %d', obj.id, highest)
                highest = slot.id
                obj.id = highest
                code = pew.objects.SetPewObject1(template_id, obj, self, flat)
                if code:
                    return code
        for cell in wrp.wrp_get_roadxy():
            for part in cell.parts:
                for template in pew.templates:
                    if FileStringA(template.filename).fs_CompareFilenameExtOnly(part.name, 0):
                        template.object_type = 2
                        break
        return 0

    def AddPewMaterials(self, wrp) -> None:
        """The terrain's layer materials, bar the first (the sea), go to the first
        layer by file name; their folder becomes the data path.
        """
        files = wrp.wrp_get_rvmat()
        if len(files) < 2:
            return
        scratch = FileStringA()
        folder = scratch.fs_Extract(3, files[1].name) or ''
        for entry in files[1:]:
            self._pew.layers.AddPewMaterial(scratch.fs_Extract(12, entry.name) or '', 64)
        self._data_path = folder

    def AddPewMaterialIndexes(self, wrp) -> bool:
        """Take the material indexes of an open terrain; False when the layer grids differ in size."""
        wanted = uLongPair(*wrp.wrp_GetLayerDimensionsPtr())
        if self.pew_get_layer_dimensions(0) != wanted:
            return False
        self._pew.layers.AddPewMaterialIndexes(self, wrp.wrp_get_rvmat_indices())
        return True

    def AddPewElevations(self, wrp) -> None:
        """Take the heights of an open terrain."""
        heights = wrp.wrp_get_elevations()
        if heights is None:
            getter = getattr(wrp, 'GetIO', None)
            io = (getter() if callable(getter) else None) or self._io
            io.io_throw(1, 'no elevations\r\n')
        elevation = self._pew.elevation
        if len(elevation.data) or len(elevation.coarse):
            raise BisError(GenericErrors.NO_MEMORY)
        dims = uLongPair(*wrp.wrp_GetMapDimensionsPtr())
        elevation.dims = dims
        elevation.data = array('f', heights[:dims.first * dims.second])
        elevation.coarse = array('f', bytes(4 * (dims.first >> 2) * (dims.second >> 2)))
        elevation.unknown = 0

    # -- header values -----------------------------------------------------------------

    def pew_get_signature(self) -> str:
        """The file's signature (``POSEW60`` ...)."""
        return self._signature

    def pew_get_data_path(self) -> str:
        """Folder of the layer rvmats."""
        return self._data_path

    def pew_get_object_path(self) -> str:
        """The object path of the header."""
        return self._object_path

    def pew_get_island_classname(self) -> str:
        """The object path: this does not give the class name of the header."""
        return self._object_path

    def pew_get_gridsize(self) -> float:
        """Metres per elevation cell."""
        return self._gridsize

    def pew_get_segment_size(self) -> float:
        """The segment size of the header."""
        return self._segment_size

    # -- tables ------------------------------------------------------------------------

    def _first(self, table: str, count, counted: Optional[str] = None):
        pew = self._pew
        if pew is None:
            _count_out(count, 0)
            return None
        _count_out(count, len(getattr(pew, counted or table)))
        return getattr(pew, table).GetFirst()

    def pew_get_objects(self) -> Optional[PewObjects]:
        """The object table, or ``None`` without a project."""
        return self._pew.objects if self._pew is not None else None

    def pew_get_object(self, index=None) -> Optional[PewObject]:
        """The slot at ``index``; or the first slot, with the number of
        *layers* (not objects) put in the count list.
        """
        if isinstance(index, int):
            return self._pew.objects.GetChain(index) if self._pew is not None else None
        return self._first('objects', index, 'layers')

    def pew_delete_objects(self) -> None:
        """Remove every object."""
        self._pew.objects.DeleteAllChain()

    def pew_get_template(self, template_id=None) -> Optional[PewObjectTemplate]:
        """The template with that id; or the first template (and the count).
        """
        if isinstance(template_id, int):
            return self._pew.templates.GetPewObjectTemplate(template_id) if self._pew is not None else None
        return self._first('templates', template_id)

    def pew_get_max_template_id(self) -> int:
        """The highest template id; -1 without a project."""
        if self._pew is None:
            return -1
        return max([t.id for t in self._pew.templates], default=0)

    def pew_add_template(self, template_id: int, filename: Optional[str] = None, object_type: int = 1,
                         colour: int = -1):
        """A blank template with that id (returned); or, given a model name, a
        template filled from it (the id, or -1, is returned).
        """
        templates = self._pew.templates
        if filename is None:
            return templates.AddPewObjectTemplate(template_id)
        return templates.AddPewObjectTemplateFromModelID(template_id, filename, object_type, colour)

    def pew_delete_template(self, template: PewObjectTemplate) -> int:
        """Remove a template.  Returns 1 when it was in the list."""
        return int(self._pew.templates.DeleteChain(template))

    def pew_delete_templates(self) -> None:
        """Remove every template; the objects go too."""
        self.pew_delete_objects()
        self._pew.templates.DeleteAllChain()

    def pew_template_used_in_objects(self, template: PewObjectTemplate) -> int:
        """1 when a valid object uses the template."""
        return int(self._pew.objects.pewobject_valid(template.id))

    def pew_get_elevations(self) -> Optional[PewElevation]:
        """The height grid, or ``None`` without a project."""
        return self._pew.elevation if self._pew is not None else None

    def pew_get_layer(self, count=None) -> Optional[PewLayer]:
        """The first layer (and the count)."""
        return self._first('layers', count)

    def pew_get_layer_dimensions(self, index: int = 0) -> uLongPair:
        """The grid size of the layer at ``index``; (0, 0) when there is none."""
        if self._pew is None:
            return uLongPair(0, 0)
        return self._pew.layers.pew_get_layer_dimensions(self, index)

    def pew_get_packet(self, packet=None) -> int:
        """1 when there is a layer; the first layer's grid size is then stored in
        ``packet`` (a ``uLongPair`` to fill, or a list that receives one).
        """
        layer = self.pew_get_layer()
        if layer is None:
            return 0
        dims = layer._dimensions(self)
        if isinstance(packet, uLongPair):
            packet.first, packet.second = dims.first, dims.second
        elif isinstance(packet, list):
            packet[:] = [dims]
        return 1

    def pew_get_selected_layer_name(self) -> str:
        """The name of the selected layer."""
        return self._pew.layers.selected_layer_name if self._pew is not None else ''

    def pew_get_artificialobject(self) -> None:
        """Always ``None``."""
        return None

    def pew_get_road(self, count=None) -> Optional[PewRoad]:
        """The first road (and the count)."""
        pew = self._pew
        _count_out(count, len(pew.roadnet.roads) if pew is not None else 0)
        return pew.roadnet.roads.GetFirst() if pew is not None else None

    def pew_get_xroad(self, count=None) -> Optional[PewXRoad]:
        """The first crossroad (and the count)."""
        pew = self._pew
        _count_out(count, len(pew.roadnet.xroads) if pew is not None else 0)
        return pew.roadnet.xroads.GetFirst() if pew is not None else None

    def pew_get_road_block(self, count=None) -> Optional[PewRoadBlock]:
        """The first road block (and the count)."""
        return self._first('road_blocks', count)

    def pew_get_background(self, count=None) -> Optional[PewBackGround]:
        """The first background (and the count)."""
        return self._first('backgrounds', count)

    def pew_get_ofp_terrain(self, count=None) -> Optional[PewOFPTerrain]:
        """The first OFP terrain (and the count)."""
        return self._first('ofp_terrains', count)

    def pew_get_ofp_texture(self, count=None) -> Optional[PewOFPTexture]:
        """The first OFP texture (and the count)."""
        return self._first('ofp_textures', count)

    def pew_get_ofp_forest(self, count=None) -> Optional[PewOFPForest]:
        """The first OFP forest (and the count)."""
        return self._first('ofp_forests', count)

    def pew_get_named_zone(self, count=None) -> Optional[PewNamedZone]:
        """The first named zone (and the count)."""
        return self._first('named_zones', count)

    def pew_get_alt_named_zone(self, count=None) -> Optional[PewAltNamedZone]:
        """The first alternative named zone (and the count)."""
        return self._first('alt_named_zones', count)

    def pew_get_keypoint(self, count=None) -> Optional[PewKeyPoint]:
        """The first key point (and the count)."""
        return self._first('keypoints', count)

    def pew_get_selection(self, count=None) -> Optional[PewSelection]:
        """The first selection (and the count)."""
        return self._first('selections', count)

    # -- file names --------------------------------------------------------------------

    def GetFilenames(self, restart: int = 0) -> Optional[str]:
        """Same as :meth:`pew_GetFilenames`."""
        return self.pew_GetFilenames(restart)

    def pew_GetFilenames(self, restart: int = 0) -> Optional[str]:
        """One name per call, ``None`` at the end.  Start with a non-zero
        ``restart``: without it the template models are left out.  The
        order: data path, object path, class name, template models, layer
        materials, background names, then the first and the third name of
        every OFP texture.
        """
        if restart:
            self._names = self._walk_names(True)
        elif self._names is None:
            self._names = self._walk_names(False)
        self._name_last = next(self._names, None)
        if self._name_last is None:
            return None
        return getattr(*self._name_last)

    def pew_SetFilename(self, name: str) -> bool:
        """Replace the name :meth:`pew_GetFilenames` returned last."""
        if self._name_last is None:
            return False
        setattr(self._name_last[0], self._name_last[1], str(name))
        return True

    def _walk_names(self, templates: bool = True) -> Iterator[tuple]:
        """(owner, attribute) of every file name, in the order of the walk."""
        yield self, '_data_path'
        yield self, '_object_path'
        yield self, '_classname'
        pew = self._pew
        if pew is None:
            return
        if templates:
            for template in list(pew.templates):
                yield template, 'filename'
        for layer in list(pew.layers):
            for material in list(layer.materials):
                yield material, 'name'
        for background in list(pew.backgrounds):
            yield background, 'name'
        for texture in list(pew.ofp_textures):
            yield texture, 'name'
        for texture in list(pew.ofp_textures):
            yield texture, 'name3'

    def pew_filenames(self) -> list:
        """Every name :meth:`pew_GetFilenames` gives, as a list."""
        return [getattr(owner, attribute) for owner, attribute in self._walk_names(True)]
