"""ConvertWrp: terrain (wrp) and pew converter.

    convertwrp [-options] nameofWrp[.wrp] [totype] [ConfigFile]
    convertwrp [-options] nameofPew.pew [8]

A wrp is written again as ``totype`` (default 8): 4 ``name_4WVR.wrp``, 8
``name_8WVR.wrp``, or a binarised type (2, 3, 17, 18, 20, 24, 25, 28:
``name_OPRW_CWC.wrp``, ``name_OPRW_RES.wrp``, ``nameOPRW_ELITE.wrp`` ...), and
the result is read back as a check.  Types 58, 59 and 60 make ``name.pew``, a
Visitor project of that POSEW version, from the wrp.  A pew becomes
``name_8WVR.wrp``.  Everything is written next to the source.

Options (one argument, letters catenated, case insensitive):

    -U  textures of an OFP wrp get their rvmat in ``\\<texture path>`` (the root of the drive)
    -S  ... in ``<name>\\<texture path>`` next to the wrp (default)
    -C  OFP models are replaced by their later equivalents (a fixed list)
    -O  accepted, does nothing
    -P  do not pause at the end

Making a pew: the object templates are coloured and typed by a pew config
(``class Objects { colors[] = ... }``): the ``ConfigFile`` argument, else
``<name>.cfg`` next to the wrp, else ``pew.cfg`` in that folder, else none (all
natural).  The models are measured, so they are looked for on drive ``P:``.

Exit code 0 on success, 1 for usage problems and failures of this command,
otherwise the error code of the DeWrp or DePew engine.

How the command behaves:

* The usage text lists 28 as a pew type; it is the binarised DayZ wrp type, and
  there is no way to ask for a POSEW28.  1 (``name_1WVR``) is accepted too.
* A ``ConfigFile`` must exist under the name given; ``.cfg`` is added to a name
  without extension only afterwards.  A missing one shows the usage.
* The two counts of "Copying n Materials" and "Converting n rvmat Indices" are
  swapped.
* A model that cannot be measured does not stop the pew from being written.
* ``-C`` only looks at names that begin with ``o\\`` or with the letter ``d``.

What a wrp can be written as is what ``DeWrp.wrp_Create`` can do: 4 and 8
from anything unbinarised or binarised, a binarised type only from a wrp of
that same type; the rest ends with "cannot convert wrp" (21).
"""

from __future__ import annotations

import sys
from typing import List, Optional

from .. import config as bbconfig
from ..depbo.bisdll import BisDLL
from ..depbo.strings import BisError, FileKind, FileStringW, GenericErrors
from ._ofp_models import OFP_TO_CA
from .rapify import _err, pause

VERSION = 1.90
PROGRAM = 'ConvertWrp'

#: what follows the source name, by target type
_SUFFIX = {
    1: '_1WVR', 2: '_OPRW_CWC', 3: '_OPRW_RES', 4: '_4WVR', 8: '_8WVR',
    17: 'OPRW_ELITE', 18: 'OPRW_ARMA18', 20: 'OPRW_ARMA20', 24: 'OPRW_ARMA24', 25: 'OPRW_ARMA25',
    28: 'OPRW_DAYZ28', 58: '.pew', 59: '.pew', 60: '.pew',
}
_PEW_TYPES = (58, 59, 60)

_USAGE = (
    'ConvertWrp [-options] nameofWrp[.wrp]  [totype]  [ConfigFile]\n'
    'Options(case insensitive)\n'
    '-u. create ofp rvmats UNsafely\n'
    '-s. create ofp rvmats Safely(default)\n'
    "-c. replace ofp p3d's to ca equivalents\n"
    "-O. replace ofp p3d's to ca equivalents (scan p drive)\n"
    'ToTypes:\n'
    '  2:OPRW_CWC\n'
    '  3:OPRW_RES\n'
    '  4:4WVR\n'
    '  8:8WVR (default)\n'
    ' 17:OPRW_ELITE\n'
    ' 18:OPRW_ARMA18\n'
    ' 20:OPRW_ARMA20\n'
    ' 28:PEW POSEW28(OfpRes)\n'
    ' 58:PEW POSEW58(Arma/Elite)\n'
    ' 59:PEW POSEW59(Arma)\n'
    ' 60:PEW POSEW60(Arma1/Arma2)\n'
)

_RVMAT_HEAD = (
    'ambient[]={0.89999998,0.89999998,0.89999998,1};\r\n'
    'diffuse[]={0.89999998,0.89999998,0.89999998,1};\r\n'
    'forcedDiffuse[]={0.02,0.02,0.02,1};\r\n'
    'emmisive[]={0,0,0,0};\r\n'
    'specular[]={0,0,0,0};\r\n'
    'specularPower=0;\r\n'
)
_RVMAT_STAGE = 'class Stage%d\r\n{\r\n\ttexture="%s";\r\n\ttexGen=%d;\r\n};\r\n'
_RVMAT_TEXGEN = (
    'class TexGen%d\r\n{\r\n'
    '\tuvSource="%s";\r\n'
    '\tclass uvTransform\r\n'
    '\t{\r\n'
    '\t\taside[]={0.001953125,0,0};\r\n'
    '\t\tup[]={0,0,0.001953125};\r\n'
    '\t\tdir[]={0,-0.001953125,0};\r\n'
    '\t\tpos[]={-3.015625,6.359375,0};\r\n'
    '\t};\r\n'
    '};\r\n'
)


class _State:
    """The options of one run and the two engines."""

    def __init__(self) -> None:
        self.pause = True
        self.safe = True            # -S / -U
        self.ofp_models = 0         # 2: -C, 1: -O (which nothing looks at)
        self.wrp = None
        self.pew = None


# -- console ---------------------------------------------------------------------------

def _out(text: str) -> None:
    try:
        sys.stdout.write(text)
    except UnicodeEncodeError:
        encoding = getattr(sys.stdout, 'encoding', None) or 'utf-8'
        sys.stdout.write(text.encode(encoding, 'replace').decode(encoding, 'replace'))


def _say(text: str) -> bool:
    """The print callback the engines are given: stdout, without carriage returns."""
    _out(text.replace('\r', ''))
    return True


def _banner(dll_version: str, args: List[str]) -> None:
    shown = 'no_file'
    for arg in args:
        if arg[:1] not in ('+', '-'):
            name = FileStringW(arg)
            shown = arg if name.fs_FolderExists() else name.fs_ExtractFileOrFolder()
            break
    _err('%s Version %.2f, Dll %s "%s"\n' % (PROGRAM, VERSION, dll_version, shown))


def _usage() -> int:
    _err(_USAGE)
    _err('bisbox options:\n' + bbconfig.OPTIONS_USAGE)
    return 1


def _atoi(text: str) -> int:
    """C ``atoi``: leading blanks, a sign, then digits as far as they go."""
    text = text.lstrip(' \t\n\v\f\r')
    sign = 1
    if text[:1] in ('+', '-'):
        sign = -1 if text[0] == '-' else 1
        text = text[1:]
    digits = 0
    while digits < len(text) and text[digits].isascii() and text[digits].isdigit():
        digits += 1
    return sign * int(text[:digits]) if digits else 0


# -- the drive the models are on -------------------------------------------------------

def _push_drive(scratch: FileStringW) -> bool:
    return bool(scratch.fs_push_drive('P'))


def _pop_drive(scratch: FileStringW) -> bool:
    return bool(scratch.fs_pop_drive())


# -- wrp to wrp --------------------------------------------------------------------------

def _wrp_file(name: str) -> str:
    return FileStringW(name).fs_AddExt('wrp')


def _convert(state: _State, target: int, dest: str) -> int:
    wrp = state.wrp
    code = wrp.wrp_Create(dest, target)
    if code:
        return code
    _out('=====Conversion check=====\n')
    code = wrp.wrp_Open(_wrp_file(dest), 0, _say, name=dest)
    if not code:
        _out('\noutput is to %s\n' % dest)
    return code


# -- pew to wrp --------------------------------------------------------------------------

def _from_pew(state: _State, dest: str) -> int:
    wrp = state.wrp
    _out('Making %s.wrp ...\n' % dest)
    code = wrp.wrp_CreateFromPew(8, state.pew, _say)
    if code:
        return code
    _out('...Writing wrp\n')
    code = wrp.wrp_Create(dest, 8)
    if code:
        return code
    _out('\n*********verifying wrp===========\n')
    return wrp.wrp_Open(_wrp_file(dest), 0, _say, name=dest)


# -- wrp to pew --------------------------------------------------------------------------

def _write_rvmat(path: FileStringW, texture: str) -> bool:
    handle = FileStringW(path).fs_create_file(1, str(path))
    if handle is None:
        return False
    text = _RVMAT_HEAD + _RVMAT_STAGE % (0, texture, 3) + _RVMAT_TEXGEN % (3, 'worldPos')
    try:
        handle.write(text.encode('utf-8'))
    finally:
        handle.close()
    return True


def _make_rvmats(state: _State, dest: str) -> bool:
    """A material for every texture of an OFP wrp; the wrp itself keeps naming the textures."""
    for entry in state.wrp.wrp_get_rvmat():
        name = FileStringW(entry.name)
        if name.fs_FileIs() != FileKind.PAA:
            continue
        texture = str(name)
        name.fs_ReplaceExt('.rvmat')
        if state.safe:
            base = FileStringW(dest)
            base.fs_RemoveExt()
            path = FileStringW('%s\\%s' % (base, name))
        else:
            path = FileStringW('\\%s' % name)
        if not state.wrp.GetIO().io_mkdir(path.fs_ExtractDriveAndPath()):
            _err('cannot make folders for %s\n' % path)
            return False
        if not _write_rvmat(path, texture):
            return False
    return True


def _replace_ofp_model(name: str) -> Optional[str]:
    """The later equivalent of an OFP model, when the list has one."""
    if name[:2].lower() != 'o\\' and name[:1].lower() != 'd':
        return None
    lowered = name.lower()
    for old, new in OFP_TO_CA:
        if old.lower() == lowered:
            return new
    return None


def _replace_ofp_models(state: _State) -> int:
    """Rename the models in place; the number of them that changed."""
    wrp = state.wrp
    templates = wrp.wrp_get_object_index()
    renamed = {}
    for index, template in enumerate(templates):
        new = _replace_ofp_model(template.name)
        if new is not None:
            template.name = renamed[index] = new
    for obj in wrp.wrp_get_object():
        new = renamed.get(obj.model_index)
        if new is not None:
            obj.name = new
    return len(renamed)


def _make_pew(state: _State, dest: str, pewtype: int, config: str) -> int:
    """0, an engine's error code, or -1 for a failure that was reported here."""
    wrp, pew = state.wrp, state.pew
    code = pew.MakePew(dest, pewtype, wrp, _say, config)
    if code:
        return code
    _out('Copying Elevations\n')
    pew.AddPewElevations(wrp)
    is_ofp = wrp.wrp_IsOFP()
    if is_ofp:
        _out('Converting to rvmat\n')
        if not _make_rvmats(state, dest):
            return -1
    _out('Copying %u Materials(rvmat)\n' % wrp.wrp_get_rvmat_indices_count())
    pew.AddPewMaterials(wrp)
    _out('Converting %u rvmat Indices\n' % wrp.wrp_get_rvmat_count())
    if not pew.AddPewMaterialIndexes(wrp):
        _err('LayerSize mismatch\n')
        return -1
    if state.ofp_models == 2 and is_ofp:
        _out('Converting ofp to ca\n')
        _out('%d changes\n' % _replace_ofp_models(state))
    _out('Converting %d Models (p3d)\n' % wrp.wrp_get_object_count())
    scratch = FileStringW()
    if not _push_drive(scratch):
        _err("Drive 'P:\\' does not exist\n")
        return 1
    code = pew.AddPewModels(wrp)
    if _pop_drive(scratch):
        return pew.pew_Create(dest, 0)      # whatever the models did
    return code or 1


def _find_config(source: str, given: str) -> Optional[str]:
    """The pew config to use ('' for none); None when the one asked for is not there."""
    config = FileStringW(given)
    if given:
        if not config.fs_FileExists():
            return None
    else:
        config.SetString('%s.cfg' % FileStringW(source).fs_ExtractDriveFileAndPathNoExt())
        if not config.fs_FileExists():
            config.fs_ReplaceFileOrFolder('pew.cfg')
            if not config.fs_FileExists():
                config.fs_Clear()
    if str(config) and not config.fs_ExtractExt():
        config.fs_AddExt('.cfg')
    return str(config)


# -- the command -------------------------------------------------------------------------

def _run(args: List[str], state: _State) -> int:
    dll = BisDLL()
    _banner(dll.dll_GetVersionStr(), args)
    state.pew = dll.dll_GetDePew()
    state.wrp = dll.dll_GetDeWrp()
    if not args:
        return _usage()
    if args[0][:1] == '-':
        for ch in args[0][1:]:
            c = ch.upper()
            if c == 'C':
                state.ofp_models = 2
            elif c == 'O':
                state.ofp_models = 1
            elif c == 'P':
                state.pause = False
            elif c == 'S':
                state.safe = True
            elif c == 'U':
                state.safe = False
            else:
                return _usage()
        args = args[1:]
    if not 1 <= len(args) <= 3:
        return _usage()
    source = args[0]
    target = _atoi(args[1]) if len(args) > 1 else 8
    given_config = args[2] if len(args) > 2 else ''
    dest = FileStringW(source)
    is_pew = bool(dest.fs_CompareExt('.pew'))
    if is_pew:
        dest.fs_RemoveExt()
        if target != 8:
            return _usage()
    elif dest.fs_ExtractExt():
        if not dest.fs_CompareExt('wrp'):
            _err('wrp extension expected\n')
            return 1
        dest.fs_RemoveExt()
    if target not in _SUFFIX:
        return _usage()
    dest = str(dest) + _SUFFIX[target]
    if is_pew:
        _out('\nReading %s....\n==========\n' % source)
        code = state.pew.pew_Open(source, 0, _say)
        if not code:
            code = _from_pew(state, dest)
        return code
    code = state.wrp.wrp_Open(source, 0, _say, name=source)
    if code:
        return code
    if target not in _PEW_TYPES:
        return _convert(state, target, dest)
    config = _find_config(source, given_config)
    if config is None:
        _err('config file does not exist\n')
        return _usage()
    _out('Building pew.......\n')
    code = _make_pew(state, dest, target, config)
    if code < 0:
        return 1
    if not code:
        _out('=====Conversion check=====\n')
        code = state.pew.pew_Open(dest, 0, _say)
    return code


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
        _err('user cancelled')
        code = 1
    except BisError as error:
        sys.stdout.flush()
        # a thrown text is shown as it is, a thrown number as the exit code
        _err(error.message if error.code == GenericErrors.INTERNAL_THROW
             else 'exe returned code %d\n' % error.code)
        code = 1
    sys.stdout.flush()
    if state.pause:
        pause()
    return code


if __name__ == '__main__':
    sys.exit(main())
