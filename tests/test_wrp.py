"""Tests for bisbox.depbo.wrp (DeWrp).

Synthetic terrains are built by the helpers below so something always runs;
tests on real terrains skip when the files are not on this machine.
"""

import os
import struct
from array import array

import pytest

from bisbox.depbo import wrp as wrpmod
from bisbox.depbo._lz import lzo1x_compress_stored, lzss_compress
from bisbox.depbo.wrp import (DeWrp, WrpError, WrpFilenames, WrpVersion, dayz_object_id,
                              dayz_object_id_parts)

IDENT = (1.0, 0, 0, 0, 1.0, 0, 0, 0, 1.0)


# --------------------------------------------------------------------------------------
# builders
# --------------------------------------------------------------------------------------

def matrix(x, y, z):
    return struct.pack('<12f', *IDENT, x, y, z)


# what Terrain Builder leaves in the record that closes the object list
TB_TAIL = b'\x88\x7f\xc8\x7f' * 12 + struct.pack('<II', 0x010489E0, 0)
# the dword a 1WZD carries between an object's name length and its name
TB_DWORD = 0x005FF500


def build_8wvr(layer=4, ratio=2, cell=40.0, files=('', 'a\\l0.rvmat', 'a\\l1.rvmat'),
               objects=(('a\\tree.p3d', 5), ('a\\tree.p3d', 6), ('b\\house.p3d', 7)), magic=b'8WVR',
               tail=bytes(56), dword=TB_DWORD):
    """8WVR and the files that share its body: 9WBV, 0WZD and (one dword more) 1WZD."""
    m = layer * ratio
    out = bytearray(magic + struct.pack('<4If', layer, layer, m, m, cell))
    out += struct.pack('<%df' % (m * m), *[i * 0.5 for i in range(m * m)])
    out += struct.pack('<%dH' % (layer * layer), *[i % len(files) for i in range(layer * layer)])
    out += struct.pack('<I', len(files))
    for name in files:
        raw = name.encode()
        out += struct.pack('<I', len(raw))
        if raw:
            out += raw + struct.pack('<I', 0)
    if magic == b'9WBV':
        out += struct.pack('<I', 0)
    for n, (name, oid) in enumerate(objects):
        raw = name.encode()
        out += matrix(10.0 * n, 1.0, 20.0 * n) + struct.pack('<II', oid, len(raw))
        if magic == b'1WZD':
            out += struct.pack('<I', dword + n)
        out += raw
    out += tail
    return bytes(out)


def build_enfi(width, height, tiles):
    """An ENFI cell image.  ``tiles``: per 64 x 64 tile, a fill value or 4096 cell values."""
    stored = [t for t in tiles if not isinstance(t, int)]
    out = bytearray(b'ENFI' + struct.pack('<3I2BHI', 1, width, height, 6, 4, 0x867F, len(stored)) + bytes(8))
    out += bytes(0xFF if not isinstance(t, int) else t for t in tiles)
    mask = bytearray((len(tiles) + 7) // 8)
    for i, t in enumerate(tiles):
        if not isinstance(t, int):
            mask[i >> 3] |= 1 << (i & 7)
    out += mask
    for t in stored:
        out += bytes(t[i] | t[i + 1] << 4 for i in range(0, 4096, 2))
    return bytes(out)


def build_4wvr(size=4, textures=('data\\a.pac', 'data\\b.pac'), objects=(('data3d\\x.p3d', 1),)):
    out = bytearray(b'4WVR' + struct.pack('<II', size, size))
    out += struct.pack('<%dh' % (size * size), *[20 * i for i in range(size * size)])
    out += struct.pack('<%dH' % (size * size), *[i % len(textures) for i in range(size * size)])
    for i in range(512):
        name = textures[i].encode() if i < len(textures) else b''
        out += name.ljust(32, b'\0')
    for name, oid in objects:
        out += matrix(1, 2, 3) + struct.pack('<I', oid) + name.encode().ljust(76, b'\0')
    return bytes(out)


def packed(raw, lzo=True):
    """A "compressed array": stored below 1024 bytes, packed from there on."""
    if len(raw) < 1024:
        return raw
    return lzo1x_compress_stored(raw) if lzo else lzss_compress(raw)


def build_oprw(version=24, layer=4, ratio=2, wide_ids=False, land=2, roads=True, app_id=0x1234,
               extra=b'', objects=3, sound_tree=None, road_cell=5, enfi=None):
    """An OPRW.  Version 32 is the DayZ 1.x flavour: pass ``enfi`` (see build_enfi)."""
    m = layer * ratio
    lzo = version >= 24
    dayz32 = version == 32
    record = 64 if dayz32 else 60
    out = bytearray(b'OPRW' + struct.pack('<I', version))
    if dayz32:
        out += b'0FNE' + struct.pack('<IB', 1, 0)
    elif version == 25:
        out += struct.pack('<I', app_id)
    elif version == 28:
        out += struct.pack('<Q', app_id)
    elif version == 29:
        out += b'\x01' + struct.pack('<Q', app_id)
    out += struct.pack('<4If', layer, layer, m, m, 40.0)
    out += b'\0' + struct.pack('<I', 0)                    # geography: all zero
    out += sound_tree if sound_tree is not None else b'\0' + struct.pack('<I', 0)
    out += struct.pack('<I', 2) + struct.pack('<6f', 1, 2, 3, 4, 5, 6)   # peaks
    out += b'\0' + struct.pack('<HH', 1, 2)                # layer indices: 1 2 1 2 ...
    if dayz32:
        out += struct.pack('<I', len(enfi)) + packed(enfi)  # one image for clutter and mapping
    else:
        # clutter: bytes per map cell, or words per layer cell before version 24
        out += packed(bytes(m * m) if version >= 24 else bytes(2 * layer * layer), lzo)
        out += packed(bytes([7]) * (m * m), lzo)           # texture mapping
    out += packed(struct.pack('<%df' % (m * m), *[float(i) for i in range(m * m)]), lzo)
    names = ['', 't\\l0.rvmat', 't\\l1.rvmat']
    out += struct.pack('<I', len(names))
    for n in names:
        out += n.encode() + b'\0\0'
    models = ['t\\tree.p3d', 't\\road.p3d', 't\\fuel.p3d']
    out += struct.pack('<I', len(models))
    for n in models:
        out += n.encode() + b'\0'
    ident = (lambda v: struct.pack('<Q', v)) if wide_ids else (lambda v: struct.pack('<I', v))
    out += struct.pack('<I', land)
    for i in range(land):
        out += b'FuelStation\0' + b't\\fuel.p3d\0' + struct.pack('<3f', 1, 2, 3) + ident(100 + i)
    nobj = objects
    out += b'\0' + struct.pack('<I', 0) + struct.pack('<I', nobj * record)   # object offsets, size
    mapinfo = bytearray()
    mapinfo += struct.pack('<IIff', 0, 5, 10.0, 20.0)                      # tree: layout 2
    mapinfo += struct.pack('<II', 3, 7) + bytes(36)                        # building: layout 6
    out += b'\0' + struct.pack('<I', 0) + struct.pack('<I', len(mapinfo))  # map offsets, size
    out += packed(bytes(layer * layer), lzo)               # persistence
    out += packed(bytes(m * m), lzo)                       # subdivision hints
    out += struct.pack('<I', 999)                          # max object id
    net = bytearray()
    for cell in range(layer * layer):
        if roads and cell == road_cell:
            net += struct.pack('<I', 1) + struct.pack('<H', 2) + struct.pack('<6f', 1, 2, 3, 4, 5, 6)
            if version >= 24:
                net += b'\x01\x02'
            net += ident(77) + b't\\road.p3d\0' + matrix(4, 5, 6)
        else:
            net += struct.pack('<I', 0)
    out += struct.pack('<I', len(net)) + net
    for i in range(nobj):
        out += struct.pack('<II', 10 + i, i % len(models)) + matrix(i, 0, 2 * i) + struct.pack('<I', 2)
        if dayz32:
            out += struct.pack('<I', i & 1)
    out += mapinfo + extra
    return bytes(out)


def collect():
    lines = []

    def cb(text):
        lines.append(text)
        return True
    return lines, cb


# --------------------------------------------------------------------------------------
# generic behaviour
# --------------------------------------------------------------------------------------

def test_error_strings():
    w = DeWrp()
    assert w.ErrorString(0) == 'No Error(s)'
    assert w.ErrorString(7) == 'residual bytes in file'
    assert w.ErrorString(14) == 'Invalid mime type'
    assert w.ErrorString(18) == 'Wrp: bad object size'
    assert w.ErrorString(32) == 'wrong road sizes detected'
    assert w.ErrorString(13) == 'dll Unknown Error'
    assert w.ErrorString(99) == 'dll Unknown Error'
    assert w.GetIO() is w.GetIO() is not None


def test_exit_message():
    lines, cb = collect()
    w = DeWrp()
    w.err_callback = cb
    assert w.ExitMessage('x.wrp', 18) == 18
    assert lines == ['\nx.wrp DeWrp:Wrp: bad object size\n']
    for quiet in (0, -1, 11, 100):
        assert w.ExitMessage('x.wrp', quiet) == quiet
    assert len(lines) == 1


def test_version_strings_and_mapinfo_types():
    w = DeWrp()
    assert w.wrp_get_version_str(8) == 'unbinarised 8WVR (arma)'
    assert w.wrp_get_version_str(24) == 'OPRW24 binarised (arma2 or dayz)'
    assert w.wrp_get_version_str(5) == 'unknown wrp version'
    assert w.wrp_get_mapinfo_max_type() == 45
    assert w.wrp_get_mapinfo_type_str(0) == 'tree'
    assert w.wrp_get_mapinfo_type_str(44) == 'river'
    assert w.wrp_get_mapinfo_type_str(45) == 'unknown'
    assert [w.wrp_get_mapinfo_structype(t) for t in (0, 3, 5, 6, 24, 25, 34, 35, 36, 41, 44, 45)] == \
        [2, 6, 0, 1, 5, 4, 3, 8, 6, 4, 10, -1]


def test_missing_and_foreign_files(tmp_path):
    lines, cb = collect()
    w = DeWrp()
    assert w.wrp_Open(tmp_path / 'nothing.wrp', 0, cb) == WrpError.BAD_FILE
    assert w.wrp_Open(b'this is not a terrain at all', 0, cb) == WrpError.BAD_MIME
    assert w.wrp_Open(b'OPRW' + struct.pack('<I', 5) + bytes(64), 0, cb) == WrpError.BAD_MIME
    assert w.wrp_Open(b'8W', 0, cb) == WrpError.PREMATURE_EOF
    assert w.wrp_UnBinarised(tmp_path / 'nothing.wrp') == -1
    assert w.wrp_UnBinarised(b'garbage!garbage!') == -1
    assert w.wrp_GetVersion() == 0 and w.wrp_get_object_count() == 0
    assert w.wrp_GetFilenames(1) is None


def test_unbinarised_by_header():
    head = struct.pack('<4If', 4, 4, 8, 8, 10.0)
    w = DeWrp()
    assert w.wrp_UnBinarised(b'8WVR' + head) == 1
    assert w.wrp_UnBinarised(b'4WVR' + struct.pack('<II', 4, 4)) == 1
    assert w.wrp_UnBinarised(b'1WVR' + struct.pack('<II', 4, 4)) == 1
    assert w.wrp_UnBinarised(b'9WBV' + head) == 0          # a 9WBV does not count as unbinarised
    assert w.wrp_UnBinarised(b'0WZD' + head) == 0
    for version in (17, 18, 20, 23, 24, 26):
        assert w.wrp_UnBinarised(b'OPRW' + struct.pack('<I', version) + head) == 0
    assert w.wrp_UnBinarised(b'OPRW' + struct.pack('<II', 25, 1) + head) == 0
    assert w.wrp_UnBinarised(b'OPRW' + struct.pack('<IQ', 28, 1) + head) == 0
    assert w.wrp_UnBinarised(b'OPRW' + struct.pack('<IBQ', 29, 1, 1) + head) == 0
    assert w.wrp_UnBinarised(b'OPRW' + struct.pack('<I', 2)) == 1   # OFP binaries count as editable
    assert w.wrp_UnBinarised(b'OPRW' + struct.pack('<I', 3) + head[:16]) == 1
    # the DayZ 1.x flavour of OPRW 32
    assert w.wrp_UnBinarised(b'OPRW' + struct.pack('<IQB', 32, 1, 0) + head) == 0
    # the DayZ Terrain Builder export; a 0WZD header with nothing behind it stays "binarised"
    assert w.wrp_UnBinarised(b'1WZD' + head) == 1
    assert w.wrp_UnBinarised(b'2WZD' + head) == -1
    # garbage dimensions are reported and give 11
    lines, cb = collect()
    w.err_callback = cb
    assert w.wrp_UnBinarised(b'8WVR' + struct.pack('<4If', 0, 4, 8, 8, 10.0)) == 11
    assert "Map's layer and/or mapsize is garbage" in lines[0]
    assert w.wrp_UnBinarised(b'8WVR' + head[:10]) == WrpError.PREMATURE_EOF


# --------------------------------------------------------------------------------------
# unbinarised terrains
# --------------------------------------------------------------------------------------

def test_8wvr(tmp_path):
    path = tmp_path / 'island.wrp'
    path.write_bytes(build_8wvr())
    lines, cb = collect()
    w = DeWrp()
    assert w.wrp_Open(path, 0, cb) == 0
    assert lines[0] == 'reading source\n'
    assert w.wrp_info_str() == ('unbinarised 8WVR (arma)\r\nLayers: 4x4 in 40.0 meter cells\r\n'
                                'Elevations: 8x8 in 20.00 meter cells\r\nWorldSize: 0.16km\r\n'
                                '--------------------\r\n')
    assert w.wrp_GetVersion() == 8 and w.wrp_UnBinarised() == 1
    assert not w.wrp_IsOFP() and not w.wrp_IsOFPBinary() and not w.wrp_is_dayz()
    assert w.wrp_GetLayerDimensionsPtr() == (4, 4) and w.wrp_GetMapDimensionsPtr() == (8, 8)
    assert w.wrp_GetLayerResolution() == 40.0 and w.wrp_GetMapResolution() == 20.0
    assert w.wrp_MapToLayerRatio() == 2
    assert list(w.wrp_get_elevations())[:3] == [0.0, 0.5, 1.0] and len(w.wrp_get_elevations()) == 64
    assert w.wrp_get_rvmat_indices_count() == 16 and list(w.wrp_get_rvmat_indices())[:4] == [0, 1, 2, 0]
    assert [f.name for f in w.wrp_get_rvmat()] == ['', 'a\\l0.rvmat', 'a\\l1.rvmat']
    assert w.wrp_get_rvmat_count() == 3 and w.wrp_get_rvmat(1).name == 'a\\l0.rvmat'
    # templates are the distinct names in order of appearance
    assert [m.name for m in w.wrp_get_object_index()] == ['a\\tree.p3d', 'b\\house.p3d']
    assert w.wrp_get_object_index_count() == 2
    assert w.wrp_get_object_count() == 3
    obj = w.wrp_get_object(1)
    assert (obj.id, obj.model_index, obj.name, obj.position) == (6, 0, 'a\\tree.p3d', (10.0, 1.0, 20.0))
    # the name is asked for by object id, the object by index
    assert w.wrp_get_object_name(7) == 'b\\house.p3d' and w.wrp_get_object_name(2) == ''
    assert w.wrp_get_object(3) is None
    assert w.wrp_get_road_count() == 0 and w.wrp_get_mapinfo_count() == 0
    assert w.wrp_get_geography() is None and w.wrp_peaks_get_count() == 0
    # file walk
    assert w.wrp_GetFilenames(1) == 'a\\l0.rvmat'
    assert w.wrp_GetFilenames(0) == 'a\\l1.rvmat'
    assert w.wrp_GetFilenames(0) == 'a\\tree.p3d'
    assert w.wrp_GetFilenames(0) == 'b\\house.p3d'
    assert w.wrp_GetFilenames(0) is None and w.wrp_GetFilenames(0) is None
    assert w.wrp_filenames(13) == ['a\\tree.p3d', 'b\\house.p3d']
    assert w.wrp_filenames(WrpFilenames.RESTART | WrpFilenames.LAYER_FILES_ONLY) == ['a\\l0.rvmat', 'a\\l1.rvmat']
    assert w.GetFilenames(8) == 'a\\tree.p3d'
    w.Close()
    assert w.wrp_GetVersion() == 0 and w.wrp_GetFilenames(1) is None


def test_8wvr_name_gets_extension(tmp_path):
    (tmp_path / 'isle.wrp').write_bytes(build_8wvr())
    w = DeWrp()
    assert w.Open(str(tmp_path / 'isle')) == 0
    assert w.wrp_UnBinarised(str(tmp_path / 'isle')) == 1


def test_8wvr_faults():
    good = build_8wvr()
    lines, cb = collect()
    w = DeWrp()
    assert w.wrp_Open(good + b'\0', 0, cb) == WrpError.RESIDUAL_BYTES
    assert any('residual bytes in file' in line for line in lines)
    assert w.wrp_GetVersion() == 0
    assert w.wrp_Open(good[:-60], 0, cb) == WrpError.PREMATURE_EOF
    assert w.wrp_Open(good[:100], 0, cb) == WrpError.PREMATURE_EOF
    # a layer index beyond the file table
    bad = bytearray(good)
    struct.pack_into('<H', bad, 24 + 64 * 4, 9)
    assert w.wrp_Open(bytes(bad), 0, cb) == WrpError.ILLEGAL_LAYER_INDEX
    assert 'Max index is 3, this index is 9\n' in lines
    # two names glued together
    glued = build_8wvr().replace(b'a\\l0.rvmat' + struct.pack('<I', 0), b'a\\l0.rvmat' + struct.pack('<I', 1))
    assert w.wrp_Open(glued, 0, cb) == WrpError.RVMATS_CATENATED


def test_9wbv():
    w = DeWrp()
    assert w.wrp_Open(build_8wvr(magic=b'9WBV')) == 0
    assert w.wrp_GetVersion() == 9 and w.wrp_get_object_count() == 3
    assert w.wrp_UnBinarised() == 0


def test_4wvr():
    w = DeWrp()
    assert w.wrp_Open(build_4wvr()) == 0
    assert w.wrp_GetVersion() == 4 and w.wrp_IsOFP() and not w.wrp_IsOFPBinary()
    assert w.wrp_GetLayerDimensionsPtr() == w.wrp_GetMapDimensionsPtr() == (4, 4)
    assert w.wrp_GetLayerResolution() == 50.0
    assert list(w.wrp_get_elevations())[:3] == pytest.approx([0.0, 1.0, 2.0])
    assert w.wrp_get_rvmat_count() == 512
    assert w.wrp_filenames(1) == ['data\\a.pac', 'data\\b.pac', 'data3d\\x.p3d']
    assert w.wrp_get_object(0).id == 1 and w.wrp_get_object(0).position == (1.0, 2.0, 3.0)
    assert 'unbinarised 4WVR (ofp)' in w.wrp_info_str()


def test_create_roundtrip(tmp_path):
    src = build_8wvr()
    w = DeWrp()
    assert w.wrp_Create(tmp_path / 'none.wrp') == 11          # nothing open
    assert w.wrp_Open(src) == 0
    out = tmp_path / 'copy.wrp'
    assert w.wrp_Create(out) == 0
    assert out.read_bytes() == src
    assert w.Create(tmp_path / 'noext', 8) == 0 and (tmp_path / 'noext.wrp').exists()
    assert w.wrp_Create(tmp_path / 'x.wrp', 24) == WrpError.CANNOT_CONVERT
    assert w.wrp_Create(tmp_path / 'x.wrp', 4) == WrpError.CANNOT_CONVERT   # layer != map size
    assert w.wrp_Create(tmp_path / 'no' / 'such' / 'dir.wrp', 8) == WrpError.BAD_FILE
    # a 4WVR goes both ways
    src4 = build_4wvr()
    assert w.wrp_Open(src4) == 0
    assert w.wrp_Create(tmp_path / 'four.wrp') == 0
    assert (tmp_path / 'four.wrp').read_bytes() == src4
    assert w.wrp_Create(tmp_path / 'eight.wrp', 8) == 0
    again = DeWrp()
    assert again.wrp_Open(tmp_path / 'eight.wrp') == 0
    assert again.wrp_GetVersion() == 8 and again.wrp_get_object(0).name == 'data3d\\x.p3d'
    assert list(again.wrp_get_elevations()) == list(w.wrp_get_elevations())


def test_create_names_and_progress(tmp_path):
    lines, cb = collect()
    w = DeWrp()
    assert w.wrp_Open(build_8wvr(), 0, cb) == 0
    del lines[:]
    # .wrp is added unless the name ends with it; messages show the name as given
    assert w.wrp_Create(tmp_path / 'my.island_8WVR', 8) == 0 and (tmp_path / 'my.island_8WVR.wrp').exists()
    assert lines == ['Elevations...\r\n', 'layer indices...\n', 'layer files...\n', 'Objects...\n']
    assert w.wrp_Create(tmp_path / 'UP.WRP', 8) == 0 and (tmp_path / 'UP.WRP').exists()
    del lines[:]
    assert w.wrp_Create(tmp_path / 'x', 24) == WrpError.CANNOT_CONVERT
    assert lines == ['\n%s DeWrp:Wrp: cannot convert wrp\n' % (tmp_path / 'x')]
    # the first layer file of an 8WVR is the sea and goes out blank whatever it holds
    w.wrp_get_rvmat(0).name = 'a\\sea.rvmat'
    assert w.wrp_Create(tmp_path / 'sea', 8) == 0
    assert (tmp_path / 'sea.wrp').read_bytes() == build_8wvr()


# --------------------------------------------------------------------------------------
# a terrain from a pew project
# --------------------------------------------------------------------------------------

def pew_project(dims=(8, 4), shift=1, grid=10.0, materials=('--sea--', 'Grass.rvmat', 'Rock.rvmat', 'sand.rvmat'),
                data_path='Tut\\Data', **kw):
    """A project with a layer that is not square, so the direction of its grid shows."""
    import test_pew as tp
    width, height = dims[0] >> shift, dims[1] >> shift
    args = dict(
        data_path=data_path, grid=grid, dims=dims,
        heights=[i + 0.5 for i in range(dims[0] * dims[1])],
        templates=[tp.template(1, 'CA\\Buildings\\House.p3d', 'house', otype=2),
                   tp.template(5, 'ca\\plants\\Tree One.p3d', 'tree one')],
        objects=[tp.obj(0, 1, tp.IDENT + ((10.5, 3.0, 20.25),)), tp.obj(1, 5, tp.ROTATED, name='oak'),
                 tp.obj(2, 0, valid=0), tp.obj(3, 5, tp.ROTATED)],
        selected='base',
        layers=[tp.layer_default(shift, 'base', [(64, name, 0) for name in materials],
                                 [(7 * i + 1) % len(materials) for i in range(width * height)])])
    args.update(kw)
    return tp.build_pew(60, **args)


def open_pew(data):
    from bisbox.depbo.pew import DePew
    pew = DePew()
    assert pew.pew_Open(data) == 0
    return pew


PEW_MATRICES = ((1.0, 0.0, 0.0, 0.0, 1.0, 0.0, 0.0, 0.0, 1.0, 10.5, 3.0, 20.25),
                (0.0, 0.0, -1.0, 0.0, 1.0, 0.0, 1.0, 0.0, 0.0, 30.0, 0.0, 40.0))


def expected_from_pew():
    """The 8WVR that is made of :func:`pew_project`, byte by byte."""
    out = bytearray(b'8WVR' + struct.pack('<4If', 4, 2, 8, 4, 20.0))
    out += struct.pack('<32f', *[i + 0.5 for i in range(32)])
    out += struct.pack('<8H', 1, 1, 0, 0, 3, 3, 2, 2)
    out += struct.pack('<II', 3, 0)
    for name in (b'tut\\data\\rock.rvmat', b'tut\\data\\sand.rvmat'):
        out += struct.pack('<I', len(name)) + name + struct.pack('<I', 0)
    for oid, which, name in ((0, 0, b'ca\\buildings\\house.p3d'), (1, 1, b'ca\\plants\\tree one.p3d'),
                             (3, 1, b'ca\\plants\\tree one.p3d')):
        out += struct.pack('<12fII', *PEW_MATRICES[which], oid, len(name)) + name
    return bytes(out + bytes(56))


def test_create_from_pew(tmp_path):
    pew = open_pew(pew_project())
    lines, cb = collect()
    w = DeWrp()
    assert w.wrp_Open(build_oprw()) == 0            # whatever was open is replaced
    assert w.wrp_CreateFromPew(8, pew, cb) == 0
    assert lines == ['...Header\r\n', '...Elevations\r\n', '...layers\r\n', '...Objects\r\n']
    assert w.wrp_GetVersion() == 8 and w.wrp_UnBinarised() == 1 and w.wrp_IsOFP() == 0
    assert w.wrp_GetLayerDimensionsPtr() == (4, 2) and w.wrp_GetMapDimensionsPtr() == (8, 4)
    # the layer cell is the project's grid size times the layer's coarseness
    assert w.wrp_GetLayerResolution() == 20.0 and w.wrp_GetMapResolution() == 10.0
    assert w.wrp_MapToLayerRatio() == 2
    assert list(w.wrp_get_elevations()) == [i + 0.5 for i in range(32)]
    # row by row in the project, column by column in the terrain
    assert list(pew.pew_get_layer().indexes) == [1, 0, 3, 2, 1, 0, 3, 2]
    assert list(w.wrp_get_rvmat_indices()) == [1, 1, 0, 0, 3, 3, 2, 2]
    # the sea is left out; folder and name are joined and made lower case
    assert [f.name for f in w.wrp_get_rvmat()] == ['tut\\data\\grass.rvmat', 'tut\\data\\rock.rvmat',
                                                  'tut\\data\\sand.rvmat']
    objects = w.wrp_get_object()
    assert [(o.id, o.model_index, o.name) for o in objects] == [
        (0, 1, 'ca\\buildings\\house.p3d'), (1, 5, 'ca\\plants\\tree one.p3d'),
        (3, 5, 'ca\\plants\\tree one.p3d')]
    assert objects[0].matrix == PEW_MATRICES[0] and objects[2].matrix == PEW_MATRICES[1]
    assert w.wrp_get_object_index_count() == 0
    # the names of the project's templates are lowered too
    assert pew.pew_get_template(1).filename == 'ca\\buildings\\house.p3d'
    del lines[:]
    assert w.wrp_Create(tmp_path / 'out', 8) == 0
    assert lines == ['Elevations...\r\n', 'layer indices...\n', 'layer files...\n', 'Objects...\n']
    # written, the first material left is blanked, so every index is one material off
    assert (tmp_path / 'out.wrp').read_bytes() == expected_from_pew()
    again = DeWrp()
    assert again.wrp_Open(tmp_path / 'out.wrp') == 0
    assert [f.name for f in again.wrp_get_rvmat()] == ['', 'tut\\data\\rock.rvmat', 'tut\\data\\sand.rvmat']
    assert again.wrp_get_object_index_count() == 2 and again.wrp_get_object_count() == 3
    # the heights are a copy: the project can go
    pew.Close()
    assert len(w.wrp_get_elevations()) == 32


@pytest.mark.parametrize('dims,shift,grid,layer,cell', [
    ((8, 8), 0, 12.5, (8, 8), 12.5), ((16, 8), 2, 10.0, (4, 2), 40.0), ((16, 16), 3, 7.5, (2, 2), 60.0),
    ((32, 32), 5, 1.0, (1, 1), 32.0)])
def test_create_from_pew_layer_sizes(dims, shift, grid, layer, cell):
    w = DeWrp()
    assert w.wrp_CreateFromPew(8, open_pew(pew_project(dims, shift, grid))) == 0
    assert w.wrp_GetLayerDimensionsPtr() == layer and w.wrp_GetMapDimensionsPtr() == dims
    assert w.wrp_GetLayerResolution() == cell and w.wrp_GetMapResolution() == grid
    assert len(w.wrp_get_rvmat_indices()) == layer[0] * layer[1]


def test_create_from_pew_materials():
    w = DeWrp()
    # no data path: the names as they are; only the sea: nothing
    assert w.wrp_CreateFromPew(8, open_pew(pew_project(data_path='', materials=('--sea--', 'Dir\\A.rvmat')))) == 0
    assert [f.name for f in w.wrp_get_rvmat()] == ['dir\\a.rvmat']
    assert w.wrp_CreateFromPew(8, open_pew(pew_project(materials=('--sea--',)))) == 0
    assert w.wrp_get_rvmat_count() == 0 and list(w.wrp_get_rvmat_indices()) == [0] * 8
    # a first layer of the other kind gives blank indexes and no files, and no error
    import test_pew as tp
    other = tp.layer_other(1, 'o', range(8), range(8), [1, 2], 0)
    usual = tp.layer_default(1, 'base', [(1, '--sea--', 0), (64, 'g.rvmat', 0)], [1] * 8)
    w = DeWrp()
    assert w.wrp_CreateFromPew(8, open_pew(pew_project(layers=[other, usual]))) == 0
    assert w.wrp_get_rvmat_count() == 0 and list(w.wrp_get_rvmat_indices()) == [0] * 8
    assert w.wrp_get_object_count() == 3


def test_create_from_pew_refusals(capsys):
    w = DeWrp()
    lines, cb = collect()
    assert w.wrp_CreateFromPew(8, open_pew(pew_project(layers=[])), cb) == 1
    assert capsys.readouterr().err == 'no pew layers exist\n' and lines == []
    errors = []
    w.err_callback = lambda text: errors.append(text) or True
    assert w.wrp_CreateFromPew(8, open_pew(pew_project(layers=[]))) == 1 and errors == ['no pew layers exist\n']
    w.err_callback = None
    pew = open_pew(pew_project())
    for version in (4, 9, 24, 0):
        assert w.wrp_CreateFromPew(version, pew, cb) == WrpError.CANNOT_CONVERT
    assert lines == [] and w.wrp_GetVersion() == 0
    # a layer more than 32 times coarser than the heights
    pew.pew_get_layer().shift = 6
    assert w.wrp_CreateFromPew(8, pew, cb) == WrpError.CANNOT_CONVERT and lines == []
    # an object whose template is gone ends it there
    pew = open_pew(pew_project())
    pew.pew_get_object(1).template_id = 77
    assert w.wrp_CreateFromPew(8, pew, cb) == WrpError.NO_TEMPLATE == 22
    assert lines[-1] == '...Objects\r\n' and w.wrp_get_object_count() == 2
    assert w.ErrorString(22) == 'wrp: no template exists for an object'


def test_1wzd(tmp_path):
    src = build_8wvr(magic=b'1WZD', tail=TB_TAIL)
    w = DeWrp()
    assert w.wrp_UnBinarised(src) == 1
    lines, cb = collect()
    assert w.wrp_Open(src, 0, cb) == 0
    assert w.wrp_GetVersion() == WrpVersion.DAYZ_1WZD == 101 and w.wrp_UnBinarised() == 1
    assert w.wrp_IsOFP() == 0 and w.wrp_is_dayz() == 0
    assert w.wrp_get_version_str() == 'unbinarised 1WZD (dayz)'
    assert w.wrp_info_str().startswith('unbinarised 1WZD (dayz)\r\nLayers: 4x4 in 40.0 meter cells\r\n')
    assert lines[-3:] == ['layer indices...\n', 'layer files...\n', 'Objects...\n']
    assert w.wrp_GetLayerDimensionsPtr() == (4, 4) and w.wrp_GetMapDimensionsPtr() == (8, 8)
    assert list(w.wrp_get_elevations()) == [i * 0.5 for i in range(64)]
    assert list(w.wrp_get_rvmat_indices()) == [i % 3 for i in range(16)]
    assert [f.name for f in w.wrp_get_rvmat()] == ['', 'a\\l0.rvmat', 'a\\l1.rvmat']
    # the same rules as for an 8WVR: templates are the distinct names
    assert w.wrp_get_object_count() == 3 and w.wrp_get_object_index_count() == 2
    objs = w.wrp_get_object()
    assert [(o.id, o.model_index, o.name, o.extra) for o in objs] == [
        (5, 0, 'a\\tree.p3d', TB_DWORD), (6, 0, 'a\\tree.p3d', TB_DWORD + 1),
        (7, 1, 'b\\house.p3d', TB_DWORD + 2)]
    assert objs[2].matrix == (*IDENT, 20.0, 1.0, 40.0) and objs[2].position == (20.0, 1.0, 40.0)
    assert w.wrp_get_object_name(6) == 'a\\tree.p3d' and w.wrp_get_object_name(1) == ''
    # what the build pipeline asks for: 13 then 0 until None
    assert w.wrp_GetFilenames(13) == 'a\\tree.p3d'
    assert w.wrp_GetFilenames(0) == 'b\\house.p3d' and w.wrp_GetFilenames(0) is None
    assert w.wrp_filenames(WrpFilenames.RESTART) == ['a\\l0.rvmat', 'a\\l1.rvmat', 'a\\tree.p3d',
                                                     'b\\house.p3d']
    assert w.wrp_filenames(0x11) == ['a\\l0.rvmat', 'a\\l1.rvmat']
    assert w.wrp_get_land_class_count() == 0 and w.wrp_get_road_count() == 0
    assert w.wrp_get_cell_image() is None
    # written back it is the same file, the uninitialised closing record included
    out = tmp_path / 'copy.wrp'
    assert w.wrp_Create(out) == 0 and out.read_bytes() == src
    assert w.wrp_Create(out, 101) == 0 and out.read_bytes() == src
    # as an 8WVR the dword goes; back to a 1WZD it is zero
    assert w.wrp_Create(tmp_path / 'eight.wrp', 8) == 0
    assert (tmp_path / 'eight.wrp').read_bytes() == build_8wvr(tail=TB_TAIL)
    eight = DeWrp()
    assert eight.wrp_Open(tmp_path / 'eight.wrp') == 0 and eight.wrp_GetVersion() == 8
    assert eight.wrp_Create(tmp_path / 'one.wrp', 101) == 0
    again = DeWrp()
    assert again.wrp_UnBinarised(tmp_path / 'one.wrp') == 1 and again.wrp_Open(tmp_path / 'one.wrp') == 0
    assert [(o.id, o.name, o.extra, o.matrix) for o in again.wrp_get_object()] == [
        (o.id, o.name, 0, o.matrix) for o in objs]
    assert list(again.wrp_get_elevations()) == list(w.wrp_get_elevations())


def test_1wzd_faults():
    src = build_8wvr(magic=b'1WZD')
    w = DeWrp()
    lines, cb = collect()
    w.err_callback = cb
    # cut inside the dword, inside a name, and before the closing record
    first = src.index(b'a\\tree.p3d')
    for cut in (first - 2, first + 3, len(src) - 56, len(src) - 1):
        assert w.wrp_Open(src[:cut]) == WrpError.PREMATURE_EOF
        assert w.wrp_GetVersion() == 0
    assert w.wrp_Open(src + b'\0') == WrpError.RESIDUAL_BYTES
    # read as an 8WVR the dword is taken for the start of the name and the list derails
    assert w.wrp_Open(b'8WVR' + src[4:]) != 0
    # no objects at all: the file may end behind the layer files, or with the closing record
    empty = build_8wvr(magic=b'1WZD', objects=())
    assert w.wrp_Open(empty) == 0 and w.wrp_get_object_count() == 0
    assert w.wrp_Open(empty[:-56]) == 0 and w.wrp_get_object_count() == 0
    assert w.wrp_filenames(13) == []
    # an index past the layer files
    bad = bytearray(src)
    struct.pack_into('<H', bad, 24 + 4 * 64, 9)
    assert w.wrp_Open(bytes(bad)) == WrpError.ILLEGAL_LAYER_INDEX


def test_0wzd_in_the_8wvr_layout(tmp_path):
    """Terrain Builder's older export: an 8WVR with another signature."""
    src = build_8wvr(magic=b'0WZD', tail=TB_TAIL)
    w = DeWrp()
    assert w.wrp_UnBinarised(src) == 1
    assert w.wrp_Open(src) == 0
    assert w.wrp_GetVersion() == 8 and w.wrp_UnBinarised() == 1
    assert w.wrp_info_str().startswith('unbinarised 0WZD (dayz)\r\n')
    assert w.wrp_get_object_count() == 3 and w.wrp_filenames(13) == ['a\\tree.p3d', 'b\\house.p3d']
    out = tmp_path / 'copy.wrp'
    assert w.wrp_Create(out) == 0 and out.read_bytes() == src           # keeps its signature
    assert w.wrp_Create(out, 8) == 0 and out.read_bytes() == b'8WVR' + src[4:]
    assert w.wrp_Create(out, 101) == 0 and out.read_bytes()[:4] == b'1WZD'
    # the other reading of the signature (an OPRW 25 without AppID) still works
    binned = b'0WZD' + build_oprw(24)[8:]
    assert w.wrp_UnBinarised(binned) == 0
    assert w.wrp_Open(binned) == 0 and w.wrp_GetVersion() == 25 and w.wrp_UnBinarised() == 0


# --------------------------------------------------------------------------------------
# packed grids
# --------------------------------------------------------------------------------------

def test_quadtree_uniform():
    r = wrpmod._Reader(b'\0' + bytes([1, 2, 3, 4]))
    grid, uniform = wrpmod._quadtree(r, 'B', 4, 4)
    assert list(grid) == [1, 2, 1, 2, 3, 4, 3, 4] * 2 and uniform == 0x04030201
    r = wrpmod._Reader(b'\0' + struct.pack('<HH', 7, 9))
    grid, _ = wrpmod._quadtree(r, 'H', 4, 2)
    assert list(grid) == [7, 9, 7, 9] * 2
    r = wrpmod._Reader(b'\0' + struct.pack('<I', 123456))
    grid, _ = wrpmod._quadtree(r, 'I', 3, 3)
    assert list(grid) == [123456] * 9 and r.remaining() == 0


def test_quadtree_nodes():
    # 4x4 dwords: one node, every child a leaf of its own
    raw = b'\x01' + struct.pack('<H', 0) + struct.pack('<16I', *range(16))
    grid, uniform = wrpmod._quadtree(wrpmod._Reader(raw), 'I', 4, 4)
    assert list(grid) == list(range(16)) and uniform is None
    # 8x8 bytes: one node of 2x2 leaves
    raw = b'\x01' + struct.pack('<H', 0) + b''.join(bytes([i, i + 100, i + 50, i + 150]) for i in range(16))
    grid, _ = wrpmod._quadtree(wrpmod._Reader(raw), 'B', 8, 8)
    assert list(grid[0:8]) == [0, 100, 1, 101, 2, 102, 3, 103]
    assert list(grid[8:16]) == [50, 150, 51, 151, 52, 152, 53, 153]
    assert list(grid[16:20]) == [4, 104, 5, 105]
    # 16x16 dwords: root with one child node, the rest uniform leaves
    raw = (b'\x01' + struct.pack('<H', 1 << 5)
           + b''.join(struct.pack('<I', 1000 + i) for i in range(5))
           + struct.pack('<H', 0) + struct.pack('<16I', *range(16))
           + b''.join(struct.pack('<I', 1000 + i) for i in range(6, 16)))
    r = wrpmod._Reader(raw)
    grid, _ = wrpmod._quadtree(r, 'I', 16, 16)
    assert r.remaining() == 0
    assert grid[0] == 1000 and grid[3] == 1000 and grid[15] == 1003
    assert [grid[y * 16 + x] for y in range(4, 8) for x in range(4, 8)] == list(range(16))
    assert grid[15 * 16 + 15] == 1015
    # a child flagged as node below the leaf level is a decode error
    with pytest.raises(wrpmod._Code):
        wrpmod._quadtree(wrpmod._Reader(b'\x01' + struct.pack('<H', 1) + bytes(200)), 'I', 4, 4)


# --------------------------------------------------------------------------------------
# binarised terrains
# --------------------------------------------------------------------------------------

@pytest.mark.parametrize('version,wide', [(24, False), (24, True), (25, False), (26, False),
                                          (28, True), (29, True), (23, False)])
def test_oprw(version, wide):
    data = build_oprw(version, wide_ids=wide)
    lines, cb = collect()
    w = DeWrp()
    assert w.wrp_Open(data, 0, cb, name='t.wrp') == 0, lines
    assert w.wrp_GetVersion() == version and w.wrp_UnBinarised() == 0
    assert w.wrp_is_dayz() == int(wide)
    assert w.wrp_GetLayerDimensionsPtr() == (4, 4) and w.wrp_GetMapDimensionsPtr() == (8, 8)
    assert w.wrp_MapToLayerRatio() == 2 and w.wrp_GetMapResolution() == 20.0
    assert w.wrp_peaks_get_count() == 2 and w.wrp_peaks_get_array()[1] == (4.0, 5.0, 6.0)
    assert list(w.wrp_get_geography()) == [0] * 16
    assert list(w.wrp_get_cell_env_sounds()) == [0] * 16
    assert list(w.wrp_get_rvmat_indices()) == [1, 2] * 8
    assert list(w.wrp_get_texture_mapping()) == [7] * 64
    assert list(w.wrp_get_elevations()) == [float(i) for i in range(64)]
    assert len(w.wrp_get_cluttermask()) == (64 if version >= 24 else 16)
    assert len(w.wrp_get_persistent_table()) == 16 and len(w.wrp_get_subdivision_hints()) == 64
    assert list(w.wrp_get_object_offsets()) == [0] * 16 and list(w.wrp_get_map_offsets()) == [0] * 16
    assert w.wrp_get_cell_ext_flags() is None
    assert [(f.name, f.flag) for f in w.wrp_get_rvmat()] == [('', 0), ('t\\l0.rvmat', 0), ('t\\l1.rvmat', 0)]
    assert w.wrp_get_land_class_count() == 2
    lc = w.wrp_get_land_class(1)
    assert (lc.class_name, lc.name, lc.position, lc.object_id) == ('FuelStation', 't\\fuel.p3d', (1.0, 2.0, 3.0), 101)
    assert w.wrp_get_road_count() == 1
    cell = w.wrp_get_roadxy()[0]
    part = cell.parts[0]
    assert (cell.x, cell.y, part.object_id, part.name) == (1, 1, 77, 't\\road.p3d')
    assert part.positions == [(1.0, 2.0, 3.0), (4.0, 5.0, 6.0)] and part.matrix[9:] == (4.0, 5.0, 6.0)
    assert part.types == (b'\x01\x02' if version >= 24 else b'')
    assert w.wrp_get_object_count() == 3
    objs = list(w.wrp_get_object())
    assert [(o.id, o.model_index, o.name, o.flags) for o in objs] == [
        (10, 0, 't\\tree.p3d', 2), (11, 1, 't\\road.p3d', 2), (12, 2, 't\\fuel.p3d', 2)]
    assert w.wrp_get_object(-1) is None and w.wrp_get_object()[-1].id == 12
    assert w.wrp_get_mapinfo_count() == 2
    info = w.wrp_get_mapinfo(0)
    assert (info.type, info.struct_type, info.type_str, info.object_id, len(info.data)) == (0, 2, 'tree', 5, 16)
    assert w.wrp_get_mapinfo(1).struct_type == 6 and len(w.wrp_get_mapinfo(1).data) == 44
    # the walks pboProject does
    assert w.wrp_filenames(13) == ['t\\tree.p3d', 't\\road.p3d', 't\\fuel.p3d', 't\\road.p3d']
    assert w.wrp_filenames(1) == ['t\\l0.rvmat', 't\\l1.rvmat', 't\\tree.p3d', 't\\road.p3d', 't\\fuel.p3d',
                                  't\\road.p3d', 't\\fuel.p3d', 't\\fuel.p3d']
    assert w.wrp_filenames(0x11) == ['t\\l0.rvmat', 't\\l1.rvmat']
    assert 'Road Network ...\n' in lines and 'MapInfo...\n' in lines
    info_str = w.wrp_info_str()
    assert ('AppID: 0x1234\r\n' in info_str) == (version in (25, 28))


def test_oprw_packed_arrays():
    """16x16 map cells: the big arrays are stored as LZO streams."""
    data = build_oprw(24, layer=4, ratio=8)
    w = DeWrp()
    assert w.wrp_Open(data) == 0
    assert w.wrp_GetMapDimensionsPtr() == (32, 32)
    assert list(w.wrp_get_elevations()) == [float(i) for i in range(1024)]
    assert list(w.wrp_get_texture_mapping()) == [7] * 1024
    assert w.wrp_get_object_count() == 3


def test_oprw_sound_map_per_map_cell():
    """Arma 3 keeps the sound map per map cell: a tree deeper than the layer allows."""
    leaf = b''.join(bytes([i, i, i, i]) for i in range(16))
    tree = b'\x01' + struct.pack('<H', 1) + struct.pack('<H', 0) + leaf + bytes(15 * 4)
    data = build_oprw(25, layer=4, ratio=4, sound_tree=tree)
    w = DeWrp()
    assert w.wrp_Open(data) == 0
    sounds = w.wrp_get_cell_env_sounds()
    assert len(sounds) == 256 and sounds[2] == 1 and sounds[16 * 2 + 2] == 5


def test_oprw_faults():
    lines, cb = collect()
    w = DeWrp()
    good = build_oprw(24)
    assert w.wrp_Open(good[:-1], 0, cb) == WrpError.PREMATURE_EOF
    # trailing bytes land in the map info, which is read to the end of the file
    assert w.wrp_Open(good + struct.pack('<II', 5, 1), 0, cb, name='t.wrp') == 0
    assert any('MapInfoSize is incorrect\nIs 68, should be 60' in line for line in lines)
    assert w.wrp_get_mapinfo_count() == 3
    del lines[:]
    assert w.wrp_Open(good + struct.pack('<II', 77, 1), 0, cb) == 0
    assert any('unknown map = type (77)' in line for line in lines)
    # objects that do not fill their block
    bad = build_oprw(24, objects=3)
    marker = struct.pack('<I', 180)
    at = bad.index(b'\0\0\0\0\0' + marker) + 5
    bad = bad[:at] + struct.pack('<I', 170) + bad[at + 4:]
    assert w.wrp_Open(bad, 0, cb) == WrpError.BAD_OBJECT_SIZE
    # the road net does not have the size announced
    net = struct.pack('<I', 999)
    at = good.index(net) + 4
    bad = good[:at] + struct.pack('<I', 5) + good[at + 4:]
    assert w.wrp_Open(bad, 0, cb) == WrpError.WRONG_ROAD_SIZES
    # arma 2 or dayz cannot be told apart with a single land class
    del lines[:]
    assert w.wrp_Open(build_oprw(24, land=1), 0, cb) == 11
    assert any('makes detection of a dayz vs arma2 wrp impossible' in line for line in lines)
    assert w.wrp_Open(build_oprw(25, land=1), 0, cb) == 0
    # a DayZ OPRW 32 without its cell image, a vbs2 one that stops in its table
    head = struct.pack('<4If', 4, 4, 8, 8, 10.0)
    assert w.wrp_Open(b'OPRW' + struct.pack('<IQB', 32, 1, 0) + head + bytes(64), 0, cb) == 11
    assert w.wrp_Open(b'OPRW' + struct.pack('<I', 33) + head + bytes(64), 0, cb) == WrpError.PREMATURE_EOF


def test_oprw_id_width_is_detected():
    """OPRW 24 is Arma 2 (32 bit ids) or early DayZ (64 bit): the file tells."""
    narrow, wide = DeWrp(), DeWrp()
    assert narrow.wrp_Open(build_oprw(24, wide_ids=False, land=0)) == 0
    assert wide.wrp_Open(build_oprw(24, wide_ids=True, land=0)) == 0
    assert (narrow.wrp_is_dayz(), wide.wrp_is_dayz()) == (0, 1)
    assert narrow.wrp_get_roadxy()[0].parts[0].object_id == wide.wrp_get_roadxy()[0].parts[0].object_id == 77
    plain = DeWrp()
    assert plain.wrp_Open(build_oprw(24, land=0, roads=False)) == 0 and plain.wrp_is_dayz() == 0


def test_ofp_oprw3():
    """OFP Resistance binary: LZSS arrays, 56 byte objects running to a final -1."""
    n = 32 * 32
    out = bytearray(b'OPRW' + struct.pack('<I', 3) + struct.pack('<4I', 32, 32, 32, 32))
    out += lzss_compress(bytes(4 * n))                                    # geography dwords
    out += lzss_compress(bytes([3]) * n)                                  # env sounds
    out += struct.pack('<I', 0)                                           # peaks
    out += lzss_compress(struct.pack('<%dH' % n, *([1] * n)))             # texture indices
    out += lzss_compress(bytes(4 * n))                                    # clutter dwords
    out += lzss_compress(struct.pack('<%df' % n, *([2.5] * n)))           # elevations
    out += struct.pack('<I', 2) + b'\0\0' + b'data\\a.pac\0\0'
    out += struct.pack('<I', 1) + b'data3d\\x.p3d\0'
    out += struct.pack('<II', 4, 0) + matrix(1, 2, 3)
    out += struct.pack('<I', 0xFFFFFFFF)
    w = DeWrp()
    assert w.wrp_Open(bytes(out)) == 0
    assert w.wrp_GetVersion() == 3 and w.wrp_IsOFP() and w.wrp_IsOFPBinary() and w.wrp_UnBinarised() == 1
    assert w.wrp_GetLayerResolution() == 50.0
    assert set(w.wrp_get_elevations()) == {2.5} and set(w.wrp_get_cell_env_sounds()) == {3}
    assert len(w.wrp_get_cell_ext_flags()) == n
    assert w.wrp_get_object_count() == 1 and w.wrp_get_object(0).name == 'data3d\\x.p3d'
    assert w.wrp_filenames(1) == ['data\\a.pac', 'data3d\\x.p3d']
    lines, cb = collect()
    out[-4:] = struct.pack('<I', 1)
    assert w.wrp_Open(bytes(out), 0, cb) == 11 and any('ofp always1 not 1' in line for line in lines)
    # a damaged LZSS checksum: a message, not an error code
    out[-4:] = struct.pack('<I', 0xFFFFFFFF)
    broken = bytearray(out)
    first = 24 + len(lzss_compress(bytes(4 * n)))
    broken[first - 1] ^= 0xFF
    del lines[:]
    assert w.wrp_Open(bytes(broken), 0, cb) == 11
    assert lines[-1] == '\n<memory>: lzss compression error\n'
    # the checksum may be the sum of the bytes as signed chars too
    high = bytes([200]) * n
    start = bytes(out).index(lzss_compress(bytes([3]) * n))
    signed = lzss_compress(high)[:-4] + struct.pack('<I', (200 - 256) * n & 0xFFFFFFFF)
    other = bytes(out[:start]) + signed + bytes(out[start + len(lzss_compress(bytes([3]) * n)):])
    assert w.wrp_Open(other, 0, cb) == 0 and set(w.wrp_get_cell_env_sounds()) == {200}
    assert w.wrp_Open(other.replace(signed, signed[:-4] + struct.pack('<I', 5)), 0, cb) == 11


# --------------------------------------------------------------------------------------
# DayZ 1.x: OPRW 32 with an ENFI cell image
# --------------------------------------------------------------------------------------

def test_road_cells_run_column_by_column():
    w = DeWrp()
    assert w.wrp_Open(build_oprw(24, road_cell=6)) == 0
    cell = w.wrp_get_roadxy()[0]
    assert (cell.x, cell.y) == (1, 2)


def test_dayz_object_ids():
    wide = dayz_object_id(334, 595, 0x0400051E)
    assert wide == 0x80129800A700051E                   # a land class of a real world
    assert dayz_object_id_parts(wide) == (334, 595, 0x51E)
    assert dayz_object_id_parts(dayz_object_id(0xFFFFF, 0, 0)) == (0xFFFFF, 0, 0)


def test_enfi_cell_image():
    ramp = [(x + y) % 7 for y in range(64) for x in range(64)]
    other = [(x * y) % 16 for y in range(64) for x in range(64)]
    # 128 x 128: two stored tiles, two that are one value throughout
    raw = build_enfi(128, 128, [ramp, 3, 0, other])
    img = wrpmod._decode_enfi(raw)
    assert (img.version, img.width, img.height, img.tile_shift, img.bits, img.tag) == (1, 128, 128, 6, 4, 0x867F)
    assert img.tile_values == b'\xff\x03\x00\xff' and img.tile_stored == b'\x09' and img.raw == raw
    cells = img.cells
    assert len(cells) == 128 * 128
    for y in (0, 1, 31, 63):
        assert list(cells[y * 128:y * 128 + 64]) == ramp[y * 64:y * 64 + 64]
        assert list(cells[y * 128 + 64:y * 128 + 128]) == [3] * 64
        assert list(cells[(64 + y) * 128:(64 + y) * 128 + 64]) == [0] * 64
        assert list(cells[(64 + y) * 128 + 64:(64 + y) * 128 + 128]) == other[y * 64:y * 64 + 64]
    # a fill byte of 0xFF without a stored tile: every cell 15 (seen in Addon Builder output)
    img = wrpmod._decode_enfi(build_enfi(64, 64, [0xFF]))
    assert set(img.cells) == {15} and len(img.raw) == 34
    # sizes that are no multiple of the tile: the tile is stored whole, its edge is used
    img = wrpmod._decode_enfi(build_enfi(8, 8, [ramp]))
    assert list(img.cells) == [(x + y) % 7 for y in range(8) for x in range(8)]
    # another cell width is kept as it is, undecoded
    odd = bytearray(raw)
    odd[17] = 8
    img = wrpmod._decode_enfi(bytes(odd))
    assert img.cells is None and img.bits == 8 and img.raw == bytes(odd)
    for bad in (b'ENFJ' + raw[4:], raw[:-1], raw + b'\0', raw[:20]):
        with pytest.raises(wrpmod._Thrown):
            wrpmod._decode_enfi(bad)
    wrong = bytearray(raw)
    wrong[32 + 4] = 0x0B            # a tile more is marked than is stored
    with pytest.raises(wrpmod._Thrown):
        wrpmod._decode_enfi(bytes(wrong))


def test_oprw32_dayz(tmp_path):
    ramp = [(x + y) % 7 for y in range(64) for x in range(64)]
    data = build_oprw(32, wide_ids=True, road_cell=6, enfi=build_enfi(8, 8, [ramp]))
    lines, cb = collect()
    w = DeWrp()
    assert w.wrp_UnBinarised(data) == 0
    assert w.wrp_Open(data, 0, cb, name='t.wrp') == 0, lines
    assert w.wrp_GetVersion() == 32 and w.wrp_UnBinarised() == 0 and w.wrp_is_dayz() == 1
    assert w.wrp_info_str().startswith('OPRW32 binarised (dayz)\r\nLayers: 4x4 in 40.0 meter cells\r\n')
    assert 'cell image...\r\n' in lines and 'clutter...\r\n' not in lines
    assert w.wrp_GetLayerDimensionsPtr() == (4, 4) and w.wrp_GetMapDimensionsPtr() == (8, 8)
    assert w.wrp_peaks_get_count() == 2
    assert list(w.wrp_get_rvmat_indices()) == [1, 2] * 8
    assert list(w.wrp_get_elevations()) == [float(i) for i in range(64)]
    # the image stands in for these two
    assert w.wrp_get_cluttermask() is None and w.wrp_get_texture_mapping() is None
    img = w.wrp_get_cell_image()
    assert (img.width, img.height) == (8, 8)
    assert list(img.cells) == [(x + y) % 7 for y in range(8) for x in range(8)]
    assert [(f.name, f.flag) for f in w.wrp_get_rvmat()] == [('', 0), ('t\\l0.rvmat', 0), ('t\\l1.rvmat', 0)]
    assert w.wrp_get_land_class_count() == 2 and w.wrp_get_land_class(1).object_id == 101
    cell = w.wrp_get_roadxy()[0]
    assert (cell.x, cell.y, cell.parts[0].object_id, cell.parts[0].types) == (1, 2, 77, b'\x01\x02')
    # 64 byte object records: id, template, matrix, flags and one more dword
    objs = list(w.wrp_get_object())
    assert [(o.id, o.model_index, o.name, o.flags, o.extra) for o in objs] == [
        (10, 0, 't\\tree.p3d', 2, 0), (11, 1, 't\\road.p3d', 2, 1), (12, 2, 't\\fuel.p3d', 2, 0)]
    assert objs[2].position == (2.0, 0.0, 4.0)
    assert w.wrp_get_mapinfo_count() == 2 and w.wrp_get_mapinfo(0).object_id == 5
    assert w.wrp_filenames(13) == ['t\\tree.p3d', 't\\road.p3d', 't\\fuel.p3d', 't\\road.p3d']
    assert w.wrp_filenames(0x11) == ['t\\l0.rvmat', 't\\l1.rvmat']
    # a binarised terrain is only written as the version it was read as
    assert w.wrp_Create(tmp_path / 'x.wrp', 32) == 0
    assert w.wrp_Create(tmp_path / 'y.wrp', 25) == WrpError.CANNOT_CONVERT


def test_oprw32_dayz_bigger_and_broken():
    """128 x 128 map cells: four image tiles, every big array an LZO stream."""
    ramp = [(x + y) % 7 for y in range(64) for x in range(64)]
    image = build_enfi(128, 128, [ramp, 3, 0, ramp])
    data = build_oprw(32, layer=64, ratio=2, wide_ids=True, land=0, enfi=image)
    w = DeWrp()
    assert w.wrp_Open(data) == 0
    assert w.wrp_get_object_count() == 3 and w.wrp_get_road_count() == 1
    assert (w.wrp_get_roadxy()[0].x, w.wrp_get_roadxy()[0].y) == (0, 5)
    cells = w.wrp_get_cell_image().cells
    assert len(cells) == 128 * 128 and cells[127] == 3 and cells[64 * 128] == 0
    assert list(cells[127 * 128 + 64:]) == ramp[63 * 64:]
    assert len(w.wrp_get_elevations()) == 128 * 128
    lines, cb = collect()
    w.err_callback = cb
    # an object area that is no multiple of 64 bytes: the size sits behind the object offsets
    at = data.index(struct.pack('<I', 3 * 64) + b'\0' + bytes(4))
    assert w.wrp_Open(data[:at] + struct.pack('<I', 3 * 60) + data[at + 4:]) == WrpError.BAD_OBJECT_SIZE
    assert w.wrp_Open(data[:-36]) == WrpError.PREMATURE_EOF     # the last map record is cut
    # no ENFI where it has to be
    small = build_oprw(32, wide_ids=True, enfi=b'ENFX' + bytes(40))
    assert w.wrp_Open(small) == 11 and 'not an ENFI block' in lines[-1]
    assert w.wrp_UnBinarised(small) == 0
    # cut inside an LZO stream
    assert w.wrp_Open(data[:len(data) // 2]) == 11 and lines[-1] == '\n<memory>: lzo compression error\n'


# --------------------------------------------------------------------------------------
# roadslib.cfg
# --------------------------------------------------------------------------------------

ROADS_OK = r'''
// comment
class RoadTypesLibrary
{
    class Road0001
    {
        width = 6;
        mainStrTex = "a\roads\data\road_ca.paa";  /* straight */
        mainTerTex = "a\roads\data\road_end_ca.paa";
        mainMat = "a\roads\data\road.rvmat";
        map = "main road";
        AIpathOffset = 1.5;
    };
    class road0002 : Road0001
    {
        width = 4;
        mainStrTex = "plain_ca.paa";
        mainTerTex = "plain_end_ca.paa";
        mainMat = "a\roads\data\road.rvmat";
        map = "track";
        AIpathOffset = 0;
    };
};
'''


def roads_check(tmp_path, text):
    data = tmp_path / 'a' / 'roads' / 'data'
    data.mkdir(parents=True, exist_ok=True)
    for name in ('road_ca.paa', 'road_end_ca.paa', 'road.rvmat'):
        (data / name).write_bytes(b'x')
    cfg = tmp_path / 'roadslib.cfg'
    cfg.write_text(text)
    lines, cb = collect()
    return DeWrp().wrp_validate_roads_lib(cfg, cb, root=tmp_path), lines


def test_roads_lib_ok(tmp_path):
    rc, lines = roads_check(tmp_path, ROADS_OK)
    assert rc == 1
    assert lines[0].startswith('     validating ') and lines[-1] == '     done\n' and len(lines) == 2


@pytest.mark.parametrize('old,new,message', [
    ('class RoadTypesLibrary', 'class Something', 'error: there is no class RoadTypesLibrary\n'),
    ('class road0002', 'class Road0003', 'error: should be class Road0002, is classRoad0003\n'),
    ('width = 6;', '', 'error: class Road0001 has missing width=\n'),
    ('width = 6;', 'width = "six";', 'error: class Road0001,width= is not numeric\n'),
    ('AIpathOffset = 1.5;', '', 'error: class Road0001 has missing AIpathOffset=\n'),
    ('AIpathOffset = 0;', 'AIpathOffset = "a";', 'error: class road0002,AIpathOffset= is not numeric\n'),
    ('map = "track";', '', 'error: class road0002 has missing map=\n'),
    ('mainStrTex = "plain_ca.paa";', '', 'missing mainStrTex=\n'),
    ('mainTerTex = "plain_end_ca.paa";', 'mainTerTex = 5;', 'mainTerTex cannot be a number\n'),
    ('"a\\roads\\data\\road_ca.paa"', '"\\a\\roads\\data\\road_ca.paa"',
     'mainStrTex= cannot contain \\leading\\slash\n'),
    ('"a\\roads\\data\\road_ca.paa"', '"a\\Roads\\data\\road_ca.paa"',
     'a\\Roads\\data\\road_ca.paa must be lower case\n'),
    ('"a\\roads\\data\\road_end_ca.paa"', '"a\\roads\\data\\gone_ca.paa"',
     '\\a\\roads\\data\\gone_ca.paa: file does not exist\n'),
    ('mainMat = "a\\roads\\data\\road.rvmat";\n        map = "track"', 'mainMat = "road.rvmat";\n        map = "track"',
     'mainMat= must point to an rvmat file\n'),
    ('mainMat = "a\\roads\\data\\road.rvmat";\n        map = "main', 'mainMat = "a\\roads\\data\\road_ca.paa";\n        map = "main',
     'mainMat= must point to an rvmat file\n'),
])
def test_roads_lib_errors(tmp_path, old, new, message):
    assert old in ROADS_OK
    rc, lines = roads_check(tmp_path, ROADS_OK.replace(old, new, 1))
    assert rc == 0
    assert lines[-1] == message


def test_roads_lib_structure_errors(tmp_path):
    rc, lines = roads_check(tmp_path, 'class RoadTypesLibrary { x = 1; };')
    assert rc == 0 and lines[-1] == 'error: RoadTypesLibrary has no road classes\n'
    rc, lines = roads_check(tmp_path, 'class RoadTypesLibrary { class Road0001 {')
    assert rc == 0 and lines[-1].startswith('roadslib.cfg: ')
    lines, cb = collect()
    assert DeWrp().wrp_validate_roads_lib(tmp_path / 'absent.cfg', cb) == 0
    assert lines[-1] == 'roadslib.cfg: invalid/faulty file\n'


# --------------------------------------------------------------------------------------
# real terrains (skipped when absent)
# --------------------------------------------------------------------------------------

REAL = [
    # path, version, layer, map, objects, templates, layer files, land classes, road parts
    (r'P:\ca\utes\utes.wrp', 24, 128, 512, 17474, 145, 122, 195, 649),
    (r'P:\samples\Test_Terrain\world\utes.wrp', 8, 128, 512, 14903, 130, 256, 0, 0),
    (r'P:\AddonBuilderTemp\world\novistrana.wrp', 28, 256, 256, 158825, 769, 1606, 0, 0),
]


@pytest.mark.parametrize('path,version,layer,size,objects,templates,files,land,roads', REAL)
def test_real_terrain(path, version, layer, size, objects, templates, files, land, roads):
    if not os.path.isfile(path):
        pytest.skip('sample terrain not on this machine')
    w = DeWrp()
    assert w.wrp_UnBinarised(path) == int(version == 8)
    lines, cb = collect()
    assert w.wrp_Open(path, 0, cb) == 0, lines[-3:]
    assert w.wrp_GetVersion() == version
    assert w.wrp_GetLayerDimensionsPtr() == (layer, layer) and w.wrp_GetMapDimensionsPtr() == (size, size)
    assert w.wrp_get_object_count() == objects
    assert w.wrp_get_object_index_count() == templates
    assert w.wrp_get_rvmat_count() == files
    assert w.wrp_get_land_class_count() == land and w.wrp_get_road_count() == roads
    assert len(w.wrp_get_elevations()) == size * size
    assert max(w.wrp_get_rvmat_indices()) < files
    names = w.wrp_filenames(13)
    assert names and all(n.lower().endswith('.p3d') for n in names)
    assert all(n.lower().endswith('.rvmat') for n in w.wrp_filenames(0x11))
    last = w.wrp_get_object(objects - 1)
    assert last.name.lower().endswith('.p3d') and 0 <= last.model_index < templates
    if version != 8:
        offsets = w.wrp_get_object_offsets()
        assert max(offsets) <= objects * 60 and all(o % 60 == 0 for o in offsets)
        assert w.wrp_get_mapinfo_count() > 0
        assert w.wrp_is_dayz() == int(version == 28)


def test_real_binarised_matches_its_source():
    """novistrana as edited (8WVR) and as binarised (OPRW 28) put the same layers
    on (nearly) the same cells: the two were saved at slightly different times."""
    src, binned = r'P:\novistrana_o\world\novistrana.wrp', r'P:\AddonBuilderTemp\world\novistrana.wrp'
    if not (os.path.isfile(src) and os.path.isfile(binned)):
        pytest.skip('sample terrains not on this machine')
    a, b = DeWrp(), DeWrp()
    assert a.wrp_Open(src) == 0 and b.wrp_Open(binned) == 0
    names_a = [f.name.lower() for f in a.wrp_get_rvmat()]
    names_b = [f.name.lower() for f in b.wrp_get_rvmat()]
    pairs = list(zip(a.wrp_get_rvmat_indices(), b.wrp_get_rvmat_indices()))
    same = sum(1 for x, y in pairs if names_a[x] == names_b[y])
    assert same > 0.85 * len(pairs)
    close = sum(1 for x, y in zip(a.wrp_get_elevations(), b.wrp_get_elevations()) if abs(x - y) < 0.01)
    assert close > 0.99 * len(pairs)


CAPRAIA_SOURCE = r'P:\ngs\isoladicapraia\isoladicapraia.wrp'
CAPRAIA_BINARISED = r'P:\temp\capraia_build\ngs\isoladicapraia\isoladicapraia.wrp'


def test_real_1wzd(tmp_path):
    """A Terrain Builder export for DayZ: every byte is accounted for and written back."""
    if not os.path.isfile(CAPRAIA_SOURCE):
        pytest.skip('sample terrain not on this machine')
    w = DeWrp()
    assert w.wrp_UnBinarised(CAPRAIA_SOURCE) == 1
    lines, cb = collect()
    assert w.wrp_Open(CAPRAIA_SOURCE, 0, cb) == 0, lines[-3:]
    assert w.wrp_GetVersion() == 101 and w.wrp_UnBinarised() == 1
    layer, size = w.wrp_GetLayerDimensionsPtr(), w.wrp_GetMapDimensionsPtr()
    assert len(w.wrp_get_elevations()) == size[0] * size[1]
    assert len(w.wrp_get_rvmat_indices()) == layer[0] * layer[1]
    files = w.wrp_get_rvmat_count()
    assert max(w.wrp_get_rvmat_indices()) < files
    assert all(n.lower().endswith('.rvmat') for n in w.wrp_filenames(0x11))
    names = w.wrp_filenames(13)
    assert names and len(names) == w.wrp_get_object_index_count()
    assert all(n.lower().endswith('.p3d') for n in names)
    assert len({n.lower() for n in names}) == len(names)
    objects = w.wrp_get_object()
    assert len(objects) == w.wrp_get_object_count() > 0
    assert len({o.id for o in objects}) == len(objects)
    assert {o.extra for o in objects} == {0x5FF500}
    world = size[0] * w.wrp_GetMapResolution()
    inside = sum(1 for o in objects if 0 <= o.matrix[9] <= world and 0 <= o.matrix[11] <= world)
    assert inside > 0.99 * len(objects)
    out = tmp_path / 'copy.wrp'
    assert w.wrp_Create(out) == 0
    with open(CAPRAIA_SOURCE, 'rb') as fh:
        assert out.read_bytes() == fh.read()


def test_real_dayz_binarised_matches_its_source():
    """binarize keeps every object of the 1WZD: same id, same model, same place."""
    if not (os.path.isfile(CAPRAIA_SOURCE) and os.path.isfile(CAPRAIA_BINARISED)):
        pytest.skip('sample terrains not on this machine')
    if os.path.getmtime(CAPRAIA_BINARISED) < os.path.getmtime(CAPRAIA_SOURCE):
        pytest.skip('the binarised world is older than its source')
    a, b = DeWrp(), DeWrp()
    assert a.wrp_Open(CAPRAIA_SOURCE) == 0 and b.wrp_Open(CAPRAIA_BINARISED) == 0
    assert b.wrp_GetVersion() == 32 and b.wrp_UnBinarised() == 0 and b.wrp_is_dayz() == 1
    assert a.wrp_GetMapDimensionsPtr() == b.wrp_GetMapDimensionsPtr()
    assert a.wrp_get_elevations() == b.wrp_get_elevations()
    assert a.wrp_get_rvmat_indices() == b.wrp_get_rvmat_indices()
    assert [f.name.lower() for f in a.wrp_get_rvmat()] == [f.name.lower() for f in b.wrp_get_rvmat()]
    assert a.wrp_get_object_count() == b.wrp_get_object_count()
    source = {o.id: o for o in a.wrp_get_object()}
    for o in b.wrp_get_object():
        s = source[o.id]
        assert s.name.lower() == o.name.lower()
        assert max(abs(x - y) for x, y in zip(s.matrix, o.matrix)) < 1e-3
    assert sorted(n.lower() for n in a.wrp_filenames(13)) == sorted(
        m.name.lower() for m in b.wrp_get_object_index())


@pytest.mark.parametrize('path', [CAPRAIA_BINARISED,
                                  r'P:\temp\capraia_addonbuilder\ngs\isoladicapraia\isoladicapraia.wrp',
                                  r'P:\DZ\worlds\chernarusplus\world\ChernarusPlus.wrp',
                                  r'P:\DZ\worlds\enoch\world\enoch.wrp'])
def test_real_dayz_oprw32(path):
    if not os.path.isfile(path):
        pytest.skip('sample terrain not on this machine')
    w = DeWrp()
    lines, cb = collect()
    w.err_callback = cb
    assert w.wrp_UnBinarised(path) == 0
    assert w.wrp_Open(path) == 0, lines        # nothing left over, nothing warned about
    assert lines == []
    assert w.wrp_GetVersion() == 32 and w.wrp_is_dayz() == 1
    layer, size = w.wrp_GetLayerDimensionsPtr(), w.wrp_GetMapDimensionsPtr()
    cells = size[0] * size[1]
    assert len(w.wrp_get_elevations()) == cells
    assert len(w.wrp_get_rvmat_indices()) == layer[0] * layer[1]
    assert max(w.wrp_get_rvmat_indices()) < w.wrp_get_rvmat_count()
    img = w.wrp_get_cell_image()
    assert (img.width, img.height, img.tile_shift, img.bits, img.tag) == (size[0], size[1], 6, 4, 0x867F)
    assert len(img.cells) == cells and max(img.cells) <= 15
    count = w.wrp_get_object_count()
    offsets = w.wrp_get_object_offsets()
    assert count > 0 and max(offsets) <= count * 64 and all(o % 64 == 0 for o in offsets)
    templates = w.wrp_get_object_index_count()
    res = w.wrp_GetLayerResolution()
    step = max(1, count // 5000)
    for i in range(0, count, step):
        o = w.wrp_get_object(i)
        assert 0 <= o.model_index < templates and o.flags == 2 and o.extra in (0, 1)
        # an object is filed under its layer cell
        x, z = int(o.matrix[9] // res), int(o.matrix[11] // res)
        if 0 <= x < layer[0] and 0 <= z < layer[1]:
            assert offsets[z * layer[0] + x] <= i * 64
    assert w.wrp_get_mapinfo_count() > 0 and w.wrp_get_road_count() > 0
    # land classes and road parts carry the 64 bit id: bit 63, cell z, cell x, 23 bits of the id
    parts = [(c.x, c.y, p) for c in w.wrp_get_roadxy() for p in c.parts]
    for x, y, part in parts[::max(1, len(parts) // 2000)]:
        assert part.object_id >> 63 == 1
        assert dayz_object_id_parts(part.object_id)[:2] == (x, y)
        # the cell it lies in (clamped: a few parts lie outside the map)
        px = min(max(part.matrix[9] / res, 0.0), layer[0] - 0.5)
        pz = min(max(part.matrix[11] / res, 0.0), layer[1] - 0.5)
        assert abs(px - x - 0.5) <= 0.51 and abs(pz - y - 0.5) <= 0.51
    names = w.wrp_filenames(13)
    assert len(names) == templates + len(parts) and all(n.lower().endswith('.p3d') for n in names)


def pbo_entry(pbo_path, suffix):
    """The bytes of the first stored (uncompressed) entry whose name ends with ``suffix``."""
    with open(pbo_path, 'rb') as fh:
        def asciiz():
            raw = bytearray()
            while True:
                c = fh.read(1)
                if c in (b'\0', b''):
                    return raw.decode('latin-1')
                raw += c
        entries = []
        first = True
        while True:
            name = asciiz()
            mime, _orig, _res, _stamp, size = struct.unpack('<5I', fh.read(20))
            if first and not name and mime == 0x56657273:
                while asciiz():
                    asciiz()
                first = False
                continue
            first = False
            if not name:
                break
            entries.append((name, mime, size))
        offset = fh.tell()
        for name, mime, size in entries:
            if name.lower().endswith(suffix) and mime == 0:
                fh.seek(offset)
                return fh.read(size)
            offset += size
    return None


def test_real_arma3_terrain_from_pbo():
    """OPRW 25, read straight out of the game's own pbo (as the pbo_entry overload)."""
    pbo = r'D:\Program Files (x86)\Steam\steamapps\common\Arma 3\Addons\map_vr.pbo'
    if not os.path.isfile(pbo):
        pytest.skip('Arma 3 not on this machine')
    blob = pbo_entry(pbo, '.wrp')
    assert blob is not None
    w = DeWrp()
    assert w.wrp_UnBinarised(blob) == 0
    assert w.wrp_Open(blob, 0, None, name='vr.wrp') == 0
    assert w.wrp_GetVersion() == 25 and 'AppID: 0x' in w.wrp_info_str()
    assert w.wrp_GetLayerDimensionsPtr() == (256, 256) and w.wrp_GetMapDimensionsPtr() == (2048, 2048)
    # the sound map of an Arma 3 terrain is kept per map cell
    assert len(w.wrp_get_cell_env_sounds()) == 2048 * 2048
    assert len(w.wrp_get_geography()) == 256 * 256
    assert w.wrp_get_rvmat_count() == 65 and max(w.wrp_get_rvmat_indices()) < 65
    assert all(n.lower().endswith('.rvmat') for n in w.wrp_filenames(0x11))


# --------------------------------------------------------------------------------------
# details of the reader
# --------------------------------------------------------------------------------------

def test_templates_need_the_same_character_sum():
    """Two spellings are one template only when their characters add up to the same."""
    names = ('a\\tree.p3d', 'A\\Tree.p3d', 'a\\Tree.p3d', 'A\\tree.p3d', 'a\\tree.p3d')
    objects = tuple((name, 10 + i) for i, name in enumerate(names))
    for src in (build_8wvr(objects=objects), build_8wvr(objects=objects, magic=b'1WZD'),
                build_4wvr(objects=objects)):
        w = DeWrp()
        assert w.wrp_Open(src) == 0
        assert [m.name for m in w.wrp_get_object_index()] == ['a\\tree.p3d', 'A\\Tree.p3d', 'a\\Tree.p3d']
        # an object goes by the name of its template
        assert [(o.model_index, o.name) for o in w.wrp_get_object()] == [
            (0, 'a\\tree.p3d'), (1, 'A\\Tree.p3d'), (2, 'a\\Tree.p3d'), (2, 'a\\Tree.p3d'), (0, 'a\\tree.p3d')]
        assert w.wrp_get_object_name(13) == 'a\\Tree.p3d'


def test_object_name_is_asked_by_id():
    w = DeWrp()
    assert w.wrp_get_object_name(10) == ''
    assert w.wrp_Open(build_oprw(24)) == 0
    assert [o.id for o in w.wrp_get_object()] == [10, 11, 12]
    assert w.wrp_get_object_name(11) == 't\\road.p3d' and w.wrp_get_object_name(12) == 't\\fuel.p3d'
    assert w.wrp_get_object_name(0) == '' and w.wrp_get_object_name(1) == ''


def test_first_layer_index_out_of_range_is_reported():
    bad = bytearray(build_8wvr())
    at = 24 + 64 * 4
    struct.pack_into('<3H', bad, at + 4, 7, 9, 8)
    lines, cb = collect()
    assert DeWrp().wrp_Open(bytes(bad), 0, cb) == WrpError.ILLEGAL_LAYER_INDEX
    assert 'Max index is 3, this index is 7\n' in lines
    # a 4WVR may use 0xFFFF
    ofp = bytearray(build_4wvr())
    struct.pack_into('<2H', ofp, 12 + 2 * 16, 0xFFFF, 600)
    del lines[:]
    assert DeWrp().wrp_Open(bytes(ofp), 0, cb) == WrpError.ILLEGAL_LAYER_INDEX
    assert 'Max index is 512, this index is 600\n' in lines
    struct.pack_into('<2H', ofp, 12 + 2 * 16, 0xFFFF, 1)
    assert DeWrp().wrp_Open(bytes(ofp), 0, cb) == 0


def test_negative_counts_run_into_the_end():
    good = build_oprw(24)
    files = struct.pack('<I', 3) + b'\0\0t\\l0.rvmat'
    models = struct.pack('<I', 3) + b't\\tree.p3d\0'
    land = struct.pack('<I', 2) + b'FuelStation\0'
    for count in (files, models, land):
        at = good.index(count)
        w = DeWrp()
        w.err_callback = lambda text: True
        assert w.wrp_Open(good[:at] + struct.pack('<i', -1) + good[at + 4:]) in (
            WrpError.PREMATURE_EOF, WrpError.GENERIC)
    # the parts of a road cell
    net = struct.pack('<I', 1) + struct.pack('<H', 2) + struct.pack('<6f', 1, 2, 3, 4, 5, 6)
    at = good.index(net)
    w = DeWrp()
    w.err_callback = lambda text: True
    assert w.wrp_Open(good[:at] + struct.pack('<i', -3) + good[at + 4:]) != 0


def test_land_class_position_must_be_floats():
    good = build_oprw(25)
    at = good.index(b'FuelStation\0t\\fuel.p3d\0') + 23
    for bits in (0x7FC00000, 0x7F800000, 0xFF800000, 0x00000001, 0x80FFFFFF):
        lines, cb = collect()
        bad = good[:at + 4] + struct.pack('<I', bits) + good[at + 8:]
        assert DeWrp().wrp_Open(bad, 0, cb) == WrpError.GENERIC
        assert lines[-3:] == ['posn is not a float\r\n',
                              '\ncannot detect if wrp land classes are dayz or arma\n',
                              '\n<memory> DeWrp:Generic Error\n']
    for bits in (0, 0x80000000, 0x01000000, 0x7F7FFFFF):
        assert DeWrp().wrp_Open(good[:at + 4] + struct.pack('<I', bits) + good[at + 8:]) == 0


def test_road_part_with_too_many_connections():
    good = build_oprw(24, road_cell=6)
    old = struct.pack('<I', 1) + struct.pack('<H', 2) + struct.pack('<6f', 1, 2, 3, 4, 5, 6) + b'\x01\x02'
    new = struct.pack('<I', 1) + struct.pack('<H', 5) + struct.pack('<15f', *range(15)) + bytes(5)
    at = good.index(old)
    size = good.rindex(struct.pack('<I', 999), 0, at) + 4
    bad = bytearray(good[:at] + new + good[at + len(old):])
    struct.pack_into('<I', bad, size, struct.unpack_from('<I', bad, size)[0] + len(new) - len(old))
    lines, cb = collect()
    # cell 6 of a 4 x 4 layer: outer index 1, inner index 2, named inner first
    assert DeWrp().wrp_Open(bytes(bad), 0, cb) == WrpError.GENERIC
    assert lines[-2:] == ['unusual number of connection Points (5) in road cell @ 2,1 for t\\road.p3d\n',
                          '\n<memory> DeWrp:Generic Error\n']
    w = DeWrp()
    assert w.wrp_Open(good) == 0
    assert [(c.x, c.y) for c in w.wrp_get_roadxy()] == [(1, 2)]


def test_packed_grid_error_codes():
    """A tree that goes deeper than the grid: 20 for the first grids, 19 for the offsets."""
    deep = b'\x01' + struct.pack('<H', 1) * 12
    good = build_oprw(24)
    w = DeWrp()
    w.err_callback = lambda text: True
    assert w.wrp_Open(good[:28] + deep + good[33:]) == WrpError.COMPRESSION
    at = good.index(struct.pack('<I', 3 * 60) + b'\0' + bytes(4)) - 5
    assert w.wrp_Open(good[:at] + deep + good[at + 5:]) == WrpError.BAD_PACKED_GRID


def test_lzo_error_is_a_message():
    data = bytearray(build_oprw(24, layer=32))
    stream = lzo1x_compress_stored(bytes([7]) * (64 * 64))
    at = bytes(data).index(stream)
    data[at] = 0x10                     # a match before any output
    lines, cb = collect()
    assert DeWrp().wrp_Open(bytes(data), 0, cb) == 11
    assert lines[-1] == '\n<memory>: lzo compression error\n'


def build_1wvr(objects=(('data3d\\strom.p3d', 90.0),), nets=(), end=True, tail=b''):
    out = bytearray(b'1WVR' + struct.pack('<II', 4, 4))
    out += struct.pack('<16h', *[20 * i for i in range(16)])
    out += struct.pack('<16H', *[i % 2 for i in range(16)])
    out += b'data\\a.pac'.ljust(32, b'\0') + b'data\\b.pac'.ljust(32, b'\0') + bytes(32 * 254)
    for i, (name, heading) in enumerate(objects):
        out += struct.pack('<4f', 1 + i, 2, 3, heading) + name.encode().ljust(48, b'\0')
    out += bytes(64)
    for name, kind, height, points, patch in nets:
        head = bytearray(name.encode().ljust(24, b'\0'))
        head += struct.pack('<6I', 13472000, 12571648, 71, 0, 6945712, kind)
        head += struct.pack('<fffI', 0.0, height, 0.0, 1083179008)
        for offset, value in patch:
            struct.pack_into('<I', head, offset, value)
        out += head
        for x, z, y, colour in points:
            out += struct.pack('<4f', x, z, 0.0, y) + bytes(8) + struct.pack('<II', 4625178, colour)
        out += bytes(32)
    if end:
        out += b'EndOfNets'.ljust(64, b'\0')
    return bytes(out + tail)


def test_1wvr_objects_and_road_nets():
    points = ((2.0, 2.0, 5.0, 7550816), (2.0, 3.0, 5.0, 9963384), (3.0, 3.0, 5.0, 7550816))
    src = build_1wvr(objects=(('data3d\\strom.p3d', 90.0), ('DATA3D\\Strom.p3d', 0.0)),
                     nets=(('data3d\\silnice.x', 1, 5.0, points, ()), ('cesta', 2, 1.0, (), ())))
    w = DeWrp()
    assert w.wrp_Open(src) == 0
    assert w.wrp_GetVersion() == 1 and w.wrp_IsOFP() and w.wrp_UnBinarised() == 1
    assert list(w.wrp_get_elevations())[:3] == [0.0, 1.0, 2.0] and w.wrp_get_rvmat_count() == 256
    assert [m.name for m in w.wrp_get_object_index()] == ['data3d\\strom.p3d', 'DATA3D\\Strom.p3d',
                                                         'data3d\\silnice.p3d']
    assert w.wrp_get_demo_road_net_count() == 2
    first, second = w.wrp_get_demo_road_net()
    assert (first.name, first.type, len(first.data), len(first.subnets)) == ('data3d\\silnice.x', 1, 64, 3)
    assert (first.subnets[1].x, first.subnets[1].z, len(first.subnets[1].data)) == (2.0, 3.0, 32)
    assert (second.name, second.type, second.subnets) == ('cesta', 2, [])
    objs = w.wrp_get_object()
    assert [(o.id, o.model_index) for o in objs] == [(0, 0), (1, 1), (2, 2), (3, 2), (4, 2)]
    # a plain object: turned by minus its heading, placed in 50 m units
    assert objs[0].position == (50.0, 100.0, 150.0)
    assert [round(v, 6) for v in objs[0].matrix[:9]] == [0, 0, 1, 0, 1, 0, -1, 0, 0]
    assert objs[1].matrix[:9] == (1.0, 0.0, 0.0, 0.0, 1.0, 0.0, 0.0, 0.0, 1.0)
    # the points of a net: on the ground, turned along the line from the point before
    assert [o.position for o in objs[2:]] == [(100.0, 0.0, 100.0), (100.0, 0.0, 150.0), (150.0, 0.0, 150.0)]
    half = 0.5 ** 0.5
    assert [round(v, 6) for v in objs[2].matrix[:9]] == [round(v, 6) for v in
                                                         (half, 0, -half, 0, 1, 0, half, 0, half)]
    assert objs[3].matrix[:9] == (1.0, 0.0, 0.0, 0.0, 1.0, 0.0, 0.0, 0.0, 1.0)      # atan(0 / 1)
    assert [round(v, 6) for v in objs[4].matrix[:9]] == [0, 0, -1, 0, 1, 0, 1, 0, 0]   # atan(1 / 0)
    assert w.wrp_filenames(13) == ['data3d\\strom.p3d', 'DATA3D\\Strom.p3d', 'data3d\\silnice.p3d']
    # no nets at all, a file that ends without the closing name, bytes after it
    assert w.wrp_Open(build_1wvr()) == 0 and w.wrp_get_demo_road_net() == [] and w.wrp_get_object_count() == 1
    assert w.wrp_Open(build_1wvr(end=False)) == 0
    assert w.wrp_Open(build_1wvr(objects=())) == 0 and w.wrp_get_object_count() == 0
    w.err_callback = lambda text: True
    assert w.wrp_Open(build_1wvr(tail=b'\0')) == WrpError.RESIDUAL_BYTES
    assert w.wrp_Open(src[:-70]) == WrpError.PREMATURE_EOF


@pytest.mark.parametrize('patch, points, text', [
    (((24, 1),), (), 'Unknown wvr1 roadnet value'),
    (((32, 72),), (), '\r\nUnknown wvr1 roadnet value\r\n'),
    (((44, 3),), (), 'Unknown wvr1 roadnet type'),
    (((60, 0),), (), 'Unknown wvr1 roadnet int'),
    ((), ((1.0, 1.0, 5.0, 1),), 'unknown wvr1 color value'),
    ((), ((1.0, 1.0, 6.0, 7550816),), 'wvr1 tripletY not same'),
])
def test_1wvr_road_nets_are_checked(patch, points, text):
    lines, cb = collect()
    src = build_1wvr(nets=(('silnice', 0, 5.0, points, patch),))
    assert DeWrp().wrp_Open(src, 0, cb) == 11
    assert lines[-1] == '\n<memory>: %s\n' % text


def build_vbs(version=33, block=b'vbs block'):
    """A vbs2 OPRW made from an Arma 2 one: a table after the header, a block for two tables."""
    plain = build_oprw(24)
    table = bytearray(128)
    struct.pack_into('<I', table, 124, len(block))
    tables = bytes(16) + bytes(64) + struct.pack('<I', 999)        # persistence, hints, max id
    at = plain.index(tables)
    map_type = struct.pack('<II', 25, 9) + bytes(24)               # 32 bytes in a vbs2 file
    body = bytearray(plain[28:at])
    struct.pack_into('<I', body, len(body) - 4, struct.unpack_from('<I', body, len(body) - 4)[0] + 32)
    return (b'OPRW' + struct.pack('<I', version) + plain[8:28] + bytes(table) + bytes(136)
            + struct.pack('<ffB', 1.0, 2.0, 0) + bytes(body) + block + plain[at + 80:] + map_type)


@pytest.mark.parametrize('version', [32, 33])
def test_vbs2_oprw(tmp_path, version):
    src = build_vbs(version)
    w = DeWrp()
    assert w.wrp_Open(src) == 0
    assert w.wrp_GetVersion() == version and w.wrp_is_dayz() == 0 and w.wrp_get_cell_image() is None
    assert w.wrp_get_persistent_table() is None and w.wrp_get_subdivision_hints() is None
    assert len(w.wrp_get_cluttermask()) == 64 and set(w.wrp_get_texture_mapping()) == {7}
    assert w.wrp_get_object_count() == 3 and w.wrp_get_object(2).flags == 2
    assert w.wrp_get_road_count() == 1 and w.wrp_get_roadxy()[0].parts[0].types == b'\x01\x02'
    assert w.wrp_get_land_class_count() == 2 and w.wrp_get_land_class(1).object_id == 101
    # the forest squares are 32 bytes here, 28 anywhere else
    assert [(m.type, m.struct_type, len(m.data)) for m in w.wrp_get_mapinfo()] == [(0, 2, 16), (3, 6, 44),
                                                                                  (25, 7, 32)]
    assert w.wrp_get_mapinfo_structype(25) == 7 and w.wrp_get_mapinfo_structype(35) == 9
    out = tmp_path / 'vbs.wrp'
    assert w.wrp_Create(str(out)) == 0 and out.read_bytes() == src
    assert w.wrp_Open(src[:300]) == WrpError.PREMATURE_EOF
    assert w.wrp_Open(src + b'\0') in (WrpError.PREMATURE_EOF, WrpError.RESIDUAL_BYTES)


def test_oprw_first_layer_file_is_written_blank(tmp_path):
    w = DeWrp()
    assert w.wrp_Open(build_oprw(24)) == 0
    for number, entry in enumerate(w.wrp_get_rvmat()):
        entry.name = 't\\new%d.rvmat' % number
    out = tmp_path / 'named.wrp'
    assert w.wrp_Create(str(out)) == 0
    again = DeWrp()
    assert again.wrp_Open(str(out)) == 0
    assert [f.name for f in again.wrp_get_rvmat()] == ['', 't\\new1.rvmat', 't\\new2.rvmat']
