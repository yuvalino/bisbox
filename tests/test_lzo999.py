"""LZO1X-999 compressor: round trips and fixed output vectors."""

import random

import pytest

from bisbox.depbo._lz import lzo1x_999_compress, lzo1x_decompress


def _random_bytes(seed: int, size: int) -> bytes:
    rnd = random.Random(seed)
    return bytes(rnd.getrandbits(8) for _ in range(size))


def _words(seed: int, count: int) -> bytes:
    rnd = random.Random(seed)
    words = [bytes(rnd.getrandbits(8) for _ in range(rnd.randint(2, 9))) for _ in range(12)]
    return b''.join(rnd.choice(words) for _ in range(count))


def _mixed(size: int) -> bytes:
    """Runs, repeated records, text and noise, with repeats far apart."""
    rnd = random.Random(99)
    parts = []
    total = 0
    records = [bytes(rnd.getrandbits(8) for _ in range(12)) for _ in range(300)]
    while total < size:
        kind = rnd.randrange(5)
        if kind == 0:
            part = bytes([rnd.getrandbits(8)]) * rnd.randint(1, 5000)
        elif kind == 1:
            part = b''.join(rnd.choice(records) for _ in range(rnd.randint(1, 400)))
        elif kind == 2:
            part = b'lorem ipsum dolor sit amet, ' * rnd.randint(1, 60)
        elif kind == 3:
            part = bytes(rnd.getrandbits(8) for _ in range(rnd.randint(1, 3000)))
        else:
            part = b''.join((i * 3).to_bytes(4, 'little') for i in range(rnd.randint(1, 1500)))
        parts.append(part)
        total += len(part)
    return b''.join(parts)[:size]


ROUND_TRIPS = {
    'empty': b'',
    'one byte': b'Z',
    'two bytes': b'ZZ',
    'short literals': b'hello world',
    '238 literals': _random_bytes(1, 238),
    '239 literals': _random_bytes(2, 239),
    'long run': b'\x00' * 70000,
    'short period': b'ab' * 5000,
    'repeated text': b'the quick brown fox jumps over the lazy dog. ' * 200,
    'random': _random_bytes(3, 20000),
    'two symbols': bytes(random.Random(4).choice(b'ab') for _ in range(20000)),
    'words': _words(5, 5000),
    'far repeat': _random_bytes(6, 500) + b'\x00' * 48000 + _random_bytes(6, 500),
}


@pytest.mark.parametrize('name', list(ROUND_TRIPS))
def test_round_trip(name):
    data = ROUND_TRIPS[name]
    packed = lzo1x_999_compress(data)
    assert packed.endswith(b'\x11\x00\x00')
    assert lzo1x_decompress(packed, 0, len(data)) == (data, len(packed))


def test_round_trip_300k_mixed():
    data = _mixed(300 * 1024)
    packed = lzo1x_999_compress(data)
    assert len(packed) < len(data) // 2
    assert lzo1x_decompress(packed, 0, len(data)) == (data, len(packed))


def test_accepts_bytearray_and_memoryview():
    data = b'abcabcabcabcabcabc' * 10
    expected = lzo1x_999_compress(data)
    assert lzo1x_999_compress(bytearray(data)) == expected
    assert lzo1x_999_compress(memoryview(data)) == expected


VECTORS = [
    (b'', '110000'),
    (b'A', '1241110000'),
    (b'hello world', '1c68656c6c6f20776f726c64110000'),
    (b'\x00' * 300, '120020000b0000110000'),
    (b'abcabcabcabcabcabcabcabcabcabcabcabcX', '146162633f090058110000'),
    (b'the quick brown fox jumps over the lazy dog. ' * 4,
     '3074686520717569636b2062726f776e20666f78206a756d7073206f766572207803076c617a7920'
     '646f672e202066b000110000'),
    (_words(7, 40),
     '299395f239a1178d6c0fd309166f6b11ae886dc6507795ec748802055d950e5f188cb61048040b1a'
     '9492a3248a1e924e8fd0ae9395279800e80244048405440648007005050cf9380b8edb224a9a0a93'
     '959800f405ec0306f22665a60c12d29e34cc068a089395297e0193958c02e0072b3000ac0d110000'),
]


@pytest.mark.parametrize('index', range(len(VECTORS)))
def test_fixed_vectors(index):
    data, expected = VECTORS[index]
    assert lzo1x_999_compress(data).hex() == expected
