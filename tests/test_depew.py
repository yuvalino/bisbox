"""Tests for the depew command (bisbox.tools.depew).

Every project is synthetic (the builders of test_pew).  The expected texts are
spelled out in full.
"""

import os

import pytest

from bisbox.depbo import brand
from bisbox.depbo.bisdll import BisDLL
from bisbox.depbo.pew import DePew
from bisbox.tools import depew

from test_pew import FakeP3d, ROTATED, build_full, build_pew, build_simple, chain, obj, template, u16

BANNER = 'DePew Version 2.83, Dll %s "%%s"\n' % BisDLL().dll_GetVersionStr()
OPENING = 'Opening %s...\n-----------------\n--------------\n'
RULE = '=======*==========\n'
PAUSE = '\nPress the ANY key\n'
CREATING = '\n-------------\nCreating t.new.pew...--------------\n'
BOM = b'\xef\xbb\xbf'

HEADER_SIMPLE = 'Pewtype 60\nGridSize 10.00\nSegmentSize 480.00\nRvmatPath=ca\\data\n'
SECTIONS = ('Ofp texture Templates(if any)...ok\nObject templates...\n%d template offsets\n\n'
            '===================ok\n%sRoadNet Templates...ok\nReading Elevations...ok\n'
            "Reading Objects (p3d's)...ok\nReading Layers (rvmats)...ok\nReading NamedZones...ok\n"
            'Reading Roadnet blocks...ok\nReading AltNamedZones...ok\nReading Keypoints...ok\n'
            'Reading Backgrounds...ok\nReading Selections...ok\n')
TAIL_SIMPLE = 'Terrain Elevation Size 8 x 8\nnLayers 1\nTexture layer 0   Size 4 x 4\n'


def stats(objects, used, templates, used_templates, duplicated=0, reduce=False, header=HEADER_SIMPLE,
          tail=TAIL_SIMPLE, extra=''):
    text = '\n=========stats================\n' + header + tail + 'Calculating used items....\n' + extra
    text += 'There are %d objects in the pew.\n' % objects
    if objects:
        text += '%d of them are actually used.\n' % used
    if reduce:
        text += '\tThis pew would benefit from -Reduction\n'
    text += 'There are %d Templates. %d are used\n' % (templates, used_templates)
    return text + 'There are %d duplicated templates\n===========================\n' % duplicated


def reading(templates=2, ofp=''):
    return HEADER_SIMPLE + SECTIONS % (templates, ofp) + TAIL_SIMPLE


def writing(templates=2, ofp=''):
    return SECTIONS % (templates, ofp) + "Output is to 't.pew'\n"


SIMPLE_OUT = RULE + reading() + stats(4, 3, 2, 2, reduce=True)
SIMPLE_ERR = BANNER % 't.pew' + OPENING % 't.pew'

DUPLICATES = dict(
    templates=[template(1, 'ca\\x.p3d', 'x'), template(2, 'CA\\X.p3d', 'x'), template(3, 'ca\\y.p3d', 'y'),
               template(9, 'unused.p3d', 'unused')],
    objects=[obj(0, 1, ROTATED), obj(1, 1, ROTATED), obj(2, 3), obj(3, 1, ROTATED)])
LONG_NAMES = dict(templates=[template(1, 'ca\\buildings\\a_very_long_house_name.p3d', 'house'),
                             template(5, 'ca\\plants\\tree one.p3d', 'tree one')])


class AnyP3d(FakeP3d):
    """Every model exists and measures 2 x 3 (nothing is looked for on the disk)."""

    def p3d_Open(self, path, options=0, callback=None):
        self.opened.append(path)
        self.current = ((2.0, 3.0), (0.0, 0.0, 0.0))
        return 0 if Dll.models else 3


class Dll(BisDLL):
    models = True

    def dll_GetDeP3d(self):
        return AnyP3d({})


@pytest.fixture
def work(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(depew, 'BisDLL', Dll)
    monkeypatch.setattr(Dll, 'models', True)
    monkeypatch.setattr(depew, '_getch', lambda: '')
    return tmp_path


def put(data=None, name='t.pew'):
    with open(name, 'wb') as handle:
        handle.write(build_simple() if data is None else data)


def run(capsys, *args):
    code = depew.main(['-P'] + list(args))
    captured = capsys.readouterr()
    return code, captured.out, captured.err


def reopened(name='t.pew'):
    pew = DePew()
    assert pew.pew_Open(name) == 0
    return pew


def after_stats(out):
    marker = '===========================\n'
    return out[out.index(marker) + len(marker):]


# --------------------------------------------------------------------------------------
# the command line
# --------------------------------------------------------------------------------------

def test_usage(work, capsys):
    assert depew.main(['-P', '-?']) == 1
    out, err = capsys.readouterr()
    assert out == RULE
    assert err.startswith(BANNER % 'no_file' + "unknown -option character '?'\nSyntax:\n"
                          'DePew [-option(s) [ImportTextFile.any]] Anyfile[.pew] [ExportTextFile.any]\n\n'
                          'ALL options are case InSenSITive\n')
    assert "+|-P: don't pause on completion\n" in err and 'Specific options:\n\tnone:\tAnalyse the pew' in err
    assert err.endswith('\t-B:\tmake a backup\n\t-H:\tfirst line is header\n\t-F:\tcolumnate output\n')
    assert 'ikero' not in err

    # no arguments at all: the syntax, and the pause
    assert depew.main([]) == 1
    out, err = capsys.readouterr()
    assert err.startswith(BANNER % 'no_file' + 'Syntax:\n') and err.endswith(PAUSE)


@pytest.mark.parametrize('args,message', [
    (['-Q', 't.pew'], "unknown -option character 'Q'\n"),
    (['-DX', 't.pew'], "unknown -option character 'X'\n"),
    (['-LQ', 't.pew'], "unknown -option character 'Q'\n"),
    (['-A', 't.pew'], "unknown -option character '\0'\n"),
    (['-F9', 't.pew'], "unknown -option character 'F'\n"),
    (['-H7', 't.pew'], "unknown -option character 'H'\n"),
    (['-Ca', 't.pew'], 'Separation char is not punctuation\n'),
    (['-C', 't.pew'], 'Separation char is not punctuation\n'),
    (['-', 't.pew'], 'missing an -option character\n'),
    (['-U-Y', 't.pew'], "unknown -option character '-'\n"),
])
def test_bad_options(work, capsys, args, message):
    put()
    code, out, err = run(capsys, *args)
    assert code == 1 and out == RULE
    assert err.startswith(BANNER % 't.pew' + message + 'Syntax:\n')


def parsed(text):
    options = depew._Options()
    assert depew._parse_options(text, options)
    return options


def test_option_letters():
    modes = {'U': depew._USAGE, 'X': depew._EXPORT_WRP, 'K': depew._TEST, 'T': depew._TEST,
             'LT': depew._LIST_TEMPLATES, 'lz': depew._LIST_DUPLICATES, 'DO': depew._DELETE_OBJECTS,
             'dt': depew._DELETE_TEMPLATES, 'R': depew._REDUCE_OBJECTS, 'RO': depew._REDUCE_OBJECTS,
             'RT': depew._REDUCE_TEMPLATES, 'ROT': depew._REDUCE_BOTH, 'rto': depew._REDUCE_BOTH,
             'RZ': depew._REMOVE_DUPLICATES, 'I': depew._IMPORT_OBJECTS, 'IO': depew._IMPORT_OBJECTS,
             'IT': depew._IMPORT_TEMPLATES, 'IE': depew._IMPORT_ELEVATIONS, 'AT': depew._ADD_TEMPLATES,
             'E': depew._EXPORT_OBJECTS, 'EO': depew._EXPORT_OBJECTS, 'ET': depew._EXPORT_TEMPLATES,
             'EE': depew._EXPORT_ELEVATIONS, 'P': depew._NONE, 'Y': depew._NONE}
    for text, mode in modes.items():
        assert parsed(text).mode == mode, text

    # -E keeps the default (extended) object format, -EO alone means the plain one
    assert [parsed(text).object_format for text in ('E', 'EO', 'EO0', 'eo1', 'EO2', 'EO3', 'EOY')] == [
        1, 0, 0, 1, 2, 3, 0]
    assert [parsed(text).elevation_format for text in ('EE', 'EE0', 'EE1', 'EEY')] == [0, 0, 1, 0]
    assert not depew._parse_options('EO4', depew._Options()) and not depew._parse_options('EE2', depew._Options())
    # a bare -F or -H switches off; only a 1 switches on
    assert [parsed(text).columns for text in ('U', 'F', 'F0', 'F1')] == [1, 0, 0, 1]
    assert [parsed(text).header for text in ('U', 'H', 'H0', 'H1')] == [True, False, False, True]

    options = parsed('EO1F0H0C|ybPv#w')
    assert (options.mode, options.object_format, options.columns, options.header, options.separator) == (
        depew._EXPORT_OBJECTS, 1, 0, False, '|')
    assert options.yes and options.backup and options.verify and options.warnings_are_errors
    assert not options.pause
    assert parsed('RY').yes and parsed('ROTY').yes and parsed('IY').mode == depew._IMPORT_OBJECTS
    assert parsed('EE1Y').yes and parsed('IEY').yes and parsed('C;LT').separator == ';'

    # no option at all means -U; options that select nothing leave "nothing"
    options = depew._Options()
    assert depew._parse_args(['a.pew', 'b.txt'], options) and options.mode == depew._USAGE
    options = depew._Options()
    assert depew._parse_args(['+p', 'a.pew'], options) and options.mode == depew._NONE and not options.pause
    assert not depew._parse_args([], depew._Options())


def test_statistics(work, capsys):
    put()
    for args in (['t.pew'], ['t'], ['-U', 't.pew'], ['+u', 't'], ['-W', 't.pew']):
        code, out, err = run(capsys, *args)
        assert (code, out) == (0, SIMPLE_OUT)
        assert err == BANNER % args[-1] + OPENING % 't.pew'

    # without -P the tool waits for a key at the end
    assert depew.main(['t.pew']) == 0
    assert capsys.readouterr().err == SIMPLE_ERR + PAUSE


def test_statistics_details(work, capsys):
    put(build_pew())
    code, out, _err = run(capsys, 't.pew')
    assert code == 0 and out.endswith(stats(0, 0, 0, 0, tail='Terrain Elevation Size 0 x 0\nnLayers 0\n'))

    put(build_simple(**DUPLICATES))
    code, out, _err = run(capsys, 't.pew')
    assert code == 0 and out.endswith(stats(4, 4, 4, 2, 1, extra='Duplicated Template: ca\\x.p3d\n'))

    put(build_simple(objects=[obj(0, 1)] + [u16(0)] * 3))
    code, out, _err = run(capsys, 't.pew')
    assert out.endswith(stats(4, 1, 2, 1, reduce=True))
    put(build_simple(objects=[u16(0)] * 2))
    code, out, _err = run(capsys, 't.pew')
    assert out.endswith(stats(2, 0, 2, 0, reduce=True))


def test_argument_dump(work, capsys):
    put()
    assert depew.main(['-#P', 't.pew']) == 0
    out, err = capsys.readouterr()
    assert err == BANNER % 't.pew' + '<argvars(3) are:>\n' + OPENING % 't.pew'
    assert out.endswith('-#P\nt.pew\n<argvars>\n\n' + SIMPLE_OUT)


def test_no_pew(work, capsys):
    code, out, err = run(capsys, '-U', 'nothere')
    assert (code, out) == (1, RULE) and err == BANNER % 'nothere' + 'No Pew File Found\n'
    code, out, err = run(capsys)
    assert code == 1 and err == BANNER % 'no_file' + 'No Pew File Found\n'


def test_broken_pew(work, capsys):
    put(build_simple(objects=[obj(1, 1)]))
    code, out, err = run(capsys, 't.pew')
    assert code == 17 and err == SIMPLE_ERR
    assert out.endswith("Reading Objects (p3d's)...instance id is not sequential or unique\n"
                        't.pew DePew:Pew: object error\n')
    put(build_simple(tail=b'x'))
    code, out, _err = run(capsys, '-LT', 't.pew')
    assert code == 7 and out.endswith('\nt.pew DePew:residual bytes in file\n') and 'Templates***' not in out


def test_folder(work, capsys):
    os.makedirs('sub/deep')
    put(name='sub/a.pew')
    put(build_full(), name='sub/deep/b.pew')
    put(b'not a pew', name='sub/c.txt')
    code, out, err = run(capsys, 'sub')
    assert code == 0 and err == BANNER % 'sub' + 'Opening sub...\n-----------------\n' + '--------------\n' * 2
    assert out.count('=========stats================') == 2 and out.count('classname=island') == 2

    # the first failure ends the walk
    put(build_simple()[:200], name='sub/a.pew')
    code, out, err = run(capsys, '-LT', 'sub')
    assert code == 11 and err == BANNER % 'sub' + 'Opening sub...\n-----------------\n--------------\n'
    assert out.endswith('\nsub\\a.pew: GenString::str_rw_sized_string bad len\n')


# --------------------------------------------------------------------------------------
# listing and exporting
# --------------------------------------------------------------------------------------

def test_list_templates(work, capsys):
    put(build_full())
    code, out, _err = run(capsys, '-LT', 't.pew')
    assert code == 0 and after_stats(out) == (
        '//***************Templates*************\n'
        '*ca\\buildings\\house.p3d,house,Artificial,rectangle,ROAD\n'
        '*ca\\plants\\tree one.p3d,tree one,Natural,ellipse\n'
        '* = used\ntotal templates= 2. Total used =2\n')
    put(build_simple(templates=[template(1, 'a.p3d', 'a', otype=5, marker=7), template(5, 'b.p3d', 'b')],
                     objects=[obj(0, 5)]))
    code, out, _err = run(capsys, '-LTC;', 't.pew')
    assert after_stats(out) == ('//***************Templates*************\na.p3d;a;unknown;unknown\n'
                                '*b.p3d;b;Natural;ellipse\n* = used\ntotal templates= 2. Total used =1\n')


def test_list_duplicates(work, capsys):
    put(build_simple(**DUPLICATES))
    code, out, _err = run(capsys, '-LZ', 't.pew')
    assert code == 0 and after_stats(out) == (
        'listing duplicate objects...\nca\\x.p3d: ID 0 and 1 @ location 30.00x40.00\n'
        'ca\\x.p3d: ID 1 and 3 @ location 30.00x40.00\nat least 2 duplicates found\n')
    put()                                   # the two trees differ in their instance name only
    code, out, _err = run(capsys, '-LZ', 't.pew')
    assert after_stats(out) == ('listing duplicate objects...\n'
                                'ca\\plants\\tree one.p3d: ID 1 and 3 @ location 30.00x40.00\n'
                                'at least 1 duplicates found\n')
    put(build_simple(objects=[obj(0, 1), obj(1, 5)]))
    code, out, _err = run(capsys, '-LZ', 't.pew')
    assert after_stats(out) == 'listing duplicate objects...\nno duplicates found\n'


EXPORT_PLAIN = (
    '"FileName",                               X   ,    Y   ,Height,Degrees\r\n'
    '"ca\\buildings\\a_very_long_house_name",   10.50,   20.25,  3.00,  0.00\r\n'
    '"ca\\plants\\tree one",                    30.00,   40.00,  0.00, 90.00\r\n'
    '"ca\\plants\\tree one",                    30.00,   40.00,  0.00, 90.00\r\n')
EXPORT_EXTENDED = (
    '"FileName[:InstanceName]",                    X   ,    Y   ,Height,Degrees, +Rel,Scale\r\n'
    '"ca\\buildings\\a_very_long_house_name",       10.50,   20.25,  3.00,  0.00,  0.50, 1.00\r\n'
    '"ca\\plants\\tree one:oak",                    30.00,   40.00,  0.00, 90.00,  0.00, 1.00\r\n'
    '"ca\\plants\\tree one",                        30.00,   40.00,  0.00, 90.00,  0.00, 1.00\r\n')
EXPORT_BARE = (
    '"ca\\buildings\\a_very_long_house_name"|10.50|20.25|3.00|0.00|0.50|1.00\r\n'
    '"ca\\plants\\tree one:oak"|30.00|40.00|0.00|90.00|0.00|1.00\r\n'
    '"ca\\plants\\tree one"|30.00|40.00|0.00|90.00|0.00|1.00\r\n')
EXPORT_UNALIGNED = (                    # the title line keeps its padding
    '"FileName[:InstanceName]",                X,Y,Height,Orientation,Relative,Scale\r\n'
    '"ca\\buildings\\a_very_long_house_name",10.50,20.25,3.00,0.00,0.50,1.00\r\n'
    '"ca\\plants\\tree one:oak",30.00,40.00,0.00,90.00,0.00,1.00\r\n'
    '"ca\\plants\\tree one",30.00,40.00,0.00,90.00,0.00,1.00\r\n')
TRANSFORM_TREE = ('\t0.000000,\t0.000000,\t-1.000000,\r\n\t0.000000,\t1.000000,\t0.000000,\r\n'
                  '\t1.000000,\t0.000000,\t0.000000,\r\n\t30.000000,\t0.000000,\t40.000000,\r\n\r\n')
EXPORT_TRANSFORM = (
    '"FileName[:InstanceName]",                Relative Height,Transform....\r\n'
    '"ca\\buildings\\a_very_long_house_name",    0.50,\r\n'
    '\t1.000000,\t0.000000,\t0.000000,\r\n\t0.000000,\t1.000000,\t0.000000,\r\n'
    '\t0.000000,\t0.000000,\t1.000000,\r\n\t10.500000,\t3.000000,\t20.250000,\r\n\r\n'
    '"ca\\plants\\tree one",                     0.00,\r\n' + TRANSFORM_TREE +
    '"ca\\plants\\tree one",                     0.00,\r\n' + TRANSFORM_TREE)


@pytest.mark.parametrize('option,expected', [
    ('-EO', EXPORT_PLAIN), ('-EO0', EXPORT_PLAIN), ('-E', EXPORT_EXTENDED), ('-EO1', EXPORT_EXTENDED),
    ('-eo1f0h0c|', EXPORT_BARE), ('-EO2', EXPORT_TRANSFORM), ('-EO3', EXPORT_TRANSFORM),
    ('-EO1F', EXPORT_UNALIGNED),
    ('-EO1H', EXPORT_EXTENDED.split('\r\n', 1)[1]),
])
def test_export_objects(work, capsys, option, expected):
    put(build_simple(**LONG_NAMES))
    code, out, err = run(capsys, option, 't.pew', 'out.txt')
    assert code == 0 and err == SIMPLE_ERR + "\nobjects exported to 'out.txt'\n"
    with open('out.txt', 'rb') as handle:
        assert handle.read() == BOM + expected.encode()
    assert after_stats(out) == ''
    # without a file name the same text goes to the screen
    code, out, err = run(capsys, option, 't.pew')
    assert code == 0 and after_stats(out) == expected and err == SIMPLE_ERR


def test_export_objects_details(work, capsys):
    # the text file may come first
    put()
    code, _out, _err = run(capsys, '-EO', 'out.txt', 't.pew')
    assert code == 0
    with open('out.txt', 'rb') as handle:
        assert handle.read() == (BOM + b'"FileName",              X   ,    Y   ,Height,Degrees\r\n'
                                 b'"ca\\buildings\\house",   10.50,   20.25,  3.00,  0.00\r\n'
                                 b'"ca\\plants\\tree one",   30.00,   40.00,  0.00, 90.00\r\n'
                                 b'"ca\\plants\\tree one",   30.00,   40.00,  0.00, 90.00\r\n')
    # names shorter than the title: no padding
    put(build_simple(templates=[template(1, 'a.p3d', 'a')], objects=[obj(0, 1)]))
    code, out, _err = run(capsys, '-EO', 't.pew')
    assert after_stats(out) == ('"FileName",    X   ,    Y   ,Height,Degrees\r\n'
                                '"a",    0.00,    0.00,  0.00,  0.00\r\n')
    put(build_pew())
    code, out, _err = run(capsys, '-E', 't.pew')
    assert code == 0 and after_stats(out) == (
        '"FileName[:InstanceName]",    X   ,    Y   ,Height,Degrees, +Rel,Scale\r\n')


ASC = ('ncols 8\r\nnrows 8\r\nxllcorner 0.0\r\nyllcorner 0.0\r\ncellsize 10.0\r\nNODATA_value -9999\r\n' +
       ''.join(' '.join('%d.00' % (8 * row + column) for column in range(8)) + '\r\n\r\n' for row in range(8)))
XYZ = ''.join('%11.2f %11.2f %11.2f\r\n' % (10 * column, 10 * row, 8 * row + column)
              for row in range(8) for column in range(8))


def test_export_elevations(work, capsys):
    put()
    for option in ('-EE', '-EE0'):
        code, out, err = run(capsys, option, 't.pew', 'e.asc')
        assert code == 0 and err == SIMPLE_ERR
        assert after_stats(out) == 'Exporting elevations to e.asc in asc format...Done\n'
        with open('e.asc', 'rb') as handle:
            assert handle.read() == BOM + ASC.encode()
    code, out, _err = run(capsys, '-EE1', 't.pew', 'e.xyz')
    assert code == 0 and after_stats(out) == 'Exporting elevations to e.xyz in xyz format...Done\n'
    with open('e.xyz', 'rb') as handle:
        assert handle.read() == BOM + XYZ.encode()
    code, out, err = run(capsys, '-EE', 't.pew')
    assert code == 1 and err == SIMPLE_ERR + 'no output file\n'
    put(build_pew())
    code, _out, _err = run(capsys, '-EE', 't.pew', 'empty.asc')
    with open('empty.asc', 'rb') as handle:
        assert handle.read() == (BOM + b'ncols 0\r\nnrows 0\r\nxllcorner 0.0\r\nyllcorner 0.0\r\n'
                                 b'cellsize 10.0\r\nNODATA_value -9999\r\n')


TEMPLATE_TEXT = '''class ObjectTemplate
{
 class Object1_house
 {
  ulObjectType=ARTIFICIAL;
  ulMarkerType=RECTANGLE;
  strModelFilename="ca\\buildings\\house.p3d";
  strModelName="house";
  dblxyGeometryBounds[]={4.0,6.0};
  dblxyResolutionBounds[]={4.0,6.0};
  dblxyRandomScale[]={40.0,60.0,1};
  class LodNamedSelections
  {
    Road[]={1.0,0.0,0.0,
            0.0,1.0,0.0,
            0.0,0.0,1.0,
            1.0,2.0,3.0
           };
   XRoad[]={1.0,0.0,0.0,
            0.0,1.0,0.0,
            0.0,0.0,1.0,
            4.0,5.0,6.0
           };
  };
  class ArtificialObjects
  {
   class AObject_line_a0
   {
    strName="line a";
    lbUnknown=7;
    StartEndPos[]={1.0,2.0,3.0,4.0,5.0,6.0};
   };
   class AObject_b1
   {
    strName="b";
    lbUnknown=0;
   };
  };
 };
 class Object5_tree_one
 {
  strModelFilename="ca\\plants\\tree one.p3d";
  strModelName="tree one";
  ulOutlineColour=RGB_BLUE;
  ulObjectColour=RGB_DARK_GREEN;
  GeometryAutoCenterPos[]={1.5,0.25,-2.0};
 };
};
'''.replace('\n', '\r\n')


def test_export_templates(work, capsys):
    put(build_full())
    code, out, err = run(capsys, '-ET', 't.pew', 'tpl.txt')
    assert code == 0 and after_stats(out) == 'Exporting template to: tpl.txt\n\ndone\n'
    with open('tpl.txt', 'rb') as handle:
        text = handle.read()
    assert text.startswith(BOM + b'/' * 68 + b'\r\n//DePew 2.83: ObjectTemplate Library \r\n')
    lines = text.decode('utf-8-sig').split('\r\n')
    assert lines[2] == "//Produced from %s's Dos Tools Dll version %s" % (brand.BANNER_NAME,
                                                                         BisDLL().dll_GetVersionStr())
    assert lines[4].startswith("//'now' is ") and lines[5] == '/' * 68 and lines[6] == ''
    assert lines[7:11] == ['#define _ARMA_', '#define NATURAL 1', '#define ARTIFICIAL 2', '#define ROADS 3']
    assert '#define RGB_DARK_GREEN 0x007F00\r\n\r\nclass ObjectTemplate\r\n' in text.decode('utf-8-sig')
    assert text.decode('utf-8-sig').endswith('\r\n\r\n' + TEMPLATE_TEXT)

    # every other way a value is written
    put(build_simple(templates=[template(7, 'a b-c.p3d', 'a b-c', otype=3, marker=2, flag=0, outline=0x12,
                                         colour=0x7F7F7F, rc=(0, 1, 0), rr=(0, 20, 21), ro=(0, 90, 90)),
                                template(8, 'd.p3d', 'd', otype=9, marker=1, outline=0xFF00, colour=0)],
                     objects=[]))
    assert run(capsys, '-ET', 't.pew', 'tpl.txt')[0] == 0
    with open('tpl.txt', 'rb') as handle:
        text = handle.read().decode('utf-8-sig')
    assert text.endswith(
        'class ObjectTemplate\r\n{\r\n class Object7_a_b_c\r\n {\r\n  ulObjectType=ROADS;\r\n'
        '  ulMarkerType=2;\r\n  strModelFilename="a b-c.p3d";\r\n  strModelName="a b-c";\r\n'
        '  ulOutlineColour=0x0012;\r\n  ulObjectColour=RGB_GREY;\r\n  sbUnknownFlag=0;\r\n'
        '  ResolutionAutoCenterPos[]={0.0,1.0,0.0};\r\n  dblxyRandomRotate[]={20.0,21.0,0};\r\n'
        '  dblxyRandomOrientation[]={90.0,90.0,0};\r\n };\r\n class Object8_d\r\n {\r\n'
        '  ulObjectType=9;\r\n  ulMarkerType=ELLIPSE;\r\n  strModelFilename="d.p3d";\r\n'
        '  strModelName="d";\r\n  ulOutlineColour=RGB_GREEN;\r\n  ulObjectColour=RGB_BLACK;\r\n };\r\n};\r\n')

    # no file name: the engine's complaint, exit 1
    code, out, err = run(capsys, '-ET', 't.pew')
    assert code == 1 and after_stats(out) == 'Exporting template to: \n'
    assert err == SIMPLE_ERR + '\ncoding error: there is no filename to fopen\n\n'


# --------------------------------------------------------------------------------------
# changing the pew
# --------------------------------------------------------------------------------------

def test_delete_objects(work, capsys):
    put()
    code, out, err = run(capsys, '-DOY', 't.pew')
    assert code == 0 and err == SIMPLE_ERR + CREATING
    assert after_stats(out) == 'Deleting Objects\n' + writing() + 'Objects Deleted\n'
    assert sorted(os.listdir('.')) == ['t.pew']
    pew = reopened()
    assert len(pew.pew_get_objects()) == 0 and pew.pew_get_max_template_id() == 5


def test_backup_and_verify(work, capsys):
    put()
    original = build_simple()
    code, out, err = run(capsys, '-DO', '-Y', '-B', '-V', 't.pew')
    assert code == 0
    assert after_stats(out) == (
        'Deleting Objects\n' + SECTIONS % (2, '') + "Preserving 't.pew' as 't.pew.bak'\nOutput is to 't.pew'\n"
        'Objects Deleted\nVerifying new t.pew.....' + reading() + stats(0, 0, 2, 0))
    assert sorted(os.listdir('.')) == ['t.pew', 't.pew.bak']
    with open('t.pew.bak', 'rb') as handle:
        assert handle.read() == original


def test_delete_templates(work, capsys):
    put()
    code, out, _err = run(capsys, '-DTY', 't.pew')
    assert code == 0
    assert after_stats(out) == 'Deleting Templates\n' + writing(0) + 'Templates AND Objects Deleted\n'
    pew = reopened()
    assert len(pew.pew_get_objects()) == 0 and pew.pew_get_template() is None


def test_reduce_objects(work, capsys):
    put()
    for option in ('-RY', '-ROY'):
        put()
        code, out, err = run(capsys, option, 't.pew')
        assert code == 0 and err == SIMPLE_ERR + CREATING
        assert after_stats(out) == ('Reducing objects...\n.' + writing() +
                                    '\n1 unusable Object entries Removed\n')
        objects = reopened().pew_get_objects()
        assert [(o.id, o.valid, o.template_id) for o in objects] == [(0, 1, 1), (1, 1, 5), (2, 1, 5)]
    code, out, err = run(capsys, '-RY', 't.pew')
    assert code == 0 and err == SIMPLE_ERR
    assert after_stats(out) == 'Reducing objects...\n\nthere were no deleted objects to remove\n'


def test_reduce_templates(work, capsys):
    put(build_simple(**DUPLICATES))
    code, out, _err = run(capsys, '-RTY', 't.pew')
    assert code == 0 and after_stats(out) == 'Reducing templates\n' + writing(2) + '2 templates removed\n'
    assert [t.id for t in chain(reopened().pew_get_template())] == [1, 3]
    code, out, err = run(capsys, '-RTY', 't.pew')
    assert code == 0 and err == BANNER % 't.pew' + OPENING % 't.pew'
    assert after_stats(out) == 'Reducing templates\nThere were no unused templates to remove\n'


def test_reduce_both(work, capsys):
    put(build_simple(objects=[obj(0, 1), u16(0), u16(0)]))
    for option in ('-ROTY', '-RTOY'):
        put(build_simple(objects=[obj(0, 1), u16(0), u16(0)]))
        code, out, _err = run(capsys, option, 't.pew')
        assert code == 0
        assert after_stats(out) == ('Reducing objects...\n..' + writing() +
                                    '\n2 unusable Object entries Removed\nReducing templates\n' + writing(1) +
                                    '1 templates removed\n')
        pew = reopened()
        assert len(pew.pew_get_objects()) == 1 and [t.id for t in chain(pew.pew_get_template())] == [1]


def test_remove_duplicates_removes_nothing(work, capsys):
    # no duplicate is ever removed, and the pew is still written
    data = build_simple(**DUPLICATES)
    put(data)
    code, out, _err = run(capsys, '-RZY', 't.pew')
    assert code == 0
    assert after_stats(out) == 'removing duplicate objects...\n' + writing(4) + 'no duplicates found\n'
    with open('t.pew', 'rb') as handle:
        assert handle.read() == data


def test_road_net_blocks_stop_a_rewrite(work, capsys):
    data = build_full()
    put(data)
    code, out, err = run(capsys, '-DOY', 't.pew')
    assert code == 12 and err.endswith(CREATING)
    assert out.endswith('Reading Roadnet blocks...\nt.new.pew DePew:premature EOF\nno changes\n')
    with open('t.pew', 'rb') as handle:
        assert handle.read() == data


def test_test_mode(work, capsys):
    put()
    for option in ('-K', '-T'):
        code, out, err = run(capsys, option, 't.pew')
        assert code == 0 and err == SIMPLE_ERR
        assert after_stats(out) == ('\n==creating a test.pew===\n\n' + SECTIONS % (2, '') + reading() +
                                    'Clearing pew\n')
        assert sorted(os.listdir('.')) == ['t.pew']


def test_questions(work, capsys, monkeypatch):
    put()
    original = build_simple()
    keys = iter('xn')
    monkeypatch.setattr(depew, '_getch', lambda: next(keys))
    assert depew.main(['-DO', 't.pew']) == 1
    out, err = capsys.readouterr()
    question = 'are you sure you want to do this? Y/N? '
    # saying no also drops the pause at the end
    assert err == SIMPLE_ERR + question + 'x\n' + question + 'n\n' and after_stats(out) == 'Deleting Objects\n'
    with open('t.pew', 'rb') as handle:
        assert handle.read() == original

    keys = iter('Y')
    assert depew.main(['-DO', 't.pew']) == 0
    out, err = capsys.readouterr()
    assert err == SIMPLE_ERR + question + 'Y\n' + CREATING + PAUSE
    assert len(reopened().pew_get_objects()) == 0

    # nobody there to answer: no
    put()
    monkeypatch.setattr(depew, '_getch', lambda: '')
    assert depew.main(['-P', '-DT', 't.pew']) == 1
    assert capsys.readouterr().err == SIMPLE_ERR + question + '\n'


# --------------------------------------------------------------------------------------
# importing
# --------------------------------------------------------------------------------------

def test_import_elevations(work, capsys):
    put()
    values = [100.0 * row + column + 0.25 for row in range(8) for column in range(8)]
    text = ASC.split('NODATA_value -9999\r\n')[0] + 'NODATA_value -9999\r\n' + ''.join(
        ' '.join('%.2f' % v for v in values[8 * row:8 * row + 8]) + '\r\n\r\n' for row in range(8))
    with open('in.asc', 'wb') as handle:
        handle.write(BOM + text.encode())
    code, out, err = run(capsys, '-IEY', 't.pew', 'in.asc')
    assert code == 0 and err == SIMPLE_ERR + CREATING
    assert after_stats(out) == ('Import Elevations\nImporting elevations from in.asc...\n'
                                'ncols 8nrows 8xllcorner 0.0yllcorner 0.0cellsize 10.0NODATA_value -9999'
                                '........Done\n' + writing())
    assert list(reopened().pew_get_elevations().data) == values

    # what the tool exports comes back unchanged
    put()
    assert run(capsys, '-EE', 't.pew', 'e.asc')[0] == 0 and run(capsys, '-IEY', 'e.asc', 't.pew')[0] == 0
    with open('t.pew', 'rb') as handle:
        assert handle.read() == build_simple()


def test_import_elevations_xyz(work, capsys):
    put()
    with open('in.xyz', 'wb') as handle:
        handle.write(''.join('%11.2f %11.2f %11.2f\r\n' % (10 * column, 10 * row, row * 100 + column - 5.5)
                             for row in range(8) for column in range(8)).encode())
    code, out, err = run(capsys, '-IEY', 't.pew', 'in.xyz')
    assert code == 0 and err == SIMPLE_ERR + 'Unknown int format of asc file\n' + CREATING
    assert after_stats(out) == ('Import Elevations\nImporting elevations from in.xyz...\n'
                                '       0.00        0.00       -5.50re-trying import in xyz format\n'
                                '........' + writing())
    assert list(reopened().pew_get_elevations().data) == [row * 100 + column - 5.5
                                                         for row in range(8) for column in range(8)]
    put()
    assert run(capsys, '-EE1', 't.pew', 'e.xyz')[0] == 0 and run(capsys, '-IEY', 'e.xyz', 't.pew')[0] == 0
    with open('t.pew', 'rb') as handle:
        assert handle.read() == build_simple()


def test_import_elevations_refused(work, capsys):
    put()
    original = build_simple()

    def attempt(text, name='in.asc'):
        with open(name, 'wb') as handle:
            handle.write(text.encode())
        code, out, err = run(capsys, '-IEY', 't.pew', name)
        with open('t.pew', 'rb') as handle:
            assert handle.read() == original
        return code, after_stats(out), err[len(SIMPLE_ERR):]

    assert attempt(ASC.replace('cellsize 10.0', 'cellsize 5.0'))[::2] == (1, 'Grid dimensions are not the same\n')
    assert attempt(ASC.replace('ncols 8', 'ncols 4'))[::2] == (1, 'Grid dimensions are not the same\n')
    assert attempt(ASC.replace('nrows 8', 'rows 8'))[::2] == (1, 'Unknown int format of asc file\n')
    assert attempt(ASC.replace('xllcorner', 'xcorner'))[::2] == (1, 'Unknown float format of asc file\n')
    code, out, err = attempt(ASC[:-40])
    assert code == 1 and err == 'bad float values in asc file\n7x1\n\n\n' and out.endswith('-9999........')
    seven = ''.join('%11.2f %11.2f %11.2f\r\n' % (10 * c, 10 * r, r + c) for r in range(7) for c in range(7))
    code, out, err = attempt(seven, 'in.xyz')
    assert code == 1 and err == ('Unknown int format of asc file\n'
                                 'grid dimensions not same as map. Is 7x7, should be 8x8\n')
    assert attempt(XYZ.replace('0.00', '1.00', 1), 'in.xyz')[::2] == (
        1, 'Unknown int format of asc file\nLeading xyz not 0 0 height\n')
    code, out, err = run(capsys, '-IEY', 't.pew')
    assert code == 1 and err == SIMPLE_ERR + 'cannot read input file\n'
    code, out, err = run(capsys, '-IEY', 't.pew', 'nothere.asc')
    assert code == 1 and err.endswith('cannot read input file\n')


OBJECTS_TEXT = ('"FileName[:InstanceName]",    X   ,    Y   ,Height,Degrees, +Rel,Scale\r\n'
                '"ca\\buildings\\house",   10.50,   20.25,  3.00,  0.00,  0.50, 1.00\r\n'
                '"\\CA\\plants\\TREE one:oak",   30.00,   40.00,  0.00,270.00,  1.25, 2.00\r\n'
                '"ca\\plants\\tree one.p3d",30.00,40.00,0.00,270.00\r\n'
                '"brand\\new",   5.00,   6.00,  7.00, 45.00,  -2.5\r\n'
                '"brand\\new",   5.00,   6.00,  7.00, 45.00,  -2.5, 1.00\r\n')


def test_import_objects(work, capsys):
    put()
    with open('in.txt', 'wb') as handle:
        handle.write(OBJECTS_TEXT.encode())
    for option in ('-IY', '-IOY'):
        put()
        code, out, err = run(capsys, option, 't.pew', 'in.txt')
        assert code == 0
        assert err == (SIMPLE_ERR + "warning: template 'CA\\plants\\TREE one:oak.p3d' created\n"
                       "warning: template 'brand\\new.p3d' created\n" + CREATING)
        assert after_stats(out) == 'Importing Objects\n' + OBJECTS_TEXT + writing(4)
        pew = reopened()
        templates = chain(pew.pew_get_template())
        # an instance name stays in the file name
        assert [(t.id, t.filename, t.name) for t in templates] == [
            (1, 'ca\\buildings\\house.p3d', 'house'), (5, 'ca\\plants\\tree one.p3d', 'tree one'),
            (6, 'CA\\plants\\TREE one:oak.p3d', 'TREE one:oak'), (7, 'brand\\new.p3d', 'new')]
        assert templates[3].geometry_bounds.a == 2.0 and templates[3].geometry_bounds.b == 3.0
        assert (templates[3].object_type, templates[3].marker_type) == (1, 1)
        new = list(pew.pew_get_objects())[4:]
        assert [(o.id, o.valid, o.template_id, o.rel_height, o.name) for o in new] == [
            (4, 1, 1, 0.5, ''), (5, 1, 6, 1.25, ''), (6, 1, 5, 0.0, ''), (7, 1, 7, -2.5, ''), (8, 1, 7, -2.5, '')]
        # position and heading of the file are dropped
        assert all(tuple(o.matrix.mtx4_GetPosition()) == (0.0, 0.0, 0.0) and o.scale == 1.0 for o in new)
        assert all(tuple(o.matrix.rows[0]) == (1.0, 0.0, 0.0) for o in new)


def test_import_objects_without_the_models(work, capsys, monkeypatch):
    # a model that cannot be opened leaves a template without an id, and with two of
    # those the written pew cannot be read back
    monkeypatch.setattr(Dll, 'models', False)
    put()
    with open('in.txt', 'wb') as handle:
        handle.write(OBJECTS_TEXT.encode())
    code, _out, err = run(capsys, '-IY', 't.pew', 'in.txt')
    assert code == 0 and err.endswith(CREATING)
    said = []
    pew = DePew()
    pew.GetIO().io_SetErrCallBack(lambda text: said.append(text) or True)
    assert pew.pew_Open('t.pew') == 16
    assert [(t.id, t.filename, t.object_type) for t in chain(pew.pew_get_template())][2:] == [
        (0, 'CA\\plants\\TREE one:oak.p3d', 1), (0, 'brand\\new.p3d', 1)]
    code, out, _err = run(capsys, '-IYV', 't.pew', 'in.txt')
    assert code == 16 and out.endswith('\nt.pew DePew:Pew: model name or id is duplicated in template\n')


def test_import_objects_other_layouts(work, capsys):
    put()
    transform = ('"ca\\buildings\\house",    0.50,\r\n'
                 '\t1.000000,\t0.000000,\t0.000000,\r\n\t0.000000,\t1.000000,\t0.000000,\r\n'
                 '\t0.000000,\t0.000000,\t1.000000,\r\n\t10.500000,\t3.000000,\t20.250000%s\r\n\r\n')
    with open('in.txt', 'wb') as handle:
        handle.write(('"FileName[:InstanceName]",  Relative Height,Transform....\r\n' +
                      transform % ',' + transform.replace('0.50', '1.75') % '').encode())
    code, out, err = run(capsys, '-IY', 't.pew', 'in.txt')
    assert code == 0 and err == SIMPLE_ERR + CREATING
    # only the first line of each transform is shown
    assert after_stats(out) == ('Importing Objects\n"FileName[:InstanceName]",  Relative Height,Transform....\r\n'
                                '"ca\\buildings\\house",    0.50,\r\n"ca\\buildings\\house",    1.75,\r\n' +
                                writing())
    assert [o.rel_height for o in list(reopened().pew_get_objects())[4:]] == [0.5, 1.75]

    # without quotes the name ends at the first punctuation mark, which is the separator
    put()
    with open('in.txt', 'wb') as handle:
        handle.write(b'house;1.5;2.5;3.5;90;4.5;2\r\n')
    code, out, err = run(capsys, '-IY', 't.pew', 'in.txt')
    assert code == 0 and "warning: template 'house.p3d' created\n" in err
    assert [(o.template_id, o.rel_height) for o in list(reopened().pew_get_objects())[4:]] == [(6, 4.5)]

    # an empty file: the pew is written all the same
    put()
    with open('in.txt', 'wb') as handle:
        handle.write(b'')
    code, out, _err = run(capsys, '-IY', 't.pew', 'in.txt')
    assert code == 0 and after_stats(out) == 'Importing Objects\n' + writing()


@pytest.mark.parametrize('text', [
    '"FileName",X\r\n"ca\\buildings\\house" 10.50\r\n',                     # nothing behind the name
    '"FileName",X\r\n"ca\\buildings\\house",10.50\r\n',                      # too few values
    '"FileName",X\r\n"ca\\buildings\\house",1.0,2.0,3.0\r\n',                # no separator behind the height
    '"FileName",X\r\n"ca\\buildings\\house,1.0,2.0,3.0,4.0\r\n',             # the quote is not closed
    '"FileName",X\r\n"a",1.0,2.0,3.0,4.0\r\n\r\n',                           # an empty line
    '"FileName",X\r\n"a",0.50,\r\n\t1.0,\t0.0,\t0.0,\r\n\t0.0,\t1.0\r\n',    # a transform that ends early
])
def test_import_objects_bad_syntax(work, capsys, text):
    put()
    with open('in.txt', 'wb') as handle:
        handle.write(text.encode())
    code, out, err = run(capsys, '-IY', 't.pew', 'in.txt')
    assert code == 1 and err.endswith('bad syntax\n') and 'Creating' not in err
    with open('t.pew', 'rb') as handle:
        assert handle.read() == build_simple()


def test_import_objects_first_line(work, capsys):
    # a first line whose X is 0 is taken for the header
    put()
    with open('in.txt', 'wb') as handle:
        handle.write(b'"ca\\buildings\\house",0.00,20.25,3.00,0.00\r\n"ca\\buildings\\house",5.5,2.00,3.00,90.00\r\n')
    assert run(capsys, '-IY', 't.pew', 'in.txt')[0] == 0
    assert len(reopened().pew_get_objects()) == 5
    code, out, err = run(capsys, '-IY', 't.pew', 'nothere.txt')
    assert code == 1 and err.endswith("no such import file 'nothere.txt'\n")
    code, out, err = run(capsys, '-IY', 't.pew')
    assert code == 1 and err == SIMPLE_ERR + '\ncoding error: there is no filename to fopen\n\n'


IMPORT_TEXT = '''#define ARTIFICIAL 2
#define RECTANGLE 0
#define RGB_BLUE 0xFF0000
class ObjectTemplate
{
 class Object1_house
 {
  ulObjectType=ARTIFICIAL;
  ulMarkerType=RECTANGLE;
  strModelFilename="xx\\buildings\\house2.p3d";
  strModelName="house2";
  sbUnknownFlag=3;
  ulOutlineColour=RGB_BLUE;
  ulObjectColour=0x1234;
  dblxyGeometryBounds[]={4.0,6.5};
  dblxyResolutionBounds[]={4.25,6.0};
  dblxyRandomScale[]={40.0,60.0,1};
  dblxyRandomRotate[]={10.0,15.5,0};
  dblxyRandomOrientation[]={90.0,95.0,2};
  GeometryAutoCenterPos[]={1.5,0.25,-2.0};
  ResolutionAutoCenterPos[]={0.5,1.25,-3.0};
  class LodNamedSelections
  {
    Road[]={1.0,0.0,0.0, 0.0,1.0,0.0, 0.0,0.0,1.0, 1.0,2.0,3.0};
   XRoad[]={0.0,0.0,1.0, 0.0,1.0,0.0, -1.0,0.0,0.0, 4.0,5.0,6.0};
  };
  class ArtificialObjects
  {
   class AObject_line_a0
   {
    strName="line a";
    lbUnknown=7;
    whatever=1;
    StartEndPos[]={1.0,2.0,3.0,4.0,5.0,6.0};
   };
   class AObject_b1
   {
    strName="b";
   };
  };
 };
 class Object5_tree
 {
  strModelFilename="xx\\plants\\tree two.p3d";
  strModelName="tree two";
 };
};
'''


def check_imported(house, tree):
    from bisbox.depbo.pew import PewBounds
    assert (house.filename, house.name) == ('xx\\buildings\\house2.p3d', 'house2')
    assert (house.object_type, house.marker_type, house.unknown_flag) == (2, 0, 3)
    assert (house.outline_colour, house.object_colour) == (0xFF0000, 0x1234)
    assert house.geometry_bounds == PewBounds(4.0, 6.5) and house.resolution_bounds == PewBounds(4.25, 6.0)
    assert house.random_scale == PewBounds(40.0, 60.0, 1) and house.random_rotate == PewBounds(10.0, 15.5, 0)
    assert house.random_orientation == PewBounds(90.0, 95.0, 2)
    assert tuple(house.geometry_center) == (1.5, 0.25, -2.0)
    assert tuple(house.resolution_center) == (0.5, 1.25, -3.0)
    assert house.road_flag == 1 and tuple(house.road_matrix.rows[3]) == (1.0, 2.0, 3.0)
    assert [tuple(row) for row in house.xroad_matrix.rows] == [(0, 0, 1), (0, 1, 0), (-1, 0, 0), (4, 5, 6)]
    line, other = list(house.artificial_objects)
    assert (line.name, line.unknown, [tuple(p) for p in line.points]) == ('line a', 7, [(1, 2, 3), (4, 5, 6)])
    assert (other.name, other.unknown, other.points) == ('b', 0, [])
    assert (tree.filename, tree.name, tree.object_type, tree.marker_type) == (
        'xx\\plants\\tree two.p3d', 'tree two', 1, 1)
    assert tree.random_scale == PewBounds(50.0) and not tree.road_flag


def test_import_templates(work, capsys):
    put()
    with open('tpl.txt', 'w') as handle:
        handle.write(IMPORT_TEXT)
    code, out, err = run(capsys, '-ITY', 't.pew', 'tpl.txt')
    assert code == 0 and err == SIMPLE_ERR + CREATING
    assert after_stats(out) == ('Importing Templates from tpl.txt\n'
                                'Removing existing templates (if any) and objects(if any)\n'
                                'adding template objects.......\nDone, 2 processed, 0 duplicates (ignored)\n' +
                                writing())
    pew = reopened()
    assert len(pew.pew_get_objects()) == 0
    house, tree = chain(pew.pew_get_template())
    assert (house.id, tree.id) == (1, 2)
    check_imported(house, tree)


def test_add_templates(work, capsys):
    put()
    with open('tpl.txt', 'w') as handle:
        handle.write(IMPORT_TEXT.replace('xx\\plants\\tree two.p3d', 'other\\TREE ONE.p3d'))
    code, out, _err = run(capsys, '-ATY', 'tpl.txt', 't.pew')
    assert code == 0
    assert after_stats(out) == ('Importing Templates from tpl.txt\nadding template objects.......\n'
                                'duplication ignored other\\TREE ONE.p3d\n'
                                'Done, 2 processed, 1 duplicates (ignored)\n' + writing(3))
    pew = reopened()
    assert len(pew.pew_get_objects()) == 4
    assert [t.id for t in chain(pew.pew_get_template())] == [1, 5, 6]

    # nothing new: the pew is left alone
    code, out, err = run(capsys, '-ATY', 't.pew', 'tpl.txt')
    assert code == 0 and err.endswith('no template has been added, so pew is untouched\n')
    assert after_stats(out).endswith('Done, 2 processed, 2 duplicates (ignored)\n')


def test_export_then_import_templates(work, capsys):
    put(build_full(road_blocks=[]))
    assert run(capsys, '-ET', 't.pew', 'tpl.txt')[0] == 0
    put(build_pew(dims=(8, 8), heights=[0.0] * 64))
    assert run(capsys, '-ITY', 't.pew', 'tpl.txt')[0] == 0
    before = chain(reopened('t.pew').pew_get_template())
    wanted = DePew()
    assert wanted.pew_Open(build_full()) == 0
    for got, expected in zip(before, chain(wanted.pew_get_template())):
        for field in ('filename', 'name', 'object_type', 'marker_type', 'outline_colour', 'object_colour',
                      'geometry_bounds', 'resolution_bounds', 'random_scale', 'random_rotate',
                      'random_orientation', 'road_flag', 'road_matrix', 'xroad_matrix', 'unknown_flag'):
            assert getattr(got, field) == getattr(expected, field), field
        assert tuple(got.geometry_center) == tuple(expected.geometry_center)
        assert [(a.name, a.unknown, [tuple(p) for p in a.points]) for a in got.artificial_objects] == [
            (a.name, a.unknown, [tuple(p) for p in a.points]) for a in expected.artificial_objects]
    assert [t.id for t in before] == [1, 2]          # numbered anew


def test_import_templates_refused(work, capsys):
    original = build_simple()

    def attempt(text, option='-ITY'):
        put()
        with open('tpl.txt', 'w') as handle:
            handle.write(text)
        code, out, err = run(capsys, option, 't.pew', 'tpl.txt')
        with open('t.pew', 'rb') as handle:
            assert handle.read() == original
        return code, after_stats(out), err[len(SIMPLE_ERR):]

    code, out, err = attempt('class Other {};\n')
    assert (code, err) == (1, 'class ObjectTemplate not defined\n')
    assert out == ('Importing Templates from tpl.txt\nRemoving existing templates (if any) and objects(if any)\n'
                   'adding template objects.......\n')
    code, out, err = attempt(IMPORT_TEXT.replace('strModelFilename', 'strOther'))
    assert (code, err) == (1, "No 'strModelFilename' found in template\n")
    # an unknown value ends it without a word
    code, out, err = attempt(IMPORT_TEXT.replace('sbUnknownFlag=3', 'nope=3'), '-ATY')
    assert (code, err) == (1, '') and out.endswith('adding template objects.......\n')
    code, out, err = attempt('class ObjectTemplate {\n')
    assert code not in (0, 1) and out == 'Importing Templates from tpl.txt\n' and 'tpl.txt' in err
    put()
    code, out, err = run(capsys, '-ITY', 't.pew', 'nothere.txt')
    assert code not in (0, 1) and 'Creating' not in err


EXPORT_WRP_OUT = ('Making t.wrp ...\n...Header\n...Elevations\n...layers\n...Objects\n...Writing wrp\n'
                  'Elevations...\nlayer indices...\nlayer files...\nObjects...\n')


def test_export_wrp(work, capsys):
    from bisbox.depbo.wrp import DeWrp
    put()
    code, out, err = run(capsys, '-X', 't.pew')
    assert code == 0 and err == SIMPLE_ERR
    assert after_stats(out) == EXPORT_WRP_OUT
    wrp = DeWrp()
    assert wrp.wrp_Open('t.wrp') == 0 and wrp.wrp_GetVersion() == 8
    assert wrp.wrp_GetMapDimensionsPtr() == (8, 8) and wrp.wrp_GetLayerDimensionsPtr() == (4, 4)
    assert wrp.wrp_GetLayerResolution() == 20.0
    assert list(wrp.wrp_get_elevations()) == [float(i) for i in range(64)]
    assert list(wrp.wrp_get_rvmat_indices()) == [column % 2 for column in range(4) for _row in range(4)]
    # the one material after the sea is written as the blank entry
    assert [f.name for f in wrp.wrp_get_rvmat()] == ['']
    assert [(o.id, o.name) for o in wrp.wrp_get_object()] == [
        (0, 'ca\\buildings\\house.p3d'), (1, 'ca\\plants\\tree one.p3d'), (3, 'ca\\plants\\tree one.p3d')]
    assert wrp.wrp_get_object(0).position == (10.5, 3.0, 20.25)
    # the pew itself is left alone
    assert open('t.pew', 'rb').read() == build_simple()


def test_export_wrp_verified(work, capsys):
    put()
    code, out, err = run(capsys, '-XV', 't.pew')
    assert code == 0 and err == SIMPLE_ERR
    assert after_stats(out) == EXPORT_WRP_OUT + (
        '\n*********verifying wrp===========\n'
        'reading source\nunbinarised 8WVR (arma)\nLayers: 4x4 in 20.0 meter cells\n'
        'Elevations: 8x8 in 10.00 meter cells\nWorldSize: 0.08km\n--------------------\n'
        'Elevations...\nlayer indices...\nlayer files...\nObjects...\n')


def test_export_wrp_without_layers(work, capsys):
    put(build_simple(layers=[]))
    code, out, err = run(capsys, '-X', 't.pew')
    assert code == 1 and err == SIMPLE_ERR + 'no pew layers exist\n'
    assert out.endswith('Making t.wrp ...\n') and not os.path.exists('t.wrp')
