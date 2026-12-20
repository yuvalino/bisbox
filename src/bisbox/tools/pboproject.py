"""pboProject: turn a source addon folder into a checked, binarised, packed and
signed PBO.

The build pipeline, as a command line and as an API.  The stages, in the order
they run:

    locate_tools            find binarize / dsSignFile / Pal2PacE / dsCreateKey
    check_project_drive     the source must live on an existing project drive
    run_jobs                the job driver
      prepare_keys          copy the .bikey to <mod>\\keys
      check_mod_cpp         lint <mod>\\mod.cpp
      build_job_list        one job per addon / mission / campaign folder
      build_job             per job:
        delete_stale_outputs
        delete_temp_configs
        scan_model_cfgs
        scan_source (+ scan_source_file)
        remove_stale_temp
        copy_job_to_temp (+ process_source_file)
        locate_cfgworlds_config, make_land_class_config
        rename (hide) pre-binarised files, run_binarize
        restore_renamed_files
        make_pbo
        sign_pbo

Everything that parses a Bohemia file format is delegated to the engines
handed out by :class:`bisbox.depbo.bisdll.BisDLL`.  An engine method that is
not implemented yet does not stop the build: the check is skipped, a message
"engine X not implemented yet: skipped check Y" is printed and the skip is
recorded in :attr:`BuildResult.skipped`.

Extra options
-------------
:class:`Extras` holds the build options that are not part of :class:`Settings` (command
line: the ``--long`` switches, see :data:`EXTRA_USAGE`):

``exclude_file``         an Addon Builder style exclude list (one wildcard per line, tested
                         against the path below the addon folder and against the bare name);
                         what it names is never scanned, copied, binarised or packed.
``stage_binarize``       binarize reads a stage folder of hard links to its inputs instead of
                         the source folder, so nothing in the source is renamed to *.ignore
                         and no config.bin is written beside config.cpp.
``tolerate_unreadable``  (default on) an already binarised model, or a terrain, in a format
                         version an engine cannot read does not stop the build.
``pbo_properties``       extra ``name=value`` header properties (``product=dayz ugc``).
``skip_required_addons`` a terrain may place unbinarised models of other addons; binarize
                         reads them from the project drive.

:meth:`PboProject.plan` is a dry run: it scans and classifies like a build and reports what
would happen without creating, changing or deleting anything.
"""

from __future__ import annotations

import dataclasses
import fnmatch
import os
import re
import shutil
import struct
import subprocess
import sys
import time
from dataclasses import dataclass, field
from typing import Any, Callable, Dict, IO, Iterable, List, Optional, Sequence, Tuple

from .. import config as bbconfig

__all__ = [
    'ENGINE_ARROWHEAD', 'ENGINE_ARMA3', 'ENGINE_DAYZ',
    'SETTINGS_SPEC', 'Settings', 'Extras', 'apply_config', 'build_values', 'PathExcludes', 'Job', 'BuildResult', 'JobPlan',
    'BuildPlan', 'PboProject', 'run_command', 'parse_command_line', 'read_command_line',
    'CommandLine', 'USAGE',
    'EXTRA_USAGE', 'format_plan', 'main',
]

# ---------------------------------------------------------------------------
# constants
# ---------------------------------------------------------------------------

ENGINE_ARROWHEAD = 0
ENGINE_ARMA3 = 1
ENGINE_DAYZ = 2
ENGINE_NAMES = {ENGINE_ARROWHEAD: 'arrowhead', ENGINE_ARMA3: 'Arma3', ENGINE_DAYZ: 'DayzSA'}

#: BisTools.bt_get_exe_path game selector, OR-ed with the tool index.
TOOL_GAME_FLAG = {ENGINE_ARROWHEAD: 0, ENGINE_ARMA3: 0x4000, ENGINE_DAYZ: 0x8000}
TOOL_BINARIZE, TOOL_DSSIGNFILE, TOOL_PAL2PACE, TOOL_DSCREATEKEY, TOOL_BINARIZE_X64 = range(5)

# job types
JOB_ADDON, JOB_MISSION, JOB_CAMPAIGN, JOB_WRP = 1, 2, 3, 4
_OUTPUT_SUBFOLDER = {JOB_MISSION: 'missions', JOB_CAMPAIGN: 'campaigns'}

# warn_and_error_class bits the pipeline itself tests (the rest are used inside the engines)
WARN_CUTSCENES_EXIST = 0x10000
WARN_BINARISE_ERRORS = 0x80000
WARN_BINARISE_WARNINGS = 0x100000
WARN_SOURCE_FOLDER = 0x400000
DEFAULT_WARNING_MASK = 0x23F3FF65     # warn_and_error_class.set_hard_defaults
DEFAULT_ERROR_MASK = 0x100BE560

# DePbo.pbo_Make option bits the pipeline passes
PBO_NO_BINARISE_CPP_OR_SQM = 0x1
PBO_DAYZ = 0x8
PBO_COMPRESS = 0x20
PBO_NOISY = 0x40
PBO_NOT_DAYZ = 0x400
PBO_NO_PREFIX = 0x80000
PBO_WARNINGS_ARE_ERRORS = 0x4000000
PBO_OBFUSCATE = 0x8000000

# Rapify.rap_CreateMeta option bits the pipeline passes
RAP_STANDARD_LINT = 0x1011            # rap_get_standard_options(0, 0)
RAP_STANDARD_OUTPUT = 0x11            # rap_get_standard_options(0, 1)
RAP_RENAME_CFGPATCHES = 0x200

# DeWrp.wrp_GetFilenames: restart | stop before land classes | skip rvmats
WRP_OBJECT_P3DS = 0xD

# DeP3d.p3d_Open results the scanner treats specially
P3D_UNDECODABLE_MATERIALS, P3D_ENCRYPTED, P3D_UNKNOWN_ODOL = 42, 43, 100
#: not an engine code: PboProject.p3d_open's answer for a binarised model the engine could
#: not read and Extras.tolerate_unreadable let through
P3D_TOLERATED = -100

#: the stage folder of Extras.stage_binarize, below the temp folder
STAGE_FOLDER = 'bisbox_stage'
#: signatures of a terrain binarize still has to process
_UNBINARISED_WRP_SIGNATURES = (b'8WVR', b'4WVR', b'1WZD')

DEFAULT_EXCLUDE_FROM_PBO = ('*.h,*.hpp,*.png,*.cpp,*.txt,thumbs.db,*.dep,*.bak,*.log,*.pew,'
                            'source,*.tga,*.bat,*.psd,*.cmd,*.mcr,*.fbx,*.max')

# FileStringW.fs_FileIs classes used by the pipeline
(F_OTHER, F_CONFIG_CPP, F_MISSION_SQM, F_DESCRIPTION_EXT, F_RVMAT, F_FSM, F_BISURF, F_CFG,
 F_WSS, F_RTM, F_BIKB, F_P3D, F_WRP, F_IMAGE, F_WAV, F_BIN, F_TEXHEADERS) = (
    0, 1, 3, 4, 5, 6, 9, 12, 15, 16, 17, 21, 22, 24, 25, 30, 31)
_NAME_CLASS = {'config.cpp': F_CONFIG_CPP, 'mission.sqm': F_MISSION_SQM,
               'description.ext': F_DESCRIPTION_EXT, 'texheaders.bin': F_TEXHEADERS,
               'texheader.bin': F_TEXHEADERS}
_EXT_CLASS = {'.rvmat': F_RVMAT, '.fsm': F_FSM, '.bisurf': F_BISURF, '.cfg': F_CFG, '.wss': F_WSS,
              '.rtm': F_RTM, '.bikb': F_BIKB, '.p3d': F_P3D, '.wrp': F_WRP, '.tga': F_IMAGE,
              '.png': F_IMAGE, '.wav': F_WAV, '.bin': F_BIN}
_PROPERTIES_FILES = ('$pboprefix$', '$pboprefix$.txt', 'pboprefix.txt')


def file_is(path: str) -> int:
    """The ``FileStringW.fs_FileIs`` class of a file (exact names first)."""
    name = os.path.basename(path).lower()
    if name in _NAME_CLASS:
        return _NAME_CLASS[name]
    return _EXT_CLASS.get(os.path.splitext(name)[1], F_OTHER)


# ---------------------------------------------------------------------------
# settings
# ---------------------------------------------------------------------------

#: (name, type, default) -- every build setting.  The ``[build]`` table of the config
#: files sets these (see :mod:`bisbox.config`).
SETTINGS_SPEC: Tuple[Tuple[str, type, Any], ...] = (
    ('drive_temp_folder', str, 'temp'),
    ('snd_file_win', str, ''),
    ('snd_file_lose', str, ''),
    ('exclude_from_pbo', str, ''),                      # empty -> DePbo.pbo_exclude_from_pbo_list()
    ('wildcard_exclude_from_compression', str, ''),     # empty -> DePbo.pbo_ignore_compression_csv()
    ('m_editor', str, 'notepad'),
    ('fs_target_mod', str, 'P:\\@YOUR_MOD'),
    ('str_skeleton_cfg', str, 'ofp2_manskeleton'),
    ('m_appID', str, ''),
    ('fs_privatekey', str, 'P:\\YOUR.biprivatekey'),
    ('fs_primary_fs_source_folder', str, 'P:\\YOUR_folder'),
    ('prj_Pdrive', str, 'P:\\'),
    ('fs_island_config', str, ''),
    ('m_pbo_name', str, ''),
    ('flash_window', int, 0),
    ('B_beep', int, 1),
    ('language_id', int, 0),
    ('m_disable_png_conversion', int, 1),
    ('m_shrink_p3d', int, 0),
    ('m_no_prefix', int, 0),
    ('m_convert_to_ogg', int, 0),
    ('m_warnings', int, 1),
    ('m_compress', int, 0),
    ('m_rename_cfgpatches', int, 0),
    ('m_noisy', int, 0),
    ('m_sign', int, 0),
    ('m_clean', int, 0),
    ('B_encrypt_vbs', int, 0),
    ('B_no_binarise_cpp_or_sqm', int, 0),
    ('m_obfuscate', int, 0),
    ('m_engine', int, ENGINE_ARMA3),
    ('m_automake_pbos', int, 1),
    ('flg_ignore_bis_p3ds', int, 1),
    ('m_strip_binlog', int, 1),
    ('m_force_src_folder_errorset', int, 1),
)


@dataclass
class Settings:
    """The build settings; the field names are the keys of the ``[build]`` table."""

    drive_temp_folder: str = 'temp'
    snd_file_win: str = ''
    snd_file_lose: str = ''
    exclude_from_pbo: str = ''
    wildcard_exclude_from_compression: str = ''
    m_editor: str = 'notepad'
    fs_target_mod: str = 'P:\\@YOUR_MOD'
    str_skeleton_cfg: str = 'ofp2_manskeleton'
    m_appID: str = ''
    fs_privatekey: str = 'P:\\YOUR.biprivatekey'
    fs_primary_fs_source_folder: str = 'P:\\YOUR_folder'
    prj_Pdrive: str = 'P:\\'
    fs_island_config: str = ''
    m_pbo_name: str = ''
    flash_window: int = 0
    B_beep: int = 1
    language_id: int = 0
    m_disable_png_conversion: int = 1
    m_shrink_p3d: int = 0
    m_no_prefix: int = 0
    m_convert_to_ogg: int = 0
    m_warnings: int = 1
    m_compress: int = 0
    m_rename_cfgpatches: int = 0
    m_noisy: int = 0
    m_sign: int = 0
    m_clean: int = 0
    B_encrypt_vbs: int = 0
    B_no_binarise_cpp_or_sqm: int = 0
    m_obfuscate: int = 0
    m_engine: int = ENGINE_ARMA3
    m_automake_pbos: int = 1
    flg_ignore_bis_p3ds: int = 1
    m_strip_binlog: int = 1
    m_force_src_folder_errorset: int = 1

    def update(self, values: Optional[Dict[str, Any]]) -> 'Settings':
        """Override settings from a plain dict (unknown names raise ``KeyError``)."""
        types = {n: t for n, t, _ in SETTINGS_SPEC}
        for name, value in (values or {}).items():
            if name not in types:
                raise KeyError('unknown pboProject setting %r' % name)
            setattr(self, name, types[name](value))
        return self

    def copy(self) -> 'Settings':
        return dataclasses.replace(self)


@dataclass
class Extras:
    """Build options beyond :class:`Settings`.

    ``exclude_file``         path of an exclude list, see :class:`PathExcludes`.  Used on top
                             of the ``exclude_from_pbo`` csv.               [--exclude-file=]
    ``stage_binarize``       1: give binarize a stage folder of hard links
                             (``<temp>/bisbox_stage/<addon>``) holding only what it has to
                             process, instead of hiding everything else in the source folder
                             by renaming it to ``*.ignore``.  The source folder is then never
                             written to: config.bin and converted textures go to temp too.
                             0 (default): the renaming.                    [--stage]
    ``tolerate_unreadable``  1 (default): a binarised p3d the p3d engine cannot read is
                             copied unchecked (one summary line per ODOL version) and a
                             terrain whose objects cannot be read still goes to binarize,
                             without the land-class step.  0: both stop the build.
                                                                            [--strict]
    ``pbo_properties``       ``name=value`` strings added to the pbo header through the
                             prefix file of the temp copy, e.g. ``product=dayz ugc`` (what
                             Bohemia's Addon Builder writes).
                                                                            [--property=]

    ``skip_required_addons`` 1: an unbinarised (MLOD) model of *another* addon that a terrain
                             places is left for binarize to read from the project drive.
                             0 (default): such a model must first be
                             binarised in temp, so its addon is queued and built as a pbo of
                             its own ("adding X to list of pbos to pack").
                                                                            [--no-required-addons]

    ``exclude_file``, ``stage_binarize`` and ``pbo_properties`` make every pbo get packed
    from its temp copy, also when nothing needs binarize.
    """

    exclude_file: str = ''
    stage_binarize: int = 0
    tolerate_unreadable: int = 1
    pbo_properties: List[str] = field(default_factory=list)
    skip_required_addons: int = 0

    def copy(self) -> 'Extras':
        return dataclasses.replace(self, pbo_properties=list(self.pbo_properties))

    @property
    def pack_from_temp(self) -> bool:
        return bool(self.exclude_file or self.stage_binarize or self.pbo_properties)


_ENGINE_OF_CONFIG = {'arrowhead': ENGINE_ARROWHEAD, 'arma3': ENGINE_ARMA3, 'dayz': ENGINE_DAYZ}
_CONFIG_OF_ENGINE = {number: name for name, number in _ENGINE_OF_CONFIG.items()}


def apply_config(config: 'bbconfig.Config', settings: Settings, extras: Extras) -> None:
    """Set ``settings`` and ``extras`` from the ``[build]`` table of the merged config files."""
    for key in bbconfig.BUILD_KEYS:
        if key.name not in config.build:
            continue
        value = config.build[key.name]
        if key.kind == 'bool':
            value = int(bool(value) != key.invert)
        elif key.kind == 'engine':
            value = _ENGINE_OF_CONFIG[value]
        elif key.kind == 'list':
            value = ','.join(value)
        elif key.kind == 'table':
            value = ['%s=%s' % pair for pair in value.items()]
        setattr(settings if key.target == 'settings' else extras, key.attr, value)


def build_values(settings: Settings, extras: Extras) -> Dict[str, Any]:
    """The other way round: ``settings`` and ``extras`` as the values of a ``[build]`` table."""
    values: Dict[str, Any] = {}
    for key in bbconfig.BUILD_KEYS:
        value = getattr(settings if key.target == 'settings' else extras, key.attr)
        if key.kind == 'bool':
            value = bool(value) != key.invert
        elif key.kind == 'engine':
            value = _CONFIG_OF_ENGINE.get(value, 'arma3')
        elif key.kind == 'list':
            value = [item.strip() for item in value.split(',') if item.strip()]
        elif key.kind == 'table':
            value = dict(item.split('=', 1) for item in value)
        values[key.name] = value
    return values


class PathExcludes:
    """An Addon Builder / FileBank style exclude list.

    One pattern per line; blank lines and lines starting with ``;`` are skipped.  ``*`` is
    any run of characters (backslashes included), ``?`` any one character; case does not
    matter.  A file is excluded when a pattern matches its path below the addon folder
    (``data/layers/x.png``, written with backslashes) or its bare name; a folder is left out
    whole when a pattern matches ``<folder>/x.x`` (so both ``tools/*.*`` and ``*/tools/*``
    drop a ``tools`` folder).  This is not the ``exclude_from_pbo`` csv syntax, whose tokens
    only ever see a file or folder name.
    """

    def __init__(self, patterns: Iterable[str] = ()) -> None:
        self.patterns: List[str] = []
        self._compiled: List[Any] = []
        for pattern in patterns:
            pattern = pattern.strip().replace('/', '\\')
            if not pattern or pattern.startswith(';'):
                continue
            self.patterns.append(pattern)
            body = ''.join('.*' if c == '*' else '.' if c == '?' else re.escape(c) for c in pattern)
            self._compiled.append(re.compile(body + r'\Z', re.IGNORECASE | re.DOTALL))

    @classmethod
    def from_file(cls, path: str) -> 'PathExcludes':
        with open(path, 'r', encoding='utf-8-sig', errors='replace') as handle:
            return cls(handle.read().splitlines())

    def __bool__(self) -> bool:
        return bool(self.patterns)

    def match(self, rel: str) -> Optional[str]:
        """The first pattern that excludes the file ``rel`` (a path below the addon folder)."""
        rel = rel.replace('/', '\\').lstrip('\\')
        name = rel.rsplit('\\', 1)[-1]
        for pattern, compiled in zip(self.patterns, self._compiled):
            if compiled.match(rel) or compiled.match(name):
                return pattern
        return None

    def match_dir(self, rel: str) -> Optional[str]:
        """The first pattern that excludes the whole folder ``rel``."""
        probe = rel.replace('/', '\\').strip('\\') + '\\x.x'
        for pattern, compiled in zip(self.patterns, self._compiled):
            if compiled.match(probe):
                return pattern
        return None


# ---------------------------------------------------------------------------
# external tools
# ---------------------------------------------------------------------------

def run_command(command: str, log: Optional[str] = None, mode: int = 0,
                cwd: Optional[str] = None) -> int:
    """Run an external command line through the shell and return its exit status.

    Same modes as ``BisFileIO.io_system(mode, logfile, fmt, ...)``: with a log file,
    mode 1 appends stdout to it, mode 2 stderr, mode 3 both.  This is the single
    place external programs are started; pass another callable with the same
    signature as ``PboProject(runner=...)`` to substitute it.
    """
    if log and mode:
        redirect = {1: ' 1>> "%s"', 2: ' 2>> "%s"', 3: ' 1>> "%s" 2>&1'}.get(mode, '')
        command += redirect % log if redirect else ''
    return subprocess.call(command, shell=True, cwd=cwd)


def _quote(path: str) -> str:
    return '"%s"' % path


# ---------------------------------------------------------------------------
# result records
# ---------------------------------------------------------------------------

@dataclass
class Job:
    """One pbo to make."""

    path: str                 # folder relative to the project drive, backslashes, leading '\'
    type: int = JOB_ADDON
    done: bool = False        # built (and signed) ok
    failed: bool = True       # pbo not produced; true until the job succeeds
    deferred: bool = False    # wrp job left for the second pass
    pbo: str = ''             # the pbo that was produced

    @property
    def name(self) -> str:
        return self.path.replace('/', '\\').rstrip('\\').rsplit('\\', 1)[-1]


@dataclass
class BuildResult:
    ok: bool = False
    exit_code: int = 1
    jobs: List[Job] = field(default_factory=list)
    stages: List[str] = field(default_factory=list)          # stage names, in the order run
    commands: List[str] = field(default_factory=list)        # external command lines issued
    skipped: List[str] = field(default_factory=list)         # "engine X not implemented yet: ..."
    messages: List[str] = field(default_factory=list)        # everything printed
    pbos: List[str] = field(default_factory=list)


@dataclass
class JobPlan:
    """What a build would do with one addon folder (see :meth:`PboProject.plan`).  The file
    lists hold paths below the addon folder."""

    path: str                 # job folder below the project drive
    type: int = JOB_ADDON
    source: str = ''
    packed_from: str = ''     # the folder handed to pbo_Make: the temp copy, or the source
    temp: str = ''
    stage: str = ''           # binarize's input folder when staging, else ''
    pbo: str = ''
    prefix: str = ''
    copied: List[str] = field(default_factory=list)       # packed as they are
    rapified: List[str] = field(default_factory=list)     # rvmat, mission.sqm -> binary
    configs: List[str] = field(default_factory=list)      # config.cpp -> config.bin
    binarized: List[str] = field(default_factory=list)    # MLOD p3d, unbinarised wrp / rtm
    ignored: List[str] = field(default_factory=list)      # never packed (model.cfg, prefix file)
    excluded: Dict[str, List[str]] = field(default_factory=dict)   # pattern -> files, "folder\"
    excluded_files: int = 0                                # how many files that is
    unreadable_models: Dict[int, int] = field(default_factory=dict)   # ODOL version -> count
    commands: List[str] = field(default_factory=list)     # external command lines, in order
    notes: List[str] = field(default_factory=list)
    blockers: List[str] = field(default_factory=list)     # what would stop the build


@dataclass
class BuildPlan:
    ok: bool = True           # False when a build would stop before making every pbo
    jobs: List[JobPlan] = field(default_factory=list)
    notes: List[str] = field(default_factory=list)
    blockers: List[str] = field(default_factory=list)


class _Abort(Exception):
    """A stage failed and has already said why."""


# ---------------------------------------------------------------------------
# the pipeline
# ---------------------------------------------------------------------------

class PboProject:
    """The build pipeline.

    ``settings``      a :class:`Settings` (default: the defaults); ``overrides`` is a
                      plain dict applied on top.
    ``dll``           the owning ``BisDLL`` (default: a fresh ``bisbox.depbo.bisdll.BisDLL``).
    ``runner``        the external-command runner, see :func:`run_command`.
    ``project_root``  the project ("P:") drive root.  Default: the drive of the source folder.
                      Any directory may be given, which is what lets the pipeline run off
                      Windows and in tests.
    ``tool_paths``    optional ``{'binarize', 'dssignfile', 'pal2pace', 'dscreatekey',
                      'binarize_x64'}`` paths that bypass ``BisTools.bt_get_exe_path``.
    ``extras``        an :class:`Extras`: the options beyond the settings.
    """

    def __init__(self, settings: Optional[Settings] = None, overrides: Optional[Dict[str, Any]] = None,
                 dll: Any = None, runner: Callable[..., int] = run_command,
                 project_root: Optional[str] = None, tool_paths: Optional[Dict[str, str]] = None,
                 out: Optional[IO[str]] = None, extras: Optional[Extras] = None) -> None:
        self.settings = settings.copy() if settings is not None else Settings()
        self.settings.update(overrides)
        self.extras = extras.copy() if extras is not None else Extras()
        self.dry_run = False                         # True inside plan(): touch nothing
        self.path_excludes: Optional[PathExcludes] = None
        self.exclude_tokens: List[str] = []
        self.future_limit = time.time() + 86400
        if dll is None:
            from bisbox.depbo.bisdll import BisDLL
            dll = BisDLL()
        self.dll = dll
        self.runner = runner
        self.project_root = project_root
        self.tool_paths = dict(tool_paths or {})
        self.out = out
        self.result = BuildResult()
        self.tools: Dict[str, str] = {}
        self.tools_ok = False
        #: a build returns 0 (failure) right after queueing a required pbo for a wrp;
        #: set this to build the queued addon in the same run instead.
        self.requeue_required_pbos = False
        self.warning_mask = DEFAULT_WARNING_MASK
        self.error_mask = DEFAULT_ERROR_MASK
        self._engines: Dict[str, Any] = {}
        self._log: Optional[IO[str]] = None
        self._jobs: List[Job] = []
        self._restore: List[List[Any]] = []          # [name, hidden name, is_renamed]
        self._reset_job_state()
        self._load_warning_flags()

    # -- small helpers ------------------------------------------------------

    def _reset_job_state(self) -> None:
        self.job_path = ''
        self.job_temp = ''
        self.rename_output = False
        self.renamed_pbo = ''
        self.packing_log = self.bin_log = self.land_log = ''
        self.wrp_config_bin = ''
        self.required_p3d = ''
        self.land_class_p3ds: List[str] = []
        self.skeleton = ''                 # per job
        self.newest_cfg_date = 0.0
        self.temp_p3d_older_than_cfg = False
        self.rvmat_changed = False
        self.has_mlod = self.has_unbinarised_wrp = self.has_binarised_wrp = False
        self.has_unbinarised_rtm = self.has_mission_sqm = False
        # state of the options in Extras
        self.staging = False                    # this job's binarize reads the stage folder
        self.config_to_temp = False             # config.bin goes to temp, not beside the cpp
        self.staged: List[str] = []             # drive-less paths binarize must produce in temp
        self._clean_configs: Dict[str, bytes] = {}    # temp config.bin -> the bytes to pack
        self._copied_models: set = set()        # temp copies of already binarised p3ds
        self.land_classes_skipped = False
        self.foreign_models: List[str] = []           # MLODs of other addons a terrain places
        self.unreadable_models: Dict[int, set] = {}   # ODOL version -> paths
        self._unreadable_reported = 0
        self._tolerated_wrps: set = set()
        self.excluded: Dict[str, List[str]] = {}      # exclude-file pattern -> what it removed

    def say(self, text: str, *args: Any, console: bool = True, log: bool = True) -> None:
        """Print to the console and to the current packing log."""
        if args:
            try:
                text = text % args
            except TypeError:
                pass
        self.result.messages.append(text)
        if console:
            stream = self.out or sys.stdout
            stream.write(text if text.endswith('\n') else text + '\n')
        if log and self._log is not None:
            self._log.write(text)

    def _stage(self, name: str) -> None:
        self.result.stages.append(name)

    def _run(self, command: str, log: Optional[str] = None, mode: int = 0) -> int:
        self.result.commands.append(command)
        if self.dry_run:
            return 0
        return self.runner(command, log=log, mode=mode, cwd=self.root)

    def _silently(self, engine: str, call: Callable[[], Any]) -> Any:
        """Run ``call()`` with the engine's own error text discarded: for where the return
        value is all that is wanted and a failure is reported once, in summary."""
        try:
            io = self._engine(engine).GetIO()
            previous = io.io_get_current_callbackerr()
            io.io_SetErrCallBack(lambda text, *args: True)
        except Exception:                           # an engine without a BisFileIO
            return call()
        try:
            return call()
        finally:
            io.io_SetErrCallBack(previous)

    def _skip(self, engine: str, check: str) -> None:
        text = 'engine %s not implemented yet: skipped check %s' % (engine, check)
        if text not in self.result.skipped:
            self.result.skipped.append(text)
            self.say(text + '\n')

    _GETTERS = {'DePbo': 'dll_GetDePbo', 'Rapify': 'dll_GetRap', 'DeP3d': 'dll_GetDeP3d',
                'DeWrp': 'dll_GetDeWrp', 'DeRtm': 'dll_GetDeRtm', 'BisSound': 'dll_GetDeWss',
                'BisTools': 'dll_GetBisTools', 'warn_and_error_class': 'dll_get_warnings_and_errors'}

    def _engine(self, name: str) -> Any:
        if name == 'BisDLL':
            return self.dll
        if name not in self._engines:
            self._engines[name] = getattr(self.dll, self._GETTERS[name])()
        return self._engines[name]

    def _call(self, engine: str, method: str, check: str, default: Any, *args: Any) -> Any:
        """Call ``engine.method(*args)``; an unfinished engine yields ``default``."""
        try:
            return getattr(self._engine(engine), method)(*args)
        except NotImplementedError:
            self._skip('%s::%s' % (engine, method), check)
            return default

    def _load_warning_flags(self) -> None:
        try:
            flags = self._engine('warn_and_error_class')
            both = flags.get_warnings_errors_or_both(3)
            errors = flags.get_warnings_errors_or_both(2)
        except (NotImplementedError, AttributeError):
            return
        self.error_mask = errors
        self.warning_mask = both & ~errors
        if self.settings.m_force_src_folder_errorset:
            # applied once, when the flags are loaded
            self.error_mask |= WARN_SOURCE_FOLDER
            try:
                flags.set_error_flag(WARN_SOURCE_FOLDER)
            except NotImplementedError:
                pass

    def warn_or_error(self, flag: int, text: str, *args: Any) -> bool:
        """Silent when the flag is disabled; prints when it is a warning;
        returns True (abort) when the flag is set to be an error."""
        if not (self.warning_mask | self.error_mask) & flag:
            return False
        self.say(text, *args)
        if not self.error_mask & flag:
            return False
        self.say('warning set to error\n')
        return True

    def _noisy_cb(self) -> Optional[Callable[[str], bool]]:
        if not self.settings.m_noisy:
            return None

        def callback(text: str) -> bool:
            if self._log is not None:
                self._log.write(text)
            return True
        return callback

    # -- paths --------------------------------------------------------------

    @property
    def root(self) -> str:
        return self.project_root or self.settings.prj_Pdrive

    @property
    def temp(self) -> str:
        """<project drive>\\<drive_temp_folder>."""
        return os.path.join(self.root, self.settings.drive_temp_folder)

    def _abs(self, rel: str) -> str:
        """A drive-less path (as stored in jobs, p3ds and wrps) on the project drive."""
        parts = [p for p in rel.replace('/', '\\').split('\\') if p]
        return os.path.join(self.root, *parts) if parts else self.root

    def _rel(self, path: str) -> str:
        """The drive-less, backslashed form of a path under the project root."""
        rel = os.path.relpath(os.path.abspath(path), os.path.abspath(self.root))
        if rel == '.':
            return '\\'
        if rel.startswith('..'):
            raise ValueError('%s is not on the project drive %s' % (path, self.root))
        return '\\' + rel.replace('/', '\\')

    def _temp_of(self, rel: str) -> str:
        return os.path.join(self.temp, *[p for p in rel.replace('/', '\\').split('\\') if p])

    @property
    def stage_root(self) -> str:
        """Extras.stage_binarize: <temp>\\bisbox_stage; binarize's inputs are linked below it
        under their project drive paths."""
        return os.path.join(self.temp, STAGE_FOLDER)

    def _stage_of(self, rel: str) -> str:
        return os.path.join(self.stage_root, *[p for p in rel.replace('/', '\\').split('\\') if p])

    def _job_rel(self, path: str) -> str:
        """``path`` below the current job folder, backslashed ('' for the folder itself)."""
        rel = os.path.relpath(os.path.abspath(path), os.path.abspath(self._abs(self.job_path)))
        return '' if rel == '.' else rel.replace('/', '\\')

    def path_excluded(self, path: str, is_dir: bool = False, record: bool = False) -> Optional[str]:
        """The exclude-file pattern that takes ``path`` (a file or folder of the current job)
        out of the build, or None."""
        if not self.path_excludes:
            return None
        rel = self._job_rel(path)
        if not rel or rel.startswith('..'):
            return None
        pattern = self.path_excludes.match_dir(rel) if is_dir else self.path_excludes.match(rel)
        if pattern and record:
            entry = rel + '\\' if is_dir else rel
            listed = self.excluded.setdefault(pattern, [])
            if entry not in listed:
                listed.append(entry)
        return pattern

    def load_excludes(self) -> bool:
        """The two exclude lists: the csv of name tokens (``exclude_from_pbo``, the
        engine's default when empty) and the optional exclude file of Extras."""
        s = self.settings
        if not s.exclude_from_pbo:
            s.exclude_from_pbo = self._call('DePbo', 'pbo_exclude_from_pbo_list',
                                            'default exclude-from-pbo list',
                                            DEFAULT_EXCLUDE_FROM_PBO) or DEFAULT_EXCLUDE_FROM_PBO
        if not s.wildcard_exclude_from_compression:
            s.wildcard_exclude_from_compression = self._call(
                'DePbo', 'pbo_ignore_compression_csv', 'default exclude-from-compression list', '') or ''
        self.exclude_tokens = [t.strip().lower() for t in s.exclude_from_pbo.split(',') if t.strip()]
        if not self.exclude_tokens:
            self.say('something wrong with the exclude from pbo list\n')
            return False
        self.path_excludes = None
        if self.extras.exclude_file:
            try:
                self.path_excludes = PathExcludes.from_file(self.extras.exclude_file)
            except OSError as error:
                self.say('cannot read the exclude file %s: %s\n', self.extras.exclude_file,
                         error.strerror or error)
                return False
            self.say('exclude file %s: %d pattern(s)\n', self.extras.exclude_file,
                     len(self.path_excludes.patterns))
        return True

    @staticmethod
    def _listdir(folder: str) -> Optional[List[os.DirEntry]]:
        """Flat listing, as ``FileTreeW.ft_OpenDirNew`` gives it: without dot-names and hidden/system
        entries; None on error."""
        try:
            entries = []
            with os.scandir(folder) as it:
                for entry in it:
                    if entry.name.startswith('.'):
                        continue
                    attrs = getattr(entry.stat(follow_symlinks=False), 'st_file_attributes', 0)
                    if attrs & 0x6:        # hidden | system
                        continue
                    entries.append(entry)
            return sorted(entries, key=lambda e: e.name.lower())
        except OSError:
            return None

    @staticmethod
    def _date(path: str) -> float:
        try:
            return os.stat(path).st_mtime
        except OSError:
            return -1

    def _fresh(self, dst: str, src: str) -> bool:
        """The temp copy is current (never when 'clean' is on)."""
        if self.settings.m_clean:
            return False
        date = self._date(dst)
        return date != -1 and date <= self.future_limit and date >= self._date(src)

    # -- source / option handling ------------------------------------------

    def set_source(self, source: str, use_folder_name_as_label: bool = False) -> None:
        """Select the source folder; the project drive follows it and the pbo
        name label only survives for a single-addon folder."""
        source = source.rstrip('\\/') if len(source) > 3 else source
        self.settings.fs_primary_fs_source_folder = source
        if self.project_root is None:
            drive = os.path.splitdrive(source)[0]
            if drive:
                self.settings.prj_Pdrive = drive + '\\'
        if use_folder_name_as_label:
            self.settings.m_pbo_name = os.path.basename(source)
        if not any(os.path.isfile(os.path.join(source, n))
                   for n in ('config.cpp', 'mission.sqm', 'config.bin')):
            self.settings.m_pbo_name = ''

    def sync_option_constraints(self) -> None:
        """Settings forced before a build."""
        s = self.settings
        if s.m_obfuscate:
            s.B_no_binarise_cpp_or_sqm = 1
        if not os.path.isfile(s.fs_privatekey) or not self.tools.get('dssignfile'):
            s.m_sign = 0
        if not self._call('BisDLL', 'is_subscriber', 'subscriber-only options', False):
            s.m_convert_to_ogg = s.m_obfuscate = s.m_compress = s.m_rename_cfgpatches = 0
        if s.m_obfuscate:
            s.m_compress = 1
        s.B_encrypt_vbs = 0

    # -- stage: tools -------------------------------------------------------

    def locate_tools(self) -> bool:
        """Find Bohemia's tools for the selected engine; a missing one refuses
        the build."""
        self._stage('locate_tools')
        self.tools_ok = False
        engine = self.settings.m_engine
        if engine not in TOOL_GAME_FLAG:
            self.say('Tools are not installed for this engine type\n')
            return False
        if engine == ENGINE_ARROWHEAD:
            self.say('locating Personal Tools2.51 for Arma2/Arrowhead...\n')
        else:
            self.say('locating steam tools for %s...\n', ENGINE_NAMES[engine])
        flag = TOOL_GAME_FLAG[engine]
        names = ('binarize', 'dssignfile', 'pal2pace', 'dscreatekey', 'binarize_x64')
        tools: Dict[str, str] = {}
        for index, name in enumerate(names):
            if name in self.tool_paths:
                tools[name] = self.tool_paths[name]
            else:
                tools[name] = self._call('BisTools', 'bt_get_exe_path', 'locating ' + name, '',
                                         flag | index) or ''
        has_x64 = bool(tools['binarize_x64'])
        if has_x64:
            tools['binarize'] = tools['binarize_x64']
        self.tools = tools
        for name, message in (('binarize', 'Steam Bis tools not found\r\n'),
                              ('dssignfile', '\nno DSsignfile tool\n'),
                              ('dscreatekey', '\nno DScreatekey tool\n'),
                              ('pal2pace', '\nno pal2pace/img2paa tool\n')):
            if not tools[name]:
                self.say(message)
                return False
        if engine == ENGINE_DAYZ:
            self.say('Using Dayz binarize.exe\n')
        else:
            self.say('Using %s bit binarize\n', '64' if has_x64 else '32')
        self.say('ready\n')
        self.tools_ok = True
        return True

    # -- stage: drive -------------------------------------------------------

    def check_project_drive(self) -> bool:
        """The project drive must be 'X:\\' and exist (it is the working directory of every
        command the runner starts)."""
        self._stage('check_project_drive')
        if self.project_root is None and len(self.settings.prj_Pdrive) != 3:
            self.say("sourcefolder needs a drive:\\ '%s'\n", '')
            return False
        if not os.path.isdir(self.root):
            self.say("sourcefolder drive:\\ does not exist.'%s'\n", self.root)
            return False
        return True

    # -- entry points -------------------------------------------------------

    def build(self, source: Optional[str] = None) -> int:
        """Run every stage for ``source`` (default: the source folder in the settings).
        Returns the process exit code: 0 when every pbo was made, else 1."""
        self.result = BuildResult()
        if source is not None:
            self.set_source(source, use_folder_name_as_label=not self.settings.m_pbo_name)
        ok = False
        try:
            if not self.tools_ok and not self.locate_tools():
                self.say('Tools are not installed for this engine type\n')
            elif self.check_project_drive():
                self.sync_option_constraints()
                previous = self._enter_project_drive()
                try:
                    ok = self.run_jobs()
                except _Abort:
                    ok = False
                finally:
                    self._call('Rapify', 'Close', 'closing the config', None)
                    self.restore_renamed_files()
                    self._close_log()
                    self._leave_project_drive(previous)
                if not ok:
                    self.say('Packing failed\n')
        finally:
            self.result.ok = ok
            self.result.exit_code = 0 if ok else 1
            self.result.jobs = list(self._jobs)
        return self.result.exit_code

    def _close_log(self) -> None:
        if self._log is not None:
            self._log.close()
            self._log = None

    def _enter_project_drive(self) -> Optional[str]:
        """Make the project drive the working directory for the whole build: the engines
        look up the rooted names p3ds, wrps and configs hold (``\\a3\\data\\x.paa``) on the
        current drive.  Returns the directory to go back to."""
        s = self.settings
        for name in ('fs_primary_fs_source_folder', 'fs_target_mod', 'fs_privatekey'):
            value = getattr(s, name)
            if value and not os.path.isabs(value):
                setattr(s, name, os.path.abspath(value))
        if self.extras.exclude_file:
            self.extras.exclude_file = os.path.abspath(self.extras.exclude_file)
        try:
            previous = os.getcwd()
            os.chdir(self.root)
        except OSError:
            return None
        return previous

    @staticmethod
    def _leave_project_drive(previous: Optional[str]) -> None:
        if previous is not None:
            try:
                os.chdir(previous)
            except OSError:
                pass

    # -- stage: job driver --------------------------------------------------

    def run_jobs(self) -> bool:
        """Build the job list and process it; non-wrp jobs first, then wrps."""
        self._stage('run_jobs')
        s = self.settings
        started = time.time()
        self.future_limit = started + 86400      # file dates beyond this are 'impossible'
        self._jobs = []
        self._reset_job_state()
        try:
            os.makedirs(self.temp, exist_ok=True)
        except OSError:
            return False
        if not self.prepare_keys() or not self.check_mod_cpp():
            return False
        if not self.load_excludes():
            return False
        self.say('creating joblist\n')
        source = s.fs_primary_fs_source_folder
        if not source:
            return True
        try:
            rel = self._rel(source)
        except ValueError as exc:
            self.say('%s\n', exc)
            return False
        label = s.m_pbo_name
        self.rename_output = bool(label) and label != os.path.basename(source.rstrip('\\/'))
        found = self.build_job_list(rel)
        if found == -1:
            self.say('cannot create joblist from %s\n', rel)
            return False
        if not found:
            self.say('no configs or missions found in project folder(s)\n')
            return False
        if self.rename_output and len(self._jobs) > 1:
            self.say('you cannot rename multiple pbos\n')
            return False

        for wrp_pass in (False, True):
            index = 0
            while index < len(self._jobs):           # the list can grow (automake)
                job = self._jobs[index]
                index += 1
                if job.done:
                    continue
                if not wrp_pass:
                    if job.type == JOB_WRP:
                        job.deferred = True
                        continue
                elif job.type != JOB_WRP:
                    continue
                elif any(j.failed and not j.deferred for j in self._jobs):
                    self.say('other job(s) have errors, the wrp pbo will not be packed until '
                             'they are corrected\n')
                    return self._summary(started)
                status = self._process(job)
                if status == 0:
                    return False
                if status == 2:
                    if not self.requeue_required_pbos:
                        return False
                    for queued in [j for j in self._jobs if not j.done and j.type != JOB_WRP]:
                        if self._process(queued) != 1:
                            return False
                    index -= 1                        # retry the wrp
        return self._summary(started)

    def _process(self, job: Job) -> int:
        job.failed = True
        self._reset_job_state_for(job)
        self.set_log_names(job.path)
        self._close_log()
        try:
            if os.path.exists(self.packing_log):
                os.unlink(self.packing_log)
            self._log = open(self.packing_log, 'w', encoding='utf-8', errors='replace')
        except OSError:
            self.say('failed to create packing log for %s\n', job.path)
            return 0
        self.say('Processing %s...\n', job.path)
        try:
            status = self.build_job(job)
        except _Abort:
            status = 0
        if status == 1:
            self.say('success')
        self._close_log()
        return status

    def _reset_job_state_for(self, job: Job) -> None:
        rename, renamed = self.rename_output, self.renamed_pbo
        self._reset_job_state()
        self.rename_output, self.renamed_pbo = rename, renamed
        self.job_path = job.path

    def _summary(self, started: float) -> bool:
        ok = True
        for job in self._jobs:
            if job.failed:
                ok = False
                self.say('%s.pbo not produced due to error(s)', job.name, log=False)
        self.say('Job(s) completed in %s on %s', '%dsecs' % (time.time() - started),
                 time.asctime())
        return ok

    def set_log_names(self, job_path: str) -> None:
        """The three per-job logs live directly in the temp folder."""
        name = job_path.rstrip('\\').rsplit('\\', 1)[-1]
        self.packing_log = os.path.join(self.temp, name + '.packing.log')
        self.bin_log = os.path.join(self.temp, name + '.bin.log')
        self.land_log = os.path.join(self.temp, name + '.land.log')

    # -- stage: keys --------------------------------------------------------

    def prepare_keys(self) -> bool:
        """When signing, the public key is copied to <mod>\\keys."""
        self._stage('prepare_keys')
        s = self.settings
        if not s.m_sign:
            return True
        if not os.path.isfile(s.fs_privatekey):
            self.say("no privatebikey specified, or it doesn't exist\n")
            return False
        bikey = os.path.splitext(s.fs_privatekey)[0] + '.bikey'
        if not os.path.isfile(bikey):
            self.say('there is no %s to copy to the @mod folder\n', bikey)
            return False
        dest = os.path.join(s.fs_target_mod, 'keys', os.path.basename(bikey))
        if not self.copy_if_newer(bikey, dest):
            return False
        if os.path.isfile(dest):
            return True
        self.say('another bug\n')
        return False

    def copy_if_newer(self, src: str, dst: str) -> bool:
        """Copy ``src`` over ``dst`` unless ``dst`` is up to date."""
        if self._fresh(dst, src) or self.dry_run:
            return True
        try:
            os.makedirs(os.path.dirname(dst), exist_ok=True)
            if os.path.exists(dst):
                os.unlink(dst)
            shutil.copy2(src, os.path.join(os.path.dirname(dst), os.path.basename(src)))
        except OSError:
            self.say('cannot copy %s to %s\n', src, os.path.dirname(dst))
            return False
        return True

    # -- stage: mod.cpp -----------------------------------------------------

    def _rap_options(self, output: bool = False, clear_0x10: bool = False) -> int:
        options = self._call('Rapify', 'rap_get_standard_options', 'standard config options',
                             RAP_STANDARD_OUTPUT if output else RAP_STANDARD_LINT, 0, 1 if output else 0)
        if self.settings.m_engine == ENGINE_DAYZ:
            options = (options & ~3) | 2
        if clear_0x10:
            options &= ~0x10
        if self.settings.m_rename_cfgpatches:
            options |= RAP_RENAME_CFGPATCHES
        return options

    @staticmethod
    def _children(entry: Any) -> Iterable[Any]:
        child = entry.rpe_get_entry(None, 4096)
        while child is not None:
            yield child
            child = child.rpe_get_next_entry()

    def check_mod_cpp(self) -> bool:
        """<mod>\\mod.cpp, when present, must parse and its logo pictures must
        be existing .paa/.edds files; an appid entry replaces the appID setting."""
        self._stage('check_mod_cpp')
        s = self.settings
        modcpp = os.path.join(s.fs_target_mod, 'mod.cpp')
        if not os.path.isfile(modcpp):
            return True
        self.say('checking mod.cpp')
        try:
            rap = self._engine('Rapify')
            rc = rap.rap_CreateMeta(modcpp, self._rap_options(clear_0x10=True), None)
            if rc:
                self.say('failed\n')
                return False
            first = rap.rap_get_first()
            if first is None:
                self.say('mod.cpp is empty\n')
                return False
            entries = [(e.rpe_get_name(), e.rpe_get_value()) for e in self._children(first)]
        except NotImplementedError:
            self._skip('Rapify', 'mod.cpp')
            return True
        for name, value in entries:
            if name.lower() in ('logo', 'logosmall', 'logoover', 'picture') and value:
                if os.path.splitext(value)[1].lower() not in ('.paa', '.edds'):
                    self.say('%s= has no .paa extension\n', name)
                    return False
                in_mod = os.path.join(s.fs_target_mod, value)
                if not os.path.isfile(self._abs(value)) and not os.path.isfile(in_mod):
                    self.say('%s does not exist\n', in_mod)
                    return False
        for name, value in entries:
            if name.lower() == 'appid':
                self.say('setting appid to %s', value)
                s.m_appID = str(value)
                break
        self.say('ok')
        return True

    # -- stage: job list ----------------------------------------------------

    def add_job(self, path: str, job_type: int) -> int:
        if len(path) > 1 and path[1] == ':':
            path = path[2:]
        self._jobs.append(Job(path=path, type=job_type))
        return job_type

    def build_job_list(self, rel: str) -> int:
        """A folder with config.cpp/config.bin is an addon (a wrp addon when a
        .wrp sits beside it), with mission.sqm a mission, with description.ext a campaign;
        anything else is searched recursively ('source' folders excepted).  A job folder is
        never descended into.  Returns -1 on error, 0 when nothing was found."""
        folder = self._abs(rel)
        has = lambda name: os.path.isfile(os.path.join(folder, name))
        if has('config.cpp') or has('config.bin'):
            entries = self._listdir(folder)
            if entries is None:
                return -1
            if any(e.is_file() and file_is(e.name) == F_WRP for e in entries):
                return self.add_job(rel, JOB_WRP)
            return self.add_job(rel, JOB_ADDON)
        if has('mission.sqm'):
            return self.add_job(rel, JOB_MISSION)
        if has('description.ext'):
            return self.add_job(rel, JOB_CAMPAIGN)
        entries = self._listdir(folder)
        if entries is None:
            return -1
        found = 0
        for entry in entries:
            if entry.is_dir() and entry.name.lower() != 'source':
                sub = self.build_job_list(rel.rstrip('\\') + '\\' + entry.name)
                if sub == -1:
                    return -1
                if sub:
                    found = 1
        return found

    # -- stage: one job -----------------------------------------------------

    def build_job(self, job: Job) -> int:
        """Returns 0 failed, 1 pbo made, 2 a required pbo was queued."""
        self._stage('build_job')
        s = self.settings
        started = time.time()
        source = self._abs(job.path)
        self.job_temp = temp = self._temp_of(job.path)
        for stale in (self.bin_log, self.land_log):
            if os.path.exists(stale):
                os.unlink(stale)
        self.skeleton = ''
        outdir = os.path.join(s.fs_target_mod, _OUTPUT_SUBFOLDER.get(job.type, 'addons'))
        try:
            os.makedirs(outdir, exist_ok=True)
        except OSError:
            return 0
        default_out = os.path.join(outdir, job.name)
        self.renamed_pbo = os.path.join(outdir, s.m_pbo_name) + '.pbo' if self.rename_output else ''
        if not self.delete_stale_outputs(default_out):
            return 0
        try:
            if s.m_clean and os.path.isdir(temp):
                shutil.rmtree(temp)
            os.makedirs(temp, exist_ok=True)
        except OSError:
            return 0
        self.delete_temp_configs(temp)

        self.say('verifying model.cfgs(if any)...\n')
        self.newest_cfg_date = 0.0
        if not self.scan_model_cfgs(source):
            return 0
        self.say('<scanning files to pack (and verifying mlods if any)>\n')
        scanned = self.scan_source(source)
        if scanned == -1:
            self.say('preprocessing files produced an error\n')
            return 0
        if scanned == 2:
            return self._queue_required_pbo()
        self.say('\n</end scan>\n')

        prefix = job.path.lstrip('\\')
        needs_binarize = self.has_mlod or self.has_unbinarised_wrp or self.has_unbinarised_rtm
        self.staging = bool(self.extras.stage_binarize) and needs_binarize
        self.config_to_temp = self.staging or not needs_binarize
        if not needs_binarize and not self.extras.pack_from_temp:
            # nothing for binarize: pack straight from the source folder
            failed = self.make_pbo(source, outdir, prefix)
        else:
            if needs_binarize:
                self.say('<using %s\\%s for wrp, p3d or rtms>\n',
                         'Dayz' if s.m_engine == ENGINE_DAYZ else 'bis',
                         os.path.basename(self.tools.get('binarize', '')))
            else:
                self.say('<nothing for binarize: the pbo is packed from the temp copy>\n')
            if not s.m_clean:
                self.say('removing stale files in temp (if any)\n')
                self.remove_stale_temp(temp, job.path)
            self._restore = []
            if ((self.has_unbinarised_wrp or self.has_binarised_wrp) and self.has_mission_sqm
                    and self.warn_or_error(
                        WARN_CUTSCENES_EXIST,
                        "Make a separate pbo for wrp cutscenes. Otherwise you condemn this map to "
                        "only work with this engine's 'units'\n")):
                return 0
            if self.staging and not self.reset_stage(job.path):
                return 0
            self.say('<copying/crunching to temp>\n')
            self.temp_p3d_older_than_cfg = self.rvmat_changed = False
            copied = self.copy_job_to_temp(source, temp)
            if copied == 2:
                return self._queue_required_pbo()
            if copied:
                self.say('\nFailed.View->output logs for %s\n', job.path)
                return 0
            if not s.m_clean and (self.rvmat_changed or self.temp_p3d_older_than_cfg):
                self.say('rvmat or model.cfg changed\n')
                self.say('rvmats altered')
                # every p3d in temp goes, but for the already binarised models just copied
                # there: deleting those would lose them from the pbo
                self._delete_tree_files(temp, '.p3d', keep=self._copied_models)
            self.say('</end copy/crunch>\n')
            if needs_binarize:
                if self.has_unbinarised_wrp:
                    if not self.locate_cfgworlds_config(source):
                        self.restore_renamed_files()
                        return 0
                    if not self.make_land_class_config():
                        return 0
                if not self.staging and not self.hide_prebinarised_files():
                    self.say('failed to rename binary files to ignore for %s\nsome other process.exe '
                             'has locked them\n', job.path)
                    self.restore_renamed_files()
                    return 0
                self.say('preprocessing took %dsecs\n', time.time() - started)
                bin_started = time.time()
                self.say('<binarize start>\n')
                binarised = self.run_binarize(job.path, temp)
                self.say('<binarize end>\n')
                self.say('binarise took %dsecs\n', time.time() - bin_started)
                if not binarised:
                    self.restore_renamed_files()
                    return 0
                if not self.restore_renamed_files():
                    self.say('failed to restore files for %s\n', job.path)
                    return 0
            if not self.finish_temp(source, temp):
                return 0
            failed = self.make_pbo(temp, outdir, prefix)

        if failed:
            self.delete_stale_outputs(default_out)
            self.say('%s.pbo not produced due to error(s)\n', job.name, console=False)
            return 0
        name = job.name
        if self.rename_output:
            old, new = default_out + '.pbo', self.renamed_pbo
            self.say('renaming %s to %s\n', job.name, s.m_pbo_name)
            try:
                os.replace(old, new)
            except OSError:
                self.say('cannot rename it\n')
                return 0
            name = s.m_pbo_name
        final = os.path.join(outdir, name)
        if not self.sign_pbo(final):
            return 0
        job.pbo = final + '.pbo'
        self.result.pbos.append(job.pbo)
        job.done, job.failed = True, False
        return 1

    def _queue_required_pbo(self) -> int:
        """A wrp needs a p3d of another addon binarised in temp first: find that addon (the
        nearest parent with a config.cpp) and, with automake, add it to the job list."""
        p3d = self.required_p3d
        folder = p3d.replace('/', '\\').rsplit('\\', 1)[0]
        while True:
            if not folder.strip('\\'):
                self.say('%s: cannot discover what folder to pack for this p3d\n', p3d)
                return 0
            if os.path.isfile(os.path.join(self._abs(folder), 'config.cpp')):
                break
            folder = folder.rsplit('\\', 1)[0] if '\\' in folder.strip('\\') else ''
        if not self.settings.m_automake_pbos:
            self.say("%s needs rebinarising into a pbo for the wrp.\nUse Automake in setup if you "
                     "don't want to do this manually\n", p3d)
            return 0
        self.say('adding %s to list of pbos to pack\n', folder)
        self.add_job(folder if folder.startswith('\\') else '\\' + folder, JOB_ADDON)
        return 2

    # -- stage: stale outputs / temp ---------------------------------------

    def delete_stale_outputs(self, out_base: str) -> bool:
        """Remove <name>.* (pbo, bisign, ...) from the output
        folder, for the folder name and for the renamed label."""
        self._stage('delete_stale_outputs')
        bases = [out_base]
        if self.rename_output and self.renamed_pbo:
            bases.append(os.path.splitext(self.renamed_pbo)[0])
        for base in bases:
            folder, name = os.path.split(base)
            entries = self._listdir(folder)
            if entries is None:
                self.say('opendir filetree error(%s)\n', folder)
                return False
            prefix = name.lower() + '.'
            for entry in entries:
                if entry.is_file() and entry.name.lower().startswith(prefix):
                    try:
                        os.unlink(entry.path)
                    except OSError:
                        self.say('cannot delete stale pbo and/or bisign files for %s\n', prefix)
                        return False
        return True

    def delete_temp_configs(self, folder: str) -> None:
        """No config.* may survive in the job's temp folder."""
        self._stage('delete_temp_configs')
        for base, _dirs, files in os.walk(folder):
            for name in files:
                if fnmatch.fnmatch(name.lower(), 'config.*'):
                    try:
                        os.unlink(os.path.join(base, name))
                    except OSError:
                        pass

    def remove_stale_temp(self, temp_dir: str, rel: str) -> None:
        """Drop temp files whose source counterpart is gone (and every
        mission.sqm); *.dep files are left alone."""
        self._stage('remove_stale_temp')
        for entry in self._listdir(temp_dir) or []:
            sub = rel.rstrip('\\') + '\\' + entry.name
            source = self._abs(sub)
            if self.path_excluded(source, is_dir=entry.is_dir()):
                # named by the exclude file since the last build
                self.say('removing %s\n', entry.path)
                if entry.is_dir():
                    shutil.rmtree(entry.path, ignore_errors=True)
                else:
                    os.unlink(entry.path)
                continue
            if entry.is_dir():
                if not os.path.isdir(source):
                    self.say('removing %s\n', entry.path)
                    shutil.rmtree(entry.path, ignore_errors=True)
                else:
                    self.remove_stale_temp(entry.path, sub)
                continue
            if entry.name.lower().endswith('.dep'):
                continue
            is_mission = file_is(entry.name) == F_MISSION_SQM
            if not is_mission and os.path.exists(source):
                continue
            if self.extras.stage_binarize and entry.name.lower().endswith('.paa') and any(
                    os.path.isfile(os.path.splitext(source)[0] + ext) for ext in ('.tga', '.png')):
                continue                                # converted into temp, see convert_texture_to_paa
            if not is_mission or not os.path.exists(source):
                self.say('removing %s\n', entry.path)
            for path in (entry.path, entry.path + '.dep' if file_is(entry.name) in
                         (F_RTM, F_P3D, F_WRP) else None):
                if path and os.path.exists(path):
                    os.unlink(path)

    @staticmethod
    def _delete_tree_files(folder: str, ext: str, keep: Iterable[str] = ()) -> None:
        kept = {os.path.normcase(os.path.abspath(path)) for path in keep}
        for base, _dirs, files in os.walk(folder):
            for name in files:
                path = os.path.join(base, name)
                if name.lower().endswith(ext) and os.path.normcase(os.path.abspath(path)) not in kept:
                    os.unlink(path)

    # -- Extras: stage folder, exclude file, pbo properties -----------------

    def reset_stage(self, job_path: str) -> bool:
        """Extras.stage_binarize: an empty stage folder for this job.  Removing the old one
        only removes links; the files they point at stay."""
        self._stage('reset_stage')
        stage = self._stage_of(job_path)
        self.staged = []
        self._clean_configs = {}
        try:
            if os.path.isdir(stage):
                shutil.rmtree(stage)
            os.makedirs(stage)
        except OSError as error:
            self.say('cannot prepare the stage folder %s: %s\n', stage, error.strerror or error)
            return False
        return True

    def stage_link(self, src: str, must_produce: bool = False) -> bool:
        """Put ``src`` in the stage folder as a hard link (a copy when the volume cannot
        link); ``must_produce``: binarize has to turn it into a file in temp."""
        rel = self._rel(src)
        dst = self._stage_of(rel)
        try:
            os.makedirs(os.path.dirname(dst), exist_ok=True)
            if os.path.lexists(dst):
                os.unlink(dst)
            try:
                os.link(src, dst)
            except (OSError, NotImplementedError, AttributeError):
                shutil.copy2(src, dst)
        except OSError as error:
            self.say('cannot stage %s for binarize: %s\n', src, error.strerror or error)
            return False
        if must_produce:
            self.staged.append(rel)
        return True

    def check_staged_outputs(self) -> bool:
        """After binarize: every staged model / terrain / animation exists in temp, and the
        config.bin files there are the ones made from the config.cpp (binarize copies the
        stage's, which may carry the land-class externs)."""
        missing = [rel for rel in self.staged if not os.path.isfile(self._temp_of(rel))]
        for rel in missing[:10]:
            self.say('binarize did not produce %s\n', self._temp_of(rel))
        if missing:
            self.say('binarize did not produce %d file(s)\n', len(missing))
            return False
        for target, data in self._clean_configs.items():
            try:
                with open(target, 'rb') as handle:
                    same = handle.read() == data
            except OSError:
                same = False
            if not same:
                try:
                    with open(target, 'wb') as handle:
                        handle.write(data)
                except OSError:
                    self.say('cannot rewrite %s\n', target)
                    return False
        return True

    def remove_stage(self, job_path: str) -> None:
        """Drop the job's stage folder (links only) and the then empty folders above it."""
        stage = self._stage_of(job_path)
        shutil.rmtree(stage, ignore_errors=True)
        root = os.path.normcase(os.path.abspath(self.stage_root))
        folder = os.path.dirname(stage)
        while os.path.normcase(os.path.abspath(folder)).startswith(root):
            try:
                os.rmdir(folder)                     # only ever removes an empty folder
            except OSError:
                break
            folder = os.path.dirname(folder)

    def finish_temp(self, source: str, temp: str) -> bool:
        """Last touches to the temp copy before it is packed: nothing the exclude file names
        may be in it (binarize copies what it finds), and the extra pbo properties go into
        its prefix file."""
        if self.path_excludes:
            self._stage('purge_excluded')
            removed = self._purge_excluded(source, temp)
            if removed:
                self.say('removed %d excluded file(s) from temp\n', removed)
        if self.extras.pbo_properties:
            self._stage('write_pbo_properties')
            if not self.write_pbo_properties(source, temp):
                return False
        return True

    def _purge_excluded(self, source: str, temp: str) -> int:
        removed = 0
        for base, dirs, files in os.walk(temp, topdown=False):
            twin = os.path.join(source, os.path.relpath(base, temp)) if base != temp else source
            for name in files:
                if self.path_excluded(os.path.join(twin, name)):
                    try:
                        os.unlink(os.path.join(base, name))
                        removed += 1
                    except OSError:
                        pass
            if base != temp and self.path_excluded(twin, is_dir=True):
                shutil.rmtree(base, ignore_errors=True)
        return removed

    def write_pbo_properties(self, source: str, temp: str) -> bool:
        """Extras.pbo_properties: the temp copy's prefix file becomes the source's (or
        ``prefix=<job path>``) followed by the extra ``name=value`` lines; pbo_Make turns
        every line of that file into a header property."""
        names = ('pboPrefix.txt', '$PBOPREFIX$', '$PBOPREFIX$.txt')       # pbo_Make's own order
        lines: List[str] = []
        target = os.path.join(temp, names[-1])
        for name in names:
            if os.path.isfile(os.path.join(source, name)):
                try:
                    with open(os.path.join(source, name), 'r', encoding='latin-1') as handle:
                        lines = [line for line in handle.read().splitlines() if line.strip()]
                except OSError:
                    self.say('cannot read %s\n', os.path.join(source, name))
                    return False
                target = os.path.join(temp, name)
                break
        if not lines:
            lines = ['prefix=' + self.job_path.strip('\\')]
        for prop in self.extras.pbo_properties:
            name, sep, value = prop.partition('=')
            if not sep or not name.strip() or '=' in value:
                self.say('bad pbo property %r: name=value is wanted\n', prop)
                return False
            lines = [line for line in lines
                     if line.partition('=')[0].strip().lower() != name.strip().lower()
                     or '=' not in line]
            lines.append('%s=%s' % (name.strip(), value.strip()))
        try:
            with open(target, 'w', encoding='latin-1', newline='') as handle:
                handle.write('\r\n'.join(lines) + '\r\n')
        except OSError:
            self.say('cannot write %s\n', target)
            return False
        return True

    # -- stage: model.cfg scan ---------------------------------------------

    def scan_model_cfgs(self, folder: str) -> bool:
        """Every *.cfg except RoadsLib.cfg is tested as a model.cfg; a folder
        named 'source' raises the 'source folder detected' warning and is not entered."""
        if folder == self._abs(self.job_path):
            self._stage('scan_model_cfgs')
        entries = self._listdir(folder)
        if entries is None:
            self.say('filetree error')
            return False
        for entry in entries:
            if entry.is_dir():
                if entry.name.lower() == 'source':
                    # with a stage folder binarize never sees the source folder
                    if not self.extras.stage_binarize and self.warn_or_error(
                            WARN_SOURCE_FOLDER, 'remove %s from your project binarize '
                            'will process it\n', entry.path):
                        return False
                elif self.path_excluded(entry.path, is_dir=True):
                    continue
                elif not self.scan_model_cfgs(entry.path):
                    return False
                continue
            if self.path_excluded(entry.path):
                continue
            if entry.name.lower().endswith('.cfg') and entry.name.lower() != 'roadslib.cfg':
                self.newest_cfg_date = max(self.newest_cfg_date, self._date(entry.path))
                if not self._call('Rapify', 'rap_test_model_cfg', 'model.cfg ' + entry.path, True,
                                  entry.path, 0, None):
                    return False
        return True

    # -- stage: source scan -------------------------------------------------

    def _excluded_dir(self, name: str) -> bool:
        return any(fnmatch.fnmatch(name.lower(), token) for token in self.exclude_tokens)

    def collect_source_files(self, folder: str, files: List[str]) -> int:
        """Every file below the job folder; 'source' folders are not entered
        (their layers.cfg is validated instead) nor are folders on the exclude-from-pbo list."""
        entries = self._listdir(folder)
        if entries is None:
            return -1
        for entry in entries:
            if not entry.is_dir():
                if not self.path_excluded(entry.path, record=True):
                    files.append(entry.path)
            elif entry.name.lower() == 'source':
                if not self.validate_layers_cfg(entry.path):
                    self.say('Errors in source\\layers.cfg\n')
                    return -1
            elif self.path_excluded(entry.path, is_dir=True, record=True):
                continue
            elif not self._excluded_dir(entry.name):
                if self.collect_source_files(entry.path, files) == -1:
                    return -1
        return 0

    def scan_source(self, folder: str) -> int:
        """Check every source file, then convert the queued tga/png textures.
        Returns 0 ok, -1 error, 2 a required pbo must be built first."""
        self._stage('scan_source')
        files: List[str] = []
        if self.collect_source_files(folder, files) == -1:
            return -1
        images: List[str] = []
        status = 0
        for path in reversed(files):
            status = self.scan_source_file(path, images)
            if status in (-1, 2):
                break
        for image in reversed(images):
            if self.convert_texture_to_paa(image) == -1:
                return -1
        self.report_unreadable_models()
        return status if status in (-1, 2) else 0

    def report_unreadable_models(self) -> None:
        """Extras.tolerate_unreadable: one line per ODOL version for the binarised models
        the p3d engine could not read, instead of one line per model."""
        total = sum(len(paths) for paths in self.unreadable_models.values())
        if total == self._unreadable_reported:
            return
        self._unreadable_reported = total
        for version, paths in sorted(self.unreadable_models.items()):
            self.say('%d binarised model(s) of ODOL version %d cannot be read by the p3d engine: '
                     'copied as they are, the files they name are not checked\n', len(paths), version)

    def scan_source_file(self, path: str, images: List[str]) -> int:
        """per-file verification.  Returns 0 or -1."""
        s = self.settings
        if path.lower().endswith('.ignore'):           # left over from an interrupted build
            original = path[:-len('.ignore')]
            if self.dry_run:
                self.say('%s would be renamed back to %s\n', path, os.path.basename(original))
                return 0
            try:
                os.replace(path, original)
            except OSError:
                self.say('cannot restore %s back to %s\n', path, original)
                return -1
            path = original
        date = self._date(path)
        if date > self.future_limit:
            self.say('\n%s has an Impossible filedate %s\n', path, time.ctime(date))
            return -1
        kind = file_is(path)
        if kind == F_MISSION_SQM:
            self.has_mission_sqm = True
        elif kind in (F_WSS, F_WAV):
            if not self.convert_sound_to_ogg(path):
                self.say('conversion of %s to ogg failed\n', path)
                return -1
        elif kind == F_RTM:
            return 0 if self.validate_rtm(path) else -1
        elif kind == F_P3D:
            rc = self.p3d_open(path, tolerate=True)
            if rc == 0:
                if self._p3d_is_mlod(path):
                    self.has_mlod = True
                    if not self.check_mlod_references(path):
                        return -1
            elif rc == P3D_UNKNOWN_ODOL:
                self.say('%s p3d has an unknown hdr, pre-binarised is assumed\n', path)
            elif rc not in (P3D_UNDECODABLE_MATERIALS, P3D_ENCRYPTED, P3D_TOLERATED):
                return -1
        elif kind == F_WRP:
            self.say('sampled wrp= ')
            state = self._unbinarised('DeWrp', 'wrp_UnBinarised', path)
            if state == -1:
                self.say('missing or faulty')
                return -1
            if state:
                self.has_unbinarised_wrp = True
            else:
                self.has_binarised_wrp = True
        elif kind == F_IMAGE:
            base, ext = os.path.splitext(path)
            if s.m_disable_png_conversion and ext.lower() == '.png':
                return 0
            twin = base + ('.tga' if ext.lower() == '.png' else '.png')
            if twin in images:
                self.say('\nalready processing %s, ignoring %s\n', twin, path)
            else:
                images.append(path)
        return 0

    # sniffers used only while an engine is unfinished
    @staticmethod
    def _magic(path: str, count: int = 4) -> Optional[bytes]:
        try:
            with open(path, 'rb') as handle:
                return handle.read(count)
        except OSError:
            return None

    def _unbinarised(self, engine: str, method: str, path: str) -> int:
        """rtm/p3d/wrp_UnBinarised: >0 unbinarised, 0 binarised, -1 missing or faulty.

        Extras.tolerate_unreadable: a p3d or wrp the engine calls faulty is judged by its
        signature when that is a known one, so that a format version newer than the engine
        does not stop the build."""
        tolerant = self.extras.tolerate_unreadable and engine in ('DeP3d', 'DeWrp')
        try:
            call = lambda: getattr(self._engine(engine), method)(path)
            state = self._silently(engine, call) if tolerant else call()
            if state != -1 or not tolerant:
                return state
            magic = self._magic(path)
            if engine == 'DeP3d' and magic == b'ODOL':
                return 0
            if engine == 'DeWrp' and magic == b'OPRW':
                return 0
            if engine == 'DeWrp' and magic in _UNBINARISED_WRP_SIGNATURES:
                if path not in self._tolerated_wrps:
                    self._tolerated_wrps.add(path)
                    self.say("WARNING: %s: the wrp engine cannot read this '%s' terrain; it is taken "
                             "as unbinarised by its signature\n", path, magic.decode('latin-1'))
                return 1
            return -1
        except NotImplementedError:
            self._skip('%s::%s' % (engine, method), 'binarised state of %s (file signature used)'
                       % os.path.basename(path))
        magic = self._magic(path)
        if magic is None:
            return -1
        if engine == 'DeP3d':
            return 1 if magic in (b'MLOD', b'SP3X', b'NLOD') else 0
        if engine == 'DeWrp':
            return 0 if magic == b'OPRW' else 1
        return 0 if magic == b'BMTR' else 1

    def p3d_open(self, path: str, tolerate: bool = False) -> int:
        """Open a p3d with the p3d engine and return its code.

        ``tolerate`` (with Extras.tolerate_unreadable): an already binarised model the engine
        cannot read is counted for :meth:`report_unreadable_models` and answered with
        P3D_TOLERATED instead of the engine's error."""
        options = 2 if self.settings.flg_ignore_bis_p3ds else 0
        call = lambda: self._call('DeP3d', 'p3d_Open', 'p3d ' + os.path.basename(path), 0, path,
                                  options, None)
        if tolerate and self.extras.tolerate_unreadable and self._magic(path) == b'ODOL':
            rc = self._silently('DeP3d', call)
            if rc and rc not in (P3D_UNDECODABLE_MATERIALS, P3D_ENCRYPTED, P3D_UNKNOWN_ODOL):
                head = self._magic(path, 8) or b''
                version = struct.unpack('<I', head[4:8])[0] if len(head) == 8 else -1
                self.unreadable_models.setdefault(version, set()).add(os.path.normcase(path))
                return P3D_TOLERATED
        else:
            rc = call()
        if rc:
            error = self._call('DeP3d', 'ErrorString', 'p3d error text', str(rc), rc)
            self.say('\n %s %s\n', os.path.basename(path), error)
        return rc

    def _p3d_is_mlod(self, path: str) -> bool:
        try:
            return bool(self._engine('DeP3d').p3d_IsMlod())
        except NotImplementedError:
            self._skip('DeP3d::p3d_IsMlod', 'mlod detection of %s (file signature used)'
                       % os.path.basename(path))
            return self._magic(path) in (b'MLOD', b'SP3X', b'NLOD')

    def missing_texture_file(self, name: str) -> bool:
        """``BisFileIO.io_missing_texture_file``: a file a p3d names, looked up on the project
        drive; a paa/pac may exist as tga/png and the other way round."""
        path = self._abs(name)
        if os.path.isfile(path):
            return False
        base, ext = os.path.splitext(path)
        ext = ext.lower()
        if ext in ('.paa', '.pac'):
            return not (os.path.isfile(base + '.tga') or os.path.isfile(base + '.png'))
        if ext in ('.tga', '.png'):
            return not os.path.isfile(base + '.paa')
        return True

    def check_mlod_references(self, p3d: str) -> bool:
        """Every file an MLOD names must exist (only checked when the temp copy
        of the p3d is absent or older than the source)."""
        temp_copy = self._temp_of(self._rel(p3d))
        date = self._date(temp_copy)
        if not (self.settings.m_clean or date == -1 or date > self.future_limit
                or date < self._date(p3d)):
            if date < self.newest_cfg_date:
                self.temp_p3d_older_than_cfg = True
            return True
        missing: List[str] = []
        try:
            model = self._engine('DeP3d')
            name = model.p3d_GetAsciizFilenames(1)
            while name:
                if self.missing_texture_file(name) and name.lower() not in map(str.lower, missing):
                    missing.append(name)
                name = model.p3d_GetAsciizFilenames(0)
        except NotImplementedError:
            self._skip('DeP3d::p3d_GetAsciizFilenames', 'missing files of ' + os.path.basename(p3d))
            return True
        for name in missing:
            self.say('missing file %s in %s\n', name, p3d)
        return not missing

    def convert_sound_to_ogg(self, path: str) -> bool:
        """wss/wav -> ogg beside the source."""
        if not self.settings.m_convert_to_ogg:
            return True
        if not self._call('BisDLL', 'is_subscriber', 'ogg conversion', False):
            return True
        ogg = os.path.splitext(path)[0] + '.ogg'
        if self._date(ogg) > self._date(path):
            return True
        if self.dry_run:
            self.say('%s would be converted to ogg\n', path)
            return True
        self.say('\nconverting %s\n', path)
        try:
            sound = self._engine('BisSound')
            return sound.wss_Open(path, 0, self._noisy_cb()) == 0 and sound.wss_Create(ogg, 2) == 0
        except NotImplementedError:
            self._skip('BisSound', 'ogg conversion of ' + os.path.basename(path))
            return True

    def convert_texture_to_paa(self, src: str) -> int:
        """tga/png -> paa beside the source with Pal2PacE / ImageToPAA.

        Extras.stage_binarize: the paa is written to the temp copy instead, unless an up to
        date one already lies beside the source."""
        dst = os.path.splitext(src)[0] + '.paa'
        if self._fresh(dst, src):
            return 0
        if self.extras.stage_binarize:
            dst = self._temp_of(self._rel(dst))
            if self._fresh(dst, src):
                return 0
            if not self.dry_run:
                os.makedirs(os.path.dirname(dst), exist_ok=True)
        command = '%s %s %s' % (self.tools.get('pal2pace', ''), _quote(src), _quote(dst))
        if self._run(command, log='nul', mode=3) != 0:
            self.say('Pal2Pace failed %s %s\n', src, dst)
            return -1
        if self.dry_run:
            return 0
        if not os.path.isfile(dst):
            self.say('%s has not been created\n', dst)
            return -1
        return 0

    def validate_rtm(self, path: str) -> bool:
        """An unbinarised rtm needs binarize; the model.cfg beside it supplies
        the one skeleton the whole job is binarised with."""
        state = self._unbinarised('DeRtm', 'rtm_UnBinarised', path)
        if state == -1:
            self.say('file is missing')
            return False
        if state == 0:
            return True
        self.has_unbinarised_rtm = True
        cfg = os.path.join(os.path.dirname(path), 'model.cfg')
        if not os.path.isfile(cfg):
            return True
        self.say('using %s to test %s\n', cfg, os.path.basename(path))
        try:
            rap = self._engine('Rapify')
            rc = rap.rap_CreateMeta(cfg, self._rap_options(clear_0x10=True), self._noisy_cb())
            if rc:
                self.say('\nrtm model.cfg has errors\n%s\n', rap.ErrorString(rc))
                return False
            skeletons = rap.rap_get_class('CfgSkeletons')
            last = skeletons.rpe_get_last_child() if skeletons is not None else None
            if last is None:
                self.say('there is no cfgSkeletons in %s', cfg)
                return False
            name = last.rpe_get_name()
        except NotImplementedError:
            self._skip('Rapify', 'rtm skeleton in ' + cfg)
            return True
        if self.skeleton:
            if name.lower() != self.skeleton.lower():
                self.say('skeleton clash for binarising rtms\nwas %s, is %s\n', name, self.skeleton)
                return False
        else:
            self.skeleton = name
            self.say('===using %s to binarise rtms===\n', name)
        return bool(self._call('DeRtm', 'rtm_validate_cfg', 'rtm bones of ' + os.path.basename(path),
                               True, last, path))

    # -- stage: layers.cfg --------------------------------------------------

    def validate_layers_cfg(self, source_folder: str) -> bool:
        """source\\layers.cfg must hold class layers {class X {texture; material}}
        and class legend {picture; class colors {X[] = {{r,g,b},...}}}."""
        path = os.path.join(source_folder, 'layers.cfg')
        if not os.path.isfile(path):
            return True
        self._stage('validate_layers_cfg')
        self.say('validating %s\n', path)
        try:
            return self._validate_layers(path)
        except NotImplementedError:
            self._skip('Rapify', 'layers.cfg')
            return True

    def _validate_layers(self, path: str) -> bool:
        rap = self._engine('Rapify')
        if rap.rap_CreateMeta(path, self._rap_options(), self._noisy_cb()) != 0:
            return False
        layers = rap.rap_get_class('layers')
        if layers is None:
            self.say('layers.cfg has no class layers\n')
            return False
        layer_names = []
        for layer in self._children(layers):
            name = layer.rpe_get_name()
            layer_names.append(name.lower())
            if layer.rpe_get_nChildren() > 2:
                self.say('layer class %s contains more than 2 entries\n', name)
                return False
            members = [c.rpe_get_name().lower() for c in self._children(layer)]
            if 'material' not in members:
                self.say('layer class %s missing material= \n', name)
                return False
            if 'texture' not in members:
                self.say('layer class %s missing texture= \n', name)
                return False
        legend = rap.rap_get_class('legend')
        if legend is None:
            self.say('layers.cfg has no class legend\n')
            return False
        picture = legend.rpe_get_entry('picture', 4096)
        if picture is None:
            self.say('no picture= in class layers')
            return False
        if not picture.rpe_get_value():
            self.say('no picture file in class layers')
            return False
        png = os.path.splitext(picture.rpe_get_value())[0] + '.png'
        if not os.path.isfile(self._abs(png)):
            self.say('class layers.picture file %s does not exist', png)
            return False
        colors = legend.rpe_get_class('colors')
        if colors is None:
            self.say('class legend has no colors class\n')
            return False
        self.say('checking colors array\n')
        array = colors.rpe_get_array(None)
        if array is None:
            self.say('class layers.colors has no arrays\n')
            return False
        while array is not None:
            name = array.rpe_get_name()
            if name.lower() not in layer_names:
                self.say('there is no matching layer name for color %s', name)
                return False
            elements = list(self._children(array))
            if not elements:
                self.say('%s is not an array', name)
                return False
            for element in elements:
                if element.rpe_GetType() != 2:
                    self.say('%s is not an array', name)
                    return False
                values = [v.rpe_get_value() for v in self._children(element)]
                for value in values:
                    try:
                        number = int(str(value), 0)
                    except ValueError:
                        self.say('%s values must be between 0 and 255 is %s', name, value)
                        return False
                    if not 0 <= number <= 255:
                        self.say('%s values must be between 0 and 255', name)
                        return False
                if len(values) != 3:
                    self.say('a color array requires three RGB values')
                    return False
            array = array.rpe_get_next_entry()
        return True

    # -- stage: copy / crunch to temp --------------------------------------

    def mirror_dirs_and_list_files(self, src: str, dst: str, files: List[str],
                                   is_subdir: bool = False) -> bool:
        """Recreate the folder tree in temp ('source' folders excepted) and list
        the files; prefix files are only kept in the job root.  What the exclude file of
        Extras names is left out; a dry run creates nothing."""
        if not self.dry_run:
            try:
                os.makedirs(dst, exist_ok=True)
            except OSError:
                return False
        entries = self._listdir(src)
        if entries is None:
            self.say('opendir filetree error(%s)\n', src)
            return False
        for entry in entries:
            if entry.is_dir():
                if entry.name.lower() == 'source' or self.path_excluded(entry.path, is_dir=True):
                    continue
                if not self.mirror_dirs_and_list_files(
                        entry.path, os.path.join(dst, entry.name), files, True):
                    return False
            elif not (is_subdir and entry.name.lower() in _PROPERTIES_FILES):
                if not self.path_excluded(entry.path):
                    files.append(entry.path)
        return True

    def copy_job_to_temp(self, src: str, dst: str) -> int:
        """'<copying/crunching to temp>'.  0 ok, 2 required pbo, else failed."""
        self._stage('copy_job_to_temp')
        files: List[str] = []
        if not self.mirror_dirs_and_list_files(src, dst, files):
            return 1
        pairs: List[Tuple[str, str]] = []
        for path in reversed(files):
            status = self.process_source_file(path, pairs)
            if status:
                return status
        for source, target in reversed(pairs):
            if not self.copy_if_newer(source, target):
                self.say('cannot copy')
                return 1
        return 0

    def process_source_file(self, src: str, pairs: List[Tuple[str, str]]) -> int:
        """What happens to one source file on its way to temp."""
        s = self.settings
        dst = self._temp_of(self._rel(src))
        kind = file_is(src)

        def copy() -> int:
            if not src.lower().endswith('.obf') and not self._fresh(dst, src):
                pairs.append((src, dst))
            return 0

        if kind == F_CONFIG_CPP:
            if s.B_no_binarise_cpp_or_sqm:
                if self.has_unbinarised_wrp:
                    self.say('unbinarised config not allowed for unbinarised wrp')
                    return 1
                return 1 if self.lint_config(src) else copy()
            if self.config_to_temp:
                # Extras (stage folder / nothing for binarize): config.bin is made in temp and
                # the source folder is not written to; binarize gets a copy in the stage
                target = os.path.join(os.path.dirname(dst), 'config.bin')
                rapified = self.rapify_to(src, target)
                if rapified is None:
                    return copy()
                if rapified:
                    return 1
                if self.staging:
                    staged = self._stage_of(self._rel(os.path.splitext(src)[0] + '.bin'))
                    try:
                        with open(target, 'rb') as handle:
                            self._clean_configs[target] = handle.read()
                        os.makedirs(os.path.dirname(staged), exist_ok=True)
                        shutil.copy2(target, staged)
                    except OSError:
                        self.say('cannot copy %s to %s\n', target, os.path.dirname(staged))
                        return 1
                return 0
            # config.cpp -> config.bin beside the source, copied to temp, hidden from binarize
            config_bin = os.path.splitext(src)[0] + '.bin'
            self.restore_list_add(src)
            rapified = self.rapify_to(src, config_bin)
            if rapified is None:                       # no Rapify yet: ship the text config
                self._restore.pop()
                return copy()
            if rapified:
                return 1
            target = os.path.join(os.path.dirname(dst), 'config.bin')
            try:
                os.makedirs(os.path.dirname(target), exist_ok=True)
                shutil.copy2(config_bin, target)
            except OSError:
                self.say('cannot copy %s to %s\n', config_bin, os.path.dirname(target))
                return 1
            return 0
        if kind in (F_MISSION_SQM, F_DESCRIPTION_EXT, F_FSM, F_BIKB):
            return 1 if self.lint_config(src) else copy()
        if kind in (F_RVMAT, F_BISURF):
            if self._fresh(dst, src):
                return 0
            if kind == F_RVMAT:
                rapified = self.rapify_to(src, dst)
                if rapified is None:
                    rapified = 0 if self.copy_if_newer(src, dst) else 1
            else:
                rapified = 0 if self.copy_if_newer(src, dst) else 1
            if rapified:
                return 1
            self.rvmat_changed = True
            return 0
        if kind == F_CFG:
            if os.path.basename(src).lower() != 'roadslib.cfg':
                # model.cfg etc.: binarize reads the source (or its link in the stage folder)
                return 0 if not self.staging or self.stage_link(src) else 1
            self.say('checking roadslib.cfg\n')
            if not self._call('DeWrp', 'wrp_validate_roads_lib', 'RoadsLib.cfg', 1, src, None):
                self.say("'RoadsLib.cfg' has errors\n")
                return 1
            return copy()
        if kind in (F_WSS, F_WAV):
            return 0 if s.m_convert_to_ogg else copy()
        if kind in (F_RTM, F_P3D, F_WRP):
            engine, method = {F_RTM: ('DeRtm', 'rtm_UnBinarised'), F_P3D: ('DeP3d', 'p3d_UnBinarised'),
                              F_WRP: ('DeWrp', 'wrp_UnBinarised')}[kind]
            state = self._unbinarised(engine, method, src)
            if state == -1:
                self.say('\n%s:file is missing or faulty\n', src)
                return 1
            if state == 0:                              # already binarised: copy and hide
                self.restore_list_add(src)
                if kind == F_P3D:
                    self._copied_models.add(dst)
                return copy()
            if self.staging and not self.stage_link(src, must_produce=True):
                return 1
            if kind != F_WRP:
                return 0                                # binarize will produce it in temp
            for stale in (dst, dst + '.dep'):
                if os.path.exists(stale):
                    os.unlink(stale)
            status = self.build_land_class_list(src)
            if status:
                return status
            self.wrp_config_bin = os.path.join(os.path.dirname(src), 'config.bin')
            if self.staging:
                self.wrp_config_bin = self._stage_of(self._rel(self.wrp_config_bin))
            return 0
        return copy()

    def rapify_to(self, src: str, dst: str) -> Optional[int]:
        """Rapify ``src`` into ``dst``.  0 ok, error code, or None when the
        Rapify engine is not there yet."""
        try:
            rap = self._engine('Rapify')
            rc = rap.rap_CreateMeta(src, self._rap_options(output=True), self._noisy_cb())
            if rc == 0:
                self._png_names_to_paa(rap)
                rc = rap.rap_Output(dst, 1)
            if rc:
                self.say('raperr2\n')
                self.say('%s: %s\n', src, rap.ErrorString(rc))
            return rc
        except NotImplementedError:
            self._skip('Rapify::rap_CreateMeta', 'rapifying %s (copied as text)' % os.path.basename(src))
            return None

    @staticmethod
    def _png_names_to_paa(rap: Any) -> int:
        """Rapify stores a ``name = "x.tga"`` or ``"x.png"`` value as ``x.paa`` (Terrain
        Builder's layer rvmats name .png files).  The Rapify engine only does the .tga half
        so far, so the .png half is done here on the parsed config; a no-op once the engine
        does both.  Returns how many values were changed."""
        try:
            first = rap.rap_get_first()
        except (AttributeError, NotImplementedError):
            return 0
        changed = 0
        pending = [first] if first is not None else []
        while pending:
            entry = pending.pop()
            try:
                kind = entry.rpe_GetType()
                if kind == 256:                          # a string property
                    value = entry.rpe_get_value()
                    if value[-4:].lower() == '.png' and not value.startswith('@'):
                        entry.rpe_set_value_and_type(value[:-4] + '.paa')
                        changed += 1
                elif kind == 0:                          # a class
                    pending.extend(entry.rpe_get_children())
            except (AttributeError, NotImplementedError, TypeError):
                return changed
        return changed

    def lint_config(self, path: str) -> int:
        """Parse only.  0 ok, 1 error."""
        try:
            rap = self._engine('Rapify')
            rc = rap.rap_CreateMeta(path, self._rap_options(), self._noisy_cb())
            if rc:
                self.say('lint error:')
                self.say('%s: %s\n', path, rap.ErrorString(rc))
                return 1
        except NotImplementedError:
            self._skip('Rapify::rap_CreateMeta', 'lint of ' + os.path.basename(path))
        return 0

    # -- restore list (files hidden from binarize) -------------------------

    def restore_list_add(self, src: str) -> None:
        """Nothing is hidden when binarize reads a stage folder, or does not
        run at all."""
        if self.staging or self.config_to_temp:
            return
        self._restore.append([src, src + '.ignore', False])

    def hide_prebinarised_files(self) -> bool:
        """Rename config.cpp and already binarised p3d/rtm/wrp to *.ignore so that binarize
        leaves them alone."""
        self._stage('hide_prebinarised_files')
        for entry in self._restore:
            try:
                os.replace(entry[0], entry[1])
            except OSError:
                self.say('cannot rename from %s to %s\n', entry[0], entry[1])
                self.say('you probably have this folder open in some other app such as a browser or T/B\n')
                self.say('pboProject cannot continue until you close it\n')
                return False
            entry[2] = True
        return True

    def restore_renamed_files(self) -> bool:
        """Undo the hiding; the config.bin made beside a config.cpp is removed."""
        ok = True
        for entry in self._restore:
            if not entry[2]:
                continue
            try:
                os.replace(entry[1], entry[0])
            except OSError:
                self.say('cannot rename %s back to original\n', entry[1])
                ok = False
            if os.path.basename(entry[0]).lower() == 'config.cpp':
                config_bin = os.path.splitext(entry[0])[0] + '.bin'
                if os.path.exists(config_bin):
                    os.unlink(config_bin)
            entry[2] = False
        return ok

    # -- stage: terrain -----------------------------------------------------

    def build_land_class_list(self, wrp: str) -> int:
        """Every p3d an unbinarised wrp places must exist; those whose 'class'
        property needs a land_ class are listed; ODOL ones are copied to temp; MLOD ones of
        other addons must already be binarised in temp (else 2).  0 ok, -1 error."""
        self._stage('build_land_class_list')
        self.say('\n<building a land class list from unbinarised wrp contents>\n')
        tolerant = bool(self.extras.tolerate_unreadable)
        self.land_classes_skipped = False
        try:
            world = self._engine('DeWrp')
            names: List[str] = []
            try:
                if tolerant:
                    rc = self._silently('DeWrp', lambda: world.wrp_Open(wrp, 0, None))
                else:
                    rc = world.wrp_Open(wrp, 0, None)
                why = world.ErrorString(rc) if rc else ''
                if not rc:
                    name = world.wrp_GetFilenames(WRP_OBJECT_P3DS)
                    while name:
                        names.append(name)
                        name = world.wrp_GetFilenames(0)
            except NotImplementedError:
                raise
            except Exception as error:                  # the engine choked on the file
                if not tolerant:
                    raise
                rc, why = -1, '%s: %s' % (type(error).__name__, error)
            if rc and tolerant:
                # Extras.tolerate_unreadable: binarize reads the terrain itself; only our
                # own checks and the land_ class externs are lost
                self.say('WARNING: %s: the wrp engine cannot read the objects of this terrain (%s).\n'
                         'The land-class step is skipped: the models it places are not checked and '
                         'no land_xxx classes are added to the config binarize reads\n', wrp, why)
                self.land_classes_skipped = True
                self.land_class_p3ds = []
                return 0
            if rc:
                self.say('failed to open2')
                self.say('%s: %s\n', wrp, why)
                return -1
        except NotImplementedError:
            self._skip('DeWrp', 'land classes and p3ds of ' + os.path.basename(wrp))
            self.land_class_p3ds = []
            return 0
        self.land_class_p3ds = []
        foreign: List[str] = []
        seen = set()
        missing = False
        job_prefix = self.job_path.lower().strip('\\') + '\\'
        for name in names:
            if name.lower() in seen:
                continue
            seen.add(name.lower())
            self.required_p3d = name
            source = self._abs(name)
            if not os.path.isfile(source):
                self.say('\nmissing file %s', name)
                missing = True
                continue
            if missing:
                continue
            rc = self.p3d_open(source, tolerate=True)
            if rc in (P3D_UNDECODABLE_MATERIALS, P3D_ENCRYPTED):
                continue
            if rc == P3D_TOLERATED:
                # binarised, unreadable: no land class can be worked out; binarize still
                # has to find it through -textures
                if not self.copy_if_newer(source, self._temp_of(name)):
                    self.say('cannotcopy')
                    return -1
                continue
            if rc:
                return -1
            if self._call('DeP3d', 'p3d_needs_land_class', 'land class of ' + name, None):
                base = os.path.splitext(os.path.basename(name))[0].lower()
                for other in self.land_class_p3ds:
                    if (os.path.splitext(os.path.basename(other))[0].lower() == base
                            and other.lower() != name.lower()):
                        self.say('you cannot have two or more p3ds with the same name using the '
                                 'same land class\neg: %s and %s\n', name, other)
                        return -1
                self.land_class_p3ds.append(name)
            temp_copy = self._temp_of(name)
            if not self._p3d_is_mlod(source):
                if not self.copy_if_newer(source, temp_copy):
                    self.say('cannotcopy')
                    return -1
                continue
            if self._date(temp_copy) >= self._date(source):
                continue
            if name.lower().lstrip('\\').startswith(job_prefix):
                continue                                # built as part of this job
            if self.extras.skip_required_addons:
                foreign.append(name)                    # binarize reads it from the project drive
                continue
            if os.path.isfile(temp_copy):
                self.say('\n%s is out of date. It needs to be rebuilt in temp before using in a wrp\n', name)
            else:
                self.say('\nA binarised copy of %s is missing and needs to be built in temp\n', name)
            return 2
        self.land_class_p3ds.sort(key=str.lower)
        self.report_unreadable_models()
        if foreign:
            self.say('%d unbinarised model(s) of other addons are placed by the terrain (first: %s): '
                     'left for binarize to read from the project drive\n', len(foreign), foreign[0])
        self.foreign_models = foreign
        self.say('\n</land_class>\n')
        return -1 if missing else 0

    def _cfgworlds_state(self, rap: Any, config: str, world: str) -> int:
        """2 class found, 1 no cfgWorlds at all, 0 cfgWorlds without the class."""
        worlds = rap.rap_get_class('cfgWorlds')
        if worlds is None:
            return 1
        if worlds.rpe_get_class(world) is not None:
            return 2
        self.say('%s has a cfgworlds but there is no class %s\n', config, world)
        return 0

    def locate_cfgworlds_config(self, folder: str) -> bool:
        """The config that declares cfgWorlds.<wrp name>: the config.bin beside
        the wrp, else <island config folder>\\config.cpp where the folder comes from a
        cfgWorlds= (or cfgWorld=) line of the job's $PBOPREFIX$ or from the settings."""
        self._stage('locate_cfgworlds_config')
        s = self.settings
        entries = self._listdir(folder) or []
        wrps = [e for e in entries if e.is_file() and e.name.lower().endswith('.wrp')]
        if not wrps:
            self.say('Internal error, there is no wrp in folder %s\n', folder)
            return False
        world = os.path.splitext(wrps[0].name)[0]
        self.say('<searching for cfgWorlds.%s>\n', world)
        try:
            rap = self._engine('Rapify')
            # beside the wrp; with a stage folder, the copy staged for binarize
            config_bin = self.wrp_config_bin or os.path.join(folder, 'config.bin')
            rc = rap.rap_CreateMeta(config_bin, 0, None)
            if rc:
                self.say('error when checking precompiled %s.\nerror=%s\n', config_bin, rap.ErrorString(rc))
                return False
            state = self._cfgworlds_state(rap, config_bin, world)
            if state != 1:
                return state == 2
            pbo = self._engine('DePbo')
            for entry in entries:
                if not entry.is_file() or not pbo.pbo_fname_is_a_properties_file(entry.path):
                    continue
                if not pbo.pbo_ParsePrefixFile(entry.path):
                    self.say('cannot parse')
                    return False
                prop = pbo.pbo_GetProperty('cfgWorlds') or pbo.pbo_GetProperty('cfgWorld')
                if prop:
                    self.say('using %s to locate cfgWorlds\n', entry.name)
                    s.fs_island_config = prop if isinstance(prop, str) else prop.Get()
                break
            if not s.fs_island_config:
                self.say('The config for this wrp cannot be found\nSet the path to the correct config '
                         'path in setup->wrp options or,\nuse $pboprefix$')
                return False
            config_cpp = s.fs_island_config + '\\config.cpp'
            path = config_cpp if os.path.splitdrive(config_cpp)[0] else self._abs(config_cpp)
            rc = rap.rap_CreateMeta(path, self._rap_options(), self._noisy_cb())
            if rc:
                self.say('raperr2')
                self.say('%s: %s\n', config_cpp, rap.ErrorString(rc))
                return False
            state = self._cfgworlds_state(rap, config_cpp, world)
            if state == 1:
                self.say('class %s does not eXist in\n', world)
            return state == 2
        except NotImplementedError:
            self._skip('Rapify', 'cfgWorlds.%s lookup' % world)
            return True

    def make_land_class_config(self) -> bool:
        """Binarize refuses a wrp whose objects lack a land_xxx class, so the
        wrp's config.bin gets ``class land_<p3d>;`` externs added to cfgVehicles; the names
        also go to <temp>\\<job>.land.log."""
        self._stage('make_land_class_config')
        if self.land_classes_skipped:
            self.say('no land classes config: the objects of the terrain could not be read\n')
            return True
        self.say('Creating a land classes config for bis binarise only\n')
        config = self.wrp_config_bin
        try:
            rap = self._engine('Rapify')
            if rap.rap_CreateMeta(config, 0, None) != 0:
                self.say('could not recover the config.bin\n')
                return False
            vehicles = rap.rap_add_class('cfgVehicles', None)
            if vehicles is None:
                self.say('internal dll error. Cannot add class cfgVehicles')
                return False
            with open(self.land_log, 'w', encoding='utf-8', newline='') as listing:
                for p3d in self.land_class_p3ds:
                    name = 'land_%s' % os.path.splitext(os.path.basename(p3d.replace('\\', '/')))[0]
                    listing.write(name + '\r\n')
                    existing = vehicles.rpe_get_entry(name, 4096)
                    if existing is None:
                        vehicles.rpe_add_extern(name)
                    elif existing.rpe_GetType() not in (0, 3):
                        self.say("%s already exists in the config.cpp and is neither a class nor an "
                                 "extern. It's type is %s\n", name, '%02X' % existing.rpe_GetType())
                        return False
            rc = rap.rap_Output(config, 1)
            if rc:
                self.say('cannot create a temporary config.bin with land classes\n')
                self.say('%s: %s\n', config, rap.ErrorString(rc))
                return False
        except NotImplementedError:
            self._skip('Rapify', 'land class config')
        except OSError:
            return False
        return True

    # -- stage: binarize ----------------------------------------------------

    def binarize_command(self, src: str, dst: str) -> str:
        """The binarize command line."""
        s = self.settings
        parts = [self.tools.get('binarize', ''),
                 ' -targetBonesInterval=56',
                 ' -textures=%s' % self.temp,
                 ' -binPath=%s' % self.root]
        if s.m_shrink_p3d and s.m_engine == ENGINE_DAYZ:
            parts.append(' -shrinkP3D')
        processes = os.cpu_count() or 0
        if processes:
            parts.append(' -maxProcesses=%d' % processes)
        if self.skeleton and self.skeleton.lower() != 'ofp2_manskeleton':
            parts.append(' -skeleton=%s' % self.skeleton)
        if s.m_appID and s.m_engine in (ENGINE_ARMA3, ENGINE_DAYZ):
            try:
                parts.append(' -appID=%d' % int(s.m_appID))
            except ValueError:
                parts.append(' -appID=0')
        if self.has_unbinarised_wrp and s.fs_island_config:
            parts.append(' -addon=%s' % s.fs_island_config)
        elif self.staging:
            # the addon is no longer where -binPath plus its prefix says: tell binarize the
            # root the stage copy hangs under (what Bohemia's Addon Builder passes)
            parts.append(' -addon=%s' % self.stage_root)
        if s.m_clean:
            parts.append(' -always')
        parts.append(' ' + _quote(src))
        parts.append(' ' + _quote(dst))
        return ''.join(parts)

    def run_binarize(self, job_path: str, dst: str) -> bool:
        """Run binarize on <project drive>\\<job> (with Extras.stage_binarize: on
        the stage folder) into temp with its output appended to <temp>\\<job>.bin.log, then
        judge that log."""
        self._stage('run_binarize')
        s = self.settings
        started = time.time()
        source = self._stage_of(job_path) if self.staging else self._abs(job_path)
        command = self.binarize_command(source, dst)
        if s.m_noisy:
            self.say(command + '\n', console=False)
        self.say('%s\n', command)
        status = self._run(command, log=self.bin_log, mode=3)
        if status:
            self.say('bis binarise reports status of %d', status)
            return False
        self.say('binarize.exe took %s seconds to complete\n', '%d' % (time.time() - started))
        if self.staging:
            if not self.check_staged_outputs():
                return False
            self.remove_stage(job_path)
        if self.has_unbinarised_rtm:
            self.say('Checking for binarised rtm...')
            if not self.check_rtms_binarised(dst):
                return False
            self.say('ok\n')
        if s.m_strip_binlog:
            self.say('stripping %s\n', self.bin_log)
            self._run('Striplog.bat %s ' % _quote(self.bin_log))
        verdict = self.scan_bin_log(self.bin_log)
        if verdict >= 2:
            if self.warn_or_error(WARN_BINARISE_ERRORS, "binarise found 'errors'. View the binlog\n"):
                return False
        if verdict & 1:
            if self.warn_or_error(WARN_BINARISE_WARNINGS, 'Binarise has warnings View the binlog\n'):
                return False
        return True

    @staticmethod
    def scan_bin_log(path: str) -> int:
        """Bit 1: the log contains 'Warning', bit 2: 'Error' (anywhere, any case).  An
        unreadable log counts as an error."""
        try:
            with open(path, 'r', encoding='utf-8', errors='replace') as handle:
                text = handle.read().lower()
        except OSError:
            return 2
        return (2 if 'error' in text else 0) | (1 if 'warning' in text else 0)

    def check_rtms_binarised(self, folder: str) -> bool:
        """After binarize no rtm in temp may still be unbinarised."""
        for base, _dirs, files in os.walk(folder):
            for name in files:
                if name.lower().endswith('.rtm'):
                    if self._unbinarised('DeRtm', 'rtm_UnBinarised', os.path.join(base, name)) != 0:
                        self.say('skeleton failed')
                        return False
        return True

    # -- stage: pack --------------------------------------------------------

    def pbo_options(self) -> int:
        s = self.settings
        options = PBO_DAYZ if s.m_engine == ENGINE_DAYZ else PBO_NOT_DAYZ
        if s.m_noisy:
            options |= PBO_NOISY
        if s.B_no_binarise_cpp_or_sqm:
            options |= PBO_NO_BINARISE_CPP_OR_SQM
        if s.m_obfuscate:
            options |= PBO_OBFUSCATE
        if s.m_warnings:
            options |= PBO_WARNINGS_ARE_ERRORS
        if s.m_compress:
            options |= PBO_COMPRESS
        if s.m_no_prefix:
            options |= PBO_NO_PREFIX
        return options

    def make_pbo(self, folder: str, dest_dir: str, prefix: str) -> int:
        """``DePbo.pbo_Make(folder, options, callback, prefix, dest_dir,
        exclude_from_compression_csv, exclude_from_pbo_csv)``.  0 ok, else the error."""
        self._stage('make_pbo')
        s = self.settings
        if not s.exclude_from_pbo:
            self.say('empty exclude from pbo list')
            return 0
        exclude = s.exclude_from_pbo
        if s.m_convert_to_ogg:
            exclude += ',.wss,.wav'
        if s.m_no_prefix:
            if self.rename_output:
                self.say('you cannot use no prefix AND a rename\n')
                return 1
            if s.m_obfuscate:
                self.say('you cannot use no prefix if obfuscating\n')
                return 1
        self.say('<MakePbo start>\n')
        partial = os.path.join(dest_dir, os.path.basename(folder.rstrip('\\/')) + '.pbo')
        try:
            pbo = self._engine('DePbo')
            try:
                # bisbox's engine only: let it pack binarised models it cannot read
                pbo.tolerate_unreadable_binaries = bool(self.extras.tolerate_unreadable)
            except AttributeError:
                pass
            rc = pbo.pbo_Make(folder, self.pbo_options(), self._noisy_cb(), prefix, dest_dir,
                              s.wildcard_exclude_from_compression, exclude)
            if rc:
                self.say('pbo_Make failed\n')
                self.say('%s\n', pbo.ErrorString(rc))
                self._remove_partial_pbo(partial)
                return rc
        except NotImplementedError:
            self._skip('DePbo::pbo_Make', 'packing %s (no pbo was made)' % prefix)
            return 1
        except Exception as error:
            # an engine that blows up must not leave half a pbo in the mod folder
            self.say('pbo_Make failed\n')
            self.say('%s: %s\n', type(error).__name__, error)
            self._remove_partial_pbo(partial)
            return 1
        except BaseException:                           # ctrl-c while packing
            self._remove_partial_pbo(partial)
            raise
        self.say('<MakePbo end>\n')
        return 0

    @staticmethod
    def _remove_partial_pbo(path: str) -> None:
        """A failed pbo_Make leaves nothing at the output path (the engine deletes what it
        started; this covers an engine that could not)."""
        try:
            if os.path.isfile(path):
                os.unlink(path)
        except OSError:
            pass

    # -- stage: sign --------------------------------------------------------

    def sign_command(self, pbo: str) -> str:
        return '%s %s %s' % (self.tools.get('dssignfile', ''), _quote(self.settings.fs_privatekey),
                             _quote(pbo))

    def sign_pbo(self, pbo_base: str) -> bool:
        """``dsSignFile "<key>.biprivatekey" "<pbo>"``; the signature must then
        exist as <pbo>.<keyname>.bisign beside the pbo."""
        self._stage('sign_pbo')
        s = self.settings
        if not s.m_sign:
            return True
        if not self.tools.get('dssignfile'):
            self.say('dsSignFile.exe does not exist\n')
            return False
        if not os.path.isfile(s.fs_privatekey):
            self.say('privatekey %s does not exist\n', s.fs_privatekey)
            return False
        pbo = pbo_base if pbo_base.lower().endswith('.pbo') else pbo_base + '.pbo'
        self.say('\nsigning %s.pbo ...\n', os.path.splitext(os.path.basename(pbo))[0])
        self._run(self.sign_command(pbo))
        key_name = os.path.splitext(os.path.basename(s.fs_privatekey))[0]
        signature = '%s.%s.bisign' % (pbo, key_name)
        if not os.path.isfile(signature):
            self.say('bis tool failed to create %s\n', signature)
            return False
        return True

    def create_key_command(self, private_key: str) -> str:
        """``dsCreateKey "<name>"`` run in the key's folder
        creates <name>.biprivatekey and <name>.bikey there."""
        name = os.path.splitext(os.path.basename(private_key))[0]
        return '%s "%s"' % (self.tools.get('dscreatekey', ''), name)

    def create_key(self, private_key: str) -> bool:
        folder = os.path.dirname(os.path.abspath(private_key))
        for stale in (private_key, os.path.splitext(private_key)[0] + '.bikey'):
            if os.path.exists(stale):
                os.unlink(stale)
        command = self.create_key_command(private_key)
        self.result.commands.append(command)
        if self.runner(command, log=None, mode=0, cwd=folder) != 0:
            self.say('failed to create keys')
            return False
        self.settings.fs_privatekey = private_key
        return True

    # -- dry run ------------------------------------------------------------

    def csv_excluded(self, name: str) -> Optional[str]:
        """The ``exclude_from_pbo`` token that makes pbo_Make leave the file or folder
        ``name`` out, or None.  (pbo_Make never excludes config.cpp / config.bin and always
        excludes *.obf and texheader*.bin.)"""
        if name.lower() in ('config.cpp', 'config.bin'):
            return None
        csv = self.settings.exclude_from_pbo or DEFAULT_EXCLUDE_FROM_PBO
        if self.settings.m_convert_to_ogg:
            csv += ',.wss,.wav'
        csv += ',*.obf,texheader*.bin'
        stem, ext = os.path.splitext(name)
        try:
            from bisbox.depbo import pbo as engine      # the matcher pbo_Make itself uses
            tokens = engine._Tokens()
            tokens.convert_csv(csv)
            for token in list(tokens.items):
                if engine._match_token(stem, ext, token)[0]:
                    return token
            return None
        except (ImportError, AttributeError):
            for token in (t.strip() for t in csv.split(',')):
                if token and fnmatch.fnmatch(name.lower(), token.lower()):
                    return token
            return None

    def classify_source_file(self, src: str) -> str:
        """What the copy/crunch stage (:meth:`process_source_file`) does with a source file,
        without doing it: ``config`` (config.cpp -> config.bin), ``rapify`` (stored binary:
        rvmat, mission.sqm), ``binarize`` (binarize produces it in temp), ``copy``,
        ``ignore`` (never reaches the pbo) or ``faulty``."""
        s = self.settings
        kind = file_is(src)
        name = os.path.basename(src).lower()
        if kind == F_CONFIG_CPP:
            return 'copy' if s.B_no_binarise_cpp_or_sqm else 'config'
        if kind == F_RVMAT:
            return 'rapify'
        if kind == F_MISSION_SQM:
            return 'copy' if s.B_no_binarise_cpp_or_sqm else 'rapify'    # compiled by pbo_Make
        if kind == F_CFG:
            return 'copy' if name == 'roadslib.cfg' else 'ignore'
        if kind in (F_WSS, F_WAV) and s.m_convert_to_ogg:
            return 'ignore'
        if kind in (F_RTM, F_P3D, F_WRP):
            engine, method = {F_RTM: ('DeRtm', 'rtm_UnBinarised'), F_P3D: ('DeP3d', 'p3d_UnBinarised'),
                              F_WRP: ('DeWrp', 'wrp_UnBinarised')}[kind]
            state = self._unbinarised(engine, method, src)
            return 'faulty' if state == -1 else 'binarize' if state else 'copy'
        if name.endswith('.obf') or name in _PROPERTIES_FILES:
            return 'ignore'
        return 'copy'

    def plan(self, source: Optional[str] = None) -> BuildPlan:
        """Dry run: discover the jobs, run the scan and classify every file the way
        :meth:`build` would, and say what would happen -- without creating, changing or
        deleting anything (no temp folder, no log, no external program, no rename).  The
        engines are only asked to read."""
        self.result = BuildResult()
        plan = BuildPlan()
        if source is not None:
            self.set_source(source, use_folder_name_as_label=not self.settings.m_pbo_name)
        s = self.settings
        self.dry_run = True
        previous = None
        try:
            if not self.tools_ok and not self.locate_tools():
                plan.blockers.append("Bohemia's tools for this engine were not found")
            if not self.check_project_drive():
                plan.blockers.append('the project drive %s does not exist' % self.root)
                return plan
            wanted_signature = bool(s.m_sign)
            self.sync_option_constraints()
            if wanted_signature and not s.m_sign:
                plan.notes.append('signing is off: %s or dsSignFile is missing' % s.fs_privatekey)
            previous = self._enter_project_drive()
            self.future_limit = time.time() + 86400
            self._jobs = []
            self._reset_job_state()
            if s.m_sign:
                bikey = os.path.splitext(s.fs_privatekey)[0] + '.bikey'
                if os.path.isfile(bikey):
                    plan.notes.append('%s is copied to %s' % (bikey, os.path.join(s.fs_target_mod, 'keys')))
                else:
                    plan.blockers.append('there is no %s to copy to the mod folder' % bikey)
            if not self.check_mod_cpp():
                plan.blockers.append('mod.cpp has errors')
            if not self.load_excludes():
                plan.blockers.append('the exclude lists cannot be loaded')
                return plan
            try:
                rel = self._rel(s.fs_primary_fs_source_folder)
            except ValueError as error:
                plan.blockers.append(str(error))
                return plan
            label = s.m_pbo_name
            self.rename_output = bool(label) and label != os.path.basename(
                s.fs_primary_fs_source_folder.rstrip('\\/'))
            found = self.build_job_list(rel)
            if found in (0, -1):
                plan.blockers.append('no configs or missions found in project folder(s)' if not found
                                     else 'cannot create joblist from %s' % rel)
                return plan
            if self.rename_output and len(self._jobs) > 1:
                plan.blockers.append('you cannot rename multiple pbos')
            ordered = ([j for j in self._jobs if j.type != JOB_WRP]
                       + [j for j in self._jobs if j.type == JOB_WRP])
            for job in ordered:
                plan.jobs.append(self._plan_job(job))
            self.result.jobs = list(self._jobs)
            return plan
        finally:
            self._call('Rapify', 'Close', 'closing the config', None)
            self._leave_project_drive(previous)
            self.dry_run = False
            plan.ok = not plan.blockers and not any(job.blockers for job in plan.jobs)

    def _plan_job(self, job: Job) -> JobPlan:
        s = self.settings
        self._reset_job_state_for(job)
        self.set_log_names(job.path)
        source = self._abs(job.path)
        self.job_temp = temp = self._temp_of(job.path)
        outdir = os.path.join(s.fs_target_mod, _OUTPUT_SUBFOLDER.get(job.type, 'addons'))
        name = s.m_pbo_name if self.rename_output else job.name
        plan = JobPlan(path=job.path, type=job.type, source=source, temp=temp,
                       pbo=os.path.join(outdir, name + '.pbo'), prefix=job.path.lstrip('\\'))
        self.say('Planning %s...\n', job.path)

        self.newest_cfg_date = 0.0
        if not self.scan_model_cfgs(source):
            plan.blockers.append('the model.cfg scan stops the build (see the messages above)')
        first_command = len(self.result.commands)
        scanned = self.scan_source(source)
        if scanned == -1:
            plan.blockers.append('the file scan stops the build: preprocessing files produced an error')
        elif scanned == 2:
            plan.notes.append('%s must be built into temp first (another addon is queued)'
                              % self.required_p3d)
        plan.commands.extend(self.result.commands[first_command:])     # texture conversions

        self._plan_walk(source, plan)
        for kind in ('copied', 'rapified', 'configs', 'binarized', 'ignored'):
            getattr(plan, kind).sort(key=str.lower)

        needs_binarize = bool(plan.binarized)
        self.has_mlod = self.has_mlod or any(f.lower().endswith('.p3d') for f in plan.binarized)
        wrps = [f for f in plan.binarized if f.lower().endswith('.wrp')]
        self.has_unbinarised_wrp = self.has_unbinarised_wrp or bool(wrps)
        self.staging = bool(self.extras.stage_binarize) and needs_binarize
        from_temp = needs_binarize or self.extras.pack_from_temp
        plan.packed_from = temp if from_temp else source
        plan.stage = self._stage_of(job.path) if self.staging else ''
        if from_temp and (self.has_unbinarised_wrp or self.has_binarised_wrp) and self.has_mission_sqm:
            if self.warn_or_error(WARN_CUTSCENES_EXIST,
                                  "Make a separate pbo for wrp cutscenes. Otherwise you condemn this "
                                  "map to only work with this engine's 'units'\n"):
                plan.blockers.append('a mission.sqm beside a wrp: the cutscenes warning is set to '
                                     'be an error')
        for wrp in wrps:
            if s.B_no_binarise_cpp_or_sqm:
                plan.blockers.append('unbinarised config not allowed for unbinarised wrp')
            status = self.build_land_class_list(os.path.join(source, wrp))
            if status == 2:
                plan.notes.append('%s must be built into temp first' % self.required_p3d)
            elif status:
                plan.blockers.append('%s: the models the terrain places are not all there' % wrp)
            elif self.land_classes_skipped:
                plan.notes.append('%s: its objects cannot be read; binarize runs without the '
                                  'land-class step' % wrp)
            else:
                plan.notes.append('%s: %d land_ class(es) are added to the config binarize reads'
                                  % (wrp, len(self.land_class_p3ds)))
                if self.foreign_models:
                    plan.notes.append('%s places %d unbinarised model(s) of other addons; binarize '
                                      'reads them from the project drive'
                                      % (wrp, len(self.foreign_models)))
        plan.unreadable_models = {version: len(paths)
                                  for version, paths in sorted(self.unreadable_models.items())}
        if needs_binarize:
            if not self.staging:
                hidden = len(plan.configs) + sum(
                    1 for f in plan.copied if file_is(f) in (F_P3D, F_RTM, F_WRP))
                plan.notes.append('%d file(s) in the source folder are renamed to *.ignore while '
                                  'binarize runs, and config.bin is written beside each config.cpp'
                                  % hidden)
            plan.commands.append(self.binarize_command(plan.stage or source, temp))
        if self.extras.pbo_properties:
            plan.notes.append('extra pbo properties: ' + ', '.join(self.extras.pbo_properties))
        if any(f.lower().endswith(('.paa', '.pac')) for f in plan.copied):
            plan.notes.append('texHeaders.bin is made by pbo_Make from the textures in the pbo')
        if s.m_sign:
            plan.commands.append(self.sign_command(plan.pbo))
        self.staging = False
        return plan

    def _plan_walk(self, folder: str, plan: JobPlan, is_subdir: bool = False) -> None:
        def exclude(key: str, rel: str, count: int) -> None:
            plan.excluded.setdefault(key, []).append(rel)
            plan.excluded_files += count

        entries = self._listdir(folder)
        if entries is None:
            plan.blockers.append('cannot list %s' % folder)
            return
        for entry in entries:
            rel = self._job_rel(entry.path)
            if entry.is_dir():
                pattern = self.path_excluded(entry.path, is_dir=True)
                token = None if pattern else self.csv_excluded(entry.name)
                if entry.name.lower() == 'source' and not pattern:
                    key = "'source' folders are never packed"
                elif pattern:
                    key = '%s  [exclude file]' % pattern
                elif token:
                    key = '%s  [exclude_from_pbo]' % token
                else:
                    self._plan_walk(entry.path, plan, True)
                    continue
                exclude(key, rel + '\\', sum(len(files) for _b, _d, files in os.walk(entry.path)))
                continue
            pattern = self.path_excluded(entry.path)
            if pattern:
                exclude('%s  [exclude file]' % pattern, rel, 1)
                continue
            if entry.name.lower() in _PROPERTIES_FILES:
                plan.ignored.append(rel)                # read by pbo_Make, never stored
                continue
            action = self.classify_source_file(entry.path)
            if action == 'faulty':
                plan.blockers.append('%s: file is missing or faulty' % rel)
                continue
            if action == 'ignore':
                plan.ignored.append(rel)
                continue
            token = self.csv_excluded(entry.name)
            if token:
                exclude('%s  [exclude_from_pbo]' % token, rel, 1)
                continue
            {'copy': plan.copied, 'rapify': plan.rapified, 'config': plan.configs,
             'binarize': plan.binarized}[action].append(rel)


# ---------------------------------------------------------------------------
# command line
# ---------------------------------------------------------------------------

USAGE = (
    'syntax:[+-options[...]] \\Source\\Folder  [more_option(s)[...]]\n'
    '+|-? or -syntax, show syntax and options\n'
    "+/-$ do/don't allow no prefix for pbo\n"
    "+/-@ do/don't allow cfpatches renaming\n"
    '-A Remove appid (deprecated)\n'
    '+A=123 set appid (deprecated\n'
    "+/-B=Do/Don't binarise sqm or cpp\n"
    "+/-C Clear/Don't clear temp\\project folder\n"
    "+/-D Do/Don't delete png after processing\n"
    '+|-E=whatever. Engine is arrowhead arma3 or dayz\n'
    "+/-F disabled: was (don't)rebuild required addons\n"
    "+/-G=Do/Don't convert wav/wss to ogg.\n"
    '+/-H=Disable/Enable png conversion. (Dayz only)\n'
    '+I=some\\folder see wrp config documentation\n'
    '-I turn off\n'
    "+/-J Do/Don't Automake stale pbos (wrp only)\n"
    '+/-K enable/disable signing\n'
    '+K=whatever.bikey  use this key\n'
    "+|-L=label for pbo's name. (folder name by default)\n"
    '+|-M=SomeFolder mod output\n'
    '+/-N Noisy to log on/off\n'
    '+/-!\n'
    '+/-O Obfuscate on/off (same as !)\n'
    '+|-P do not pause\n'
    '+|-R Restore original settings after this session\n'
    '+/-S deprecated\n'
    "+/-T do/don't truncate (shrink) p3d. Dayz only\n"
    '+/-W=warnings are errors on/off\n'
    '+|-X=exclude from pbo:comma,separated,list (else use the config files)\n'
    "+/-Z do/don't compress (else use the config files)\n"
    '+|-Z= exclude from compression:comma,separated,list \n'
)

#: the options of :class:`Extras` and the dry run; printed after USAGE
EXTRA_USAGE = (
    'bisbox options:\n'
    '--exclude-file=FILE also leave out what this list names: one wildcard per line,\n'
    '                    ; comments, matched against the path below the addon and the name\n'
    '--stage             binarize reads a stage folder of hard links under temp; nothing in\n'
    '                    the source folder is renamed or written (--no-stage: off, default)\n'
    '--strict            stop on a binarised p3d or a wrp an engine cannot read\n'
    '                    (--tolerant: copy it unchecked / skip the land classes, default)\n'
    '--property=N=V      extra pbo header property, eg --property="product=dayz ugc"\n'
    '--no-required-addons a wrp may place unbinarised models of other addons: binarize reads\n'
    '                    them from the project drive, their addon is not built first\n'
    '--plan              dry run: say what would be done, change nothing (--plan=full lists\n'
    '                    every file)\n'
) + bbconfig.OPTIONS_USAGE

# the rest of an option's long name, skipped when present ("-Noisy", "+Clean", ...)
_LONG_TAIL = {'O': 'bfuscate', '!': 'bfuscate', 'A': 'ppid', 'B': 'inarise', 'C': 'lean',
              'E': 'ngine', 'I': 'sland', 'K': 'ey', 'L': 'abel', 'M': 'od', 'N': 'oisy',
              'R': 'estore', 'T': 'runcate', 'W': 'arnings'}
_ENGINE_BY_NAME = {'arrowhead': ENGINE_ARROWHEAD, 'arma3': ENGINE_ARMA3, 'dayz': ENGINE_DAYZ,
                   'dayzsa': ENGINE_DAYZ}


class CommandLineError(Exception):
    """Bad parameters; ``show_usage`` says whether the syntax text follows the message."""

    def __init__(self, message: str, show_usage: bool = False) -> None:
        super().__init__(message)
        self.show_usage = show_usage


@dataclass
class CommandLine:
    settings: Settings
    source: str = ''
    label_given: bool = False
    pause: bool = True
    restore_settings: bool = False
    messages: List[str] = field(default_factory=list)
    extras: Extras = field(default_factory=Extras)
    plan: str = ''            # '' build, 'summary' or 'full': dry run
    config_file: str = ''     # --config=FILE
    no_config: bool = False   # --no-config
    #: check name -> 'off', 'warn' or 'error': --ignore, --warn, --error (and, from
    #: read_command_line, the [warnings] tables under them)
    warnings: Dict[str, str] = field(default_factory=dict)


def _parse_extra_option(arg: str, cmd: CommandLine, check_paths: bool) -> None:
    """One ``--name[=value]`` argument: the options of :data:`EXTRA_USAGE`."""
    name, has_value, value = arg[2:].partition('=')
    name = name.lower()
    extras = cmd.extras

    def flag() -> None:
        if has_value:
            raise CommandLineError('--%s takes no value\n' % name)

    if name == 'exclude-file':
        if not value:
            raise CommandLineError('--exclude-file=FILE needs a file name\n')
        if check_paths and not os.path.isfile(value):
            raise CommandLineError("exclude file '%s' does not exist\n" % value)
        extras.exclude_file = value
    elif name in ('stage', 'no-stage'):
        flag()
        extras.stage_binarize = int(name == 'stage')
    elif name in ('strict', 'tolerant'):
        flag()
        extras.tolerate_unreadable = int(name == 'tolerant')
    elif name in ('no-required-addons', 'required-addons'):
        flag()
        extras.skip_required_addons = int(name == 'no-required-addons')
    elif name == 'property':
        prop_name, sep, prop_value = value.partition('=')
        if not sep or not prop_name.strip() or '=' in prop_value:
            raise CommandLineError('--property=NAME=VALUE is wanted\n')
        extras.pbo_properties.append('%s=%s' % (prop_name.strip(), prop_value.strip()))
    elif name == 'config':
        if not value:
            raise CommandLineError('--config=FILE needs a file name\n')
        if check_paths and not os.path.isfile(value):
            raise CommandLineError("config file '%s' does not exist\n" % value)
        cmd.config_file, cmd.no_config = value, False
    elif name == 'no-config':
        flag()
        cmd.config_file, cmd.no_config = '', True
    elif name in ('warn', 'error', 'ignore'):
        try:
            cmd.warnings.update(bbconfig.parse_warning_names(
                value, 'off' if name == 'ignore' else name))
        except bbconfig.ConfigError as error:
            raise CommandLineError('--%s: %s\n' % (name, error)) from None
    elif name == 'plan':
        if value.lower() not in ('', 'full', 'summary'):
            raise CommandLineError('--plan or --plan=full is wanted\n')
        cmd.plan = value.lower() or 'summary'
    else:
        raise CommandLineError('unknown option --%s' % name, True)


def parse_command_line(argv: Sequence[str], settings: Optional[Settings] = None,
                       check_paths: bool = True, extras: Optional[Extras] = None) -> CommandLine:
    """Apply ``[+-]options`` to a copy of ``settings`` and pick up the source
    folder.  Several option letters may share one argument; an option taking ``=value``
    swallows the rest of its argument (E and M stop at a comma).

    Arguments starting with ``--`` are bisbox's own (:data:`EXTRA_USAGE`); there is no
    option letter ``-``, so they cannot be mistaken for one of the letter options."""
    s = settings.copy() if settings is not None else Settings()
    cmd = CommandLine(settings=s)
    if extras is not None:
        cmd.extras = extras.copy()
    for arg in argv:
        if not arg:
            continue
        if arg.startswith('--'):
            _parse_extra_option(arg, cmd, check_paths)
            continue
        sign = arg[0]
        if sign not in '+-':
            if cmd.source:
                raise CommandLineError(' %s a cmdline source folder has already been specified(%s)\n'
                                       % (arg, cmd.source))
            if check_paths:
                if not os.path.splitdrive(arg)[0]:
                    raise CommandLineError('a cmdline source folder must contain drive:\\ spec\n')
                if not os.path.basename(arg):
                    raise CommandLineError('no source folder in cmdline\n')
            cmd.source = arg
            continue
        on = sign == '+'
        rest = arg[1:]
        if not rest:
            raise CommandLineError('unknown option %s' % '', True)
        while rest:
            letter, rest = rest[0].upper(), rest[1:]

            def unknown() -> CommandLineError:
                return CommandLineError('unknown option %s' % letter, True)

            if letter == 'W' and (rest.startswith('=') or rest[:8].lower() == 'orkspace'):
                raise unknown()
            tail = _LONG_TAIL.get(letter)
            if tail and rest[:len(tail)].lower() == tail:
                rest = rest[len(tail):]

            def value(optional: bool = False, comma: bool = False) -> Optional[str]:
                nonlocal rest
                if not rest.startswith('='):
                    if optional and not rest:
                        return None
                    raise unknown()
                text, rest = rest[1:], ''
                if comma and ',' in text:
                    text, rest = text.split(',', 1)
                return text

            if letter in ('!', 'O'):
                s.m_obfuscate = int(on)
            elif letter == '$':
                s.m_no_prefix = int(on)
            elif letter == '?':
                raise CommandLineError('', True)
            elif letter == '@':
                s.m_rename_cfgpatches = int(on)
            elif letter == 'A':
                cmd.messages.append('+/-A is deprecated.')
                s.m_appID = value() if on else ''
            elif letter == 'B':
                s.B_no_binarise_cpp_or_sqm = int(not on)
            elif letter == 'C':
                s.m_clean = int(on)
            elif letter in ('D', 'F', 'Q', 'T'):
                pass                                    # accepted, no effect
            elif letter == 'E':
                name = value(comma=True)
                if name.lower() not in _ENGINE_BY_NAME:
                    raise unknown()
                s.m_engine = _ENGINE_BY_NAME[name.lower()]
            elif letter == 'G':
                s.m_convert_to_ogg = int(on)
            elif letter == 'H':
                if s.m_engine != ENGINE_DAYZ:
                    raise CommandLineError('this is not a dayz engine\n')
                s.m_disable_png_conversion = int(on)
            elif letter == 'I':
                s.fs_island_config = value() if on else ''
            elif letter == 'J':
                s.m_automake_pbos = int(on)
            elif letter == 'K':
                s.m_sign = int(on)
                if on and rest:
                    key = value()
                    if check_paths and not os.path.isfile(key):
                        raise CommandLineError('no such privatekey exists\n')
                    s.fs_privatekey = key
            elif letter == 'L':
                s.m_pbo_name = value()
                cmd.label_given = True
            elif letter == 'M':
                mod = value(comma=True)
                if check_paths and not os.path.isdir(mod):
                    raise CommandLineError("mod folder '%s' does not exist\n" % mod)
                s.fs_target_mod = mod
            elif letter == 'N':
                s.m_noisy = int(on)
            elif letter == 'P':
                cmd.pause = False
            elif letter == 'R':
                cmd.restore_settings = True
            elif letter == 'S':
                raise CommandLineError('Stop is no longer supported\n')
            elif letter == 'W':
                s.m_warnings = int(on)
            elif letter == 'X':
                s.exclude_from_pbo = value()
            elif letter == 'Z':
                if rest.startswith('='):
                    s.m_compress = 1
                    s.wildcard_exclude_from_compression = value()
                else:
                    s.m_compress = int(on)
            else:
                raise unknown()
    if not cmd.source:
        raise CommandLineError('no sourcefolder specified\n', True)
    return cmd


def _config_arguments(argv: Sequence[str]) -> Tuple[str, str, bool]:
    """(source folder, --config file, --no-config) of a command line, read ahead of the real
    parse: they decide which config files give that parse its starting values."""
    source, config_file, no_config = '', '', False
    for arg in argv:
        if arg.startswith('--'):
            name, _, value = arg[2:].partition('=')
            if name.lower() == 'config' and value:
                config_file, no_config = value, False
            elif name.lower() == 'no-config':
                config_file, no_config = '', True
        elif arg and arg[0] not in '+-' and not source:
            source = arg
    return source, config_file, no_config


def read_command_line(argv: Sequence[str], check_paths: bool = True,
                      extras: Optional[Extras] = None) -> CommandLine:
    """The command line on top of the config files: built-in defaults, then the user file,
    then the ``bisbox.toml`` of the source folder, then ``argv``; ``warnings`` of the result
    is the ``[warnings]`` tables with ``--warn``, ``--error`` and ``--ignore`` on top.  Raises
    :class:`bisbox.config.ConfigError` for a bad config file."""
    settings, extras = Settings(), extras.copy() if extras is not None else Extras()
    source, config_file, no_config = _config_arguments(argv)
    config = bbconfig.load(start=source or None, explicit=config_file or None,
                           use_files=not no_config)
    apply_config(config, settings, extras)
    cmd = parse_command_line(argv, settings, check_paths=check_paths, extras=extras)
    cmd.warnings = {**config.warnings, **cmd.warnings}
    return cmd


def format_plan(plan: BuildPlan, full: bool = False, sample: int = 8) -> str:
    """The text of a :class:`BuildPlan`: per job the paths, the counts, the exclusions by
    pattern, the command lines and what would stop the build.  ``full`` lists every file;
    otherwise each list shows its first ``sample`` entries."""
    kinds = {JOB_ADDON: 'addon', JOB_MISSION: 'mission', JOB_CAMPAIGN: 'campaign',
             JOB_WRP: 'terrain addon'}
    lines: List[str] = []

    def listing(title: str, items: List[str]) -> None:
        lines.append('  %-34s %6d' % (title, len(items)))
        shown = items if full else items[:sample]
        lines.extend('      ' + item for item in shown)
        if len(items) > len(shown):
            lines.append('      ... %d more (--plan=full lists them all)' % (len(items) - len(shown)))

    for job in plan.jobs:
        lines.append('=== plan for %s (%s) ===' % (job.path, kinds.get(job.type, '?')))
        lines.append('  source       %s' % job.source)
        lines.append('  packed from  %s%s' % (job.packed_from,
                                              '' if job.packed_from == job.source else '  (temp copy)'))
        if job.stage:
            lines.append('  stage        %s  (hard links for binarize)' % job.stage)
        lines.append('  pbo          %s' % job.pbo)
        lines.append('  prefix       %s' % job.prefix)
        listing('copied as they are', job.copied)
        listing('rapified (rvmat, mission.sqm)', job.rapified)
        listing('config.cpp -> config.bin', job.configs)
        listing('sent to binarize', job.binarized)
        listing('ignored (never packed)', job.ignored)
        lines.append('  %-34s %6d file(s)' % ('excluded', job.excluded_files))
        for key in sorted(job.excluded, key=str.lower):
            items = job.excluded[key]
            folders = [item for item in items if item.endswith('\\')]
            lines.append('    %-44s %5d entr%s%s' % (
                key, len(items), 'y' if len(items) == 1 else 'ies',
                '  (folders: %s)' % ', '.join(folders[:4]) if folders else ''))
            if full:
                lines.extend('      ' + item for item in items)
        for version, count in job.unreadable_models.items():
            lines.append('  %d binarised model(s) of ODOL version %d are unreadable for the p3d engine: '
                         'copied unchecked' % (count, version))
        lines.append('  external commands: %d' % len(job.commands))
        lines.extend('    ' + command for command in job.commands)
        lines.extend('  note: ' + note for note in job.notes)
        lines.extend('  WOULD STOP: ' + blocker for blocker in job.blockers)
    lines.extend('note: ' + note for note in plan.notes)
    lines.extend('WOULD STOP: ' + blocker for blocker in plan.blockers)
    lines.append('plan: %s; nothing was created, changed or deleted'
                 % ('the build would go ahead' if plan.ok else 'the build would stop'))
    return '\n'.join(lines) + '\n'


def main(argv: Optional[Sequence[str]] = None, **project_args: Any) -> int:
    """The pboProject command line.  Exit code 0: every pbo was made; 1: bad parameters,
    missing tools or a failed build.  Keyword arguments go to :class:`PboProject`."""
    args = list(sys.argv[1:] if argv is None else argv)
    out = project_args.get('out') or sys.stdout
    settings = project_args.pop('settings', None)
    extras = project_args.pop('extras', None)
    check_paths = project_args.pop('check_paths', True)
    try:
        if settings is None:
            cmd = read_command_line(args, check_paths=check_paths, extras=extras)
        else:
            cmd = parse_command_line(args, settings, check_paths=check_paths, extras=extras)
    except bbconfig.ConfigError as error:
        out.write('%s\n' % error)
        return 1
    except CommandLineError as error:
        if str(error):
            out.write(str(error).rstrip('\n') + '\n')
        if error.show_usage:
            out.write(USAGE)
            out.write(EXTRA_USAGE)
        out.write('\nCommand line params are probably bad. See documentation for syntax\n')
        return 1
    for message in cmd.messages:
        out.write(message + '\n')
    if settings is None or cmd.warnings:
        # what every engine of this run reports and stops on (an explicit ``settings``
        # means no config files: then only the command line's own choices count)
        bbconfig.set_active_warnings(cmd.warnings)
    project = PboProject(settings=cmd.settings, extras=cmd.extras, **project_args)
    project.set_source(cmd.source, use_folder_name_as_label=not cmd.label_given)
    if cmd.plan:
        plan = project.plan()
        out.write(format_plan(plan, full=cmd.plan == 'full'))
        return 0 if plan.ok else 1
    code = project.build()
    if cmd.pause and sys.stdin is not None and sys.stdin.isatty() and sys.stdout.isatty():
        out.write('press the ANY key\n')
        try:
            sys.stdin.readline()
        except (OSError, KeyboardInterrupt):
            pass
    return code


if __name__ == '__main__':
    sys.exit(main())
