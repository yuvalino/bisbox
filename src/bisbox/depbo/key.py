"""DeKey: bikey/biprivatekey/bisign files.

All three file kinds start the same way: the key's *internal name* as a
zero-terminated string, a 32-bit length and a Microsoft CryptoAPI RSA blob.

=================  ===================================================  =====
file               what follows the name                                bytes
=================  ===================================================  =====
``.bikey``         ``len`` + PUBLICKEYBLOB (``06 02 00 00 00 24 00 00``   152
                   ``RSA1`` bits exponent modulus)
``.bisign`` v1     public key as above, ``len`` + one signature           284
``.bisign`` v2+    public key, ``len`` + signature 1, version,            552
                   ``len`` + signature 2, ``len`` + signature 3
``.biprivatekey``  ``len`` + PRIVATEKEYBLOB (``07 02 00 00 00 24 00 00``  600
                   ``RSA2`` bits exponent modulus p q dp dq iq d)
=================  ===================================================  =====

The engine only knows 1024 bit keys: it tells the kinds apart purely by the
number of bytes behind the name and then insists on the fixed 24 byte start of
the blob.  All numbers are little endian.

The first group of methods reads a file and answers its name, type and raw
blob; signatures, key matching and the like live in the extra methods below
them.
"""

from __future__ import annotations

import enum
import os
import struct
import sys
from typing import Callable, Optional, Union

__all__ = ['DeKey', 'KeyType', 'DeKeyErrors', 'WARN_OBSOLETE_KEY']

PrintCallback = Callable[[str], bool]


class KeyType(enum.IntEnum):
    """The kind of file, as returned by :meth:`DeKey.key_GetType`."""
    UNKNOWN = -1
    PUBLIC = 0       # .bikey
    BISIGN2 = 1      # .bisign with three signatures and a version
    BISIGN1 = 2      # obsolete .bisign with one signature
    PRIVATE = 3      # .biprivatekey


class DeKeyErrors(enum.IntEnum):
    """Return codes of :meth:`DeKey.key_Open` (0..12 are shared by all engines)."""
    NO_ERROR = 0
    GENERIC = 1
    OUT_OF_MEMORY = 2
    BAD_FILE = 3
    DEBUG_TRAP = 4
    THROWN = 5
    CANNOT_WRITE = 6
    RESIDUAL_BYTES = 7
    UNKNOWN_EXCEPTION = 8
    USER_CANCELLED = 9
    WARNINGS_ARE_ERRORS = 10
    ERRORS_DETECTED = 11
    PREMATURE_EOF = 12
    BAD_FILESIZE = 13
    NO_NAME = 14
    OBSOLETE_KEYTYPE = 15
    BAD_RSA_HEADER = 16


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

_KEY_ERRORS = {
    13: 'filesize is not a known length',
    14: 'no internal name',
    15: 'obsolete keytype',
    16: 'bad rsa header',
}

_KEY_BITS = 1024
_KEY_BYTES = _KEY_BITS // 8
_PUBLIC_BLOB = 20 + _KEY_BYTES                                # 148
_PRIVATE_BLOB = 20 + _KEY_BYTES * 2 + (_KEY_BYTES // 2) * 5   # 596

# the 24 bytes every file must show right behind the name
_PUBLIC_START = struct.pack('<I', _PUBLIC_BLOB) + bytes.fromhex('0602000000240000') \
    + b'RSA1' + struct.pack('<II', _KEY_BITS, 0x10001)
_PRIVATE_START = struct.pack('<I', _PRIVATE_BLOB) + bytes.fromhex('0702000000240000') \
    + b'RSA2' + struct.pack('<II', _KEY_BITS, 0x10001)

# bytes behind the name -> type
_SIZES = {
    4 + _PUBLIC_BLOB: KeyType.PUBLIC,                              # 152
    4 + _PUBLIC_BLOB + 4 + _KEY_BYTES: KeyType.BISIGN1,            # 284
    4 + _PUBLIC_BLOB + 3 * (4 + _KEY_BYTES) + 4: KeyType.BISIGN2,  # 552
    4 + _PRIVATE_BLOB: KeyType.PRIVATE,                            # 600
}

_TYPE_NAMES = {
    KeyType.PUBLIC: 'Public bikey',
    KeyType.BISIGN2: 'bisign2',
    KeyType.BISIGN1: 'bisign1',
    KeyType.PRIVATE: 'Private bikey',
}

#: warning class of "type is obsolete" (a bit of ``warn_and_error_class``)
WARN_OBSOLETE_KEY = 0x200


class _Thrown(Exception):
    """An internal error carrying a code and, optionally, a message."""

    def __init__(self, code: int, text: str = ''):
        super().__init__(text)
        self.code = code
        self.text = text


class DeKey:
    """Reader for ``.bikey``, ``.biprivatekey`` and ``.bisign`` files.

    ``DeKey(dll=None)``: ``dll`` is the owning ``BisDLL`` (optional).
    """

    def __init__(self, dll=None):
        self._dll = dll
        self._callback: Optional[PrintCallback] = None
        self._options = 0
        self._reset()

    def _reset(self) -> None:
        self._filename = ''
        self._name: Optional[str] = None
        self._rsa: Optional[bytes] = None     # everything behind the name
        self._type = KeyType.UNKNOWN

    # ------------------------------------------------------------------ io

    def _out(self, text: str) -> None:
        """Informational output: only shown when a callback was supplied."""
        if self._callback is not None:
            self._callback(text)

    def _err(self, text: str) -> None:
        """Error output: the callback if there is one, else stderr."""
        if self._callback is not None:
            self._callback(text)
        else:
            sys.stderr.write(text)

    def _warning_masks(self) -> tuple:
        """(classes shown as warnings, classes promoted to errors)."""
        getter = getattr(self._dll, 'dll_get_warnings_and_errors', None)
        if getter is not None:
            try:
                wae = getter()
                return (int(wae.get_warnings_errors_or_both(3)),
                        int(wae.get_warnings_errors_or_both(2)))
            except Exception:
                pass
        return (0xFFFFFFFFFFFFFFFF, 0)

    def _warn(self, klass: int, text: str) -> None:
        shown, fatal = self._warning_masks()
        if shown & klass:
            self._err('\n***warning***%s:%s\n' % (self._filename, text))
            if fatal & klass:
                raise _Thrown(11, 'this warning is set as an error\n')

    # ------------------------------------------------------------- reading

    def Close(self) -> None:
        """Forget the loaded file."""
        self._reset()

    def ErrorString(self, code: int) -> str:
        """The message for an error code."""
        text = _KEY_ERRORS.get(code)
        if text is None:
            text = _GENERIC_ERRORS.get(code, 'dll Unknown Error')
        return text

    def ExitMessage(self, name: str, code: int) -> int:
        """Report ``code`` for file ``name`` (silent for 0, -1, 11 and >= 100)
        and hand it back.
        """
        if code < 100 and code not in (0, -1, 11):
            self._err('\n%s DeKey:%s\n' % (name, self.ErrorString(code)))
        return code

    def GetIO(self):
        """The owning ``BisDLL``'s file IO object, or ``None``."""
        getter = getattr(self._dll, 'GetIO', None)
        return getter() if callable(getter) else None

    def key_GetName(self) -> Optional[str]:
        """The key's internal name (``None`` before a file was read).
        """
        return self._name

    def key_GetRSA(self) -> Optional[bytes]:
        """Everything behind the internal name: the 32-bit blob length, the RSA
        blob and, for a bisign, the signature blocks.
        """
        return self._rsa

    def key_GetType(self) -> KeyType:
        """The kind of file that was read (:class:`KeyType`)."""
        return self._type

    def key_Open(self, source: Union[str, os.PathLike, bytes, bytearray, memoryview],
                 options: int = 0,
                 callback: Optional[PrintCallback] = None,
                 *, name: Optional[str] = None) -> int:
        """Read a key or signature.  ``source`` is a path, or the file's content
        as ``bytes`` (``name`` then labels it in messages).  No option bits
        are defined.  Returns 0, or an error code (see
        :class:`DeKeyErrors`): 3 unreadable file, 13 unknown size, 14 no
        internal name, 16 unexpected RSA header.
        """
        self._callback = callback
        self._options = options
        self._reset()
        if isinstance(source, (bytes, bytearray, memoryview)):
            label = name or '<memory>'
        else:
            label = os.fspath(source)
        self._filename = label
        try:
            code = self._open(source)
        except _Thrown as exc:
            if exc.code == 11 and exc.text:
                self._err('\n%s: %s\n' % (label, exc.text))
                return 11
            code = exc.code
        except MemoryError:
            code = 2
        except Exception:
            code = 8
        return self.ExitMessage(label, code)

    # ------------------------------------------------------------ internals

    def _open(self, source) -> int:
        if isinstance(source, (bytes, bytearray, memoryview)):
            data = bytes(source)
        else:
            try:
                with open(source, 'rb') as fh:
                    data = fh.read()
            except OSError:
                self._err("\ncannot open '%s'\n" % self._filename)
                return 3
        end = data.find(b'\0')
        if end < 0:
            if data:
                raise _Thrown(12)
            return 14
        if end == 0:
            return 14
        self._name = data[:end].decode('latin-1')
        self._out("Internal Name: '%s' " % self._name)
        self._rsa = data[end + 1:]
        self._type = _SIZES.get(len(self._rsa), KeyType.UNKNOWN)
        if self._type == KeyType.UNKNOWN:
            return 13
        self._out('Type is: %s\n' % _TYPE_NAMES[self._type])
        if self._type == KeyType.BISIGN1:
            self._warn(WARN_OBSOLETE_KEY, 'type is obsolete')
        start = _PRIVATE_START if self._type == KeyType.PRIVATE else _PUBLIC_START
        return 0 if self._rsa[:24] == start else 16

    # --------------------------------------------------------------- extras

    def _require(self) -> bytes:
        if self._rsa is None or self._type == KeyType.UNKNOWN:
            raise ValueError('no key loaded')
        return self._rsa

    def key_GetTypeStr(self) -> str:
        """Extra: the type the way the engine prints it ("Public bikey" ...)."""
        return _TYPE_NAMES.get(self._type, 'unknown')

    def key_IsPrivate(self) -> bool:
        """Extra: a ``.biprivatekey`` is loaded."""
        return self._type == KeyType.PRIVATE

    def key_IsSignature(self) -> bool:
        """Extra: a ``.bisign`` (either generation) is loaded."""
        return self._type in (KeyType.BISIGN1, KeyType.BISIGN2)

    def key_GetBitLength(self) -> int:
        """Extra: modulus size in bits (1024 for every file the engine accepts)."""
        return struct.unpack_from('<I', self._require(), 16)[0]

    def key_GetExponent(self) -> int:
        """Extra: the public exponent."""
        return struct.unpack_from('<I', self._require(), 20)[0]

    def key_GetModulusBytes(self) -> bytes:
        """Extra: the modulus as stored (little endian)."""
        rsa = self._require()
        return rsa[24:24 + self.key_GetBitLength() // 8]

    def key_GetModulus(self) -> int:
        """Extra: the modulus as an integer."""
        return int.from_bytes(self.key_GetModulusBytes(), 'little')

    def key_GetBlob(self) -> bytes:
        """Extra: the CryptoAPI blob of the loaded file without its length
        prefix (the public blob for bikeys and bisigns, the private blob for a
        biprivatekey)."""
        rsa = self._require()
        size = struct.unpack_from('<I', rsa, 0)[0]
        return rsa[4:4 + size]

    def key_GetPublicBlob(self) -> bytes:
        """Extra: a PUBLICKEYBLOB for the loaded key; for a private key it is
        derived, giving exactly what the matching ``.bikey`` holds."""
        rsa = self._require()
        if self._type != KeyType.PRIVATE:
            return rsa[4:4 + _PUBLIC_BLOB]
        return _PUBLIC_START[4:16] + rsa[16:24] + self.key_GetModulusBytes()

    def key_MakePublicKeyFile(self) -> bytes:
        """Extra: the content of the ``.bikey`` that belongs to the loaded key."""
        blob = self.key_GetPublicBlob()
        return (self._name or '').encode('latin-1') + b'\0' + struct.pack('<I', len(blob)) + blob

    def key_GetPrivateParts(self) -> dict:
        """Extra: the numbers of a ``.biprivatekey`` as integers:
        ``n e p q dp dq iq d``.  Raises ``ValueError`` for anything else."""
        rsa = self._require()
        if self._type != KeyType.PRIVATE:
            raise ValueError('not a private key')
        full = self.key_GetBitLength() // 8
        half = full // 2
        pos = 24
        parts = {'e': self.key_GetExponent()}
        for label, size in (('n', full), ('p', half), ('q', half), ('dp', half),
                            ('dq', half), ('iq', half), ('d', full)):
            parts[label] = int.from_bytes(rsa[pos:pos + size], 'little')
            pos += size
        return parts

    def key_Matches(self, other: 'DeKey') -> bool:
        """Extra: both objects hold the same key (the internal names are *not*
        compared): equal bit length, exponent and modulus.  Use it to check a
        ``.bikey`` against a ``.biprivatekey`` or a ``.bisign``."""
        return (self.key_GetBitLength() == other.key_GetBitLength()
                and self.key_GetExponent() == other.key_GetExponent()
                and self.key_GetModulusBytes() == other.key_GetModulusBytes())

    def key_GetSignatures(self) -> list:
        """Extra: the signature blocks of a ``.bisign`` (little endian, as
        stored): one for the obsolete kind, three otherwise.  An empty list
        for keys."""
        if not self.key_IsSignature():
            return []
        rsa = self._require()
        sigs = []

        def block(at: int) -> int:
            size = struct.unpack_from('<I', rsa, at)[0]
            sigs.append(rsa[at + 4:at + 4 + size])
            return at + 4 + size

        pos = block(4 + _PUBLIC_BLOB)
        if self._type == KeyType.BISIGN2:
            pos = block(pos + 4)           # the version sits in between
            block(pos)
        return sigs

    def key_GetSignatureVersion(self) -> int:
        """Extra: the version field of a ``.bisign`` (2 for Arma 2, 3 for
        Arma 3 / DayZ); 1 for the obsolete single-signature kind, 0 for keys."""
        if self._type == KeyType.BISIGN1:
            return 1
        if self._type != KeyType.BISIGN2:
            return 0
        rsa = self._require()
        pos = 4 + _PUBLIC_BLOB
        pos += 4 + struct.unpack_from('<I', rsa, pos)[0]
        return struct.unpack_from('<I', rsa, pos)[0]

    def key_GetSignatureHashes(self) -> list:
        """Extra: each signature of a ``.bisign`` opened with its own public
        key (``sig ** e mod n``) and stripped of the PKCS#1 v1.5 padding: the
        20-byte SHA-1 digests that were signed.  An entry is ``None`` when the
        padding is not what such a signature carries."""
        n = self.key_GetModulus()
        e = self.key_GetExponent()
        size = self.key_GetBitLength() // 8
        prefix = bytes.fromhex('3021300906052b0e03021a05000414')
        pad = b'\x00\x01' + b'\xff' * (size - 3 - len(prefix) - 20) + b'\x00' + prefix
        out = []
        for sig in self.key_GetSignatures():
            value = int.from_bytes(sig, 'little')
            plain = pow(value, e, n).to_bytes(size, 'big') if value < n else b''
            out.append(plain[-20:] if plain.startswith(pad) else None)
        return out
