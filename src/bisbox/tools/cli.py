"""The ``bisbox`` command: build shortcuts and configuration.

    bisbox config path [FOLDER]
    bisbox config show [--config=FILE] [--no-config] [FOLDER]

``FOLDER`` is where the search for ``bisbox.toml`` starts (default: the current folder).
"""

from __future__ import annotations

import os
import sys
from typing import IO, Optional, Sequence

from .. import config as bbconfig

USAGE = (
    'bisbox config path [FOLDER]\n'
    '    the config files bisbox would read for FOLDER (default: the current folder)\n'
    'bisbox config show [--config=FILE] [--no-config] [FOLDER]\n'
    '    the settings a build of FOLDER starts from and where each one comes from,\n'
    '    and what every check does: off, warn or error\n'
)


class _Usage(Exception):
    pass


def _options(args: Sequence[str], known: Sequence[str]):
    options, rest = {}, []
    for arg in args:
        if arg.startswith('--'):
            name, _, value = arg[2:].partition('=')
            if name not in known:
                raise _Usage('unknown option --%s' % name)
            options[name] = value
        else:
            rest.append(arg)
    return options, rest


def _config_path(args: Sequence[str], out: IO[str]) -> int:
    _options_, rest = _options(args, ())
    if len(rest) > 1:
        raise _Usage('one folder at most')
    start = rest[0] if rest else os.getcwd()
    user = bbconfig.user_config_path()
    project = bbconfig.find_project_config(start)
    out.write('user     %s%s\n' % (user, '' if os.path.isfile(user) else '  (not there)'))
    out.write('project  %s\n' % (project or '(no %s in %s or above)'
                                 % (bbconfig.PROJECT_FILE, os.path.abspath(start))))
    return 0


def _config_show(args: Sequence[str], out: IO[str]) -> int:
    from .pboproject import Extras, Settings, apply_config, build_values
    options, rest = _options(args, ('config', 'no-config'))
    if len(rest) > 1:
        raise _Usage('one folder at most')
    if 'config' in options and not options['config']:
        raise _Usage('--config=FILE needs a file name')
    start = rest[0] if rest else os.getcwd()
    config = bbconfig.load(start=start, explicit=options.get('config') or None,
                           use_files='no-config' not in options)
    settings, extras = Settings(), Extras()
    apply_config(config, settings, extras)
    for path in config.files:
        out.write('# read %s\n' % path)
    if not config.files:
        out.write('# no config file read: these are the built-in defaults\n')
    comments = {'build.' + key.name: config.source('build', key.name) for key in bbconfig.BUILD_KEYS}
    for name, _bit, text in bbconfig.WARNINGS:
        source = config.source('warnings', name)
        comments['warnings.' + name] = text if source == bbconfig.DEFAULT else '%s  (%s)' % (text, source)
    states = bbconfig.warning_states(*bbconfig.warning_masks(config.warnings))
    out.write(bbconfig.format_toml({'build': build_values(settings, extras), 'warnings': states},
                                   comments))
    return 0


_CONFIG_COMMANDS = {'path': _config_path, 'show': _config_show}


def main(argv: Optional[Sequence[str]] = None, out: Optional[IO[str]] = None) -> int:
    args = list(sys.argv[1:] if argv is None else argv)
    out = out or sys.stdout
    try:
        if len(args) < 2 or args[0] != 'config' or args[1] not in _CONFIG_COMMANDS:
            raise _Usage('')
        return _CONFIG_COMMANDS[args[1]](args[2:], out)
    except _Usage as error:
        if str(error):
            out.write('%s\n' % error)
        out.write(USAGE)
        return 1
    except bbconfig.ConfigError as error:
        out.write('%s\n' % error)
        return 1


if __name__ == '__main__':
    sys.exit(main())
