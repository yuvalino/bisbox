"""DePbo: read, extract and build PBO archives.

A PBO is a flat archive: a list of header records, an empty terminating
record, the entry payloads back to back and (for Arma/DayZ style files) a
zero byte followed by the SHA-1 of everything before it.

Header record::

    asciiz  name            ('\\\\' separated, relative to the pbo root)
    u32     mime            0, 'Cprs' (packed), 'Encr' (vbs lite), 'Vers'
    u32     original size   unpacked size (equals data size when stored)
    u32     reserved
    u32     timestamp       unix time
    u32     data size       bytes stored in the pbo

The optional first record has an empty name and mime 'Vers'; it is followed
by asciiz name/value property pairs ("prefix", "BisBox", "version", ...)
ended by an empty name.
"""

from __future__ import annotations

import enum
import hashlib
import os
import struct
import sys
import tempfile
import time
from typing import Callable, Dict, Iterator, List, Optional, Tuple, Union
from . import brand

__all__ = [
    'pbo_entry', 'DePbo', 'PboProperty', 'PboMakeOptions', 'PboOpenOptions',
    'PboExtractOptions', 'PboType', 'PboError', 'FileKind',
    'MIME_NONE', 'MIME_COMPRESSED', 'MIME_ENCRYPTED', 'MIME_VERSION',
    'lzss_compress', 'lzss_expand',
]

PathLike = Union[str, 'os.PathLike[str]']
PrintCallback = Optional[Callable[[str], bool]]

# --------------------------------------------------------------------------
# constants
# --------------------------------------------------------------------------

MIME_NONE = 0
MIME_COMPRESSED = 0x43707273   # 'Cprs' (stored on disk as "srpC")
MIME_ENCRYPTED = 0x456E6372    # 'Encr'
MIME_VERSION = 0x56657273      # 'Vers'

DLL_VERSION = '10.21'
PBO_SIGNATURE = 'DePbo.dll.' + DLL_VERSION

#: extensions DePbo recognises as "a pbo"
PBO_EXTENSIONS = ('pbo', 'ifa', 'xbo')

_ALLOW_COMPRESSION_CSV = ('config.cpp, config.bin, mission.sqm, description.ext, '
                          '*.rvmat, * p3d,*.c,*.layout,*.sqf,*.sqs')
_IGNORE_COMPRESSION_CSV = 'init*.sqf,init*.sqs'
_EXCLUDE_FROM_PBO_LIST = ('*.h,*.hpp,*.png,*.cpp,*.txt,thumbs.db,*.dep,*.bak,*.log,'
                          '*.pew,source,*.tga,*.bat,*.psd,*.cmd,*.mcr,*.fbx,*.max')

# tokens that are turned into ".ext" when they appear bare in a csv list
_BARE_EXT_TOKENS = ('wss', 'ogg', 'jpg', 'wav', 'fsm', 'paa', 'pac')

# warn_and_error_class defaults
_DEFAULT_WARNING_MASK = 0x23F3FF65
_DEFAULT_ERROR_MASK = 0x100BE560
_WARN_DEPRECATED_PREFIX_FILE = 0x40000
_WARN_PREFIX_OVERRIDE = 0x20000000
_WARN_BAD_SHA = 0x8000


class PboType(enum.IntFlag):
    """Kind of pbo.  The same bits select the kind in pbo_Make's options and
    are what pbo_Open detects."""
    CWC = 0x0
    DAYZ = 0x8
    RESISTANCE = 0x80           # 'Vers' header, no prefix, no sha
    ARMA_NO_SHA = 0x100         # prefix but no sha
    ELITE = 0x200               # xbox: five zero bytes instead of a sha
    ARMA = 0x400                # prefix + sha (the makepbo default)
    VBS_EBO = 0x800
    VBSLITE_UK = 0x1000
    VBSLITE_US = 0x2000
    VBSLITE_UK_MISSION = 0x4000
    VBSLITE_US_MISSION = 0x8000
    ARMA_DETECTED = 0x10000     # read only: sha but no prefix property


class PboMakeOptions(enum.IntFlag):
    """Option bits of pbo_Make (the PboType bits are or-ed in as well)."""
    NO_BINARISE = 0x1               # do not rapify config.cpp (lint only)
    VERBOSE = 0x4                   # always forced on by pbo_Make
    DAYZ = 0x8
    CHECK_EXTERNALS = 0x10          # validate p3d/wrp references (forced on)
    COMPRESS = 0x20
    SHOW_RAPIFIED = 0x40            # pass the print callback to Rapify
    RESISTANCE = 0x80
    ARMA_NO_SHA = 0x100
    ELITE = 0x200
    ARMA = 0x400
    VBS_EBO = 0x800
    VBSLITE_UK = 0x1000
    VBSLITE_US = 0x2000
    VBSLITE_UK_MISSION = 0x4000
    VBSLITE_US_MISSION = 0x8000
    ALLOW_UNBINARISED_P3D = 0x40000
    NO_PREFIX = 0x80000             # '$': drop a prefix equal to the pbo name
    WARNINGS_ARE_ERRORS = 0x4000000
    OBFUSCATE = 0x8000000           # always refused

    TYPE_MASK = 0x1FF88
    VBSLITE_MASK = 0xF000


class PboOpenOptions(enum.IntFlag):
    """Option bits of pbo_Open."""
    BRIEF = 0x8                     # do not print the properties block
    STRICT = 0x20                   # residual bytes / missing sha are errors
    VBSLITE_UK = 0x1000
    VBSLITE_US = 0x2000


class PboExtractOptions(enum.IntFlag):
    """Option bits of pbo_Extract / pbo_ExtractPreOpened (also handed to
    pbo_Open, so the PboOpenOptions bits apply too)."""
    DERAP = 0x2                     # decode rapified files, config.bin -> cpp
    LIST = 0x4                      # list the contents, extract nothing
    BRIEF = 0x8                     # with LIST: names only; no prefix banner
    STRICT = 0x20                   # warnings (nothing to extract...) fail
    OVERWRITE = 0x80                # extract into an existing folder
    VBSLITE_UK = 0x1000
    VBSLITE_US = 0x2000


class PboError(enum.IntEnum):
    """Return codes (see DePbo.ErrorString)."""
    OK = 0
    GENERIC = 1
    NO_MEMORY = 2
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
    COMPRESSION = 13
    MULTIPLE_PRODUCT_ENTRIES = 14
    UNKNOWN_HEADER_TYPE = 15
    UNBINARISED_P3D = 16
    UNBINARISED_WRP = 17
    UNBINARISED_RTM = 18
    CANNOT_REMOVE_FOLDER = 19
    CANNOT_MAKE_FOLDER = 20
    RAPIFY = 21
    FAULTY_WRP_OR_P3D = 22
    BAD_SHA = 23
    NO_MISSION_OR_CONFIG = 24
    AES = 25
    NOT_ASCII = 26
    EMPTY = 27
    RESIDUAL_WARNING = 28
    NO_SHA = 29
    NOTHING_TO_EXTRACT = 30
    CANNOT_READ_ENTRY = 31
    MISSING_FILES = 32
    BAD_PREFIX_FILE = 33
    CANNOT_CHANGE_DIR = 34
    OBFUSCATED = 35
    NO_ENTRY_NAME = 36
    NO_SOURCE_FOLDER = 37
    RAP = 38
    P3D = 39
    CANNOT_WRITE_DERAPPED = 40
    CANNOT_READ_ENTRY_FILE = 41
    CANNOT_READ_WRP = 42
    CANNOT_TRAVERSE = 43
    CANNOT_CREATE = 44
    CANNOT_CREATE_RAP = 45
    REQADDONS_RAPIFY = 46
    REQADDONS_P3D = 47
    REQADDONS_WRP = 48
    REQADDONS_ADD = 49
    MISSING_LAND_CLASS = 50
    OBFUSCATION_UNAVAILABLE = 51
    OBFUSCATION_NEEDS_COMPRESSION = 52
    ROADSLIB = 53
    IMPOSSIBLE_FILEDATE = 54
    EXCEEDS_2GIG = 55
    FOLDER_EXTRACTION = 56
    FILE_EXISTS = 57
    TEXHEADERS = 58
    FOLDER_EXISTS = 59
    EXCLUDE_LIST = 60
    DERAP = 61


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

_PBO_ERRORS = {
    13: 'Pbo compression error',
    14: 'Pbo multiple product entries',
    15: 'Pbo unknown header type',
    16: 'Detected unbinarised p3d(s)',
    17: 'Detected unbinarised wrp',
    19: 'Cannot remove pbo folder',
    20: 'Cannot make folder, or illegal folder',
    21: 'Rapify error',
    22: 'faulty/unknown wrp or p3d format',
    23: 'DePbo corrupted sha key',
    24: 'No mission.sqm, desc.ext, or config detected in primary source folder',
    25: 'aes encrypted file is faulty',
    26: 'DePbo entry data is not ascii',
    27: 'Pbo is empty (no files inside)',
    28: 'Warning only: DePbo has residual bytes (possibly a tool signature)',
    29: 'DePbo no sha key',
    30: 'No file(s) found to extract',
    31: 'cannot read file to enter into header',
    32: 'missing file(s)',
    33: 'Bad prefix file',
    34: 'MakePbo cannot change/restore dir',
    35: 'pbo is obfuscated',
    36: 'Pbo: no entry name in header',
    37: 'Pbo: no source folder',
    38: 'Pbo: rap error',
    39: 'Pbo: p3d error',
    40: "Pbo can't write derapped output",
    41: 'Pbo: cant read entry file',
    42: "Pbo can't read wrp",
    43: "Pbo: can't traverse folders",
    44: "pbo: can't create",
    45: "makepbo: can't create rap file",
    46: 'makepbo: reqaddons. rapify failed',
    47: 'makepbo: reqaddons. could not find a cfgpatches class for p3d file refs',
    48: 'makepbo: reqaddons. could not find a cfgpatches class for wrp file refs',
    49: 'error while adding addon names to requiredAddons array',
    50: 'missing land_class(es)',
    51: 'obfuscation is not available',
    52: 'you must specify compression with obfuscation',
    53: 'roadslib.cfg has an error',
    54: 'impossible filedate',
    55: 'pbo exceeds 2gig',
    56: 'folder extraction encountered an error in the folder tree ',
    57: 'file already exists, while attempting extraction',
    58: 'texHeaders.bin failed',
    59: 'you cannot extract to an existing folder',
    60: 'failed to initialise exclude from pbo.lst',
    61: 'Derap error',
}


class FileKind(enum.IntEnum):
    """What pbo_entry.pbe_FileIs() reports (decided by name / extension)."""
    UNKNOWN = 0
    CONFIG_CPP = 1
    CONFIG_BIN = 2
    MISSION_SQM = 3
    DESCRIPTION_EXT = 4
    RVMAT = 5
    FSM = 6
    BIFSM = 7
    BISURF = 9
    SCRIPT = 10
    ARMASAVE = 11
    CFG = 12
    HPP = 13
    OGG = 14
    WSS = 15
    RTM = 16
    BIKB = 17
    CPP = 18
    H = 19
    TEXTURE = 20
    P3D = 21
    WRP = 22
    FXY = 23
    IMAGE_SOURCE = 24
    WAV = 25
    LIP = 26
    TEXT = 27
    MARKUP = 28
    CSV = 29
    BIN = 30
    TEXHEADERS = 31
    DBF = 32
    PRJ = 33
    SHP = 34
    SHX = 35
    PEW = 36
    OGV = 37
    JPG = 38
    IGNORE = 39
    TV4 = 40
    PBO = 41
    C = 42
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
    PREFIX_FILE = 54
    OBF = 55
    FPS = 56
    BATCH = 57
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
    'config.cpp': 1, 'config.bin': 2, 'texheaders.bin': 31, 'texheader.bin': 31,
    'mission.sqm': 3, 'description.ext': 4, 'pboprefix.txt': 54,
    '$pboprefix$': 54, '$pboprefix$.txt': 54, 'thing.obf': 55,
}

_KIND_BY_EXT = {
    '.bin': 30, '.rvmat': 5, '.fsm': 6, '.bifsm': 7, '.fxy': 23, '.p3d': 21,
    '.pac': 20, '.paa': 20, '.tga': 24, '.png': 24, '.bikey': 51, '.bisign': 52,
    '.biprivatekey': 53, '.fps': 56, '.wss': 15, '.ogg': 14, '.ogv': 37,
    '.rtm': 16, '.bikb': 17, '.bisurf': 9, '.sqs': 10, '.sqf': 10, '.cfg': 12,
    '.hpp': 13, '.h': 19, '.cpp': 18, '.wrp': 22, '.wav': 25, '.lip': 26,
    '.lst': 27, '.txt': 27, '.log': 27, '.xml': 28, '.htm': 28, '.html': 28,
    '.csv': 29, '.bat': 57, '.cmd': 57, '.dbf': 32, '.prj': 33, '.shp': 34,
    '.shx': 35, '.pew': 36, '.jpg': 38, '.ignore': 39, '.tv4l': 40, '.tv4p': 40,
    '.tv4s': 40, '.pbo': 41, '.ifa': 41, '.xbo': 41, '.c': 42, '.xob': 43,
    '.json': 44, '.ptc': 45, '.edds': 46, '.emat': 47, '.seanim': 49,
    '.anm': 48, '.txa': 50, '.armasave': 11, '.layout': 58, '.fnt': 59,
    '.meta': 60, '.ast': 61, '.aw': 62, '.agr': 63, '.asi': 64, '.asy': 65,
    '.seq': 66, '.map': 67, '.nm': 68, '.ntile': 69, '.nmn': 70, '.et': 71,
    '.ent': 72, '.smap': 73, '.topo': 74, '.terr': 75, '.dds': 76,
    '.imageset': 77, '.styles': 78, '.ttf': 79, '.fsdf': 80,
}


# --------------------------------------------------------------------------
# small path / string helpers (the parts of FileString the pbo code needs)
# --------------------------------------------------------------------------

def _fspath(p: Optional[PathLike]) -> Optional[str]:
    return None if p is None else os.fspath(p)


def _is_slash(c: str) -> bool:
    return c in '\\/'


def _basename(path: str) -> str:
    """File name with extension (the last path component)."""
    p = path.rstrip('\\/') if len(path) > 1 else path
    i = max(p.rfind('\\'), p.rfind('/'))
    return p[i + 1:]


def _ext(path: str) -> str:
    """Extension with its dot ('' when there is none)."""
    if path[-1:] and _is_slash(path[-1]):
        return ''
    name = _basename(path)
    i = name.rfind('.')
    return name[i:] if i >= 0 else ''


def _remove_ext(path: str) -> str:
    e = _ext(path)
    return path[:len(path) - len(e)] if e else path


def _stem(path: str) -> str:
    """File name without path and without extension ('' for 'folder\\')."""
    if path[-1:] and _is_slash(path[-1]):
        return ''
    return _remove_ext(_basename(path))


def _join(folder: str, name: str) -> str:
    if not folder:
        return name
    if not name:
        return folder
    if _is_slash(folder[-1]):
        return folder + name.lstrip('\\/')
    return folder + os.sep + name.lstrip('\\/')


def _drive_type(path: str) -> int:
    """0 relative, 1 rooted, 3 drive:\\, 4 '..', 5 '::', -1 'c:name'."""
    if not path:
        return 0
    i = path.find(':')
    if i < 0:
        if _is_slash(path[0]):
            return 1
        if path.startswith('..'):
            return 4
        return 0
    nxt = path[i + 1:i + 2]
    if nxt == ':':
        return 5
    return 3 if nxt and _is_slash(nxt) else -1


def _skip_root(path: str) -> str:
    kind = _drive_type(path)
    if kind == 0:
        return path
    if kind == 1:
        return path[1:]
    if kind in (3, 4):
        return path[3:]
    if kind == 5:
        return path[path.rfind(':') + 3:]
    raise _Throw('\nfs_SkipRootSpec: impossible to root skip\n%s\n' % path)


def _file_kind(name: str) -> int:
    base = _basename(name).lower()
    kind = _KIND_BY_NAME.get(base)
    if kind is not None:
        return kind
    return _KIND_BY_EXT.get(_ext(base), 0)


def _stricmp_key(name: str) -> bytes:
    """Sort key equivalent to the C runtime's _stricmp ordering."""
    return name.encode('utf-8', 'surrogateescape').lower()


def _to_bytes(text: str) -> bytes:
    return text.encode('utf-8', 'surrogateescape')


def _to_str(raw: bytes) -> str:
    return raw.decode('utf-8', 'surrogateescape')


def _read_text(path: str) -> Optional[str]:
    try:
        with open(path, 'rb') as fh:
            raw = fh.read()
    except OSError:
        return None
    if raw.startswith(b'\xef\xbb\xbf'):
        raw = raw[3:]
    elif raw[:2] in (b'\xff\xfe', b'\xfe\xff'):
        try:
            return raw.decode('utf-16').split('\0', 1)[0]
        except UnicodeDecodeError:
            return None
    return _to_str(raw.split(b'\0', 1)[0])


def _text_lines(text: str) -> Iterator[str]:
    """Lines the way GenString.str_GetNextLine hands them out: tabs become
    blanks, a run of CRs followed by one LF is a single line end, both ends
    are trimmed of blanks.  Empty lines are returned too."""
    text = text.replace('\t', ' ')
    i, n = 0, len(text)
    while i < n:
        j = i
        while j < n and text[j] not in '\r\n':
            j += 1
        yield text[i:j].strip(' ')
        if j >= n:
            return
        if text[j] == '\r':
            while j + 1 < n and text[j + 1] == '\r':
                j += 1
            if j + 1 < n and text[j + 1] == '\n':
                j += 1
        i = j + 1


class _Tokens:
    """A BisTokens list of file-name patterns."""

    def __init__(self) -> None:
        self.items: List[str] = []

    def __bool__(self) -> bool:
        return bool(self.items)

    def clear(self) -> None:
        self.items = []

    def add(self, token: str) -> bool:
        low = token.lower()
        if any(t.lower() == low for t in self.items):
            return False
        self.items.append(token)
        return True

    def convert_csv(self, text: Optional[str]) -> bool:
        """Replace the list by a comma separated string, or by the contents
        of the file that string names.  False when nothing was loaded."""
        self.clear()
        if not text:
            return False
        if os.path.isfile(text):
            text = _read_text(text)
            if text is None:
                return False
        for part in text.split(','):
            self.add(part.strip())
        for i, tok in enumerate(self.items):
            if tok.lower() in _BARE_EXT_TOKENS:
                self.items[i] = '.' + tok.lower()
        return bool(self.items)

    def matches(self, path: str) -> bool:
        """Test name+ext against each token (FileStringA.fs_CompareTokens)."""
        base = _basename(path)
        dot = base.rfind('.')
        name, ext = (base[:dot], base[dot:]) if dot >= 0 else (base, '')
        for i, tok in enumerate(self.items):
            hit, replacement = _match_token(name, ext, tok)
            if replacement is not None:
                self.items[i] = replacement
            if hit:
                return True
        return False


def _ieq(a: str, b: str) -> bool:
    return a.lower() == b.lower()


def _ieq_n(a: str, b: str, n: int) -> bool:
    return a[:n].lower() == b[:n].lower()


def _match_token(name: str, ext: str, pattern: str) -> Tuple[bool, Optional[str]]:
    """One pattern against a split file name.  This is a rather loose
    wildcard matcher (not fnmatch): "*.ext", ".ext", "stem*.ext",
    "name.ext" (a *prefix* test on the stem), "name.*" and bare words that
    match either the whole stem or the extension.

    Returns (matched, rewritten pattern or None): a "name.*" token is
    permanently truncated to "name" once it has been tested."""
    if not pattern:
        return False, None
    p = pattern
    if p[0] in '*.':
        if p[0] == '*':
            p = p[1:]
        if p[1:2] == '*':
            return True, None
        star = p.rfind('*')
        if star < 0:
            return _ieq(ext, p), None
        return _ieq_n(ext, p, star), None
    replacement = None
    dot = p.rfind('.')
    if dot >= 0:
        if p[dot + 1:dot + 2] == '*':
            p = p[:dot]
            replacement = p
        else:
            tail = p[dot:]
            star = tail.find('*')
            if star >= 0:
                if not _ieq_n(ext, tail, star):
                    return False, None
            elif not _ieq(ext, tail):
                return False, None
            star = p.find('*')
            if star >= 0 and '.' in p[star:]:
                n = star
            else:
                n = dot
            return _ieq_n(name, p, n), None
    star = p.find('*')
    if (_ieq_n(name, p, star) if star >= 0 else _ieq(name, p)):
        return True, replacement
    if not ext:
        return False, replacement
    return _ieq(ext[1:], p), replacement


def _list_dir(folder: str) -> Optional[List[Tuple[str, bool]]]:
    """Directory listing in FileTreeEx order: no dot names, no hidden or
    system entries, sorted case-insensitively.  None if unreadable."""
    try:
        with os.scandir(folder) as it:
            found = []
            for de in it:
                if de.name.startswith('.'):
                    continue
                try:
                    attrs = getattr(de.stat(follow_symlinks=False), 'st_file_attributes', 0)
                except OSError:
                    attrs = 0
                if attrs & 0x6:
                    continue
                found.append((de.name, de.is_dir()))
    except OSError:
        return None
    found.sort(key=lambda e: _stricmp_key(e[0]))
    return found


def _file_date(path: str) -> int:
    """Modification time used for entry time stamps (-1 when stat fails)."""
    try:
        st = os.stat(path)
    except OSError:
        return -1
    for value in (st.st_mtime, st.st_ctime, st.st_atime):
        if value >= 0:
            return int(value) & 0xFFFFFFFF
    return 0


def _ctime(stamp: int) -> str:
    try:
        return time.ctime(stamp)
    except (OverflowError, OSError, ValueError):
        return '(null)'


def _f32(x: float) -> float:
    return struct.unpack('<f', struct.pack('<f', x))[0]


# --------------------------------------------------------------------------
# LZSS, as used for 'Cprs' entries
# --------------------------------------------------------------------------

def _checksum(data: bytes, signed: bool = False) -> int:
    total = sum(data)
    if signed:
        total -= 256 * sum(1 for b in data if b > 127)
    return total & 0xFFFFFFFF


def _common_prefix(data: bytes, a: int, b: int, limit: int) -> int:
    """Number of equal bytes of data[a:] and data[b:], at most limit."""
    done = 0
    step = 16
    while done < limit:
        size = min(step, limit - done)
        x = data[a + done:a + done + size]
        y = data[b + done:b + done + size]
        if x != y:
            for k in range(size):
                if x[k] != y[k]:
                    return done + k
        done += size
        step = min(step * 2, 4096)
    return limit


def lzss_compress(data: bytes) -> bytes:
    """Pack data for a 'Cprs' entry (checksum included).

    Format: flag bytes announce eight items each, least significant bit
    first; a set bit is a literal byte, a clear bit a two byte pointer
    (12 bit distance back from the write position, 4 bit length - 3).
    The stream ends with the 32 bit sum of the unpacked bytes.

    The match finder: candidates inside the 4095 byte
    window are visited front to back, each next candidate is looked for
    *after the end* of the previous match, and the first longest one wins.
    Matches longer than 18 are emitted as full 18 byte pointers and the
    remainder is searched again."""
    data = bytes(data)
    n = len(data)
    out = bytearray()
    find = data.find
    pos = 0
    window = 0
    while pos < n:
        flag_at = len(out)
        out.append(0)
        flags = 0
        bit = 0
        while pos < n:
            if pos - 4095 > window:
                window = pos - 4095
            remaining = n - pos
            best_len = 0
            best_at = 0
            if remaining >= 3:
                key = data[pos:pos + 3]
                at = find(key, window, pos + 2)
                while at >= 0:
                    length = 3 + _common_prefix(data, at + 3, pos + 3, remaining - 3)
                    if length > best_len:
                        best_len = length
                        best_at = at
                    at += length
                    if at >= pos:
                        break
                    at = find(key, at, pos + 2)
            if best_len < 3:
                flags |= 1 << bit
                out.append(data[pos])
                pos += 1
            elif best_len <= 18:
                dist = pos - best_at
                out.append(dist & 0xFF)
                out.append((best_len - 3) | ((dist >> 4) & 0xF0))
                pos += best_len
            else:
                dist = pos - best_at
                low = dist & 0xFF
                high = ((dist >> 4) & 0xF0) | 0x0F
                chunks = best_len // 18
                while True:
                    out.append(low)
                    out.append(high)
                    chunks -= 1
                    pos += 18
                    if pos >= n:
                        break
                    bit += 1
                    if bit == 8:
                        out[flag_at] = flags
                        flag_at = len(out)
                        out.append(0)
                        flags = 0
                        bit = 0
                    if not chunks:
                        break
                continue
            bit += 1
            if bit >= 8:
                break
        out[flag_at] = flags
    out += struct.pack('<I', _checksum(data))
    return bytes(out)


def lzss_expand(packed: bytes, size: int, offset: int = 0) -> Tuple[bytes, int]:
    """Unpack size bytes from packed[offset:].

    Returns (data, bytes consumed including the checksum).  Raises
    ValueError on a corrupt stream or checksum (signed and unsigned sums are
    both accepted)."""
    out = bytearray()
    pos = offset
    try:
        while len(out) < size:
            flags = packed[pos]
            pos += 1
            for _ in range(8):
                if flags & 1:
                    out.append(packed[pos])
                    pos += 1
                else:
                    b1 = packed[pos]
                    b2 = packed[pos + 1]
                    pos += 2
                    dist = b1 | ((b2 & 0xF0) << 4)
                    count = (b2 & 0x0F) + 3
                    if not dist:
                        raise ValueError('lzss compression error')
                    count = min(count, size - len(out))
                    have = len(out)
                    if dist > have:
                        fill = min(dist - have, count)
                        out += b' ' * fill
                        count -= fill
                        have += fill
                    src = have - dist
                    if count and dist >= count:
                        out += out[src:src + count]
                    else:
                        for k in range(count):
                            out.append(out[src + k])
                if len(out) >= size:
                    break
                flags >>= 1
        stored = struct.unpack_from('<I', packed, pos)[0]
    except (IndexError, struct.error):
        raise ValueError('lzss compression error') from None
    data = bytes(out)
    if stored != _checksum(data) and stored != _checksum(data, True):
        raise ValueError('lzss compression error')
    return data, pos + 4 - offset


# --------------------------------------------------------------------------
# internal exceptions (a message or an error number)
# --------------------------------------------------------------------------

class _Throw(Exception):
    """A thrown message: reported and turned into return code 11."""


class _ThrowCode(Exception):
    """A thrown error number."""

    def __init__(self, code: int) -> None:
        super().__init__(code)
        self.code = code


class PboProperty:
    """One header property (a name/value pair).  ``next`` links to the
    following property, None at the end."""

    __slots__ = ('name', 'value', 'next')

    def __init__(self, name: str, value: str) -> None:
        self.name = name
        self.value = value
        self.next: Optional['PboProperty'] = None

    def __iter__(self):
        return iter((self.name, self.value))

    def __repr__(self) -> str:
        return 'PboProperty(%r, %r)' % (self.name, self.value)


# --------------------------------------------------------------------------
# pbo_entry
# --------------------------------------------------------------------------

class pbo_entry:
    """One file inside a pbo: its header record and its (stored) data."""

    def __init__(self, parent: Optional['DePbo'] = None) -> None:
        self._parent = parent
        self._name = ''
        self._source_name = ''      # name used to decide about compression
        self._mime = MIME_NONE
        self._original_size = 0
        self._reserved = 0
        self._timestamp = 0
        self._data_size = 0         # bytes stored in the pbo
        self._size = 0              # bytes of the usable data
        self._data: Optional[bytes] = None

    def __repr__(self) -> str:
        return '<pbo_entry %r %d bytes>' % (self._name, self._data_size)

    # convenient read-only views
    @property
    def original_size(self) -> int:
        return self._original_size

    @property
    def data_size(self) -> int:
        return self._data_size

    @property
    def timestamp(self) -> int:
        return self._timestamp

    @property
    def reserved(self) -> int:
        return self._reserved

    def pbe_FileIs(self) -> int:
        """The FileKind of the entry, decided by its name alone."""
        return _file_kind(self._name)

    def pbe_GetData(self) -> bytes:
        """The stored bytes (still packed for a 'Cprs' entry that has not been
        extracted yet).
        """
        return self._data if self._data is not None else b''

    def pbe_GetFilename(self) -> str:
        """The entry name."""
        return self._name

    def pbe_GetFilenameAndExtOnly(self) -> str:
        """The entry name without its folders."""
        return _basename(self._name)

    def pbe_SetFilename(self, name: PathLike) -> str:
        """Rename the entry; returns the new name."""
        self._name = os.fspath(name)
        return self._name

    def pbe_load_entry_from_file(self, path: PathLike) -> int:
        """Load a disk file as the entry's (unpacked) data.  Returns the file
        date that became the entry's timestamp, 0 on failure.
        """
        path = os.fspath(path)
        try:
            with open(path, 'rb') as fh:
                data = fh.read()
        except OSError:
            if self._parent is not None:
                self._parent._err('\ncannot fread %s\n' % path)
            return 0
        self._set_data(data, MIME_NONE)
        self._original_size = len(data)
        date = _file_date(path)
        self._timestamp = 0 if date == -1 else date
        return self._timestamp

    def pbe_mime_type(self) -> int:
        """The mime field (MIME_NONE, MIME_COMPRESSED ...)."""
        return self._mime

    def pbe_GetTimeStamp(self) -> int:
        """The entry's unix time stamp.  The other engines use it, e.g. DeRap
        for the "last modified" line of a decoded config."""
        return self._timestamp

    # -- internals ---------------------------------------------------------

    def _set_data(self, data: bytes, mime: int) -> None:
        """Replace the payload; this stamps the entry 'now'."""
        self._data = bytes(data)
        self._mime = mime
        self._size = self._data_size = len(self._data)
        self._reserved = 0
        self._timestamp = int(time.time())

    def _record(self) -> bytes:
        return (_to_bytes(self._name.replace('/', '\\')) + b'\0' +
                struct.pack('<5I', self._mime & 0xFFFFFFFF,
                            self._original_size & 0xFFFFFFFF,
                            self._reserved & 0xFFFFFFFF,
                            self._timestamp & 0xFFFFFFFF,
                            self._data_size & 0xFFFFFFFF))


# --------------------------------------------------------------------------
# DePbo
# --------------------------------------------------------------------------

class DePbo:
    """Open, list, extract and build pbos.

    The object is also the chain of the pbo's entries (GetFirst, GetChain,
    get_table ...).  Messages go to the print callback given to pbo_Open /
    pbo_Extract / pbo_Make; without one, progress is silent and errors go to
    stderr.
    """

    def __init__(self, dll=None) -> None:
        self._dll = dll
        self._entries: List[pbo_entry] = []
        self._properties: List[PboProperty] = []
        self._callback: PrintCallback = None
        self._options = 0
        self._type = 0
        self._header_warning = 0
        self._properties_text = ''
        self._opened_name = ''
        self._opened_date = 0
        self._stored_sha = b''
        self._calculated_sha = b''
        self._was_opened = False
        self._overwrite = False
        self._derap_missing = False
        self._out = None                     # output stream while making
        self._out_name = ''
        self._out_buffer = bytearray()
        self._end_written = False
        self._compress = False
        self._never_compress = _Tokens()     # 'Z' list
        self._may_compress = _Tokens()
        self._may_compress.convert_csv(_ALLOW_COMPRESSION_CSV)
        self._never_compress.convert_csv(_IGNORE_COMPRESSION_CSV)
        self._exclude = _Tokens()
        self._noscramble = _Tokens()
        self._missing: List[Tuple[str, str]] = []
        self._scan_flags = 0
        self._source = ''
        self._target = ''
        self._deadline = 0
        self._total_original = 0
        self._total_stored = 0
        #: Off by default.  When set, pbo_Make packs an already binarised p3d / wrp
        #: the engines cannot read (a format version newer than they know)
        #: unchecked instead of failing; see ``unchecked_models``.
        self.tolerate_unreadable_binaries = False
        #: {ODOL version: count} of the p3ds the last pbo_Make packed unchecked
        self.unchecked_models: Dict[int, int] = {}

    # -- chain interface ---------------------------------------------------

    def AddChain(self, entry: pbo_entry) -> pbo_entry:
        """Append an entry."""
        self._entries.append(entry)
        return entry

    def InsertChain(self, entry: pbo_entry, after: Optional[pbo_entry] = None) -> Optional[pbo_entry]:
        """Insert entry behind ``after`` (at the front when after is None)."""
        if entry is None:
            return None
        if after is None:
            self._entries.insert(0, entry)
        else:
            self._entries.insert(self._index_of(after) + 1, entry)
        return entry

    def GetChain(self, index: int) -> Optional[pbo_entry]:
        """The entry at ``index``, None when out of range."""
        if 0 <= index < len(self._entries):
            return self._entries[index]
        return None

    def GetFirst(self) -> Optional[pbo_entry]:
        """The first entry, None when there are none."""
        return self._entries[0] if self._entries else None

    def get_table(self) -> List[pbo_entry]:
        """All entries in pbo order (the count is the list's length)."""
        return list(self._entries)

    def last_child(self) -> Optional[pbo_entry]:
        """The last entry, None when there are none."""
        return self._entries[-1] if self._entries else None

    def _index_of(self, entry: pbo_entry) -> int:
        for i, e in enumerate(self._entries):
            if e is entry:
                return i
        raise ValueError('entry is not in this pbo')

    # -- small things ------------------------------------------------------

    def Close(self) -> None:
        """Close any file in use and forget the entries."""
        self._close_files()
        self._entries = []

    def ErrorString(self, code: int) -> str:
        """The message for a return code."""
        value = abs(int(code))
        text = _PBO_ERRORS.get(value)
        if text is None:
            text = _GENERIC_ERRORS.get(value, 'dll Unknown Error')
        return text

    def ExitMessage(self, name: str, code: int) -> int:
        """Report a failure ("\\n<name>: DePbo:<text>\\n") and fold it into the
        generic "errors detected" code 11.  0, -1 and 11 pass through.
        """
        if code in (0, -1, 11):
            return code
        self._err('\n%s: DePbo:%s\n' % (name, self.ErrorString(code)))
        return 11

    def GetIO(self):
        """The pbo engine does its own file handling here; a BisFileIO is only
        created on request, for callers that want one.
        """
        io = getattr(self, '_io', None)
        if io is None:
            from .fileio import BisFileIO   # owned by another module
            io = self._io = BisFileIO(self._dll)
        return io

    def pbo_allow_compression_csv(self) -> str:
        """The only files that are ever packed when compression is asked for."""
        return _ALLOW_COMPRESSION_CSV

    def pbo_ignore_compression_csv(self) -> str:
        """The suggested "never pack" list (what makepbo -Z users usually pass)."""
        return _IGNORE_COMPRESSION_CSV

    def pbo_exclude_from_pbo_list(self) -> str:
        """Default list of files that never go into a pbo."""
        return _EXCLUDE_FROM_PBO_LIST

    def pbo_HasPboExt(self, name: PathLike) -> int:
        """1 when the name ends in one of PBO_EXTENSIONS, else 0."""
        ext = _ext(os.fspath(name))
        return 1 if ext and ext[1:].lower() in PBO_EXTENSIONS else 0

    def pbo_fname_is_a_properties_file(self, name: Optional[PathLike]) -> int:
        """1 when the name is one of the properties files, else 0."""
        if not name:
            return 0
        base = _basename(os.fspath(name)).lower()
        return 1 if base in ('$pboprefix$', '$pboprefix$.txt', 'pboprefix.txt') else 0

    def pbo_GetProperty(self, name: Optional[str] = None) -> Optional[PboProperty]:
        """The named header property (case-insensitive), or with no name the
        first one; follow ``.next`` to walk them all.
        """
        if name is None:
            return self._properties[0] if self._properties else None
        low = os.fspath(name).lower()
        for prop in self._properties:
            if prop.name.lower() == low:
                return prop
        return None

    def pbo_ParsePrefixFile(self, path: PathLike) -> int:
        """Read a $PBOPREFIX$ style file into the header properties.  Lines are
        ``name=value[;]``; a first line without '=' is the prefix itself;
        ``//`` starts a comment line.  Returns 1 on success, 0 if the file is
        missing or has no lines at all.
        """
        try:
            return self._parse_prefix_file(os.fspath(path))
        except _ThrowCode:
            return 0

    # -- output ------------------------------------------------------------

    def _say(self, text: str) -> None:
        """Progress: only with a callback."""
        if self._callback is not None:
            self._callback(text)

    def _err(self, text: str) -> None:
        """Errors: callback, else stderr."""
        if self._callback is not None:
            self._callback(text)
        else:
            sys.stderr.write(text.replace('\r', ''))

    def _throw(self, code: int, text: str) -> None:
        self._err(text)
        if code:
            raise _ThrowCode(code)

    def _warning_masks(self) -> Tuple[int, int]:
        shown, fatal = _DEFAULT_WARNING_MASK | _DEFAULT_ERROR_MASK, _DEFAULT_ERROR_MASK
        try:
            flags = self._dll.dll_get_warnings_and_errors()
            shown = int(flags.get_warnings_errors_or_both(3))
            fatal = int(flags.get_warnings_errors_or_both(2))
        except Exception:
            pass
        return shown, fatal

    def _show_warning(self, mask: int, text: str) -> None:
        shown, fatal = self._warning_masks()
        if shown & mask:
            self._err('\n***warning***%s:%s\n' % (self._opened_name, text))
            if fatal & mask:
                self._throw(11, 'this warning is set as an error\n')

    def _warning_only(self, text: str) -> None:
        self._err('\nwarning only%s:%s\n' % (self._opened_name, text))

    def _version_str(self) -> str:
        try:
            text = self._dll.dll_GetVersionStr()
            if isinstance(text, str) and text:
                return text
        except Exception:
            pass
        return DLL_VERSION

    def _engine(self, getter: str):
        """Another engine of the owning BisDLL, or None."""
        if self._dll is None:
            return None
        try:
            return getattr(self._dll, getter)()
        except Exception:
            return None

    def _guard(self, body, where: str) -> int:
        """Run body() translating the internal exceptions into return codes."""
        try:
            return self.ExitMessage(where, body())
        except _Throw as exc:
            return self._thrown(where, str(exc))
        except _ThrowCode as exc:
            return self.ExitMessage(where, exc.code)
        except MemoryError:
            return self.ExitMessage(where, 2)

    def _thrown(self, where: str, text: str) -> int:
        self._err('\n%s: %s\n' % (where, text))
        return 11

    def _close_files(self) -> None:
        if self._out is not None:
            try:
                self._out.close()
            except OSError:
                pass
            self._out = None
        self._type = 0
        self._properties_text = ''

    # -- properties --------------------------------------------------------

    def _prefix(self) -> str:
        prop = self.pbo_GetProperty('prefix')
        return prop.value if prop else ''

    def _relink(self) -> None:
        for a, b in zip(self._properties, self._properties[1:] + [None]):
            a.next = b

    def _set_property(self, name: str, value: str, replace: bool = True) -> None:
        prop = self.pbo_GetProperty(name)
        if prop is not None:
            if replace:
                prop.value = value
            return
        self._properties.append(PboProperty(name, value))
        self._relink()

    def _set_prefix(self, text: Optional[str]) -> None:
        value = _skip_root(text or '')
        if value:
            value = value.replace('/', '\\').rstrip('\\')
        self._set_property('prefix', value)

    def _parse_prefix_file(self, path: str) -> int:
        self._properties = []
        text = _read_text(path)
        if not text:
            return 0
        seen = False
        for line in _text_lines(text):
            if not seen and '=' not in line and not line.startswith('/'):
                line = 'prefix=' + line     # first line only: a bare prefix
            seen = True
            if line.startswith('/'):
                if line[1:2] == '*':
                    self._throw(1, 'only // comments are accepted in $pboprefix file\n')
                if line[1:2] == '/':
                    continue
            if '=' not in line:
                continue
            name, value = line.split('=', 1)
            if '=' in value:
                continue
            name = name.strip(' ')
            semi = value.rfind(';')
            if semi >= 0:
                value = value[:semi]
            if name.lower() == 'prefix' and value.startswith('\\'):
                value = value[1:]
            self._set_property(name, value.strip(' '))
        return 1 if seen else 0

    # ======================================================================
    # reading
    # ======================================================================

    def pbo_Open(self, name: PathLike, options: int = 0, callback: PrintCallback = None) -> int:
        """Load a pbo (name may lack its .pbo/.ifa/.xbo extension) and read its
        header.  options: PboOpenOptions.  Returns 0 on success.  Failures
        (3 not found, 15 unknown header, 23 bad sha - the entries stay
        loaded -, with STRICT also 28 residual bytes / 29 no sha) are
        reported through ExitMessage and come back as 11.
        """
        name = os.fspath(name)
        return self._guard(lambda: self._open(name, int(options), callback), name)

    def _open(self, name: str, options: int, callback: PrintCallback) -> int:
        self._callback = callback
        self.Close()
        self._options = options
        self._properties = []
        self._was_opened = False
        stem = _remove_ext(name) if self.pbo_HasPboExt(name) else name
        path = None
        for ext in PBO_EXTENSIONS:
            candidate = stem + '.' + ext
            if os.path.isfile(candidate):
                path = candidate
                break
        if path is None:
            return 3
        try:
            with open(path, 'rb') as fh:
                data = fh.read()
        except OSError:
            return 3
        self._opened_name = path
        self._opened_date = max(_file_date(path), 0)
        self._properties_text = ("//<'%s' properties via %s's dos tools, dll version %s>\r\n"
                                 % (_basename(path), brand.NAME, self._version_str()))
        result = self._read_header(data, options)
        if result:
            self._err('\n')
        self._describe(options)
        self._was_opened = True
        if result == 23:
            self._err("calculated='%s'\n" % self._calculated_sha.hex().upper())
            self._err("should be= '%s'\n" % self._stored_sha.hex().upper())
            self._warning_only('Bad Sha detected')
            return 23
        if result == 28:
            if options & 0x20:
                return 28
            self._err('%s\r\n' % self.ErrorString(28))
            return 0
        if result == 29:
            if options & 0x20:
                return 29
            self._warning_only('no sha key')
            return 0
        if result:
            self.Close()
            self._was_opened = False
        return result

    def _read_header(self, data: bytes, options: int) -> int:
        self._header_warning = 0
        self._type = 0
        pos = 0
        total = 0
        size = len(data)

        def asciiz() -> str:
            nonlocal pos
            end = data.find(b'\0', pos)
            if end < 0:
                raise _ThrowCode(12)
            text = _to_str(data[pos:end])
            pos = end + 1
            return text

        while True:
            name = asciiz()
            if pos + 20 > size:
                raise _ThrowCode(12)
            mime, original, reserved, stamp, stored = struct.unpack_from('<5I', data, pos)
            pos += 20
            if name:
                stem = _remove_ext(name)
                if '\t' in stem or '*' in stem or '?' in stem:
                    return 15
                if reserved and self._type not in (0x1000, 0x2000):
                    self._header_warning = 2
                if mime == MIME_NONE:
                    if original and original != stored:
                        return 15
                elif mime == MIME_COMPRESSED:
                    if not original:
                        return 15
                elif mime != MIME_ENCRYPTED:
                    return 15
                entry = pbo_entry(self)
                entry._name = name
                entry._mime = mime
                entry._original_size = original
                entry._reserved = reserved
                entry._timestamp = stamp
                entry._data_size = stored
                entry._size = original if mime else stored
                total += stored
                self._entries.append(entry)
                continue
            if (original or reserved or stored or stamp) and not mime & 0xF000:
                self._throw(11, 'starting/ending header has non zero fields\n')
            if mime in (MIME_NONE, MIME_COMPRESSED):
                break
            if mime != MIME_VERSION:
                return 15
            if self._type:
                return 14
            self._type = 0x80
            self._properties = []
            encryption = 0
            while True:
                key = asciiz()
                if not key:
                    break
                value = asciiz()
                self._set_property(key, value, replace=False)
                low = key.lower()
                if low == 'prefix':
                    self._type = 0x100
                elif low == 'encryption':
                    if value.lower() == 'vbs2':
                        kind = 3
                    elif value.lower() == 'vbs2m':
                        kind = 4
                    else:
                        self._say('%s=\r\n' % key)
                        return 15
                    if encryption:
                        return 14
                    encryption = kind
            for prop in self._properties:
                self._properties_text += '%s=%s;\r\n' % (prop.name, prop.value)
            if encryption:
                return 25       # vbs lite (AES) headers are not supported
        data_start = pos
        result = self._check_trailer(data, data_start + total)
        offset = data_start
        for entry in self._entries:
            entry._data = data[offset:offset + entry._data_size]
            offset += entry._data_size
        return result

    def _check_trailer(self, data: bytes, end: int) -> int:
        remaining = len(data) - end
        if remaining <= 0:
            if remaining < 0:
                raise _ThrowCode(12)
            if self._type == 0x100:
                self._header_warning = 29
                return 29
            return 0
        if remaining == 5 and self._type == 0x100:
            self._type = 0x200
            return 0 if data[end] == 0 else 23
        if remaining == 21:
            if self._type == 0x80:
                self._type = 0x10000
            elif self._type == 0x100:
                self._type = 0x400
            elif not self._type & 0xF000:
                self._type = 0x10000
            self._stored_sha = data[end + 1:end + 21]
            self._calculated_sha = hashlib.sha1(data[:end]).digest()
            if data[end] != 0:
                return 23
            return 0 if self._stored_sha == self._calculated_sha else 23
        if not self._header_warning:
            self._header_warning = 28
        return 28

    def _content_kind(self, with_prefix: bool) -> int:
        flags = 0
        for entry in self._entries:
            if '\\' in entry._name:
                continue
            kind = _file_kind(entry._name)
            if kind in (1, 2):
                flags |= 4
            elif kind == 3:
                flags |= 1
            elif kind == 4:
                flags |= 2
        scenario = flags & 3
        if flags & 4:
            code = {0: 4, 1: 5, 2: 6, 3: 5}[scenario]
        else:
            code = {0: 7, 1: 1, 2: 2, 3: 1}[scenario]
        return code + 8 if with_prefix else code

    def _describe(self, options: int) -> None:
        kind_text = ''
        ptype = self._type
        old_style = {1: 'Mission;', 2: 'Campaign;', 4: 'Addon;', 5: 'Mission Addon;',
                     6: 'Campaign Addon;', 7: 'Unknown pbo type (no config or mission);'}
        arma_style = {
            1: 'Mission;', 2: 'Campaign;',
            4: 'Addon without prefix (pboname assumed);',
            5: 'Mission Addon. No prefix (pboname assumed);',
            6: 'Campaign Addon. No prefix (pboname assumed);',
            7: 'Unknown pbo type (no config or mission). No prefix (pboname assumed);',
            9: 'Mission with irrelevant prefix;', 10: 'Campaign with irrelevant prefix;',
            12: 'Addon;', 13: 'Mission Addon;', 14: 'Campaign addon;',
            15: 'Unknown pbo type (no config or mission).;',
        }
        fixed = {
            0x800: 'VBS2 (ebo);',
            0x100: 'Xbox Elite or Arma but missing checksum/sha (possibly a mission.pbo);',
            0x1000: 'VBS2 Lite UK xbo addon;', 0x2000: 'VBS2 Lite US xbo addon;',
            0x4000: 'VBS2M Lite UK mission;', 0x8000: 'VBS2M Lite US mission;',
        }
        if ptype in fixed:
            kind_text = fixed[ptype]
        elif ptype in (0x8, 0x400, 0x10000):
            kind_text = 'Arma ' + arma_style.get(self._content_kind(ptype != 0x10000), '')
        elif ptype == 0x200:
            table = dict(old_style)
            table[7] = 'Unknown Addon (no config);'
            kind_text = 'Elite ' + table.get(self._content_kind(False), '')
        elif ptype == 0x80:
            kind_text = 'Resistance ' + old_style.get(self._content_kind(False), '')
        else:
            kind_text = 'CWC ' + old_style.get(self._content_kind(False), '')
        if kind_text.endswith(';'):
            kind_text += '\r\n'
        self._properties_text += '//PboType=' + kind_text + '//</properties>\r\n'
        self._say('prefix=%s\n====================\n' % (self._prefix() or 'none'))
        if not options & 0x8:
            self._say(self._properties_text)

    def _show_header_warning(self) -> None:
        code = self._header_warning
        if not code:
            return
        if code == 1:
            text = ("Strange values in header: 1st/last entry has non-zero 'UnpackedSize', "
                    "'reserved', or 'SizeOnDisk' field")
        elif code == 2:
            text = 'none zero value in the reserved field of header entries'
        elif code == 28:
            text = self.ErrorString(28)
        elif code == 29:
            text = 'Warning: no shakey on arma prefix'
        else:
            text = 'unknown strange value'
        self._say('%s\n' % text)

    # ======================================================================
    # extracting
    # ======================================================================

    def pbo_Extract(self, name: PathLike, options: int = 0, callback: PrintCallback = None,
                    files: Optional[PathLike] = None, destination: Optional[PathLike] = None) -> int:
        """Extract (or with LIST, list) a pbo, or every pbo found in a folder.

        files        csv of patterns (or a list file) of entries to extract
        destination  folder to extract under.  The tree goes to
                     ``<destination>\\<prefix>`` (or ``<destination>\\<pbo
                     name>`` without a prefix); with no destination to
                     ``<pbo path without ext>[\\<prefix>]``.

        A ``$PBOPREFIX$.txt`` holding the header properties is written next
        to the extracted files.  Returns 0 or 11 after reporting an error
        (0/-1/11 are passed through unreported).
        """
        name = os.fspath(name)
        files = _fspath(files)
        destination = _fspath(destination)
        return self._guard(
            lambda: self._extract(name, int(options), callback, files, destination), name)

    def pbo_ExtractPreOpened(self, options: int = 0, files: Optional[PathLike] = None,
                             destination: Optional[PathLike] = None) -> int:
        """Extract the pbo loaded by pbo_Open (same arguments as pbo_Extract)."""
        files = _fspath(files)
        destination = _fspath(destination)
        return self._guard(
            lambda: self._extract_opened(int(options), destination, files), 'preopened')

    def _find_source(self, name: str) -> Tuple[int, str]:
        """1 + path for a pbo file, 2 for a folder, 0 when there is neither."""
        if os.path.isfile(name):
            return 1, name
        stem, own = name, ''
        for ext in PBO_EXTENSIONS:
            if _ext(name)[1:].lower() == ext:
                own = ext
                stem = _remove_ext(name)
                break
        for ext in PBO_EXTENSIONS:
            if ext != own.lower() and os.path.isfile(stem + '.' + ext):
                return 1, stem + '.' + ext
        return (2, name) if os.path.isdir(name) else (0, name)

    def _extract(self, name: str, options: int, callback: PrintCallback,
                 files: Optional[str], destination: Optional[str]) -> int:
        self._callback = callback
        self.Close()
        kind, path = self._find_source(name)
        if kind == 0:
            return 3
        if kind == 2:
            listing = _list_dir(path.rstrip('\\/') if len(path) > 1 else path)
            if listing is None:
                return 56
            any_pbo = False
            for entry_name, is_dir in listing:
                if is_dir or not self.pbo_HasPboExt(entry_name):
                    continue
                any_pbo = True
                result = self._extract(_join(path, entry_name), options, callback,
                                       files, destination)
                if result:
                    return result
            if not any_pbo:
                self._err("\nfolder `%s' has no pbos to extract.\n" % name)
                return 1
            return 0
        self._err('Opening %s\n' % name)
        bad_sha = False
        result = self._open(path, options, callback)
        if result:
            if result != 23:
                self._close_files()
                return result
            self._show_warning(_WARN_BAD_SHA, 'Bad Sha')
            self._err("Content extracted regardless, but won't process further pbos")
            bad_sha = True
            result = 0
        try:
            if options & 0x4:
                self._list(options)
            else:
                result = self._extract_opened(options, destination, files)
        finally:
            self._close_files()
        if not result and bad_sha:
            result = 23
        return result

    def _list(self, options: int) -> None:
        for entry in self._entries:
            if options & 0x8:
                self._say('%s\r\n' % entry._name)
                continue
            when = _ctime(entry._timestamp)
            if entry._mime:
                line = ('%s:%s: size %d (compressed or encrypted size=%d)'
                        % (entry._name, when, entry._original_size, entry._data_size))
            else:
                line = '%s:%s: size %d' % (entry._name, when, entry._data_size)
            self._say('%s\r\n' % line)
        self._show_header_warning()

    def _extract_opened(self, options: int, destination: Optional[str],
                        files: Optional[str]) -> int:
        self._overwrite = bool(options & 0x80)
        tokens = _Tokens()
        filtered = tokens.convert_csv(files)
        target = _remove_ext(self._opened_name)
        prefix = self._prefix()
        if prefix:
            if destination:
                target = destination
            target = _join(target, prefix.replace('\\', os.sep))
        elif destination:
            target = _join(destination, _stem(self._opened_name))
        if not self._overwrite and os.path.isdir(target):
            self._err('\noutput folder/file exists = %s\n' % target)
            return 59
        if not self._entries:
            return 27
        extracted = False
        for entry in self._entries:
            name = entry._name
            if not name:
                return 36
            if filtered and not tokens.matches(name):
                continue
            self._say('%s' % name)
            if self.pbo_fname_is_a_properties_file(name):
                self._say(' ignoring an erroneous prefix file that was baked into a pbo\r\n')
                continue
            path = _join(target, name.replace('\\', os.sep)).replace('*', 'z')
            if not self._overwrite and os.path.isfile(path):
                self._err('file %s already exists. Will not overwrite it.\n' % path)
                return 57
            result = self._extract_entry(entry, path, options)
            if result:
                return result
            extracted = True
        self._show_header_warning()
        if self._properties:
            if filtered and self.pbo_fname_is_a_properties_file(tokens.items[0]):
                if not extracted:
                    parent = os.path.dirname(target.rstrip('\\/'))
                    if not self._mkdir(parent):
                        return 20
                return self._write_prefix_file(target, options & 0x8)
            if extracted:
                return self._write_prefix_file(target, options & 0x8)
        elif extracted:
            return 0
        self._warning_only('no file(s) to extract')
        return 30 if options & 0x20 else 0

    def _mkdir(self, folder: str) -> bool:
        if not folder or os.path.isdir(folder):
            return True
        try:
            os.makedirs(folder, exist_ok=True)
        except OSError as exc:
            self._err('mkdir:%s\ncannot make folder(s) %s\n' % (folder, exc.strerror))
            return False
        return True

    def _write_prefix_file(self, folder: str, quiet: int) -> int:
        if not quiet:
            self._say("Creating prefix file with prefix='%s'\r\n" % self._prefix())
            self._say('--------------------\r\n')
        path = _join(folder, '$PBOPREFIX$.txt')
        try:
            with open(path, 'wb') as fh:
                fh.write(_to_bytes(self._properties_text))
        except OSError as exc:
            self._err("\ncannot create '%s'\n" % path)
            self._err('cannot create prefix file %s\r\n' % exc.strerror)
            return 3
        return 0

    def _unpack(self, entry: pbo_entry, options: int) -> int:
        """Bring the entry's data into its plain form (unpack, de-rap)."""
        if not entry._data_size:
            return 0
        if entry._mime:
            self._say(' (compressed/encrypted)')
            if entry._mime == MIME_COMPRESSED:
                try:
                    data, _used = lzss_expand(entry.pbe_GetData(), entry._original_size)
                except ValueError as exc:
                    raise _Throw(str(exc)) from None
            elif entry._mime == MIME_ENCRYPTED:
                return 25       # vbs lite (AES) entries are not supported
            else:
                return 15
            entry._set_data(data, MIME_NONE)
        if options & 0x2:
            result = self._derap(entry)
            return 0 if result == 100 else result
        return 0

    def _derap(self, entry: pbo_entry) -> int:
        """Hook: DeRap.drp_DecodeToText(pbo_entry).  100 = not rapified."""
        derap = self._engine('dll_GetDeRap')
        if derap is None:
            self._derap_missing = True
            return 100
        try:
            answer = derap.drp_DecodeToText(entry)
        except (NotImplementedError, AttributeError, TypeError):
            self._derap_missing = True
            return 100
        code, text = 0, None
        if isinstance(answer, tuple):
            code, text = (list(answer) + [None])[:2]
        elif isinstance(answer, (str, bytes)):
            text = answer
        elif isinstance(answer, int):
            code = answer
            text = getattr(derap, 'text', None)
        try:
            derap.drp_set_no_banner(0)
        except Exception:
            pass
        if code:
            if code != 100:
                try:
                    why = derap.ErrorString(code)
                except Exception:
                    why = 'Derap error'
                self._throw(11, '_pbo_debin_rap %s: %s\n' % (entry._name, why))
            return 100
        if text is None:
            return 100
        if isinstance(text, str):
            text = _to_bytes(text)
        entry._set_data(text, MIME_NONE)
        try:
            derap.Close()
        except Exception:
            pass
        if entry.pbe_FileIs() == FileKind.CONFIG_BIN:
            entry._name = _remove_ext(entry._name) + '.cpp'
        return 0

    def _extract_entry(self, entry: pbo_entry, path: str, options: int) -> int:
        out_path = path
        self._derap_missing = False
        if (options & 0x2 and _basename(path).lower() == 'config.bin'
                and self._engine('dll_GetDeRap') is not None):
            out_path = _remove_ext(path) + '.cpp'
            self._say(' (renaming output to config.cpp)')
        self._say('\n')
        stamp = entry._timestamp
        result = self._unpack(entry, options)
        if result:
            return result
        if self._derap_missing:
            out_path = path         # no DeRap engine: the file stays binary
        if not self._mkdir(os.path.dirname(path)):
            return 20
        try:
            with open(out_path, 'wb') as fh:
                fh.write(entry.pbe_GetData()[:entry._size] if entry._data_size else b'')
        except OSError:
            self._err("\ncannot create '%s'\n" % out_path)
            return 6
        stamp = stamp or self._opened_date
        if stamp:
            try:
                os.utime(out_path, (stamp, stamp))
            except (OSError, OverflowError, ValueError):
                return 6
        return 0

    # ======================================================================
    # building
    # ======================================================================

    def pbo_Make(self, folder: PathLike, options: int = 0, callback: PrintCallback = None,
                 prefix: Optional[str] = None, output: Optional[PathLike] = None,
                 no_compress: Optional[PathLike] = None,
                 exclude: Optional[PathLike] = None) -> int:
        """Build a pbo from a folder.

        options      PboMakeOptions (kind of pbo, COMPRESS, NO_BINARISE ...)
        prefix       prefix to use when the folder has no prefix file.  None
                     means "the folder's own path"; makepbo passes "".  The
                     prefix is dropped again for pbos without a config.
        output       pbo to write, with or without extension; an existing
                     folder means "<output>\\<folder name>.pbo".  Default:
                     next to the source folder.
        no_compress  csv (or list file) of files not to pack with COMPRESS;
                     "", "none", "default" mean no extra exclusions.
        exclude      csv (or list file) of files to leave out; replaces
                     pbo_exclude_from_pbo_list().

        Returns 0, or 11 after printing the reason (51 obfuscation refused
        and friends are reported through ExitMessage as well).
        """
        folder = os.fspath(folder)
        output = _fspath(output)
        no_compress = _fspath(no_compress)
        exclude = _fspath(exclude)

        def body() -> int:
            return self._make(folder, int(options), callback, prefix, output,
                              no_compress, exclude)

        try:
            result = self.ExitMessage(folder, body())
        except _Throw as exc:
            self._abort_make()
            self._err('\n%s\n' % exc)
            return 11
        except _ThrowCode as exc:
            self._abort_make()
            return self.ExitMessage('', exc.code)
        except MemoryError:
            self._abort_make()
            return self.ExitMessage('', 2)
        except BaseException:
            # an engine blew up or the user pressed ctrl-c while the data was being
            # written: never leave a half-written pbo behind
            self._abort_make()
            raise
        if result:
            self._abort_make()
        return result

    def _abort_make(self) -> None:
        self._close_files()
        self._delete_target()

    def _delete_target(self) -> None:
        target = self._target
        if not target:
            return
        if self.pbo_HasPboExt(target):
            names = [target]
        else:
            names = [target + '.' + ext for ext in PBO_EXTENSIONS]
        for name in names:
            try:
                os.unlink(name)
            except OSError:
                pass

    def _make(self, folder: str, options: int, callback: PrintCallback,
              prefix: Optional[str], output: Optional[str],
              no_compress: Optional[str], exclude: Optional[str]) -> int:
        self._callback = callback
        self._close_files()
        self._target = ''
        self._opened_name = ''
        if options & 0xF000:
            options = (options & ~0x14) | 0x4
        else:
            options |= 0x14
        if options & 0x8000000:
            subscriber = False
            try:
                subscriber = bool(self._dll.is_subscriber())
            except Exception:
                pass
            if not subscriber:
                return 51
            if not options & 0x20:
                return 52
            if options & 0x80000:
                raise _Throw('you cannot use no prefix if obfuscating\n')
            raise _Throw('obfuscation is not implemented\n')
        self._compress = bool(options & 0x20)
        if self._compress and options & 0xF000:
            raise _Throw('you cannot compress for vbslite\n')
        if options & 0xF000:
            raise _Throw('vbs lite (encrypted) pbos are not implemented\n')
        options &= ~0x20
        self._options = options

        # source folder
        source = folder.rstrip('\\/') if len(folder) > 1 else folder
        kind = _drive_type(source)
        if kind == 0:
            source = _join(os.getcwd(), source)
        elif kind not in (1, 3):
            return 34
        self._source = source

        if not self._exclude.convert_csv(exclude or _EXCLUDE_FROM_PBO_LIST):
            return 60
        self._exclude.add('*.obf')
        self._exclude.add('texheader*.bin')

        self._total_original = self._total_stored = 0
        self._never_compress.clear()
        if no_compress and no_compress.lower() not in ('none', 'default.txt', 'default'):
            self._never_compress.convert_csv(no_compress)

        # where the pbo goes
        if not os.path.isdir(source):
            return 37
        if output:
            if os.path.isdir(output):
                output = _join(output, _basename(source))
            target = output
        else:
            target = source
        if not _stem(target):
            return 20
        self._target = target
        self._delete_target()

        flags = self._scan(source)
        self._scan_flags = flags
        if flags == -1:
            return 22
        if flags & 0x40:
            return 18
        if flags & 0x20:
            return 17
        if flags & 0x10:
            return 16

        self._entries = []
        self._properties = []
        if not self._find_prefix_file(source):
            return 33
        wanted = source if prefix is None else prefix
        existing = self._prefix()
        if existing:
            if not wanted or wanted.lower() != existing.lower():
                self._show_warning(
                    _WARN_PREFIX_OVERRIDE,
                    '$prefix$ contains a different prefix over-ride\nwas %s, override= %s\n'
                    % (wanted, existing))
        else:
            self._set_prefix(wanted)

        self._missing = []
        self.unchecked_models = {}
        self._deadline = int(time.time()) + 86400
        self._noscramble.clear()
        result = self._add_folder(source, False)
        if result:
            return result
        self._err('\n\n')
        for version, count in sorted(self.unchecked_models.items()):
            self._err('%d binarised p3d(s) of ODOL version %d cannot be read by this p3d engine: '
                      'packed unchecked\n' % (count, version))
        if self._missing:
            self._err('Missing File Summary\n')
            for missing, wanted_by in self._missing:
                self._err('missing in %s : %s\n' % (wanted_by, missing))
            return 32
        if not self._entries:
            return 27

        # a prefix only makes sense for something that has a config
        if flags & 2:
            current = self._prefix()
            if (options & 0x80000 and '\\' not in current and
                    _basename(_stem(target)).lower() == _basename(current).lower()):
                self._set_prefix('')
        else:
            self._set_prefix('')

        if not self._create_output(target, options):
            return 44
        self._err('writing header entries..\n')
        result = self._write_header_entries(options)
        if result:
            return result
        self._err('Writing data blocks...\n')
        self._write_data(options)
        self._err('File written to %s\r\n' % self._out_name)
        if self._compress:
            self._say('Overall compression from %d to %d (%2.2f%c reduction)\n'
                      % (self._total_original, self._total_stored, self._reduction(), '%'))
        self._close_files()
        return 0

    def _reduction(self) -> float:
        if not self._total_original:
            return float('nan')
        ratio = _f32(_f32(float(self._total_stored)) / _f32(float(self._total_original)))
        return _f32(100.0 - _f32(ratio * 100.0))

    # -- pass 1: what is in the folder --------------------------------------

    def _is_excluded(self, name: str) -> bool:
        if _file_kind(name) in (1, 2):
            return False
        return self._exclude.matches(name)

    def _scan(self, folder: str) -> int:
        """Flags: 1 mission.sqm, 2 config, 4 textures (texHeaders wanted),
        0x10/0x20/0x40 unbinarised p3d/wrp/rtm.  -1: unreadable."""
        listing = _list_dir(folder)
        if listing is None:
            return -1
        flags = 0
        for name, is_dir in listing:
            path = _join(folder, name)
            if is_dir:
                sub = self._scan(path)
                if sub == -1:
                    return -1
                flags |= sub
                continue
            if self._is_excluded(name):
                continue
            kind = _file_kind(name)
            if kind in (1, 2):
                flags |= 2
            elif kind == 3:
                flags |= 1
            elif kind == 20:
                flags |= 4
            elif kind in (16, 21, 22):
                state = self._unbinarised(kind, path)
                if state == -1:
                    self._err('\n%s\n' % path)
                    return -1
                if state:
                    if kind == 21:
                        if state != 1:
                            self._err('\n%s\n' % path)
                            return -1
                        if self._options & 0x40000:
                            continue
                    self._err('\n%s\n' % path)
                    return {16: 0x40, 21: 0x10, 22: 0x20}[kind]
        return flags

    def _unbinarised(self, kind: int, path: str) -> int:
        """Hook: DeRtm.rtm_UnBinarised / DeP3d.p3d_UnBinarised /
        DeWrp.wrp_UnBinarised (path).  0 when the engine is not there."""
        getter, method = {16: ('dll_GetDeRtm', 'rtm_UnBinarised'),
                          21: ('dll_GetDeP3d', 'p3d_UnBinarised'),
                          22: ('dll_GetDeWrp', 'wrp_UnBinarised')}[kind]
        engine = self._engine(getter)
        if engine is None:
            return 0
        try:
            state = int(getattr(engine, method)(path))
        except (NotImplementedError, AttributeError, TypeError):
            return 0
        if state == -1 and self.tolerate_unreadable_binaries and kind in (21, 22):
            if _signature(path) == (b'ODOL' if kind == 21 else b'OPRW'):
                return 0                    # binarised, in a version the engine does not know
        return state

    # -- prefix ------------------------------------------------------------

    def _find_prefix_file(self, source: str) -> int:
        path = _join(source, 'pboPrefix.txt')
        if not os.path.isfile(path):
            path = _join(source, '$PBOPREFIX$')
        if os.path.isfile(path):
            self._show_warning(_WARN_DEPRECATED_PREFIX_FILE,
                               '$PBOPREFIX$ (no ext) has been deprecated\n'
                               'Use $PBOPREFIX$.txt instead')
        else:
            path = _join(source, '$PBOPREFIX$.txt')
            if not os.path.isfile(path):
                return 1
        self._say('configuring with %s\n' % path)
        return self._parse_prefix_file(path)

    # -- pass 2: load the files ---------------------------------------------

    def _add_folder(self, folder: str, nested: bool) -> int:
        listing = _list_dir(folder)
        if listing is None:
            return 43
        for name, is_dir in listing:
            path = _join(folder, name)
            if not nested and name.lower() in ('noscramble.txt', 'noscramble.lst'):
                nested = True
                self._noscramble.clear()
                for line in _text_lines(_read_text(path) or ''):
                    if line:
                        self._noscramble.add(line[1:] if line.startswith('\\') else line)
                continue
            if self._is_excluded(name):
                self._err('%s :excluded\n' % path)
                continue
            if is_dir:
                result = self._add_folder(path, True)
            else:
                kind = _file_kind(path)
                if kind == 31:
                    self._say('%s :ignored. Created internally\n' % path)
                    continue
                if kind == 54:
                    self._say('%s :processed.\n' % path)
                    continue
                if kind == 55:
                    self._say('%s :ignored. Never added\n' % path)
                    continue
                result = self._add_file(path)
            if result:
                return result
        return 0

    def _insert_sorted(self, entry: pbo_entry) -> None:
        key = _stricmp_key(entry._name)
        for i, other in enumerate(self._entries):
            if key < _stricmp_key(other._name):
                self._entries.insert(i, entry)
                return
        self._entries.append(entry)

    def _add_file(self, path: str) -> int:
        name = path[len(self._source) + 1:]
        self._err('%s:' % name)
        kind = _file_kind(path)
        load_from = path
        temp = None
        lint_only = True
        keep_config = False
        check_rap = True
        try:
            if kind == 1:
                keep_config = bool(self._options & 0x1)
            elif kind == 2:
                state = self._is_rapified(path)
                if state == -1:
                    self._throw(11, 'cannot fopen %s\n' % path)
                check_rap = not state
            elif kind == 12:
                if _basename(path).lower() != 'roadslib.cfg':
                    self._err('ignoring...\n')
                    return 0
                self._err('validating...\n')
                if not self._validate_roads_lib(path):
                    return 53
                check_rap = None
            elif kind == 21:
                self._err('validating...\n')
                result = self._validate_p3d(path)
                if result:
                    return result
                check_rap = None
            elif kind == 22:
                # Hook: a wrp the DeWrp engine reports as unbinarised is
                # validated; pass 1 already refused those, so this only
                # matters when that check was unavailable.
                if self._unbinarised(22, path):
                    self._err('validating...')
                    result = self._validate_wrp(path)
                    if result:
                        return result
                    check_rap = None
            elif kind == 23:
                if not os.path.isfile(path.replace('.fxy', '-01.paa')):
                    self._throw(11, '%s requires -xx.paa files' % path)
                check_rap = False
            elif kind == 26:
                self._err('loading...\n')
                self._check_lip(path)
                check_rap = None

            if check_rap:
                has_rap_ext = self._has_rap_ext(name)
                if has_rap_ext != -1:
                    if has_rap_ext:
                        lint_only = keep_config
                    if has_rap_ext and not lint_only:
                        self._err('compiling...\n')
                    else:
                        self._err('lint checking...\n')
                    temp = _temp_name()
                    result, name = self._rapify(name, path, temp, lint_only)
                    if result == 1:
                        load_from = temp
                    elif result not in (0, 32):
                        return result
                    if result == 0:
                        self._err('loading...\n')
                else:
                    self._err('loading...\n')
            elif check_rap is False:
                self._err('loading...\n')

            entry = pbo_entry(self)
            stamp = entry.pbe_load_entry_from_file(load_from)
            if not stamp or stamp > self._deadline:
                self._err('\n%s has an impossible file date: %s\n'
                          % (load_from, _ctime(stamp) + '\n'))
                return 54
            entry._name = name
            entry._source_name = name
            self._insert_sorted(entry)
            return 0
        finally:
            if temp is not None:
                try:
                    os.unlink(temp)
                except OSError:
                    pass

    def _is_rapified(self, path: str) -> int:
        try:
            with open(path, 'rb') as fh:
                return 1 if fh.read(4) == b'\0raP' else 0
        except OSError:
            return -1

    def _check_lip(self, path: str) -> None:
        stem = _remove_ext(path)
        count = sum(1 for ext in ('wss', 'ogg', 'wav') if os.path.isfile(stem + '.' + ext))
        if count > 1:
            self._throw(11, 'only one sound file type can exist for %s\n' % path)
        if not count:
            self._throw(11, 'no sound file exists adjacent to %s\n' % path)

    def _note_missing(self, owner: str, missing: str, announce: bool = True) -> None:
        owner = _basename(owner)
        if any(m.lower() == missing.lower() for m, _ in self._missing):
            return
        self._missing.append((missing, owner))
        if announce:
            self._err('%s: missing %s\r\n' % (owner, missing))

    # -- hooks into the other engines ----------------------------------------

    @staticmethod
    def _has_rap_ext(name: str) -> int:
        """What Rapify.rap_filename_has_rap_ext answers: 1 = gets rapified
        (mission.sqm, config.cpp, *.rvmat), 0 = lint checked only
        (description.ext, *.bikb, *.fsm, *.bifsm, *.cfg, *.bisurf), -1 = not
        a param file.  Decided here from two fixed name lists."""
        base = _basename(name).lower()
        ext = _ext(base)
        if base == 'description.ext' or ext in ('.bikb', '.fsm', '.bifsm', '.cfg', '.bisurf'):
            return 0
        if base in ('mission.sqm', 'config.cpp') or ext == '.rvmat':
            return 1
        return -1

    def _rapify(self, name: str, path: str, temp: str, lint_only: bool) -> Tuple[int, str]:
        """Hook: Rapify (rap_get_standard_options, rap_CreateMeta,
        rap_get_missing_files, clr_volatiles, rap_Output, ErrorString).

        Returns (code, entry name): 0 = checked, store the file as it is;
        1 = compiled into ``temp`` (config.cpp becomes config.bin);
        32 = references missing files; anything else is an error.  Without
        a working Rapify engine the file is stored unchanged."""
        rap = self._engine('dll_GetRap')
        if rap is None:
            return 0, name
        options = self._options
        try:
            rap_options = int(rap.rap_get_standard_options(0, 1))
            if options & 0x1:
                rap_options |= 0x100
            callback = self._callback if options & 0x40 else None
            code = int(rap.rap_CreateMeta(path, rap_options, callback))
        except (NotImplementedError, AttributeError, TypeError):
            return 0, name
        if code:
            if code != 58:
                try:
                    why = rap.ErrorString(code)
                except Exception:
                    why = 'Rapify error'
                self._throw(11, '%s\n' % why)
            try:
                missing = rap.rap_get_missing_files() or []
            except Exception:
                missing = []
            for item in missing:
                if isinstance(item, (tuple, list)) and len(item) >= 2:
                    what, owner = item[0], item[1]
                else:
                    what, owner = getattr(item, 'name', item), getattr(item, 'value', path)
                self._note_missing(str(owner), str(what), announce=False)
            return 32, name
        if lint_only:
            return 0, name
        if options & 0x200:
            mode = 5
        else:
            mode = 1 if options & 0x1FF08 else 0
        try:
            rap.clr_volatiles()
            if int(rap.rap_Output(temp, mode)):
                return 21, name
        except (NotImplementedError, AttributeError, TypeError):
            return 0, name
        if _basename(name).lower() == 'config.cpp':
            name = _remove_ext(name) + '.bin'
        return 1, name

    def _validate_roads_lib(self, path: str) -> bool:
        """Hook: DeWrp.wrp_validate_roads_lib(path, callback)."""
        wrp = self._engine('dll_GetDeWrp')
        if wrp is None:
            return True
        try:
            return bool(wrp.wrp_validate_roads_lib(path, self._callback))
        except (NotImplementedError, AttributeError, TypeError):
            return True

    def _validate_p3d(self, path: str) -> int:
        """Hook: DeP3d (p3d_Open, p3d_get_property, p3d_GetGenStringFilenames):
        every file a p3d refers to must exist under the drive root."""
        if not self._options & 0x10:
            return 0
        p3d = self._engine('dll_GetDeP3d')
        if p3d is None:
            return 0
        try:
            unknown = self.tolerate_unreadable_binaries and _signature(path) == b'ODOL'
            if unknown:
                code = _silently(p3d, lambda: int(p3d.p3d_Open(path, 1, self._callback)))
            else:
                code = int(p3d.p3d_Open(path, 1, self._callback))
            if code:
                if code in (42, 43):
                    return 0
                if unknown and code != 100:
                    version = _odol_version(path)
                    self.unchecked_models[version] = self.unchecked_models.get(version, 0) + 1
                    return 0
                if code == 100:
                    self._warning_only('p3d format is unknown. File cannot be checked')
                    return 0
                self._err('%s\n' % p3d.ErrorString(code))
                return 39
            which = 1
            klass = p3d.p3d_get_property('class')
            if isinstance(klass, str) and klass.lower() == 'man':
                which = 5
                self._err("p3d property class=man: missing proxies (if any) won't be detected\n")
            names = p3d.p3d_GetGenStringFilenames(which)
        except (NotImplementedError, AttributeError, TypeError):
            return 0
        for ref in self._names(names):
            ref = ref if ref[:1] in ('\\', '/') else '\\' + ref
            if not os.path.isfile(ref.replace('\\', os.sep)):
                self._note_missing(path, ref)
        return 0

    def _validate_wrp(self, path: str) -> int:
        """Hook: DeWrp (wrp_Open, wrp_UnBinarised, wrp_GetFilenames)."""
        if not self._options & 0x10:
            return 0
        wrp = self._engine('dll_GetDeWrp')
        if wrp is None:
            return 0
        try:
            if int(wrp.wrp_Open(path, 1, self._callback)):
                return 42
            names = wrp.wrp_GetFilenames(13)
        except (NotImplementedError, AttributeError, TypeError):
            return 0
        for ref in self._names(names):
            ref = '\\' + ref
            if not os.path.isfile(ref.replace('\\', os.sep)):
                self._note_missing(path, ref)
        return 0

    @staticmethod
    def _names(value) -> List[str]:
        if value is None:
            return []
        if isinstance(value, str):
            return [value]
        try:
            return [str(v) for v in value]
        except TypeError:
            return []

    def _make_tex_headers(self) -> bool:
        """Hook: DeTex.dtx_Create(entries, 2, callback, file, None)
        builds texHeaders.bin when the pbo holds paa/pac textures.  Without
        the engine the pbo is written without one."""
        if not self._scan_flags & 4:
            return True
        self._err('creating a texHeaders.bin...\n')
        tex = self._engine('dll_GetDeTex')
        if tex is None:
            self._err('skipped: no detex module\n')
            return True
        temp = _temp_name()
        try:
            try:
                tex.Close()
                # the DeTex engine takes the textures as (name, content) pairs
                textures = [(entry._name, entry.pbe_GetData()) for entry in self._entries
                            if _file_kind(entry._name) == 20]
                failed = int(tex.dtx_Create(textures, 2, self._callback, temp, None))
            except (NotImplementedError, AttributeError, TypeError):
                self._err('skipped: no detex module\n')
                return True
            if failed:
                self._throw(11, 'failed: detex module found an error in (one or more) paas\n')
            entry = pbo_entry(self)
            entry._name = 'texHeaders.bin'
            if not entry.pbe_load_entry_from_file(temp):
                return False
            self._insert_sorted(entry)
            return True
        finally:
            try:
                os.unlink(temp)
            except OSError:
                pass

    # -- writing -------------------------------------------------------------

    def _write(self, data: bytes) -> None:
        self._out_buffer += data
        self._out.write(data)

    def _write_property(self, name: str, value: str) -> None:
        self._write(_to_bytes(name) + b'\0' + _to_bytes(value) + b'\0')

    def _create_output(self, target: str, options: int) -> bool:
        self._end_written = False
        base = _remove_ext(target) if self.pbo_HasPboExt(target) else target
        selector = options & 0x3800
        if selector == 0x800:
            ext = 'ebo'
        elif selector in (0x1000, 0x2000):
            ext = 'xbo'
        else:
            ext = 'pbo'
        name = base + '.' + ext
        try:
            self._out = open(name, 'w+b')
        except OSError as exc:
            self._err("%s: '%s'\r\n" % (base, exc.strerror))
            return False
        self._out_name = name
        self._opened_name = name
        self._out_buffer = bytearray()
        ptype = options & 0x1FF88
        self._type = ptype
        if ptype == 0x800:
            self._err('/*Creating Vbs style ebo:*/\r\n')
        elif ptype == 0x80:
            self._err('/*Creating Resistance style pbo*/\r\n')
            self._write(b'\0' + struct.pack('<5I', MIME_VERSION, 0, 0, 0, 0))
            self._write_property('product', 'OFP: Resistance')
            self._write_properties()
        elif ptype in (0x8, 0x100, 0x200, 0x400):
            if ptype == 0x100:
                self._err('/*Creating ArmA style no sha1key*/\r\n')
            elif ptype == 0x200:
                self._err('/*Creating Xbox Elite Style Pbo:*/\r\n')
            self._write(b'\0' + struct.pack('<5I', MIME_VERSION, 0, 0, 0, 0))
            prefix = self._prefix()
            if prefix:
                self._err('Prefix = %s\n\n' % prefix)
                self._write_property('prefix', prefix)
            self._write_properties()
        else:
            self._type = 0
            self._err('/*Creating CWC style pbo*/\r\n')
        return True

    def _write_properties(self) -> None:
        self._write_property(brand.NAME, PBO_SIGNATURE)
        has_version = False
        for prop in self._properties:
            if prop.name.lower() in ('prefix', brand.NAME.lower(), 'cfgworlds'):
                continue
            if prop.name.lower() == 'version':
                has_version = True
            self._write_property(prop.name, prop.value)
        if not has_version:
            self._write_property('version', time.strftime('%y%m%d%H'))
        self._write(b'\0')

    def _may_pack(self, entry: pbo_entry) -> bool:
        name = entry._source_name or entry._name
        if not self._may_compress.matches(name):
            return False
        if self._type == 0x8 and _ext(name).lower() == '.rvmat':
            return False
        return not self._never_compress.matches(name)

    def _pack(self, entry: pbo_entry) -> None:
        if not self._may_pack(entry):
            return
        plain = entry.pbe_GetData()
        packed = lzss_compress(plain)
        if len(packed) >= len(plain):
            self._err('%s: compress rejected too small\n' % entry._name)
            return
        entry._set_data(packed, MIME_COMPRESSED)
        entry._original_size = len(plain)
        self._err('%s: compressed\n' % entry._name)

    def _write_header_entries(self, options: int) -> int:
        if not self._make_tex_headers():
            return 58
        self._err('\nwriting pbo header...')
        if self._compress:
            self._err('compressing...\n')
        for entry in self._entries:
            if self._compress:
                self._pack(entry)
            self._total_stored += entry._data_size
            self._total_original += entry._original_size or entry._data_size
            if self._total_stored >= 0x80000000:
                return 55
            self._write(entry._record())
        self._err('\n')
        self._write_end_of_header()
        return 0

    def _write_end_of_header(self) -> None:
        if not self._end_written:
            self._end_written = True
            self._write(b'\0' * 21)

    def _write_data(self, options: int) -> None:
        verbose = options & 0x4
        for entry in self._entries:
            if verbose:
                self._say('.')
            self._write(entry.pbe_GetData())
        if verbose:
            self._say('\r\n')
        self._write_end_of_header()
        ptype = self._type
        if ptype & 0x1FE08 or (ptype & 0x1FF88) == 0x180:
            if (ptype & 0x1FF88) == 0x200:
                if verbose:
                    self._say('Writing elite key\r\n')
                self._write(b'\0' * 5)
            elif not ptype & 0xF000:
                digest = hashlib.sha1(bytes(self._out_buffer)).digest()
                self._write(b'\0' + digest)
                if verbose:
                    self._say("Writing sha '%s'\r\n" % digest.hex().upper())
        self._out.close()
        self._out = None
        self._out_buffer = bytearray()


def _signature(path: str) -> bytes:
    try:
        with open(path, 'rb') as fh:
            return fh.read(4)
    except OSError:
        return b''


def _odol_version(path: str) -> int:
    try:
        with open(path, 'rb') as fh:
            head = fh.read(8)
    except OSError:
        return -1
    return struct.unpack('<I', head[4:8])[0] if len(head) == 8 else -1


def _silently(engine, call):
    """Run ``call()`` with the engine's error text discarded (its return value says it all)."""
    try:
        io = engine.GetIO()
        previous = io.io_get_current_callbackerr()
        io.io_SetErrCallBack(lambda text, *args: True)
    except Exception:
        return call()
    try:
        return call()
    finally:
        io.io_SetErrCallBack(previous)


def _temp_name() -> str:
    fd, name = tempfile.mkstemp(suffix='.tmp', prefix='bisbox')
    os.close(fd)
    return name
