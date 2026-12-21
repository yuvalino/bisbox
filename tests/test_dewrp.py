"""Tests for the dewrp command (bisbox.tools.dewrp) and what it needs of the engines.

Every terrain is synthetic (the builders of test_wrp).
"""

import os
import struct

import pytest

from bisbox.depbo import brand
from bisbox.depbo.bisdll import BisDLL
from bisbox.depbo.rap import DeRap, Rapify
from bisbox.depbo.wrp import DeWrp, WrpError
from bisbox.tools import dewrp

from test_wrp import build_8wvr, build_oprw

BANNER = 'DeWrp Version 2.07, Dll %s "%%s"\n' % BisDLL().dll_GetVersionStr()
RULE = '/*=================*/\n'
HEADER_8WVR = (
    'Layers (Textures): 4x4 in 40.00 meter cells\n'
    'Calculated width: 0.16km\n'
    'HeightMap (Elevations,Terrain,MapFrame,GridSize): 8x8 in 20.00 meter cells '
    '(Horizscale,Cellsize,MapSize)\n'
    'Calculated World (Terrain) Size: 0.04x0.04 km (0.0 sq km)\n'
    'nObjects=%d\n'
    '--------------------\n'
)
PAUSE = '\nPress the ANY key\n'


def run(capsys, *args):
    code = dewrp.main(list(args))
    captured = capsys.readouterr()
    return code, captured.out, captured.err


def write(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)
    return path


def make_pbo(path, entries):
    """A plain pbo: the entry table, the data, no checksum."""
    out = bytearray()
    for name, data in entries:
        out += name.encode() + b'\0' + struct.pack('<5I', 0, len(data), 0, 0, len(data))
    out += b'\0' + bytes(20)
    for _name, data in entries:
        out += data
    path.write_bytes(bytes(out))
    return path


# --------------------------------------------------------------------------------------
# command line
# --------------------------------------------------------------------------------------

def test_no_arguments_shows_the_syntax_and_pauses(capsys, monkeypatch):
    monkeypatch.setattr(dewrp, '_interactive', lambda: False)
    code, out, err = run(capsys)
    assert code == 1
    assert out == RULE
    assert err.startswith(BANNER % 'no_file' + 'Syntax DeWrp [+|-options] filename[.wrp] OR\n'
                          '       DeWrp -Z rvmat_folder \\some\\where\\layers.cfg\n'
                          'ALL options are case InSenSITive\n')
    assert '+|-#: list cmdline arg,u,ments (must be first character in first arg)\nSpecific options:\n' \
           '-Noisy\n-B:Brief\n' in err
    assert '-Z: create a layers.cfg\n-S[=meg]: Split\n' in err
    assert err.endswith(PAUSE)


@pytest.mark.parametrize('args, letter', [
    (['-P', '-Q', 'x'], 'Q'),
    (['-P-w', 'x'], '-'),           # catenated signs are not understood, whatever the syntax says
    (['-P', '+?'], '?'),
    (['-P', '-S=5x', 'x'], 'x'),
])
def test_unknown_option(capsys, args, letter):
    code, out, err = run(capsys, *args)
    assert code == 1 and out == RULE
    assert "/////////\nunknown option '%s\n/////////////\nSyntax DeWrp" % letter in err
    assert not err.endswith(PAUSE)


@pytest.mark.parametrize('args', [['-pw', '-'], ['+'], ['-P'], ['-p', '+W', '-n']])
def test_a_lone_sign_or_no_file_shows_the_syntax(capsys, args):
    code, out, err = run(capsys, *args)
    assert code == 1 and out == RULE
    assert 'unknown option' not in err and 'Syntax DeWrp' in err


def test_argument_listing(capsys, tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    (tmp_path / 'empty').mkdir()
    monkeypatch.setattr('sys.argv', ['dewrp.exe'])
    code, out, err = run(capsys, '-#P', 'empty')
    assert code == 0
    assert out == 'dewrp.exe\n-#P\nempty\n<argvars>\n\n' + RULE
    assert err == BANNER % 'empty' + '<argvars(3) are:>\n'


def test_banner_names_the_file_without_its_folders(capsys, tmp_path):
    path = write(tmp_path / 'sub' / 'w.wrp', build_8wvr())
    code, out, err = run(capsys, '+p', str(path))
    assert code == 0
    assert err == BANNER % 'w.wrp'
    assert out == RULE + '<w.wrp>\n' + HEADER_8WVR % 3


# --------------------------------------------------------------------------------------
# one terrain, a folder, a pbo
# --------------------------------------------------------------------------------------

def test_name_without_extension_and_noisy(capsys, tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    write(tmp_path / 'w.wrp', build_8wvr())
    code, out, err = run(capsys, '-P', 'w')
    assert code == 0 and out == RULE + '<w>\n' + HEADER_8WVR % 3
    assert err == BANNER % 'w'
    code, out, err = run(capsys, '-PN', 'w')
    assert code == 0
    assert out.startswith(RULE + '<w>\nreading source\nunbinarised 8WVR (arma)\n')
    assert out.endswith('Objects...\n' + HEADER_8WVR % 3)


def test_faulty_wrp(capsys, tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    write(tmp_path / 'bad.wrp', b'XXXX' + bytes(64))
    code, out, err = run(capsys, '-P', 'bad.wrp')
    assert code == WrpError.BAD_MIME
    assert out == RULE + '<bad.wrp>\n'
    assert err == BANNER % 'bad.wrp' + '\nbad.wrp DeWrp:Invalid mime type\n'


def test_folder(capsys, tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    write(tmp_path / 'worlds' / 'a.wrp', build_8wvr())
    write(tmp_path / 'worlds' / 'deep' / 'b.wrp', build_8wvr(objects=()))
    write(tmp_path / 'worlds' / 'note.txt', b'no terrain')
    (tmp_path / 'empty').mkdir()
    code, out, err = run(capsys, '-P', 'worlds')
    assert code == 0
    assert out == RULE + '<a.wrp>\n' + HEADER_8WVR % 3 + '<b.wrp>\n' + HEADER_8WVR % 0
    assert err == BANNER % 'worlds'
    assert run(capsys, '-P', 'empty') == (0, RULE, BANNER % 'empty')
    # the first failure ends the walk
    write(tmp_path / 'worlds' / 'a.wrp', b'nope' + bytes(40))
    code, out, err = run(capsys, '-P', 'worlds')
    assert code == WrpError.BAD_MIME and out == RULE + '<a.wrp>\n'
    assert err.endswith('\nworlds\\a.wrp DeWrp:Invalid mime type\n')


def test_pbo(capsys, tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    make_pbo(tmp_path / 'island.pbo', [('config.bin', b'\0raP'), ('world\\isle.wrp', build_8wvr())])
    make_pbo(tmp_path / 'plain.pbo', [('readme.txt', b'hello')])
    code, out, err = run(capsys, '-PD', 'island')
    assert code == 0
    assert out.startswith(RULE + '/*opening pbo island*/\n')
    assert '<isle.wrp>\nreading source\n' in out
    assert out.endswith(HEADER_8WVR % 3 + 'wrp_objects=\n[\n//\tp3dname,[\n//\t\t[X,Y]]\n'
                        '\t["a\\tree.p3d",\n\t\t[\n\t\t\t[0,0],\n\t\t\t[10,20]\n\t\t]\n'
                        '\t],\n\t["b\\house.p3d",\n\t\t[\n\t\t\t[20,40]\n\t\t]\n\t]\n];\n')
    code, out, err = run(capsys, '-P', 'plain.pbo')
    assert code == 1 and err.endswith('no wrp found in pbo\n')
    # neither a wrp nor a pbo of that name
    code, out, err = run(capsys, '-P', 'nofile')
    assert code == 11
    assert out == RULE + '/*opening pbo nofile*/\n\nnofile: DePbo:invalid/faulty file\n'
    assert err == BANNER % 'nofile'


def test_wrp_open_takes_a_pbo_entry(tmp_path):
    make_pbo(tmp_path / 'island.pbo', [('world\\isle.wrp', build_8wvr())])
    dll = BisDLL()
    pbo = dll.dll_GetDePbo()
    assert pbo.pbo_Open(str(tmp_path / 'island.pbo'), 0, None) == 0
    wrp = dll.dll_GetDeWrp()
    assert wrp.wrp_Open(pbo.GetFirst()) == 0
    assert wrp.wrp_GetVersion() == 8 and wrp.wrp_get_object_count() == 3


# --------------------------------------------------------------------------------------
# listings
# --------------------------------------------------------------------------------------

def world_with_objects(tmp_path):
    objects = (('A\\Tree.p3d', 5), ('b\\house.p3d', 7), ('a\\tree.p3d', 0xFFFFFFFF), ('a\\TREE.p3d', 6))
    data = bytearray(build_8wvr(objects=objects))
    # object 1 goes to x 100.5, z 159.4 and object 3 to x 39.5, z 0.5
    first = data.index(b'A\\Tree.p3d') - 56
    second = first + 56 + len(b'A\\Tree.p3d')
    data[second + 36:second + 48] = struct.pack('<3f', 100.5, 3.0, 159.4)
    last = data.index(b'a\\TREE.p3d') - 56
    data[last + 36:last + 48] = struct.pack('<3f', 39.5, 3.0, 0.5)
    return write(tmp_path / 'w.wrp', bytes(data))


def test_list_ids(capsys, tmp_path):
    path = world_with_objects(tmp_path)
    code, out, err = run(capsys, '-pi', str(path))
    assert code == 0
    assert out == RULE + '<w.wrp>\n' + HEADER_8WVR % 4 + (
        'id: 5 : [0,0] : Aa100 : A\\Tree.p3d\n'
        'id: 7 : [100,159] : Gc00 : b\\house.p3d\n'
        'id: -1 : [20,40] : Bc75 : a\\tree.p3d\n'
        'id: 6 : [40,0] : Ce99 : a\\TREE.p3d\n')


def test_list_objects(capsys, tmp_path):
    path = world_with_objects(tmp_path)
    code, out, err = run(capsys, '-PO', str(path))
    assert code == 0
    # grouped by model whatever its case, in lower case; an id of -1 is never listed
    assert out == RULE + '<w.wrp>\n' + HEADER_8WVR % 4 + (
        'wrp_objects=\n[\n//\tp3dname,[\n//\t\t[ID,[X,Y]]]\n'
        '\t["a\\tree.p3d",\n\t\t[\n\t\t\t[5,[0,0]],\n\t\t\t[6,[40,0]]\n\t\t]\n'
        '\t],\n\t["b\\house.p3d",\n\t\t[\n\t\t\t[7,[100,159]]\n\t\t]\n'
        '\t]\n];\n')
    code, out, err = run(capsys, '-P', '+d', str(path))
    assert out.endswith(
        'wrp_objects=\n[\n//\tp3dname,[\n//\t\t[X,Y]]\n'
        '\t["a\\tree.p3d",\n\t\t[\n\t\t\t[0,0],\n\t\t\t[40,0]\n\t\t]\n'
        '\t],\n\t["b\\house.p3d",\n\t\t[\n\t\t\t[100,159]\n\t\t]\n'
        '\t]\n];\n')
    empty = write(tmp_path / 'e.wrp', build_8wvr(objects=()))
    code, out, err = run(capsys, '-PO', str(empty))
    assert out.endswith('wrp_objects=\n[\n//\tp3dname,[\n//\t\t[ID,[X,Y]]]\n\t]\n];\n')


def test_list_land_classes(capsys, tmp_path):
    data = build_oprw(land=3).replace(b'FuelStation\0t\\fuel.p3d\0' + struct.pack('<3f', 1, 2, 3)
                                      + struct.pack('<I', 101),
                                      b'Land_Shed\0t\\fuel.p3d\0' + struct.pack('<3f', 7, 8, 9.5)
                                      + struct.pack('<I', 101))
    path = write(tmp_path / 'o.wrp', data)
    code, out, err = run(capsys, '-PL', str(path))
    assert code == 0
    # x, z, y of every place; a class is listed once, in lower case
    assert out.endswith('--------------------\nwrp_land_classes=\n[\n'
                        '\t["fuelstation",\n\t\t[\n\t\t\t[1,3,2],\n\t\t\t[1,3,2]\n\t\t]\n\t],\n'
                        '\t["land_shed",\n\t\t[\n\t\t\t[7,10,8]\n\t\t]\n\t]\n];\n')
    assert 'quadtree is uncompressed' in err
    code, out, err = run(capsys, '-PLB', str(path))
    assert out.endswith('wrp_land_classes=\n[\nFuelStation\nLand_Shed\nFuelStation\n\n\t\t]\n\t]\n];\n')
    none = write(tmp_path / 'n.wrp', build_8wvr())
    code, out, err = run(capsys, '-PL', str(none))
    assert code == 0 and out.endswith('wrp_land_classes=\n[\n];\n')


def test_header_of_a_binarised_world(capsys, tmp_path):
    path = write(tmp_path / 'o.wrp', build_oprw(layer=8, ratio=4))
    code, out, err = run(capsys, '-P', str(path))
    assert code == 0
    # 32 cells of 10 m are 0.32 km: the "world size" is cells / (cell size * 10)
    assert out == RULE + '<o.wrp>\n' + (
        'Layers (Textures): 8x8 in 40.00 meter cells\n'
        'Calculated width: 0.32km\n'
        'HeightMap (Elevations,Terrain,MapFrame,GridSize): 32x32 in 10.00 meter cells '
        '(Horizscale,Cellsize,MapSize)\n'
        'Calculated World (Terrain) Size: 0.32x0.32 km (0.1 sq km)\n'
        'nObjects=3\n'
        '--------------------\n')


def test_warnings_are_errors(capsys, tmp_path):
    path = write(tmp_path / 'o.wrp', build_oprw())
    code, out, err = run(capsys, '-P', str(path))
    assert code == 0 and '***warning***' in err
    code, out, err = run(capsys, '-PW', str(path))
    assert code == WrpError.ERRORS_DETECTED
    assert out == RULE + '<o.wrp>\n'
    assert err.endswith(':layer indices quadtree is uncompressed\nthis warning is set as an error\n')
    # the engine switch behind it
    wrp = DeWrp()
    wrp.err_callback = lambda text: True
    assert wrp.wrp_Open(str(path), 1) == WrpError.ERRORS_DETECTED
    assert wrp.wrp_Open(str(path), 0) == 0


# --------------------------------------------------------------------------------------
# -T: write it back and read the copy
# --------------------------------------------------------------------------------------

@pytest.mark.parametrize('builder', [build_8wvr, build_oprw,
                                     lambda: build_oprw(version=28, wide_ids=True)])
def test_write_back_and_verify(capsys, tmp_path, builder):
    path = write(tmp_path / 't.wrp', builder())
    code, out, err = run(capsys, '-PT', str(path))
    assert code == 0
    assert '\ncreating testfile ' in out and '....\n\n===Verifying test wrp===\nreading source\n' in out
    temp = out.split('creating testfile ')[1].split('....\n')[0]
    assert temp.endswith('.wrp') and not os.path.exists(temp)


@pytest.mark.parametrize('version, wide', [(18, False), (20, False), (24, False), (25, False),
                                           (28, True), (29, True)])
def test_oprw_written_back_reads_the_same(tmp_path, version, wide):
    source = write(tmp_path / 'in.wrp', build_oprw(version=version, wide_ids=wide, layer=16, ratio=4))
    a = DeWrp()
    a.err_callback = lambda text: True
    assert a.wrp_Open(str(source)) == 0
    assert a.wrp_Create(str(tmp_path / 'out.wrp'), version) == 0
    other = 25 if version == 24 else 24
    assert a.wrp_Create(str(tmp_path / 'other.wrp'), other) == WrpError.CANNOT_CONVERT
    b = DeWrp()
    b.err_callback = lambda text: True
    assert b.wrp_Open(str(tmp_path / 'out.wrp')) == 0
    assert b.wrp_GetVersion() == version and b.wrp_is_dayz() == a.wrp_is_dayz()
    for getter in ('wrp_get_elevations', 'wrp_get_geography', 'wrp_get_cell_env_sounds',
                   'wrp_get_cluttermask', 'wrp_get_texture_mapping', 'wrp_get_rvmat_indices',
                   'wrp_get_persistent_table', 'wrp_get_subdivision_hints', 'wrp_get_object_offsets',
                   'wrp_get_map_offsets', 'wrp_peaks_get_array', 'wrp_get_rvmat',
                   'wrp_get_object_index', 'wrp_get_land_class', 'wrp_get_roadxy'):
        assert getattr(a, getter)() == getattr(b, getter)(), getter
    assert list(a.wrp_get_object()) == list(b.wrp_get_object())
    assert list(a.wrp_get_mapinfo()) == list(b.wrp_get_mapinfo())


# --------------------------------------------------------------------------------------
# -Z: layers.cfg
# --------------------------------------------------------------------------------------

def test_layers_cfg(capsys, tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    write(tmp_path / 'rv' / 'b_one.rvmat', b'x')
    write(tmp_path / 'rv' / 'A_two.rvmat', b'y')
    write(tmp_path / 'rv' / 'note.txt', b'z')
    (tmp_path / 'empty').mkdir()
    code, out, err = run(capsys, '-PZ', 'rv', 'out.cfg')
    assert code == 1                                    # also when it worked
    assert out == RULE + 'A_two.rvmat\nb_one.rvmat\n' and err == BANNER % 'rv'
    assert (tmp_path / 'out.cfg').read_bytes() == (
        'create wrp layers.cfg by %s\r\n'
        'class Layers\n{\n'
        '\tclass A_two\n\t{\n\t\ttexture= #(rgb,1,1,1)color(0.5,0.5,0.5,1,cdt);\n'
        '\t\tmaterial=rv\\A_two.rvmat;\n\t};\n'
        '\tclass b_one\n\t{\n\t\ttexture= #(rgb,1,1,1)color(0.5,0.5,0.5,1,cdt);\n'
        '\t\tmaterial=rv\\b_one.rvmat;\n\t};\n'
        '};\n'
        'class Legend\n{\n\tpicture=maglegend.png; //always at the beginning of the p: drive\n'
        '\tclass colors{\n\t\tA_two[]={{0,255,0}};\n\t\tb_one[]={{0,255,0}};\n\t};\n};\n'
        % brand.NAME).encode()
    assert run(capsys, '-PZ', 'rv') == (
        1, RULE + 'layers must have an input folder and an output file\n', BANNER % 'rv')
    assert run(capsys, '-PZ', 'rv', 'a', 'b')[1].endswith('an output file\n')
    assert run(capsys, '-PZ', 'nodir', 'x.cfg') == (1, RULE, BANNER % 'nodir' + 'folder cannot be opened\n')
    assert run(capsys, '-PZ', 'empty', 'x.cfg') == (
        1, RULE, BANNER % 'empty' + 'no rvmats to process in folder\n')
    assert not (tmp_path / 'x.cfg').exists()


# --------------------------------------------------------------------------------------
# -S: split the layers
# --------------------------------------------------------------------------------------

RVMAT = ('ambient[]={1,1,1,1};\n'
         'class Stage1\n{\n\ttexture="%s";\n\tuvSource="tex";\n};\n'
         'class Stage2\n{\n\ttexture="#(argb,8,8,3)color(0.5,0.5,0.5,1)";\n};\n'
         'class Stage3\n{\n\ttexture="%s";\n};\n')


def split_world(tmp_path, count=3):
    """A world whose rvmats and their textures are in ``ngs\\w\\data\\layers``.

    Names in a wrp start at the root of the drive; returns that prefix."""
    rel = os.path.splitdrive(str(tmp_path))[1].lstrip('\\/').replace('/', '\\')
    layers = tmp_path / 'ngs' / 'w' / 'data' / 'layers'
    names = []
    for i in range(count):
        write(layers / ('s_%03d_lco.paa' % i), bytes(1000 * (i + 1)))
        (layers / ('p_%03d.rvmat' % i)).write_text(
            RVMAT % ('%s\\ngs\\w\\data\\layers\\s_%03d_lco.paa' % (rel, i),
                     '%s\\ngs\\w\\data\\other_co.paa' % rel))
        names.append('%s\\ngs\\w\\data\\layers\\p_%03d.rvmat' % (rel, i))
    write(tmp_path / 'ngs' / 'w' / 'w.wrp', build_8wvr(files=[''] + names))
    return rel


def stage_textures(path):
    derap = DeRap()
    code, text = derap.drp_DecodeToText(str(path))
    assert code == 0
    return [line.split('"')[1] for line in text.splitlines() if 'texture' in line]


needs_drive_root = pytest.mark.skipif(os.name != 'nt', reason='names are rooted on the current drive')


@needs_drive_root
def test_split(capsys, tmp_path, monkeypatch):
    rel = split_world(tmp_path)
    monkeypatch.chdir(tmp_path / 'ngs' / 'w')
    stale = tmp_path / 'ngs' / 'w_layers' / 'w_layer9' / 'old.txt'
    write(stale, b'from an earlier split')
    code, out, err = run(capsys, '-P', '-S', 'w')
    assert code == 0 and err == BANNER % 'w'
    assert os.path.samefile(os.getcwd(), tmp_path / 'ngs' / 'w')
    target = '%s\\ngs\\w_layers\\w_layer1' % rel
    assert out.startswith(RULE + '<w>\n' + HEADER_8WVR % 3 + 'creating folder %s\n' % target
                          + '%s\\data\\layers\\s_000_lco.paa\n' % target)
    assert 'total layer sz= ' in out and 'writing new wrp\nverifying new wrp\nreading source\n' in out
    assert 'w_layer2' not in out
    made = tmp_path / 'ngs' / 'w_layers' / 'w_layer1'
    assert not stale.exists()
    assert (made / 'config.cpp').read_bytes() == (
        b'class cfgPatches\r\n{\r\n\tclass w_layer1\r\n\t{\r\n\t\tunits[] = {};\r\n'
        b'\t\tweapons[] = {};\r\n\t\trequiredAddons[] = {};\r\n\t};\r\n};\r\n')
    layers = made / 'data' / 'layers'
    assert sorted(os.listdir(layers)) == ['p_000.rvmat', 'p_001.rvmat', 'p_002.rvmat',
                                          's_000_lco.paa', 's_001_lco.paa', 's_002_lco.paa']
    assert (layers / 's_001_lco.paa').read_bytes() == bytes(2000)
    # the rvmats are binarised and name the copied texture; other files keep their place
    assert (layers / 'p_001.rvmat').read_bytes()[:4] == b'\0raP'
    assert stage_textures(layers / 'p_001.rvmat') == [
        '%s\\data\\layers\\s_001_lco.paa' % target, '#(argb,8,8,3)color(0.5,0.5,0.5,1)',
        '%s\\ngs\\w\\data\\other_co.paa' % rel]
    size = sum(os.path.getsize(layers / name) for name in os.listdir(layers))
    assert 'total layer sz= %d\n' % size in out
    # the wrp now names the moved rvmats; the old layers folder is left alone
    wrp = DeWrp()
    assert wrp.wrp_Open(str(tmp_path / 'ngs' / 'w' / 'w.wrp')) == 0
    assert wrp.wrp_filenames(0x11) == ['%s\\data\\layers\\p_%03d.rvmat' % (target, i) for i in range(3)]
    assert (tmp_path / 'ngs' / 'w' / 'data' / 'layers' / 'p_000.rvmat').exists()


@needs_drive_root
def test_split_by_size(capsys, tmp_path, monkeypatch):
    split_world(tmp_path)
    monkeypatch.chdir(tmp_path / 'ngs' / 'w')
    code, out, err = run(capsys, '-P', '-s=0', 'w.wrp')
    assert code == 0
    # every rvmat fills a folder, and the next one is made at once
    root = tmp_path / 'ngs' / 'w_layers'
    assert sorted(os.listdir(root)) == ['w_layer1', 'w_layer2', 'w_layer3', 'w_layer4']
    assert sorted(os.listdir(root / 'w_layer2' / 'data' / 'layers')) == ['p_001.rvmat', 's_001_lco.paa']
    assert os.listdir(root / 'w_layer4' / 'data' / 'layers') == []


@needs_drive_root
def test_split_missing_texture(capsys, tmp_path, monkeypatch):
    rel = split_world(tmp_path, 1)
    monkeypatch.chdir(tmp_path / 'ngs' / 'w')
    os.unlink(tmp_path / 'ngs' / 'w' / 'data' / 'layers' / 's_000_lco.paa')
    before = (tmp_path / 'ngs' / 'w' / 'w.wrp').read_bytes()
    code, out, err = run(capsys, '-PS', 'w')
    assert code == 1
    assert out.endswith('file %s\\ngs\\w\\data\\layers\\s_000_lco.paa does not exist\n' % rel)
    assert (tmp_path / 'ngs' / 'w' / 'w.wrp').read_bytes() == before


def test_split_refusals(capsys, tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    write(tmp_path / 'o.wrp', build_oprw())
    code, out, err = run(capsys, '-PS', 'o.wrp')
    assert code == 1 and err.endswith('only 8wvr exported wrps can be split\n')
    write(tmp_path / 'flat.wrp', build_8wvr())          # its rvmats are not below a data folder
    code, out, err = run(capsys, '-PS=200', 'flat.wrp')
    assert code == 1 and err.endswith('there is no parent\\data\\layers folder\n')
    write(tmp_path / 'bare.wrp', build_8wvr(files=('',)))
    code, out, err = run(capsys, '-PS', 'bare.wrp')
    assert code == 0 and 'total layer sz= 0\nwriting new wrp\nverifying new wrp\n' in out


# --------------------------------------------------------------------------------------
# engine helpers the splitter relies on
# --------------------------------------------------------------------------------------

def test_wrp_set_filename(tmp_path):
    wrp = DeWrp()
    assert wrp.wrp_Open(build_8wvr()) == 0
    assert wrp.GetIO() is not None
    assert wrp.wrp_SetFilename('x') is False            # nothing was handed out yet
    assert wrp.GetFilenames(16) == 'a\\l0.rvmat'
    assert wrp.wrp_SetFilename('b\\moved.rvmat') is True
    assert wrp.GetFilenames(0) == 'a\\l1.rvmat'
    assert wrp.GetFilenames(0) is None and wrp.wrp_SetFilename('y') is False
    assert wrp.wrp_filenames(0x11) == ['b\\moved.rvmat', 'a\\l1.rvmat']
    assert wrp.wrp_Create(str(tmp_path / 'out.wrp'), 8) == 0
    again = DeWrp()
    assert again.wrp_Open(str(tmp_path / 'out.wrp')) == 0
    assert again.wrp_filenames(0x11) == ['b\\moved.rvmat', 'a\\l1.rvmat']


def test_rapify_set_filename(tmp_path):
    source = tmp_path / 'm.rvmat'
    source.write_text(RVMAT % ('a\\layers\\one.paa', 'a\\two.paa'))
    rap = Rapify()
    assert rap.SetFilename('x') is False
    assert rap.rap_CreateMeta(str(source), 0, None) == 0
    assert rap.GetFilenames(1) == 'a\\layers\\one.paa'
    assert rap.SetFilename('b\\moved.paa') is True
    assert rap.GetFilenames(0) == 'a\\two.paa' and rap.GetFilenames(0) is None
    assert rap.rap_Output(str(tmp_path / 'out.rvmat'), 1) == 0
    assert stage_textures(tmp_path / 'out.rvmat') == [
        'b\\moved.paa', '#(argb,8,8,3)color(0.5,0.5,0.5,1)', 'a\\two.paa']
