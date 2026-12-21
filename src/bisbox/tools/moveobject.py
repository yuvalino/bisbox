"""MoveObject: list or rename the files a model, world, project or material
refers to.

    moveobject [-options] NameOfFileOrFolder                    list only
    moveobject [-options] NameOfFileOrFolder from to
    moveobject [-options] NameOfFileOrFolder ReplacementList

The file is a ``.p3d``, ``.wrp``, ``.pew`` or ``.rvmat``, binarised or not; a
folder handles every such file below it.  ``-X`` also turns every reference to
lower case, ``-P`` does not pause at the end.

``from`` is the start of a path (``some\\folder``, never a part in the middle
of one) and compares without regard to case; every reference that starts with
it gets ``to`` in its place.  A leading ``\\`` or ``drive:\\`` of ``from`` and
``to`` is ignored, the reference keeps the leading ``\\`` it had.  With an
asterisk, ``this\\folder\\*.rvmat``, only the references with that extension
are changed.  A drive at the start of a reference is always removed.

A replacement list is a text file with one ``from to`` pair per line
(``from = to`` and double quotes are understood, ``#`` starts a comment); its
pairs are applied longest ``from`` first.

A file that needed changes is written back over itself, there is no backup.

Exit code 0 when done, 1 when nothing of a known type was given or the
replacement list is bad, 11 for usage problems and for a file that could not
be read or written.

How the command behaves:

* Only the first letter of an option argument counts (``-PX`` is ``-P``) and
  ``-V``, though in the usage text, is a syntax error like any other letter.
* The proxies of a p3d are only renamed, never lower cased or freed of a
  drive, although both are announced and counted (and the model rewritten).
* Of a wrp only the models (objects, roads, land classes) are looked at; its
  layer materials are neither listed nor renamed, whatever the usage text says.
* A text rvmat that had changes is written back as the text decoded from its
  binarised form.
* ``from`` must not be longer than the reference, asterisk pattern included.
"""

from __future__ import annotations

import sys
from typing import Callable, List, Optional

from .. import config as bbconfig
from ..depbo.bisdll import BisDLL
from ..depbo.chains import BisTokens, TokenPair, TokenPairs
from ..depbo.strings import BisError, FileStringA, FileStringW, FileTreeW, GenString
from .rapify import _err, pause

__all__ = ['main', 'PROGRAM', 'VERSION']

VERSION = 2.83
PROGRAM = 'MoveObject'

# FileStringW.fs_FileIs
_KIND_RVMAT = 5
_KIND_P3D = 21
_KIND_WRP = 22
_KIND_PEW = 36

_RAP_OPTIONS = 0x2000   # what Rapify.rap_CreateMeta is given
_RAP_AS_IT_WAS = 4      # Rapify.rap_Output: text stays text
_WRP_ALL_FILES = 9      # DeWrp.GetFilenames: restart, every kind of file


class _State:
    """The option flags and counters of one run."""

    def __init__(self) -> None:
        self.pause = True
        self.lower = False              # -X
        self.list_only = False
        self.pairs = TokenPairs()
        self.listed = BisTokens()       # names already shown for the current file
        self.pair_index = 0             # next pair to hunt for
        self.replacements = 0           # in the current file
        self.files_replaced = 0
        self.found = False              # a file of a known type was seen
        self.is_p3d = False
        self.dll: Optional[BisDLL] = None


# -- console ---------------------------------------------------------------------------

def _out(text: str) -> None:
    sys.stdout.write(text)


def _say(text: str) -> bool:
    """The print callback the engines are given: stdout, without carriage returns."""
    sys.stdout.write(text.replace('\r', ''))
    return True


def _banner(args: List[str], dll_version: str) -> None:
    """The banner line and the ``-#`` listing of the arguments."""
    shown = 'no_file'
    for arg in args:
        if arg[:1] not in ('+', '-'):
            name = FileStringW(arg)
            shown = arg if name.fs_FolderExists() else name.fs_ExtractFileOrFolder()
            break
    _err('%s Version %.2f, Dll %s "%s"\n' % (PROGRAM, VERSION, dll_version, shown))
    if args and args[0][1:2] == '#':
        _err('<argvars(%d) are:>\n' % (len(args) + 1))
        _out('%s\n' % (sys.argv[0] if sys.argv else PROGRAM))
        for arg in args:
            _out('%s\n' % arg)
        _out('</argvars>\n\n')
        args[0] = args[0][:1] + args[0][2:]


def _usage() -> int:
    _err('%s [-options] NameOfFileOrFolder// list only\n' % PROGRAM)
    _err('%s [-options] NameOfFileOrFolder from to\n' % PROGRAM)
    _err('%s [-options] NameOfFileOrFolder ReplacementList\n' % PROGRAM)
    _err('\n.ext=\n'
         '       .rvmat\n'
         '       .wrp\n'
         '       .pew\n'
         '       .p3d\n'
         'Options(case insensitive)\n'
         '       -X convert to lowercase\n'
         '       -V deprecated\n'
         '       -P do not pause\n\n'
         '\nExamples\n\n'
         'MoveObject MyGreatModel\n'
         '           Lists contents of MyGreatModel\n'
         'MoveObject MyGreatModel this\\folder that\\folder\n'
         '           renames any folders found\n'
         'MoveObject MyGreatWrp.wrp this\\folder\\*.rvmat another\\folder\n'
         '           renames only rvmat references\n')
    _err('bisbox options:\n' + bbconfig.OPTIONS_USAGE)
    return 11


# -- the replacement pairs ---------------------------------------------------------------

def _strip_root(text: str) -> str:
    """Without its leading back-slash or ``drive:\\``."""
    if text[:1] == '\\':
        return text[1:]
    if text[1:2] == ':':
        return text[3:]
    return text


def _check_pairs(pairs: TokenPairs) -> bool:
    """Take the roots off every pair; False (and why) for a blank or pointless one."""
    index = 0
    while True:
        pair = pairs.GetChain(index)
        if pair is None:
            return True
        index += 1
        if not pair.name or not pair.value:
            _err("replacement name is blank '%s' to '%s'\n" % (pair.name, pair.value))
            return False
        pair.name = _strip_root(pair.name)
        pair.value = _strip_root(pair.value)
        if pair.name == pair.value:
            _err("replacement names '%s' and '%s' are the same\n" % (pair.name, pair.value))
            return False


def _read_list(state: _State, name: str) -> bool:
    text = GenString()
    if text.ReadTextFile(name) is None:
        _err('cannot read replacement file %s\n\n' % name)
        return False
    while True:
        line = text.str_GetNextLine()
        if line is None:
            break
        _err('%s\n' % line)
        if not state.pairs.tkn_add_token_equals(line):
            _err('conversionlist failed\n')
            return False
    if not _check_pairs(state.pairs):
        return False
    state.pairs.tkn_sort(2)
    return True


def _lower(ch: str) -> str:
    return chr(ord(ch) + 32) if 'A' <= ch <= 'Z' else ch


def _match(pattern: str, name: str) -> Optional[str]:
    """What follows ``pattern`` in ``name``, None when the name does not start with it.

    From an asterisk on the pattern only asks for its extension.
    """
    if len(pattern) > len(name):
        return None
    i = 0
    while i < len(pattern) and pattern[i] != '*':
        if _lower(pattern[i]) != _lower(name[i]):
            return None
        i += 1
    rest = name[i:]
    if i == len(pattern):
        return rest
    if not i:
        return None
    want = pattern.rfind('.', i)
    have = rest.rfind('.')
    if want < 0 or have < 0 or pattern[want:].lower() != rest[have:].lower():
        return None
    return rest


def _move(state: _State, pair: TokenPair, name: str, store: Callable[[str], object]) -> None:
    """Apply one pair to one reference; ``store`` puts the changed name back."""
    text = name
    if state.lower and GenString(text).str_HasUpperCase():
        text = GenString(text).str_ToLower()
        _out('lowercasing %s\n' % text)
        state.replacements += 1
    if text[1:2] == ':':
        state.replacements += 1
        _out('removing hard drive from %s\n' % text)
        text = text[3:]
    rooted = text[:1] == '\\'
    body = text[1:] if rooted else text
    rest = _match(pair.name, body) if body else None
    if rest is None:
        if text != name:
            store(text)
        return
    moved = pair.value + rest
    state.replacements += 1
    _out('Replacing %s with %s\n' % (pair.name, moved))
    text = '\\' + moved if rooted else moved
    store(text)
    if state.is_p3d and FileStringA(text).fs_CompareExt('p3d'):
        state.dll.dll_GetDeP3d().p3d_set_proxy_name_from_normalised(text)


# -- one file ----------------------------------------------------------------------------

def _show(state: _State, name: Optional[str]) -> None:
    """List mode: a path, once per file."""
    if name and '\\' in name and state.listed.tkn_add(name, 0):
        _out('%s\n' % name)


def _references(state: _State, first: int, names: Callable[[int], Optional[str]],
                store: Callable[[str], object]) -> bool:
    """List the references of the open file, or hunt for every pair in them.

    True when the file has to be written back.
    """
    state.replacements = 0
    if state.list_only:
        state.listed.Clear()
        name = names(first)
        while name is not None:
            _show(state, name)
            name = names(0)
        return False
    while True:
        pair = state.pairs.GetChain(state.pair_index)
        state.pair_index += 1
        if pair is None:
            break
        _err("Hunting for '\\%s*'\n" % pair.name)
        name = names(first)
        while name is not None:
            _move(state, pair, name, store)
            name = names(0)
    _out('%d replacements\n' % state.replacements)
    if not state.replacements:
        return False
    _out('Creating output\n')
    state.files_replaced += 1
    return True


def _created(engine, code: int) -> bool:
    if code != 11:
        _err('%s\n' % engine.ErrorString(code))
    return code == 0


def _rvmat(state: _State, name: str) -> bool:
    rap = state.dll.dll_GetRap()
    _out('//%s\n' % name)
    code = rap.rap_CreateMeta(name, _RAP_OPTIONS, None)
    if code:
        _err('%s\n' % rap.ErrorString(code))
        return False
    if not _references(state, 1, rap.GetFilenames, rap.SetFilename):
        return True
    code = rap.rap_Output(name, _RAP_AS_IT_WAS)
    _err('%s\n' % rap.ErrorString(code))
    return code == 0


def _p3d(state: _State, name: str) -> bool:
    p3d = state.dll.dll_GetDeP3d()
    _out('//%s\n' % name)
    if p3d.Open(name, 0, _say):
        return False
    if not _references(state, 1, p3d.GetFilenames, p3d._set_current_filename):
        return True
    return _created(p3d, p3d.Create(name, -1))


def _wrp(state: _State, name: str) -> bool:
    wrp = state.dll.dll_GetDeWrp()
    _out('//%s\n' % name)
    if wrp.Open(name, 0, _say):
        return False
    if not _references(state, _WRP_ALL_FILES, wrp.GetFilenames, wrp.wrp_SetFilename):
        return True
    return _created(wrp, wrp.Create(name, -1))


def _pew(state: _State, name: str) -> bool:
    pew = state.dll.dll_GetDePew()
    _out('//%s\n' % name)
    if pew.Open(name, 0, _say):
        return False
    if not _references(state, 1, pew.GetFilenames, pew.pew_SetFilename):
        return True
    return _created(pew, pew.Create(name, 0))


def _file(state: _State, name: str) -> bool:
    """False stops the run; a file of another type is passed over."""
    state.is_p3d = False
    path = FileStringW(name)
    kind = path.fs_FileIs(name)
    if kind == _KIND_RVMAT:
        handler = _rvmat
    elif kind == _KIND_P3D:
        state.is_p3d = True
        handler = _p3d
    elif kind == _KIND_WRP:
        handler = _wrp
    elif kind == _KIND_PEW:
        handler = _pew
    else:
        return True
    state.found = True
    return handler(state, str(path))


def _folder(state: _State, folder: str) -> bool:
    tree = FileTreeW()
    opened = tree.ft_OpenDirNew(folder, None, 0)
    if opened != 1:
        return opened == 0
    while True:
        entry = tree.ft_GetEntry(2)
        if tree.ft_IsDir():
            if not _folder(state, entry):
                return False
        else:
            if not _file(state, entry):
                return False
            state.replacements = 0
            state.pair_index = 0
        if not tree.ft_Next():
            return True


# -- the command -------------------------------------------------------------------------

def _run(args: List[str], state: _State) -> int:
    dll = state.dll = BisDLL()
    _banner(args, dll.dll_GetVersionStr())
    i = 0
    while i < len(args) and args[i][:1] in ('+', '-'):
        option = args[i][1:2].upper()
        i += 1
        if option == 'P':
            state.pause = False
        elif option == 'X':
            state.lower = True
        else:
            _err('syntax error\n')
            return _usage()
    rest = args[i:]
    if not rest:
        return _usage()
    if len(rest) == 1:
        state.list_only = True
    elif len(rest) == 2:
        if not _read_list(state, rest[1]):
            return 1
    elif len(rest) == 3:
        if state.pairs.tkn_add(rest[1], rest[2]) is None or not _check_pairs(state.pairs):
            _err('syntax error\n')
            return _usage()
    else:
        _err('you are probably using spaced filenames. You need to enclose them in quotes')
        return _usage()
    target = FileStringW(rest[0])
    if target.fs_FolderExists():
        done = _folder(state, str(target))
    else:
        done = _file(state, str(target))
    if not done:
        return 11
    if not state.found:
        _err('No files or folders\n')
        return 1
    _out('//-----%d file(s) replaced====//\n' % state.files_replaced)
    return 0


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
    except NotImplementedError as error:
        sys.stdout.flush()
        _err('%s is not available\n' % error)
        code = 1
    sys.stdout.flush()
    if state.pause:
        pause()
    return code


if __name__ == '__main__':
    sys.exit(main())
