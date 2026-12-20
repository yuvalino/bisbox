"""MakePbo: build a pbo from a folder (front end of DePbo.pbo_Make).

    MakePbo [+|-option(s)] pbofolder [FolderAndOrFile[.pbo|.ebo|.xbo|.ifa]]

Exit code 0 on success, 1 for a command line error, 11 when the build failed.
"""

from __future__ import annotations

import os
import sys
from typing import List, Optional, Sequence, TextIO

from .. import config as bbconfig
from ..depbo.pbo import DePbo, PboMakeOptions

__all__ = ['main', 'EXE_NAME', 'EXE_VERSION']

EXE_NAME = 'MakePbo'
EXE_VERSION = 2.16

_USAGE = (
    'options:(CaSeINSensIive)\n'
    '? show syntax\n'
    '@=Prefix\n'
    '$ Enable no Prefix (see documentation)\n'
    'A deprecated Arma assumed\n'
    'B do not binarise cpp or sqm\n'
    'C CWC Cold War Crisis\n'
    'D Dayz (currently same as arma)\n'
    'E Elite Xbox no longer supported\n'
    'F ignored (was rebuild requiredAddons)\n'
    'R Resistance\n'
    'V Vbs lite no longer supported\n'
    'O or ! obfuscate not supported. use pboProject\n'
    "P Don't pause\n"
    'S Show rapified output\n'
    'W warnings are errors\n'
    'X=exclude files from pbo (see documentation)\n'
    'Z=exclude from Compression (see documentation)\n'
)


class _Usage(Exception):
    """Bad command line: show the syntax and exit with 1."""


def _dll_version(dll) -> str:
    try:
        text = dll.dll_GetVersionStr()
        if isinstance(text, str) and text:
            return text
    except Exception:
        pass
    from ..depbo.pbo import DLL_VERSION
    return DLL_VERSION


def _make_dll():
    """The owning BisDLL, when that module is usable."""
    try:
        from ..depbo.bisdll import BisDLL
        return BisDLL()
    except Exception:
        return None


def _banner(name: str, version: float, dll, args: Sequence[str], err: TextIO,
            tail: str = '\n\n') -> None:
    subject = 'no_file'
    for arg in args:
        if arg[:1] not in ('+', '-'):
            subject = arg
            if not os.path.isdir(arg):
                subject = os.path.basename(arg.rstrip('\\/')) or arg
            break
    err.write('%s Version %.2f, Dll %s "%s"%s'
              % (name, version, _dll_version(dll), subject, tail))


def _option_value(arg: str, at: int):
    """Value of an ``X=value`` style option whose '=' would be at ``at``.
    Returns None when there is no '=' (the value is the next argument)."""
    if arg[at:at + 1] != '=':
        return None
    value = arg[at + 1:]
    if value.startswith('"'):
        end = value.find('"', 1)
        if end < 0:
            raise _Usage()
        value = value[1:end]
    return value


def _list_argument(value: Optional[str], err: TextIO) -> Optional[str]:
    """An exclusion list given on the command line: a csv string, or (when
    it contains a path separator) a file whose text is the list.  A file
    without extension is looked for as .lst, then .txt."""
    if not value:
        return None
    if '\\' not in value and '/' not in value:
        return value
    path = value
    if os.path.splitext(os.path.basename(path))[1]:
        if not os.path.isfile(path):
            err.write('exclusion file does not exist\n')
            raise _Usage()
    else:
        path = value + '.lst'
        if not os.path.isfile(path):
            path = value + '.txt'
            if not os.path.isfile(path):
                err.write("default files of 'txt' or '.lst' do not exist\n")
                raise _Usage()
    try:
        with open(path, 'rb') as fh:
            raw = fh.read()
    except OSError:
        err.write('cannot open list file\n')
        raise _Usage() from None
    if raw.startswith(b'\xef\xbb\xbf'):
        raw = raw[3:]
    return raw.decode('utf-8', 'surrogateescape')


def _interactive() -> bool:
    """True when a key press can really be waited for (stdin is a console;
    on Windows the NUL device also claims to be a tty)."""
    try:
        if sys.stdin is None or not sys.stdin.isatty():
            return False
        if os.name == 'nt':
            import ctypes
            import msvcrt
            mode = ctypes.c_ulong()
            handle = msvcrt.get_osfhandle(sys.stdin.fileno())
            return bool(ctypes.windll.kernel32.GetConsoleMode(ctypes.c_void_p(handle),
                                                             ctypes.byref(mode)))
        return True
    except Exception:
        return False


def _pause(err: TextIO) -> None:
    """"Press the ANY key": the tools wait for a key unless run with -P."""
    err.write('\nPress the ANY key\n')
    err.flush()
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


def main(argv: Optional[Sequence[str]] = None) -> int:
    args: List[str] = list(sys.argv[1:] if argv is None else argv)
    try:
        args = bbconfig.activate_from_command_line(args)
    except bbconfig.ConfigError as error:
        sys.stderr.write('%s\n' % error)
        return 1
    out, err = sys.stdout, sys.stderr
    state = {'pause': True}
    try:
        result = _run(args, state, out, err)
    except _Usage:
        err.write('Syntax: %s [+|-option(s)] pbofolder [FolderAndOrFile[.pbo|.ebo|.xbo|.ifa]]\n'
                  % EXE_NAME)
        err.write(_USAGE)
        err.write('bisbox options:\n' + bbconfig.OPTIONS_USAGE)
        result = 1
    except KeyboardInterrupt:
        err.write('user cancelled')
        result = 1
    out.flush()
    if state['pause']:
        _pause(err)
    err.flush()
    return result


def _run(args: List[str], state: dict, out: TextIO, err: TextIO) -> int:
    dll = _make_dll()
    _banner(EXE_NAME, EXE_VERSION, dll, args, err)
    try:
        engine = dll.dll_GetDePbo()
    except Exception:
        engine = None
    if not isinstance(engine, DePbo):
        engine = DePbo(dll)

    options = int(PboMakeOptions.VERBOSE | PboMakeOptions.CHECK_EXTERNALS)
    kind = 0
    prefix = ''
    list_value: Optional[str] = None      # shared by X and Z
    exclude: Optional[str] = None
    no_compress: Optional[str] = None

    err.write('------args---------\n')
    index = 0
    while True:
        if index >= len(args):
            err.write('no file specified\n-------------------------\n')
            raise _Usage()
        arg = args[index]
        err.write('%s\n' % arg)
        if arg[:1] not in ('+', '-'):
            break
        index += 1
        at = 1
        while at < len(arg):
            letter = arg[at].upper()
            at += 1
            if letter == '$':
                options |= PboMakeOptions.NO_PREFIX
            elif letter == '@':
                value = _option_value(arg, at)
                if value is None:
                    if index >= len(args):
                        raise _Usage()
                    prefix = args[index]
                    index += 1
                else:
                    prefix = value
                    at = len(arg)
            elif letter in 'AF':
                pass
            elif letter == 'B':
                options |= PboMakeOptions.NO_BINARISE
            elif letter == 'C':
                kind = 0
            elif letter == 'D':
                kind = int(PboMakeOptions.DAYZ)
            elif letter == 'E':
                kind = int(PboMakeOptions.ELITE)
            elif letter == 'P':
                state['pause'] = False
            elif letter == 'R':
                kind = int(PboMakeOptions.RESISTANCE)
            elif letter == 'S':
                options |= PboMakeOptions.SHOW_RAPIFIED
            elif letter == 'W':
                options |= PboMakeOptions.WARNINGS_ARE_ERRORS
            elif letter == 'X':
                value = _option_value(arg, at)
                if value is None:
                    if index >= len(args):
                        raise _Usage()
                    list_value = args[index]
                    index += 1
                else:
                    list_value = value
                    at = len(arg)
                listed = _list_argument(list_value, err)
                if listed is not None:
                    exclude = listed
            elif letter == 'Z':
                value = _option_value(arg, at)
                if value is not None:
                    list_value = value
                    at = len(arg)
                listed = _list_argument(list_value, err)
                if listed is not None:
                    no_compress = listed
                options |= PboMakeOptions.COMPRESS
            else:
                raise _Usage()

    folder = args[index]
    rest = args[index + 1:]
    output = None
    if len(rest) == 1:
        output = rest[0]
        err.write('%s\n' % output)
    elif rest:
        raise _Usage()
    err.write('-------------------\n')
    err.flush()

    def show(text: str) -> bool:
        out.write(text.replace('\r', ''))
        return True

    return engine.pbo_Make(folder, options | (kind or int(PboMakeOptions.ARMA)), show,
                           prefix, output, no_compress, exclude)


if __name__ == '__main__':
    sys.exit(main())
