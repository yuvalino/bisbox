"""pboProject pipeline: options, settings, stage order and external command lines.

The engines and the external-tool runner are faked, so nothing here depends on the
state of bisbox.depbo or on Bohemia's tools being installed.
"""

import dataclasses
import io
import os

import pytest

from bisbox.tools import pboproject as pp
from bisbox.tools.pboproject import Extras, PathExcludes, PboProject, Settings, parse_command_line


# ---------------------------------------------------------------------------
# fakes
# ---------------------------------------------------------------------------

class FakeRap:
    def __init__(self, log):
        self.log = log

    def rap_get_standard_options(self, a, b):
        return 0x11 if b else 0x1011

    def rap_CreateMeta(self, path, options, callback):
        self.log.append(('rap_CreateMeta', os.path.basename(path), options))
        return 0

    def rap_Output(self, path, mode):
        self.log.append(('rap_Output', os.path.basename(path), mode))
        with open(path, 'wb') as handle:
            handle.write(b'\0raP')
        return 0

    def rap_test_model_cfg(self, path, flags, callback):
        self.log.append(('rap_test_model_cfg', os.path.basename(path), flags))
        return True

    def ErrorString(self, code):
        return 'rap error %d' % code

    def Close(self):
        self.log.append(('Close',))


class FakeP3d:
    def __init__(self, log, references=()):
        self.log = log
        self.references = list(references)
        self.path = None

    def p3d_Open(self, path, options, callback):
        self.log.append(('p3d_Open', os.path.basename(path), options))
        self.path = path
        return 0

    def _mlod(self, path):
        with open(path, 'rb') as handle:
            return handle.read(4) == b'MLOD'

    def p3d_IsMlod(self):
        return self._mlod(self.path)

    def p3d_UnBinarised(self, path):
        return 1 if self._mlod(path) else 0

    def p3d_GetAsciizFilenames(self, flags):
        if flags & 1:
            self._pending = list(self.references)
        return self._pending.pop(0) if self._pending else None

    def ErrorString(self, code):
        return 'p3d error %d' % code


class FakePbo:
    def __init__(self, log):
        self.log = log

    def pbo_exclude_from_pbo_list(self):
        return pp.DEFAULT_EXCLUDE_FROM_PBO

    def pbo_ignore_compression_csv(self):
        return '*.paa,*.ogg'

    def pbo_Make(self, folder, options, callback, prefix, dest_dir, no_compress, exclude):
        self.log.append(('pbo_Make', folder, options, prefix, dest_dir, no_compress, exclude))
        with open(os.path.join(dest_dir, os.path.basename(folder) + '.pbo'), 'wb') as handle:
            handle.write(b'\0sreV')
        return 0

    def ErrorString(self, code):
        return 'pbo error %d' % code


class FakeWrp:
    def wrp_UnBinarised(self, path):
        with open(path, 'rb') as handle:
            return 0 if handle.read(4) == b'OPRW' else 1


class FakeTools:
    NAMES = ['binarize.exe', 'DSSignFile.exe', 'ImageToPAA.exe', 'DSCreateKey.exe', 'binarize_x64.exe']

    def __init__(self, log):
        self.log = log

    def bt_get_exe_path(self, which):
        self.log.append(('bt_get_exe_path', which))
        return 'T:\\tools\\' + self.NAMES[which & 0xFF]


class FakeFlags:
    def __init__(self):
        self.warnings, self.errors = pp.DEFAULT_WARNING_MASK, pp.DEFAULT_ERROR_MASK

    def get_warnings_errors_or_both(self, which):
        return (self.warnings if which & 1 else 0) | (self.errors if which & 2 else 0)

    def set_error_flag(self, flag):
        self.errors |= flag


class FakeDLL:
    def __init__(self, references=()):
        self.log = []
        self.rap, self.p3d = FakeRap(self.log), FakeP3d(self.log, references)
        self.pbo, self.tools, self.flags = FakePbo(self.log), FakeTools(self.log), FakeFlags()

    def dll_GetRap(self):
        return self.rap

    def dll_GetDeP3d(self):
        return self.p3d

    def dll_GetDePbo(self):
        return self.pbo

    def dll_GetDeWrp(self):
        return FakeWrp()

    def dll_GetBisTools(self):
        return self.tools

    def dll_get_warnings_and_errors(self):
        return self.flags

    def is_subscriber(self):
        return False

    def calls(self, name):
        return [c for c in self.log if c[0] == name]


class FakeRunner:
    """Stands in for binarize.exe / DSSignFile.exe / ImageToPAA / Striplog.bat."""

    def __init__(self, bin_output='all good\n', status=0):
        self.calls = []
        self.bin_output, self.status = bin_output, status

    def __call__(self, command, log=None, mode=0, cwd=None):
        self.calls.append((command, log, mode, cwd))
        tool = command.lower().split(' -')[0].split('"')[0]
        if 'binarize' in tool:
            if log:
                with open(log, 'a') as handle:
                    handle.write(self.bin_output)
            src, dst = [p for p in command.split('"') if p.strip()][-2:]
            for name in os.listdir(src):
                if name.endswith('.p3d'):
                    with open(os.path.join(dst, name), 'wb') as handle:
                        handle.write(b'ODOL')
            return self.status
        if 'imagetopaa' in tool:
            open(command.split('"')[3], 'wb').close()
        if 'dssignfile' in tool:
            key, pbo = command.split('"')[1], command.split('"')[3]
            open('%s.%s.bisign' % (pbo, os.path.splitext(os.path.basename(key))[0]), 'wb').close()
        return 0


def write(path, data=b''):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, 'wb') as handle:
        handle.write(data if isinstance(data, bytes) else data.encode())


@pytest.fixture
def tree(tmp_path):
    """A project drive with one addon holding an MLOD model, a mod folder and a key pair."""
    root = str(tmp_path / 'P')
    addon = os.path.join(root, 'my', 'addon')
    write(os.path.join(addon, 'config.cpp'), 'class CfgPatches { class my_addon {}; };')
    write(os.path.join(addon, 'model.p3d'), b'MLOD....')
    write(os.path.join(addon, 'model.cfg'), 'class CfgSkeletons {};')
    write(os.path.join(addon, 'data', 'thing.rvmat'), 'ambient[]={1,1,1,1};')
    write(os.path.join(addon, 'data', 'thing_co.paa'), b'paa')
    write(os.path.join(addon, 'scripts', 'init.sqf'), 'hint "x";')
    write(os.path.join(root, 'keys', 'me.biprivatekey'), b'k')
    write(os.path.join(root, 'keys', 'me.bikey'), b'k')
    os.makedirs(os.path.join(root, '@mod'))
    return root, addon


def project(root, dll=None, runner=None, **overrides):
    values = {'fs_target_mod': os.path.join(root, '@mod'),
              'fs_privatekey': os.path.join(root, 'keys', 'me.biprivatekey')}
    values.update(overrides)
    return PboProject(settings=Settings(), overrides=values, dll=dll or FakeDLL(),
                      runner=runner or FakeRunner(), project_root=root, out=io.StringIO())


# ---------------------------------------------------------------------------
# settings
# ---------------------------------------------------------------------------

def test_settings_defaults_match_the_registry_table():
    settings = Settings()
    fields = [f.name for f in dataclasses.fields(Settings)]
    assert fields == [name for name, _type, _default in pp.SETTINGS_SPEC]
    for name, kind, default in pp.SETTINGS_SPEC:
        assert getattr(settings, name) == default and isinstance(default, kind)
    assert len(pp.SETTINGS_SPEC) == 35
    assert settings.m_engine == pp.ENGINE_ARMA3
    assert settings.drive_temp_folder == 'temp' and settings.prj_Pdrive == 'P:\\'
    assert settings.m_warnings == 1 and settings.m_sign == 0 and settings.m_clean == 0
    assert settings.m_strip_binlog == 1 and settings.flg_ignore_bis_p3ds == 1
    assert not hasattr(pp, 'REGISTRY_KEY') and not hasattr(Settings, 'from_registry')


def test_settings_dict_override():
    settings = Settings().update({'m_sign': True, 'm_appID': 107410})
    assert settings.m_sign == 1 and settings.m_appID == '107410'
    with pytest.raises(KeyError):
        Settings().update({'no_such_setting': 1})


# ---------------------------------------------------------------------------
# command line
# ---------------------------------------------------------------------------

def parse(*args, **kwargs):
    return parse_command_line(args, kwargs.pop('settings', Settings()), check_paths=False)


def test_options_toggle_settings():
    cmd = parse('+C', '-W', '+N', '+K', '+$', '+@', '+O', '+G', '-J', '-B', '+Z', 'P:\\my\\addon', '-P')
    s = cmd.settings
    assert cmd.source == 'P:\\my\\addon' and cmd.pause is False
    assert (s.m_clean, s.m_warnings, s.m_noisy, s.m_sign) == (1, 0, 1, 1)
    assert (s.m_no_prefix, s.m_rename_cfgpatches, s.m_obfuscate) == (1, 1, 1)
    assert (s.m_convert_to_ogg, s.m_automake_pbos, s.m_compress) == (1, 0, 1)
    assert s.B_no_binarise_cpp_or_sqm == 1          # -B = don't binarise
    assert parse('+B', 'P:\\a').settings.B_no_binarise_cpp_or_sqm == 0


def test_options_are_case_insensitive_and_combine_in_one_argument():
    cmd = parse('-pn', '+ck', 'P:\\a')
    assert cmd.pause is False
    assert (cmd.settings.m_noisy, cmd.settings.m_clean, cmd.settings.m_sign) == (0, 1, 1)
    long_names = parse('+Noisy', '+Clean', '-Warnings', '+Obfuscate', '-Restore', 'P:\\a')
    assert long_names.settings.m_noisy == 1 and long_names.settings.m_clean == 1
    assert long_names.settings.m_warnings == 0 and long_names.settings.m_obfuscate == 1
    assert long_names.restore_settings is True


def test_options_with_values():
    cmd = parse('+Engine=dayz', '+M=P:\\@mod', '+L=nice_name', '+I=my\\island', '+A=221100',
                '+X=*.txt,*.bak', '+Z=*.ogg', '+K=P:\\k.biprivatekey', '+H', 'P:\\a')
    s = cmd.settings
    assert s.m_engine == pp.ENGINE_DAYZ and s.fs_target_mod == 'P:\\@mod'
    assert s.m_pbo_name == 'nice_name' and cmd.label_given
    assert s.fs_island_config == 'my\\island' and s.m_appID == '221100'
    assert s.exclude_from_pbo == '*.txt,*.bak'
    assert s.wildcard_exclude_from_compression == '*.ogg' and s.m_compress == 1
    assert s.m_sign == 1 and s.fs_privatekey == 'P:\\k.biprivatekey'
    assert s.m_disable_png_conversion == 1
    assert cmd.messages == ['+/-A is deprecated.']
    # E and M stop at a comma, more option letters may follow
    assert parse('+E=arrowhead,N', 'P:\\a').settings.m_noisy == 1
    assert parse('-I', 'P:\\a', settings=Settings(fs_island_config='x')).settings.fs_island_config == ''


@pytest.mark.parametrize('args, text, usage', [
    (['-?'], '', True),
    (['+Y', 'P:\\a'], 'unknown option Y', True),
    (['+E=quake', 'P:\\a'], 'unknown option E', True),
    (['+L', 'P:\\a'], 'unknown option L', True),
    (['-W=1', 'P:\\a'], 'unknown option W', True),
    (['+N'], 'no sourcefolder specified', True),
    (['+S', 'P:\\a'], 'Stop is no longer supported', False),
    (['+H', 'P:\\a'], 'this is not a dayz engine', False),
    (['P:\\a', 'P:\\b'], 'already been specified', False),
])
def test_bad_parameters(args, text, usage):
    with pytest.raises(pp.CommandLineError) as error:
        parse(*args)
    assert text in str(error.value) and error.value.show_usage is usage


def test_main_prints_usage_and_fails():
    out = io.StringIO()
    assert pp.main(['-?'], out=out, settings=Settings()) == 1
    text = out.getvalue()
    assert text.startswith('syntax:[+-options[...]] \\Source\\Folder')
    assert "+/-C Clear/Don't clear temp\\project folder" in text
    assert len(pp.USAGE.splitlines()) == 31
    assert 'Command line params are probably bad' in text


def test_main_runs_a_build(tree):
    root, addon = tree
    dll, runner, out = FakeDLL(), FakeRunner(), io.StringIO()
    code = pp.main(['+K=' + os.path.join(root, 'keys', 'me.biprivatekey'), '-P',
                    '+M=' + os.path.join(root, '@mod'), addon],
                   settings=Settings(), dll=dll, runner=runner, project_root=root, out=out)
    assert code == 0, out.getvalue()
    assert os.path.isfile(os.path.join(root, '@mod', 'addons', 'addon.pbo'))


# ---------------------------------------------------------------------------
# the pipeline
# ---------------------------------------------------------------------------

def test_stage_sequence_for_an_addon_with_an_mlod(tree):
    root, addon = tree
    dll, runner = FakeDLL(), FakeRunner()
    proj = project(root, dll, runner, m_sign=1)
    assert proj.build(addon) == 0, proj.result.messages
    assert proj.result.stages == [
        'locate_tools', 'check_project_drive', 'run_jobs', 'prepare_keys', 'check_mod_cpp',
        'build_job', 'delete_stale_outputs', 'delete_temp_configs', 'scan_model_cfgs',
        'scan_source', 'remove_stale_temp', 'copy_job_to_temp', 'hide_prebinarised_files',
        'run_binarize', 'make_pbo', 'sign_pbo']
    assert proj.result.ok and not proj.result.skipped
    mod = os.path.join(root, '@mod')
    temp = os.path.join(root, 'temp', 'my', 'addon')
    # outputs: pbo + signature in @mod\addons, public key in @mod\keys, logs in temp
    assert proj.result.pbos == [os.path.join(mod, 'addons', 'addon.pbo')]
    assert os.path.isfile(os.path.join(mod, 'addons', 'addon.pbo.me.bisign'))
    assert os.path.isfile(os.path.join(mod, 'keys', 'me.bikey'))
    assert os.path.isfile(os.path.join(root, 'temp', 'addon.packing.log'))
    assert os.path.isfile(os.path.join(root, 'temp', 'addon.bin.log'))
    # temp holds the crunched copy: config.bin, rapified rvmat, binarised p3d, plain files
    assert os.path.isfile(os.path.join(temp, 'config.bin'))
    assert not os.path.exists(os.path.join(temp, 'config.cpp'))
    assert open(os.path.join(temp, 'data', 'thing.rvmat'), 'rb').read() == b'\0raP'
    assert open(os.path.join(temp, 'model.p3d'), 'rb').read() == b'ODOL'
    assert os.path.isfile(os.path.join(temp, 'scripts', 'init.sqf'))
    assert not os.path.exists(os.path.join(temp, 'model.cfg'))
    # the source is left as it was
    assert sorted(os.listdir(addon)) == ['config.cpp', 'data', 'model.cfg', 'model.p3d', 'scripts']
    # engine calls
    assert dll.calls('bt_get_exe_path') == [('bt_get_exe_path', 0x4000 | i) for i in range(5)]
    assert ('p3d_Open', 'model.p3d', 2) in dll.log
    assert ('rap_test_model_cfg', 'model.cfg', 0) in dll.log
    assert ('rap_CreateMeta', 'config.cpp', 0x11) in dll.log and ('rap_Output', 'config.bin', 1) in dll.log
    assert ('rap_CreateMeta', 'thing.rvmat', 0x11) in dll.log
    make = dll.calls('pbo_Make')
    assert make == [('pbo_Make', temp, 0x400 | 0x4000000, 'my\\addon', os.path.join(mod, 'addons'),
                     '*.paa,*.ogg', pp.DEFAULT_EXCLUDE_FROM_PBO)]


def test_binarize_and_sign_command_lines(tree):
    root, addon = tree
    runner = FakeRunner()
    proj = project(root, runner=runner, m_sign=1)
    assert proj.build(addon) == 0
    temp = os.path.join(root, 'temp')
    binarize, striplog, sign = runner.calls
    assert binarize == (
        'T:\\tools\\binarize_x64.exe -targetBonesInterval=56 -textures=%s -binPath=%s'
        ' -maxProcesses=%d "%s" "%s"' % (temp, root, os.cpu_count(), addon,
                                          os.path.join(temp, 'my', 'addon')),
        os.path.join(temp, 'addon.bin.log'), 3, root)
    assert striplog[0] == 'Striplog.bat "%s" ' % os.path.join(temp, 'addon.bin.log')
    assert sign[0] == 'T:\\tools\\DSSignFile.exe "%s" "%s"' % (
        os.path.join(root, 'keys', 'me.biprivatekey'), os.path.join(root, '@mod', 'addons', 'addon.pbo'))
    assert proj.result.commands == [c[0] for c in runner.calls]


def test_binarize_switches_follow_the_settings(tree):
    root, addon = tree
    proj = project(root, m_engine=pp.ENGINE_DAYZ, m_shrink_p3d=1, m_appID='221100', m_clean=1,
                   fs_island_config='my\\island', m_strip_binlog=0)
    assert proj.locate_tools()
    proj.skeleton = 'OFP2_ManSkeleton'            # the default skeleton is never passed
    proj.has_unbinarised_wrp = True
    command = proj.binarize_command('P:\\a', 'P:\\temp\\a')
    assert command.split(' -')[1:] == [
        'targetBonesInterval=56', 'textures=' + os.path.join(root, 'temp'), 'binPath=' + root,
        'shrinkP3D', 'maxProcesses=%d' % os.cpu_count(), 'appID=221100', 'addon=my\\island',
        'always "P:\\a" "P:\\temp\\a"']
    proj.skeleton = 'MySkeleton'
    assert ' -skeleton=MySkeleton' in proj.binarize_command('a', 'b')
    assert proj.pbo_options() == 0x8 | 0x4000000
    proj.settings.update({'m_noisy': 1, 'm_compress': 1, 'm_obfuscate': 1, 'm_no_prefix': 1,
                          'B_no_binarise_cpp_or_sqm': 1, 'm_warnings': 0})
    assert proj.pbo_options() == 0x8 | 0x40 | 0x20 | 0x8000000 | 0x80000 | 0x1


def test_folder_without_models_is_packed_from_source(tree):
    root, addon = tree
    os.unlink(os.path.join(addon, 'model.p3d'))
    dll, runner = FakeDLL(), FakeRunner()
    proj = project(root, dll, runner)
    assert proj.build(addon) == 0
    assert runner.calls == []                       # no binarize, no signing
    assert 'copy_job_to_temp' not in proj.result.stages
    assert dll.calls('pbo_Make')[0][1] == addon     # packed straight from the source


def test_binarize_errors_in_the_log_fail_the_job(tree):
    root, addon = tree
    proj = project(root, runner=FakeRunner(bin_output='Error: cannot load texture\n'))
    assert proj.build(addon) == 1
    assert "binarise found 'errors'. View the binlog\n" in proj.result.messages
    assert 'warning set to error\n' in proj.result.messages
    assert 'make_pbo' not in proj.result.stages
    assert not os.path.exists(os.path.join(addon, 'config.cpp.ignore'))   # hidden files restored
    assert not os.path.exists(os.path.join(addon, 'config.bin'))
    # a warning in the log is only a warning by default
    proj = project(root, runner=FakeRunner(bin_output='Warning: something\n'))
    assert proj.build(addon) == 0
    assert 'Binarise has warnings View the binlog\n' in proj.result.messages


def test_binarize_exit_status_fails_the_job(tree):
    root, addon = tree
    proj = project(root, runner=FakeRunner(status=3))
    assert proj.build(addon) == 1
    assert 'bis binarise reports status of 3' in proj.result.messages
    assert 'Packing failed\n' in proj.result.messages


def test_missing_file_named_by_an_mlod(tree):
    root, addon = tree
    dll = FakeDLL(references=['my\\addon\\data\\thing_co.paa', '\\my\\addon\\data\\gone.paa'])
    proj = project(root, dll)
    assert proj.build(addon) == 1
    assert any(m.startswith('missing file \\my\\addon\\data\\gone.paa in ') for m in proj.result.messages)
    assert 'preprocessing files produced an error\n' in proj.result.messages
    # a tga stands in for its paa
    write(os.path.join(addon, 'data', 'gone.tga'), b'tga')
    proj = project(root, FakeDLL(references=['\\my\\addon\\data\\gone.paa']))
    assert proj.build(addon) == 0
    assert any('ImageToPAA.exe' in c for c in proj.result.commands)


def test_job_list_for_a_folder_of_addons(tree):
    root, addon = tree
    my = os.path.dirname(addon)
    write(os.path.join(my, 'second', 'config.cpp'), 'class CfgPatches {};')
    write(os.path.join(my, 'second', 'nested', 'config.cpp'), '')        # not a job of its own
    write(os.path.join(my, 'world', 'config.cpp'), '')
    write(os.path.join(my, 'world', 'world.wrp'), b'OPRW')
    write(os.path.join(my, 'mission.intro', 'mission.sqm'), '')
    write(os.path.join(my, 'camp', 'description.ext'), '')
    write(os.path.join(my, 'source', 'ignored', 'config.cpp'), '')
    proj = project(root)
    proj.settings.exclude_from_pbo = pp.DEFAULT_EXCLUDE_FROM_PBO
    assert proj.build_job_list('\\my') == 1
    assert [(j.path, j.type) for j in proj._jobs] == [
        ('\\my\\addon', pp.JOB_ADDON), ('\\my\\camp', pp.JOB_CAMPAIGN),
        ('\\my\\mission.intro', pp.JOB_MISSION), ('\\my\\second', pp.JOB_ADDON),
        ('\\my\\world', pp.JOB_WRP)]
    assert proj.build_job_list('\\keys') == 0

    proj = project(root)
    assert proj.build(my) == 0, proj.result.messages
    built = [(j.name, j.done) for j in proj.result.jobs]
    assert built[-1] == ('world', True)              # wrp jobs go last
    mod = os.path.join(root, '@mod')
    assert sorted(os.listdir(os.path.join(mod, 'addons'))) == ['addon.pbo', 'second.pbo', 'world.pbo']
    assert os.listdir(os.path.join(mod, 'missions')) == ['mission.intro.pbo']
    assert os.listdir(os.path.join(mod, 'campaigns')) == ['camp.pbo']


def test_pbo_label_renames_a_single_addon(tree):
    root, addon = tree
    proj = project(root, m_pbo_name='renamed')
    assert proj.build(addon) == 0
    assert os.listdir(os.path.join(root, '@mod', 'addons')) == ['renamed.pbo']
    proj = project(root, m_pbo_name='renamed', m_no_prefix=1)
    assert proj.build(addon) == 1
    assert 'you cannot use no prefix AND a rename\n' in proj.result.messages


def test_source_folder_warning_can_be_an_error(tree):
    root, addon = tree
    write(os.path.join(addon, 'source', 'mask.png'), b'png')
    proj = project(root)                             # m_force_src_folder_errorset is on
    assert proj.build(addon) == 1
    assert 'warning set to error\n' in proj.result.messages
    proj = project(root, m_force_src_folder_errorset=0)
    assert proj.build(addon) == 0
    assert any(m.startswith('remove ') for m in proj.result.messages)


def test_missing_tools_refuse_the_build(tree):
    root, addon = tree
    dll = FakeDLL()
    dll.tools.bt_get_exe_path = lambda which: '' if which & 0xFF == 1 else 'x.exe'
    proj = project(root, dll)
    assert proj.build(addon) == 1
    assert '\nno DSsignfile tool\n' in proj.result.messages
    assert 'run_jobs' not in proj.result.stages


def test_unimplemented_engines_are_reported_not_fatal(tree):
    """With the real (possibly still skeleton) BisDLL every missing engine call becomes a
    recorded 'skipped check' instead of an exception."""
    root, addon = tree

    class Unfinished:
        def __getattr__(self, name):
            def missing(*args, **kwargs):
                raise NotImplementedError(name)
            return missing

    tools = {'binarize': 'binarize.exe', 'dssignfile': 's.exe', 'pal2pace': 'p.exe', 'dscreatekey': 'k.exe',
             'binarize_x64': ''}
    proj = PboProject(settings=Settings(), dll=Unfinished(), runner=FakeRunner(), project_root=root,
                      tool_paths=tools, out=io.StringIO(),
                      overrides={'fs_target_mod': os.path.join(root, '@mod')})
    assert proj.build(addon) == 1                    # no DePbo: no pbo
    skipped = proj.result.skipped
    assert all(s.startswith('engine ') and ' not implemented yet: skipped check ' in s for s in skipped)
    assert any(s.startswith('engine DePbo::pbo_Make') for s in skipped)
    assert any(s.startswith('engine DeP3d::p3d_Open') for s in skipped)
    assert 'run_binarize' in proj.result.stages      # the MLOD was still recognised and binarised
    assert proj.result.commands[0].startswith('binarize.exe -targetBonesInterval=56')

    # and without tool paths the tool lookup itself is what is missing
    proj = PboProject(settings=Settings(), dll=Unfinished(), runner=FakeRunner(), project_root=root,
                      out=io.StringIO())
    assert proj.build(addon) == 1
    assert any('BisTools::bt_get_exe_path' in s for s in proj.result.skipped)


def test_real_bisdll_does_not_crash(tree):
    root, addon = tree
    proj = PboProject(settings=Settings(), runner=FakeRunner(), project_root=root, out=io.StringIO(),
                      overrides={'fs_target_mod': os.path.join(root, '@mod')})
    assert proj.build(addon) in (0, 1)


# ---------------------------------------------------------------------------
# Extras and the dry run
# ---------------------------------------------------------------------------

ODOL56 = b'ODOL' + (56).to_bytes(4, 'little') + b'....'


def snapshot(folder):
    """Every file and folder below ``folder`` with its size and date."""
    seen = {}
    for base, dirs, files in os.walk(folder):
        for name in dirs:
            seen[os.path.join(base, name)] = None
        for name in files:
            stat = os.stat(os.path.join(base, name))
            seen[os.path.join(base, name)] = (stat.st_size, stat.st_mtime_ns)
    return seen


def files_below(folder):
    return sorted(os.path.relpath(os.path.join(base, name), folder).replace('/', '\\')
                  for base, _dirs, names in os.walk(folder) for name in names)


def test_extras_defaults():
    extras = Extras()
    assert (extras.exclude_file, extras.stage_binarize, extras.pbo_properties) == ('', 0, [])
    assert extras.tolerate_unreadable == 1 and extras.skip_required_addons == 0
    assert not extras.pack_from_temp
    assert Extras(stage_binarize=1).pack_from_temp and Extras(exclude_file='x').pack_from_temp
    assert Extras(pbo_properties=['a=b']).pack_from_temp
    assert parse('P:\\a').extras == Extras() and parse('P:\\a').plan == ''


def test_extra_options_on_the_command_line():
    cmd = parse('--exclude-file=P:\\a\\exclude.lst', '--stage', '--strict', '--no-required-addons',
                '--property=product=dayz ugc', '--property=author = me', '+Clean', 'P:\\a', '--plan')
    assert cmd.extras == Extras(exclude_file='P:\\a\\exclude.lst', stage_binarize=1,
                                tolerate_unreadable=0, skip_required_addons=1,
                                pbo_properties=['product=dayz ugc', 'author=me'])
    assert cmd.plan == 'summary' and cmd.settings.m_clean == 1 and cmd.source == 'P:\\a'
    cmd = parse('--stage', '--no-stage', '--strict', '--tolerant', '--required-addons',
                '--plan=full', 'P:\\a')
    assert cmd.extras == Extras() and cmd.plan == 'full'
    for bad, usage in (('--nope', True), ('--property=novalue', False), ('--stage=1', False),
                       ('--exclude-file=', False), ('--plan=maybe', False)):
        with pytest.raises(pp.CommandLineError) as error:
            parse(bad, 'P:\\a')
        assert error.value.show_usage is usage
    with pytest.raises(pp.CommandLineError):         # with path checks the file must exist
        parse_command_line(['--exclude-file=Q:\\no\\such.lst', 'P:\\a'], Settings())
    out = io.StringIO()
    assert pp.main(['-?'], out=out, settings=Settings()) == 1
    assert '--exclude-file=FILE' in out.getvalue() and '--plan' in out.getvalue()


def test_exclude_list_patterns(tmp_path):
    listing = tmp_path / 'exclude.lst'
    listing.write_text(';;;; a comment\n\n*.dep\n  *\\Source\\*  \n; another\ntools\\*.*\n'
                       '*\\tools\\*\n.gitignore\nthumb?.db\n', encoding='utf-8')
    excludes = PathExcludes.from_file(str(listing))
    assert excludes.patterns == ['*.dep', '*\\Source\\*', 'tools\\*.*', '*\\tools\\*', '.gitignore',
                                 'thumb?.db']
    assert excludes.match('data\\x.DEP') == '*.dep'              # by name, any depth, any case
    assert excludes.match('a\\source\\b\\c.paa') == '*\\Source\\*'
    assert excludes.match('tools\\build.ps1') == 'tools\\*.*'
    assert excludes.match('tools\\deep\\er\\x.py') == 'tools\\*.*'      # * crosses folders
    assert excludes.match('a/tools/x') == '*\\tools\\*'           # either slash
    assert excludes.match('data\\.gitignore') == '.gitignore'
    assert excludes.match('thumbs.db') == 'thumb?.db' and excludes.match('thumb.db') is None
    assert excludes.match('data\\tools.paa') is None and excludes.match('mytools\\x.paa') is None
    # a folder goes as a whole when "<folder>\x.x" matches
    assert excludes.match_dir('tools') == 'tools\\*.*'
    assert excludes.match_dir('a\\tools') == '*\\tools\\*'
    assert excludes.match_dir('a\\source') == '*\\Source\\*'
    assert excludes.match_dir('source') is None                  # needs "Source\*.*"
    assert not PathExcludes([]) and PathExcludes(['*.x'])


@pytest.fixture
def excluded_tree(tree):
    """The addon of ``tree`` plus repo-only files and an exclude list naming them."""
    root, addon = tree
    write(os.path.join(addon, 'tools', 'make.py'), 'print(1)')
    write(os.path.join(addon, 'tools', 'draft.p3d'), b'MLOD....')          # must never be binarised
    write(os.path.join(addon, 'tools', 'model.cfg'), 'class CfgSkeletons {};')
    write(os.path.join(addon, 'data', 'tools', 'notes.sqf'), 'x')
    write(os.path.join(addon, 'README.md'), '# readme')
    write(os.path.join(addon, 'data', 'paint.xz'), b'xz')
    listing = os.path.join(root, 'exclude.lst')
    write(listing, '; repo-only\r\ntools\\*.*\r\n*\\tools\\*\r\n*.md\r\n*.xz\r\n')
    return root, addon, listing


def test_exclude_file_keeps_files_out_of_scan_temp_and_pbo(excluded_tree):
    root, addon, listing = excluded_tree
    temp = os.path.join(root, 'temp', 'my', 'addon')
    write(os.path.join(temp, 'tools', 'old.py'), 'left by an earlier build')
    write(os.path.join(temp, 'README.md'), 'left by an earlier build')

    class LitteringRunner(FakeRunner):                # binarize copies what it finds
        def __call__(self, command, log=None, mode=0, cwd=None):
            status = super().__call__(command, log, mode, cwd)
            if 'binarize' in command.lower().split(' -')[0]:
                write(os.path.join(temp, 'data', 'paint.xz'), b'copied by binarize')
            return status

    dll = FakeDLL()
    proj = project(root, dll, LitteringRunner())
    proj.extras.exclude_file = listing
    assert proj.build(addon) == 0, proj.result.messages
    assert 'exclude file %s: 4 pattern(s)\n' % listing in proj.result.messages
    assert files_below(temp) == ['config.bin', 'data\\thing.rvmat', 'data\\thing_co.paa',
                                 'model.p3d', 'scripts\\init.sqf']
    assert dll.calls('pbo_Make')[0][1] == temp
    assert dll.calls('pbo_Make')[0][6] == pp.DEFAULT_EXCLUDE_FROM_PBO     # the csv is still used
    # nothing below an excluded folder was looked at
    assert [c[1] for c in dll.calls('p3d_Open')] == ['model.p3d']
    assert [c[1] for c in dll.calls('rap_test_model_cfg')] == ['model.cfg']
    assert 'purge_excluded' in proj.result.stages
    assert proj.excluded == {'tools\\*.*': ['tools\\'], '*\\tools\\*': ['data\\tools\\'],
                             '*.md': ['README.md'], '*.xz': ['data\\paint.xz']}
    assert os.path.isfile(os.path.join(addon, 'tools', 'draft.p3d'))      # the source is untouched


def test_exclude_file_packs_from_temp_even_without_binarize(excluded_tree):
    root, addon, listing = excluded_tree
    os.unlink(os.path.join(addon, 'model.p3d'))
    before = snapshot(addon)
    dll, runner = FakeDLL(), FakeRunner()
    proj = project(root, dll, runner)
    proj.extras.exclude_file = listing
    assert proj.build(addon) == 0, proj.result.messages
    temp = os.path.join(root, 'temp', 'my', 'addon')
    assert runner.calls == [] and 'run_binarize' not in proj.result.stages
    assert 'hide_prebinarised_files' not in proj.result.stages
    assert dll.calls('pbo_Make')[0][1] == temp
    assert files_below(temp) == ['config.bin', 'data\\thing.rvmat', 'data\\thing_co.paa',
                                 'scripts\\init.sqf']
    assert snapshot(addon) == before                  # no config.bin beside the config.cpp
    # a list that cannot be read stops the build
    proj = project(root)
    proj.extras.exclude_file = os.path.join(root, 'missing.lst')
    assert proj.build(addon) == 1
    assert any(m.startswith('cannot read the exclude file ') for m in proj.result.messages)


class StageRunner(FakeRunner):
    """Records what binarize is given, and what the source folder looks like meanwhile."""

    def __init__(self, source, produce=True, spoil_config=False):
        super().__init__()
        self.source, self.produce, self.spoil_config = source, produce, spoil_config
        self.stage_files = self.source_files = self.links = None

    def __call__(self, command, log=None, mode=0, cwd=None):
        if 'binarize' in command.lower().split(' -')[0]:
            src, dst = [p for p in command.split('"') if p.strip()][-2:]
            self.stage_files = files_below(src)
            self.source_files = files_below(self.source)
            self.links = [name for name in self.stage_files
                          if os.path.isfile(os.path.join(self.source, name))
                          and os.path.samefile(os.path.join(src, name), os.path.join(self.source, name))]
            if self.spoil_config:
                write(os.path.join(dst, 'config.bin'), b'with land classes')
            for name in self.stage_files if self.produce else ():
                if name.endswith('.wrp'):
                    write(os.path.join(dst, name), b'OPRW')
            if not self.produce:
                self.calls.append((command, log, mode, cwd))
                open(log, 'a').close()
                return 0
        return super().__call__(command, log, mode, cwd)


def test_stage_folder_gives_binarize_hard_links_and_leaves_the_source_alone(tree):
    root, addon = tree
    write(os.path.join(addon, 'done.p3d'), ODOL56)                # already binarised
    before, source_files = snapshot(addon), files_below(addon)
    dll, runner = FakeDLL(), StageRunner(addon, spoil_config=True)
    proj = project(root, dll, runner, m_sign=1)
    proj.extras.stage_binarize = 1
    assert proj.build(addon) == 0, proj.result.messages
    temp = os.path.join(root, 'temp', 'my', 'addon')
    stage_root = os.path.join(root, 'temp', 'bisbox_stage')
    stage = os.path.join(stage_root, 'my', 'addon')
    # binarize saw only its inputs: the MLOD and the model.cfg as links, a config.bin copy
    assert runner.stage_files == ['config.bin', 'model.cfg', 'model.p3d']
    assert runner.links == ['model.cfg', 'model.p3d']
    assert runner.source_files == source_files       # nothing renamed to *.ignore, no config.bin
    assert snapshot(addon) == before
    assert runner.calls[0][0] == (
        'T:\\tools\\binarize_x64.exe -targetBonesInterval=56 -textures=%s -binPath=%s'
        ' -maxProcesses=%d -addon=%s "%s" "%s"' % (os.path.join(root, 'temp'), root, os.cpu_count(),
                                                    stage_root, stage, temp))
    assert 'reset_stage' in proj.result.stages and 'hide_prebinarised_files' not in proj.result.stages
    # the temp copy is complete, its config.bin is the one made from config.cpp
    assert files_below(temp) == ['config.bin', 'data\\thing.rvmat', 'data\\thing_co.paa', 'done.p3d',
                                 'model.p3d', 'scripts\\init.sqf']
    assert open(os.path.join(temp, 'config.bin'), 'rb').read() == b'\0raP'
    assert open(os.path.join(temp, 'done.p3d'), 'rb').read() == ODOL56
    assert not os.path.exists(stage_root)             # links removed after a good run
    assert dll.calls('pbo_Make')[0][1] == temp
    assert os.path.isfile(os.path.join(root, '@mod', 'addons', 'addon.pbo.me.bisign'))


def test_stage_folder_checks_what_binarize_produced(tree):
    root, addon = tree
    runner = StageRunner(addon, produce=False)
    proj = project(root, runner=runner)
    proj.extras.stage_binarize = 1
    assert proj.build(addon) == 1
    assert 'binarize did not produce 1 file(s)\n' in proj.result.messages
    assert 'make_pbo' not in proj.result.stages
    assert os.listdir(os.path.join(root, '@mod', 'addons')) == []
    assert sorted(os.listdir(addon)) == ['config.cpp', 'data', 'model.cfg', 'model.p3d', 'scripts']


def test_stage_folder_keeps_the_source_folder_warning_quiet_and_converts_into_temp(tree):
    root, addon = tree
    write(os.path.join(addon, 'source', 'mask.png'), b'png')
    write(os.path.join(addon, 'data', 'new_co.tga'), b'tga')
    before = snapshot(addon)
    runner = FakeRunner()
    proj = project(root, runner=runner)               # m_force_src_folder_errorset is on
    proj.extras.stage_binarize = 1
    assert proj.build(addon) == 0, proj.result.messages
    assert not any(m.startswith('remove ') for m in proj.result.messages)
    temp = os.path.join(root, 'temp', 'my', 'addon')
    convert = [c[0] for c in runner.calls if 'ImageToPAA' in c[0]]
    assert convert == ['T:\\tools\\ImageToPAA.exe "%s" "%s"' % (
        os.path.join(addon, 'data', 'new_co.tga'), os.path.join(temp, 'data', 'new_co.paa'))]
    assert os.path.isfile(os.path.join(temp, 'data', 'new_co.paa'))
    assert snapshot(addon) == before


class OldP3d(FakeP3d):
    """A p3d engine that cannot read binarised models (as before ODOL 56 support)."""

    def p3d_Open(self, path, options, callback):
        super().p3d_Open(path, options, callback)
        return 0 if self._mlod(path) else 2


def unreadable_tree(tree):
    root, addon = tree
    for name in ('a.p3d', 'b.p3d', os.path.join('data', 'c.p3d')):
        write(os.path.join(addon, name), ODOL56)
    write(os.path.join(addon, 'future.p3d'), b'ODOL' + (99).to_bytes(4, 'little'))
    dll = FakeDLL()
    dll.p3d = OldP3d(dll.log)
    return root, addon, dll


def test_unreadable_binarised_models_are_copied_with_one_summary_line(tree):
    root, addon, dll = unreadable_tree(tree)
    proj = project(root, dll)
    assert proj.build(addon) == 0, proj.result.messages
    summary = [m for m in proj.result.messages if 'cannot be read by the p3d engine' in m]
    assert summary == [
        '3 binarised model(s) of ODOL version 56 cannot be read by the p3d engine: '
        'copied as they are, the files they name are not checked\n',
        '1 binarised model(s) of ODOL version 99 cannot be read by the p3d engine: '
        'copied as they are, the files they name are not checked\n']
    assert not any('p3d error 2' in m for m in proj.result.messages)      # no line per file
    temp = os.path.join(root, 'temp', 'my', 'addon')
    for name in ('a.p3d', 'b.p3d', os.path.join('data', 'c.p3d')):
        assert open(os.path.join(temp, name), 'rb').read() == ODOL56
    assert open(os.path.join(temp, 'model.p3d'), 'rb').read() == b'ODOL'  # the MLOD was binarised
    assert dll.pbo.tolerate_unreadable_binaries is True                   # told to the pbo engine


def test_strict_mode_stops_on_an_unreadable_model(tree):
    root, addon, dll = unreadable_tree(tree)
    proj = project(root, dll)
    proj.extras.tolerate_unreadable = 0
    assert proj.build(addon) == 1
    assert any(m.endswith('.p3d p3d error 2\n') for m in proj.result.messages)
    assert 'preprocessing files produced an error\n' in proj.result.messages
    assert not any('cannot be read by the p3d engine' in m for m in proj.result.messages)
    assert dll.calls('pbo_Make') == []


class Node:
    """A config class for the fakes: named children, externs can be added."""

    def __init__(self, **children):
        self.children, self.externs = children, []

    def rpe_get_class(self, name):
        return self.children.get(name)

    def rpe_get_entry(self, name, kind):
        return None

    def rpe_add_extern(self, name):
        self.externs.append(name)


class WorldRap(FakeRap):
    def __init__(self, log, world):
        super().__init__(log)
        self.worlds, self.vehicles = Node(**{world: Node()}), Node()

    def rap_get_class(self, name):
        return self.worlds if name.lower() == 'cfgworlds' else None

    def rap_add_class(self, name, inherit):
        return self.vehicles


class WorldWrp(FakeWrp):
    def __init__(self, unbinarised=1, open_result=0, names=()):
        self.unbinarised, self.open_result, self.names = unbinarised, open_result, list(names)

    def wrp_UnBinarised(self, path):
        return self.unbinarised

    def wrp_Open(self, path, options, callback):
        return self.open_result

    def wrp_GetFilenames(self, flags):
        if flags:
            self.pending = list(self.names)
        return self.pending.pop(0) if self.pending else None

    def ErrorString(self, code):
        return 'Invalid mime type'


def world_tree(tree, wrp):
    root, _addon = tree
    world = os.path.join(root, 'my', 'world')
    write(os.path.join(world, 'config.cpp'), 'class CfgWorlds { class world {}; };')
    write(os.path.join(world, 'world.wrp'), b'1WZD....')
    write(os.path.join(world, 'house.p3d'), ODOL56)
    dll = FakeDLL()
    dll.rap = WorldRap(dll.log, 'world')
    dll.p3d.p3d_needs_land_class = lambda: True
    dll.dll_GetDeWrp = lambda: wrp
    return root, world, dll


def test_terrain_the_wrp_engine_cannot_read_still_goes_to_binarize(tree):
    wrp = WorldWrp(unbinarised=-1, open_result=14)
    root, world, dll = world_tree(tree, wrp)
    runner = FakeRunner()
    proj = project(root, dll, runner)
    assert proj.build(world) == 0, proj.result.messages
    text = ''.join(proj.result.messages)
    assert "the wrp engine cannot read this '1WZD' terrain; it is taken as unbinarised" in text
    assert 'the wrp engine cannot read the objects of this terrain (Invalid mime type)' in text
    assert 'The land-class step is skipped' in text
    assert 'no land classes config: the objects of the terrain could not be read\n' in proj.result.messages
    assert text.count('WARNING: ') == 2                # each said once
    assert 'run_binarize' in proj.result.stages and 'make_pbo' in proj.result.stages
    assert runner.calls[0][0].endswith('"%s" "%s"' % (world, os.path.join(root, 'temp', 'my', 'world')))
    assert dll.rap.vehicles.externs == []
    assert sorted(os.listdir(world)) == ['config.cpp', 'house.p3d', 'world.wrp']    # all restored

    # strict: the faulty terrain stops the scan
    proj = project(root, dll)
    proj.extras.tolerate_unreadable = 0
    assert proj.build(world) == 1
    assert 'missing or faulty' in proj.result.messages
    # strict, with a wrp that is recognised but whose objects cannot be listed
    wrp.unbinarised = 1
    proj = project(root, dll)
    proj.extras.tolerate_unreadable = 0
    assert proj.build(world) == 1
    assert 'failed to open2' in proj.result.messages


def test_terrain_land_classes_and_models_of_other_addons(tree):
    wrp = WorldWrp(names=['my\\world\\house.p3d', 'my\\addon\\model.p3d'])
    root, world, dll = world_tree(tree, wrp)
    dll.p3d = FakeP3d(dll.log)
    dll.p3d.p3d_needs_land_class = lambda: True
    # by default the MLOD of another addon must first be binarised in temp -> its addon is queued
    proj = project(root, dll)
    assert proj.build(world) == 1
    assert 'adding my\\addon to list of pbos to pack\n' in proj.result.messages
    # --no-required-addons: binarize reads it from the project drive
    dll.log.clear()
    proj = project(root, dll)
    proj.extras.skip_required_addons = 1
    assert proj.build(world) == 0, proj.result.messages
    assert any(m.startswith('1 unbinarised model(s) of other addons are placed by the terrain '
                            '(first: my\\addon\\model.p3d)') for m in proj.result.messages)
    assert dll.rap.vehicles.externs == ['land_model', 'land_house']
    assert [j.name for j in proj.result.jobs] == ['world']

    # the same with a stage folder: the externs go into the staged config.bin only
    dll.rap.vehicles.externs = []
    dll.log.clear()
    runner = StageRunner(world)
    proj = project(root, dll, runner)
    proj.extras.skip_required_addons = proj.extras.stage_binarize = 1
    before = snapshot(world)
    assert proj.build(world) == 0, proj.result.messages
    assert runner.stage_files == ['config.bin', 'world.wrp'] and runner.links == ['world.wrp']
    assert dll.rap.vehicles.externs == ['land_model', 'land_house']
    outputs = [c[1] for c in dll.calls('rap_Output')]
    assert outputs.count('config.bin') == 2            # the temp copy, then the staged one
    assert snapshot(world) == before


def test_pbo_properties_go_into_the_prefix_file_of_the_temp_copy(tree):
    root, addon = tree
    os.unlink(os.path.join(addon, 'model.p3d'))
    dll = FakeDLL()
    proj = project(root, dll)
    proj.extras.pbo_properties = ['product=dayz ugc']
    assert proj.build(addon) == 0, proj.result.messages
    temp = os.path.join(root, 'temp', 'my', 'addon')
    assert dll.calls('pbo_Make')[0][1] == temp and 'write_pbo_properties' in proj.result.stages
    assert open(os.path.join(temp, '$PBOPREFIX$.txt'), 'rb').read() == \
        b'prefix=my\\addon\r\nproduct=dayz ugc\r\n'
    assert not os.path.exists(os.path.join(addon, '$PBOPREFIX$.txt'))
    # the addon's own prefix file is kept, a property of the same name is replaced
    write(os.path.join(addon, '$PBOPREFIX$.txt'), 'my\\addon\r\nproduct=other\r\nauthor=me\r\n')
    proj = project(root, dll)
    proj.extras.pbo_properties = ['product=dayz ugc', 'extra = 1']
    assert proj.build(addon) == 0, proj.result.messages
    assert open(os.path.join(temp, '$PBOPREFIX$.txt'), 'rb').read() == \
        b'my\\addon\r\nauthor=me\r\nproduct=dayz ugc\r\nextra=1\r\n'
    assert open(os.path.join(addon, '$PBOPREFIX$.txt'), 'rb').read() == \
        b'my\\addon\r\nproduct=other\r\nauthor=me\r\n'
    proj = project(root, dll)
    proj.extras.pbo_properties = ['nonsense']
    assert proj.build(addon) == 1


def test_pbo_properties_reach_the_header_with_the_real_engines(tree):
    root, addon = tree
    for name in ('model.p3d', os.path.join('data', 'thing_co.paa')):
        os.unlink(os.path.join(addon, name))
    write(os.path.join(addon, 'config.cpp'), 'class CfgPatches { class my_addon { units[] = {}; '
          'weapons[] = {}; requiredVersion = 0.1; requiredAddons[] = {}; }; };')
    # (a name without a folder: Rapify does not look for the file)
    write(os.path.join(addon, 'data', 'thing.rvmat'), 'class Stage1 { texture = "layer_co.PNG"; };')
    tools = {'binarize': 'b.exe', 'dssignfile': 's.exe', 'pal2pace': 'p.exe', 'dscreatekey': 'k.exe',
             'binarize_x64': ''}
    proj = PboProject(settings=Settings(), runner=FakeRunner(), project_root=root, tool_paths=tools,
                      out=io.StringIO(), extras=Extras(pbo_properties=['product=dayz ugc']),
                      overrides={'fs_target_mod': os.path.join(root, '@mod'), 'm_engine': pp.ENGINE_DAYZ})
    assert proj.build(addon) == 0, proj.result.messages
    raw = open(os.path.join(root, '@mod', 'addons', 'addon.pbo'), 'rb').read()
    header = raw[:raw.index(b'config.bin')]
    assert b'prefix\0my\\addon\0' in header and b'product\0dayz ugc\0' in header
    # Rapify's texture renaming: the .png the rvmat names is stored as .paa
    rvmat = open(os.path.join(root, 'temp', 'my', 'addon', 'data', 'thing.rvmat'), 'rb').read()
    assert rvmat.startswith(b'\0raP') and b'layer_co.paa' in rvmat and b'.png' not in rvmat


def test_png_names_become_paa_in_a_parsed_config():
    class Entry:
        def __init__(self, kind, value='', children=()):
            self.kind, self.value, self.children = kind, value, list(children)

        def rpe_GetType(self):
            return self.kind

        def rpe_get_value(self):
            return self.value

        def rpe_set_value_and_type(self, value):
            self.value = value

        def rpe_get_children(self):
            return self.children

    texture, other, number = Entry(256, 'a\\b_co.PNG'), Entry(256, 'a\\b_co.paa'), Entry(258, '5')
    array = Entry(2, children=[Entry(256, 'in\\array.png')])
    root = Entry(0, children=[Entry(0, children=[texture, other]), number, array])

    class Rap:
        def rap_get_first(self):
            return root

    assert PboProject._png_names_to_paa(Rap()) == 1
    assert (texture.value, other.value, number.value) == ('a\\b_co.paa', 'a\\b_co.paa', '5')
    assert array.children[0].value == 'in\\array.png'             # scalars only
    assert PboProject._png_names_to_paa(object()) == 0            # an engine without the tree


def test_models_copied_to_temp_survive_the_rvmat_changed_cleanup(tree):
    root, addon = tree
    write(os.path.join(addon, 'done.p3d'), ODOL56)
    write(os.path.join(root, 'temp', 'my', 'addon', 'old_output.p3d'), b'ODOL')
    write(os.path.join(addon, 'old_output.p3d'), b'MLOD....')
    proj = project(root)                               # not 'clean': the rvmat is new -> del *.p3d
    assert proj.build(addon) == 0, proj.result.messages
    assert 'rvmat or model.cfg changed\n' in proj.result.messages
    temp = os.path.join(root, 'temp', 'my', 'addon')
    assert open(os.path.join(temp, 'done.p3d'), 'rb').read() == ODOL56
    assert not os.path.exists(os.path.join(addon, 'done.p3d.ignore'))


def test_the_build_runs_on_the_project_drive_and_comes_back(tree):
    root, addon = tree
    os.unlink(os.path.join(addon, 'model.p3d'))
    dll = FakeDLL()
    seen = []
    make = dll.pbo.pbo_Make
    dll.pbo.pbo_Make = lambda *args: seen.append(os.getcwd()) or make(*args)
    here = os.getcwd()
    assert project(root, dll).build(addon) == 0
    assert [os.path.normcase(os.path.realpath(p)) for p in seen] == \
        [os.path.normcase(os.path.realpath(root))]
    assert os.getcwd() == here


def test_failed_pack_leaves_no_partial_pbo(tree):
    root, addon = tree
    os.unlink(os.path.join(addon, 'model.p3d'))
    addons = os.path.join(root, '@mod', 'addons')

    def partial(result):
        def pbo_Make(folder, options, callback, prefix, dest_dir, no_compress, exclude):
            with open(os.path.join(dest_dir, os.path.basename(folder) + '.pbo'), 'wb') as handle:
                handle.write(b'\0sreV half a header')
            if isinstance(result, BaseException):
                raise result
            return result
        return pbo_Make

    for result in (32, RuntimeError('engine blew up')):
        dll = FakeDLL()
        dll.pbo.pbo_Make = partial(result)
        proj = project(root, dll)
        assert proj.build(addon) == 1
        assert 'pbo_Make failed\n' in proj.result.messages
        assert os.listdir(addons) == [] and proj.result.pbos == []
    dll = FakeDLL()
    dll.pbo.pbo_Make = partial(KeyboardInterrupt())
    with pytest.raises(KeyboardInterrupt):
        project(root, dll).build(addon)
    assert os.listdir(addons) == []


def test_plan_changes_nothing_and_says_what_a_build_does(excluded_tree):
    root, addon, listing = excluded_tree
    write(os.path.join(addon, 'done.p3d'), ODOL56)
    write(os.path.join(addon, 'data', 'new_co.tga'), b'tga')
    write(os.path.join(addon, 'data', 'mask.png'), b'png')
    write(os.path.join(addon, 'notes.txt'), 'notes')
    write(os.path.join(addon, '$PBOPREFIX$.txt'), 'my\\addon')
    before = snapshot(root)
    dll, runner = FakeDLL(), FakeRunner()
    extras = Extras(exclude_file=listing, stage_binarize=1, pbo_properties=['product=dayz ugc'])
    proj = project(root, dll, runner, m_sign=1)
    proj.extras = extras.copy()
    plan = proj.plan(addon)
    assert snapshot(root) == before                    # no temp folder, no log, no paa, nothing
    assert runner.calls == [] and dll.calls('pbo_Make') == [] and dll.calls('rap_Output') == []
    assert plan.ok and len(plan.jobs) == 1 and proj.dry_run is False
    job = plan.jobs[0]
    temp = os.path.join(root, 'temp', 'my', 'addon')
    stage = os.path.join(root, 'temp', 'bisbox_stage', 'my', 'addon')
    pbo = os.path.join(root, '@mod', 'addons', 'addon.pbo')
    assert (job.path, job.source, job.packed_from, job.stage) == ('\\my\\addon', addon, temp, stage)
    assert (job.pbo, job.prefix) == (pbo, 'my\\addon')
    assert job.configs == ['config.cpp'] and job.binarized == ['model.p3d']
    assert job.rapified == ['data\\thing.rvmat']
    assert job.copied == ['data\\thing_co.paa', 'done.p3d', 'scripts\\init.sqf']
    assert job.ignored == ['$PBOPREFIX$.txt', 'model.cfg']
    assert job.excluded == {
        'tools\\*.*  [exclude file]': ['tools\\'], '*\\tools\\*  [exclude file]': ['data\\tools\\'],
        '*.md  [exclude file]': ['README.md'], '*.xz  [exclude file]': ['data\\paint.xz'],
        '*.png  [exclude_from_pbo]': ['data\\mask.png'], '*.tga  [exclude_from_pbo]': ['data\\new_co.tga'],
        '*.txt  [exclude_from_pbo]': ['notes.txt']}
    assert job.excluded_files == 9
    assert job.commands == [
        'T:\\tools\\ImageToPAA.exe "%s" "%s"' % (os.path.join(addon, 'data', 'new_co.tga'),
                                                  os.path.join(temp, 'data', 'new_co.paa')),
        'T:\\tools\\binarize_x64.exe -targetBonesInterval=56 -textures=%s -binPath=%s'
        ' -maxProcesses=%d -addon=%s "%s" "%s"' % (
            os.path.join(root, 'temp'), root, os.cpu_count(),
            os.path.join(root, 'temp', 'bisbox_stage'), stage, temp),
        'T:\\tools\\DSSignFile.exe "%s" "%s"' % (os.path.join(root, 'keys', 'me.biprivatekey'), pbo)]
    text = pp.format_plan(plan)
    assert '=== plan for \\my\\addon (addon) ===' in text
    assert 'sent to binarize                        1' in text and '      model.p3d' in text
    assert '*.md  [exclude file]' in text and 'extra pbo properties: product=dayz ugc' in text
    assert text.endswith('plan: the build would go ahead; nothing was created, changed or deleted\n')

    # ... and the build then does exactly that
    proj = project(root, dll, runner, m_sign=1)
    proj.extras = extras.copy()
    assert proj.build(addon) == 0, proj.result.messages
    # (what the csv excludes is copied to temp as well; pbo_Make leaves it out)
    left_out = [name for names in job.excluded.values() for name in names] + ['$PBOPREFIX$.txt']
    packed = [name for name in files_below(temp) if name not in left_out]
    expected = job.copied + job.rapified + job.binarized + ['config.bin', 'data\\new_co.paa']
    assert packed == sorted(expected, key=str.lower)
    assert [c[0] for c in runner.calls if 'Striplog' not in c[0]] == job.commands
    assert proj.result.pbos == [job.pbo]


def test_plan_reports_what_would_stop_the_build(tree):
    root, addon = tree
    write(os.path.join(addon, 'source', 'mask.png'), b'png')
    before = snapshot(root)
    proj = project(root)                               # the source folder warning is an error
    plan = proj.plan(addon)
    assert not plan.ok and snapshot(root) == before
    assert plan.jobs[0].blockers == ['the model.cfg scan stops the build (see the messages above)']
    assert plan.jobs[0].excluded["'source' folders are never packed"] == ['source\\']
    assert plan.jobs[0].packed_from == os.path.join(root, 'temp', 'my', 'addon')
    assert 'WOULD STOP: the model.cfg scan' in pp.format_plan(plan)
    assert pp.format_plan(plan).endswith('plan: the build would stop; nothing was created, changed '
                                         'or deleted\n')
    # without anything for binarize and without extras the pbo comes straight from the source
    os.unlink(os.path.join(addon, 'model.p3d'))
    plan = project(root, m_force_src_folder_errorset=0).plan(addon)
    assert plan.ok and plan.jobs[0].packed_from == addon and plan.jobs[0].commands == []
    assert project(root).plan(os.path.join(root, 'keys')).blockers == [
        'no configs or missions found in project folder(s)']


def test_plan_switch_of_the_command_line(tree):
    root, addon = tree
    before = snapshot(root)
    out = io.StringIO()
    code = pp.main(['--plan=full', '--stage', '-P', '+M=' + os.path.join(root, '@mod'), addon],
                   settings=Settings(), dll=FakeDLL(), runner=FakeRunner(), project_root=root, out=out)
    assert code == 0, out.getvalue()
    assert snapshot(root) == before
    text = out.getvalue()
    assert 'Planning \\my\\addon...' in text and '  stage        ' in text
    assert 'scripts\\init.sqf' in text and '... ' not in text.split('=== plan')[1]
