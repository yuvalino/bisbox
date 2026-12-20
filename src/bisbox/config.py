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
"""

from __future__ import annotations

import os
import tomllib
from dataclasses import dataclass, field
from typing import Any, Dict, Iterable, List, Optional, Tuple

__all__ = [
    'ConfigError', 'Config', 'BuildKey', 'BUILD_KEYS', 'ENGINES', 'PROJECT_FILE', 'DEFAULT',
    'COMMAND_LINE', 'user_config_path', 'find_project_config', 'load_file', 'load', 'format_toml',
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

#: table name -> its known keys (None: any key, checked by whoever owns the table)
_TABLES: Dict[str, Optional[Iterable[str]]] = {'build': _BUILD_BY_NAME}


@dataclass
class Config:
    """The merged config files.

    ``build``    the ``[build]`` table: key -> value, paths already absolute
    ``sources``  ``'build.<key>'`` -> the file that set it
    ``files``    the files that were read, in the order they were applied
    """

    build: Dict[str, Any] = field(default_factory=dict)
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
    return config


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
