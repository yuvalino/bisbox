"""BisFileIO: the file/stream layer every engine reads and writes through.

Holds ``BisFileIO``, ``BisFunion``, ``BisDunion`` and ``DosTimer``.

How it works
------------
* *Input* is a whole file held in memory (``io_LoadFile1`` or
  ``io_LoadBuffer``) and read with a cursor; *output* is a file opened by
  ``io_CreateFile`` (or the in-memory ``io_CreateBuffer``).  One object can
  have both open at once.
* Positions in the input are offsets: ``io_GetAddress()`` returns a
  ``memoryview`` from the cursor to the end, ``io_GetAddressAndUpdate(n)``
  returns the next ``n`` bytes, ``io_SetAddress`` / ``io_BytesUsed`` take an
  offset.
* Results are return values (``io_read_file`` returns the bytes,
  ``io_ReadBlock(size, count)`` returns the block).
* Failures raise :class:`BisError` (``code`` is a ``GenericErrors``
  value: 12 for reading past the end, 6 for a failed write ...).
* The callbacks are ``Callable[[str], bool]`` receiving the already
  formatted text, with plain ``\\n`` line ends.

There is no compression in BisFileIO itself: LZSS / LZO live with the engines
that need them (see ``bisbox.depbo._lz``).
"""

from __future__ import annotations

import io as _io
import math
import os
import random
import shutil
import struct
import sys
import time
from typing import Callable, Optional, Union
from . import brand

from .chains import uLongPair
from .math3d import Matrix4, Vector3, Vector4
from .strings import (BisError, FileStringA, FileKind, GenericErrors, GenString, StrPath, _fspath,
                      _os_path, c_format, generic_error_string, to_bytes, to_text)

__all__ = ['BisFileIO', 'BisFunion', 'BisDunion', 'DosTimer', 'BisError', 'GenericErrors',
           'generic_error_string', 'PrintCallback']

PrintCallback = Callable[[str], bool]

_UTF8_BOM = b'\xef\xbb\xbf'

# kinds understood by BisFileIO.io_read / io_write
_KINDS = {
    'uchar': '<B', 'byte': '<B', 'char': '<b', 'bool': '<B',
    'short': '<h', 'ushort': '<H',
    'int': '<i', 'long': '<i', 'uint': '<I', 'ulong': '<I',
    'float': '<f', 'double': '<d',
    'int64': '<q', 'longlong': '<q',
    'uint64': '<I',        # stores 4 bytes
}


def _kind_name(kind) -> str:
    if isinstance(kind, str):
        return kind.lower()
    if kind is bool:
        return 'bool'
    if kind is int:
        return 'int'
    if kind is float:
        return 'float'
    if kind is uLongPair:
        return 'ulongpair'
    raise TypeError('io_read/io_write: unknown kind %r' % (kind,))


def _normalise_loaded(raw: bytes) -> Optional[bytes]:
    """What happens to every file that is loaded whole.

    Text (a file without NUL bytes) loses a UTF-8 BOM; UTF-16 LE text is turned
    into UTF-8; UTF-16 BE and UTF-32 text is refused (``None``).  Anything else
    comes back untouched.
    """
    size = len(raw)
    if not size:
        return raw
    if b'\0' not in raw:
        return raw[3:] if raw.startswith(_UTF8_BOM) else raw
    if size % 2 == 0:
        try:
            text = raw.decode('utf-16-le')
        except UnicodeDecodeError:
            text = None
        if text is not None and '\0' not in text:
            if raw.startswith(b'\xfe\xff'):
                return None
            if raw.startswith(b'\xff\xfe'):
                return text[1:].encode('utf-8')
            if raw[:4] in (b'\x00\x00\xfe\xff', b'\xff\xfe\x00\x00'):
                return None
    return raw


class BisFileIO:
    """Binary reader/writer with message and error plumbing."""

    def __init__(self, dll=None):
        self._ioCommonInit(dll)

    def _ioCommonInit(self, dll=None) -> None:
        self._dll = dll
        self._data: Optional[bytes] = None      # input buffer
        self._size = 0
        self._pos = 0
        self._external = False                  # input belongs to a pbo entry
        self._out = None                        # output file object
        self._file_date = 0
        self._filename = FileStringA()          # name of the opened file
        self._scratch = FileStringA()
        self._indent = 0
        self._options = 0
        self._common_errors = 0
        self._stdio_cb: Optional[PrintCallback] = None
        self._err_cb: Optional[PrintCallback] = None
        self._mime = ''

    # ------------------------------------------------------------------ owner / options
    def io_SetDllParent(self, dll) -> None:
        self._dll = dll

    def io_GetDllParent(self):
        return self._dll

    def io_set_options(self, options: int, unused: int = 0) -> int:
        self._options = options
        return options

    def io_get_options(self, mask: int = 0xFFFFFFFFFFFFFFFF) -> int:
        return self._options & mask

    def io_add_common_error(self, count: int) -> None:
        """Add to the error counter; 0 resets it."""
        if count:
            self._common_errors += count
        else:
            self._common_errors = 0

    def io_has_common_error(self) -> int:
        return self._common_errors

    def io_bis_folder(self, option_mask: int) -> int:
        """With the option set: is the opened file inside ``a3\\`` or ``dz\\`` (Bohemia's own data)?"""
        if not self.io_get_options() & option_mask:
            return 0
        name = self.io_GetOpenedFileName(0)
        if name.startswith('\\'):
            name = name[1:]
        return int(name[:2].lower() in ('a3', 'dz'))

    def io_random(self, low: int, high: int) -> int:
        return int(random.random() * (high - low) + low)

    # ------------------------------------------------------------------ messages
    def io_SetStdioCallBack(self, callback: Optional[PrintCallback]) -> None:
        """Where progress text goes.  Also used for errors until an error callback is set."""
        self._stdio_cb = callback
        if self._err_cb is None:
            self._err_cb = callback

    def io_SetErrCallBack(self, callback: Optional[PrintCallback]) -> None:
        """Where warnings and errors go (default: stderr)."""
        self._err_cb = callback

    def io_get_current_callback(self) -> Optional[PrintCallback]:
        return self._stdio_cb

    def io_get_current_callbackerr(self) -> Optional[PrintCallback]:
        return self._err_cb

    def io_callback(self, fmt: str, *args) -> None:
        """Progress text: goes to the stdio callback, nowhere when there is none."""
        if self._stdio_cb is not None:
            self._indent = 0
            self._stdio_cb(c_format(fmt, *args).replace('\r', ''))

    def io_callbackerr(self, fmt: str, *args) -> None:
        """Warning/error text: goes to the error callback, or stderr."""
        text = c_format(fmt, *args).replace('\r', '')
        if self._err_cb is not None:
            self._err_cb(text)
        else:
            sys.stderr.write(text)

    def io_set_msg_indent(self, direction: int, fmt: Optional[str] = None, *args) -> None:
        if fmt is not None and direction:
            self.io_callback(fmt, *args)
        self._indent = 0

    def io_clr_msg_indent(self) -> None:
        self._indent = 0

    def io_throw(self, code: int, fmt: str, *args) -> None:
        """Report ``text`` as an error and, for a non-zero ``code``, raise :class:`BisError`."""
        text = c_format(fmt, *args)
        self.io_callbackerr('%s', text)
        if code:
            raise BisError(code, text)

    def io_msg_warning_only(self, fmt: str, *args) -> int:
        self.io_callbackerr('\nwarning only%s:%s\n', self.io_GetOpenedFileName(0), c_format(fmt, *args))
        return 0

    def io_show_warning_or_error(self, flag: int, fmt: str, *args) -> None:
        """Report a categorised warning, if that category is enabled.

        ``flag`` is a ``WarnFlags`` bit.  Nothing happens unless the owning
        BisDLL has it set as a warning or as an error; set as an error it also
        raises ``BisError(11)``.
        """
        if self._dll is None:
            from .bisdll import warn_and_error_class
            flags = warn_and_error_class()
            flags.set_hard_defaults()
        else:
            flags = self._dll.dll_get_warnings_and_errors()
        if flags.get_warnings_errors_or_both(3) & flag:
            self.io_callbackerr('\n***warning***%s:%s\n', self.io_GetOpenedFileName(0), c_format(fmt, *args))
            if flags.get_warnings_errors_or_both(2) & flag:
                self.io_throw(GenericErrors.ERRORS_DETECTED, 'this warning is set as an error\n')

    def io_test_val(self, value, name: Optional[str]) -> None:
        """Validate a value just read; raises ``BisError(1)`` naming ``name`` when it is bad.

        Floats must be finite and not denormal, ints must be 0 or 1 (a bool),
        vectors and other float sequences are checked component by component.
        Nothing is checked when ``name`` is ``None``.
        """
        if name is None:
            return
        if isinstance(value, bool):
            return
        if isinstance(value, float):
            if BisFunion().IsFaulty(value):
                self.io_callbackerr('%s is not a float\r\n', name)
                raise BisError(GenericErrors.GENERIC, '%s is not a float' % name)
        elif isinstance(value, int):
            if value & 0xFFFFFFFF > 1:
                self.io_callbackerr('%s is not a bool A\r\n', name)
                raise BisError(GenericErrors.GENERIC, '%s is not a bool A' % name)
        else:
            for component in value:
                self.io_test_val(float(component), name)

    def io_Banner(self, target: Optional[GenString], title: str, file_date: int = -1) -> str:
        """The comment block put at the top of generated text files (also returned)."""
        bar = '/' * 68
        version = self._dll.dll_GetVersionStr() if self._dll is not None else '10.21'
        text = bar + '\r\n'
        text += '//%s\r\n' % title
        text += "//Produced from %s's Dos Tools Dll version %s\r\n" % (brand.BANNER_NAME, version)
        text += '//%s\r\n' % brand.URL
        if file_date != -1:
            stamp = '%a %b %d %H:%M:%S %Y'
            text += "//'now' is %s : 'file' last modified on " % self.io_time_to_str(-1, stamp)
            text += '%s\r\n' % self.io_time_to_str(file_date, stamp)
        text += bar + '\r\n\r\n'
        if target is not None:
            target.str_dup(text, False)
        return text

    def io_time_to_str(self, when: int = -1, fmt: str = '%a %b %d %H:%M:%S %Y') -> str:
        """``strftime`` of a unix time in local time (-1: now), at most 24 characters."""
        if when == -1:
            when = int(time.time())
        try:
            text = time.strftime(fmt, time.localtime(when))
        except (ValueError, OSError, OverflowError):
            text = ''
        if not text or len(text) > 24:
            return 'now date error'
        return text

    # ------------------------------------------------------------------ opening and closing
    def io_set_opened_filename(self, name: StrPath, ext: Optional[str] = None) -> str:
        self._filename.SetString(_fspath(name))
        return self._filename.fs_AddExt(ext)

    def io_GetOpenedFileName(self, part: int = 0) -> str:
        """Name of the opened file; ``part`` is an ``ExtractPart`` to get just a piece of it."""
        if part:
            return self._filename.fs_Extract(part)
        return str(self._filename)

    def io_GetOpenedFiledate(self) -> int:
        return self._file_date

    def io_GetFileDate(self, name: StrPath) -> int:
        return self._scratch.fs_GetFileDate(_fspath(name))

    def io_ReadActive(self) -> int:
        return int(self._data is not None)

    def io_WriteActive(self) -> int:
        return int(self._out is not None)

    def io_CloseInput(self) -> None:
        self._filename.fs_Clear()
        self._data = None
        self._external = False
        self._pos = 0

    def io_CloseOutput(self) -> None:
        if self._out is not None:
            try:
                self._out.close()
            finally:
                self._out = None

    def io_Close(self) -> None:
        self.io_CloseInput()
        self.io_CloseOutput()

    def io_read_file(self, name: StrPath) -> Optional[bytes]:
        """Read a whole file (see :func:`_normalise_loaded` for what happens to text).

        Returns ``None`` when it cannot be read.
        """
        self._scratch.SetString(_fspath(name))
        handle = self._scratch.fs_open_file()
        if handle is None:
            return None
        try:
            with handle:
                raw = handle.read()
        except OSError:
            self.io_callbackerr('\nCannot read entire file\n')
            return None
        return _normalise_loaded(raw)

    def io_LoadFile1(self, name: StrPath, ext: Optional[str] = None, unused: int = 0, entry=None) -> int:
        """Load ``name`` (plus ``ext`` unless it already has it) as the input.  1 on success.

        With ``entry`` (a ``pbo_entry``) the data comes from that entry instead
        of the disk: ``entry.pbe_GetData()`` must return its bytes.
        """
        name = _fspath(name)
        if not name:
            return 0
        self.io_Close()
        self._filename.SetString(name)
        full = self._filename.fs_AddExt(ext)
        if entry is not None:
            data = entry.pbe_GetData()
            if not data:
                raise BisError('pbo has no data and/or len for this entry\n')
            self._data = bytes(data)
            self._size = len(self._data)
            self._external = True
            stamp = getattr(entry, 'timestamp', 0)
            self._file_date = int(stamp() if callable(stamp) else stamp or 0)
            return 1
        self._external = False
        data = self.io_read_file(full)
        self._filename.SetString(full)
        if data is None:
            return 0
        self._data = data
        self._size = len(data)
        self._pos = 0
        self._file_date = max(0, self._scratch.fs_GetFileDate(full))
        return 1

    def io_LoadBuffer(self, data: Union[bytes, bytearray, memoryview], name: StrPath = '',
                      file_date: int = 0) -> int:
        """Use ``data`` as the input (the in-memory twin of ``io_LoadFile1``)."""
        self.io_CloseInput()
        self._filename.SetString(_fspath(name) or '')
        self._data = bytes(data)
        self._size = len(self._data)
        self._pos = 0
        self._file_date = file_date
        return 1

    def io_CreateFile(self, name: StrPath, ext: Optional[str] = None) -> int:
        """Create the output file (read/write).  0 when there is one already or it cannot be made."""
        name = _fspath(name)
        if not name or self._out is not None:
            return 0
        self._filename.SetString(name)
        full = self._filename.fs_AddExt(ext)
        try:
            self._out = open(_os_path(full), 'w+b')
        except OSError as exc:
            self.io_callbackerr("%s: '%s'\r\n", name, exc.strerror or str(exc))
            return 0
        return 1

    def io_CreateBuffer(self, name: StrPath = '') -> int:
        """Send output to memory; fetch it with :meth:`io_GetOutData`."""
        if self._out is not None:
            return 0
        self._filename.SetString(_fspath(name) or '')
        self._out = _io.BytesIO()
        return 1

    def io_GetOutData(self) -> bytes:
        """Everything written to the output so far.  The write position is kept."""
        if self._out is None:
            raise BisError(GenericErrors.CANNOT_WRITE)
        if isinstance(self._out, _io.BytesIO):
            return self._out.getvalue()
        here = self._out.tell()
        self._out.seek(0)
        data = self._out.read()
        self._out.seek(here)
        return data

    def io_GetOutSize(self) -> int:
        """Size of the output file.  Rewinds the output to its start."""
        return self._scratch.fs_GetFileSize(self._out) if self._out is not None else 0

    def io_ReadBackWriteFile(self) -> Optional[bytes]:
        """The output file's contents, treated like a loaded file; leaves the position at the end."""
        if self._out is None:
            return None
        try:
            self._out.seek(0)
            raw = self._out.read()
            self._out.seek(0, os.SEEK_END)
        except (OSError, ValueError):
            self.io_callbackerr('\nCannot read entire file\n')
            return None
        return _normalise_loaded(raw)

    def io_write_file(self, name: StrPath, data: Union[bytes, bytearray, str, None],
                      size_or_bom: Optional[int] = None) -> int:
        """Write a whole file.  1 on success.

        ``bytes``: the first ``size_or_bom`` bytes (all of them by default).
        ``str``: a text file, ``size_or_bom`` 1 or 2 asking for a UTF-8 BOM
        when the text is not plain ASCII.
        """
        if data is None:
            return 0
        name = _fspath(name)
        if isinstance(data, str):
            return self._scratch.fs_write_file(data, size_or_bom or 0, name)
        data = bytes(data)
        if size_or_bom is not None:
            data = data[:size_or_bom]
        handle = self._scratch.fs_create_file(0, name)
        if handle is None:
            return 0
        try:
            with handle:
                return int(handle.write(data) == len(data))
        except OSError:
            return 0

    def io_FileIsRaPified(self, name_or_entry) -> int:
        """1 for a rapified (binarised) config, 0 for anything else, -1 when it cannot be read."""
        if hasattr(name_or_entry, 'pbe_GetData'):
            return int(bytes(name_or_entry.pbe_GetData()[:4])[1:4] == b'raP')
        handle = self._scratch.fs_open_file(_fspath(name_or_entry))
        if handle is None:
            return -1
        with handle:
            head = handle.read(4)
        if len(head) != 4:
            return -1
        return int(head[1:4] == b'raP')

    def io_FileCompare(self, other: 'BisFileIO', compare_data: int = 1) -> int:
        """Compare this input with another's.  1 when identical; differences are reported."""
        mine, theirs = self._data or b'', other._data or b''
        size, other_size = len(mine), len(theirs)
        if size != other_size:
            self.io_callbackerr('\r\nFile sizes not same. Original is %s by %d bytes\r\n\r\n',
                                'larger' if size > other_size else 'smaller', abs(size - other_size))
            for i in range(min(size, other_size)):
                if mine[i] != theirs[i]:
                    out = sys.stdout
                    out.write('Orig size  %04X\n' % size)
                    out.write('New  size  %04X\n' % other_size)
                    out.write('Mismatch@  %04X\n' % i)
                    out.write('\n')
                    out.write(''.join('%02X ' % b for b in mine[i:i + 16]) + '\n')
                    out.write(''.join('%02X ' % b for b in theirs[i:i + 16]) + '\n')
                    break
            return 0
        if compare_data and mine != theirs:
            self.io_callbackerr('\r\nFile data not same\r\n')
            other.io_Rewind(0)
            self.io_Rewind(0)
            for i in range(size):
                if mine[i] != theirs[i]:
                    count = min(16, size - i)
                    self.io_callbackerr('offset %d (0x%X)\r\n', i, i)
                    self.io_callbackerr('%s', ''.join('%02X ' % b for b in mine[i:i + count]))
                    self.io_callbackerr('\r\n')
                    self.io_callbackerr('%s', ''.join('%02X ' % b for b in theirs[i:i + count]))
                    self.io_callbackerr('\r\n')
                    break
            return 0
        return 1

    # ------------------------------------------------------------------ the input cursor
    def _eof_error(self) -> BisError:
        return BisError(GenericErrors.PREMATURE_EOF)

    def io_GetRawData(self) -> Optional[bytes]:
        """The whole input buffer."""
        return self._data

    def io_GetFileSize(self) -> int:
        return self._size

    def io_GetCurrentOffset(self, output: int = 0) -> int:
        """Input cursor, or with ``output`` the position in the output file."""
        if not output:
            return self._pos
        if self._out is None:
            raise self._eof_error()
        return self._out.tell()

    def io_RemainingBytes(self) -> int:
        if self._pos > self._size:
            raise self._eof_error()
        return self._size - self._pos

    def io_eof(self) -> int:
        if self._pos > self._size:
            raise self._eof_error()
        return int(self._pos == self._size)

    def io_MoveTo(self, offset: int, output: int = 0) -> int:
        """Move the input cursor (or the output position).  Returns the previous position."""
        if output:
            if self._out is None:
                raise self._eof_error()
            previous = self._out.tell()
            try:
                self._out.seek(offset)
            except (OSError, ValueError):
                raise self._eof_error() from None
            return previous
        previous = self._pos
        self._pos = offset
        if offset > self._size or offset < 0:
            raise self._eof_error()
        return previous

    def io_Rewind(self, output: int = 0) -> int:
        return self.io_MoveTo(0, output)

    def io_AddOffset(self, count: int) -> None:
        self._pos += count
        if self._pos > self._size:
            raise self._eof_error()

    def io_GetAddress(self) -> memoryview:
        """The input from the cursor to its end (raises at the end of the input)."""
        if not self.io_RemainingBytes() or self._data is None:
            raise self._eof_error()
        return memoryview(self._data)[self._pos:]

    def io_GetAddressAndUpdate(self, size: int, count: int = 1) -> bytes:
        """The next ``size * count`` bytes, advancing past them."""
        total = size * count
        if not self.io_RemainingBytes() or self._data is None:
            raise self._eof_error()
        start = self._pos
        self._pos += total
        if self._pos > self._size:
            raise self._eof_error()
        return self._data[start:start + total]

    def io_SetAddress(self, offset: int) -> None:
        """Put the cursor at ``offset``."""
        if offset < 0:
            raise self._eof_error()
        self.io_MoveTo(offset, 0)

    def io_BytesUsed(self, start: int) -> int:
        """Bytes between offset ``start`` and the cursor."""
        self.io_eof()
        used = self._pos - start
        if used < 0 or self._size < used:
            raise self._eof_error()
        return used

    def io_peek(self) -> int:
        if self._data is None or self._pos >= self._size:
            raise self._eof_error()
        return self._data[self._pos]

    # ------------------------------------------------------------------ reading
    def _take(self, fmt: str):
        return struct.unpack(fmt, self.io_GetAddressAndUpdate(struct.calcsize(fmt)))[0]

    def io_ReadBlock(self, size, count: int = 1, _count: Optional[int] = None) -> bytes:
        """Read ``size * count`` bytes.

        Also accepts the argument order ``(buffer, size, count)`` with a
        ``bytearray`` to fill.
        """
        if isinstance(size, (bytearray, memoryview)):
            total = count * (1 if _count is None else _count)
            data = self.io_GetAddressAndUpdate(total) if total else b''
            size[:total] = data
            return data
        total = size * count
        return self.io_GetAddressAndUpdate(total) if total else b''

    def io_ReadOutBlock(self, size: int, count: int = 1) -> bytes:
        """Read back from the output file at its current position."""
        total = size * count
        data = self._out.read(total) if self._out is not None else b''
        if len(data) != total:
            raise BisError(GenericErrors.GENERIC)
        return data

    def io_ReadByte(self) -> int:
        if not self.io_RemainingBytes() or self._data is None:
            raise self._eof_error()
        value = self._data[self._pos]
        self._pos += 1
        return value

    def io_ReadShort(self) -> int:
        return self._take('<h')

    def io_ReadUshort(self) -> int:
        return self._take('<H')

    def io_ReadTriByte(self) -> int:
        return int.from_bytes(self.io_GetAddressAndUpdate(3), 'little')

    def io_ReadLong(self) -> int:
        return self._take('<i')

    def io_ReadUlong(self) -> int:
        return self._take('<I')

    def io_ReadLongRev(self) -> int:
        """A big-endian 32 bit number."""
        return int.from_bytes(bytes(self.io_ReadByte() for _ in range(4)), 'big')

    def io_ReadLongLong(self) -> int:
        return self._take('<q')

    def io_ReadFloat(self) -> float:
        return self._take('<f')

    def io_ReadDouble(self) -> float:
        return self._take('<d')

    def io_ReadUlongPair(self) -> uLongPair:
        first = self.io_ReadUlong()
        return uLongPair(first, self.io_ReadUlong())

    def io_ReadAsciiz(self) -> str:
        """A NUL terminated string (decode errors survive a round trip, see ``to_text``)."""
        return to_text(self.io_ReadAsciizBytes())

    def io_ReadAsciizBytes(self) -> bytes:
        """The raw bytes of a NUL terminated string."""
        if not self.io_RemainingBytes() or self._data is None:
            raise self._eof_error()
        end = self._data.find(b'\0', self._pos)
        if end < 0:
            self._pos = self._size + 1
            raise self._eof_error()
        raw = self._data[self._pos:end]
        self._pos = end + 1
        return raw

    def io_ReadMime(self, unused=None) -> str:
        """A four character type tag such as ``OPRW`` or ``raP``."""
        self._mime = self.io_GetAddressAndUpdate(4).split(b'\0', 1)[0].decode('latin-1')
        return self._mime

    def io_ReadVectors(self, count: int = 1) -> list:
        raw = self.io_GetAddressAndUpdate(12 * count) if count else b''
        return [Vector3.unpack(raw, i * 12) for i in range(count)]

    def io_ReadQnion(self, count: int = 1) -> list:
        raw = self.io_GetAddressAndUpdate(16 * count) if count else b''
        return [Vector4.unpack(raw, i * 16) for i in range(count)]

    def io_ReadMatrix4(self) -> Matrix4:
        return Matrix4.unpack(self.io_GetAddressAndUpdate(48))

    def io_read(self, kind=int, name: Optional[str] = None):
        """Typed read.

        ``kind`` is ``int`` (32 bit), ``float``, ``bool``, ``uLongPair`` or one
        of ``'uchar' 'short' 'ushort' 'int' 'uint' 'float' 'double' 'int64'``.
        ``name`` is what an error message calls the value; only floats are
        actually validated.
        """
        kind = _kind_name(kind)
        if kind == 'ulongpair':
            return self.io_ReadUlongPair()
        if kind == 'bool':
            return bool(self.io_ReadByte())
        if kind == 'float':
            value = self.io_ReadFloat()
            self.io_test_val(value, name)
            return value
        try:
            return self._take(_KINDS[kind] if kind != 'uint64' else '<Q')
        except KeyError:
            raise TypeError('io_read: unknown kind %r' % kind) from None

    # ------------------------------------------------------------------ writing
    def _put(self, data: bytes) -> None:
        if self._out is None:
            raise BisError(GenericErrors.CANNOT_WRITE)
        try:
            if self._out.write(data) != len(data):
                raise BisError(GenericErrors.CANNOT_WRITE)
        except (OSError, ValueError):
            raise BisError(GenericErrors.CANNOT_WRITE) from None

    def io_WriteBlock(self, data, size: Optional[int] = None, count: int = 1) -> None:
        """Write ``size * count`` bytes of ``data`` (all of it when ``size`` is omitted)."""
        if self._out is None:
            raise BisError(GenericErrors.CANNOT_WRITE)
        if size is None:
            data = to_bytes(data) if isinstance(data, str) else bytes(data or b'')
            if data:
                self._put(data)
            return
        total = size * count
        if not total:
            return
        if data is None:
            raise BisError(GenericErrors.CANNOT_WRITE)
        data = to_bytes(data) if isinstance(data, str) else bytes(data)
        if len(data) < total:
            data = data.ljust(total, b'\0')
        self._put(data[:total])

    def io_WriteByte(self, value: int) -> int:
        self._put(bytes((int(value) & 0xFF,)))
        return value

    def io_WriteShort(self, value: int) -> int:
        self._put(struct.pack('<H', int(value) & 0xFFFF))
        return value

    def io_WriteUshort(self, value: int) -> int:
        return self.io_WriteShort(value)

    def io_WriteTriByte(self, value: int) -> None:
        self._put((int(value) & 0xFFFFFF).to_bytes(3, 'little'))

    def io_WriteLong(self, value: int) -> int:
        """Write the low 32 bits; returns them as an unsigned number."""
        value = int(value) & 0xFFFFFFFF
        self._put(struct.pack('<I', value))
        return value

    def io_WriteUlong(self, value: int) -> int:
        return self.io_WriteLong(value)

    def io_WriteLongRev(self, value: int) -> int:
        """Write a big-endian 32 bit number."""
        value = int(value) & 0xFFFFFFFF
        for byte in value.to_bytes(4, 'big'):
            self.io_WriteByte(byte)
        return value

    def io_WriteLongLong(self, value: int) -> int:
        self._put(struct.pack('<Q', int(value) & 0xFFFFFFFFFFFFFFFF))
        return value

    def io_WriteFloat(self, value: float) -> float:
        try:
            self._put(struct.pack('<f', value))
        except OverflowError:
            self._put(struct.pack('<f', math.copysign(math.inf, value)))
        return value

    def io_WriteDouble(self, value: float) -> float:
        self._put(struct.pack('<d', value))
        return value

    def io_WriteUlongPair(self, pair: uLongPair) -> uLongPair:
        pair = uLongPair(pair)
        self._put(struct.pack('<II', pair.first, pair.second))
        return pair

    def io_WriteAsciiz(self, text: Union[str, bytes, None], mode: int = 0) -> None:
        """Write a string: 0 NUL terminated, 1 bare, 2 bare with a 32 bit length in front."""
        raw = to_bytes(text)
        if mode == 2:
            self.io_WriteLong(len(raw))
        if mode in (1, 2):
            if raw:
                self.io_WriteBlock(raw, len(raw), 1)
            return
        self.io_WriteBlock(raw + b'\0', len(raw) + 1, 1)

    def io_WriteMime(self, tag: Union[str, bytes]) -> None:
        """Write a four character type tag."""
        raw = tag.encode('latin-1') if isinstance(tag, str) else bytes(tag)
        self.io_WriteBlock(raw.ljust(4, b'\0'), 4, 1)

    def io_WriteMimeAndVersion(self, tag: Union[str, bytes], version: int) -> None:
        self.io_WriteMime(tag)
        self.io_WriteLong(version)

    def io_WriteVectors(self, vectors, count: Optional[int] = None) -> None:
        """Write one :class:`Vector3` or the first ``count`` of a sequence of them."""
        if isinstance(vectors, Vector3):
            vectors = [vectors]
        if count is not None:
            vectors = list(vectors)[:count]
        if self._out is None:
            raise BisError(GenericErrors.CANNOT_WRITE)
        data = b''.join(Vector3(v).pack() for v in vectors)
        if data:
            self._put(data)

    def io_WriteQnion(self, vectors, count: Optional[int] = None) -> None:
        """Write one :class:`Vector4` or the first ``count`` of a sequence of them."""
        if isinstance(vectors, Vector4):
            vectors = [vectors]
        if count is not None:
            vectors = list(vectors)[:count]
        if self._out is None:
            raise BisError(GenericErrors.CANNOT_WRITE)
        data = b''.join(Vector4(v).pack() for v in vectors)
        if data:
            self._put(data)

    def io_WriteMatrix4(self, matrix: Matrix4) -> None:
        self.io_WriteBlock(matrix.pack(), 48, 1)

    def io_write(self, value, kind=None):
        """Typed write.  Returns ``value``.

        Without ``kind``: ``bool`` is a byte, ``int`` 32 bits, ``float`` single
        precision, ``uLongPair`` two 32 bit numbers.  ``kind`` as for
        :meth:`io_read`; note that ``'uint64'`` stores 4 bytes.
        """
        if kind is None:
            kind = type(value)
        kind = _kind_name(kind)
        if kind == 'ulongpair':
            return self.io_WriteUlongPair(value)
        if kind in ('float', 'double'):
            if kind == 'float':
                return self.io_WriteFloat(value)
            return self.io_WriteDouble(value)
        try:
            fmt = _KINDS[kind]
        except KeyError:
            raise TypeError('io_write: unknown kind %r' % kind) from None
        bits = struct.calcsize(fmt) * 8
        self._put((int(value) & ((1 << bits) - 1)).to_bytes(bits // 8, 'little'))
        return value

    def io_rw(self, read: bool, data, size: Optional[int] = None):
        """Read ``size`` bytes (returned) or write ``data``."""
        if read:
            if size is None:
                size, data = data, None
            return self.io_ReadBlock(size, 1)
        self.io_WriteBlock(data, size, 1)
        return data

    def io_rw_block(self, read: bool, data, size: int, count: int = 1):
        """Read ``size * count`` bytes (returned) or write that much of ``data``."""
        if read:
            return self.io_ReadBlock(size, count)
        self.io_WriteBlock(data, size, count)
        return data

    # ------------------------------------------------------------------ files, folders, processes
    def io_mkdir(self, name: StrPath) -> int:
        name = _fspath(name)
        if self._scratch.fs_mkdir(name):
            return 1
        self.io_callbackerr('mkdir:%s\ncannot make folder(s) %s\n', name, os.strerror(self._scratch._errno or 13))
        return 0

    def io_rmdir(self, name: StrPath) -> int:
        name = _fspath(name)
        if self._scratch.fs_rmdir(name):
            return 1
        self.io_callbackerr('\ncannot remove %s\n', name)
        return 0

    def io_copy_make_folders(self, source: StrPath, destination: StrPath) -> int:
        """Replace folder ``destination`` with a copy of folder ``source``.  1 on success."""
        source, destination = _fspath(source), _fspath(destination)
        if not self.io_rmdir(destination) or not self.io_mkdir(destination):
            return 0
        try:
            shutil.copytree(_os_path(source), _os_path(destination), dirs_exist_ok=True)
            return 1
        except (OSError, shutil.Error):
            return 0

    def io_missing_texture_file(self, name: StrPath) -> int:
        """1 when a texture is missing.

        The name is taken as rooted on the current drive (a leading ``\\`` is
        added).  A ``.paa`` / ``.pac`` may be stood in for by a ``.tga`` or
        ``.png`` source and the other way round.
        """
        fs = FileStringA(_fspath(name))
        fs.fs_prepend_slash()
        if fs.fs_Exists(1):
            return 0
        kind = fs.fs_FileIs()
        if kind == FileKind.PAA:
            fs.fs_ReplaceExt('tga')
            if fs.fs_Exists(1):
                return 0
            fs.fs_ReplaceExt('png')
        elif kind == FileKind.TGA_PNG:
            fs.fs_ReplaceExt('paa')
        else:
            return 1
        return int(not fs.fs_Exists(1))

    def io_system_quotes(self, command: str) -> int:
        """Run a shell command (wrapped in quotes for cmd.exe).  Returns its exit code."""
        command = str(command)
        if os.name == 'nt':
            return os.system('"%s"' % command)
        status = os.system(command)
        return os.waitstatus_to_exitcode(status) if hasattr(os, 'waitstatus_to_exitcode') else status >> 8

    def io_system(self, *args) -> int:
        """Run a shell command built printf-style.

        ``io_system(fmt, *args)``, or ``io_system(mode, logfile, fmt, *args)``
        to append output to ``logfile``: mode 1 stdout, 2 stderr, 3 both.
        """
        if args and isinstance(args[0], int) and not isinstance(args[0], bool):
            mode, logfile, fmt = args[0], _fspath(args[1]), args[2]
            command = c_format(fmt, *args[3:])
            if logfile:
                if mode == 1:
                    command += ' 1>> "%s"' % logfile
                elif mode == 2:
                    command += ' 2>> "%s"' % logfile
                elif mode == 3:
                    command += ' 1>> "%s" 2>&1' % logfile
            return self.io_system_quotes(command)
        return self.io_system_quotes(c_format(args[0], *args[1:]))


# --------------------------------------------------------------------------- unions

class BisFunion:
    """A 32 bit value seen as a float or as an integer."""

    def __init__(self, value: Union[int, float] = 0):
        self._bits = 0
        self.Set(value)

    def Set(self, value: Union[int, float]) -> Union[int, float]:
        """Store a float (returns its bit pattern) or a bit pattern (returns the float)."""
        if isinstance(value, float):
            try:
                self._bits = struct.unpack('<I', struct.pack('<f', value))[0]
            except OverflowError:
                self._bits = 0x7F800000 if value > 0 else 0xFF800000
            return self.GetInt()
        self._bits = int(value) & 0xFFFFFFFF
        return self.GetFloat()

    def GetFloat(self) -> float:
        return struct.unpack('<f', struct.pack('<I', self._bits))[0]

    def GetInt(self) -> int:
        """The bit pattern as a signed 32 bit integer."""
        return self._bits - 0x100000000 if self._bits & 0x80000000 else self._bits

    def IsFaulty(self, value: Optional[float] = None) -> int:
        """0 for a usable float, -1 denormal, 1 NaN, 2 infinite."""
        if value is not None:
            self.Set(float(value))
        if self._bits & 0x7FFFFFFF and not self._bits & 0x7F000000:
            return -1
        number = self.GetFloat()
        if number != number:
            return 1
        return 2 if math.isinf(number) else 0

    def Read(self, io: BisFileIO) -> int:
        self._bits = io.io_ReadLong() & 0xFFFFFFFF
        return self._bits

    def Write(self, io: BisFileIO) -> int:
        return io.io_WriteLong(self._bits)


class BisDunion:
    """A 64 bit value seen as a double or as an integer."""

    def __init__(self, value: Union[int, float] = 0):
        self._bits = 0
        self.Set(value)

    def Set(self, value: Union[int, float]) -> Union[int, float]:
        """Store a double (returns its bit pattern) or a bit pattern (returns the double)."""
        if isinstance(value, float):
            self._bits = struct.unpack('<Q', struct.pack('<d', value))[0]
            return self.GetInt()
        self._bits = int(value) & 0xFFFFFFFFFFFFFFFF
        return self.GetDouble()

    def GetDouble(self) -> float:
        return struct.unpack('<d', struct.pack('<Q', self._bits))[0]

    def GetInt(self) -> int:
        """The bit pattern as a signed 64 bit integer."""
        return self._bits - (1 << 64) if self._bits >> 63 else self._bits

    def IsFaulty(self) -> int:
        """0 for a usable double, 1 NaN, 2 infinite."""
        number = self.GetDouble()
        if number != number:
            return 1
        return 2 if math.isinf(number) else 0

    def Read(self, io: BisFileIO) -> int:
        self._bits = io.io_ReadLongLong() & 0xFFFFFFFFFFFFFFFF
        return self._bits

    def Write(self, io: BisFileIO) -> int:
        return io.io_WriteLongLong(self._bits)


# --------------------------------------------------------------------------- DosTimer

class DosTimer:
    """A stopwatch with one second resolution that reports on stderr."""

    def __init__(self):
        self._time = 0
        self.SnapTime()

    def SnapTime(self) -> int:
        self._time = int(time.time())
        return self._time

    def DiffTime(self) -> int:
        """Seconds since the last snap; snaps again."""
        now = int(time.time())
        elapsed = now - self._time
        self._time = now
        return elapsed

    def PrintTimeStartDate(self) -> None:
        sys.stderr.write('start time:%s\n' % time.asctime(time.localtime(self._time)) + '\n')

    def PrintTimeDiff(self) -> None:
        sys.stderr.write('Elapsed: %d secs\n' % self.DiffTime())

    def PrintTimeEndDate(self) -> None:
        sys.stderr.write('end time: %s\n' % time.asctime(time.localtime(self._time)) + '\n')
