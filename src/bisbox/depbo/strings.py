"""String, path and file-name helpers shared by every engine.

The string classes.  Methods take ``str`` (or ``os.PathLike``) and return
``str``.

Notes:

* A method that finds a position *inside* a string (``fs_GetLastSlash``,
  ``str_FindFirst`` ...) returns the tail of the string from that position, or
  ``None`` when there is no such position.
* Paths: both slashes are separators, ``\\`` is what gets inserted.  Only when
  the operating system is actually touched is the path converted to the local
  convention.
* Failures raise :class:`BisError`: ``BisError("text")`` has ``code == 5``
  ("Internally generated throw"), ``BisError(code)`` carries an error number.
"""

from __future__ import annotations

import enum
import os
import re
import shutil
import struct
import sys
import tempfile
from typing import Iterable, Optional, Union

__all__ = ['GenString', 'CString8', 'CStringU', 'FileStringA', 'FileStringW', 'FileTreeW', 'FileTreeEx',
           'ArgSource', 'ArgSourceW', 'RenamePackageA', 'RenamePackageW',
           'BisError', 'GenericErrors', 'generic_error_string', 'FileKind', 'ExtractPart', 'DriveType',
           'ArgType', 'NumType', 'c_format', 'to_text', 'to_bytes']

StrPath = Union[str, 'os.PathLike[str]']

_IS_WINDOWS = os.name == 'nt'


# --------------------------------------------------------------------------- errors

class GenericErrors(enum.IntEnum):
    """The generic error codes (what every ``ErrorString`` starts with)."""
    NO_ERROR = 0
    GENERIC = 1
    NO_MEMORY = 2
    BAD_FILE = 3
    DEBUG_TRAP = 4
    INTERNAL_THROW = 5
    CANNOT_WRITE = 6
    RESIDUAL_BYTES = 7
    UNKNOWN_EXCEPTION = 8
    USER_CANCELLED = 9
    WARNINGS_ARE_ERRORS = 10
    ERRORS_DETECTED = 11
    PREMATURE_EOF = 12


_GENERIC_ERROR_STRINGS = {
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


def generic_error_string(code: int) -> str:
    """Text of a generic error code, as the common part of every ``ErrorString``."""
    return _GENERIC_ERROR_STRINGS.get(int(code), 'dll Unknown Error')


class BisError(Exception):
    """An engine failure: an error number (``BisError(code)``) or a message (``BisError("text")``)."""

    def __init__(self, code: int = GenericErrors.INTERNAL_THROW, message: str = ''):
        if isinstance(code, str):          # BisError("text")
            code, message = GenericErrors.INTERNAL_THROW, code
        self.code = int(code)
        self.message = message or generic_error_string(self.code)
        super().__init__(self.message)


# --------------------------------------------------------------------------- text helpers

def to_text(data: Union[bytes, bytearray, memoryview, str, None]) -> str:
    """Decode a C string taken from a file.  Round-trips through :func:`to_bytes`."""
    if data is None:
        return ''
    if isinstance(data, str):
        return data
    return bytes(data).decode('utf-8', 'surrogateescape')


def to_bytes(text: Union[str, bytes, bytearray, None]) -> bytes:
    """Encode text for a file, the inverse of :func:`to_text`."""
    if text is None:
        return b''
    if isinstance(text, (bytes, bytearray, memoryview)):
        return bytes(text)
    return str(text).encode('utf-8', 'surrogateescape')


def _fspath(name) -> Optional[str]:
    if name is None:
        return None
    if isinstance(name, (FileStringW, GenString, CString8)):
        return str(name)
    return os.fspath(name)


def _os_path(name: str) -> str:
    """The name the operating system should be given for a backslash-style path."""
    if _IS_WINDOWS:
        return name
    return name.replace('\\', '/')


_FMT_RE = re.compile(
    r'%(?P<flags>[-+ #0]*)(?P<width>\*|\d+)?(?:\.(?P<prec>\*|\d+))?'
    r'(?P<len>hh|h|ll|l|L|z|j|t|I64|I32|w)?(?P<conv>[diouxXeEfFgGaAcsSpn%])')


def c_format(fmt: Optional[str], *args) -> str:
    """printf-style formatting with C conversion specifiers (``%s %d %u %04zX %I64d`` ...)."""
    if fmt is None:
        return ''
    if '%' not in fmt:
        return fmt
    it = iter(args)
    out = []
    pos = 0
    for m in _FMT_RE.finditer(fmt):
        out.append(fmt[pos:m.start()])
        pos = m.end()
        conv = m.group('conv')
        if conv == '%':
            out.append('%')
            continue
        flags = m.group('flags') or ''
        width = m.group('width') or ''
        prec = m.group('prec')
        if width == '*':
            width = str(int(next(it, 0)))
            if width.startswith('-'):
                flags += '-'
                width = width[1:]
        if prec == '*':
            prec = str(int(next(it, 0)))
        spec = '%' + flags + width + ('.' + prec if prec is not None else '')
        arg = next(it, None)
        length = m.group('len') or ''
        wide = length in ('ll', 'I64', 'z', 'j', 't')
        if conv in 'di':
            try:
                out.append((spec + 'd') % int(arg or 0))
            except (TypeError, ValueError):
                out.append(str(arg))
        elif conv in 'uxXo':
            try:
                value = int(arg or 0)
            except (TypeError, ValueError):
                out.append(str(arg))
                continue
            if value < 0:
                value &= 0xFFFFFFFFFFFFFFFF if (wide or value < -0x80000000) else 0xFFFFFFFF
            out.append((spec + ('d' if conv == 'u' else conv)) % value)
        elif conv in 'eEfFgGaA':
            if conv in 'aA':
                out.append(float(arg or 0.0).hex())
            else:
                out.append((spec + conv) % float(arg or 0.0))
        elif conv == 'c':
            if isinstance(arg, int):
                ch = chr(arg) if arg else ''
            else:
                ch = str(arg or '')[:1]
            out.append((spec + 's') % ch)
        elif conv in 'sS':
            if arg is None:
                text = '(null)'
            elif isinstance(arg, (bytes, bytearray)):
                text = to_text(arg)
            else:
                text = str(arg)
            out.append((spec + 's') % text)
        elif conv == 'p':
            out.append('%016X' % (int(arg or 0) & 0xFFFFFFFFFFFFFFFF))
        # %n: nothing
    out.append(fmt[pos:])
    return ''.join(out)


def _ieq(a: str, b: str) -> bool:
    return a.lower() == b.lower()


def _nieq(a: str, b: str, n: int) -> bool:
    """``_strnicmp(a, b, n) == 0``"""
    return a[:n].lower() == b[:n].lower()


_ATOF_RE = re.compile(r'\s*[+-]?(?:\d+\.?\d*(?:[eE][+-]?\d+)?|\.\d+(?:[eE][+-]?\d+)?)')


def _c_atof(text: Optional[str]) -> float:
    """C ``atof``: parse the longest numeric prefix, 0.0 when there is none."""
    m = _ATOF_RE.match(text or '')
    if not m:
        return 0.0
    try:
        return float(m.group(0))
    except ValueError:
        return 0.0


def _c_atoi(text: Optional[str], bits: int = 32) -> int:
    m = re.match(r'\s*([+-]?\d+)', text or '')
    if not m:
        return 0
    value = int(m.group(1))
    lo, hi = -(1 << (bits - 1)), (1 << (bits - 1)) - 1
    return max(lo, min(hi, value))


# --------------------------------------------------------------------------- enums

class NumType(enum.IntEnum):
    """Result of :meth:`GenString.str_ToNumber`."""
    OVERFLOW = -1
    NOT_A_NUMBER = 0
    FLOAT = 1
    INT = 3
    LONGLONG = 4


class ExtractPart(enum.IntEnum):
    """What :meth:`FileStringW.fs_Extract` returns."""
    DRIVE = 1                    # "C:\"
    DRIVE_AND_PATH = 3           # "C:\folder"
    FILENAME_ONLY = 4            # "name" (no path, no extension)
    DRIVE_PATH_FILE_NO_EXT = 7   # "C:\folder\name"
    EXT = 8                      # ".ext"
    FILE_OR_FOLDER = 12          # "name.ext" (last path component)
    SKIP_ROOT_SPEC = 14          # everything after "C:\" or the leading slash


class DriveType(enum.IntEnum):
    """Result of :meth:`FileStringW.fs_DriveType`."""
    BAD = -1          # "x:" not followed by a slash
    RELATIVE = 0      # "folder\file" (or empty)
    ROOTED = 1        # "\folder\file"
    DRIVE = 3         # "C:\folder\file"
    PARENT = 4        # "..\folder"
    DOUBLE_COLON = 5  # "x::y"


class FileKind(enum.IntEnum):
    """Result of :meth:`FileStringW.fs_FileIs`: what kind of file a name denotes."""
    UNKNOWN = 0
    CONFIG_CPP = 1
    CONFIG_BIN = 2
    MISSION_SQM = 3
    DESCRIPTION_EXT = 4
    RVMAT = 5
    FSM = 6
    BIFSM = 7
    BISURF = 9
    SQS_SQF = 10
    ARMASAVE = 11
    CFG = 12
    HPP = 13
    OGG = 14
    WSS = 15
    RTM = 16
    BIKB = 17
    CPP = 18
    H = 19
    PAA = 20             # .paa / .pac
    P3D = 21
    WRP = 22
    FXY = 23
    TGA_PNG = 24         # .tga / .png
    WAV = 25
    LIP = 26
    TEXT = 27            # .lst / .txt / .log
    XML_HTML = 28        # .xml / .htm / .html
    CSV = 29
    BIN = 30             # any other .bin
    TEXHEADERS_BIN = 31  # texHeaders.bin / texHeader.bin
    DBF = 32
    PRJ = 33
    SHP = 34
    SHX = 35
    PEW = 36
    OGV = 37
    JPG = 38
    IGNORE = 39
    TV4 = 40             # .tv4l / .tv4p / .tv4s
    PBO = 41             # .pbo / .ifa / .xbo
    C = 42               # enforce script
    XOB = 43
    JSON = 44
    PTC = 45
    EDDS = 46
    EMAT = 47
    ANM = 48
    SEANIM = 49
    TXA = 50
    BIKEY = 51
    BISIGN = 52
    BIPRIVATEKEY = 53
    PBOPREFIX = 54       # pboPrefix.txt / $PBOPREFIX$ / $PBOPREFIX$.txt
    THING_OBF = 55
    FPS = 56
    BATCH = 57           # .bat / .cmd
    LAYOUT = 58
    FNT = 59
    META = 60
    AST = 61
    AW = 62
    AGR = 63
    ASI = 64
    ASY = 65
    SEQ = 66
    MAP = 67
    NM = 68
    NTILE = 69
    NMN = 70
    ET = 71
    ENT = 72
    SMAP = 73
    TOPO = 74
    TERR = 75
    DDS = 76
    IMAGESET = 77
    STYLES = 78
    TTF = 79
    FSDF = 80


_KIND_BY_NAME = {
    'config.cpp': 1, 'config.bin': 2, 'texheaders.bin': 31, 'texheader.bin': 31, 'mission.sqm': 3,
    'description.ext': 4, 'pboprefix.txt': 54, '$pboprefix$': 54, '$pboprefix$.txt': 54, 'thing.obf': 55,
}

_KIND_BY_EXT = {
    '.bin': 30, '.rvmat': 5, '.fsm': 6, '.bifsm': 7, '.fxy': 23, '.p3d': 21, '.pac': 20, '.paa': 20,
    '.tga': 24, '.png': 24, '.bikey': 51, '.bisign': 52, '.biprivatekey': 53, '.fps': 56, '.wss': 15,
    '.ogg': 14, '.ogv': 37, '.rtm': 16, '.bikb': 17, '.bisurf': 9, '.sqs': 10, '.sqf': 10, '.cfg': 12,
    '.hpp': 13, '.h': 19, '.cpp': 18, '.wrp': 22, '.wav': 25, '.lip': 26, '.lst': 27, '.txt': 27,
    '.log': 27, '.xml': 28, '.htm': 28, '.html': 28, '.csv': 29, '.bat': 57, '.cmd': 57, '.dbf': 32,
    '.prj': 33, '.shp': 34, '.shx': 35, '.pew': 36, '.jpg': 38, '.ignore': 39, '.tv4l': 40, '.tv4p': 40,
    '.tv4s': 40, '.pbo': 41, '.ifa': 41, '.xbo': 41, '.c': 42, '.xob': 43, '.json': 44, '.ptc': 45,
    '.edds': 46, '.emat': 47, '.seanim': 49, '.anm': 48, '.txa': 50, '.armasave': 11, '.layout': 58,
    '.fnt': 59, '.meta': 60, '.ast': 61, '.aw': 62, '.agr': 63, '.asi': 64, '.asy': 65, '.seq': 66,
    '.map': 67, '.nm': 68, '.ntile': 69, '.nmn': 70, '.et': 71, '.ent': 72, '.smap': 73, '.topo': 74,
    '.terr': 75, '.dds': 76, '.imageset': 77, '.styles': 78, '.ttf': 79, '.fsdf': 80,
}


class ArgType(enum.IntEnum):
    """Result of :meth:`ArgSourceW.ags_type`."""
    NOT_FOUND = -1
    FILE_WITH_EXT = 0    # an existing file carrying one of the wanted extensions
    FOLDER = 1
    OTHER_FILE = 2       # an existing file of some other kind
    CSV_LIST = 3         # "a,b,c"
    PBO = 4              # .pbo / .ifa / .xbo (whether it exists or not)


# --------------------------------------------------------------------------- GenString

class GenString:
    """A general purpose C string with a few parsing helpers.

    ``Get()`` never returns ``None``: a cleared string reads as ``''``.
    """

    def __init__(self, value: Union[str, 'GenString', None] = None):
        self._s: Optional[str] = None
        self._rest: Optional[str] = None       # text not yet returned by str_GetNextLine
        self._line_count = 0
        self._line_continue = 0
        self._number: Union[int, float] = 0
        if value is not None:
            self._set(str(value))

    # -- plumbing
    def _set(self, value) -> str:
        if value is None or isinstance(value, str):
            self._s = value
        else:
            self._s = to_text(value)
        self._rest = None
        self._line_count = 0
        return self.Get()

    def __str__(self) -> str:
        return self.Get()

    def __repr__(self) -> str:
        return 'GenString(%r)' % self.Get()

    def __len__(self) -> int:
        return len(self.Get())

    def __bool__(self) -> bool:
        return bool(self.Get())

    def __eq__(self, other) -> bool:
        if isinstance(other, (GenString, str)):
            return self.Get() == str(other)
        return NotImplemented

    def __hash__(self) -> int:
        return hash(self.Get())

    def __iadd__(self, other) -> 'GenString':
        self.str_cat(str(other))
        return self

    def _str__GetName(self, name: Optional[str] = None) -> str:
        return self.Get() if name is None else str(name)

    # -- basic access
    def Clear(self) -> None:
        self._set(None)

    def str_Empty(self) -> None:
        self.Clear()

    def Get(self) -> str:
        return self._s if self._s is not None else ''

    def GetString(self) -> str:
        return self.Get()

    def str_Get(self) -> str:
        return self.Get()

    def str_IsEmpty(self) -> bool:
        return not self.Get()

    def str_len(self) -> int:
        """Length in bytes, as ``strlen`` would count it."""
        return len(to_bytes(self.Get()))

    def str_size(self) -> int:
        return self.str_len() + 1

    def str_PlaceHolder(self, value: Optional[str]) -> str:
        """Set the string to ``value`` (the same as assigning)."""
        self._set(value)
        return self.Get()

    def str_Release(self) -> None:
        """Nothing to do: there is no buffer to release."""

    def str_Alloc(self, size: int) -> str:
        self._set('')
        return self.Get()

    def str_MemDup(self, data: Union[bytes, str], size: Optional[int] = None) -> str:
        raw = to_bytes(data)
        if size is not None:
            raw = raw[:size]
        return self._set(to_text(raw.split(b'\0', 1)[0]))

    def str_dup(self, value: Optional[str], trim: bool = False) -> str:
        self._set(value)
        if trim:
            return self.str_trim()
        return self.Get()

    def Format(self, fmt: str, *args) -> str:
        return self._set(c_format(fmt, *args))

    def Compare(self, other: Union[str, 'GenString', None], case_sensitive: bool = False) -> bool:
        if isinstance(other, GenString):
            other, case_sensitive = other.Get(), False
        mine = self.Get()
        if not mine:
            return not other
        if not other:
            return False
        return mine == other if case_sensitive else _ieq(mine, other)

    def str_CompareNchars(self, prefix: str, case_sensitive: bool = False) -> bool:
        """Does this string start with ``prefix``?"""
        mine = self.Get()[:len(prefix)]
        return mine == prefix if case_sensitive else _ieq(mine, prefix)

    def str_cat(self, other: Union[str, 'GenString', None]) -> str:
        other = '' if other is None else str(other)
        if not other:
            return self.Get()
        return self.str_dup(self.Get() + other, False)

    def str_ncat(self, other: Optional[str], count: int) -> str:
        if not other:
            return self.Get()
        return self._set(self.Get() + other[:count])

    def str_cpy(self, dest, source: str) -> str:
        """Returns ``source``; ``dest`` is not used."""
        return source

    def str_last_char(self) -> str:
        return self.Get()[-1:]

    def str_FindFirst(self, ch: str) -> Optional[str]:
        text = self.Get()
        i = text.find(ch)
        return None if i < 0 else text[i:]

    def str_FindLast(self, ch: str) -> Optional[str]:
        text = self.Get()
        i = text.rfind(ch)
        return None if i < 0 else text[i:]

    def str_FindQuoteAndStrip(self, unused: bool = False) -> Optional[str]:
        """Reduce the string to what is between its first pair of double quotes."""
        text = self.Get()
        first = text.find('"')
        if first < 0:
            return None
        second = text.find('"', first + 1)
        if second < 0:
            self._s = text[first + 1:]
            raise BisError('missing quote')
        self._s = text[first + 1:second]
        return self.Get()

    def str_trim(self, text: Optional[str] = None) -> str:
        """Strip leading and trailing spaces (spaces only)."""
        if text is None:
            if self._s is not None:
                self._s = self._s.strip(' ')
            return self.Get()
        return text.strip(' ')

    def str_replace_char(self, old: str, new: str, text: Optional[str] = None, count: int = 0) -> str:
        """Replace characters in the first ``count`` characters (0: everywhere)."""
        own = text is None
        if own:
            text = self.Get()
        if count:
            text = text[:count].replace(old, new) + text[count:]
        else:
            text = text.replace(old, new)
        if own and self._s is not None:
            self._s = text
        return text

    def str_ToLower(self) -> str:
        if self._s is not None:
            self._s = ''.join(c.lower() if c.isascii() else c for c in self._s)
        return self.Get()

    # -- reading text line by line
    def ReadTextFile(self, name: Union[StrPath, 'FileStringW']) -> Optional[str]:
        fs = name if isinstance(name, FileStringW) else FileStringW(name)
        text = fs.fs_ReadTextFile()
        self.Clear()
        if text is None:
            return None
        return self.str_dup(text, False)

    def str_GetNextLine(self) -> Optional[str]:
        """Next line of the text (tabs turned to spaces, trimmed), ``None`` at the end.

        ``str_has_line_continue()`` afterwards tells whether the raw line ended in
        a backslash.
        """
        if self._rest is None:
            self._rest = self.Get()
        self._line_continue = 0
        rest = self._rest
        m = re.search(r'[\r\n]', rest)
        if m is None:
            if not rest:
                return None
            self._line_count += 1
            self._rest = ''
            return rest.replace('\t', ' ').strip(' ')
        line = rest[:m.start()].replace('\t', ' ')
        end = m.start()
        if rest[end] == '\r':
            while end + 1 < len(rest) and rest[end + 1] == '\r':
                end += 1
            if end + 1 < len(rest) and rest[end + 1] == '\n':
                end += 1
        self._line_count += 1
        if line:
            self._line_continue = int(line.endswith('\\'))
        self._rest = rest[end + 1:]
        return line.strip(' ')

    def str_has_line_continue(self) -> int:
        return self._line_continue

    def str_get_line_count(self) -> int:
        return self._line_count

    def str_set_line_count(self, count: int) -> None:
        self._line_count = count

    def str_get_unprocessed_lines(self) -> str:
        return self.Get() if self._rest is None else self._rest

    # -- character classes (bytes >= 0x80 count as letters)
    def char_IsAlpha(self, ch: str) -> bool:
        return bool(ch) and (ord(ch[0]) >= 0x80 or 'a' <= ch[0].lower() <= 'z')

    def char_IsDigit(self, ch: str) -> bool:
        return bool(ch) and '0' <= ch[0] <= '9'

    def char_IsAlphaOrDigit(self, ch: str) -> bool:
        return self.char_IsAlpha(ch) or self.char_IsDigit(ch)

    def char_IsAlphaOrUnderline(self, ch: str) -> bool:
        return self.char_IsAlpha(ch) or ch[:1] == '_'

    def char_IsAlphaUnderOrDigit(self, ch: str) -> bool:
        return self.char_IsAlphaOrUnderline(ch) or self.char_IsDigit(ch)

    def str_IsAlphaNumericOrUnderlineANY(self, text: Optional[str] = None) -> bool:
        return all(self.char_IsAlphaUnderOrDigit(c) for c in self._str__GetName(text))

    def str_IsAlphaNumericOrUnderline(self, text: Optional[str] = None) -> bool:
        """An identifier: letter or underscore first, then letters, digits, underscores."""
        text = self._str__GetName(text)
        if not self.char_IsAlphaOrUnderline(text[:1]):
            return False
        return self.str_IsAlphaNumericOrUnderlineANY(text[1:])

    def str_has_control_chars(self, text: Optional[str] = None) -> bool:
        return any(ord(c) < 0x20 for c in self._str__GetName(text))

    def str_HasUpperCase(self, text: Optional[str] = None) -> bool:
        return any('A' <= c <= 'Z' for c in self._str__GetName(text))

    def str_HasLowerCase(self, text: Optional[str] = None) -> bool:
        return any('a' <= c <= 'z' for c in self._str__GetName(text))

    def str_IsAllUpper(self, text: Optional[str] = None) -> bool:
        return all('A' <= c <= 'Z' for c in self._str__GetName(text))

    # -- numbers
    def str_IsInteger(self, text: Optional[str] = None) -> bool:
        """``[+][-]digits`` or ``[+][-]0xhex`` (lower-case ``0x`` only)."""
        text = self.Get() if text is None else text
        if not text:
            return False
        if text.startswith('+'):
            text = text[1:]
        if text.startswith('-'):
            text = text[1:]
        is_hex = text.startswith('0x')
        if is_hex:
            text = text[2:]
        for c in text:
            if '0' <= c <= '9':
                continue
            if is_hex and c.lower() in 'abcdef':
                continue
            return False
        return True

    def str_IsFloat(self, text: Optional[str] = None) -> bool:
        """Digits with a single ``.`` and/or a single lower-case ``e`` exponent."""
        text = self.Get() if text is None else text
        if text.startswith('+'):
            text = text[1:]
        if text.startswith('-'):
            text = text[1:]
        if not text:
            return False
        dot = exp = False
        i = 0
        while i < len(text):
            c = text[i]
            if not '0' <= c <= '9':
                if c == '.':
                    if dot:
                        return False
                    dot = True
                elif c == 'e' and not exp:
                    exp = True
                    if text[i + 1:i + 2] in ('+', '-'):
                        i += 1
                else:
                    return False
            i += 1
        return dot or exp

    def str_IsNumeric(self, text: Optional[str] = None) -> bool:
        return self.str_IsInteger(text) or self.str_IsFloat(text)

    def str_atoi(self, text: Optional[str] = None) -> int:
        """``atoi``, or ``strtoul(..., 16)`` for a ``0x`` prefix.  An unsigned 32 bit value."""
        text = self._str__GetName(text)
        if text.startswith('0x'):
            m = re.match(r'0x([0-9a-fA-F]*)', text)
            return min(int(m.group(1) or '0', 16), 0xFFFFFFFF)
        return _c_atoi(text) & 0xFFFFFFFF

    def str_atof(self, text: Optional[str] = None) -> float:
        return _c_atof(self.Get() if text is None else text)

    def str_ToNumber(self) -> int:
        """Classify and convert the string (see :class:`NumType`); fetch the value with ``str_Get*``."""
        text = self.Get()
        if self.str_IsFloat():
            self._number = _c_atof(text)       # out of range reads as +-inf
            return NumType.FLOAT
        if self.str_IsInteger():
            value = self.str_atoi()
            if value >= 0x80000000:
                value -= 0x100000000
            self._number = value
            if re.match(r'[+-]?\d+$', text):
                big = int(text)
                if not -0x80000000 <= big <= 0x7FFFFFFF:
                    if not -(1 << 63) <= big < (1 << 63):
                        self._number = max(-(1 << 63), min((1 << 63) - 1, big))
                        return NumType.OVERFLOW
                    self._number = big
                    return NumType.LONGLONG
            return NumType.INT
        return NumType.NOT_A_NUMBER

    def str_GetLongLong(self) -> int:
        return int(self._number)

    def str_GetInt(self) -> int:
        return int(self._number) & 0xFFFFFFFF

    def str_GetFloat(self) -> float:
        return float(self._number)

    def str_GetDouble(self) -> float:
        return float(self._number)

    def str_SetNumber(self, value: Union[int, float]) -> None:
        if isinstance(value, float):
            self.Format('%f', value)
        else:
            self.Format('%d', value)
        self._number = value

    def str_FloatToStr(self, value, no_decimal: int = 0, *, double: bool = False) -> str:
        """Shortest text that reads back as exactly the same float.

        ``value`` is a single precision float by default (``double=True`` for the
        ``double`` overload) or a ``Vector3`` (formatted as ``x,y,z``).
        ``no_decimal`` non-zero leaves whole numbers without the ``.0``.
        """
        if hasattr(value, 'x') and hasattr(value, 'y') and hasattr(value, 'z'):
            parts = [GenString().str_FloatToStr(c, no_decimal) for c in (value.x, value.y, value.z)]
            return self.Format('%s,%s,%s', *parts)
        value = float(value)
        if double:
            if value != value:
                raise BisError('NAN detected in dbl float value\n')
            if value in (float('inf'), float('-inf')):
                raise BisError('Infinity detected in dbl float value\n')
            for digits in range(1, 22):
                text = '%.*f' % (digits, value)
                if float(text) == value:
                    break
            else:
                raise BisError('exact dbl float match not found. ieee -> text\n')
            if '.' not in text:
                text += '.0'
            while text.endswith('0') and not text.endswith('.0'):
                text = text[:-1]
            return self._set(text)
        if value != value:
            raise BisError('NAN detected in floating point value\n')
        try:
            raw = struct.pack('<f', value)
        except OverflowError:
            raise BisError('Infinity detected in floating point number') from None
        bits = struct.unpack('<I', raw)[0]
        value = struct.unpack('<f', raw)[0]
        if value in (float('inf'), float('-inf')):
            raise BisError('Infinity detected in floating point number')
        if (bits & 0x7FFFFFFF) and not bits & 0x7F000000:
            text = '%g/*#DEN*/' % value
            sys.stderr.write('Warning only: Denormalized number %s\n' % text)
            return self._set(text)
        text = ''
        for digits in range(6, 23):
            if digits == 22:
                raise BisError('exact float match not found ieee to text')
            text = '%.*g' % (digits, value)
            try:
                if struct.unpack('<f', struct.pack('<f', float(text)))[0] == value:
                    break
            except OverflowError:
                pass
        if 'e' not in text:
            if '.' in text:
                while text.endswith('0') and not text.endswith('.0'):
                    text = text[:-1]
            elif not no_decimal:
                text += '.0'
        return self._set(text)

    # -- binary i/o
    def str_Read(self, io, size: int = 0) -> str:
        """Read from a BisFileIO: asciiz when ``size == 0``, else ``abs(size)`` bytes."""
        if size == 0:
            return self._set(io.io_ReadAsciiz())
        raw = io.io_GetAddressAndUpdate(abs(size))
        return self._set(to_text(bytes(raw).split(b'\0', 1)[0]))

    def str_WriteString(self, io, size: int = 0) -> None:
        """Write to a BisFileIO: asciiz when ``size == 0``, else exactly ``abs(size)`` bytes."""
        if size:
            n = abs(size)
            io.io_WriteBlock(to_bytes(self.Get())[:n].ljust(n, b'\0'), n, 1)
        else:
            io.io_WriteAsciiz(self.Get(), 0)

    def str_rw(self, read: bool, io, size: int = 0) -> str:
        if read:
            return self.str_Read(io, size)
        self.str_WriteString(io, size)
        return self.Get()

    def str_rw_sized_string(self, read: bool, io, asciiz: int = 0) -> Optional[str]:
        """A length-prefixed string: ``uint32 len`` then the text.

        With ``asciiz`` the length counts the terminating NUL, which is stored;
        without it the text is stored bare (and may not be empty when read).
        """
        if read:
            self.Clear()
            length = io.io_ReadLong() & 0xFFFFFFFF
            if asciiz:
                self.str_Read(io, 0)
                if self.str_len() + 1 != length:
                    raise BisError('str_rw_sized_string bad len')
            else:
                if not length:
                    raise BisError('str_rw_sized_string no len')
                self.str_Read(io, -length)
            return self.Get()
        length = self.str_len()
        if asciiz:
            io.io_WriteLong(length + 1)
            io.io_WriteAsciiz(self.Get(), 0)
        else:
            io.io_WriteLong(length)
            if length:
                self.str_WriteString(io, -length)
        return None


# --------------------------------------------------------------------------- CString8 / CStringU

class CString8:
    """A string holding UTF-8 text."""

    def __init__(self, value: Union[str, bytes, 'CString8', None] = None):
        self._s = ''
        if value is not None:
            self.SetString(value)

    def SetString(self, value) -> str:
        if value is None:
            self._s = ''
        elif isinstance(value, (bytes, bytearray)):
            self._s = to_text(value)
        else:
            self._s = str(value)
        return self._s

    def Format(self, fmt: str, *args) -> str:
        self._s = c_format(fmt, *args)
        return self._s

    def FormatV(self, fmt: str, args: Iterable = ()) -> str:
        return self.Format(fmt, *tuple(args))

    def c_str(self) -> str:
        return self._s

    def __str__(self) -> str:
        return self._s

    def __repr__(self) -> str:
        return '%s(%r)' % (type(self).__name__, self._s)

    def __len__(self) -> int:
        return len(self._s)

    def __bool__(self) -> bool:
        return bool(self._s)

    def __eq__(self, other) -> bool:
        if isinstance(other, (CString8, str)):
            return self._s == str(other)
        return NotImplemented

    def __hash__(self) -> int:
        return hash(self._s)

    def __iadd__(self, other):
        self._s += str(other)
        return self

    def __fspath__(self) -> str:
        return self._s


class CStringU(CString8):
    """Like :class:`CString8`, but ``SetString("C:")`` stores ``"C:\\"``."""

    def SetString(self, value) -> str:
        text = super().SetString(value)
        if len(text) == 2 and text[1] == ':':
            self._s = text + '\\'
        return self._s


# --------------------------------------------------------------------------- FileStringW

class _WildName:
    """A file name split at its last dot, the way the token matcher wants it."""

    __slots__ = ('stem', 'ext')

    def __init__(self, name: str):
        dot = name.rfind('.')
        if dot >= 0:
            self.stem, self.ext = name[:dot], name[dot:]
        else:
            self.stem, self.ext = name, ''

    def matches(self, pattern: str) -> bool:
        """The file-filter match.

        * ``*.ext`` / ``.ext``: the extension; ``.p*`` any extension starting ``.p``; ``*.*`` anything
        * ``ext`` (no dot): the bare name *or* the extension equals it
        * ``name.*``: the bare name; ``na*``: bare names starting ``na``
        * ``name.ext``: that extension and a bare name *starting with* ``name``
        """
        if not pattern:
            return False
        first = pattern[0]
        if first in '*.':
            pat = pattern[1:] if first == '*' else pattern
            if pat[1:2] == '*':
                return True
            star = pat.rfind('*')
            if star < 0:
                return _ieq(self.ext, pat)
            return _nieq(self.ext, pat, star)
        dot = pattern.rfind('.')
        if dot >= 0 and pattern[dot + 1:dot + 2] != '*':
            ext_pat = pattern[dot:]
            star = ext_pat.find('*')
            if star >= 0:
                if not _nieq(self.ext, ext_pat, star):
                    return False
            elif not _ieq(self.ext, ext_pat):
                return False
            star = pattern.find('*')
            n = star if star >= 0 and '.' in pattern[star:] else dot
            return _nieq(self.stem, pattern, n)
        if dot >= 0:
            pattern = pattern[:dot]            # "name.*"
        star = pattern.find('*')
        if star >= 0:
            if _nieq(self.stem, pattern, star):
                return True
        elif _ieq(self.stem, pattern):
            return True
        if not self.ext:
            return False
        return _ieq(self.ext[1:], pattern)


def _token_names(tokens) -> list:
    """Names from a BisToken (head of a list), a BisTokens, a NUL separated string or an iterable."""
    if tokens is None:
        return []
    if isinstance(tokens, str):
        return [t for t in tokens.split('\0') if t]
    if hasattr(tokens, 'next_sibling') and hasattr(tokens, 'name'):
        names = []
        node = tokens
        while node is not None:
            names.append(str(node.name))
            node = node.next_sibling()
        return names
    return [str(getattr(t, 'name', t)) for t in tokens]


class FileStringW:
    """A file name / path string with path arithmetic.

    Most methods take an optional ``name``: when omitted they work on (and, for
    the modifying ones, change) the string held by the object.
    """

    def __init__(self, value: Union[StrPath, 'FileStringW', None] = None):
        self._v = ''
        self._s = '' if value is None else _fspath(value)
        self._scratch = ''
        self._temp_created = False
        self._errno = 0

    @staticmethod
    def _fix(text: str) -> str:
        """A bare drive ``"C:"`` becomes ``"C:\\"`` (as in :meth:`CStringU.SetString`)."""
        if len(text) == 2 and text[1] == ':':
            return text + '\\'
        return text

    @property
    def _s(self) -> str:
        return self._v

    @_s.setter
    def _s(self, text: str) -> None:
        self._v = self._fix(text)

    # -- plumbing
    def __str__(self) -> str:
        return self._s

    def __repr__(self) -> str:
        return '%s(%r)' % (type(self).__name__, self._s)

    def __fspath__(self) -> str:
        return _os_path(self._s)

    def __len__(self) -> int:
        return len(self._s)

    def __bool__(self) -> bool:
        return bool(self._s)

    def __eq__(self, other) -> bool:
        if isinstance(other, (FileStringW, str)):
            return self._s == str(other)
        return NotImplemented

    def __hash__(self) -> int:
        return hash(self._s)

    def c_str(self) -> str:
        return self._s

    def SetString(self, value: Optional[StrPath]) -> str:
        self._s = '' if value is None else _fspath(value)
        return self._s

    def _fs_GetName(self, name: Optional[StrPath] = None) -> str:
        return self._s if name is None else _fspath(name)

    def fs_throw(self, fmt: str, *args) -> None:
        raise BisError(c_format(fmt, *args))

    def fail_with_errno(self, err: int) -> bool:
        self._errno = err
        return False

    def fs_Clear(self) -> None:
        self._s = ''

    # -- comparisons
    def fs_Compare(self, other: Optional[StrPath], case_sensitive: int = 0) -> int:
        other = _fspath(other)
        if not other:
            return 0
        return int(self._s == other if case_sensitive else _ieq(self._s, other))

    def Compare(self, other: Optional[StrPath], case_sensitive: int = 0) -> int:
        return self.fs_Compare(other, case_sensitive)

    def fs_CompareExt(self, ext: Optional[str], name: Optional[StrPath] = None) -> int:
        """Does the name carry extension ``ext`` (``"paa"``, ``".paa"`` or ``"*.paa"``)?"""
        mine = self.fs_Extract(ExtractPart.EXT, name)
        if not mine:
            return 0
        ext = ext or ''
        if ext.startswith('*'):
            if ext[1:2] != '.':
                self.fs_throw("\n%s\nfs_CompareExt bad 'with' specification'", ext)
            ext = ext[2:]
        elif ext.startswith('.'):
            ext = ext[1:]
        return int(_ieq(mine[1:], ext))

    def fs_CompareFilenameExtOnly(self, other: StrPath, case_sensitive: int = 0) -> int:
        """Same ``name.ext``, whatever the folders?"""
        a = self.fs_Extract(ExtractPart.FILE_OR_FOLDER)
        b = self.fs_Extract(ExtractPart.FILE_OR_FOLDER, _fspath(other) or '')
        return int(a == b if case_sensitive else _ieq(a, b))

    def fs_CompareFilenameOnly(self, other: StrPath, case_sensitive: int = 0) -> int:
        """Same ``name`` (no folder, no extension)?"""
        a = self.fs_Extract(ExtractPart.FILENAME_ONLY)
        b = self.fs_Extract(ExtractPart.FILENAME_ONLY, _fspath(other) or '')
        return int(a == b if case_sensitive else _ieq(a, b))

    def fs_CompareTokens(self, tokens, name: Optional[StrPath] = None) -> int:
        """Does the file name match any pattern of a filter list?

        ``tokens`` is a ``BisToken`` (head of the list), a ``BisTokens`` or an
        iterable of strings.  See :meth:`_WildName.matches` for the pattern rules.
        """
        target = _WildName(self.fs_Extract(ExtractPart.FILE_OR_FOLDER, name))
        return int(any(target.matches(t) for t in _token_names(tokens)))

    def fs_CompareList(self, patterns, name: Optional[StrPath] = None) -> int:
        """Like :meth:`fs_CompareTokens` for a plain list; an empty list matches everything."""
        names = _token_names(patterns)
        if not names:
            return 1
        target = _WildName(self.fs_Extract(ExtractPart.FILE_OR_FOLDER, name))
        return int(any(target.matches(t) for t in names))

    # -- slashes
    def fs_IsSlash(self, ch: str) -> int:
        return int(ch in ('/', '\\'))

    def fs_ReplaceChar(self, old: str, new: str) -> str:
        self._s = self._s.replace(old, new)
        return self._s

    def fs_ConvertToBackSlash(self) -> str:
        return self.fs_ReplaceChar('/', '\\')

    def fs_ConvertToForwardSlash(self) -> str:
        return self.fs_ReplaceChar('\\', '/')

    def fs_ConvertToSystemSlash(self) -> str:
        return self.fs_ConvertToBackSlash()

    @staticmethod
    def _last_slash(name: str) -> int:
        back = name.rfind('\\')
        if back < 0:
            return name.rfind('/')
        fwd = name.rfind('/', back)
        return fwd if fwd >= 0 else back

    def fs_GetLastSlash(self, name: Optional[StrPath] = None) -> Optional[str]:
        """The name from its last slash on, ``None`` when it has no slash."""
        name = self._fs_GetName(name)
        i = self._last_slash(name)
        return None if i < 0 else name[i:]

    def fs_GetTrailingSlash(self, name: Optional[StrPath] = None) -> Optional[str]:
        """The trailing slash when the name ends with one, else ``None``."""
        tail = self.fs_GetLastSlash(name)
        if tail is None or len(tail) != 1:
            return None
        return tail

    def fs_remove_leading_slash(self) -> str:
        if self._s[:1] in ('/', '\\'):
            self._s = self._s[1:]
        return self._s

    def fs_prepend_slash(self, name: Optional[StrPath] = None) -> str:
        name = self._fs_GetName(name)
        self._s = name if name[:1] in ('/', '\\') else '\\' + name
        return self._s

    def fs_RemoveTrailingSlash(self, name: Optional[StrPath] = None) -> str:
        """Strip one trailing slash (unless the object's own string is only a root spec)."""
        given = name is not None
        text = self._fs_GetName(name)
        if not self.fs_IsEmptyOrRootSpecOnly():
            if self.fs_GetTrailingSlash(text) is not None:
                text = text[:-1]
                if not given:
                    self._s = text
        return text

    # -- taking a path apart
    def fs_DriveType(self, name: Optional[StrPath] = None) -> int:
        """How the path is anchored; see :class:`DriveType`."""
        name = self._fs_GetName(name)
        if not name:
            return DriveType.RELATIVE
        colon = name.find(':')
        if colon < 0:
            if name.startswith('\\\\'):
                self.fs_throw("\nfs_DriveType: bad url or drive spec\n'%s'\n", name)
            if name[0] in ('/', '\\'):
                return DriveType.ROOTED
            if name.startswith('..'):
                return DriveType.PARENT
            return DriveType.RELATIVE
        after = name[colon + 1:colon + 2]
        if after == ':':
            return DriveType.DOUBLE_COLON
        return DriveType.DRIVE if after in ('/', '\\') else DriveType.BAD

    def fs_IsEmptyOrRootSpecOnly(self, name: Optional[StrPath] = None) -> bool:
        name = self._fs_GetName(name)
        kind = self.fs_DriveType(name)
        if kind == DriveType.ROOTED:
            return len(name) <= 1
        if kind == DriveType.DRIVE:
            return len(name) <= 3
        if kind == DriveType.DOUBLE_COLON:
            return True
        return not name

    def _root_len(self, name: str) -> int:
        kind = self.fs_DriveType(name)
        if kind == DriveType.RELATIVE:
            return 0
        if kind == DriveType.ROOTED:
            return 1
        if kind in (DriveType.DRIVE, DriveType.PARENT):
            return min(3, len(name))
        if kind == DriveType.DOUBLE_COLON:
            return min(name.rfind(':') + 3, len(name))
        sys.stdout.write('\n%d,offset\n' % (kind & 0xFFFFFFFF))
        self.fs_throw('\nfs_SkipRootSpec: impossible to root skip\n%s\n', name)
        return 0

    def fs_Extract(self, what: int, name: Optional[StrPath] = None) -> Optional[str]:
        """Return one part of a path; see :class:`ExtractPart`."""
        name = self._fs_GetName(name)
        if what in (ExtractPart.DRIVE, ExtractPart.DRIVE_AND_PATH, ExtractPart.FILENAME_ONLY,
                    ExtractPart.FILE_OR_FOLDER):
            return self._fix(self._extract(what, name))
        if what == ExtractPart.DRIVE_PATH_FILE_NO_EXT:
            name = self._fix(name)
        return self._extract(what, name)

    def _extract(self, what: int, name: str) -> Optional[str]:
        if what == ExtractPart.DRIVE:
            if self.fs_DriveType(name) != DriveType.DRIVE:
                return ''
            return name[:3]
        if what == ExtractPart.DRIVE_AND_PATH:
            kind = self.fs_DriveType(name)
            if kind == DriveType.ROOTED:
                start = 1
            elif kind == DriveType.DRIVE:
                start = 3
            elif kind == DriveType.DOUBLE_COLON:
                start = name.find(':') + 3
            else:
                start = 0
            start = min(start, len(name))
            text = self._fix(name)
            if text[start:]:
                if not self.fs_IsEmptyOrRootSpecOnly(text) and text[-1] in '/\\':
                    text = text[:-1]
                cut = self._last_slash(text[start:])
                text = text[:start + cut] if cut >= 0 else text[:start]
            return text
        if what == ExtractPart.FILENAME_ONLY:
            if self.fs_GetTrailingSlash(name) is not None:
                return ''
            return type(self)(self.fs_Extract(ExtractPart.FILE_OR_FOLDER, name)).fs_RemoveExt()
        if what == ExtractPart.DRIVE_PATH_FILE_NO_EXT:
            root = self._root_len(name)
            slash = self._last_slash(name[root:])
            base = root + slash + 1 if slash >= 0 else root
            dot = name.rfind('.', base)
            return name[:dot] if dot >= 0 else name
        if what == ExtractPart.EXT:
            if self.fs_GetTrailingSlash(name) is not None:
                return ''
            last = self.fs_Extract(ExtractPart.FILE_OR_FOLDER, name)
            dot = last.rfind('.')
            return last[dot:] if dot >= 0 else ''
        if what == ExtractPart.FILE_OR_FOLDER:
            if self.fs_IsEmptyOrRootSpecOnly(name):
                return ''
            if self._fix(name) != name:
                return name                    # "C:" (the copy made of it reads "C:\")
            slash = self._last_slash(name)
            return name[slash + 1:] if slash >= 0 else name
        if what == ExtractPart.SKIP_ROOT_SPEC:
            return name[self._root_len(name):]
        sys.stderr.write('\nfs_Extract:bad extract parms\n')
        return None

    def fs_ExtractDrive(self, name: Optional[StrPath] = None) -> str:
        return self.fs_Extract(ExtractPart.DRIVE, name)

    def fs_ExtractDriveAndPath(self, name: Optional[StrPath] = None) -> str:
        return self.fs_Extract(ExtractPart.DRIVE_AND_PATH, name)

    def fs_ExtractDriveFileAndPathNoExt(self, name: Optional[StrPath] = None) -> str:
        return self.fs_Extract(ExtractPart.DRIVE_PATH_FILE_NO_EXT, name)

    def fs_ExtractExt(self, name: Optional[StrPath] = None) -> str:
        return self.fs_Extract(ExtractPart.EXT, name)

    def fs_ExtractFileOrFolder(self, name: Optional[StrPath] = None) -> str:
        return self.fs_Extract(ExtractPart.FILE_OR_FOLDER, name)

    def fs_ExtractFilenameOnly(self, name: Optional[StrPath] = None) -> str:
        return self.fs_Extract(ExtractPart.FILENAME_ONLY, name)

    def fs_SkipRootSpec(self, name: Optional[StrPath] = None) -> str:
        return self.fs_Extract(ExtractPart.SKIP_ROOT_SPEC, name)

    def fs_split(self, name: Optional[StrPath] = None, path: Optional['FileStringW'] = None,
                 filename: Optional['FileStringW'] = None, ext: Optional['FileStringW'] = None) -> tuple:
        """Split into ``(drive and path, file name, extension)``.

        The three optional FileString arguments, when given, are filled in as
        well; the tuple is returned either way.
        """
        parts = (self.fs_Extract(ExtractPart.DRIVE_AND_PATH, name),
                 self.fs_Extract(ExtractPart.FILENAME_ONLY, name),
                 self.fs_Extract(ExtractPart.EXT, name))
        for target, value in zip((path, filename, ext), parts):
            if target is not None:
                target.SetString(value)
        return parts

    def fs_FileIs(self, name: Optional[StrPath] = None) -> int:
        """Classify a file by its name; see :class:`FileKind`."""
        base = self.fs_Extract(ExtractPart.FILE_OR_FOLDER, name)
        kind = _KIND_BY_NAME.get(base.lower())
        if kind is not None:
            return FileKind(kind)
        ext = self.fs_Extract(ExtractPart.EXT, base)
        return FileKind(_KIND_BY_EXT.get(ext.lower(), 0)) if ext else FileKind.UNKNOWN

    def fs_fname_has_wildchars(self, name: Optional[StrPath] = None) -> Optional[str]:
        """The name from its first ``*`` or ``?`` on, ``None`` when it has neither."""
        name = self._fs_GetName(name)
        hits = [i for i in (name.find('*'), name.find('?')) if i >= 0]
        return name[min(hits):] if hits else None

    # -- putting a path together
    def fs_AddExt(self, ext: Optional[str]) -> str:
        """Append ``ext`` unless the name already ends with that extension."""
        if ext and not self.fs_CompareExt(ext):
            if not ext.startswith('.'):
                self._s += '.'
            self._s += ext
        return self._s

    def fs_RemoveExt(self) -> str:
        ext = self.fs_Extract(ExtractPart.EXT)
        if ext:
            self._s = self._s[:len(self._s) - len(ext)]
        return self._s

    def fs_ReplaceExt(self, ext: str) -> str:
        if self.fs_GetTrailingSlash() is None:
            self.fs_RemoveExt()
            if not ext.startswith('.'):
                self._s += '.'
            self._s += ext
        return self._s

    def fs_RemoveFileOrFolder(self) -> str:
        """Drop the last path component (and the slash before it)."""
        root = self._root_len(self._s)
        rest = self._s[root:]
        if rest:
            slash = self._last_slash(rest)
            self._s = self._s[:root + slash] if slash >= 0 else self._s[:root]
        return self._s

    def fs_ReplaceFileOrFolder(self, name: Optional[str]) -> str:
        if not self.fs_IsEmptyOrRootSpecOnly():
            self.fs_RemoveFileOrFolder()
            self.fs_format_folder_and_file(self._s, name or '')
        return self._s

    def fs_format_folder_and_file(self, folder: Optional[StrPath], file: Optional[StrPath]) -> str:
        """Join a folder and a (relative, or leading-slash) file into this string."""
        folder = _fspath(folder) or ''
        file = _fspath(file) or ''
        if not folder or not file:
            self._s = folder or file
            return self._s
        kind = self.fs_DriveType(file)
        if kind != DriveType.RELATIVE:
            if kind != DriveType.ROOTED:
                sys.stderr.write('\n%s: file cannot have a hard drive:\\ specifier\n' % file)
                raise BisError(GenericErrors.GENERIC)
            file = file[1:]
        joined = folder + file if self.fs_GetTrailingSlash(folder) is not None else folder + '\\' + file
        tmp = FileStringW(joined)
        tmp.fs_RemoveTrailingSlash()
        self._s = tmp._s
        return self._s

    def fs_build_destination(self, destination: StrPath, source: Optional[StrPath]) -> str:
        """``destination``, or ``destination\\<name of source>`` when it is an existing folder."""
        self._s = _fspath(destination) or ''
        if self.fs_Exists(2):
            self.fs_format_folder_and_file(self._s, self.fs_Extract(ExtractPart.FILE_OR_FOLDER, source))
        return self._s

    def fs_QuoteFile(self, name: Optional[StrPath] = None) -> str:
        self._scratch = '"%s"' % self._fs_GetName(name)
        return self._scratch

    def fs_convert_to_unicode(self, name: Optional[StrPath] = None) -> str:
        return self._fs_GetName(name)

    def fs_convert_to_utf8(self, name: Optional[StrPath] = None) -> str:
        return self._fs_GetName(name)

    def fs_SetFullPathName(self, name: Optional[StrPath] = None) -> str:
        name = self._fs_GetName(name)
        self._s = os.path.abspath(_os_path(name)) if name else ''
        return self._s

    # -- the file system
    def fs_Exists(self, what: int = 3, name: Optional[StrPath] = None) -> int:
        """1 for an existing file, 2 for an existing folder, 0 otherwise.

        ``what`` selects what is acceptable (1 files, 2 folders, 3 either).  A
        name with wildcards matches anything a directory scan finds.
        """
        if not what & 3:
            return 0
        name = self._fs_GetName(name)
        if not name:
            return 0
        if self.fs_fname_has_wildchars(name) is None:
            path = _os_path(name)
            if what & 2 and os.path.isdir(path):
                return 2
            if what & 1 and os.path.isfile(path):
                return 1
            return 0
        tree = FileTreeW()
        if tree.ft_OpenDirNew(name, None, 0) != 1:
            return 0
        while True:
            if tree.ft_IsDir():
                if what & 2:
                    return 2
            elif what & 1:
                return 1
            if not tree.ft_Next():
                return 0

    def fs_FileExists(self, name: Optional[StrPath] = None) -> int:
        return self.fs_Exists(1, name)

    def fs_FolderExists(self, name: Optional[StrPath] = None) -> int:
        return self.fs_Exists(2, name)

    def fs_GetFileSize(self, name=None) -> int:
        """Size of a file (by name, or of an open file object, which is rewound); -1 on failure."""
        if name is not None and hasattr(name, 'seek'):
            try:
                size = name.seek(0, os.SEEK_END)
                name.seek(0, os.SEEK_SET)
                return size
            except (OSError, ValueError):
                return -1
        try:
            return os.stat(_os_path(self._fs_GetName(name))).st_size
        except (OSError, ValueError):
            return -1

    def fs_GetFileDate(self, name: Optional[StrPath] = None) -> int:
        """Modification time as a unix timestamp, -1 when the file is not there."""
        tmp = FileStringW(self._fs_GetName(name))
        tmp.fs_RemoveTrailingSlash()
        try:
            st = os.stat(_os_path(tmp._s))
        except (OSError, ValueError):
            return -1
        for stamp in (st.st_mtime, st.st_ctime, st.st_atime):
            if stamp >= 0:
                return int(stamp) & 0xFFFFFFFF
        return 0

    def fs_SetFileDate(self, when: int, name: Optional[StrPath] = None) -> int:
        if when == -1:
            return 0
        if not when:
            return 1
        try:
            os.utime(_os_path(self._fs_GetName(name)), (when, when))
            return 1
        except (OSError, ValueError, OverflowError):
            return 0

    def fs_fopen(self, mode: str, name: Optional[StrPath] = None):
        """``fopen``: a binary file object, or ``None`` (with a note on stderr)."""
        name = self._fs_GetName(name)
        if not name or not mode:
            raise BisError('\ncoding error: there is no filename to fopen\n')
        pymode = mode.replace('t', '')
        if 'b' not in pymode:
            pymode += 'b'
        try:
            return open(_os_path(name), pymode)
        except (OSError, ValueError):
            sys.stderr.write("\ncannot %s '%s'\n" % ('open' if mode[0] == 'r' else 'create', name))
            return None

    def fs_open_file(self, name: Optional[StrPath] = None):
        return self.fs_fopen('rb', name)

    def fs_create_file(self, bom: int = 0, name: Optional[StrPath] = None):
        """Create a file for writing; ``bom`` 1 or 2 starts it with a UTF-8 byte order mark."""
        handle = self.fs_fopen('wb', name)
        if handle is None:
            return None
        if bom in (1, 2):
            try:
                handle.write(b'\xef\xbb\xbf')
            except OSError:
                handle.close()
                return None
        return handle

    def fs_write_file(self, text: Union[str, bytes], bom: int = 0, name: Optional[StrPath] = None) -> int:
        """Write a text file.  A BOM (``bom`` 1 or 2) is only written when the text is not pure ASCII."""
        raw = to_bytes(text).split(b'\0', 1)[0]
        if not raw:
            raise BisError('fs_write_text: coding error. no text')
        if raw.startswith(b'\xef\xbb\xbf'):
            raw = raw[3:]
        if bom in (1, 2) and all(b < 0x80 for b in raw):
            bom = 0
        handle = self.fs_create_file(bom, name)
        if handle is None:
            return 0
        try:
            written = handle.write(raw)
            handle.close()
        except OSError:
            return 0
        return int(written == len(raw))

    def fs_RemoveBom(self, data: Union[bytes, bytearray, None]) -> Optional[bytes]:
        """Normalise raw text to UTF-8 without a BOM; ``None`` for encodings that are refused.

        UTF-8 with or without BOM and UTF-16 LE are accepted; UTF-16 BE and
        UTF-32 are not.
        """
        if data is None:
            return None
        data = bytes(data)
        if data.startswith(b'\xff\xfe\x00\x00') or data.startswith(b'\x00\x00\xfe\xff'):
            return None
        if data.startswith(b'\xfe\xff'):
            return None
        if data.startswith(b'\xff\xfe'):
            return data[2:].decode('utf-16-le', 'replace').split('\0', 1)[0].encode('utf-8')
        if data.startswith(b'\xef\xbb\xbf'):
            data = data[3:]
        return data.split(b'\0', 1)[0]

    def fs_ReadTextFile(self, name: Optional[StrPath] = None, *args) -> Optional[str]:
        """Read a whole text file into this string (BOM removed).  ``None`` on failure."""
        name = self._fs_GetName(name)
        handle = self.fs_open_file(name)
        if handle is None:
            return None
        try:
            with handle:
                raw = handle.read()
        except OSError:
            sys.stderr.write("\nfs_ReadTextFile:'%s' cannot read all bytes from file\n" % name)
            return None
        raw = self.fs_RemoveBom(raw)
        if raw is None:
            return None
        self._s = to_text(raw)
        return self._s

    def fs_unlink(self, name: Optional[StrPath] = None) -> int:
        """Delete a file; 1 when it is gone (or never existed)."""
        self._temp_created = False
        name = self._fs_GetName(name)
        if not self.fs_Exists(1, name):
            return 1
        try:
            os.unlink(_os_path(name))
            return 1
        except OSError:
            return 0

    def fs_mkdir(self, name: Optional[StrPath] = None) -> int:
        """Create a folder and any missing parents; 1 on success."""
        name = self._fs_GetName(name)
        if not name:
            return int(self.fail_with_errno(2))
        tmp = FileStringW(name)
        if tmp.fs_Exists(2):
            return 1
        tmp.fs_RemoveTrailingSlash()
        if self.fs_DriveType(tmp._s) not in (DriveType.RELATIVE, DriveType.ROOTED, DriveType.DRIVE):
            return 0
        try:
            os.makedirs(_os_path(tmp._s), exist_ok=True)
            return 1
        except OSError:
            return 0

    def _fs_rmdir_recurse(self, folder: 'FileStringW') -> int:
        path = _os_path(str(folder))
        shutil.rmtree(path, ignore_errors=True)
        return int(not os.path.isdir(path))

    def fs_rmdir(self, name: Optional[StrPath] = None) -> int:
        """Remove a folder and everything in it; 1 when it is gone (or never existed)."""
        name = self._fs_GetName(name)
        if not self.fs_Exists(2, name):
            return 1
        return self._fs_rmdir_recurse(FileStringW(name))

    def fs_rename(self, old: Optional[StrPath], new: Optional[StrPath] = None) -> int:
        """Rename ``old`` to ``new`` (one argument: rename this string's file to it).

        An existing ``new`` file is replaced, missing folders are created, and a
        ``new`` without a folder lands next to ``old``.  Returns 1 on success.
        """
        if new is None:
            old, new = self._s, old
        old, new = _fspath(old), _fspath(new)
        if not old or not new:
            sys.stderr.write('\nfs_rename: failed. from and/or to are nul\n')
            return int(self.fail_with_errno(2))
        src = FileStringW(old)
        src.fs_ConvertToSystemSlash()
        dst = FileStringW(new)
        dst.fs_ConvertToSystemSlash()
        src_dir = src.fs_Extract(ExtractPart.DRIVE_AND_PATH)
        if src_dir and not dst.fs_Extract(ExtractPart.DRIVE_AND_PATH):
            dst.fs_format_folder_and_file(src_dir, dst._s)
        if src.fs_Compare(dst._s, 0):
            return 1
        if dst.fs_Exists(1):
            dst.fs_unlink()
        dst_dir = dst.fs_Extract(ExtractPart.DRIVE_AND_PATH)
        if dst_dir and not self.fs_mkdir(dst_dir):
            return 0
        try:
            os.rename(_os_path(src._s), _os_path(dst._s))
        except OSError as exc:
            sys.stderr.write('\nfs_rename: %s\n' % exc.strerror)
            return 0
        if src.fs_Exists(3):
            sys.stderr.write('\nfs_rename: failed. file or folder still exists\n')
            return int(self.fail_with_errno(2))
        if not dst.fs_Exists(3):
            sys.stderr.write('\nfs_rename: failed. new file/folder does not exist\n')
            return int(self.fail_with_errno(2))
        return 1

    def fs_create_temp_name(self, ext: Optional[str] = None) -> str:
        """Make this string a fresh temporary file name (deleting the previous one)."""
        if self._temp_created:
            self.fs_unlink()
        fd, path = tempfile.mkstemp()
        os.close(fd)
        os.unlink(path)
        self._s = path
        self.fs_AddExt(ext)
        self._temp_created = True
        return self._s

    # -- working directory and drives
    def fs_getcwd(self) -> str:
        try:
            self._s = os.getcwd()
        except OSError:
            self._s = ''
        return self._s

    def fs_push_cwd(self, name: Optional[StrPath] = None) -> int:
        """chdir to ``name``, remembering the previous directory in this string."""
        target = self._fs_GetName(name)
        if not target:
            sys.stderr.write('\nfs_push_cwd(): progamming error, no path specified.\n')
            return 0
        if not self.fs_getcwd():
            sys.stderr.write('\nfs_push_cwd(): OS error. getcwd failed.\n')
            return 0
        try:
            os.chdir(_os_path(target))
            return 1
        except OSError:
            return 0

    def fs_pop_cwd(self) -> int:
        """Return to the directory remembered by :meth:`fs_push_cwd`."""
        if self._s:
            return self.fs_push_cwd(None)
        return 1

    @staticmethod
    def _getdrive() -> int:
        cwd = os.getcwd()
        if len(cwd) >= 2 and cwd[1] == ':':
            return ord(cwd[0].upper()) - 64
        return 0

    def fs_CreateDriveStr(self, drive: int = 0) -> str:
        """``"C:\\"`` for drive number 3 (0 = the current drive)."""
        if not drive:
            drive = self._getdrive()
        self._s = '%s:\\' % chr(drive + 64)
        return self._s

    def fs_SetDrive(self, drive: Union[int, str, None] = None) -> int:
        """Change the current drive (number, letter, or a path starting ``X:``).

        Returns the previous drive number, 0 when nothing changed, -1 on failure.
        """
        if drive is None or (isinstance(drive, str) and len(drive) != 1):
            name = self._fs_GetName(drive)
            if len(name) >= 2 and name[1] == ':':
                return self.fs_SetDrive(name[0])
            return 0
        if isinstance(drive, str):
            drive = ord(drive.upper()) - 64
        if not drive:
            return 0
        if drive < 0:
            return -1
        current = self._getdrive()
        if not current:
            return -1
        if drive == current:
            return 0
        try:
            os.chdir('%s:' % chr(drive + 64))
        except OSError:
            return -1
        return current

    def fs_push_drive(self, drive: str) -> int:
        if not self.fs_getcwd():
            sys.stderr.write('\nfs_push_drive(): OS error. getcwd failed.\n')
            return 0
        if self._s[:1].upper() == drive.upper():
            self._s = ''
            return 1
        try:
            os.chdir('%s:\\' % drive)
            return 1
        except OSError:
            return 0

    def fs_pop_drive(self) -> int:
        result = self.fs_pop_cwd()
        self._s = ''
        return int(result != 0)

    # -- binary i/o
    def rw(self, read: bool, io) -> None:
        """Read or write this string as an asciiz through a BisFileIO."""
        if read:
            self._s = io.io_ReadAsciiz()
        else:
            io.io_WriteAsciiz(self._s, 0)


class FileStringA(FileStringW):
    """The ``A`` twin of :class:`FileStringW`.

    The same thing, except that it leaves a bare ``"C:"`` alone (only
    :class:`FileStringW` turns that into ``"C:\\"``).
    """

    @staticmethod
    def _fix(text: str) -> str:
        return text


# --------------------------------------------------------------------------- FileTree

class _FolderEntry:
    __slots__ = ('name', 'is_dir')

    def __init__(self, name: str, is_dir: bool):
        self.name = name
        self.is_dir = is_dir


class FileTreeW:
    """One folder's entries, sorted by name (case-insensitive), with a file filter.

    Hidden and system entries and names starting with ``.`` are never listed.
    The filter only applies to files; folders are always listed.
    """

    def __init__(self):
        self._folder = ''
        self._entries: list = []
        self._index = -1
        self._scratch = FileStringW()

    def ft_OpenDirNew(self, folder: StrPath, filter=None, reject: int = 0) -> int:
        """Scan ``folder``.  Returns 1 with entries, 0 when empty, -1 when it cannot be read.

        ``filter`` is a comma separated list (or the name of a file holding
        one), a NUL separated list, or a list of patterns; with ``reject == 1``
        the patterns name the files to leave out instead of the ones to keep.
        A wildcard in the last component of ``folder`` (``dir\\*.paa``) is taken
        as the filter.
        """
        from .chains import BisTokens
        self._entries = []
        self._index = -1
        base = FileStringW(folder)
        base.fs_RemoveTrailingSlash()
        text = base._s
        slash = FileStringW._last_slash(text)
        if slash >= 0 and '*' in text[slash + 1:]:
            filter = [text[slash + 1:]]
            text = text[:slash]
        self._folder = text
        tokens = BisTokens()
        if filter is not None:
            if isinstance(filter, (list, tuple)):
                filter = '\0'.join(str(f) for f in filter)
            else:
                filter = str(filter)
            if reject and not filter:
                raise BisError('coding error: ft_filter_init(). there is no list to reject')
            if ',' in filter:
                tokens.tkn_convert_csv(filter)
            else:
                tokens.tkn_convert_cat(filter)
        patterns = tokens.tkn_list()
        try:
            scan = list(os.scandir(_os_path(text) if text else '.'))
        except OSError:
            return -1
        found = []
        for entry in scan:
            name = entry.name
            try:
                if _IS_WINDOWS and entry.stat(follow_symlinks=False).st_file_attributes & 6:
                    continue
                is_dir = entry.is_dir()
            except OSError:
                continue
            if name.startswith('.'):
                continue
            if not is_dir:
                matched = any(_WildName(name).matches(p) for p in patterns)
                if reject == 1:
                    if matched:
                        continue
                elif patterns and not matched:
                    continue
            found.append(_FolderEntry(name, is_dir))
        found.sort(key=lambda e: e.name.lower())
        self._entries = found
        self._index = 0 if found else -1
        return int(bool(found))

    def _current(self) -> _FolderEntry:
        if not 0 <= self._index < len(self._entries):
            raise BisError('FileTree: no current entry')
        return self._entries[self._index]

    def ft_GetEntry(self, what: int = 0) -> str:
        """Current entry: 0 its name, 2 ``folder\\name``, 4 the folder, 8 the name without extension."""
        name = self._current().name
        if what == 2:
            return self._scratch.fs_format_folder_and_file(self._folder, name)
        if what == 4:
            return self._folder
        if what == 8:
            return self._scratch.fs_Extract(ExtractPart.FILENAME_ONLY, name)
        return name

    def ft_IsDir(self) -> int:
        return int(self._current().is_dir)

    def ft_Next(self) -> int:
        if self._index < 0:
            return 0
        self._index += 1
        if self._index >= len(self._entries):
            self._index = -1
            return 0
        return 1

    def ft_rewind(self) -> int:
        self._index = 0 if self._entries else -1
        return int(bool(self._entries))

    def ft_entries(self) -> list:
        """All ``(name, is_dir)`` pairs (convenience)."""
        return [(e.name, e.is_dir) for e in self._entries]


class FileTreeEx(FileTreeW):
    """The ``A`` twin of :class:`FileTreeW`."""


# --------------------------------------------------------------------------- ArgSource

class ArgSourceW:
    """Classifies a command line argument."""

    def ags_type(self, arg: StrPath, extensions=None) -> int:
        """What ``arg`` names; see :class:`ArgType`.

        ``extensions`` lists the wanted file extensions (list, or NUL separated
        string).  An argument without extension is tried with each of them.
        """
        arg = _fspath(arg) or ''
        if ',' in arg:
            return ArgType.CSV_LIST
        fs = FileStringW(arg)
        if fs.fs_FileIs() == FileKind.PBO:
            return ArgType.PBO
        try:
            if fs.fs_Exists(2):
                return ArgType.FOLDER
        except BisError:
            return ArgType.NOT_FOUND
        exts = _token_names(extensions)
        if exts:
            if fs.fs_Extract(ExtractPart.EXT):
                for ext in exts:
                    if fs.fs_CompareExt(ext):
                        return ArgType.FILE_WITH_EXT if fs.fs_Exists(1) else ArgType.NOT_FOUND
            else:
                for ext in exts:
                    fs.fs_AddExt(ext)
                    if fs.fs_Exists(1):
                        return ArgType.FILE_WITH_EXT
                    fs.fs_RemoveExt()
        return ArgType.OTHER_FILE if fs.fs_Exists(1) else ArgType.NOT_FOUND


class ArgSource(ArgSourceW):
    """The ``A`` twin of :class:`ArgSourceW`."""


# --------------------------------------------------------------------------- RenamePackage

class RenamePackageW:
    """Works out source / destination / backup / temporary names for a "convert a file" tool.

    The tool writes to the temporary name (``rnp_GetFileName(3)``);
    ``rnp_CloseOutputs`` then moves things into place.
    """

    #: ``rnp_BuildOutputs`` flags
    BACKUP_APPEND_BAK = 1     # keep the old output as "name.ext.bak"
    BACKUP_INSERT_BAK = 2     # keep the old output as "name.bak.ext"
    SHOW_FULL_PATHS = 4

    def __init__(self):
        self._source = FileStringW()
        self._destination = FileStringW()
        self._backup = FileStringW()
        self._temp = FileStringW()
        self._backup_mode = 0
        self._full_paths = 0

    def rnp_BuildOutputs(self, flags: int, source: StrPath, source_ext: Optional[str] = None,
                         destination: Optional[StrPath] = None, destination_ext: Optional[str] = None) -> int:
        """Work out the four names.  Returns 1, or 0 (message on stderr) when that fails."""
        self._full_paths = flags & 4
        self._backup_mode = flags & 3
        source = _fspath(source) or ''
        self._source.SetString(source)
        self._source.fs_AddExt(source_ext)
        if not self._source.fs_Extract(ExtractPart.EXT):
            sys.stderr.write("rnp: No file extension specified for '%s'\n" % source)
            return 0
        if not self._source.fs_Exists(1):
            sys.stderr.write("rnp: '%s' does not exist\n" % self._source)
            return 0
        dst = self._destination
        if destination:
            dst.fs_build_destination(destination, str(self._source))
        else:
            dst.SetString(str(self._source))
        ext = destination_ext or source_ext
        if ext:
            if self._source.fs_CompareExt(dst.fs_Extract(ExtractPart.EXT)):
                dst.fs_ReplaceExt(ext)
            else:
                dst.fs_AddExt(ext)
        dst_ext = dst.fs_Extract(ExtractPart.EXT)
        if not dst_ext:
            sys.stderr.write("No file extension specified for output '%s'\n" % dst)
            return 0
        text = str(dst)
        self._temp.SetString(text[:len(text) - len(dst_ext)] + '.new' + dst_ext)
        if self._backup_mode:
            if dst.fs_Exists(1):
                self._backup.SetString(text)
                if self._backup_mode == 1:
                    self._backup.fs_AddExt('bak')
                elif self._backup_mode == 2:
                    self._backup.SetString(text[:len(text) - len(dst_ext)] + '.bak' + dst_ext)
                self._backup.fs_unlink()
            else:
                self._backup_mode = 0
        return 1

    def rnp_GetFileName(self, which: int) -> str:
        """0 source, 1 destination, 2 backup, 3 temporary output."""
        if which not in (0, 1, 2, 3):
            raise BisError('rnp_GetFileNameW: bad parm')
        return str((self._source, self._destination, self._backup, self._temp)[which])

    def _shown(self, fs: FileStringW) -> str:
        return str(fs) if self._full_paths else fs.fs_Extract(ExtractPart.FILE_OR_FOLDER)

    def rnp_CloseOutputs(self, error: int) -> int:
        """Finish: on error drop the temporary file, else install it.  Returns 0 on success."""
        if error:
            sys.stdout.write('no changes\n')
            self._temp.fs_unlink()
            return error
        dst = self._destination
        if self._backup_mode:
            sys.stdout.write("Preserving '%s' as '%s'\n" % (self._shown(dst), self._shown(self._backup)))
            if not dst.fs_rename(str(dst), str(self._backup)):
                sys.stderr.write("rnp: can't rename '%s' to '%s'\n" % (dst, self._backup))
                return 1
        else:
            dst.fs_unlink()
        sys.stdout.write("Output is to '%s'\n" % self._shown(dst))
        return int(not self._temp.fs_rename(str(self._temp), str(dst)))


class RenamePackageA(RenamePackageW):
    """The ``A`` twin of :class:`RenamePackageW`."""
