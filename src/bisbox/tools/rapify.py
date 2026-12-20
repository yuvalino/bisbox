"""Rapify: text config -> binarised config.

    rapify [+|-options] filename [destname]

Exit code 0 on success, 1 for usage problems, otherwise the Rapify error code.
"""

from __future__ import annotations

import os
import sys
from typing import List, Optional

from .. import config as bbconfig
from ..depbo.rap import Rapify

VERSION = 1.93
PROGRAM = 'Rapify'

_UNIVERSAL = (
    "ALL options are case InSensSITive\n"
    "Options can be catenated together or separated by whitespace (each spaced option needs a +/- indicator)\n"
    "Eg -P -W, -pW, -P-w, and -P +w are mutually equivalent.\n"
    "Universal options for all exes.\n"
    "+|-? or empty cmdline: show this syntax\n"
    "+|-P: don't pause on completion\n"
    "+|-W: warnings are errors (see readme)\n"
    "+|-#: list cmdline arg,u,ments (must be first in first arg)\n"
    "Specific options:\n"
)


def _err(text: str) -> None:
    sys.stderr.write(text)
    sys.stderr.flush()


def _out(text: str) -> bool:
    sys.stdout.write(text)
    return True


def _dll_version(rap: Rapify) -> str:
    getter = getattr(getattr(rap, '_dll', None), 'dll_GetVersionStr', None)
    if getter is not None:
        try:
            return str(getter())
        except Exception:
            pass
    from ..depbo.rap import DLL_VERSION
    return DLL_VERSION


def banner(program: str, version: float, dll_version: str, args: List[str]) -> None:
    """``<program> Version x.yy, Dll z "file"`` plus the ``-#`` argument dump."""
    shown = 'no_file'
    for a in args:
        if a[:1] not in ('+', '-'):
            shown = a if os.path.isdir(a) else os.path.basename(a.replace('\\', '/').rstrip('/')) or a
            break
    _err('%s Version %.2f, Dll %s "%s"\n' % (program, version, dll_version, shown))
    if args and args[0][1:2] == '#':
        _err('<argvars(%d) are:>\n' % (len(args) + 1))
        print(sys.argv[0] if sys.argv else program)
        for a in args:
            print(a)
        print('<argvars>\n')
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


def pause() -> None:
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


def _usage() -> int:
    _err('Syntax: %s [+|-options] filename [destname]\n' % PROGRAM)
    _err(_UNIVERSAL)
    _err('        default output: *.cpp to *.bin: *.else to *.else.bin\n')
    _err('+|-options (case insensitive)\n')
    _err(' +|-N Noisy ON\n')
    _err(' +|-A Arma (or xbox) compile (default)\n')
    _err(' +|-D Dayz compile\n')
    _err(' +|-O OFP compile\n')
    _err(' +|-X XBOX with signature compile\n')
    _err(' +|-E Check File References\n')
    _err(' +|-L Lintcheck only (no save file)\n')
    _err(' +|-Y Rename cfgpatches\n')
    _err('bisbox options:\n' + bbconfig.OPTIONS_USAGE)
    return 1


def _same_file(a: str, b: str) -> bool:
    return a.replace('/', '\\').lower() == b.replace('/', '\\').lower()


def _run(args: List[str], state: dict) -> int:
    rap = Rapify()
    banner(PROGRAM, VERSION, _dll_version(rap), args)
    flags = 1
    lint = False
    noisy = False
    i = 0
    while True:
        if i >= len(args):
            return _usage()
        arg = args[i]
        if arg[:1] not in ('+', '-'):
            break
        if len(arg) < 2:
            return _usage()
        for ch in arg[1:]:
            c = ch.lower()
            if c == '@':
                flags |= 0x200
            elif c == 'a':
                flags = flags & 6 | 1
            elif c == 'd':
                flags = flags & 5 | 2
            elif c == 'e':
                flags |= 0x10
            elif c == 'l':
                lint = True
                flags |= 0x1000
            elif c == 'n':
                noisy = True
            elif c == 'o':
                flags &= 7
            elif c == 'w':
                flags |= 0x20
            elif c == 'x':
                flags = flags & 2 | 5
            elif c == 'p':
                state['pause'] = False
            elif c in ('#', 'v'):
                pass
            else:
                _err("/////////\nunknown option '%c\n/////////////\n" % ch)
                return _usage()
        i += 1
    source = args[i]
    last = args[-1]
    callback = _out if noisy else None

    if not lint and not rap.rap_filename_has_rap_ext(source):
        _err('lintable only use option -L\n\n')
        return 1

    if os.path.isdir(source):
        return _folder(rap, source, flags, callback)

    dest = last
    if os.path.isdir(dest):
        dest = os.path.join(dest, os.path.basename(source.replace('\\', '/')))
    root, ext = os.path.splitext(dest)
    if ext.lower() == '.cpp':
        dest = root + '.bin'
    elif _same_file(dest, source):
        dest += '.bin'

    code = rap.rap_CreateMeta(source, flags, callback)
    if not code:
        if lint:
            _err('No Error(s)')
            return 0
        code = rap.rap_Output(dest, flags)
        if not code:
            _err('Output is to %s\n' % dest)
            return 0
    if not noisy:
        _err('\nErrors found. rerun with -noisy option to see decode\n\n')
    return code


def _folder(rap: Rapify, folder: str, flags: int, callback) -> int:
    """Lint checks every *.cpp below *folder* (nothing is written)."""
    try:
        names = sorted(os.listdir(folder), key=str.lower)
    except OSError:
        _err('No folder\n')
        return 1
    for name in names:
        path = os.path.join(folder, name)
        if os.path.isdir(path):
            if _folder(rap, path, flags, callback):
                return 1
        elif name.lower().endswith('.cpp'):
            print('\n%s' % path)
            sys.stdout.flush()
            code = rap.rap_CreateMeta(path, flags, callback)
            if code:
                return code
    return 0


def main(argv: Optional[List[str]] = None) -> int:
    args = list(sys.argv[1:] if argv is None else argv)
    try:
        args = bbconfig.activate_from_command_line(args)
    except bbconfig.ConfigError as error:
        sys.stderr.write('%s\n' % error)
        return 1
    state = {'pause': True}
    try:
        code = _run(args, state)
    except KeyboardInterrupt:
        _err('user cancelled\n')
        return 1
    sys.stdout.flush()
    if state['pause']:
        pause()
    return code


if __name__ == '__main__':
    sys.exit(main())
