"""Tests for the dep3d command (bisbox.tools.dep3d) and what it needs of bisbox.depbo.

Every model is synthetic: MLODs from the builders of test_p3d, binarised models
written with the ODOL writer of bisbox.depbo (plus the DayZ fixture of test_p3d).
"""

import os
import random
import struct

import pytest

from bisbox.depbo import _p3d_odol as odol
from bisbox.depbo.bisdll import BisDLL
from bisbox.depbo.p3d import DeP3d
from bisbox.tools import dep3d

from test_p3d import (FIXTURE, GEOMETRY, MEMORY, make_lod, make_mlod, open_bytes, plain_model,
                      prop, selection)

BANNER = 'DeP3d Version 2.24, Dll %s "%%s"\n' % BisDLL().dll_GetVersionStr()
RULE = '=================\n'
PAUSE = '\nPress the ANY key\n'


def run(capsys, *args):
    code = dep3d.main(['--no-config'] + list(args))
    captured = capsys.readouterr()
    return code, captured.out.replace('\r', ''), captured.err


def write(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)
    return str(path)


def reopen(path):
    p = DeP3d()
    assert p.p3d_Open(str(path), 0, lambda text: True) == 0
    return p


def f32(value):
    return struct.unpack('<f', struct.pack('<f', value))[0]


# --------------------------------------------------------------------------- synthetic models

def untidy_model():
    """An MLOD with everything FX repairs."""
    faces = [((0, 1, 2), 0, '\\A\\Tex_CO.paa', 'P:\\a\\M.rvmat'),
             ((0, 1, 2, 3), 0x02000000, 'a\\b\\c.paa', '')]
    return make_mlod([
        make_lod(1.0, faces=faces, taggs=[selection('sel ', 4, 2, (0,), (1,)),
                                          selection('proxy:\\A\\Prox.001', 4, 2, (1,))]),
        make_lod(GEOMETRY, mass=[1, 1, 1, 1], taggs=[prop('dammage', 'tent'), prop('Class', 'House')]),
    ])


def odol_header(version, n_lods, prefix='', app_id=0):
    out = bytearray(b'ODOL' + struct.pack('<I', version))
    if version >= 75:
        out += struct.pack('<2I', 0, 0)
    if version >= 59:
        out += struct.pack('<I', app_id)
    if version >= 58:
        out += prefix.encode() + b'\0'
    return out + struct.pack('<I', n_lods)


def odol_lod(version, index, resolution, n_points=4, properties=(), selections=(), big=False,
             material=True, proxy=False):
    rng = random.Random(index)
    if big:
        n_points = 400
    lod = odol.OdolLod(index=index, resolution=f32(resolution), version=version)
    lod.vertex_count = n_points
    lod.clip_flags = [0x0100 * (i % 3) for i in range(n_points)]
    points = [(f32(rng.random()), f32(i * 0.25), f32(-rng.random())) for i in range(n_points)]
    lod.points = points
    lod.points_raw = b''.join(struct.pack('<3f', *p) for p in points)
    lod.bbox_min, lod.bbox_max = (0.0, 0.0, -1.0), (1.0, 100.0, 0.0)
    lod.bradius = 2.5
    packed = version > 43
    uv = odol.OdolUVSet(count=n_points, packed=packed)
    if packed:
        uv.min_u, uv.min_v, uv.max_u, uv.max_v = 0.0, 0.0, 1.0, 2.0
        uv.header = struct.pack('<4f', 0.0, 0.0, 1.0, 2.0)
        uv.raw = b''.join(struct.pack('<2h', (37 * i) % 3000 - 1500, i) for i in range(n_points))
        normals = [0x1FF | (i % 7) << 10 for i in range(n_points)]
        lod.normals_raw = struct.pack('<%dI' % n_points, *normals)
        lod.normals = [odol.unpack_normal(v) for v in normals]
    else:
        uv.raw = b''.join(struct.pack('<2f', 0.125 * i, 0.5) for i in range(n_points))
        lod.normals = [(0.0, 1.0, 0.0)] * n_points
        lod.normals_raw = struct.pack('<3f', 0.0, 1.0, 0.0) * n_points
    lod.uv_sets = [uv]
    lod.faces = [(0, 1, 2, 3), (0, 2, 3)]
    lod.n_quads, lod.n_triangles = 1, 1
    lod.face_alloc_size = 18
    lod.sections = [odol.OdolSection(face_lower_index=0, face_upper_index=18,
                                     common_texture_index=0, material_index=0 if material else -1,
                                     area_over_tex=[1.0, 1.0])]
    if version >= 67:
        lod.sections[0].v67_data = bytes(range(44))
    lod.textures = ['A\\B\\Tex_CO.paa']
    if material:
        mat = odol.OdolMaterial(name='a\\b\\M.rvmat', type=11, emissive=(0.0,) * 4,
                                ambient=(1.0,) * 4, diffuse=(1.0,) * 4, forced_diffuse=(0.0,) * 4,
                                specular=(0.5,) * 4, specular2=(0.5,) * 4, specular_power=20.0,
                                pixel_shader=2, vertex_shader=1, surface_file='a\\b\\s.bisurf',
                                n_render_flags=1)
        stage = odol.OdolStageTexture(1, 'a\\b\\tex_nohq.paa', 0, False)
        dummy = odol.OdolStageTexture(0, '', 0, False)
        mat.stage_textures = [stage]
        mat.stage_transforms = [bytes(52)]
        mat.all_stages = [stage, dummy]
        lod.materials = [mat]
    for name, vertices, faces in selections:
        lod.named_selections.append(odol.LodNamedSelection(
            name=name, faces=list(faces), vertices=list(vertices), is_sectional=name == 'camo',
            sections=[0] if name == 'camo' else []))
    if proxy:
        lod.named_selections.append(odol.LodNamedSelection(name='proxy:\\a\\b\\prox.001',
                                                           vertices=[0, 1, 2], faces=[1]))
        lod.proxies.append(odol.LodProxy('\\a\\b\\prox', (1.0, 0, 0, 0, 1.0, 0, 0, 0, 1.0, 0, 0, 0),
                                         1, len(lod.named_selections) - 1))
    lod.properties = list(properties)
    if version >= 52:
        lod.face_area_raw = struct.unpack('<I', struct.pack('<f', 3.5))[0]
    if version >= 68:
        lod.end_bool = True
    return lod


def build_odol(version, big=False, skeleton=False):
    """A two LOD binarised model (visual 1.0 + Geometry) of the given version."""
    m = odol.OdolModel(version=version)
    m.resolutions = [f32(1.0), f32(GEOMETRY)]
    info = m.info
    info.inv_inertia = (1.0, 0.0, 0.0, 0.0, 1.0, 0.0, 0.0, 0.0, 1.0)
    info.thermal = (0.0,) * 6
    info.bbox_min, info.bbox_max = (-1.0, -2.0, -3.0), (1.0, 2.0, 3.5)
    info.bounding_center = (0.5, 0.25, 0.0)
    info.mass, info.inv_mass = 40.0, 0.025
    info.mass_array = [10.0] * 4
    info.map_type = 22
    info.class_type = 'house'
    info.byte_indices = bytes([255] * (14 if version >= 56 else 12))
    if version >= 58:
        info.preferred_shadow_lods = [(-1, -1, -1), (0, 0, 0)]
    if skeleton:
        info.skeleton = odol.OdolSkeleton('bones', True, [odol.OdolSkeletonBone('door', ''),
                                                          odol.OdolSkeletonBone('leaf', 'door')])
    if version >= 56:
        m.residue = b'\xff\xff\xff\xff'       # these files never end with the last lod
    m.face_indicators = [odol.OdolFaceIndicator(), odol.OdolFaceIndicator()]
    m.lod_start, m.lod_end = [0, 0], [0, 0]
    m.lods = [
        odol_lod(version, 1, GEOMETRY, properties=[('class', 'house'), ('dammage', 'tent')],
                 selections=[('component01', range(4), range(2))], material=False),
        odol_lod(version, 0, 1.0, big=big, properties=[('lodnoshadow', '1')],
                 selections=[('camo', (0, 1), (0,)), ('Zbytek', (2,), ())], proxy=True),
    ]
    out = odol_header(version, 2)
    odol.OdolWriter(version).write(out, m)
    return bytes(out)


# --------------------------------------------------------------------------- command line

def test_no_arguments_shows_the_syntax_and_pauses(capsys):
    code, out, err = run(capsys)
    assert code == 1
    assert out == RULE
    assert err.startswith(BANNER % 'no_file' + '\nSyntax:\n\nDeP3d [+|-options..] AnyFolder | '
                          'Anyfile[.p3d] | any list | "comma,separated,list"\n'
                          'ALL options are case InSenSITive\n')
    assert '+|-#: list cmdline arg,u,ments (must be first character in first arg)\n' \
           'Specific options:\n<none> list type of p3d and nlods and verify integrity\n' in err
    assert err.endswith('+|-DLnn delete physical lod nn\n' + PAUSE)


@pytest.mark.parametrize('args', [['-P', '-'], ['-P', '+'], ['-P', '-?', 'x.p3d'], ['-Px', 'x.p3d'],
                                  ['-P', '-2', 'x.p3d'], ['-P', '-E', 'x.p3d'], ['-P', '-EQ', 'x.p3d'],
                                  ['-P', '-F', 'x.p3d'], ['-P', '-G', 'x.p3d'], ['-P', '-GS', 'x.p3d'],
                                  ['-P', '-GSname', 'x.p3d'], ['-P', '-L', 'x.p3d'],
                                  ['-P', '-LOD', 'x.p3d'], ['-P', '-DL', 'x.p3d'],
                                  ['-P', '-DLx', 'x.p3d'], ['-P', '-S3P', 'x.p3d'],
                                  ['-P', 'x.p3d', 'more'], ['-P']])
def test_bad_command_lines_show_the_syntax(capsys, args):
    code, out, err = run(capsys, *args)
    assert code == 1
    assert '\nSyntax:\n' in err and not err.endswith(PAUSE)
    assert out == RULE


def test_options_can_be_catenated_and_signed_either_way(capsys, tmp_path):
    path = write(tmp_path / 'm.p3d', plain_model())
    expected = RULE + 'Processing %s\nMLOD P3DM (arma) : nLods=3\nno errors\n' % path
    for args in (['-P', '-W'], ['-pW'], ['+p', '+W'], ['-wvP']):
        code, out, err = run(capsys, *args, path)
        assert (code, out, err) == (0, expected, BANNER % 'm.p3d')
    # (the syntax text also names -P-w, which is not taken)
    assert run(capsys, '-P-w', path)[0] == 1


def test_pause_unless_told_not_to(capsys, tmp_path):
    path = write(tmp_path / 'm.p3d', plain_model())
    code, out, err = run(capsys, path)
    assert code == 0 and err == BANNER % 'm.p3d' + PAUSE


def test_argument_listing(capsys, tmp_path):
    path = write(tmp_path / 'm.p3d', plain_model())
    code, out, err = run(capsys, '-#P', path)
    assert code == 0
    assert err == BANNER % 'm.p3d' + '<argvars(3) are:>\n'
    lines = out.split('\n')
    assert lines[1:5] == ['-#P', path, '</argvars>', '']
    assert lines[5:7] == ['=================', 'Processing %s' % path]
    # only as second character of the first argument
    assert run(capsys, '-P#', path)[2] == BANNER % 'm.p3d'


def test_banner_names_a_folder_in_full(capsys, tmp_path):
    write(tmp_path / 'sub' / 'm.p3d', plain_model())
    folder = str(tmp_path / 'sub')
    code, out, err = run(capsys, '-P', folder)
    assert code == 0 and err == BANNER % folder


def test_unknown_lod_name_shows_the_syntax_and_carries_on(capsys, tmp_path):
    path = write(tmp_path / 'm.p3d', plain_model())
    code, out, err = run(capsys, '-P', '-GL', '-lod=nonsense', path)
    assert code == 0
    assert '\nSyntax:\n' in err
    assert "Lod1: <1e+13 (Geometry)>\n  'class'='House'\n  'map'='house'\n" in out


# --------------------------------------------------------------------------- what the argument names

def test_missing_file(capsys, tmp_path):
    code, out, err = run(capsys, '-P', str(tmp_path / 'nothing.p3d'))
    assert code == 1
    assert err.startswith(BANNER % 'nothing.p3d' + "\nfile doesn't exist\n\nSyntax:\n")


def test_extension_is_optional(capsys, tmp_path):
    write(tmp_path / 'm.p3d', plain_model())
    name = str(tmp_path / 'm')
    code, out, err = run(capsys, '-P', name)
    assert code == 0 and out.startswith(RULE + 'Processing %s\nMLOD P3DM' % name)


def test_not_a_model(capsys, tmp_path):
    path = write(tmp_path / 'junk.p3d', b'junk and more')
    code, out, err = run(capsys, '-P', path)
    assert code == 11
    # the message shows the header behind its first character that is not of "ODOL"
    assert out == RULE + 'Processing %s\n\nunk: bad header\n' % path


def test_folder_scan_is_recursive_and_stops_at_an_error(capsys, tmp_path):
    a = write(tmp_path / 'd' / 'a.p3d', plain_model())
    b = write(tmp_path / 'd' / 'sub' / 'b.p3d', plain_model())
    write(tmp_path / 'd' / 'readme.txt', b'not a model')
    code, out, err = run(capsys, '-P', str(tmp_path / 'd'))
    assert code == 0
    assert out == RULE + ''.join('Processing %s\nMLOD P3DM (arma) : nLods=3\nno errors\n' % p
                                 for p in (a, b))
    write(tmp_path / 'd' / 'b.p3d', b'MLOD' + bytes(8) + b'x')
    code, out, err = run(capsys, '-P', str(tmp_path / 'd'))
    assert code != 0 and 'sub' not in out


def test_list_file_and_csv(capsys, tmp_path):
    a = write(tmp_path / 'a.p3d', plain_model())
    b = write(tmp_path / 'sub' / 'b.p3d', plain_model())
    one = 'Processing %s\nMLOD P3DM (arma) : nLods=3\nno errors\n'
    listing = write(tmp_path / 'models.lst', ('%s\r\n%s\r\n' % (a, tmp_path / 'sub')).encode())
    code, out, err = run(capsys, '-P', listing)
    assert code == 0
    assert out == (RULE + 'Reading %s\n' % a + one % a + 'Reading %s\n' % (tmp_path / 'sub')
                   + one % b + 'done\n')
    code, out, err = run(capsys, '-P', '%s,%s' % (a, b))
    assert code == 0 and out == RULE + one % a + one % b
    empty = write(tmp_path / 'empty.txt', b'')
    code, out, err = run(capsys, '-P', empty)
    assert code == 1 and out == RULE + 'cannot load %s\n' % empty
    listing = write(tmp_path / 'bad.lst', ('%s\nmissing.p3d\n%s\n' % (a, b)).encode())
    code, out, err = run(capsys, '-P', listing)
    assert code == 1 and "file doesn't exist" in err and 'done' not in out and b not in out


def make_pbo(path, files):
    out = bytearray()
    for name, data in files:
        out += name.encode() + b'\0' + struct.pack('<5I', 0, len(data), 0, 0, len(data))
    out += bytes(21)
    for name, data in files:
        out += data
    import hashlib
    out += b'\0' + hashlib.sha1(bytes(out)).digest()
    return write(path, bytes(out))


def test_models_inside_a_pbo(capsys, tmp_path):
    pbo = make_pbo(tmp_path / 'addon.pbo', [('readme.txt', b'hi'), ('a.p3d', plain_model()),
                                           ('sub\\b.p3d', build_odol(48))])
    code, out, err = run(capsys, '-P', '-S4', pbo)
    assert code == 0
    assert out == (RULE + 'Processing %s\n' % pbo
                   + 'Processing a.p3d\nMLOD P3DM (arma) : nLods=3\n<Named Selections...>\n'
                     ' Lod 1:\t1e+13 (Geometry)\n  sel\n</Named Selections>\n'
                   + 'Processing sub\\b.p3d\nODOL 48 (Arma2 lzo) : nLods=2\n<Named Selections...>\n'
                     ' Lod 0:\t1e+13 (Geometry)\n  component01\n'
                     ' Lod 1:\t1.0\n  camo\n  proxy:\\a\\b\\prox.001\n  zbytek\n'
                     '</Named Selections>\n')
    # nothing inside a pbo is changed or extracted
    for option in ('-FX', '-T', '-Em', '-Es', '-O', '-GSa=b', '-DL0'):
        assert run(capsys, '-P', option, pbo)[0] == 1
    nothing = make_pbo(tmp_path / 'none.pbo', [('readme.txt', b'hi')])
    code, out, err = run(capsys, '-P', nothing)
    assert code == 0 and err.endswith('no p3ds found in pbo\n')


# --------------------------------------------------------------------------- lists

def test_named_selections(capsys, tmp_path):
    path = write(tmp_path / 'm.p3d', untidy_model())
    head = RULE + 'Processing %s\n' % path
    warning = ('\n***warning***%s:physical lod 0: named selection \'sel \' contains trailing '
               'space(s)\nUse deP3d +fx to fix it\n\n' % path)
    opened = head + warning + 'MLOD P3DM (arma) : nLods=2\nno errors\n<Named Selections...>\n'
    code, out, err = run(capsys, '-P', '-S0', path)
    assert code == 0
    assert out == opened + (' Lod 0:\t1.0\n  proxy:\\a\\prox.001\n  sel\n'
                            ' Lod 1:\t1e+13 (Geometry)\n</Named Selections>\n')
    # 2: keep the letter case, 4: skip lods without, 8: no proxies
    code, out, err = run(capsys, '-P', '-S14', path)
    assert out == opened + ' Lod 0:\t1.0\n  sel\n</Named Selections>\n'
    # 16: one list for the model; no number at all means every bit
    for option in ('-S16', '-S'):
        code, out, err = run(capsys, '-P', option, path)
        assert out.startswith(opened + '  ')
        assert ' Lod' not in out
    assert run(capsys, '-P', '-S', path)[1] == opened + '  sel\n</Named Selections>\n'


def test_file_list(capsys, tmp_path):
    path = write(tmp_path / 'm.p3d', untidy_model())
    code, out, err = run(capsys, '-P', '-FL0', path)
    assert code == 0
    assert out.split('no errors\n')[1] == ('\\a\\tex_co.paa\na\\b\\c.paa\na\\b\\m.rvmat\n'
                                           'a\\b\\tex_co.paa\na\\prox.p3d\np:\\a\\m.rvmat\n')
    # 1: file order, 2: as written (no number: both)
    for option in ('-FL3', '-FL'):
        code, out, err = run(capsys, '-P', option, path)
        assert out.split('no errors\n')[1] == ('P:\\a\\M.rvmat\na\\b\\m.rvmat\n\\A\\Tex_CO.paa\n'
                                               'a\\b\\c.paa\na\\b\\tex_co.paa\nA\\Prox.p3d\n')


def test_property_list(capsys, tmp_path):
    path = write(tmp_path / 'm.p3d', untidy_model())
    code, out, err = run(capsys, '-P', '-GL', path)
    assert code == 0
    assert out.split('no errors\n')[1] == ("Lod0: <1.0>\nLod1: <1e+13 (Geometry)>\n"
                                           "  'class'='House'\n  'dammage'='tent'\n")
    assert run(capsys, '-P', '-LL', path)[1] == out
    # 1 unsorted, 2 names as written, 4 only lods that have some
    code, out, err = run(capsys, '-P', '-GL7', path)
    assert out.split('no errors\n')[1] == ("Lod1: <1e+13 (Geometry)>\n"
                                           "  'dammage'='tent'\n  'Class'='House'\n")
    # a name: only lods having that property
    code, out, err = run(capsys, '-P', '-GLCLASS', path)
    assert out.split('no errors\n')[1].startswith('Lod1: <')
    assert run(capsys, '-P', '-GLnothere', path)[1].endswith('no errors\n')
    # lod= by index, by resolution, by name
    geometry = "Lod%d: <1e+13 (Geometry)>\n  'class'='House'\n  'dammage'='tent'\n"
    assert run(capsys, '-P', '-GL', '-lod=1', path)[1].endswith('no errors\n' + geometry % 1)
    for lod in ('1e13', '1.0e13', 'geometry', 'GEOMETRY'):
        assert run(capsys, '-P', '-GL', '-lod=' + lod, path)[1].endswith('no errors\n' + geometry % -1)
    assert run(capsys, '-P', '-GL', '-lod=all', path)[1] == run(capsys, '-P', '-GL', path)[1]


def test_bounding_box_and_model_info_lines(capsys, tmp_path):
    path = write(tmp_path / 'o.p3d', build_odol(73))
    code, out, err = run(capsys, '-P', '-LB', path)
    assert code == 0
    assert out == (RULE + 'Processing %s\nODOL 73 (Arma3) : nLods=2\nno errors\n' % path
                   + 'box min:  -1.00, -2.00, -3.00\nbox max:   1.00,  2.00,  3.50\n'
                     'size:\t   2.00      x   6.50\ncog (bounding center):   0.50,  0.25,  0.00\n')
    code, out, err = run(capsys, '-P', '-GL4', path)
    assert out.split('no errors\n')[1] == (
        "modelinfo.class=house\nmodelinfo.damage=\nmodelinfo.map=hide\n"
        "Lod0: <1e+13 (Geometry)>\n  'class'='house'\n  'dammage'='tent'\n"
        "Lod1: <1.0>\n  'lodnoshadow'='1'\n")
    # an MLOD has no model info: nothing is printed
    mlod = write(tmp_path / 'm.p3d', plain_model())
    assert run(capsys, '-P', '-LB', mlod)[1].endswith('no errors\n')


# --------------------------------------------------------------------------- extraction

def test_extraction_needs_a_binarised_model(capsys, tmp_path):
    path = write(tmp_path / 'm.p3d', plain_model())
    code, out, err = run(capsys, '-P', '-Em', path)
    assert code == 1 and err.endswith('not an odol, or no rvmats\n')
    for option in ('-Es', '-Ex'):
        code, out, err = run(capsys, '-P', option, path)
        assert code == 1 and err.endswith('DeP3d is not in odolArma format\n')
    # inside a folder scan those models are passed over
    assert run(capsys, '-P', '-Es', str(tmp_path))[0] == 0


def test_extract_rvmats(capsys, tmp_path):
    path = write(tmp_path / 'o.p3d', build_odol(48))
    code, out, err = run(capsys, '-P', '-Em', path)
    assert code == 0
    text = out.split('no errors\n')[1]
    assert '//ExtractRvmats from o.p3d\n' in text
    assert 'class M//a\\b\\M.rvmat\n{\n' in text and text.endswith('//};end class M\n')


def test_extract_skeleton(capsys, tmp_path):
    path = write(tmp_path / 'o.p3d', build_odol(73, skeleton=True))
    code, out, err = run(capsys, '-P', '-Ex', path)
    assert code == 0 and out.endswith('no errors\nskelname=bones\n')
    code, out, err = run(capsys, '-P', '-Es', path)
    assert code == 0 and out.endswith('no errors\noutput is to o.cfg\n')
    text = (tmp_path / 'o.cfg').read_text()
    assert 'class cfgSkeletons' in text and '"leaf"\t,"door"' in text
    assert 'sections[]=' in text and '"camo"' in text
    # without skeleton there is no name to print, and no error either
    plain = write(tmp_path / 'p.p3d', build_odol(73))
    code, out, err = run(capsys, '-P', '-Ex', plain)
    assert code == 0 and out.endswith('no errors\n')


# --------------------------------------------------------------------------- changes

def test_set_property_in_one_lod(capsys, tmp_path):
    path = write(tmp_path / 'm.p3d', plain_model())
    code, out, err = run(capsys, '-P', '-GSfoo=bar', '-lod=0', path)
    assert code == 0
    assert out.split('no errors\n')[1] == (
        "Lod0: <0.0>\n  'foo'='bar'\nsaving file\nCreating temp file %s...\n"
        "Output is to 'm.p3d'\n" % (tmp_path / 'm.new.p3d'))
    assert not (tmp_path / 'm.new.p3d').exists()
    p = reopen(path)
    assert p.p3d_get_property('foo', 0) == 'bar' and p.p3d_get_property('foo', 1) is None
    # by lod name; an unchanged value changes nothing ("no changes" is not an error)
    code, out, err = run(capsys, '-P', '-GSmap=tree', '-lod=Geometry', path)
    assert code == 0 and reopen(path).p3d_get_property('map', GEOMETRY) == 'tree'
    before = open(path, 'rb').read()
    code, out, err = run(capsys, '-P', '-GSmap=tree', '-lod=Geometry', path)
    assert code == 0 and out.endswith('no errors\n') and open(path, 'rb').read() == before
    # no such lod
    code, out, err = run(capsys, '-P', '-GSa=b', '-lod=99', path)
    assert code == 0 and out.endswith('no errors\n')


def test_set_property_in_all_lods_only_replaces(capsys, tmp_path):
    path = write(tmp_path / 'm.p3d', make_mlod([
        make_lod(1.0, taggs=[prop('keep', '1')]), make_lod(2.0),
        make_lod(GEOMETRY, mass=[1] * 4, taggs=[prop('keep', '2')])]))
    code, out, err = run(capsys, '-P', '-GSkeep=9', path)
    assert code == 0 and 'saving file\n' in out
    p = reopen(path)
    assert [p.p3d_get_property('keep', i) for i in range(3)] == ['9', None, '9']
    # nothing has it: nothing is written
    before = open(path, 'rb').read()
    code, out, err = run(capsys, '-P', '-GSnew=1', path)
    assert code == 0 and out.endswith('no errors\n') and open(path, 'rb').read() == before


def test_delete_property(capsys, tmp_path):
    path = write(tmp_path / 'm.p3d', make_mlod([
        make_lod(1.0, taggs=[prop('gone', '1'), prop('stay', '1')]),
        make_lod(GEOMETRY, mass=[1] * 4, taggs=[prop('gone', '2')])]))
    code, out, err = run(capsys, '-P', '-GDgone', '-lod=0', path)
    assert code == 0
    p = reopen(path)
    assert p.p3d_get_property('gone', 0) is None and p.p3d_get_property('gone', 1) == '2'
    code, out, err = run(capsys, '-P', '-GDGONE', path)
    assert code == 0 and reopen(path).p3d_get_property('gone', 1) is None
    assert reopen(path).p3d_get_property('stay', 0) == '1'


def test_fix(capsys, tmp_path):
    path = write(tmp_path / 'm.p3d', untidy_model())
    code, out, err = run(capsys, '-P', '-FX', path)
    assert code == 0
    assert out.split('no errors\n')[1] == (
        '2 changes found for leading slash\n3 changes found for upper case\n'
        '1 obsolete flags removed\n1 changes found for trailing spaces and/or control chars\n'
        '1 changes found for dammage=anything\nsaving file\n'
        'Creating temp file %s...\nOutput is to \'m.p3d\'\n'
        'total files changed 1\ntotal changes changed 1\n' % (tmp_path / 'm.new.p3d'))
    p = reopen(path)
    faces = p.p3d_get_lod(0).faces
    assert [(f.texture, f.material) for f in faces] == [('a\\tex_co.paa', 'a\\m.rvmat'),
                                                        ('a\\b\\c.paa', '')]
    assert faces[1].flags == 0
    assert [t.name for t in p.p3d_get_lod(0).named_selections] == ['sel', 'proxy:\\A\\Prox.001']
    assert p.p3d_get_property('dammage', 1) is None and p.p3d_get_property('damage', 1) == 'tent'
    assert p.p3d_has_trailing_spaces() == 0
    # the proxy's upper case cannot be repaired (what the file list returns for a proxy is a
    # copy), so it is counted - and the model rewritten - on every pass
    code, out, err = run(capsys, '-P', '-R', path)
    assert code == 0
    assert '0 changes found for leading slash\n1 changes found for upper case\n' in out
    assert out.endswith("Output is to 'm.p3d'\ntotal files changed 1\ntotal changes changed 1\n")
    # nothing left to do: the file is left alone
    clean = write(tmp_path / 'clean.p3d', plain_model().replace(b'House', b'house'))
    before = open(clean, 'rb').read()
    code, out, err = run(capsys, '-P', '-FX', clean)
    assert code == 0 and open(clean, 'rb').read() == before
    assert out.endswith('0 changes found for dammage=anything\n'
                        'total files changed 0\ntotal changes changed 0\n')


def test_fix_turns_warnings_as_errors_off(capsys, tmp_path):
    path = write(tmp_path / 'm.p3d', untidy_model())
    assert run(capsys, '-P', '-W', '-FX', path)[0] == 0
    assert reopen(path).p3d_has_trailing_spaces() == 0


def test_fix_a_binarised_model(capsys, tmp_path):
    path = write(tmp_path / 'o.p3d', build_odol(48))
    code, out, err = run(capsys, '-P', '-FX', path)
    assert code == 0
    assert '0 changes found for leading slash\n3 changes found for upper case\n' in out
    assert '1 changes found for dammage=anything\nsaving file\n' in out
    p = reopen(path)
    assert p.p3d_GetType() == 48
    visual = p.p3d_get_lod(1)
    assert visual.textures == ['a\\b\\tex_co.paa'] and visual.materials[0].name == 'a\\b\\m.rvmat'
    assert p.p3d_get_property('damage', 0) == 'tent' and p.p3d_get_property('dammage', 0) is None
    assert p.p3d_GetModelInfo().destruct_type == 'tent'


def test_geometry_properties_reach_the_model_info(capsys, tmp_path):
    path = write(tmp_path / 'o.p3d', build_odol(73))
    code, out, err = run(capsys, '-P', '-GSmap=tree', '-lod=Geometry', path)
    assert code == 0
    assert 'modelinfo.class=house\nmodelinfo.damage=\nmodelinfo.map=tree\n' in out
    assert reopen(path).p3d_GetModelInfo().p3dinfo_get_mapinfo_type_str() == 'tree'


def test_verify_option(capsys, tmp_path):
    path = write(tmp_path / 'm.p3d', plain_model())
    code, out, err = run(capsys, '-PV', '-GSa=b', '-lod=0', path)
    temp = tmp_path / 'm.new.p3d'
    assert code == 0
    assert out.endswith('Creating temp file %s...\nVerifying %s...\nMLOD P3DM (arma) : nLods=3\n'
                        "Output is to 'm.p3d'\n" % (temp, temp))


def test_test_option_writes_a_copy(capsys, tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    for name, data, line in (('m.p3d', plain_model(), 'MLOD P3DM (arma) : nLods=3'),
                             ('o.p3d', build_odol(48), 'ODOL 48 (Arma2 lzo) : nLods=2')):
        write(tmp_path / name, data)
        code, out, err = run(capsys, '-P', '-T', name)
        assert code == 0
        assert out == (RULE + 'Processing %s\n%s\nno errors\n\ncreating testfile test.p3d....\n'
                       'verifying testfile....\n%s\n' % (name, line, line))
        assert (tmp_path / 'test.p3d').read_bytes() == data


def test_delete_lod(capsys, tmp_path):
    mlod = write(tmp_path / 'm.p3d', plain_model())
    code, out, err = run(capsys, '-P', '-DL1', mlod)
    assert code == 40 and err.endswith('no lod to delete')
    assert out.endswith('no errors\ntotal files changed 0\ntotal changes changed 0\n')
    path = write(tmp_path / 'o.p3d', build_odol(73))
    code, out, err = run(capsys, '-P', '-DL1', path)
    assert code == 0 and 'saving file\n' in out
    p = reopen(path)
    assert p.p3d_GetLodCount() == 1 and p.p3d_get_lod(0).resolution == f32(GEOMETRY)
    assert p._odol.resolutions == [f32(GEOMETRY)] and p._odol.info.preferred_shadow_lods == [(0, 0, 0)]
    assert run(capsys, '-P', '-DL5', path)[0] == 40


# --------------------------------------------------------------------------- conversion

def test_origami(capsys, tmp_path):
    path = write(tmp_path / 'o.p3d', build_odol(48))
    code, out, err = run(capsys, '-P', '-O', path)
    assert code == 0
    assert out.split('no errors\n')[1] == ('converting to type 6\nCreating temp file %s...\n'
                                           "Output is to 'o.p3d'\n" % (tmp_path / 'o.new.p3d'))
    p = reopen(path)
    assert p.p3d_IsMlod() and p.p3d_GetLodCount() == 2
    first, geometry = p.p3d_get_lod(0), p.p3d_get_lod(1)
    # the Geometry lod, once as lod 1.0 and once as itself
    assert (first.resolution, geometry.resolution) == (1.0, f32(GEOMETRY))
    assert len(first.points) == len(geometry.points) == 4
    # points are moved by the bounding centre; faces turn the other way round
    source = open_bytes(build_odol(48))[0].p3d_get_lod(0)
    assert [pt[:3] for pt in first.points] == [(f32(x + 0.5), f32(y + 0.25), z)
                                               for x, y, z in source.points]
    assert [pt[3] for pt in first.points] == [0, 1, 2, 0]
    assert [[v[0] for v in f.vertices[:f.n]] for f in first.faces] == [[3, 2, 1, 0], [3, 2, 0]]
    assert all(f.texture == '' and f.material == '' for f in first.faces)
    assert p.p3d_get_property('class', 0) == p.p3d_get_property('class', 1) == 'house'
    assert [t.name for t in first.named_selections] == ['component01']
    # only the Geometry copy carries the mass: the model's, shared between the points
    assert first.find_tagg(4) is None and geometry.find_tagg(4).floats() == [10.0] * 4


def test_origami_without_geometry_uses_the_first_visual_lod(tmp_path):
    data = build_odol(73)
    p, rc, _ = open_bytes(data)
    assert rc == 0
    del p._lods[0]                       # (the Geometry lod is stored first)
    target = str(tmp_path / 'out.p3d')
    assert p.p3d_Create(target, 6) == 0
    q = reopen(target)
    assert [lod.resolution for lod in q._lods] == [1.0, f32(GEOMETRY)]
    assert len(q.p3d_get_lod(0).points) == len(q.p3d_get_lod(1).points) == 4
    # nothing up to 100: no origami
    p, rc, _ = open_bytes(data)
    del p._lods[1]
    p._lods[0].resolution = f32(MEMORY)
    messages = []
    p.GetIO().io_SetStdioCallBack(lambda text: messages.append(text) or True)
    assert p.p3d_Create(target, 6) == 14
    assert 'cannot be converted to origami. There is no geolod' in ''.join(messages)


def test_origami_is_for_binarised_models(capsys, tmp_path):
    path = write(tmp_path / 'm.p3d', plain_model())
    before = open(path, 'rb').read()
    code, out, err = run(capsys, '-P', '-O', path)
    assert code == 0
    assert out.endswith('no errors\norigami can only happen for arma/dayz binarised p3ds\n')
    assert open(path, 'rb').read() == before


def test_hidden_mlod_conversion(capsys, tmp_path):
    # $ (what the syntax text calls -2): an Arma MLOD is left alone ...
    path = write(tmp_path / 'm.p3d', plain_model())
    code, out, err = run(capsys, '-P', '-$', path)
    assert code == 0 and out.endswith('converting to type 2\nsource is already an arma mlod\n')
    # ... an OFP one is rewritten as Arma MLOD ...
    p, rc, _ = open_bytes(plain_model())
    sp3x = str(tmp_path / 'old.p3d')
    assert p.p3d_Create(sp3x, 1) == 0 and reopen(sp3x).p3d_GetType() == 1
    code, out, err = run(capsys, '-P', '-$', sp3x)
    assert code == 0 and "Output is to 'old.p3d'\n" in out
    assert reopen(sp3x).p3d_GetType() == 2
    # ... and a binarised Arma model is refused
    binarised = write(tmp_path / 'o.p3d', build_odol(48))
    before = open(binarised, 'rb').read()
    code, out, err = run(capsys, '-P', '-$', binarised)
    assert code == 14
    assert out.endswith('converting to type 2\nCreating temp file %s...\n\n%s DeP3d:undecodable '
                        'for origami\nno changes\n' % ((tmp_path / 'o.new.p3d',) * 2))
    assert open(binarised, 'rb').read() == before and not (tmp_path / 'o.new.p3d').exists()


# --------------------------------------------------------------------------- bisbox.depbo: writing ODOL

@pytest.mark.parametrize('version', [40, 43, 48, 50, 52, 58, 64, 67, 68, 70, 73, 75])
@pytest.mark.parametrize('big', [False, True])
def test_odol_writer_round_trip(version, big, tmp_path):
    data = build_odol(version, big=big, skeleton=True)
    p, rc, message = open_bytes(data)
    assert rc == 0, message
    assert p.p3d_GetType() == version and p.p3d_GetLodCount() == 2
    assert [lod.resolution for lod in p._lods] == [f32(GEOMETRY), 1.0]
    assert max(p._odol.lod_end) == len(data) - len(p._odol.residue)
    visual = p.p3d_get_lod(1)
    assert len(visual.points) == (400 if big else 4) and visual.faces == [(0, 1, 2, 3), (0, 2, 3)]
    assert visual.materials[0].stage_textures[0].texture == 'a\\b\\tex_nohq.paa'
    assert visual.proxies[0].name == '\\a\\b\\prox'
    target = str(tmp_path / 'copy.p3d')
    assert p.p3d_Create(target, version) == 0
    assert open(target, 'rb').read() == data


def test_large_tables_are_compressed():
    assert len(build_odol(48, big=True)) < len(build_odol(64, big=True)) + 64
    for version in (43, 48, 73):
        small, large = build_odol(version), build_odol(version, big=True)
        raw = 396 * (12 + 4 + 4 + (4 if version > 43 else 8 + 8))
        assert len(large) - len(small) < raw


def test_write_array_layouts():
    def packed(raw, elsize, flags):
        out = bytearray()
        odol.write_array(out, raw, elsize, flags)
        return bytes(out)

    plain = odol.CA_COUNT_LONG | odol.CA_LZO
    assert packed(b'', 4, odol.CA_COUNT_LONG) == bytes(4)
    assert packed(b'abcd', 2, 0) == b'abcd'
    assert packed(b'abcd', 2, odol.CA_COUNT_SHORT) == b'\x02\x00abcd'
    # identical elements collapse to one where a fill byte is allowed
    assert packed(b'ab' * 5, 2, plain | odol.CA_FILL) == b'\x05\0\0\0\x01ab'
    assert packed(b'ab' * 5, 2, plain) == b'\x05\0\0\0' + b'ab' * 5
    assert packed(b'abac', 2, plain | odol.CA_FILL) == b'\x02\0\0\0\x00abac'
    assert packed(b'', 2, plain | odol.CA_FILL) == bytes(5)
    # 1024 bytes and up are compressed; from v64 on a flag says whether
    data = bytes(range(256)) * 4
    short = data[:1020]
    assert packed(short, 4, plain) == struct.pack('<I', 255) + short
    for flags in (plain, odol.CA_COUNT_LONG | odol.CA_LZSS):
        blob = packed(data, 4, flags)
        assert len(blob) < 1024 and blob[:4] == struct.pack('<I', 256)
        assert odol.read_array(odol.Reader(blob), 4, flags) == (data, 256)
    explicit = plain | odol.CA_EXPLICIT
    assert packed(short, 4, explicit)[4] == 2
    rng = random.Random(7)
    noise = bytes(rng.randrange(256) for _ in range(64))
    assert packed(noise, 4, explicit) == struct.pack('<I', 16) + b'\0' + noise
    for raw in (short, noise, data):
        assert odol.read_array(odol.Reader(packed(raw, 4, explicit)), 4, explicit)[0] == raw


def test_unusual_bool_bytes_survive():
    data = bytearray(build_odol(48))
    p, rc, _ = open_bytes(bytes(data))
    assert p.p3d_GetModelInfo().auto_center is False
    at = 12 + 8 + 4 * 6 + 12 + 12 + 24 + 36 + 36      # ModelInfo.autoCenter of a v48 file
    data[at] = 7
    p, rc, _ = open_bytes(bytes(data))
    assert rc == 0 and p.p3d_GetModelInfo().auto_center == 7
    out = bytearray(data[:12])
    odol.OdolWriter(48).write(out, p._odol)
    assert out == data


def test_packed_normals():
    k = -1.0 / 511.0
    assert odol.unpack_normal(0) == (0.0, 0.0, 0.0)
    assert odol.unpack_normal(1 | 2 << 10 | 3 << 20) == (k, 2 * k, 3 * k)
    assert odol.unpack_normal(0x3FF) == (-k, 0.0, 0.0)
    # z is only decoded next to a non-zero x
    assert odol.unpack_normal(5 << 20) == (0.0, 0.0, 0.0)
    signs = [struct.pack('<f', c)[3] >> 7 for c in odol.unpack_normal(1)]
    assert signs == [1, 0, 1]


def test_dayz_fixture_survives_a_rewrite(tmp_path, capsys):
    path = write(tmp_path / 'f.p3d', open(FIXTURE, 'rb').read())
    before = reopen(path)
    code, out, err = run(capsys, '-P', '-GSmap=tree', '-lod=Geometry', path)
    assert code == 0
    after = reopen(path)
    assert after.p3d_GetType() == 56 and after.p3d_IsDayz()
    assert after.p3d_GetModelInfo().p3dinfo_get_mapinfo_type_str() == 'tree'
    for a, b in zip(before._lods, after._lods):
        assert (a.resolution, a.points, a.faces, a.normals_raw, a.textures) == \
               (b.resolution, b.points, b.faces, b.normals_raw, b.textures)
        assert [m.name for m in a.materials] == [m.name for m in b.materials]


def test_renaming_a_listed_file(tmp_path):
    p, rc, _ = open_bytes(build_odol(48))
    seen = []
    name = p.p3d_GetGenStringFilenames(1)
    while name is not None:
        seen.append(name)
        p._set_current_filename(name.upper())
        name = p.p3d_GetGenStringFilenames(0)
    assert seen == ['a\\b\\M.rvmat', 'a\\b\\s.bisurf', 'a\\b\\tex_nohq.paa', 'A\\B\\Tex_CO.paa',
                    'A\\B\\Tex_CO.paa', 'a\\b\\prox.p3d', 'a\\b\\prox.p3d']
    visual = p.p3d_get_lod(1)
    assert visual.materials[0].name == 'A\\B\\M.RVMAT'
    assert visual.materials[0].surface_file == 'A\\B\\S.BISURF'
    assert visual.textures == ['A\\B\\TEX_CO.PAA']
    # a proxy comes back normalised: that copy is not the stored name
    assert visual.proxies[0].name == '\\a\\b\\prox'


# --------------------------------------------------------------------------- the shared option parser

def test_universal_options():
    state = dep3d._Universal()
    assert (state.pause, state.warnings_are_errors, state.verify) == (True, False, False)
    for letter in 'pwv#':
        assert dep3d._parse_universal(letter, state)
    assert (state.pause, state.warnings_are_errors, state.verify) == (False, True, True)
    for letter in '?x2':
        assert not dep3d._parse_universal(letter, state)
    assert [dep3d._option_start(a) for a in ('-p', '+p', '-', '+', 'file', '')] == [1, 1, -1, -1, 0, 0]


def test_option_numbers():
    assert dep3d._leading_integer('S12', 1) == (12, 3)
    assert dep3d._leading_integer('S', 1) == (-1, 1)
    assert dep3d._leading_integer('S3P', 1) == (-1, 1)
    assert dep3d._leading_integer('S0x10', 1) == (16, 2)


def test_arma3_models_do_not_end_with_the_last_lod():
    data = build_odol(73)
    assert open_bytes(data)[1] == 0
    p, rc, message = open_bytes(data[:-4])
    assert rc == 12 and 'premature EOF' in message
    assert open_bytes(build_odol(52) + b'x')[1] == 7          # older ones must
