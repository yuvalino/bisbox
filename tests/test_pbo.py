"""Tests for bisbox.depbo.pbo and the MakePbo / ExtractPbo front ends."""

import hashlib
import os
import random
import shutil
import struct
import subprocess
import sys
import uuid
from pathlib import Path

import pytest

from bisbox.depbo.pbo import (
    DePbo, MIME_COMPRESSED, PboExtractOptions, PboMakeOptions, PboOpenOptions,
    lzss_compress, lzss_expand, pbo_entry, _Tokens,
)
from bisbox.depbo import brand
from bisbox.tools import extractpbo, makepbo

ROOT = Path(__file__).resolve().parents[1]


STAMP = 1700000000          # fixed file date for reproducible pbos

# files of addon_files() that MakePbo leaves out with its default settings
NOT_PACKED = ('$PBOPREFIX$.txt', 'stuff.h', 'Thumbs.db', 'data/sub/readme.txt',
              'data/other.cfg', '.svn/entries.sqf', 'noscramble.txt')


# --------------------------------------------------------------------------
# helpers
# --------------------------------------------------------------------------

@pytest.fixture
def work(tmp_path, monkeypatch):
    """A scratch folder (under _work/tmp/pbo when the project has one) that is
    also the current directory."""
    base = ROOT / '_work' / 'tmp' / 'pbo'
    if base.is_dir():
        folder = base / 'pytest' / uuid.uuid4().hex[:12]
        folder.mkdir(parents=True)
    else:
        folder = tmp_path
    monkeypatch.chdir(folder)
    yield folder
    monkeypatch.chdir(ROOT)
    if folder != tmp_path:
        shutil.rmtree(folder, ignore_errors=True)


CONFIG_CPP = (b'class CfgPatches\r\n{\r\n\tclass myaddon\r\n\t{\r\n\t\tunits[] = {};\r\n'
              b'\t\tweapons[] = {};\r\n\t\trequiredVersion = 0.1;\r\n'
              b'\t\trequiredAddons[] = {};\r\n\t};\r\n};\r\n')


def addon_files(prefix_file=True, config=True):
    rng = random.Random(1234)
    files = {
        'data/blob.bin': bytes(rng.getrandbits(8) for _ in range(5000)),
        'data/_under.sqf': b'under',
        'data/Zed.sqf': b'zed',
        'data/sub/notes.xml': b'<a>' + b'x' * 300 + b'</a>\r\n',
        'data/sub/readme.txt': b'readme text\r\n' * 20,
        'data/sub/deep/more/leaf.sqf': b'leaf = 1;\r\n' * 7,
        'scripts/init.sqf': b'hint "hello";\r\n' * 50,
        'scripts/fn_test.sqf': b'private _a = 1;\r\n_a = _a + 1;\r\n' * 200,
        'scripts/fn_words.sqf': b' '.join(
            rng.choice([b'private', b'_x', b'=', b'call', b'compile', b'hint', b'format',
                        b'["%1",_y];', b'\r\n']) for _ in range(4000)),
        'scripts/big_runs.sqf': b'a' * 9000 + b'ab' * 2000 + b'c' * 19 + b'tail',
        'ui/main.layout': b'FrameWidgetClass {\r\n}\r\n' * 30,
        'empty.sqf': b'',
        'stuff.h': b'#define X 1\r\n',
        'Thumbs.db': b'junk',
        # never packed: *.cfg other than RoadsLib.cfg, dot folders, noscramble lists
        'data/other.cfg': b'class X {};\r\n',
        '.svn/entries.sqf': b'hidden',
        'noscramble.txt': b'\\x\\myaddon\\data\\blob.bin\r\n',
        'sound/beep.ogg': b'OggS' + bytes(rng.getrandbits(8) for _ in range(700)),
    }
    if config:
        files['config.cpp'] = CONFIG_CPP
    if prefix_file:
        files['$PBOPREFIX$.txt'] = b'prefix=x\\myaddon\r\nversion=12345\r\nauthor=me\r\n'
    return files


def write_tree(folder, files):
    folder = Path(folder)
    for rel, data in files.items():
        path = folder / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)
        os.utime(path, (STAMP, STAMP))
    return folder


def read_tree(folder):
    folder = Path(folder)
    return {p.relative_to(folder).as_posix().lower(): p.read_bytes()
            for p in folder.rglob('*') if p.is_file()}


def text(raw):
    lines = raw.decode('utf-8', 'replace').replace('\r\n', '\n').split('\n')
    return '\n'.join(line for line in lines if not line.startswith('Active code page'))


def run_tool(module, *args, capfd):
    capfd.readouterr()
    code = module.main(list(args))
    captured = capfd.readouterr()
    return code, captured.out.replace('\r\n', '\n'), captured.err.replace('\r\n', '\n')


def parse_pbo(raw):
    """Independent little pbo parser: (properties, [records], data offset)."""
    pos = 0

    def asciiz():
        nonlocal pos
        end = raw.index(b'\0', pos)
        value = raw[pos:end]
        pos = end + 1
        return value

    props, records = [], []
    while True:
        name = asciiz()
        fields = struct.unpack_from('<5I', raw, pos)
        pos += 20
        if not name:
            if fields[0] == 0x56657273:
                while True:
                    key = asciiz()
                    if not key:
                        break
                    props.append((key, asciiz()))
                continue
            break
        records.append((name, fields, pos - 20))
    return props, records, pos


def sha_ok(raw):
    return raw[-21] == 0 and hashlib.sha1(raw[:-21]).digest() == raw[-20:]


# --------------------------------------------------------------------------
# packing
# --------------------------------------------------------------------------

def test_lzss_round_trip():
    rng = random.Random(5)
    samples = [
        b'', b'a', b'ab', b'abc', b'aaaa', b'abcabcabcabc', b'x' * 10000,
        bytes(rng.choice(b'abcd') for _ in range(6000)),
        bytes(rng.getrandbits(8) for _ in range(3000)),
        bytes(rng.choice([0, 255, 128, 127]) for _ in range(5000)),
        b'0123456789ABCDEFGH' * 5 + b'tail',
        b''.join(bytes([rng.randrange(256)]) * rng.choice([1, 1, 2, 3, 20, 100])
                 for _ in range(800)),
    ]
    for data in samples:
        packed = lzss_compress(data)
        assert struct.unpack('<I', packed[-4:])[0] == sum(data) & 0xFFFFFFFF
        plain, used = lzss_expand(packed, len(data))
        assert plain == data
        assert used == len(packed)


def test_lzss_known_streams():
    # literal run, then one 18 byte pointer per flag bit
    assert lzss_compress(b'abc') == b'\x07abc' + struct.pack('<I', 294)
    packed = lzss_compress(b'a' * 20)
    assert packed == b'\x05a\x01\x0fa' + struct.pack('<I', 97 * 20)
    # a pointer that reaches before the start of the data yields blanks
    assert lzss_expand(b'\x00\x05\x01' + struct.pack('<I', 32 * 4), 4)[0] == b'    '
    with pytest.raises(ValueError):
        lzss_expand(b'\x07abc' + struct.pack('<I', 1), 3)
    # a signed checksum is accepted too
    data = bytes([200, 201, 202])
    signed = (sum(data) - 3 * 256) & 0xFFFFFFFF
    assert lzss_expand(b'\x07' + data + struct.pack('<I', signed), 3)[0] == data


def test_token_matching_rules():
    tokens = _Tokens()
    tokens.convert_csv('*.h,*.hpp, thumbs.db ,source,init*.sqf,name.*,ogg,*.tx*')
    assert tokens.items[-2] == '.ogg'
    hit = tokens.matches
    assert hit('a.H') and hit('dir\\b.hpp') and not hit('a.hx')
    assert hit('Thumbs.db') and hit('thumbsup.db')          # stem is a prefix test
    assert hit('source') and hit('source.xyz') and hit('file.source')
    assert hit('initServer.sqf') and not hit('myinit.sqf')
    assert hit('name.anything') and hit('x.txt') and hit('x.txa') and hit('x.ogg')
    assert not hit('other.bin')
    # "* p3d" in the compress list never matches a p3d
    allow = _Tokens()
    allow.convert_csv(DePbo().pbo_allow_compression_csv())
    assert not allow.matches('model.p3d')
    assert allow.matches('x.sqf') and allow.matches('config.bin') and allow.matches('a.rvmat')


def test_small_helpers():
    pbo = DePbo()
    assert pbo.pbo_HasPboExt('a\\b.PBO') == 1 and pbo.pbo_HasPboExt('x.ifa') == 1
    assert pbo.pbo_HasPboExt('x.ebo') == 0 and pbo.pbo_HasPboExt('x') == 0
    assert pbo.pbo_fname_is_a_properties_file('sub\\$PBOPREFIX$.TXT') == 1
    assert pbo.pbo_fname_is_a_properties_file('pboprefix.txt') == 1
    assert pbo.pbo_fname_is_a_properties_file('prefix.txt') == 0
    assert pbo.pbo_fname_is_a_properties_file('') == 0
    assert '*.cpp' in pbo.pbo_exclude_from_pbo_list()
    assert pbo.pbo_ignore_compression_csv() == 'init*.sqf,init*.sqs'
    assert pbo.ErrorString(37) == 'Pbo: no source folder'
    assert pbo.ErrorString(-59) == 'you cannot extract to an existing folder'
    assert pbo.ErrorString(3) == 'invalid/faulty file'
    assert pbo.ErrorString(18) == 'dll Unknown Error'
    said = []
    pbo._callback = lambda s: said.append(s) or True
    assert pbo.ExitMessage('x', 0) == 0 and pbo.ExitMessage('x', 11) == 11 and not said
    assert pbo.ExitMessage('thing', 27) == 11
    assert said == ['\nthing: DePbo:Pbo is empty (no files inside)\n']


def test_entry_and_chain(work):
    (work / 'f.sqf').write_bytes(b'12345')
    os.utime(work / 'f.sqf', (STAMP, STAMP))
    entry = pbo_entry()
    assert entry.pbe_load_entry_from_file(work / 'f.sqf') == STAMP
    assert entry.pbe_SetFilename('dir\\Config.BIN') == 'dir\\Config.BIN'
    assert entry.pbe_GetFilename() == 'dir\\Config.BIN'
    assert entry.pbe_GetFilenameAndExtOnly() == 'Config.BIN'
    assert entry.pbe_FileIs() == 2 and entry.pbe_mime_type() == 0
    assert entry.pbe_GetData() == b'12345'
    assert pbo_entry().pbe_load_entry_from_file(work / 'missing') == 0

    pbo = DePbo()
    assert pbo.GetFirst() is None and pbo.last_child() is None and pbo.get_table() == []
    a, b, c = pbo_entry(), pbo_entry(), pbo_entry()
    assert pbo.AddChain(a) is a
    assert pbo.AddChain(c) is c
    assert pbo.InsertChain(b, a) is b
    assert pbo.get_table() == [a, b, c]
    assert pbo.GetFirst() is a and pbo.last_child() is c and pbo.GetChain(1) is b
    assert pbo.GetChain(9) is None
    d = pbo_entry()
    pbo.InsertChain(d)
    assert pbo.GetFirst() is d
    pbo.Close()
    assert pbo.get_table() == []


def test_parse_prefix_file(work):
    path = work / '$PBOPREFIX$.txt'
    pbo = DePbo()
    path.write_bytes(b'\\my\\addon\r\n// a comment\r\nauthor = someone ;junk\r\n'
                     b'bad=1=2\r\nVersion=7\r\nAUTHOR=other\r\n')
    assert pbo.pbo_ParsePrefixFile(path) == 1
    assert pbo.pbo_GetProperty('PREFIX').value == 'my\\addon'
    assert pbo.pbo_GetProperty('author').value == 'other'
    assert pbo.pbo_GetProperty('bad') is None
    first = pbo.pbo_GetProperty()
    names = []
    while first:
        names.append(first.name)
        first = first.next
    assert names == ['prefix', 'author', 'Version']
    # only the first line may be a bare prefix
    path.write_bytes(b'x\\y\r\n\r\nstray\r\n')
    assert pbo.pbo_ParsePrefixFile(path) == 1
    assert pbo.pbo_GetProperty('prefix').value == 'x\\y'
    path.write_bytes(b'\r\nx\\y\r\n')
    assert pbo.pbo_ParsePrefixFile(path) == 1
    assert pbo.pbo_GetProperty('prefix').value == ''
    path.write_bytes(b'')
    assert pbo.pbo_ParsePrefixFile(path) == 0
    assert pbo.pbo_ParsePrefixFile(work / 'nothing') == 0


# --------------------------------------------------------------------------
# round trips
# --------------------------------------------------------------------------

def make(folder, options=0, **kw):
    lines = []
    pbo = DePbo()
    rc = pbo.pbo_Make(folder, PboMakeOptions.ARMA | PboMakeOptions.NO_BINARISE | options,
                      lambda s: lines.append(s) or True, **kw)
    return rc, ''.join(lines)


@pytest.mark.parametrize('compress', [False, True])
def test_round_trip(work, compress):
    files = addon_files()
    write_tree(work / 'myaddon', files)
    rc, log = make('myaddon', PboMakeOptions.COMPRESS if compress else 0, prefix='')
    assert rc == 0, log
    raw = (work / 'myaddon.pbo').read_bytes()
    assert sha_ok(raw)
    props, records, _ = parse_pbo(raw)
    assert props == [(b'prefix', b'x\\myaddon'), (brand.NAME.encode(), b'DePbo.dll.10.21'),
                     (b'version', b'12345'), (b'author', b'me')]
    names = [r[0].decode() for r in records]
    assert names == ['config.cpp', 'data\\_under.sqf', 'data\\blob.bin',
                     'data\\sub\\deep\\more\\leaf.sqf', 'data\\sub\\notes.xml',
                     'data\\Zed.sqf', 'empty.sqf',
                     'scripts\\big_runs.sqf', 'scripts\\fn_test.sqf',
                     'scripts\\fn_words.sqf', 'scripts\\init.sqf', 'sound\\beep.ogg',
                     'ui\\main.layout']
    packed = {r[0].decode() for r in records if r[1][0] == MIME_COMPRESSED}
    if compress:
        assert 'scripts\\fn_test.sqf' in packed and 'config.cpp' in packed
        assert 'data\\blob.bin' not in packed and 'data\\Zed.sqf' not in packed
        assert 'Overall compression from' in log
    else:
        assert not packed
        assert all(r[1][3] == STAMP and r[1][1] == r[1][4] for r in records)

    pbo = DePbo()
    assert pbo.pbo_Open('myaddon') == 0
    assert pbo.pbo_GetProperty('prefix').value == 'x\\myaddon'
    assert [e.pbe_GetFilename() for e in pbo.get_table()] == names
    assert pbo.pbo_ExtractPreOpened(0, None, 'pre') == 0
    assert DePbo().pbo_Extract('myaddon.pbo', 0, None, None, 'dest') == 0
    for dest in ('pre', 'dest'):
        got = read_tree(work / dest / 'x' / 'myaddon')
        props_text = got.pop('$pboprefix$.txt').decode()
        assert props_text.startswith("//<'myaddon.pbo' properties via %s's dos tools" % brand.NAME)
        assert 'prefix=x\\myaddon;\r\n' in props_text
        assert props_text.endswith('//PboType=Arma Addon;\r\n//</properties>\r\n')
        expect = {k.lower(): v for k, v in files.items()
                  if k not in NOT_PACKED}
        assert got == expect
    plain = work / 'dest' / 'x' / 'myaddon' / 'data' / 'blob.bin'
    assert int(plain.stat().st_mtime) == STAMP
    # extracting again refuses to touch the existing folder...
    assert DePbo().pbo_Extract('myaddon.pbo', 0, None, None, 'dest') == 11
    # ...unless told to overwrite
    assert DePbo().pbo_Extract('myaddon.pbo', PboExtractOptions.OVERWRITE, None, None,
                               'dest') == 0


def test_extract_filter_and_listing(work):
    write_tree(work / 'myaddon', addon_files())
    assert make('myaddon', PboMakeOptions.COMPRESS, prefix='')[0] == 0
    assert DePbo().pbo_Extract('myaddon.pbo', 0, None, '*.xml,fn_*.sqf', 'some') == 0
    got = read_tree(work / 'some')
    assert sorted(got) == ['x/myaddon/$pboprefix$.txt', 'x/myaddon/data/sub/notes.xml',
                           'x/myaddon/scripts/fn_test.sqf', 'x/myaddon/scripts/fn_words.sqf']
    lines = []
    opts = PboExtractOptions.LIST | PboExtractOptions.BRIEF
    assert DePbo().pbo_Extract('myaddon.pbo', opts, lambda s: lines.append(s) or True) == 0
    listing = ''.join(lines)
    assert listing.startswith('Opening myaddon.pbo\nprefix=x\\myaddon\n====================\n')
    assert 'scripts\\init.sqf\r\n' in listing
    lines.clear()
    assert DePbo().pbo_Extract('myaddon.pbo', PboExtractOptions.LIST,
                               lambda s: lines.append(s) or True) == 0
    assert '(compressed or encrypted size=' in ''.join(lines)
    # nothing matched: a warning, an error only when strict
    assert DePbo().pbo_Extract('myaddon.pbo', 0, lambda s: True, '*.zzz', 'none') == 0
    assert DePbo().pbo_Extract('myaddon.pbo', PboExtractOptions.STRICT, lambda s: True,
                               '*.zzz', 'none') == 11
    assert not (work / 'none').exists()


def test_open_detects_damage(work):
    write_tree(work / 'myaddon', addon_files())
    assert make('myaddon', prefix='')[0] == 0
    raw = (work / 'myaddon.pbo').read_bytes()
    quiet = lambda s: True
    (work / 'badsha.pbo').write_bytes(raw[:-1] + bytes([raw[-1] ^ 1]))
    assert DePbo().pbo_Open('badsha.pbo', 0, quiet) == 11
    assert DePbo().pbo_Extract('badsha.pbo', 0, quiet, None, 'bad') == 11
    (work / 'resid.pbo').write_bytes(raw + b'abc')
    assert DePbo().pbo_Open('resid.pbo', 0, quiet) == 0
    assert DePbo().pbo_Open('resid.pbo', PboOpenOptions.STRICT, quiet) == 11
    (work / 'nosha.pbo').write_bytes(raw[:-21])
    assert DePbo().pbo_Open('nosha', 0, quiet) == 0
    assert DePbo().pbo_Open('nosha', PboOpenOptions.STRICT, quiet) == 11
    (work / 'junk.pbo').write_bytes(b'not a pbo at all')
    assert DePbo().pbo_Open('junk.pbo', 0, quiet) == 11
    assert DePbo().pbo_Open('absent.pbo', 0, quiet) == 11


def test_make_rules(work):
    # no config: the prefix is dropped; default exclusions apply
    write_tree(work / 'plain', addon_files(config=False))
    rc, log = make('plain', prefix='')
    assert rc == 0, log
    props, records, _ = parse_pbo((work / 'plain.pbo').read_bytes())
    assert [p[0] for p in props] == [brand.NAME.encode(), b'version', b'author']
    assert b'stuff.h' not in [r[0] for r in records]
    assert 'readme.txt :excluded' in log

    # prefix argument (normalised) when there is no prefix file
    write_tree(work / 'arg', addon_files(prefix_file=False))
    assert make('arg', prefix='\\zz\\Top/', output='named.pbo')[0] == 0
    props, _, _ = parse_pbo((work / 'named.pbo').read_bytes())
    assert props[0] == (b'prefix', b'zz\\Top')
    assert props[2][0] == b'version' and len(props[2][1]) == 8

    # own exclusion list replaces the default one; config.cpp can't be excluded
    assert make('arg', prefix='p', output='ex', exclude='*.sqf,*.cpp,data')[0] == 0
    _, records, _ = parse_pbo((work / 'ex.pbo').read_bytes())
    assert [r[0] for r in records] == [b'config.cpp',
                                       b'sound\\beep.ogg', b'stuff.h', b'Thumbs.db',
                                       b'ui\\main.layout']

    # compression exclusions
    assert make('arg', PboMakeOptions.COMPRESS, prefix='p', output='nc',
                no_compress='init*.sqf,fn_w*.sqf')[0] == 0
    _, records, _ = parse_pbo((work / 'nc.pbo').read_bytes())
    packed = {r[0] for r in records if r[1][0] == MIME_COMPRESSED}
    assert b'scripts\\init.sqf' not in packed and b'scripts\\fn_words.sqf' not in packed
    assert b'scripts\\fn_test.sqf' in packed

    # an output that is an existing folder receives <folder name>.pbo
    (work / 'outdir').mkdir()
    assert make('arg', prefix='p', output='outdir')[0] == 0
    assert (work / 'outdir' / 'arg.pbo').is_file()

    # failures
    assert make('nowhere')[0] == 11
    (work / 'void').mkdir()
    rc, log = make('void')
    assert rc == 11 and 'Pbo is empty' in log and not (work / 'void.pbo').exists()
    assert make('arg', PboMakeOptions.OBFUSCATE)[0] == 11


@pytest.mark.parametrize('kind, tail', [
    (PboMakeOptions.ARMA, 21), (PboMakeOptions.DAYZ, 21), (PboMakeOptions.ELITE, 5),
    (PboMakeOptions.RESISTANCE, 0), (PboMakeOptions.ARMA_NO_SHA, 0), (0, 0),
])
def test_pbo_kinds(work, kind, tail):
    write_tree(work / 'myaddon', addon_files())
    lines = []
    rc = DePbo().pbo_Make('myaddon', kind | PboMakeOptions.NO_BINARISE,
                          lambda s: lines.append(s) or True, '')
    assert rc == 0, ''.join(lines)
    raw = (work / 'myaddon.pbo').read_bytes()
    props, records, start = parse_pbo(raw)
    assert len(raw) == start + sum(r[1][4] for r in records) + tail
    if kind == 0:
        assert not props and raw.startswith(b'config.cpp\0')
    elif kind == PboMakeOptions.RESISTANCE:
        assert props[0] == (b'product', b'OFP: Resistance')
    else:
        assert props[0] == (b'prefix', b'x\\myaddon')
    said = []
    pbo = DePbo()
    assert pbo.pbo_Open('myaddon', 0, lambda s: said.append(s) or True) == 0
    assert len(pbo.get_table()) == len(records)
    expect = {int(PboMakeOptions.ARMA): 'Arma Addon;', int(PboMakeOptions.DAYZ): 'Arma Addon;',
              int(PboMakeOptions.ELITE): 'Elite Addon;',
              int(PboMakeOptions.RESISTANCE): 'Resistance Addon;',
              int(PboMakeOptions.ARMA_NO_SHA): 'Xbox Elite or Arma but missing',
              0: 'CWC Addon;'}[int(kind)]
    assert '//PboType=' + expect in ''.join(said)


def test_cli_usage(capfd):
    rc, out, err = run_tool(makepbo, '-P', capfd=capfd)
    assert rc == 1 and 'no file specified' in err and 'Syntax: MakePbo [+|-option(s)]' in err
    rc, out, err = run_tool(makepbo, '-P', '-Q', 'x', capfd=capfd)
    assert rc == 1 and 'Z=exclude from Compression' in err
    rc, out, err = run_tool(extractpbo, '-P', capfd=capfd)
    assert rc == 1 and 'argcount <1' in out and 'Syntax: ExtractPbo [-options...]' in err
    rc, out, err = run_tool(extractpbo, '-P', 'a', 'b', 'c', capfd=capfd)
    assert rc == 1 and 'args >3' in out
    rc, out, err = run_tool(extractpbo, '-PK', 'a', capfd=capfd)
    assert rc == 1 and 'unknown option K' in out


def test_cli_modules_run(work):
    write_tree(work / 'myaddon', addon_files())
    env = dict(os.environ, PYTHONPATH=str(ROOT / 'src'))
    made = subprocess.run([sys.executable, '-m', 'bisbox.tools.makepbo', '-PBZ', 'myaddon'],
                          cwd=work, env=env, stdin=subprocess.DEVNULL, capture_output=True,
                          timeout=300)
    assert made.returncode == 0, made.stdout + made.stderr
    assert b'File written to' in made.stdout and b'MakePbo Version 2.16' in made.stderr
    got = subprocess.run([sys.executable, '-m', 'bisbox.tools.extractpbo', '-P',
                          'myaddon.pbo', 'cli_out'],
                         cwd=work, env=env, stdin=subprocess.DEVNULL, capture_output=True,
                         timeout=300)
    assert got.returncode == 0, got.stdout + got.stderr
    assert (work / 'cli_out' / 'x' / 'myaddon' / 'scripts' / 'fn_test.sqf').read_bytes() == \
        addon_files()['scripts/fn_test.sqf']


# --------------------------------------------------------------------------
# engine hooks: texHeaders.bin, unreadable models, no partial pbo
# --------------------------------------------------------------------------

class HookTex:
    def __init__(self, fail=None):
        self.seen, self.fail = None, fail

    def Close(self):
        pass

    def dtx_Create(self, source, options=0, callback=None, outfile=None, prefix=None):
        if self.fail is not None:
            raise self.fail
        self.seen = [(name, bytes(data)) for name, data in source]
        Path(outfile).write_bytes(b'0DHT' + bytes([len(self.seen)]))
        return 0


class HookP3d:
    """A p3d engine that knows no ODOL: every binarised model is error 2."""

    def p3d_UnBinarised(self, path):
        return 0 if Path(path).read_bytes()[:4] == b'ODOL' else 1

    def p3d_Open(self, path, options, callback):
        return 2 if Path(path).read_bytes()[:4] == b'ODOL' else 0

    def p3d_get_property(self, name):
        return None

    def p3d_GetGenStringFilenames(self, which):
        return []

    def ErrorString(self, code):
        return 'Out of memory'


class HookDll:
    def __init__(self, tex=None, p3d=None):
        self.tex, self.p3d = tex, p3d

    def __getattr__(self, name):
        if name == 'dll_GetDeTex' and self.tex is not None:
            return lambda: self.tex
        if name == 'dll_GetDeP3d' and self.p3d is not None:
            return lambda: self.p3d
        raise AttributeError(name)


def hook_tree(work):
    return write_tree(work / 'tex', {
        'config.cpp': CONFIG_CPP,
        '$PBOPREFIX$.txt': b'prefix=x\\tex\r\nversion=1\r\n',
        'data/b_co.paa': b'second texture',
        'data/a_co.paa': b'first texture',
        'data/note.sqf': b'x = 1;',
    })


def hook_make(pbo, folder, **kw):
    lines = []
    rc = pbo.pbo_Make(str(folder), PboMakeOptions.ARMA | PboMakeOptions.NO_BINARISE,
                      lambda s: lines.append(s) or True, **kw)
    return rc, ''.join(lines)


def test_tex_headers_are_made_from_the_textures_of_the_pbo(work):
    tex = HookTex()
    rc, log = hook_make(DePbo(HookDll(tex=tex)), hook_tree(work))
    assert rc == 0, log
    # DeTex gets the textures of the pbo, in pbo order, as (name, content)
    assert tex.seen == [('data\\a_co.paa', b'first texture'), ('data\\b_co.paa', b'second texture')]
    _props, records, _ = parse_pbo((work / 'tex.pbo').read_bytes())
    assert [r[0] for r in records] == [b'config.cpp', b'data\\a_co.paa', b'data\\b_co.paa',
                                        b'data\\note.sqf', b'texHeaders.bin']
    assert 'creating a texHeaders.bin' in log and 'skipped' not in log
    # without a DeTex engine the pbo is still made, without the file
    rc, log = hook_make(DePbo(), hook_tree(work))
    assert rc == 0 and 'skipped: no detex module' in log


def test_failed_make_leaves_no_pbo_behind(work):
    folder = hook_tree(work)
    # an engine that blows up after the output file was created
    pbo = DePbo(HookDll(tex=HookTex(fail=RuntimeError('boom'))))
    with pytest.raises(RuntimeError):
        hook_make(pbo, folder)
    assert not (work / 'tex.pbo').exists()
    # ctrl-c while the data blocks are written
    pbo = DePbo(HookDll(tex=HookTex()))

    def interrupted(options):
        raise KeyboardInterrupt

    pbo._write_data = interrupted
    with pytest.raises(KeyboardInterrupt):
        hook_make(pbo, folder, output=str(work / 'named.pbo'))
    assert not (work / 'named.pbo').exists()
    # a failure the engine reports itself, after the header was started
    tex = HookTex()
    tex.dtx_Create = lambda *args, **kw: 1
    rc, log = hook_make(DePbo(HookDll(tex=tex)), folder)
    assert rc != 0 and 'detex module found an error' in log
    assert sorted(p.name for p in work.iterdir()) == ['tex']


def test_unreadable_binarised_models_can_be_packed_unchecked(work):
    folder = write_tree(work / 'models', {
        'config.cpp': CONFIG_CPP,
        'new1.p3d': b'ODOL' + struct.pack('<I', 56) + b'....',
        'new2.p3d': b'ODOL' + struct.pack('<I', 56) + b'....',
        'newer.p3d': b'ODOL' + struct.pack('<I', 99) + b'....',
    })
    pbo = DePbo(HookDll(p3d=HookP3d()))
    rc, log = hook_make(pbo, folder)
    assert rc != 0 and 'Out of memory' in log          # the default
    assert not (work / 'models.pbo').exists()
    assert pbo.tolerate_unreadable_binaries is False

    pbo.tolerate_unreadable_binaries = True
    rc, log = hook_make(pbo, folder)
    assert rc == 0, log
    assert pbo.unchecked_models == {56: 2, 99: 1}
    assert '2 binarised p3d(s) of ODOL version 56 cannot be read' in log
    assert log.count('cannot be read by this p3d engine') == 2      # one line per version
    _props, records, _ = parse_pbo((work / 'models.pbo').read_bytes())
    assert [r[0] for r in records] == [b'config.cpp', b'new1.p3d', b'new2.p3d', b'newer.p3d']
