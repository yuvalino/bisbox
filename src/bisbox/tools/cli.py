"""The ``bisbox`` command: build shortcuts and configuration.

    bisbox [-C PATH] build [pboproject options] [FOLDER]
    bisbox [-C PATH] config path [FOLDER]
    bisbox [-C PATH] config show [--config=FILE] [--no-config] [FOLDER]

``-C PATH`` runs the command as if bisbox was started in ``PATH``, as git's ``-C`` does.
(It goes before the command: after ``build``, ``-C`` is pboproject's own option.)

``FOLDER`` is the addon folder, where the search for ``bisbox.toml`` starts (default: the
current folder).
"""

from __future__ import annotations

import os
import sys
from typing import IO, Optional, Sequence

from .. import config as bbconfig

USAGE = (
    'bisbox [-C PATH] COMMAND ...\n'
    '    -C PATH: run as if started in PATH (may be given more than once, each relative\n'
    '    to the one before)\n'
    'bisbox build [pboproject options] [FOLDER]\n'
    '    build the addon in FOLDER (default: the current folder) with pboproject, never\n'
    '    pausing.  A folder that is not on the project drive is found there through its\n'
    '    prefix file\n'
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


_PREFIX_FILES = ('pboPrefix.txt', '$PBOPREFIX$', '$PBOPREFIX$.txt')


def _prefix_of(folder: str) -> str:
    """The prefix an addon folder states in its prefix file; ``''`` when it has none."""
    for name in _PREFIX_FILES:
        try:
            with open(os.path.join(folder, name), 'r', encoding='latin-1') as handle:
                lines = [line.strip() for line in handle.read().splitlines() if line.strip()]
        except OSError:
            continue
        for line in lines:
            key, sep, value = line.partition('=')
            if not sep:
                return line.strip('\\/')
            if key.strip().lower() == 'prefix':
                return value.strip().strip('\\/')
    return ''


def source_on_project_drive(folder: str, project_drive: str) -> str:
    """The path pboproject must be given for the addon in ``folder``.

    The build works from the project drive.  A folder already on it is returned as it is.
    One reached by another path (the project drive is often a ``subst`` of a real folder)
    is looked up as ``<project drive>\\<prefix>``, the prefix coming from its prefix file;
    that must be the same folder on disk."""
    folder = os.path.abspath(folder)
    drive = os.path.abspath(project_drive)
    try:
        inside = (os.path.commonpath([os.path.normcase(folder), os.path.normcase(drive)])
                  == os.path.commonpath([os.path.normcase(drive)]))
    except ValueError:                                  # different drives
        inside = False
    if inside:
        return folder
    prefix = _prefix_of(folder)
    if not prefix:
        raise _Usage('%s is not on the project drive (%s) and has no prefix file to find it there by'
                     % (folder, project_drive))
    candidate = os.path.join(drive, prefix)
    try:
        same = os.path.samefile(candidate, folder)
    except OSError:
        same = False
    if not same:
        raise _Usage('%s is not on the project drive: %s (from its prefix) is not this folder'
                     % (folder, candidate))
    return candidate


def _build(args: Sequence[str], out: IO[str]) -> int:
    from . import pboproject
    options = [arg for arg in args if arg[:1] in ('+', '-')]
    folders = [arg for arg in args if arg[:1] not in ('+', '-')]
    if len(folders) > 1:
        raise _Usage('one folder at most')
    folder = folders[0] if folders else os.getcwd()
    if not os.path.isdir(folder):
        raise _Usage('no such folder: %s' % folder)
    # the project drive may be set in the config files this build will read
    _source, config_file, no_config = pboproject._config_arguments(options)
    config = bbconfig.load(start=folder, explicit=config_file or None, use_files=not no_config)
    settings, extras = pboproject.Settings(), pboproject.Extras()
    pboproject.apply_config(config, settings, extras)
    source = source_on_project_drive(folder, settings.prj_Pdrive)
    return pboproject.main(['-P', *options, source], out=out)


_CONFIG_COMMANDS = {'path': _config_path, 'show': _config_show}


def main(argv: Optional[Sequence[str]] = None, out: Optional[IO[str]] = None) -> int:
    args = list(sys.argv[1:] if argv is None else argv)
    out = out or sys.stdout
    try:
        while args[:1] == ['-C']:
            if len(args) < 2:
                raise _Usage('-C needs a folder')
            try:
                os.chdir(args[1])
            except OSError as error:
                raise _Usage('-C %s: %s' % (args[1], error.strerror or error)) from None
            args = args[2:]
        if args[:1] == ['build']:
            return _build(args[1:], out)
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
