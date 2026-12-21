"""Tests for the convertwrp command (bisbox.tools.convertwrp).

Every terrain and project is synthetic (the builders of test_wrp and test_pew).
"""

import os
import struct
import types

import pytest

from bisbox import config as bbconfig
from bisbox.depbo.bisdll import BisDLL
from bisbox.depbo.pew import DePew
from bisbox.depbo.strings import BisError
from bisbox.depbo.wrp import DeWrp
from bisbox.tools import convertwrp
from bisbox.tools._ofp_models import OFP_TO_CA

from test_pew import FakeP3d, chain
from test_wrp import build_4wvr, build_8wvr, build_oprw, expected_from_pew, pew_project

BANNER = 'ConvertWrp Version 1.90, Dll %s "%%s"\n' % BisDLL().dll_GetVersionStr()
PAUSE = '\nPress the ANY key\n'
USAGE = (
    'ConvertWrp [-options] nameofWrp[.wrp]  [totype]  [ConfigFile]\n'
    'Options(case insensitive)\n'
    '-u. create ofp rvmats UNsafely\n'
    '-s. create ofp rvmats Safely(default)\n'
    "-c. replace ofp p3d's to ca equivalents\n"
    "-O. replace ofp p3d's to ca equivalents (scan p drive)\n"
    'ToTypes:\n'
    '  2:OPRW_CWC\n'
    '  3:OPRW_RES\n'
    '  4:4WVR\n'
    '  8:8WVR (default)\n'
    ' 17:OPRW_ELITE\n'
    ' 18:OPRW_ARMA18\n'
    ' 20:OPRW_ARMA20\n'
    ' 28:PEW POSEW28(OfpRes)\n'
    ' 58:PEW POSEW58(Arma/Elite)\n'
    ' 59:PEW POSEW59(Arma)\n'
    ' 60:PEW POSEW60(Arma1/Arma2)\n'
    'bisbox options:\n' + bbconfig.OPTIONS_USAGE)

READ_PEW = (
    '\nReading t.pew....\n==========\n'
    'Pewtype 60\nGridSize 10.00\nSegmentSize 480.00\nRvmatPath=Tut\\Data\n'
    'Ofp texture Templates(if any)...ok\nObject templates...\n2 template offsets\n\n'
    '===================ok\nRoadNet Templates...ok\nReading Elevations...ok\n'
    "Reading Objects (p3d's)...ok\nReading Layers (rvmats)...ok\nReading NamedZones...ok\n"
    'Reading Roadnet blocks...ok\nReading AltNamedZones...ok\nReading Keypoints...ok\n'
    'Reading Backgrounds...ok\nReading Selections...ok\n'
    'Terrain Elevation Size 8 x 4\nnLayers 1\nTexture layer 0   Size 4 x 2\n')
WRITE_WRP = 'Elevations...\nlayer indices...\nlayer files...\nObjects...\n'
MAKE_WRP = 'Making t_8WVR.wrp ...\n...Header\n...Elevations\n...layers\n...Objects\n...Writing wrp\n' + WRITE_WRP
READ_8WVR = ('reading source\nunbinarised 8WVR (arma)\nLayers: %s meter cells\nElevations: %s meter cells\n'
             'WorldSize: %skm\n--------------------\n' + WRITE_WRP)
READ_SMALL = READ_8WVR % ('4x4 in 40.0', '8x8 in 20.00', '0.16')
READ_4WVR = ('reading source\nunbinarised 4WVR (ofp)\nLayers: 4x4 in 50.0 meter cells\n'
             'Elevations: 4x4 in 50.00 meter cells\nWorldSize: 0.2km\n--------------------\n' + WRITE_WRP)
WRITE_PEW = (
    'Ofp texture Templates(if any)...ok\nObject templates...\n%d template offsets\n\n'
    '===================ok\nRoadNet Templates...ok\nReading Elevations...ok\n'
    "Reading Objects (p3d's)...ok\nReading Layers (rvmats)...ok\nReading NamedZones...ok\n"
    'Reading Roadnet blocks...ok\nReading AltNamedZones...ok\nReading Keypoints...ok\n'
    'Reading Backgrounds...ok\nReading Selections...ok\n')

PEW_CFG = '''class Objects
{
 colors[]=
 {
  {{0x7F7F7F,2},{"b\\"}},
  {{0xFF00,3},{"nothing\\here","a\\tree"}}
 };
};
'''


class AnyP3d(FakeP3d):
    """Every model exists and measures 2 x 3 (nothing is looked for on the disk)."""

    def p3d_Open(self, path, options=0, callback=None):
        Dll.opened.append(path)
        self.current = ((2.0, 3.0), (0.0, 0.0, 0.0))
        return 0 if Dll.models else 3


class Dll(BisDLL):
    models = True
    opened = []

    def dll_GetDeP3d(self):
        return AnyP3d({})


@pytest.fixture
def work(tmp_path, monkeypatch):
    """A scratch folder to convert in; the drive of the models is taken to be there."""
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(convertwrp, 'BisDLL', Dll)
    monkeypatch.setattr(Dll, 'models', True)
    monkeypatch.setattr(Dll, 'opened', [])
    drive = []
    monkeypatch.setattr(convertwrp, '_push_drive', lambda scratch: drive.append('push') or True)
    monkeypatch.setattr(convertwrp, '_pop_drive', lambda scratch: drive.append('pop') or True)
    return types.SimpleNamespace(path=tmp_path, drive_calls=drive)


def put(name, data):
    with open(name, 'wb') as handle:
        handle.write(data)


def run(capsys, *args):
    code = convertwrp.main(list(args))
    captured = capsys.readouterr()
    return code, captured.out, captured.err


def opened_wrp(name):
    wrp = DeWrp()
    assert wrp.wrp_Open(name) == 0
    return wrp


def opened_pew(name):
    pew = DePew()
    assert pew.pew_Open(name) == 0
    return pew


# --------------------------------------------------------------------------------------
# the command line
# --------------------------------------------------------------------------------------

def test_usage(work, capsys):
    assert run(capsys) == (1, '', BANNER % 'no_file' + USAGE + PAUSE)
    assert run(capsys, '-P') == (1, '', BANNER % 'no_file' + USAGE)
    assert run(capsys, '-pUsCo') == (1, '', BANNER % 'no_file' + USAGE)
    # an unknown letter; the pause is already off when it follows a P
    assert run(capsys, '-x', 'w.wrp') == (1, '', BANNER % 'w.wrp' + USAGE + PAUSE)
    assert run(capsys, '-Px', 'w.wrp') == (1, '', BANNER % 'w.wrp' + USAGE)
    assert run(capsys, '-#', 'w.wrp') == (1, '', BANNER % 'w.wrp' + USAGE + PAUSE)
    # options are one argument, the first
    assert run(capsys, '-P', 'a', 'b', 'c', 'd') == (1, '', BANNER % 'a' + USAGE)
    assert run(capsys, 'w.wrp', '-P') == (1, '', BANNER % 'w.wrp' + USAGE + PAUSE)
    assert not os.listdir('.')


def test_banner_shows_the_file_name_only(work, capsys):
    os.mkdir('sub')
    code, out, err = run(capsys, '-P', os.path.join('sub', 'w.txt'))
    assert (code, out, err) == (1, '', BANNER % 'w.txt' + 'wrp extension expected\n')
    code, out, err = run(capsys, '-P', 'sub', '99')
    assert (code, out, err) == (1, '', BANNER % 'sub' + USAGE)


def test_target_types(work, capsys):
    put('t.pew', pew_project())
    put('w.wrp', build_8wvr())
    # a pew becomes an 8WVR and nothing else
    for target in ('4', '60', '0', 'x'):
        assert run(capsys, '-P', 't.pew', target) == (1, '', BANNER % 't.pew' + USAGE)
    # types that do not exist; the usage comes before the wrp is looked at
    for target in ('0', '5', '9', '27', '61', '-8', 'x', ''):
        assert run(capsys, '-P', 'nothere.wrp', target) == (1, '', BANNER % 'nothere.wrp' + USAGE)
    assert sorted(os.listdir('.')) == ['t.pew', 'w.wrp']
    # the number is read the C way
    code, out, err = run(capsys, '-P', 'w.wrp', ' +8th')
    assert code == 0 and out.endswith('\noutput is to w_8WVR\n')


def test_atoi():
    assert [convertwrp._atoi(text) for text in ('8', ' 60', '+17', '-3', '24x', 'x', '', '\t20 ')] == [
        8, 60, 17, -3, 24, 0, 0, 20]


@pytest.mark.parametrize('target,suffix', [
    (1, '_1WVR'), (2, '_OPRW_CWC'), (3, '_OPRW_RES'), (17, 'OPRW_ELITE'), (18, 'OPRW_ARMA18'),
    (20, 'OPRW_ARMA20'), (24, 'OPRW_ARMA24'), (25, 'OPRW_ARMA25'), (28, 'OPRW_DAYZ28')])
def test_targets_the_writer_cannot_make(work, capsys, target, suffix):
    put('w.wrp', build_8wvr())
    code, out, err = run(capsys, '-P', 'w', str(target))
    assert code == 21 and err == BANNER % 'w'
    assert out == READ_SMALL + '\nw%s DeWrp:Wrp: cannot convert wrp\n' % suffix
    assert os.listdir('.') == ['w.wrp']


def test_source_problems(work, capsys):
    assert run(capsys, '-P', 'w.txt') == (1, '', BANNER % 'w.txt' + 'wrp extension expected\n')
    assert run(capsys, '-P', 'w.txt', '99') == (1, '', BANNER % 'w.txt' + 'wrp extension expected\n')
    code, out, err = run(capsys, '-P', 'nothere.pew')
    assert code == 3 and err == BANNER % 'nothere.pew' + "\ncannot open 'nothere.pew'\n"
    assert out == '\nReading nothere.pew....\n==========\n\nnothere.pew DePew:invalid/faulty file\n'
    code, out, err = run(capsys, '-P', 'nothere')
    assert code == 3 and err == BANNER % 'nothere'
    assert out == "\ncannot open 'nothere'\n\nnothere DeWrp:invalid/faulty file\n"
    put('junk.wrp', b'junk' * 10)
    code, out, err = run(capsys, '-P', 'junk.WRP')
    assert code == 14 and out == 'reading source\n\njunk.WRP DeWrp:Invalid mime type\n'
    assert os.listdir('.') == ['junk.wrp']


def test_thrown_errors_end_the_run(work, capsys, monkeypatch):
    def thrown(args, state):
        raise BisError('something broke')
    monkeypatch.setattr(convertwrp, '_run', thrown)
    assert run(capsys, 'x') == (1, '', 'something broke' + PAUSE)

    def number(args, state):
        state.pause = False
        raise BisError(7)
    monkeypatch.setattr(convertwrp, '_run', number)
    assert run(capsys, 'x') == (1, '', 'exe returned code 7\n')

    def cancelled(args, state):
        state.pause = False
        raise KeyboardInterrupt
    monkeypatch.setattr(convertwrp, '_run', cancelled)
    assert run(capsys, 'x') == (1, '', 'user cancelled')
    assert run(capsys, '--config=' + os.path.join('no', 'such.toml'))[0] == 1


# --------------------------------------------------------------------------------------
# pew to wrp
# --------------------------------------------------------------------------------------

@pytest.mark.parametrize('args', [('-P', 't.pew'), ('-p', 't.PEW', '8'), ('-pucso', 't.pew', '8', 'ignored')])
def test_pew_to_wrp(work, capsys, args):
    put('t.pew', pew_project())
    code, out, err = run(capsys, *args)
    assert code == 0 and err == BANNER % args[1]
    assert out == READ_PEW.replace('t.pew', args[1]) + MAKE_WRP + (
        '\n*********verifying wrp===========\n' + READ_8WVR % ('4x2 in 20.0', '8x4 in 10.00', '0.04'))
    with open('t_8WVR.wrp', 'rb') as handle:
        assert handle.read() == expected_from_pew()
    assert sorted(os.listdir('.')) == ['t.pew', 't_8WVR.wrp']
    assert work.drive_calls == []


def test_pew_to_wrp_failures(work, capsys):
    put('t.pew', pew_project(layers=[]))
    code, out, err = run(capsys, '-P', 't.pew')
    assert code == 1 and err == BANNER % 't.pew' + 'no pew layers exist\n'
    assert out.endswith('nLayers 0\nMaking t_8WVR.wrp ...\n') and os.listdir('.') == ['t.pew']
    # a wrp that cannot be written
    put('t.pew', pew_project())
    os.mkdir('t_8WVR.wrp')
    code, out, err = run(capsys, '-P', 't.pew')
    assert code == 3 and out.endswith('...Writing wrp\n' + WRITE_WRP + '\nt_8WVR DeWrp:invalid/faulty file\n')


# --------------------------------------------------------------------------------------
# wrp to wrp
# --------------------------------------------------------------------------------------

def test_wrp_to_8wvr(work, capsys):
    source = build_8wvr()
    put('w.wrp', source)
    code, out, err = run(capsys, '-P', 'w.wrp')
    assert code == 0 and err == BANNER % 'w.wrp'
    assert out == (READ_SMALL + WRITE_WRP + '=====Conversion check=====\n' + READ_SMALL +
                   '\noutput is to w_8WVR\n')
    with open('w_8WVR.wrp', 'rb') as handle:
        assert handle.read() == source
    # the extension can be left out; a folder is kept
    os.mkdir('sub')
    put(os.path.join('sub', 'v.wrp'), source)
    name = os.path.join('sub', 'v')
    code, out, err = run(capsys, '-P', name, '8')
    assert code == 0 and err == BANNER % 'v' and out.endswith('\noutput is to %s_8WVR\n' % name)
    assert sorted(os.listdir('sub')) == ['v.wrp', 'v_8WVR.wrp']
    assert work.drive_calls == []


def test_ofp_wrp_both_ways(work, capsys):
    put('o.wrp', build_4wvr())
    code, out, err = run(capsys, '-P', 'o.wrp', '8')
    assert code == 0 and out == (READ_4WVR + WRITE_WRP + '=====Conversion check=====\n' +
                                 READ_8WVR % ('4x4 in 50.0', '4x4 in 50.00', '0.2') + '\noutput is to o_8WVR\n')
    eight = opened_wrp('o_8WVR.wrp')
    assert eight.wrp_GetVersion() == 8 and eight.wrp_get_object(0).name == 'data3d\\x.p3d'
    assert list(eight.wrp_get_elevations()) == [float(i) for i in range(16)]
    # the first texture is in the slot an 8WVR keeps blank
    assert [f.name for f in eight.wrp_get_rvmat()][:3] == ['', 'data\\b.pac', '']
    code, out, err = run(capsys, '-P', 'o.wrp', '4')
    assert code == 0 and out.endswith('\noutput is to o_4WVR\n')
    with open('o_4WVR.wrp', 'rb') as handle:
        assert handle.read() == build_4wvr()
    # an 8WVR whose layers are coarser than its heights has no 4WVR
    put('w.wrp', build_8wvr())
    code, out, err = run(capsys, '-P', 'w.wrp', '4')
    assert code == 21 and out == READ_SMALL + WRITE_WRP + '\nw_4WVR DeWrp:Wrp: cannot convert wrp\n'


def test_binarised_wrp(work, capsys):
    put('b.wrp', build_oprw())
    code, out, err = run(capsys, '-P', 'b.wrp', '24')
    assert code == 0 and out.endswith('\noutput is to bOPRW_ARMA24\n')
    assert out.count('=====Conversion check=====\n') == 1
    again = opened_wrp('bOPRW_ARMA24.wrp')
    assert again.wrp_GetVersion() == 24 and again.wrp_get_object_count() == 3
    code, out, err = run(capsys, '-P', 'b.wrp')
    assert code == 0 and out.endswith('\noutput is to b_8WVR\n')
    eight, source = opened_wrp('b_8WVR.wrp'), opened_wrp('b.wrp')
    assert eight.wrp_GetVersion() == 8 and eight.wrp_get_elevations() == source.wrp_get_elevations()
    assert [(o.id, o.name, o.matrix) for o in eight.wrp_get_object()] == [
        (o.id, o.name, o.matrix) for o in source.wrp_get_object()]
    code, out, err = run(capsys, '-P', 'b.wrp', '25')
    assert code == 21 and out.endswith('\nbOPRW_ARMA25 DeWrp:Wrp: cannot convert wrp\n')


# --------------------------------------------------------------------------------------
# wrp to pew
# --------------------------------------------------------------------------------------

def make_pew_text(objects, files, cells=16, templates=2, ofp=''):
    return ('Building pew.......\nCopying Elevations\n' + ofp +
            'Copying %d Materials(rvmat)\nConverting %d rvmat Indices\n' % (cells, files) +
            'Converting %d Models (p3d)\n' % objects +
            "...Generating new objectID's\n...adding Objects\n" + WRITE_PEW % templates +
            '=====Conversion check=====\n')


def read_pew_text(pewtype, grid, folder, templates, tail):
    return ('Pewtype %d\nGridSize %s\nSegmentSize 480.00\nRvmatPath=%s\n' % (pewtype, grid, folder) +
            WRITE_PEW % templates + tail)


SMALL_TAIL = 'Terrain Elevation Size 8 x 8\nnLayers 1\nTexture layer 0   Size 4 x 4\n'


@pytest.mark.parametrize('pewtype', [58, 59, 60])
def test_wrp_to_pew(work, capsys, pewtype):
    put('w.wrp', build_8wvr())
    code, out, err = run(capsys, '-P', 'w.wrp', str(pewtype))
    assert code == 0 and err == BANNER % 'w.wrp'
    # the two counts are the wrong way round
    assert out == (READ_SMALL + make_pew_text(3, 3) + read_pew_text(pewtype, '20.00', 'a', 2, SMALL_TAIL))
    assert sorted(os.listdir('.')) == ['w.pew', 'w.wrp']
    assert work.drive_calls == ['push', 'pop']
    assert Dll.opened == ['\\a\\tree.p3d', '\\b\\house.p3d']
    pew, wrp = opened_pew('w.pew'), opened_wrp('w.wrp')
    assert pew.pew_get_signature() == 'POSEW%d' % pewtype and pew.pew_get_gridsize() == 20.0
    assert pew.pew_get_data_path() == 'a'
    assert list(pew.pew_get_elevations().data) == list(wrp.wrp_get_elevations())
    layer = pew.pew_get_layer()
    assert layer.shift == 1 and [m.name for m in layer.materials] == ['--sea--', 'l0.rvmat', 'l1.rvmat']
    assert list(layer.indexes) == [(row + 4 * column) % 3 for row in range(4) for column in range(4)]
    templates = list(chain(pew.pew_get_template()))
    assert [(t.id, t.filename, t.object_type, t.object_colour) for t in templates] == [
        (0, 'a\\tree.p3d', 1, 0xFFFFFFFF), (1, 'b\\house.p3d', 1, 0xFFFFFFFF)]
    assert templates[0].geometry_bounds == templates[1].resolution_bounds
    objects = pew.pew_get_objects()
    assert len(objects) == 8 and objects.pewobject_get_nValid() == 3
    assert [(o.id, o.template_id) for o in chain(objects.pewobject_GetFirstValid()) if o.valid] == [
        (5, 0), (6, 0), (7, 1)]
    assert tuple(pew.pew_get_object(7).matrix.mtx4_GetPosition()) == (20.0, 1.0, 40.0)


def test_pew_and_back(work, capsys):
    """What a round trip keeps: heights, layer grid, objects; and what it loses."""
    put('w.wrp', build_8wvr())
    assert run(capsys, '-P', 'w.wrp', '60')[0] == 0
    assert run(capsys, '-P', 'w.pew')[0] == 0
    source, back = opened_wrp('w.wrp'), opened_wrp('w_8WVR.wrp')
    assert back.wrp_GetLayerDimensionsPtr() == (4, 4) and back.wrp_GetMapDimensionsPtr() == (8, 8)
    assert back.wrp_GetLayerResolution() == 40.0
    assert back.wrp_get_elevations() == source.wrp_get_elevations()
    assert back.wrp_get_rvmat_indices() == source.wrp_get_rvmat_indices()
    assert [(o.id, o.name.lower(), o.matrix) for o in back.wrp_get_object()] == [
        (o.id, o.name.lower(), o.matrix) for o in source.wrp_get_object()]
    # one material is lost to the blank first entry
    assert [f.name for f in source.wrp_get_rvmat()] == ['', 'a\\l0.rvmat', 'a\\l1.rvmat']
    assert [f.name for f in back.wrp_get_rvmat()] == ['', 'a\\l1.rvmat']


def test_pew_config(work, capsys):
    put('w.wrp', build_8wvr())

    def colours(*args):
        code, out, err = run(capsys, '-P', 'w.wrp', '60', *args)
        assert code == 0, out + err
        return [(t.object_type, t.object_colour) for t in chain(opened_pew('w.pew').pew_get_template())]

    plain = [(1, 0xFFFFFFFF), (1, 0xFFFFFFFF)]
    configured = [(5, 0xFF00), (2, 0x7F7F7F)]
    assert colours() == plain
    # pew.cfg of the wrp's folder, unless there is a config named as the wrp
    put('pew.cfg', PEW_CFG.encode())
    assert colours() == configured
    put('w.cfg', PEW_CFG.replace('0x7F7F7F,2', '0xFF,2').encode())
    assert colours() == [(5, 0xFF00), (2, 0xFF)]
    # one named on the command line goes first
    os.mkdir('cfg')
    put(os.path.join('cfg', 'mine.txt'), PEW_CFG.replace('0xFF00,3', '0x7F00,1').encode())
    assert colours(os.path.join('cfg', 'mine.txt')) == [(1, 0x7F00), (2, 0x7F7F7F)]
    # it has to exist as given, and only then gets .cfg when it has no extension
    code, out, err = run(capsys, '-P', 'w.wrp', '60', 'pew')
    assert code == 1 and err == BANNER % 'w.wrp' + 'config file does not exist\n' + USAGE
    assert out == READ_SMALL
    put('noext', b'whatever')
    put('noext.cfg', PEW_CFG.replace('0x7F7F7F,2', '0x10,2').encode())
    assert colours('noext') == [(5, 0xFF00), (2, 0x10)]


def test_pew_config_of_another_folder(work, capsys):
    os.mkdir('sub')
    put(os.path.join('sub', 'w.wrp'), build_8wvr())
    put('pew.cfg', b'this one is not looked at')
    put(os.path.join('sub', 'pew.cfg'), PEW_CFG.encode())
    assert run(capsys, '-P', os.path.join('sub', 'w'), '60')[0] == 0
    pew = opened_pew(os.path.join('sub', 'w.pew'))
    assert [t.object_type for t in chain(pew.pew_get_template())] == [5, 2]
    # a config that cannot be used: no pew
    put(os.path.join('sub', 'w.cfg'), b'class Objects {};')
    os.remove(os.path.join('sub', 'w.pew'))
    code, out, err = run(capsys, '-P', os.path.join('sub', 'w'), '60')
    assert code == 20 and '=====Conversion check' not in out
    assert out.endswith('Building pew.......\nConfig File: has no class objects.colors[]=')
    assert not os.path.exists(os.path.join('sub', 'w.pew'))


def test_wrp_to_pew_failures(work, capsys, monkeypatch):
    put('w.wrp', build_8wvr())
    # models that cannot be measured do not stop the pew from being written
    monkeypatch.setattr(Dll, 'models', False)
    code, out, err = run(capsys, '-P', 'w.wrp', '60')
    assert Dll.opened == ['\\a\\tree.p3d'] and work.drive_calls == ['push', 'pop']
    assert os.path.exists('w.pew') and '=====Conversion check=====\n' in out
    pew = opened_pew('w.pew')
    assert code == 0 and len(pew.pew_get_objects()) == 8 and pew.pew_get_objects().pewobject_get_nValid() == 0
    assert [t.filename for t in chain(pew.pew_get_template())] == ['a\\tree.p3d']
    monkeypatch.setattr(Dll, 'models', True)
    # no drive for the models
    os.remove('w.pew')
    monkeypatch.setattr(convertwrp, '_push_drive', lambda scratch: False)
    code, out, err = run(capsys, '-P', 'w.wrp', '60')
    assert code == 1 and err == BANNER % 'w.wrp' + "Drive 'P:\\' does not exist\n"
    assert out.endswith('Converting 3 Models (p3d)\n') and not os.path.exists('w.pew')
    # the way back from the drive fails
    monkeypatch.setattr(convertwrp, '_push_drive', lambda scratch: True)
    monkeypatch.setattr(convertwrp, '_pop_drive', lambda scratch: False)
    code, out, err = run(capsys, '-P', 'w.wrp', '60')
    assert code == 1 and not os.path.exists('w.pew') and '=====Conversion check' not in out


def test_layer_size_mismatch(work, capsys):
    # heights three times as fine as the layers: no pew layer has that size
    put('w.wrp', build_8wvr(layer=3, ratio=3))
    code, out, err = run(capsys, '-P', 'w.wrp', '60')
    assert code == 1 and err == BANNER % 'w.wrp' + 'LayerSize mismatch\n'
    assert out.endswith('Building pew.......\ntexture & terrain size=3 (not x 1,2 or 4)\nCopying Elevations\n'
                        'Copying 9 Materials(rvmat)\nConverting 3 rvmat Indices\n')
    assert os.listdir('.') == ['w.wrp'] and work.drive_calls == []


# --------------------------------------------------------------------------------------
# OFP terrains
# --------------------------------------------------------------------------------------

RVMAT = (
    b'\xef\xbb\xbf'
    b'ambient[]={0.89999998,0.89999998,0.89999998,1};\r\n'
    b'diffuse[]={0.89999998,0.89999998,0.89999998,1};\r\n'
    b'forcedDiffuse[]={0.02,0.02,0.02,1};\r\n'
    b'emmisive[]={0,0,0,0};\r\n'
    b'specular[]={0,0,0,0};\r\n'
    b'specularPower=0;\r\n'
    b'class Stage0\r\n{\r\n\ttexture="%s";\r\n\ttexGen=3;\r\n};\r\n'
    b'class TexGen3\r\n{\r\n\tuvSource="worldPos";\r\n'
    b'\tclass uvTransform\r\n\t{\r\n\t\taside[]={0.001953125,0,0};\r\n\t\tup[]={0,0,0.001953125};\r\n'
    b'\t\tdir[]={0,-0.001953125,0};\r\n\t\tpos[]={-3.015625,6.359375,0};\r\n\t};\r\n};\r\n')
OFP_OBJECTS = (('data3d\\kostel.p3d', 1), ('DATA3D\\Kostel.P3D', 2), ('o\\hous\\domek01.p3d', 3),
               ('x\\data3d\\kostel.p3d', 4), ('data3d\\not_in_the_list.p3d', 5))


def test_ofp_textures_get_materials(work, capsys):
    put('o.wrp', build_4wvr(textures=('data\\a.pac', 'Data\\Sub\\B.PAA', 'notes.txt')))
    code, out, err = run(capsys, '-P', 'o.wrp', '60')
    assert code == 0 and err == BANNER % 'o.wrp'
    assert out.startswith(READ_4WVR + make_pew_text(1, 512, templates=1, ofp='Converting to rvmat\n'))
    # next to the wrp, in a folder named as it; the texture keeps its name
    with open(os.path.join('o', 'data', 'a.rvmat'), 'rb') as handle:
        assert handle.read() == RVMAT % b'data\\a.pac'
    with open(os.path.join('o', 'Data', 'Sub', 'B.rvmat'), 'rb') as handle:
        assert handle.read() == RVMAT % b'Data\\Sub\\B.PAA'
    files = sorted(os.path.join(root, name) for root, _dirs, names in os.walk('o') for name in names)
    assert len(files) == 2
    # the pew goes on naming the textures
    layer = opened_pew('o.pew').pew_get_layer()
    assert [m.name for m in layer.materials][:3] == ['--sea--', 'B.PAA', 'notes.txt']
    assert len(layer.materials) == 512


def test_ofp_materials_unsafely(work, capsys, monkeypatch):
    """-U puts them in the root of the drive: only where they would go is looked at here."""
    written, folders = [], []
    monkeypatch.setattr(convertwrp, '_write_rvmat', lambda path, texture: written.append((str(path), texture)) or True)
    io = Dll().dll_GetDeWrp().GetIO()
    monkeypatch.setattr(type(io), 'io_mkdir', lambda self, name: folders.append(str(name)) or 1)
    put('o.wrp', build_4wvr())
    assert run(capsys, '-PU', 'o.wrp', '60')[0] == 0
    assert written == [('\\data\\a.rvmat', 'data\\a.pac'), ('\\data\\b.rvmat', 'data\\b.pac')]
    assert folders == ['\\data', '\\data']
    del written[:], folders[:]
    assert run(capsys, '-PUs', 'o.wrp', '60')[0] == 0
    assert written == [('o\\data\\a.rvmat', 'data\\a.pac'), ('o\\data\\b.rvmat', 'data\\b.pac')]
    assert folders == ['o\\data', 'o\\data']
    # a material that cannot be written ends it quietly, a folder that cannot be made does not
    monkeypatch.setattr(convertwrp, '_write_rvmat', lambda path, texture: False)
    os.remove('o.pew')
    code, out, err = run(capsys, '-P', 'o.wrp', '60')
    assert code == 1 and err == BANNER % 'o.wrp' and out.endswith('Converting to rvmat\n')
    monkeypatch.setattr(type(io), 'io_mkdir', lambda self, name: 0)
    code, out, err = run(capsys, '-P', 'o.wrp', '60')
    assert code == 1 and err == BANNER % 'o.wrp' + 'cannot make folders for o\\data\\a.rvmat\n'
    assert not os.path.exists('o.pew')


def test_an_arma_wrp_gets_no_materials(work, capsys):
    put('w.wrp', build_8wvr(files=('', 'a\\l0.paa', 'a\\l1.pac')))
    code, out, err = run(capsys, '-PC', 'w.wrp', '60')
    assert code == 0 and 'Converting to rvmat' not in out and 'Converting ofp to ca' not in out
    assert sorted(os.listdir('.')) == ['w.pew', 'w.wrp']


def test_ofp_models_are_replaced(work, capsys):
    put('o.wrp', build_4wvr(objects=OFP_OBJECTS))
    code, out, err = run(capsys, '-pc', 'o.wrp', '60')
    assert code == 0
    assert 'Converting 512 rvmat Indices\nConverting ofp to ca\n3 changes\nConverting 5 Models (p3d)\n' in out
    pew = opened_pew('o.pew')
    # the replacement of domek01 has no extension.  The two spellings of kostel
    # are two templates of the terrain, and stay two after the renaming.
    assert [t.filename for t in chain(pew.pew_get_template())] == [
        'ca\\buildings\\kostel.p3d', 'ca\\buildings\\kostel.p3d', 'ca\\buildings\\sara_domek01',
        'x\\data3d\\kostel.p3d', 'data3d\\not_in_the_list.p3d']
    assert Dll.opened == ['\\ca\\buildings\\kostel.p3d', '\\ca\\buildings\\kostel.p3d',
                          '\\ca\\buildings\\sara_domek01', '\\x\\data3d\\kostel.p3d',
                          '\\data3d\\not_in_the_list.p3d']
    # without -C, and with -O (which does nothing), the names stay
    for options in ('-P', '-PO'):
        code, out, err = run(capsys, options, 'o.wrp', '60')
        assert code == 0 and 'Converting ofp to ca' not in out
        assert [t.filename for t in chain(opened_pew('o.pew').pew_get_template())][:3] == [
            'data3d\\kostel.p3d', 'DATA3D\\Kostel.P3D', 'o\\hous\\domek01.p3d']


def test_ofp_model_list():
    assert len(OFP_TO_CA) == 394
    assert OFP_TO_CA[0] == ('data3d\\AFbarabizna.p3d', 'ca\\buildings\\AFbarabizna.p3d')
    assert OFP_TO_CA[-1] == ('o\\road\\sil6konec.p3d', 'ca\\roads\\sil6konec.p3d')
    assert all(new.startswith('ca\\') for _old, new in OFP_TO_CA)
    replace = convertwrp._replace_ofp_model
    assert replace('DATA3D\\MESTO_DUM.P3D') == 'ca\\buildings\\Dum_mesto.p3d'
    assert replace('o\\road\\sil6konec.p3d') == 'ca\\roads\\sil6konec.p3d'
    assert replace('data3d\\mesto_dum') is None and replace('ca\\roads\\sil6.p3d') is None
    assert replace('') is None
    # only names that begin with "o\" or the letter d are looked up, so these entries never match
    unreachable = [old for old, _new in OFP_TO_CA if replace(old) is None]
    assert unreachable and all(old.startswith('\\o\\') for old in unreachable)


def test_struct_of_the_written_8wvr(work, capsys):
    """The header of the wrp made from a pew, read with ``struct`` alone."""
    put('t.pew', pew_project(dims=(16, 8), shift=2, grid=5.0))
    assert run(capsys, '-P', 't.pew')[0] == 0
    with open('t_8WVR.wrp', 'rb') as handle:
        data = handle.read()
    assert data[:4] == b'8WVR' and struct.unpack_from('<4If', data, 4) == (4, 2, 16, 8, 20.0)
    assert struct.unpack_from('<4f', data, 24) == (0.5, 1.5, 2.5, 3.5)
    assert data[-56:] == bytes(56)
