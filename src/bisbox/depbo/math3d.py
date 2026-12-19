"""Vector3, Vector4, Matrix4.

Components are single precision in the files; values are kept as Python
floats and narrowed to ``float`` (f32) when packed.
"""

from __future__ import annotations

import math
import struct
from typing import Iterable, Optional, Union

__all__ = ['Vector3', 'Vector4', 'Matrix4']

_F3 = struct.Struct('<3f')
_F4 = struct.Struct('<4f')
_F12 = struct.Struct('<12f')
_F1 = struct.Struct('<f')


def _f32(value: float) -> float:
    """Round to single precision, as storing into a C ``float`` does."""
    try:
        return _F1.unpack(_F1.pack(value))[0]
    except OverflowError:
        return math.copysign(math.inf, value)


class Vector3:
    """Three floats: ``x``, ``y``, ``z``."""

    __slots__ = ('x', 'y', 'z')
    SIZE = 12

    def __init__(self, x: Union[float, 'Vector3', Iterable[float]] = 0.0, y: float = 0.0, z: float = 0.0):
        if isinstance(x, Vector3):
            x, y, z = x.x, x.y, x.z
        elif not isinstance(x, (int, float)):
            x, y, z = x
        self.x, self.y, self.z = float(x), float(y), float(z)

    # -- conversions
    @classmethod
    def unpack(cls, data, offset: int = 0) -> 'Vector3':
        return cls(*_F3.unpack_from(data, offset))

    def pack(self) -> bytes:
        return _F3.pack(_f32(self.x), _f32(self.y), _f32(self.z))

    def set(self, value: Union[float, 'Vector3']) -> 'Vector3':
        """Copy a vector, or set all three components to one number."""
        if isinstance(value, Vector3):
            self.x, self.y, self.z = value.x, value.y, value.z
        else:
            self.x = self.y = self.z = float(value)
        return self

    def __iter__(self):
        return iter((self.x, self.y, self.z))

    def __len__(self) -> int:
        return 3

    def __getitem__(self, index: int) -> float:
        return (self.x, self.y, self.z)[index]

    def __setitem__(self, index: int, value: float) -> None:
        setattr(self, 'xyz'[index], float(value))

    def __repr__(self) -> str:
        return 'Vector3(%r, %r, %r)' % (self.x, self.y, self.z)

    def copy(self) -> 'Vector3':
        return Vector3(self.x, self.y, self.z)

    # -- comparisons
    def IsZero(self) -> bool:
        return self.x == 0.0 and self.y == 0.0 and self.z == 0.0

    def __eq__(self, other) -> bool:
        if isinstance(other, Vector3):
            return self.x == other.x and self.y == other.y and self.z == other.z
        if isinstance(other, (int, float)):
            # against a number: true only for a non-zero number matching x and z
            return self.x == other and other != 0.0 and self.z == other
        return NotImplemented

    def __ne__(self, other) -> bool:
        result = self.__eq__(other)
        return result if result is NotImplemented else not result

    __hash__ = None

    # -- arithmetic
    def __add__(self, other: 'Vector3') -> 'Vector3':
        return Vector3(_f32(self.x + other.x), _f32(self.y + other.y), _f32(self.z + other.z))

    def __sub__(self, other: 'Vector3') -> 'Vector3':
        return Vector3(_f32(self.x - other.x), _f32(self.y - other.y), _f32(self.z - other.z))

    def __neg__(self) -> 'Vector3':
        return Vector3(-self.x, -self.y, -self.z)

    def __mul__(self, scale: float) -> 'Vector3':
        return Vector3(_f32(self.x * scale), _f32(self.y * scale), _f32(self.z * scale))

    def __truediv__(self, scale: float) -> 'Vector3':
        return Vector3(_f32(self.x / scale), _f32(self.y / scale), _f32(self.z / scale))

    def __iadd__(self, other: Union['Vector3', float]) -> 'Vector3':
        if isinstance(other, Vector3):
            self.x, self.y, self.z = _f32(self.x + other.x), _f32(self.y + other.y), _f32(self.z + other.z)
        else:
            self.x, self.y, self.z = _f32(self.x + other), _f32(self.y + other), _f32(self.z + other)
        return self

    def __isub__(self, other: Union['Vector3', float]) -> 'Vector3':
        if isinstance(other, Vector3):
            self.x, self.y, self.z = _f32(self.x - other.x), _f32(self.y - other.y), _f32(self.z - other.z)
        else:
            self.x, self.y, self.z = _f32(self.x - other), _f32(self.y - other), _f32(self.z - other)
        return self

    def __imul__(self, scale: float) -> 'Vector3':
        self.x, self.y, self.z = _f32(self.x * scale), _f32(self.y * scale), _f32(self.z * scale)
        return self

    def __itruediv__(self, scale: float) -> 'Vector3':
        self.x, self.y, self.z = _f32(self.x / scale), _f32(self.y / scale), _f32(self.z / scale)
        return self

    # -- binary i/o
    def rw(self, read: bool, io, name: Optional[str] = None) -> 'Vector3':
        """Read (validating the floats) or write through a BisFileIO."""
        if read:
            self.set(io.io_ReadVectors(1)[0])
            io.io_test_val(self, name if name is not None else 'a vector3')
        else:
            io.io_WriteVectors(self, 1)
        return self


class Vector4:
    """Four floats: ``x``, ``y``, ``z``, ``w`` (a quaternion, or a padded Vector3)."""

    __slots__ = ('x', 'y', 'z', 'w')
    SIZE = 16

    def __init__(self, x: Union[float, 'Vector4', Iterable[float]] = 0.0, y: float = 0.0, z: float = 0.0,
                 w: float = 0.0):
        if isinstance(x, Vector4):
            x, y, z, w = x.x, x.y, x.z, x.w
        elif not isinstance(x, (int, float)):
            x, y, z, w = x
        self.x, self.y, self.z, self.w = float(x), float(y), float(z), float(w)

    @classmethod
    def unpack(cls, data, offset: int = 0) -> 'Vector4':
        return cls(*_F4.unpack_from(data, offset))

    def pack(self) -> bytes:
        return _F4.pack(_f32(self.x), _f32(self.y), _f32(self.z), _f32(self.w))

    def set(self, value: 'Vector4') -> 'Vector4':
        self.x, self.y, self.z, self.w = value.x, value.y, value.z, value.w
        return self

    def __iter__(self):
        return iter((self.x, self.y, self.z, self.w))

    def __len__(self) -> int:
        return 4

    def __getitem__(self, index: int) -> float:
        return (self.x, self.y, self.z, self.w)[index]

    def __setitem__(self, index: int, value: float) -> None:
        setattr(self, 'xyzw'[index], float(value))

    def __repr__(self) -> str:
        return 'Vector4(%r, %r, %r, %r)' % (self.x, self.y, self.z, self.w)

    def copy(self) -> 'Vector4':
        return Vector4(self.x, self.y, self.z, self.w)

    def IsZero(self) -> bool:
        return self.x == 0.0 and self.y == 0.0 and self.z == 0.0 and self.w == 0.0

    def __eq__(self, other) -> bool:
        if isinstance(other, Vector4):
            return tuple(self) == tuple(other)
        if isinstance(other, (int, float)):
            return all(c == other for c in self)
        return NotImplemented

    def __ne__(self, other) -> bool:
        result = self.__eq__(other)
        return result if result is NotImplemented else not result

    __hash__ = None

    def _map(self, other, op) -> tuple:
        if isinstance(other, Vector4):
            return tuple(_f32(op(a, b)) for a, b in zip(self, other))
        return tuple(_f32(op(a, other)) for a in self)

    def __add__(self, other: 'Vector4') -> 'Vector4':
        return Vector4(*self._map(other, lambda a, b: a + b))

    def __sub__(self, other: 'Vector4') -> 'Vector4':
        return Vector4(*self._map(other, lambda a, b: a - b))

    def __neg__(self) -> 'Vector4':
        return Vector4(-self.x, -self.y, -self.z, -self.w)

    def __mul__(self, scale: float) -> 'Vector4':
        return Vector4(*self._map(scale, lambda a, b: a * b))

    def __truediv__(self, scale: float) -> 'Vector4':
        return Vector4(*self._map(scale, lambda a, b: a / b))

    def __iadd__(self, other) -> 'Vector4':
        self.x, self.y, self.z, self.w = self._map(other, lambda a, b: a + b)
        return self

    def __isub__(self, other) -> 'Vector4':
        self.x, self.y, self.z, self.w = self._map(other, lambda a, b: a - b)
        return self

    def __imul__(self, scale: float) -> 'Vector4':
        self.x, self.y, self.z, self.w = self._map(scale, lambda a, b: a * b)
        return self

    def __itruediv__(self, scale: float) -> 'Vector4':
        self.x, self.y, self.z, self.w = self._map(scale, lambda a, b: a / b)
        return self

    def rw(self, read: bool, io, quaternion: bool = True) -> 'Vector4':
        """Read or write through a BisFileIO: 16 bytes, or 12 (``w`` = 0) when not a quaternion."""
        if read:
            if quaternion:
                self.set(io.io_ReadQnion(1)[0])
            else:
                v = io.io_ReadVectors(1)[0]
                self.x, self.y, self.z, self.w = v.x, v.y, v.z, 0.0
        elif quaternion:
            io.io_WriteQnion(self, 1)
        else:
            io.io_WriteVectors(Vector3(self.x, self.y, self.z), 1)
        return self


class Matrix4:
    """A 4x3 transform: three orientation rows and a position row, 12 floats.

    ``m[0]`` .. ``m[3]`` are the rows as :class:`Vector3`; ``m[3]`` is the position.
    """

    __slots__ = ('rows',)
    SIZE = 48

    def __init__(self, a: Union['Matrix4', Vector3, None] = None, b: Optional[Vector3] = None,
                 c: Optional[Vector3] = None, d: Optional[Vector3] = None):
        if isinstance(a, Matrix4):
            self.rows = [r.copy() for r in a.rows]
        elif a is None:
            self.rows = [Vector3(1, 0, 0), Vector3(0, 1, 0), Vector3(0, 0, 1), Vector3(0, 0, 0)]
        else:
            self.rows = [Vector3(a), Vector3(b), Vector3(c), Vector3(d)]

    # -- conversions
    def _floats(self) -> list:
        return [c for row in self.rows for c in row]

    def _set_floats(self, values) -> 'Matrix4':
        values = list(values)
        self.rows = [Vector3(*values[i:i + 3]) for i in range(0, 12, 3)]
        return self

    @classmethod
    def unpack(cls, data, offset: int = 0) -> 'Matrix4':
        return cls()._set_floats(_F12.unpack_from(data, offset))

    def pack(self) -> bytes:
        return _F12.pack(*[_f32(v) for v in self._floats()])

    def set(self, other: 'Matrix4') -> 'Matrix4':
        self.rows = [r.copy() for r in other.rows]
        return self

    def copy(self) -> 'Matrix4':
        return Matrix4(self)

    def __getitem__(self, index: int) -> Vector3:
        return self.rows[index]

    def __setitem__(self, index: int, value: Vector3) -> None:
        self.rows[index] = Vector3(value)

    def __eq__(self, other) -> bool:
        if isinstance(other, Matrix4):
            return self.pack() == other.pack()
        return NotImplemented

    __hash__ = None

    def __repr__(self) -> str:
        return 'Matrix4(%r, %r, %r, %r)' % tuple(self.rows)

    def __imul__(self, other: 'Matrix4') -> 'Matrix4':
        """Compose with ``other`` (row vector convention: this transform first, then ``other``)."""
        a, b = self._floats(), other._floats()
        out = []
        for i in range(4):
            for k in range(3):
                value = 0.0
                for j in range(3):
                    value = _f32(value + _f32(a[3 * i + j] * b[3 * j + k]))
                if i == 3:
                    value = _f32(value + b[9 + k])
                out.append(value)
        return self._set_floats(out)

    # -- named accessors
    def mtx4_GetPosition(self) -> Vector3:
        return self.rows[3]

    def mtx4_SetPosition(self, x: float, y: float, z: float) -> None:
        self.rows[3] = Vector3(_f32(x), _f32(y), _f32(z))

    def mtx4_GetScale(self) -> float:
        f = self._floats()
        return math.sqrt(f[0] * f[0] + f[3] * f[3] + f[6] * f[6])

    def GetDirectionInDegrees(self) -> float:
        """Heading about the vertical axis, 0..360 (-1.0 for a degenerate matrix)."""
        f = self._floats()
        length = math.sqrt(f[0] * f[0] + f[3] * f[3] + f[6] * f[6])
        try:
            cos_a = f[0] / length
            sin_a = f[6] / length
        except ZeroDivisionError:
            return -1.0
        if abs(cos_a) <= 1.0:
            angle = math.acos(cos_a) * 180.0 / math.pi
            return angle if sin_a >= 0.0 else 360.0 - angle
        if abs(sin_a) > 1.0:
            return -1.0
        angle = math.asin(sin_a) * 180.0 / math.pi
        if cos_a >= 0.0 and sin_a < 0.0:
            return angle + 360.0
        if cos_a < 0.0 and sin_a < 0.0:
            return 180.0 - angle
        return angle + 270.0

    def mtx4_GetOrientation(self) -> float:
        """Heading in radians, rounded to whole degrees."""
        f = self._floats()
        m00, m20 = f[0], f[6]
        deg_cos = math.floor(math.asin(min(1.0, abs(m00))) * 180.0 / math.pi + 0.5)
        result = math.floor(math.asin(min(1.0, abs(m20))) * 180.0 / math.pi + 0.5)
        if m20 < 0.0:
            result = result + 180.0 if m00 < 0.0 else deg_cos + 270.0
        elif m00 < 0.0:
            result = deg_cos + 90.0
        return float(int(result) % 360) * math.pi / 180.0

    def mtx4_SetOrientation(self, radians: float, scale: float = 1.0) -> None:
        """Set a rotation about the vertical axis, scaled (the up row and position are left alone)."""
        c = _f32(math.cos(radians) * scale)
        s = _f32(math.sin(radians) * scale)
        f = self._floats()
        f[0], f[1], f[2] = c, 0.0, -s
        f[3], f[5] = 0.0, 0.0
        f[6], f[7], f[8] = s, 0.0, c
        self._set_floats(f)

    def SetDirectionInDegrees(self, degrees: float, scale: float = 1.0) -> None:
        self.mtx4_SetOrientation(degrees * math.pi / 180.0, scale)

    def mtx_Convert2Row(self) -> 'Matrix4':
        """Turn a column-major 3x4 layout (as stored in some files) into the 4x3 row layout."""
        f = self._floats()
        return self._set_floats([f[i + 4 * j] for i in range(4) for j in range(3)])

    def mtx_Convert2Column(self) -> 'Matrix4':
        """The inverse of :meth:`mtx_Convert2Row`."""
        f = self._floats()
        return self._set_floats([f[i + 3 * j] for i in range(3) for j in range(4)])

    def rw(self, read: bool, io, column_major: bool = False) -> 'Matrix4':
        """Read or write 48 bytes through a BisFileIO, converting from/to column layout if asked."""
        if read:
            self.set(io.io_ReadMatrix4())
        else:
            if column_major:
                self.mtx_Convert2Column()
            io.io_WriteMatrix4(self)
        if column_major:
            self.mtx_Convert2Row()
        return self
