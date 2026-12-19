"""BisDLL: entry point that owns one instance of every engine.

Holds ``BisDLL``, ``BisTools`` and ``warn_and_error_class``.
"""

from __future__ import annotations

import enum
import os
import struct
import sys
from typing import Callable, Optional

from .strings import FileStringW

__all__ = ['BisDLL', 'BisTools', 'warn_and_error_class', 'WarnFlags', 'WarnSelect', 'BisToolIndex',
           'BisToolGame', 'DLL_VERSION', 'DLL_VERSION_STR']

DLL_VERSION = 10.21
DLL_VERSION_STR = '10.21'


# --------------------------------------------------------------------------- warnings and errors

class WarnFlags(enum.IntFlag):
    """Categories of lint-style diagnostics (``BisFileIO.io_show_warning_or_error``).

    Each bit can be enabled as a warning, as an error (the build stops), or not
    at all.  Names follow the messages that are printed; the three
    ``UNKNOWN_*`` bits are present in the defaults but nothing reports them.
    """
    MACRO_TRAILING_SEMICOLON = 0x00000001   # "macro '%s': trailing ; should be in each caller"
    DEFINE_NOT_UPPER_CASE = 0x00000004      # "#define `%s` is not FULL_UPPER_CASE", "Argument '%s' is not used"
    UNNECESSARY_HASH_HASH = 0x00000010      # "unnecessary leading/trailing ## separator"
    NOTICE = 0x00000020                     # free-form rapify notices
    UNQUOTED_SPACES = 0x00000040            # "string has unquoted spaces or missing semi colon"
    QUADTREE_UNCOMPRESSED = 0x00000100      # wrp: "%s quadtree is uncompressed"
    BISIGN_OBSOLETE = 0x00000200            # bikey/bisign: "type is obsolete"
    ODOL_RESIDUAL = 0x00000400              # p3d: "V7 residue of %d bytes"
    ODOL_DUPLICATED_LOD = 0x00000800        # p3d: "duplicated physical lods"
    LOD_PROPERTIES = 0x00001000             # p3d: property / named selection oddities
    UNKNOWN_MAP_ICON = 0x00002000           # p3d: "modelinfo.maptype = %d is unknown"
    UNKNOWN_4000 = 0x00004000
    BAD_SHA = 0x00008000                    # pbo: "Bad Sha"
    CUTSCENES_EXIST = 0x00010000            # "do not put cutscenes in your pbo" (missions too)
    BAD_MAPINFO_SIZE = 0x00020000           # wrp: "MapInfoSize is incorrect"
    PREFIX_DEPRECATED = 0x00040000          # "$PBOPREFIX$ (no ext) has been deprecated"
    BINARISE_ERRORS = 0x00080000            # pboProject: binarise reported errors
    BINARISE_WARNINGS = 0x00100000          # pboProject: binarise reported warnings
    DEWSS_WARNINGS = 0x00200000             # "wav riff format overall size doesn't match"
    SOURCE_FOLDER = 0x00400000              # pboProject: a "source" folder inside the project
    UNKNOWN_800000 = 0x00800000
    UNKNOWN_1000000 = 0x01000000
    SPURIOUS_BONE = 0x02000000              # "skeleton class '%s' is missing rtm bone '%s'"
    UPPER_CASE_RESERVED = 0x04000000        # "FULL_UPPER_CASE is the preserve of #defines"
    TOWN_NAMES = 0x08000000                 # "the names class requires a minimum of five locations"
    DAMAGE_RVMATS = 0x10000000              # "class damage.mat ..." problems
    PREFIX_OVERRIDE = 0x20000000            # "$prefix$ contains a different prefix over-ride"


class WarnSelect(enum.IntFlag):
    """Argument of :meth:`warn_and_error_class.get_warnings_errors_or_both`."""
    WARNINGS = 1
    ERRORS = 2
    BOTH = 3


_WARNING_DEFAULTS = 0x23F3FF65
_ERROR_DEFAULTS = 0x100BE560
_FLAGS_FILE = 'BisBox\\DePbo\\warning.flgs'
_MASK64 = 0xFFFFFFFFFFFFFFFF


class warn_and_error_class:
    """Which :class:`WarnFlags` are reported as warnings and which are errors.

    The settings are shared by all the tools through the file
    ``%LOCALAPPDATA%\\BisBox\\DePbo\\warning.flgs`` (three little-endian
    64 bit words: warnings, errors, reserved).  A new object loads that file,
    falling back to the built-in defaults.  Where ``LOCALAPPDATA`` is not set
    the store is a per-process memory slot instead.
    """

    _memory_store: Optional[bytes] = None

    def __init__(self):
        self._warnings = 0
        self._errors = 0
        self._reserved = 0
        self.rw_warning_and_error_flags(True)

    @staticmethod
    def _flags_path() -> Optional[str]:
        base = os.environ.get('LOCALAPPDATA')
        if not base:
            return None
        return FileStringW().fs_format_folder_and_file(base, _FLAGS_FILE)

    def get_warning_flag_defaults(self) -> int:
        return _WARNING_DEFAULTS

    def get_error_flag_defaults(self) -> int:
        return _ERROR_DEFAULTS

    def set_hard_defaults(self) -> None:
        self._warnings = self.get_warning_flag_defaults()
        self._errors = self.get_error_flag_defaults()

    def rw_warning_and_error_flags(self, read: bool) -> bool:
        """Load (``read``) or save the flags.  ``False`` when that fails; a failed load sets the defaults."""
        path = self._flags_path()
        if not read:
            blob = struct.pack('<3Q', self._warnings & _MASK64, self._errors & _MASK64,
                               self._reserved & _MASK64)
            if path is None:
                type(self)._memory_store = blob
                return True
            fs = FileStringW(path)
            fs.fs_mkdir(fs.fs_ExtractDriveAndPath())
            try:
                with open(os.fspath(fs), 'wb') as handle:
                    handle.write(blob)
                return True
            except OSError as exc:
                sys.stderr.write('cannot write hard flags file\n%s\n%s\n' % (path, exc.strerror))
                return False
        blob = None
        if path is None:
            blob = type(self)._memory_store
        else:
            try:
                with open(os.fspath(FileStringW(path)), 'rb') as handle:
                    blob = handle.read(24)
            except OSError:
                blob = None
        if blob is None:
            self.set_hard_defaults()
            return False
        if len(blob) == 24:
            self._warnings, self._errors, self._reserved = struct.unpack('<3Q', blob)
        return True

    def get_warnings_errors_or_both(self, which: int = WarnSelect.BOTH) -> int:
        """The warning mask (1), the error mask (2) or both OR'ed together (3)."""
        result = 0
        if which & 2:
            result = self._errors
        if which & 1:
            result |= self._warnings
        return result

    def set_warning_flag(self, flags: int) -> None:
        self._warnings |= flags

    def set_error_flag(self, flags: int) -> None:
        self._errors |= flags

    def clr_warning_flag(self, flags: int) -> None:
        self._warnings &= ~flags & _MASK64

    def clr_error_flag(self, flags: int) -> None:
        self._errors &= ~flags & _MASK64


# --------------------------------------------------------------------------- Bohemia's tools

class BisToolIndex(enum.IntEnum):
    """What :meth:`BisTools.bt_get_exe_path` can locate (OR with a :class:`BisToolGame`)."""
    BINARIZE = 0
    DSSIGNFILE = 1
    PAL2PACE = 2            # Arma 2: Pal2PacE.exe; Arma 3 / DayZ: ImageToPAA.exe
    IMAGETOPAA = 2
    DSCREATEKEY = 3
    BINARIZE_X64 = 4        # Arma 3 only
    EXCLUDE_LST = 5         # FileBank's / PboUtils' exclude.lst (Arma 3, DayZ)
    RAPIFY = 0x2000         # the bisbox tools themselves; only without a game flag
    MAKEPBO = 0x2001
    DEP3D = 0x2002
    DETEX = 0x2003
    DEWSS = 0x2004


class BisToolGame(enum.IntFlag):
    """Which tool set to look in."""
    ARMA2 = 0
    ARMA3 = 0x4000
    DAYZ = 0x8000


HKCU = 'HKCU'
HKLM = 'HKLM'

RegistryReader = Callable[[str, str, str], object]

# index -> slot within a tool set
_SLOT_OF_INDEX = {0: 0, 1: 3, 2: 2, 3: 4, 4: 1, 5: 6,
                  0x2000: 7, 0x2001: 8, 0x2002: 9, 0x2003: 10, 0x2004: 11}
_OWN_TOOLS = ('rapify', 'makepbo', 'dep3d', 'detex', 'dewss')


def _winreg_read(hive: str, subkey: str, value: str):
    """Read one registry value; ``None`` when missing (always, off Windows)."""
    try:
        import winreg
    except ImportError:
        return None
    root = winreg.HKEY_CURRENT_USER if hive == HKCU else winreg.HKEY_LOCAL_MACHINE
    try:
        with winreg.OpenKey(root, subkey) as key:
            return winreg.QueryValueEx(key, value)[0]
    except OSError:
        return None


class BisTools:
    """Finds Bohemia's (and the bisbox tools') executables through the registry.

    Paths come back wrapped in double quotes, ready for a command line; ``''``
    means "not installed".  The lookup is done once, on first use:

    =====================  ========================================================================
    Arma 2 set
    binarize               HKLM ``Software\\BiStudio\\Binarize``: ``path`` + ``exe``
    dsSignFile             HKLM ``Software\\BiStudio\\dsSignFile``: ``path`` + ``exe``
    dsCreateKey            same key's ``path`` + ``DSCreateKey.exe``
    Pal2PacE               HKLM ``Software\\BiStudio\\TextureConvert``: ``main`` + ``Pal2Pace.exe``
    Arma 3 set (0x4000)
    binarize               HKCU ``Software\\Bohemia Interactive\\Binarize``: ``path`` + ``exe``
    binarize_x64           ``binarize_x64.exe`` next to it
    dsSignFile             HKCU ``Software\\Bohemia Interactive\\DSSignfile``: ``path`` + ``exe``
    dsCreateKey            HKCU ``Software\\Bohemia Interactive\\dscreatekey``: ``path`` + ``exe``
    ImageToPAA             HKCU ``Software\\Bohemia Interactive\\imagetopaa``: ``path`` + ``exe``
    exclude.lst            in the folder of HKCU ``Software\\Bohemia Interactive\\FileBank``
    DayZ set (0x8000)      HKCU ``Software\\Bohemia Interactive\\Dayz Tools``: ``path`` +
                           ``bin\\binarize\\binarize.exe``, ``bin\\dsUtils\\dsSignFile.exe``,
                           ``bin\\dsUtils\\dscreatekey.exe``, ``bin\\ImageToPAA\\ImageToPAA.exe``,
                           ``bin\\PboUtils\\exclude.lst``
    bisbox tools          HKCU ``Software\\BisBox\\<tool>``: ``exe`` (and ``version``)
    =====================  ========================================================================

    Every key is also tried under ``Software\\Wow6432Node``.
    """

    def __init__(self, registry: Optional[RegistryReader] = None):
        """``registry(hive, subkey, value)`` replaces the Windows registry (for tests)."""
        self._registry = registry or _winreg_read
        self._located = False
        self._sets = {0: [''] * 12, 0x4000: [''] * 12, 0x8000: [''] * 12}
        self._versions = [0] * 5
        self._missing = 0       # something registered was not found on disk
        self._games = 0         # 1 Arma 2, 2 Arma 2 OA, 4 Arma 3 registered

    # -- registry helpers
    def _reg_str(self, hive: str, subkey: str, value: str) -> Optional[str]:
        for prefix in ('Software\\', 'Software\\Wow6432Node\\'):
            found = self._registry(hive, prefix + subkey, value)
            if isinstance(found, str):
                return found.split('\0', 1)[0]
        return None

    def _join_quoted(self, folder: str, file: str) -> str:
        """``"folder\\file"`` when that file exists, else ``''`` (and note the miss)."""
        fs = FileStringW()
        fs.fs_format_folder_and_file(folder, file)
        if fs.fs_Exists(1):
            return '"%s"' % fs
        self._missing = 1
        return ''

    def _path_exe(self, subkey: str, hive: str) -> str:
        path = self._reg_str(hive, subkey, 'path')
        if path is None:
            return ''
        exe = self._reg_str(hive, subkey, 'exe')
        if exe is None:
            return ''
        return self._join_quoted(path, exe)

    def _own_exe(self, tool: str) -> str:
        value = self._reg_str(HKCU, 'BisBox\\' + tool, 'exe')
        if value is None:
            return ''
        if value.endswith('"'):
            value = value[:-1]
        return value if FileStringW().fs_Exists(1, value) else ''

    def _own_version(self, tool: str) -> int:
        value = self._registry(HKCU, 'Software\\BisBox\\' + tool, 'version')
        if not isinstance(value, int) or isinstance(value, bool):
            return 0
        value &= 0xFFFFFFFF
        return 0 if value == 0xFFFFFFFF else value

    def _locate(self) -> int:
        if self._located:
            return 1
        self._located = True
        self._missing = 0
        self._games = 0
        a2, a3, dayz = self._sets[0], self._sets[0x4000], self._sets[0x8000]
        fs = FileStringW()
        for bit, key in ((1, 'Bohemia Interactive Studio\\Arma 2'), (2, 'Bohemia Interactive Studio\\ArmA 2 OA'),
                         (4, 'Bohemia Interactive\\ArmA 3')):
            if self._reg_str(HKLM, key, 'main') is not None:
                self._games |= bit

        a2[0] = self._path_exe('BiStudio\\Binarize', HKLM)
        a3[0] = self._path_exe('Bohemia Interactive\\Binarize', HKCU)
        if a3[0]:
            fs.SetString(a3[0][1:])
            fs.fs_ReplaceFileOrFolder('binarize_x64.exe')
            if fs.fs_Exists(1):
                a3[1] = '"%s"' % fs
            else:
                self._missing = 1

        filebank = self._path_exe('Bohemia Interactive\\FileBank', HKCU)
        if filebank:
            fs.SetString(filebank.replace('"', ''))
            fs.fs_RemoveFileOrFolder()
            if fs.fs_Exists(1):
                self._missing = 1
            else:
                a3[6] = '"%s"' % FileStringW().fs_format_folder_and_file(str(fs), 'exclude.lst')

        folder = self._reg_str(HKLM, 'BiStudio\\dsSignFile', 'path')
        if folder is not None and fs.fs_Exists(2, folder):
            a2[4] = self._join_quoted(folder, '\\DSCreateKey.exe')
        a2[3] = self._path_exe('BiStudio\\dsSignFile', HKLM)
        a3[3] = self._path_exe('Bohemia Interactive\\DSSignfile', HKCU)
        a3[4] = self._path_exe('Bohemia Interactive\\dscreatekey', HKCU)

        texture = self._reg_str(HKLM, 'BiStudio\\TextureConvert', 'main')
        if texture is not None:
            a2[2] = self._join_quoted(texture, '\\Pal2Pace.exe')
        a3[2] = self._path_exe('Bohemia Interactive\\imagetopaa', HKCU)

        folder = self._reg_str(HKCU, 'Bohemia Interactive\\Sound Tools', 'path')
        if folder is not None:
            if fs.fs_Exists(2, folder):
                a3[5] = self._join_quoted(folder, '\\wavtolip.exe')
            else:
                self._missing = 1

        folder = self._reg_str(HKCU, 'Bohemia Interactive\\Dayz Tools', 'path')
        if folder is not None:
            if fs.fs_Exists(2, folder):
                dayz[0] = self._join_quoted(folder, '\\bin\\binarize\\binarize.exe')
                dayz[3] = self._join_quoted(folder, '\\bin\\dsUtils\\dsSignFile.exe')
                dayz[4] = self._join_quoted(folder, '\\bin\\dsUtils\\dscreatekey.exe')
                dayz[2] = self._join_quoted(folder, '\\bin\\ImageToPAA\\ImageToPAA.exe')
                dayz[6] = self._join_quoted(folder, '\\bin\\PboUtils\\exclude.lst')
            else:
                self._missing = 1

        for i, tool in enumerate(_OWN_TOOLS):
            a2[7 + i] = self._own_exe(tool)
        self._versions = [self._own_version(tool) for tool in _OWN_TOOLS]
        return 1

    # -- lookups
    def bt_get_exe_path(self, index: int) -> str:
        """Quoted path of a tool, ``''`` when it is not installed.

        ``index`` is a :class:`BisToolIndex`, OR'ed with ``0x4000`` for the
        Arma 3 tools or ``0x8000`` for the DayZ tools (default: Arma 2).
        """
        self._locate()
        if index & 0x8000:
            tools = self._sets[0x8000]
        else:
            tools = self._sets[0x4000 if index & 0x4000 else 0]
        slot = _SLOT_OF_INDEX.get(index & 0xFFFF3FFF)
        return '' if slot is None else tools[slot]

    def bt_get_exe_version(self, index: int) -> int:
        """Registered version of one of the bisbox tools (``BisToolIndex.RAPIFY`` ...), 0 when unknown."""
        self._locate()
        which = (index & 0xFFFF3FFF) - 0x2000
        return self._versions[which] if 0 <= which <= 4 else 0

    def bt_missing(self) -> bool:
        """Was something registered but not on disk?"""
        self._locate()
        return bool(self._missing)


# --------------------------------------------------------------------------- BisDLL

class BisDLL:
    """Owns one lazily created instance of every engine, the tool locator and the warning flags."""

    def __init__(self):
        self._engines: dict = {}
        self._warnings = warn_and_error_class()

    def _engine(self, key: str, module: str, cls: str):
        engine = self._engines.get(key)
        if engine is None:
            import importlib
            engine = getattr(importlib.import_module('.' + module, __package__), cls)(self)
            self._engines[key] = engine
        return engine

    def dll_GetVersion(self) -> float:
        return DLL_VERSION

    def dll_GetVersionStr(self) -> str:
        return DLL_VERSION_STR

    def dll_get_warnings_and_errors(self) -> warn_and_error_class:
        return self._warnings

    def is_subscriber(self) -> bool:
        """Always ``True``: there is no licensing."""
        return True

    def dll_GetBisTools(self) -> BisTools:
        tools = self._engines.get('BisTools')
        if tools is None:
            tools = self._engines['BisTools'] = BisTools()
        return tools

    def dll_GetDePbo(self):
        return self._engine('DePbo', 'pbo', 'DePbo')

    def dll_GetRap(self):
        return self._engine('Rapify', 'rap', 'Rapify')

    def dll_GetDeRap(self):
        return self._engine('DeRap', 'rap', 'DeRap')

    def dll_GetDeP3d(self):
        return self._engine('DeP3d', 'p3d', 'DeP3d')

    def dll_GetDeWrp(self):
        return self._engine('DeWrp', 'wrp', 'DeWrp')

    def dll_GetDePew(self):
        return self._engine('DePew', 'pew', 'DePew')

    def dll_GetDeRtm(self):
        return self._engine('DeRtm', 'rtm', 'DeRtm')

    def dll_GetDeWss(self):
        return self._engine('BisSound', 'sound', 'BisSound')

    def dll_GetDeTex(self):
        return self._engine('DeTex', 'tex', 'DeTex')

    def dll_GetDePax(self):
        return self._engine('DePax', 'tex', 'DePax')

    def dll_GetDeKey(self):
        return self._engine('DeKey', 'key', 'DeKey')

    def dll_GetDeAnm(self):
        return self._engine('DeAnm', 'anm', 'DeAnm')

    def dll_GetDeFxy(self):
        return self._engine('DeFxy', 'fxy', 'DeFxy')

    def dll_GetDeForge(self):
        return self._engine('DeForge', 'forge', 'DeForge')
