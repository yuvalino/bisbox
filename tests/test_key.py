"""DeKey: .bikey / .biprivatekey / .bisign reading.

Synthetic keys (made-up numbers, not real RSA material) always run; the real
samples from the game installs and P: are read in place when present.  The
private key on P: is only ever checked structurally: nothing of it is printed,
copied or compared against literals.
"""

import glob
import hashlib
import math
import os
import random
import struct

import pytest

from bisbox.depbo.key import DeKey, DeKeyErrors, KeyType

STEAM = r'D:\Program Files (x86)\Steam\steamapps\common'

PUBLIC_HEAD = bytes.fromhex('0602000000240000') + b'RSA1' + struct.pack('<II', 1024, 0x10001)
PRIVATE_HEAD = bytes.fromhex('0702000000240000') + b'RSA2' + struct.pack('<II', 1024, 0x10001)


def number(seed: int, size: int) -> bytes:
    """Deterministic filler standing in for key material."""
    return bytes((seed * 31 + i * 7) & 0xFF or 1 for i in range(size))


def make_bikey(name='test', modulus=None) -> bytes:
    blob = PUBLIC_HEAD + (modulus or number(1, 128))
    return name.encode() + b'\0' + struct.pack('<I', len(blob)) + blob


def make_private(name='test', modulus=None) -> bytes:
    blob = PRIVATE_HEAD + (modulus or number(1, 128))
    for seed in range(2, 7):
        blob += number(seed, 64)
    blob += number(7, 128)
    return name.encode() + b'\0' + struct.pack('<I', len(blob)) + blob


def make_bisign(name='test', version=3, modulus=None) -> bytes:
    out = make_bikey(name, modulus)
    out += struct.pack('<I', 128) + number(10, 128)
    if version > 1:
        out += struct.pack('<I', version)
        out += struct.pack('<I', 128) + number(11, 128)
        out += struct.pack('<I', 128) + number(12, 128)
    return out


def opened(data, **kw):
    key = DeKey()
    text = []
    code = key.key_Open(data, 0, text.append, **kw)
    return key, code, ''.join(text)


# ---------------------------------------------------------------------------
# synthetic
# ---------------------------------------------------------------------------

def test_public_key():
    key, code, text = opened(make_bikey('mykey'))
    assert code == 0
    assert text == "Internal Name: 'mykey' Type is: Public bikey\n"
    assert key.key_GetName() == 'mykey'
    assert key.key_GetType() == KeyType.PUBLIC == 0
    assert key.key_GetTypeStr() == 'Public bikey'
    rsa = key.key_GetRSA()
    assert len(rsa) == 152
    assert rsa[:4] == struct.pack('<I', 148) and rsa[12:16] == b'RSA1'
    assert key.key_GetBitLength() == 1024
    assert key.key_GetExponent() == 65537
    assert key.key_GetModulusBytes() == number(1, 128)
    assert key.key_GetModulus() == int.from_bytes(number(1, 128), 'little')
    assert key.key_GetBlob() == key.key_GetPublicBlob() == rsa[4:]
    assert key.key_MakePublicKeyFile() == make_bikey('mykey')
    assert not key.key_IsPrivate() and not key.key_IsSignature()
    assert key.key_GetSignatures() == [] and key.key_GetSignatureVersion() == 0
    with pytest.raises(ValueError):
        key.key_GetPrivateParts()


def test_private_key_and_matching():
    private, code, text = opened(make_private('mykey'))
    assert code == 0
    assert text == "Internal Name: 'mykey' Type is: Private bikey\n"
    assert private.key_GetType() == KeyType.PRIVATE == 3
    assert private.key_IsPrivate()
    assert len(private.key_GetRSA()) == 600
    assert len(private.key_GetBlob()) == 596
    parts = private.key_GetPrivateParts()
    assert sorted(parts) == ['d', 'dp', 'dq', 'e', 'iq', 'n', 'p', 'q']
    assert parts['e'] == 65537
    assert parts['n'] == int.from_bytes(number(1, 128), 'little')
    assert parts['p'] == int.from_bytes(number(2, 64), 'little')
    assert parts['d'] == int.from_bytes(number(7, 128), 'little')
    # the public key that belongs to it
    assert private.key_MakePublicKeyFile() == make_bikey('mykey')

    public, code, _ = opened(make_bikey('mykey'))
    assert code == 0
    assert private.key_Matches(public) and public.key_Matches(private)
    other, _, _ = opened(make_bikey('mykey', number(99, 128)))
    assert not private.key_Matches(other)
    # the name plays no part
    renamed, _, _ = opened(make_bikey('other'))
    assert private.key_Matches(renamed)


@pytest.mark.parametrize('version', [2, 3])
def test_bisign(version):
    key, code, text = opened(make_bisign('mykey', version))
    assert code == 0
    assert text == "Internal Name: 'mykey' Type is: bisign2\n"
    assert key.key_GetType() == KeyType.BISIGN2 == 1
    assert key.key_IsSignature()
    assert len(key.key_GetRSA()) == 552
    assert key.key_GetSignatureVersion() == version
    assert key.key_GetSignatures() == [number(10, 128), number(11, 128), number(12, 128)]
    assert key.key_GetPublicBlob() == PUBLIC_HEAD + number(1, 128)
    public, _, _ = opened(make_bikey('mykey'))
    assert key.key_Matches(public)
    # filler is not a signature
    assert key.key_GetSignatureHashes() == [None, None, None]


def test_obsolete_bisign_warns():
    key, code, text = opened(make_bisign('old', 1), name='old.bisign')
    assert code == 0
    assert key.key_GetType() == KeyType.BISIGN1 == 2
    assert text == ("Internal Name: 'old' Type is: bisign1\n"
                    "\n***warning***old.bisign:type is obsolete\n")
    assert key.key_GetSignatureVersion() == 1
    assert key.key_GetSignatures() == [number(10, 128)]


def test_obsolete_bisign_as_error():
    class Warnings:
        def get_warnings_errors_or_both(self, which):
            return 0x200          # shown, and fatal

    class Dll:
        def dll_get_warnings_and_errors(self):
            return Warnings()

        def GetIO(self):
            return 'the io'

    key = DeKey(Dll())
    assert key.GetIO() == 'the io'
    text = []
    assert key.key_Open(make_bisign('old', 1), 0, text.append, name='x') == 11
    assert text[-1] == '\nx: this warning is set as an error\n\n'


def _probable_prime(n: int) -> bool:
    if n % 2 == 0:
        return False
    for small in (3, 5, 7, 11, 13, 17, 19, 23, 29, 31, 37):
        if n % small == 0:
            return n == small
    d, r = n - 1, 0
    while d % 2 == 0:
        d //= 2
        r += 1
    for a in (2, 3, 5, 7, 11, 13, 17, 19, 23, 29, 31, 37):
        x = pow(a, d, n)
        if x in (1, n - 1):
            continue
        for _ in range(r - 1):
            x = x * x % n
            if x == n - 1:
                break
        else:
            return False
    return True


def _toy_key():
    """A throw-away 1024-bit RSA key from a fixed seed (test use only)."""
    rng = random.Random(20260101)
    primes = []
    while len(primes) < 2:
        cand = rng.getrandbits(512) | (3 << 510) | 1
        if _probable_prime(cand) and math.gcd(cand - 1, 65537) == 1:
            primes.append(cand)
    p, q = primes
    return p, q, p * q, pow(65537, -1, math.lcm(p - 1, q - 1))


def test_signature_hashes_roundtrip():
    p, q, n, d = _toy_key()
    assert n.bit_length() == 1024
    modulus = n.to_bytes(128, 'little')
    digests = [hashlib.sha1(bytes([i])).digest() for i in range(3)]
    prefix = bytes.fromhex('3021300906052b0e03021a05000414')
    sigs = []
    for digest in digests:
        padded = b'\x00\x01' + b'\xff' * (128 - 3 - len(prefix) - 20) + b'\x00' + prefix + digest
        sigs.append(pow(int.from_bytes(padded, 'big'), d, n).to_bytes(128, 'little'))
    data = make_bikey('toy', modulus)
    data += struct.pack('<I', 128) + sigs[0] + struct.pack('<I', 3)
    data += struct.pack('<I', 128) + sigs[1] + struct.pack('<I', 128) + sigs[2]
    sign, code, _ = opened(data)
    assert code == 0
    assert sign.key_GetSignatures() == sigs
    assert sign.key_GetSignatureHashes() == digests

    # and the private file of the same toy key
    blob = PRIVATE_HEAD + modulus
    for value in (p, q, d % (p - 1), d % (q - 1), pow(q, -1, p)):
        blob += value.to_bytes(64, 'little')
    blob += d.to_bytes(128, 'little')
    private, code, _ = opened(b'toy\0' + struct.pack('<I', len(blob)) + blob)
    assert code == 0
    assert private.key_Matches(sign)
    parts = private.key_GetPrivateParts()
    assert (parts['p'], parts['q'], parts['d'], parts['n']) == (p, q, d, n)


def test_errors():
    key = DeKey()
    quiet = lambda text: True
    assert key.key_Open(b'', 0, quiet) == DeKeyErrors.NO_NAME == 14
    assert key.key_Open(b'\0' + make_bikey()[5:], 0, quiet) == 14
    assert key.key_Open(make_bikey() + b'\0', 0, quiet) == DeKeyErrors.BAD_FILESIZE == 13
    assert key.key_GetType() == KeyType.UNKNOWN == -1
    assert key.key_GetName() == 'test'          # the name was read before the size check
    assert key.key_Open(make_bikey()[:-1], 0, quiet) == 13
    bad = bytearray(make_bikey())
    bad[5 + 12] = ord('X')                      # RSA1 -> XSA1
    assert key.key_Open(bytes(bad), 0, quiet) == DeKeyErrors.BAD_RSA_HEADER == 16
    # a private key must carry the private header
    wrong = bytearray(make_private())
    wrong[5 + 4] = 6
    assert key.key_Open(bytes(wrong), 0, quiet) == 16
    # 2048-bit keys are not understood: the size is unknown
    blob = bytes.fromhex('0602000000240000') + b'RSA1' + struct.pack('<II', 2048, 0x10001) + bytes(256)
    assert key.key_Open(b'big\0' + struct.pack('<I', len(blob)) + blob, 0, quiet) == 13


def test_missing_file_and_messages(tmp_path):
    key = DeKey()
    text = []
    path = str(tmp_path / 'nope.bikey')
    assert key.key_Open(path, 0, text.append) == DeKeyErrors.BAD_FILE == 3
    assert ''.join(text) == "\ncannot open '%s'\n\n%s DeKey:invalid/faulty file\n" % (path, path)
    text.clear()
    assert key.key_Open(b'', 0, text.append, name='empty.bikey') == 14
    assert text == ['\nempty.bikey DeKey:no internal name\n']


def test_messages_go_to_stderr_without_callback(capsys):
    key = DeKey()
    assert key.key_Open(b'', name='e') == 14
    captured = capsys.readouterr()
    assert captured.out == ''
    assert captured.err == '\ne DeKey:no internal name\n'
    # informational text is dropped without a callback
    assert key.key_Open(make_bikey()) == 0
    assert capsys.readouterr() == ('', '')


def test_error_strings_and_exit_message():
    key = DeKey()
    assert key.ErrorString(0) == 'No Error(s)'
    assert key.ErrorString(3) == 'invalid/faulty file'
    assert key.ErrorString(8) == 'the dll recieved an unknown exception trap'
    assert key.ErrorString(12) == 'premature EOF'
    assert key.ErrorString(13) == 'filesize is not a known length'
    assert key.ErrorString(14) == 'no internal name'
    assert key.ErrorString(15) == 'obsolete keytype'
    assert key.ErrorString(16) == 'bad rsa header'
    assert key.ErrorString(17) == 'dll Unknown Error'
    assert key.ErrorString(-5) == 'dll Unknown Error'
    seen = []
    key._callback = seen.append
    for silent in (0, -1, 11, 100, 250):
        assert key.ExitMessage('f', silent) == silent
    assert seen == []
    assert key.ExitMessage('f.bikey', 16) == 16
    assert seen == ['\nf.bikey DeKey:bad rsa header\n']


def test_open_path_and_close(tmp_path):
    path = tmp_path / 'k.bikey'
    path.write_bytes(make_bikey('disk'))
    key = DeKey()
    assert key.key_Open(path) == 0
    assert key.key_GetName() == 'disk'
    key.Close()
    assert key.key_GetName() is None and key.key_GetRSA() is None
    assert key.key_GetType() == KeyType.UNKNOWN
    with pytest.raises(ValueError):
        key.key_GetModulus()


# ---------------------------------------------------------------------------
# real files
# ---------------------------------------------------------------------------

def real(pattern, limit=6):
    return sorted(glob.glob(os.path.join(STEAM, pattern)))[:limit]


BIKEYS = real(r'Arma 2\Keys\*.bikey') + real(r'Arma 3\Keys\*.bikey') + real(r'DayZ\Keys\*.bikey')
BISIGNS = (real(r'Arma 2\AddOns\*.bisign', 4) + real(r'Arma 3\Addons\*.bisign', 4)
           + real(r'DayZ\Addons\*.bisign', 4))


@pytest.mark.parametrize('path', BIKEYS or [None])
def test_real_bikey(path):
    if path is None:
        pytest.skip('no game keys installed')
    key, code, text = opened(path)
    assert code == 0
    assert key.key_GetType() == KeyType.PUBLIC
    assert key.key_GetName() and text.endswith('Type is: Public bikey\n')
    assert key.key_GetBitLength() == 1024 and key.key_GetExponent() == 65537
    assert key.key_GetModulus() % 2 == 1
    assert key.key_GetModulus().bit_length() == 1024
    with open(path, 'rb') as fh:
        assert key.key_MakePublicKeyFile() == fh.read()


@pytest.mark.parametrize('path', BISIGNS or [None])
def test_real_bisign(path):
    if path is None:
        pytest.skip('no game signatures installed')
    key, code, _ = opened(path)
    assert code == 0
    assert key.key_GetType() == KeyType.BISIGN2
    assert key.key_GetSignatureVersion() in (2, 3)
    sigs = key.key_GetSignatures()
    assert [len(s) for s in sigs] == [128, 128, 128]
    # real signatures open to PKCS#1 padded SHA-1 digests under their own key
    hashes = key.key_GetSignatureHashes()
    assert all(h is not None and len(h) == 20 for h in hashes)
    # the file name is <pbo>.<key name>.bisign
    assert os.path.basename(path).lower().endswith('.%s.bisign' % key.key_GetName().lower())


def test_real_bisign_matches_its_bikey():
    pairs = [(r'Arma 2\AddOns\a10.pbo.bi.bisign', r'Arma 2\Keys\bi.bikey'),
             (r'Arma 3\Addons\a3.pbo.a3.bisign', r'Arma 3\Keys\a3.bikey')]
    done = 0
    for sign, bikey in pairs:
        sign, bikey = os.path.join(STEAM, sign), os.path.join(STEAM, bikey)
        if not (os.path.isfile(sign) and os.path.isfile(bikey)):
            continue
        a, code_a, _ = opened(sign)
        b, code_b, _ = opened(bikey)
        assert code_a == code_b == 0
        assert a.key_Matches(b)
        assert a.key_GetName() == b.key_GetName()
        done += 1
    if not done:
        pytest.skip('no game installs')


