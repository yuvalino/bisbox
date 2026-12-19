"""Rapify / DeRap: unit tests."""

import os
import re
import shutil
import struct
import uuid

import pytest

from bisbox.depbo import _preproc as pp
from bisbox.depbo.rap import (DeRap, RapOptions, RapOutput, RapSeen, RapType,
                              Rapify, rap_entry)
from bisbox.tools import derap as derap_tool
from bisbox.tools import rapify as rapify_tool

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SCRATCH = os.path.join(ROOT, '_work', 'tmp', 'rap')


@pytest.fixture
def work(tmp_path, monkeypatch):
    """A scratch folder that is also the current directory."""
    if os.path.isdir(SCRATCH):
        path = os.path.join(SCRATCH, 'pytest_' + uuid.uuid4().hex[:10])
        os.makedirs(path)
    else:
        path = str(tmp_path)
    monkeypatch.chdir(path)
    yield path
    monkeypatch.undo()
    if path.startswith(SCRATCH):
        shutil.rmtree(path, ignore_errors=True)


def write(name, text):
    folder = os.path.dirname(name)
    if folder:
        os.makedirs(folder, exist_ok=True)
    with open(name, 'wb') as fh:
        fh.write(text.encode('latin-1') if isinstance(text, str) else text)
    return name


class Log:
    def __init__(self):
        self.lines = []

    def __call__(self, msg):
        self.lines.append(msg)
        return True

    @property
    def text(self):
        return ''.join(self.lines)


class FakeFlags:
    """Stands in for BisDLL's warn_and_error_class."""

    def __init__(self, warnings, errors):
        self.warnings, self.errors = warnings, errors

    def get_warnings_errors_or_both(self, which):
        return (self.errors if which & 2 else 0) | (self.warnings if which & 1 else 0)


class FakeDll:
    """A BisDLL as far as Rapify cares: the lint flags (the hard defaults
    here, so the tests do not depend on the user's saved settings)."""

    def __init__(self, warnings=pp.WARNING_DEFAULTS, errors=pp.ERROR_DEFAULTS):
        self.flags = FakeFlags(warnings, errors)

    def dll_get_warnings_and_errors(self):
        return self.flags


def build(text, name='test.cpp', options=RapOptions.ARMA, expect=0, dll=None):
    """Parse *text*; returns (Rapify, messages)."""
    write(name, text)
    rap = Rapify(dll or FakeDll())
    log = Log()
    rap.GetIO().io_SetErrCallBack(log)
    code = rap.rap_CreateMeta(name, options)
    assert code == expect, (code, log.text)
    return rap, log.text


def values(text, **kw):
    rap, _ = build(text, **kw)
    cls = rap.rap_get_first().rpe_get_first_class()
    return {e.rpe_get_name(): (e.rpe_get_type(), e.rpe_get_value()) for e in cls.rpe_get_children()}


def tree(entry):
    """Comparable dump of a meta tree."""
    t = entry.rpe_get_type()
    if t == RapType.CLASS:
        return ('class', entry.rpe_get_name(), entry.rpe_get_value(), [tree(c) for c in entry.rpe_get_children()])
    if t in (RapType.ARRAY, RapType.ARRAY_APPEND, RapType.ARRAY_REMOVE):
        return (t, entry.rpe_get_name(), [tree(c) for c in entry.rpe_get_children()])
    return (t, entry.rpe_get_name(), entry.rpe_get_value())


# ---------------------------------------------------------------------------
# helpers of the reader
# ---------------------------------------------------------------------------
def test_number_classification():
    assert pp.is_integer('12') and pp.is_integer('-12') and pp.is_integer('+3')
    assert pp.is_integer('0x1f') and not pp.is_integer('0X1F') and not pp.is_integer('1.5')
    assert pp.is_integer('-') and not pp.is_integer('')
    assert pp.is_float('1.5') and pp.is_float('.5') and pp.is_float('1e5') and pp.is_float('1.5e-3')
    assert not pp.is_float('1E5') and not pp.is_float('15') and not pp.is_float('1.2.3')
    assert pp.is_float('e')            # a lone 'e' counts as a float
    assert pp.c_atof('1e')[0] == 1.0 and pp.c_atof('e5')[0] == 0.0 and pp.c_atof('.')[0] == 0.0
    assert pp.str_atoi('0x10') == (16, False) and pp.str_atoi('-0x10') == (0, False)
    assert pp.str_atoi('99999999999') == (0x7FFFFFFF, True)
    assert pp.str_atoi('0xffffffff') == (-1, False)


def test_float_to_text():
    f = lambda v: pp.float_to_str(struct.unpack('<f', struct.pack('<f', v))[0])
    assert f(150.0) == '150.0' and f(0.1) == '0.1' and f(1 / 3) == '0.33333334'
    assert f(1e10) == '1e+10' and f(0.0015) == '0.0015' and f(-0.5) == '-0.5'
    assert pp.float_to_str(3.0, True) == '3'
    assert pp.double_to_str(0.5) == '0.5' and pp.double_to_str(2.0) == '2.0'


def test_path_helpers():
    assert pp.drive_type('a\\b') == 0 and pp.drive_type('\\a') == 1 and pp.drive_type('p:\\a') == 3
    assert pp.drive_type('..\\a') == 4 and pp.drive_type('a:b') == -1
    assert pp.path_folder('\\a3\\data\\x.hpp') == '\\a3\\data' and pp.path_folder('x.hpp') == ''
    assert pp.path_name('a\\b\\c.paa') == 'c.paa' and pp.path_ext('a\\c.PAA') == '.PAA'
    assert pp.replace_ext('a\\b.tga', 'paa') == 'a\\b.paa'
    assert pp.file_is('x\\config.cpp') == 1 and pp.file_is('mission.sqm') == 3
    assert pp.file_is('a.rvmat') == 5 and pp.file_is('model.cfg') == 12 and pp.file_is('description.ext') == 4


def test_eval_calculator():
    ev = pp.ExecEval(lambda msg: None)
    assert ev.evaluate('(1+2*3)') == '7'
    assert ev.evaluate('((1+2)*3)') == '9'
    assert ev.evaluate('(10/4)') == '2.5'
    assert ev.evaluate('(2^3)') == '8'
    assert ev.evaluate('("a"+"b")') == '"ab"'
    assert ev.evaluate('(3 > 2)') == 'true' and ev.evaluate('(1 == 2)') == 'false'
    assert ev.evaluate('(3 max 5)') == '5' and ev.evaluate('(sin 90)') == '1'
    assert ev.evaluate('([1,2,3] select 1)') == '2'
    assert ev.evaluate('(1+)') is None
    assert ev.execute('(x = 5; y = x * 2)')
    assert ev.evaluate('(y+1)') == '11'
    assert not ev.unbinarisable
    assert ev.evaluate('(random 4)') == '2' and ev.unbinarisable


# ---------------------------------------------------------------------------
# preprocessor
# ---------------------------------------------------------------------------
def test_defines_and_operators(work):
    v = values('#define A 1\n#define B(x,y) x##y\n#define S(x) #x\n#define T(x) "pre x post"\n'
               'class c1 { a = A; b = B(foo,bar); s = S(hello world); t = T(q); u = B(1,2); v = S(A); };\n')
    assert v['a'] == (RapType.INT, '1')
    assert v['b'] == (RapType.STRING, 'foobar')
    assert v['s'] == (RapType.STRING, 'hello world')
    assert v['t'] == (RapType.STRING, 'pre x post')      # no substitution inside quotes
    assert v['u'] == (RapType.INT, '12')
    assert v['v'] == (RapType.STRING, '1')               # an argument that is a macro is expanded first


def test_nested_macros(work):
    v = values('#define DOUBLES(a,b) a##_##b\n#define QUOTE(x) #x\n#define QQ(x) QUOTE(x)\n'
               '#define ADDON my_mod\n#define PATH(f) \\x\\ADDON\\f\n'
               'class c1 { a = QUOTE(DOUBLES(p,q)); b = QQ(ADDON); c = QUOTE(PATH(file.paa)); d = DOUBLES(ADDON,x); };\n')
    assert v['a'][1] == 'p_q' and v['b'][1] == 'my_mod'
    assert v['c'][1] == '\\x\\my_mod\\file.paa' and v['d'][1] == 'my_mod_x'


def test_conditionals(work):
    rap, _ = build('#ifdef FOO\nclass skipped {};\n#else\nclass kept { a = 1; };\n#endif\n#define FOO\n'
                   '#ifdef FOO\nclass kept2 {};\n#endif\n#ifndef FOO\nclass no {};\n#else\n#ifdef BAR\n'
                   'class no2 {};\n#endif\nclass yes {};\n#endif\n#undef FOO\n#ifndef FOO\nclass again {};\n#endif\n')
    names = [c.rpe_get_name() for c in rap.rap_get_first().rpe_get_children()]
    assert names == ['kept', 'kept2', 'yes', 'again']


def test_include_line_file_and_continuation(work):
    write('inc/a.hpp', '#define INC_A 7\nclass fromA { l = __LINE__; };\n#include "sub\\c.hpp"\n')
    write('inc/sub/c.hpp', 'class fromC { l = __LINE__; };')
    write('inc/a2.hpp', 'class fromA2 {};\n')
    write('inc/sub/b.hpp', '#include "..\\a2.hpp"\n')
    rap, _ = build('#include "inc\\a.hpp"\n#define LONG first \\\n second\n'
                   'class main1 { x = INC_A; l = __LINE__; t = LONG; f = __FILE__; };\n#include <inc\\sub\\b.hpp>\n')
    root = rap.rap_get_first()
    assert [c.rpe_get_name() for c in root.rpe_get_children()] == ['fromA', 'fromC', 'main1', 'fromA2']
    assert root.rpe_get_class('fromA').rpe_get_entry('l').rpe_get_value() == '2'
    assert root.rpe_get_class('fromC').rpe_get_entry('l').rpe_get_value() == '1'
    main1 = root.rpe_get_class('main1')
    assert main1.rpe_get_entry('x').rpe_get_value() == '7'
    assert main1.rpe_get_entry('l').rpe_get_value() == '4'
    assert main1.rpe_get_entry('t').rpe_get_value() == 'first second'
    assert main1.rpe_get_entry('f').rpe_get_value().lower() == os.path.join(work, 'test.cpp').lower()


def test_comments_and_multiline_strings(work):
    v = values('/* block\n comment */ class c1 { // line\n a = 1; /* mid */ b = 2;\n'
               ' c = "has // inside"; d = "has /* inside";\n e = "line1" \\n "line2";\n};\n')
    assert v['a'][1] == '1' and v['b'][1] == '2'
    assert v['c'][1] == 'has // inside' and v['d'][1] == 'has /* inside'
    assert v['e'][1] == 'line1\nline2'


def test_eval_and_exec_in_configs(work):
    v = values('#define N 5\n__EXEC(x = 5; y = x * 2)\n'
               'class c1 { a = __EVAL(N*2); b = __EVAL(y+1); c = __EVAL("a"+"b"); d = __EVAL(1/3); };\n')
    assert v['a'] == (RapType.INT, '10') and v['b'] == (RapType.INT, '11')
    assert v['c'] == (RapType.STRING, 'ab') and v['d'][0] == RapType.FLOAT


def test_unbinarisable_eval(work):
    rap, log = build('class c1 { a = __EVAL(random 5); };\n')
    assert "eval/exec 'random' is not binarisable" in log
    assert rap.rap_Output('x.bin', RapOutput.ARMA) == 63
    rap.clr_volatiles()
    assert rap.rap_Output('x.bin', RapOutput.ARMA) == 0


@pytest.mark.parametrize('text, code', [
    ('#define X 1\n#define X 2\nclass c1 {};\n', 35),
    ('#bogus\nclass c1 {};\n', 26),
    ('#endif\nclass c1 {};\n', 38),
    ('#include "nothere.hpp"\nclass c1 {};\n', 36),
    ('#include "a"\nclass c1 {};\n', 37),
    ('#undef NOPE\nclass c1 {};\n', 28),
    ('#define M(a,b) a b\nclass c1 { x = M(1); };\n', 34),
    ('#define F(a) a\nclass c1 { v = F(]); };\n', 33),
    ('#define A(x) x\nclass c1 { a = A (1); };\n', 5),
    ('#define A 5\nclass c1 { a = A(1); };\n', 11),
    ('class c1 { a = __EVAL(1+); };\n', 14),
    ('#ifdef __has_include\nclass c1 {};\n#endif\n', 11),
    ('/* never closed\nclass c1 {};\n', 11),
])
def test_preprocessor_errors(work, text, code):
    build(text, expect=code)


def test_define_lint_warnings(work):
    text = '#define mixedCase 1\n#define UPPER(ARG) ARG\n#define U(unused) 5\nclass C1 { a = 1; };\n'
    _, log = build(text, dll=FakeDll(warnings=0xFFFFFFFF, errors=0))
    assert "#define `mixedCase` is not FULL_UPPER_CASE" in log
    assert "#define UPPER arg 'ARG' is FULL_UPPER_CASE" in log
    assert "Argument 'unused' is not used in define U" in log
    _, log = build(text, dll=FakeDll(warnings=0, errors=0))
    assert log == ''
    _, log = build('class X { a = 1; };\n', dll=FakeDll(warnings=0, errors=pp.W_UPPER_CASE), expect=11)
    assert "'X' FULL_UPPER_CASE is the preserve of #defines." in log and 'this warning is set as an error' in log


def test_access_and_unquoted_warnings(work):
    _, log = build('class c1 { access = 2; };\n', dll=FakeDll(warnings=pp.W_ACCESS, errors=0))
    assert 'access= anything is bis-only' in log
    build('class c1 { access = 7; };\n', expect=44)
    _, log = build('class c1 { g = a}b; };\n', dll=FakeDll(warnings=pp.W_UNQUOTED, errors=0))
    assert "string has unquoted spaces or missing semi colon. 'g=a'" in log


# ---------------------------------------------------------------------------
# parser
# ---------------------------------------------------------------------------
def test_value_types(work):
    v = values('class c1 { a = "quoted ""inner"" text"; b = unquoted   text here; d = -5; f = 0x1F; g = 1e5; '
               'h = 1.0; k = 1E5; l = 0xffffffff; m = 99999999999; p = true; q = false; r = !1; '
               'u = 007; w = 12abc; x = @var; y = ""; z = " lead"; t = "true"; };\n')
    assert v['a'] == (RapType.STRING, 'quoted "inner" text')
    assert v['b'] == (RapType.STRING, 'unquoted text here')
    assert v['d'] == (RapType.INT, '-5') and v['f'] == (RapType.INT, '0x1F')
    assert v['g'][0] == RapType.FLOAT and v['h'][0] == RapType.FLOAT
    assert v['k'][0] == RapType.STRING
    assert v['l'][0] == RapType.INT and v['m'][0] == RapType.INT64
    assert v['p'] == (RapType.INT, '1') and v['q'] == (RapType.INT, '0') and v['r'] == (RapType.INT, '0')
    assert v['u'] == (RapType.INT, '007') and v['w'][0] == RapType.STRING
    assert v['x'] == (RapType.VARIABLE, 'var') and v['y'] == (RapType.STRING, '')
    assert v['z'] == (RapType.STRING, ' lead') and v['t'] == (RapType.STRING, 'true')


def test_scope_keywords(work):
    rap, _ = build('class c1 { scope = public; };\nclass c2 { scope = "protected"; };\nclass c3 { scope = private; };\n')
    got = [c.rpe_get_entry('scope').rpe_get_value() for c in rap.rap_get_first().rpe_get_children()]
    assert got == ['2', '1', '0']
    build('class c1 { scope = 5; };\n', expect=44)


def test_arrays(work):
    rap, _ = build('class c1 { a[] = {}; b[] = {1,2.5,"three",{4,five}}; f[] = {1,,2}; g[] = {1,2,}; '
                   'd[] = {a b, c}; j[] = {\n 1,\n 2\n}; };\n')
    c1 = rap.rap_get_class('c1')
    assert c1.rpe_get_array('a').rpe_get_nChildren() == 0
    b = tree(c1.rpe_get_array('b'))
    assert b == (2, 'b', [(RapType.INT, '', '1'), (RapType.FLOAT, '', '2.5'), (RapType.STRING, '', 'three'),
                          (2, '', [(RapType.INT, '', '4'), (RapType.STRING, '', 'five')])])
    assert [e.rpe_get_value() for e in c1.rpe_get_array('f').rpe_get_children()] == ['1', '', '2']
    assert c1.rpe_get_array('g').rpe_get_nChildren() == 2
    assert [e.rpe_get_value() for e in c1.rpe_get_array('d').rpe_get_children()] == ['a b', 'c']
    assert c1.rpe_get_array_contents('j').rpe_get_value() == '1'
    assert c1.rpe_get_array_contents('a') is None


def test_array_append_is_merged_when_base_is_known(work):
    rap, _ = build('class base { arr[] = {1,2}; };\nclass d1 : base { arr[] += {3}; };\n'
                   'class d2 : d1 { arr[] += {4}; other[] += {9}; neg[] -= {1}; };\n')
    d2 = rap.rap_get_class('d2')
    arr = d2.rpe_get_entry('arr')
    assert arr.rpe_get_type() == RapType.ARRAY
    assert [e.rpe_get_value() for e in arr.rpe_get_children()] == ['1', '2', '3', '4']
    assert d2.rpe_get_entry('other').rpe_get_type() == RapType.ARRAY_APPEND
    assert d2.rpe_get_entry('neg').rpe_get_type() == RapType.ARRAY_REMOVE
    assert rap.rap_get_seen() & RapSeen.ARRAY_APPEND


def test_classes_inheritance_delete_extern(work):
    rap, _ = build('class c1;\nclass c2 : c1 { };\nclass Outer { class In1 { v = 1; }; class In2 : In1 {}; '
                   'class In3: c2 {}; delete gone; };\nclass Der: Outer { class In4: In1 {}; };\n')
    root = rap.rap_get_first()
    assert root.rpe_get_entry('c1').rpe_get_type() == RapType.EXTERN
    outer = root.rpe_get_class('Outer')
    assert outer.rpe_get_entry('gone').rpe_get_type() == RapType.DELETE
    in2 = outer.rpe_get_class('In2')
    assert in2.rpe_get_inherited_classname() == 'In1'
    assert in2.rpe_find_inherited_class() is outer.rpe_get_class('In1')
    in4 = root.rpe_get_class('Der').rpe_get_class('In4')
    assert in4.rpe_find_inherited_class() is outer.rpe_get_class('In1')
    assert root.rpe_get_class('Der').rpe_find_nearest_extern('In2') is in2
    assert in2.rpe_get_parent() is outer and in2.rpe_whoami() == '/Outer.In2:In1'
    assert outer.rpe_get_first_class().rpe_get_next_class() is in2
    assert outer.rpe_get_last_child().rpe_get_name() == 'gone'
    assert rap.rap_get_seen() & RapSeen.DELETE and rap.rap_get_seen() & RapSeen.EXTERN_CLASS


@pytest.mark.parametrize('text, code', [
    ('class c1 { a = 1; A = 2; };\n', 39),
    ('class c1 : nothere { a = 1; };\n', 42),
    ('class B: A {};\nclass A {};\n', 42),
    ('class c1 { a[] = {1,2;}; };\n', 48),
    ('class c1 { a = 1; }\nclass c2 {};\n', 21),
    ('class c1 { a = 1;\n', 15),
    ('class c1 { a = 1\n b = 2; };\n', 21),
    ('class c1 { a[] = {"a" "b"}; };\n', 22),
    ('class c1 { a-b = 3; };\n', 29),
    ('class c1 { a[] = 1; };\n', 24),
    ('class { a = 1; };\n', 23),
    ('class c1 { a = "unterminated; };\n', 16),
    ('}\n', 19),
    ('class c1 { import x; };\n', 73),
    ('class c1 { a = 99999999999999999999; };\n', 11),
])
def test_parser_errors(work, text, code):
    build(text, expect=code)


def test_error_message_carries_the_line(work):
    write('bad.cpp', 'class c1\n{\n\ta = 1\n\tb = 2;\n};\n')
    rap = Rapify(FakeDll())
    log = Log()
    rap.GetIO().io_SetErrCallBack(log)
    assert rap.rap_CreateMeta('bad.cpp', 1) == 21
    assert log.text == '\nbad.cpp Rapify:circa Line 3 Expected Semicolon OR bad array syntax\n'
    assert rap.ErrorString(21) == 'circa Line 3 Expected Semicolon OR bad array syntax'
    assert Rapify().ErrorString(0) == 'No Error(s)'


def test_delete_not_allowed_in_model_cfg(work):
    build('class c1 { delete x; };\n', name='model.cfg', expect=49)
    build('class c1 { delete x; };\n', name='other.cpp', expect=0)


def test_enums(work):
    rap, _ = build('enum {\n\tA, B, C = 10, D,\n\tE = -2\n};\nclass c1 { v = B; };\n')
    assert rap.rap_get_enums() == [('A', 0), ('B', 1), ('C', 10), ('D', 11), ('E', -2)]
    assert rap.rap_get_class('c1').rpe_get_entry('v').rpe_get_value() == 'B'


def test_noisy_callback_and_default_error_routing(work):
    write('n.cpp', 'class c1 {\n\ta = 1;\n};\n')
    log = Log()
    rap = Rapify()
    assert rap.rap_CreateMeta('n.cpp', 1, log) == 0
    assert log.lines[:3] == ['class c1 {\n', 'a = 1;\n', '};\n']
    assert rap.GetIO().io_get_current_callbackerr() is log   # errors follow the noisy callback


# ---------------------------------------------------------------------------
# config.cpp rules
# ---------------------------------------------------------------------------
PATCHES = ('class CfgPatches { class tst { units[] = {%s}; weapons[] = {%s}; requiredVersion = 0.1; '
           'requiredAddons[] = {%s}; }; };\n')


def test_config_needs_cfgpatches(work):
    build('class CfgVehicles { class X { scope = 2; }; };\n', name='config.cpp', expect=69)
    build('class CfgPatches { };\n', name='config.cpp', expect=61)
    build('class CfgVehicles { class X { scope = 2; }; };\n', name='notconfig.cpp', expect=0)


def test_external_classes_need_required_addons(work):
    text = PATCHES % ('', '', '') + 'class CfgVehicles { class Ext; class X: Ext { scope = 2; }; };\n'
    rap, log = build(text, name='config.cpp', expect=60)
    assert '\nclass Ext;\n' in log
    build(text, name='config.cpp', options=RapOptions.ARMA | RapOptions.NO_REBUILD, expect=0)
    build(PATCHES % ('', '', '"A3_Data_F"') + 'class CfgVehicles { class Ext; class X: Ext { scope = 2; }; };\n',
          name='config.cpp', expect=0)


def test_units_and_weapons_are_rebuilt(work):
    text = (PATCHES % ('"Old","B"', '"gone"', '"A3_Data_F"') +
            'class CfgVehicles { class Base; class A: Base { scope = 2; }; class B: A { scope = 1; }; '
            'class C: A { scopeCurator = 2; }; class E: A { scope = public; }; class F: A {}; };\n'
            'class CfgWeapons { class W1 { scope = 2; }; };\n'
            'class CfgMagazines { class M1 { scope = 2; }; };\nclass CfgAmmo { class Am1 {}; };\n')
    rap, log = build(text, name='config.cpp')
    patch = rap.rap_get_class('CfgPatches').rpe_get_first_class()
    get = lambda n: [e.rpe_get_value() for e in patch.rpe_get_array(n).rpe_get_children()]
    assert get('units') == ['B', 'A', 'C', 'E']
    assert get('weapons') == ['W1'] and get('magazines') == ['M1'] and get('ammo') == ['Am1']
    for name in ('units', 'weapons', 'magazines', 'ammo'):
        assert 'cfgPatches.tst.%s[]= has been altered\n' % name in log
    rap2, log2 = build(text, name='config.cpp', options=RapOptions.ARMA | RapOptions.NO_REBUILD)
    assert 'altered' not in log2
    assert rap.rap_get_standard_options(0, 0) == 0x1011 and rap.rap_get_standard_options(0, 1) == 0x11


def test_rename_cfgpatches(work):
    write('my_addon/config.cpp', PATCHES % ('', '', ''))
    rap = Rapify()
    assert rap.rap_CreateMeta('my_addon\\config.cpp' if os.sep == '\\' else 'my_addon/config.cpp',
                              RapOptions.ARMA | RapOptions.RENAME_CFGPATCHES) == 0
    assert rap.rap_get_class('cfgpatches').rpe_get_first_class().rpe_get_name() == 'my_addon'


def test_cfgworlds_checks(work):
    world = ('class CfgWorlds { class CAWorld; class %s: CAWorld { worldName = "\\my\\world\\myworld.wrp"; %s }; };\n')
    build(PATCHES % ('', '', '"q"') + world % ('other', ''), name='config.cpp', expect=62)
    build(PATCHES % ('', '', '"q"') + world % ('myworld', ''), name='config.cpp', expect=64)
    rap, log = build(PATCHES % ('', '', '"q"') + world % (
        'myworld', 'minTreesInForestSquare = 3; minRocksInRockSquare = 3;'), name='config.cpp')
    assert '<rebuilding cfgworlds>' in log
    assert rap.rap_get_class('cfgWorldList').rpe_get_class('myworld') is not None
    patch = rap.rap_get_class('CfgPatches').rpe_get_first_class()
    assert [e.rpe_get_value() for e in patch.rpe_get_array('worlds').rpe_get_children()] == ['myworld']


def test_missing_file_references(work):
    text = ('class c1 { tex = "\\zz_not_there\\missing.paa"; s = "hello\\nworld"; fmt = "\\a\\%1.paa"; '
            'tga = "x.tga"; arr[] = {"\\zz_not_there\\q.rvmat"}; };\n')
    rap, log = build(text, options=RapOptions.ARMA | RapOptions.CHECK_FILES, expect=58)
    missing = rap.rap_get_missing_files()
    assert [m[0] for m in missing] == ['\\zz_not_there\\missing.paa', '\\zz_not_there\\q.rvmat']
    assert missing[0][1] == 'test.cpp' and missing[0][2] == 1
    assert '**********missing file(s)***************' in log
    rap, _ = build(text)                                   # not checked without the option
    assert rap.rap_get_missing_files() == []
    assert rap.rap_get_class('c1').rpe_get_entry('tga').rpe_get_value() == 'x.paa'
    build('class c1 { tex = "\\zz_not_there\\missing.paa"; };\n', name='mission.sqm',
          options=RapOptions.ARMA | RapOptions.CHECK_FILES, expect=0)


def test_rvmat_filenames(work):
    rap, _ = build('surfaceInfo="a3\\data_f\\metal.bisurf";\nclass Stage1 { texture="a\\my_nohq.paa"; };\n'
                   'class Stage2 { texture="#(argb,8,8,3)color(0.5,0.5,0.5,1,DT)"; };\n'
                   'class StageTI { texture="a\\ti_ca.paa"; };\n', name='a.rvmat')
    got = []
    name = rap.GetFilenames(1)
    while name is not None:
        got.append(name)
        name = rap.GetFilenames(0)
    assert got == ['a3\\data_f\\metal.bisurf', 'a\\my_nohq.paa', 'a\\ti_ca.paa']


def test_rap_filename_has_rap_ext():
    rap = Rapify()
    for name in ('config.cpp', 'x\\mission.sqm', 'data\\a.rvmat'):
        assert rap.rap_filename_has_rap_ext(name) == 1
    assert rap.rap_filename_has_rap_ext('readme.txt') == -1
    for name in ('description.ext', 'model.cfg', 'a.bikb', 'b.fsm', 'c.bisurf'):
        assert rap.rap_filename_has_rap_ext(name) == 0


# ---------------------------------------------------------------------------
# binary writer / DeRap
# ---------------------------------------------------------------------------
ENUM_CPP = 'enum {\n\tA, B, C = 10, D,\n\tE = -2\n};\nclass X { v = B; w[] = {C, D}; s = "A"; };\n'
ENUM_BIN = bytes.fromhex(
    '00726150000000000800000039000000000100580 01d0000003900000000030100760042000277000200430000440001'
    '0073004100390000000500000041000000000042000100000043000a00000044000b0000004500feffffff'.replace(' ', ''))


def test_arma_binary_layout(work):
    rap, _ = build(ENUM_CPP, name='enum.cpp')
    assert rap.rap_Output('enum.bin', RapOutput.ARMA) == 0
    blob = open('enum.bin', 'rb').read()
    assert blob == ENUM_BIN
    assert rap.rap_Binarise(RapOutput.DAYZ) == blob


def test_value_encodings(work):
    rap, _ = build('class c { i = -3; f = 1.5; s = "x"; big = 5000000000; arr[] = {1, {2.5, "y"}}; '
                   'class k; delete d; app[] += {7}; };\n')
    blob = rap.rap_Binarise()
    body = blob[blob.index(b'\x01\x02i\0'):]
    expect = (b'\x01\x02i\0' + struct.pack('<i', -3) + b'\x01\x01f\0' + struct.pack('<f', 1.5) +
              b'\x01\x00s\0x\0' + b'\x01\x06big\0' + struct.pack('<q', 5000000000) +
              b'\x02arr\0\x02\x02' + struct.pack('<i', 1) + b'\x03\x02\x01' + struct.pack('<f', 2.5) + b'\x00y\0' +
              b'\x03k\0' + b'\x04d\0' + b'\x05' + struct.pack('<I', 1) + b'app\0\x01\x02' + struct.pack('<i', 7))
    assert body.startswith(expect)


def test_derap_text(work):
    write('enum.bin', ENUM_BIN)
    d = DeRap()
    code, text = d.drp_DecodeToText('enum.bin')
    assert code == 0
    lines = text.split('\r\n')
    assert lines[1] == '//DeRap: enum.bin' and lines[0] == '/' * 68
    body = text[text.index('#define _ARMA_'):]
    assert body == ('#define _ARMA_\r\n\r\n//(5 Enums)\r\nenum {\r\n\tA = 0,\r\n\tB = 1,\r\n\tC = 10,\r\n\tD = 11,\r\n'
                    '\tE = -2\r\n};\r\n\r\nclass X\r\n{\r\n\tv = B;\r\n\tw[] = {C,D};\r\n\ts = A;\r\n};\r\n')
    assert d.drp_get_enums()[2] == ('C', 10) and d.drp_get_kind() == RapOutput.ARMA
    assert d.drp_WriteDecodedText('enum.txt', 1) == 1
    assert open('enum.txt', 'rb').read() == d.drp_GetText()
    d.drp_set_no_banner(True)
    code, text = d.drp_DecodeToText('enum.bin')
    assert text.startswith('class X\r\n')


def test_derap_formatting(work):
    rap, _ = build('class c1 { s = "say ""hi"""; n = "a" \\n "b"; f = 150.0; e{} = 1; };\n', expect=29)
    rap, _ = build('class c1 { s = "say ""hi"""; n = "a" \\n "b"; f = 1.5e2; g = 0.1; i64 = 5000000000; '
                   'scope = "public"; x = @v; class e {}; class d: e { arr[] = {1,{2,"t"}}; }; class z; '
                   'delete q; a[] += {1}; };\n')
    assert rap.rap_Output('f.bin') == 0
    code, text = DeRap().drp_DecodeToText('f.bin')
    body = text[text.index('class c1'):]
    assert body == ('class c1\r\n{\r\n\ts = "say ""hi""";\r\n\tn = "a" \\n "b";\r\n\tf = 150.0;\r\n\tg = 0.1;\r\n'
                    '\ti64 = 5000000000;\r\n\tscope = 2;\r\n\tx = @"v";\r\n\tclass e{};\r\n\tclass d: e\r\n\t{\r\n'
                    '\t\tarr[] = {1,{2,"t"}};\r\n\t};\r\n\tclass z;\r\n\tdelete q;\r\n\ta[] += {1};\r\n};\r\n')


def test_not_a_rap_file(work):
    write('plain.bin', 'class X {};\n')
    d = DeRap()
    log = Log()
    d.GetIO().io_SetErrCallBack(log)
    assert d.drp_DecodeToText('plain.bin') == (100, None)
    assert d.ErrorString(100) == 'Not a raP file'
    assert d.drp_DecodeToText('nothere.bin')[0] == 3
    assert "cannot open 'nothere.bin'" in log.text


@pytest.mark.parametrize('flavour', [RapOutput.ARMA, RapOutput.OFP, RapOutput.XBOX])
def test_round_trip_through_binary(work, flavour):
    text = ('class A { i = 1; f = 0.25; s = "str"; big = 5000000000; arr[] = {1,{2,"x"},3.5}; '
            'class In { v = 2; }; delete gone; };\nclass B: A { more[] += {1}; };\nx = 1;\n')
    if flavour == RapOutput.OFP:
        # the OFP reader does not look "delete x;" / "class x;" up in the string table
        text = text.replace(' delete gone;', '')
    rap, _ = build(text)
    assert rap.rap_Output('rt.bin', flavour) == 0
    again = Rapify()
    assert again.rap_CreateMeta('rt.bin', RapOptions.ARMA) == 0
    assert again.rap_get_seen() == RapSeen.FROM_BINARY
    # numbers come back as numbers, so compare the binary image
    assert again.rap_Binarise(RapOutput.ARMA) == rap.rap_Binarise(RapOutput.ARMA)
    meta = rap_entry()
    d = DeRap()
    assert d.drp_DecodeToMeta('rt.bin', meta) == 0
    assert meta.rpe_get_class('A').rpe_get_class('In').rpe_get_entry('v').rpe_get_value() == '2'
    assert d.drp_get_kind() == flavour


def test_xbox_signature_is_checked(work):
    rap, _ = build('class A { v = 1; };\n')
    blob = bytearray(rap.rap_Binarise(RapOutput.XBOX))
    assert blob[24:32] == struct.pack('<II', 0, 8)
    blob[-1] ^= 1
    write('bad.bin', bytes(blob))
    assert DeRap().drp_DecodeToMeta('bad.bin') == 17


def test_text_output_mode(work):
    rap, _ = build('class A { v = 1; };\n')
    assert rap.rap_Output('back.cpp', RapOutput.TEXT) == 0
    assert open('back.cpp', 'rb').read().endswith(b'class A\r\n{\r\n\tv = 1;\r\n};\r\n')


class FakeEntry:
    """Duck typed pbo_entry."""

    def __init__(self, name, data=b''):
        self.name = name
        self.data = data

    def pbe_GetFilename(self):
        return self.name

    def pbe_GetData(self):
        return self.data


def test_pbo_entry_sources_and_targets(work):
    entry = FakeEntry('addon\\data.rvmat', b'ambient[]={1,1,1,1};\nclass Stage1 { texture="x.paa"; };\n')
    rap = Rapify()
    assert rap.rap_CreateMeta(entry, RapOptions.ARMA) == 0
    assert rap.rap_Output(entry) == 0
    assert entry.data[:4] == b'\0raP'
    assert rap.rap_get_first() is None                       # the meta is closed afterwards
    assert DeRap().drp_DecodeToText(entry)[1].endswith('class Stage1\r\n{\r\n\ttexture = "x.paa";\r\n};\r\n')
    assert Rapify().rap_CreateMeta(('mem.cpp', b'class A { v = 1; };'), RapOptions.ARMA) == 0


def test_building_a_tree_by_hand(work):
    rap = Rapify()
    assert rap.rap_CreateMeta(('empty.cpp', b''), RapOptions.ARMA) == 0
    cls = rap.rap_add_class('CfgThings')
    child = cls.rpe_add_class('Thing')
    assert cls.rpe_add_class('Thing') is child
    assert cls.rpe_add_class('Derived', 'Thing').rpe_find_inherited_class() is child
    assert cls.rpe_add_class('Broken', 'NoSuchBase') is None
    arr = rap_entry(child, RapType.ARRAY, 'list')
    child._children.append(arr)
    assert rap.rap_add_array_variable(arr, '"text"') == 0 and rap.rap_add_array_variable(arr, '5') == 0
    assert [(e.rpe_get_type(), e.rpe_get_value()) for e in arr.rpe_get_children()] == [
        (RapType.STRING, 'text'), (RapType.INT, '5')]
    e = rap_entry()
    assert e.rpe_set_value_and_type('1.5') == RapType.FLOAT and e.rpe_set_value_and_type('@x') == RapType.VARIABLE
    assert rap.rap_find_property('anything') is None
    other = Rapify()
    assert rap.set_chained_rap(other) is other and rap.get_chained_rap() is other
    assert rap.getset_chained_rap() is other


# ---------------------------------------------------------------------------
# model.cfg
# ---------------------------------------------------------------------------
MODEL_CFG = ('class CfgSkeletons\n{\n\tclass Default\n\t{\n\t\tisDiscrete = 1;\n\t\tskeletonInherit = "";\n'
             '\t\tskeletonBones[] = {};\n\t};\n\tclass MySkel: Default\n\t{\n\t\tskeletonBones[] = {%s};\n\t};\n};\n'
             'class CfgModels\n{\n\tclass Default\n\t{\n\t\tsectionsInherit = "";\n\t\tsections[] = {};\n'
             '\t\tskeletonName = "";\n\t};\n\tclass mymodel: Default\n\t{\n\t\tskeletonName = "MySkel";\n'
             '\t\tsectionsInherit = "%s";\n\t\tsections[] = {"glass"};\n\t\tclass Animations\n\t\t{\n'
             '\t\t\tclass Rot\n\t\t\t{\n\t\t\t\ttype = "rotation";\n\t\t\t\tselection = "b";\n'
             '\t\t\t\tangle1 = "rad -90";\n\t\t\t};\n\t\t};\n\t};\n};\n')


def rooted(path):
    return os.path.splitdrive(os.path.abspath(path))[1].replace('/', '\\')


@pytest.mark.parametrize('bones, inherit, ok, message', [
    ('"a","","b","a"', 'Default', True, ''),
    ('"a","","b"', 'Default', False, 'MySkel has unpaired bones'),
    ('"a","","b","zz"', 'Default', False, "class MySkel: b,zz 'zz' not found"),
    ('"a","a"', 'Default', False, 'linked bone name cannot be same as parent MySkel.a,a'),
    ('"a","","a",""', 'Default', False, "found duplicated parent 'a'"),
    ('"","x"', 'Default', False, 'MySkel cannot have a blank parent bone'),
    ('"a",""', 'NoSuch', False, "there is no 'class NoSuch' for mymodel.sectionsInherit to inherit from"),
])
def test_model_cfg(work, bones, inherit, ok, message):
    write('mdl/model.cfg', MODEL_CFG % (bones, inherit))
    rap = Rapify()
    log = Log()
    rap.GetIO().io_SetErrCallBack(log)
    assert rap.rap_test_model_cfg(rooted('mdl/model.cfg'), 0, None) is ok
    assert 'testing chain for ' in log.text and 'verifying ' in log.text
    assert message in log.text


def test_model_cfg_chain(work):
    write('top/model.cfg', 'class CfgSkeletons { class Base { skeletonInherit = ""; skeletonBones[] = {"root",""}; }; };\n'
                           'class CfgModels { class Default { sections[] = {}; }; };\n')
    write('top/sub/model.cfg', 'class CfgSkeletons { class Base; class Mine: Base { skeletonInherit = "Base"; '
                               'skeletonBones[] = {"arm","root"}; }; };\nclass CfgModels { class Default; '
                               'class thing: Default { sectionsInherit = ""; }; };\n')
    rap = Rapify()
    log = Log()
    rap.GetIO().io_SetErrCallBack(log)
    assert rap.rap_test_model_cfg(rooted('top/sub/model.cfg'), 0, None) is True
    assert log.text.count('verifying') == 2
    write('lone/sub/model.cfg', 'class CfgSkeletons { class Base; };\n')
    assert rap.rap_test_model_cfg(rooted('lone/sub/model.cfg'), 0, None) is False
    assert 'class Base; does not exist' in log.text
    assert rap.rap_test_model_cfg(rooted('lone/sub/nomodel.cfg'), 0, None) is True     # no p3d: nothing to do


# ---------------------------------------------------------------------------
# command lines
# ---------------------------------------------------------------------------
def test_rapify_cli(work, capsys):
    write('a.cpp', 'class abc { v = 1; };\n')
    write('model.cfg', 'class CfgModels {};\n')
    assert rapify_tool.main(['-P', 'a.cpp']) == 0
    assert os.path.isfile('a.bin')
    err = capsys.readouterr().err
    assert err == 'Rapify Version 1.93, Dll 10.21 "a.cpp"\nOutput is to a.bin\n'
    assert rapify_tool.main(['-P', 'a.cpp', 'b.cpp']) == 0 and os.path.isfile('b.bin')
    assert rapify_tool.main(['-P', 'a.bin']) == 0 and os.path.isfile('a.bin.bin')
    assert rapify_tool.main(['-PX', 'a.cpp', 'x.bin']) == 0 and DeRap().drp_DecodeToMeta('x.bin') == 0
    capsys.readouterr()
    assert rapify_tool.main(['-PL', 'model.cfg']) == 0
    assert capsys.readouterr().err.endswith('No Error(s)')
    assert rapify_tool.main(['-P', 'model.cfg']) == 1
    assert 'lintable only use option -L' in capsys.readouterr().err
    assert rapify_tool.main(['-PN', 'a.cpp', 'n.bin']) == 0
    assert capsys.readouterr().out == 'class abc { v = 1; };\n'
    assert rapify_tool.main(['-P']) == 1
    assert 'Syntax: Rapify [+|-options] filename [destname]' in capsys.readouterr().err
    assert rapify_tool.main(['-PZ', 'a.cpp']) == 1
    assert "unknown option 'Z" in capsys.readouterr().err
    write('bad.cpp', 'class abc\n{\n\tv = 1\n\tw = 2;\n};\n')
    assert rapify_tool.main(['-P', 'bad.cpp']) == 21
    assert 'Errors found. rerun with -noisy option to see decode' in capsys.readouterr().err
    assert rapify_tool.main(['-P', 'nothere.cpp']) == 11
    assert rapify_tool.main([]) == 1                           # pauses only on a real console
    assert capsys.readouterr().err.endswith('\nPress the ANY key\n')


def test_derap_cli(work, capsys):
    write('a.cpp', 'class abc { v = 1; };\n')
    assert rapify_tool.main(['-P', 'a.cpp']) == 0
    shutil.copy('a.bin', 'b.else')
    capsys.readouterr()
    assert derap_tool.main(['-P', 'a.bin', 'out.cpp']) == 0
    cap = capsys.readouterr()
    assert cap.out == 'output is to out.cpp\n' and cap.err == 'DeRap Version 1.86, Dll 10.21 "a.bin"\n\n'
    assert open('out.cpp', 'rb').read().endswith(b'class abc\r\n{\r\n\tv = 1;\r\n};\r\n')
    os.remove('a.cpp')
    assert derap_tool.main(['-P', 'a.bin']) == 0 and os.path.isfile('a.cpp')
    assert derap_tool.main(['-P', 'b.else']) == 0 and os.path.isfile('b.else.txt')
    assert derap_tool.main(['-PQ', 'a.bin']) == 0
    assert derap_tool.main(['-PQ', 'a.cpp']) == 100
    assert derap_tool.main(['-P', 'nothere.bin']) == 3
    capsys.readouterr()
    assert derap_tool.main(['-Pn', 'a.bin', 'n.cpp']) == 0
    assert 'class abc\n{\n\tv = 1;\n};\n' in capsys.readouterr().out
    assert derap_tool.main(['-P']) == 1 and derap_tool.main(['-PZ', 'a.bin']) == 1
    assert 'Syntax: DeRap [-options] RapifiedFileorFolder [destination]' in capsys.readouterr().err


