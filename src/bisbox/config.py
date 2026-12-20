"""Configuration files.

bisbox reads its settings from TOML files:

1. the built-in defaults
2. the user file: ``$XDG_CONFIG_HOME/bisbox/config.toml``, or
   ``~/.config/bisbox/config.toml`` when that variable is not set
3. the project file: ``bisbox.toml`` in the folder being worked on or the
   nearest folder above it
4. the command line

Each later source overrides the earlier ones, key by key.  ``--config=FILE``
replaces steps 2 and 3 by that one file and ``--no-config`` skips them.

The ``[build]`` table holds what the ``pboproject`` command builds with::

    [build]
    engine = "dayz"
    mod = "P:/@MyMod"
    key = "P:/mykey.biprivatekey"
    sign = true
    clean = true
    stage = true
    exclude_file = "tools/build_exclude.lst"
    properties = { product = "dayz ugc" }

A relative path in a file is taken from the folder that file is in.

The ``[warnings]`` table says what each check of the tools does when it finds
something: ``"off"`` (say nothing), ``"warn"`` (say it and carry on) or
``"error"`` (say it and stop).  The names are in :data:`WARNINGS`::

    [warnings]
    cutscenes = "off"
    binarize_errors = "warn"

Every tool obeys it, and each takes ``--warn=NAMES``, ``--error=NAMES`` and
``--ignore=NAMES`` (comma separated) to set states for one run.
"""

from __future__ import annotations

import os
import tomllib
from dataclasses import dataclass, field
from typing import Any, Dict, Iterable, List, Optional, Tuple

__all__ = [
    'ConfigError', 'Config', 'BuildKey', 'BUILD_KEYS', 'ENGINES', 'PROJECT_FILE', 'DEFAULT',
    'COMMAND_LINE', 'user_config_path', 'find_project_config', 'load_file', 'load', 'format_toml',
    'WARNINGS', 'WARNING_STATES', 'WARNING_DEFAULTS', 'ERROR_DEFAULTS', 'warning_masks',
    'warning_states', 'parse_warning_names', 'set_active_warnings', 'set_active_masks',
    'active_warning_masks', 'split_options', 'activate_from_command_line', 'OPTIONS_USAGE',
]

PROJECT_FILE = 'bisbox.toml'
USER_FILE = os.path.join('bisbox', 'config.toml')

#: where a value came from when no file set it
DEFAULT = 'default'
COMMAND_LINE = 'command line'

#: ``[build] engine`` names
ENGINES = ('arrowhead', 'arma3', 'dayz')


class ConfigError(Exception):
    """A config file that cannot be read or holds something bisbox does not know."""

    def __init__(self, message: str, path: str = '') -> None:
        super().__init__('%s: %s' % (path, message) if path else message)
        self.path = path


@dataclass(frozen=True)
class BuildKey:
    """One key of the ``[build]`` table.

    ``target``  ``'settings'`` or ``'extras'``: which object of the pboproject tool it sets
    ``attr``    the field of that object
    ``kind``    ``bool``, ``str``, ``engine``, ``path`` (relative to its file), ``list``
                (of strings; one comma separated string is accepted too) or ``table``
                (name = "value" pairs)
    ``invert``  the field holds the opposite of the key (``binarize_configs`` and the like)
    ``help``    one line for ``bisbox config show``
    """

    name: str
    target: str
    attr: str
    kind: str
    invert: bool = False
    help: str = ''


BUILD_KEYS: Tuple[BuildKey, ...] = (
    BuildKey('engine', 'settings', 'm_engine', 'engine', help='arrowhead, arma3 or dayz'),
    BuildKey('mod', 'settings', 'fs_target_mod', 'path', help='mod folder the pbo goes to'),
    BuildKey('key', 'settings', 'fs_privatekey', 'path', help='private key to sign with'),
    BuildKey('sign', 'settings', 'm_sign', 'bool', help='sign the pbo'),
    BuildKey('clean', 'settings', 'm_clean', 'bool', help='clear the temp copy first'),
    BuildKey('temp', 'settings', 'drive_temp_folder', 'str', help='temp folder on the project drive'),
    BuildKey('project_drive', 'settings', 'prj_Pdrive', 'str', help='the project drive'),
    BuildKey('island_config', 'settings', 'fs_island_config', 'str', help='config folder of a wrp'),
    BuildKey('pbo_name', 'settings', 'm_pbo_name', 'str', help='name of the pbo (default: the folder)'),
    BuildKey('exclude', 'settings', 'exclude_from_pbo', 'list', help='names never packed'),
    BuildKey('compress', 'settings', 'm_compress', 'bool', help='compress entries'),
    BuildKey('exclude_from_compression', 'settings', 'wildcard_exclude_from_compression', 'list',
             help='names never compressed'),
    BuildKey('binarize_configs', 'settings', 'B_no_binarise_cpp_or_sqm', 'bool', invert=True,
             help='rapify config.cpp and mission.sqm'),
    BuildKey('convert_to_ogg', 'settings', 'm_convert_to_ogg', 'bool', help='wav and wss become ogg'),
    BuildKey('png_conversion', 'settings', 'm_disable_png_conversion', 'bool', invert=True,
             help='convert png to paa (DayZ)'),
    BuildKey('shrink_p3d', 'settings', 'm_shrink_p3d', 'bool', help='binarize -shrinkP3D (DayZ)'),
    BuildKey('warnings_are_errors', 'settings', 'm_warnings', 'bool', help='the -W option'),
    BuildKey('noisy', 'settings', 'm_noisy', 'bool', help='more in the log'),
    BuildKey('obfuscate', 'settings', 'm_obfuscate', 'bool', help='obfuscate the pbo'),
    BuildKey('no_prefix', 'settings', 'm_no_prefix', 'bool', help='allow a pbo without a prefix'),
    BuildKey('rename_cfgpatches', 'settings', 'm_rename_cfgpatches', 'bool',
             help='allow cfgPatches renaming'),
    BuildKey('automake_pbos', 'settings', 'm_automake_pbos', 'bool',
             help='build the stale pbos a wrp needs'),
    BuildKey('ignore_bis_p3ds', 'settings', 'flg_ignore_bis_p3ds', 'bool',
             help="do not check Bohemia's own models"),
    BuildKey('strip_binlog', 'settings', 'm_strip_binlog', 'bool', help='shorten the binarize log'),
    BuildKey('source_folder_is_error', 'settings', 'm_force_src_folder_errorset', 'bool',
             help='a "source" folder in the addon stops the build'),
    BuildKey('skeleton', 'settings', 'str_skeleton_cfg', 'str', help='default skeleton'),
    BuildKey('app_id', 'settings', 'm_appID', 'str', help='binarize -appID (deprecated)'),
    BuildKey('exclude_file', 'extras', 'exclude_file', 'path', help='exclude list, one wildcard per line'),
    BuildKey('stage', 'extras', 'stage_binarize', 'bool',
             help='binarize reads hard links, the source is never written'),
    BuildKey('strict', 'extras', 'tolerate_unreadable', 'bool', invert=True,
             help='stop on a model or terrain that cannot be read'),
    BuildKey('required_addons', 'extras', 'skip_required_addons', 'bool', invert=True,
             help='build other addons whose unbinarised models a wrp places'),
    BuildKey('properties', 'extras', 'pbo_properties', 'table', help='extra pbo header properties'),
)

_BUILD_BY_NAME = {key.name: key for key in BUILD_KEYS}

#: (name, bit, what it reports): the checks of the tools.  The bits are those of
#: ``bisbox.depbo.bisdll.WarnFlags``.
WARNINGS: Tuple[Tuple[str, int, str], ...] = (
    ('macro_trailing_semicolon', 0x00000001, 'a macro ends in ; that belongs in each caller'),
    ('define_not_upper_case', 0x00000004, 'a #define is not FULL_UPPER_CASE; an unused macro argument'),
    ('unnecessary_hash_hash', 0x00000010, 'a leading or trailing ## that joins nothing'),
    ('notice', 0x00000020, 'general notices of the config reader'),
    ('unquoted_spaces', 0x00000040, 'a string with unquoted spaces or a missing semicolon'),
    ('quadtree_uncompressed', 0x00000100, 'wrp: a quadtree is uncompressed'),
    ('bisign_obsolete', 0x00000200, 'a key or signature of an obsolete type'),
    ('odol_residual', 0x00000400, 'p3d: residue bytes after the model'),
    ('odol_duplicated_lod', 0x00000800, 'p3d: duplicated physical lods'),
    ('lod_properties', 0x00001000, 'p3d: odd lod properties or named selections'),
    ('unknown_map_icon', 0x00002000, 'p3d: unknown map icon type'),
    ('bad_sha', 0x00008000, 'pbo: the checksum does not match'),
    ('cutscenes', 0x00010000, 'a terrain with cutscenes: a mission beside the wrp, or cutscenes[]'),
    ('bad_mapinfo_size', 0x00020000, 'wrp: the map info size is wrong'),
    ('prefix_deprecated', 0x00040000, 'a $PBOPREFIX$ file without an extension'),
    ('binarize_errors', 0x00080000, 'the binarize log has the word "error" in it'),
    ('binarize_warnings', 0x00100000, 'the binarize log has the word "warning" in it'),
    ('dewss_warnings', 0x00200000, 'sound: the stated size does not match the file'),
    ('source_folder', 0x00400000, 'a "source" folder inside the addon'),
    ('spurious_bone', 0x02000000, 'a skeleton class lacks a bone of the rtm'),
    ('upper_case_reserved', 0x04000000, 'a FULL_UPPER_CASE name that is not a #define'),
    ('town_names', 0x08000000, 'a world with fewer than five named locations'),
    ('damage_rvmats', 0x10000000, 'problems in a damage class of materials'),
    ('prefix_override', 0x20000000, 'a prefix file that states a different prefix'),
)

WARNING_STATES = ('off', 'warn', 'error')

#: the built-in masks: what is reported, and what also stops
WARNING_DEFAULTS = 0x23F3FF65
ERROR_DEFAULTS = 0x100BE560

_WARNING_BIT = {name: bit for name, bit, _help in WARNINGS}

#: table name -> its known keys
_TABLES: Dict[str, Iterable[str]] = {'build': _BUILD_BY_NAME, 'warnings': _WARNING_BIT}


@dataclass
class Config:
    """The merged config files.

    ``build``    the ``[build]`` table: key -> value, paths already absolute
    ``warnings`` the ``[warnings]`` table: name -> ``'off'``, ``'warn'`` or ``'error'``
    ``sources``  ``'build.<key>'`` or ``'warnings.<name>'`` -> the file that set it
    ``files``    the files that were read, in the order they were applied
    """

    build: Dict[str, Any] = field(default_factory=dict)
    warnings: Dict[str, str] = field(default_factory=dict)
    sources: Dict[str, str] = field(default_factory=dict)
    files: List[str] = field(default_factory=list)

    def source(self, table: str, key: str) -> str:
        return self.sources.get('%s.%s' % (table, key), DEFAULT)


# --------------------------------------------------------------------------- locations

def user_config_path(environ: Optional[Dict[str, str]] = None) -> str:
    """``$XDG_CONFIG_HOME/bisbox/config.toml``, else ``~/.config/bisbox/config.toml``."""
    env = os.environ if environ is None else environ
    base = env.get('XDG_CONFIG_HOME', '')
    if not base or not os.path.isabs(base):         # the XDG spec: a relative value is ignored
        home = env.get('HOME') or env.get('USERPROFILE') or os.path.expanduser('~')
        base = os.path.join(home, '.config')
    return os.path.join(base, USER_FILE)


def find_project_config(start: str) -> str:
    """The ``bisbox.toml`` in ``start`` or the nearest folder above it; ``''`` when none."""
    folder = os.path.abspath(start or '.')
    if os.path.isfile(folder):
        folder = os.path.dirname(folder)
    while True:
        candidate = os.path.join(folder, PROJECT_FILE)
        if os.path.isfile(candidate):
            return candidate
        parent = os.path.dirname(folder)
        if parent == folder:
            return ''
        folder = parent


# --------------------------------------------------------------------------- reading

def _check_build_value(key: BuildKey, value: Any, path: str) -> Any:
    def bad(wanted: str) -> ConfigError:
        return ConfigError('[build] %s must be %s' % (key.name, wanted), path)

    if key.kind == 'bool':
        if not isinstance(value, bool):
            raise bad('true or false')
        return value
    if key.kind in ('str', 'path'):
        if not isinstance(value, str):
            raise bad('a string')
        if key.kind == 'path' and value:
            # relative to its file; either slash may be written
            value = os.path.normpath(os.path.join(os.path.dirname(os.path.abspath(path)), value))
        return value
    if key.kind == 'engine':
        if not isinstance(value, str) or value.lower() not in ENGINES:
            raise bad('one of ' + ', '.join(ENGINES))
        return value.lower()
    if key.kind == 'list':
        if isinstance(value, str):
            value = [item for item in value.split(',')]
        if not isinstance(value, list) or not all(isinstance(item, str) for item in value):
            raise bad('a list of strings')
        return [item.strip() for item in value if item.strip()]
    if key.kind == 'table':
        if not isinstance(value, dict) or not all(isinstance(v, str) for v in value.values()):
            raise bad('a table of name = "value" pairs')
        return dict(value)
    raise AssertionError(key.kind)


def load_file(path: str) -> Dict[str, Dict[str, Any]]:
    """One config file as ``{table: {key: value}}``, checked: an unknown table, an unknown
    key or a value of the wrong type raises :class:`ConfigError`."""
    try:
        with open(path, 'rb') as handle:
            data = tomllib.load(handle)
    except OSError as error:
        raise ConfigError(error.strerror or str(error), path) from None
    except tomllib.TOMLDecodeError as error:
        raise ConfigError(str(error), path) from None
    tables: Dict[str, Dict[str, Any]] = {}
    for table, content in data.items():
        if table not in _TABLES:
            raise ConfigError('unknown table [%s] (known: %s)' % (table, ', '.join(sorted(_TABLES))),
                              path)
        if not isinstance(content, dict):
            raise ConfigError('%s must be a table' % table, path)
        tables[table] = {}
        for name, value in content.items():
            if table == 'build':
                if name not in _BUILD_BY_NAME:
                    raise ConfigError('unknown key %s in [build]' % name, path)
                value = _check_build_value(_BUILD_BY_NAME[name], value, path)
            elif table == 'warnings':
                if name not in _WARNING_BIT:
                    raise ConfigError('unknown warning %s (bisbox config show lists them)' % name, path)
                if value not in WARNING_STATES:
                    raise ConfigError('[warnings] %s must be "off", "warn" or "error"' % name, path)
            tables[table][name] = value
    return tables


def load(start: Optional[str] = None, explicit: Optional[str] = None, use_files: bool = True,
         environ: Optional[Dict[str, str]] = None) -> Config:
    """Read and merge the config files.

    ``start``      where the search for ``bisbox.toml`` begins (a folder or a file in it);
                   ``None``: no project file
    ``explicit``   read this one file in place of the user and project files
    ``use_files``  ``False``: read nothing, the result is empty
    """
    config = Config()
    if not use_files:
        return config
    if explicit:
        paths = [explicit]
    else:
        paths = []
        user = user_config_path(environ)
        if os.path.isfile(user):
            paths.append(user)
        project = find_project_config(start) if start is not None else ''
        if project and os.path.abspath(project) not in [os.path.abspath(p) for p in paths]:
            paths.append(project)
    for path in paths:
        tables = load_file(path)
        config.files.append(path)
        for name, value in tables.get('build', {}).items():
            if _BUILD_BY_NAME[name].kind == 'table':
                value = {**config.build.get(name, {}), **value}
            config.build[name] = value
            config.sources['build.' + name] = path
        for name, state in tables.get('warnings', {}).items():
            config.warnings[name] = state
            config.sources['warnings.' + name] = path
    return config


# --------------------------------------------------------------------------- warnings

def warning_masks(states: Optional[Dict[str, str]] = None) -> Tuple[int, int]:
    """(warning bits, error bits) of the built-in defaults with ``states`` (name ->
    ``'off'``, ``'warn'`` or ``'error'``) applied.  A check is reported when its bit is in
    either mask and stops the tool when it is in the error mask."""
    warnings, errors = WARNING_DEFAULTS, ERROR_DEFAULTS
    for name, state in (states or {}).items():
        if name not in _WARNING_BIT:
            raise ConfigError('unknown warning %s' % name)
        if state not in WARNING_STATES:
            raise ConfigError('warning %s must be "off", "warn" or "error"' % name)
        bit = _WARNING_BIT[name]
        if state == 'error':
            errors |= bit
        else:
            errors &= ~bit
            warnings = warnings | bit if state == 'warn' else warnings & ~bit
    return warnings, errors


def warning_states(warnings: int = WARNING_DEFAULTS, errors: int = ERROR_DEFAULTS) -> Dict[str, str]:
    """The state of every named check under these masks."""
    return {name: 'error' if errors & bit else 'warn' if warnings & bit else 'off'
            for name, bit, _help in WARNINGS}


def parse_warning_names(text: str, state: str) -> Dict[str, str]:
    """``'a,b'`` -> ``{'a': state, 'b': state}``; an unknown name raises :class:`ConfigError`."""
    names = [name.strip().lower().replace('-', '_') for name in text.split(',') if name.strip()]
    if not names:
        raise ConfigError('a comma separated list of warning names is wanted')
    for name in names:
        if name not in _WARNING_BIT:
            raise ConfigError('unknown warning %s (bisbox config show lists them)' % name)
    return {name: state for name in names}


#: the masks every tool of this process works with; None: not decided yet
_active_masks: Optional[Tuple[int, int]] = None


def set_active_warnings(states: Optional[Dict[str, str]]) -> None:
    """Make ``states`` on top of the defaults what the tools report and stop on from
    here on.  ``None`` forgets it: the next use reads the user config file again."""
    global _active_masks
    _active_masks = None if states is None else warning_masks(states)


def set_active_masks(warnings: int, errors: int) -> None:
    global _active_masks
    _active_masks = (warnings, errors)


def active_warning_masks() -> Tuple[int, int]:
    """(warning bits, error bits) in force.  A tool sets them from its config files and
    command line (:func:`activate_from_command_line`); when bisbox is imported, with nothing set,
    they come from the ``[warnings]`` table of the user config file."""
    global _active_masks
    if _active_masks is None:
        _active_masks = warning_masks(load().warnings)
    return _active_masks


# --------------------------------------------------------------------------- command lines

_STATE_OF_OPTION = {'warn': 'warn', 'error': 'error', 'ignore': 'off'}

OPTIONS_USAGE = (
    '--warn=NAMES        report these checks and carry on (comma separated names;\n'
    '                    "bisbox config show" lists them)\n'
    '--error=NAMES       report these checks and stop\n'
    '--ignore=NAMES      do not report these checks\n'
    '--config=FILE       read this config file in place of the user file and bisbox.toml\n'
    '--no-config         read no config file: built-in defaults and this command line only\n'
)


def split_options(argv: Iterable[str]) -> Tuple[List[str], str, bool, Dict[str, str]]:
    """Take the options of :data:`OPTIONS_USAGE` out of a command line: (what is left,
    the ``--config`` file, whether config files are read, name -> state).  Anything else,
    the tools' own ``+``/``-`` options included, is left as it is."""
    rest: List[str] = []
    explicit, use_files, states = '', True, {}
    for arg in argv:
        name, has_value, value = arg[2:].partition('=') if arg.startswith('--') else ('', '', '')
        name = name.lower()
        if name == 'config':
            if not value:
                raise ConfigError('--config=FILE needs a file name')
            explicit, use_files = value, True
        elif name == 'no-config' and not has_value:
            explicit, use_files = '', False
        elif name in _STATE_OF_OPTION:
            states.update(parse_warning_names(value, _STATE_OF_OPTION[name]))
        else:
            rest.append(arg)
    return rest, explicit, use_files, states


def activate_from_command_line(argv: Iterable[str]) -> List[str]:
    """For a command line tool: read the config files its command line asks for, put their
    ``[warnings]`` and the command line's ``--warn``/``--error``/``--ignore`` in force, and
    return the command line without bisbox's own options.  The project file is looked for
    from the first file or folder named."""
    rest, explicit, use_files, states = split_options(argv)
    start = next((arg for arg in rest if arg and arg[0] not in '+-'), None)
    config = load(start=start, explicit=explicit or None, use_files=use_files)
    set_active_warnings({**config.warnings, **states})
    return rest


# --------------------------------------------------------------------------- writing

def _toml_string(text: str) -> str:
    out = ['"']
    for char in text:
        if char in '"\\':
            out.append('\\' + char)
        elif char == '\n':
            out.append('\\n')
        elif char == '\t':
            out.append('\\t')
        elif ord(char) < 0x20 or ord(char) == 0x7F:
            out.append('\\u%04X' % ord(char))
        else:
            out.append(char)
    out.append('"')
    return ''.join(out)


def _toml_key(name: str) -> str:
    plain = name and all(c.isascii() and (c.isalnum() or c in '-_') for c in name)
    return name if plain else _toml_string(name)


def _toml_value(value: Any) -> str:
    if isinstance(value, bool):
        return 'true' if value else 'false'
    if isinstance(value, int):
        return str(value)
    if isinstance(value, str):
        return _toml_string(value)
    if isinstance(value, (list, tuple)):
        return '[' + ', '.join(_toml_value(item) for item in value) + ']'
    if isinstance(value, dict):
        return '{ ' + ', '.join('%s = %s' % (_toml_key(k), _toml_value(v))
                                for k, v in value.items()) + ' }' if value else '{}'
    raise TypeError('cannot write %r to a config file' % (value,))


def format_toml(tables: Dict[str, Dict[str, Any]],
                comments: Optional[Dict[str, str]] = None) -> str:
    """``{table: {key: value}}`` as TOML text.  ``comments`` maps ``'table.key'`` to a note
    written after that line."""
    lines: List[str] = []
    for table, content in tables.items():
        if lines:
            lines.append('')
        lines.append('[%s]' % table)
        rows = [('%s = %s' % (_toml_key(key), _toml_value(value)), '%s.%s' % (table, key))
                for key, value in content.items()]
        width = max((len(row) for row, _ in rows), default=0)
        for row, name in rows:
            note = (comments or {}).get(name)
            lines.append('%-*s  # %s' % (width, row, note) if note else row)
    return '\n'.join(lines) + '\n'
