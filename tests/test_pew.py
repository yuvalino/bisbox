"""Tests for bisbox.depbo.pew (DePew and the Pew* tables).

Every project is synthetic: the helpers below write pew files byte by byte,
independently of the code under test.
"""

import os
import struct
from array import array

import pytest

from bisbox.depbo import brand
from bisbox.depbo import pew as pewmod
from bisbox.depbo.chains import uLongPair
from bisbox.depbo.math3d import Matrix4, Vector3
from bisbox.depbo.pew import (DePew, PewArtificialObject, PewBounds, PewError, PewObjectTemplate, PewObjects,
                              PewTerrainMaterials)
from bisbox.depbo.strings import BisError


# --------------------------------------------------------------------------------------
# builders
# --------------------------------------------------------------------------------------

def u16(v): return struct.pack('<H', v & 0xFFFF)
def u32(v): return struct.pack('<I', v & 0xFFFFFFFF)
def f32(*v): return struct.pack('<%df' % len(v), *v)
def f64(*v): return struct.pack('<%dd' % len(v), *v)


def s(text):
    """A sized string: length (with the NUL), text, NUL."""
    raw = text.encode('latin-1') + b'\0'
    return u32(len(raw)) + raw


def table(*records):
    return u32(len(records)) + b''.join(records)


def matrix(rows):
    """Four rows of three (orientation, then position) as stored: column by column."""
    f = [c for row in rows for c in row]
    return f32(*[f[i + 3 * j] for i in range(3) for j in range(4)])


IDENT = ((1, 0, 0), (0, 1, 0), (0, 0, 1))
ROTATED = ((0, 0, -1), (0, 1, 0), (1, 0, 0), (30, 0, 40))


def template(tid, filename, name, otype=1, outline=-1, colour=-1, gb=(0, 0), gc=(0, 0, 0), rb=(0, 0),
             rc=(0, 0, 0), flag=1, rs=(0, 50, 50), rr=(0, 20, 20), ro=(0, 180, 180), road=None,
             aobjects=(), marker=1):
    out = s(filename) + s(name) + u32(otype) + u32(outline) + u32(colour) + f64(*gb) + u32(tid)
    out += f32(*gc) + f64(*rb) + f32(*rc) + u16(flag)
    for b in (rs, rr, ro):
        out += u16(b[0]) + f64(b[1], b[2])
    if road:
        out += u16(1) + matrix(road[0]) + matrix(road[1])
    else:
        out += u16(0)
    out += table(*[s(n) + u32(unk) + u32(len(pts)) + b''.join(f32(*p) for p in pts) for n, unk, pts in aobjects])
    return out + u32(marker)


def obj(oid, tid, rows=None, name='', rel=0.0, scale=1.0, flags=0, valid=1):
    if not valid:
        return u16(0)
    rows = rows or (IDENT + ((0, 0, 0),))
    return (u16(valid) + u16(flags) + u32(oid) + matrix(rows) + f64(scale) + s(name) + f32(rel) +
            u32(-1) + u32(-1) + u32(tid))


def layer_default(shift, name, materials, indexes):
    out = u32(shift) + s(name) + u16(1)
    out += table(*[u32(v) + s(n) + u32(t) for v, n, t in materials])
    return out + b''.join(u32(i) for i in indexes)


def layer_other(shift, name, g1, g2, g3, unk=0):
    return (u32(shift) + s(name) + u16(0) + b''.join(u32(i) for i in g1) + b''.join(u32(i) for i in g2) +
            bytes(g3) + u16(unk))


def zone_common(name, points, vals=(1, 2, 3), v4=7):
    return (u16(1) + u16(0) + s(name) + u32(vals[0]) + u32(vals[1]) + u32(vals[2]) + u32(len(points)) +
            b''.join(u32(p) for p in points) + u32(v4))


def build_pew(version=60, data_path='ca\\data', object_path='', grid=10.0, segment=480.0, classname='',
              ofp_textures=(), templates=(), ofp_terrains=None, ofp_forests=None, roads=None, dims=(0, 0),
              heights=(), objects=(), selected='', layers=(), named_zones=(), road_blocks=(), alt_zones=(),
              keypoints=(), backgrounds=(), selections=(), sel_value=4, tail=b'', filesize=None):
    def elevations():
        out = u32(dims[0]) + u32(dims[1])
        if dims[0] and dims[1]:
            out += f32(*heights)
            if version != 28:
                out += bytes(4 * (dims[0] >> 2) * (dims[1] >> 2))
        return out + u32(0)
    body = b''
    if version == 28:
        body += elevations()            # a type 28 file is read with this grid twice
    body += table(*ofp_textures) + table(*templates)
    body += u16(1) if ofp_terrains is None else u16(0) + table(*ofp_terrains)
    body += u16(1) if ofp_forests is None else u16(0) + table(*ofp_forests)
    body += u16(1) if roads is None else u16(0) + table(*roads[0]) + table(*roads[1])
    body += elevations()
    body += table(*objects)
    body += u32(len(layers)) + s(selected) + b''.join(layers)
    body += table(*named_zones) + table(*road_blocks) + table(*alt_zones) + table(*keypoints)
    body += table(*backgrounds) + u32(sel_value) + table(*selections) + tail
    if version == 28:
        return b'POSEW28' + body
    rest = u32(0) + s(data_path) + s(object_path) + f32(grid, segment) + s(classname) + body
    total = 11 + len(rest)
    return b'POSEW%d' % version + u32(total if filesize is None else filesize) + rest


def build_simple(version=60, **kw):
    """8x8 terrain, 2 templates, 4 object slots (one deleted), one layer with two materials."""
    args = dict(
        templates=[template(1, 'ca\\buildings\\house.p3d', 'house', otype=2, marker=0, gb=(4, 6), rb=(4, 6)),
                   template(5, 'ca\\plants\\tree one.p3d', 'tree one', gc=(1.5, 0.25, -2.0))],
        dims=(8, 8), heights=[float(i) for i in range(64)],
        objects=[obj(0, 1, IDENT + ((10.5, 3.0, 20.25),), rel=0.5),
                 obj(1, 5, ROTATED, name='oak'),
                 obj(2, 0, valid=0),
                 obj(3, 5, ROTATED)],
        selected='base',
        layers=[layer_default(1, 'base', [(1, '--sea--', 0), (64, 'grass.rvmat', 0)], [i % 2 for i in range(16)])])
    args.update(kw)
    return build_pew(version, **args)


def build_full(version=60, **kw):
    """Every section filled in."""
    road = (IDENT + ((1, 2, 3),), IDENT + ((4, 5, 6),))
    tex = u32(3) + s('tex') + s('tex.pac') + s('tex2.pac') + bytes(range(14)) + u32(9)
    terrain = s('terr') + bytes(range(11)) + table(s('surf') + bytes(range(16)) + bytes(range(16, 32)))
    forest = s('forest') + b''.join(u32(i) for i in range(7))

    def term(n, v): return s(n) + u32(v)
    def curve(n, v, t): return term(n, v) + struct.pack('<h', t)
    def straight(n, v, t, c): return curve(n, v, t) + u16(c)
    a_road = (s('road') + u32(1) + u32(2) + u16(1) + f64(6.0, 25.0) + table(straight('s25', 1, 0, 1)) +
              table(curve('c10', 2, -1), curve('c20', 3, 3)) + table(straight('sp', 4, 1, 0)) +
              table(term('end', 5)))
    xroad = s('xr') + u16(1) + u32(2) + u16(1) + u32(3) + s('a') + s('b') + s('') + s('d')
    block_model = (u32(1) + f32(1, 2, 3) + f32(90.0) + u32(4) + struct.pack('<h', 2) + s('bm') + bytes(100) +
                   u16(1))
    model_list = table(block_model) + s('ml') + bytes(16) + u32(5) + u32(6) + u16(1) + bytes(range(16))
    block = (u16(1) + u16(1) + bytes(48) + u16(2) + s('blk') + s('blk2') + u32(8) + u16(1) +
             table(bytes(16) + s('fam')) + bytes(range(108)) + table(model_list))
    keypoint = (u16(1) + u16(0) + s('kp') + u32(1) + u32(2) + u32(3) + u16(4) + bytes(range(16)) + u32(5) +
                s('a') + s('b') + s('c'))
    background = s('bg') + s('bg.bmp') + bytes(range(16)) + u32(1) + u16(1)
    selection = u16(3) + b'sel' + u32(2) + bytes(range(24))
    args = dict(
        object_path='ca', classname='island',
        ofp_textures=[tex],
        templates=[template(1, 'ca\\buildings\\house.p3d', 'house', otype=2, marker=0, gb=(4, 6), rb=(4, 6),
                            road=road, aobjects=[('line a', 7, [(1, 2, 3), (4, 5, 6)]), ('b', 0, [])],
                            rs=(1, 40, 60)),
                   template(5, 'ca\\plants\\tree one.p3d', 'tree one', gc=(1.5, 0.25, -2.0), outline=0xFF0000,
                            colour=0x7F00)],
        ofp_terrains=[terrain], ofp_forests=[forest], roads=([a_road], [xroad]),
        layers=[layer_default(1, 'base', [(1, '--sea--', 0), (64, 'grass.rvmat', 3)], [i % 2 for i in range(16)]),
                layer_other(2, 'other', range(4), range(4, 8), [9], 5)],
        named_zones=[zone_common('zone', [1, 2, 3, 4]) + s('zone'), u16(0)],
        road_blocks=[block, u16(0)],
        alt_zones=[zone_common('alt', [5, 6]) + u32(1), u16(0)],
        keypoints=[keypoint, u16(0)], backgrounds=[background], selections=[selection, selection])
    args.update(kw)
    return build_simple(version, **args)


READ_LOG = (
    'Pewtype 60\nGridSize 10.00\nSegmentSize 480.00\nRvmatPath=ca\\data\n'
    'Ofp texture Templates(if any)...ok\nObject templates...\n2 template offsets\n\n===================ok\n'
    'RoadNet Templates...ok\nReading Elevations...ok\nReading Objects (p3d\'s)...ok\n'
    'Reading Layers (rvmats)...ok\nReading NamedZones...ok\nReading Roadnet blocks...ok\n'
    'Reading AltNamedZones...ok\nReading Keypoints...ok\nReading Backgrounds...ok\nReading Selections...ok\n'
    'Terrain Elevation Size 8 x 8\nnLayers 1\nTexture layer 0   Size 4 x 4\n')


def opened(data, **kw):
    """(DePew, return code, everything it printed)."""
    log = []
    pew = DePew()
    code = pew.pew_Open(data, kw.get('options', 0), lambda text: log.append(text) or True)
    return pew, code, ''.join(log)


def chain(first):
    out = []
    while first is not None:
        out.append(first)
        first = first.next_sibling()
    return out


# --------------------------------------------------------------------------------------
# reading
# --------------------------------------------------------------------------------------

def test_nothing_is_left_unimplemented():
    source = open(pewmod.__file__, encoding='utf-8').read()
    assert 'NotImplementedError' not in source
    for name in pewmod.__all__:
        assert hasattr(pewmod, name), name


@pytest.mark.parametrize('version', [58, 59, 60])
def test_read_simple(version):
    pew, code, log = opened(build_simple(version))
    assert code == 0
    assert log == READ_LOG.replace('Pewtype 60', 'Pewtype %d' % version)
    assert pew.pew_get_signature() == 'POSEW%d' % version
    assert pew.pew_get_data_path() == 'ca\\data' and pew.pew_get_object_path() == ''
    assert pew.pew_get_gridsize() == 10.0 and pew.pew_get_segment_size() == 480.0

    count = [0]
    house = pew.pew_get_template(count)
    assert count == [2] and [t.filename for t in chain(house)] == ['ca\\buildings\\house.p3d',
                                                                    'ca\\plants\\tree one.p3d']
    assert (house.id, house.name, house.object_type, house.marker_type) == (1, 'house', 2, 0)
    assert house.geometry_bounds == PewBounds(4.0, 6.0) and house.resolution_bounds == PewBounds(4.0, 6.0)
    assert house.outline_colour == house.object_colour == 0xFFFFFFFF and house.unknown_flag == 1
    assert house.random_scale == PewBounds(50.0) and house.random_rotate == PewBounds(20.0)
    assert house.random_orientation == PewBounds(180.0) and not house.road_flag
    tree = pew.pew_get_template(5)
    assert tree is house.next_sibling() and tuple(tree.geometry_center) == (1.5, 0.25, -2.0)
    assert pew.pew_get_template(2) is None and pew.pew_get_max_template_id() == 5

    objects = pew.pew_get_objects()
    assert len(objects) == 4 and objects.pewobject_get_nValid() == 3
    assert [o.id for o in objects] == [0, 1, 2, 3] and [o.valid for o in objects] == [1, 1, 0, 1]
    first = pew.pew_get_object(0)
    assert first is objects.GetFirst() and first.template_id == 1 and first.rel_height == 0.5
    assert tuple(first.matrix.mtx4_GetPosition()) == (10.5, 3.0, 20.25) and first.scale == 1.0
    oak = pew.pew_get_object(1)
    assert oak.name == 'oak' == objects.GetInstanceName(oak)
    assert [tuple(row) for row in oak.matrix.rows] == [tuple(map(float, row)) for row in ROTATED]
    assert oak.matrix.GetDirectionInDegrees() == 90.0
    assert pew.pew_get_object(4) is None

    elevation = pew.pew_get_elevations()
    assert elevation.dims == uLongPair(8, 8) and list(elevation.data) == [float(i) for i in range(64)]
    assert list(elevation.coarse) == [0.0] * 4

    layer = pew.pew_get_layer(count)
    assert count == [1] and (layer.name, layer.shift, layer.default) == ('base', 1, 1)
    assert [(m.value, m.name, m.type) for m in layer.materials] == [(1, '--sea--', 0), (64, 'grass.rvmat', 0)]
    assert list(layer.indexes) == [i % 2 for i in range(16)]
    assert pew.pew_get_layer_dimensions(0) == uLongPair(4, 4)
    assert pew.pew_get_layer_dimensions(1) == uLongPair(0, 0)
    assert pew.pew_get_selected_layer_name() == 'base'
    packet = uLongPair(0, 0)
    assert pew.pew_get_packet(packet) == 1 and packet == uLongPair(4, 4)
    boxed = []
    assert pew.pew_get_packet(boxed) == 1 and boxed == [uLongPair(4, 4)]

    for getter in (pew.pew_get_road, pew.pew_get_xroad, pew.pew_get_road_block, pew.pew_get_background,
                   pew.pew_get_ofp_terrain, pew.pew_get_ofp_texture, pew.pew_get_ofp_forest,
                   pew.pew_get_named_zone, pew.pew_get_alt_named_zone, pew.pew_get_keypoint,
                   pew.pew_get_selection):
        assert getter(count) is None and count == [0]
    assert pew.pew_get_artificialobject() is None


def test_read_full():
    pew, code, log = opened(build_full())
    assert code == 0
    assert 'classname=island\nP3dPath=ca\n' in log
    assert 'Ofp Terrain Templates...ok\nOfp Forest Templates...ok\nRoadNet Templates...ok\n' in log
    assert log.endswith('nLayers 2\nTexture layer 0   Size 4 x 4\nTexture layer 1   Size 2 x 2\n')

    # the class name question is answered with the object path
    assert pew.pew_get_object_path() == 'ca' == pew.pew_get_island_classname()

    texture = pew.pew_get_ofp_texture()
    assert (texture.id, texture.name, texture.name2, texture.name3) == (3, 'tex', 'tex.pac', 'tex2.pac')
    assert texture.data == bytes(range(14)) and texture.unknown == 9
    terrain = pew.pew_get_ofp_terrain()
    assert terrain.name == 'terr' and terrain.data == bytes(range(11))
    surface = terrain.surface_types.GetFirst()
    assert (surface.name, surface.values, surface.data) == ('surf', bytes(range(16)), bytes(range(16, 32)))
    forest = pew.pew_get_ofp_forest()
    assert forest.name == 'forest' and forest.values == list(range(7))

    house = pew.pew_get_template(1)
    assert house.road_flag == 1 and house.random_scale == PewBounds(40.0, 60.0, 1)
    assert tuple(house.road_matrix.mtx4_GetPosition()) == (1.0, 2.0, 3.0)
    assert tuple(house.xroad_matrix.mtx4_GetPosition()) == (4.0, 5.0, 6.0)
    assert tuple(house.road_matrix.rows[0]) == (1.0, 0.0, 0.0)
    line, empty = list(house.artificial_objects)
    assert (line.name, line.unknown, [tuple(p) for p in line.points]) == ('line a', 7, [(1, 2, 3), (4, 5, 6)])
    assert (empty.name, empty.points) == ('b', [])
    tree = pew.pew_get_template(5)
    assert (tree.outline_colour, tree.object_colour) == (0xFF0000, 0x7F00)

    count = [0]
    road = pew.pew_get_road(count)
    assert count == [1] and (road.name, road.value1, road.value2) == ('road', 1, 2)
    assert road.bounds == PewBounds(6.0, 25.0, 1)
    straight = road.straights.GetFirst()
    assert (straight.name, straight.value, straight.type, straight.can_change_angle) == ('s25', 1, 0, 1)
    assert [(c.name, c.value, c.type) for c in road.curves] == [('c10', 2, -1), ('c20', 3, 3)]
    assert [(c.name, c.type) for c in road.specials] == [('sp', 1)]
    assert [(t.name, t.value) for t in road.terminators] == [('end', 5)]
    xroad = pew.pew_get_xroad(count)
    assert count == [1] and (xroad.name, xroad.flag, xroad.value, xroad.can_change, xroad.value2) == (
        'xr', 1, 2, 1, 3)
    assert xroad.models == ['a', 'b', '', 'd']

    base, other = chain(pew.pew_get_layer())
    assert base.materials[1].type == 3 and pew.pew_get_layer_dimensions(1) == uLongPair(2, 2)
    assert (other.name, other.shift, other.default) == ('other', 2, 0)
    assert list(other.grid1) == [0, 1, 2, 3] and list(other.grid2) == [4, 5, 6, 7]
    assert other.grid3 == b'\x09' and other.unknown == 5 and not len(other.indexes)

    zone, gone = chain(pew.pew_get_named_zone(count))
    assert count == [2] and (zone.present, zone.name, zone.name2) == (1, 'zone', 'zone')
    assert (zone.value1, zone.value2, zone.value3, zone.value4) == (1, 2, 3, 7)
    assert zone.points == b''.join(u32(i) for i in (1, 2, 3, 4)) and not gone.present
    alt = pew.pew_get_alt_named_zone(count)
    assert count == [2] and (alt.name, alt.visible, alt.points) == ('alt', 1, u32(5) + u32(6))

    block, absent = chain(pew.pew_get_road_block(count))
    assert count == [2] and not absent.present
    assert (block.present, block.flag, block.type, block.name, block.name2, block.value, block.flag2) == (
        1, 1, 2, 'blk', 'blk2', 8, 1)
    assert block.values == bytes(48) and block.values2 == bytes(range(108))
    assert block.families.GetFirst().name == 'fam' and block.families.GetFirst().values == bytes(16)
    models = block.model_lists.GetFirst()
    assert (models.name, models.value1, models.value2, models.flag) == ('ml', 5, 6, 1)
    assert models.values == bytes(16) and models.values2 == bytes(range(16))
    model = models.models.GetFirst()
    assert (model.value, tuple(model.position), model.angle, model.value2, model.type, model.name) == (
        1, (1.0, 2.0, 3.0), 90.0, 4, 2, 'bm')
    assert model.data == bytes(100) and model.flag == 1

    point, none = chain(pew.pew_get_keypoint(count))
    assert count == [2] and not none.present
    assert (point.present, point.name, point.value1, point.value2, point.value3, point.flag) == (1, 'kp', 1, 2, 3, 4)
    assert point.values == bytes(range(16)) and point.value4 == 5
    assert (point.text1, point.text2, point.text3) == ('a', 'b', 'c')
    background = pew.pew_get_background(count)
    assert count == [1] and (background.name, background.filename, background.value, background.visible) == (
        'bg', 'bg.bmp', 1, 1)
    assert background.values == bytes(range(16))
    selections = chain(pew.pew_get_selection(count))
    assert count == [2] and [(x.name, x.count, x.data) for x in selections] == [('sel', 2, bytes(range(24)))] * 2


def test_read_type_28():
    pew, code, log = opened(build_full(28))
    assert code == 0
    # nothing but the signature in the header; the elevations come first, and again later
    assert log.startswith('Pewtype 28\nGridSize 50.00\nSegmentSize 480.00\nRvmatPath=\n'
                          'Reading Elevations...ok\nOfp texture Templates(if any)...ok\n')
    assert log.count('Reading Elevations...ok\n') == 2
    assert pew.pew_get_signature() == 'POSEW28' and pew.pew_get_gridsize() == 50.0
    elevation = pew.pew_get_elevations()
    assert len(elevation.data) == 64 and not len(elevation.coarse)
    assert len(pew.pew_get_objects()) == 4 and pew.pew_get_template(5).name == 'tree one'


def test_filenames():
    pew, code, _log = opened(build_full())
    assert code == 0
    names = ['ca\\data', 'ca', 'island', 'ca\\buildings\\house.p3d', 'ca\\plants\\tree one.p3d', '--sea--',
             'grass.rvmat', 'bg', 'tex', 'tex2.pac']
    assert pew.pew_filenames() == names
    walked = [pew.GetFilenames(1)]
    while walked[-1] is not None:
        walked.append(pew.pew_GetFilenames(0))
    assert walked == names + [None] and pew.pew_GetFilenames(0) is None
    assert pew.pew_SetFilename('late') is False
    # a walk that was not started with a non-zero argument skips the templates
    pew, _code, _log = opened(build_full(road_blocks=[]))
    assert [pew.pew_GetFilenames(0) for _ in range(4)] == ['ca\\data', 'ca', 'island', '--sea--']

    # rename while walking
    name = pew.pew_GetFilenames(1)
    while name is not None:
        if name.startswith('ca\\'):
            assert pew.pew_SetFilename('moved\\' + name[3:]) is True
        name = pew.pew_GetFilenames(0)
    again, code, _log = opened(pew.pew_binary())
    assert code == 0 and again.pew_filenames()[:5] == [
        'moved\\data', 'ca', 'island', 'moved\\buildings\\house.p3d', 'moved\\plants\\tree one.p3d']


def test_open_file(tmp_path):
    path = tmp_path / 'island.pew'
    path.write_bytes(build_simple())
    pew = DePew()
    assert pew.pew_Open(str(tmp_path / 'island')) == 0          # .pew is added
    assert pew.Open(str(path), 0, None, b'ignored', 7) == 0
    assert len(pew.pew_get_objects()) == 4
    pew.Close()
    assert pew.pew_get_objects() is None and pew.pew_get_max_template_id() == -1
    assert pew.pew_get_layer() is None and pew.pew_get_packet() == 0
    errors = []
    pew.GetIO().io_SetErrCallBack(lambda text: errors.append(text) or True)
    assert pew.pew_Open(str(tmp_path / 'missing')) == 3
    assert errors[-1] == '\n%s DePew:invalid/faulty file\n' % (tmp_path / 'missing')


def test_template_names_are_listed_with_option_1(capsys):
    _pew, code, _log = opened(build_simple(), options=1)
    assert code == 0
    assert capsys.readouterr().out == 'ca\\buildings\\house.p3d\nca\\plants\\tree one.p3d\n'


GOOD = build_simple()
BROKEN = [
    # the header is never a reason to stop: an unknown signature is read as type 28
    ('signature', b'POSEW61' + GOOD[7:], 13, 'Pewtype 28\nGridSize 0.00\n', '\n<memory> DePew:Pew: cannot decode\n'),
    ('size', build_simple(filesize=123), 11, 'Pewtype 60\nGridSize 0.00\n',
     '8 template offsets\n\n<memory>: GenString::str_rw_sized_string bad len\n'),
    ('left over', build_simple(tail=b'xx'), 7, 'Reading Selections...ok\n',
     '\n<memory> DePew:residual bytes in file\n'),
    ('cut', build_simple(filesize=len(GOOD) - 3)[:-3], 12, 'Reading Selections...',
     '\n<memory> DePew:premature EOF\n'),
    ('header dword', GOOD[:11] + u32(5) + GOOD[15:], 11, '', '\n<memory>: ulUnknown in header is non zero\n\n'),
    ('template id twice', build_simple(templates=[template(1, 'a.p3d', 'a'), template(1, 'b.p3d', 'b')]), 16,
     '2 template offsets\n', '\n<memory> DePew:Pew: model name or id is duplicated in template\n'),
    ('object id', build_simple(objects=[obj(1, 1)]), 17, "Reading Objects (p3d's)...",
     'instance id is not sequential or unique\n<memory> DePew:Pew: object error\n'),
    ('object template', build_simple(objects=[obj(0, 77)]), 17, "Reading Objects (p3d's)...",
     'Pew: an object has no corresponding template id\n<memory> DePew:Pew: object error\n'),
    ('material index', build_simple(layers=[layer_default(1, 'base', [(1, '--sea--', 0)], [0] * 15 + [1])]), 19,
     'Reading Layers (rvmats)...', '\n<memory> DePew:Pew Materials index exceeds nRvmats\n'),
    ('material type', build_simple(layers=[layer_default(1, 'base', [(1, '--sea--', 4)], [0] * 16)]), 4,
     'Reading Layers (rvmats)...',
     "Terrain material unknown type\n<memory> DePew:debug trap (you shouldn't see this)\n"),
    ('zone names', build_simple(named_zones=[zone_common('zone', [1]) + s('other')]), 1,
     'Reading NamedZones...', 'strname1 and 2 must be same\n<memory> DePew:Generic Error\n'),
    ('zone moveable', build_simple(alt_zones=[u16(1) + u16(1)]), 1, 'Reading AltNamedZones...',
     'sbMoveable can only be false\n<memory> DePew:Generic Error\n'),
    ('keypoint', build_simple(keypoints=[u16(1) + u16(1)]), 13, 'Reading Keypoints...',
     '\n<memory> DePew:Pew: cannot decode\n'),
    ('elevation dword', build_simple(heights=[1.0] * 64).replace(f32(*[1.0] * 64) + bytes(20),
                                                                  f32(*[1.0] * 64) + bytes(16) + u32(1)), 13,
     'RoadNet Templates...ok\nReading Elevations...', '\n<memory> DePew:Pew: cannot decode\n'),
]


@pytest.mark.parametrize('data,code,before,ending', [case[1:] for case in BROKEN],
                         ids=[case[0] for case in BROKEN])
def test_broken_files(data, code, before, ending):
    pew, result, log = opened(data)
    assert result == code
    assert before in log and log.endswith(ending)
    # what was read before the error stays available
    assert pew.pew_get_objects() is not None or code == 11


def test_error_strings():
    pew = DePew()
    assert pew.ErrorString(0) == 'No Error(s)' and pew.ErrorString(7) == 'residual bytes in file'
    assert pew.ErrorString(12) == 'premature EOF'
    assert [pew.ErrorString(code) for code in range(13, 23)] == [
        'Pew: cannot decode', 'Pew: filsize corrupt', 'Pew: unknown header',
        'Pew: model name or id is duplicated in template', 'Pew: object error',
        'Pew: duplicated rvmat layer detected', 'Pew Materials index exceeds nRvmats', 'Pew: Bad Config file',
        'pew: unexpected (non linear) model index', 'Pew: dual instance of same objectID']
    assert pew.ErrorString(99) == 'dll Unknown Error' and pew.ErrorString(256 + 13) == 'Pew: cannot decode'
    said = []
    pew.GetIO().io_SetErrCallBack(lambda text: said.append(text) or True)
    assert pew.ExitMessage('x.pew', 17) == 17 and said == ['\nx.pew DePew:Pew: object error\n']
    for quiet in (0, 11, -1, 100):
        assert pew.ExitMessage('x.pew', quiet) == quiet
    assert len(said) == 1
    assert PewError.OBJECT_ERROR == 17 and PewError.DUAL_OBJECT_ID == 22


# --------------------------------------------------------------------------------------
# writing
# --------------------------------------------------------------------------------------

@pytest.mark.parametrize('version', [58, 59, 60])
def test_round_trip(tmp_path, version):
    for data in (build_simple(version), build_full(version, road_blocks=[u16(0)]), build_pew(version)):
        pew, code, _log = opened(data)
        assert code == 0
        assert pew.pew_binary() == data
        target = tmp_path / ('out%d' % len(data))
        log = []
        pew.GetIO().io_SetStdioCallBack(lambda text: log.append(text) or True)
        assert pew.Create(str(target)) == 0                     # .pew is added
        assert (tmp_path / ('out%d.pew' % len(data))).read_bytes() == data
        assert ''.join(log).endswith('Reading Backgrounds...ok\nReading Selections...ok\n')
        assert 'template offsets\n' in ''.join(log)
        again, code, _log = opened(pew.pew_binary())
        assert code == 0 and again.pew_binary() == data


def test_write_after_changes():
    pew, _code, _log = opened(build_simple())
    objects = pew.pew_get_objects()
    extra = objects.AddPewObject()
    assert (extra.id, extra.valid) == (4, 0)
    extra.valid = 1
    extra.template_id = 5
    extra.scale = 1.0
    extra.name = 'new one'
    extra.matrix.mtx4_SetPosition(1.0, 2.0, 3.0)
    pew.pew_get_template(1).object_colour = 0x123456
    again, code, _log = opened(pew.pew_binary())
    assert code == 0 and len(again.pew_get_objects()) == 5
    last = again.pew_get_object(4)
    assert (last.name, last.template_id, tuple(last.matrix.mtx4_GetPosition())) == ('new one', 5, (1.0, 2.0, 3.0))
    assert again.pew_get_template(1).object_colour == 0x123456
    # the file size in the header follows
    assert struct.unpack_from('<I', pew.pew_binary(), 7)[0] == len(pew.pew_binary())

    # an object out of step with its slot cannot be written
    extra.id = 9
    said = []
    pew.GetIO().io_SetStdioCallBack(None)
    pew.GetIO().io_SetErrCallBack(lambda text: said.append(text) or True)
    with pytest.raises(BisError, match='ID not same as count'):
        pew.pew_binary()


def test_road_net_blocks_cannot_be_written(tmp_path):
    # while writing a block its 27 dword table is read from the (exhausted) input
    pew, code, _log = opened(build_full())
    assert code == 0
    said = []
    pew.GetIO().io_SetErrCallBack(lambda text: said.append(text) or True)
    target = str(tmp_path / 'blocked')
    assert pew.pew_Create(target) == 12
    assert said[-1] == '\n%s DePew:premature EOF\n' % target
    # the partial file stays open until Close()
    assert pew.pew_Create(target) == 3
    pew.Close()
    assert os.path.getsize(target + '.pew') > 0
    with pytest.raises(BisError):
        opened(build_full())[0].pew_binary()


def test_create_without_a_project(tmp_path):
    pew = DePew()
    said = []
    pew.GetIO().io_SetErrCallBack(lambda text: said.append(text) or True)
    assert pew.pew_Create(str(tmp_path / 'none')) == 3 and not (tmp_path / 'none.pew').exists()


def test_write_type_28():
    pew, code, _log = opened(build_simple(28))
    assert code == 0
    data = pew.pew_binary()
    # the paths and sizes of the newer header are written (never read back), and the file
    # size overwrites the length of the first of them
    assert data[:7] == b'POSEW28' and struct.unpack_from('<I', data, 7)[0] == len(data)
    assert data[11:16] == b'\0' + u32(1)
    assert opened(data)[1] != 0


# --------------------------------------------------------------------------------------
# objects and templates
# --------------------------------------------------------------------------------------

def test_object_slots():
    pew, _code, _log = opened(build_simple())
    objects = pew.pew_get_objects()
    assert isinstance(objects, PewObjects) and objects.get_table() == list(objects)
    count = [0]
    assert objects.get_table(count) and count == [4]
    assert objects.GetChain(1) is objects[1] and objects.last_child() is objects[3]

    valid = []
    node = objects.pewobject_GetFirstValid()
    while node is not None:
        valid.append(node.id)
        node = objects.pewobject_GetNextValid(node)
    assert valid == [0, 1, 3]
    gap = objects.pewobject_GetFirstInvalid()
    assert gap.id == 2 and objects.pewobject_GetNextInvalid(gap) is None
    assert objects.pewobject_GetInvalid(objects[0]) is gap and objects.pewobject_GetValid(gap) is objects[3]
    assert objects.pewobject_valid(5) and objects.pewobject_valid(1) and not objects.pewobject_valid(0)
    assert objects._used_templates() == {1, 5}
    assert pew.pew_template_used_in_objects(pew.pew_get_template(5)) == 1

    # the count that comes with the first object is the number of layers
    assert pew.pew_get_object(count) is objects[0] and count == [1]

    # deleting renumbers what follows from the deleted id
    following = objects.pewobjects_DeleteObject(gap)
    assert following.id == 2 and [o.id for o in objects] == [0, 1, 2] and len(objects) == 3
    assert objects[1].next_sibling() is following and following.previous_sibling() is objects[1]
    assert objects.pewobjects_DeleteObject(objects[2]) is None and len(objects) == 2
    objects[1].id = 7
    objects.ReIndex()
    assert [o.id for o in objects] == [0, 1]

    pew.pew_delete_objects()
    assert len(objects) == 0 and objects.pewobject_GetFirstValid() is None
    assert not pew.pew_template_used_in_objects(pew.pew_get_template(5))


def test_delete_invalid_matches_one_by_one():
    def filled():
        objects = PewObjects()
        for index in range(40):
            node = objects.AddPewObject()
            node.valid = int(index % 3 != 1 and index not in (7, 8, 39))
        for node in list(objects)[20:]:
            node.id += 100                    # not numbered in step
        return objects

    slow, fast = filled(), filled()
    node = slow.pewobject_GetFirstInvalid()
    removed = 0
    while node is not None:
        node = slow.pewobject_GetInvalid(slow.pewobjects_DeleteObject(node))
        removed += 1
    assert fast._delete_invalid() == removed == 40 - len(slow)
    assert [(o.id, o.valid) for o in fast] == [(o.id, o.valid) for o in slow]
    assert chain(fast.GetFirst()) == list(fast) and fast.last_child().next_sibling() is None
    assert fast._delete_invalid() == 0
    empty = PewObjects()
    assert empty._delete_invalid() == 0


def test_templates():
    pew, _code, _log = opened(build_simple())
    blank = pew.pew_add_template(9)
    assert isinstance(blank, PewObjectTemplate) and (blank.id, blank.filename, blank.object_type) == (9, '', 1)
    assert pew.pew_get_max_template_id() == 9

    # from a model name; without a BisDLL nothing is measured and the size is 5 x 10
    assert pew.pew_add_template(10, 'ca\\misc\\Barrel One.p3d', 1, -1) == 10
    barrel = pew.pew_get_template(10)
    assert (barrel.filename, barrel.name) == ('ca\\misc\\Barrel One.p3d', 'Barrel One')
    assert barrel.geometry_bounds == PewBounds(5.0, 10.0) == barrel.resolution_bounds
    assert (barrel.object_type, barrel.marker_type, barrel.object_colour) == (1, 1, 0xFFFFFFFF)
    assert pew.pew_add_template(11, 'wall.p3d', 2, 0x7F7F7F) == 11
    wall = pew.pew_get_template(11)
    assert (wall.object_type, wall.marker_type, wall.object_colour) == (2, 0, 0x7F7F7F)
    assert pew.pew_add_template(12, 'road.p3d', 3, 0) == 12
    assert pew.pew_get_template(12).object_type == 5 and pew.pew_get_template(12).marker_type == 0

    count = [0]
    assert pew.pew_get_template(count).id == 1 and count == [6]
    assert pew.pew_delete_template(blank) == 1 and pew.pew_delete_template(blank) == 0
    assert pew.pew_get_template(9) is None and pew.pew_get_max_template_id() == 12
    again, code, _log = opened(pew.pew_binary())
    assert code == 0 and [t.id for t in chain(again.pew_get_template())] == [1, 5, 10, 11, 12]

    pew.pew_delete_templates()
    assert pew.pew_get_template() is None and len(pew.pew_get_objects()) == 0
    assert pew.pew_get_max_template_id() == 0


class FakeP3d:
    def __init__(self, known):
        self.known = known
        self.opened = []
        self.current = None

    def p3d_Open(self, path, options=0, callback=None):
        self.opened.append(path)
        self.current = self.known.get(path)
        return 0 if self.current else 3

    def p3d_get_dimensions(self):
        return self.current[0]

    def p3d_get_cog(self):
        return self.current[1]

    def Close(self):
        self.current = None


class FakeDll:
    def __init__(self, known):
        self.p3d = FakeP3d(known)

    def dll_GetDeP3d(self):
        return self.p3d

    def dll_GetVersionStr(self):
        return '10.21'


def test_templates_measure_the_model():
    dll = FakeDll({'\\ca\\wall.p3d': ((2.5, 0.2), (0.5, 1.0, 1.5))})
    pew = DePew(dll)
    assert pew.pew_Open(build_simple()) == 0
    assert pew.pew_add_template(20, 'ca\\wall.p3d', 2, 0xFF) == 20
    wall = pew.pew_get_template(20)
    assert wall.geometry_bounds.a == 2.5 and wall.geometry_bounds.b == pytest.approx(0.2)
    assert wall.resolution_bounds == wall.geometry_bounds and tuple(wall.cog) == (0.5, 1.0, 1.5)
    assert dll.p3d.opened == ['\\ca\\wall.p3d'] and dll.p3d.current is None

    # a model that cannot be opened: -1, and a template with its names but no id
    assert pew.pew_add_template(21, '\\gone.p3d', 2, 0xFF) == -1
    last = pew.pew_get_objects() and list(pew._pew.templates)[-1]
    assert (last.filename, last.name, last.id, last.object_type, last.object_colour) == (
        '\\gone.p3d', 'gone', 0, 1, 0xFFFFFFFF)
    assert pew.pew_get_template(21) is None


def test_artificial_objects_and_bounds():
    artificial = PewArtificialObject()
    points = artificial.create_array(2)
    assert points is artificial.points and [tuple(p) for p in points] == [(0, 0, 0), (0, 0, 0)]
    with pytest.raises(BisError):
        artificial.create_array(1)
    bounds = PewBounds(3.0)
    assert (bounds.a, bounds.b, bounds.flag) == (3.0, 3.0, 0) and bounds.copy() == bounds
    assert bounds.set(1.0, 2.0) == PewBounds(1.0, 2.0) and bounds != PewBounds(1.0, 2.0, 1)
    assert 'PewBounds(1.0, 2.0' in repr(bounds)
    materials = PewTerrainMaterials()
    materials.AddPewMaterial('a.rvmat', 64)
    assert [(m.name, m.value, m.type) for m in materials] == [('a.rvmat', 64, 0)]
    assert materials.GetFirst() is materials.GetChain(0) is materials.last_child()
    second = pewmod.PewTerrainMaterial()
    assert materials.InsertChain(second) is second and materials.GetFirst() is second


# --------------------------------------------------------------------------------------
# a project made from a terrain
# --------------------------------------------------------------------------------------

class TerrainObject:
    def __init__(self, oid, model_index, name, position, heading=None):
        self.id = oid
        self.model_index = model_index
        self.name = name
        rows = heading or (1.0, 0.0, 0.0, 0.0, 1.0, 0.0, 0.0, 0.0, 1.0)
        self.matrix = tuple(rows) + tuple(position)


class Named:
    def __init__(self, name, parts=()):
        self.name = name
        self.parts = list(parts)


class FakeTerrain:
    """What DePew asks of a DeWrp."""

    def __init__(self, objects, ratio=2, version=8, roads=()):
        self.objects = objects
        self.ratio = ratio
        self.version = version
        self.roads = list(roads)
        self.files = [Named(''), Named('ca\\island\\data\\layers\\p_000_l00.rvmat'),
                      Named('ca\\island\\data\\layers\\p_001_l00.rvmat')]
        self.heights = array('f', [float(10 * (i // 8)) for i in range(64)])    # 10 m up per row
        self.indices = array('h', range(16))

    def wrp_MapToLayerRatio(self): return self.ratio
    def wrp_GetMapResolution(self): return 5.0
    def wrp_GetVersion(self): return self.version
    def wrp_get_object(self, index=None): return self.objects
    def wrp_get_roadxy(self): return [Named('', self.roads)]
    def wrp_get_rvmat(self, index=None): return self.files
    def wrp_GetLayerDimensionsPtr(self): return (8 // self.ratio, 8 // self.ratio)
    def wrp_GetMapDimensionsPtr(self): return (8, 8)
    def wrp_get_rvmat_indices(self): return self.indices
    def wrp_get_elevations(self): return self.heights


def make_from_terrain(terrain, config=None, dll=None, pewtype=60):
    log = []
    pew = DePew(dll)
    code = pew.MakePew('unused', pewtype, terrain, lambda text: log.append(text) or True, config)
    return pew, code, log


def test_make_pew():
    terrain = FakeTerrain([TerrainObject(0, 0, 'ca\\plants\\bush.p3d', (5.0, 1.0, 10.0)),
                           TerrainObject(2, 1, 'ca\\roads\\Road10.p3d', (10.0, 20.0, 15.0)),
                           TerrainObject(2, 0, 'ca\\plants\\bush.p3d', (15.0, 30.0, 35.0)),
                           TerrainObject(1, 2, '', (0.0, 0.0, 0.0))],
                          roads=[Named('road10.P3D')])
    pew, code, log = make_from_terrain(terrain)
    assert code == 0 and log == []
    assert (pew.pew_get_signature(), pew.pew_get_gridsize(), pew.pew_get_segment_size()) == ('POSEW60', 5.0, 480.0)
    layer = pew.pew_get_layer()
    assert (layer.name, layer.shift, layer.default) == (brand.NAME + '1', 1, 1)
    assert pew.pew_get_selected_layer_name() == brand.NAME
    assert [(m.name, m.value) for m in layer.materials] == [('--sea--', 1)]

    pew.AddPewElevations(terrain)
    elevation = pew.pew_get_elevations()
    assert elevation.dims == uLongPair(8, 8) and list(elevation.data) == list(terrain.heights)
    assert list(elevation.coarse) == [0.0] * 4
    with pytest.raises(BisError):
        pew.AddPewElevations(terrain)

    pew.AddPewMaterials(terrain)
    assert [(m.name, m.value) for m in layer.materials] == [('--sea--', 1), ('p_000_l00.rvmat', 64),
                                                           ('p_001_l00.rvmat', 64)]
    assert pew.pew_get_data_path() == 'ca\\island\\data\\layers'
    terrain.indices = array('h', [0, 1, 2, 1] * 4)
    assert pew.AddPewMaterialIndexes(terrain) is True
    # the terrain's grid is stored the other way round
    assert list(layer.indexes) == [0] * 4 + [1] * 4 + [2] * 4 + [1] * 4
    with pytest.raises(BisError):
        pew.AddPewMaterialIndexes(terrain)

    warned = []
    pew.GetIO().io_SetErrCallBack(lambda text: warned.append(text) or True)
    assert pew.AddPewModels(terrain) == 0
    assert log == ["...Generating new objectID's\n", '...adding Objects\n']
    # the warning names the highest id so far instead of the new one
    assert len(warned) == 1 and 'duplicated object id 2 is replaced with 2' in warned[0]
    assert terrain.objects[2].id == 3
    objects = pew.pew_get_objects()
    assert [(o.id, o.valid, o.template_id) for o in objects] == [(0, 1, 0), (1, 1, 2), (2, 1, 1), (3, 1, 0)]
    assert tuple(objects[3].matrix.mtx4_GetPosition()) == (15.0, 30.0, 35.0)
    assert (objects[0].scale, objects[0].name, objects[0].outline_colour, objects[0].rel_height) == (
        1.0, '', 0xFFFFFFFF, 0.0)
    templates = chain(pew.pew_get_template())
    assert [(t.id, t.filename, t.name) for t in templates] == [
        (0, 'ca\\plants\\bush.p3d', 'bush'), (1, 'ca\\roads\\Road10.p3d', 'Road10'), (2, 'VoidModel.p3d', 'VoidModel')]
    # the model used by the road net becomes artificial
    assert [t.object_type for t in templates] == [1, 2, 1]

    again, code, _log = opened(pew.pew_binary())
    assert code == 0 and len(again.pew_get_objects()) == 4
    assert again.pew_get_layer_dimensions(0) == uLongPair(4, 4)


def test_make_pew_variants():
    pew, code, log = make_from_terrain(FakeTerrain([], ratio=3))
    assert code == 0 and log == ['texture & terrain size=3 (not x 1,2 or 4)\n'] and pew.pew_get_layer().shift == 1
    for ratio, shift in ((1, 0), (4, 2), (8, 3), (16, 4), (32, 5)):
        assert make_from_terrain(FakeTerrain([], ratio=ratio))[0].pew_get_layer().shift == shift
    pew, code, log = make_from_terrain(FakeTerrain([]), pewtype=57)
    assert code == 3 and log == ['unknown pose type\n']
    pew, code, _log = make_from_terrain(FakeTerrain([]), pewtype=58)
    assert code == 0 and pew.AddPewModels(FakeTerrain([])) == 0 and len(pew.pew_get_objects()) == 0

    terrain = FakeTerrain([])
    terrain.ratio = 4
    assert not pew.AddPewMaterialIndexes(terrain)            # 2 x 2 against the layer's 4 x 4
    terrain.heights = None
    said = []
    pew.GetIO().io_SetErrCallBack(lambda text: said.append(text) or True)
    with pytest.raises(BisError) as raised:
        pew.AddPewElevations(terrain)
    assert raised.value.code == 1 and said == ['no elevations\n']
    terrain.files = terrain.files[:1]
    pew.AddPewMaterials(terrain)
    assert len(pew.pew_get_layer().materials) == 1 and pew.pew_get_data_path() == ''

    # a model that cannot be measured ends the import
    dll = FakeDll({})
    pew, code, _log = make_from_terrain(FakeTerrain([TerrainObject(0, 0, 'a.p3d', (0, 0, 0))]), dll=dll)
    assert code == 0 and pew.AddPewModels(FakeTerrain([TerrainObject(0, 0, 'a.p3d', (0, 0, 0))])) == 21


PEW_CFG = '''#define NATURAL 1
#define ARTIFICIAL 2
#define ROADS 3
#define RGB_DEFAULT -1
#define RGB_GREY 0x7F7F7F
class Objects
{
 colors[]=
 {
  {{RGB_GREY,ARTIFICIAL},{"ca\\buildings\\special","ca\\walls"}},
  {{0x00FF00,ROADS},{"ca\\roads"}},
  {{RGB_DEFAULT,NATURAL},{"ca\\plants\\tree"}}
 };
};
'''


def test_make_pew_with_a_config(tmp_path):
    config = tmp_path / 'pew.cfg'
    config.write_text(PEW_CFG)
    terrain = FakeTerrain([TerrainObject(0, 0, 'CA\\Walls\\wall.p3d', (0, 0, 0)),
                           TerrainObject(1, 1, 'ca\\roads\\road.p3d', (0, 0, 0)),
                           TerrainObject(2, 2, 'ca\\plants\\tree.p3d', (0, 0, 0)),
                           TerrainObject(3, 3, 'ca\\plants\\bush.p3d', (0, 0, 0))])
    pew, code, _log = make_from_terrain(terrain, str(config))
    assert code == 0 and pew.AddPewModels(terrain) == 0
    got = [(t.object_type, t.marker_type, t.object_colour) for t in chain(pew.pew_get_template())]
    assert got == [(2, 0, 0x7F7F7F), (5, 0, 0x00FF00), (1, 1, 0xFFFFFFFF), (1, 1, 0xFFFFFFFF)]

    said = []
    other = DePew()
    other.GetIO().io_SetErrCallBack(lambda text: said.append(text) or True)
    bad = tmp_path / 'bad.cfg'
    bad.write_text('class Objects { other = 1; };\n')
    assert other.MakePew('', 60, terrain, None, str(bad)) == 20
    assert said[-1] == 'Config File: has no class objects.colors[]='
    assert other.MakePew('', 60, terrain, None, str(tmp_path / 'missing.cfg')) == 20
    assert said[-1].startswith('Config File: ')


def test_relative_height():
    # template 0 is centred away from its origin, so its objects are measured against the terrain
    terrain = FakeTerrain([TerrainObject(0, 0, 'a.p3d', (12.0, 30.0, 20.0)),
                           TerrainObject(1, 0, 'a.p3d', (12.0, 21.0, 20.0)),
                           TerrainObject(2, 1, 'b.p3d', (12.0, 99.0, 20.0))])
    pew, _code, _log = make_from_terrain(terrain)
    pew.AddPewElevations(terrain)
    centred = pew.pew_add_template(0)
    centred.geometry_center = Vector3(2.0, 1.0, 0.0)
    assert pew.AddPewModels(terrain) == 0
    objects = pew.pew_get_objects()
    # under (10, 20) the terrain is at 40 m; the model's centre sits 1 m above its origin
    assert objects[0].rel_height == pytest.approx(30.0 - (40.0 + 1.0))
    assert objects[1].rel_height == pytest.approx(21.0 - 41.0)
    assert objects[2].rel_height == 0.0
    assert pew.pew_get_template(1).filename == 'b.p3d'

    # an OFP demo terrain: nothing is measured
    flat, _code, _log = make_from_terrain(FakeTerrain(terrain.objects, version=1))
    flat.AddPewElevations(terrain)
    flat.pew_add_template(0).geometry_center = Vector3(2.0, 1.0, 0.0)
    assert flat.AddPewModels(FakeTerrain(terrain.objects, version=1)) == 0
    assert [o.rel_height for o in flat.pew_get_objects()] == [0.0, 0.0, 0.0]


def test_elevation_lookup():
    elevation = pewmod.PewElevation()
    elevation.dims = uLongPair(4, 4)
    elevation.data = array('f', [float(x + 10 * z) for z in range(4) for x in range(4)])
    at = pewmod._elevation_at
    assert at(elevation, 10.0, 20.0, 10.0) == 21.0                      # on a grid point
    assert at(elevation, 15.0, 20.0, 10.0) == pytest.approx(21.5)       # along x
    assert at(elevation, 10.0, 25.0, 10.0) == pytest.approx(26.0)       # along z
    assert at(elevation, 12.5, 22.5, 10.0) == pytest.approx(21.25 + 2.5)
    assert at(elevation, 17.5, 27.5, 10.0) == pytest.approx(21.75 + 7.5)
    assert at(elevation, 500.0, 500.0, 10.0) == 0.0                     # off the grid
    assert at(elevation, 35.0, 35.0, 10.0) == pytest.approx(33.0)       # the last cell is clamped
    matrix_ = Matrix4()
    assert pewmod._matrix_of(matrix_) is not matrix_ and pewmod._matrix_of(matrix_) == matrix_


def test_make_pew_from_a_real_terrain_reader():
    """The same calls against DeWrp itself, with a terrain built by the wrp tests."""
    from bisbox.depbo.wrp import DeWrp
    from test_wrp import build_8wvr
    wrp = DeWrp()
    assert wrp.wrp_Open(build_8wvr()) == 0
    pew = DePew()
    assert pew.MakePew('', 60, wrp, None, None) == 0
    pew.AddPewElevations(wrp)
    pew.AddPewMaterials(wrp)
    assert pew.AddPewMaterialIndexes(wrp) is True
    assert pew.AddPewModels(wrp) == 0
    assert pew.pew_get_objects().pewobject_get_nValid() == wrp.wrp_get_object_count() == 3
    assert [t.filename for t in chain(pew.pew_get_template())] == ['a\\tree.p3d', 'b\\house.p3d']
    assert [m.name for m in pew.pew_get_layer().materials] == ['--sea--', 'l0.rvmat', 'l1.rvmat']
    again, code, _log = opened(pew.pew_binary())
    assert code == 0 and again.pew_get_elevations().dims == uLongPair(8, 8)
    assert again.pew_get_layer_dimensions(0) == uLongPair(4, 4)
