"""ExtractPbo: list or extract pbos (front end of DePbo.pbo_Extract).

    ExtractPbo [-options...] PboName[.pbo|.xbo|.ifa]|FolderName|Extraction.lst|.txt  [destination]

Exit code 0 on success, 1 for a command line error, 11 when extraction failed.
"""

from __future__ import annotations

import os
import sys
from typing import List, Optional, Sequence, TextIO

from .. import config as bbconfig
from ..depbo.pbo import DePbo, PboExtractOptions
from .makepbo import _banner, _make_dll, _pause

__all__ = ['main', 'EXE_NAME', 'EXE_VERSION']

EXE_NAME = 'ExtractPbo'
EXE_VERSION = 2.35

_UNIVERSAL = (
    'ALL options are case InSenSITive\n'
    'Options can be catenated together or separated by whitespace '
    '(each spaced option needs a +/- indicator)\n'
    'Eg -P -W, -pW, -P-w, and -P +w are mutually equivalent.\n'
    'Universal options for all exes.\n'
    '+|-? or empty cmdline: show this syntax\n'
    "+|-P: don't pause on completion\n"
    '+|-W: warnings are errors (see readme)\n'
    '+|-#: list cmdline arg,u,ments (must be first character in first arg)\n'
    'Specific options:\n'
)

_SPECIFIC = (
    '  -F=File(s) ToExtract[,...]\n'
    '  -L list contents only (do not extract)\n'
    '  -LB brief listing (dir style) \n'
    '  -N Noisy\n'
    '  -R do not convert binarised param files (config.bin eg)\n'
    '   Vbs2 lite options (normally not required self detect)\n'
    '  -V1 force vbs2 lite UK extraction\n'
    '  -V2 force vbs2 lite US extraction\n\n'
)


class _Usage(Exception):
    """Bad command line: optional reason (to stdout), syntax, exit code 1."""

    def __init__(self, reason: str = '') -> None:
        super().__init__(reason)
        self.reason = reason


class _Settings:
    def __init__(self) -> None:
        self.pause = True
        self.options = int(PboExtractOptions.DERAP)
        self.noisy = False
        self.files: Optional[str] = None
        self.positional: List[str] = []
        self.show_args = False


def _parse(args: Sequence[str], cfg: _Settings) -> None:
    for number, arg in enumerate(args):
        if arg[:1] not in ('+', '-'):
            cfg.positional.append(arg)
            continue
        at = 1
        while at < len(arg):
            letter = arg[at].upper()
            at += 1
            if letter in '+-':
                continue
            if letter == 'P':
                cfg.pause = False
            elif letter == 'W':
                cfg.options |= PboExtractOptions.STRICT
            elif letter == '#' and number == 0 and at == 2:
                cfg.show_args = True
            elif letter == 'F':
                if arg[at:at + 1] != '=':
                    raise _Usage('unknown option %s\n' % arg[at - 1:])
                value = arg[at + 1:]
                if value.startswith('"') and value.endswith('"') and len(value) > 1:
                    value = value[1:-1]
                cfg.files = value
                at = len(arg)
            elif letter == 'L':
                cfg.options |= PboExtractOptions.LIST
                if arg[at:at + 1].upper() == 'B':
                    cfg.options |= PboExtractOptions.BRIEF
                    at += 1
            elif letter == 'N':
                cfg.noisy = True
            elif letter == 'R':
                cfg.options &= ~int(PboExtractOptions.DERAP)
            elif letter == 'V':
                which = arg[at:at + 1]
                if which == '1':
                    cfg.options |= PboExtractOptions.VBSLITE_UK
                    at += 1
                elif which == '2':
                    cfg.options |= PboExtractOptions.VBSLITE_US
                    at += 1
            elif letter == 'J':
                raise _Usage('junctions no longer supported\n')
            else:
                raise _Usage('' if letter == '?' else 'unknown option %s\n' % arg[at - 1:])


def _pbo_list(path: str, out: TextIO) -> List[str]:
    """Names in an extraction list (.lst / .txt): one pbo per line."""
    try:
        with open(path, 'rb') as fh:
            raw = fh.read()
    except OSError:
        out.write("can't open list file %s\n" % path)
        raise _Usage() from None
    if raw.startswith(b'\xef\xbb\xbf'):
        raw = raw[3:]
    text = raw.decode('utf-8', 'surrogateescape')
    names = [line.strip().strip('"') for line in text.splitlines()]
    return [n for n in names if n and not n.startswith('//')]


def main(argv: Optional[Sequence[str]] = None) -> int:
    args: List[str] = list(sys.argv[1:] if argv is None else argv)
    try:
        args = bbconfig.activate_from_command_line(args)
    except bbconfig.ConfigError as error:
        sys.stderr.write('%s\n' % error)
        return 1
    out, err = sys.stdout, sys.stderr
    cfg = _Settings()
    dll = _make_dll()
    try:
        result = _run(args, cfg, dll, out, err)
    except _Usage as usage:
        if usage.reason:
            out.write(usage.reason)
        out.write('destination *must* contain a drive specifier\n\n')
        out.flush()
        _banner(EXE_NAME, EXE_VERSION, dll, args, err, '\n')
        err.write('\nSyntax: %s [-options...] PboName[.pbo|.xbo|.ifa]|FolderName|'
                  'Extraction.lst|.txt  [destination]\n' % EXE_NAME)
        err.write(_UNIVERSAL)
        err.write(_SPECIFIC)
        result = 1
    except KeyboardInterrupt:
        err.write('user cancelled')
        result = 1
    out.flush()
    if cfg.pause:
        _pause(err)
    err.flush()
    return result


def _run(args: List[str], cfg: _Settings, dll, out: TextIO, err: TextIO) -> int:
    _parse(args, cfg)
    if cfg.show_args:
        out.write('<argvars(%d) are:>\n' % len(args))
        for arg in args:
            out.write('%s\n' % arg)
        out.write('<argvars>\n')
    if not cfg.positional:
        raise _Usage('argcount <1\n')
    if len(cfg.positional) > 2:
        raise _Usage('args >3\n')
    source = cfg.positional[0]
    destination = cfg.positional[1] if len(cfg.positional) > 1 else None

    listing = bool(cfg.options & PboExtractOptions.LIST)
    if not (listing and cfg.options & PboExtractOptions.BRIEF):
        _banner(EXE_NAME, EXE_VERSION, dll, args, err, '\n')
        err.flush()

    try:
        engine = dll.dll_GetDePbo()
    except Exception:
        engine = None
    if not isinstance(engine, DePbo):
        engine = DePbo(dll)

    def show(text: str) -> bool:
        out.write(text.replace('\r', ''))
        return True

    callback = show if (cfg.noisy or listing) else None

    if os.path.splitext(source)[1].lower() in ('.lst', '.txt') and os.path.isfile(source):
        sources = _pbo_list(source, out)
    else:
        sources = [source]
    result = 0
    for name in sources:
        result = engine.pbo_Extract(name, cfg.options, callback, cfg.files, destination)
        if result:
            break
    return result


if __name__ == '__main__':
    sys.exit(main())
