"""Config files: where they are looked for, how they merge, and how the pboproject
command line sits on top of them."""

import io
import os

import pytest

from bisbox import config as bbconfig
from bisbox.tools import cli
from bisbox.tools import pboproject as pp
from bisbox.tools.pboproject import Extras, Settings


def write(path, text):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, 'w', encoding='utf-8') as handle:
        handle.write(text)
    return path


@pytest.fixture
def home(tmp_path, monkeypatch):
    """An empty user config folder, so the real one never leaks into a test."""
    folder = tmp_path / 'xdg'
    folder.mkdir()
    monkeypatch.setenv('XDG_CONFIG_HOME', str(folder))
    return folder


def user_file(home, text):
    return write(str(home / 'bisbox' / 'config.toml'), text)


# --------------------------------------------------------------------------- locations

def test_user_config_path_follows_xdg_config_home(tmp_path):
    xdg = str(tmp_path / 'cfg')
    assert bbconfig.user_config_path({'XDG_CONFIG_HOME': xdg}) == os.path.join(xdg, 'bisbox', 'config.toml')


def test_user_config_path_defaults_to_dot_config(tmp_path):
    home_dir = str(tmp_path)
    expected = os.path.join(home_dir, '.config', 'bisbox', 'config.toml')
    assert bbconfig.user_config_path({'HOME': home_dir}) == expected
    assert bbconfig.user_config_path({'USERPROFILE': home_dir}) == expected
    # the XDG spec: a relative XDG_CONFIG_HOME is ignored
    assert bbconfig.user_config_path({'XDG_CONFIG_HOME': 'rel', 'HOME': home_dir}) == expected


def test_project_config_is_found_in_the_folder_or_above(tmp_path):
    root = tmp_path / 'proj'
    deep = root / 'a' / 'b'
    deep.mkdir(parents=True)
    assert bbconfig.find_project_config(str(deep)) == ''
    project = write(str(root / 'bisbox.toml'), '')
    assert bbconfig.find_project_config(str(deep)) == project
    assert bbconfig.find_project_config(str(root)) == project
    nearer = write(str(root / 'a' / 'bisbox.toml'), '')
    assert bbconfig.find_project_config(str(deep)) == nearer
    assert bbconfig.find_project_config(str(deep / 'file.cpp')) == nearer


# --------------------------------------------------------------------------- merging

def test_no_files_gives_an_empty_config(home, tmp_path):
    config = bbconfig.load(start=str(tmp_path))
    assert config.build == {} and config.files == []
    assert config.source('build', 'engine') == bbconfig.DEFAULT


def test_project_file_overrides_user_file_key_by_key(home, tmp_path):
    user = user_file(home, '[build]\nengine = "arma3"\nsign = true\n'
                           'properties = { product = "x", author = "me" }\n')
    project = write(str(tmp_path / 'addon' / 'bisbox.toml'),
                    '[build]\nengine = "dayz"\nclean = true\nproperties = { product = "dayz ugc" }\n')
    config = bbconfig.load(start=str(tmp_path / 'addon'))
    assert config.files == [user, project]
    assert config.build['engine'] == 'dayz' and config.build['sign'] is True
    assert config.build['clean'] is True
    assert config.build['properties'] == {'product': 'dayz ugc', 'author': 'me'}
    assert config.source('build', 'engine') == project
    assert config.source('build', 'sign') == user
    assert config.source('build', 'mod') == bbconfig.DEFAULT


def test_explicit_file_replaces_both_and_no_files_reads_nothing(home, tmp_path):
    user_file(home, '[build]\nsign = true\n')
    write(str(tmp_path / 'bisbox.toml'), '[build]\nclean = true\n')
    other = write(str(tmp_path / 'other.toml'), '[build]\nnoisy = true\n')
    config = bbconfig.load(start=str(tmp_path), explicit=other)
    assert config.files == [other] and config.build == {'noisy': True}
    assert bbconfig.load(start=str(tmp_path), use_files=False).build == {}
    # no start folder: the user file only
    assert bbconfig.load().build == {'sign': True}


def test_relative_paths_are_taken_from_the_config_file(home, tmp_path):
    project = write(str(tmp_path / 'addon' / 'bisbox.toml'),
                    '[build]\nexclude_file = "tools/exclude.lst"\nmod = "../@mod"\n'
                    'island_config = "my\\\\island"\n')
    config = bbconfig.load(start=os.path.dirname(project))
    assert config.build['exclude_file'] == str(tmp_path / 'addon' / 'tools' / 'exclude.lst')
    assert config.build['mod'] == str(tmp_path / '@mod')
    assert config.build['island_config'] == 'my\\island'          # not a path on disk


def test_lists_take_a_toml_list_or_one_comma_separated_string(home, tmp_path):
    write(str(tmp_path / 'bisbox.toml'), '[build]\nexclude = ["*.txt", " *.bak "]\n'
                                         'exclude_from_compression = "*.ogg,*.wss"\n')
    config = bbconfig.load(start=str(tmp_path))
    assert config.build['exclude'] == ['*.txt', '*.bak']
    assert config.build['exclude_from_compression'] == ['*.ogg', '*.wss']


@pytest.mark.parametrize('text, message', [
    ('[build]\nno_such_key = 1\n', 'unknown key no_such_key'),
    ('[nonsense]\nx = 1\n', 'unknown table [nonsense]'),
    ('build = 3\n', 'build must be a table'),
    ('[build]\nsign = 1\n', 'sign must be true or false'),
    ('[build]\nengine = "ofp"\n', 'engine must be one of'),
    ('[build]\nmod = 5\n', 'mod must be a string'),
    ('[build]\nexclude = [1, 2]\n', 'exclude must be a list of strings'),
    ('[build]\nproperties = { product = 1 }\n', 'properties must be a table'),
    ('[build\n', ''),
])
def test_bad_files_are_refused_with_the_file_name(home, tmp_path, text, message):
    path = write(str(tmp_path / 'bisbox.toml'), text)
    with pytest.raises(bbconfig.ConfigError) as error:
        bbconfig.load(start=str(tmp_path))
    assert path in str(error.value) and message in str(error.value)


def test_a_missing_explicit_file_is_an_error(home, tmp_path):
    with pytest.raises(bbconfig.ConfigError):
        bbconfig.load(explicit=str(tmp_path / 'nope.toml'))


# --------------------------------------------------------------------------- [build] -> tool

def test_every_build_key_names_a_real_field():
    names = [key.name for key in bbconfig.BUILD_KEYS]
    assert len(names) == len(set(names))
    for key in bbconfig.BUILD_KEYS:
        assert hasattr(Settings() if key.target == 'settings' else Extras(), key.attr), key.name


def test_build_table_sets_settings_and_extras(home, tmp_path):
    write(str(tmp_path / 'bisbox.toml'), '''
[build]
engine = "dayz"
mod = "P:/@mod"
key = "P:/k.biprivatekey"
sign = true
clean = true
exclude = ["*.txt", "*.bak"]
binarize_configs = false
png_conversion = true
stage = true
strict = true
required_addons = false
properties = { product = "dayz ugc" }
''')
    settings, extras = Settings(), Extras()
    pp.apply_config(bbconfig.load(start=str(tmp_path)), settings, extras)
    assert settings.m_engine == pp.ENGINE_DAYZ and settings.m_sign == 1 and settings.m_clean == 1
    assert settings.fs_target_mod == os.path.normpath('P:/@mod')
    assert settings.fs_privatekey == os.path.normpath('P:/k.biprivatekey')
    assert settings.exclude_from_pbo == '*.txt,*.bak'
    assert settings.B_no_binarise_cpp_or_sqm == 1 and settings.m_disable_png_conversion == 0
    assert extras.stage_binarize == 1 and extras.tolerate_unreadable == 0
    assert extras.skip_required_addons == 1 and extras.pbo_properties == ['product=dayz ugc']
    assert settings.m_noisy == Settings().m_noisy                  # untouched keys keep defaults


def test_build_values_is_the_inverse_of_apply_config():
    values = pp.build_values(Settings(), Extras())
    assert values['engine'] == 'arma3' and values['binarize_configs'] is True
    assert values['png_conversion'] is False and values['strict'] is False
    assert values['required_addons'] is True and values['properties'] == {}
    config = bbconfig.Config(build=values)
    settings, extras = Settings(m_engine=pp.ENGINE_DAYZ, m_sign=1), Extras(stage_binarize=1)
    pp.apply_config(config, settings, extras)
    assert settings == Settings() and extras == Extras()


# --------------------------------------------------------------------------- command line on top

def test_command_line_overrides_the_config_files(home, tmp_path):
    addon = tmp_path / 'my' / 'addon'
    addon.mkdir(parents=True)
    user_file(home, '[build]\nnoisy = true\n')
    write(str(tmp_path / 'my' / 'bisbox.toml'),
          '[build]\nengine = "dayz"\nsign = true\nclean = true\nstage = true\n'
          'properties = { product = "dayz ugc" }\n')
    cmd = pp.read_command_line([str(addon), '-P'], check_paths=False)
    s = cmd.settings
    assert (s.m_engine, s.m_sign, s.m_clean, s.m_noisy) == (pp.ENGINE_DAYZ, 1, 1, 1)
    assert cmd.extras.stage_binarize == 1 and cmd.extras.pbo_properties == ['product=dayz ugc']
    # pboProject's own options still win, in either position
    cmd = pp.read_command_line(['-K', '-Clean', '+E=arma3', '--no-stage', str(addon), '-N'],
                               check_paths=False)
    s = cmd.settings
    assert (s.m_engine, s.m_sign, s.m_clean, s.m_noisy) == (pp.ENGINE_ARMA3, 0, 0, 0)
    assert cmd.extras.stage_binarize == 0


def test_an_option_that_depends_on_the_engine_sees_the_config_engine(home, tmp_path):
    # +H is refused unless the engine is dayz: the engine may come from a config file
    write(str(tmp_path / 'bisbox.toml'), '[build]\nengine = "dayz"\n')
    cmd = pp.read_command_line([str(tmp_path), '-H'], check_paths=False)
    assert cmd.settings.m_disable_png_conversion == 0
    with pytest.raises(pp.CommandLineError):
        pp.read_command_line([str(tmp_path), '-H', '--no-config'], check_paths=False)


def test_no_config_and_config_file_options(home, tmp_path):
    user_file(home, '[build]\nnoisy = true\n')
    write(str(tmp_path / 'bisbox.toml'), '[build]\nsign = true\n')
    other = write(str(tmp_path / 'other.toml'), '[build]\nclean = true\n')
    cmd = pp.read_command_line([str(tmp_path), '--no-config'], check_paths=False)
    assert cmd.settings == Settings() and cmd.no_config
    cmd = pp.read_command_line(['--config=' + other, str(tmp_path)], check_paths=False)
    s = cmd.settings
    assert (s.m_clean, s.m_sign, s.m_noisy) == (1, 0, 0) and cmd.config_file == other


def test_without_config_files_the_command_line_parses_as_before(home, tmp_path):
    args = ['+C', '-W', '+N', '+K', '+$', '+@', '+O', '+G', '-J', '-B', '+Z', '+Engine=dayz',
            '+M=P:\\@mod', '+L=nice', '+X=*.txt,*.bak', '+Z=*.ogg', 'P:\\my\\addon', '-P']
    plain = pp.parse_command_line(args, Settings(), check_paths=False)
    layered = pp.read_command_line(args, check_paths=False)
    assert layered.settings == plain.settings and layered.extras == plain.extras
    assert (layered.source, layered.pause, layered.label_given) == (plain.source, plain.pause, True)


def test_main_reports_a_bad_config_file(home, tmp_path):
    path = write(str(tmp_path / 'bisbox.toml'), '[build]\nwhat = 1\n')
    out = io.StringIO()
    assert pp.main([str(tmp_path), '-P'], out=out, check_paths=False) == 1
    assert path in out.getvalue() and 'unknown key what' in out.getvalue()


# --------------------------------------------------------------------------- bisbox config

def run_cli(*args):
    out = io.StringIO()
    return cli.main(list(args), out=out), out.getvalue()


def test_config_path_lists_both_files(home, tmp_path):
    code, text = run_cli('config', 'path', str(tmp_path))
    assert code == 0 and '(not there)' in text and 'no bisbox.toml' in text
    user = user_file(home, '')
    project = write(str(tmp_path / 'bisbox.toml'), '')
    code, text = run_cli('config', 'path', str(tmp_path))
    assert code == 0 and user in text and project in text and '(not there)' not in text


def test_config_show_prints_values_and_their_source(home, tmp_path):
    project = write(str(tmp_path / 'bisbox.toml'), '[build]\nengine = "dayz"\n')
    code, text = run_cli('config', 'show', str(tmp_path))
    assert code == 0 and '# read ' + project in text
    lines = {line.split(' = ')[0].strip(): line for line in text.splitlines() if ' = ' in line}
    assert 'engine = "dayz"' in lines['engine'] and lines['engine'].endswith('# ' + project)
    assert lines['sign'].endswith('# default')
    # what it prints is a config file that loads to the same values
    shown = write(str(tmp_path / 'shown' / 'bisbox.toml'), text)
    assert bbconfig.load(start=os.path.dirname(shown)).build['engine'] == 'dayz'
    code, text = run_cli('config', 'show', '--no-config', str(tmp_path))
    assert code == 0 and 'engine = "arma3"' in text and 'built-in defaults' in text


def test_cli_usage_and_errors(home, tmp_path):
    assert run_cli()[0] == 1 and 'bisbox config show' in run_cli()[1]
    assert run_cli('config', 'show', '--nope')[0] == 1
    write(str(tmp_path / 'bisbox.toml'), '[x]\n')
    code, text = run_cli('config', 'show', str(tmp_path))
    assert code == 1 and 'unknown table [x]' in text


def test_format_toml_escapes_and_round_trips(tmp_path):
    table = {'mod': 'P:\\@my "mod"', 'sign': True, 'exclude': ['*.txt', 'a b'],
             'properties': {'product': 'dayz ugc', 'odd key': 'v'}}
    text = bbconfig.format_toml({'build': table})
    import tomllib
    assert tomllib.loads(text) == {'build': table}


# --------------------------------------------------------------------------- [warnings]

def test_warning_names_cover_the_warn_flags():
    from bisbox.depbo.bisdll import WarnFlags
    bits = {bit for _name, bit, _help in bbconfig.WARNINGS}
    named = {int(flag) for flag in WarnFlags if flag.name not in ('UNKNOWN_4000', 'UNKNOWN_800000',
                                                                  'UNKNOWN_1000000')}
    assert bits == named and len(bits) == len(bbconfig.WARNINGS)
    assert all(name == name.lower() and help_ for name, _bit, help_ in bbconfig.WARNINGS)


def test_masks_and_states_round_trip_the_defaults():
    assert bbconfig.warning_masks() == (0x23F3FF65, 0x100BE560)
    states = bbconfig.warning_states()
    assert states['cutscenes'] == 'error' and states['binarize_errors'] == 'error'
    assert states['lod_properties'] == 'warn' and states['upper_case_reserved'] == 'off'
    assert bbconfig.warning_masks(states) == (0x23F3FF65, 0x100BE560)


def test_states_change_exactly_their_bit():
    warnings, errors = bbconfig.warning_masks({'cutscenes': 'off', 'binarize_errors': 'warn',
                                               'upper_case_reserved': 'error'})
    assert errors == (0x100BE560 & ~0x10000 & ~0x80000) | 0x4000000
    assert warnings == (0x23F3FF65 & ~0x10000) | 0x80000
    # the flags pboProject's own dialog was left with on a machine that builds DayZ terrains:
    # cutscenes off, binarize errors reported only
    states = bbconfig.warning_states(0x27F81A03, 0x1002E560)
    assert states['cutscenes'] == 'off' and states['binarize_errors'] == 'warn'
    with pytest.raises(bbconfig.ConfigError):
        bbconfig.warning_masks({'nope': 'off'})
    with pytest.raises(bbconfig.ConfigError):
        bbconfig.warning_masks({'cutscenes': 'loud'})


def test_warnings_table_merges_like_build(home, tmp_path):
    user = user_file(home, '[warnings]\ncutscenes = "off"\nbad_sha = "warn"\n')
    project = write(str(tmp_path / 'bisbox.toml'), '[warnings]\ncutscenes = "warn"\n')
    config = bbconfig.load(start=str(tmp_path))
    assert config.warnings == {'cutscenes': 'warn', 'bad_sha': 'warn'}
    assert config.source('warnings', 'cutscenes') == project
    assert config.source('warnings', 'bad_sha') == user


@pytest.mark.parametrize('text, message', [
    ('[warnings]\nno_such = "off"\n', 'unknown warning no_such'),
    ('[warnings]\ncutscenes = "loud"\n', 'cutscenes must be "off", "warn" or "error"'),
    ('[warnings]\ncutscenes = true\n', 'cutscenes must be "off", "warn" or "error"'),
])
def test_bad_warnings_are_refused(home, tmp_path, text, message):
    write(str(tmp_path / 'bisbox.toml'), text)
    with pytest.raises(bbconfig.ConfigError) as error:
        bbconfig.load(start=str(tmp_path))
    assert message in str(error.value)


def test_library_use_reads_the_user_file_once(home):
    user_file(home, '[warnings]\ncutscenes = "off"\n')
    assert bbconfig.active_warning_masks()[1] & 0x10000 == 0
    bbconfig.set_active_warnings({})
    assert bbconfig.active_warning_masks() == (0x23F3FF65, 0x100BE560)


def test_split_options_takes_only_its_own(home):
    rest, explicit, use_files, states = bbconfig.split_options(
        ['-P', '--warn=cutscenes,bad-sha', 'file.cpp', '--ignore=notice', '--error=Town_Names',
         '--plan', '+W', '--no-config', '--warning'])
    assert rest == ['-P', 'file.cpp', '--plan', '+W', '--warning']
    assert (explicit, use_files) == ('', False)
    assert states == {'cutscenes': 'warn', 'bad_sha': 'warn', 'notice': 'off', 'town_names': 'error'}
    assert bbconfig.split_options(['--config=x.toml'])[1:3] == ('x.toml', True)
    for bad in ('--warn=', '--warn=nope', '--config='):
        with pytest.raises(bbconfig.ConfigError):
            bbconfig.split_options([bad])


def test_tool_command_line_puts_warnings_in_force(home, tmp_path):
    write(str(tmp_path / 'bisbox.toml'), '[warnings]\ncutscenes = "off"\nbad_sha = "off"\n')
    source = write(str(tmp_path / 'sub' / 'config.cpp'), '')
    rest = bbconfig.activate_from_command_line(['-P', source, '--error=bad_sha'])
    assert rest == ['-P', source]
    states = bbconfig.warning_states(*bbconfig.active_warning_masks())
    assert states['cutscenes'] == 'off' and states['bad_sha'] == 'error'
    bbconfig.activate_from_command_line(['-P', source, '--no-config'])
    assert bbconfig.active_warning_masks() == (0x23F3FF65, 0x100BE560)


WORLD = '''
class CfgPatches { class my_world { units[] = {}; weapons[] = {}; requiredVersion = 0.1;
    requiredAddons[] = {}; }; };
class CfgWorlds { class DefaultWorld {}; class my: DefaultWorld {
    worldName = "\\my\\world\\my.wrp"; minTreesInForestSquare = 3; minRocksInRockSquare = 3;
    cutscenes[] = {"intro"}; }; };
'''


def rapify_world(tmp_path, *options):
    from bisbox.tools import rapify
    source = write(str(tmp_path / 'world' / 'config.cpp'), WORLD)
    return rapify.main(['-P', *options, source, str(tmp_path / 'world' / 'config.bin')])


def test_rapify_stops_on_cutscenes_unless_told_otherwise(home, tmp_path, capsys):
    assert rapify_world(tmp_path) != 0
    assert 'do not put cutscenes in your pbo' in capsys.readouterr().err
    assert rapify_world(tmp_path, '--warn=cutscenes') == 0
    assert 'do not put cutscenes in your pbo' in capsys.readouterr().err
    assert rapify_world(tmp_path, '--ignore=cutscenes') == 0
    assert 'do not put cutscenes in your pbo' not in capsys.readouterr().err
    write(str(tmp_path / 'bisbox.toml'), '[warnings]\ncutscenes = "off"\n')
    assert rapify_world(tmp_path) == 0
    assert rapify_world(tmp_path, '--error=cutscenes') != 0
    assert rapify_world(tmp_path, '--no-config') != 0
    capsys.readouterr()
    assert rapify_world(tmp_path, '--warn=nope') == 1
    assert 'unknown warning nope' in capsys.readouterr().err


def test_pboproject_command_line_warnings(home, tmp_path):
    write(str(tmp_path / 'bisbox.toml'), '[warnings]\ncutscenes = "off"\nbad_sha = "warn"\n')
    cmd = pp.read_command_line([str(tmp_path), '--error=bad_sha', '--warn=binarize_errors', '-P'],
                               check_paths=False)
    assert cmd.warnings == {'cutscenes': 'off', 'bad_sha': 'error', 'binarize_errors': 'warn'}
    assert cmd.settings.m_warnings == 1                 # -W is its own, unrelated switch
    with pytest.raises(pp.CommandLineError):
        pp.read_command_line([str(tmp_path), '--warn=nope'], check_paths=False)


def test_pboproject_masks_follow_the_warnings_in_force(home, tmp_path):
    bbconfig.set_active_warnings({'cutscenes': 'off', 'binarize_errors': 'warn'})
    project = pp.PboProject(settings=Settings(), out=io.StringIO())
    assert not (project.warning_mask | project.error_mask) & pp.WARN_CUTSCENES_EXIST
    assert project.warning_mask & pp.WARN_BINARISE_ERRORS
    assert not project.error_mask & pp.WARN_BINARISE_ERRORS
    assert project.warn_or_error(pp.WARN_CUTSCENES_EXIST, 'x') is False
    assert project.warn_or_error(pp.WARN_BINARISE_ERRORS, 'x') is False
    bbconfig.set_active_warnings({})
    assert pp.PboProject(settings=Settings(), out=io.StringIO()).warn_or_error(
        pp.WARN_CUTSCENES_EXIST, 'x') is True


def test_config_show_lists_every_warning(home, tmp_path):
    project = write(str(tmp_path / 'bisbox.toml'), '[warnings]\ncutscenes = "off"\n')
    code, text = run_cli('config', 'show', str(tmp_path))
    assert code == 0 and '[warnings]' in text
    lines = {line.split(' = ')[0].strip(): line for line in text.splitlines() if ' = ' in line}
    assert 'cutscenes = "off"' in lines['cutscenes'] and project in lines['cutscenes']
    assert 'binarize_errors = "error"' in lines['binarize_errors']
    assert all(name in lines for name, _bit, _help in bbconfig.WARNINGS)
    shown = write(str(tmp_path / 'shown' / 'bisbox.toml'), text)
    assert bbconfig.load(start=os.path.dirname(shown)).warnings['cutscenes'] == 'off'


# --------------------------------------------------------------------------- bisbox build

def junction(link, target):
    """A folder reached by a second path, as a subst project drive gives; skip where the
    system cannot make one."""
    try:
        import _winapi
        _winapi.CreateJunction(str(target), str(link))
    except (ImportError, AttributeError, OSError):
        try:
            os.symlink(str(target), str(link), target_is_directory=True)
        except (OSError, NotImplementedError):
            pytest.skip('cannot link folders here')


def test_build_source_is_the_folder_itself_on_the_project_drive(tmp_path):
    drive = tmp_path / 'P'
    addon = drive / 'my' / 'addon'
    addon.mkdir(parents=True)
    assert cli.source_on_project_drive(str(addon), str(drive)) == str(addon)
    assert cli.source_on_project_drive(str(drive), str(drive)) == str(drive)


def test_build_source_is_found_through_the_prefix(tmp_path):
    drive = tmp_path / 'P'
    real = tmp_path / 'work' / 'addon'
    real.mkdir(parents=True)
    (drive / 'my').mkdir(parents=True)
    write(str(real / '$PBOPREFIX$.txt'), 'my\\addon\n')
    junction(drive / 'my' / 'addon', real)
    assert cli.source_on_project_drive(str(real), str(drive)) == str(drive / 'my' / 'addon')
    write(str(real / '$PBOPREFIX$.txt'), 'product=x\nprefix=\\my\\addon\\\n')
    assert cli.source_on_project_drive(str(real), str(drive)) == str(drive / 'my' / 'addon')


def test_build_source_refuses_a_folder_it_cannot_place(tmp_path):
    drive = tmp_path / 'P'
    (drive / 'my' / 'addon').mkdir(parents=True)
    real = tmp_path / 'work' / 'addon'
    real.mkdir(parents=True)
    with pytest.raises(cli._Usage) as error:
        cli.source_on_project_drive(str(real), str(drive))
    assert 'no prefix file' in str(error.value)
    write(str(real / '$PBOPREFIX$.txt'), 'my\\addon\n')           # names another folder
    with pytest.raises(cli._Usage) as error:
        cli.source_on_project_drive(str(real), str(drive))
    assert 'is not this folder' in str(error.value)


def test_build_runs_pboproject_on_the_current_folder(home, tmp_path, monkeypatch):
    drive = tmp_path / 'P'
    addon = drive / 'my' / 'addon'
    addon.mkdir(parents=True)
    write(str(addon / 'bisbox.toml'), '[build]\nproject_drive = %s\n'
          % bbconfig.format_toml({'x': {'v': str(drive)}}).split(' = ')[1].strip())
    calls = []
    monkeypatch.setattr(pp, 'main', lambda argv, **kwargs: calls.append(list(argv)) or 0)
    monkeypatch.chdir(addon)
    assert run_cli('build')[0] == 0
    assert run_cli('build', '+N', '--plan')[0] == 0
    assert run_cli('build', '--plan', str(addon))[0] == 0
    assert calls == [['-P', str(addon)], ['-P', '+N', '--plan', str(addon)], ['-P', '--plan', str(addon)]]
    code, text = run_cli('build', str(addon), str(drive))
    assert code == 1 and 'one folder at most' in text
    code, text = run_cli('build', str(tmp_path / 'nope'))
    assert code == 1 and 'no such folder' in text


def test_dash_c_runs_the_command_in_another_folder(home, tmp_path, monkeypatch):
    drive = tmp_path / 'P'
    addon = drive / 'my' / 'addon'
    addon.mkdir(parents=True)
    write(str(addon / 'bisbox.toml'), '[build]\nengine = "dayz"\nproject_drive = %s\n'
          % bbconfig.format_toml({'x': {'v': str(drive)}}).split(' = ')[1].strip())
    calls = []
    monkeypatch.setattr(pp, 'main', lambda argv, **kwargs: calls.append(list(argv)) or 0)
    monkeypatch.chdir(tmp_path)                         # restored after the test
    assert run_cli('-C', str(addon), 'build')[0] == 0
    monkeypatch.chdir(tmp_path)
    assert run_cli('-C', str(drive), '-C', 'my', '-C', 'addon', 'build', '-C')[0] == 0
    # after "build", -C is pboproject's own (do not clean) and goes through untouched
    assert calls == [['-P', str(addon)], ['-P', '-C', str(addon)]]
    monkeypatch.chdir(tmp_path)
    code, text = run_cli('-C', str(addon), 'config', 'show')
    assert code == 0 and 'engine = "dayz"' in text
    monkeypatch.chdir(tmp_path)
    assert run_cli('-C')[0] == 1 and '-C needs a folder' in run_cli('-C')[1]
    code, text = run_cli('-C', str(tmp_path / 'nope'), 'build')
    assert code == 1 and 'nope' in text
