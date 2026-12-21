"""DePew: inspect and edit Visitor pew projects.

    depew [-option(s) [ImportTextFile.any]] Anyfile[.pew] [ExportTextFile.any]

Without options the project is checked and its statistics are printed.  The
options export, import, list, delete or reduce the objects, the object
templates and the elevations; see ``depew -?``.  A folder instead of a file
handles every ``*.pew`` below it.

Exit code 0 on success, 1 for usage problems and refused or failed actions,
otherwise the error code of the DePew engine (3 unreadable, 7 bytes left
over, 13 cannot decode, 17 object error ...).

How the options behave:

* ``-V`` (not ``-W``) verifies a rewritten pew; ``-K`` and ``-T`` write and
  re-read a ``test.pew`` in the current folder.
* ``-E`` alone exports in the extended format, ``-EO`` in the plain one.
* ``-F`` and ``-H`` without a digit switch columns / the header line *off*.
* Imported objects all get an identity transform (the position in the file
  is not stored), instance names are not split off the file name, a first line
  whose X is 0 is taken for the header and an empty line is a syntax error.
* ``-RZ`` removes nothing (it still rewrites the pew).
* ``-A`` needs a ``T``: ``-AT`` adds templates without deleting the old ones;
  there is no "add offsets".
* A pew with road net blocks cannot be rewritten (error 12, the pew is left
  as it was).

``-X`` is ``DeWrp.wrp_CreateFromPew`` followed by ``DeWrp.wrp_Create``.

The header line of an object export is not padded when every model name is
shorter than the column title.  A prompt that cannot be answered (no keyboard)
counts as "no".
"""

from __future__ import annotations

import math
import os
import string
import struct
import sys
from typing import List, Optional

from .. import config as bbconfig
from ..depbo.bisdll import BisDLL
from ..depbo.fileio import BisFileIO
from ..depbo.pew import DePew
from ..depbo.strings import (BisError, FileStringA, FileStringW, FileTreeW, GenString, RenamePackageW,
                             to_bytes, to_text)
from .rapify import _err, _interactive, banner, pause

VERSION = 2.83
PROGRAM = 'DePew'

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

# what to do with the pew once it is open
(_NONE, _EXPORT_ELEVATIONS, _IMPORT_ELEVATIONS, _TEST, _LIST_TEMPLATES, _DELETE_OBJECTS, _DELETE_TEMPLATES,
 _IMPORT_OBJECTS, _EXPORT_OBJECTS, _REDUCE_OBJECTS, _REDUCE_TEMPLATES, _USAGE, _ADD_TEMPLATES,
 _EXPORT_TEMPLATES, _IMPORT_TEMPLATES, _EXPORT_WRP, _REDUCE_BOTH, _LIST_DUPLICATES,
 _REMOVE_DUPLICATES) = range(19)

_WHITE = '\t\n\r '


class _Options:
    def __init__(self) -> None:
        self.mode = _NONE
        self.any_option = False
        self.separator = ','
        self.backup = False
        self.header = True
        self.columns = 1
        self.elevation_format = 0       # 0 asc, 1 xyz
        self.object_format = 1          # 0 plain, 1 extended, 2 / 3 transform
        self.yes = False
        self.verify = False
        self.warnings_are_errors = False
        self.pause = True


class _Context:
    def __init__(self, options: _Options) -> None:
        self.options = options
        self.dll = BisDLL()
        self.pew: DePew = self.dll.dll_GetDePew()
        self.rnp = RenamePackageW()
        self.pew_name = ''
        self.text_name = ''


# console
# --------------------------------------------------------------------------------------

def _out(text: str) -> bool:
    """Write text to stdout; what the console cannot encode is replaced."""
    try:
        sys.stdout.write(text)
    except UnicodeEncodeError:
        encoding = getattr(sys.stdout, 'encoding', None) or 'utf-8'
        sys.stdout.write(text.encode(encoding, 'replace').decode(encoding, 'replace'))
    return True


def _callback(text: str) -> bool:
    """Where the engines' progress and error text goes (carriage returns are dropped)."""
    return _out(text.replace('\r', ''))


def _getch() -> str:
    """One key; '' when there is nobody to press one."""
    try:
        if _interactive() and os.name == 'nt':
            import msvcrt
            return msvcrt.getwch()
        return sys.stdin.read(1)
    except (OSError, ValueError, KeyboardInterrupt, AttributeError):
        return ''


def _ask(options: _Options, question: str) -> bool:
    """``question Y/N?`` unless ``-Y`` was given.  A "no" also cancels the closing pause."""
    if options.yes:
        return True
    pausing = options.pause
    options.pause = False
    while True:
        _err('%s Y/N? ' % question)
        key = _getch()
        _err('%s\n' % key)
        if key == '' or key.lower() == 'n':
            return False
        if key.lower() == 'y':
            options.pause = pausing
            return True


def _usage() -> int:
    _err('Syntax:\n')
    _err('%s [-option(s) [ImportTextFile.any]] Anyfile[.pew] [ExportTextFile.any]\n\n' % PROGRAM)
    _err(_UNIVERSAL)
    _err("\tnone:\tAnalyse the pew to verify it's integrity\n")
    _err('\t\tPrint some statistics\n')
    _err('\t-U:\t(Default) As above\n')
    _err('\t-X:\tExport to wrp\n')
    _err('\t-RZ:\tRemove Duplicated objects\n')
    _err('\t-LZ:\tList Duplicated objects\n')
    _err('\t-LT[Cc]:\tList all templates\n')
    _err('\t-E[o0][Cc]:\tExport objects in world tools format\n')
    _err('\t-Eo1[Cc]:\tExport objects in extended format(includes relative height info)\n')
    _err('\t-Eo2[Cc]:\tExport objects in row (pew) transform\n')
    _err('\t-Eo3[Cc]:\tExport objects in column (wrp) transform\n')
    _err('\t-ET[Cc]:\tExport template\n')
    _err('\t-EE[0][Cc]:\tExport elevations in asc format\n')
    _err('\t-EE1[Cc]:\tExport elevations in xyz format\n')
    _err("\t-Cc:\tc=SeparationCharacter. (default is ',')\n")
    _err('\t-Do[Y]:\tDelete all objects\n')
    _err('\t-DT[Y]:\tDelete all templates (and objects)\n')
    _err('\t-R[o][Y]:\tReduce objects (default)\n')
    _err('\t-RT[Y]:\tReduce templates\n')
    _err('\t-I[o][Y]:\tImport objects (and build templates where necessary). Default\n')
    _err('\t-IT[Y]:\tImport templates\n')
    _err('\t-IE[Y]:\tImport elevations\n')
    _err("\t-Y:\tYes. Don't prompt for ask\n")
    _err('\t-A:\tx,y[,z] Add offsets\n')
    _err('\t-B:\tmake a backup\n')
    _err('\t-H:\tfirst line is header\n')
    _err('\t-F:\tcolumnate output\n')
    return 1


# command line
# --------------------------------------------------------------------------------------

def _parse_universal(char: str, options: _Options) -> bool:
    """The option letters every tool knows.  False for any other letter."""
    char = char.upper()
    if char == '#':
        return True
    if char == 'P':
        options.pause = False
        return True
    if char == 'V':
        options.verify = True
        return True
    if char == 'W':
        options.warnings_are_errors = True
        return True
    return False


def _parse_switch(text: str, at: int, start: int) -> tuple:
    """``-F`` / ``-H``: a following 0 or 1 is the value, nothing means off.  (value, next index)"""
    following = text[at:at + 1]
    if following == '0':
        return 0, at + 1
    if following == '1':
        return 1, at + 1
    if following.isdigit():
        return None, at
    return 0, start + 1


def _parse_options(text: str, options: _Options) -> bool:
    """One argument's catenated option letters (the text after its ``+`` or ``-``)."""
    if not text:
        _err('missing an -option character\n')
        return False

    def unknown(index: int) -> bool:
        _err("unknown -option character '%s'\n" % (text[index:index + 1] or '\0'))
        return False

    at = 0
    while at < len(text):
        start = at
        char = text[at].upper()
        at += 1
        following = text[at:at + 1].upper()
        if char == 'A':
            at += 1
            if following != 'T':
                return unknown(at - 1)
            options.mode = _ADD_TEMPLATES
        elif char == 'B':
            options.backup = True
        elif char == 'C':
            at += 1
            options.separator = text[at - 1:at]
            if not options.separator or options.separator not in string.punctuation:
                _err('Separation char is not punctuation\n')
                return False
        elif char == 'D':
            at += 1
            if following == 'O':
                options.mode = _DELETE_OBJECTS
            elif following == 'T':
                options.mode = _DELETE_TEMPLATES
            else:
                return unknown(at - 1)
        elif char == 'E':
            digit = text[at + 1:at + 2]
            if following == 'E':
                options.mode = _EXPORT_ELEVATIONS
                options.elevation_format = 1 if digit == '1' else 0
                at += 2 if digit in ('0', '1') else 1
            elif following == 'O':
                options.mode = _EXPORT_OBJECTS
                options.object_format = int(digit) if digit in ('1', '2', '3') else 0
                at += 2 if digit in ('0', '1', '2', '3') else 1
            elif following == 'T':
                options.mode = _EXPORT_TEMPLATES
                at += 1
            else:
                options.mode = _EXPORT_OBJECTS
        elif char == 'F':
            value, at = _parse_switch(text, at, start)
            if value is None:
                return unknown(at - 1)
            options.columns = value
        elif char == 'H':
            value, at = _parse_switch(text, at, start)
            if value is None:
                return unknown(at - 1)
            options.header = bool(value)
        elif char == 'I':
            if following == 'E':
                options.mode = _IMPORT_ELEVATIONS
                at += 1
            elif following == 'T':
                options.mode = _IMPORT_TEMPLATES
                at += 1
            else:
                options.mode = _IMPORT_OBJECTS
                if following == 'O':
                    at += 1
        elif char in ('K', 'T'):
            options.mode = _TEST
        elif char == 'L':
            at += 1
            if following == 'T':
                options.mode = _LIST_TEMPLATES
            elif following == 'Z':
                options.mode = _LIST_DUPLICATES
            else:
                return unknown(at - 1)
        elif char == 'R':
            second = text[at + 1:at + 2].upper()
            if following == 'O':
                at += 1
                options.mode = _REDUCE_OBJECTS
                if second == 'T':
                    at += 1
                    options.mode = _REDUCE_BOTH
            elif following == 'T':
                at += 1
                options.mode = _REDUCE_TEMPLATES
                if second == 'O':
                    at += 1
                    options.mode = _REDUCE_BOTH
            elif following == 'Z':
                at += 1
                options.mode = _REMOVE_DUPLICATES
            else:
                options.mode = _REDUCE_OBJECTS
        elif char == 'U':
            options.mode = _USAGE
        elif char == 'X':
            options.mode = _EXPORT_WRP
        elif char == 'Y':
            options.yes = True
        elif not _parse_universal(char, options):
            return unknown(at - 1)
    return True


def _parse_args(args: List[str], options: _Options) -> bool:
    """Every ``+`` / ``-`` argument.  False (show the syntax) for none at all or a bad one."""
    if not args:
        return False
    for arg in args:
        if arg[:1] in ('+', '-'):
            options.any_option = True
            if not _parse_options(arg[1:], options):
                return False
    if not options.any_option:
        options.mode = _USAGE
    return True


def _find_pew(args: List[str], context: _Context) -> bool:
    """The first argument that is a folder or (given ``.pew``) a file; it is marked as used."""
    for index, arg in enumerate(args):
        if arg[:1] == '-':
            continue
        name = FileStringW(arg)
        context.pew_name = str(name)
        if name.fs_FolderExists():
            args[index] = '-' + arg[1:]
            return True
        name.fs_AddExt('.pew')
        context.pew_name = str(name)
        if name.fs_FileExists():
            args[index] = '-' + arg[1:]
            return True
    _err('No Pew File Found\n')
    return False


def _find_text_file(args: List[str], context: _Context) -> None:
    for arg in args:
        if arg[:1] != '-':
            context.text_name = arg
            return


# saving
# --------------------------------------------------------------------------------------

def _confirm(context: _Context, title: Optional[str]) -> bool:
    """Announce a change, ask, and work out the file names for the rewritten pew."""
    if title:
        _out('%s\n' % title)
    if not _ask(context.options, 'are you sure you want to do this?'):
        return False
    return bool(context.rnp.rnp_BuildOutputs(1 if context.options.backup else 0, context.pew_name, 'pew',
                                             None, None))


def _save(context: _Context, message: Optional[str]) -> int:
    """Write the changed pew next to the old one and swap them; verify it with ``-V``."""
    rnp = context.rnp
    temp = rnp.rnp_GetFileName(3)
    _err('\n-------------\nCreating %s...' % FileStringW(temp).fs_ExtractFileOrFolder())
    code = context.pew.pew_Create(temp, 0)
    _err('--------------\n')
    sys.stdout.flush()
    code = rnp.rnp_CloseOutputs(code)
    if not code:
        if message:
            _out(message)
        if context.options.verify:
            destination = rnp.rnp_GetFileName(1)
            _out('Verifying new %s.....' % FileStringW(destination).fs_ExtractFileOrFolder())
            code = context.pew.pew_Open(destination, 0, _callback)
            if not code:
                _stats(context)
    return code


# statistics
# --------------------------------------------------------------------------------------

def _stats(context: _Context) -> int:
    pew = context.pew
    _callback('\r\n=========stats================\r\n')
    pew.pew_show_header()
    pew.pew_show_tail()
    _callback('Calculating used items....\r\n')
    objects = pew.pew_get_objects()
    total = len(objects)
    valid = missing = 0
    for obj in objects:
        if obj.valid:
            valid += 1
            if pew.pew_get_template(obj.template_id) is None:
                missing += 1
    used_ids = objects._used_templates()
    templates = list(pew._pew.templates)
    later: dict = {}                    # how many templates further on carry the same file name
    for template in templates:
        key = (template.filename or '').lower()
        later[key] = later.get(key, 0) + 1
    used = duplicated = 0
    for template in templates:
        if template.id in used_ids:
            used += 1
        key = (template.filename or '').lower()
        later[key] -= 1
        for _ in range(later[key]):
            _callback('Duplicated Template: %s\r\n' % template.filename)
            duplicated += 1
    _callback('There are %d objects in the pew.\r\n' % total)
    if total:
        _callback('%d of them are actually used.\r\n' % valid)
    if missing:
        _callback(" There are %d 'missing' templates\r\n" % missing)
    if total and (not valid or float(total) / float(valid) > 1.3):
        _callback('\tThis pew would benefit from -Reduction\r\n')
    _callback('There are %d Templates. %d are used\r\n' % (len(templates), used))
    _callback('There are %d duplicated templates\r\n' % duplicated)
    _callback('===========================\r\n')
    return 0


def _same_name(a: str, b: str) -> bool:
    return (a or '').lower() == (b or '').lower()


# elevations
# --------------------------------------------------------------------------------------

def _write(handle, text: str) -> None:
    handle.write(to_bytes(text))


def _export_elevations(context: _Context) -> int:
    name = context.text_name
    if not name:
        _err('no output file\n')
        return 1
    handle = FileStringW().fs_create_file(1, name)
    if handle is None:
        return 1
    xyz = context.options.elevation_format
    _out('Exporting elevations to %s in %s format...' % (name, 'xyz' if xyz else 'asc'))
    elevation = context.pew.pew_get_elevations()
    grid = context.pew.pew_get_gridsize()
    width, height = elevation.dims.first, elevation.dims.second
    data = elevation.data
    with handle:
        if not xyz:
            _write(handle, 'ncols %u\r\nnrows %u\r\nxllcorner 0.0\r\nyllcorner 0.0\r\n' % (width, height))
            _write(handle, 'cellsize %.1f\r\nNODATA_value -9999\r\n' % grid)
        position = 0
        for row in range(height):
            line = []
            for column in range(width):
                if xyz:
                    line.append('%11.2f %11.2f %11.2f\r\n' % (column * grid, row * grid, data[position]))
                else:
                    line.append('%.2f%s' % (data[position], '\r\n' if column == width - 1 else ' '))
                position += 1
            if not xyz:
                line.append('\r\n')
            _write(handle, ''.join(line))
    _out('Done\n')
    return 0


def _c_atof(text: str) -> float:
    return GenString().str_atof(text)


def _c_atoi(text: str) -> int:
    text = text.lstrip(' \t\r\n\v\f')
    end = 1 if text[:1] in ('+', '-') else 0
    while end < len(text) and text[end] in '0123456789':
        end += 1
    try:
        return int(text[:end])
    except ValueError:
        return 0


class _Lines:
    """The lines of an import file: each ends at a carriage return."""

    def __init__(self, text: str) -> None:
        self.text = text
        self.at = 0

    def line(self) -> Optional[str]:
        end = self.text.find('\r', self.at)
        if end < 0:
            return None                 # no line end: the file is over
        line = self.text[self.at:end]
        self.at = end + 2
        return line


def _asc_value(lines: _Lines, prefix: str, convert, what: str):
    line = lines.line()
    if line is None:
        line = ''
    _out(line)
    if line[:len(prefix)].lower() == prefix.lower():
        return convert(line[len(prefix):])
    _err('Unknown %s format of asc file\n' % what)
    return -1


def _xyz_line(lines: _Lines) -> Optional[tuple]:
    """Three numbers of a line; whatever is missing reads as the text left of it."""
    line = lines.line()
    if line is None:
        return None
    values = []
    rest = line
    for _ in range(3):
        values.append(_c_atof(rest))
        at = 0
        while at < len(rest) and not rest[at].isdigit():
            at += 1
        while at < len(rest) and (rest[at].isdigit() or rest[at] == '.'):
            at += 1
        if at < len(rest):
            rest = rest[at:]
    return tuple(values)


def _import_xyz(context: _Context, text: str) -> int:
    _out('re-trying import in xyz format\n')
    elevation = context.pew.pew_get_elevations()
    width, height = elevation.dims.first, elevation.dims.second
    lines = _Lines(text)
    first = _xyz_line(lines)
    if first is None:
        return 1
    if first[0] != 0.0 or first[1] != 0.0:
        _err('Leading xyz not 0 0 height\n')
        return 1
    columns = 0
    while True:
        values = _xyz_line(lines)
        if values is None:
            return 1
        columns += 1
        if values[1] != 0.0:
            break
    if columns != width:
        _err('grid dimensions not same as map. Is %ux%u, should be %ux%u\n' % (columns, columns, width, height))
        return 1
    lines = _Lines(text)
    position = 0
    for _ in range(height):
        for _ in range(width):
            values = _xyz_line(lines)
            if values is None:
                return 1
            elevation.data[position] = values[2]
            position += 1
        _out('.')
    return _save(context, None)


def _skip_white(text: str, at: int) -> int:
    while at < len(text) and text[at] in _WHITE:
        at += 1
    return at


def _skip_value(text: str, at: int) -> int:
    while at < len(text) and text[at] not in _WHITE:
        at += 1
    return at


def _import_elevations(context: _Context) -> int:
    if not _confirm(context, 'Import Elevations'):
        return 1
    name = context.text_name
    _out('Importing elevations from %s...\n' % name)
    io = BisFileIO(None)
    if not name or not io.io_LoadFile1(name, None, 0, None):
        _err('cannot read input file\n')
        return 1
    text = to_text(io.io_GetRawData() or b'').split('\0', 1)[0]
    elevation = context.pew.pew_get_elevations()
    lines = _Lines(text)
    columns = _asc_value(lines, 'ncols ', _c_atoi, 'int')
    if columns == -1:
        return _import_xyz(context, text)
    rows = _asc_value(lines, 'nrows ', _c_atoi, 'int')
    if rows == -1:
        return 1
    if _asc_value(lines, 'xllcorner ', _c_atof, 'float') == -1.0:
        return 1
    if _asc_value(lines, 'yllcorner ', _c_atof, 'float') == -1.0:
        return 1
    cell = _asc_value(lines, 'cellsize ', _c_atof, 'float')
    if cell == -1.0 or _asc_value(lines, 'NODATA_value ', _c_atoi, 'int') == -1:
        return 1
    # the rows are held against the grid's first size and the columns against its second
    if ((elevation.dims.first, elevation.dims.second) != (rows & 0xFFFFFFFF, columns & 0xFFFFFFFF)
            or _f32(cell) != context.pew.pew_get_gridsize()):
        _err('Grid dimensions are not the same\n')
        return 1
    at = _skip_white(text, min(lines.at, len(text)))
    row = column = 0
    complete = False
    if at < len(text):
        position = 0
        complete = rows <= 0
        while row < rows:
            _out('.')
            column = 0
            ended = False
            while column < columns:
                end = _skip_value(text, at)
                elevation.data[position] = _f32(_c_atof(text[at:end]))
                position += 1
                at = end
                if at >= len(text):
                    ended = True
                    break
                at = _skip_white(text, at)
                if at >= len(text):
                    ended = True
                    break
                column += 1
            if ended:
                break
            row += 1
        else:
            complete = True
    if not complete and not (row + 1 == rows and column + 1 == columns):
        _err('bad float values in asc file\n')
        _err('%dx%d\n' % (row, column))
        _err('%s\n\n' % text[at:at + 200])
        return 1
    _out('Done\n')
    return _save(context, None)


def _f32(value: float) -> float:
    try:
        return struct.unpack('<f', struct.pack('<f', value))[0]
    except OverflowError:
        return math.copysign(math.inf, value)


# objects
# --------------------------------------------------------------------------------------

def _export_name(template, obj, object_format: int) -> str:
    name = FileStringW(template.filename)
    name.fs_RemoveExt()
    text = str(name)
    if object_format == 1 and obj.name:
        text += ':' + obj.name
    return text


def _write_objects(context: _Context, emit) -> int:
    options = context.options
    pew = context.pew
    fmt = options.object_format
    sep = options.separator
    objects = [obj for obj in pew.pew_get_objects() if obj.valid]
    templates = {}
    longest = longest_instance = 0
    for obj in objects:
        template = templates.get(obj.template_id)
        if template is None:
            template = templates[obj.template_id] = pew.pew_get_template(obj.template_id)
        if template is None:
            _err('Error in pew. No template model index %u\n' % obj.template_id)
            return 0
        longest = max(longest, len(to_bytes(template.filename)))
        if fmt:
            longest_instance = max(longest_instance, len(to_bytes(obj.name)))
    if longest_instance:
        longest += longest_instance + 1
    if options.header:
        title = 'FileName[:InstanceName]' if fmt else 'FileName'
        line = '"%s"%s' % (title, sep)
        if longest - len(title) > 4:
            line += ' ' * (longest - len(title) - 4)
        if fmt >= 2:
            line += 'Relative Height%sTransform....' % sep
        elif options.columns == 1:
            line += '    X   %s    Y   %sHeight%sDegrees' % (sep, sep, sep)
            if fmt == 1:
                line += '%s +Rel%sScale' % (sep, sep)
        else:
            line += 'X%sY%sHeight%sOrientation' % (sep, sep, sep)
            if fmt == 1:
                line += '%sRelative%sScale' % (sep, sep)
        emit(line + '\r\n')
    for obj in objects:
        name = _export_name(templates[obj.template_id], obj, fmt)
        line = '"%s"%s' % (name, sep)
        if options.columns == 1 and longest - len(name) > 4:
            line += ' ' * (longest - len(name) - 4)
        matrix = obj.matrix
        if fmt < 2:
            scale = matrix.mtx4_GetScale()
            x, height, z = matrix.mtx4_GetPosition()
            if options.columns == 1:
                line += '%8.2f%s%8.2f%s%6.2f%s' % (x, sep, z, sep, height, sep)
                line += '%6.2f' % matrix.GetDirectionInDegrees()
                if fmt == 1:
                    line += '%s%6.2f%s%5.2f' % (sep, obj.rel_height, sep, scale)
            else:
                line += '%.2f%s%.2f%s%.2f%s' % (x, sep, z, sep, height, sep)
                line += '%4.2f' % matrix.GetDirectionInDegrees()
                if fmt == 1:
                    line += '%s%.2f%s%.2f' % (sep, obj.rel_height, sep, scale)
        else:
            line += '%.2f%s\r\n' % (obj.rel_height, sep)
            for row in matrix.rows:
                line += '\t%f%s\t%f%s\t%f%s\r\n' % (row[0], sep, row[1], sep, row[2], sep)
        emit(line + '\r\n')
    return 0


def _export_objects(context: _Context) -> int:
    name = context.text_name
    if not name:
        return _write_objects(context, _out)
    handle = FileStringW().fs_create_file(1, name)
    if handle is None:
        return 3
    with handle:
        code = _write_objects(context, lambda text: _write(handle, text))
    if not code:
        _err("\nobjects exported to '%s'\n" % name)
    return code


def _delete_objects(context: _Context) -> int:
    if not _confirm(context, 'Deleting Objects'):
        return 1
    context.pew.pew_delete_objects()
    return _save(context, 'Objects Deleted\n')


def _list_duplicates(context: _Context) -> int:
    """Objects of the same template with the very same transform (the first repeat of each)."""
    _out('listing duplicate objects...\n')
    pew = context.pew
    objects = [obj for obj in pew.pew_get_objects() if obj.valid]
    later: dict = {}
    twins = [None] * len(objects)
    for index in range(len(objects) - 1, -1, -1):
        obj = objects[index]
        key = (obj.template_id, obj.matrix.pack())
        twins[index] = later.get(key)
        later[key] = obj
    found = 0
    for obj, twin in zip(objects, twins):
        if twin is None:
            continue
        found += 1
        template = pew.pew_get_template(obj.template_id)
        position = obj.matrix.mtx4_GetPosition()
        _out('%s: ID %d and %d @ location %.2fx%.2f\n' % (template.filename if template else '', obj.id,
                                                             twin.id, position[0], position[2]))
    if found:
        _out('at least %d duplicates found\n' % found)
    else:
        _out('no duplicates found\n')
    return 0


def _remove_duplicates(context: _Context) -> int:
    if not _confirm(context, 'removing duplicate objects...'):
        return 1
    # nothing is removed: the pew is rewritten as it is
    return _save(context, 'no duplicates found\n')


def _reduce_objects(context: _Context) -> int:
    if not _confirm(context, 'Reducing objects...'):
        return 1
    removed = context.pew.pew_get_objects()._delete_invalid()
    if not removed:
        _out('\nthere were no deleted objects to remove\n')
        return 0
    _out('.' * removed)
    return _save(context, '\n%d unusable Object entries Removed\n' % removed)


def _number(text: str, separator: str) -> tuple:
    """(value at the start of ``text``, the text behind the next separator or None)."""
    value = _c_atof(text)
    at = text.find(separator)
    return value, (text[at + 1:] if at >= 0 else None)


def _first_punctuation(text: str) -> int:
    for index, char in enumerate(text):
        if char in string.punctuation:
            return index
    return -1


def _read_transform(handle, separator: str) -> bool:
    """The four rows of a transform export, and the empty line behind them."""
    for row in range(4):
        raw = handle.readline(1999)
        if not raw:
            return False
        rest: Optional[str] = to_text(raw)
        for column in range(3):
            _value, rest = _number(rest, separator)
            if rest is None:
                if column == 2 and row == 3:
                    break
                return False
    handle.readline(1999)
    return True


def _import_objects(context: _Context) -> int:
    if not _confirm(context, 'Importing Objects'):
        return 1
    pew = context.pew
    name = context.text_name
    handle = FileStringW().fs_open_file(name)
    if handle is None:
        _err("no such import file '%s'\n" % name)
        return 1
    first = True
    with handle:
        while True:
            raw = handle.readline(1999)
            if not raw:
                break
            line = to_text(raw).split('\0', 1)[0]
            _out(line)
            if line[:1] == '"':
                end = line.find('"', 1)
                if end < 0:
                    return _bad_syntax()
                model = line[1:end]
                at = _first_punctuation(line[end + 1:])
                if at < 0:
                    return _bad_syntax()
                separator = line[end + 1 + at]
                rest: Optional[str] = line[end + 2 + at:]
            else:
                at = _first_punctuation(line)
                if at < 0:
                    return _bad_syntax()
                separator = line[at]
                model = line[:at]
                rest = line[at + 1:]
            if model[:1] == '\\':
                model = model[1:]
            filename = FileStringW(model)
            filename.fs_AddExt('p3d')
            model = str(filename)
            if first:
                first = False
                if _c_atof(rest) == 0.0:
                    continue            # the header line (or an object at X 0)
            height, rest = _number(rest, separator)
            if rest is None:
                return _bad_syntax()
            _second, after = _number(rest, separator)
            if after is not None:
                _third, after = _number(after, separator)
                if after is None:
                    return _bad_syntax()
                _degrees, after = _number(after, separator)
                height = 0.0
                if after is not None:
                    height, _after = _number(after, separator)
            elif not _read_transform(handle, separator):
                return _bad_syntax()
            template_id = 0
            for template in pew._pew.templates:
                if _same_name(template.filename, model):
                    template_id = template.id
                    break
                template_id = max(template_id, template.id)
            else:
                _err("warning: template '%s' created\n" % model)
                template_id += 1
                pew.pew_add_template(template_id, model, 1, -1)
            # position and direction were parsed but the object keeps an identity transform
            obj = pew.pew_get_objects().AddPewObject()
            obj.valid = 1
            obj.scale = 1.0
            obj.name = ''
            obj.outline_colour = obj.object_colour = 0xFFFFFFFF
            obj.template_id = template_id
            obj.rel_height = _f32(height)
    return _save(context, None)


def _bad_syntax() -> int:
    _err('bad syntax\n')
    return 1


# templates
# --------------------------------------------------------------------------------------

def _list_templates(context: _Context) -> int:
    pew = context.pew
    sep = context.options.separator
    _out('//***************Templates*************\n')
    used_ids = pew.pew_get_objects()._used_templates()
    used = total = 0
    for template in pew._pew.templates:
        line = ''
        if template.id in used_ids:
            used += 1
            line += '*'
        line += '%s%s%s%s' % (template.filename, sep, template.name, sep)
        line += {1: 'Natural', 2: 'Artificial'}.get(template.object_type, 'unknown')
        line += sep + {0: 'rectangle', 1: 'ellipse'}.get(template.marker_type, 'unknown')
        if template.road_flag:
            line += '%sROAD' % sep
        _out(line + '\n')
        total += 1
    _out('* = used\n')
    _out('total templates= %d. Total used =%d\n' % (total, used))
    return 0


def _delete_templates(context: _Context) -> int:
    if not _confirm(context, 'Deleting Templates'):
        return 1
    context.pew.pew_delete_templates()
    return _save(context, 'Templates AND Objects Deleted\n')


def _reduce_templates(context: _Context) -> int:
    if not _confirm(context, 'Reducing templates'):
        return 1
    pew = context.pew
    used_ids = pew.pew_get_objects()._used_templates()
    removed = 0
    for template in list(pew._pew.templates):
        if template.id not in used_ids:
            if not pew.pew_delete_template(template):
                _err('Cannot delete chain\n')
                return 1
            removed += 1
    if not removed:
        _out('There were no unused templates to remove\n')
        return 0
    return _save(context, '%d templates removed\n' % removed)


_COLOURS = {0xFF00: 'RGB_GREEN', 0: 'RGB_BLACK', 0xFF: 'RGB_RED', 0x7F00: 'RGB_DARK_GREEN',
            0x7F7F7F: 'RGB_GREY', 0xFF0000: 'RGB_BLUE'}

_DEFINES = ('#define _ARMA_\r\n#define NATURAL 1\r\n#define ARTIFICIAL 2\r\n#define ROADS 3\r\n\r\n'
            '#define RECTANGLE 0\r\n#define ELLIPSE 1\r\n\r\n'
            '#define RGB_DEFAULT -1\r\n#define RGB_BLACK 0x000000\r\n#define RGB_BLUE 0xFF0000\r\n'
            '#define RGB_GREEN 0x00FF00\r\n#define RGB_RED 0x0000FF\r\n#define RGB_GREY 0x7F7F7F\r\n'
            '#define RGB_DARK_GREEN 0x007F00\r\n\r\n')


class _TemplateWriter:
    """The config text of a template export, indented by class depth."""

    def __init__(self) -> None:
        self.parts: List[str] = []
        self.indent = 0
        self.number = GenString()

    def add(self, text: str) -> None:
        self.parts.append(text)

    def pad(self) -> None:
        self.parts.append(' ' * self.indent)

    def open(self, name: str) -> None:
        self.pad()
        self.add('class %s\r\n' % name)
        self.pad()
        self.add('{\r\n')
        self.indent += 1

    def close(self) -> None:
        self.indent -= 1
        self.pad()
        self.add('};\r\n')

    def real(self, value: float, double: bool = False) -> str:
        return self.number.str_FloatToStr(value, 0, double=double)

    def colour(self, name: str, value: int) -> None:
        if value == 0xFFFFFFFF:
            return
        self.pad()
        if value in _COLOURS:
            self.add('%s=%s;\r\n' % (name, _COLOURS[value]))
        else:
            self.add('%s=0x%04X;\r\n' % (name, value))

    def vector(self, name: str, value) -> None:
        if value[0] != 0.0 or value[1] != 0.0 or value[2] != 0.0:
            self.pad()
            self.add('%s[]={%s};\r\n' % (name, ','.join(self.real(c) for c in value)))

    def bounds(self, name: str, value, default: int) -> None:
        if default:
            if value.flag or value.a != value.b or value.a != float(default):
                self.pad()
                self.add('%s[]={%s,%s,%d};\r\n' % (name, self.real(value.a, True), self.real(value.b, True),
                                                    value.flag))
        elif value.a != 0.0 or value.b != 0.0:
            self.pad()
            self.add('%s[]={%s,%s};\r\n' % (name, self.real(value.a, True), self.real(value.b, True)))

    def matrix(self, name: str, value) -> None:
        self.pad()
        self.add('%s[]={' % name)
        saved = self.indent
        self.indent += len(name) + 4
        for index, row in enumerate(value.rows):
            if index:
                self.pad()
            self.add('%s,%s,%s%s\r\n' % (self.real(row[0]), self.real(row[1]), self.real(row[2]),
                                         '' if index == 3 else ','))
        self.indent -= 1
        self.pad()
        self.add('};\r\n')
        self.indent = saved


def _class_name(text: str) -> str:
    return text.replace(' ', '_').replace('-', '_')


def _export_templates(context: _Context) -> int:
    name = context.text_name
    _out('Exporting template to: %s\n' % name)
    handle = FileStringW().fs_create_file(1, name)
    if handle is None:
        return 3
    pew = context.pew
    out = _TemplateWriter()
    title = '%s %.2f: ObjectTemplate Library ' % (PROGRAM, VERSION)
    out.add(pew.GetIO().io_Banner(None, title, FileStringW().fs_GetFileDate(name)))
    out.add(_DEFINES)
    out.open('ObjectTemplate')
    for template in pew._pew.templates:
        model = FileStringW(template.name).fs_ExtractFilenameOnly()
        out.open(_class_name('Object%d_%s' % (template.id, model)))
        if template.object_type == 2:
            out.add('  ulObjectType=ARTIFICIAL;\r\n')
        elif template.object_type == 3:
            out.add('  ulObjectType=ROADS;\r\n')
        elif template.object_type != 1:
            out.add('  ulObjectType=%u;\r\n' % template.object_type)
        if not template.marker_type:
            out.add('  ulMarkerType=RECTANGLE;\r\n')
        elif template.marker_type != 1:
            out.add('  ulMarkerType=%u;\r\n' % template.marker_type)
        elif template.object_type != 1:
            out.add('  ulMarkerType=ELLIPSE;\r\n')
        out.add('  strModelFilename="%s";\r\n' % template.filename)
        out.add('  strModelName="%s";\r\n' % template.name)
        out.colour('ulOutlineColour', template.outline_colour)
        out.colour('ulObjectColour', template.object_colour)
        if template.unknown_flag != 1:
            out.add('  sbUnknownFlag=%d;\r\n' % template.unknown_flag)
        out.vector('GeometryAutoCenterPos', template.geometry_center)
        out.vector('ResolutionAutoCenterPos', template.resolution_center)
        out.bounds('dblxyGeometryBounds', template.geometry_bounds, 0)
        out.bounds('dblxyResolutionBounds', template.resolution_bounds, 0)
        out.bounds('dblxyRandomScale', template.random_scale, 50)
        out.bounds('dblxyRandomRotate', template.random_rotate, 20)
        out.bounds('dblxyRandomOrientation', template.random_orientation, 180)
        if template.road_flag:
            out.open('LodNamedSelections')
            out.matrix(' Road', template.road_matrix)
            out.matrix('XRoad', template.xroad_matrix)
            out.close()
        if len(template.artificial_objects):
            out.open('ArtificialObjects')
            for index, artificial in enumerate(template.artificial_objects):
                out.open(_class_name('AObject_%s%d' % (artificial.name, index)))
                out.add('    strName="%s";\r\n' % artificial.name)
                out.add('    lbUnknown=%u;\r\n' % artificial.unknown)
                if artificial.points:
                    points = ','.join(','.join(out.real(c) for c in point) for point in artificial.points)
                    out.add('    StartEndPos[]={%s};\r\n' % points)
                out.close()
            out.close()
        out.close()
    out.close()
    with handle:
        _write(handle, ''.join(out.parts))
    _out('\ndone\n')
    return 0


def _children(entry) -> list:
    return entry.rpe_get_children() if entry is not None else []


def _values(entry) -> List[str]:
    return [child.rpe_get_value() for child in _children(entry)]


def _set_template_value(entry, template) -> bool:
    """One entry of a template class.  False for an unknown name."""
    from ..depbo.pew import PewArtificialObject
    from ..depbo.math3d import Matrix4, Vector3
    name = entry.rpe_get_name().lower()
    value = entry.rpe_get_value()
    integer = GenString().str_atoi
    if name == 'ulobjecttype':
        template.object_type = integer(value)
    elif name == 'ulmarkertype':
        template.marker_type = integer(value)
    elif name == 'sbunknownflag':
        template.unknown_flag = integer(value) & 0xFFFF
    elif name == 'uloutlinecolour':
        template.outline_colour = integer(value)
    elif name == 'ulobjectcolour':
        template.object_colour = integer(value)
    elif name == 'strmodelfilename':
        template.filename = value
    elif name == 'strmodelname':
        template.name = value
    elif name in ('resolutionautocenterpos', 'geometryautocenterpos'):
        vector = Vector3(*[_f32(_c_atof(v)) for v in _values(entry)[:3]])
        if name.startswith('resolution'):
            template.resolution_center = vector
        else:
            template.geometry_center = vector
    elif name in ('dblxygeometrybounds', 'dblxyresolutionbounds'):
        bounds = template.geometry_bounds if 'geometry' in name else template.resolution_bounds
        numbers = _values(entry)
        bounds.a, bounds.b = _f32(_c_atof(numbers[0])), _f32(_c_atof(numbers[1]))
    elif name in ('dblxyrandomscale', 'dblxyrandomrotate', 'dblxyrandomorientation'):
        bounds = {'dblxyrandomscale': template.random_scale, 'dblxyrandomrotate': template.random_rotate,
                  'dblxyrandomorientation': template.random_orientation}[name]
        numbers = _values(entry)
        bounds.a, bounds.b = _f32(_c_atof(numbers[0])), _f32(_c_atof(numbers[1]))
        bounds.flag = integer(numbers[2]) & 0xFFFF
    elif name == 'lodnamedselections':
        template.road_flag = 1
        arrays = _children(entry)
        for index, attribute in enumerate(('road_matrix', 'xroad_matrix')):
            floats = Matrix4()._floats()
            numbers = [_f32(_c_atof(v)) for v in _values(arrays[index])] if index < len(arrays) else []
            floats[:len(numbers[:12])] = numbers[:12]
            setattr(template, attribute, Matrix4()._set_floats(floats))
    elif name == 'artificialobjects':
        for child in _children(entry):
            artificial = template.artificial_objects.AddChain(PewArtificialObject())
            for item in _children(child):
                key = item.rpe_get_name().lower()
                if key == 'strname':
                    artificial.name = item.rpe_get_value()
                elif key == 'lbunknown':
                    artificial.unknown = integer(item.rpe_get_value())
                elif key == 'startendpos':
                    numbers = [_f32(_c_atof(v)) for v in _values(item)]
                    points = artificial.create_array(item.rpe_get_nChildren() // 3)
                    for index, point in enumerate(points):
                        points[index] = Vector3(*numbers[3 * index:3 * index + 3])
    else:
        return False
    return True


def _import_templates(context: _Context, add: bool) -> int:
    name = context.text_name
    if not _confirm(context, 'Importing Templates from %s' % name):
        return 1
    pew = context.pew
    rap = context.dll.dll_GetRap()
    code = rap.rap_CreateMeta(name, 0, None)
    if code:
        _err('%s\n' % rap.ErrorString(code))
        return code
    if not add:
        _out('Removing existing templates (if any) and objects(if any)\n')
        pew.pew_delete_templates()
    _out('adding template objects.......\n')
    highest = pew.pew_get_max_template_id()
    if highest == -1:
        _err('No Pew Data available\n')
        return 1
    library = rap.rap_get_class('ObjectTemplate')
    if library is None:
        _err('class ObjectTemplate not defined\n')
        return 1
    processed = duplicates = 0
    added = False
    entry = library.rpe_get_first_class()
    while entry is not None:
        processed += 1
        model = entry.rpe_get_entry('strModelFilename', 4096)
        if model is None:
            _err("No 'strModelFilename' found in template\n")
            return 1
        wanted = model.rpe_get_value()
        if any(FileStringA(t.filename).fs_CompareFilenameExtOnly(wanted, 0) for t in pew._pew.templates):
            _out('duplication ignored %s\n' % wanted)
            duplicates += 1
        else:
            added = True
            highest += 1
            template = pew.pew_add_template(highest)
            for item in _children(entry):
                try:
                    known = _set_template_value(item, template)
                except (IndexError, AttributeError, TypeError):
                    known = False       # a malformed value ends the import
                if not known:
                    return 1
        entry = entry.rpe_get_next_class()
    _out('Done, %d processed, %d duplicates (ignored)\n' % (processed, duplicates))
    if not added:
        _err('no template has been added, so pew is untouched\n')
        return 0
    return _save(context, None)


# the rest
# --------------------------------------------------------------------------------------

def _test(context: _Context) -> int:
    """Write the project as ``test.pew`` in the current folder, read that back, remove it."""
    _out('\n==creating a test.pew===\n\n')
    code = context.pew.pew_Create('test', 0)
    if not code:
        code = context.pew.pew_Open('test', 0, _callback)
    FileStringW().fs_unlink('test.pew')
    _out('Clearing pew\n')
    return code


def _export_wrp(context: _Context) -> int:
    name = FileStringW(context.pew_name)
    name.fs_ReplaceExt('wrp')
    _out('Making %s ...\n' % name)
    wrp = context.dll.dll_GetDeWrp()
    code = wrp.wrp_CreateFromPew(8, context.pew, _callback)
    if not code:
        _out('...Writing wrp\n')
        code = wrp.wrp_Create(str(name), 8)
        context.pew.Close()
        wrp.Close()
        if not code and context.options.verify:
            _out('\n*********verifying wrp===========\n')
            code = wrp.wrp_Open(str(name), 0, _callback)
            wrp.Close()
    return code


def _dispatch(context: _Context) -> int:
    mode = context.options.mode
    if mode == _EXPORT_ELEVATIONS:
        return _export_elevations(context)
    if mode == _IMPORT_ELEVATIONS:
        return _import_elevations(context)
    if mode == _TEST:
        return _test(context)
    if mode == _LIST_TEMPLATES:
        return _list_templates(context)
    if mode == _DELETE_OBJECTS:
        return _delete_objects(context)
    if mode == _DELETE_TEMPLATES:
        return _delete_templates(context)
    if mode == _IMPORT_OBJECTS:
        return _import_objects(context)
    if mode == _EXPORT_OBJECTS:
        return _export_objects(context)
    if mode == _REDUCE_OBJECTS:
        return _reduce_objects(context)
    if mode == _REDUCE_TEMPLATES:
        return _reduce_templates(context)
    if mode == _ADD_TEMPLATES:
        return _import_templates(context, True)
    if mode == _EXPORT_TEMPLATES:
        return _export_templates(context)
    if mode == _IMPORT_TEMPLATES:
        return _import_templates(context, False)
    if mode == _EXPORT_WRP:
        return _export_wrp(context)
    if mode == _REDUCE_BOTH:
        return 1 if _reduce_objects(context) else _reduce_templates(context)
    if mode == _LIST_DUPLICATES:
        return _list_duplicates(context)
    if mode == _REMOVE_DUPLICATES:
        return _remove_duplicates(context)
    return 0


def _one(context: _Context, path: str) -> int:
    code = context.pew.pew_Open(path, 0, _callback)
    sys.stdout.flush()
    _err('--------------\n')
    if code:
        return code
    _stats(context)
    return _dispatch(context)


def _folder(context: _Context, folder: str) -> int:
    """Every ``*.pew`` below ``folder``; the first failure ends it."""
    tree = FileTreeW()
    found = tree.ft_OpenDirNew(folder, '*.pew', 0)
    if found == -1:
        return 1
    if found != 1:
        return 0
    while True:
        path = tree.ft_GetEntry(2)
        code = _folder(context, path) if tree.ft_IsDir() else _one(context, path)
        if code:
            return code
        if not tree.ft_Next():
            return 0


def _run(args: List[str], options: _Options) -> int:
    context = _Context(options)
    banner(PROGRAM, VERSION, context.dll.dll_GetVersionStr(), args)
    _out('=======*==========\n')
    if not _parse_args(args, options):
        return _usage()
    if not _find_pew(args, context):
        return 1
    _find_text_file(args, context)
    _err('Opening %s...\n-----------------\n' % context.pew_name)
    if FileStringW(context.pew_name).fs_FolderExists():
        return _folder(context, context.pew_name)
    return _one(context, context.pew_name)


def main(argv: Optional[List[str]] = None) -> int:
    args = list(sys.argv[1:] if argv is None else argv)
    try:
        args = bbconfig.activate_from_command_line(args)
    except bbconfig.ConfigError as error:
        sys.stderr.write('%s\n' % error)
        return 1
    options = _Options()
    try:
        code = _run(args, options)
    except KeyboardInterrupt:
        _err('user cancelled\n')
        code = 1
    except BisError as error:
        _err('%s\n' % error.message)
        code = 1
    sys.stdout.flush()
    if options.pause:
        pause()
    return code


if __name__ == '__main__':
    sys.exit(main())
