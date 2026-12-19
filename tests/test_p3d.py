"""Tests for bisbox.depbo.p3d (the DeP3d model engine).

The first half builds tiny MLOD files in memory so something always runs.
The second half needs real models (looked up on ``P:\\`` and in the
``_work/tmp/p3d`` scratch folder); those tests skip cleanly when they are
missing.

``tests/data/odol56_fixture.p3d`` is a DayZ 1.30 (ODOL 56) model: DayZ's own
binarize run over the synthetic MLOD of :func:`fixture_mlod` plus
``FIXTURE_MODEL_CFG`` (its one material is the game's ``default.rvmat``).
"""
from __future__ import annotations

import glob
import os
import struct

import pytest

from bisbox.depbo import _p3d_odol as odol
from bisbox.depbo.p3d import (
    DeP3d,
    LodNamedSelection,
    LodProxy,
    MinMaxVectors,
    MlodLod,
    MlodTagg,
    ModelInfo,
    P3dFilenameFlags,
    P3dOpenFlags,
    P3DType,
    TaggType,
    _float_to_str,
)

GEOMETRY = 1.0e13
MEMORY = 1.0e15


# ---------------------------------------------------------------------------
# a minimal MLOD writer
# ---------------------------------------------------------------------------

def prop(key: str, value: str):
    return ("#Property#", key.encode().ljust(64, b"\0") + value.encode().ljust(64, b"\0"))


DEFAULT_FACES = [
    ((0, 1, 2), 0, "a\\b\\tex_co.paa", "a\\b\\m.rvmat"),
    ((0, 1, 2, 3), 0, "#(argb,8,8,3)color(1,0,0,1,co)", ""),
]
DEFAULT_POINTS = [(0, 0, 0), (1, 0, 0), (0, 1, 0), (1, 1, 1)]


def make_lod(res, taggs=(), faces=None, points=None, mass=None, point_flags=0):
    points = DEFAULT_POINTS if points is None else points
    faces = DEFAULT_FACES if faces is None else faces
    out = b"P3DM" + struct.pack("<2I", 28, 256)
    out += struct.pack("<4I", len(points), 1, len(faces), 0)
    for p in points:
        out += struct.pack("<3fI", *p, point_flags)
    out += struct.pack("<3f", 0, 1, 0)
    for verts, flags, tex, mat in faces:
        out += struct.pack("<I", len(verts))
        for i in range(4):
            v = verts[i] if i < len(verts) else 0
            out += struct.pack("<IIff", v, 0, 0.25 * i, 0.5)
        out += struct.pack("<I", flags) + tex.encode() + b"\0" + mat.encode() + b"\0"
    out += b"TAGG"
    taggs = list(taggs)
    if mass is not None:
        taggs.append(("#Mass#", struct.pack("<%df" % len(points), *mass)))
    for name, data in taggs + [("#EndOfFile#", b"")]:
        out += b"\x01" + name.encode() + b"\0" + struct.pack("<I", len(data)) + data
    return out + struct.pack("<f", res)


def make_mlod(lods, tail=b""):
    return b"MLOD" + struct.pack("<2I", 257, len(lods)) + b"".join(lods) + tail


def open_bytes(data, name="test.p3d", options=0, dll=None):
    p = DeP3d(dll)
    messages = []
    rc = p.Open(name, options, lambda s: messages.append(s) or True, data)
    return p, rc, "".join(messages)


def all_names(p, flags=0):
    out = []
    name = p.p3d_GetAsciizFilenames(P3dFilenameFlags.RESTART | flags)
    while name:
        out.append(name)
        name = p.p3d_GetAsciizFilenames(0)
    return out


def plain_model():
    return make_mlod([
        make_lod(0.0),
        make_lod(GEOMETRY, mass=[1, 2, 3, 4],
                 taggs=[prop("class", "House"), prop("map", "house"), ("sel", bytes(6))]),
        make_lod(MEMORY, faces=[]),
    ])


# ---------------------------------------------------------------------------
# hand-built MLOD
# ---------------------------------------------------------------------------

def test_open_plain_mlod():
    p, rc, msg = open_bytes(plain_model())
    assert rc == 0
    assert msg == "MLOD P3DM (arma) : nLods=3\r\n"
    assert p.p3d_GetType() == P3DType.MLOD_P3DM == 2
    assert p.p3d_GetTypeStr() == "MLOD P3DM (arma) : nLods=3\r\n"
    assert p.p3d_IsMlod() and p.p3d_isUnBinarised() and not p.p3d_isBinarised()
    assert not p.p3d_IsArmaOdol() and not p.o3d_isEncrypted()
    assert p.p3d_GetLodCount() == 3
    assert p.p3d_GetModelInfo() is None and p.p3d_GetSkeleton() is None
    assert p.p3d_get_lod(3) is None and p.p3d_get_lod(-1) is None
    assert p.GetIO().io_GetOpenedFileName() == "test.p3d"


def test_lod_tables():
    p, rc, _ = open_bytes(plain_model())
    lod = p.p3d_get_lod(1)
    assert isinstance(lod, MlodLod)
    assert p.p3d_get_mlod_type(lod) == 2
    assert p.p3d_get_nPoints(lod) == 4
    assert p.p3d_get_nTriangles(lod) == 1 and p.p3d_get_nQuads(lod) == 1
    assert p.p3d_get_points_table(lod) == [(0, 0, 0), (1, 0, 0), (0, 1, 0), (1, 1, 1)]
    assert p.p3d_get_point_and_flags_table(lod)[3] == (1.0, 1.0, 1.0, 0)
    assert p.p3d_get_normals_table(lod) == [(0.0, 1.0, 0.0)]
    faces = p.p3d_get_face_table(lod)
    assert [f.n for f in faces] == [3, 4]
    assert faces[0].texture == "a\\b\\tex_co.paa" and faces[0].material == "a\\b\\m.rvmat"
    assert faces[1].vertices[3] == (3, 0, 0.75, 0.5)
    assert len(p.p3d_get_uvset_table(lod, 0)) == 7
    assert p.p3d_get_texture_table(lod) == ["a\\b\\tex_co.paa", "#(argb,8,8,3)color(1,0,0,1,co)"]
    assert p.p3d_get_texture_name(lod, 0) == "a\\b\\tex_co.paa"
    assert p.p3d_get_texture_name(lod, 9) == ""
    taggs = p.p3d_get_taggs(lod)
    assert [t.name for t in taggs] == ["#Property#", "#Property#", "sel", "#Mass#", "#EndOfFile#"]
    assert [t.GetTaggType() for t in taggs] == [1, 1, 10, 4, 0]
    assert taggs[3].floats() == [1.0, 2.0, 3.0, 4.0]
    assert [s.name for s in p.p3d_get_named_selection_table(lod)] == ["sel"]
    assert p.p3d_get_property_table(lod) == [("class", "House"), ("map", "house")]
    # iteration helper
    assert p.p3d_get_name_selection_str(True, lod) == "sel"
    assert p.p3d_get_name_selection_str(False, lod) is None


def test_tagg_types():
    kinds = {
        "#Property#": TaggType.PROPERTY, "#SharpEdges#": TaggType.SHARP_EDGES,
        "#Mass#": TaggType.MASS, "#UVSet#": TaggType.UVSET, "#EndOfFile#": TaggType.END_OF_FILE,
        "#Selected#": TaggType.SELECTED, "#Hide#": TaggType.HIDE, "#Animation#": TaggType.ANIMATION,
        "#Lock#": TaggType.LOCK, "#MaterialIndex#": TaggType.MATERIAL_INDEX,
        "#uvset#": TaggType.UVSET, "#Whatever#": TaggType.UNKNOWN,
        "proxy:\\a\\b.001": TaggType.NAMED_SELECTION, "": TaggType.NAMED_SELECTION,
    }
    for name, kind in kinds.items():
        assert MlodTagg(name).GetTaggType() == kind, name


def test_lod_resolution_names():
    p, rc, _ = open_bytes(plain_model())
    assert [p.p3d_get_lodtype_str(i) for i in range(3)] == ["0.0", "1e+13 (Geometry)", "1e+15 (Memory)"]
    assert p.p3d_get_lodtype_str(6.0e15) == "6e+15 (ViewGeometry)"
    assert p.p3d_get_lodtype_str(1100.0) == "1100.0 (ViewPilot)"
    assert p.p3d_get_lodtype_str(10000.0) == "10000.0 (ShadowVolume 0)"
    assert p.p3d_get_lodtype_str(10010.0) == "10010.0 (ShadowVolume 10)"
    assert p.p3d_get_lodtype_str(11000.0) == "11000.0 (ShadowBuffer 0)"
    assert p.p3d_get_lodtype_str(20003.0) == "20003.0 (Edit 3)"
    assert p.p3d_get_lodtype_str(2.5) == "2.5"
    assert p.p3d_get_lodtype_str(40000.0).startswith("40000.0 (unknown res 40000 (")
    assert p.p3d_get_lodtype_res("memory") == struct.unpack("<f", struct.pack("<f", 1e15))[0]
    assert p.p3d_get_lodtype_res("ViewGunner") == 1000.0
    assert p.p3d_get_lodtype_res("nonsense") == -1.0


def test_float_to_str():
    assert _float_to_str(0.0) == "0.0"
    assert _float_to_str(1000.0) == "1000.0"
    assert _float_to_str(0.5) == "0.5"
    assert _float_to_str(1e13) == "1e+13"
    assert _float_to_str(0.1) == "0.1"
    assert _float_to_str(3.0, bare_integers=True) == "3"


def test_filenames_rules():
    faces = [
        ((0, 1, 2), 0, "noslash.paa", "noslash.rvmat"),         # texture needs a slash, rvmat not
        ((0, 1, 2), 0, "\\lead\\T.paa", "\\lead\\m.rvmat"),     # returned verbatim
        ((0, 1, 2), 0, "#(argb,8,8,3)color(1,1,1,1,co)", "#proc\\x.rvmat"),
        ((0, 1, 2), 0, "", ""),
        ((0, 1, 2), 0, "\\lead\\T.paa", "\\lead\\m.rvmat"),     # duplicates are not removed
    ]
    taggs = [
        ("proxy:\\a3\\data_f\\proxies\\foo.001", bytes(9)),
        ("proxy:noslash.001", bytes(9)),                        # no folder: ignored
        ("proxy:x\\Temp\\bar.002", bytes(9)),                   # below \temp\: ignored
        ("proxy:rel\\dir.v2\\baz", bytes(9)),
        ("Proxy:\\UP\\Case.P3D.003", bytes(9)),
        ("notaproxy\\x.001", bytes(9)),
    ]
    data = make_mlod([make_lod(1.0, faces=faces, taggs=taggs)])
    p, rc, _ = open_bytes(data)
    assert rc == 0
    assert all_names(p) == [
        "noslash.rvmat", "\\lead\\m.rvmat", "\\lead\\m.rvmat",
        "\\lead\\T.paa", "\\lead\\T.paa",
        "a3\\data_f\\proxies\\foo.p3d", "rel\\dir.v2\\baz.p3d", "UP\\Case.P3D.p3d",
    ]
    assert all_names(p, P3dFilenameFlags.NO_PROXIES) == [
        "noslash.rvmat", "\\lead\\m.rvmat", "\\lead\\m.rvmat", "\\lead\\T.paa", "\\lead\\T.paa"]
    with_procedural = all_names(p, P3dFilenameFlags.INCLUDE_PROCEDURAL)
    assert "#proc\\x.rvmat" in with_procedural
    # a procedural *texture* has no back-slash, so it never shows up
    assert not any(n.startswith("#(argb") for n in with_procedural)
    # the other spellings of the same enumeration
    assert p.GetFilenames(1) == p.p3d_GetGenStringFilenames(1) == "noslash.rvmat"
    # without RESTART nothing is running after the end
    while p.p3d_GetAsciizFilenames(0):
        pass
    assert p.p3d_GetAsciizFilenames(0) is None


def test_default_path_is_listed():
    data = make_mlod([make_lod(1.0)], b"data\\".ljust(32, b"\0"))
    p, rc, _ = open_bytes(data)
    assert rc == 0
    assert p.p3d_get_default_path() == "data\\"
    assert all_names(p) == ["a\\b\\m.rvmat", "a\\b\\tex_co.paa", "data\\"]


def test_set_proxy_name_from_normalised():
    data = make_mlod([make_lod(1.0, taggs=[("proxy:\\old\\thing.007", bytes(6))])])
    p, rc, _ = open_bytes(data)
    assert all_names(p)[-1] == "old\\thing.p3d"
    p.p3d_set_proxy_name_from_normalised("new\\place\\thing.p3d")
    assert p.p3d_get_lod(0).taggs[0].name == "proxy:\\new\\place\\thing.007"
    assert all_names(p)[-1] == "new\\place\\thing.p3d"


def test_properties_and_land_class():
    p, rc, _ = open_bytes(plain_model())
    assert p.p3d_get_property("class") == "House"
    assert p.p3d_get_property("CLASS", GEOMETRY) == "House"
    assert p.p3d_get_property("class", 1) == "House"
    assert p.p3d_get_property("class", 0) is None
    assert p.p3d_get_property("class", 2.0) is None          # no LOD with that resolution
    assert p.p3d_get_properties_copy_of(1) == [("class", "House"), ("map", "house")]
    assert p.p3d_get_properties_copy_of(0) is None
    assert p.p3d_needs_land_class() == "house"

    for value, expect in [("Tower", "tower"), ("streetlamp", "streetlamp"),
                          ("HouseSimulated", "housesimulated"), ("church", "church"),
                          ("vehicle", "vehicle"), ("fence", None), ("", None)]:
        q, rc, _ = open_bytes(make_mlod([make_lod(GEOMETRY, mass=[0] * 4, taggs=[prop("class", value)])]))
        assert q.p3d_needs_land_class() == expect


def test_geometry_fallback_is_lowest_resolution():
    data = make_mlod([make_lod(5.0, taggs=[prop("class", "x")]),
                      make_lod(2.0, taggs=[prop("class", "church")])])
    p, rc, _ = open_bytes(data)
    assert rc == 0
    assert p.p3d_get_property("class", GEOMETRY) == "church"
    assert p.p3d_needs_land_class() == "church"


def test_calculated_values():
    p, rc, _ = open_bytes(plain_model())
    assert p.p3d_get_calculated_total_mass() == 10.0
    bounds = p.p3d_get_calculated_bounds()
    assert tuple(bounds.min) == (0.0, 0.0, 0.0) and tuple(bounds.max) == (1.0, 1.0, 1.0)
    assert p.p3d_get_dimensions() == (1.0, 1.0)
    # these always end up at the origin
    assert p.p3d_get_cog() == (0.0, 0.0, 0.0)
    assert p.p3d_get_calculated_offset() == (0.0, 0.0, 0.0)
    # no geometry LOD: the box keeps its constructor values
    q, rc, _ = open_bytes(make_mlod([make_lod(1.0)]))
    assert q.p3d_get_calculated_bounds() == MinMaxVectors()
    assert q.p3d_get_calculated_total_mass() == 0.0


def test_minmaxvectors():
    box = MinMaxVectors()
    assert box.max == (-125.0, -125.0, -125.0)
    box.SetMinMax((1.0, 2.0, 3.0))
    box.SetMinMax((-1.0, 5.0, 0.0))
    assert box.min == (-1.0, 2.0, 0.0) and box.max == (1.0, 5.0, 3.0)
    assert box.get_dimensions() == (2.0, 3.0)
    import io
    buf = io.BytesIO()
    box.rw(False, buf)
    assert len(buf.getvalue()) == 24
    other = MinMaxVectors().rw(True, io.BytesIO(buf.getvalue()), "box")
    assert other == box


# -- validation -------------------------------------------------------------

def test_duplicate_lods_warning():
    data = make_mlod([make_lod(1.0), make_lod(1.0), make_lod(2.0), make_lod(2.0)])
    p, rc, msg = open_bytes(data, "dir\\dup.p3d")
    assert rc == 0      # a warning by default
    assert msg == ("MLOD P3DM (arma) : nLods=4\r\n"
                   "\r\n***warning***dir\\dup.p3d:dup.p3d: duplicated physical lods 0 and 1, "
                   "resolution 1.0\r\n")


def test_trailing_space_warnings():
    data = make_mlod([make_lod(1.0, taggs=[prop("key ", "v"), ("sel ", bytes(6))])])
    p, rc, msg = open_bytes(data)
    assert rc == 0
    assert "physical lod 0: tagg property 'key ' = 'v' contains trailing space(s)" in msg
    assert "physical lod 0: named selection 'sel ' contains trailing space(s)" in msg
    assert p.p3d_has_trailing_spaces() == 2
    # both get trimmed in memory
    assert p.p3d_get_property("key", 0) == "v"
    assert [t.name for t in p.p3d_get_lod(0).named_selections] == ["sel"]


def test_control_chars_in_property():
    data = make_mlod([make_lod(1.0, taggs=[prop("a\tb", "1")])])
    p, rc, msg = open_bytes(data)
    assert rc == 0
    assert "physical lod 0: property has control chars 'a\tb' = '1'" in msg
    assert p.p3d_has_trailing_spaces() == 1


def test_duplicated_properties_are_silent():
    data = make_mlod([make_lod(1.0, taggs=[prop("a", "1"), prop("A", "2")])])
    p, rc, msg = open_bytes(data)
    assert rc == 0 and "***warning***" not in msg
    assert p.p3d_get_properties_copy_of(0) == [("a", "1")]
    assert p.p3d_get_property_table(p.p3d_get_lod(0)) == [("a", "1"), ("A", "2")]


class _FakeWarnings:
    def __init__(self, warnings, errors):
        self.warnings, self.errors = warnings, errors

    def get_warnings_errors_or_both(self, which):
        return (self.warnings if which & 1 else 0) | (self.errors if which & 2 else 0)


class _FakeDll:
    def __init__(self, warnings, errors):
        self._wae = _FakeWarnings(warnings, errors)

    def dll_get_warnings_and_errors(self):
        return self._wae


def test_warning_flags_come_from_the_bisdll():
    data = make_mlod([make_lod(1.0), make_lod(1.0, taggs=[prop("key ", "v")])])
    # everything off: silent
    p, rc, msg = open_bytes(data, dll=_FakeDll(0, 0))
    assert rc == 0 and "***warning***" not in msg
    assert p.p3d_has_trailing_spaces() == 1          # still counted
    # duplicated LODs promoted to an error
    p, rc, msg = open_bytes(data, dll=_FakeDll(0, 0x800))
    assert rc == 11
    assert "duplicated physical lods 0 and 1" in msg
    assert msg.endswith("this warning is set as an error\r\n")
    # trailing spaces promoted to an error: stops while reading the LOD
    p, rc, msg = open_bytes(data, dll=_FakeDll(0x800, 0x1000))
    assert rc == 11 and "trailing space(s)" in msg and "duplicated" not in msg


def test_bis_folder_exemption():
    data = make_mlod([make_lod(1.0), make_lod(1.0)])
    for name, options, warned in [
        ("a3\\x\\m.p3d", P3dOpenFlags.BIS_FOLDER_EXEMPT, False),
        ("\\DZ\\x\\m.p3d", P3dOpenFlags.BIS_FOLDER_EXEMPT, False),
        ("a3\\x\\m.p3d", 0, True),
        ("mine\\x\\m.p3d", P3dOpenFlags.BIS_FOLDER_EXEMPT, True),
        ("a3\\x\\m.p3d", P3dOpenFlags.GENERIC, True),
    ]:
        p, rc, msg = open_bytes(data, name, options)
        assert rc == 0
        assert ("duplicated physical lods" in msg) == warned, (name, options)


def test_error_codes():
    cases = [
        (make_mlod([make_lod(GEOMETRY)]), 23, "Geolod has no mass masstagg"),
        (make_mlod([make_lod(1.0, taggs=[("#Bogus#", b"")])]), 4, "unknown tagg name #Bogus#"),
        (make_mlod([make_lod(1.0)], b"x" * 40), 7, "residual bytes in file"),
        (make_mlod([make_lod(1.0, mass=[1, 2, 3, 4], taggs=[("#Mass#", bytes(16))])]), 24,
         "mass entered twice in same lod"),
        (make_mlod([make_lod(1.0, taggs=[("#SharpEdges#", bytes(8)), ("#SharpEdges#", bytes(8))])]),
         26, "Sharp edges repeated"),
        (make_mlod([make_lod(1.0, taggs=[("#Property#", bytes(100))])]), 3, "It should be 128"),
        (make_mlod([make_lod(1.0, taggs=[("#Mass#", bytes(12))])]), 3, "is not same as nPoints(4)"),
        (make_mlod([make_lod(1.0, taggs=[("#Selected#", bytes(3))])]), 3, "nPoints(4) + nFaces(2)"),
        (b"MLOD" + struct.pack("<2I", 999, 1), 31, "bad header"),
        (b"JUNKJUNKJUNK", 11, "bad header"),
        (make_mlod([make_lod(1.0)])[:60], 12, "premature EOF"),
        (b"ODOL" + struct.pack("<2I", 20, 1), 100, ""),
    ]
    for data, code, text in cases:
        p, rc, msg = open_bytes(data)
        assert rc == code, (code, rc, msg)
        assert text in msg
    p = DeP3d()
    assert p.ErrorString(23) == "P3D: mass tagg missing"
    assert p.ErrorString(43) == "encrypted p3d"
    assert p.ErrorString(100) == "P3D: unknown odol format"
    assert p.ErrorString(0) == "No Error(s)"
    assert p.ErrorString(7) == "residual bytes in file"
    assert p.ErrorString(999) == "dll Unknown Error"


def test_exit_message_rules():
    p = DeP3d()
    seen = []
    p.GetIO().io_SetStdioCallBack(lambda s: seen.append(s) or True)
    assert p.ExitMessage("f.p3d", 0) == 0 and not seen
    assert p.ExitMessage("f.p3d", 11) == 11 and not seen
    assert p.ExitMessage("f.p3d", 100) == 100 and not seen
    assert p.ExitMessage("f.p3d", 31) == 31
    assert seen == ["\r\nf.p3d DeP3d:bad header\r\n"]


def test_missing_file(tmp_path, capsys):
    p = DeP3d()
    assert p.p3d_Open(tmp_path / "nothing_here", 0, lambda s: True) == 3
    assert "cannot open" in capsys.readouterr().err
    assert p.p3d_UnBinarised(tmp_path / "nothing_here.p3d") == -1


def test_encrypted_and_header_fields():
    head = b"ODOL" + struct.pack("<2I", 75, 0x1234) + b"some\\prefix\0"
    p, rc, msg = open_bytes(head + struct.pack("<2I", 1, 2) + struct.pack("<I", 3))
    assert rc == 43 and p.o3d_isEncrypted()
    assert p.p3d_get_header_prefix() == "some\\prefix"
    assert p.p3d_get_property("class") is None


def test_unbinarised_probe(tmp_path):
    mlod = tmp_path / "m.p3d"
    mlod.write_bytes(plain_model())
    odol_file = tmp_path / "o.p3d"
    odol_file.write_bytes(b"ODOL" + struct.pack("<2I", 73, 0) + b"\0" + struct.pack("<I", 0))
    old = tmp_path / "old.p3d"
    old.write_bytes(b"ODOL" + struct.pack("<2I", 20, 1))
    junk = tmp_path / "junk.p3d"
    junk.write_bytes(b"not a model at all")
    p = DeP3d()
    p.GetIO().io_SetStdioCallBack(lambda s: True)
    assert p.p3d_UnBinarised(mlod) == 1
    assert p.p3d_UnBinarised(str(mlod)[:-4]) == 1         # ".p3d" is appended
    assert p.p3d_UnBinarised(odol_file) == 0
    assert p.p3d_UnBinarised(old) == 0
    assert p.p3d_UnBinarised(junk) == 11
    assert p.p3d_GetLodCount() in (0, 1)                  # engine is left closed
    assert p.p3d_get_lod(0) is None


# -- editing and writing --------------------------------------------------------

def test_set_property():
    p, rc, _ = open_bytes(plain_model())
    assert p.p3d_set_property("class", "House", 1) == 101          # unchanged
    assert p.p3d_set_property("class", "church ", 1) == 0          # value is trimmed
    assert p.p3d_get_property("class", 1) == "church"
    assert p.p3d_set_property("fresh", "1", 0) == 0
    lod0 = p.p3d_get_lod(0)
    assert [t.name for t in lod0.taggs] == ["#Property#", "#EndOfFile#"]
    assert p.p3d_set_property("fresh", "", 0) == 0                 # delete
    assert p.p3d_set_property("fresh", "", 0) == 101
    assert p.p3d_set_property("x", "1", 99) == 101                 # no such physical LOD
    assert p.p3d_set_property("x", "1", 123.0) == 34               # no such resolution
    assert p.p3d_set_property("k" * 64, "v", 0) == 19
    assert p.p3d_set_property("k", "v" * 64, 0) == 19
    # "damage" replaces the legacy spelling
    assert p.p3d_set_property("dammage", "old", 0) == 0
    assert p.p3d_set_property("damage", "tree", 0) == 0
    assert p.p3d_get_property("dammage", 0) is None
    assert p.p3d_get_property("damage", 0) == "tree"
    # a case-only mismatch of the name puts the value into the name
    assert p.p3d_set_property("DAMAGE", "tent", 0) == 0
    assert p.p3d_get_property_table(lod0) == [("tent", "tent")]


def test_create_round_trip(tmp_path):
    data = plain_model()
    p, rc, _ = open_bytes(data)
    out = tmp_path / "copy"
    assert p.p3d_Create(out) == 0
    assert (tmp_path / "copy.p3d").read_bytes() == data
    assert p.Create(tmp_path / "same.p3d", 2) == 0
    assert (tmp_path / "same.p3d").read_bytes() == data
    # an MLOD cannot become an ODOL: code 20 and a header-only file
    assert p.p3d_Create(tmp_path / "odol.p3d", 73) == 20
    assert (tmp_path / "odol.p3d").read_bytes() == b"ODOL" + struct.pack("<2I", 73, 0) + b"\0" + \
        struct.pack("<I", 3)
    assert p.p3d_Create(tmp_path / "origami.p3d", 6) == 20
    assert (tmp_path / "origami.p3d").read_bytes() == b"MLOD" + struct.pack("<2I", 257, 2)


class _FakeEntry:
    def __init__(self, name, data=b""):
        self.name, self.data, self.loaded = name, data, None

    def pbe_GetFilename(self):
        return self.name

    def pbe_GetData(self):
        return self.data

    def pbe_load_entry_from_file(self, path):
        with open(path, "rb") as fh:
            self.loaded = fh.read()
        return True


def test_pbo_entry_arguments():
    data = plain_model()
    entry = _FakeEntry("some\\addon\\model.p3d", data)
    p = DeP3d()
    assert p.p3d_Open(entry, 0, lambda s: True) == 0
    assert p.GetIO().io_GetOpenedFileName() == "some\\addon\\model.p3d"
    assert p.p3d_GetLodCount() == 3
    target = _FakeEntry("out.p3d")
    assert p.p3d_Create(target) == 0
    assert target.loaded == data


def test_extractors_are_empty_for_mlod():
    p, rc, _ = open_bytes(plain_model())
    assert p.p3d_ExtractModelCfg() == "" and p.p3d_ExtractRvmats() == ""
    assert p.p3d_get_skelname() == "" and p.p3d_get_skeleton_bone_name(0) == ""
    assert p.p3d_get_amimation_classes() is None and p.p3d_get_anim_bones() is None


def test_create_sp3x_and_back(tmp_path):
    p, rc, _ = open_bytes(plain_model())
    assert p.p3d_Create(tmp_path / "ofp.p3d", 1) == 0
    q = DeP3d()
    assert q.p3d_Open(tmp_path / "ofp.p3d", 0, lambda s: True) == 0
    assert q.p3d_GetType() == P3DType.MLOD_SP3X
    assert q.p3d_GetTypeStr() == "MLOD SP3X (ofp) : nLods=3\r\n"
    a, b = p.p3d_get_lod(1), q.p3d_get_lod(1)
    assert a.points == b.points and a.normals == b.normals
    assert [(f.n, f.vertices, f.flags, f.texture) for f in a.faces] == \
           [(f.n, f.vertices, f.flags, f.texture) for f in b.faces]
    assert all(f.material == "" for f in b.faces)          # SP3X has no materials
    assert [(t.name, t.data) for t in a.taggs] == [(t.name, t.data) for t in b.taggs]
    assert q.p3d_get_default_path() == ""
    # ... and SP3X -> P3DM gains a blank #UVSET# tagg in front
    assert q.p3d_Create(tmp_path / "arma.p3d", 2) == 0
    r = DeP3d()
    assert r.p3d_Open(tmp_path / "arma.p3d", 0, lambda s: True) == 0
    assert r.p3d_GetType() == P3DType.MLOD_P3DM
    assert r.p3d_get_lod(1).taggs[0].name == "#UVSET#"


def test_remove_obsolete_flags():
    faces = [((0, 1, 2), 0x02000000 | 0x10, "t\\x.paa", ""), ((0, 1, 2), 0x10, "t\\x.paa", "")]
    data = make_mlod([make_lod(1.0, faces=faces, point_flags=0x01000110)])
    p, rc, _ = open_bytes(data)
    assert p.p3d_remove_obsolete_flags() == 1
    lod = p.p3d_get_lod(0)
    assert [f.flags for f in lod.faces] == [0x10, 0x10]
    assert lod.points[0][3] == 0x01000110 & 0xFF00FE0F
    assert p.p3d_remove_obsolete_flags() == 0


def test_delete_lod_is_odol_only():
    p, rc, _ = open_bytes(plain_model())
    assert p.p3d_delete_lod(0) == 40
    assert p.p3d_GetLodCount() == 3


def test_demo_sp3x_file():
    # a bare SP3X LOD (no MLOD container): the OFP demo flavour
    points = [(0, 0, 0), (1, 0, 0), (0, 1, 0)]
    lod = b"SP3X" + struct.pack("<2I", 28, 153) + struct.pack("<4I", 3, 1, 1, 0)
    for pt in points:
        lod += struct.pack("<3fI", *pt, 0)
    lod += struct.pack("<3f", 0, 1, 0)
    lod += b"data\\tex.pac".ljust(32, b"\0") + struct.pack("<I", 3)
    for i in range(4):
        lod += struct.pack("<IIff", i % 3, 0, 0.0, 0.0)
    lod += struct.pack("<I", 0)
    lod += b"TAGG" + b"#EndOfFile#".ljust(64, b"\0") + struct.pack("<I", 0) + struct.pack("<f", 0.0)
    p, rc, msg = open_bytes(lod)
    assert rc == 0
    assert p.p3d_GetType() == P3DType.DEMO_SP3X and p.p3d_IsMlod()
    assert msg == "OFP DEMO SP3X\r\n"
    assert all_names(p) == ["data\\tex.pac"]
    # the same LOD inside an MLOD container
    p, rc, msg = open_bytes(b"MLOD" + struct.pack("<2I", 257, 1) + lod)
    assert rc == 0 and p.p3d_GetType() == P3DType.MLOD_SP3X


# ---------------------------------------------------------------------------
# ODOL building blocks
# ---------------------------------------------------------------------------

def test_lzss_decompress():
    # 4 literals, then a 12 byte back reference with offset 4, then the checksum
    payload = b"abcd" * 4
    stream = bytes([0x0F]) + b"abcd" + bytes([4, 12 - 3]) + struct.pack("<I", sum(payload))
    out, used = odol.lzss_decompress(b"??" + stream + b"tail", 2, 16)
    assert out == payload and used == len(stream)
    with pytest.raises(odol.P3dTextError):
        odol.lzss_decompress(stream[:-4] + b"\0\0\0\0", 0, 16)


def test_lzo_decompress():
    # literal run "abcdefgh", an M2 match (4 bytes back 4), end marker
    stream = bytes([17 + 8]) + b"abcdefgh" + bytes([(3 << 5) | (3 << 2), 0]) + bytes([0x11, 0, 0])
    out, used = odol.lzo1x_decompress(stream + b"xx", 0, 12)
    assert out == b"abcdefghefgh" and used == len(stream)
    with pytest.raises(odol.P3dTextError):
        odol.lzo1x_decompress(stream, 0, 13)


def test_read_array_variants():
    def reader(raw):
        return odol.Reader(raw)
    # plain, count supplied
    assert odol.read_array(reader(b"\1\0\2\0"), 2, 0, 2) == (b"\1\0\2\0", 2)
    # count read from the stream
    raw = struct.pack("<I", 3) + b"abc"
    assert odol.read_array(reader(raw), 1, odol.CA_COUNT_LONG) == (b"abc", 3)
    # "fill" form: one element repeated
    raw = struct.pack("<I", 4) + b"\1" + b"\xAA\xBB"
    assert odol.read_array(reader(raw), 2, odol.CA_COUNT_LONG | odol.CA_LZO | odol.CA_FILL) == \
        (b"\xAA\xBB" * 4, 4)
    # v64+: explicit "not compressed" marker
    raw = struct.pack("<I", 2) + b"\0" + b"hi"
    assert odol.read_array(reader(raw), 1, odol.CA_COUNT_LONG | odol.CA_LZO | odol.CA_EXPLICIT) == \
        (b"hi", 2)
    # small arrays are never compressed before v64, large ones always
    big = b"ab" * 600
    packed = bytes([17 + 2]) + b"ab" + bytes([0x20, 0, 0, (1 << 2), 0])
    # (the hand-made stream above is not valid for 1200 bytes; just prove LZO is attempted)
    with pytest.raises(odol.P3dTextError):
        odol.read_array(reader(struct.pack("<I", 1200) + packed), 1, odol.CA_COUNT_LONG | odol.CA_LZO)
    assert len(big) == 1200
    # an absurd element count cannot be allocated: "Out of memory"
    with pytest.raises(odol.P3dError) as err:
        odol.read_array(reader(struct.pack("<i", -5) + b"\0" * 16), 4, odol.CA_COUNT_LONG | odol.CA_LZO)
    assert err.value.code == 2


def test_exported_helper_classes():
    info = ModelInfo()
    assert info.p3dinfo_get_source_str() == "SBS0_Visual"
    info.sb_source, info.map_type = 4, 22
    assert info.p3dinfo_get_source_str() == "visualex"
    assert info.p3dinfo_get_mapinfo_type_str() == "hide"
    info.byte_indices = bytes([255, 0, 3])
    assert info.p3dinfo_get_byte_indices_table() == [255, 0, 3]
    assert info.p3dinfo_get_bounding_box_visual_minmax() == MinMaxVectors()
    assert info.p3dinfo_get_density_coefficient() == 0.0
    assert info.p3dinfo_get_draw_importance() == 0.0
    assert info.p3dinfo_get_explosion_shielding() == 0.0
    sel = LodNamedSelection(name="x", faces=[1, 2], vertices=[3], sections=[0], weights=b"\xff")
    assert sel.ns_get_face_indices() == [1, 2] and sel.ns_get_point_indices() == [3]
    assert sel.ns_get_section_indices() == [0] and sel.ns_get_texture_weights() == b"\xff"
    assert sel.ns_get_v7_longs() == []
    assert LodProxy("a\\b", (0.0,) * 12, 1, 0).prx_get_bounds() is None


# ---------------------------------------------------------------------------
# DayZ 1.29 / 1.30 (ODOL 55 / 56)
# ---------------------------------------------------------------------------

FIXTURE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "data", "odol56_fixture.p3d")

BOX = [(-1, -1, -1), (1, -1, -1), (1, 1, -1), (-1, 1, -1), (-1, -1, 1), (1, -1, 1), (1, 1, 1), (-1, 1, 1)]
BOX_QUADS = [(0, 3, 2, 1), (4, 5, 6, 7), (0, 1, 5, 4), (1, 2, 6, 5), (2, 3, 7, 6), (3, 0, 4, 7)]

FIXTURE_MODEL_CFG = """class CfgSkeletons
{
	class Default { isDiscrete = 1; skeletonInherit = ""; skeletonBones[] = {}; };
	class bisbox_fixture_skeleton : Default { skeletonBones[] = {"camo", ""}; };
};
class CfgModels
{
	class Default { sectionsInherit = ""; sections[] = {}; skeletonName = ""; };
	class fixture56 : Default
	{
		skeletonName = "bisbox_fixture_skeleton";
		sections[] = {"camo"};
		class Animations
		{
			class turn { type = "rotation"; source = "door"; selection = "camo"; axis = "axis"; minValue = 0; maxValue = 1; angle0 = 0; angle1 = 1.5; };
			class gone { type = "hide"; source = "damage"; selection = "camo"; minValue = 0; maxValue = 1; hideValue = 0.5; };
		};
	};
};
"""


def selection(name, n_points, n_faces, points=(), faces=()):
    """A named selection tagg: one weight byte per point, one flag per face."""
    data = bytearray(n_points + n_faces)
    for i in points:
        data[i] = 1
    for i in faces:
        data[n_points + i] = 1
    return (name, bytes(data))


def fixture_mlod():
    """The source model ``tests/data/odol56_fixture.p3d`` was binarised from
    (as ``fixture56.p3d``, next to a ``model.cfg`` holding FIXTURE_MODEL_CFG)."""
    points = BOX + [(0.5, 0.0, 0.0), (0.5, 0.0, 0.2), (0.5, 0.2, 0.0)]
    faces = [(q, 0, "bisbox\\fixture\\box_co.paa" if i < 3 else "#(argb,8,8,3)color(1,0,0,1,co)",
              "dz\\data\\data\\default.rvmat" if i < 3 else "") for i, q in enumerate(BOX_QUADS)]
    faces.append(((8, 9, 10), 0, "", ""))                      # the proxy's triangle
    visual = make_lod(1.0, points=points, faces=faces, taggs=[
        selection("camo", 11, 7, range(4), range(3)),
        selection("proxy:\\bisbox\\fixture\\part.001", 11, 7, (8, 9, 10), (6,)),
        prop("lodnoshadow", "1"),
    ])
    geometry = make_lod(GEOMETRY, points=BOX, faces=[(q, 0, "", "") for q in BOX_QUADS],
                        mass=[12.5] * 8, taggs=[
                            selection("Component01", 8, 6, range(8), range(6)),
                            prop("class", "house"), prop("map", "house"),
                            prop("placement", "slopelandcontact"), prop("minlod", "1"),
                            prop("avoidgrassupdate", "1"), prop("drawimportance", "0.5")])
    memory = make_lod(MEMORY, points=[(0, 0, 0), (0, 1, 0)], faces=[], taggs=[
        selection("axis", 2, 0, (0, 1)), selection("entry", 2, 0, (0,))])
    return make_mlod([visual, geometry, memory])


def fixture_bytes():
    with open(FIXTURE, "rb") as fh:
        return fh.read()


def to_odol55(data):
    """Rewrite a DayZ ODOL 56 file as the 1.29 format (55): the same stream
    without ModelInfo.minLOD, so every LOD sits four bytes earlier."""
    p, rc, _ = open_bytes(data)
    assert rc == 0 and p.p3d_IsDayz() and p.p3d_GetType() == 56
    n = p.p3d_GetLodCount()
    table = struct.pack("<%dI" % (2 * n), *(p._odol.lod_start + p._odol.lod_end))
    assert data.count(table) == 1
    at = data.index(table)
    moved = struct.pack("<%dI" % (2 * n), *[v - 4 for v in p._odol.lod_start + p._odol.lod_end])
    min_lod = 12 + 4 * n + 177             # behind canBeOccluded, disableCover, drawImportance
    assert data[min_lod:min_lod + 4] == struct.pack("<i", p.p3d_GetModelInfo().min_lod)
    out = data[:at] + moved + data[at + len(table):]
    return b"ODOL" + struct.pack("<I", 55) + out[8:min_lod] + out[min_lod + 4:]


def lineage_neutral(p):
    """What the 55 and 56 readings of one model must agree on."""
    return [(lod.resolution, lod.points, lod.faces, lod.textures, lod.properties,
             [m.name for m in lod.materials], [x.name for x in lod.proxies],
             [(s.name, s.faces, s.vertices) for s in lod.named_selections]) for lod in p._lods]


def test_odol56_fixture_opens():
    p, rc, msg = open_bytes(fixture_bytes(), "fixture56.p3d")
    assert rc == 0
    assert msg == "ODOL 56 (Dayz v1.30) : nLods=3\r\n"
    assert p.p3d_GetType() == P3DType.ODOL_DAYZ_130 and p.p3d_IsDayz()
    assert p.p3d_isBinarised() and p.p3d_IsArmaOdol()
    model = p._odol
    assert model.dayz and model.residue == b""
    assert len(p._lods) == p.p3d_GetLodCount() == 3
    # the file stores the LODs last to first
    f32 = lambda x: struct.unpack("<f", struct.pack("<f", x))[0]
    assert [lod.resolution for lod in p._lods] == [f32(MEMORY), f32(GEOMETRY), 1.0]
    assert max(model.lod_end) == len(fixture_bytes())

    info = p.p3d_GetModelInfo()
    assert info.class_type == "house" and info.p3dinfo_get_mapinfo_type_str() == "house"
    assert info.disable_cover and info.auto_center and info.can_be_occluded
    assert info.p3dinfo_get_draw_importance() == 0.5      # DayZ: in front of the thermal block
    assert info.min_lod == 1                              # new in 56
    assert info.avoid_grass_update is True                # new in 55
    assert info.frequent is False and info.always0 == 0
    assert info.mass == 100.0 and info.min_shadow == 3
    assert info.p3dinfo_get_byte_indices_table()[:2] == [2, 1]      # memory, geometry
    assert info.bbox_min == (-1.0, -1.0, -1.0) and info.bbox_max == (1.0, 1.0, 1.0)
    assert p.p3d_get_dimensions() == (2.0, 2.0)

    assert p.p3d_get_property("class") == "house"
    assert p.p3d_get_property("MINLOD", GEOMETRY) == "1"
    assert p.p3d_get_property("lodnoshadow", 1.0) == "1"
    assert p.p3d_get_property("class", 1.0) is None
    assert p.p3d_needs_land_class() == "house"

    visual = p._find_lod(1.0)
    assert [s.name for s in p.p3d_get_named_selection_table(visual)] == \
        ["camo", "proxy:\\bisbox\\fixture\\part.001"]
    (proxy,) = p.p3d_get_proxy_table(visual)
    assert proxy.name == "\\bisbox\\fixture\\part" and proxy.named_selection_index == 1
    assert p.p3d_get_texture_table(visual) == ["bisbox\\fixture\\box_co.paa",
                                              "#(argb,8,8,3)color(1,0,0,1,co)", ""]
    n = len(p.p3d_get_points_table(visual))
    assert n == visual.vertex_count == len(p.p3d_get_normals_table(visual)) \
        == len(p.p3d_get_uvset_table(visual, 0))
    assert p.p3d_get_nTriangles(visual) + p.p3d_get_nQuads(visual) \
        == len(p.p3d_get_face_table(visual)) == 7
    assert all(max(face) < n for face in p.p3d_get_face_table(visual))
    assert len(p.p3d_get_section_table(visual)) >= 2
    (mat,) = visual.materials
    assert mat.name == "dz\\data\\data\\default.rvmat" and mat.type == 20
    assert len(mat.stage_textures) == 13 and len(mat.stage_transforms) == 8      # a Super shader
    assert [st.texture for st in mat.stage_textures if "\\" in st.texture] == \
        ["dz\\data\\data\\env_land_co.paa"]
    # the rvmat's multiTopProjectionLayer / ...LayerNormal (defaults here)
    assert mat.dayz["projection_a"][0] == -1 and mat.dayz["projection_b"][0] == -1

    assert all_names(p) == ["dz\\data\\data\\default.rvmat", "dz\\data\\data\\env_land_co.paa",
                            "bisbox\\fixture\\box_co.paa", "bisbox\\fixture\\part.p3d",
                            "bisbox\\fixture\\part.p3d"]
    assert all_names(p, P3dFilenameFlags.NO_PROXIES)[-1] == "bisbox\\fixture\\box_co.paa"
    assert all_names(p, P3dFilenameFlags.INCLUDE_PROCEDURAL) == all_names(p)    # no "\\" in them

    skeleton = p.p3d_GetSkeleton()
    assert skeleton.name == p.p3d_get_skelname() == "bisbox_fixture_skeleton"
    assert skeleton.is_discrete and [(b.name, b.parent) for b in skeleton.bones] == [("camo", "")]
    assert [(a.name, a.source, a.type, a.wide) for a in model.animations.classes] == \
        [("turn", "door", 0, False), ("gone", "damage", 9, False)]
    assert len(p.p3d_get_anim_bones()) == 3 * 2
    cfg = p.p3d_ExtractModelCfg()
    assert "class cfgSkeletons\r\n{\r\n\tclass bisbox_fixture_skeleton\r\n" in cfg
    assert "\t\t\tclass turn\r\n" in cfg and 'type="rotation";' in cfg and "angle1 = 1.5;" in cfg
    assert "\t\t\tclass gone\r\n" in cfg and "hideValue = 0.5;" in cfg
    assert cfg.endswith("\t};//</Modelclass>\r\n};//</CfgModels>\r\n")
    rvmats = p.p3d_ExtractRvmats()
    assert "dz\\data\\data\\default.rvmat" in rvmats and "//Type: 20 " in rvmats
    assert 'texture="dz\\data\\data\\env_land_co.paa";' in rvmats


def test_odol56_fixture_matches_its_source():
    src, rc, _ = open_bytes(fixture_mlod())
    assert rc == 0
    dst, rc, _ = open_bytes(fixture_bytes())
    assert rc == 0
    assert sorted(l.resolution for l in src._lods) == sorted(l.resolution for l in dst._lods)
    for a in src._lods:
        b = dst._find_lod(a.resolution)
        # binarize lower-cases selection names; properties come through untouched
        assert sorted(t.name.lower() for t in a.taggs if t.GetTaggType() == TaggType.NAMED_SELECTION) \
            == sorted(s.name for s in b.named_selections)
        assert src.p3d_get_property_table(a) == b.properties
        assert len(src.p3d_get_face_table(a)) == len(dst.p3d_get_face_table(b))
        # vertices are split per normal, never merged below the point count
        assert len(dst.p3d_get_points_table(b)) >= len(src.p3d_get_points_table(a))
        assert set(dst.p3d_get_points_table(b)) == set(src.p3d_get_points_table(a))
        box = MinMaxVectors()
        for point in src.p3d_get_points_table(a):
            box.SetMinMax(point)
        assert (b.bbox_min, b.bbox_max) == (box.min, box.max)
    mine, theirs = set(all_names(src)), set(all_names(dst))
    # the ODOL adds what binarize baked in from the rvmat: its stage texture
    assert theirs - mine == {"dz\\data\\data\\env_land_co.paa"} and mine <= theirs
    assert src.p3d_needs_land_class() == dst.p3d_needs_land_class() == "house"
    assert src.p3d_get_property("map") == dst.p3d_get_property("map") == "house"


def test_odol55_is_56_without_min_lod():
    data56 = fixture_bytes()
    data55 = to_odol55(data56)
    assert len(data55) == len(data56) - 4
    p, rc, msg = open_bytes(data55, "fixture55.p3d")
    assert rc == 0 and msg == "ODOL 55 (Dayz v1.29) : nLods=3\r\n"
    assert p.p3d_GetType() == P3DType.ODOL_DAYZ_129 and p.p3d_IsDayz()
    assert len(p._lods) == 3 and p._odol.residue == b""
    info = p.p3d_GetModelInfo()
    assert info.min_lod == 0 and info.avoid_grass_update is True
    assert info.p3dinfo_get_draw_importance() == 0.5 and info.class_type == "house"
    q, _, _ = open_bytes(data56)
    assert lineage_neutral(p) == lineage_neutral(q)
    assert all_names(p) == all_names(q)
    assert p.p3d_needs_land_class() == "house"
    assert "class turn" in p.p3d_ExtractModelCfg() and p.p3d_ExtractRvmats()
    # bytes behind the last LOD are an error, not a silent stop
    p, rc, msg = open_bytes(data55 + b"\0")
    assert rc == 7 and len(p._lods) == 3


def test_odol56_lineage_detection():
    data = fixture_bytes()
    quiet = lambda *args: None

    def is_dayz(version, blob=data):
        r = odol.Reader(blob)
        r.skip(12)
        answer = odol.OdolReader(r, version, 3, quiet, quiet, quiet).dayz
        assert r.pos == 12                               # a probe leaves the stream alone
        return answer

    assert is_dayz(56) is True
    # the LOD address table has to describe the file: one stray byte and the
    # file is no longer taken for the DayZ format (and then fails as Arma's)
    assert is_dayz(56, data + b"\0") is False
    assert is_dayz(56, data[:-1]) is False
    p, rc, msg = open_bytes(data + b"\0")
    assert not p.p3d_IsDayz() and rc != 0
    assert msg.startswith("ODOL 56 (Arma3) : nLods=3\r\n")
    # the other versions never probe
    assert is_dayz(53) and is_dayz(54) and is_dayz(55)
    assert not is_dayz(52) and not is_dayz(58) and not is_dayz(73)


@pytest.mark.parametrize("version", [55, 56])
def test_dayz_55_56_validation_rules(version):
    def variant(old=None, new=None):
        data = to_odol55(fixture_bytes()) if version == 55 else fixture_bytes()
        if old is not None:
            assert data.count(old) == 1 and len(old) == len(new)
            data = data.replace(old, new)
        return data

    # duplicated resolutions (the header's resolution list)
    data = variant()
    data = data[:20] + data[16:20] + data[24:]
    p, rc, msg = open_bytes(data, "dir\\dup.p3d")
    assert rc == 0 and len(p._lods) == 3
    assert "***warning***dir\\dup.p3d:dup.p3d: duplicated physical lods 0 and 1, resolution" in msg

    # trailing spaces in a property and in a named selection
    p, rc, msg = open_bytes(variant(b"\0class\0house\0", b"\0class\0hous \0"))
    assert rc == 0 and "trailing space(s) detected in property 'class' = 'hous '" in msg
    assert p.p3d_has_trailing_spaces() == 1 and p.p3d_get_property("class") == "hous"
    p, rc, msg = open_bytes(variant(b"\0entry\0", b"\0entr \0"))
    assert rc == 0 and "Named selection 'entr ' has trailing space(s)" in msg
    assert "entr" in [s.name for s in p._find_lod(odol._F32.unpack(odol._F32.pack(MEMORY))[0]).named_selections]

    # a proxy needs its "proxy:" selection, and the two must name the same model
    p, rc, msg = open_bytes(variant(b"\0proxy:\\bisbox\\fixture\\part.001\0",
                                    b"\0proxx:\\bisbox\\fixture\\part.001\0"))
    assert rc == 29 and "missing 'proxy' in named selection proxx:\\bisbox\\fixture\\part.001" in msg
    p, rc, msg = open_bytes(variant(b"\0proxy:\\bisbox\\fixture\\part.001\0",
                                    b"\0proxy:\\bisbox\\fixture\\pork.001\0"))
    assert rc == 29 and "proxy mismatch." in msg

    # ModelInfo's "always zero" still has to be
    data = variant()
    at = data.index(b"\0house\0\0") + 9                  # behind class, destruct type, frequent
    assert data[at:at + 5] == b"\1\0\0\0\0"              # avoidGrassUpdate, then the zero
    p, rc, msg = open_bytes(data[:at + 1] + b"\1" + data[at + 2:])
    assert rc == 13 and "non zero in modelinfo" in msg

    # values that are refused in 53/54 materials are plain data here
    p, rc, msg = open_bytes(variant(struct.pack("<i3f", -1, 30.0, 45.0, 0.0),
                                    struct.pack("<i3f", 3, 50.0, 70.0, 0.0)))
    assert rc == 0 and p._find_lod(1.0).materials[0].dayz["projection_a"] == (3, (50.0, 70.0, 0.0))
    assert "indicator1=3" in p.p3d_ExtractRvmats()
    p, rc, msg = open_bytes(variant(b"dz\\data\\data\\env_land_co.paa", b"dz\\data\\data\\env_land_co.tga"))
    assert rc == 0 and len(p._lods) == 3
    assert "note: stage texture 'dz\\data\\data\\env_land_co.tga' is not a paa or #arg" in msg
    assert "dz\\data\\data\\env_land_co.tga" in all_names(p)


# ---------------------------------------------------------------------------
# real models
# ---------------------------------------------------------------------------

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), os.pardir))
SCRATCH = os.path.join(ROOT, "_work", "tmp", "p3d")


def _first(patterns, limit):
    found = []
    for pattern in patterns:
        hits = sorted(f for f in glob.glob(pattern) if f.isascii())
        found.extend(hits[:limit])
    return found


def _samples():
    files = _first([r"P:\bread*.p3d", r"P:\Bandage*.p3d", r"P:\sausage*.p3d", r"P:\scope*.p3d",
                    r"P:\optic_m68_cco*.p3d"], 4)
    for sub in ("a3", "dayz", "a2", "oa", "ws", "hand"):
        # extracted game models, one folder per ODOL version
        for version_dir in sorted(glob.glob(os.path.join(SCRATCH, sub, "*", ""))):
            files += _first([os.path.join(version_dir, "*.p3d")], 2)
        files += _first([os.path.join(SCRATCH, sub, "*.p3d")], 4)
    return [f for f in files if os.path.getsize(f) < 3_000_000]


SAMPLES = _samples()
needs_samples = pytest.mark.skipif(not SAMPLES, reason="no sample p3d files on this machine")


def _open_real(path):
    p = DeP3d()
    messages = []
    rc = p.p3d_Open(path, 0, lambda s: messages.append(s) or True)
    return p, rc, "".join(messages)


@needs_samples
def test_real_models_open():
    kinds = set()
    for path in SAMPLES:
        p, rc, msg = _open_real(path)
        with open(path, "rb") as fh:
            magic = fh.read(4)
        assert p.p3d_isBinarised() == (magic == b"ODOL"), path
        if rc:
            continue
        kinds.add(p.p3d_GetTypeStr().split(":")[0].strip())
        assert p.p3d_GetTypeStr() in msg
        for i in range(p.p3d_GetLodCount()):
            lod = p.p3d_get_lod(i)
            assert lod is not None, path
            n = len(p.p3d_get_points_table(lod))
            assert p.p3d_get_nTriangles(lod) + p.p3d_get_nQuads(lod) == len(p.p3d_get_face_table(lod))
            if p.p3d_isBinarised():
                assert len(p.p3d_get_normals_table(lod)) == n
                uv = p.p3d_get_uvset_table(lod, 0)
                assert uv is not None and len(uv) == n
                for proxy in p.p3d_get_proxy_table(lod):
                    sel = lod.named_selections[proxy.named_selection_index]
                    assert sel.name.lower().startswith("proxy:")
            assert isinstance(p.p3d_get_lodtype_str(i), str)
    assert kinds


@needs_samples
def test_real_binarised_model_info():
    for path in SAMPLES:
        p, rc, _ = _open_real(path)
        if rc or p.p3d_IsMlod():
            continue
        info = p.p3d_GetModelInfo()
        assert isinstance(info, ModelInfo)
        assert info.p3dinfo_get_mapinfo_type_str() != "unknown"
        assert info.p3dinfo_get_source_str() != "unknown"
        assert len(p._odol.resolutions) == p.p3d_GetLodCount()
        assert p.p3d_get_dimensions() is not None
        return
    pytest.skip("no binarised sample")


@needs_samples
def test_real_binarised_text_extraction():
    rvmats = cfgs = 0
    for path in SAMPLES:
        p, rc, _ = _open_real(path)
        if rc or p.p3d_IsMlod():
            continue
        text = p.p3d_ExtractRvmats()
        has_materials = any(lod.materials for lod in p._lods)
        assert bool(text) == has_materials
        if text:
            rvmats += 1
            assert text.startswith("/" * 68 + "\r\n//ExtractRvmats from " + os.path.basename(path))
            assert text.count("\r\nclass ") >= 1 and "PixelShaderId=" in text
            names = {m.name.lower() for lod in p._lods for m in lod.materials}
            assert text.count("//};end class ") == len(names)
        cfg = p.p3d_ExtractModelCfg()
        if p.p3d_GetSkeleton() is not None:
            cfgs += 1
            assert "class cfgSkeletons\r\n{\r\n\tclass %s\r\n" % p.p3d_get_skelname() in cfg
        if cfg and "class CfgModels" in cfg:
            assert cfg.endswith("\t};//</Modelclass>\r\n};//</CfgModels>\r\n")
    if not rvmats:
        pytest.skip("no binarised sample with materials")


@needs_samples
def test_real_mlod_round_trip(tmp_path):
    done = 0
    for path in SAMPLES:
        with open(path, "rb") as fh:
            data = fh.read()
        if data[:4] != b"MLOD":
            continue
        p, rc, _ = _open_real(path)
        if rc:
            continue
        out = tmp_path / ("rt%d.p3d" % done)
        assert p.p3d_Create(out) == 0
        assert out.read_bytes() == data, path
        done += 1
    if not done:
        pytest.skip("no MLOD sample")


# -- DayZ 1.29 / 1.30 ------------------------------------------------------------

CAPRAIA = r"P:\ngs\isoladicapraia"
CAPRAIA_BUILD = r"P:\temp\capraia_build\ngs\isoladicapraia"
DAYZ_SCRATCH = os.path.join(ROOT, "_work", "tmp", "odol56")


def _dayz_55_56_files():
    files = glob.glob(os.path.join(CAPRAIA, "objects", "**", "*.p3d"), recursive=True)
    files += glob.glob(os.path.join(CAPRAIA_BUILD, "**", "*.p3d"), recursive=True)
    files += glob.glob(os.path.join(SCRATCH, "dayz", "ODOL5[56]", "*.p3d"))
    for sub in ("game56", "fail"):                  # picked out of the game's own PBOs
        files += glob.glob(os.path.join(DAYZ_SCRATCH, sub, "*.p3d"))
    found = []
    for path in files:
        with open(path, "rb") as fh:
            head = fh.read(8)
        if head[:4] == b"ODOL" and struct.unpack("<I", head[4:])[0] in (55, 56):
            found.append(path)
    return found


def _pairs():
    """(MLOD source, the ODOL 56 DayZ's binarize made of it)."""
    pairs = []
    for src_root, dst_root in ((os.path.join(CAPRAIA, "objects"), os.path.join(CAPRAIA_BUILD, "objects")),
                               (os.path.join(CAPRAIA, "tools", "conversion", "a2_mlod"),
                                os.path.join(CAPRAIA, "objects", "a2"))):
        for src in glob.glob(os.path.join(src_root, "**", "*.p3d"), recursive=True):
            dst = dst_root + src[len(src_root):]
            if not os.path.isfile(dst):
                continue
            with open(src, "rb") as a, open(dst, "rb") as b:
                if a.read(4) == b"MLOD" and b.read(4) == b"ODOL":
                    pairs.append((src, dst))
    return pairs


def test_real_dayz_55_56_models_open_completely():
    files = _dayz_55_56_files()
    if not files:
        pytest.skip("no DayZ 1.29 / 1.30 models on this machine")
    versions = set()
    for path in files:
        p, rc, msg = _open_real(path)
        assert rc == 0, (path, rc, msg[-200:])
        assert p.p3d_IsDayz(), path
        versions.add(p.p3d_GetType())
        model = p._odol
        n = p.p3d_GetLodCount()
        assert len(p._lods) == n == len(model.resolutions), path        # every LOD was reached
        assert model.residue == b"" and model.info.always0 == 0, path
        assert sorted(l.index for l in p._lods) == list(range(n)), path
        assert max(model.lod_end) == os.path.getsize(path), path
        assert ("(Dayz v1.29)" if p.p3d_GetType() == 55 else "(Dayz v1.30)") in msg
        for i in range(n):
            lod = p.p3d_get_lod(i)
            count = len(p.p3d_get_points_table(lod))
            assert count == lod.vertex_count == len(p.p3d_get_normals_table(lod)), path
            assert len(p.p3d_get_uvset_table(lod, 0)) == count, path
            faces = p.p3d_get_face_table(lod)
            assert p.p3d_get_nTriangles(lod) + p.p3d_get_nQuads(lod) == len(faces), path
            assert all(v < count for face in faces for v in face), path
            for section in lod.sections:
                assert -1 <= section.material_index < len(lod.materials), path
                assert -1 <= section.common_texture_index < len(lod.textures), path
            for sel in lod.named_selections:
                assert all(v < count for v in sel.vertices) and all(f < len(faces) for f in sel.faces), path
                assert all(s < len(lod.sections) for s in sel.sections), path
            for proxy in p.p3d_get_proxy_table(lod):
                assert lod.named_selections[proxy.named_selection_index].name.lower().startswith("proxy:")
            for mat in lod.materials:
                assert mat.type == 20 and mat.name.lower().endswith(".rvmat"), path
        info = p.p3d_GetModelInfo()
        assert info.p3dinfo_get_source_str() != "unknown" and info.p3dinfo_get_draw_importance() > 0
        assert info.avoid_grass_update in (False, True) and 0 <= info.min_lod <= n
        for name in all_names(p):
            assert name and name[0] != "#"
        value = p.p3d_get_property("class")
        assert p.p3d_needs_land_class() in (None, value.lower() if value else None)
        assert bool(p.p3d_ExtractRvmats()) == any(lod.materials for lod in p._lods)
        cfg = p.p3d_ExtractModelCfg()
        if p.p3d_GetSkeleton() is not None:
            assert "class cfgSkeletons\r\n{\r\n\tclass %s\r\n" % p.p3d_get_skelname() in cfg
        for anim in model.animations.classes:
            assert "class %s\r\n" % anim.name in cfg, path
    assert versions <= {55, 56}


def test_arma_lineage_56_is_still_arma():
    """No game ships the Arma flavour of 56 any more; the reader's idea of it
    is ODOL 58 without the header prefix and the per-LOD shadow table."""
    files = glob.glob(os.path.join(SCRATCH, "*", "ODOL58", "*.p3d"))
    if not files:
        pytest.skip("no ODOL 58 samples on this machine")
    done = 0
    for path in files:
        p, rc, _ = _open_real(path)
        with open(path, "rb") as fh:
            data = fh.read()
        if rc:
            continue
        n = p.p3d_GetLodCount()
        cut = 8 + len(p.p3d_get_header_prefix()) + 1          # the prefix string
        body = data[cut:]
        table = struct.pack("<%dI" % (2 * n), *(p._odol.lod_start + p._odol.lod_end))
        shadow = struct.pack("<%di" % (3 * n), *[v for t in p.p3d_GetModelInfo().preferred_shadow_lods
                                                 for v in t])
        at = body.index(table)
        assert body.count(table) == 1 and body[at - 1 - len(shadow):at - 1] == shadow
        shift = cut - 8 + len(shadow)
        moved = struct.pack("<%dI" % (2 * n), *[v - shift for v in p._odol.lod_start + p._odol.lod_end])
        data56 = (b"ODOL" + struct.pack("<I", 56) + body[:at - 1 - len(shadow)]
                  + body[at - 1:at] + moved + body[at + len(table):])
        q, rc, msg = open_bytes(data56)
        assert rc == 0 and not q.p3d_IsDayz(), path
        assert msg.startswith("ODOL 56 (Arma3) : nLods=%d\r\n" % n)
        assert len(q._lods) == n and all_names(q) == all_names(p)
        assert q._odol.residue == p._odol.residue
        done += 1
    if not done:
        pytest.skip("no usable ODOL 58 sample")


def test_mlod_against_its_dayz_binarised_model():
    pairs = _pairs()
    if not pairs:
        pytest.skip("no MLOD / ODOL 56 pairs on this machine")
    compared = 0
    for src_path, dst_path in pairs:
        src, rc, _ = _open_real(src_path)
        if rc:                                   # e.g. 23: a geometry LOD without mass
            continue
        dst, rc, _ = _open_real(dst_path)
        assert rc == 0 and dst.p3d_IsDayz(), dst_path
        # binarize drops the edit LODs (20000..20999); the rest survives
        kept = [lod for lod in src._lods if not 20000.0 <= lod.resolution < 21000.0]
        assert sorted(l.resolution for l in kept) == sorted(l.resolution for l in dst._lods), src_path
        expect = set()
        for a in kept:
            b = dst._find_lod(a.resolution)
            # named selections: lower-cased, and the "-name" working selections are gone
            mine = {t.name.lower() for t in a.taggs if t.GetTaggType() == TaggType.NAMED_SELECTION}
            assert {s for s in mine if not s.startswith("-")} == {s.name for s in b.named_selections}, src_path
            assert [(k.lower(), v.lower()) for k, v in src.p3d_get_property_table(a)] == \
                [(k.lower(), v.lower()) for k, v in b.properties], src_path
            assert len(dst.p3d_get_face_table(b)) <= 2 * len(src.p3d_get_face_table(a)), src_path
            for face in a.faces:
                expect.update(n for n in (face.texture, face.material) if "\\" in n and n[0] != "#")
            for tagg in a.taggs:
                low = tagg.name.lower()
                if low.startswith("proxy:") and "\\" in low:
                    expect.add(low[6:].lstrip("\\").rsplit(".", 1)[0] + ".p3d")
        # every file the kept LODs name is named by the ODOL too (source
        # textures as .paa); on top come the stage textures and surface
        # files binarize baked in from the rvmats
        def norm(name):
            name = name.lower().lstrip("\\")
            stem, ext = os.path.splitext(name)
            return stem + ".paa" if ext in (".tga", ".png") else name
        mine = {norm(n) for n in expect}
        theirs = {norm(n) for n in all_names(dst)}
        assert mine <= theirs, (src_path, sorted(mine - theirs))
        assert all(os.path.splitext(n)[1] in (".paa", ".bisurf") for n in theirs - mine), src_path
        assert src.p3d_needs_land_class() == dst.p3d_needs_land_class(), src_path
        compared += 1
    assert compared


