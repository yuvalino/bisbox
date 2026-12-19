"""Tests for bisbox.depbo.sound (BisSound).

Synthetic sounds are built here so something always runs; the tests against
real game files skip when those are missing.
"""

import math
import os
import struct

import pytest

from bisbox.depbo import sound as sound_module
from bisbox.depbo.sound import BisSound, SoundError, SoundType, WssOptions

BYTE_WSS = r'P:\ca\a10\data\sound\a10vulcan.wss'      # byte compressed, mono
PCM_WSS = r'P:\ca\a10\data\sound\a10vulcanii.wss'     # uncompressed, mono
STEREO_WSS = r'P:\ca\animals2\data\sounds\chicken01.wss'
OGG_FILE = r'P:\ca\air2\halo\data\sounds\flapping.ogg'


# ---------------------------------------------------------------------- builders

def fmt(channels=1, rate=22050, bits=16, tag=1, size=16):
    align = channels * bits // 8
    raw = struct.pack('<HHIIHH', tag, channels, rate, rate * align, align, bits)
    return raw + b'\0\0' if size == 18 else raw


def wav(data, channels=1, rate=22050, bits=16, tag=1, extra=b''):
    body = b'WAVEfmt ' + struct.pack('<I', 16) + fmt(channels, rate, bits, tag) + extra \
        + b'data' + struct.pack('<I', len(data)) + data + b'\0' * (len(data) & 1)
    return b'RIFF' + struct.pack('<I', len(body)) + body


def wss(data, kind=0, channels=1, rate=22050, bits=16):
    return b'WSS0' + struct.pack('<i', kind) + fmt(channels, rate, bits, size=18) + data


def pcm16(samples):
    return struct.pack('<%dh' % len(samples), *samples)


def unpack16(data):
    return list(struct.unpack('<%dh' % (len(data) // 2), data))


def sine(count, rate=22050, freq=440.0, amplitude=12000.0):
    return [int(amplitude * math.sin(2 * math.pi * freq * i / rate)) for i in range(count)]


def opened(source, options=0, **kwargs):
    snd = BisSound()
    said, errors = [], []
    snd.err_callback = errors.append
    code = snd.wss_Open(source, options, said.append, **kwargs)
    return snd, code, ''.join(said), errors


@pytest.fixture(autouse=True)
def no_external_ogg(monkeypatch):
    """Keep the tests independent of an installed ffmpeg."""
    monkeypatch.setattr(sound_module.FfmpegOggBackend, 'available', lambda self: False)
    monkeypatch.setattr(BisSound, 'ogg_backend', None)


# ---------------------------------------------------------------------- opening

def test_open_wav_listing(tmp_path):
    samples = sine(2205)
    path = tmp_path / 'tone.wav'
    path.write_bytes(wav(pcm16(samples)))
    snd, code, text, errors = opened(str(path))
    assert code == 0 and errors == []
    assert text == ('WAV Mono \r\n'
                    'SamplesPerSec 22050\r\n'
                    'BytesperSec   44100\r\n'
                    'BlockAlign    2\r\n'
                    'BitsPerSample 16\r\n'
                    'Playtime:     0.10 Seconds\r\n'
                    'Audio data:   4410 bytes\r\n'
                    'Filesize:     4454 bytes\r\n')
    assert snd.wss_IsMono() == 1
    assert snd.wss_GetSoundType() == SoundType.WAV == 1
    assert (snd.channels, snd.sample_rate, snd.bits_per_sample) == (1, 22050, 16)
    assert unpack16(snd.pcm) == samples
    assert snd.GetIO() is None
    snd.Close()
    assert snd.pcm is None


def test_open_wss_types():
    stereo = pcm16([1, -1, 2, -2])
    snd, code, text, _ = opened(wss(stereo, 0, channels=2), name='a.wss')
    assert code == 0
    assert text.startswith('WSS Stereo UnCompressed\r\n')
    assert 'Audio data:   8 bytes\r\n' in text
    assert snd.wss_IsMono() == 0 and snd.wss_GetSoundType() == 0
    assert snd.pcm == stereo

    snd, code, text, _ = opened(wss(bytes(10), 8))
    assert code == 0 and text.startswith('WSS Mono Byte Compressed\r\n')
    assert 'Audio data:   10 bytes (compressed)\r\n' in text
    assert snd.wss_GetSoundType() == SoundType.WSS_BYTE
    assert snd.pcm == bytes(20)

    snd, code, text, _ = opened(wss(bytes([0x77] * 10), 4))
    assert code == 0 and text.startswith('WSS Mono Nibble Compressed\r\n')
    assert snd.wss_GetSoundType() == SoundType.WSS_NIBBLE
    assert snd.pcm == bytes(40)

    # HEADER_ONLY: nothing is expanded
    snd, code, _, _ = opened(wss(bytes([0x77] * 10), 4), WssOptions.HEADER_ONLY)
    assert code == 0 and snd.pcm == bytes([0x77] * 10)


def test_wav_with_extra_chunks_and_18_byte_fmt():
    data = pcm16([5, 6, 7])
    body = b'WAVEfmt ' + struct.pack('<I', 18) + fmt(size=18) \
        + b'LIST' + struct.pack('<I', 3) + b'abc\0' \
        + b'data' + struct.pack('<I', len(data)) + data
    snd, code, _, errors = opened(b'RIFF' + struct.pack('<I', len(body)) + body)
    assert code == 0 and errors == []
    assert snd.pcm == data


def test_open_failures(tmp_path):
    assert opened(str(tmp_path / 'none.wss'))[1] == SoundError.INVALID_FILE == 3
    snd, code, _, errors = opened(b'JUNK' + bytes(40), name='x.wss')
    assert code == SoundError.UNKNOWN_FORMAT == 14
    assert errors == ['\nx.wss BisSound:DeWss: UNKNOWN_FORMAT\n']
    assert opened(b'WSS0' + bytes(5))[1] == SoundError.PREMATURE_EOF
    assert opened(wss(bytes(8), 3))[1] == SoundError.UNKNOWN_COMPRESSION == 13
    assert opened(wss(bytes(12), 0, channels=3))[1] == SoundError.UNKNOWN_CHANNELS == 15
    assert opened(wss(bytes(7), 0))[1] == SoundError.NOT_BLOCK_ALIGNED == 17
    assert opened(wav(bytes(8), bits=12))[1] == 14
    assert opened(wav(bytes(8), channels=2, bits=24))[1] == SoundError.BAD_BYTE_ALIGNMENT == 16

    bad_rate = bytearray(wav(bytes(8)))
    struct.pack_into('<I', bad_rate, 28, 1234)          # bytes per second
    assert opened(bytes(bad_rate))[1] == 14

    no_data = b'WAVEfmt ' + struct.pack('<I', 16) + fmt() + b'LIST' + struct.pack('<I', 2) + b'ab'
    assert opened(b'RIFF' + struct.pack('<I', len(no_data)) + no_data)[1] == 14

    snd, code, _, errors = opened(wav(bytes(8), tag=2), name='adpcm.wav')
    assert code == 11
    assert errors == ['this is an undecodable OEM-compressed wav format type 2\n']

    odd = wav(bytes(8)) + b'\0'
    snd, code, _, errors = opened(odd, name='odd.wav')
    assert code == 11
    assert errors[-1] == '\nodd.wav: wav file has odd number of bytes\n\n'
    assert "wav riff format overall size doesn't match" in errors[0]

    snd, code, _, errors = opened(wss(bytes(8), 8, bits=8), name='c.wss')
    assert code == 11 and errors == ['\nc.wss: file is wss compressed but not 16bit\n\n']


def test_error_strings_and_exit_message():
    snd = BisSound()
    assert snd.ErrorString(0) == 'No Error(s)'
    assert snd.ErrorString(13) == 'Unsupported/Unknown compression type'
    assert snd.ErrorString(18) == 'wav file has odd number of data bytes'
    assert snd.ErrorString(22) == 'invalid ogg'
    assert snd.ErrorString(23) == 'dll Unknown Error'
    seen = []
    snd.err_callback = seen.append
    assert snd.ExitMessage('f', 0) == 0 and snd.ExitMessage('f', 11) == 11
    assert snd.ExitMessage('f', -1) == -1 and seen == []
    assert snd.ExitMessage('f.wav', 21) == 21
    assert seen == ['\nf.wav BisSound:pcm data is not 16 bit\n']


# ---------------------------------------------------------------------- codecs

def test_byte_decode_table():
    # the steps of the codes 1..127 (each followed by its negative)
    data = b''.join(struct.pack('bb', code, -code) for code in range(1, 128))
    snd, code, _, _ = opened(wss(data, 8))
    assert code == 0
    steps = unpack16(snd.pcm)[0::2]
    assert unpack16(snd.pcm)[1::2] == [0] * 127
    assert steps[:20] == [1, 1, 1, 1, 1, 1, 1, 1, 2, 2, 2, 2, 2, 3, 3, 3, 4, 4, 4, 5]
    assert steps[-8:] == [18473, 20049, 21760, 23616, 25631, 27818, 30191, 32767]
    # -128 wraps round to a positive step, and sums saturate
    snd, code, _, _ = opened(wss(bytes([0x80, 0x80, 0x7F, 0x81, 0x81]), 8))
    assert unpack16(snd.pcm) == [29974, 32767, 32767, 0, -32767]


def test_byte_stereo_keeps_a_state_per_channel():
    data = struct.pack('6b', 20, -20, 20, -20, 0, 20)
    snd, code, _, _ = opened(wss(data, 8, channels=2))
    assert code == 0
    assert unpack16(snd.pcm) == [5, -5, 10, -10, 10, -5]


def test_nibble_decode():
    # high nibble first; index 7 = no change, 8 = +64, 6 = -64, 14 = +8192, 0 = -8192, 15 = 0
    snd, code, _, _ = opened(wss(bytes([0x87, 0x86, 0xEE, 0xEE, 0xEF, 0x00]), 4))
    assert code == 0
    assert unpack16(snd.pcm) == [64, 64, 128, 64, 8256, 16448, 24640, 32767, 32767, 32767,
                                 24575, 16383]
    snd, code, _, _ = opened(wss(bytes([0x86, 0x86, 0xE0]), 4, channels=2))
    assert unpack16(snd.pcm) == [64, -64, 128, -128, 8320, -8320]


@pytest.mark.parametrize('kind,tolerance', [(SoundType.WSS_BYTE, 1200), (SoundType.WSS_NIBBLE, 4500)])
@pytest.mark.parametrize('channels', [1, 2])
def test_compress_roundtrip(tmp_path, kind, tolerance, channels):
    samples = sine(4000, amplitude=9000.0, freq=220.0)
    if channels == 2:
        samples = [v for pair in zip(samples, reversed(samples)) for v in pair]
    snd, code, _, _ = opened(wav(pcm16(samples), channels=channels))
    assert code == 0
    out = tmp_path / 'packed.wss'
    assert snd.wss_Create(out, kind) == 0
    raw = out.read_bytes()
    assert raw[:4] == b'WSS0' and struct.unpack_from('<i', raw, 4)[0] == kind
    assert len(raw) == 26 + len(samples) // (2 if kind == 4 else 1)
    again, code, _, _ = opened(str(out))
    assert code == 0 and again.wss_GetSoundType() == kind
    decoded = unpack16(again.pcm)
    assert len(decoded) == len(samples)
    assert max(abs(a - b) for a, b in zip(decoded, samples)) < tolerance
    # the compressed form is stable once it has been through the codec
    assert again.wss_Create(tmp_path / 'again.wss', kind) == 0
    third, _, _, _ = opened(str(tmp_path / 'again.wss'))
    assert max(abs(a - b) for a, b in zip(unpack16(third.pcm), decoded)) < tolerance


# ---------------------------------------------------------------------- wss_Create

def test_create_wav_and_wss(tmp_path):
    data = pcm16(sine(500))
    source = wav(data)
    snd, code, _, _ = opened(source)
    assert code == 0
    assert snd.wss_Create(tmp_path / 'copy.wav', 1) == 0
    assert (tmp_path / 'copy.wav').read_bytes() == source
    assert snd.wss_Create(tmp_path / 'plain.wss', 0) == 0
    assert (tmp_path / 'plain.wss').read_bytes() == wss(data, 0)
    assert snd.wss_Create(tmp_path / 'other.bin', 7) == 0        # anything else is a wav
    assert (tmp_path / 'other.bin').read_bytes() == source
    back, code, _, _ = opened(str(tmp_path / 'plain.wss'))
    assert code == 0 and back.pcm == data and back.wss_GetSoundType() == 0
    assert back.wss_Create(tmp_path / 'back.wav') == 0           # default kind: wav
    assert (tmp_path / 'back.wav').read_bytes() == source


def test_create_failures(tmp_path):
    snd, code, _, errors = opened(wav(bytes(range(16)), bits=8))
    assert code == 0
    assert snd.wss_Create(tmp_path / 'x.wss', 8) == SoundError.NOT_16BIT == 21
    assert snd.wss_Create(tmp_path / 'x.wss', 4) == 21
    assert snd.wss_Create(tmp_path / 'no_such_dir' / 'x.wav', 1) == 3
    assert snd.wss_Create(tmp_path / 'x.ogg', 2) == SoundError.INVALID_OGG == 22
    assert errors[-1].endswith('BisSound:invalid ogg\n')
    assert snd.wss_Create(b'pbo entry') == 11

    empty = BisSound()
    errors = []
    empty.err_callback = errors.append
    assert empty.wss_Create(tmp_path / 'e.wav', 1) == 11
    assert errors == ['\n%s: file as no pcm data\n' % (tmp_path / 'e.wav')]
    assert not (tmp_path / 'e.wav').exists()


def test_odd_sized_8bit_wav_is_padded(tmp_path):
    snd, code, _, _ = opened(wss(bytes([1, 2, 3]), 0, bits=8))
    assert code == 0
    assert snd.wss_Create(tmp_path / 'odd.wav', 1) == 0
    raw = (tmp_path / 'odd.wav').read_bytes()
    assert len(raw) == 48 and raw[44:] == b'\x01\x02\x03\x00'
    assert struct.unpack_from('<I', raw, 4)[0] == 40 and struct.unpack_from('<I', raw, 40)[0] == 3
    assert opened(raw)[0].pcm == bytes([1, 2, 3])


# ---------------------------------------------------------------------- ogg

def ogg_bytes(channels=2, rate=44100, frames=1000):
    ident = b'\x01vorbis' + struct.pack('<IBIiiiBB', 0, channels, rate, 0, 128000, 0, 0xB8, 1)
    first = b'OggS' + struct.pack('<BBqIIIB', 0, 2, 0, 1, 0, 0, 1) + bytes((len(ident),)) + ident
    last = b'OggS' + struct.pack('<BBqIIIB', 0, 4, frames, 1, 1, 0, 0)
    return first + last


class FakeOgg:
    def __init__(self, audio=None):
        self.audio, self.created = audio, None

    def read(self, path):
        return self.audio

    def create(self, path, channels, rate, pcm, quality):
        self.created = (path, channels, rate, pcm, quality)
        with open(path, 'wb') as handle:
            handle.write(b'OggS')
        return True


def test_ogg_header_without_backend(tmp_path):
    path = tmp_path / 'voice.ogg'
    path.write_bytes(ogg_bytes())
    snd, code, text, errors = opened(str(path))
    assert code == 0 and errors == []
    assert text == ('OGG Stereo \r\n'
                    'SamplesPerSec 44100\r\n'
                    'BytesperSec   176400\r\n'
                    'BlockAlign    4\r\n'
                    'BitsPerSample 16\r\n'
                    'Playtime:     0.01 Seconds\r\n'
                    'Audio data:   4000 bytes\r\n'
                    'Filesize:     %d bytes\r\n' % path.stat().st_size)
    assert snd.wss_GetSoundType() == SoundType.OGG == 2
    assert snd.wss_IsMono() == 0 and snd.pcm is None

    (tmp_path / 'bad.ogg').write_bytes(b'not an ogg at all' * 5)
    assert opened(str(tmp_path / 'bad.ogg'))[1] == SoundError.INVALID_OGG
    assert opened(str(tmp_path / 'missing.ogg'))[1] == SoundError.INVALID_OGG

    snd, code, _, errors = opened(ogg_bytes(), name='in_pbo.ogg')
    assert code == 11 and errors == ['\nin_pbo.ogg: oggs are not supported from pbo\n\n']


def test_ogg_with_backend(tmp_path):
    path = tmp_path / 'voice.ogg'
    path.write_bytes(ogg_bytes(channels=1, rate=22050, frames=4))
    audio = pcm16([1, 2, 3, 4])
    snd = BisSound()
    snd.ogg_backend = FakeOgg(audio)
    assert snd.wss_Open(path) == 0
    assert snd.pcm == audio and snd.wss_IsMono() == 1
    assert snd.wss_Create(tmp_path / 'out.wav', 1) == 0
    assert (tmp_path / 'out.wav').read_bytes() == wav(audio)
    # the pboProject use: wav in, ogg out
    assert snd.wss_Open(tmp_path / 'out.wav', 0, None) == 0
    assert snd.wss_Create(tmp_path / 'out.ogg', 2) == 0
    created = snd.ogg_backend.created
    assert created[1:4] == (1, 22050, audio) and created[4] == pytest.approx(0.4)
    assert BisSound.ogg_backend is None             # the instance attribute did not leak


# ---------------------------------------------------------------------- resample / lip

def test_resample(tmp_path):
    rate = 22050
    samples = sine(4410, rate=rate, freq=300.0)
    source = tmp_path / 'tone.wav'
    source.write_bytes(wav(pcm16(samples), rate=rate))
    snd, code, _, _ = opened(str(source))
    assert code == 0
    out = tmp_path / 'half.wav'
    assert snd.wss_Resample(out, 11025) == 0
    again, code, _, _ = opened(str(out))
    assert code == 0 and again.sample_rate == 11025 and again.wss_GetSoundType() == 1
    half = unpack16(again.pcm)
    assert len(half) == 2206                         # 2205 padded to the block alignment
    expect = sine(2205, rate=11025, freq=300.0)
    assert max(abs(a - b) for a, b in zip(half[50:2150], expect[50:2150])) < 400

    # no name: written back over the opened file, in its own format
    wss_path = tmp_path / 'tone.wss'
    assert snd.wss_Open(str(source)) == 0 and snd.wss_Create(wss_path, 0) == 0
    assert snd.wss_Open(str(wss_path)) == 0
    assert snd.wss_Resample(None, 44100, 4) == 0
    back, code, _, _ = opened(str(wss_path))
    assert code == 0 and back.wss_GetSoundType() == 0 and back.sample_rate == 44100
    assert len(back.pcm) == 2 * 8820

    eight, _, _, _ = opened(wav(bytes(16), bits=8))
    assert eight.wss_Resample(tmp_path / 'e.wav', 8000) == SoundError.NOT_16BIT
    assert BisSound().wss_Resample('', 8000) == 3


def test_resample_stereo_keeps_channels_apart(tmp_path):
    left = sine(2000, rate=8000, freq=200.0)
    samples = [v for pair in zip(left, [1000] * 2000) for v in pair]
    snd, code, _, _ = opened(wav(pcm16(samples), channels=2, rate=8000))
    assert snd.wss_Resample(tmp_path / 's.wav', 4000) == 0
    out = unpack16(opened(str(tmp_path / 's.wav'))[0].pcm)
    assert len(out) == 2000
    assert all(abs(v - 1000) < 60 for v in out[21:1979:2])


def test_create_lip(tmp_path):
    def frame(amplitude):
        return [0, amplitude] * 5
    samples = frame(0) + frame(300) + frame(300) + frame(1000) + frame(0)
    path = tmp_path / 'say.wss'
    path.write_bytes(wss(pcm16(samples), 0, rate=1000))
    snd = BisSound()
    assert snd.wss_CreateLip(str(path), 0.01) == 0
    assert (tmp_path / 'say.lip').read_bytes() == (
        b'frame = 0.010\r\n'
        b'0.000, 0\r\n'
        b'0.010, 2\r\n'
        b'0.030, 7\r\n'
        b'0.040, 0\r\n'
        b'0.050, -1\r\n')
    # already open: no name needed
    os.remove(tmp_path / 'say.lip')
    assert snd.wss_CreateLip(None, 0.02) == 0
    assert (tmp_path / 'say.lip').read_bytes().startswith(b'frame = 0.020\r\n0.000, ')

    quiet = tmp_path / 'quiet.wav'
    quiet.write_bytes(wav(bytes(400), rate=1000))
    errors = []
    snd.err_callback = errors.append
    assert snd.wss_CreateLip(str(quiet), 0.01) == SoundError.ONLY_SILENCE == 19
    stereo = tmp_path / 'stereo.wav'
    stereo.write_bytes(wav(bytes(400), channels=2, rate=1000))
    assert snd.wss_CreateLip(str(stereo), 0.01) == SoundError.NOT_16BIT_MONO == 20
    assert snd.wss_CreateLip(str(tmp_path / 'nope.wav'), 0.01) == 3
    assert BisSound().wss_CreateLip('', 0.01) == 3


# ---------------------------------------------------------------------- real files


@pytest.mark.parametrize('path,kind,mono', [(BYTE_WSS, 8, 1), (PCM_WSS, 0, 1), (STEREO_WSS, 0, 0)])
def test_real_wss(path, kind, mono, tmp_path):
    if not os.path.isfile(path):
        pytest.skip('sample not present')
    snd, code, text, errors = opened(path)
    assert code == 0 and errors == []
    assert snd.wss_GetSoundType() == kind and snd.wss_IsMono() == mono
    assert snd.bits_per_sample == 16 and snd.pcm
    assert snd.wss_Create(tmp_path / 'same.wss', kind) == 0
    with open(path, 'rb') as handle:
        original = handle.read()
    if kind == 0:
        written = (tmp_path / 'same.wss').read_bytes()
        # the unused cbSize field of the header is zeroed
        assert written[:24] == original[:24] and written[26:] == original[26:]
        assert written[24:26] == b'\0\0'
    else:
        assert len((tmp_path / 'same.wss').read_bytes()) == len(original)


def test_real_ogg_header():
    if not os.path.isfile(OGG_FILE):
        pytest.skip('sample not present')
    snd, code, text, errors = opened(OGG_FILE, WssOptions.HEADER_ONLY)
    assert code == 0 and snd.wss_GetSoundType() == 2
    assert text.startswith('OGG Stereo \r\nSamplesPerSec 44100\r\n')


