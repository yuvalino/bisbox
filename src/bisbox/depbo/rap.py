"""Rapify / DeRap: config text <-> binarised (raP) config.

The ``Rapify``, ``DeRap`` and ``rap_entry`` classes.

Quick tour for callers::

    rap = Rapify()
    code = rap.rap_CreateMeta('config.cpp', rap.rap_get_standard_options(0, 1))
    if code == 0:
        code = rap.rap_Output('config.bin', RapOutput.ARMA)
    if code:
        print(rap.ErrorString(code))

``rap_CreateMeta`` accepts a file name, a ``pbo_entry`` like object (anything
with ``pbe_GetFilename()`` and ``pbe_GetData()``) or, as a convenience,
``(name, bytes)``.  It also accepts files that are already binarised.
"""

from __future__ import annotations

import enum
import hashlib
import hmac
import os
import struct
import sys
import time
from typing import Callable, List, Optional, Tuple, Union
from . import brand

from . import _preproc as pp
from ._preproc import ERR, RapCode, RapThrow

__all__ = ['rap_entry', 'Rapify', 'DeRap', 'RapOptions', 'RapOutput', 'RapType',
           'RapSeen', 'RapWarning']

PrintCallback = Optional[Callable[[str], bool]]
PathLike = Union[str, 'os.PathLike[str]']

DLL_VERSION = '10.21'
_XBOX_KEY = bytes.fromhex('e1846996a14064492f0445adafdb1828')


class RapOptions(enum.IntFlag):
    """Option bits of ``rap_CreateMeta`` (``rap_get_standard_options``)."""
    OFP = 0
    ARMA = 0x1                  # game selector, only meaningful to rap_Output
    DAYZ = 0x2
    XBOX = 0x4
    CHECK_FILES = 0x10          # verify \\file\\references exist (Rapify -E)
    WARNINGS_ARE_ERRORS = 0x20  # Rapify -W (stored, the lint classes decide)
    NO_EVAL = 0x100             # keep __EVAL/__EXEC text unevaluated
    RENAME_CFGPATCHES = 0x200   # first CfgPatches class := name of the folder
    NO_REBUILD = 0x1000         # lint only: leave units[]/weapons[] alone


class RapOutput(enum.IntEnum):
    """``rap_Output`` type (the low three bits of its int argument)."""
    OFP = 0                     # indexed strings, inline classes
    ARMA = 1
    DAYZ = 2                    # same container as ARMA
    TEXT = 4                    # write ARMA, then turn it back into text
    XBOX = 5                    # ARMA with a 20 byte HMAC-SHA1 signature


class RapType(enum.IntEnum):
    """``rap_entry::rpe_get_type`` values."""
    CLASS = 0
    ARRAY = 2
    EXTERN = 3                  # class X;
    DELETE = 4                  # delete X;
    ARRAY_APPEND = 5            # x[] += {}  (base array not found at build time)
    ARRAY_REMOVE = 10           # x[] -= {}
    STRING = 256
    FLOAT = 257
    INT = 258
    VARIABLE = 260              # @name
    DOUBLE = 261
    INT64 = 262
    ANY = 4096                  # lookup wildcard


class RapSeen(enum.IntFlag):
    """What the parser met (``DeRap::drp_get_source_type`` style bits)."""
    DELETE = 1
    EXTERN_CLASS = 2
    IMPORT = 4
    ARRAY_APPEND = 8
    FROM_BINARY = 16


class RapWarning(enum.IntFlag):
    """warn_and_error_class bits Rapify raises (BisDLL warnings/errors)."""
    MACRO_SEMICOLON = pp.W_MACRO_SEMICOLON
    DEFINE_CASE = pp.W_DEFINE_CASE
    SEPARATOR = pp.W_SEPARATOR
    ACCESS = pp.W_ACCESS
    UNQUOTED = pp.W_UNQUOTED
    CUTSCENES = pp.W_CUTSCENES
    UPPER_CASE = pp.W_UPPER_CASE
    TOWN_NAMES = pp.W_TOWN_NAMES
    DAMAGE = pp.W_DAMAGE


_T_NEW = -1                    # "classify me" marker used when adding values


def _pub(s: Optional[str]) -> Optional[str]:
    """Internal (latin-1 view of the bytes) -> str for the caller."""
    if s is None or s.isascii():
        return s
    try:
        return s.encode('latin-1').decode('utf-8')
    except (UnicodeDecodeError, UnicodeEncodeError):
        return s


def _lat(s) -> str:
    """Caller str / PathLike -> internal representation."""
    if s is None:
        return ''
    if not isinstance(s, str):
        s = os.fspath(s)
    if s.isascii():
        return s
    try:
        return s.encode('utf-8').decode('latin-1')
    except UnicodeError:
        return s


def _ieq(a: str, b: str) -> bool:
    return a.lower() == b.lower()


def _raw(s: str) -> bytes:
    return s.encode('latin-1', 'replace')


def _is_entry(obj) -> bool:
    return hasattr(obj, 'pbe_GetFilename')


# ---------------------------------------------------------------------------
# rap_entry
# ---------------------------------------------------------------------------
class rap_entry:
    """One node of the config tree: class, array, property or array element.

    ``name`` / ``value``: for a class the value is the name of the class it
    inherits from; for a property it is the text of
    the value (numbers keep their source spelling).
    """

    __slots__ = ('_name', '_value', '_type', '_parent', '_children', '_num',
                 '_inherit', '_base')

    def __init__(self, parent: Optional['rap_entry'] = None, type: int = 0,
                 name: Optional[str] = None):
        self._name = name or ''
        self._value = ''
        self._type = type
        self._parent = parent
        self._children: List['rap_entry'] = []
        self._num: Union[int, float] = 0
        self._inherit: Optional['rap_entry'] = None   # resolved while parsing
        self._base: Optional['rap_entry'] = None      # lazy rpe_find_inherited_class

    def __repr__(self) -> str:
        return '<rap_entry %s %r=%r>' % (int(self._type), self._name, self._value)

    # -- internal helpers ---------------------------------------------------
    def _add(self, name: Optional[str], type: int) -> 'rap_entry':
        e = rap_entry(self, type, name)
        self._children.append(e)
        return e

    def _get(self, name: Optional[str], type: int) -> Optional['rap_entry']:
        if name:
            low = name.lower()
            for c in self._children:
                if c._name.lower() == low and (type == RapType.ANY or c._type == type):
                    return c
            return None
        for c in self._children:
            if type == RapType.ANY or c._type == type:
                return c
        return None

    def _of_type(self, type: int) -> List['rap_entry']:
        return [c for c in self._children if c._type == type]

    def _siblings(self) -> List['rap_entry']:
        return self._parent._children if self._parent is not None else [self]

    def _index(self) -> int:
        for i, c in enumerate(self._siblings()):
            if c is self:
                return i
        return -1

    def _set_value_and_type(self, text: str) -> int:
        """Classifies *text* as @variable / float / int / int64 / string."""
        text = text.strip(' ')
        self._value = text
        if text[:1] == '@':
            self._value = text[1:]
            self._type = RapType.VARIABLE
            return self._type
        if pp.is_float(text):
            self._num = pp.c_atof(text)[0]
            self._type = RapType.FLOAT
        elif pp.is_integer(text):
            v, erange = pp.str_atoi(text)
            self._num = v
            if erange:
                v, erange = pp.c_atoll(text)
                self._num = v
                if erange:
                    return -1
                self._type = RapType.INT64
            else:
                self._type = RapType.INT
        else:
            self._type = RapType.STRING
        return self._type

    def _find_at_definition(self, name: str) -> Optional['rap_entry']:
        """Base class lookup used when ``class X: name`` is parsed: classes
        (or ``class name;`` declarations) *before* this one, then whatever the
        enclosing classes inherit, then outwards."""
        e = self
        low = name.lower()
        while True:
            sib = e._siblings()
            idx = e._index()
            for c in reversed(sib[:max(idx, 0)]):
                if c._type in (RapType.CLASS, RapType.EXTERN) and c._name.lower() == low:
                    return c
            p = e._parent
            if p is None:
                return None
            while True:
                base = p._inherit
                if base is None:
                    break
                if base._children:
                    last = base._children[-1]
                    if last._type in (RapType.CLASS, RapType.EXTERN) and last._name.lower() == low:
                        return last
                    r = last._find_at_definition(name)
                    if r is not None:
                        return r
                p = base
            e = e._parent

    def _nearest_class(self, name: str, siblings: bool) -> Optional['rap_entry']:
        if siblings:
            low = name.lower()
            for c in self._siblings():
                if c._type == RapType.CLASS and c._name.lower() == low:
                    return c
        p = self._parent
        if p is None:
            return None
        q = p
        guard = 0
        while guard < 10000:
            base = q._inherited()
            if base is None:
                break
            r = base._get(name, RapType.CLASS)
            if r is not None:
                return r
            q = base
            guard += 1
        return p._nearest_class(name, True)

    def _inherited(self) -> Optional['rap_entry']:
        if self._base is None:
            if not self._value:
                return None
            self._base = self._nearest_class(self._value, not _ieq(self._name, self._value))
        return self._base

    def _has_property(self, name: str) -> bool:
        e: Optional[rap_entry] = self
        guard = 0
        while e is not None and guard < 10000:
            if e._get(name, RapType.ANY) is not None:
                return True
            e = e._inherited()
            guard += 1
        return False

    def _class_in_bases(self, name: str) -> Optional['rap_entry']:
        e: Optional[rap_entry] = self
        guard = 0
        while e is not None and guard < 10000:
            r = e._get(name, RapType.CLASS)
            if r is not None:
                return r
            e = e._inherited()
            guard += 1
        return None

    def _new_class(self, name: str, inherit: str) -> Optional['rap_entry']:
        existing = self._get(name, RapType.CLASS)
        if existing is not None:
            return existing
        cls = self._add(name, RapType.CLASS)
        if inherit:
            cls._value = inherit
            cls._inherit = cls._find_at_definition(inherit)
            if cls._inherit is None:
                return None
        return cls

    # -- public API -----------------------------------------------------------
    def rpe_GetType(self) -> int:
        """The RapType of this entry."""
        return int(self._type)

    def rpe_get_type(self) -> int:
        """The RapType of this entry."""
        return int(self._type)

    def rpe_get_name(self) -> str:
        """The name of this entry."""
        return _pub(self._name)

    def rpe_get_classname(self) -> str:
        """The name of this class."""
        return _pub(self._name)

    def rpe_get_value(self) -> str:
        """The value of this entry as text."""
        return _pub(self._value)

    def rpe_get_inherited_classname(self) -> str:
        """The name of the class this class inherits from."""
        return _pub(self._value)

    def rpe_get_nChildren(self) -> int:
        """The number of children."""
        return len(self._children)

    def rpe_get_parent(self) -> Optional['rap_entry']:
        """The enclosing entry (None for the root)."""
        return self._parent

    def rpe_get_last_child(self) -> Optional['rap_entry']:
        """The last child, None without children."""
        return self._children[-1] if self._children else None

    def rpe_get_entry(self, name: Optional[str] = None, type: int = RapType.ANY) -> Optional['rap_entry']:
        """First child called *name* (any child when empty) of the given type
        (``RapType.ANY`` = 4096 for all types).  Names compare caselessly.
        """
        return self._get(_lat(name), type)

    def rpe_get_class(self, name: Optional[str] = None) -> Optional['rap_entry']:
        """First child class called *name* (any class when empty)."""
        return self._get(_lat(name), RapType.CLASS)

    def rpe_get_array(self, name: Optional[str] = None) -> Optional['rap_entry']:
        """First child array called *name* (any array when empty)."""
        return self._get(_lat(name), RapType.ARRAY)

    def rpe_get_array_contents(self, name: Optional[str] = None,
                               element: Optional[str] = None) -> Optional['rap_entry']:
        """First element of the array called *name* (None when missing or empty)."""
        arr = self._get(_lat(name), RapType.ARRAY)
        if arr is None:
            return None
        return arr._get(_lat(element), RapType.ANY)

    def rpe_get_first_class(self) -> Optional['rap_entry']:
        """The first child class."""
        return self._get(None, RapType.CLASS)

    def rpe_get_first_array(self) -> Optional['rap_entry']:
        """The first child array."""
        return self._get(None, RapType.ARRAY)

    def rpe_get_first_entry(self) -> Optional['rap_entry']:
        """The first child, None without children."""
        return self._children[0] if self._children else None

    def rpe_get_next_class(self) -> Optional['rap_entry']:
        """Next sibling of the same type as this entry."""
        seen = False
        for c in self._siblings():
            if seen and c._type == self._type:
                return c
            if c is self:
                seen = True
        return None

    def rpe_get_next_array(self) -> Optional['rap_entry']:
        """Next sibling of the same type as this entry."""
        return self.rpe_get_next_class()

    def rpe_get_next_entry(self) -> Optional['rap_entry']:
        """Next sibling of any type."""
        sib = self._siblings()
        i = self._index()
        return sib[i + 1] if 0 <= i < len(sib) - 1 else None

    def rpe_get_children(self) -> List['rap_entry']:
        """All children in file order."""
        return list(self._children)

    def rpe_add_class(self, name: str, inherit: Optional[str] = None) -> Optional['rap_entry']:
        """Returns the existing class of that name, else a new one.  None when
        *inherit* is given but cannot be found (the class is still added).
        """
        return self._new_class(_lat(name), _lat(inherit))

    def rpe_add_extern(self, name: str) -> 'rap_entry':
        """Adds the declaration ``class name;``."""
        return self._add(_lat(name), RapType.EXTERN)

    def rpe_find_inherited_class(self) -> Optional['rap_entry']:
        """The class this class inherits from, None when there is none."""
        return self._inherited()

    def rpe_find_nearest_class(self, name: str, siblings: int = 1) -> Optional['rap_entry']:
        """Class *name* as seen from this entry: a sibling (when *siblings*) or one
        reachable through the enclosing classes."""
        return self._nearest_class(_lat(name), bool(siblings))

    def rpe_find_nearest_extern(self, name: str) -> Optional['rap_entry']:
        """Class *name* in this class, its bases, or any enclosing class."""
        name = _lat(name)
        e: Optional[rap_entry] = self
        while e is not None:
            r = e._get(name, RapType.CLASS)
            if r is not None:
                return r
            b = e._inherited()
            guard = 0
            while b is not None and guard < 10000:
                r = b._get(name, RapType.CLASS)
                if r is not None:
                    return r
                b = b._inherited()
                guard += 1
            e = e._parent
        return None

    def rpe_set_value_and_type(self, value: str) -> int:
        """Stores *value* and returns the RapType it was classified as (-1 when
        a number is out of range).
        """
        return int(self._set_value_and_type(_lat(value)))

    def rpe_whoami(self) -> str:
        """``/Outer:Base.Inner.name`` style path of this entry."""
        def walk(e: 'rap_entry') -> str:
            if e._parent is None:
                return e._name + '/'
            s = walk(e._parent) + e._name
            if e._value:
                s += ':' + e._value
            return s + '.'
        s = walk(self)
        if s.endswith('.'):
            s = s[:-1]
        return _pub(s)


# ---------------------------------------------------------------------------
# console / callback plumbing (the slice of BisFileIO Rapify needs)
# ---------------------------------------------------------------------------
class _IO:
    """The small io object a Rapify/DeRap owns."""

    def __init__(self, dll=None):
        self._dll = dll
        self._stdio: PrintCallback = None
        self._err: PrintCallback = None
        self.options = 0

    def io_GetDllParent(self):
        return self._dll

    def io_SetStdioCallBack(self, cb: PrintCallback) -> None:
        """Also becomes the error callback while none has been set."""
        self._stdio = cb
        if self._err is None:
            self._err = cb

    def io_SetErrCallBack(self, cb: PrintCallback) -> None:
        self._err = cb

    def io_get_current_callbackerr(self) -> PrintCallback:
        return self._err

    def io_set_options(self, options: int, _unused: int = 0) -> int:
        self.options = options
        return options

    def io_callback(self, msg: str) -> None:
        if self._stdio is not None:
            self._stdio(_pub(msg.replace('\r', '')))

    def io_callbackerr(self, msg: str) -> None:
        msg = _pub(msg.replace('\r', ''))
        if self._err is not None:
            self._err(msg)
            return
        try:
            sys.stderr.write(msg)
        except UnicodeError:
            sys.stderr.write(msg.encode('ascii', 'replace').decode('ascii'))

    def warning_flags(self) -> Tuple[int, int]:
        dll = self._dll
        getter = getattr(dll, 'dll_get_warnings_and_errors', None) if dll is not None else None
        if getter is not None:
            try:
                wae = getter()
                return (int(wae.get_warnings_errors_or_both(1)), int(wae.get_warnings_errors_or_both(2)))
            except Exception:
                pass
        return pp.load_warning_flags()


def _source(src) -> Tuple[str, Optional[bytes], object]:
    """(file name, data or None, pbo entry or None) for the accepted inputs."""
    if isinstance(src, tuple) and len(src) == 2:
        return _lat(src[0]), bytes(src[1]), None
    if _is_entry(src):
        data = None
        getter = getattr(src, 'pbe_GetData', None)
        if getter is not None:
            data = getter()
        if data is None:
            data = getattr(src, 'data', None)
        return _lat(src.pbe_GetFilename()), (bytes(data) if data is not None else b''), src
    return _lat(src), None, None


def _generic_error(code: int) -> str:
    return {
        0: 'No Error(s)', 1: 'Generic Error', 2: 'Out of memory', 3: 'invalid/faulty file',
        4: "debug trap (you shouldn't see this)", 5: 'Internally generated throw. See stderr for msg',
        6: 'cannot write to file', 7: 'residual bytes in file',
        8: 'the dll recieved an unknown exception trap', 9: 'User cancelled',
        10: 'Warnings are errors', 11: 'Error(s) detected', 12: 'premature EOF',
    }.get(code, 'dll Unknown Error')


_RAP_ERRORS = {
    13: 'unexpected eol', 14: 'bad eval/exec', 15: 'EOF encountered',
    16: "Mismatched quotes or missing ','", 17: 'No raptext_Token', 18: 'Recursive comment /*',
    19: 'extraneous character(s). Expected class, define, or varname',
    20: 'Internal err: No include to uninclude', 21: 'Expected Semicolon OR bad array syntax',
    22: 'Expected comma or brace', 23: 'Expected class name', 24: 'Expected class or array {',
    25: 'Expected Inherit or {', 26: 'Unknown #', 27: 'Unknown #if', 28: 'Unknown #undef label',
    29: 'Expected ]={', 30: 'array[]+= cannot be found', 31: 'define or macro() expansion failed',
    32: 'macro definition is faulty',
    33: 'Expected matching pairs of "..." (...) {...} or [...] during define expansion',
    34: 'Not enough parms in define expansion', 35: '#define altered without an #undef',
    36: 'Cannot include file', 37: 'bad syntax on #include line', 38: '#endif or #else with no #if',
    39: 'Rap: duplicated token or class', 40: 'continuation slash at eof',
    42: 'rap: missing inheritence class(es)',
    43: 'access= anything is bis-only to protect their classes.\r\n'
        'Remove this line, it is no use to you, and deadly to the engine.\r\n'
        'Or, use warnings are errors if you insist',
    44: 'scope or access= is not an integer or out of range',
    46: "Expected ';' or ':' or '{' after classname", 47: 'Damage class not as expected',
    48: 'Spurious ; in array', 49: "Rap: delete keyword not usable in model.cfg's",
    50: 'Rap: rebuild reqaddons failed', 51: 'Rap: quoted filename has extraneous spaces',
    52: 'In arrays, text with spaces  must have quotes', 53: 'Illegal hard drive or root slash',
    54: "trailing ',' in array incompatible with bis tools.",
    55: "drive: specifiers can't be placed in pbo, and have no context in linux servers",
    56: 'No classes have been built', 57: 'Cannot write to file',
    58: '**********missing file(s)***************', 59: 'rap: cannot change drive:',
    60: 'config.cpp uses external classes but has no RequiredAddons to say where they are.',
    61: 'no cfgPatches.AddonName', 62: 'NameOf.wrp not the same as the cfgWorlds.classname',
    63: 'eval/exec has unbinarisable sqX or config.cpp has #__has_includes',
    64: 'there are clutter errors in the config', 65: 'rebuilding units[]= failed',
    66: 'failed to convert rap back to text', 67: 'an error exists in town names',
    68: 'Hash detected outside of quotes', 69: 'config.cpp MUST contain a cfgPatches',
    70: 'required addons has spaces', 72: 'label is not alphanumeric',
    73: "'import' keyword only usable in description.ext",
    74: 'binarised enums at eof are corrupted',
}

_LINT_ONLY_PATTERNS = ('description.ext', '*.bikb', '*.fsm', '*.bifsm', '*.cfg', '*.bisurf')


def _match_list(filename: str, patterns) -> bool:
    name = pp.path_name(filename).lower()
    for pat in patterns:
        pat = pat.lower()
        if pat.startswith('*'):
            if name.endswith(pat[1:]):
                return True
        elif name == pat:
            return True
    return False


# ---------------------------------------------------------------------------
# the engine behind Rapify
# ---------------------------------------------------------------------------
class _Engine:
    def __init__(self, dll=None):
        self.io = _IO(dll)
        self.reader = pp.RapTextReader(self)
        self.root: Optional[rap_entry] = None
        self.options = 0
        self.out_type = 0
        self.enums: List[Tuple[str, int]] = []
        self.missing: List[Tuple[str, str, int]] = []
        self.folders = ''
        self.check_files = 0
        self.was_text = 0
        self.is_rvmat = False
        self.has_externs = 0
        self.last_extern = ''
        self.chained: Optional['Rapify'] = None
        self._flags = (pp.WARNING_DEFAULTS, pp.ERROR_DEFAULTS)

    # -- reader host interface ------------------------------------------------
    def cb(self, msg: str) -> None:
        self.io.io_callback(msg)

    def err(self, msg: str) -> None:
        self.io.io_callbackerr(msg)

    def warn(self, bit: int, msg: str) -> None:
        warnings, errors = self._flags
        if (warnings | errors) & bit:
            self.err('\n***warning***%s:%s\n' % ('', msg))
            if errors & bit:
                self.err('this warning is set as an error\n')
                raise RapCode(11)

    def warn_only(self, msg: str) -> None:
        self.err('\nwarning only%s:%s\n' % ('', msg))

    # -- housekeeping -------------------------------------------------------------
    def close(self) -> None:
        self.root = None
        self.reader.close()
        self.enums = []
        self.missing = []
        self.has_externs = 0

    def unbinarisable(self) -> bool:
        return bool(self.reader.has_exec or self.reader.has_include_test)

    @staticmethod
    def error_text(code: int) -> str:
        return _RAP_ERRORS.get(code & ~ERR) or _generic_error(code)

    def error_string(self, code: int) -> str:
        text = self.error_text(code)
        if code and code != pp.E_MISSING_FILES:
            line = self.reader.line
            if line:
                return 'circa Line %d %s' % (line, text)
            return '%s: %s' % (self.reader.filename, text)
        return text

    # -- rap_CreateMeta ---------------------------------------------------------------
    def create_meta(self, src, options: int, callback: PrintCallback) -> int:
        filename, data, _entry = _source(src)
        self.io.io_SetStdioCallBack(callback)
        self.close()
        self.reader.filename = filename
        self.options = int(options)
        self.io.io_set_options(self.options)
        self._flags = self.io.warning_flags()
        self.was_text = 1
        self.folders = ''

        if data is None:
            data = pp.PathResolver(filename).read(filename)
            if data is None:
                self.err("\ncannot open '%s'\n" % filename)
                self.err('\n%s DeRap:%s\n' % (filename, DeRap._error_string(3)))
                self.err("%s: error created internal meta: '%s'\n" % (filename, DeRap._error_string(3)))
                raise RapCode(11)
        if data[:4] == b'\0raP':
            decoder = _Decoder()
            self.root = rap_entry(None, RapType.CLASS, None)
            code = decoder.decode(data, self.root)
            if code == 0:
                self.was_text = 0
                self.reader.seen = int(RapSeen.FROM_BINARY)
                self.enums = list(decoder.enums)
                return 0
            if code != 100:
                self.err("%s: error created internal meta: '%s'\n" % (filename, DeRap._error_string(code)))
                raise RapCode(11)
            self.close()

        code = self.parse(filename, data)
        if code:
            return code
        if pp.path_name(filename).lower() != 'config.cpp':
            return 0
        patches = self.root._get('cfgPatches', RapType.CLASS)
        if patches is None:
            return pp.E_NO_CFGPATCHES
        patch = patches._get(None, RapType.CLASS)
        if patch is None:
            return pp.E_NO_ADDONNAME
        if self.options & RapOptions.RENAME_CFGPATCHES:
            k = pp.last_slash(filename)
            patch._name = pp.path_stem(filename[:k] if k >= 0 else '')
        if not (self.options & RapOptions.NO_REBUILD):
            return self.rebuild_patches(patch)
        return 0

    def parse(self, filename: str, data: Optional[bytes]) -> int:
        self.folders = ''
        if not self.reader.open(filename, data):
            return 3
        self.check_files = self.options & RapOptions.CHECK_FILES
        self.is_rvmat = False
        kind = pp.file_is(filename)
        if kind == 5:
            self.is_rvmat = True
        elif kind in (3, 4, 6, 17):
            self.check_files = 0
        self.root = rap_entry(None, RapType.CLASS, None)
        code = self.parse_body(self.root, True) & ~ERR
        if not code:
            self.reader.close()
            if self.missing and self.check_files:
                code = pp.E_MISSING_FILES
                self.err('\n%s\n' % self.error_string(code))
                for value, fname, line in self.missing:
                    self.err('%s circa Line %d: %s\n' % (fname, line, value))
                self.err('%s\n' % self.error_string(code))
        return code

    # -- statements ------------------------------------------------------------------
    def check_upper(self, token: str) -> bool:
        if self.reader.defs is None or not pp.all_upper(token):
            return True
        self.warn(pp.W_UPPER_CASE, "file %s: '%s' FULL_UPPER_CASE is the preserve of #defines."
                  % (self.reader.filename, token))
        return False

    def parse_body(self, cls: rap_entry, top: bool) -> int:
        rd = self.reader
        while True:
            v = rd.get_token(0)
            if v == 0:
                if rd.token.lower() == 'enum':
                    if not self.parse_enum():
                        return pp.E_INHERIT | ERR
                else:
                    r = self.statement(cls)
                    if r:
                        return r
                continue
            if v == ord(';'):
                continue
            break
        if v != ord('}'):
            if v == (pp.E_EOF | ERR):
                if not top:
                    last = cls._children[-1] if cls._children else None
                    if last is not None:
                        self.err("Truncated file. Missing one or more};. Error starts near token '%s' : %s\r\n"
                                 % (last._name, last._value))
                    return v
                return 0
            if v & ERR:
                return v
            self.err("unexpected character '%c'\r\n" % v)
            return pp.E_EXTRANEOUS | ERR
        if top:
            return pp.E_EXTRANEOUS | ERR
        r = rd.get_token(0)
        if r & ERR:
            return r
        if r == ord(';'):
            return 0
        self.err('semi colon expected after } at and of class body %s\n' % cls._name)
        raise RapCode(pp.E_SEMICOLON)

    def statement(self, parent: rap_entry) -> int:
        rd = self.reader
        kind = 0
        tok = rd.token
        if tok == 'delete':
            kind = 4
        elif tok == 'class':
            kind = 1
        elif tok == 'import':
            kind = 2
            if pp.file_is(rd.main_filename) != 4:
                return pp.E_IMPORT | ERR
        if kind:
            v = rd.get_token(0)
            if v:
                return v if v & ERR else pp.E_CLASSNAME | ERR
        name = rd.token
        if not pp.all_word(name):
            return pp.E_LABEL | ERR
        if parent._get(name, RapType.ANY) is not None:
            self.err("\nduplicated '%s'\n" % name)
            return pp.E_DUPLICATE | ERR
        self.check_upper(name)
        if kind in (0, 1):
            name = pp.to_utf8(name)
        if kind == 1:
            inherit = ''
            v = rd.get_token(0)
            if v == ord(':'):
                v = rd.get_token(0)
                if v:
                    return v if v & ERR else pp.E_CLASSNAME | ERR
                self.check_upper(rd.token)
                inherit = pp.to_utf8(rd.token)
                v = rd.get_token(0)
                if v != ord('{'):
                    return v if v & ERR else pp.E_ARRAY_BRACE | ERR
            elif v == ord(';'):
                rd.seen |= RapSeen.EXTERN_CLASS
                self.last_extern = name
                self.has_externs = 1
                parent._add(name, RapType.EXTERN)
                return 0
            elif v != ord('{'):
                return v if v & ERR else pp.E_AFTER_CLASSNAME | ERR
            cls = parent._new_class(name, inherit)
            if cls is None:
                self.err("inherit class '%s' does not exist\n" % inherit)
                return pp.E_MISSING_INHERIT | ERR
            return self.parse_body(cls, False)
        if kind == 2:
            rd.seen |= RapSeen.IMPORT
            parent._add(name, RapType.EXTERN)
            v = rd.get_token(0)
            if v == 0:
                if rd.token != 'from':
                    return pp.E_SEMICOLON | ERR
                v = rd.get_token(0)
                if v == 0:
                    parent._add(rd.token, RapType.EXTERN)
                    v = rd.get_token(0)
            if v == ord(';'):
                return 0
            return v if v & ERR else pp.E_SEMICOLON | ERR
        if kind == 4:
            rd.seen |= RapSeen.DELETE
            parent._add(name, RapType.DELETE)
            if pp.file_is(rd.main_filename) == 12:
                return pp.E_DELETE_MODELCFG | ERR
            v = rd.get_token(0)
            if v == ord(';'):
                return 0
            return v if v & ERR else pp.E_SEMICOLON | ERR
        return self.parse_property(parent, name)

    def parse_property(self, parent: rap_entry, name: str) -> int:
        rd = self.reader
        v = rd.get_token(0)
        if v & ERR:
            return v
        if v != ord('='):
            if v == ord('['):
                return self.parse_array(parent, name)
            return pp.E_ARRAY_SYNTAX | ERR
        ent = parent._add(name, _T_NEW)
        s = ''
        in_quote = False
        stringized = False
        while True:
            v = rd.get_token(8)
            if v & ERR:
                return v
            if v:
                c = chr(v)
                if v == 1:
                    stringized = True
                    c = '"'
                elif c == '"':
                    in_quote = not in_quote
                elif c == ';':
                    if not in_quote:
                        if stringized:
                            s += '"'
                        r = self.set_value(ent, s)
                        if r == (pp.E_DRIVE | ERR):
                            self.err("Illegal drive or root slash in '%s=%s'\n" % (ent._name, ent._value))
                        return r
                elif c == '}' and not in_quote and not stringized:
                    self.warn(pp.W_UNQUOTED,
                              "string has unquoted spaces or missing semi colon. '%s=%s'\n" % (name, s))
                s += c
            else:
                s += rd.token
            if rd.peek() == ' ':
                s += ' '

    def set_value(self, ent: rap_entry, text: str) -> int:
        v = text
        if v[:1] == '!':
            if pp.is_integer(v[1:]):
                v = '0' if pp.str_atoi(v[1:])[0] else '1'
        elif v.lower() == 'true':
            v = '1'
        elif v.lower() == 'false':
            v = '0'
        is_scope = ent._name.lower() == 'scope'
        if is_scope:
            t = v
            if t[:1] == '"':
                t = t[1:]
                k = t.rfind('"')
                if k >= 0:
                    t = t[:k]
            v = {'private': '0', 'protected': '1', 'public': '2'}.get(t.lower(), v)
        typ = ent._set_value_and_type(v)
        if typ == -1:
            self.err('Cannot convert %s= %s\n' % (ent._name, v))
            raise RapThrow('rap conversion error')
        if typ in (RapType.STRING, RapType.VARIABLE):
            ent._value = self.unquote(ent._value)
        elif is_scope:
            return 0 if (typ == RapType.INT and 0 <= pp.str_atoi(ent._value)[0] <= 2) else pp.E_SCOPE | ERR
        if ent._name.lower() == 'access':
            if not (typ == RapType.INT and 0 <= pp.str_atoi(ent._value)[0] <= 3):
                return pp.E_SCOPE | ERR
            fname = self.reader.main_filename
            if fname[:1] in ('\\', '/'):
                fname = fname[1:]
            if fname[:3].lower() not in ('ca\\', 'a3\\', 'dz\\'):
                self.warn(pp.W_ACCESS, '%s\r\n' % self.error_string(pp.E_ACCESS))
            return 0
        if _match_list(ent._value, ('*.tga', '*.png')):
            ent._value = pp.replace_ext(ent._value, 'paa')
        r = self.check_file_ref(ent)
        if r == pp.E_MISSING_FILES:
            self.missing.append((ent._value, self.reader.filename, self.reader.line))
            r = 0
        return r

    @staticmethod
    def unquote(v: str) -> str:
        """Drops the quotes of a string value, ``""`` becomes one quote."""
        if v[:1] != '"':
            return v
        if v == '""':
            return ''
        out = []
        i = 0
        n = len(v)
        while i < n:
            c = v[i]
            if c == '"':
                if v[i + 1:i + 2] == '"':
                    out.append('"')
                    i += 2
                else:
                    i += 1
                continue
            out.append(c)
            i += 1
        return ''.join(out)

    # -- file reference checks ---------------------------------------------------------
    def check_file_ref(self, ent: rap_entry) -> int:
        v = ent._value
        if not self.check_files or '\\' not in v or '%' in v or '@' in v:
            return 0
        k = v.find("'")
        two_single = k >= 0 and v.find("'", k + 1) >= 0
        if '"' not in v and not two_single:
            if ':' in v:
                if v[1:2] != ':':
                    return 0
                self.err("%s\nAuto fixing %s.\n The engine does not use drive\\: specifiers. "
                         "This 'file' would not be found\n" % (ent._name, v))
                v = v[2 + (1 if self.is_rvmat else 0):]
                ent._value = v
            if self.is_rvmat and v[:1] == "'":
                self.err('%s\nAuto fixing %s.\n contents of rvmats do not use a root slash\n' % (ent._name, v))
                v = v[1:]
                ent._value = v
            return self.check_one_file(v)
        for q in ("'", '"'):
            i = 0
            while i < len(v):
                a = v.find(q, i)
                if a < 0:
                    break
                b = v.find(q, a + 1)
                if b < 0:
                    return 0
                inner = v[a + 1:b]
                if not (q == '"' and "'" in inner) and '\\' in inner:
                    r = self.check_one_file(inner)
                    if r:
                        return r
                i = b + 1
        return 0

    def check_one_file(self, path: str) -> int:
        res = self.reader.resolver
        dt = pp.drive_type(path)
        if dt and (dt != 1 or self.is_rvmat):
            return pp.E_DRIVE | ERR
        full = path if pp.is_slash(path[:1] or 'x') else '\\' + path
        last = path[path.rfind('\\') + 1:]
        if last[:1] == 'n':
            k = last.find('.')
            if not (k >= 0 and pp.is_alpha_us(last[k + 1:k + 2])):
                return 0
        if path[:1] == ' ':
            return pp.E_FILENAME_SPACES | ERR
        if res.is_dir(full):
            self.folders += full + ','
            return 0
        if self.folders or not self.file_missing(full):
            return 0
        if '.' in full:
            return pp.E_MISSING_FILES
        folder = pp.path_folder(full)
        prefix = (pp.path_name(full) + '.').lower()
        for name in res.listdir(folder):
            if name.lower().startswith(prefix) and res.is_file(folder + '\\' + name):
                return 0
        return pp.E_MISSING_FILES

    def file_missing(self, full: str) -> bool:
        """True when *full* is missing; paa <-> tga/png stand in for each other."""
        res = self.reader.resolver
        if res.is_file(full):
            return False
        kind = pp.file_is(full)
        if kind == 20:
            if res.is_file(pp.replace_ext(full, 'tga')):
                return False
            return not res.is_file(pp.replace_ext(full, 'png'))
        if kind == 24:
            return not res.is_file(pp.replace_ext(full, 'paa'))
        return True

    # -- arrays ------------------------------------------------------------------------
    def add_value(self, arr: rap_entry, text: str) -> int:
        ent = arr._add(None, _T_NEW)
        r = self.set_value(ent, text)
        if r == (pp.E_DRIVE | ERR):
            raise RapThrow("Illegal drive or root slash in array[]. '%s'\n" % text)
        return r

    def copy_array(self, src: rap_entry, dst: rap_entry) -> None:
        for e in src._children:
            if e._type == RapType.ARRAY:
                self.copy_array(e, dst._add(None, RapType.ARRAY))
            elif e._type == RapType.STRING:
                self.add_value(dst, '"%s"' % e._value)
            else:
                self.add_value(dst, e._value)

    def parse_array(self, parent: rap_entry, name: str) -> int:
        rd = self.reader
        if rd.peek() != ']':
            return pp.E_ARRAY_SYNTAX | ERR
        rd.get_token(0)
        arr = parent._add(name, RapType.ARRAY)
        op = 0
        v = rd.get_token(0)
        if v in (ord('+'), ord('-')):
            rd.seen |= RapSeen.ARRAY_APPEND
            op = v
            if rd.peek() != '=':
                return pp.E_ARRAY_SYNTAX | ERR
            rd.get_token(0)
        elif v != ord('='):
            return v if v & ERR else pp.E_ARRAY_SYNTAX | ERR
        rd.peek()
        v = rd.get_token(0)
        if v != ord('{'):
            return v if v & ERR else pp.E_ARRAY_BRACE | ERR
        if op == ord('+'):
            found = False
            base = parent._inherited()
            guard = 0
            while base is not None and guard < 10000:
                src = base._get(name, RapType.ARRAY)
                if src is not None:
                    self.copy_array(src, arr)
                    found = True
                base = base._inherited()
                guard += 1
                if found:
                    break
            if not found:
                arr._type = RapType.ARRAY_APPEND
        elif op == ord('-'):
            arr._type = RapType.ARRAY_REMOVE
        r = self.parse_array_body(arr, False)
        if r:
            return r
        if parent._name.lower() == 'damage' and name.lower() == 'mat':
            self.check_damage(parent)
        return 0

    def check_damage(self, damage: rap_entry) -> None:
        for arr in damage._of_type(RapType.ARRAY):
            if arr._name.lower() == 'tex':
                continue
            if arr._name.lower() != 'mat':
                self.warn(pp.W_DAMAGE, 'class damage.mat not found\n')
            if len(arr._children) % 3:
                self.warn(pp.W_DAMAGE, 'class damage.mat must have groups of three rvmats\n')
            for e in arr._children:
                v = e._value
                if pp.path_ext(v).lower() != '.rvmat':
                    self.warn(pp.W_DAMAGE, '%s\nclass damage.mat is not an rvmat file\n' % v)
                if pp.is_slash(v[:1] or 'x'):
                    self.warn(pp.W_DAMAGE, '%s\nclass damage.rvmats removed leading slash\n' % v)

    def parse_array_body(self, arr: rap_entry, nested: bool) -> int:
        rd = self.reader
        s = ''
        after_comma = False
        quoted = False
        while True:
            v = rd.get_token(0)
            if v == 0:
                if quoted:
                    return pp.E_COMMA_BRACE | ERR
                t = rd.token
                if t[:1] != '"':
                    s += t
                    if rd.peek() == ' ':
                        s += ' '
                    continue
                if s != '':
                    return pp.E_QUOTES | ERR
                s = pp.to_utf8(t)
                quoted = True
                continue
            if v == ord(','):
                s = s.strip()
                quoted = False
                if after_comma or s != '':
                    r = self.add_value(arr, s)
                    if r:
                        return r
                    s = ''
                after_comma = True
                continue
            if v == ord(';'):
                return pp.E_SPURIOUS_SEMI | ERR
            if v == ord('{'):
                if quoted:
                    return pp.E_COMMA_BRACE | ERR
                after_comma = False
                r = self.parse_array_body(arr._add(None, RapType.ARRAY), True)
                if r:
                    return r
                continue
            if v == ord('}'):
                break
            if v & ERR:
                return v
            if quoted:
                return pp.E_COMMA_BRACE | ERR
            s += chr(v)
            if rd.peek() == ' ':
                s += ' '
        s = s.strip()
        if s != '':
            if s[-1] == ',':
                return pp.E_TRAILING_COMMA | ERR
            r = self.add_value(arr, s)
            if r:
                return r
        if nested:
            return 0
        v = rd.get_token(0)
        if v == ord(';'):
            return 0
        return v if v & ERR else pp.E_SEMICOLON | ERR

    # -- enum { a, b = 3 }; ----------------------------------------------------------------
    def parse_enum(self) -> bool:
        rd = self.reader
        v = rd.get_token(0)
        if v == 0:
            v = rd.get_token(0)
        if v != ord('{'):
            return False
        state = 0
        counter = 0
        negative = False
        name = ''
        while True:
            if state in (0, 2):
                v = rd.get_token(0)
                if v:
                    if state == 0:
                        return False
                    if v == ord(','):
                        self.enums.append(('', counter))
                        counter += 1
                        continue
                    if v != ord('}'):
                        return False
                    break
                name = rd.token
                v = rd.get_token(0)
                if v == ord(','):
                    self.enums.append((name, counter))
                    counter += 1
                    state = 2
                elif v == ord('='):
                    state = 4
                elif v == ord('}'):
                    self.enums.append((name, counter))
                    break
                else:
                    return False
            elif state == 3:
                v = rd.get_token(0)
                if v == ord(','):
                    self.enums.append((name, counter))
                    counter += 1
                    state = 2
                elif v == ord('}'):
                    self.enums.append((name, counter))
                    break
                else:
                    return False
            else:
                v = rd.get_token(0)
                if v:
                    if v != ord('-') or negative:
                        return False
                    negative = True
                else:
                    txt = ('-' + rd.token) if negative else rd.token
                    negative = False
                    if not pp.is_integer(txt):
                        return False
                    counter = pp.str_atoi(txt)[0]
                    state = 3
        return rd.get_token(0) == ord(';')

    # -- CfgPatches housekeeping ---------------------------------------------------------------
    def rebuild_patches(self, patch: rap_entry) -> int:
        if self.unbinarisable():
            return 0
        self.cb('<rebuilding units[]= and friends>...\n')
        if self.has_externs:
            found = False
            sib = patch._siblings()
            for c in sib[max(patch._index(), 0):]:
                if c._type != RapType.CLASS:
                    continue
                arr = c._get('RequiredAddons', RapType.ARRAY)
                if arr is not None and arr._children:
                    found = True
                    break
            if not found:
                self.err('\nclass %s;\n' % self.last_extern)
                return pp.E_NO_REQADDONS
        for section, arrname in (('cfgVehicles', 'units'), ('cfgWeapons', 'weapons'),
                                 ('cfgMagazines', 'magazines'), ('cfgAmmo', 'ammo')):
            if not self.rebuild_list(patch, section, arrname):
                return pp.E_UNITS
        return self.rebuild_worlds(patch)

    def rebuild_list(self, patch: rap_entry, section: str, arrname: str) -> bool:
        """units[] etc. := the scope 2 classes of the matching Cfg section."""
        is_ammo = section == 'cfgAmmo'
        arr = patch._get(arrname, RapType.ARRAY)
        sec = self.root._get(section, RapType.CLASS)
        changed = False
        if arr is None:
            if sec is None and section in ('cfgAmmo', 'cfgMagazines'):
                return True
            changed = True
            arr = patch._add(arrname, RapType.ARRAY)
        if sec is not None:
            known = {e._value.lower() for e in arr._children}
            classes = sec._of_type(RapType.CLASS)
            for cls in classes:
                if not is_ammo:
                    e = cls._get('scope', RapType.ANY) or cls._get('scopeCurator', RapType.ANY)
                    if e is None or e._value[:1] != '2':
                        continue
                low = cls._name.lower()
                if low not in known:
                    known.add(low)
                    changed = True
                    if self.add_value(arr, cls._name):
                        self.err('A fault occured while trying to add class %s from %s to %s[]=\n'
                                 % (cls._name, section, arrname))
                        return False
            names = {c._name.lower() for c in classes}
            lows = [e._value.lower() for e in arr._children]
            if len(set(lows)) != len(lows):
                changed = True          # duplicates are noticed, not removed
            kept = [e for e in arr._children if e._value.lower() in names]
            if len(kept) != len(arr._children):
                changed = True
            arr._children = kept
        elif arr._children:
            arr._children = []
            changed = True
        if changed:
            self.err('cfgPatches.%s.%s[]= has been altered\n' % (patch._name, arrname))
        return True

    def rebuild_worlds(self, patch: rap_entry) -> int:
        worlds = self.root._get('cfgWorlds', RapType.CLASS)
        if worlds is None:
            return 0
        self.err('\n<rebuilding cfgworlds>\n')
        world_list = self.root._get('cfgWorldList', RapType.CLASS)
        if world_list is not None:
            world_list._children = []
        arr = patch._add('worlds', RapType.ARRAY)
        for cls in worlds._of_type(RapType.CLASS):
            e = cls._get('worldName', RapType.ANY)
            if e is None:
                continue
            wrp = pp.path_stem(e._value)
            if not wrp:
                continue
            if wrp.lower() != cls._name.lower():
                self.err("\nwrp name '%s' is not same as classname '%s'\r\n" % (wrp, cls._name))
                return pp.E_WRPNAME
            if world_list is None:
                world_list = self.root._new_class('cfgWorldList', '')
            world_list._new_class(wrp, '')
            self.add_value(arr, wrp)
            if cls._get('minTreesInForestSquare', RapType.ANY) is None:
                self.err("\n'minTreesInForestSquare' is not stated in the cfgWorlds config\n")
                return pp.E_CLUTTER
            if cls._get('minRocksInRockSquare', RapType.ANY) is None:
                self.err("\n'minRocksInRockSquare' is not stated in the cfgWorlds config\n")
                return pp.E_CLUTTER
            cut = cls._get('cutscenes', RapType.ARRAY)
            if cut is not None and cut._children:
                self.warn(pp.W_CUTSCENES, 'do not put cutscenes in your pbo, you condemn your map to '
                                          'working only with these units available')
            if not self.check_clutter(cls):
                return pp.E_CLUTTER
            if not self.check_town_names(cls):
                return pp.E_TOWNS
        return 0

    def check_town_names(self, world: rap_entry) -> bool:
        names = world._class_in_bases('names')
        if names is None:
            return True
        self.err('<Checking town names>\n')
        if (len(names._children) - 1) & 0xFFFFFFFF <= 3:
            self.warn(pp.W_TOWN_NAMES, '\nthe names class requires a minimum of five locations\n')
        for cls in names._of_type(RapType.CLASS):
            for prop in _TOWN_PROPERTIES:
                if not cls._has_property(prop):
                    self.err('\nclass %s is missing a %s property\n' % (cls._name, prop))
                    return False
        return True

    def check_clutter(self, world: rap_entry) -> bool:
        surfaces = self.root._get('cfgSurfaces', RapType.CLASS)
        chars = self.root._get('Cfgsurfacecharacters', RapType.CLASS)
        clutter = world._class_in_bases('clutter')
        if surfaces is None or chars is None or clutter is None:
            return True
        self.err('<Checking cfgSurfaces and clutter>\n')
        entries = [surfaces] + surfaces._siblings()[surfaces._index() + 1:]
        for s in entries:
            files = s._get('files', RapType.ANY)
            if files is not None:
                for other in entries:
                    if other is s:
                        continue
                    of = other._get('files', RapType.ANY)
                    if of is not None and of._value.lower() == files._value.lower():
                        self.err('CfgSurfaces.%s files= is duplicated in %s\n' % (s._name, other._name))
                        return False
            ch = s._get('character', RapType.ANY)
            if ch is None or not ch._value or ch._value.lower() == 'empty':
                continue
            cname = ch._value
            cc = None
            for c in chars._children:
                if c._name.lower() == cname.lower():
                    cc = c
                    break
            if cc is None:
                self.err('\ncfgSurfaces.%s.%s has no class in Cfgsurfacecharacters\n' % (s._name, cname))
                return False
            prob = cc._get('probability', RapType.ARRAY)
            if prob is None or not prob._children:
                self.err('CfgSurfacecharacters.%s has no probability array\n' % cname)
                return False
            names = cc._get('names', RapType.ARRAY)
            if names is None or not names._children:
                self.err('CfgSurfacecharacters.%s has no names array\n' % cname)
                return False
            total = 0.0
            for p in prob._children:
                total = pp.f32(total + pp.f32(pp.c_atof(p._value)[0]))
            if len(prob._children) != len(names._children):
                self.err('%s: probability and names arrays are different sizes\n' % cname)
                return False
            total = pp.f32(total - 0.001)
            if total > 1.0:
                self.err('%s: sumof probabilities exceed 1.0. is %f\n' % (cname, total))
                return False
            for n in names._children:
                if not any(c._name.lower() == n._value.lower() for c in clutter._children):
                    self.err('\nCfgSurfaceCharacters.%s.names[]={...,%s,...}; has no clutter class\n'
                             % (cname, n._value))
                    return False
        self.cb('</end clutter>\n')
        return True

    # -- rap_Output -------------------------------------------------------------------------------
    def binarise(self, out_type: int) -> bytes:
        self.out_type = out_type
        if out_type == RapOutput.OFP:
            return _write_ofp(self.root, self.enums)
        return _write_arma(self.root, self.enums, out_type == RapOutput.XBOX)

    def output(self, filename: str, flags: int) -> int:
        out_type = flags & 7
        if self.unbinarisable():
            return pp.E_UNBINARISABLE
        if self.root is None:
            return pp.E_NO_CLASSES
        back_to_text = False
        if out_type == RapOutput.TEXT:
            out_type = RapOutput.ARMA
            back_to_text = bool(self.was_text)
        blob = self.binarise(out_type)
        try:
            with open(pp.PathResolver(filename).real(filename), 'wb') as fh:
                fh.write(blob)
        except OSError:
            if not pp.drive_type(filename):
                self.err('(%s)\\' % pp.getcwd_bs())
            self.err('%s\r\n' % filename)
            return pp.E_WRITE
        if back_to_text:
            derap = DeRap(self.io.io_GetDllParent())
            derap.GetIO().io_SetErrCallBack(self.io.io_get_current_callbackerr())
            code, _text = derap.drp_DecodeToText(_pub(filename))
            if code:
                self.err('%s\n' % derap.ErrorString(code))
                return pp.E_BACK_TO_TEXT
            if not derap.drp_WriteDecodedText(_pub(filename), 1):
                return pp.E_BACK_TO_TEXT
        return 0


_TOWN_PROPERTIES = ('name', 'position', 'type', 'radiusA', 'radiusB')


# ---------------------------------------------------------------------------
# binary writers
# ---------------------------------------------------------------------------
def _compressed(n: int) -> bytes:
    out = bytearray()
    while n >= 0x80:
        out.append((n & 0x7F) | 0x80)
        n >>= 7
    out.append(n)
    return bytes(out)


def _asciiz(s: str) -> bytes:
    return _raw(s) + b'\0'


def _value_bytes(e: rap_entry, string) -> bytes:
    t = e._type
    if t == RapType.FLOAT:
        try:
            return struct.pack('<f', e._num)
        except (OverflowError, struct.error):
            return struct.pack('<f', float('inf') if e._num > 0 else float('-inf'))
    if t == RapType.INT:
        return struct.pack('<I', int(e._num) & 0xFFFFFFFF)
    if t == RapType.DOUBLE:
        return struct.pack('<d', float(e._num))
    if t == RapType.INT64:
        return struct.pack('<Q', int(e._num) & 0xFFFFFFFFFFFFFFFF)
    if t in (RapType.STRING, RapType.VARIABLE):
        return string(e._value)
    return b''


def _write_array(out: bytearray, arr: rap_entry, string) -> None:
    out += _compressed(len(arr._children))
    for e in arr._children:
        if e._type == RapType.ARRAY:
            out.append(3)
            _write_array(out, e, string)
        else:
            out.append(e._type & 0xFF)
            out += _value_bytes(e, string)


def _write_entry(out: bytearray, e: rap_entry, string, on_class) -> None:
    t = e._type
    if t == RapType.CLASS:
        out.append(0)
        out += string(e._name)
        on_class(e)
    elif t == RapType.ARRAY:
        out.append(2)
        out += string(e._name)
        _write_array(out, e, string)
    elif t in (RapType.EXTERN, RapType.DELETE):
        out.append(int(t))
        out += string(e._name)
    elif t in (RapType.ARRAY_APPEND, RapType.ARRAY_REMOVE):
        out.append(5)
        out += struct.pack('<I', 1 if t == RapType.ARRAY_APPEND else 2)
        out += string(e._name)
        _write_array(out, e, string)
    elif t > 0 and t & 0x100:
        out.append(1)
        out.append(t & 0xFF)
        out += string(e._name)
        out += _value_bytes(e, string)
    else:
        raise RapThrow('Bad type in binarise rap file\n')


def _write_enums(out: bytearray, enums) -> None:
    out += struct.pack('<I', len(enums))
    for name, value in enums:
        out += _asciiz(name)
        out += struct.pack('<I', value & 0xFFFFFFFF)


def _write_arma(root: rap_entry, enums, signed: bool) -> bytes:
    """\\0raP [signature] 0 8 <enum offset>, class bodies depth first.

    A body is: base class name, entry count, entries, then the offset just
    past everything belonging to the class.  A class entry only stores the
    offset of its body, which follows its parent's.
    """
    out = bytearray(b'\0raP')
    if signed:
        out += b'\0' * 20
    out += struct.pack('<II', 0, 8)
    enum_slot = len(out)
    out += b'\0\0\0\0'

    def body(cls: rap_entry) -> None:
        out.extend(_asciiz(cls._value))
        out.extend(_compressed(len(cls._children)))
        slots: List[Tuple[int, rap_entry]] = []

        def on_class(child: rap_entry) -> None:
            slots.append((len(out), child))
            out.extend(b'\0\0\0\0')

        for e in cls._children:
            _write_entry(out, e, _asciiz, on_class)
        end_slot = len(out)
        out.extend(b'\0\0\0\0')
        for pos, child in slots:
            struct.pack_into('<I', out, pos, len(out))
            body(child)
        struct.pack_into('<I', out, end_slot, len(out))

    body(root)
    struct.pack_into('<I', out, enum_slot, len(out))
    _write_enums(out, enums)
    if signed:
        out[4:24] = hmac.new(_XBOX_KEY, bytes(out[24:]), hashlib.sha1).digest()
    return bytes(out)


def _write_ofp(root: rap_entry, enums) -> bytes:
    """\\0raP 04 00 00, classes inline, every string through an index table."""
    out = bytearray(b'\0raP\x04\0\0')
    table: List[str] = []

    def string(s: str) -> bytes:
        try:
            return _compressed(table.index(s))
        except ValueError:
            table.append(s)
            return _compressed(len(table) - 1) + _asciiz(s)

    def on_class(cls: rap_entry) -> None:
        out.extend(_asciiz(cls._value))
        out.extend(_compressed(len(cls._children)))
        for e in cls._children:
            _write_entry(out, e, string, on_class)

    _write_entry(out, root, string, on_class)
    _write_enums(out, enums)
    return bytes(out)


# ---------------------------------------------------------------------------
# Rapify
# ---------------------------------------------------------------------------
class Rapify:
    """Text config -> meta tree -> binarised config.

    ``Rapify(dll=None)``: ``dll`` is the owning ``BisDLL`` (optional).
    """

    def __init__(self, dll=None):
        self._dll = dll
        self._e = _Engine(dll)
        self._file_iter = 0
        self._file_class: Optional[rap_entry] = None

    # -- plumbing -------------------------------------------------------------
    def Close(self) -> None:
        """Drops the meta tree and what was collected with it."""
        self._e.close()

    def GetIO(self) -> _IO:
        """A small object offering io_SetStdioCallBack / io_SetErrCallBack /
        io_callbackerr (errors go to stderr unless an err callback is set).
        """
        return self._e.io

    def ErrorString(self, code: int) -> str:
        """Message for a return code, prefixed with ``circa Line N`` while the
        failing file is still open.
        """
        return _pub(self._e.error_string(int(code)))

    def ExitMessage(self, filename: str, code: int) -> int:
        """Prints ``\\n<filename> Rapify:<error text>\\n`` for error codes; returns the code."""
        if code < 100 and code not in (0, -1, 11):
            self._e.err('\n%s Rapify:%s\n' % (_lat(filename), self._e.error_string(code)))
        return code

    def _guard(self, filename: str, fn) -> int:
        try:
            return self.ExitMessage(filename, fn())
        except RapThrow as exc:
            self._e.err('\n%s: %s\n' % (_lat(filename), exc))
            return 11
        except RapCode as exc:
            return self.ExitMessage(filename, exc.code)
        except RecursionError:
            return self.ExitMessage(filename, 8)

    # -- meta ---------------------------------------------------------------------
    def rap_get_standard_options(self, game: int = 0, rebuild: int = 0) -> int:
        """ARMA | CHECK_FILES, plus NO_REBUILD unless *rebuild* is non zero.
        *game* is ignored.
        """
        return 0x11 if rebuild else 0x1011

    def rap_filename_has_rap_ext(self, filename: PathLike) -> int:
        """0 for files that can only be lint checked (description.ext, *.bikb,
        *.fsm, *.bifsm, *.cfg, *.bisurf), 1 for files that are binarised
        (mission.sqm, config.cpp, *.rvmat), -1 otherwise.
        """
        name = _lat(filename)
        if _match_list(name, _LINT_ONLY_PATTERNS):
            return 0
        return 1 if _match_list(name, ('mission.sqm', 'config.cpp', '*.rvmat')) else -1

    def rap_CreateMeta(self, source, options: int = 0x1011, callback: PrintCallback = None) -> int:
        """Parses (or, for an already binarised file, decodes) *source* into the
        meta tree.  *options* are RapOptions bits, *callback* receives the
        noisy trace.  Returns 0 or an error code (see ErrorString).
        """
        filename = _source(source)[0]
        return self._guard(filename, lambda: self._e.create_meta(source, options, callback))

    def rap_Output(self, dest, flags: int = RapOutput.ARMA) -> int:
        """Writes the meta tree as a raP file.  The low three bits of *flags*
        select the flavour (RapOutput).  Given a pbo_entry like object the
        ARMA binary is stored in its ``data`` attribute and the meta closed.
        """
        if _is_entry(dest):
            def to_entry() -> int:
                code = 0
                if self._e.unbinarisable():
                    code = pp.E_UNBINARISABLE
                elif self._e.root is None:
                    code = pp.E_NO_CLASSES
                if code:
                    self._e.err('%s\n' % self._e.error_string(code))
                    raise RapCode(11)
                blob = self._e.binarise(RapOutput.ARMA)
                self.Close()
                try:
                    dest.data = blob
                except AttributeError:
                    return 11
                return 0
            return self._guard(dest.pbe_GetFilename(), to_entry)
        filename = _lat(dest)
        return self._guard(filename, lambda: self._e.output(filename, int(flags)))

    def rap_Binarise(self, flags: int = RapOutput.ARMA) -> bytes:
        """The raP image rap_Output would write."""
        if self._e.root is None:
            raise ValueError(self._e.error_text(pp.E_NO_CLASSES))
        kind = int(flags) & 7
        return self._e.binarise(RapOutput.ARMA if kind == RapOutput.TEXT else kind)

    def rap_get_first(self) -> Optional[rap_entry]:
        """The (nameless) root class, None before a successful rap_CreateMeta."""
        return self._e.root

    def rap_get_class(self, name: Optional[str] = None) -> Optional[rap_entry]:
        """Top level class called *name* (the first class when empty)."""
        root = self._e.root
        return root._get(_lat(name), RapType.CLASS) if root is not None else None

    def rap_get_entry(self, name: Optional[str] = None) -> Optional[rap_entry]:
        """Top level entry called *name* (the first entry when empty)."""
        root = self._e.root
        return root._get(_lat(name), RapType.ANY) if root is not None else None

    def rap_add_class(self, name: str, inherit: Optional[str] = None) -> Optional[rap_entry]:
        """Adds a top level class (see :meth:`rap_entry.rpe_add_class`)."""
        root = self._e.root
        return root.rpe_add_class(name, inherit) if root is not None else None

    def rap_add_array_variable(self, array: rap_entry, value: str) -> int:
        """Appends *value* (config syntax: quote strings) to *array*."""
        return self._e.add_value(array, _lat(value))

    def rap_find_property(self, name: str) -> None:
        """Not implemented: always returns None."""
        return None

    def rap_get_missing_files(self) -> List[Tuple[str, str, int]]:
        """``(missing reference, file it was found in, line)`` tuples."""
        return [(_pub(v), _pub(f), line) for v, f, line in self._e.missing]

    def GetFilenames(self, first: int = 0) -> Optional[str]:
        """Iterates the files an rvmat depends on: surfaceInfo, nextPass, then
        every Stage texture that is not procedural.  Pass a non zero *first*
        to restart; returns None when exhausted.
        """
        root = self._e.root
        if root is None:
            return None
        if first:
            self._file_iter = 0
        while True:
            state = self._file_iter
            if state == 0:
                self._file_iter = 1
                e = root._get('surfaceInfo', RapType.ANY)
                if e is not None:
                    self._file_entry = e
                    return _pub(e._value)
            elif state == 1:
                self._file_iter = 2
                e = root._get('nextPass', RapType.ANY)
                if e is not None:
                    self._file_entry = e
                    return _pub(e._value)
            elif state == 2:
                self._file_iter = 3
                self._file_class = root._get(None, RapType.CLASS)
            else:
                cls = self._file_class
                while cls is not None:
                    e = cls._get('texture', RapType.ANY)
                    cls = cls.rpe_get_next_class()
                    self._file_class = cls
                    if e is not None and e._value[:1] != '#':
                        self._file_entry = e
                        return _pub(e._value)
                return None

    def SetFilename(self, name: str) -> bool:
        """Replaces the file name GetFilenames returned last."""
        e = getattr(self, '_file_entry', None)
        if e is None:
            return False
        e._value = _lat(name)
        return True

    def rap_get_seen(self) -> int:
        """RapSeen bits of the last parse."""
        return int(self._e.reader.seen)

    def rap_get_enums(self) -> List[Tuple[str, int]]:
        """``enum {}`` members of the last parse."""
        return [(_pub(n), v) for n, v in self._e.enums]

    def clr_volatiles(self) -> None:
        """Forgets that __EXEC / #if __has_include made the config unbinarisable."""
        self._e.reader.has_include_test = 0
        self._e.reader.has_exec = 0

    # -- chained raps (model.cfg inheritance across folders) ---------------------------
    def get_chained_rap(self) -> Optional['Rapify']:
        """The Rapify of the parent folder's model.cfg, if any."""
        return self._e.chained

    def set_chained_rap(self, rap: Optional['Rapify']) -> Optional['Rapify']:
        """Sets the Rapify of the parent folder's model.cfg and returns it."""
        self._e.chained = rap
        return rap

    def getset_chained_rap(self, rap: Optional['Rapify'] = None) -> Optional['Rapify']:
        """Sets the chained Rapify when one is given; returns the current one."""
        if rap is not None:
            self._e.chained = rap
        return self._e.chained

    # -- model.cfg --------------------------------------------------------------------
    def rap_test_model_cfg(self, filename: PathLike, unused: int = 0, callback: PrintCallback = None) -> bool:
        """*filename* (rooted at the drive root) is a model.cfg, or a
        ``<model>.cfg`` which is only looked at when its p3d/rtm exists.
        Every model.cfg from the root down to that folder is parsed and
        chained, then ``class X;`` references, skeletons (paired bones,
        known parents, skeletonInherit) and sectionsInherit are verified.
        Returns False on the first problem (reported via the err callback).
        """
        return _ModelCfgTester(self).run(_lat(filename), callback)


class _ModelCfgTester:
    def __init__(self, owner: Rapify):
        self.owner = owner
        self.io = owner.GetIO()
        self.raps: List[Rapify] = []
        self.res = pp.PathResolver()

    def err(self, msg: str) -> None:
        self.io.io_callbackerr(msg)

    def run(self, filename: str, callback: PrintCallback) -> bool:
        path = filename if filename[:1] == '\\' else '\\' + filename
        self.res = pp.PathResolver(filename if pp.drive_type(filename) == 3 else '')
        if pp.path_name(path).lower() != 'model.cfg':
            if not (self.res.is_file(pp.replace_ext(path, 'p3d'))
                    or self.res.is_file(pp.replace_ext(path, 'rtm'))):
                return True
        self.err('testing chain for %s\n' % path)
        pos: Optional[int] = 0
        while True:
            if pos is not None:
                cfg = '%s\\model.cfg' % path[:pos]
                pos += 1
            else:
                cfg = path
            if self.res.is_file(cfg):
                self.err('\tverifying %s\n' % cfg)
                rap = Rapify(self.owner._dll)
                if self.raps:
                    rap.set_chained_rap(self.raps[-1])
                self.raps.append(rap)
                rap.GetIO().io_SetErrCallBack(self.io.io_get_current_callbackerr())
                options = rap.rap_get_standard_options(0, 0)
                if (rap.rap_CreateMeta(_pub(cfg), options, callback)
                        or not self.check_externs(rap, rap.rap_get_first())
                        or not self.check_skeletons(rap)
                        or not self.check_models(rap)):
                    return False
            if cfg.lower() == path.lower():
                return True
            if pos is not None:
                k = path.find('\\', pos)
                pos = k if k >= 0 else None

    # ``class X;`` must exist in a model.cfg higher up
    def check_externs(self, rap: Rapify, cls: rap_entry) -> bool:
        for e in cls._children:
            if e._type == RapType.CLASS:
                if not self.check_externs(rap, e):
                    return False
            elif e._type == RapType.EXTERN:
                if not self.find_in_chain(rap, e._name):
                    return False
        return True

    def find_in_chain(self, rap: Rapify, name: str) -> bool:
        while True:
            rap = rap.get_chained_rap()
            if rap is None:
                self.err('class %s; does not exist\n' % name)
                return False
            if self.has_class(rap.rap_get_first(), name):
                return True

    def has_class(self, cls: rap_entry, name: str) -> bool:
        for e in cls._children:
            if e._type == RapType.CLASS:
                if e._name.lower() == name.lower() or self.has_class(e, name):
                    return True
        return False

    def bone_name(self, skel: str, e: rap_entry) -> Optional[str]:
        if e._type == RapType.STRING:
            return e._value
        self.err('%s.%s is not a string\n' % (skel, e._value))
        return None

    @staticmethod
    def from_first_class(parent: rap_entry) -> List[rap_entry]:
        first = parent._get(None, RapType.CLASS)
        return parent._children[first._index():] if first is not None else []

    def check_skeletons(self, rap: Rapify) -> bool:
        skels = rap.rap_get_class('CfgSkeletons')
        if skels is None:
            return True
        for skel in self.from_first_class(skels):
            name = skel._name
            arr = skel._get('skeletonBones', RapType.ARRAY)
            if arr is None:
                continue
            bones = arr._children
            if len(bones) & 1:
                self.err('%s has unpaired bones\n' % name)
                return False
            for i in range(0, len(bones), 2):
                bone = self.bone_name(name, bones[i])
                if bone is None:
                    return False
                if not bone:
                    self.err('%s cannot have a blank parent bone\n' % name)
                    return False
                parent = self.bone_name(name, bones[i + 1])
                if parent is None:
                    return False
                if bone.lower() == parent.lower():
                    self.err('linked bone name cannot be same as parent %s.%s,%s\n' % (name, bone, parent))
                    return False
                for j in range(i + 2, len(bones), 2):
                    if bones[j]._value.lower() == bone.lower():
                        self.err("class %s: %s,%s\n%s,%s found duplicated parent '%s'\n"
                                 % (name, bone, parent, bones[j]._value, bones[j + 1]._value, bone))
                        return False
                if parent:
                    r = self.find_bone(rap, skel, parent)
                    if r == -1:
                        return False
                    if not r:
                        self.err("class %s: %s,%s '%s' not found\n" % (name, bone, parent, parent))
                        return False
        return True

    def find_bone(self, rap: Rapify, skel: rap_entry, bone: str, depth: int = 0) -> int:
        """1 found, 0 not found, -1 error already reported."""
        if depth > 200:
            return -1
        arr = skel._get('skeletonBones', RapType.ARRAY)
        if arr is not None:
            for i in range(0, len(arr._children) - 1, 2):
                if arr._children[i]._value.lower() == bone.lower():
                    return 1
        inh = skel._get('skeletonInherit', RapType.ANY)
        if inh is None or not inh._value:
            return 0
        base = inh._value
        if base.lower() == skel._name.lower():
            self.err("skeletonInherit %s cannot inherit it's own skeleton!!!\n" % base)
            return -1
        local = skel._parent._get(base, RapType.CLASS) if skel._parent is not None else None
        if local is not None:
            r = self.find_bone(rap, local, bone, depth + 1)
            if r:
                return r
        found = False
        chained = rap.get_chained_rap()
        while chained is not None:
            skels = chained.rap_get_class('CfgSkeletons')
            if skels is not None:
                for cand in self.from_first_class(skels):
                    if cand._name.lower() == base.lower():
                        found = True
                        r = self.find_bone(chained, cand, bone, depth + 1)
                        if r:
                            return r
                        break
            chained = chained.get_chained_rap()
        if not found:
            self.err('linked bone %s is missing a parent\n' % bone)
            return -1
        return 0

    def check_models(self, rap: Rapify) -> bool:
        models = rap.rap_get_class('CfgModels')
        if models is None:
            return True
        for model in self.from_first_class(models):
            wanted = None
            for e in model._children:
                if e._name.lower() == 'sectionsinherit' and e._value:
                    wanted = e._value
                    break
            if wanted is None:
                continue
            for other in models._children:
                if other._name.lower() == model._name.lower():
                    break
                if other._name.lower() == wanted.lower():
                    return True
            self.err("\nthere is no 'class %s' for %s.sectionsInherit to inherit from\n" % (wanted, model._name))
            return False
        return True


# ---------------------------------------------------------------------------
# DeRap
# ---------------------------------------------------------------------------
def _float_text(v: float) -> str:
    if v != v or v in (float('inf'), float('-inf')):
        return repr(v)
    return '%f' % v


class _Decoder:
    """Reads a raP image into a rap_entry tree."""

    def __init__(self):
        self.kind = 0              # 0 OFP, 1 ARMA, 5 XBOX
        self.enums: List[Tuple[str, int]] = []
        self.source_type = 0
        self.data = b''
        self.pos = 0
        self.table = {}

    # -- primitive readers ---------------------------------------------------
    def remaining(self) -> int:
        return len(self.data) - self.pos

    def unpack(self, fmt: str):
        n = struct.calcsize(fmt)
        if self.pos < 0 or self.pos + n > len(self.data):
            raise RapCode(12)
        v = struct.unpack_from(fmt, self.data, self.pos)[0]
        self.pos += n
        return v

    def byte(self) -> int:
        return self.unpack('<B')

    def u32(self) -> int:
        return self.unpack('<I')

    def asciiz(self) -> str:
        k = self.data.find(b'\0', self.pos) if self.pos >= 0 else -1
        if k < 0:
            raise RapCode(12)
        s = self.data[self.pos:k].decode('latin-1')
        self.pos = k + 1
        return s

    def compressed(self) -> int:
        v = 0
        shift = 0
        while True:
            b = self.byte()
            v += (b & 0x7F) << shift
            if not b & 0x80:
                return v
            shift += 7

    def string(self) -> str:
        if self.kind:
            return self.asciiz()
        idx = self.compressed()
        if idx not in self.table:
            self.table[idx] = self.asciiz()
        return self.table[idx]

    # -- structure ---------------------------------------------------------------
    def header(self) -> int:
        d = self.data
        self.kind = 0
        if len(d) < 7 or d[:4] != b'\0raP':
            return 100
        if d[4:7] == b'\x04\0\0':
            self.pos = 7
            return 0
        self.kind = 1
        marker = struct.pack('<II', 0, 8)
        if d[4:12] == marker:
            self.pos = 12
            return 0
        self.kind = 5
        if len(d) - 4 < 20:
            return 100
        if hmac.new(_XBOX_KEY, d[24:], hashlib.sha1).digest() != d[4:24]:
            return 17
        if d[24:32] == marker:
            self.pos = 32
            return 0
        return 100

    def decode(self, data: bytes, root: rap_entry) -> int:
        self.data = data
        self.table = {}
        self.enums = []
        self.source_type = 0
        code = self.header()
        if code:
            return code
        if not self.kind:
            return self.entry(root, top=True)
        enum_off = self.u32()
        body = self.pos
        self.pos = enum_off
        if not self.read_enums():
            return 7
        self.pos = body
        return self.class_body(root)

    def read_enums(self) -> bool:
        if self.remaining() <= 0:
            return True
        count = self.u32()
        while count:
            count -= 1
            if self.remaining() <= 0:
                return False
            name = self.asciiz()
            self.enums.append((name, self.unpack('<i')))
        return self.remaining() == 0

    def class_body(self, cls: rap_entry) -> int:
        inherit = self.asciiz()
        if inherit:
            cls._value = inherit
        count = self.compressed()
        while count:
            count -= 1
            code = self.entry(cls)
            if code:
                return code
        return 0

    def entry(self, parent: rap_entry, top: bool = False) -> int:
        kind = self.byte()
        if kind == 0:
            name = self.string()
            if top:
                cls = parent
                cls._name = name
            else:
                cls = parent._get(name, RapType.CLASS) or parent._add(name, RapType.CLASS)
            if self.kind:
                offset = self.u32()
                back = self.pos
                self.pos = offset
                code = self.class_body(cls)
                self.pos = back
                return code
            return self.class_body(cls)
        if kind == 1:
            return self.value(parent, named=True)
        if kind == 2:
            return self.array(parent, RapType.ARRAY)
        if kind == 3:
            parent._add(self.asciiz(), RapType.EXTERN)
            return 0
        if kind == 4:
            parent._add(self.asciiz(), RapType.DELETE)
            return 0
        if kind == 5:
            flag = self.u32()
            self.source_type |= 8
            return self.array(parent, RapType.ARRAY_REMOVE if flag == 2 else RapType.ARRAY_APPEND)
        return 13

    def array(self, parent: rap_entry, typ: int) -> int:
        name = self.string()
        if not name:
            return 14
        count = self.compressed()
        arr = parent._add(name, typ)
        while count:
            count -= 1
            code = self.value(arr, named=False)
            if code:
                return code
        return 0

    def value(self, parent: rap_entry, named: bool) -> int:
        sub = self.byte() | 0x100
        name = None
        if named:
            name = self.string()
            if not name:
                return 16
        if sub in (RapType.STRING, RapType.VARIABLE):
            parent._add(name, sub)._value = self.string()
        elif sub == RapType.FLOAT:
            e = parent._add(name, sub)
            e._num = self.unpack('<f')
            e._value = _float_text(e._num)
        elif sub == RapType.INT:
            e = parent._add(name, sub)
            e._num = self.unpack('<i')
            e._value = '%d' % e._num
        elif sub == 259:
            if named:
                return 15
            arr = parent._add(None, RapType.ARRAY)
            count = self.compressed()
            while count:
                count -= 1
                code = self.value(arr, named=False)
                if code:
                    return code
        elif sub == RapType.DOUBLE:
            e = parent._add(name, sub)
            e._num = self.unpack('<d')
            e._value = _float_text(e._num)
        elif sub == RapType.INT64:
            e = parent._add(name, sub)
            e._num = self.unpack('<q')
            e._value = '%d' % e._num
        else:
            return 13
        return 0


def _quote(s: str) -> str:
    out = ['"']
    for c in s:
        if c == '\n':
            out.append('" \\n "')
        elif c == '"':
            out.append('""')
        else:
            out.append(c)
    out.append('"')
    return ''.join(out)


class _TextWriter:
    """rap_entry tree -> config text in DeRap's layout."""

    def __init__(self, kind: int, enums, tab: str = '\t'):
        self.kind = kind
        self.enum_names = {n.lower() for n, _v in enums}
        self.tab = tab
        self.out: List[str] = []

    def put(self, indent: int, text: str) -> None:
        if indent < 0:
            self.out.append('//')
        elif indent:
            self.out.append(self.tab * indent)
        self.out.append(text)

    def scalar(self, e: rap_entry, name: Optional[str]) -> bool:
        """Appends the value; True when the terminating ';' is already there."""
        t = e._type
        if t == RapType.FLOAT:
            self.out.append(pp.float_to_str(e._num, False))
        elif t in (RapType.INT, RapType.INT64):
            self.out.append('%d' % e._num)
        elif t == RapType.DOUBLE:
            self.out.append(pp.double_to_str(e._num))
        elif t == RapType.VARIABLE:
            self.out.append('@')
            self.out.append(_quote(e._value))
        else:
            v = e._value
            if name is not None and name.lower() == 'scope' and v.lower() in ('protected', 'public', 'private'):
                self.out.append(v)
                self.out.append(';\r\n')
                return True
            self.out.append(v if v.lower() in self.enum_names else _quote(v))
        return False

    def elements(self, arr: rap_entry) -> None:
        first = True
        for e in arr._children:
            if not first:
                self.out.append(',')
            first = False
            if e._type == RapType.ARRAY:
                self.out.append('{')
                self.elements(e)
                self.out.append('}')
            else:
                self.scalar(e, None)

    def entry(self, e: rap_entry, indent: int) -> None:
        t = e._type
        if t == RapType.CLASS:
            if self.kind:
                self.put(indent, 'class %s' % e._name)
                if e._value:
                    self.out.append(': %s' % e._value)
                if e._children:
                    self.out.append('\r\n')
                    self.put(indent, '{\r\n')
                    for c in e._children:
                        self.entry(c, indent + 1)
                    self.put(indent, '};\r\n')
                else:
                    self.out.append('{};\r\n')
            else:
                if e._value:
                    self.put(indent, 'class %s: %s {' % (e._name, e._value))
                else:
                    self.put(indent, 'class %s {' % e._name)
                if e._children:
                    self.out.append('\r\n')
                    for c in e._children:
                        self.entry(c, indent + 1)
                    self.put(indent, '};\r\n')
                else:
                    self.out.append('};\r\n')
        elif t == RapType.EXTERN:
            self.put(indent, 'class %s;\r\n' % e._name)
        elif t == RapType.DELETE:
            self.put(indent, 'delete %s;\r\n' % e._name)
        elif t in (RapType.ARRAY, RapType.ARRAY_APPEND, RapType.ARRAY_REMOVE):
            op = {RapType.ARRAY_APPEND: '+=', RapType.ARRAY_REMOVE: '-='}.get(t, '=')
            self.put(indent, '%s[] %s' % (e._name, op))
            self.out.append(' {')
            self.elements(e)
            self.out.append('};\r\n')
        else:
            self.put(indent, '%s = ' % e._name)
            if not self.scalar(e, e._name):
                self.out.append(';\r\n')


class DeRap:
    """Binarised config -> text or meta tree.

    ``DeRap(dll=None)``: ``dll`` is the owning ``BisDLL`` (optional).
    """

    def __init__(self, dll=None):
        self._dll = dll
        self._io = _IO(dll)
        self._dec = _Decoder()
        self._text = ''
        self._no_banner = False
        self._root: Optional[rap_entry] = None

    def Close(self) -> None:
        """Forgets the decoded tree."""
        self._dec = _Decoder()
        self._root = None

    def GetIO(self) -> _IO:
        """The io object: io_SetStdioCallBack / io_SetErrCallBack / io_callbackerr."""
        return self._io

    @staticmethod
    def _error_string(code: int) -> str:
        return {
            13: 'Unknown Type. binarised file is corrupted.',
            14: 'ArrayName expected for array. binarised file is corrupted.',
            15: 'Embedded arrays cannot have names. binarised file is corrupted.',
            16: 'Missing name for var=. binarised file is corrupted.',
            17: 'xbox sha is wrong',
            100: 'Not a raP file',
            101: 'xbox meta file',
        }.get(code) or _generic_error(code)

    def ErrorString(self, code: int) -> str:
        """Message for a return code."""
        return self._error_string(int(code))

    def ExitMessage(self, filename: str, code: int) -> int:
        """Prints ``\\n<filename> DeRap:<error text>\\n`` for error codes; returns the code."""
        if code < 100 and code not in (0, -1, 11):
            self._io.io_callbackerr('\n%s DeRap:%s\n' % (_lat(filename), self._error_string(code)))
        return code

    def _guard(self, filename: str, fn) -> int:
        try:
            return self.ExitMessage(filename, fn())
        except RapThrow as exc:
            self._io.io_callbackerr('\n%s: %s\n' % (_lat(filename), exc))
            return 11
        except RapCode as exc:
            return self.ExitMessage(filename, exc.code)
        except RecursionError:
            return self.ExitMessage(filename, 8)

    def drp_SetTabChar(self, tabbed: bool = True) -> None:
        """Does nothing: the output is always tab indented."""

    def drp_set_no_banner(self, no_banner: bool = True) -> None:
        """Leave the header (comment block, ``#define _ARMA_``, enums) off the
        next decoded text only.
        """
        self._no_banner = bool(no_banner)

    def drp_get_source_type(self) -> int:
        """8 when the binary used ``array[] +=``."""
        return self._dec.source_type

    def drp_get_enums(self) -> List[Tuple[str, int]]:
        """``(name, value)`` of the enums stored in the last decoded file."""
        return [(_pub(n), v) for n, v in self._dec.enums]

    def drp_get_kind(self) -> int:
        """RapOutput flavour of the last decoded file."""
        return self._dec.kind

    def drp_get_meta(self) -> Optional[rap_entry]:
        """Root of the last decode."""
        return self._root

    def drp_GetText(self) -> bytes:
        """The decoded text exactly as it will be written."""
        return _raw(self._text)

    @staticmethod
    def _load(source) -> Tuple[str, Optional[bytes], float]:
        filename, data, entry = _source(source)
        stamp = 0.0
        if data is None:
            try:
                real = pp.PathResolver(filename).real(filename)
                with open(real, 'rb') as fh:
                    data = fh.read()
                stamp = os.path.getmtime(real)
            except OSError:
                data = None
        elif entry is not None:
            for attr in ('pbe_GetTimeStamp', 'pbe_GetTimestamp', 'pbe_GetFileTime'):
                getter = getattr(entry, attr, None)
                if getter is not None:
                    try:
                        stamp = float(getter())
                    except (TypeError, ValueError):
                        stamp = 0.0
                    break
        return filename, data, stamp

    def _version(self) -> str:
        getter = getattr(self._dll, 'dll_GetVersionStr', None) if self._dll is not None else None
        if getter is not None:
            try:
                return str(getter())
            except Exception:
                pass
        return DLL_VERSION

    def _banner(self, title: str, stamp: float) -> str:
        bar = '/' * 68 + '\r\n'
        fmt = '%a %b %d %H:%M:%S %Y'
        return ''.join((
            bar, '//%s\r\n' % title,
            "//Produced from %s's Dos Tools Dll version %s\r\n" % (brand.BANNER_NAME, self._version()),
            '//%s\r\n' % brand.URL,
            "//'now' is %s : 'file' last modified on " % time.strftime(fmt, time.localtime()),
            '%s\r\n' % time.strftime(fmt, time.localtime(max(stamp, 0.0))),
            bar, '\r\n'))

    def _decode(self, source, meta: Optional[rap_entry]) -> int:
        filename, data, stamp = self._load(source)
        self._dec = _Decoder()
        self._text = ''
        if data is None:
            self._io.io_callbackerr("\ncannot open '%s'\n" % filename)
            return 3
        root = meta if meta is not None else rap_entry(None, RapType.CLASS, None)
        self._root = root
        self._dec.data = data
        code = self._dec.header()
        if code:
            return code
        if meta is not None:
            return self._dec.decode(data, root)
        kind = self._dec.kind
        header = self._banner('DeRap: %s' % filename, stamp)
        header += {0: '#define _OFP_\r\n\r\n', 5: '#define _XBOX_ WithSignature\r\n\r\n'}.get(
            kind, '#define _ARMA_\r\n\r\n')
        code = self._dec.decode(data, root)
        if code:
            body = '//%s\r\n' % self._error_string(code)
        else:
            enums = self._dec.enums
            if enums:
                header += '//(%d Enums)\r\nenum {\r\n' % len(enums)
                for i, (name, value) in enumerate(enums):
                    header += '\t%s = %d%s' % (name, value, ',\r\n' if i + 1 < len(enums) else '\r\n')
                header += '};\r\n\r\n'
            w = _TextWriter(kind, enums)
            if kind:
                for e in root._children:
                    w.entry(e, 0)
            else:
                w.entry(root, -1)
            body = ''.join(w.out)
        if self._no_banner:
            self._no_banner = False
            self._text = body
        else:
            self._text = header + body
        return code

    def drp_DecodeToText(self, source) -> Tuple[int, Optional[str]]:
        """Returns ``(code, text)``; the text is kept for drp_WriteDecodedText
        (and byte exact in drp_GetText).  Code 100 means "not a raP file".
        """
        filename = _source(source)[0]

        def run() -> int:
            code = self._decode(source, None)
            if code and code != 100:
                self._io.io_callbackerr('%s has errors\n' % filename)
            return code

        code = self._guard(filename, run)
        return code, (_pub(self._text) if self._text else None)

    def drp_DecodeToMeta(self, source, root: Optional[rap_entry] = None, entry=None) -> int:
        """Fills *root* (a class entry) with the decoded tree.  *entry*, when
        given, supplies the bytes instead of the file.  Without *root* the
        tree is available from drp_get_meta().
        """
        src = entry if entry is not None else source
        filename = _source(source)[0]
        target = root if root is not None else rap_entry(None, RapType.CLASS, None)
        return self._guard(filename, lambda: self._decode(src, target))

    def drp_WriteDecodedText(self, filename: PathLike, flags: int = 1) -> int:
        """Writes the last decoded text; 1 on success, 0 on failure."""
        if not self._text:
            return 0
        try:
            with open(os.fspath(filename), 'wb') as fh:
                fh.write(_raw(self._text))
        except OSError:
            return 0
        return 1
