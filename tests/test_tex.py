"""DePax (paa/pac) and DeTex (texHeaders.bin, texture-name suffixes).

Synthetic textures built here always run.  Game textures from P: are used
when present.
"""

import os
import struct

import pytest

from bisbox.depbo._lz import lzo1x_compress_stored, lzss_compress
from bisbox.depbo.tex import (DePax, DePaxErrors, DeTex, DeTexErrors, DtxOptions,
                              PaxFormat, PaxOptions, PaxSuffix, PAX_SUFFIXES, TexBody,
                              mip_data)

SAMPLES = r'P:\ca\a10\data'
quiet = lambda text: True


# ---------------------------------------------------------------------------
# building textures
# ---------------------------------------------------------------------------

def tagg(name: str, payload: bytes) -> bytes:
    return b'GGAT' + name.encode() + struct.pack('<I', len(payload)) + payload


def rle(data: bytes) -> bytes:
    out = bytearray()
    for i in range(0, len(data), 128):
        chunk = data[i:i + 128]
        out.append(len(chunk) - 1)
        out += chunk
    return bytes(out)


def mip(w, h, data, pack=None, marked=False) -> bytes:
    """One mipmap; ``pack`` is 'lzo', 'lzss', 'rle' or None for stored."""
    stored = {'lzo': lzo1x_compress_stored, 'lzss': lzss_compress, 'rle': rle,
              None: bytes}[pack](data)
    out = struct.pack('<HH', 1234, 8765) if marked else b''
    out += struct.pack('<HH', w | (0x8000 if pack == 'lzo' else 0), h)
    return out + struct.pack('<I', len(stored))[:3] + stored


def make_paa(fmt, mips, *, avg=None, maxc=None, flag=None, swiz=None, proc=None,
             offsets=True, palette=None) -> bytes:
    """Assemble a paa; the offsets tagg is filled in from the real positions."""
    head = b'' if fmt in (0, 0x4747) else struct.pack('<H', fmt)
    if avg is not None:
        head += tagg('CGVA', struct.pack('<I', avg))
    if maxc is not None:
        head += tagg('CXAM', struct.pack('<I', maxc))
    if flag is not None:
        head += tagg('GALF', struct.pack('<I', flag))
    if swiz is not None:
        head += tagg('ZIWS', struct.pack('<I', swiz))
    if proc is not None:
        head += tagg('CORP', proc)
    pal = struct.pack('<H', len(palette) // 3) + palette if palette else b'\0\0'
    start = len(head) + (76 if offsets else 0) + len(pal)
    table = []
    for m in mips:
        table.append(start)
        start += len(m)
    if offsets:
        head += tagg('SFFO', struct.pack('<16I', *(table + [0] * (16 - len(table)))))
    return head + pal + b''.join(mips) + bytes(6)


def dxt1_block(c0, c1, indices) -> bytes:
    bits = 0
    for i, v in enumerate(indices):
        bits |= v << (2 * i)
    return struct.pack('<HHI', c0, c1, bits)


def opened(data, options=0, **kw):
    pax = DePax()
    text = []
    code = pax.pax_Open(data, options, text.append, **kw)
    return pax, code, ''.join(text)


def pixels(pax, mip_index=0, **kw):
    """pax_get_rgba as rows (bottom row first) of 0xAARRGGBB integers."""
    raw = pax.pax_get_rgba(mip_index, **kw)
    w = pax.pax_get_w(mip_index)
    values = struct.unpack('<%dI' % (len(raw) // 4), raw)
    return [list(values[i:i + w]) for i in range(0, len(values), w)]


RED, GREEN, BLUE, WHITE = 0xF800, 0x07E0, 0x001F, 0xFFFF


def simple_dxt1() -> bytes:
    # 8x4: left block four horizontal stripes (red, green, 2/3 mix, 1/3 mix),
    # right block solid blue;  4x4: solid white
    left = dxt1_block(RED, GREEN, [0] * 4 + [1] * 4 + [2] * 4 + [3] * 4)
    right = dxt1_block(BLUE, BLUE, [0] * 16)
    small = dxt1_block(WHITE, 0, [0] * 16)
    return make_paa(0xFF01, [mip(8, 4, left + right), mip(4, 4, small)],
                    avg=0xFF112233, maxc=0xFFFFFFFF)


# ---------------------------------------------------------------------------
# DePax: header
# ---------------------------------------------------------------------------

def test_open_dxt1_header():
    data = simple_dxt1()
    pax, code, text = opened(data, name='t_co.paa')
    assert code == 0
    assert text == ('Type: DXT1\r\nAVGC: FF112233\r\nMAXC: FFFFFFFF\r\nOFFS: 2 entries\r\n'
                    'MipMaps\n'
                    '   8 x    4 outsize 0x80 encodedsize 0x10  disksize      19\n'
                    '   4 x    4 outsize 0x40 encodedsize 0x8  disksize      11\n')
    assert pax.pax_get_format() == PaxFormat.DXT1 == 0xFF01
    assert pax.pax_GetTypeStr(pax.pax_get_format()) == 'DXT1'
    assert pax.pax_get_average_color() == 0xFF112233
    assert pax.pax_get_max_color() == 0xFFFFFFFF and pax.pax_get_max_color_valid()
    assert pax.pax_get_flag() == 0
    assert pax.pax_get_nMipMaps() == 2
    assert (pax.pax_get_w(), pax.pax_get_h()) == (8, 4)
    assert (pax.pax_get_w(1), pax.pax_get_h(1)) == (4, 4)
    assert (pax.pax_get_w(5), pax.pax_get_h(5)) == (0, 0)
    assert pax.pax_get_dummy_offset() == len(data)
    assert pax.pax_get_taggs() == ['CGVA', 'CXAM', 'SFFO']
    first = pax.pax_get_mipmap()
    assert pax.pax_get_mip_data(first) == mip_data(8, 4, 112) == (8, 4, 112)
    assert pax.pax_get_mip_data(first.next) == (4, 4, 112 + 23)
    assert first.next.next is None
    assert pax.pax_get_offsets() == [112, 135]
    assert [m.compression for m in pax.pax_get_mipmaps()] == ['raw', 'raw']
    pax.Close()
    assert pax.pax_get_nMipMaps() == 2          # header values survive Close


def test_type_strings():
    pax = DePax()
    expected = {0xFF01: 'DXT1', 0xFF02: 'DXT2', 0xFF03: 'DXT3', 0xFF04: 'DXT4',
                0xFF05: 'DXT5', 0x4444: 'RGB4', 0x1555: 'RGB5', 0x8888: 'RGB8',
                0x8080: 'GREY', 0x4747: 'INDX', 0: 'DEMO', 0x1234: 'DEMO', 0xFF06: 'DEMO'}
    for fmt, text in expected.items():
        assert pax.pax_GetTypeStr(fmt) == text


def test_format_mask_option():
    data = simple_dxt1()
    for options, code in ((0, 0), (PaxOptions.DXT1, 0), (PaxOptions.DXT1 | PaxOptions.DXT5, 0),
                          (PaxOptions.DXT5, -1), (0x7FF & ~2, -1)):
        text = []
        assert DePax().pax_Open(data, options, text.append) == code
        if code == -1:
            assert text == []                   # refused without a word
    cases = {0xFF02: 4, 0xFF03: 8, 0xFF04: 0x10, 0xFF05: 0x20, 0x4444: 0x40,
             0x1555: 0x80, 0x8888: 0x100, 0x8080: 0x200}
    for fmt, bit in cases.items():
        size = {0x8888: 64}.get(fmt, 32 if fmt < 0xFF00 else 16)
        pack = 'lzss' if fmt < 0xFF00 else None
        data = make_paa(fmt, [mip(4, 4, bytes(size), pack)])
        assert DePax().pax_Open(data, bit, quiet) == 0
        assert DePax().pax_Open(data, 0x7FF & ~bit, quiet) == -1
    indexed = make_paa(0x4747, [mip(4, 4, bytes(16), 'rle')], avg=1, palette=bytes(6))
    assert DePax().pax_Open(indexed, PaxOptions.INDX, quiet) == 0
    assert DePax().pax_Open(indexed, PaxOptions.DEMO, quiet) == -1
    demo = make_paa(0, [mip(4, 4, bytes(16), 'rle')], offsets=False, palette=bytes(6))
    assert DePax().pax_Open(demo, PaxOptions.DEMO, quiet) == 0
    assert DePax().pax_Open(demo, PaxOptions.INDX, quiet) == -1


def test_taggs_flag_swizzle_proc():
    data = make_paa(0xFF05, [mip(4, 4, bytes(16))], avg=0x80112233, flag=1,
                    swiz=0x03020405, proc=b'x = 1;')
    pax, code, text = opened(data)
    assert code == 0
    assert 'AlphaFlag: 00000001\r\n' in text and 'SWIZ: 03020405\r\n' in text
    assert 'PROC:\r\nx = 1;\r\n' in text
    assert pax.pax_get_flag() == 1
    assert pax.pax_get_swizzle() == 0x03020405
    assert pax.pax_get_procedural() == 'x = 1;'
    assert pax.pax_get_max_color() == 0xFFFFFFFF and not pax.pax_get_max_color_valid()
    assert pax.pax_get_taggs() == ['CGVA', 'GALF', 'ZIWS', 'CORP', 'SFFO']


def test_bad_alpha_flag():
    data = make_paa(0xFF05, [mip(4, 4, bytes(16))], flag=3)
    pax, code, text = opened(data, name='bad.paa')
    assert code == DePaxErrors.ERRORS_DETECTED == 11
    assert text.endswith('bad.paa: Error. AlphaFlag value is not 1 or 2. is 3\n'
                         'This is caused by not converting png to 24bit\n')


def test_header_errors():
    good = simple_dxt1()

    def code_of(data):
        text = []
        code = DePax().pax_Open(data, 0, text.append, name='x.paa')
        return code, ''.join(text)

    # unknown tagg
    code, text = code_of(good.replace(b'GGATCGVA', b'GGATCGVX'))
    assert code == DePaxErrors.UNKNOWN_TAGG == 14
    assert text.endswith('GGATCGVX\n\nx.paa DePax:Unknown Tagg\n')
    # a palette on a true-colour texture counts as an unknown tagg too
    assert code_of(make_paa(0xFF01, [mip(4, 4, bytes(8))], palette=bytes(3)))[0] == 14
    # tagg twice
    twice = struct.pack('<H', 0xFF01) + tagg('CGVA', bytes(4)) * 2
    assert code_of(twice)[0] == DePaxErrors.TAG_REPEATED == 21
    # wrong tagg size
    assert code_of(struct.pack('<H', 0xFF01) + tagg('CGVA', bytes(8)))[0] == 22
    assert code_of(struct.pack('<H', 0xFF01) + tagg('SFFO', bytes(60)))[0] == 23
    # offsets: non-zero behind the first zero
    holes = struct.pack('<16I', 100, 0, 5, *([0] * 13))
    assert code_of(struct.pack('<H', 0xFF01) + tagg('SFFO', holes))[0] == 24
    # offsets that do not point at the mipmaps
    off = bytearray(good)
    at = good.index(b'GGATSFFO') + 12
    struct.pack_into('<I', off, at, 109)
    code, text = code_of(bytes(off))
    assert code == DePaxErrors.OFFSETS_NOT_SAME == 19
    assert text.endswith('\nx.paa DePax:MipMapOffsets not same\n')
    # fewer offsets than mipmaps, and more
    few = bytearray(good)
    struct.pack_into('<I', few, at + 4, 0)
    assert code_of(bytes(few))[0] == DePaxErrors.OFFSETS_EXCEEDED == 18
    many = bytearray(good)
    struct.pack_into('<I', many, at + 8, 500)
    assert code_of(bytes(many))[0] == 18
    # end marker and trailing bytes
    assert code_of(good[:-2] + b'\x01\x00')[0] == DePaxErrors.NO_ENDING_ZEROES == 17
    assert code_of(good + b'\0')[0] == DePaxErrors.RESIDUAL_BYTES == 7
    assert code_of(good[:-3])[0] == DePaxErrors.PREMATURE_EOF == 12
    assert code_of(good[:120])[0] == 12
    assert code_of(b'')[0] == 12


def test_error_strings_and_exit_message():
    pax = DePax()
    table = {13: 'Unknown io Format', 14: 'Unknown Tagg', 15: 'invalid tag',
             16: 'No Offset tagg supplied', 17: 'No ending zeroes',
             18: 'DePax: MipMapOffsets.nMaps exceeded', 19: 'MipMapOffsets not same',
             20: 'bad compression', 21: 'tag repeated', 22: 'bad tag length',
             23: 'bad offset tag length', 24: 'mip map extra non zeros',
             0: 'No Error(s)', 7: 'residual bytes in file', 25: 'dll Unknown Error'}
    for code, text in table.items():
        assert pax.ErrorString(code) == text
    seen = []
    pax._callback = seen.append
    for silent in (0, -1, 11, 100):
        assert pax.ExitMessage('f', silent) == silent
    assert pax.ExitMessage('f.paa', 17) == 17
    assert seen == ['\nf.paa DePax:No ending zeroes\n']
    assert pax.GetIO() is None


def test_open_by_path(tmp_path):
    (tmp_path / 'a.paa').write_bytes(simple_dxt1())
    (tmp_path / 'b.pac').write_bytes(simple_dxt1())
    pax = DePax()
    assert pax.pax_Open(tmp_path / 'a.paa') == 0
    assert pax.pax_Open(str(tmp_path / 'a')) == 0        # .paa is tried
    assert pax.pax_Open(str(tmp_path / 'b')) == 0        # then .pac
    assert pax.pax_Open(str(tmp_path / 'c'), 0, quiet) == 3
    assert pax.pax_Open(str(tmp_path / 'c.paa'), 0, quiet) == 3
    (tmp_path / 'd.txt').write_bytes(simple_dxt1())
    assert pax.pax_Open(str(tmp_path / 'd.txt'), 0, quiet) == 3


# ---------------------------------------------------------------------------
# DePax: pixels
# ---------------------------------------------------------------------------

def test_dxt1_pixels():
    pax, code, _ = opened(simple_dxt1())
    assert code == 0
    red, green, blue = 0xFFF80000, 0xFF00FC00, 0xFF0000F8
    two_thirds = 0xFF000000 | ((2 * 0xF8) // 3) << 16 | (0xFC // 3) << 8
    one_third = 0xFF000000 | (0xF8 // 3) << 16 | ((2 * 0xFC) // 3) << 8
    rows = pixels(pax)
    # bottom row first
    assert rows == [[one_third] * 4 + [blue] * 4,
                    [two_thirds] * 4 + [blue] * 4,
                    [green] * 4 + [blue] * 4,
                    [red] * 4 + [blue] * 4]
    assert pixels(pax, exact=True) == rows
    assert pixels(pax, 1) == [[0xFFF8FCF8] * 4] * 4
    assert pax.pax_get_rgba(7) == b''
    # the plain helper: R G B A bytes, top row first
    flat = pax.pax_get_pixels()
    assert len(flat) == 8 * 4 * 4
    assert flat[:4] == bytes((0xF8, 0, 0, 0xFF))
    assert flat[16:20] == bytes((0, 0, 0xF8, 0xFF))
    assert flat[-4:] == bytes((0, 0, 0xF8, 0xFF))
    # the encoded data itself
    assert len(pax.pax_get_mip_bytes(0)) == 16


def test_dxt1_three_colour_mode_is_transparent():
    block = dxt1_block(GREEN, RED, [0, 1, 2, 3] * 4)     # c0 <= c1
    pax, _, _ = opened(make_paa(0xFF01, [mip(4, 4, block)]))
    half = 0xFF000000 | (0xF8 >> 1) << 16 | (0xFC >> 1) << 8
    assert pixels(pax)[0] == [0xFF00FC00, 0xFFF80000, half, 0]


def test_dxt_small_mipmaps():
    # 2x2 and 1x1 mipmaps still carry a whole block
    block = dxt1_block(RED, BLUE, [0, 1, 0, 0, 1, 0] + [0] * 10)
    pax, code, _ = opened(make_paa(0xFF01, [mip(2, 2, block), mip(1, 1, block)]))
    assert code == 0
    assert pixels(pax) == [[0xFF0000F8, 0xFFF80000], [0xFFF80000, 0xFF0000F8]]
    assert pixels(pax, 1) == [[0xFFF80000]]
    # exact mode decodes nothing for these
    assert pixels(pax, exact=True) == [[0, 0], [0, 0]]


def test_dxt5_alpha():
    colour = dxt1_block(WHITE, WHITE, [0] * 16)

    def alpha_block(a0, a1, indices):
        bits = 0
        for i, v in enumerate(indices):
            bits |= v << (3 * i)
        return bytes((a0, a1)) + bits.to_bytes(6, 'little')

    # eight-value mode
    data = make_paa(0xFF05, [mip(4, 4, alpha_block(240, 30, list(range(8)) * 2) + colour)])
    pax, code, _ = opened(data)
    assert code == 0
    alphas = [v >> 24 for v in pixels(pax)[3]] + [v >> 24 for v in pixels(pax)[2]]
    assert alphas == [240, 30, 210, 180, 150, 120, 90, 60]
    assert pixels(pax, exact=True) == pixels(pax)
    assert all(v & 0xFFFFFF == 0xF8FCF8 for v in pixels(pax)[0])
    # six-value mode: ramp over 5, then 0 and 255
    data = make_paa(0xFF05, [mip(4, 4, alpha_block(50, 200, list(range(8)) * 2) + colour)])
    pax, _, _ = opened(data)
    alphas = [v >> 24 for v in pixels(pax)[3]] + [v >> 24 for v in pixels(pax)[2]]
    assert alphas == [50, 200, 80, 110, 140, 170, 0, 255]
    # ... where exact mode divides by 7
    alphas = [v >> 24 for v in pixels(pax, exact=True)[3]] + \
             [v >> 24 for v in pixels(pax, exact=True)[2]]
    assert alphas == [50, 200, 57, 78, 100, 121, 0, 255]


def test_dxt3_explicit_alpha():
    colour = dxt1_block(RED, RED, [0] * 16)
    alpha = bytes([0x10, 0x32, 0x54, 0x76, 0x98, 0xBA, 0xDC, 0xFE])
    pax, code, _ = opened(make_paa(0xFF03, [mip(4, 4, alpha + colour)]))
    assert code == 0
    rows = pixels(pax)
    assert [v >> 24 for v in rows[3]] == [0x00, 0x11, 0x22, 0x33]
    assert [v >> 24 for v in rows[0]] == [0xCC, 0xDD, 0xEE, 0xFF]
    assert all(v & 0xFFFFFF == 0xF80000 for row in rows for v in row)
    assert pax.pax_get_rgba(0, exact=True) == b''       # not decoded in exact mode


def test_swizzle():
    colour = dxt1_block(RED, RED, [0] * 16)             # R F8, G 0, B 0
    alpha = bytes((0x40, 0x40)) + bytes(6)
    # the _nohq arrangement: A' = ~R, R' = ~A, G' = G, B' = B
    data = make_paa(0xFF05, [mip(4, 4, alpha + colour)], swiz=0x03020405)
    pax, _, _ = opened(data)
    assert pixels(pax)[0][0] == (0x07 << 24) | (0xBF << 16)
    # forcing channels to 255: A and R
    data = make_paa(0xFF05, [mip(4, 4, alpha + colour)], swiz=0x03020808)
    pax, _, _ = opened(data)
    assert pixels(pax)[0][0] == 0xFFFF0000
    # DXT1: exact mode only gets through the top half of the image
    data = make_paa(0xFF01, [mip(4, 4, dxt1_block(BLUE, BLUE, [0] * 16))], swiz=0x03020808)
    pax, _, _ = opened(data)
    assert pixels(pax) == [[0xFFFF00F8] * 4] * 4
    assert pixels(pax, exact=True) == [[0xFF0000F8] * 4] * 2 + [[0xFFFF00F8] * 4] * 2


def test_left_over_average_colour_and_swizzle():
    pax = DePax()
    assert pax.pax_get_average_color() == 0 and not pax.pax_has_average_color()
    block = dxt1_block(BLUE, BLUE, [0] * 16)
    with_taggs = make_paa(0xFF05, [mip(4, 4, bytes((0x40, 0x40)) + bytes(6) + block)],
                          avg=0xFF010203, swiz=0x03020808)
    bare = make_paa(0xFF05, [mip(4, 4, bytes((0x40, 0x40)) + bytes(6) + block)])
    assert pax.pax_Open(with_taggs, 0, quiet) == 0
    assert pax.pax_get_average_color() == 0xFF010203 and pax.pax_has_average_color()
    assert pax.pax_Open(bare, 0, quiet) == 0
    # these two are not cleared between files
    assert pax.pax_get_average_color() == 0xFF010203 and not pax.pax_has_average_color()
    assert pax.pax_get_swizzle() == 0
    assert pixels(pax)[0][0] == 0x400000F8
    assert pixels(pax, exact=True)[0][0] == 0xFFFF00F8


def test_16_bit_formats():
    words = struct.pack('<4H', 0xF123, 0x0000, 0x8421, 0x7FFF)
    # 4444
    pax, code, text = opened(make_paa(0x4444, [mip(2, 2, words, 'lzss')]))
    assert code == 0 and '(lzss)' in text
    assert pixels(pax) == [[0x88442211, 0x77FFFFFF], [0xFF112233, 0]]
    assert pixels(pax, exact=True) == [[0x80402010, 0x70F0F0F0], [0xF0102030, 0]]
    # 1555
    pax, code, _ = opened(make_paa(0x1555, [mip(2, 2, words, 'lzss')]))
    assert code == 0
    assert pixels(pax)[1] == [0xFFE74A18, 0]
    assert pixels(pax)[0] == [0xFF080808, 0x00FFFFFF]
    # exact mode: low bits clear and the alpha bit read the other way round
    assert pixels(pax, exact=True) == [[0x00080808, 0xFFF8F8F8], [0x00E04818, 0]]
    # 8080: alpha first, then intensity
    pax, code, _ = opened(make_paa(0x8080, [mip(2, 2, bytes([0x10, 0x80, 0xFF, 0x01, 0, 0, 7, 9]),
                                               'lzss')]))
    assert code == 0
    assert pixels(pax) == [[0, 0x07090909], [0x10808080, 0xFF010101]]
    assert pixels(pax, exact=True) == pixels(pax)


def test_8888():
    raw = bytes(range(16))
    pax, code, _ = opened(make_paa(0x8888, [mip(2, 2, raw, 'lzss')]))
    assert code == 0
    assert pixels(pax) == [[0x0B0A0908, 0x0F0E0D0C], [0x03020100, 0x07060504]]
    assert pax.pax_get_rgba(0, exact=True) == b''       # not decoded in exact mode


def test_indexed_formats():
    palette = bytes([1, 2, 3, 10, 20, 30, 100, 110, 120])
    indices = bytes([0, 1, 2, 1])
    # run-length packed, with a tagg in front ("INDX")
    data = make_paa(0x4747, [mip(2, 2, indices, 'rle')], avg=0xFF000000, palette=palette)
    pax, code, text = opened(data)
    assert code == 0
    assert text.startswith('Type: INDX\r\nAVGC: FF000000\r\n')
    assert 'Pallete size 3 RGBtriplets\r\n' in text and '(pac index)' in text
    assert pax.pax_get_format() == PaxFormat.INDX
    assert pax.pax_get_palette() == [(1, 2, 3), (10, 20, 30), (100, 110, 120)]
    expected = [[0xFF786E64, 0xFF1E140A], [0xFF030201, 0xFF1E140A]]
    assert pixels(pax) == expected and pixels(pax, exact=True) == expected
    # LZSS packed behind the 1234 x 8765 marker
    data = make_paa(0x4747, [mip(2, 2, indices, 'lzss', marked=True)], avg=0, palette=palette)
    pax, code, text = opened(data)
    assert code == 0 and '(lzss)' in text
    assert pax.pax_get_mipmap().marked
    assert pixels(pax) == expected
    # no tagg at all: starts with the palette ("DEMO")
    data = make_paa(0, [mip(2, 2, indices, 'rle')], offsets=False, palette=palette)
    pax, code, text = opened(data)
    assert code == 0 and text.startswith('Type: DEMO\r\nPallete size 3')
    assert pax.pax_get_format() == PaxFormat.DEMO == 0
    assert pixels(pax) == expected


def test_lzo_mipmap_and_verify():
    block = dxt1_block(RED, RED, [0] * 16)
    big = block * 64                                     # 32 x 32
    data = make_paa(0xFF01, [mip(32, 32, big, 'lzo'), mip(4, 4, block)])
    for verify in (False, True):
        pax, code, text = opened(data, verify=verify)
        assert code == 0
        assert '  32 x   32 outsize 0x1000 encodedsize 0x200  disksize' in text and '(lzo)' in text
        first = pax.pax_get_mipmap()
        assert first.lzo and first.compression == 'lzo' and (first.w, first.h) == (32, 32)
        assert pax.pax_get_mip_bytes(0) == big
        assert set(struct.unpack('<1024I', pax.pax_get_rgba())) == {0xFFF80000}
    # damage inside the packed data: only seen when the data is unpacked
    broken = bytearray(data)
    at = data.index(big[:8]) - 2
    broken[at:at + 2] = b'\xff\xff'
    pax, code, _ = opened(bytes(broken))
    assert code == 0
    assert pax.pax_get_rgba() == b''
    with pytest.raises(ValueError):
        pax.pax_get_mip_bytes(0)
    text = []
    assert DePax().pax_Open(bytes(broken), 0, text.append, name='b.paa', verify=True) == 11
    assert text[-1] == '\nb.paa: lzo compression error\n'


def test_create_roundtrip(tmp_path):
    palette = bytes(range(30))
    files = [
        simple_dxt1(),
        make_paa(0xFF05, [mip(32, 32, bytes(1024), 'lzo'), mip(4, 4, bytes(16))],
                 avg=1, maxc=2, flag=2, swiz=0x03020405, proc=b'abc'),
        make_paa(0x4444, [mip(4, 4, bytes(range(32)), 'lzss')], avg=5),
        make_paa(0x4747, [mip(4, 4, bytes(16), 'rle'),
                          mip(2, 2, bytes(4), 'lzss', marked=True)], avg=7, palette=palette),
        make_paa(0, [mip(4, 4, bytes(16), 'rle')], offsets=False, palette=palette),
    ]
    pax = DePax()
    for i, data in enumerate(files):
        assert pax.pax_Open(data, 0, quiet) == 0
        target = tmp_path / ('out%d' % i)
        assert pax.pax_Create(str(target)) == 0          # .paa is added
        assert (tmp_path / ('out%d.paa' % i)).read_bytes() == data
    assert pax.pax_Create(str(tmp_path / 'no' / 'such' / 'dir.paa')) == 3


# ---------------------------------------------------------------------------
# DeTex: suffixes
# ---------------------------------------------------------------------------

def test_suffix_table():
    tex = DeTex()
    expected = {
        'a_co': 0, 'a_ca': 0, 'tank_ti_ca': 13, 'ti_ca': 0, 'x_ti_ca': 13,
        'a_sky': 1, 'a_lco': 1,
        'a_detail': 2, 'a_cdt': 2, 'a_dt': 2, 'a_mco': 2,
        'a_no': 3, 'a_non': 3, 'a_nopx': 3, 'a_noex': 3, 'a_nohq': 3, 'a_novhq': 3,
        'a_nofhq': 3, 'a_nof': 3, 'a_nofex': 3, 'a_ns': 3, 'a_nsex': 3, 'a_nshq': 3,
        'a_normalmap': 3,
        'a_mc': 7, 'a_as': 8, 'a_sm': 9, 'a_smdi': 9, 'a_dtsmdi': 11, 'a_mask': 12,
        'a_xx': -1, 'plain': -1, '': -1, 'a_': -1, 'a_co_': -1, 'a_CO': 0, 'a_adshq': -1,
        'a_gs': -1, 'a_raw': -1,
    }
    for name, kind in expected.items():
        assert tex.dtx_valid_pax_suffix_int(name + '.paa') == kind, name
    assert PaxSuffix.NORMAL_MAP == 3 and PaxSuffix.THERMAL == 13 and PaxSuffix.INVALID == -1
    assert PAX_SUFFIXES['_nohq'] == 3 and len(PAX_SUFFIXES) == 27


def test_suffix_ignores_path_extension_and_case():
    tex = DeTex()
    assert tex.dtx_valid_pax_suffix_int(r'P:\ca\a10\data\A10_01_NOHQ.PAA') == 3
    assert tex.dtx_valid_pax_suffix_int('ca/a10/data/a10_01_smdi.pac') == 9
    assert tex.dtx_valid_pax_suffix_int('a10_01_co') == 0
    assert tex.dtx_valid_pax_suffix_int('a_co.tga.paa') == -1    # only the last extension goes
    assert tex.dtx_valid_pax_suffix_int('some_dir\\') == -1
    assert tex.dtx_valid_pax_suffix_int(r'my_co\plain.paa') == -1


def test_lco_rule():
    tex = DeTex()
    assert tex.dtx_valid_pax_suffix_int('s_000_000_lco.paa') == 1     # satellite tile
    assert tex.dtx_valid_pax_suffix_int('m_000_000_lco.paa') == 0     # layer mask
    assert tex.dtx_valid_pax_suffix_int('m_00_000_lco.paa') == 1      # underscore elsewhere
    assert tex.dtx_valid_pax_suffix_int('abcdefghi_lco.paa') == 0
    assert tex.dtx_valid_pax_suffix_int('sky_lco.paa') == 1


def test_decode_strings():
    tex = DeTex()
    assert tex.dtx_decode_pax_suffix(0).startswith('Diffuse srgb: (_co,_ca, etc)')
    assert tex.dtx_decode_pax_suffix(3) == 'normal map: (_nXXX)'
    assert tex.dtx_decode_pax_suffix(13) == 'Thermal Image: (_ti_ca) texture'
    for unknown in (4, 5, 6, 10, 14, -1):
        assert tex.dtx_decode_pax_suffix(unknown) == 'unknown'
    assert tex.dtx_decode_pax_format(10) == '10 //DXT5 (paxfile=0xFF05)'
    assert tex.dtx_decode_pax_format(6) == '6 //DXT1 (paxfile=0xFF01)'
    assert tex.dtx_decode_pax_format(0) == '0 //P8 (paxfile=0x4747)?'
    assert tex.dtx_decode_pax_format(1) == '1 //AI88 (paxfile=0x8080 grey)'
    assert tex.dtx_decode_pax_format(2) == '2 //RGB565 (paxfile=)'
    assert tex.dtx_decode_pax_format(11) == '11 //dunno'
    body = TexBody()
    body.pax_format, body.pax_suffix = 4, 9
    assert tex.dtx_decode_pax_format(body) == '4 //ARGB4444 (paxfile=0x4444)'
    assert tex.dtx_decode_pax_suffix(body) == 'Specular: (_sm, _smdi) amount of layer'


def test_detex_error_strings():
    tex = DeTex()
    table = {13: 'non mime', 14: 'residual bytes at eof', 15: "'Always0' not not zero",
             16: "'Always00' not not zero", 17: "'Always1' not1", 18: "'alwaysdefault' != -1",
             19: 'not little Endian ', 20: 'DETEX_MIPMAP_NOT_0 ', 21: 'nMipmaps not same',
             22: "'maxcolor'", 23: 'mimmap type mismatch', 3: 'invalid/faulty file',
             24: 'dll Unknown Error'}
    for code, text in table.items():
        assert tex.ErrorString(code) == text
    seen = []
    tex._callback = seen.append
    assert tex.ExitMessage('t.bin', 13) == 13 and tex.ExitMessage('t.bin', 11) == 11
    assert seen == ['\nt.bin DeTex:non mime\n']


# ---------------------------------------------------------------------------
# DeTex: texHeaders.bin
# ---------------------------------------------------------------------------

def project(tmp_path):
    root = tmp_path / 'proj'
    (root / 'data' / 'sub').mkdir(parents=True)
    (root / 'zz').mkdir()
    (root / 'B_top_nohq.paa').write_bytes(
        make_paa(0xFF05, [mip(8, 8, bytes(64)), mip(4, 4, bytes(16))],
                 avg=0x40FF8001, maxc=0xFFFFFFFF, flag=1, swiz=0x03020405))
    (root / 'data' / 'a_co.paa').write_bytes(simple_dxt1())
    (root / 'data' / 'sub' / 'Old.pac').write_bytes(
        make_paa(0x4444, [mip(4, 4, bytes(32), 'lzss')], avg=0xFF102030, flag=2))
    (root / 'data' / 'notes.txt').write_text('not a texture')
    (root / 'zz' / 'plain.paa').write_bytes(make_paa(0x8080, [mip(2, 2, bytes(8), 'lzss')]))
    (root / 'texHeader.bin').write_bytes(b'stale')
    return root


def test_create_from_folder_and_read_back(tmp_path):
    root = project(tmp_path)
    tex = DeTex()
    text = []
    assert tex.dtx_Create(str(root), 0, text.append) == 0
    assert text == ['b_top_nohq.paa\n', 'data\\a_co.paa\n', 'data\\sub\\old.pac\n',
                    'zz\\plain.paa\n']
    assert not (root / 'texHeader.bin').exists()
    data = (root / 'texHeaders.bin').read_bytes()
    assert data[:12] == b'0DHT' + struct.pack('<II', 1, 4)

    back = DeTex()
    assert back.dtx_Open(root / 'texHeaders.bin') == 0
    assert back.dtx_Open(str(root / 'texHeaders')) == 0          # .bin is added
    assert back.dtx_serialize() == data
    names = []
    name = back.dtx_GetFilenames(1)
    while name is not None:
        names.append(name)
        name = back.dtx_GetFilenames(0)
    assert names == ['b_top_nohq.paa', 'data\\a_co.paa', 'data\\sub\\old.pac', 'zz\\plain.paa']
    assert back.dtx_GetFilenames(0) is None
    assert back.dtx_GetFilenames(1) == names[0]

    body = back.dtx_get_first_body()
    assert body.filename == 'b_top_nohq.paa' and body.is_paa
    assert (body.always1, body.always0, body.always00, body.alwaysdefault) == (1, 0, 0, 0xFFFFFFFF)
    assert body.average_color == 0x40FF8001 and body.max_color == 0xFFFFFFFF
    assert body.color == pytest.approx((1.0, 128 / 255, 1 / 255, 64 / 255))
    assert body.has_max_color and body.is_alpha and body.is_alpha_non_opaque
    assert not body.is_transparent and body.little_endian
    assert body.pax_format == 10 and body.pax_suffix == 3
    assert back.dtx_decode_pax_format(body) == '10 //DXT5 (paxfile=0xFF05)'
    assert body.n_mipmaps == 2
    assert [(m.w, m.h, m.always0, m.format, m.always3) for m in body.mipmaps] == \
        [(8, 8, 0, 10, 3), (4, 4, 0, 10, 3)]
    source = (root / 'B_top_nohq.paa').read_bytes()
    assert body.mipmaps[0].offset == source.index(b'GGATSFFO') + 76 + 2
    assert body.filesize == len(source)

    second = body.next
    assert second.filename == 'data\\a_co.paa' and second.pax_format == 6
    assert second.pax_suffix == 0 and not second.is_alpha and second.has_max_color
    third = second.next
    assert third.filename == 'data\\sub\\old.pac' and not third.is_paa
    assert third.pax_format == 4 and third.is_transparent and not third.is_alpha
    assert not third.has_max_color and third.max_color == 0xFFFFFFFF
    fourth = third.next
    assert fourth.pax_format == 1 and fourth.pax_suffix == 0     # no suffix: stored as 0
    # no CGVA tagg: the colour of the texture read before it is left over
    assert fourth.average_color == 0xFF102030 and fourth.next is None
    assert [b.filename for b in back.dtx_get_bodies()] == names
    back.Close()
    assert back.dtx_get_first_body() is None and back.dtx_GetFilenames(1) is None


def test_create_options(tmp_path):
    root = project(tmp_path)
    tex = DeTex()
    out = tmp_path / 'elsewhere.bin'
    assert tex.dtx_Create(str(root), 0, quiet, str(out)) == 0
    assert out.is_file() and not (root / 'texHeaders.bin').exists()
    # write-only: the records held go to the named file
    copy = tmp_path / 'copy.bin'
    assert tex.dtx_Create(str(copy), DtxOptions.WRITE_ONLY, quiet) == 0
    assert copy.read_bytes() == out.read_bytes()
    # nothing to do / trouble: Generic Error
    empty = tmp_path / 'empty'
    empty.mkdir()
    text = []
    assert tex.dtx_Create(str(empty), 0, text.append) == 1
    assert text == ['\n%s DeTex:Generic Error\n' % empty]
    assert tex.dtx_Create(str(tmp_path / 'missing'), 0, quiet) == 1
    (root / 'data' / 'broken_co.paa').write_bytes(simple_dxt1()[:-4])
    assert tex.dtx_Create(str(root), 0, quiet) == 1


def test_create_from_entries(tmp_path):
    root = project(tmp_path)
    entries = [('Data\\A_co.paa', (root / 'data' / 'a_co.paa').read_bytes()),
               ('config.bin', b'\0raP'),
               ('data\\sub\\old.pac', (root / 'data' / 'sub' / 'Old.pac').read_bytes())]
    tex = DeTex()
    out = tmp_path / 'th.bin'
    assert tex.dtx_Create(entries, 0, quiet) == 3                # needs an output name
    text = []
    assert tex.dtx_Create(entries, DtxOptions.QUIET, text.append, str(out)) == 0
    assert text == []
    back = DeTex()
    assert back.dtx_Open(out.read_bytes(), 0, quiet, name='th.bin') == 0
    assert [b.filename for b in back.dtx_get_bodies()] == ['data\\a_co.paa', 'data\\sub\\old.pac']
    assert [b.pax_suffix for b in back.dtx_get_bodies()] == [0, 0]
    # noisy, and with a name standing in for the suffix lookup
    tex = DeTex()
    assert tex.dtx_Create(entries, 0, text.append, str(out), 'x_smdi.paa') == 0
    assert text[0] == 'Data\\A_co.paa\n' and 'Type: DXT1\r\n' in text
    assert [b.pax_suffix for b in tex.dtx_get_bodies()] == [9, 9]
    # a broken texture stops the run with its own code
    bad = [('a_co.paa', simple_dxt1() + b'!')]
    assert DeTex().dtx_Create(bad, DtxOptions.QUIET, quiet, str(out)) == 7


def test_open_errors(tmp_path):
    root = project(tmp_path)
    tex = DeTex()
    assert tex.dtx_Create(str(root), 0, quiet) == 0
    good = (root / 'texHeaders.bin').read_bytes()

    def code_of(data):
        text = []
        return DeTex().dtx_Open(data, 0, text.append, name='t.bin'), ''.join(text)

    assert code_of(good)[0] == 0
    assert code_of(b'1DHT' + good[4:])[0] == DeTexErrors.NON_MIME == 13
    assert code_of(good[:4] + struct.pack('<I', 2) + good[8:])[0] == 13
    code, text = code_of(good + b'\0')
    assert code == DeTexErrors.RESIDUAL_BYTES == 14 and text == '\nt.bin DeTex:residual bytes at eof\n'
    assert code_of(good[:-2])[0] == 12
    assert code_of(b'0DHT' + struct.pack('<II', 1, 0))[0] == 0

    first = 12

    def patched(offset, fmt, value):
        data = bytearray(good)
        struct.pack_into(fmt, data, first + offset, value)
        return bytes(data)

    code, text = code_of(patched(0, '<I', 2))
    assert code == 17 and text.startswith('in texbody for b_top_nohq.paa\n')
    assert code_of(patched(4, '<I', 1))[0] == 15
    assert code_of(patched(32, '<I', 1))[0] == 16
    assert code_of(patched(36, '<I', 0))[0] == 18
    assert code_of(patched(52, '<B', 0))[0] == 19
    name_end = first + 54 + len('b_top_nohq.paa') + 1 - first
    code, text = code_of(patched(name_end, '<I', 14))
    assert code == 11 and text.endswith('\nt.bin: unknown tex type\n')
    assert code_of(patched(name_end + 4, '<I', 1))[0] == 21
    assert code_of(patched(name_end + 8 + 4, '<H', 1))[0] == 20
    assert code_of(patched(name_end + 8 + 6, '<B', 6))[0] == 23
    code, text = code_of(patched(name_end + 8 + 7, '<B', 2))
    assert code == 4 and "'Always3 not 3. is 2" in text
    code, text = code_of(patched(54, '<B', 0))
    assert code == 11 and 'no paa file specified in texbody' in text
    assert DeTex().dtx_Open(str(tmp_path / 'none.bin'), 0, quiet) == 3


# ---------------------------------------------------------------------------
# real files
# ---------------------------------------------------------------------------

needs_samples = pytest.mark.skipif(not os.path.isdir(SAMPLES), reason='no unpacked ca\\a10 on P:')


@needs_samples
def test_real_textures(tmp_path):
    names = ['a10_01_co.paa', 'a10_01_nohq.paa', 'a10_01_smdi.paa', 'a10_glass_ca.paa']
    found = 0
    for name in names:
        path = os.path.join(SAMPLES, name)
        if not os.path.isfile(path):
            continue
        found += 1
        with open(path, 'rb') as fh:
            raw = fh.read()
        pax = DePax()
        assert pax.pax_Open(path, 0, quiet) == 0
        assert pax.pax_get_format() in (PaxFormat.DXT1, PaxFormat.DXT5)
        assert pax.pax_get_dummy_offset() == len(raw)
        assert pax.pax_get_nMipMaps() == len(pax.pax_get_offsets()) >= 1
        sizes = [(m.w, m.h) for m in pax.pax_get_mipmaps()]
        assert all(b == (max(a[0] // 2, 1), max(a[1] // 2, 1)) for a, b in zip(sizes, sizes[1:]))
        assert pax.pax_get_average_color() >> 24 > 0
        # writing it again gives the same file
        target = tmp_path / name
        assert pax.pax_Create(str(target)) == 0
        assert target.read_bytes() == raw
        # a small mipmap decodes to the right amount of pixels
        small = min(range(len(sizes)), key=lambda i: abs(sizes[i][0] - 64))
        assert len(pax.pax_get_rgba(small)) == sizes[small][0] * sizes[small][1] * 4
        assert len(pax.pax_get_pixels(small)) == sizes[small][0] * sizes[small][1] * 4
    if not found:
        pytest.skip('sample textures missing')


@needs_samples
def test_real_lzo_mipmap_verifies():
    # the top mipmaps of big textures are LZO packed: unpack one for real
    path = os.path.join(SAMPLES, 'a10_glass_ca.paa')
    if not os.path.isfile(path):
        pytest.skip('sample texture missing')
    pax = DePax()
    assert pax.pax_Open(path, 0, quiet, verify=True) == 0
    packed = [m for m in pax.pax_get_mipmaps() if m.lzo]
    assert packed and all(m.compression == 'lzo' for m in packed)
    index = pax.pax_get_mipmaps().index(packed[-1])
    assert len(pax.pax_get_mip_bytes(index)) == packed[-1].w * packed[-1].h


def test_real_texheaders():
    path = r'P:\ca\air_e\texheaders.bin'
    if not os.path.isfile(path):
        pytest.skip('no texheaders.bin sample')
    tex = DeTex()
    assert tex.dtx_Open(path, 0, quiet) == 0
    bodies = tex.dtx_get_bodies()
    assert bodies
    with open(path, 'rb') as fh:
        assert tex.dtx_serialize() == fh.read()
    for body in bodies:
        assert body.filename == body.filename.lower()
        assert body.n_mipmaps == len(body.mipmaps)
        assert tex.dtx_decode_pax_format(body).split(' //')[1] != 'dunno'
        # (Bohemia's own files do not always agree with the suffix table,
        # e.g. _ti_ca is stored as 0 in Arma 2 data)
        assert body.pax_suffix < 14
        assert tex.dtx_decode_pax_suffix(body) != 'unknown' or body.pax_suffix in (4, 5, 6, 10)
