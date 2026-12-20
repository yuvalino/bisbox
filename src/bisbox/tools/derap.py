"""DeRap: binarised config -> text.

    derap [-options] RapifiedFileorFolder [destination]

Exit code 0 on success, 1 for usage problems, 100 when the file is not
rapified, otherwise the DeRap error code.
"""

from __future__ import annotations

import os
import sys
from typing import List, Optional

from .. import config as bbconfig
from ..depbo.rap import DeRap
from .rapify import _err, banner, pause

VERSION = 1.86
PROGRAM = 'DeRap'


def _usage() -> int:
    _err('Syntax: %s [-options] RapifiedFileorFolder [destination]\n' % PROGRAM)
    _err('            *.bin  to *.cpp\n')
    _err('            *.else to *.else.txt\n')
    _err('\n')
    _err('            -n noisy\n')
    _err('            -t use NON tabbed output (space)\n')
    _err("            -p don't pause\n")
    _err('            -Q Query if rapified (sets errorlevel 1 if not)\n')
    return 1


def _default_dest(source: str) -> str:
    root, ext = os.path.splitext(source)
    if ext.lower() == '.bin':
        return root + '.cpp'
    return source + '.txt'


def _one(derap: DeRap, source: str, dest: Optional[str], noisy: bool, query: bool) -> int:
    code, text = derap.drp_DecodeToText(source)
    if code:
        return code
    if query:
        return 0
    if noisy:
        sys.stdout.write((text or '').replace('\r', ''))
    if dest is None:
        dest = _default_dest(source)
    elif os.path.isdir(dest):
        dest = os.path.join(dest, _default_dest(os.path.basename(source.replace('\\', '/'))))
    if not derap.drp_WriteDecodedText(dest, 1):
        _err('cannot write to %s\n' % dest)
        return 6
    print('output is to %s' % dest)
    return 0


def _folder(derap: DeRap, folder: str, noisy: bool, query: bool) -> int:
    """Every rapified file below *folder* is decoded next to itself."""
    try:
        names = sorted(os.listdir(folder), key=str.lower)
    except OSError:
        _err('No folder\n')
        return 1
    for name in names:
        path = os.path.join(folder, name)
        if os.path.isdir(path):
            code = _folder(derap, path, noisy, query)
            if code:
                return code
            continue
        try:
            with open(path, 'rb') as fh:
                if fh.read(4) != b'\0raP':
                    continue
        except OSError:
            continue
        code = _one(derap, path, None, noisy, query)
        if code:
            return code
    return 0


def _run(args: List[str], state: dict) -> int:
    derap = DeRap()
    banner(PROGRAM, VERSION, derap._version(), args)
    _err('\n')
    noisy = False
    query = False
    i = 0
    while i < len(args) and args[i][:1] == '-':
        for ch in args[i][1:]:
            c = ch.lower()
            if c == 'n':
                noisy = True
            elif c == 't':
                derap.drp_SetTabChar(False)
            elif c == 'p':
                state['pause'] = False
            elif c == 'q':
                query = True
            else:
                return _usage()
        i += 1
    rest = args[i:]
    if not rest:
        return _usage()
    source = rest[0]
    dest = rest[1] if len(rest) > 1 else None
    if os.path.isdir(source):
        return _folder(derap, source, noisy, query)
    return _one(derap, source, dest, noisy, query)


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
