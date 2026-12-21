"""DeP3d: inspect, list and fix P3D models.

    DeP3d [+|-options..] AnyFolder | Anyfile[.p3d] | any list | "comma,separated,list"

Without options every model is opened and checked.  The options list named
selections, referenced files, properties and the bounding box, extract the
skeleton / materials of a binarised model, change properties, fix the common
authoring mistakes and convert a binarised model to "origami".  Anything that
changes a model rewrites the file it was read from.

Exit code 0 on success, 1 for usage problems, otherwise the DeP3d error code
of the model that stopped the run.
"""

from __future__ import annotations

import os
import sys
from typing import List, Optional

from .. import config as bbconfig
from ..depbo.chains import BisTokens, TokenPairs
from ..depbo.strings import (ArgSourceW, ArgType, BisError, FileStringW, FileTreeW, GenString,
                             RenamePackageW)

__all__ = ['main', 'PROGRAM', 'VERSION']

PROGRAM = 'DeP3d'
VERSION = 2.24

#: what the hidden ``$`` option stores as the wanted output type
_TO_MLOD = 0x4A5DAA
_ORIGAMI = 6

_UNIVERSAL_USAGE = (
    'ALL options are case InSenSITive\n'
    'Options can be catenated together or separated by whitespace (each spaced option needs'
    ' a +/- indicator)\n'
    'Eg -P -W, -pW, -P-w, and -P +w are mutually equivalent.\n'
    'option=anything must not have spaces\n'
    'Universal options for all exes.\n'
    '+|-? or empty cmdline: show this syntax\n'
    "+|-P: don't pause on completion\n"
    '+|-W: warnings are errors (see readme)\n'
    '+|-#: list cmdline arg,u,ments (must be first character in first arg)\n'
    'Specific options:\n'
)

_SPECIFIC_USAGE = (
    '<none> list type of p3d and nlods and verify integrity\n'
    '+|-S[nn] list named selections. (see readme)\n'
    '+|-Es extract skeleton(s) to <model.cfg>\n'
    '+|-Em extract rvmats to screen\n'
    '+|-Ex list skeleton name (if any) to screen\n'
    '+|-2 convert ofp binarised / unbinarised to arma mlod\n'
    '+|-O Origami\n'
    '+|-FL[nn] list files (see readme)\n'
    '+FX fix files (see readme)\n'
    '+|-GL[nn] [-lod=whatever] //list properties\n'
    '+|-GDname [-lod=whatever] //delete property\n'
    '+|-GSname=value [-lod=whatever] //add or change\n\n'
    '+|-LL list lods\n'
    '+|-LB list bounding box\n'
    '+|-DLnn delete physical lod nn\n'
)


def _err(text: str) -> None:
    sys.stdout.flush()
    sys.stderr.write(text)
    sys.stderr.flush()


def _out(text: str) -> None:
    sys.stdout.write(text)


def _callback(text: str) -> bool:
    """What the engine prints through: stdout, carriage returns dropped."""
    sys.stdout.write(text.replace('\r', ''))
    return True


# --------------------------------------------------------------------------- shared command line
# The banner, the options every tool understands and the closing pause.

class _Universal:
    """State of the options all tools understand."""

    def __init__(self):
        self.pause = True
        self.warnings_are_errors = False
        self.verify = False          # the undocumented V


def _banner(program: str, version: float, dll_version: str, args: List[str]) -> None:
    """``<program> Version x.yy, Dll z "subject"`` and the ``#`` argument dump.

    The subject is the first argument that is not an option: a folder as
    given, anything else without its path.  A ``#`` as second character of
    the first argument lists the arguments and is then taken out of it."""
    subject = 'no_file'
    for arg in args:
        if arg[:1] not in ('+', '-'):
            fs = FileStringW(arg)
            subject = arg if fs.fs_FolderExists() else fs.fs_ExtractFileOrFolder()
            break
    _err('%s Version %.2f, Dll %s "%s"\n' % (program, version, dll_version, subject))
    if args and args[0][1:2] == '#':
        _err('<argvars(%d) are:>\n' % (len(args) + 1))
        _out('%s\n' % (sys.argv[0] if sys.argv else program))
        for arg in args:
            _out('%s\n' % arg)
        _out('</argvars>\n\n')
        args[0] = args[0][:1] + args[0][2:]


def _option_start(arg: str) -> int:
    """1: ``arg`` is an option group (text after the sign follows), 0: it is
    not an option, -1: a lone ``+`` or ``-``."""
    if arg[:1] not in ('+', '-'):
        return 0
    return 1 if len(arg) > 1 else -1


def _parse_universal(letter: str, state: _Universal) -> bool:
    """One option letter no tool claimed.  False when nobody knows it
    (which includes ``?``: the caller then shows the syntax)."""
    letter = letter.upper()
    if letter == '#':
        return True
    if letter == 'P':
        state.pause = False
        return True
    if letter == 'V':
        state.verify = True
        return True
    if letter == 'W':
        state.warnings_are_errors = True
        return True
    return False


def _universal_usage() -> None:
    _err(_UNIVERSAL_USAGE)


def _leading_integer(text: str, at: int):
    """``[nn]`` of an option: (value, index behind its digits), or (-1, at)
    when the rest of the argument is not a whole number."""
    number = GenString(text[at:])
    if not number.str_IsInteger():
        return -1, at
    value = _signed(number.str_atoi())
    while at < len(text) and text[at].isdigit() and text[at].isascii():
        at += 1
    return value, at


def _signed(value: int) -> int:
    value &= 0xFFFFFFFF
    return value - 0x100000000 if value & 0x80000000 else value


def _pause() -> None:
    """``Press the ANY key`` (only waits when someone is there to press it)."""
    _err('\n%s\n' % 'Press the ANY key')
    try:
        if not sys.stdin.isatty():
            return
        if os.name == 'nt':
            import ctypes
            import msvcrt
            mode = ctypes.c_uint()
            handle = ctypes.c_void_p(msvcrt.get_osfhandle(sys.stdin.fileno()))
            if ctypes.windll.kernel32.GetConsoleMode(handle, ctypes.byref(mode)):
                msvcrt.getch()
        else:
            sys.stdin.readline()
    except (AttributeError, OSError, ValueError, KeyboardInterrupt):
        pass


# --------------------------------------------------------------------------- the tool

class _Usage(Exception):
    """Bad command line: show the syntax and exit with 1."""


class _Run:
    """The option values and counters of one invocation."""

    def __init__(self, dll):
        self.dll = dll
        self.p3d = dll.dll_GetDeP3d()
        self.universal = _Universal()
        self.rename = RenamePackageW()
        self.convert = 0             # wanted output type (O, $)
        self.rvmats = False          # Em
        self.skeleton = False        # Es / Ex
        self.skeleton_name = False   # Ex
        self.delete_lod = -1         # DLnn
        self.box = False             # LB
        self.set_property = False    # GS
        self.delete_property = False  # GD
        self.fix = False             # FX, R (and DL)
        self.selections = False      # S
        self.selection_flags = 0
        self.files = False           # FL
        self.file_flags = 0
        self.properties = False      # GL, LL
        self.property_flags = 0
        self.property_filter = ''    # GLname
        self.name: Optional[str] = None
        self.value: Optional[str] = None
        self.test = False            # T
        # lod=: 0 all, 1 by resolution, 2 by physical index
        self.lod_mode = 0
        self.lod_resolution = 0.0
        self.lod_index = 0
        self.all_lods = False
        self.selection_tokens = BisTokens()
        self.undecodable = 0
        self.files_changed = 0
        self.changes = 0

    # -- command line -------------------------------------------------------
    def usage(self) -> int:
        _err('\nSyntax:\n')
        _err('\n%s [+|-options..] AnyFolder | Anyfile[.p3d] | any list | "comma,separated,list"\n'
             % PROGRAM)
        _universal_usage()
        _err(_SPECIFIC_USAGE)
        return 1

    def _lod_option(self, text: str) -> bool:
        """``lod=whatever``: a resolution, a physical index, ``all`` or a lod name."""
        what = GenString(text)
        if what.str_IsFloat():
            self.lod_mode = 1
            self.lod_resolution = what.str_atof()
        elif what.str_IsInteger():
            self.lod_mode = 2
            self.lod_index = _signed(what.str_atoi())
        elif text.lower() == 'all':
            self.lod_mode = 0
        else:
            resolution = self.p3d.p3d_get_lodtype_res(text)
            if resolution != -1.0:
                self.lod_mode = 1
                self.lod_resolution = resolution
            else:
                # the syntax is shown and the run carries on
                return self.usage() != 0
        return True

    def _parse_group(self, text: str) -> None:
        """The letters of one ``+``/``-`` argument (sign already removed)."""
        at = 0
        end = len(text)
        while at < end:
            letter = text[at].upper()
            at += 1
            follower = text[at:at + 1].upper()
            if letter == '$':
                self.convert = _TO_MLOD
            elif letter == 'D':
                at += 1
                if follower != 'L':
                    raise _Usage()
                self.delete_lod, at = _leading_integer(text, at)
                if self.delete_lod == -1:
                    raise _Usage()
                self.fix = True
                return
            elif letter == 'E':
                at += 1
                if follower == 'M':
                    self.rvmats = True
                elif follower == 'S':
                    self.skeleton = True
                elif follower == 'X':
                    self.skeleton_name = True
                    self.skeleton = True
                else:
                    raise _Usage()
            elif letter == 'F':
                at += 1
                if follower == 'L':
                    self.files = True
                    self.file_flags, at = _leading_integer(text, at)
                elif follower == 'X':
                    self.fix = True
                else:
                    raise _Usage()
            elif letter == 'G':
                if at >= end:
                    raise _Usage()
                at += 1
                if follower == 'D':
                    self.delete_property = True
                    self.name = text[at:]
                    self.value = None
                    return
                if follower == 'L':
                    self.properties = True
                    if at < end:
                        self.property_filter = text[at:]
                        if GenString(self.property_filter).str_IsInteger():
                            self.property_flags, at = _leading_integer(text, at)
                            self.property_filter = ''
                        else:
                            self.name = text[at:]
                            return
                elif follower == 'S':
                    self.set_property = True
                    self.name, equals, self.value = text[at:].partition('=')
                    if not equals:
                        raise _Usage()
                    return
                else:
                    raise _Usage()
            elif letter == 'L':
                at += 1
                if follower == 'B':
                    self.box = True
                elif follower == 'L':
                    self.properties = True
                elif follower == 'O':
                    if text[at:at + 2].upper() != 'D=' or not self._lod_option(text[at + 2:]):
                        raise _Usage()
                    return
                else:
                    raise _Usage()
            elif letter == 'O':
                self.convert = _ORIGAMI
            elif letter == 'R':
                self.fix = True
            elif letter == 'S':
                self.selections = True
                self.selection_flags, at = _leading_integer(text, at)
            elif letter == 'T':
                self.test = True
            elif not _parse_universal(letter, self.universal):
                raise _Usage()

    def run(self, args: List[str]) -> int:
        args = list(args)
        _banner(PROGRAM, VERSION, self.dll.dll_GetVersionStr(), args)
        _out('=================\n')
        try:
            while args:
                kind = _option_start(args[0])
                if not kind:
                    break
                if kind != 1:
                    raise _Usage()
                self._parse_group(args.pop(0)[1:])
            if len(args) != 1:
                raise _Usage()
        except _Usage:
            return self.usage()
        if not self.lod_mode:
            self.all_lods = True
        if self.fix:
            self.universal.warnings_are_errors = False
        code = self.source(args[0])
        if self.undecodable:
            _out('%d undecodable files\n' % self.undecodable)
        if self.fix:
            _out('total files changed %d\n' % self.files_changed)
            _out('total changes changed %d\n' % self.changes)
        return code

    # -- what the argument names ---------------------------------------------
    def _open(self, source) -> int:
        return self.p3d.p3d_Open(source, int(self.universal.warnings_are_errors), _callback)

    def source(self, arg: str) -> int:
        kind = ArgSourceW().ags_type(arg, 'p3d')
        if kind == ArgType.FILE_WITH_EXT:
            return self.model(arg, False)
        if kind == ArgType.FOLDER:
            return self.folder(arg)
        if kind == ArgType.OTHER_FILE:
            return self.list_file(arg)
        if kind == ArgType.CSV_LIST:
            tokens = BisTokens()
            tokens.tkn_convert_csv(arg)
            for name in tokens.tkn_list():
                code = self.source(name)
                if code:
                    return code
            return 0
        if kind == ArgType.PBO:
            return self.pbo(arg)
        _err("\nfile doesn't exist\n")
        return self.usage()

    def list_file(self, path: str) -> int:
        text = GenString()
        if not text.ReadTextFile(path):
            _out('cannot load %s\n' % path)
            return 1
        while True:
            line = text.str_GetNextLine()
            if line is None:
                break
            _out('Reading %s\n' % line)
            code = self.source(line)
            if code:
                return code
        _out('done\n')
        return 0

    def folder(self, path: str) -> int:
        tree = FileTreeW()
        found = tree.ft_OpenDirNew(path, '*.p3d', 0)
        if found != 1:
            return 0 if found == 0 else 1
        while True:
            entry = tree.ft_GetEntry(2)
            if tree.ft_IsDir():
                code = self.folder(entry)
                if code == 42:
                    # an undecodable model ends its folder but not the scan
                    self.undecodable += 1
                    code = 0
            else:
                code = self.model(entry, True)
            if code:
                return code
            if not tree.ft_Next():
                return 0

    def model(self, path: str, in_folder: bool) -> int:
        _out('Processing %s\n' % path)
        code = self._open(path)
        if not code:
            _out('no errors\n')
            code = self.process(path, in_folder, False)
            if code == 101:
                code = 0
        return code

    def pbo(self, path: str) -> int:
        _out('Processing %s\n' % path)
        pbo = self.dll.dll_GetDePbo()
        if pbo.pbo_Open(path, 0, None):
            return 1
        found = False
        for entry in list(pbo._entries):
            name = entry.pbe_GetFilename()
            if not FileStringW(name).fs_CompareExt('.p3d'):
                continue
            _out('Processing %s\n' % name)
            found = True
            if self._open(entry):
                return 1
            code = self.process(name, True, True)
            if code and code != 101:
                return code
        if not found:
            _err('no p3ds found in pbo\n')
        return 0

    # -- one opened model -------------------------------------------------------
    def process(self, path: str, in_folder: bool, in_pbo: bool) -> int:
        p3d = self.p3d
        if self.convert:
            if in_pbo:
                return 1
            return self.convert_model(path)
        if self.rvmats:
            if not in_pbo:
                text = p3d.p3d_ExtractRvmats()
                if text:
                    _out(text)
                    return 0
                _err('not an odol, or no rvmats\n')
            return 1
        if self.skeleton:
            if in_pbo:
                return 1
            return self.extract_skeleton(in_folder)
        if self.delete_lod != -1:
            if in_pbo:
                return 1
            code = p3d.p3d_delete_lod(self.delete_lod)
            if code:
                _err(p3d.ErrorString(code))
                return code
            return self.save(path, -1)
        if self.box:
            self.list_box()
            return 0
        if self.set_property or self.delete_property:
            return 1 if in_pbo else self.edit_properties(path)
        if self.fix:
            return 1 if in_pbo else self.fix_model(path)
        if self.selections:
            return self.list_selections()
        if self.files:
            return self.list_files()
        if self.properties:
            return self.list_properties()
        if not self.test:
            return 0
        if in_pbo:
            return 1
        return self.test_model()

    def convert_model(self, path: str) -> int:
        wanted = self.convert
        kind = self.p3d.p3d_GetType()
        if wanted == _ORIGAMI:
            if kind < 40:
                _out('origami can only happen for arma/dayz binarised p3ds\n')
                return 101
        elif wanted == _TO_MLOD:
            wanted = 2
        else:
            _out('output wanted is a type %d\n' % wanted)
            return 101
        _out('converting to type %d\n' % wanted)
        if kind == 2:
            _out('source is already an arma mlod\n')
            return 0
        return self.save(path, wanted)

    def extract_skeleton(self, in_folder: bool) -> int:
        p3d = self.p3d
        if not p3d.p3d_IsArmaOdol(-1):
            _err('DeP3d is not in odolArma format\n')
            return int(not in_folder)
        if self.skeleton_name:
            name = p3d.p3d_get_skelname()
            if name:
                _out('skelname=%s\n' % name)
            return 0
        text = p3d.p3d_ExtractModelCfg()
        if not text:
            _err('p3d has no skeleton\n')
            return int(not in_folder)
        io = p3d.GetIO()
        target = FileStringW(io.io_GetOpenedFileName(0))
        target.fs_ReplaceExt('cfg')
        if not io.io_write_file(str(target), text, 1):
            _err('cannot create %s\n' % target)
            return 1
        _out('output is to %s\n' % target.fs_ExtractFileOrFolder())
        return 0

    def list_box(self) -> None:
        info = self.p3d.p3d_GetModelInfo()
        if info is None:
            return
        size = self.p3d.p3d_get_dimensions()
        _out('box min: %6.2f,%6.2f,%6.2f\n' % tuple(info.bbox_min))
        _out('box max: %6.2f,%6.2f,%6.2f\n' % tuple(info.bbox_max))
        _out('size:\t %6.2f      x   %0.2f\n' % (size[0], size[1]))
        _out('cog (bounding center): %6.2f,%6.2f,%6.2f\n' % tuple(info.bounding_center))

    def save(self, path: str, kind: int) -> int:
        """Write the model over the file it came from, through a temporary."""
        p3d = self.p3d
        if kind == -1:
            _out('saving file\n')
            kind = p3d.p3d_GetType()
        if not self.rename.rnp_BuildOutputs(0, path, 'p3d', None, None):
            return 1
        temp = self.rename.rnp_GetFileName(3)
        _out('Creating temp file %s...\n' % temp)
        code = p3d.p3d_Create(temp, kind)
        if not code and self.universal.verify:
            _out('Verifying %s...\n' % temp)
            code = p3d.p3d_Open(temp, 0, _callback)
        sys.stdout.flush()
        return self.rename.rnp_CloseOutputs(code)

    def test_model(self) -> int:
        p3d = self.p3d
        name = 'test.p3d'
        _out('\ncreating testfile %s....\n' % name)
        code = p3d.p3d_Create(name, p3d.p3d_GetType())
        if not code:
            _out('verifying testfile....\n')
            code = self._open(name)
        return code

    # -- lists ---------------------------------------------------------------------
    def list_selections(self) -> int:
        p3d = self.p3d
        flags = self.selection_flags
        tokens = self.selection_tokens
        summary = bool(flags & 0x10)
        _out('<Named Selections...>\n')
        if summary:
            tokens.DeleteAllChain()
        for index in range(p3d.p3d_GetLodCount()):
            if not summary:
                tokens.DeleteAllChain()
            lod = p3d.p3d_get_lod(index)
            name = p3d.p3d_get_name_selection_str(True, lod)
            while name is not None:
                if not flags & 8 or name[:6].lower() != 'proxy:':
                    tokens.tkn_add(name, ~flags & 2)
                name = p3d.p3d_get_name_selection_str(False, lod)
            if not summary and (not flags & 4 or not tokens.IsEmpty()):
                _out(' Lod %u:\t%s\n' % (index, p3d.p3d_get_lodtype_str(index, False)))
                self._print_tokens(tokens, flags, '  %s\n')
        if summary:
            self._print_tokens(tokens, flags, '  %s\n')
        _out('</Named Selections>\n')
        return 0

    @staticmethod
    def _print_tokens(tokens: BisTokens, flags: int, fmt: str) -> None:
        if not flags & 1:
            tokens.tkn_sort(0)
        for name in tokens.tkn_list():
            _out(fmt % name)

    def list_files(self) -> int:
        p3d = self.p3d
        flags = self.file_flags
        tokens = BisTokens()
        name = p3d.p3d_GetGenStringFilenames(1)
        while name is not None:
            tokens.tkn_add(name, ~flags & 2)
            name = p3d.p3d_GetGenStringFilenames(0)
        self._print_tokens(tokens, flags, '%s\n')
        return 0

    def _lod_properties(self) -> None:
        """The properties of the lod ``lod=`` selects."""
        p3d = self.p3d
        flags = self.property_flags
        if self.lod_mode == 1:
            selector = float(self.lod_resolution)
            self.lod_index = -1
        elif self.lod_mode == 2:
            selector = int(self.lod_index)
        else:
            return
        label = p3d.p3d_get_lodtype_str(selector, False)
        pairs = TokenPairs()
        for name, value in p3d.p3d_get_properties_copy_of(selector) or ():
            pairs.tkn_add(name, value)
        if pairs.IsEmpty() and flags & 4:
            return
        if not flags & 2:
            pairs.tkn_make_lower()
        if not flags & 1:
            pairs.tkn_sort(0)
        if self.property_filter and pairs.tkn_find(self.property_filter, 0) is None:
            return
        _out('Lod%d: <%s>\n' % (self.lod_index, label))
        for name, value in pairs.tkn_list():
            _out("  '%s'='%s'\n" % (name, value))

    def list_properties(self) -> int:
        p3d = self.p3d
        info = p3d.p3d_GetModelInfo()
        if info is not None:
            _out('modelinfo.class=%s\n' % info.class_type)
            _out('modelinfo.damage=%s\n' % info.destruct_type)
            _out('modelinfo.map=%s\n' % info.p3dinfo_get_mapinfo_type_str())
        if not self.all_lods:
            self._lod_properties()
            return 0
        self.lod_mode = 2
        count = p3d.p3d_GetLodCount()
        self.lod_index = 0
        while self.lod_index < count:
            self._lod_properties()
            self.lod_index += 1
        return 0

    # -- changes ----------------------------------------------------------------------
    def _set(self) -> int:
        if self.lod_mode == 1:
            return self.p3d.p3d_set_property(self.name, self.value, float(self.lod_resolution))
        return self.p3d.p3d_set_property(self.name, self.value, int(self.lod_index))

    def edit_properties(self, path: str) -> int:
        p3d = self.p3d
        if not self.all_lods:
            if self.lod_mode not in (1, 2):
                return 101
            code = self._set()
            if code:
                return code
        else:
            # every lod: a value only replaces, it is never added
            self.lod_mode = 2
            count = p3d.p3d_GetLodCount()
            changed = False
            self.lod_index = 0
            while self.lod_index < count:
                wanted = True
                if self.value:
                    have = p3d.p3d_get_properties_copy_of(int(self.lod_index)) or ()
                    wanted = any(name.lower() == self.name.lower() for name, _ in have)
                if wanted:
                    code = self._set()
                    if not code:
                        changed = True
                    elif code != 101:
                        return code
                self.lod_index += 1
            if not changed:
                return 101
        self.list_properties()
        return self.save(path, -1)

    def fix_model(self, path: str) -> int:
        p3d = self.p3d
        slashes = 0
        cases = 0
        name = p3d.p3d_GetGenStringFilenames(1)
        while name is not None:
            fixed = name
            if fixed[:1] in ('\\', '/'):
                slashes += 1
                fixed = fixed[1:]
            elif fixed[1:3] == ':\\':
                slashes += 1
                fixed = fixed[3:]
            if any('A' <= c <= 'Z' for c in name):
                cases += 1
                fixed = GenString(fixed).str_ToLower()
            if fixed != name:
                p3d._set_current_filename(str(fixed))
            name = p3d.p3d_GetGenStringFilenames(0)
        _out('%d changes found for leading slash\n' % slashes)
        _out('%d changes found for upper case\n' % cases)
        flags = p3d.p3d_remove_obsolete_flags()
        _out('%d obsolete flags removed\n' % flags)
        spaces = p3d.p3d_has_trailing_spaces()
        _out('%d changes found for trailing spaces and/or control chars\n' % spaces)
        damage = 0
        for index in range(p3d.p3d_GetLodCount()):
            value = p3d.p3d_get_property('dammage', index)
            if value:
                damage += 1
                p3d.p3d_set_property('dammage', '', index)
                if p3d.p3d_get_property('damage', index) is None:
                    p3d.p3d_set_property('damage', value, index)
        _out('%d changes found for dammage=anything\n' % damage)
        if not slashes + cases + flags + spaces + damage:
            return 0
        self.changes += 1
        self.files_changed += 1
        return self.save(path, -1)


def main(argv: Optional[List[str]] = None) -> int:
    args = list(sys.argv[1:] if argv is None else argv)
    try:
        args = bbconfig.activate_from_command_line(args)
    except bbconfig.ConfigError as error:
        sys.stderr.write('%s\n' % error)
        return 1
    from ..depbo.bisdll import BisDLL
    from ..depbo._p3d_odol import P3dError
    run = _Run(BisDLL())
    try:
        code = run.run(args)
    except KeyboardInterrupt:
        _err('user cancelled\n')
        code = 1
    except BisError as error:
        _err('%s\n' % error)
        code = 1
    except P3dError as error:
        _err('exe returned code %d\n' % error.code)
        code = 1
    except Exception:
        _err('unknown exception\n')
        code = 1
    sys.stdout.flush()
    if run.universal.pause:
        _pause()
    return code


if __name__ == '__main__':
    sys.exit(main())
