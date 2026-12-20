"""Tests for the foundation modules: strings, chains, fileio, bisdll, math3d.
"""

import math
import os
import struct

import pytest

from bisbox.depbo import brand
from bisbox.depbo import bisdll, chains, fileio, math3d, strings
from bisbox.depbo.bisdll import (BisDLL, BisToolGame, BisToolIndex, BisTools, WarnFlags, WarnSelect,
                                 warn_and_error_class)
from bisbox.depbo.chains import BisToken, BisTokens, Chain, Chains, TokenPair, TokenPairs, uLongPair
from bisbox.depbo.fileio import BisDunion, BisFileIO, BisFunion, DosTimer
from bisbox.depbo.math3d import Matrix4, Vector3, Vector4
from bisbox.depbo.strings import (ArgSourceW, ArgType, BisError, CString8, CStringU, ExtractPart, FileKind,
                                  FileStringA, FileStringW, FileTreeW, GenericErrors, GenString, NumType,
                                  RenamePackageW, c_format, generic_error_string, to_bytes, to_text)


@pytest.fixture(autouse=True)
def _private_appdata(tmp_path, monkeypatch):
    """Keep the warning flags file away from the user's real one."""
    monkeypatch.setenv('LOCALAPPDATA', str(tmp_path / 'appdata'))


# --------------------------------------------------------------------------- strings: helpers

def test_c_format():
    assert c_format('%s=%d', 'a', 5) == 'a=5'
    assert c_format('%04zX|%I64d|%lld|%u', 255, 1 << 40, -3, -1) == '00FF|1099511627776|-3|4294967295'
    assert c_format('%c:\\', 67) == 'C:\\'
    assert c_format('%5.2f%%', 3.14159) == ' 3.14%'
    assert c_format('%S %ls', 'w', 'x') == 'w x'
    assert c_format('%.*g', 3, 1.23456) == '1.23'
    assert c_format('no args %') == 'no args %'
    assert c_format(None) == ''


def test_text_round_trip():
    raw = b'caf\xe9 \xc3\xa9'
    assert to_bytes(to_text(raw)) == raw
    assert to_text(None) == '' and to_bytes(None) == b''


def test_generic_errors():
    assert generic_error_string(0) == 'No Error(s)'
    assert generic_error_string(GenericErrors.PREMATURE_EOF) == 'premature EOF'
    assert generic_error_string(99) == 'dll Unknown Error'
    err = BisError('boom')
    assert err.code == 5 and err.message == 'boom'
    assert BisError(12).message == 'premature EOF'


# --------------------------------------------------------------------------- strings: GenString

def test_genstring_basics():
    g = GenString()
    assert g.Get() == '' and g.str_IsEmpty() and g.str_len() == 0 and g.str_size() == 1
    assert g.Format('%s-%d', 'x', 3) == 'x-3'
    assert g.str_cat('!') == 'x-3!'
    g += '?'
    assert str(g) == 'x-3!?'
    assert g.Compare('X-3!?') and not g.Compare('X-3!?', True)
    assert GenString().Compare('') and GenString().Compare(None) and not g.Compare('')
    assert g.str_CompareNchars('X-') and not g.str_CompareNchars('X-', True)
    assert g.str_dup('  padded  ', True) == 'padded'
    assert g.str_last_char() == 'd'
    assert g.str_FindFirst('d') == 'dded' and g.str_FindLast('d') == 'd' and g.str_FindFirst('z') is None
    assert g.str_replace_char('d', 'x') == 'paxxex'
    assert GenString('MiXed').str_ToLower() == 'mixed'
    g.Clear()
    assert g.Get() == ''


def test_genstring_quote_strip():
    g = GenString('say "hello world" twice')
    assert g.str_FindQuoteAndStrip() == 'hello world'
    assert GenString('none').str_FindQuoteAndStrip() is None
    with pytest.raises(BisError, match='missing quote'):
        GenString('a "b').str_FindQuoteAndStrip()


def test_genstring_lines():
    g = GenString('  a \t b  \r\n\r\nlast\\\nend')
    assert g.str_GetNextLine() == 'a   b'
    assert g.str_has_line_continue() == 0
    assert g.str_GetNextLine() == ''
    assert g.str_GetNextLine() == 'last\\'
    assert g.str_has_line_continue() == 1
    assert g.str_get_unprocessed_lines() == 'end'
    assert g.str_GetNextLine() == 'end'
    assert g.str_GetNextLine() is None
    assert g.str_get_line_count() == 4


def test_genstring_numbers():
    g = GenString()
    assert g.str_IsInteger('12') and g.str_IsInteger('-0x1f') and not g.str_IsInteger('1.5')
    assert not g.str_IsInteger('') and not g.str_IsInteger('0X1F')
    assert g.str_IsFloat('1.5') and g.str_IsFloat('1e5') and g.str_IsFloat('-2.5e-3')
    assert not g.str_IsFloat('12') and not g.str_IsFloat('1E5') and not g.str_IsFloat('1.2.3')
    assert g.str_IsNumeric('7') and not g.str_IsNumeric('seven')
    assert g.str_atoi('0x10') == 16 and g.str_atoi('-1') == 0xFFFFFFFF and g.str_atoi('12abc') == 12
    assert g.str_atof('2.5x') == 2.5
    for text, kind, value in (('12', NumType.INT, 12), ('-0x10', NumType.INT, 0),
                              ('99999999999', NumType.LONGLONG, 99999999999), ('abc', NumType.NOT_A_NUMBER, None)):
        g.str_dup(text)
        assert g.str_ToNumber() == kind
        if value is not None:
            assert g.str_GetLongLong() == value
    g.str_dup('2.5e3')
    assert g.str_ToNumber() == NumType.FLOAT and g.str_GetDouble() == 2500.0
    g.str_SetNumber(42)
    assert g.Get() == '42' and g.str_GetInt() == 42
    g.str_SetNumber(1.5)
    assert g.Get() == '1.500000'


def test_genstring_identifier_checks():
    g = GenString()
    assert g.str_IsAlphaNumericOrUnderline('_a1') and not g.str_IsAlphaNumericOrUnderline('9a')
    assert not g.str_IsAlphaNumericOrUnderline('a b')
    assert g.str_IsAllUpper('ABC') and not g.str_IsAllUpper('AB_C')
    assert g.str_HasUpperCase('aBc') and not g.str_HasUpperCase('abc')
    assert g.str_HasLowerCase('ABc') and not g.str_HasLowerCase('ABC')
    assert g.str_has_control_chars('a\tb') and not g.str_has_control_chars('a b')
    assert g.char_IsAlpha('\xe9') and g.char_IsDigit('5') and g.char_IsAlphaUnderOrDigit('_')


@pytest.mark.parametrize('value, with_decimal, without', [
    (0.0, '0.0', '0'),
    (1.0, '1.0', '1'),
    (0.5, '0.5', '0.5'),
    (0.1, '0.1', '0.1'),
    (-164.7871856689453, '-164.78719', '-164.78719'),
    (16777216.0, '16777216.0', '16777216'),
    (1e10, '1e+10', '1e+10'),
    (-33631577833472.0, '-3.3631578e+13', '-3.3631578e+13'),
    (9.477971275437026e+36, '9.477971e+36', '9.477971e+36'),
    (struct.unpack('<f', struct.pack('<f', 3.14159274))[0], '3.1415927', '3.1415927'),
])
def test_float_to_str(value, with_decimal, without):
    assert GenString().str_FloatToStr(value) == with_decimal
    assert GenString().str_FloatToStr(value, 1) == without
    # and it reads back as the very same float
    assert struct.pack('<f', float(with_decimal)) == struct.pack('<f', value)


def test_float_to_str_special():
    assert GenString().str_FloatToStr(0.25, double=True) == '0.25'
    assert GenString().str_FloatToStr(3.0, double=True) == '3.0'
    assert GenString().str_FloatToStr(Vector3(1, 2.5, -3)) == '1.0,2.5,-3.0'
    with pytest.raises(BisError, match='NAN'):
        GenString().str_FloatToStr(float('nan'))
    with pytest.raises(BisError, match='Infinity'):
        GenString().str_FloatToStr(float('inf'))
    with pytest.raises(BisError, match='exact dbl float'):
        GenString().str_FloatToStr(1.4578379919852236e-34, double=True)


def test_cstrings():
    assert CString8('abc').c_str() == 'abc'
    assert CString8().Format('%d-%s', 1, 'x') == '1-x'
    assert CStringU('C:').c_str() == 'C:\\'      # CStringU completes a bare drive
    assert CString8('C:').c_str() == 'C:'
    assert CStringU(b'bytes') == 'bytes'


# --------------------------------------------------------------------------- strings: FileString

@pytest.mark.parametrize('name, kind', [
    ('config.cpp', FileKind.CONFIG_CPP), ('P:\\ca\\x\\CONFIG.BIN', FileKind.CONFIG_BIN),
    ('texHeaders.bin', FileKind.TEXHEADERS_BIN), ('other.bin', FileKind.BIN),
    ('mission.sqm', FileKind.MISSION_SQM), ('description.ext', FileKind.DESCRIPTION_EXT),
    ('$PBOPREFIX$', FileKind.PBOPREFIX), ('$pboprefix$.txt', FileKind.PBOPREFIX), ('pboPrefix.txt', FileKind.PBOPREFIX),
    ('a\\b.paa', FileKind.PAA), ('b.PAC', FileKind.PAA), ('m.p3d', FileKind.P3D), ('w.wrp', FileKind.WRP),
    ('x.tga', FileKind.TGA_PNG), ('x.png', FileKind.TGA_PNG), ('s.sqf', FileKind.SQS_SQF), ('s.sqs', FileKind.SQS_SQF),
    ('r.rvmat', FileKind.RVMAT), ('x.rtm', FileKind.RTM), ('x.wss', FileKind.WSS), ('x.ogg', FileKind.OGG),
    ('x.wav', FileKind.WAV), ('k.bikey', FileKind.BIKEY), ('k.bisign', FileKind.BISIGN),
    ('k.biprivatekey', FileKind.BIPRIVATEKEY), ('a.pbo', FileKind.PBO), ('a.ifa', FileKind.PBO),
    ('a.xbo', FileKind.PBO), ('x.cpp', FileKind.CPP), ('x.hpp', FileKind.HPP), ('x.h', FileKind.H), ('x.c', FileKind.C),
    ('x.cfg', FileKind.CFG), ('x.txt', FileKind.TEXT), ('x.log', FileKind.TEXT), ('x.html', FileKind.XML_HTML),
    ('x.fsm', FileKind.FSM), ('x.bifsm', FileKind.BIFSM), ('x.edds', FileKind.EDDS), ('x.fsdf', FileKind.FSDF),
    ('thing.obf', FileKind.THING_OBF), ('x.bat', FileKind.BATCH), ('x.unknown', FileKind.UNKNOWN),
    ('noext', FileKind.UNKNOWN), ('dir.p3d\\', FileKind.UNKNOWN), ('', FileKind.UNKNOWN),
])
def test_fs_FileIs(name, kind):
    assert FileStringW(name).fs_FileIs() == kind
    assert FileStringW().fs_FileIs(name) == kind


def test_file_kind_values():
    # the numbers are what the rest of the pipeline switches on
    assert (FileKind.CONFIG_CPP, FileKind.CONFIG_BIN, FileKind.PAA, FileKind.P3D, FileKind.WRP) == (1, 2, 20, 21, 22)
    assert (FileKind.BIN, FileKind.TEXHEADERS_BIN, FileKind.PBO, FileKind.PBOPREFIX, FileKind.FSDF) == (30, 31, 41, 54, 80)
    assert len(FileKind) == 80


@pytest.mark.parametrize('name, drive, path, filename, noext, ext, last, rest', [
    ('C:\\a\\b.c', 'C:\\', 'C:\\a', 'b', 'C:\\a\\b', '.c', 'b.c', 'a\\b.c'),
    ('C:\\b.c', 'C:\\', 'C:\\', 'b', 'C:\\b', '.c', 'b.c', 'b.c'),
    ('dir/sub\\a.x', '', 'dir/sub', 'a', 'dir/sub\\a', '.x', 'a.x', 'dir/sub\\a.x'),
    ('\\a\\b', '', '\\a', 'b', '\\a\\b', '', 'b', 'a\\b'),
    ('a.b.c', '', '', 'a.b', 'a.b', '.c', 'a.b.c', 'a.b.c'),
    ('dir\\', '', '', '', 'dir\\', '', '', 'dir\\'),
    ('C:\\a\\b\\', 'C:\\', 'C:\\a', '', 'C:\\a\\b\\', '', '', 'a\\b\\'),
    ('a.b\\c', '', 'a.b', 'c', 'a.b\\c', '', 'c', 'a.b\\c'),
    ('..\\a\\b.c', '', '..\\a', 'b', '..\\a\\b', '.c', 'b.c', 'a\\b.c'),
    ('', '', '', '', '', '', '', ''),
])
def test_fs_Extract(name, drive, path, filename, noext, ext, last, rest):
    fs = FileStringW(name)
    assert fs.fs_ExtractDrive() == drive
    assert fs.fs_ExtractDriveAndPath() == path
    assert fs.fs_ExtractFilenameOnly() == filename
    assert fs.fs_ExtractDriveFileAndPathNoExt() == noext
    assert fs.fs_ExtractExt() == ext
    assert fs.fs_ExtractFileOrFolder() == last
    assert fs.fs_SkipRootSpec() == rest
    assert FileStringW('other').fs_Extract(ExtractPart.EXT, name) == ext
    assert fs.fs_split() == (path, filename, ext)
    assert str(fs) == name                      # extracting never changes the string


def test_fs_drive_types():
    assert str(FileStringW('c:')) == 'c:\\'     # FileStringW completes a bare drive
    assert str(FileStringA('c:')) == 'c:'
    assert FileStringW('C:\\x').fs_DriveType() == 3
    assert FileStringW('\\x').fs_DriveType() == 1
    assert FileStringW('x').fs_DriveType() == 0
    assert FileStringW('..\\x').fs_DriveType() == 4
    assert FileStringW('x:y').fs_DriveType() == -1
    with pytest.raises(BisError):
        FileStringW('\\\\server\\share').fs_DriveType()
    with pytest.raises(BisError):
        FileStringW('x:y').fs_SkipRootSpec()
    assert FileStringW('C:\\').fs_IsEmptyOrRootSpecOnly() and FileStringW('\\').fs_IsEmptyOrRootSpecOnly()
    assert not FileStringW('C:\\a').fs_IsEmptyOrRootSpecOnly()


def test_fs_extensions():
    assert FileStringW('a').fs_AddExt('paa') == 'a.paa'
    assert FileStringW('a.paa').fs_AddExt('.PAA') == 'a.paa'
    assert FileStringW('a.txt').fs_AddExt('bak') == 'a.txt.bak'
    assert FileStringW('a').fs_AddExt(None) == 'a'
    assert FileStringW('d\\a.b.c').fs_RemoveExt() == 'd\\a.b'
    assert FileStringW('d.x\\a').fs_RemoveExt() == 'd.x\\a'
    assert FileStringW('a.tga').fs_ReplaceExt('paa') == 'a.paa'
    assert FileStringW('a').fs_ReplaceExt('.paa') == 'a.paa'
    assert FileStringW('dir\\').fs_ReplaceExt('paa') == 'dir\\'
    fs = FileStringW('X\\Y.PaA')
    assert fs.fs_CompareExt('paa') and fs.fs_CompareExt('.PAA') and fs.fs_CompareExt('*.paa')
    assert not fs.fs_CompareExt('pac') and not FileStringW('noext').fs_CompareExt('')
    with pytest.raises(BisError):
        fs.fs_CompareExt('*paa')


def test_fs_compare():
    fs = FileStringW('P:\\Dir\\File.TXT')
    assert fs.fs_Compare('p:\\dir\\file.txt') and not fs.fs_Compare('p:\\dir\\file.txt', 1)
    assert not fs.fs_Compare('') and fs.Compare('P:\\Dir\\File.TXT', 1)
    assert fs.fs_CompareFilenameExtOnly('x\\file.txt') and not fs.fs_CompareFilenameExtOnly('x\\file.txt', 1)
    assert fs.fs_CompareFilenameOnly('q\\FILE.bin') and not fs.fs_CompareFilenameOnly('q\\other.txt')


def test_fs_slashes_and_joining():
    fs = FileStringW('a/b\\c/')
    assert fs.fs_GetLastSlash() == '/' and fs.fs_GetTrailingSlash() == '/'
    assert FileStringW('a\\b').fs_GetTrailingSlash() is None and FileStringW('ab').fs_GetLastSlash() is None
    assert FileStringW('a/b\\c').fs_GetLastSlash() == '\\c'
    assert fs.fs_RemoveTrailingSlash() == 'a/b\\c'
    assert fs.fs_ConvertToBackSlash() == 'a\\b\\c' and fs.fs_ConvertToForwardSlash() == 'a/b/c'
    assert FileStringW('C:\\').fs_RemoveTrailingSlash() == 'C:\\'
    assert FileStringW('\\x').fs_remove_leading_slash() == 'x'
    assert FileStringW('x').fs_prepend_slash() == '\\x' and FileStringW('/x').fs_prepend_slash() == '/x'
    assert FileStringW().fs_QuoteFile('a b') == '"a b"'
    assert fs.fs_IsSlash('/') and fs.fs_IsSlash('\\') and not fs.fs_IsSlash('x')

    join = FileStringW().fs_format_folder_and_file
    assert join('C:\\dir', 'f.x') == 'C:\\dir\\f.x'
    assert join('C:\\dir\\', '\\f.x') == 'C:\\dir\\f.x'
    assert join('dir', 'sub\\') == 'dir\\sub'
    assert join('', 'f.x') == 'f.x' and join('dir', '') == 'dir'
    with pytest.raises(BisError):
        join('dir', 'C:\\f.x')

    assert FileStringW('C:\\a\\b.c').fs_RemoveFileOrFolder() == 'C:\\a'
    assert FileStringW('C:\\a').fs_RemoveFileOrFolder() == 'C:\\'
    assert FileStringW('a').fs_RemoveFileOrFolder() == ''
    assert FileStringW('C:\\a\\b.c').fs_ReplaceFileOrFolder('new.x') == 'C:\\a\\new.x'
    assert FileStringW('a\\x*.p?d').fs_fname_has_wildchars() == '*.p?d'
    assert FileStringW('plain').fs_fname_has_wildchars() is None


@pytest.mark.parametrize('pattern, matching, failing', [
    ('*.paa', ['a.paa', 'B.PAA'], ['a.pac', 'paa']),
    ('.paa', ['a.paa'], ['a.pa']),
    ('cfg', ['a.cfg', 'cfg'], ['a.cpp']),                # a bare word is a name or an extension
    ('*.p*', ['a.paa', 'x.p3d', 'a.p'], ['a.tga']),
    ('*.*', ['anything', 'a.b'], []),
    ('config.cpp', ['config.cpp', 'configx.cpp'], ['config.bin', 'conf.cpp']),   # the name is a prefix match
    ('config.*', ['config.cpp', 'config'], ['configx.cpp']),
    ('conf*', ['config.cpp', 'conf'], ['a.conf']),
    ('foo*.tga', ['foo.tga', 'foobar.tga'], ['foo.paa', 'fo.tga']),
    ('foo.t*', ['foo.tga', 'foobar.txt'], ['foo.paa']),
])
def test_token_matching(pattern, matching, failing):
    tokens = BisTokens()
    tokens.tkn_convert_csv(pattern)
    fs = FileStringW()
    for name in matching:
        assert fs.fs_CompareTokens(tokens, name), (pattern, name)
        assert fs.fs_CompareTokens(tokens.GetFirst(), 'some\\dir\\' + name)
        assert fs.fs_CompareList([pattern], name)
    for name in failing:
        assert not fs.fs_CompareTokens(tokens, name), (pattern, name)
    assert fs.fs_CompareList([], 'anything') == 1
    assert fs.fs_CompareList('*.a\0*.b', 'x.b') == 1


def test_fs_filesystem(tmp_path):
    base = str(tmp_path)
    fs = FileStringW()
    folder = fs.fs_format_folder_and_file(base, 'one\\two\\three')
    assert fs.fs_mkdir() == 1 and fs.fs_Exists(2) == 2 and fs.fs_Exists(1) == 0 and fs.fs_FolderExists() == 2
    target = FileStringW().fs_format_folder_and_file(folder, 'note.txt')
    assert FileStringW(target).fs_write_file('h\u00e9llo\r\nworld', 1) == 1
    with open(target, 'rb') as handle:
        assert handle.read() == b'\xef\xbb\xbfh\xc3\xa9llo\r\nworld'
    assert FileStringW(target).fs_write_file('plain', 1) == 1          # pure ASCII: no BOM
    with open(target, 'rb') as handle:
        assert handle.read() == b'plain'
    note = FileStringW(target)
    assert note.fs_Exists(3) == 1 and note.fs_FileExists() == 1 and note.fs_GetFileSize() == 5
    assert FileStringW().fs_GetFileSize(target + '.missing') == -1
    assert note.fs_SetFileDate(1000000000) == 1 and note.fs_GetFileDate() == 1000000000
    assert FileStringW(target + '.missing').fs_GetFileDate() == -1
    assert FileStringW().fs_Exists(1, folder + '\\*.txt') == 1 and FileStringW().fs_Exists(1, folder + '\\*.paa') == 0

    reader = FileStringW()
    with open(target, 'wb') as handle:
        handle.write('\ufeffutf16 text'.encode('utf-16-le'))
    assert reader.fs_ReadTextFile(target) == 'utf16 text' and str(reader) == 'utf16 text'
    with open(target, 'wb') as handle:
        handle.write(b'\xfe\xff\x00a')
    assert reader.fs_ReadTextFile(target) is None
    assert reader.fs_RemoveBom(b'\xef\xbb\xbfabc') == b'abc' and reader.fs_RemoveBom(b'abc') == b'abc'

    moved = folder + '\\sub\\moved.txt'
    assert FileStringW(target).fs_rename(moved) == 1
    assert not os.path.exists(target) and os.path.isfile(moved)
    assert FileStringW().fs_rename(moved, 'back.txt') == 1             # no folder: stays next to the source
    assert os.path.isfile(folder + '\\sub\\back.txt')
    assert FileStringW().fs_unlink(folder + '\\sub\\back.txt') == 1
    assert FileStringW().fs_unlink(folder + '\\sub\\back.txt') == 1    # already gone is fine
    assert FileStringW().fs_rmdir(base + '\\one') == 1 and not os.path.exists(base + '\\one')
    assert FileStringW().fs_rmdir(base + '\\one') == 1


def test_fs_cwd_and_temp(tmp_path):
    here = os.getcwd()
    fs = FileStringW()
    try:
        assert fs.fs_push_cwd(str(tmp_path)) == 1
        assert os.path.samefile(os.getcwd(), str(tmp_path)) and os.path.samefile(str(fs), here)
        assert fs.fs_pop_cwd() == 1
        assert os.path.samefile(os.getcwd(), here)
    finally:
        os.chdir(here)
    temp = FileStringW()
    name = temp.fs_create_temp_name('tmp')
    assert name.endswith('.tmp') and not os.path.exists(name)
    assert FileStringW().fs_getcwd() == os.getcwd()
    assert os.path.isabs(FileStringW().fs_SetFullPathName('rel\\x.txt'))


def test_filetree(tmp_path):
    for name in ('b.paa', 'A.paa', 'c.txt', '.hidden', 'config.cpp'):
        (tmp_path / name).write_bytes(b'x')
    (tmp_path / 'Sub').mkdir()
    base = str(tmp_path)

    tree = FileTreeW()
    assert tree.ft_OpenDirNew(base + '\\') == 1
    assert tree.ft_entries() == [('A.paa', False), ('b.paa', False), ('c.txt', False), ('config.cpp', False),
                                 ('Sub', True)]
    assert tree.ft_GetEntry(0) == 'A.paa' and tree.ft_GetEntry(8) == 'A' and tree.ft_GetEntry(4) == base
    assert tree.ft_GetEntry(2) == base + '\\A.paa' and tree.ft_IsDir() == 0
    seen = [tree.ft_GetEntry()]
    while tree.ft_Next():
        seen.append(tree.ft_GetEntry())
    assert seen == ['A.paa', 'b.paa', 'c.txt', 'config.cpp', 'Sub']
    assert tree.ft_rewind() == 1 and tree.ft_GetEntry() == 'A.paa'

    assert tree.ft_OpenDirNew(base, '*.paa,*.cpp') == 1               # keep list; folders always listed
    assert [n for n, _ in tree.ft_entries()] == ['A.paa', 'b.paa', 'config.cpp', 'Sub']
    assert tree.ft_OpenDirNew(base, '*.paa', 1) == 1                   # reject list
    assert [n for n, _ in tree.ft_entries()] == ['c.txt', 'config.cpp', 'Sub']
    assert tree.ft_OpenDirNew(base + '\\*.txt') == 1                   # wildcard in the path
    assert [n for n, _ in tree.ft_entries()] == ['c.txt', 'Sub']
    assert tree.ft_OpenDirNew(base + '\\nowhere') == -1
    assert tree.ft_OpenDirNew(base + '\\Sub') == 0
    with pytest.raises(BisError):
        tree.ft_OpenDirNew(base, '', 1)


def test_argsource(tmp_path):
    (tmp_path / 'model.p3d').write_bytes(b'x')
    (tmp_path / 'other.txt').write_bytes(b'x')
    base = str(tmp_path)
    ags = ArgSourceW()
    assert ags.ags_type('a,b') == ArgType.CSV_LIST == 3
    assert ags.ags_type('whatever.pbo') == ArgType.PBO == 4
    assert ags.ags_type(base) == ArgType.FOLDER == 1
    assert ags.ags_type(base + '\\model.p3d', ['p3d']) == ArgType.FILE_WITH_EXT == 0
    assert ags.ags_type(base + '\\model', 'paa\0p3d') == ArgType.FILE_WITH_EXT
    assert ags.ags_type(base + '\\other.txt', ['p3d']) == ArgType.OTHER_FILE == 2
    assert ags.ags_type(base + '\\missing.p3d', ['p3d']) == ArgType.NOT_FOUND == -1
    assert ags.ags_type(base + '\\missing') == ArgType.NOT_FOUND


def test_rename_package(tmp_path, capsys):
    src = tmp_path / 'thing.cpp'
    src.write_bytes(b'source')
    base = str(tmp_path)
    rnp = RenamePackageW()
    assert rnp.rnp_BuildOutputs(RenamePackageW.BACKUP_INSERT_BAK, base + '\\thing', 'cpp', None, 'bin') == 1
    assert rnp.rnp_GetFileName(0) == base + '\\thing.cpp'
    assert rnp.rnp_GetFileName(1) == base + '\\thing.bin'
    assert rnp.rnp_GetFileName(3) == base + '\\thing.new.bin'
    with pytest.raises(BisError):
        rnp.rnp_GetFileName(4)
    with open(rnp.rnp_GetFileName(3), 'wb') as handle:
        handle.write(b'first')
    assert rnp.rnp_CloseOutputs(0) == 0
    assert (tmp_path / 'thing.bin').read_bytes() == b'first'

    assert rnp.rnp_BuildOutputs(RenamePackageW.BACKUP_INSERT_BAK, base + '\\thing.cpp', None, None, 'bin') == 1
    assert rnp.rnp_GetFileName(2) == base + '\\thing.bak.bin'
    with open(rnp.rnp_GetFileName(3), 'wb') as handle:
        handle.write(b'second')
    assert rnp.rnp_CloseOutputs(0) == 0
    assert (tmp_path / 'thing.bin').read_bytes() == b'second'
    assert (tmp_path / 'thing.bak.bin').read_bytes() == b'first'
    assert "Preserving 'thing.bin' as 'thing.bak.bin'" in capsys.readouterr().out

    assert rnp.rnp_BuildOutputs(0, base + '\\thing.cpp', None, None, 'bin') == 1
    with open(rnp.rnp_GetFileName(3), 'wb') as handle:
        handle.write(b'junk')
    assert rnp.rnp_CloseOutputs(7) == 7                               # an error: output untouched
    assert (tmp_path / 'thing.bin').read_bytes() == b'second' and not (tmp_path / 'thing.new.bin').exists()
    assert rnp.rnp_BuildOutputs(0, base + '\\absent', 'cpp') == 0
    assert rnp.rnp_BuildOutputs(0, base + '\\noext') == 0


# --------------------------------------------------------------------------- chains

def test_chains():
    chain = Chains()
    a, b, c, d = Chain(), Chain(), Chain(), Chain()
    assert chain.first() is None and chain.last_child() is None and chain.get_count() == 0
    chain.AddChain(a)
    chain.AddChain(c)
    chain.InsertChain(b, a)          # after a
    chain.InsertChain(d, None)       # at the head
    assert list(chain) == [d, a, b, c] and len(chain) == 4
    assert chain.first() is d and chain.last_child() is c and chain.GetChain(2) is b and chain.GetChain(9) is None
    assert a.next_sibling() is b and a.previous_sibling() is d and d.previous_sibling() is None
    assert b.first_sibling() is d and b.last_sibling() is c
    assert chain.DeleteChainRetNext(a) is b
    assert chain.DeleteChain(c) and not chain.DeleteChain(c)
    assert list(chain) == [d, b] and d.next_sibling() is b and b.next_sibling() is None
    assert chain.release(d) and chain.first() is b
    chain.DeleteAllChain()
    assert chain.get_count() == 0 and chain.AddChain(None) is None


def test_tokens_add_find():
    tokens = BisTokens()
    assert tokens.IsEmpty()
    assert tokens.tkn_add('  Alpha ') == 1
    assert tokens.tkn_add('ALPHA') == 0                                # case-insensitive duplicate
    assert tokens.tkn_add('ALPHA', chains.TokenAdd.CASE_SENSITIVE) == 1
    assert tokens.tkn_add('MiXed', chains.TokenAdd.LOWER) == 1
    assert tokens.tkn_list() == ['Alpha', 'ALPHA', 'mixed']
    assert tokens.tkn_find('alpha').name == 'Alpha' and tokens.tkn_find('alpha', 1) is None
    assert tokens.tkn_find_index('MIXED') == 2 and tokens.tkn_find_index('nope') == -1
    assert 'mixed' in tokens and isinstance(tokens.GetFirst(), BisToken)
    other = BisTokens()
    other.tkn_add(tokens)
    assert other.tkn_list() == tokens.tkn_list()
    other.tkn_make_lower()
    assert other.tkn_list() == ['alpha', 'alpha', 'mixed']
    tokens.Clear()
    assert tokens.IsEmpty() and tokens.GetFirst() is None


def test_tokens_convert(tmp_path):
    tokens = BisTokens()
    first = tokens.tkn_convert_csv(' *.paa , wss,OGG ,model.cfg,jpg')
    assert first.name == '*.paa'
    assert tokens.tkn_list() == ['*.paa', '.wss', '.ogg', 'model.cfg', '.jpg']    # bare media extensions get a dot
    assert tokens.tkn_convert_csv('a,,b,') .name == 'a' and tokens.tkn_list() == ['a', '', 'b']
    assert tokens.tkn_convert_csv('') is None and tokens.tkn_convert_csv(None) is None and tokens.IsEmpty()
    tokens.tkn_convert_cat('*.a\0 *.b \0*.a\0\0ignored')
    assert tokens.tkn_list() == ['*.a', '*.b']
    tokens.tkn_convert_cat(['x', 'y'])
    assert tokens.tkn_list() == ['x', 'y']
    listing = tmp_path / 'exclude.lst'
    listing.write_bytes(b'\xef\xbb\xbf*.tga, *.png,paa')
    tokens.tkn_convert_csv(str(listing))                               # an existing file is read as the list
    assert tokens.tkn_list() == ['*.tga', '*.png', '.paa']


def test_tokens_sort():
    tokens = BisTokens()
    tokens.tkn_convert_csv('pear,Apple,fig,banana,apple,kiwi')
    tokens.tkn_sort(chains.TokenSort.ASCENDING)
    assert tokens.tkn_list() == ['Apple', 'banana', 'fig', 'kiwi', 'pear']        # strcmp order, duplicate dropped
    tokens.tkn_sort(chains.TokenSort.DESCENDING)
    assert tokens.tkn_list() == ['pear', 'kiwi', 'fig', 'banana', 'Apple']
    tokens.tkn_sort(chains.TokenSort.LONGEST_FIRST)
    assert tokens.tkn_list() == ['banana', 'Apple', 'pear', 'kiwi', 'fig']


def test_token_pairs(capsys):
    pairs = TokenPairs()
    assert pairs.tkn_add('Name', ' value ').value == 'value'
    assert pairs.tkn_add('NAME', 'other') is None
    assert pairs.tkn_find_value('name') == 'value' and pairs.tkn_find_value('nope') is None
    assert pairs.tkn_replace('name', 'changed').value == 'changed'
    assert pairs.tkn_replace('new', '1').name == 'new'
    assert pairs.tkn_list() == [('Name', 'changed'), ('new', '1')] and pairs.tkn_dict()['new'] == '1'

    pairs = TokenPairs()
    for line, result in (('a=b', 1), (' c\t=\t"d e";', 0), ('"q n" = "q v"', 1), ('k v', 1), ('p=1;', 1),
                         ('', 1), ('# comment', 1), ('x=', -1), ('lonely', 0), ('x="open', 0), ('A=B', 1),
                         ('a=other', 0)):
        assert pairs.tkn_add_token_equals(line) == result, line
    assert pairs.tkn_list() == [('a', 'b'), ('q n', 'q v'), ('k', 'v'), ('p', '1')]
    assert "attempt to change tokenlist 'a' value" in capsys.readouterr().err
    pairs.tkn_sort(0)
    assert [n for n, _ in pairs.tkn_list()] == ['a', 'k', 'p', 'q n']
    copy = TokenPairs()
    copy.tkn_add(pairs)
    assert copy.tkn_list() == pairs.tkn_list() and isinstance(copy.GetFirst(), TokenPair)


def test_ulongpair():
    pair = uLongPair(3)
    assert tuple(pair) == (3, 3)
    pair = uLongPair(10, 20)
    pair += 5
    pair -= uLongPair(1, 2)
    pair *= 2
    assert pair == (28, 46)
    pair /= 4
    pair <<= 2
    pair >>= 1
    assert pair == uLongPair(14, 22)
    pair -= 15
    assert pair.first == 0xFFFFFFFF and pair.second == 7           # 32 bit wrap-around


# --------------------------------------------------------------------------- math3d

def test_vectors():
    v = Vector3(1, 2, 3)
    assert tuple(v + Vector3(1, 1, 1)) == (2, 3, 4) and tuple(v - v) == (0, 0, 0) and tuple(-v) == (-1, -2, -3)
    assert tuple(v * 2) == (2, 4, 6) and tuple(v / 2) == (0.5, 1, 1.5)
    v += Vector3(1, 1, 1)
    v -= 1
    v *= 3
    v /= 3
    assert v == Vector3(1, 2, 3) and v != Vector3(1, 2, 4) and not v.IsZero() and Vector3().IsZero()
    assert Vector3.unpack(v.pack()) == v and len(v.pack()) == 12
    assert Vector3(5, 0, 5) == 5.0 and not Vector3(0, 0, 0) == 0.0      # against a number: non-zero and equal to x and z
    assert tuple(Vector3().set(7)) == (7, 7, 7)
    q = Vector4(1, 2, 3, 4)
    assert tuple(q + q) == (2, 4, 6, 8) and tuple(q * 0.5) == (0.5, 1, 1.5, 2) and Vector4().IsZero()
    assert Vector4.unpack(q.pack()) == q and len(q.pack()) == 16


def test_matrix():
    m = Matrix4()
    assert m.pack() == struct.pack('<12f', 1, 0, 0, 0, 1, 0, 0, 0, 1, 0, 0, 0)
    m.mtx4_SetPosition(10, 20, 30)
    assert m.mtx4_GetPosition() == Vector3(10, 20, 30) and m[3].y == 20
    m.SetDirectionInDegrees(90, 2.0)
    assert m.mtx4_GetScale() == pytest.approx(2.0)
    assert m.GetDirectionInDegrees() == pytest.approx(90.0)
    assert m[1] == Vector3(0, 1, 0)                                     # the up row is left alone
    unit = Matrix4()
    unit.mtx4_SetOrientation(math.radians(135))
    assert unit.mtx4_GetOrientation() == pytest.approx(math.radians(135))

    seq = Matrix4(Vector3(1, 2, 3), Vector3(4, 5, 6), Vector3(7, 8, 9), Vector3(10, 11, 12))
    row = seq.copy().mtx_Convert2Row()
    assert row._floats() == [1, 5, 9, 2, 6, 10, 3, 7, 11, 4, 8, 12]
    assert row.mtx_Convert2Column() == seq

    move = Matrix4()
    move.mtx4_SetPosition(1, 2, 3)
    composed = seq.copy()
    composed *= move
    assert composed._floats() == [1, 2, 3, 4, 5, 6, 7, 8, 9, 11, 13, 15]
    identity = seq.copy()
    identity *= Matrix4()
    assert identity == seq


# --------------------------------------------------------------------------- fileio

def test_io_write_then_read(tmp_path):
    path = str(tmp_path / 'data')
    out = BisFileIO()
    assert out.io_WriteActive() == 0
    assert out.io_CreateFile(path, 'bin') == 1 and out.io_WriteActive() == 1
    assert out.io_CreateFile(path, 'bin') == 0                          # one output at a time
    assert out.io_GetOpenedFileName() == path + '.bin' and out.io_GetOpenedFileName(ExtractPart.EXT) == '.bin'
    out.io_WriteMimeAndVersion('OPRW', 25)
    out.io_WriteByte(0xAB)
    out.io_WriteShort(-2)
    out.io_WriteUshort(0xFFFE)
    out.io_WriteTriByte(0x123456)
    out.io_WriteLong(-5)
    out.io_WriteUlong(0xDEADBEEF)
    out.io_WriteLongRev(0x01020304)
    out.io_WriteLongLong(-7)
    out.io_WriteFloat(1.5)
    out.io_WriteDouble(2.25)
    out.io_WriteUlongPair(uLongPair(1, 2))
    out.io_WriteAsciiz('caf\u00e9')
    out.io_WriteAsciiz('bare', 1)
    out.io_WriteAsciiz('sized', 2)
    out.io_WriteAsciiz('', 1)
    out.io_WriteVectors([Vector3(1, 2, 3), Vector3(4, 5, 6)], 2)
    out.io_WriteQnion(Vector4(1, 2, 3, 4), 1)
    out.io_WriteMatrix4(Matrix4())
    out.io_WriteBlock(b'\x01\x02\x03\x04\x05\x06', 2, 3)
    out.io_write(True)
    out.io_write(7)
    out.io_write(0.5)
    out.io_write(9, 'int64')
    out.io_write(9, 'uint64')                                           # 4 bytes
    out.io_write(uLongPair(5, 6))
    assert out.io_GetCurrentOffset(1) == len(out.io_GetOutData())
    assert out.io_MoveTo(0, 1) > 0 and out.io_ReadOutBlock(4) == b'OPRW'
    out.io_Close()
    assert out.io_WriteActive() == 0 and out.io_GetOpenedFileName() == ''
    with pytest.raises(BisError) as err:
        out.io_WriteLong(1)
    assert err.value.code == GenericErrors.CANNOT_WRITE

    io = BisFileIO()
    assert io.io_LoadFile1(path, 'bin') == 1 and io.io_ReadActive() == 1
    assert io.io_GetFileSize() == os.path.getsize(path + '.bin') and io.io_GetOpenedFiledate() > 0
    assert io.io_peek() == ord('O')
    assert io.io_ReadMime() == 'OPRW' and io.io_ReadLong() == 25
    assert io.io_ReadByte() == 0xAB and io.io_ReadShort() == -2 and io.io_ReadUshort() == 0xFFFE
    assert io.io_ReadTriByte() == 0x123456 and io.io_ReadLong() == -5 and io.io_ReadUlong() == 0xDEADBEEF
    assert io.io_ReadLongRev() == 0x01020304 and io.io_ReadLongLong() == -7
    assert io.io_ReadFloat() == 1.5 and io.io_ReadDouble() == 2.25
    assert io.io_ReadUlongPair() == (1, 2)
    assert io.io_ReadAsciiz() == 'caf\u00e9'
    assert io.io_ReadBlock(4) == b'bare'
    assert io.io_ReadLong() == 5 and io.io_GetAddressAndUpdate(5) == b'sized'
    assert io.io_ReadVectors(2) == [Vector3(1, 2, 3), Vector3(4, 5, 6)]
    assert io.io_ReadQnion(1)[0] == Vector4(1, 2, 3, 4)
    assert io.io_ReadMatrix4() == Matrix4()
    start = io.io_GetCurrentOffset()
    assert bytes(io.io_GetAddress()[:2]) == b'\x01\x02'
    assert io.io_ReadBlock(2, 3) == b'\x01\x02\x03\x04\x05\x06' and io.io_BytesUsed(start) == 6
    assert io.io_read(bool) is True and io.io_read(int) == 7 and io.io_read(float, 'half') == 0.5
    assert io.io_read('int64') == 9 and io.io_read('uint') == 9 and io.io_read(uLongPair) == (5, 6)
    assert io.io_eof() == 1 and io.io_RemainingBytes() == 0
    with pytest.raises(BisError) as err:
        io.io_ReadByte()
    assert err.value.code == GenericErrors.PREMATURE_EOF
    assert io.io_Rewind() == io.io_GetFileSize() and io.io_GetCurrentOffset() == 0
    io.io_AddOffset(4)
    io.io_SetAddress(8)
    assert io.io_GetCurrentOffset() == 8 and io.io_MoveTo(2) == 8
    with pytest.raises(BisError):
        io.io_MoveTo(io.io_GetFileSize() + 1)
    io.io_Close()
    assert io.io_ReadActive() == 0
    assert io.io_LoadFile1(path + '.missing') == 0 and io.io_LoadFile1('') == 0


def test_io_buffers_and_unions():
    out = BisFileIO()
    assert out.io_CreateBuffer('mem.bin') == 1
    f = BisFunion(1.0)
    assert f.GetInt() == 0x3F800000 and f.Write(out) == 0x3F800000
    d = BisDunion(1.0)
    assert d.GetInt() == 0x3FF0000000000000
    d.Write(out)
    GenString('sized').str_rw_sized_string(False, out, 0)
    GenString('asciiz').str_rw_sized_string(False, out, 1)
    GenString('fixed').str_WriteString(out, 8)
    FileStringW('a\\b.c').rw(False, out)
    Vector3(1, 2, 3).rw(False, out)
    Vector4(1, 2, 3, 4).rw(False, out, False)
    seq = Matrix4(Vector3(1, 2, 3), Vector3(4, 5, 6), Vector3(7, 8, 9), Vector3(10, 11, 12))
    seq.copy().rw(False, out, True)
    data = out.io_GetOutData()
    out.io_Close()

    io = BisFileIO()
    io.io_LoadBuffer(data, 'mem.bin')
    f2, d2 = BisFunion(), BisDunion()
    f2.Read(io)
    d2.Read(io)
    assert f2.GetFloat() == 1.0 and d2.GetDouble() == 1.0
    g = GenString()
    assert g.str_rw_sized_string(True, io, 0) == 'sized'
    assert g.str_rw_sized_string(True, io, 1) == 'asciiz'
    assert g.str_Read(io, 8) == 'fixed'
    name = FileStringW()
    name.rw(True, io)
    assert str(name) == 'a\\b.c'
    assert Vector3().rw(True, io, 'position') == Vector3(1, 2, 3)
    assert Vector4().rw(True, io, False) == Vector4(1, 2, 3, 0)
    assert Matrix4().rw(True, io, True) == seq
    assert io.io_eof()

    assert BisFunion().IsFaulty(1.0) == 0 and BisFunion().IsFaulty(float('nan')) == 1
    assert BisFunion().IsFaulty(float('inf')) == 2 and BisFunion(1).IsFaulty() == -1      # a denormal
    assert BisFunion().Set(0x40000000) == 2.0 and BisFunion().Set(-2.0) == -0x40000000
    assert BisDunion(float('nan')).IsFaulty() == 1 and BisDunion(float('-inf')).IsFaulty() == 2


def test_io_text_loading(tmp_path):
    io = BisFileIO()
    utf8 = tmp_path / 'bom.txt'
    utf8.write_bytes(b'\xef\xbb\xbfclass x {};')
    assert io.io_read_file(str(utf8)) == b'class x {};'
    utf16 = tmp_path / 'wide.txt'
    utf16.write_bytes('\ufeffh\u00e9llo'.encode('utf-16-le'))
    assert io.io_read_file(str(utf16)) == 'h\u00e9llo'.encode('utf-8')
    be = tmp_path / 'be.txt'
    be.write_bytes(b'\xfe\xff\x00a\x00b')
    assert io.io_read_file(str(be)) is None and io.io_LoadFile1(str(be)) == 0
    binary = tmp_path / 'raw.bin'
    binary.write_bytes(b'\xef\xbb\xbf\x00\x01\x02\x03')
    assert io.io_read_file(str(binary)) == b'\xef\xbb\xbf\x00\x01\x02\x03'        # binary data is left alone
    assert io.io_read_file(str(tmp_path / 'nope')) is None

    assert io.io_write_file(str(tmp_path / 'w.bin'), b'abcdef', 4) == 1
    assert (tmp_path / 'w.bin').read_bytes() == b'abcd'
    assert io.io_write_file(str(tmp_path / 'w.txt'), 'h\u00e9', 1) == 1
    assert (tmp_path / 'w.txt').read_bytes() == b'\xef\xbb\xbfh\xc3\xa9'

    rap = tmp_path / 'config.bin'
    rap.write_bytes(b'\0raP\0\0\0\0')
    assert io.io_FileIsRaPified(str(rap)) == 1 and io.io_FileIsRaPified(str(utf8)) == 0
    assert io.io_FileIsRaPified(str(tmp_path / 'nope')) == -1

    class Entry:
        timestamp = 1234

        def pbe_GetData(self):
            return b'\0raP entry data'
    assert io.io_FileIsRaPified(Entry()) == 1
    assert io.io_LoadFile1('inside\\pbo', 'bin', 0, Entry()) == 1
    assert io.io_GetOpenedFileName() == 'inside\\pbo.bin' and io.io_GetFileSize() == 15
    assert io.io_GetOpenedFiledate() == 1234


def test_io_messages(capsys):
    io = BisFileIO()
    io.io_callback('dropped %d', 1)                                     # no stdio callback: nowhere
    io.io_callbackerr('to stderr %s\r\n', 'x')
    assert capsys.readouterr().err == 'to stderr x\n'
    out, err = [], []
    io.io_SetStdioCallBack(lambda text: out.append(text) or True)
    io.io_callbackerr('shared %d', 1)                                   # errors follow stdio until told otherwise
    io.io_SetErrCallBack(lambda text: err.append(text) or True)
    io.io_callback('progress %s\n', 'ok')
    io.io_set_msg_indent(1, 'section %d\n', 2)
    assert out == ['shared 1', 'progress ok\n', 'section 2\n']
    io.io_set_opened_filename('some\\file', 'p3d')
    assert io.io_msg_warning_only('odd %d', 3) == 0
    assert err == ['\nwarning only' 'some\\file.p3d:odd 3\n']
    with pytest.raises(BisError) as raised:
        io.io_throw(3, 'bad %s\n', 'file')
    assert raised.value.code == 3 and err[-1] == 'bad file\n'
    io.io_throw(0, 'just a message')                                    # code 0 does not raise
    assert io.io_get_current_callback() is not None and io.io_get_current_callbackerr() is not None

    with pytest.raises(BisError, match='pos is not a float'):
        io.io_test_val(float('nan'), 'pos')
    with pytest.raises(BisError, match='flag is not a bool'):
        io.io_test_val(2, 'flag')
    io.io_test_val(1, 'flag')
    io.io_test_val(float('nan'), None)                                  # unnamed values are not checked
    with pytest.raises(BisError):
        io.io_test_val(Vector3(0, float('inf'), 0), 'vec')

    banner = io.io_Banner(None, 'config.cpp', -1)
    assert banner.startswith('/' * 68 + '\r\n//config.cpp\r\n')
    assert "//Produced from %s's Dos Tools Dll version 10.21\r\n" % brand.BANNER_NAME in banner
    g = GenString()
    dated = io.io_Banner(g, 'x', 0)
    assert "'file' last modified on " in dated and g.Get() == dated
    assert len(io.io_time_to_str(0)) == 24 and io.io_time_to_str(0, '%Y' * 10) == 'now date error'


def test_io_warnings_and_errors():
    dll = BisDLL()
    flags = dll.dll_get_warnings_and_errors()
    flags.set_hard_defaults()
    io = BisFileIO(dll)
    assert io.io_GetDllParent() is dll
    seen = []
    io.io_SetErrCallBack(lambda text: seen.append(text) or True)
    io.io_set_opened_filename('x.p3d')
    io.io_show_warning_or_error(WarnFlags.LOD_PROPERTIES, 'lod %d', 1)   # a warning by default
    assert seen == ['\n***warning***x.p3d:lod 1\n']
    flags.clr_warning_flag(WarnFlags.LOD_PROPERTIES)
    io.io_show_warning_or_error(WarnFlags.LOD_PROPERTIES, 'silenced')
    assert len(seen) == 1
    with pytest.raises(BisError) as raised:                               # an error by default
        io.io_show_warning_or_error(WarnFlags.BAD_SHA, 'Bad Sha')
    assert raised.value.code == GenericErrors.ERRORS_DETECTED
    assert seen[-1] == 'this warning is set as an error\n'

    io.io_add_common_error(2)
    io.io_add_common_error(1)
    assert io.io_has_common_error() == 3
    io.io_add_common_error(0)
    assert io.io_has_common_error() == 0
    assert io.io_set_options(0x30) == 0x30 and io.io_get_options(0x10) == 0x10 and io.io_get_options() == 0x30
    io.io_set_opened_filename('\\A3\\data_f\\x.p3d')
    assert io.io_bis_folder(0x10) == 1 and io.io_bis_folder(0x40) == 0
    io.io_set_opened_filename('mymod\\x.p3d')
    assert io.io_bis_folder(0x10) == 0
    assert 3 <= io.io_random(3, 9) < 9


def test_io_compare_and_folders(tmp_path, capsys):
    a, b, c = BisFileIO(), BisFileIO(), BisFileIO()
    a.io_LoadBuffer(b'same data here')
    b.io_LoadBuffer(b'same data here')
    c.io_LoadBuffer(b'same dAta here')
    assert a.io_FileCompare(b, 1) == 1 and a.io_FileCompare(c, 0) == 1
    messages = []
    a.io_SetErrCallBack(lambda text: messages.append(text) or True)
    assert a.io_FileCompare(c, 1) == 0 and 'offset 6 (0x6)\n' in messages
    c.io_LoadBuffer(b'short')
    assert a.io_FileCompare(c, 1) == 0 and 'Original is larger by 9 bytes' in messages[-1]
    capsys.readouterr()

    io = BisFileIO()
    src, dst = str(tmp_path / 'src'), str(tmp_path / 'dst')
    assert io.io_mkdir(src + '\\deep\\er') == 1
    (tmp_path / 'src' / 'deep' / 'f.txt').write_bytes(b'x')
    assert io.io_copy_make_folders(src, dst) == 1 and (tmp_path / 'dst' / 'deep' / 'f.txt').read_bytes() == b'x'
    assert io.io_rmdir(dst) == 1 and not os.path.exists(dst)
    assert io.io_GetFileDate(src + '\\deep\\f.txt') > 0 and io.io_GetFileDate(src + '\\nope') == -1
    assert io.io_system('exit %d', 3) == 3
    log = str(tmp_path / 'log.txt')
    assert io.io_system(1, log, 'echo %s', 'hello') == 0
    with open(log) as handle:
        assert handle.read().strip() == 'hello'


def test_io_missing_texture(tmp_path, monkeypatch):
    if os.name != 'nt':
        pytest.skip('names are rooted on the current drive')
    monkeypatch.chdir(tmp_path)
    rel = os.path.splitdrive(str(tmp_path))[1].lstrip('\\')
    (tmp_path / 'have.paa').write_bytes(b'x')
    (tmp_path / 'source.tga').write_bytes(b'x')
    (tmp_path / 'made.paa').write_bytes(b'x')
    io = BisFileIO()
    assert io.io_missing_texture_file(rel + '\\have.paa') == 0
    assert io.io_missing_texture_file(rel + '\\source.paa') == 0        # a .tga source will do
    assert io.io_missing_texture_file(rel + '\\made.png') == 0          # and a .paa for an image
    assert io.io_missing_texture_file(rel + '\\gone.paa') == 1
    assert io.io_missing_texture_file(rel + '\\gone.rvmat') == 1


def test_dostimer(capsys):
    timer = DosTimer()
    assert 0 <= timer.DiffTime() <= 1
    timer.PrintTimeDiff()
    timer.PrintTimeStartDate()
    err = capsys.readouterr().err
    assert 'Elapsed: 0 secs\n' in err or 'Elapsed: 1 secs\n' in err
    assert 'start time:' in err


# --------------------------------------------------------------------------- bisdll

def test_warning_flags(tmp_path):
    flags = warn_and_error_class()                                     # no file yet: the hard defaults
    assert flags.get_warning_flag_defaults() == 0x23F3FF65 == 603193189
    assert flags.get_error_flag_defaults() == 0x100BE560 == 269215072
    assert flags.get_warnings_errors_or_both(WarnSelect.WARNINGS) == 0x23F3FF65
    assert flags.get_warnings_errors_or_both(WarnSelect.ERRORS) == 0x100BE560
    assert flags.get_warnings_errors_or_both(WarnSelect.BOTH) == 0x23F3FF65 | 0x100BE560
    assert flags.get_warnings_errors_or_both(0) == 0
    flags.clr_warning_flag(WarnFlags.MACRO_TRAILING_SEMICOLON)
    flags.set_warning_flag(WarnFlags.UPPER_CASE_RESERVED)
    flags.set_error_flag(WarnFlags.TOWN_NAMES)
    flags.clr_error_flag(WarnFlags.BAD_SHA)
    warnings = (0x23F3FF65 & ~1) | 0x4000000
    errors = (0x100BE560 | 0x8000000) & ~0x8000
    assert flags.get_warnings_errors_or_both(1) == warnings and flags.get_warnings_errors_or_both(2) == errors
    assert warn_and_error_class().get_warnings_errors_or_both(2) == 0x100BE560   # one object's changes are its own

    assert flags.rw_warning_and_error_flags(False) is True             # put in force for the process
    assert not (tmp_path / 'appdata' / 'BisBox').exists()              # never a flags file
    again = warn_and_error_class()
    assert again.get_warnings_errors_or_both(1) == warnings and again.get_warnings_errors_or_both(2) == errors
    again.set_hard_defaults()
    assert again.get_warnings_errors_or_both(2) == 0x100BE560
    assert again.rw_warning_and_error_flags(True) is True and again.get_warnings_errors_or_both(2) == errors
    assert WarnFlags.BAD_SHA == 0x8000 and WarnFlags.PREFIX_DEPRECATED == 0x40000


def test_warning_flags_come_from_the_config(tmp_path, monkeypatch):
    from bisbox import config as bbconfig
    monkeypatch.setenv('XDG_CONFIG_HOME', str(tmp_path))
    (tmp_path / 'bisbox').mkdir()
    (tmp_path / 'bisbox' / 'config.toml').write_text('[warnings]\ncutscenes = "off"\nbad_sha = "warn"\n')
    bbconfig.set_active_warnings(None)
    flags = BisDLL().dll_get_warnings_and_errors()                     # the user file, read on first use
    assert not flags.get_warnings_errors_or_both(3) & WarnFlags.CUTSCENES_EXIST
    assert flags.get_warnings_errors_or_both(1) & WarnFlags.BAD_SHA
    assert not flags.get_warnings_errors_or_both(2) & WarnFlags.BAD_SHA
    bbconfig.set_active_warnings({'cutscenes': 'error'})               # what a tool does at start-up
    assert warn_and_error_class().get_warnings_errors_or_both(2) & WarnFlags.CUTSCENES_EXIST


def test_bistools(tmp_path):
    def touch(*parts):
        path = tmp_path.joinpath(*parts)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(b'')
        return str(path)

    a3 = str(tmp_path / 'A3Tools')
    dz = str(tmp_path / 'DayZ Tools')
    a2 = str(tmp_path / 'BIS')
    touch('A3Tools', 'Binarize', 'binarize.exe')
    touch('A3Tools', 'Binarize', 'binarize_x64.exe')
    touch('A3Tools', 'DSSignFile', 'DSSignFile.exe')
    touch('A3Tools', 'FileBank', 'FileBank.exe')
    touch('DayZ Tools', 'bin', 'binarize', 'binarize.exe')
    touch('DayZ Tools', 'bin', 'ImageToPAA', 'ImageToPAA.exe')
    touch('BIS', 'Binarize', 'binarize.exe')
    touch('BIS', 'dsSign', 'dsSignFile.exe')
    touch('BIS', 'dsSign', 'DSCreateKey.exe')
    touch('BIS', 'TexView', 'Pal2Pace.exe')
    rapify = touch('BisBox', 'Rapify.exe')
    registry = {
        ('HKLM', 'Software\\Wow6432Node\\BiStudio\\Binarize', 'path'): a2 + '\\Binarize',     # 32 bit fallback
        ('HKLM', 'Software\\Wow6432Node\\BiStudio\\Binarize', 'exe'): 'binarize.exe',
        ('HKLM', 'Software\\BiStudio\\dsSignFile', 'path'): a2 + '\\dsSign',
        ('HKLM', 'Software\\BiStudio\\dsSignFile', 'exe'): 'dsSignFile.exe',
        ('HKLM', 'Software\\BiStudio\\TextureConvert', 'main'): a2 + '\\TexView',
        ('HKLM', 'Software\\Bohemia Interactive\\ArmA 3', 'main'): 'somewhere',
        ('HKCU', 'Software\\Bohemia Interactive\\Binarize', 'path'): a3 + '\\Binarize',
        ('HKCU', 'Software\\Bohemia Interactive\\Binarize', 'exe'): 'binarize.exe',
        ('HKCU', 'Software\\Bohemia Interactive\\DSSignfile', 'path'): a3 + '\\DSSignFile',
        ('HKCU', 'Software\\Bohemia Interactive\\DSSignfile', 'exe'): 'DSSignFile.exe',
        ('HKCU', 'Software\\Bohemia Interactive\\dscreatekey', 'path'): a3 + '\\DSSignFile',
        ('HKCU', 'Software\\Bohemia Interactive\\dscreatekey', 'exe'): 'dsCreateKey.exe',  # not on disk
        ('HKCU', 'Software\\Bohemia Interactive\\FileBank', 'path'): a3 + '\\FileBank',
        ('HKCU', 'Software\\Bohemia Interactive\\FileBank', 'exe'): 'FileBank.exe',
        ('HKCU', 'Software\\Bohemia Interactive\\Dayz Tools', 'path'): dz,
        ('HKCU', 'Software\\BisBox\\rapify', 'exe'): rapify,
        ('HKCU', 'Software\\BisBox\\rapify', 'version'): 11956,
        ('HKCU', 'Software\\BisBox\\makepbo', 'version'): 0xFFFFFFFF,
    }
    calls = []

    def read(hive, subkey, value):
        calls.append((hive, subkey, value))
        return registry.get((hive, subkey, value))

    tools = BisTools(read)
    q = '"%s"'
    assert tools.bt_get_exe_path(BisToolIndex.BINARIZE) == q % (a2 + '\\Binarize\\binarize.exe')
    assert tools.bt_get_exe_path(BisToolIndex.DSSIGNFILE) == q % (a2 + '\\dsSign\\dsSignFile.exe')
    assert tools.bt_get_exe_path(BisToolIndex.DSCREATEKEY) == q % (a2 + '\\dsSign\\DSCreateKey.exe')
    assert tools.bt_get_exe_path(BisToolIndex.PAL2PACE) == q % (a2 + '\\TexView\\Pal2Pace.exe')
    assert tools.bt_get_exe_path(BisToolIndex.BINARIZE_X64) == ''                       # Arma 3 only
    A3 = BisToolGame.ARMA3
    assert tools.bt_get_exe_path(BisToolIndex.BINARIZE | A3) == q % (a3 + '\\Binarize\\binarize.exe')
    assert tools.bt_get_exe_path(BisToolIndex.BINARIZE_X64 | A3) == q % (a3 + '\\Binarize\\binarize_x64.exe')
    assert tools.bt_get_exe_path(BisToolIndex.DSSIGNFILE | A3) == q % (a3 + '\\DSSignFile\\DSSignFile.exe')
    assert tools.bt_get_exe_path(BisToolIndex.DSCREATEKEY | A3) == ''
    assert tools.bt_get_exe_path(BisToolIndex.IMAGETOPAA | A3) == ''
    assert tools.bt_get_exe_path(BisToolIndex.EXCLUDE_LST | A3) == q % (a3 + '\\FileBank\\exclude.lst')
    DZ = BisToolGame.DAYZ
    assert tools.bt_get_exe_path(BisToolIndex.BINARIZE | DZ) == q % (dz + '\\bin\\binarize\\binarize.exe')
    assert tools.bt_get_exe_path(BisToolIndex.IMAGETOPAA | DZ) == q % (dz + '\\bin\\ImageToPAA\\ImageToPAA.exe')
    assert tools.bt_get_exe_path(BisToolIndex.DSSIGNFILE | DZ) == ''
    assert tools.bt_get_exe_path(BisToolIndex.RAPIFY) == rapify
    assert tools.bt_get_exe_path(BisToolIndex.MAKEPBO) == '' and tools.bt_get_exe_path(99) == ''
    assert tools.bt_get_exe_version(BisToolIndex.RAPIFY) == 11956
    assert tools.bt_get_exe_version(BisToolIndex.MAKEPBO) == 0 and tools.bt_get_exe_version(0) == 0
    assert tools.bt_missing() is True
    count = len(calls)
    tools.bt_get_exe_path(0)
    assert len(calls) == count                                          # located once only
    assert BisTools(lambda *a: None).bt_get_exe_path(0x4000) == ''


def test_bisdll(monkeypatch):
    dll = BisDLL()
    assert dll.dll_GetVersion() == 10.21 and dll.dll_GetVersionStr() == '10.21'
    assert dll.is_subscriber() is True
    assert isinstance(dll.dll_get_warnings_and_errors(), warn_and_error_class)
    assert dll.dll_get_warnings_and_errors() is dll.dll_get_warnings_and_errors()
    assert dll.dll_GetBisTools() is dll.dll_GetBisTools() and isinstance(dll.dll_GetBisTools(), BisTools)

    # every engine getter builds its class once, lazily, handing over the BisDLL
    import importlib
    getters = {
        'dll_GetDePbo': ('pbo', 'DePbo'), 'dll_GetRap': ('rap', 'Rapify'), 'dll_GetDeRap': ('rap', 'DeRap'),
        'dll_GetDeP3d': ('p3d', 'DeP3d'), 'dll_GetDeWrp': ('wrp', 'DeWrp'), 'dll_GetDePew': ('pew', 'DePew'),
        'dll_GetDeRtm': ('rtm', 'DeRtm'), 'dll_GetDeWss': ('sound', 'BisSound'), 'dll_GetDeTex': ('tex', 'DeTex'),
        'dll_GetDePax': ('tex', 'DePax'), 'dll_GetDeKey': ('key', 'DeKey'), 'dll_GetDeAnm': ('anm', 'DeAnm'),
        'dll_GetDeFxy': ('fxy', 'DeFxy'), 'dll_GetDeForge': ('forge', 'DeForge'),
    }
    for getter, (module, cls) in getters.items():
        made = []

        class Fake:
            def __init__(self, owner=None):
                made.append(owner)
        monkeypatch.setattr(importlib.import_module('bisbox.depbo.' + module), cls, Fake)
        engine = getattr(dll, getter)()
        assert isinstance(engine, Fake) and made == [dll], getter
        assert getattr(dll, getter)() is engine and len(made) == 1


def test_modules_export_their_classes():
    for module in (strings, chains, fileio, bisdll, math3d):
        for name in module.__all__:
            assert hasattr(module, name), (module.__name__, name)
