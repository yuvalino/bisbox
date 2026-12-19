"""Tests for bisbox.depbo.rtm (DeRtm).

Synthetic files are built here with ``struct`` so something always runs; the
tests against real game files skip when those
are not installed.
"""

import os
import struct

import pytest

from bisbox.depbo.rtm import DeRtm, RtmError, RtmType

IDENTITY = (1.0, 0, 0, 0, 1.0, 0, 0, 0, 1.0)
COW_RTM = r'P:\ca\animals2\cow\data\anim\cowdeath.rtm'


# ---------------------------------------------------------------------- builders

def name32(name):
    return name.encode('latin-1').ljust(32, b'\0')


def plain_rtm(bones, times, matrices, vertex=(0.0, 0.0, 0.0), props=None):
    """matrices[frame][bone] = 12 floats."""
    out = b''
    if props:
        out += b'RTM_MDAT' + struct.pack('<ii', 0, len(props))
        for name, value, when in props:
            out += struct.pack('<f', when) + bytes((len(name),)) + name.encode() \
                + bytes((len(value),)) + value.encode()
    out += b'RTM_0101' + struct.pack('<3f', *vertex) + struct.pack('<ii', len(times), len(bones))
    out += b''.join(name32(b) for b in bones)
    for when, frame in zip(times, matrices):
        out += struct.pack('<f', when)
        for bone, matrix in zip(bones, frame):
            out += name32(bone) + struct.pack('<12f', *matrix)
    return out


def half(value):
    """Encode a float in the rtm position packing (exact for the values used here)."""
    if value == 0:
        return 0
    sign = 0x8000 if value < 0 else 0
    value = abs(value)
    exponent = 15
    while value >= 2.0:
        value /= 2.0
        exponent += 1
    while value < 1.0:
        value *= 2.0
        exponent -= 1
    return sign | exponent << 10 | int(round((value - 1.0) * 1024))


def packed(quat=(0, 0, 0, 16384), pos=(0.0, 0.0, 0.0)):
    return struct.pack('<4h3H', *quat, *(half(p) for p in pos))


def lzo_literal(data):
    n = len(data)
    assert n > 238
    zeros, last = divmod(n - 18, 255)
    if last == 0:
        zeros, last = zeros - 1, 255
    return b'\0' + b'\0' * zeros + bytes((last,)) + data + b'\x11\0\0'


def bmtr_array(raw, count, version, compress=False):
    out = struct.pack('<i', count)
    if not count:
        return out
    if version == 5:
        return out + (b'\x02' + lzo_literal(raw) if compress else b'\0' + raw)
    return out + (lzo_literal(raw) if len(raw) >= 1024 else raw)


def bmtr(version, bones, times, frames, vertex=(0.0, 0.0, 0.0), props=(), compress=False):
    """frames[frame] = list of 14 byte packed transforms."""
    out = b'BMTR' + struct.pack('<i', version) + b'\x01'
    out += struct.pack('<3f', *vertex) + struct.pack('<i', len(times))
    out += struct.pack('<iii', 0, len(bones), len(bones))
    out += b''.join(b.encode() + b'\0' for b in bones)
    if version >= 4:
        out += struct.pack('<ii', 0, len(props))
        for ident, name, when, value in props:
            out += struct.pack('<I', ident) + name.encode() + b'\0' \
                + struct.pack('<f', when) + value.encode() + b'\0'
    out += bmtr_array(struct.pack('<%df' % len(times), *times), len(times), version, compress)
    for frame in frames:
        out += bmtr_array(b''.join(frame), len(bones), version, compress)
    return out


def matrix(pos, rot=IDENTITY):
    return tuple(rot) + tuple(pos)


def two_bone_plain():
    bones = ['Hips', 'Head']
    times = [0.0, 0.5, 1.0]
    frames = [[matrix((0.0, 1.0 + f, 0.0)), matrix((0.25, 2.0, -0.5 * f))] for f in range(3)]
    return bones, times, frames


def opened(data, **kwargs):
    rtm = DeRtm()
    errors = []
    rtm.err_callback = errors.append
    code = rtm.rtm_Open(data, **kwargs)
    return rtm, code, errors


# ---------------------------------------------------------------------- plain rtm

def test_plain_open_and_accessors(tmp_path):
    bones, times, frames = two_bone_plain()
    path = tmp_path / 'walk.rtm'
    path.write_bytes(plain_rtm(bones, times, frames, vertex=(0.0, 0.0, 1.5)))
    rtm = DeRtm()
    assert rtm.rtm_UnBinarised(path) == 1
    assert rtm.rtm_Open(str(path)) == 0
    assert rtm.rtm_GetType() == RtmType.UNBINARISED == 0
    assert rtm.rtm_TypeStr() == 'UNbinarised'
    assert rtm.rtm_GetVertex() == (0.0, 0.0, 1.5)
    assert rtm.rtm_GetFrameCount() == 3
    assert rtm.rtm_GetBoneCount() == 2
    assert [rtm.rtm_GetBoneName(i) for i in range(2)] == bones
    assert rtm.rtm_GetBoneName(-1) == ''
    assert rtm.rtm_GetBoneParentName(1) == ''
    assert [rtm.rtm_GetFrameTime(i) for i in range(3)] == times
    assert rtm.rtm_GetTransform(2, 1) == frames[2][1]
    assert rtm.rtm_decode_property_values() == (0, 'none\r\n')
    assert rtm.GetIO() is None
    rtm.Close()
    assert rtm.rtm_GetFrameCount() == 0 and rtm.rtm_GetBoneCount() == 0


def test_plain_roundtrip_and_extension_default(tmp_path):
    bones, times, frames = two_bone_plain()
    data = plain_rtm(bones, times, frames)
    rtm, code, _ = opened(data, name='mem.rtm')
    assert code == 0
    assert rtm.rtm_Create(tmp_path / 'out') == 0          # ".rtm" is appended
    assert (tmp_path / 'out.rtm').read_bytes() == data
    assert rtm.rtm_Create(tmp_path / 'same.rtm', 0) == 0
    assert (tmp_path / 'same.rtm').read_bytes() == data
    assert DeRtm().rtm_Open(tmp_path / 'out') == 0         # and looked for on open


def test_plain_mdat_properties(tmp_path):
    bones, times, frames = two_bone_plain()
    props = [('StepSound', '', 0.065), ('Fire', 'left', 0.5)]
    data = plain_rtm(bones, times, frames, props=props)
    rtm, code, _ = opened(data)
    assert code == 0 and rtm.rtm_GetType() == 0
    count, text = rtm.rtm_decode_property_values()
    assert count == 2
    assert text == 'StepSound = `` @ 0.065\r\nFire = `left` @ 0.500\r\n'
    assert rtm.rtm_Create(tmp_path / 'p.rtm') == 0
    assert (tmp_path / 'p.rtm').read_bytes() == data


def test_plain_remove_bone(tmp_path):
    bones, times, frames = two_bone_plain()
    rtm, code, _ = opened(plain_rtm(bones, times, frames))
    assert code == 0
    assert rtm.rtm_remove_bone(5) == 0
    assert rtm.rtm_remove_bone(0) == 1
    assert rtm.rtm_GetBoneCount() == 1 and rtm.rtm_GetBoneName(0) == 'Head'
    assert rtm.rtm_GetTransform(1, 0) == frames[1][1]
    assert rtm.rtm_Create(tmp_path / 'one.rtm') == 0
    expect = plain_rtm(['Head'], times, [[f[1]] for f in frames])
    assert (tmp_path / 'one.rtm').read_bytes() == expect


def test_plain_cannot_be_binarised(tmp_path):
    rtm, code, errors = opened(plain_rtm(*two_bone_plain()))
    assert code == 0
    assert rtm.rtm_Create(tmp_path / 'b.rtm', 3) == RtmError.CANT_CREATE_BINARY == 17
    assert not (tmp_path / 'b.rtm').exists()


# ---------------------------------------------------------------------- errors

def test_error_strings():
    rtm = DeRtm()
    assert rtm.ErrorString(0) == 'No Error(s)'
    assert rtm.ErrorString(12) == 'premature EOF'
    assert rtm.ErrorString(14) == 'RTM unknown signature'
    assert rtm.ErrorString(18) == 'RTM there is no skeleton or it does not match the rtm bones'
    assert rtm.ErrorString(24) == 'bone name mismatch'
    assert rtm.ErrorString(99) == 'dll Unknown Error'


def test_exit_message():
    rtm = DeRtm()
    seen = []
    rtm.err_callback = seen.append
    assert rtm.ExitMessage('x.rtm', 0) == 0
    assert rtm.ExitMessage('x.rtm', 11) == 11
    assert rtm.ExitMessage('x.rtm', -1) == -1
    assert rtm.ExitMessage('x.rtm', 100) == 100
    assert seen == []
    assert rtm.ExitMessage('x.rtm', 14) == 14
    assert seen == ['\nx.rtm DeRtm:RTM unknown signature\n']


def test_open_failures(tmp_path):
    bones, times, frames = two_bone_plain()
    good = plain_rtm(bones, times, frames)

    rtm, code, errors = opened(str(tmp_path / 'missing.rtm'))
    assert code == 3 and 'DeRtm:invalid/faulty file' in errors[0]
    assert DeRtm().rtm_UnBinarised(tmp_path / 'missing.rtm') == -1

    assert opened(b'JUNKJUNK' + good)[1] == RtmError.UNKNOWN_SIGNATURE
    assert DeRtm().rtm_UnBinarised(b'JUNKJUNK') == -1
    assert DeRtm().rtm_UnBinarised(b'RT') == -1
    assert opened(b'BMTR' + struct.pack('<i', 2) + b'\x01' + bytes(40))[1] == 14   # old version
    assert opened(good[:-10])[1] == RtmError.PREMATURE_EOF
    assert opened(good + b'\0')[1] == RtmError.RESIDUAL_BYTES

    wrong = bytearray(good)
    wrong[28 + 64 + 4] = ord('X')                       # first bone name inside frame 0
    assert opened(bytes(wrong))[1] == RtmError.BONE_NAME_MISMATCH

    binary = bmtr(3, ['a', 'b'], [0.0], [[packed(), packed()]])
    assert opened(binary)[1] == 0
    counts = bytearray(binary)
    struct.pack_into('<i', counts, 29, 3)               # first of the two bone counts
    assert opened(bytes(counts))[1] == RtmError.BONE_DUPLICATE
    flag = bytearray(binary)
    struct.pack_into('<i', flag, 25, 7)
    rtm, code, errors = opened(bytes(flag), name='f.rtm')
    assert code == 11 and errors == ['\nf.rtm: not a bool E\n']
    frames_off = bytearray(binary)
    struct.pack_into('<i', frames_off, 21, 2)           # header says two frames
    assert opened(bytes(frames_off))[1] == RtmError.INVALID_FRAME


# ---------------------------------------------------------------------- binarised

@pytest.mark.parametrize('version', [3, 4, 5])
def test_bmtr_decode(version):
    bones = ['root', 'child', 'tip']
    # 90 degrees about the stored z axis: q = (0, 0, sin45, cos45) * 16384
    turn = (0, 0, 11585, 11585)
    frames = [
        [packed(pos=(1.0, 2.0, 4.0)), packed(pos=(0.5, 0.0, 0.0)), packed()],
        [packed(turn, (0.0, 1.0, 0.0)), packed(pos=(1.0, 0.0, 0.0)), packed(pos=(0.0, 0.0, 0.25))],
    ]
    props = [(0, 'StepSound', 0.25, 'x')] if version >= 4 else []
    data = bmtr(version, bones, [0.0, 1.0], frames, vertex=(1.0, 2.0, 3.0), props=props)
    rtm, code, _ = opened(data)
    assert code == 0
    assert rtm.rtm_UnBinarised(data) == 0
    rtm, code, _ = opened(data, skeleton={'root': '', 'child': 'root', 'tip': 'child'})
    assert code == 0
    assert rtm.rtm_GetType() == version
    assert 'binarised' in rtm.rtm_TypeStr()
    assert rtm.rtm_GetVertex() == (1.0, 2.0, 3.0)
    assert [rtm.rtm_GetFrameTime(i) for i in range(2)] == [0.0, 1.0]
    assert rtm.rtm_GetBoneParentName(2) == 'child' and rtm.rtm_GetBoneParentName(0) == ''
    # x and z are mirrored by the unpacking, children chain through their parents
    assert rtm.rtm_GetTransform(0, 0) == matrix((-1.0, 2.0, -4.0))
    assert rtm.rtm_GetTransform(0, 1) == matrix((-1.5, 2.0, -4.0))
    assert rtm.rtm_GetTransform(0, 2) == matrix((-1.5, 2.0, -4.0))
    root = rtm.rtm_GetTransform(1, 0)
    assert root == pytest.approx((0, 1, 0, -1, 0, 0, 0, 0, 1, 0, 1, 0), abs=1e-4)
    # child sits at local (-1, 0, 0); rotated by the root that is (0, -1, 0), plus (0, 1, 0)
    assert rtm.rtm_GetTransform(1, 1)[9:] == pytest.approx((0.0, 0.0, 0.0), abs=1e-4)
    assert rtm.rtm_GetTransform(1, 2)[9:] == pytest.approx((0.0, 0.0, -0.25), abs=1e-4)
    count, text = rtm.rtm_decode_property_values()
    assert (count, text) == ((1, 'StepSound = `x` @ 0.250\r\n') if props else (0, 'none\r\n'))


def test_bmtr_without_skeleton_is_parent_relative_and_cannot_be_debinarised(tmp_path):
    data = bmtr(3, ['root', 'child'], [0.0],
                [[packed(pos=(1.0, 0.0, 0.0)), packed(pos=(0.0, 2.0, 0.0))]])
    rtm, code, _ = opened(data)
    assert code == 0
    assert rtm.rtm_GetTransform(0, 1) == matrix((0.0, 2.0, 0.0))
    assert rtm.rtm_Create(tmp_path / 'plain.rtm', 0) == RtmError.NO_SKELETON == 18
    assert rtm.rtm_Create(tmp_path / 'same.rtm') == 0
    assert (tmp_path / 'same.rtm').read_bytes() == data


@pytest.mark.parametrize('version', [3, 5])
def test_bmtr_lzo_arrays_and_rewrite(tmp_path, version):
    nframes = 300                               # 1200 bytes of frame times: compressed in v3
    bones = ['b%02d' % i for i in range(80)]    # 1120 bytes per frame
    times = [i / (nframes - 1) for i in range(nframes)]
    frames = [[packed(pos=(float(f % 7), float(b % 5), 0.5)) for b in range(len(bones))]
              for f in range(nframes)]
    data = bmtr(version, bones, times, frames, compress=True)
    rtm, code, errors = opened(data)
    assert code == 0, errors
    assert rtm.rtm_GetFrameCount() == nframes and rtm.rtm_GetBoneCount() == 80
    assert rtm.rtm_GetFrameTime(299) == 1.0
    assert rtm.rtm_GetTransform(13, 7)[9:] == (-6.0, 2.0, -0.5)
    for target in (3, 4, 5):
        out = tmp_path / ('v%d.rtm' % target)
        assert rtm.rtm_Create(out, target) == 0
        again, code, errors = opened(out.read_bytes())
        assert code == 0, errors
        assert again.rtm_GetType() == target
        assert again.rtm_GetTransform(299, 79) == rtm.rtm_GetTransform(299, 79)
        assert [again.rtm_GetFrameTime(i) for i in range(nframes)] == \
            [rtm.rtm_GetFrameTime(i) for i in range(nframes)]


def test_bmtr_bad_compression(tmp_path):
    data = bytearray(bmtr(5, ['a'], [0.0], [[packed()]]))
    data[-15] = 1                                # flag byte of the only frame array
    rtm, code, errors = opened(bytes(data), name='z.rtm')
    assert code == 11 and errors == ['\nz.rtm: internal error:v64 compression flag\n']
    data[-15] = 2                                # "compressed", but the payload is no lzo stream
    data[-14:] = b'\xff' * 14
    assert opened(bytes(data), name='z.rtm')[1] in (11, 12)


def test_debinarise_with_model_cfg(tmp_path):
    cfg = tmp_path / 'model.cfg'
    cfg.write_text('''
        // a comment with class CfgSkeletons { in it
        class CfgSkeletons {
            class Default { isDiscrete = 1; skeletonInherit = ""; skeletonBones[] = {}; };
            class Other : Default { skeletonBones[] = {"wheel", ""}; };
            class Man : Default {
                skeletonBones[] = {
                    "Root", "",      /* top */
                    "Child", "Root",
                    "Tip", "Child"
                };
            };
        };
    ''')
    frames = [[packed(pos=(1.0, 0.0, 0.0)), packed(pos=(0.0, 2.0, 0.0)), packed(pos=(0.0, 0.0, 4.0))]]
    data = bmtr(4, ['root', 'child', 'tip'], [0.0], frames, props=[(0, 'Snd', 0.5, 'v')])
    rtm = DeRtm()
    said = []
    assert rtm.rtm_Open(data, 0, said.append, str(cfg), name='m.rtm') == 0
    assert said == ['matching skeleton from %s...\n' % cfg, 'ok\n']
    assert rtm.rtm_GetBoneName(0) == 'Root'             # the cfg's spelling wins
    assert rtm.rtm_GetBoneParentName(2) == 'Child'
    out = tmp_path / 'plain.rtm'
    assert rtm.rtm_Create(out, 0) == 0
    plain = DeRtm()
    assert plain.rtm_Open(out) == 0 and plain.rtm_GetType() == 0
    assert plain.rtm_GetTransform(0, 2) == matrix((-1.0, 2.0, -4.0))
    assert plain.rtm_decode_property_values() == (1, 'Snd = `v` @ 0.500\r\n')
    assert out.read_bytes().startswith(b'RTM_MDAT')

    # a skeleton that does not know the bones
    errors = []
    rtm.err_callback = errors.append
    other = tmp_path / 'other.cfg'
    other.write_text('class CfgSkeletons { class A { skeletonBones[] = {"x", ""}; }; };')
    said.clear()
    assert rtm.rtm_Open(data, 0, said.append, other, name='m.rtm') == RtmError.NO_SKELETON
    assert said[-1] == 'failed\n'
    assert errors[0] == 'none or not all rtm bones found in cfg\n'
    assert rtm.rtm_Open(data, 0, said.append, tmp_path / 'skeleton.txt') == 7
    assert 'skelfile is not a cfg or p3d\n' in said
    assert rtm.rtm_Open(data, 0, None, tmp_path / 'no.p3d') == RtmError.BAD_P3D


def test_binary_remove_bone():
    data = bmtr(3, ['root', 'mid', 'tip'], [0.0],
                [[packed(pos=(1.0, 0.0, 0.0)), packed(pos=(0.0, 2.0, 0.0)), packed(pos=(0.0, 0.0, 4.0))]])
    rtm, code, _ = opened(data, skeleton=[('root', ''), ('mid', 'root'), ('tip', 'mid')])
    assert code == 0
    assert rtm.rtm_remove_bone(1) == 1
    assert [rtm.rtm_GetBoneName(i) for i in range(rtm.rtm_GetBoneCount())] == ['root', 'tip']
    assert rtm.rtm_GetBoneParentName(1) == ''
    assert rtm.rtm_GetTransform(0, 1) == matrix((0.0, 0.0, -4.0))


# ---------------------------------------------------------------------- rtm_validate_cfg

class FakeEntry:
    """Shaped like a rap_entry of a skeleton class."""

    def __init__(self, name, bones):
        self._name, self._bones = name, bones

    def rpe_get_name(self):
        return self._name

    def rpe_get_array(self, name):
        assert name is None
        return self._bones


def test_validate_cfg(tmp_path):
    bones, times, frames = two_bone_plain()
    path = tmp_path / 'anim.rtm'
    path.write_bytes(plain_rtm(bones, times, frames))
    rtm = DeRtm()
    errors = []
    rtm.err_callback = errors.append

    full = ['hips', '', 'HEAD', 'hips']
    assert rtm.rtm_validate_cfg({'name': 'Man', 'skeletonBones': full}, path) is True
    assert rtm.rtm_validate_cfg(('Man', [('Hips', ''), ('Head', 'Hips')]), path) is True
    assert rtm.rtm_validate_cfg(FakeEntry('Man', full), str(path)) is True
    assert errors == []

    # only the even elements are bones: "head" as a parent does not count
    assert rtm.rtm_validate_cfg(FakeEntry('Man', ['hips', 'head']), path) is True
    assert errors == ["\n***warning***%s:skeleton class 'Man' is missing rtm bone 'Head'\n\n" % path]

    errors.clear()
    assert rtm.rtm_validate_cfg({'name': 'Man', 'skeletonBones': full}, tmp_path / 'no.rtm') is False
    assert errors[-1] == 'invalid/faulty file\n'


def test_validate_cfg_warning_as_error(tmp_path):
    class Classes:
        def get_warnings_errors_or_both(self, which):
            return 0x2000000

    class Dll:
        def dll_get_warnings_and_errors(self):
            return Classes()

    path = tmp_path / 'anim.rtm'
    path.write_bytes(plain_rtm(*two_bone_plain()))
    rtm = DeRtm(Dll())
    errors = []
    rtm.err_callback = errors.append
    assert rtm.rtm_validate_cfg(('Man', ['hips', '']), path) is False
    assert errors[-1] == 'this warning is set as an error\n'


# ---------------------------------------------------------------------- real files

needs_cow = pytest.mark.skipif(not os.path.isfile(COW_RTM), reason='Arma 2 sample data not present')


@needs_cow
def test_real_a2_rtm(tmp_path):
    rtm = DeRtm()
    assert rtm.rtm_UnBinarised(COW_RTM) == 0
    assert rtm.rtm_Open(COW_RTM) == 0
    assert rtm.rtm_GetType() == 3
    assert (rtm.rtm_GetFrameCount(), rtm.rtm_GetBoneCount()) == (34, 29)
    assert rtm.rtm_GetFrameTime(0) == 0.0 and rtm.rtm_GetFrameTime(33) == 1.0
    assert rtm.rtm_Create(tmp_path / 'copy.rtm') == 0
    with open(COW_RTM, 'rb') as handle:
        assert (tmp_path / 'copy.rtm').read_bytes() == handle.read()


