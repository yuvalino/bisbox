"""BisSound: wss / wav / ogg sound files.

``WSS0`` files are a 4 byte magic, a 32 bit compression type, an 18 byte
``WAVEFORMATEX`` and the sample data:

* type 0: plain PCM,
* type 4: "nibble" compression -- every byte holds two 4 bit indices into a
  table of deltas (16 bit PCM only; one byte = two samples),
* type 8: "byte" compression -- every signed byte ``b`` is the delta
  ``sign(b) * 2 ** (|b| * 0.11811)`` (16 bit PCM only; one byte = one sample).

Both compressed forms keep one running value per channel.

Of Ogg/Vorbis files only the *header* is read here; decoding and encoding the
audio needs a backend, see :data:`BisSound.ogg_backend`.
"""

from __future__ import annotations

import enum
import math
import os
import shutil
import struct
import subprocess
import sys
from array import array
from typing import Any, Callable, Optional, Union

__all__ = ['BisSound', 'SoundType', 'WssOptions', 'SoundError', 'FfmpegOggBackend',
           'WAV_WARNING_RIFF_SIZE']

PrintCallback = Optional[Callable[[str], bool]]
PathOrBytes = Union[str, os.PathLike, bytes, bytearray, memoryview]

#: warning-class bit of "wav riff format overall size doesn't match actual data size"
WAV_WARNING_RIFF_SIZE = 0x200000


class SoundType(enum.IntEnum):
    """:meth:`BisSound.wss_GetSoundType` / the ``type`` of :meth:`BisSound.wss_Create`."""
    WSS = 0          # WSS0, uncompressed
    WAV = 1          # RIFF/WAVE
    OGG = 2          # Ogg/Vorbis
    WSS_NIBBLE = 4   # WSS0, nibble compressed
    WSS_BYTE = 8     # WSS0, byte compressed


class WssOptions(enum.IntFlag):
    """``options`` of :meth:`BisSound.wss_Open` (other bits are generic io options)."""
    HEADER_ONLY = 1  # list the header, do not expand compressed / ogg audio


class SoundError(enum.IntEnum):
    """Return codes of the BisSound methods (0..12 are the shared generic codes)."""
    NO_ERROR = 0
    GENERIC = 1
    OUT_OF_MEMORY = 2
    INVALID_FILE = 3
    DEBUG_TRAP = 4
    INTERNAL_THROW = 5
    CANNOT_WRITE = 6
    RESIDUAL_BYTES = 7
    UNKNOWN_EXCEPTION = 8
    USER_CANCELLED = 9
    WARNINGS_ARE_ERRORS = 10
    ERRORS_DETECTED = 11
    PREMATURE_EOF = 12
    UNKNOWN_COMPRESSION = 13
    UNKNOWN_FORMAT = 14
    UNKNOWN_CHANNELS = 15
    BAD_BYTE_ALIGNMENT = 16
    NOT_BLOCK_ALIGNED = 17
    ODD_DATA_BYTES = 18
    ONLY_SILENCE = 19
    NOT_16BIT_MONO = 20
    NOT_16BIT = 21
    INVALID_OGG = 22


_GENERIC_ERRORS = {
    0: 'No Error(s)',
    1: 'Generic Error',
    2: 'Out of memory',
    3: 'invalid/faulty file',
    4: "debug trap (you shouldn't see this)",
    5: 'Internally generated throw. See stderr for msg',
    6: 'cannot write to file',
    7: 'residual bytes in file',
    8: 'the dll recieved an unknown exception trap',
    9: 'User cancelled',
    10: 'Warnings are errors',
    11: 'Error(s) detected',
    12: 'premature EOF',
}

_SOUND_ERRORS = {
    13: 'Unsupported/Unknown compression type',
    14: 'DeWss: UNKNOWN_FORMAT',
    15: 'DeWss: UNKNOWN_CHANNELS',
    16: 'Bad Byte Alignment',
    17: 'Data size is not block aligned',
    18: 'wav file has odd number of data bytes',
    19: 'pcm data contains only silence',
    20: 'pcm data is not 16bit mono',
    21: 'pcm data is not 16 bit',
    22: 'invalid ogg',
}

_WAVEFORMAT = struct.Struct('<HHIIHH')   # tag, channels, rate, bytes/sec, block align, bits

# nibble compression: delta per 4 bit index (index 15 is unused and adds nothing)
_NIBBLE_DELTAS = (-8192, -4096, -2048, -1024, -512, -256, -64, 0,
                  64, 256, 512, 1024, 2048, 4096, 8192, 0)
# upper bound (exclusive) of the difference that still maps to each index, last one open ended
_NIBBLE_LIMITS = (-6143, -3071, -1535, -767, -383, -159, -31, 32,
                  160, 384, 768, 1536, 3072, 6144)

# byte compression: delta = sign * 2 ** (|code| * _BYTE_EXPONENT), truncated, for the signed
# byte ``code``; indexed here by the unsigned byte.  The step of -128 does not fit 16 bits
# and wraps round to a positive one.
_BYTE_EXPONENT = 0.1181098895414926


def _byte_delta(byte: int) -> int:
    code = byte - 256 if byte > 127 else byte
    if not code:
        return 0
    step = int(2.0 ** (abs(code) * _BYTE_EXPONENT))
    step = -step if code < 0 else step
    return (step + 0x8000 & 0xFFFF) - 0x8000


_BYTE_DELTAS = tuple(_byte_delta(byte) for byte in range(256))

# lip sync: (level upper bound, mouth phase); levels are relative to the loudest frame
_LIP_LEVELS = ((0.05, 0), (0.2, 1), (0.35, 2), (0.5, 3), (0.65, 4), (0.8, 5), (0.95, 6))
_LIP_OPEN = 7


class _Abort(Exception):
    """Carries an error code: the public method returns the code."""

    def __init__(self, code: int):
        super().__init__(code)
        self.code = code


class _Message(Exception):
    """Carries an error text: printed as ``\\n<file>: <text>\\n``, the public method returns 11."""


def _f32(value: float) -> float:
    return struct.unpack('<f', struct.pack('<f', value))[0]


def _samples(pcm: bytes) -> array:
    """16 bit little endian PCM as an array of ints (a trailing odd byte is dropped)."""
    out = array('h')
    out.frombytes(bytes(pcm[:len(pcm) & ~1]))
    if sys.byteorder == 'big':
        out.byteswap()
    return out


def _pcm(samples: array) -> bytes:
    if sys.byteorder == 'big':
        samples = array('h', samples)
        samples.byteswap()
    return samples.tobytes()


def _clamp16(value: int) -> int:
    return 32767 if value > 32767 else -32768 if value < -32768 else value


# ---------------------------------------------------------------------- codecs

def _nibble_decode(data: bytes, channels: int) -> bytes:
    out = array('h', bytes(4 * len(data)))
    left = right = 0
    stereo = channels != 1
    pos = 0
    for byte in data:
        left = _clamp16(left + _NIBBLE_DELTAS[byte >> 4])
        out[pos] = left
        if stereo:
            right = _clamp16(right + _NIBBLE_DELTAS[byte & 15])
            out[pos + 1] = right
        else:
            left = _clamp16(left + _NIBBLE_DELTAS[byte & 15])
            out[pos + 1] = left
        pos += 2
    return _pcm(out)


def _nibble_index(diff: int) -> int:
    for index, limit in enumerate(_NIBBLE_LIMITS):
        if diff < limit:
            return index
    return 14


def _nibble_encode(pcm: bytes, channels: int) -> bytes:
    samples = _samples(pcm)
    out = bytearray(len(samples) >> 1)
    state = [0, 0]
    second = 0 if channels == 1 else 1
    for pos in range(len(out)):
        high = _nibble_index(samples[2 * pos] - state[0])
        state[0] += _NIBBLE_DELTAS[high]
        low = _nibble_index(samples[2 * pos + 1] - state[second])
        state[second] += _NIBBLE_DELTAS[low]
        out[pos] = high << 4 | low
    return bytes(out)


def _byte_decode(data: bytes, channels: int) -> bytes:
    out = array('h', bytes(2 * len(data)))
    state = [0] * max(1, channels)
    channel = 0
    for pos, byte in enumerate(data):
        if byte:
            state[channel] = _clamp16(state[channel] + _BYTE_DELTAS[byte])
        out[pos] = state[channel]
        channel += 1
        if channel == channels:
            channel = 0
    return _pcm(out)


_byte_tables: Optional[tuple] = None


def _byte_encoder_tables() -> tuple:
    """(step per code 0..127, code per absolute difference 0..32768), built in float32 steps."""
    global _byte_tables
    if _byte_tables is None:
        base = _f32(_f32(32768.0) ** _f32(1.0 / 127.0))
        steps = [0] + [int(round(_f32(_f32(base ** code) + 0.5))) for code in range(1, 128)]
        scale = 1.0 / math.log(base)
        codes = bytearray(32769)
        for diff in range(1, 32769):
            codes[diff] = min(127, int(round(_f32(_f32(math.log(diff)) * scale + 0.5))))
        _byte_tables = (steps, bytes(codes))
    return _byte_tables


def _byte_encode(pcm: bytes, channels: int) -> bytes:
    steps, codes = _byte_encoder_tables()
    samples = _samples(pcm)
    out = bytearray(len(samples))
    state = [0] * max(1, channels)
    channel = 0
    for pos, sample in enumerate(samples):
        diff = sample - state[channel]
        if diff >= 0:
            code = codes[min(diff, 32767)]
            state[channel] += steps[code]
            out[pos] = code
        else:
            code = codes[min(-diff, 32767)]
            state[channel] -= steps[code]
            out[pos] = (256 - code) & 255
        channel += 1
        if channel == channels:
            channel = 0
    return bytes(out)


def _resample(samples: array, count: int, quality: int) -> array:
    """Windowed sinc (Hann, ``quality`` taps each side) to ``count`` output samples."""
    total = len(samples)
    out = array('h', bytes(2 * count))
    if not count:
        return out
    step = total / count
    two_pi = 6.283185482025146      # float32 values of 2 pi and pi
    pi = 3.141592741012573
    span = 2 * quality
    where = 0.0
    for index in range(count):
        acc = 0.0
        for tap in range(-quality, quality):
            source = int(tap + where)
            if not 0 <= source < total:
                continue
            x = source - where
            window = 0.5 - 0.5 * math.cos((x / span + 0.5) * two_pi)
            angle = x * pi
            acc += samples[source] * ((math.sin(angle) / angle if angle else 1.0) * window)
        out[index] = _clamp16(int(acc))
        where += step
    return out


# ---------------------------------------------------------------------- ogg

def _ogg_header(data: bytes) -> Optional[tuple]:
    """``(channels, rate, pcm frames)`` of an Ogg/Vorbis stream, or None."""
    if data[:4] != b'OggS' or len(data) < 58:
        return None
    segments = data[26]
    packet = 27 + segments
    if data[packet:packet + 7] != b'\x01vorbis':
        return None
    channels = data[packet + 11]
    rate = struct.unpack_from('<I', data, packet + 12)[0]
    frames = 0
    last = data.rfind(b'OggS')
    if last >= 0 and last + 14 <= len(data):
        granule = struct.unpack_from('<q', data, last + 6)[0]
        if granule > 0:
            frames = granule
    if not channels or not rate:
        return None
    return channels, rate, frames


class FfmpegOggBackend:
    """Ogg/Vorbis through an external ``ffmpeg`` (or ``oggdec`` / ``oggenc``) program.

    Anything with the same two methods can be assigned to
    :data:`BisSound.ogg_backend`.
    """

    def __init__(self, ffmpeg: Optional[str] = None):
        self.ffmpeg = ffmpeg or shutil.which('ffmpeg')
        self.oggdec = shutil.which('oggdec')
        self.oggenc = shutil.which('oggenc')

    def available(self) -> bool:
        return bool(self.ffmpeg or (self.oggdec and self.oggenc))

    @staticmethod
    def _run(command: list, feed: Optional[bytes] = None) -> Optional[bytes]:
        try:
            done = subprocess.run(command, input=feed, stdout=subprocess.PIPE,
                                  stderr=subprocess.DEVNULL, check=False)
        except OSError:
            return None
        return done.stdout if done.returncode == 0 else None

    def read(self, path: str) -> Optional[bytes]:
        """Decode to interleaved 16 bit little endian PCM (None on failure)."""
        if self.ffmpeg:
            return self._run([self.ffmpeg, '-v', 'error', '-i', path,
                              '-f', 's16le', '-acodec', 'pcm_s16le', '-'])
        if self.oggdec:
            return self._run([self.oggdec, '-Q', '-R', '-b', '16', '-e', '0', '-s', '1',
                              '-o', '-', path])
        return None

    def create(self, path: str, channels: int, rate: int, pcm: bytes, quality: float) -> bool:
        """Encode 16 bit PCM to ``path``; ``quality`` is the vorbis quality 0..1 (wss_Create uses 0.4)."""
        if self.ffmpeg:
            done = self._run([self.ffmpeg, '-v', 'error', '-y', '-f', 's16le', '-ar', str(rate),
                              '-ac', str(channels), '-i', '-', '-c:a', 'libvorbis',
                              '-q:a', '%g' % (quality * 10.0), path], pcm)
        elif self.oggenc:
            done = self._run([self.oggenc, '-Q', '-r', '-B', '16', '-C', str(channels),
                              '-R', str(rate), '-q', '%g' % (quality * 10.0), '-o', path, '-'],
                             pcm)
        else:
            return False
        return done is not None and os.path.isfile(path)


# ---------------------------------------------------------------------- the engine

class BisSound:
    """Reads, converts, resamples and writes one wss / wav / ogg sound.

    ``BisSound(dll=None)``: ``dll`` is the owning ``BisDLL`` (optional, used
    for :meth:`GetIO` and the warning / error class masks).

    Attributes:

    * ``err_callback`` -- where error text goes (``None``: the io object of
      the owning ``BisDLL`` when it can take it, else ``sys.stderr``);
    * ``ogg_backend`` -- object with ``read(path) -> pcm bytes | None`` and
      ``create(path, channels, rate, pcm, quality) -> bool``; ``None`` picks
      :class:`FfmpegOggBackend` when such a program is installed;
    * ``channels``, ``sample_rate``, ``bits_per_sample``, ``pcm`` -- the
      loaded format and audio.
    """

    #: shared default ogg codec (see the class docstring)
    ogg_backend: Any = None

    def __init__(self, dll: Any = None):
        self._dll = dll
        self.err_callback: PrintCallback = None
        self._callback: PrintCallback = None
        self._options = 0
        self._name = ''
        self._type = 0
        self._tag = 0
        self._channels = 0
        self._rate = 0
        self._bytes_per_sec = 0
        self._block_align = 0
        self._bits = 0
        self._extra = 0
        self._data: Optional[bytes] = None

    # ------------------------------------------------------------------ attributes

    @property
    def channels(self) -> int:
        return self._channels

    @property
    def sample_rate(self) -> int:
        return self._rate

    @property
    def bits_per_sample(self) -> int:
        return self._bits

    @property
    def pcm(self) -> Optional[bytes]:
        """The audio as loaded: PCM, or the raw compressed bytes after a HEADER_ONLY open."""
        return self._data

    # ------------------------------------------------------------------ plumbing

    def _out(self, text: str) -> None:
        if self._callback is not None:
            self._callback(text)

    def _err(self, text: str) -> None:
        if self.err_callback is not None:
            self.err_callback(text)
            return
        sink = getattr(self.GetIO(), 'io_callbackerr', None)
        if callable(sink):
            try:
                sink(text)
                return
            except TypeError:
                pass
        sys.stderr.write(text)

    def _warning_masks(self) -> tuple:
        getter = getattr(self._dll, 'dll_get_warnings_and_errors', None)
        if callable(getter):
            try:
                classes = getter()
                return (int(classes.get_warnings_errors_or_both(3)),
                        int(classes.get_warnings_errors_or_both(2)))
            except (AttributeError, TypeError, ValueError):
                pass
        return (-1, 0)

    def _warn(self, mask: int, text: str) -> None:
        shown, fatal = self._warning_masks()
        if not shown & mask:
            return
        self._err('\n***warning***%s:%s\n' % (self._name, text))
        if fatal & mask:
            self._throw(SoundError.ERRORS_DETECTED, 'this warning is set as an error\n')

    def _throw(self, code: int, text: str) -> None:
        self._err(text)
        raise _Abort(code)

    def _guard(self, name: str, work: Callable[[], int]) -> int:
        try:
            code = work()
        except _Message as exc:
            self._err('\n%s: %s\n' % (name, exc))
            return int(SoundError.ERRORS_DETECTED)
        except _Abort as exc:
            return self.ExitMessage(name, exc.code)
        except (struct.error, IndexError, ValueError, OverflowError, MemoryError,
                ZeroDivisionError):
            return self.ExitMessage(name, SoundError.UNKNOWN_EXCEPTION)
        return self.ExitMessage(name, code)

    def _ogg(self) -> Any:
        backend = self.ogg_backend
        if backend is None:
            backend = FfmpegOggBackend()
            if not backend.available():
                return None
        return backend

    # ------------------------------------------------------------------ generic methods

    def Close(self) -> None:
        """Drops the audio data (the header fields stay)."""
        self._data = None

    def ErrorString(self, code: int) -> str:
        """The text of an error code."""
        code = int(code)
        return _SOUND_ERRORS.get(code) or _GENERIC_ERRORS.get(code, 'dll Unknown Error')

    def ExitMessage(self, name: str, code: int) -> int:
        """Prints ``\\n<name> BisSound:<error text>\\n`` for error codes (not 0,
        -1, 11 or codes >= 100) and hands the code back.
        """
        code = int(code)
        if code < 100 and code not in (0, -1, 11):
            self._err('\n%s BisSound:%s\n' % (name, self.ErrorString(code)))
        return code

    def GetIO(self) -> Any:
        """The io object of the owning ``BisDLL`` when there is one, else ``None``."""
        getter = getattr(self._dll, 'GetIO', None)
        if callable(getter):
            try:
                return getter()
            except TypeError:
                return None
        return None

    # ------------------------------------------------------------------ reading

    def _set_format(self, raw: bytes) -> None:
        (self._tag, self._channels, self._rate, self._bytes_per_sec,
         self._block_align, self._bits) = _WAVEFORMAT.unpack_from(raw)
        if len(raw) >= 18:
            self._extra = struct.unpack_from('<H', raw, 16)[0]

    def _open_ogg(self, path: str, from_memory: bool, header_only: bool) -> tuple:
        if from_memory:
            raise _Message('oggs are not supported from pbo\n')
        self._type = SoundType.OGG
        self._out('OGG ')
        self._bits = 16
        self._tag = 1
        try:
            with open(path, 'rb') as handle:
                raw = handle.read()
        except OSError:
            return None, 0, 0
        info = _ogg_header(raw)
        if info is None:
            return None, 0, 0
        channels, rate, frames = info
        audio = b''
        if not header_only:
            backend = self._ogg()
            decoded = backend.read(path) if backend is not None else None
            if decoded is not None:
                audio = bytes(decoded)
        size = len(audio) if audio else frames * channels * 2
        self._channels = channels
        self._block_align = (2 * channels) & 0xFFFF
        self._rate = rate
        self._bytes_per_sec = (rate * self._block_align) & 0xFFFFFFFF
        return audio, size, len(raw)

    def _open_wav(self, raw: bytes) -> tuple:
        """Returns ``(data, fmt chunk size)``; position 4 is just behind ``RIFF``."""
        self._out('WAV ')
        self._type = SoundType.WAV
        if len(raw) < 8:
            raise _Abort(SoundError.PREMATURE_EOF)
        if struct.unpack_from('<I', raw, 4)[0] != len(raw) - 8:
            self._warn(WAV_WARNING_RIFF_SIZE,
                       "\nwav riff format overall size doesn't match actual data size\n")
        if raw[8:12] != b'WAVE' or raw[12:16] != b'fmt ':
            raise _Abort(SoundError.UNKNOWN_FORMAT)
        if len(raw) < 20:
            raise _Abort(SoundError.PREMATURE_EOF)
        fmt_size = struct.unpack_from('<I', raw, 16)[0]
        if fmt_size != 16 and fmt_size < 18:
            raise _Abort(SoundError.UNKNOWN_FORMAT)
        taken = 16 if fmt_size == 16 else 18
        if len(raw) < 20 + taken:
            raise _Abort(SoundError.PREMATURE_EOF)
        self._set_format(raw[20:20 + taken])
        return raw, 20 + taken, fmt_size

    def _wav_chunks(self, raw: bytes, pos: int, fmt_size: int) -> bytes:
        if (len(raw) - pos) & 1:
            raise _Message('wav file has odd number of bytes\n')
        if fmt_size > 18:
            if self._extra + 18 != fmt_size:
                # thrown as a string object nobody catches: "Illegal Wavefmt chunksize is %u"
                raise _Abort(SoundError.UNKNOWN_EXCEPTION)
            if self._extra:
                raise _Message('cannot handle additional fmt data\n')
        if pos >= len(raw):
            raise _Abort(SoundError.UNKNOWN_FORMAT)
        data = None
        while pos < len(raw):
            if pos + 8 > len(raw):
                raise _Abort(SoundError.PREMATURE_EOF)
            tag = raw[pos:pos + 4]
            size = struct.unpack_from('<i', raw, pos + 4)[0]
            pos += 8
            if size < 0 or pos + size > len(raw):
                raise _Abort(SoundError.PREMATURE_EOF)
            if tag == b'data':
                data = raw[pos:pos + size]
            pos += size
            if size & 1:
                if pos >= len(raw):
                    raise _Abort(SoundError.PREMATURE_EOF)
                pos += 1
        if data is None:
            raise _Abort(SoundError.UNKNOWN_FORMAT)
        return data

    def _load(self, name: str, raw: Optional[bytes], from_memory: bool) -> int:
        self._data = None
        header_only = bool(self._options & WssOptions.HEADER_ONLY)
        is_wav = False
        fmt_size = 16
        pos = 0
        file_size = 0
        if os.path.splitext(name)[1].lower() == '.ogg':
            data, size, file_size = self._open_ogg(name, from_memory, header_only)
            if data is None:
                return SoundError.INVALID_OGG
        else:
            if raw is None:
                return SoundError.INVALID_FILE
            file_size = len(raw)
            if len(raw) < 4:
                raise _Abort(SoundError.PREMATURE_EOF)
            magic = raw[:4]
            if magic == b'WSS0':
                if len(raw) < 26:
                    raise _Abort(SoundError.PREMATURE_EOF)
                self._type = struct.unpack_from('<i', raw, 4)[0]
                self._out('WSS ')
                self._set_format(raw[8:26])
                data = raw[26:]
            elif magic == b'RIFF':
                is_wav = True
                raw, pos, fmt_size = self._open_wav(raw)
                data = b''
            else:
                return SoundError.UNKNOWN_FORMAT
            size = len(data)

        if self._tag != 1:
            self._throw(SoundError.ERRORS_DETECTED,
                        'this is an undecodable OEM-compressed wav format type %u\n' % self._tag)
        if self._channels == 1:
            self._out('Mono ')
        elif self._channels == 2:
            self._out('Stereo ')
        else:
            return SoundError.UNKNOWN_CHANNELS
        ratio = 1.0
        if self._type == SoundType.WSS:
            self._out('UnCompressed')
        elif self._type == SoundType.WSS_NIBBLE:
            ratio = 4.0
            self._out('Nibble Compressed')
        elif self._type == SoundType.WSS_BYTE:
            ratio = 2.0
            self._out('Byte Compressed')
        elif self._type not in (SoundType.WAV, SoundType.OGG):
            return SoundError.UNKNOWN_COMPRESSION
        self._out('\r\n')
        self._out('SamplesPerSec %d\r\n' % self._rate)
        self._out('BytesperSec   %d\r\n' % self._bytes_per_sec)
        self._out('BlockAlign    %d\r\n' % self._block_align)
        self._out('BitsPerSample %d\r\n' % self._bits)
        if self._bits & 7:
            self._out('\nBits per sample not 8 ,16 , 24\n')
            return SoundError.UNKNOWN_FORMAT
        if not 1 <= self._block_align <= 4:
            return SoundError.BAD_BYTE_ALIGNMENT
        if self._block_align != (self._bits >> 3) * self._channels \
                or (self._rate * self._block_align) & 0xFFFFFFFF != self._bytes_per_sec:
            return SoundError.UNKNOWN_FORMAT
        if is_wav:
            data = self._wav_chunks(raw, pos, fmt_size)
            size = len(data)
        self._extra = 0
        if self._type < 4 and size % self._block_align:
            return SoundError.NOT_BLOCK_ALIGNED
        divisor = (self._bytes_per_sec * self._channels) & 0xFFFFFFFF
        seconds = size * ratio / divisor if divisor else math.inf
        self._out('Playtime:     %.2f Seconds\r\n' % seconds)
        self._out('Audio data:   %d bytes%s\r\n'
                  % (size, ' (compressed)' if self._type >= 4 else ''))
        self._out('Filesize:     %d bytes\r\n' % file_size)
        if self._type == SoundType.OGG:
            self._data = data or None
            return 0
        if self._bits != 16 and self._type >= 4:
            raise _Message('file is wss compressed but not 16bit\n')
        if not header_only:
            if self._type == SoundType.WSS_NIBBLE:
                data = _nibble_decode(data, self._channels)
            elif self._type == SoundType.WSS_BYTE:
                data = _byte_decode(data, self._channels)
        self._data = bytes(data) or None
        return 0

    def wss_Open(self, source: PathOrBytes, options: int = 0, callback: PrintCallback = None,
                 *, name: Optional[str] = None) -> int:
        """Loads a ``.wss``, ``.wav`` or ``.ogg``.  ``source`` is a path, or the
        file content as bytes (give ``name`` so the extension is known).
        wss/wav are told apart by their magic, ogg by the extension.
        ``options``: :class:`WssOptions`.  The header listing (``WSS Mono Byte
        Compressed``, ``SamplesPerSec ...``) goes to ``callback`` piece by
        piece.

        Compressed wss audio is expanded to PCM unless ``HEADER_ONLY``.  For
        ogg the header is always read; the audio only when an ogg backend is
        available (otherwise the open still succeeds, without audio).

        Returns 0, or 3 (unreadable), 13 (unknown wss compression type), 14
        (not wss/wav, bad fmt chunk, no data chunk, inconsistent header), 15
        (not mono/stereo), 16 (block align not 1..4), 17 (data not block
        aligned), 22 (bad ogg), 12 (truncated), 11 (a message was printed:
        non-PCM wav, odd sized wav, ogg from a pbo, compressed wss that is not
        16 bit).
        """
        self._callback = callback
        self._options = int(options)
        from_memory = False
        raw: Optional[bytes]
        if isinstance(source, (bytes, bytearray, memoryview)):
            shown, raw, from_memory = name or '', bytes(source), True
        elif callable(getattr(source, 'read', None)) and not isinstance(source, (str, os.PathLike)):
            shown, raw, from_memory = name or str(getattr(source, 'name', '')), bytes(source.read()), True
        else:
            shown = os.fspath(source)
            if isinstance(shown, bytes):
                shown = os.fsdecode(shown)
            raw = None
            if os.path.splitext(shown)[1].lower() != '.ogg':
                try:
                    with open(shown, 'rb') as handle:
                        raw = handle.read()
                except OSError:
                    raw = None
        self._name = shown
        self._data = None
        return self._guard(shown, lambda: self._load(shown, raw, from_memory))

    def wss_IsMono(self) -> int:
        """1 when the loaded sound has one channel, else 0."""
        return int(self._channels == 1)

    def wss_GetSoundType(self) -> int:
        """What was opened: 0 = wss, 1 = wav, 2 = ogg, 4 = nibble compressed wss,
        8 = byte compressed wss (:class:`SoundType`).
        """
        return int(self._type)

    # ------------------------------------------------------------------ writing

    def _format_bytes(self, size: int) -> bytes:
        raw = _WAVEFORMAT.pack(self._tag, self._channels, self._rate, self._bytes_per_sec,
                               self._block_align, self._bits)
        return raw + struct.pack('<H', self._extra) if size == 18 else raw

    def _create(self, path: str, kind: int) -> int:
        data = self._data
        if kind == SoundType.OGG:
            backend = self._ogg()
            if backend is None or not data:
                return SoundError.INVALID_OGG
            done = backend.create(path, self._channels, self._rate, data, 0.4)
            return 0 if done else SoundError.INVALID_OGG
        if kind in (SoundType.WSS_NIBBLE, SoundType.WSS_BYTE):
            if self._bits != 16:
                return SoundError.NOT_16BIT
            if data:
                encode = _nibble_encode if kind == SoundType.WSS_NIBBLE else _byte_encode
                data = encode(data, self._channels)
        if kind in (SoundType.WSS, SoundType.WSS_NIBBLE, SoundType.WSS_BYTE):
            head = b'WSS0' + struct.pack('<i', kind) + self._format_bytes(18)
            tail = b''
        else:
            size = len(data or b'')
            pad = size & 1
            head = (b'RIFF' + struct.pack('<I', pad + size + 36) + b'WAVEfmt '
                    + struct.pack('<I', 16) + self._format_bytes(16)
                    + b'data' + struct.pack('<I', size))
            tail = b'\0' * pad   # an odd data size is padded with one byte after the samples
        if not data:
            raise _Message('file as no pcm data')
        try:
            with open(path, 'wb') as handle:
                handle.write(head + data + tail)
        except OSError:
            return SoundError.INVALID_FILE
        return 0

    def wss_Create(self, path: Union[str, os.PathLike], kind: int = SoundType.WAV) -> int:
        """Writes the loaded audio to ``path`` as ``kind`` (:class:`SoundType`):
        0 = plain wss, 4 / 8 = nibble / byte compressed wss, 2 = ogg (vorbis
        quality 0.4; needs an ogg backend), anything else = wav.  The file
        name's extension plays no part.

        Returns 0, or 3 (cannot create the file), 21 (compressed wss wanted
        but the audio is not 16 bit), 22 (ogg encoding failed or no ogg
        backend), 11 (message printed: nothing loaded, or ``path`` is not a
        path -- writing into a pbo is not implemented).
        """
        if not isinstance(path, (str, os.PathLike)):
            self._err('\n%s: %s\n' % ('', 'alerting pbo not not implemented yet'))
            return int(SoundError.ERRORS_DETECTED)
        name = os.fspath(path)
        return self._guard(name, lambda: self._create(name, int(kind)))

    def _resample_to(self, path: Any, rate: int, quality: int) -> int:
        name = os.fspath(path) if path else self._name
        if not name:
            return SoundError.INVALID_FILE
        taps = int(quality) or 10
        if self._bits != 16:
            return SoundError.NOT_16BIT
        samples = _samples(self._data or b'')
        channels = max(1, self._channels)
        old_rate = self._rate
        if not old_rate:
            raise _Abort(SoundError.GENERIC)
        if channels == 1:
            wanted = len(samples) * rate // old_rate
            padded = wanted
            if wanted % self._block_align:
                padded = wanted + self._block_align - wanted % self._block_align
            out = _resample(samples, wanted, taps)
            out.extend([0] * (padded - wanted))
        else:
            # each channel is filtered on its own
            frames = len(samples) // channels
            wanted = frames * rate // old_rate
            parts = [_resample(samples[channel::channels], wanted, taps)
                     for channel in range(channels)]
            out = array('h', bytes(2 * wanted * channels))
            for channel, part in enumerate(parts):
                out[channel::channels] = part
        self._rate = rate & 0xFFFFFFFF
        self._bytes_per_sec = (rate * self._block_align) & 0xFFFFFFFF
        self._data = _pcm(out) or None
        return self._create(name, self._type)

    def wss_Resample(self, path: Union[str, os.PathLike, None], rate: int, quality: int = 0) -> int:
        """Converts the loaded 16 bit audio to ``rate`` samples per second with a
        Hann windowed sinc of ``quality`` taps per side (0 = 10) and writes it
        to ``path`` (empty / None: over the opened file) in the format it was
        opened as.

        Returns 0, 3 (no file name), 21 (not 16 bit) or a wss_Create code.
        """
        name = os.fspath(path) if path else ''
        return self._guard(name, lambda: self._resample_to(path, int(rate), int(quality)))

    def _lip(self, path: Any, frame: float) -> int:
        if path:
            name = os.fspath(path)
            self._callback = None
            self._options = 0
            self._name = name
            raw = None
            if os.path.splitext(name)[1].lower() != '.ogg':
                try:
                    with open(name, 'rb') as handle:
                        raw = handle.read()
                except OSError:
                    raw = None
            code = self._load(name, raw, False)
            if code:
                return code
        else:
            name = self._name
            if not name:
                return SoundError.INVALID_FILE
        target = os.path.splitext(name)[0] + '.lip'
        if self._channels != 1 or self._bits != 16:
            return SoundError.NOT_16BIT_MONO
        samples = _samples(self._data or b'')
        frame = _f32(frame)
        window = int(_f32(self._rate * frame))
        if window <= 0:
            raise _Abort(SoundError.GENERIC)
        count = len(samples) // window
        levels = []
        for index in range(count):
            start = index * window
            first = samples[start]
            levels.append(float(sum(abs(samples[pos] - first)
                                    for pos in range(start + 1, start + window))))
        loudest = max(levels, default=0.0)
        if loudest <= 0.0:
            return SoundError.ONLY_SILENCE
        scale = 1.0 / loudest
        step = 1.0 / self._rate * window
        lines = ['frame = %.3f\r\n' % frame]
        when = 0.0
        previous = -1
        for level in levels:
            phase = _LIP_OPEN
            for limit, value in _LIP_LEVELS:
                if limit >= scale * level:
                    phase = value
                    break
            if phase != previous:
                lines.append('%.3f, %d\r\n' % (when, phase))
                previous = phase
            when += step
        if previous != -1:
            lines.append('%.3f, -1\r\n' % when)
        try:
            with open(target, 'w', encoding='latin-1', newline='') as handle:
                handle.write(''.join(lines))
        except OSError:
            return SoundError.INVALID_FILE
        return 0

    def wss_CreateLip(self, path: Union[str, os.PathLike, None], frame: float) -> int:
        """Writes ``<sound name>.lip`` next to the sound: the mouth phase (0..7)
        per ``frame`` seconds, from the loudness of each frame relative to the
        loudest one; only changes of phase are listed and a final ``-1``
        closes the mouth.  ``path`` is the sound to open first (empty / None:
        use what is already open).  Needs 16 bit mono audio.

        Returns 0, or a wss_Open code, 3 (no file name / cannot write), 19
        (silence, or shorter than one frame), 20 (not 16 bit mono).
        """
        name = os.fspath(path) if path else ''
        return self._guard(name, lambda: self._lip(path, float(frame)))
