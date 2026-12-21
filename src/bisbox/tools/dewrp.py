"""DeWrp: terrain (wrp) checker and lister.

    dewrp [+|-options] filename[.wrp]
    dewrp -Z rvmat_folder \\some\\where\\layers.cfg

The file is a wrp, a pbo holding one, or a folder (every ``*.wrp`` below it).
Without a listing option the terrain is read, checked and its sizes shown.

Exit code 0 on success, 1 for usage problems and always for ``-Z``, otherwise
the DeWrp, DePbo or Rapify error code.
"""

from __future__ import annotations

import math
import os
import shutil
import struct
import sys
from typing import List, Optional

from .. import config as bbconfig
from ..depbo import brand
from ..depbo.bisdll import BisDLL
from ..depbo.chains import BisTokens
from ..depbo.strings import BisError, FileStringA, FileStringW, FileTreeW, GenString

VERSION = 2.07
PROGRAM = 'DeWrp'

# what a run does once the terrain is open
MODE_CHECK = 0
MODE_TEST = 1           # -T (not in the usage text): write it back and read that
MODE_IDS = 2            # -I
MODE_LAND_CLASSES = 3   # -L
MODE_OBJECTS = 4        # -O
MODE_OBJECTS_NO_ID = 5  # -D
MODE_SPLIT = 6          # -S

FILE_KIND_WRP = 22
WRP_LAYER_FILES = 16    # DeWrp.GetFilenames: restart, layer files only

_UNIVERSAL = (
    "ALL options are case InSenSITive\n"
    "Options can be catenated together or separated by whitespace (each spaced option needs a +/- indicator)\n"
    "Eg -P -W, -pW, -P-w, and -P +w are mutually equivalent.\n"
    "Universal options for all exes.\n"
    "+|-? or empty cmdline: show this syntax\n"
    "+|-P: don't pause on completion\n"
    "+|-W: warnings are errors (see readme)\n"
    "+|-#: list cmdline arg,u,ments (must be first character in first arg)\n"
    "Specific options:\n"
)

_CONFIG_CPP = (
    'class cfgPatches\r\n{\r\n'
    '\tclass %s\r\n\t{\r\n'
    '\t\tunits[] = {};\r\n'
    '\t\tweapons[] = {};\r\n'
    '\t\trequiredAddons[] = {};\r\n'
    '\t};\r\n};\r\n'
)


class _State:
    """The option flags of one run."""

    def __init__(self) -> None:
        self.pause = True
        self.warnings_are_errors = False
        self.verbose = False            # +|-V: accepted, changes nothing
        self.noisy = False
        self.brief = False
        self.layers_cfg = False
        self.mode = MODE_CHECK
        self.split_size = 1000000000    # bytes of layers per folder
        self.options = 0                # what wrp_Open is given
        self.dll: Optional[BisDLL] = None
        self.wrp = None
        # the layer splitter
        self.layer_count = 0
        self.layer_folder = ''


# -- console ---------------------------------------------------------------------------

def _err(text: str) -> None:
    sys.stderr.write(text)
    sys.stderr.flush()


def _out(text: str) -> None:
    sys.stdout.write(text)


def _say(text: str) -> bool:
    """The print callback the engines are given: stdout, without carriage returns."""
    sys.stdout.write(text.replace('\r', ''))
    return True


def _say_err(text: str) -> bool:
    sys.stderr.write(text.replace('\r', ''))
    return True


# -- the command line framework the tools share ------------------------------------------

def _universal_usage() -> None:
    _err(_UNIVERSAL)


def _option_arg(arg: str) -> int:
    """0: not an option argument, 1: options follow the sign, -1: a sign and nothing else."""
    if arg[:1] not in ('+', '-'):
        return 0
    return 1 if len(arg) > 1 else -1


def _parse_universal(ch: str, state: _State) -> bool:
    """One option letter every tool knows.  False when it is not one of them.

    ``?`` is not among them: asking for the syntax works because an unknown
    option shows it.
    """
    c = ch.upper()
    if c == '#':
        return True
    if c == 'P':
        state.pause = False
        return True
    if c == 'V':
        state.verbose = True
        return True
    if c == 'W':
        state.warnings_are_errors = True
        return True
    return False


def _banner(program: str, version: float, dll_version: str, args: List[str]) -> None:
    """The banner line and the ``-#`` listing of the arguments."""
    shown = 'no_file'
    for arg in args:
        if arg[:1] not in ('+', '-'):
            name = FileStringW(arg)
            shown = arg if name.fs_FolderExists() else name.fs_ExtractFileOrFolder()
            break
    _err('%s Version %.2f, Dll %s "%s"\n' % (program, version, dll_version, shown))
    if args and args[0][1:2] == '#':
        _err('<argvars(%d) are:>\n' % (len(args) + 1))
        _out('%s\n' % (sys.argv[0] if sys.argv else program))
        for arg in args:
            _out('%s\n' % arg)
        _out('<argvars>\n\n')
        args[0] = args[0][:1] + args[0][2:]


def _interactive() -> bool:
    """True only for a real keyboard (NUL passes isatty() on Windows)."""
    try:
        fd = sys.stdin.fileno()
        if not os.isatty(fd):
            return False
        if os.name == 'nt':
            import ctypes
            import msvcrt
            mode = ctypes.c_uint()
            handle = ctypes.c_void_p(msvcrt.get_osfhandle(fd))
            return bool(ctypes.windll.kernel32.GetConsoleMode(handle, ctypes.byref(mode)))
        return True
    except (AttributeError, OSError, ValueError):
        return False


def _pause() -> None:
    """``Press the ANY key`` (only waits when someone is there to press it)."""
    _err('\n%s\n' % 'Press the ANY key')
    if not _interactive():
        return
    try:
        if os.name == 'nt':
            import msvcrt
            msvcrt.getch()
        else:
            sys.stdin.readline()
    except (OSError, ValueError, KeyboardInterrupt):
        pass


# -- C arithmetic ------------------------------------------------------------------------

_F32 = struct.Struct('<f')


def _f32(value: float) -> float:
    """Round to single precision: the sizes are worked out in 32 bit floats."""
    try:
        return _F32.unpack(_F32.pack(value))[0]
    except OverflowError:
        return math.copysign(math.inf, value)


def _fdiv(a: float, b: float) -> float:
    try:
        return _f32(a / b)
    except ZeroDivisionError:
        if a == 0 or a != a:
            return math.nan
        return math.copysign(math.inf, a) * math.copysign(1.0, b)


def _ftoi(value: float) -> int:
    """``(int)value``: towards zero, and the "indefinite" value when it does not fit."""
    if value != value or not -2147483649.0 < value < 2147483648.0:
        return -2147483648
    return int(value)


def _i32(value: int) -> int:
    value &= 0xFFFFFFFF
    return value - 0x100000000 if value & 0x80000000 else value


def _lower(text: str) -> str:
    """Lower case of the ASCII letters only (what the C runtime does in its default locale)."""
    return ''.join(chr(ord(c) + 32) if 'A' <= c <= 'Z' else c for c in text)


# -- usage -------------------------------------------------------------------------------

def _usage() -> int:
    _err('Syntax %s [+|-options] filename[.wrp] OR\n' % PROGRAM)
    _err('       %s -Z rvmat_folder \\some\\where\\layers.cfg\n' % PROGRAM)
    _universal_usage()
    _err("-Noisy\n"
         "-B:Brief\n"
         "-I: List locations and model of all island ID's\n"
         "-L: List Land classes\n"
         "-O: List Objects and their ID's\n"
         "-D: List Objects no ID's\n"
         "-Z: create a layers.cfg\n"
         "-S[=meg]: Split\n")
    _err('bisbox options:\n' + bbconfig.OPTIONS_USAGE)
    return 1


# -- listings ----------------------------------------------------------------------------

def _header(state: _State) -> None:
    wrp = state.wrp
    mx, my = wrp.wrp_GetMapDimensionsPtr()
    lx, ly = wrp.wrp_GetLayerDimensionsPtr()
    layer_res = _f32(wrp.wrp_GetLayerResolution())
    map_res = _f32(wrp.wrp_GetMapResolution())
    _out('Layers (Textures): %dx%d in %.2f meter cells\n' % (_i32(lx), _i32(ly), layer_res))
    _out('Calculated width: %.2fkm\n' % _f32(_f32(_f32(_i32(lx)) * layer_res) / 1000.0))
    _out('HeightMap (Elevations,Terrain,MapFrame,GridSize): %dx%d in %.2f meter cells '
         '(Horizscale,Cellsize,MapSize)\n' % (_i32(mx), _i32(my), map_res))
    # cells / (cell size * 10), which is not the size in km (cells * cell size / 1000)
    size = _fdiv(_f32(_i32(mx)), _f32(map_res * 10.0))
    _out('Calculated World (Terrain) Size: %.2fx%.2f km (%.1f sq km)\n' % (size, size, size * size))
    _out('nObjects=%d\n' % _i32(wrp.wrp_get_object_count()))
    _out('--------------------\n')


def _list_ids(state: _State) -> None:
    """-I: every object with its id, position and map square."""
    wrp = state.wrp
    width = _f32(wrp.wrp_GetLayerResolution() * _f32(_i32(wrp.wrp_GetLayerDimensionsPtr()[0])))
    for obj in wrp.wrp_get_object():
        x = obj.matrix[9]
        z = obj.matrix[11]
        north = _ftoi(_f32(_fdiv(_f32(width - z), width) * 100.0))
        east = _ftoi(_f32(_fdiv(x, width) * 100.0))
        tens = int(east / 10)
        units = int(math.fmod(east, 10))
        _say('id: %d : [%.0f,%.0f] : %c%c%02d : %s\n'
             % (_i32(obj.id), x, z, (tens + 65) & 0xFF, (units + 97) & 0xFF, north, obj.name))


def _list_land_classes(state: _State) -> None:
    """-L: the land classes, each with the places it stands at."""
    classes = state.wrp.wrp_get_land_class() or []
    _say('wrp_land_classes=\n[\n')
    if not len(classes):
        _say('];\n')
        return
    done = [False] * len(classes)
    first = True
    for i, entry in enumerate(classes):
        name = entry.class_name
        if not name or done[i]:
            continue
        if state.brief:
            _say('%s\n' % name)
            continue
        name = _lower(name)
        _say(('\t["%s",\n\t\t[\n' if first else '\n\t\t]\n\t],\n\t["%s",\n\t\t[\n') % name)
        first = False
        x, y, z = entry.position
        _say('\t\t\t[%.0f,%.0f,%.0f]' % (x, z, y))
        for j in range(i + 1, len(classes)):
            if not done[j] and _lower(classes[j].class_name) == name:
                x, y, z = classes[j].position
                _say(',\n\t\t\t[%.0f,%.0f,%.0f]' % (x, z, y))
                done[j] = True
    _say('\n\t\t]\n\t]\n];\n')


def _list_objects(state: _State, with_ids: bool) -> None:
    """-O and -D: the models, each with the objects that use it.

    A listed object is marked by setting its id to -1, so an object whose id
    really is -1 is never listed.
    """
    if with_ids:
        _say('wrp_objects=\n[\n//\tp3dname,[\n//\t\t[ID,[X,Y]]]\n')
    else:
        _say('wrp_objects=\n[\n//\tp3dname,[\n//\t\t[X,Y]]\n')
    groups: dict = {}
    for obj in state.wrp.wrp_get_object():
        if obj.id & 0xFFFFFFFF == 0xFFFFFFFF:
            continue
        groups.setdefault(_lower(obj.name), []).append(obj)
    first = True
    for name, members in groups.items():
        lines = ['\t["%s",\n\t\t[\n' % name if first else '\t],\n\t["%s",\n\t\t[\n' % name]
        first = False
        for n, obj in enumerate(members):
            x = obj.matrix[9]
            z = obj.matrix[11]
            if with_ids:
                lines.append('%s\t\t\t[%d,[%.0f,%.0f]]' % (',\n' if n else '', _i32(obj.id), x, z))
            else:
                lines.append('%s\t\t\t[%.0f,%.0f]' % (',\n' if n else '', x, z))
        lines.append('\n\t\t]\n')
        _say(''.join(lines))
    _say('\t]\n];\n')


# -- -Z: layers.cfg ----------------------------------------------------------------------

def _layers_cfg(state: _State, folder: str, dest: str) -> int:
    """A layers.cfg naming every rvmat of *folder*.  Returns 1 whatever happens."""
    tree = FileTreeW()
    io = state.wrp.GetIO()
    found = tree.ft_OpenDirNew(folder, '*.rvmat', 0)
    if found == -1:
        _err('folder cannot be opened\n')
        return 1
    if not found:
        _err('no rvmats to process in folder\n')
        return 1
    if not io.io_CreateFile(dest, None):
        _err('cannot create %sr\n' % dest)
        return 1
    io.io_WriteAsciiz('create wrp layers.cfg by %s\r\n' % brand.NAME, 1)
    io.io_WriteAsciiz('class Layers\n{\n', 1)
    tokens = BisTokens()
    while True:
        entry = FileStringA(tree.ft_GetEntry(2))
        if not tree.ft_IsDir():
            _out('%s\n' % entry.fs_ExtractFileOrFolder())
            name = entry.fs_ExtractFilenameOnly()
            tokens.tkn_add(name, 0)
            io.io_WriteAsciiz('\tclass %s\n\t{\n' % name, 1)
            io.io_WriteAsciiz('\t\ttexture= #(rgb,1,1,1)color(0.5,0.5,0.5,1,cdt);\n', 1)
            io.io_WriteAsciiz('\t\tmaterial=%s;\n\t};\n' % entry.fs_SkipRootSpec(), 1)
        if not tree.ft_Next():
            break
    io.io_WriteAsciiz('};\n', 1)
    io.io_WriteAsciiz('class Legend\n{\n\tpicture=maglegend.png; //always at the beginning of '
                      'the p: drive\n\tclass colors{\n', 1)
    for name in tokens.tkn_list():
        io.io_WriteAsciiz('\t\t%s[]={{0,255,0}};\n' % name, 1)
    io.io_WriteAsciiz('\t};\n};\n', 1)
    io.io_Close()
    return 1


# -- -S: split the layers ----------------------------------------------------------------

def _new_layer_folder(state: _State, parent: str, world: str) -> bool:
    """``parent\\world_layerN`` with its config.cpp and ``data\\layers``."""
    io = state.wrp.GetIO()
    state.layer_count += 1
    name = '%s_layer%d' % (world, state.layer_count)
    state.layer_folder = '%s\\%s' % (parent, name)
    _out('creating folder %s\n' % state.layer_folder)
    if not io.io_mkdir(state.layer_folder):
        return False
    config = FileStringW()
    config.fs_format_folder_and_file(state.layer_folder, 'config.cpp')
    handle = config.fs_create_file(0, None)
    if handle is None:
        return False
    with handle:
        handle.write((_CONFIG_CPP % FileStringW(name).fs_ExtractFileOrFolder()).encode('utf-8'))
    state.layer_folder += '\\data\\layers'
    return bool(state.wrp.GetIO().io_mkdir(state.layer_folder))


def _native(path: str) -> str:
    """A name written with backslashes, as this system wants it."""
    return path if os.name == 'nt' else path.replace('\\', '/')


def _copy_file(source: str, dest: str) -> bool:
    """Copy a file; False when that failed."""
    try:
        shutil.copyfile(_native(source), _native(dest))
        return True
    except OSError:
        return False


def _split_layers(state: _State) -> int:
    """Move the rvmats of the terrain, and the textures of their own ``layers``
    folder, into ``<world>_layers\\<world>_layerN\\data\\layers`` folders of about
    ``split_size`` bytes, renaming the rvmats in the terrain.  Runs in the root of
    the drive, which is where the names in a wrp start.
    """
    wrp = state.wrp
    io = wrp.GetIO()
    rap = io.io_GetDllParent().dll_GetRap()
    used = 0            # bytes in the folder being filled
    closed = 0          # bytes in the folders before it
    parent = ''
    world = ''
    state.layer_count = 0
    rvmat = wrp.GetFilenames(WRP_LAYER_FILES)
    while rvmat is not None:
        if not state.layer_count:
            at = 0
            while at >= 0 and rvmat[at:at + 6].lower() != '\\data\\':
                at = rvmat.find('\\', at + 1)
            if at < 0:
                _err('there is no parent\\data\\layers folder\n')
                return 1
            parent = rvmat[:at]
            world = FileStringW(parent).fs_ExtractFileOrFolder()
            parent += '_layers'
            tree = FileTreeW()
            found = tree.ft_OpenDirNew(parent, None, 0)
            if found == -1:
                if not io.io_mkdir(parent):
                    return 1
            elif found == 1:
                while True:
                    if tree.ft_IsDir() and not io.io_rmdir(tree.ft_GetEntry(2)):
                        return 1
                    if not tree.ft_Next():
                        break
            if not _new_layer_folder(state, parent, world):
                _err('cannot make layerN folder\n')
                return 1

        code = rap.rap_CreateMeta(rvmat, 0, None)
        if code:
            _err('%s\n' % rap.ErrorString(code))
            return code
        name = rap.GetFilenames(1)
        while name is not None:
            source = FileStringW(name)
            if FileStringW(source.fs_ExtractDriveAndPath()).fs_CompareFilenameExtOnly('layers', 0):
                if io.io_missing_texture_file(name):
                    _out('file %s does not exist\n' % name)
                    return 1
                dest = FileStringW()
                dest.fs_format_folder_and_file(state.layer_folder, source.fs_ExtractFileOrFolder())
                rap.SetFilename(str(dest))
                if not dest.fs_FileExists():
                    _out('%s\n' % dest)
                    if not _copy_file(name, str(dest)):
                        _err("can't copy\n")
                        return 1
                    size = dest.fs_GetFileSize()
                    if size == -1:
                        _err('unknown size\n')
                        return 1
                    used += size
            name = rap.GetFilenames(0)

        moved = FileStringW()
        moved.fs_format_folder_and_file(state.layer_folder, FileStringW(rvmat).fs_ExtractFileOrFolder())
        code = rap.rap_Output(str(moved), 1)
        if code:
            _err('%s\n' % rap.ErrorString(code))
            return code
        size = moved.fs_GetFileSize()
        if size == -1:
            _err('mat has no size\n')
            return 1
        used += size
        wrp.wrp_SetFilename(str(moved))
        if used > state.split_size:
            closed += used
            used = 0
            if not _new_layer_folder(state, parent, world):
                _err('cannot make layerN folder\n')
                return 1
        rvmat = wrp.GetFilenames(0)
    _out('total layer sz= %d\n' % (used + closed))
    _out('writing new wrp\n')
    return 0


def _split(state: _State, name: str) -> int:
    wrp = state.wrp
    if wrp.wrp_GetVersion() != 8:
        _err('only 8wvr exported wrps can be split\n')
        return 1
    here = FileStringW()
    if not here.fs_push_cwd('\\'):
        _err("can't push current dir\n")
        return 1
    try:
        code = _split_layers(state)
    finally:
        back = here.fs_pop_cwd()
    if not back:
        _err("can't pop to current dir\n")
        return 1
    if code:
        return code
    code = wrp.wrp_Create(_native(name), wrp.wrp_GetVersion())
    if code:
        return code
    _out('verifying new wrp\n')
    return wrp.wrp_Open(_native(name), state.options, _say, name=name)


# -- -T: write the terrain back and read the copy --------------------------------------

def _test(state: _State) -> int:
    wrp = state.wrp
    temp = FileStringW()
    temp.fs_create_temp_name('wrp')
    _out('\ncreating testfile %s....\n' % temp)
    try:
        code = wrp.wrp_Create(str(temp), wrp.wrp_GetVersion())
        if not code:
            _out('\n===Verifying test wrp===\n')
            other = BisDLL().dll_GetDeWrp()
            other.err_callback = _say_err
            code = other.wrp_Open(str(temp), state.options, _say)
    finally:
        temp.fs_unlink()
    return code


# -- one terrain -------------------------------------------------------------------------

def _process(state: _State, name: str) -> int:
    """The terrain is open: show its sizes, then do what the options ask."""
    _header(state)
    if state.mode == MODE_TEST:
        return _test(state)
    if state.mode == MODE_IDS:
        _list_ids(state)
    elif state.mode == MODE_LAND_CLASSES:
        _list_land_classes(state)
    elif state.mode == MODE_OBJECTS:
        _list_objects(state, True)
    elif state.mode == MODE_OBJECTS_NO_ID:
        _list_objects(state, False)
    elif state.mode == MODE_SPLIT:
        return _split(state, name)
    return 0


def _one(state: _State, name: str) -> int:
    path = FileStringW(name)
    _out('<%s>\n' % path.fs_ExtractFileOrFolder())
    source = name
    if not path.fs_CompareExt('wrp'):
        source = FileStringW(name).fs_AddExt('wrp')
    code = state.wrp.wrp_Open(_native(source), state.options, _say if state.noisy else None, name=name)
    if not code:
        code = _process(state, name)
    return code


def _folder(state: _State, folder: str) -> int:
    """Every wrp of *folder* and of the folders below it, until one fails."""
    tree = FileTreeW()
    found = tree.ft_OpenDirNew(folder, '*.wrp', 0)
    if found == -1:
        _err('folder cannot be opened\n')
        return 1
    if not found:
        return 0
    while True:
        entry = tree.ft_GetEntry(2)
        code = _folder(state, entry) if tree.ft_IsDir() else _one(state, entry)
        if code or not tree.ft_Next():
            return code


def _from_pbo(state: _State, name: str) -> int:
    """The first wrp of a pbo."""
    pbo = state.dll.dll_GetDePbo()
    _out('/*opening pbo %s*/\n' % FileStringW(name).fs_ExtractFileOrFolder())
    code = pbo.pbo_Open(_native(name), 0, _say)
    if code:
        return code
    for entry in pbo.get_table():
        if entry.pbe_FileIs() == FILE_KIND_WRP:
            break
    else:
        _err('no wrp found in pbo\n')
        return 1
    _out('<%s>\n' % entry.pbe_GetFilenameAndExtOnly())
    code = state.wrp.wrp_Open(entry, state.options, _say)
    if not code:
        code = _process(state, name)
    return code


# -- the command -------------------------------------------------------------------------

def _run(args: List[str], state: _State) -> int:
    dll = state.dll = BisDLL()
    _banner(PROGRAM, VERSION, dll.dll_GetVersionStr(), args)
    wrp = state.wrp = dll.dll_GetDeWrp()
    wrp.err_callback = _say_err
    _out('/*=================*/\n')
    i = 0
    while True:
        if i >= len(args):
            # nothing, or options and no file
            return _usage()
        arg = args[i]
        kind = _option_arg(arg)
        if not kind:
            break
        if kind != 1:
            return _usage()
        i += 1
        j = 1
        while j < len(arg):
            ch = arg[j]
            j += 1
            c = ch.upper()
            if c == 'B':
                state.brief = True
            elif c == 'D':
                state.mode = MODE_OBJECTS_NO_ID
            elif c == 'I':
                state.mode = MODE_IDS
            elif c == 'L':
                state.mode = MODE_LAND_CLASSES
            elif c == 'N':
                state.noisy = True
            elif c == 'O':
                state.mode = MODE_OBJECTS
            elif c == 'S':
                state.mode = MODE_SPLIT
                if arg[j:j + 1] == '=':
                    j += 1
                    megs = _i32(GenString().str_atoi(arg[j:]))
                    state.split_size = (1000000 * megs) & 0xFFFFFFFFFFFFFFFF
                    while arg[j:j + 1].isascii() and arg[j:j + 1].isdigit():
                        j += 1
            elif c == 'T':
                state.mode = MODE_TEST
            elif c == 'Z':
                state.layers_cfg = True
            elif not _parse_universal(ch, state):
                _err("/////////\nunknown option '%c\n/////////////\n" % ch)
                return _usage()
    if state.warnings_are_errors:
        state.options |= 1
    rest = args[i:]
    name = FileStringW(rest[0])
    if state.layers_cfg:
        if len(rest) != 2:
            _out('layers must have an input folder and an output file\n')
            return 1
        return _layers_cfg(state, str(name), rest[1])
    if name.fs_FolderExists():
        return _folder(state, str(name))
    with_ext = FileStringW(name)
    with_ext.fs_AddExt('wrp')
    if name.fs_CompareExt('wrp') or with_ext.fs_FileExists():
        return _one(state, str(name))
    return _from_pbo(state, str(name))


def main(argv: Optional[List[str]] = None) -> int:
    args = list(sys.argv[1:] if argv is None else argv)
    try:
        args = bbconfig.activate_from_command_line(args)
    except bbconfig.ConfigError as error:
        sys.stderr.write('%s\n' % error)
        return 1
    state = _State()
    try:
        code = _run(args, state)
    except KeyboardInterrupt:
        sys.stdout.flush()
        _err('user cancelled\n')
        code = 1
    except BisError as error:
        sys.stdout.flush()
        _err('%s\n' % error)
        code = 1
    sys.stdout.flush()
    if state.pause:
        _pause()
    return code


if __name__ == '__main__':
    sys.exit(main())
