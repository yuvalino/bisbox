"""Private helpers for :mod:`bisbox.depbo.rap`: the config text reader.

This is the token-level preprocessor Rapify uses: physical lines -> logical
lines (comments, continuations, the ``" \\n "`` string joiner) -> tokens, with
``#define`` / ``#include`` / ``#ifdef`` handling and ``__EVAL`` / ``__EXEC``
evaluation done while tokens are pulled.  It is deliberately *not* a C
preprocessor: config text has rules of its own (single space preservation,
macro arguments split on every comma, ``##`` gluing of the next token, ...).

Text is processed as latin-1 decoded bytes so every byte survives untouched.
"""

from __future__ import annotations

import math
import os
import re
import struct
import sys
from typing import Callable, List, Optional, Tuple

# --------------------------------------------------------------------------
# error codes (raperr_types).  The reader/parser return these or'ed with
# ERR (0x100) so they can share a return channel with punctuation characters.
# --------------------------------------------------------------------------
ERR = 0x100

E_EOL = 13               # unexpected eol
E_EVAL = 14              # bad eval/exec
E_EOF = 15               # EOF encountered
E_QUOTES = 16            # Mismatched quotes or missing ','
E_NOTOKEN = 17           # No raptext_Token
E_COMMENT = 18           # Recursive comment /*
E_EXTRANEOUS = 19        # extraneous character(s)
E_UNINCLUDE = 20         # Internal err: No include to uninclude
E_SEMICOLON = 21         # Expected Semicolon OR bad array syntax
E_COMMA_BRACE = 22       # Expected comma or brace
E_CLASSNAME = 23         # Expected class name
E_ARRAY_BRACE = 24       # Expected class or array {
E_INHERIT = 25           # Expected Inherit or {
E_UNKNOWN_HASH = 26      # Unknown #
E_UNKNOWN_IF = 27        # Unknown #if
E_UNDEF = 28             # Unknown #undef label
E_ARRAY_SYNTAX = 29      # Expected ]={
E_ARRAY_PLUS = 30        # array[]+= cannot be found
E_DEFINE = 31            # define or macro() expansion failed
E_MACRO_FAULTY = 32      # macro definition is faulty
E_MACRO_PAIRS = 33       # Expected matching pairs ... during define expansion
E_MACRO_PARMS = 34       # Not enough parms in define expansion
E_REDEFINE = 35          # #define altered without an #undef
E_INCLUDE = 36           # Cannot include file
E_INCLUDE_SYNTAX = 37    # bad syntax on #include line
E_ENDIF = 38             # #endif or #else with no #if
E_DUPLICATE = 39         # Rap: duplicated token or class
E_CONTINUATION = 40      # continuation slash at eof
E_MISSING_INHERIT = 42   # rap: missing inheritence class(es)
E_ACCESS = 43            # access= anything is bis-only
E_SCOPE = 44             # scope or access= is not an integer or out of range
E_AFTER_CLASSNAME = 46   # Expected ';' or ':' or '{' after classname
E_DAMAGE = 47            # Damage class not as expected
E_SPURIOUS_SEMI = 48     # Spurious ; in array
E_DELETE_MODELCFG = 49   # Rap: delete keyword not usable in model.cfg's
E_REQADDONS = 50         # Rap: rebuild reqaddons failed
E_FILENAME_SPACES = 51   # Rap: quoted filename has extraneous spaces
E_ARRAY_SPACES = 52      # In arrays, text with spaces must have quotes
E_DRIVE = 53             # Illegal hard drive or root slash
E_TRAILING_COMMA = 54    # trailing ',' in array incompatible with bis tools.
E_DRIVE_SPEC = 55        # drive: specifiers can't be placed in pbo
E_NO_CLASSES = 56        # No classes have been built
E_WRITE = 57             # Cannot write to file
E_MISSING_FILES = 58     # **********missing file(s)***************
E_CHDRIVE = 59           # rap: cannot change drive:
E_NO_REQADDONS = 60      # config.cpp uses external classes but has no RequiredAddons
E_NO_ADDONNAME = 61      # no cfgPatches.AddonName
E_WRPNAME = 62           # NameOf.wrp not the same as the cfgWorlds.classname
E_UNBINARISABLE = 63     # eval/exec has unbinarisable sqX or #__has_includes
E_CLUTTER = 64           # there are clutter errors in the config
E_UNITS = 65             # rebuilding units[]= failed
E_BACK_TO_TEXT = 66      # failed to convert rap back to text
E_TOWNS = 67             # an error exists in town names
E_HASH = 68              # Hash detected outside of quotes
E_NO_CFGPATCHES = 69     # config.cpp MUST contain a cfgPatches
E_REQADDONS_SPACES = 70  # required addons has spaces
E_LABEL = 72             # label is not alphanumeric
E_IMPORT = 73            # 'import' keyword only usable in description.ext
E_ENUMS = 74             # binarised enums at eof are corrupted

_NO_MACRO = 71           # internal: token is not a macro

# warning / error classes (bits of warn_and_error_class used by Rapify)
W_MACRO_SEMICOLON = 0x1
W_DEFINE_CASE = 0x4
W_SEPARATOR = 0x10
W_ACCESS = 0x20
W_UNQUOTED = 0x40
W_CUTSCENES = 0x10000
W_UPPER_CASE = 0x4000000
W_TOWN_NAMES = 0x8000000
W_DAMAGE = 0x10000000

WARNING_DEFAULTS = 603193189   # 0x23F3FF65
ERROR_DEFAULTS = 269215072     # 0x100BE560


class RapThrow(Exception):
    """Carries an error text: reported as ``\\n<file>: <text>\\n``, code 11."""


class RapCode(Exception):
    """Carries an error code out to the public method, which returns it."""

    def __init__(self, code: int):
        super().__init__(code)
        self.code = code


# --------------------------------------------------------------------------
# character classes / C runtime look-alikes
# --------------------------------------------------------------------------
def is_digit(c: str) -> bool:
    return '0' <= c <= '9'


def is_alpha(c: str) -> bool:
    return c != '' and (ord(c) >= 0x80 or 'a' <= c <= 'z' or 'A' <= c <= 'Z')


def is_alpha_us(c: str) -> bool:
    return is_alpha(c) or c == '_'


def is_word(c: str) -> bool:
    return is_alpha(c) or c == '_' or is_digit(c)


def all_word(s: str) -> bool:
    return all(is_word(c) for c in s)


def is_label(s: str) -> bool:
    """GenString::str_IsAlphaNumericOrUnderline."""
    return s != '' and is_alpha_us(s[0]) and all_word(s[1:])


def all_upper(s: str) -> bool:
    return all('A' <= c <= 'Z' for c in s)


def has_lower(s: str) -> bool:
    return any('a' <= c <= 'z' for c in s)


def is_integer(s: str) -> bool:
    """GenString::str_IsInteger (signs, decimal digits, lower case 0x hex)."""
    if not s:
        return False
    i = 0
    if s[0] == '+':
        i = 1
    if s[i:i + 1] == '-':
        i += 1
    hexa = False
    if s.startswith('0x', i):
        hexa = True
        i += 2
    for c in s[i:]:
        if hexa and c.lower() in 'abcdef':
            continue
        if not is_digit(c):
            return False
    return True


def is_float(s: str) -> bool:
    """GenString::str_IsFloat: digits with one '.' and/or one lower case 'e'."""
    if s is None:
        return False
    i = 0
    if s[:1] == '+':
        i = 1
    if s[i:i + 1] == '-':
        i += 1
    if i >= len(s):
        return False
    dot = exp = False
    n = len(s)
    while i < n:
        c = s[i]
        if not is_digit(c):
            if c == '.':
                if dot:
                    return False
                dot = True
            else:
                if c != 'e' or exp:
                    return False
                exp = True
                if s[i + 1:i + 2] in ('+', '-'):
                    i += 1
        i += 1
    return dot or exp


_ATOF_RE = re.compile(r'[ \t\n\r\f\v]*([+-]?(?:\d+\.?\d*(?:[eEdD][+-]?\d+)?|\.\d+(?:[eEdD][+-]?\d+)?))')
_ATOI_RE = re.compile(r'[ \t\n\r\f\v]*([+-]?\d+)')
_FLT_MIN = 2.2250738585072014e-308


def c_atof(s: str) -> Tuple[float, bool]:
    """atof(): value of the longest numeric prefix and the ERANGE flag."""
    m = _ATOF_RE.match(s)
    if not m:
        return 0.0, False
    txt = m.group(1).replace('d', 'e').replace('D', 'e')
    try:
        v = float(txt)
    except ValueError:
        return 0.0, False
    if math.isinf(v):
        return v, True
    if abs(v) < _FLT_MIN and any(c in '123456789' for c in re.split('[eE]', txt)[0]):
        return v, True
    return v, False


def c_atoi(s: str) -> Tuple[int, bool]:
    """atoi(): clamped 32 bit value and the ERANGE flag."""
    m = _ATOI_RE.match(s)
    if not m:
        return 0, False
    v = int(m.group(1))
    if v > 0x7FFFFFFF:
        return 0x7FFFFFFF, True
    if v < -0x80000000:
        return -0x80000000, True
    return v, False


def c_atoll(s: str) -> Tuple[int, bool]:
    m = _ATOI_RE.match(s)
    if not m:
        return 0, False
    v = int(m.group(1))
    if v > 0x7FFFFFFFFFFFFFFF:
        return 0x7FFFFFFFFFFFFFFF, True
    if v < -0x8000000000000000:
        return -0x8000000000000000, True
    return v, False


def str_atoi(s: str) -> Tuple[int, bool]:
    """GenString::str_atoi: ``0x`` prefixed -> strtoul(16), else atoi."""
    if s.startswith('0x'):
        m = re.match(r'0x([0-9a-fA-F]*)', s)
        digits = m.group(1)
        v = int(digits, 16) if digits else 0
        if v > 0xFFFFFFFF:
            return -1, True
        if v >= 0x80000000:
            v -= 0x100000000
        return v, False
    return c_atoi(s)


def f32(v: float) -> float:
    """Round to single precision the way a C ``(float)`` cast does."""
    try:
        return struct.unpack('<f', struct.pack('<f', v))[0]
    except OverflowError:
        return math.inf if v > 0 else -math.inf


def _fmt_g(v: float, prec: int) -> str:
    """printf("%.<prec>g") with MSVC exponent formatting (at least 2 digits)."""
    return '%.*g' % (prec, v)


def float_to_str(v: float, bare_int: bool = False) -> str:
    """GenString::str_FloatToStr(float, int).

    Shortest ``%.Ng`` (N from 6) that reads back as the same value; whole
    numbers get a trailing ``.0`` unless *bare_int*.
    """
    bits = struct.unpack('<I', struct.pack('<f', v))[0] if not (math.isnan(v) or math.isinf(v)) else 0
    if math.isnan(v):
        raise RapThrow('NAN detected in floating point value\n')
    if math.isinf(v):
        raise RapThrow('Infinity detected in floating point number')
    if (bits & 0x7FFFFFFF) != 0 and (bits & 0x7F000000) == 0:
        s = _fmt_g(v, 6) + '/*#DEN*/'
        sys.stderr.write('Warning only: Denormalized number %s\n' % s)
    else:
        prec = 6
        while True:
            s = _fmt_g(v, prec)
            if f32(c_atof(s)[0]) == v:
                break
            prec += 1
            if prec >= 22:
                raise RapThrow('exact float match not found ieee to text')
    if 'e' not in s:
        if '.' in s:
            while s.endswith('0') and not s.endswith('.0'):
                s = s[:-1]
        elif not bare_int:
            s += '.0'
    return s


def double_to_str(v: float) -> str:
    """GenString::str_FloatToStr(double)."""
    if math.isnan(v):
        raise RapThrow('NAN detected in dbl float value\n')
    if math.isinf(v):
        raise RapThrow('Infinity detected in dbl float value\n')
    prec = 1
    while True:
        s = '%.*f' % (prec, v)
        if float(s) == v:
            break
        prec += 1
        if prec >= 22:
            raise RapThrow('exact dbl float match not found. ieee -> text\n')
    if '.' not in s:
        s += '.0'
    while s.endswith('0') and not s.endswith('.0'):
        s = s[:-1]
    return s


# --------------------------------------------------------------------------
# path helpers (FileStringA look-alikes, backslash oriented)
# --------------------------------------------------------------------------
def is_slash(c: str) -> bool:
    return c in ('\\', '/')


def drive_type(p: str) -> int:
    """FileStringA::fs_DriveType: 0 relative, 1 rooted, 3 ``X:\\``, 4 ``..``,
    5 ``::``, -1 colon without slash."""
    if not p:
        return 0
    k = p.find(':')
    if k < 0:
        if p.startswith('\\\\'):
            raise RapThrow("\nfs_DriveType: bad url or drive spec\n'%s'\n" % p)
        if is_slash(p[0]):
            return 1
        if p.startswith('..'):
            return 4
        return 0
    nxt = p[k + 1:k + 2]
    if nxt == ':':
        return 5
    return 3 if nxt and is_slash(nxt) else -1


def last_slash(p: str) -> int:
    return max(p.rfind('\\'), p.rfind('/'))


def path_folder(p: str) -> str:
    """fs_Extract(3): the folder part (keeps the root spec)."""
    dt = drive_type(p)
    skip = 0
    if dt == 1:
        skip = 1
    elif dt == 3:
        skip = 3
    elif dt == 5:
        k = p.find(':')
        skip = (k if k >= 0 else len(p)) + 3
    head, rest = p[:skip], p[skip:]
    if rest:
        while rest and is_slash(rest[-1]):
            rest = rest[:-1]
        k = last_slash(rest)
        rest = rest[:k] if k >= 0 else ''
    return head + rest


def path_name(p: str) -> str:
    """fs_Extract(12): file name with extension."""
    q = p
    while q and is_slash(q[-1]):
        q = q[:-1]
    k = last_slash(q)
    return q[k + 1:] if k >= 0 else q


def path_ext(p: str) -> str:
    """fs_Extract(8): ``.ext`` (with the dot) or ''."""
    if p and is_slash(p[-1]):
        return ''
    n = path_name(p)
    k = n.rfind('.')
    return n[k:] if k >= 0 else ''


def path_stem(p: str) -> str:
    """fs_Extract(4): file name without extension."""
    n = path_name(p)
    k = n.rfind('.')
    return n[:k] if k >= 0 else n


def replace_ext(p: str, ext: str) -> str:
    n = path_name(p)
    k = n.rfind('.')
    if k >= 0:
        p = p[:len(p) - (len(n) - k)]
    return p + '.' + ext


def join_folder_file(folder: str, name: str) -> str:
    """FileStringA::fs_format_folder_and_file."""
    if not folder:
        return name or ''
    if not name:
        return folder
    dt = drive_type(name)
    if dt:
        if dt != 1:
            sys.stderr.write("\n%s: file cannot have a hard drive:\\ specifier\n" % name)
            raise RapCode(1)
        name = name[1:]
    out = folder + name if is_slash(folder[-1]) else folder + '\\' + name
    while out and is_slash(out[-1]) and len(out) > 1:
        out = out[:-1]
    return out


_FILE_NAMES = {
    'config.cpp': 1, 'config.bin': 2, 'texheaders.bin': 31, 'texheader.bin': 31,
    'mission.sqm': 3, 'description.ext': 4, 'pboprefix.txt': 54, '$pboprefix$': 54,
    '$pboprefix$.txt': 54, 'thing.obf': 55,
}
_FILE_EXTS = {
    '.bin': 30, '.rvmat': 5, '.fsm': 6, '.bifsm': 7, '.fxy': 23, '.p3d': 21, '.pac': 20,
    '.paa': 20, '.tga': 24, '.png': 24, '.bikey': 51, '.bisign': 52, '.biprivatekey': 53,
    '.fps': 56, '.wss': 15, '.ogg': 14, '.ogv': 37, '.rtm': 16, '.bikb': 17, '.bisurf': 9,
    '.sqs': 10, '.sqf': 10, '.cfg': 12, '.hpp': 13, '.h': 19, '.cpp': 18, '.wrp': 22,
    '.wav': 25, '.lip': 26, '.lst': 27, '.txt': 27, '.log': 27, '.xml': 28, '.htm': 28,
    '.html': 28, '.csv': 29, '.bat': 57, '.cmd': 57,
}


def file_is(p: str) -> int:
    """FileStringA::fs_FileIs for the kinds Rapify cares about."""
    n = path_name(p).lower()
    if n in _FILE_NAMES:
        return _FILE_NAMES[n]
    return _FILE_EXTS.get(path_ext(p).lower(), 0)


def _os_name(p: str) -> str:
    """Internal latin-1 view of a (usually UTF-8) file name -> real name."""
    if p.isascii():
        return p
    try:
        return p.encode('latin-1').decode('utf-8')
    except UnicodeError:
        return p


class PathResolver:
    """Maps the backslash paths used inside configs onto the real file system.

    Rooted paths (``\\a3\\data\\x.paa``) are relative to ``root``: the drive
    of the file being compiled (normally P:).
    """

    def __init__(self, main_file: str = ''):
        drive = os.path.splitdrive(os.path.abspath(_os_name(main_file)) if main_file else os.getcwd())[0]
        self.root = (drive + os.sep) if drive else os.sep

    def real(self, p: str) -> str:
        p = _os_name(p)
        q = p.replace('\\', os.sep).replace('/', os.sep)
        if drive_type(p) == 1:
            return os.path.join(self.root, q.lstrip(os.sep))
        return q

    def is_file(self, p: str) -> bool:
        try:
            return os.path.isfile(self.real(p))
        except (OSError, ValueError):
            return False

    def is_dir(self, p: str) -> bool:
        try:
            return os.path.isdir(self.real(p))
        except (OSError, ValueError):
            return False

    def read(self, p: str) -> Optional[bytes]:
        try:
            with open(self.real(p), 'rb') as fh:
                return fh.read()
        except (OSError, ValueError):
            return None

    def listdir(self, p: str) -> List[str]:
        try:
            return os.listdir(self.real(p) or '.')
        except (OSError, ValueError):
            return []


def load_text(data: bytes) -> Optional[str]:
    """BisFileIO's text loading: drops a UTF-8 BOM, converts UTF-16 LE (with
    BOM) to UTF-8, refuses other BOMs.  Returns the latin-1 view, None when
    refused."""
    if b'\0' not in data:
        if data[:3] == b'\xef\xbb\xbf':
            data = data[3:]
    elif len(data) % 2 == 0 and len(data) >= 2:
        try:
            wide = data.decode('utf-16-le')
        except UnicodeDecodeError:
            wide = None
        if wide is not None and '\0' not in wide:
            if data[:2] == b'\xfe\xff':
                return None
            if data[:2] == b'\xff\xfe':
                data = wide[1:].encode('utf-8')
    text = data.decode('latin-1')
    k = text.find('\0')
    return text if k < 0 else text[:k]


def to_utf8(s: str) -> str:
    """To UTF-8: text that is not valid UTF-8 is taken to be in
    the ANSI code page and converted (argument and result are latin-1 views)."""
    if s.isascii():
        return s
    raw = s.encode('latin-1', 'replace')
    try:
        raw.decode('utf-8')
        return s
    except UnicodeDecodeError:
        pass
    try:
        wide = raw.decode('mbcs' if os.name == 'nt' else 'cp1252')
    except (UnicodeDecodeError, LookupError):
        wide = raw.decode('cp1252', 'replace')
    return wide.encode('utf-8').decode('latin-1')


def getcwd_bs() -> str:
    return os.getcwd().replace('/', '\\')


# --------------------------------------------------------------------------
# __EVAL / __EXEC evaluator (ExecEvalStruct)
# --------------------------------------------------------------------------
T_STR, T_NUM, T_BOOL, T_ARR = 1, 2, 3, 4
_PI32 = f32(math.pi)


class _Val:
    __slots__ = ('s', 'n', 't')

    def __init__(self):
        self.s = ''
        self.n = 0.0
        self.t = 0


class ExecEval:
    """The tiny SQF-like calculator behind ``__EVAL(...)`` / ``__EXEC(...)``.

    Values are strings (kept with their quotes), single precision numbers,
    booleans or arrays (kept as their source text).  ``unbinarisable`` is set
    when something that cannot be known at build time was used.
    """

    def __init__(self, warn_only: Callable[[str], None]):
        self.vars: List[List[str]] = []      # [name, value] in definition order
        self.unbinarisable = False
        self._warn_only = warn_only
        self._t = ''
        self._p = 0

    # -- variable table ----------------------------------------------------
    def _find(self, name: str) -> Optional[List[str]]:
        low = name.lower()
        if not low:
            return None
        for pair in self.vars:
            if pair[0].lower() == low:
                return pair
        return None

    def _value(self, name: str) -> Optional[str]:
        pair = self._find(name)
        return pair[1] if pair else None

    # -- scanning ------------------------------------------------------------
    def _ch(self, off: int = 0) -> str:
        i = self._p + off
        return self._t[i] if 0 <= i < len(self._t) else ''

    def _peek(self, consume: bool = False) -> str:
        while self._ch() == ' ':
            self._p += 1
        if self._ch() == '+' and self._ch(1) == '-':
            self._p += 1
        c = self._ch()
        if consume:
            self._p += 1
        return c

    def _flag(self, what: str) -> None:
        self._warn_only("eval/exec '%s' is not binarisable" % what)
        self.unbinarisable = True

    # -- public entry points -------------------------------------------------
    def evaluate(self, text: str) -> Optional[str]:
        """``(expr)`` -> replacement text, or None on failure."""
        saved = (self._t, self._p)
        try:
            self._t, self._p = text, 0
            if self._ch() != '(':
                return None
            self._p = 1
            v = _Val()
            if not self._group(v) or self._p < len(self._t):
                return None
            if v.t == T_NUM:
                return float_to_str(v.n, True)
            if v.t == T_BOOL:
                return 'true' if v.n != 0.0 else 'false'
            if v.t in (T_STR, T_ARR):
                return v.s
            return None
        finally:
            self._t, self._p = saved

    def execute(self, text: str) -> bool:
        """``(a = 1; b = a * 2)``: assign variables for later ``__EVAL`` use."""
        if not text.startswith('(') or not text.endswith(')'):
            return False
        body = text[1:-1]
        if not body.endswith(';'):
            body += ';'
        ok = False
        i = 0
        start = 0
        n = len(body)
        while i < n:
            c = body[i]
            i += 1
            prefix = None
            if c in '*+-/':
                name = body[start:i - 1]
                if body[i:i + 1] != '=':
                    return False
                i += 1
                val = self._value(name.strip(' '))
                if val is None:
                    return False
                prefix = '%s %c(' % (val, c)
            elif c == '=':
                name = body[start:i - 1]
            else:
                continue
            k = body.find(';', i)
            if k < 0:
                return False
            expr = body[i:k]
            i = k + 1
            expr = (prefix + expr + ')') if prefix is not None else expr
            res = self._exec_value(expr)
            if res is None:
                return False
            if not self._assign(name, res):
                return False
            ok = True
            start = i
        return ok

    def _exec_value(self, expr: str) -> Optional[str]:
        expr = expr.strip(' ')
        if is_integer(expr) or is_float(expr):
            return expr
        out = ['(']
        i = 0
        n = len(expr)
        while i < n:
            if is_word(expr[i]):
                j = i
                while j < n and is_word(expr[j]):
                    j += 1
                word = expr[i:j]
                val = self._value(word)
                out.append(val if val is not None else word)
                i = j
            else:
                out.append(expr[i])
                i += 1
        out.append(')')
        return self.evaluate(''.join(out))

    def _assign(self, name: str, value: str) -> bool:
        name = name.strip(' ')
        if not name:
            return False
        pair = self._find(name)
        if pair is None:
            self.vars.append([name, value])
            return True
        # self references are replaced by the previous value
        low = name.lower()
        out = []
        i = 0
        n = len(value)
        while i < n:
            j = i
            while j < n and is_word(value[j]):
                j += 1
            if j > i:
                word = value[i:j]
                out.append(pair[1] if word.lower() == low else word)
                i = j
            else:
                out.append(value[i])
                i += 1
        pair[1] = ''.join(out).strip(' ')
        return True

    # -- expression grammar --------------------------------------------------
    def _group(self, v: _Val) -> int:
        """Operand followed by operators up to the closing ')'."""
        ok = self._operand(v)
        while ok:
            if self._peek() == ')':
                self._p += 1
                return v.t
            ok = self._binop(v)
        return 0

    def _operand(self, v: _Val) -> int:
        neg = False
        c = self._peek()
        if c == '+':
            self._p += 1
        elif c == '-':
            neg = True
            self._p += 1
        c = self._peek()
        done = False
        if c == '!' and self._ch(1) != '=':
            self._p += 1
            if not self._not(v):
                return 0
            done = True
        elif c == '(':
            self._p += 1
            if not self._group(v):
                return 0
            done = True
        if not done:
            if not self._lex(v):
                return 0
            if v.t == T_STR:
                val = self._value(v.s)
                if val is None:
                    if not self._builtin(v):
                        return 0
                else:
                    v.s = val
                    if val[:1] == '"':
                        v.t = T_STR
                    elif val[:1] == '[':
                        v.t = T_ARR
                    elif val in ('true', 'false'):
                        v.t = T_STR
                    else:
                        if not is_integer(val) and not is_float(val):
                            return 0
                        v.n = f32(c_atof(val)[0])
                        v.t = T_NUM
        if neg:
            if v.t != T_NUM:
                return 0
            v.n = -v.n
        return v.t

    def _lex(self, v: _Val) -> int:
        v.n = 0.0
        v.s = ''
        start = self._p
        while self._ch() == ' ':
            self._p += 1
        c = self._ch()
        if c in ('"', "'"):
            k = self._t.find(c, self._p + 1)
            if k < 0:
                return 0
            v.s = '"' + self._t[self._p + 1:k] + '"'
            self._p = k + 1
            v.t = T_STR
            return T_STR
        if c == '[':
            k = self._t.find(']', self._p + 1)
            if k < 0:
                return 0
            v.s = self._t[self._p:k + 1]
            self._p = k + 1
            v.t = T_ARR
            return T_ARR
        if not c:
            return 0
        while True:
            c = self._ch()
            if not c:
                return 0
            if not (is_word(c) or c in '.\\'):
                break
            self._p += 1
        if start == self._p:
            return 0
        v.s = self._t[start:self._p].strip(' ')
        if is_integer(v.s) or is_float(v.s):
            v.n = f32(c_atof(v.s)[0])
            v.t = T_NUM
        else:
            v.t = T_STR
        return v.t

    @staticmethod
    def _constant(v: _Val) -> int:
        low = v.s.lower()
        if low == 'pi':
            v.n, v.t = _PI32, T_NUM
        elif low == 'true':
            v.n, v.t = 1.0, T_BOOL
        elif low == 'false':
            v.n, v.t = 0.0, T_BOOL
        else:
            return 0
        return v.t

    def _not(self, v: _Val) -> int:
        if self._operand(v) != T_BOOL:
            return 0
        v.n = 1.0 if v.n == 0.0 else 0.0
        return v.t

    def _builtin(self, v: _Val) -> int:
        if self._constant(v):
            return v.t
        low = v.s.lower()
        if low == 'productversion':
            v.s = '["Arma 3","Arma3",137,128764,"Development",false,"Windows"]'
            self._flag('productversion')
            v.t = T_ARR
            return T_ARR
        a = _Val()
        if low == 'selectrandom':
            self._flag('selectRandom')
            v.t = self._operand(a)
            if v.t == T_ARR:
                v.s = '"garbage"'
                return T_ARR
            return 0
        if low == 'not':
            return self._not(v)
        if low == 'str':
            t = self._operand(a)
            if t in (T_STR, T_NUM):
                v.s = '"%s"' % a.s
            elif t == T_BOOL:
                v.s = '"%s"' % ('true' if a.n != 0.0 else 'false')
            else:
                return 0
            v.t = T_STR
            return T_STR
        if low == 'localize':
            if self._operand(a) != T_STR:
                return 0
            v.s = a.s
            self._flag('localize')
            v.t = T_STR
            return T_STR
        if low == 'random':
            if self._operand(a) != T_NUM:
                return 0
            v.n = f32(a.n * 0.5)
            self._flag('random')
            v.t = T_NUM
            return T_NUM
        if low == 'count':
            if self._operand(a) != T_STR:
                return 0
            v.n = float(len(a.s))
            v.t = T_NUM
            return T_NUM
        deg = 180.0 / math.pi
        rad = math.pi / 180.0
        funcs = {
            'abs': lambda x: abs(x),
            'acos': lambda x: f32(math.acos(x)) * deg,
            'asin': lambda x: f32(math.asin(x)) * deg,
            'atg': lambda x: f32(math.atan(x)) * deg,
            'atan': lambda x: f32(math.atan(x)) * deg,
            'ceil': lambda x: math.ceil(x),
            'cos': lambda x: math.cos(x * rad),
            'deg': lambda x: x * deg,
            'exp': lambda x: math.exp(x),
            'floor': lambda x: math.floor(x),
            'ln': lambda x: math.log(x),
            'log': lambda x: math.log10(x),
            'rad': lambda x: x * rad,
            'round': lambda x: float(int(x + 0.5)),
            'sin': lambda x: math.sin(x * rad),
            'sqrt': lambda x: math.sqrt(x),
            'tan': lambda x: math.tan(x * rad),
        }
        fn = funcs.get(low)
        if fn is None:
            return v.t
        if self._operand(a) != T_NUM:
            return 0
        try:
            v.n = f32(float(fn(a.n)))
        except (ValueError, OverflowError, ZeroDivisionError):
            v.n = math.nan
        v.t = T_NUM
        return T_NUM

    def _binop(self, v: _Val) -> int:
        c = self._peek(True)
        if c == '<' or c == '>':
            if v.t != T_NUM:
                return 0
            eq = False
            if self._ch() == '=':
                self._p += 1
                eq = True
            r = _Val()
            if not self._rhs(r, v.t):
                return 0
            a, b = (r.n, v.n) if c == '<' else (v.n, r.n)
            v.n = 1.0 if (a >= b if eq else a > b) else 0.0
            v.t = T_BOOL
            return T_BOOL
        if c == '=' or c == '!':
            nxt = self._ch()
            self._p += 1
            r = _Val()
            if nxt != '=' or not self._rhs(r, v.t):
                return 0
            if v.t == T_STR:
                same = v.s.lower() == r.s.lower()
            elif c == '!' and v.t not in (T_NUM, T_BOOL):
                return 0
            else:
                same = v.n == r.n
            v.n = 1.0 if (same if c == '=' else not same) else 0.0
            v.t = T_BOOL
            return T_BOOL
        if c == '|':
            nxt = self._ch()
            self._p += 1
            return self._logic(v, False) if nxt == '|' else 0
        if c == '&':
            nxt = self._ch()
            self._p += 1
            return self._logic(v, True) if nxt == '&' else 0
        if c == '%':
            if v.t != T_NUM:
                return 0
            r = _Val()
            if self._operand(r) != T_NUM:
                return 0
            v.n = f32(math.fmod(v.n, r.n)) if r.n != 0.0 else math.nan
            return T_NUM
        if c in ('*', '+', '-', '/', '^'):
            if c != '^' and self._peek() == '=':
                self._p += 1
            r = _Val()
            if not self._operand(r):
                return 0
            while True:
                op = self._peek()
                if op not in ('*', '/') or op == '':
                    break
                self._p += 1
                r2 = _Val()
                if not self._operand(r2):
                    return 0
                if r.t != T_NUM or r2.t != T_NUM:
                    return 0
                r.n = f32(r.n * r2.n) if op == '*' else self._div(r.n, r2.n)
            if c == '+':
                return self._add(v, r)
            if v.t != T_NUM or r.t != T_NUM:
                return 0
            if c == '*':
                v.n = f32(r.n * v.n)
            elif c == '-':
                v.n = f32(v.n - r.n)
            elif c == '/':
                v.n = self._div(v.n, r.n)
            else:
                try:
                    v.n = f32(math.pow(v.n, r.n))
                except (ValueError, OverflowError, ZeroDivisionError):
                    v.n = math.nan
            v.t = T_NUM
            return T_NUM
        # a named binary operator
        self._p -= 1
        name = _Val()
        if self._operand(name) and name.t == T_STR and self._named(v, name.s):
            return v.t
        return 0

    @staticmethod
    def _div(a: float, b: float) -> float:
        if b == 0.0:
            if a == 0.0 or math.isnan(a):
                return math.nan
            return math.inf if a > 0 else -math.inf
        return f32(a / b)

    def _add(self, v: _Val, r: _Val) -> int:
        if v.t != r.t:
            return 0
        if v.t == T_NUM:
            v.n = f32(r.n + v.n)
            return v.t
        if v.t == T_ARR:
            v.s = v.s[:-1] + ',' + r.s[1:]
            return v.t
        if v.t == T_STR:
            if v.s[:1] == '"' and r.s[:1] == '"':
                v.s = v.s[:-1] + r.s[1:]
                return v.t
        return 0

    def _rhs(self, r: _Val, want: int) -> bool:
        """Right hand side of a comparison: runs up to a logical operator."""
        ok = self._operand(r)
        while ok:
            c = self._peek()
            rest = self._t[self._p:self._p + 4].lower()
            stop = False
            if c in ('&', ')', '|'):
                stop = True
            elif c in ('a', 'A'):
                stop = rest == 'and '
            elif c in ('o', 'O'):
                stop = rest[:3] == 'or '
            elif c in ('n', 'N'):
                stop = rest == 'not ' and self._ch(1) != '='
            elif c == '!':
                stop = self._ch(1) != '='
            if stop:
                return want == r.t
            ok = self._binop(r)
        return False

    def _logic(self, v: _Val, is_and: bool) -> int:
        if v.t != T_BOOL:
            return 0
        r = _Val()
        if not self._group(r):
            return 0
        self._p -= 1
        if r.t != T_BOOL:
            return 0
        if is_and:
            v.n = 1.0 if (v.n != 0.0 and r.n != 0.0) else 0.0
        else:
            v.n = 1.0 if (v.n != 0.0 or r.n != 0.0) else 0.0
        v.t = T_BOOL
        return T_BOOL

    def _named(self, v: _Val, name: str) -> int:
        low = name.lower()
        if low == 'and':
            return self._logic(v, True)
        if low == 'or':
            return self._logic(v, False)
        r = _Val()
        if not self._operand(r):
            return 0
        if low != 'select':
            if v.t != r.t or v.t != T_NUM:
                return 0
            if low == 'atan2':
                v.n = f32(math.atan2(v.n, r.n) * 180.0 / math.pi)
            elif low == 'max':
                if r.n > v.n:
                    v.n = r.n
            elif low == 'min':
                if v.n > r.n:
                    v.n = r.n
            elif low == 'mod':
                v.n = f32(math.fmod(v.n, r.n)) if r.n != 0.0 else math.nan
            else:
                return 0
            return v.t
        if v.t == T_ARR:
            if r.t not in (T_NUM, T_BOOL):
                return 0
            s = v.s
            p = 1
            n = 0
            while r.n > float(n):
                if s[p:p + 1] == ']':
                    break
                k = s.find(',', p)
                if k < 0:
                    return 0
                p = k + 1
                n += 1
            k = s.find(',', p)
            if k < 0:
                k = s.find(']', p)
                if k < 0:
                    return 0
            v.s = s[p:k].strip()
            if is_integer(v.s) or is_float(v.s):
                v.n = f32(c_atof(v.s)[0])
                v.t = T_NUM
            elif not self._constant(v):
                v.t = T_STR
            return v.t
        if v.t == T_STR:
            if r.t != T_ARR:
                return 0
            parts = r.s[1:-1].split(',')
            nums = []
            for part in parts[:2]:
                sub = self.evaluate('(' + part + ')')
                if sub is None or not (is_integer(sub) or is_float(sub)):
                    return 0
                nums.append(int(c_atof(sub)[0]))
            if not nums:
                return 0
            start = nums[0]
            if start >= len(v.s) or start < 0:
                return 0
            v.s = v.s[start:]
            if len(nums) > 1:
                if nums[1] > len(v.s) or nums[1] < 0:
                    return 0
                v.s = '"%s"' % v.s[:nums[1]]
            return v.t
        return 0


# --------------------------------------------------------------------------
# #define table (RapDefList)
# --------------------------------------------------------------------------
class _Def:
    __slots__ = ('name', 'value', 'nargs')

    def __init__(self, name: str, value: str, nargs: int):
        self.name = name
        self.value = value
        self.nargs = nargs


M_STRINGIZE = '\x01'    # '#' in a macro body
M_GLUE = '\x02'         # '##' in a macro body
M_ARG = '\x1b'          # followed by chr(argument index + 1)


class DefList:
    def __init__(self, reader: 'RapTextReader'):
        self.reader = reader
        self.defs: List[_Def] = []
        self.args: List[str] = []
        self.exec = ExecEval(reader.host.warn_only)

    def find(self, name: str) -> Optional[_Def]:
        name = name.strip()
        k = name.find('(')
        if k >= 0:
            name = name[:k]
        if not name:
            return None
        for d in self.defs:
            if d.name == name:
                return d
        return None

    def undef(self, name: str) -> bool:
        d = self.find(name)
        if d is None:
            return False
        self.defs.remove(d)
        return True

    # -- "(a, b, c)" -> self.args ------------------------------------------
    def _arg_error(self, text: str, pos: int, msg: str) -> bool:
        self.reader.host.cb('\n%s' % text)
        self.reader.host.cb('\n' + ' ' * max(pos - 1, 0) + '^' + msg)
        return False

    def _skip_quote(self, buf: str, pos: int) -> int:
        k = buf.find('"', pos)
        if k < 0:
            self._arg_error(buf, pos, 'unbalanced " in argument\n')
            return -1
        return k + 1

    def _skip_bracket(self, buf: str, pos: int) -> int:
        opener = buf[pos - 1]
        closer = '}' if opener == '{' else ']'
        depth = 1
        n = len(buf)
        while True:
            if pos >= n:
                self._arg_error(buf, pos + 1, 'missing ending %c in argument\n' % closer)
                return -1
            c = buf[pos]
            pos += 1
            if c == '"':
                pos = self._skip_quote(buf, pos)
                if pos < 0:
                    return -1
            elif c in '[{':
                if c == opener:
                    depth += 1
                else:
                    pos = self._skip_bracket(buf, pos)
                    if pos < 0:
                        return -1
            elif c in ']}':
                if c != closer:
                    self._arg_error(buf, pos, 'extraneous %c in argument\n' % c)
                    return -1
                depth -= 1
            if depth == 0:
                return pos

    def parse_args(self, text: str) -> bool:
        """*text* starts at the opening parenthesis."""
        buf = text[1:]
        n = len(buf)
        start = 0
        pos = 0
        depth = 0
        end = n
        while pos < n:
            c = buf[pos]
            pos += 1
            if c == '"':
                pos = self._skip_quote(buf, pos)
                if pos < 0:
                    return False
            elif c == '(':
                depth += 1
            elif c == ')':
                if depth == 0:
                    depth = -1
                    end = pos - 1
                    break
                depth -= 1
            elif c == ',':
                self.args.append(buf[start:pos - 1].strip(' '))
                start = pos
            elif c in '[{':
                pos = self._skip_bracket(buf, pos)
                if pos < 0:
                    return False
            elif c in ']}':
                return self._arg_error(buf, pos, 'extraneous %c in argument\n' % c)
        if buf[start:end] != '':
            self.args.append(buf[start:end].strip(' '))
        return depth == -1

    # -- #define -------------------------------------------------------------
    @staticmethod
    def _find_arg(value: str, arg: str, pos: int) -> int:
        n = len(value)
        p = pos
        while True:
            while p < n:
                c = value[p]
                if c == '"':
                    q = value.find('"', p + 1)
                    if q < 0:
                        return -1
                    p = q
                elif is_alpha_us(c):
                    break
                p += 1
            if p >= n:
                return -1
            e = p
            while e < n and is_word(value[e]):
                e += 1
            if value[p:e] == arg:
                return p
            if e >= n:
                return -1
            p = e

    def define(self, name: str, value: str) -> int:
        host = self.reader.host
        fname = self.reader.filename
        value = to_utf8(value).strip()
        k = name.find('(')
        if k >= 0:
            if not self.parse_args(name[k:]):
                return E_MACRO_PAIRS | ERR
            name = name[:k]
        if has_lower(name) and name.lower() not in ('true', 'false', 'private', 'public', 'protected'):
            host.warn(W_DEFINE_CASE,
                      "In file '%s': #define `%s` is not FULL_UPPER_CASE, fix it if you can, or regret it later."
                      % (fname, name))
        if not all_word(name):
            host.err("`%s` define's name is not alphanumeric\n" % name)
            return E_MACRO_FAULTY | ERR
        if value != '"':
            v = value
            i = 0
            while i < len(v):
                c = v[i]
                i += 1
                if c == '"':
                    j = v.find('"', i)
                    if j < 0:
                        host.err('missing endquote\n')
                        return E_MACRO_FAULTY | ERR
                    i = j + 1
                elif c == '#':
                    if v[i:i + 1] == '#':
                        h = i - 1
                        if h == 0 or not is_word(v[h - 1]):
                            j = i + 1
                            while j < len(v) and is_word(v[j]):
                                j += 1
                            host.warn(W_SEPARATOR, "unnecessary leading ## separator '%s'" % v[:j])
                            v = v[:h] + v[h + 2:]
                            i = h
                        elif not is_word(v[i + 1:i + 2]):
                            host.warn(W_SEPARATOR, "unnecessary  trailing ## separator '%s'" % v[:i + 2])
                            v = v[:h] + v[h + 2:]
                            i = h
                        else:
                            v = v[:h] + M_GLUE + v[i + 1:]
                    else:
                        v = v[:i - 1] + M_STRINGIZE + v[i:]
            value = v
        nargs = 0
        for arg in self.args:
            if not is_label(arg):
                host.err("\nMacro %s. expansion argument `%s' is not an alpanumeric label\n" % (name, arg))
                return E_MACRO_FAULTY | ERR
            if all_upper(arg):
                host.warn(W_UPPER_CASE,
                          "in file %s: #define %s arg '%s' is FULL_UPPER_CASE. Only the define name itself should be that"
                          % (fname, name, arg))
            out = []
            last = 0
            p = self._find_arg(value, arg, 0)
            while p >= 0:
                out.append(value[last:p])
                out.append(M_ARG + chr(nargs + 1))
                last = p + len(arg)
                p = self._find_arg(value, arg, last)
            if not out:
                host.warn(W_DEFINE_CASE, "Argument '%s' is not used in define %s" % (arg, name))
            else:
                out.append(value[last:])
                value = ''.join(out)
            nargs += 1
        self.args = []
        old_def = self.find(name)
        if old_def is not None:
            old = old_def.value
            if value.lower() == old.lower():
                return 0
            if is_integer(value) or not is_integer(old):
                if is_float(value) or not is_float(old):
                    same = False
                else:
                    same = c_atof(value)[0] == c_atof(old)[0]
            else:
                same = str_atoi(value)[0] == str_atoi(old)[0]
            if not same:
                host.err('\n//%s\n' % name)
                host.err('//previous value: %s\n' % old)
                host.err('//     new value: %s\n' % value)
                return E_REDEFINE | ERR
        if value.endswith(';'):
            host.warn(W_MACRO_SEMICOLON,
                      "In file '%s': macro '%s': trailing ; should be in each caller. Never the macro body. \n"
                      % (fname, name))
        self.defs.append(_Def(name, value, nargs))
        return 0

    # -- expansion -----------------------------------------------------------
    def _arg(self, idx: int, quote: bool, out: List[str]) -> bool:
        if not 0 <= idx < len(self.args):
            return False
        text = self.args[idx]
        seen = 0
        while True:
            d = self.find(text)
            if d is None:
                break
            text = d.value
            seen += 1
            if seen > 1000:
                raise RapThrow('macro argument expands to itself\n')
        out.append('"%s"' % text if quote else text)
        return True

    def expand(self) -> Tuple[int, str]:
        """Expand the reader's current token.  Returns (code, text)."""
        rd = self.reader
        d = self.find(rd.token)
        if d is None:
            return _NO_MACRO, ''
        body = d.value
        if not d.nargs:
            if rd.peek() == '(':
                raise RapThrow('macro is not defined to use arguments\n')
            return 0, body
        if rd.peek() != '(':
            rd.host.err("you cannot have white space between a MACRO() and it's (arg,u,ments)\n")
            raise RapCode(5)
        rd.get_token(0)
        r = rd.collect_args()
        if r:
            return (r if r & ERR else E_MACRO_PAIRS | ERR), ''
        self.args = []
        if not self.parse_args(rd.token):
            return E_MACRO_PAIRS | ERR, ''
        out: List[str] = []
        i = 0
        n = len(body)
        while i < n:
            c = body[i]
            i += 1
            if c == M_STRINGIZE:
                nxt = body[i:i + 1]
                i += 1
                if nxt == M_ARG:
                    idx = ord(body[i:i + 1] or '\0') - 1
                    i += 1
                    if not self._arg(idx, True, out):
                        return E_MACRO_PARMS | ERR, ''
                else:
                    out.append(M_STRINGIZE)
                    out.append(nxt)
            elif c == M_ARG:
                idx = ord(body[i:i + 1] or '\0') - 1
                i += 1
                if not self._arg(idx, False, out):
                    return E_MACRO_PARMS | ERR, ''
            elif c == '"':
                j = body.find('"', i)
                if j < 0:
                    return E_QUOTES | ERR, ''
                out.append(body[i - 1:j + 1])
                i = j + 1
            else:
                out.append(c)
        self.args = []
        return 0, ''.join(out)


# --------------------------------------------------------------------------
# the reader
# --------------------------------------------------------------------------
class _Text:
    """GenString with its line iterator (str_GetNextLine)."""

    def __init__(self, data: str):
        k = data.find('\0')
        self.data = data if k < 0 else data[:k]
        self.pos = 0
        self.line_count = 0
        self.has_continue = False

    def next_line(self) -> Optional[str]:
        data = self.data
        n = len(data)
        start = self.pos
        self.has_continue = False
        if start >= n:
            return None
        i = start
        while i < n:
            c = data[i]
            if c == '\n':
                nxt = i + 1
                break
            if c == '\r':
                j = i
                while j + 1 < n and data[j + 1] == '\r':
                    j += 1
                if j + 1 < n and data[j + 1] == '\n':
                    j += 1
                nxt = j + 1
                break
            i += 1
        else:
            self.line_count += 1
            self.pos = n
            return data[start:].replace('\t', ' ').strip(' ')
        self.line_count += 1
        raw = data[start:i].replace('\t', ' ')
        self.has_continue = raw.endswith('\\')
        self.pos = nxt
        return raw.strip(' ')

    def rest(self) -> str:
        return self.data[self.pos:]


class RapTextReader:
    """Token source for the config parser.

    ``host`` supplies ``cb`` (noisy print), ``err`` (error print), ``warn``
    (classified warning), ``warn_only`` and ``options``.
    ``get_token`` returns 0 for a word/string token (in ``self.token``), the
    character code of a punctuation character, or an error code | ERR.
    """

    def __init__(self, host):
        self.host = host
        self.token = ''
        self.defs: Optional[DefList] = None
        self.filename = ''        # file being read right now
        self.main_filename = ''   # the file handed to rap_CreateMeta
        self.seen = 0             # 1 delete, 2 extern class, 4 import, 8 array +=/-=
        self.has_exec = 0
        self.has_include_test = 0
        self.cur_folder = ''
        self.skip = 0
        self.if_depth = 0
        self.buf = ''
        self.pos = 0
        self.expansions: List[Tuple[str, int]] = []
        self.includes: List[Tuple[str, int, str]] = []
        self.text = _Text('')
        self.saved_line = 0
        self.resolver = PathResolver()

    # -- life cycle ------------------------------------------------------------
    def open(self, filename: str, data: Optional[bytes] = None) -> bool:
        self.main_filename = filename
        self.filename = filename
        self.cur_folder = path_folder(filename)
        self.has_include_test = 0
        self.has_exec = 0
        self.seen = 0
        self.resolver = PathResolver(filename)
        if data is None:
            data = self.resolver.read(filename)
            if data is None:
                return False
        text = load_text(data)
        if text is None:
            return False
        self.text = _Text(text)
        self.defs = DefList(self)
        self.buf = ''
        self.pos = 0
        return True

    def close(self) -> None:
        self.if_depth = 0
        self.skip = 0
        self.expansions = []
        self.saved_line = self.text.line_count
        self.buf = ''
        self.pos = 0
        self.text = _Text('')
        self.includes = []
        self.defs = None

    @property
    def line(self) -> int:
        return self.text.line_count

    # -- lines -----------------------------------------------------------------
    def _next_line(self) -> Optional[str]:
        line = self.text.next_line()
        if line is not None:
            self.host.cb('%s\n' % line)
        return line

    def _clean_line(self) -> Optional[str]:
        """One line with comments removed and continuations joined."""
        out: List[str] = []

        def trim():
            s = ''.join(out).strip()
            out[:] = [s] if s else []

        while True:
            line = self._next_line()
            if line is None:
                return None
            i = 0
            again = False
            while i < len(line):
                c = line[i]
                if c == '"':
                    i += 1
                    out.append('"')
                    j = line.find('"', i)
                    if j >= 0:
                        out.append(line[i:j + 1])
                        i = j + 1
                elif c == '/':
                    if line.startswith('//', i):
                        trim()
                        break
                    if not line.startswith('/*', i):
                        out.append(c)
                        i += 1
                        continue
                    i += 2
                    while True:
                        while i >= len(line):
                            line = self._next_line()
                            if line is None:
                                raise RapThrow('eof reached inside a /*comment')
                            i = 0
                        at = i
                        i += 1
                        if line.startswith('*/', at):
                            break
                    i += 1
                    trim()
                else:
                    if c == '\\' and i + 1 == len(line) and self.text.has_continue:
                        if i == 0 or line[i - 1] != ' ':
                            out.append(' ')
                        again = True
                        break
                    out.append(c)
                    i += 1
            if again:
                continue
            s = ''.join(out)
            if s:
                return s
            out = []

    def _logical_line(self) -> Optional[str]:
        """Joins lines glued with the ``" \\n "`` multi-line string idiom."""
        acc: List[str] = []
        while True:
            line = self._clean_line()
            if line is None:
                return None
            more = False
            chars = list(line)
            i = 0
            while i < len(chars):
                if ''.join(chars[i:i + 6]) == '" \\n "':
                    chars[i:i + 6] = ['\n']
                elif ''.join(chars[i:]) == ' \\n':
                    chars[i:] = ['\n']
                    more = True
                    break
                i += 1
            acc.append(''.join(chars))
            if not more:
                return ''.join(acc)

    # -- characters --------------------------------------------------------------
    def _cur(self) -> str:
        return self.buf[self.pos] if self.pos < len(self.buf) else ''

    def peek(self) -> str:
        """Next raw character (after dropping finished macro expansions)."""
        while self.expansions:
            if self.pos < len(self.buf):
                break
            self.buf, self.pos = self.expansions.pop()
        return self._cur()

    def _raw_token(self) -> int:
        self.token = ''
        buf = self.buf
        n = len(buf)
        start = self.pos
        p = start
        while True:
            c = buf[p] if p < n else ''
            if c == '':
                if start != p:
                    break
                return E_NOTOKEN | ERR
            if c == ' ':
                if start != p:
                    break
                start += 1
                p += 1
                self.pos = p
                continue
            if c == '"':
                if start != p:
                    break
                p += 1
                self.pos = p
                while True:
                    if p >= n:
                        return E_QUOTES | ERR
                    ch = buf[p]
                    p += 1
                    self.pos = p
                    if ch == '"':
                        break
                break
            if not is_word(c):
                if start == p:
                    self.pos = p + 1
                    return ord(c)
                break
            p += 1
            self.pos = p
        self.token = buf[start:p]
        return 0

    def _discard_line(self) -> int:
        self.buf = ''
        self.pos = 0
        self.token = ''
        return 0

    # -- tokens ------------------------------------------------------------------
    def get_token(self, flags: int = 0) -> int:
        """flags: 2 rest of line, 4 no macro expansion, 8 stay on this line,
        0x20 end of line is an error, 0x40 do not swallow skipped (#if'd out)
        text."""
        while True:
            while True:
                v = self._token(flags)
                if v:
                    break
                if self.token != '':
                    break
            if v and (v & ERR):
                return v
            if (flags & 0x40) or not self.skip:
                break
        if self._cur() != M_GLUE:
            return v
        self.pos += 1
        if v:
            return v
        if is_word(self._cur()):
            saved = self.token
            self.get_token(0)
            self.token = saved + self.token
        return 0

    def _token(self, flags: int) -> int:
        while True:
            while self.expansions:
                if self.pos < len(self.buf):
                    return self._expanded_token(flags)
                self.buf, self.pos = self.expansions.pop()
            if self.pos < len(self.buf):
                break
            if flags & 8:
                return E_SEMICOLON | ERR
            if flags & 0x22:
                return E_EOL | ERR
            line = self._logical_line()
            if line is None:
                return E_EOF | ERR
            self.buf = line
            self.pos = 0
            if line[0] == '#':
                self.pos = 1
                r = self._raw_token()
                if r & ERR:
                    return r
                if r:
                    return E_UNKNOWN_HASH | ERR
                r = self._directive()
                if r:
                    return r
        if not (flags & 2):
            return self._expanded_token(flags)
        self.token = self.buf[self.pos:].strip(' ')
        self.pos = len(self.buf)
        return 0

    def _expanded_token(self, flags: int) -> int:
        r = self._raw_token()
        while True:
            if r & ERR:
                return r
            if self.skip:
                return self._discard_line()
            if r:
                return r
            if flags & 4:
                return 0
            tok = self.token
            if tok == '__LINE__':
                self.token = '%d' % self.text.line_count
                return 0
            if tok == '__FILE__':
                self.token = join_folder_file(getcwd_bs(), self.filename)
                return 0
            if tok == '__EVAL':
                return 0 if self._eval(True) else E_EVAL | ERR
            if tok == '__EXEC':
                break
            code, text = self.defs.expand()
            if code:
                return 0 if code == _NO_MACRO else code
            if text == '':
                self.token = ''
                return 0
            if text[0] == M_STRINGIZE:
                self.token = '"%s"' % text[1:]
                return 0
            if text == '"':
                return ord('"')
            self.expansions.append((self.buf, self.pos))
            self.buf = text
            self.pos = 0
            r = self._raw_token()
        if not self._eval(False):
            return E_EVAL | ERR
        if self.peek() == ';':
            self.get_token(0)
        return self.get_token(flags | 0x40)

    def _eval(self, is_eval: bool) -> bool:
        if self.get_token(0) != ord('('):
            return False
        if self.collect_args():
            return False
        if (self.host.options & 0x100) or path_name(self.main_filename).lower() == 'description.ext':
            return self.token.endswith(')')
        ev = self.defs.exec
        ev.unbinarisable = False
        if is_eval:
            res = ev.evaluate(self.token)
            if res is None:
                return False
            self.token = res
        elif not ev.execute(self.token):
            return False
        if ev.unbinarisable:
            self.has_exec = 1
        return True

    def collect_args(self) -> int:
        """After a '(': gathers text up to the matching ')' into the token."""
        s = '('
        depth = 0
        quoted = False
        while True:
            v = self.get_token(0x40)
            if v == 0:
                s += self.token
            elif v == 1:
                quoted = True
                s += '"'
            elif v == 40:
                s += '('
                depth += 1
            elif v == 41:
                s = s.strip()
                if depth:
                    depth -= 1
                    s += ')'
                else:
                    if quoted:
                        s += '"'
                    s += ')'
                    self.token = s
                    return 0
            elif v == 43:
                if quoted:
                    s = s.strip() + '"'
                    quoted = False
                s += '+'
            elif v == 44:
                s = s.strip() + ','
            elif v & ERR:
                return v
            else:
                s += chr(v)
            if self.peek() == ' ':
                s += ' '

    # -- directives ----------------------------------------------------------------
    def _rest_must_be_empty(self) -> int:
        r = self.get_token(2)
        if r == (E_EOL | ERR):
            return 0
        return r if r & ERR else E_EXTRANEOUS | ERR

    def _directive(self) -> int:
        name = self.token.lower()
        if name == 'pragma':
            self.get_token(2)
            return 0
        if name == 'uninclude':
            return 0 if self._uninclude() else E_UNINCLUDE | ERR
        if name == 'endif':
            depth = self.if_depth
            self.if_depth -= 1
            if depth == 0:
                return E_ENDIF | ERR
            if self.skip:
                self.skip -= 1
            return self._rest_must_be_empty()
        if name == 'else':
            if self.if_depth == 0:
                return E_ENDIF | ERR
            if self.skip:
                if self.skip == 1:
                    self.skip = 0
            else:
                self.skip = 1
            return self._rest_must_be_empty()
        if name == 'ifdef':
            return self._ifdef(True)
        if name == 'ifndef':
            return self._ifdef(False)
        if self.skip:
            return self._discard_line()
        if name == 'undef':
            r = self.get_token(2)
            if r == (E_EOL | ERR):
                return r
            if r & ERR:
                return r
            if self.defs.undef(self.token):
                return 0
            self.host.err('#undef %s\n' % self.token)
            return E_UNDEF | ERR
        if name == 'define':
            return self._define()
        if name == 'include':
            return self._include()
        if name == 'if':
            return self._if()
        return E_UNKNOWN_HASH | ERR

    def _ifdef(self, want_defined: bool) -> int:
        r = self.get_token(0x42 if self.skip else 0x64)
        if r == (E_EOL | ERR):
            return r
        self.if_depth += 1
        if self.skip:
            self.skip += 1
        else:
            if self.token.lower() == '__has_include':
                raise RapThrow('`#if(n)def __has_include` not supported\n')
            found = self.defs.find(self.token) is not None
            if found != want_defined:
                self.skip = 1
        return self._rest_must_be_empty()

    def _if(self) -> int:
        negate = False
        if self.skip:
            if self.get_token(0x42) == (E_EOL | ERR):
                return E_EOL | ERR
            self.if_depth += 1
            self.skip += 1
            return self._rest_must_be_empty()
        r = self.get_token(0x64)
        if r == (E_EOL | ERR):
            return r
        if r == ord('!'):
            negate = True
            if self.get_token(0x64) == (E_EOL | ERR):
                return E_EOL | ERR
        self.if_depth += 1
        if self.token.lower() != '__has_include':
            return E_UNKNOWN_IF | ERR
        if negate:
            raise RapThrow('`#if !__has_include` ! is not supported\n')
        self.has_include_test = 1
        if self.get_token(2) == (E_EOL | ERR):
            return E_EOL | ERR
        t = self.token
        if t[:1] != '(':
            return E_UNKNOWN_IF | ERR
        quoted = t[1:2] == '"'
        i = 2 if quoted else 1
        name = ''
        while True:
            c = t[i:i + 1]
            if c == '':
                return E_UNKNOWN_IF | ERR
            if c == ')':
                break
            if c == '"':
                if not quoted or t[i + 1:i + 2] != ')':
                    return E_UNKNOWN_IF | ERR
                break
            name += c
            i += 1
        if not self.resolver.is_file(name):
            self.skip = 1
        return 0

    def _define(self) -> int:
        r = self.get_token(0x44)
        if r:
            return r if r & ERR else E_DEFINE | ERR
        if self.peek() == '(':
            # the formal argument list is glued to the name
            s = self.token
            while True:
                if self.pos >= len(self.buf):
                    return E_NOTOKEN | ERR
                c = self.buf[self.pos]
                s += c
                self.pos += 1
                if c == ')':
                    break
            self.token = s
        name = self.token
        r = self.get_token(2)
        if r:
            if r != (E_EOL | ERR):
                return r if r & ERR else E_DEFINE | ERR
            value = ''
        else:
            value = self.token
        return self.defs.define(name, value)

    def _uninclude(self) -> bool:
        if not self.includes:
            return False
        fname, line, folder = self.includes.pop()
        self.text.line_count = line
        self.cur_folder = folder
        self.filename = fname
        return True

    def _resolve_include(self, path: str) -> Tuple[int, str]:
        """Applies the include search rules; returns (error, path to open)."""
        work = path
        dt = drive_type(work)
        rooted = False
        if dt == 1:
            rooted = True
        elif dt == 4:
            tried_cwd = False
            while True:
                if self._folder_is_root(self.cur_folder):
                    if self.cur_folder != '' or tried_cwd:
                        return E_DRIVE_SPEC | ERR, path
                    tried_cwd = True
                    self.cur_folder = getcwd_bs()
                    if self._folder_is_root(self.cur_folder):
                        return E_DRIVE_SPEC | ERR, path
                work = work[3:]
                self.cur_folder = self._parent_folder(self.cur_folder)
                if drive_type(work) != 4:
                    path = work
                    break
        elif dt != 0:
            return E_DRIVE_SPEC | ERR, path
        if not rooted:
            if self.cur_folder:
                path = join_folder_file(self.cur_folder, work)
            dt = drive_type(path)
            if dt not in (0, 1, 3):
                return E_DRIVE_SPEC | ERR, path
        self.cur_folder = path_folder(path)
        return 0, path

    @staticmethod
    def _folder_is_root(p: str) -> bool:
        dt = drive_type(p)
        if dt == 1:
            return len(p) == 1
        if dt == 3:
            return len(p) <= 3
        if dt == 5:
            return True
        return p == ''

    @staticmethod
    def _parent_folder(p: str) -> str:
        dt = drive_type(p)
        skip = {1: 1, 3: 3}.get(dt, 0)
        rest = p[skip:]
        if rest:
            k = last_slash(rest)
            rest = rest[:k] if k >= 0 else ''
        return p[:skip] + rest

    def _include(self) -> int:
        r = self.get_token(2)
        if r:
            return r
        t = self.token
        if t[:1] == '"':
            closer = '"'
        elif t[:1] == '<':
            closer = '>'
        else:
            return E_INCLUDE_SYNTAX | ERR
        body = t[1:]
        if len(body) < 4:
            return E_INCLUDE_SYNTAX | ERR
        k = body.find(closer)
        if k < 0 or body[k + 1:] != '':
            return E_INCLUDE_SYNTAX | ERR
        path = body[:k]
        self.includes.append((self.filename, self.text.line_count, self.cur_folder))
        err, path = self._resolve_include(path)
        if err:
            return err
        self.filename = path
        data = self.resolver.read(path)
        if data is None:
            self.host.err("\ncannot open '%s'\n" % path)
            self.host.err('missing: %s\r\n' % self.token)
            self._uninclude()
            return E_INCLUDE | ERR
        if self.pos < len(self.buf):
            self.host.err('garbage characters on same line after #include\n')
            return E_INCLUDE | ERR
        if len(self.expansions) > 1:
            self.host.err("a #define was used to #include a filename, it has additional processing that can't be expanded\n")
            return E_INCLUDE | ERR
        text = load_text(data)
        if text is None:
            self.host.err('missing: %s\r\n' % self.token)
            self._uninclude()
            return E_INCLUDE | ERR
        self.text = _Text('%s\r\n#uninclude //%s\r\n%s' % (text, path, self.text.rest()))
        return 0


def load_warning_flags() -> Tuple[int, int]:
    """(warning bits, error bits): the user's saved DePbo flags or defaults."""
    base = os.environ.get('LOCALAPPDATA')
    if base:
        try:
            with open(os.path.join(base, 'BisBox', 'DePbo', 'warning.flgs'), 'rb') as fh:
                raw = fh.read(24)
            if len(raw) >= 16:
                return struct.unpack('<QQ', raw[:16])
        except OSError:
            pass
    return WARNING_DEFAULTS, ERROR_DEFAULTS
