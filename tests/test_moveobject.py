"""The moveobject command.

Every input is built here.
"""

import pytest

from bisbox.depbo.p3d import DeP3d
from bisbox.depbo.pew import DePew
from bisbox.depbo.rap import Rapify
from bisbox.depbo.wrp import DeWrp
from bisbox.tools import moveobject

from test_p3d import FIXTURE, all_names, make_lod, make_mlod
from test_pew import build_full, build_simple
from test_wrp import build_8wvr, build_oprw

BANNER = 'MoveObject Version 2.83, Dll %s "%%s"\n' % moveobject.BisDLL().dll_GetVersionStr()
OK = 'No Error(s)\n'

RVMAT = (
    'surfaceInfo="C:\\Data\\Thing.bisurf";\r\n'
    'nextPass="\\Abs\\Next.rvmat";\r\n'
    'class Stage1 { texture="#(argb,8,8,3)color(0,0,0,0)"; };\r\n'
    'class Stage2 { texture="Abs\\Tex_CO.paa"; };\r\n'
    'class Stage3 { texture="noslash.paa"; };\r\n'
)


@pytest.fixture
def work(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    return tmp_path


def run(capsys, *args):
    code = moveobject.main(['-P'] + list(args))
    captured = capsys.readouterr()
    return code, captured.out, captured.err


def put(name, data):
    with open(name, 'wb') as handle:
        handle.write(data.encode('latin-1') if isinstance(data, str) else data)


def model():
    """An unbinarised model: a material, a texture and three proxies."""
    return make_mlod([make_lod(1.0, taggs=[
        ('proxy:\\a3\\data_f\\proxies\\foo.001', bytes(9)),
        ('proxy:rel\\dir.v2\\baz', bytes(9)),
        ('proxy:UP\\Case.002', bytes(9)),
        ('plain', bytes(9)),
    ])])


def p3d_names(name):
    p3d = DeP3d()
    assert p3d.Open(name) == 0
    return all_names(p3d)


def rvmat_names(name):
    rap = Rapify()
    assert rap.rap_CreateMeta(name, 0x2000) == 0
    out = []
    found = rap.GetFilenames(1)
    while found is not None:
        out.append(found)
        found = rap.GetFilenames(0)
    return out


def wrp_names(name, which=1):
    wrp = DeWrp()
    assert wrp.Open(name) == 0
    return wrp.wrp_filenames(which)


def pew_names(name):
    pew = DePew()
    assert pew.Open(name) == 0
    return pew.pew_filenames()


# --------------------------------------------------------------------------------------
# command line
# --------------------------------------------------------------------------------------

def test_no_arguments_shows_the_syntax_and_pauses(capsys, monkeypatch):
    paused = []
    monkeypatch.setattr(moveobject, 'pause', lambda: paused.append(1))
    code = moveobject.main([])
    out, err = capsys.readouterr()
    assert code == 11 and out == '' and paused == [1]
    assert err.startswith(BANNER % 'no_file' + 'MoveObject [-options] NameOfFileOrFolder// list only\n'
                          'MoveObject [-options] NameOfFileOrFolder from to\n'
                          'MoveObject [-options] NameOfFileOrFolder ReplacementList\n\n.ext=\n')
    assert '       -P do not pause\n\n\nExamples\n\nMoveObject MyGreatModel\n' in err
    assert 'bisbox options:\n' in err


@pytest.mark.parametrize('args', [['-V', 'm.p3d'], ['-Q', 'm.p3d'], ['-', 'm.p3d'], ['-#', 'm.p3d']])
def test_unknown_option_is_a_syntax_error(work, capsys, args):
    put('m.p3d', model())
    code, out, err = run(capsys, *args)
    assert code == 11 and out == ''
    assert err.startswith(BANNER % 'm.p3d' + 'syntax error\nMoveObject [-options]')


def test_only_the_first_letter_of_an_option_counts(work, capsys):
    put('m.p3d', model())
    code, out, err = moveobject.main(['-PX', 'm.p3d', 'nothing', 'here']), *capsys.readouterr()
    assert code == 0 and 'lowercasing' not in out and 'Press' not in err
    code, out, err = moveobject.main(['+x', '+p', 'm.p3d', 'nothing', 'here']), *capsys.readouterr()
    assert code == 0 and 'lowercasing up\\case.p3d\n' in out and 'Press' not in err


def test_too_many_names(work, capsys):
    code, out, err = run(capsys, 'm.p3d', 'a', 'b', 'c')
    assert code == 11
    assert ('you are probably using spaced filenames. You need to enclose them in quotes'
            'MoveObject [-options] NameOfFileOrFolder// list only\n') in err


def test_argument_listing(work, capsys, monkeypatch):
    put('m.p3d', model())
    monkeypatch.setattr(moveobject.sys, 'argv', ['moveobject'])
    code = moveobject.main(['-#P', 'sub\\m.p3d'])
    out, err = capsys.readouterr()
    assert code == 11        # there is no such file
    assert err.startswith(BANNER % 'm.p3d' + '<argvars(3) are:>\n')
    assert out.startswith('moveobject\n-#P\nsub\\m.p3d\n</argvars>\n\n//sub\\m.p3d\n')
    assert 'Press' not in err


@pytest.mark.parametrize('args, message', [
    (['', 'x'], "replacement name is blank '' to 'x'\n"),
    (['x', ''], "replacement name is blank 'x' to ''\n"),
    (['same\\dir', 'same\\dir'], "replacement names 'same\\dir' and 'same\\dir' are the same\n"),
    (['c:\\a\\b', '\\a\\b'], "replacement names 'a\\b' and 'a\\b' are the same\n"),
])
def test_pointless_pairs(work, capsys, args, message):
    put('m.p3d', model())
    code, out, err = run(capsys, 'm.p3d', *args)
    assert code == 11 and out == ''
    assert err.startswith(BANNER % 'm.p3d' + message + 'syntax error\nMoveObject [-options]')


def test_pairs_differing_in_case_are_fine(work, capsys):
    put('m.p3d', model())
    code, out, err = run(capsys, 'm.p3d', 'A\\B', 'A\\b')
    assert code == 0
    assert 'Replacing A\\B with A\\b\\m.rvmat\n' in out


def test_nothing_of_a_known_type(work, capsys):
    put('notes.txt', 'a\\b\n')
    (work / 'empty').mkdir()
    for name in ('notes.txt', 'missing', 'empty'):
        code, out, err = run(capsys, name)
        assert (code, out) == (1, '')
        assert err == BANNER % name + 'No files or folders\n'


def test_missing_files(work, capsys):
    code, out, err = run(capsys, 'gone.p3d')
    assert code == 11 and out == '//gone.p3d\n\ngone.p3d DeP3d:invalid/faulty file\n'
    code, out, err = run(capsys, 'gone.rvmat', 'a', 'b')
    assert code == 11 and out == '//gone.rvmat\n' and 'Hunting' not in err


# --------------------------------------------------------------------------------------
# matching
# --------------------------------------------------------------------------------------

@pytest.mark.parametrize('pattern, name, rest', [
    ('a\\b', 'a\\b\\c.paa', '\\c.paa'),
    ('A\\B', 'a\\bcd\\e.paa', 'cd\\e.paa'),             # not only whole folders
    ('a\\b', 'x\\a\\b\\c.paa', None),                    # only from the start
    ('a\\b', 'a\\b', ''),
    ('a\\b\\c', 'a\\b', None),
    ('', 'a\\b', 'a\\b'),
    ('a\\*.paa', 'a\\b\\c.PAA', 'b\\c.PAA'),
    ('a\\*.paa', 'a\\b\\c.rvmat', None),
    ('a\\*.paa', 'a\\b\\c', None),
    ('a\\*', 'a\\b\\c.paa', None),                       # an asterisk needs an extension
    ('*.paa', 'a\\b\\c.paa', None),                      # and something before it
    ('a\\b\\*.paa', 'a\\b\\c.paa', 'c.paa'),
    ('a\\b\\*.paa', 'a\\b\\.paa', None),                 # the pattern is the longer of the two
    ('a\\*.v2.paa', 'a\\bbbbbbbb\\c.paa', 'bbbbbbbb\\c.paa'),
])
def test_match(pattern, name, rest):
    assert moveobject._match(pattern, name) == rest


# --------------------------------------------------------------------------------------
# p3d
# --------------------------------------------------------------------------------------

def test_list_a_model(work, capsys):
    data = model()
    put('m.p3d', data)
    code, out, err = run(capsys, 'm.p3d')
    assert code == 0
    assert out == ('//m.p3d\n'
                   'MLOD P3DM (arma) : nLods=1\n'
                   'a\\b\\m.rvmat\n'
                   'a\\b\\tex_co.paa\n'
                   'a3\\data_f\\proxies\\foo.p3d\n'
                   'rel\\dir.v2\\baz.p3d\n'
                   'UP\\Case.p3d\n'
                   '//-----0 file(s) replaced====//\n')
    assert err == BANNER % 'm.p3d'
    assert (work / 'm.p3d').read_bytes() == data


def test_rename_in_a_model(work, capsys):
    put('m.p3d', model())
    code, out, err = run(capsys, 'm.p3d', '\\A\\B', 'P:\\x\\Y\\z')
    assert code == 0
    assert out == ('//m.p3d\n'
                   'MLOD P3DM (arma) : nLods=1\n'
                   'Replacing A\\B with x\\Y\\z\\m.rvmat\n'
                   'Replacing A\\B with x\\Y\\z\\tex_co.paa\n'
                   '2 replacements\n'
                   'Creating output\n'
                   '//-----1 file(s) replaced====//\n')
    assert err == BANNER % 'm.p3d' + "Hunting for '\\A\\B*'\n" + OK
    assert p3d_names('m.p3d') == ['x\\Y\\z\\m.rvmat', 'x\\Y\\z\\tex_co.paa', 'a3\\data_f\\proxies\\foo.p3d',
                                  'rel\\dir.v2\\baz.p3d', 'UP\\Case.p3d']


def test_nothing_to_rename_leaves_the_file(work, capsys):
    data = model()
    put('m.p3d', data)
    code, out, err = run(capsys, 'm.p3d', 'b', 'c')
    assert code == 0
    assert out.endswith('nLods=1\n0 replacements\n//-----0 file(s) replaced====//\n')
    assert err == BANNER % 'm.p3d' + "Hunting for '\\b*'\n"
    assert (work / 'm.p3d').read_bytes() == data


def test_rename_proxies(work, capsys):
    put('m.p3d', model())
    code, out, err = run(capsys, 'm.p3d', 'a3\\data_f', 'new\\place')
    assert code == 0 and 'Replacing a3\\data_f with new\\place\\proxies\\foo.p3d\n1 replacements\n' in out
    code, out, err = run(capsys, 'm.p3d', 'rel\\*.p3d', 'other\\')
    assert code == 0 and 'Replacing rel\\*.p3d with other\\dir.v2\\baz.p3d\n' in out
    code, out, err = run(capsys, 'm.p3d', 'up', 'Low')
    assert code == 0 and 'Replacing up with Low\\Case.p3d\n' in out
    p3d = DeP3d()
    assert p3d.Open('m.p3d') == 0
    selections = [tagg.name for tagg in p3d.p3d_get_lod(0).taggs]
    # a proxy always gets a leading back-slash and keeps what followed its last dot
    assert selections[:3] == ['proxy:\\new\\place\\proxies\\foo.001', 'proxy:\\other\\dir.v2\\baz.v2\\baz',
                              'proxy:\\Low\\Case.002']


def test_lower_case_and_drives_in_a_model(work, capsys):
    faces = [((0, 1, 2), 0, 'P:\\Some\\Tex_CO.paa', '\\Some\\Mat.rvmat')]
    put('m.p3d', make_mlod([make_lod(1.0, faces=faces, taggs=[('proxy:UP\\Case.002', bytes(9))])]))
    code, out, err = run(capsys, '-X', 'm.p3d', 'some\\mat', 'Other\\Mat')
    assert code == 0
    assert out == ('//m.p3d\n'
                   'MLOD P3DM (arma) : nLods=1\n'
                   'lowercasing \\some\\mat.rvmat\n'
                   'Replacing some\\mat with Other\\Mat.rvmat\n'
                   'lowercasing p:\\some\\tex_co.paa\n'
                   'removing hard drive from p:\\some\\tex_co.paa\n'
                   'lowercasing up\\case.p3d\n'
                   '5 replacements\n'
                   'Creating output\n'
                   '//-----1 file(s) replaced====//\n')
    # the proxy is announced, counted and left as it was
    assert p3d_names('m.p3d') == ['\\Other\\Mat.rvmat', 'some\\tex_co.paa', 'UP\\Case.p3d']


def test_binarised_model(work, capsys):
    with open(FIXTURE, 'rb') as handle:
        put('f.p3d', handle.read())
    before = p3d_names('f.p3d')
    assert 'bisbox\\fixture\\box_co.paa' in before and 'bisbox\\fixture\\part.p3d' in before
    code, out, err = run(capsys, 'f.p3d', 'bisbox\\fixture', 'moved\\Here')
    assert code == 0
    assert out.endswith('Replacing bisbox\\fixture with moved\\Here\\box_co.paa\n'
                        'Replacing bisbox\\fixture with moved\\Here\\part.p3d\n'
                        'Replacing bisbox\\fixture with moved\\Here\\part.p3d\n'
                        '3 replacements\n'
                        'Creating output\n'
                        '//-----1 file(s) replaced====//\n')
    assert err.endswith(OK)
    assert p3d_names('f.p3d') == [name.replace('bisbox\\fixture', 'moved\\Here') for name in before]


def test_broken_model(work, capsys):
    put('m.p3d', b'MLOD' + bytes(3))
    code, out, err = run(capsys, 'm.p3d', 'a', 'b')
    assert code == 11 and out.startswith('//m.p3d\n') and 'replacements' not in out


# --------------------------------------------------------------------------------------
# rvmat
# --------------------------------------------------------------------------------------

def test_list_a_material(work, capsys):
    put('m.rvmat', RVMAT)
    code, out, err = run(capsys, 'm.rvmat')
    assert code == 0
    assert out == ('//m.rvmat\n'
                   'C:\\Data\\Thing.bisurf\n'
                   '\\Abs\\Next.rvmat\n'
                   'Abs\\Tex_CO.paa\n'
                   '//-----0 file(s) replaced====//\n')
    assert err == BANNER % 'm.rvmat'
    assert (work / 'm.rvmat').read_bytes() == RVMAT.encode()


def test_rename_in_a_material(work, capsys):
    put('m.rvmat', RVMAT)
    code, out, err = run(capsys, '-X', 'm.rvmat', 'abs', 'q:\\Zed\\')
    assert code == 0
    assert out == ('//m.rvmat\n'
                   'lowercasing c:\\data\\thing.bisurf\n'
                   'removing hard drive from c:\\data\\thing.bisurf\n'
                   'lowercasing \\abs\\next.rvmat\n'
                   'Replacing abs with Zed\\\\next.rvmat\n'
                   'lowercasing abs\\tex_co.paa\n'
                   'Replacing abs with Zed\\\\tex_co.paa\n'
                   '6 replacements\n'
                   'Creating output\n'
                   '//-----1 file(s) replaced====//\n')
    assert err == BANNER % 'm.rvmat' + "Hunting for '\\abs*'\n" + OK
    assert rvmat_names('m.rvmat') == ['data\\thing.bisurf', '\\Zed\\\\next.rvmat', 'Zed\\\\tex_co.paa',
                                      'noslash.paa']
    text = (work / 'm.rvmat').read_text('latin-1')
    assert text.startswith('////') and 'texture = "noslash.paa";' in text       # still text, decoded


def test_binarised_material_stays_binarised(work, capsys):
    put('t.rvmat', RVMAT)
    rap = Rapify()
    assert rap.rap_CreateMeta('t.rvmat', 0x2000) == 0
    assert rap.rap_Output('m.rvmat', 1) == 0
    code, out, err = run(capsys, 'm.rvmat', 'abs\\*.PAA', 'new\\')
    assert code == 0
    assert 'removing hard drive from C:\\Data\\Thing.bisurf\nReplacing abs\\*.PAA with new\\Tex_CO.paa\n2 repl' in out
    assert (work / 'm.rvmat').read_bytes()[:4] == b'\0raP'
    assert rvmat_names('m.rvmat') == ['Data\\Thing.bisurf', '\\Abs\\Next.rvmat', 'new\\Tex_CO.paa',
                                      'noslash.paa']


def test_broken_material(work, capsys):
    put('m.rvmat', 'class Stage1 {\r\n  texture = ;;; {\r\n')
    code, out, err = run(capsys, 'm.rvmat')
    assert code == 11 and out == '//m.rvmat\n'
    assert err.startswith(BANNER % 'm.rvmat') and len(err) > len(BANNER % 'm.rvmat')


# --------------------------------------------------------------------------------------
# wrp
# --------------------------------------------------------------------------------------

def test_list_a_world(work, capsys):
    data = build_8wvr()
    put('w.wrp', data)
    code, out, err = run(capsys, 'w.wrp')
    assert code == 0
    # the layer materials are not among the files of a world
    assert out.startswith('//w.wrp\n') and 'l0.rvmat' not in out
    assert out.endswith('a\\tree.p3d\nb\\house.p3d\n//-----0 file(s) replaced====//\n')
    assert (work / 'w.wrp').read_bytes() == data


def test_rename_in_a_world(work, capsys):
    put('w.wrp', build_8wvr())
    layers = wrp_names('w.wrp', 16)
    code, out, err = run(capsys, 'w.wrp', 'a', 'Trees\\A')
    assert code == 0
    assert 'Replacing a with Trees\\A\\tree.p3d\n1 replacements\nCreating output\n' in out
    assert out.endswith('//-----1 file(s) replaced====//\n')
    assert err == BANNER % 'w.wrp' + "Hunting for '\\a*'\n" + OK
    assert wrp_names('w.wrp', 9) == ['Trees\\A\\tree.p3d', 'b\\house.p3d']
    assert wrp_names('w.wrp', 16) == layers == ['a\\l0.rvmat', 'a\\l1.rvmat']
    wrp = DeWrp()
    assert wrp.Open('w.wrp') == 0
    # the two objects named a\\tree.p3d share one model
    assert [wrp.wrp_get_object(i).name for i in range(3)] == ['Trees\\A\\tree.p3d', 'Trees\\A\\tree.p3d',
                                                              'b\\house.p3d']


def test_rename_in_a_binarised_world(work, capsys):
    put('w.wrp', build_oprw())
    before = wrp_names('w.wrp', 9)
    assert 't\\road.p3d' in before
    code, out, err = run(capsys, '-X', 'w.wrp', 't\\*.p3d', 'New\\T')
    assert code == 0
    assert '%d replacements\nCreating output\n' % len(before) in out
    assert out.endswith('//-----1 file(s) replaced====//\n')
    assert err.endswith(OK)
    assert wrp_names('w.wrp', 9) == [name.replace('t\\', 'New\\T') for name in before]


def test_broken_world(work, capsys):
    put('w.wrp', b'8WVR' + bytes(5))
    code, out, err = run(capsys, 'w.wrp', 'a', 'b')
    assert code == 11 and out.startswith('//w.wrp\n') and 'replacements' not in out


# --------------------------------------------------------------------------------------
# pew
# --------------------------------------------------------------------------------------

def test_list_a_project(work, capsys):
    data = build_simple()
    put('t.pew', data)
    code, out, err = run(capsys, 't.pew')
    assert code == 0 and out.startswith('//t.pew\nPewtype 60\n')
    listed = out[out.index('Texture layer'):].split('\n')[1:]
    wanted = []
    for name in pew_names('t.pew'):
        if '\\' in name and name.lower() not in [seen.lower() for seen in wanted]:
            wanted.append(name)
    assert 'ca\\data' in wanted and 'ca\\buildings\\house.p3d' in wanted
    assert listed == wanted + ['//-----0 file(s) replaced====//', '']
    assert (work / 't.pew').read_bytes() == data


def test_rename_in_a_project(work, capsys):
    put('t.pew', build_simple())
    before = pew_names('t.pew')
    code, out, err = run(capsys, 't.pew', 'ca', 'P:\\Moved\\X')
    assert code == 0
    assert 'Replacing ca with Moved\\X\\data\nReplacing ca with Moved\\X\\buildings\\house.p3d\n' in out
    assert 'Creating output\n' in out and out.endswith('//-----1 file(s) replaced====//\n')
    assert err == BANNER % 't.pew' + "Hunting for '\\ca*'\n" + OK
    assert pew_names('t.pew') == [name.replace('ca\\', 'Moved\\X\\') if name.startswith('ca\\') else name
                                  for name in before]


def test_project_that_cannot_be_rewritten(work, capsys):
    put('t.pew', build_full())
    code, out, err = run(capsys, 't.pew', 'ca', 'moved')
    assert code == 11
    assert 'Creating output\n' in out and 'file(s) replaced' not in out
    assert not err.endswith(OK)


# --------------------------------------------------------------------------------------
# folders
# --------------------------------------------------------------------------------------

def tree(work):
    (work / 'top' / 'sub' / 'deep').mkdir(parents=True)
    (work / 'top' / 'empty').mkdir()
    put('top/b.rvmat', RVMAT)
    put('top/Zed.p3d', model())
    put('top/readme.txt', 'a\\b\\m.rvmat')
    put('top/sub/a.p3d', model())
    put('top/sub/deep/w.wrp', build_8wvr())
    put('top/sub/t.pew', build_simple())


def test_folder_listing(work, capsys):
    tree(work)
    code, out, err = run(capsys, 'top')
    assert code == 0 and err == BANNER % 'top'
    files = [line for line in out.split('\n') if line.startswith('//')]
    assert files == ['//top\\b.rvmat', '//top\\sub\\a.p3d', '//top\\sub\\deep\\w.wrp', '//top\\sub\\t.pew',
                     '//top\\Zed.p3d', '//-----0 file(s) replaced====//']
    assert out.count('a\\b\\m.rvmat\n') == 2      # once per file


def test_folder_rename_starts_every_file_with_the_first_pair(work, capsys):
    tree(work)
    put('pairs.txt', 'a\\b  x\\y\r\n# a comment\r\n\r\nca = cb;\r\na\\b\\tex_co  "the\\longest"\r\n')
    code, out, err = run(capsys, 'top\\', 'pairs.txt')
    assert code == 0
    hunting = ["Hunting for '\\a\\b\\tex_co*'\n", "Hunting for '\\a\\b*'\n", "Hunting for '\\ca*'\n"]
    assert err == (BANNER % 'top\\' + 'a\\b  x\\y\n# a comment\n\nca = cb;\na\\b\\tex_co  "the\\longest"\n' +
                   ''.join(hunting) + OK +                 # b.rvmat: the drive goes
                   ''.join(hunting) + OK +                 # a.p3d
                   ''.join(hunting) +                      # w.wrp: nothing
                   ''.join(hunting) + OK +                 # t.pew
                   ''.join(hunting) + OK)                  # Zed.p3d
    assert out.endswith('//-----4 file(s) replaced====//\n')
    for name in ('top/Zed.p3d', 'top/sub/a.p3d'):
        assert p3d_names(name)[:2] == ['x\\y\\m.rvmat', 'the\\longest.paa']
    assert 'cb\\buildings\\house.p3d' in pew_names('top/sub/t.pew')
    assert rvmat_names('top/b.rvmat')[0] == 'Data\\Thing.bisurf'
    assert (work / 'top' / 'sub' / 'deep' / 'w.wrp').read_bytes() == build_8wvr()
    assert (work / 'top' / 'readme.txt').read_bytes() == b'a\\b\\m.rvmat'


def test_folder_stops_at_a_file_that_fails(work, capsys):
    tree(work)
    put('top/sub/bad.p3d', b'MLOD' + bytes(3))
    code, out, err = run(capsys, 'top', 'a\\b', 'x\\y')
    assert code == 11
    assert '//top\\sub\\a.p3d\n' in out and '//top\\sub\\bad.p3d\n' in out
    assert 'deep' not in out and 'Zed' not in out and 'file(s) replaced' not in out
    assert p3d_names('top/sub/a.p3d')[0] == 'x\\y\\m.rvmat'
    assert p3d_names('top/Zed.p3d')[0] == 'a\\b\\m.rvmat'


# --------------------------------------------------------------------------------------
# replacement lists
# --------------------------------------------------------------------------------------

def test_list_cannot_be_read(work, capsys):
    put('m.p3d', model())
    code, out, err = run(capsys, 'm.p3d', 'nolist.txt')
    assert (code, out) == (1, '')
    assert err == BANNER % 'm.p3d' + "\ncannot open 'nolist.txt'\ncannot read replacement file nolist.txt\n\n"


@pytest.mark.parametrize('text, message', [
    ('a\\b x\\y\r\nbroken\r\n', 'a\\b x\\y\nbroken\nconversionlist failed\n'),
    ('a\\b a\\b\r\n', "a\\b a\\b\nreplacement names 'a\\b' and 'a\\b' are the same\n"),
])
def test_bad_list(work, capsys, text, message):
    data = model()
    put('m.p3d', data)
    put('pairs.txt', text)
    code, out, err = run(capsys, 'm.p3d', 'pairs.txt')
    assert (code, out) == (1, '')
    assert err == BANNER % 'm.p3d' + message
    assert (work / 'm.p3d').read_bytes() == data


def test_list_naming_one_path_twice(work, capsys):
    put('m.p3d', model())
    put('pairs.txt', 'a\\b x\\y\r\nA\\B z\r\n')
    code, out, err = run(capsys, 'm.p3d', 'pairs.txt')
    assert (code, out) == (1, '')
    assert err.endswith('conversionlist failed\n')


def test_empty_list_changes_nothing(work, capsys):
    data = model()
    put('m.p3d', data)
    put('pairs.txt', '')
    code, out, err = run(capsys, 'm.p3d', 'pairs.txt')
    assert code == 0
    assert out == '//m.p3d\nMLOD P3DM (arma) : nLods=1\n0 replacements\n//-----0 file(s) replaced====//\n'
    assert err == BANNER % 'm.p3d'
    assert (work / 'm.p3d').read_bytes() == data
