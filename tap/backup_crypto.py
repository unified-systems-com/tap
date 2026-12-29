"""Archive encryption for the full backup (`specs/spec-tap-backup.md` § Archive Encryption).

An encrypted archive is the plain ``.tar.zst`` stream sealed under a key derived from the operator's
passphrase (owner ruling Q414a):

- **Key**: PBKDF2-HMAC-SHA-512, 600,000 iterations, a random 16-byte salt per archive, a 32-byte key.
- **Cipher**: AES-256-GCM in the STREAM construction (Hoang, Reyhanitabar, Rogaway and Vizár, *Online
  Authenticated-Encryption and its Nonce-Reuse Misuse-Resistance*, CRYPTO 2015). The plaintext is cut
  into 1 MiB chunks; chunk *i* is sealed under the nonce ``prefix(7) || i(4, big-endian) || last(1)``,
  with the whole header as associated data. So a changed header, a reordered, dropped or altered chunk,
  a stream cut short, or bytes after the last chunk each fail authentication.

The file is ``MAGIC``, a 4-byte big-endian header length, the header (canonical JSON naming every
parameter), then the chunks, each its ciphertext followed by its 16-byte tag. A reader takes the
iteration count and salt from the header, and accepts only the algorithms and chunk size this version
writes, so a header cannot make it allocate an arbitrary chunk before anything is authenticated.

The passphrase is never stored, printed, logged, or taken from argv or the environment: it comes from
a terminal prompt or the first line of standard input (:func:`read_passphrase`), and must be at least
16 characters (owner ruling Q414b). It is normalized to Unicode NFC before it is encoded as UTF-8, so
the same passphrase typed on another system derives the same key.

Settings-free, like ``tap.backup``: it imports ``cryptography``, which the image builds against the
system OpenSSL and its FIPS provider; PBKDF2 and AES-GCM are both approved there.
"""

from __future__ import annotations

import base64
import getpass
import json
import os
import struct
import sys
import unicodedata
from collections.abc import Callable
from typing import IO, Any, Final

MAGIC: Final = b"TAP-BACKUP-ENC\n"
SCHEMA: Final = "tap.backup-encryption/1"
KDF: Final = "pbkdf2-hmac-sha512"
ITERATIONS: Final = 600_000
SALT_BYTES: Final = 16
KEY_BYTES: Final = 32
CIPHER: Final = "aes-256-gcm-stream"
#: The plaintext per chunk. A format parameter, recorded in the header, not a limit on what is sealed.
CHUNK: Final = 1 << 20
TAG: Final = 16
PREFIX_BYTES: Final = 7
#: The 4-byte counter numbers at most 2**32 chunks (4 PiB at 1 MiB a chunk): the format's own bound.
MAX_CHUNKS: Final = 1 << 32
#: The shortest passphrase accepted (owner ruling Q414b).
MIN_PASSPHRASE: Final = 16
_HEADER_MAX: Final = 4096


class EncryptionError(RuntimeError):
    """The archive cannot be sealed or opened. The message never holds the passphrase or the key."""


class PassphraseRefused(EncryptionError):
    """The passphrase was refused before anything was touched."""


def check_passphrase(passphrase: str) -> bytes:
    """The passphrase as the key derivation reads it, or a refusal naming its length, never its text."""
    normalized = unicodedata.normalize("NFC", passphrase)
    if len(normalized) < MIN_PASSPHRASE:
        raise PassphraseRefused(
            f"the passphrase is {len(normalized)} characters; an archive passphrase must be at least "
            f"{MIN_PASSPHRASE} (owner ruling Q414b)"
        )
    return normalized.encode("utf-8")


def read_passphrase(*, from_stdin: bool, confirm: bool, stdin: IO[str] | None = None) -> bytes:
    """Read the passphrase: the first line of standard input, or a terminal prompt (twice with ``confirm``).

    Never argv and never the environment, so it cannot reach ``ps``, a shell history or a process's
    environment block.
    """
    stream = stdin if stdin is not None else sys.stdin
    if from_stdin:
        line = stream.readline()
        if not line:
            raise PassphraseRefused("--passphrase-stdin: standard input is empty; nothing was touched")
        return check_passphrase(line.removesuffix("\n").removesuffix("\r"))
    if not stream.isatty():
        raise PassphraseRefused(
            "the passphrase is read from a terminal, and standard input is not one: pipe it in with --passphrase-stdin"
        )
    first = getpass.getpass("archive passphrase: ")
    key = check_passphrase(first)
    if confirm and getpass.getpass("archive passphrase, again: ") != first:
        raise PassphraseRefused("the two passphrases differ; nothing was touched")
    return key


def derive_key(passphrase: bytes, salt: bytes, iterations: int) -> bytes:
    from cryptography.hazmat.primitives import hashes
    from cryptography.hazmat.primitives.kdf.pbkdf2 import PBKDF2HMAC

    kdf = PBKDF2HMAC(algorithm=hashes.SHA512(), length=KEY_BYTES, salt=salt, iterations=iterations)
    return kdf.derive(passphrase)


def _nonce(prefix: bytes, counter: int, last: bool) -> bytes:
    if counter >= MAX_CHUNKS:
        raise EncryptionError("the archive exceeds the format's 2**32 chunks")
    return prefix + struct.pack(">I", counter) + (b"\x01" if last else b"\x00")


def _b64(data: bytes) -> str:
    return base64.b64encode(data).decode("ascii")


class SealingWriter:
    """A write-only stream that seals what it is given into ``raw``. :meth:`close` writes the last chunk.

    Nothing is written before the header; a writer that is never closed leaves a stream no reader
    accepts, because its last chunk is missing.
    """

    def __init__(self, raw: IO[bytes], passphrase: bytes, *, iterations: int = ITERATIONS) -> None:
        from cryptography.hazmat.primitives.ciphers.aead import AESGCM

        salt = os.urandom(SALT_BYTES)
        self._prefix = os.urandom(PREFIX_BYTES)
        header = {
            "schema": SCHEMA,
            "kdf": {"name": KDF, "iterations": iterations, "salt": _b64(salt)},
            "cipher": {"name": CIPHER, "chunk": CHUNK, "nonce_prefix": _b64(self._prefix)},
        }
        body = json.dumps(header, sort_keys=True, separators=(",", ":")).encode("ascii")
        self._aad = MAGIC + struct.pack(">I", len(body)) + body
        self._aead = AESGCM(derive_key(passphrase, salt, iterations))
        self._raw = raw
        self._raw.write(self._aad)
        self._buffer = bytearray()
        self._counter = 0
        self.closed = False

    def writable(self) -> bool:
        return True

    def write(self, data: bytes | bytearray | memoryview) -> int:
        if self.closed:
            raise ValueError("write to a closed SealingWriter")
        self._buffer += data
        # A full chunk is sealed only once more data follows it: the last chunk, full or not, is the
        # one close() seals with the last flag.
        while len(self._buffer) > CHUNK:
            self._seal(bytes(self._buffer[:CHUNK]), last=False)
            del self._buffer[:CHUNK]
        return len(data)

    def flush(self) -> None:
        self._raw.flush()

    def close(self) -> None:
        if self.closed:
            return
        self._seal(bytes(self._buffer), last=True)
        self._buffer.clear()
        self.closed = True
        self._raw.flush()

    def _seal(self, chunk: bytes, *, last: bool) -> None:
        self._raw.write(self._aead.encrypt(_nonce(self._prefix, self._counter, last), chunk, self._aad))
        self._counter += 1


def is_sealed(path: os.PathLike[str] | str) -> bool:
    with open(path, "rb") as handle:  # NOSONAR (S8707) — the archive the operator names; only its magic bytes are read
        return handle.read(len(MAGIC)) == MAGIC


def _header(raw: IO[bytes], where: str) -> tuple[bytes, dict[str, Any]]:
    magic = raw.read(len(MAGIC))
    if magic != MAGIC:
        raise EncryptionError(f"{where} is not an encrypted TAP archive")
    size_bytes = raw.read(4)
    if len(size_bytes) != 4:
        raise EncryptionError(f"{where}: the encryption header is cut short")
    (size,) = struct.unpack(">I", size_bytes)
    if size > _HEADER_MAX:
        raise EncryptionError(f"{where}: the encryption header claims {size} bytes; this version writes far fewer")
    body = raw.read(size)
    if len(body) != size:
        raise EncryptionError(f"{where}: the encryption header is cut short")
    try:
        header = json.loads(body)
        kdf, cipher = header["kdf"], header["cipher"]
        salt = base64.b64decode(kdf["salt"], validate=True)
        prefix = base64.b64decode(cipher["nonce_prefix"], validate=True)
        iterations = kdf["iterations"]
    except (ValueError, KeyError, TypeError) as exc:
        raise EncryptionError(f"{where}: the encryption header cannot be read ({type(exc).__name__})") from None
    known = (
        header.get("schema") == SCHEMA
        and kdf.get("name") == KDF
        and cipher.get("name") == CIPHER
        and cipher.get("chunk") == CHUNK
        and len(salt) == SALT_BYTES
        and len(prefix) == PREFIX_BYTES
        # Exactly the count this version writes (owner ruling Q432a): the header is not authenticated
        # until a key is derived, so a count read from it is never trusted to set the work.
        and type(iterations) is int
        and iterations == ITERATIONS
    )
    if not known:
        raise EncryptionError(
            f"{where}: the encryption header names parameters this version does not read "
            f"(it reads {SCHEMA}: {KDF} at {ITERATIONS} iterations, {CIPHER}, {CHUNK}-byte chunks)"
        )
    return magic + size_bytes + body, {"salt": salt, "prefix": prefix, "iterations": iterations}


class OpeningReader:
    """A read-only stream of the plaintext. Every chunk is authenticated before a byte of it is returned;
    a stream cut short, or with anything after its last chunk, raises when the reader reaches it."""

    def __init__(self, raw: IO[bytes], key_for: Callable[[bytes, int], bytes], where: str) -> None:
        from cryptography.hazmat.primitives.ciphers.aead import AESGCM

        self._aad, params = _header(raw, where)
        self._aead = AESGCM(key_for(params["salt"], params["iterations"]))
        self._prefix = params["prefix"]
        self._raw = raw
        self._where = where
        self._counter = 0
        self._ahead = raw.read(CHUNK + TAG)
        self._plain = b""
        self._done = False

    def readable(self) -> bool:
        return True

    def _next(self) -> None:
        from cryptography.exceptions import InvalidTag

        sealed = self._ahead
        if not sealed and self._counter > 0:
            raise EncryptionError(f"{self._where} is cut short: its last chunk is missing")
        self._ahead = self._raw.read(CHUNK + TAG) if len(sealed) == CHUNK + TAG else b""
        last = not self._ahead
        try:
            self._plain = self._aead.decrypt(_nonce(self._prefix, self._counter, last), sealed, self._aad)
        except InvalidTag:
            raise EncryptionError(
                f"{self._where} does not open: the passphrase is wrong, or the archive was changed, "
                "reordered or cut short"
            ) from None
        self._counter += 1
        self._done = last

    def read(self, size: int = -1) -> bytes:
        out = bytearray()
        while size < 0 or len(out) < size:
            if not self._plain:
                if self._done:
                    break
                self._next()
                continue
            take = len(self._plain) if size < 0 else min(size - len(out), len(self._plain))
            out += self._plain[:take]
            self._plain = self._plain[take:]
        return bytes(out)

    def readinto(self, buffer: Any) -> int:
        data = self.read(len(buffer))
        buffer[: len(data)] = data
        return len(data)

    def close(self) -> None:
        self._raw.close()


class KeyCache:
    """One passphrase, its key derived once per salt: a reader that opens an archive twice pays once."""

    def __init__(self, passphrase: bytes) -> None:
        self._passphrase = passphrase
        self._keys: dict[tuple[bytes, int], bytes] = {}

    def __call__(self, salt: bytes, iterations: int) -> bytes:
        if (salt, iterations) not in self._keys:
            self._keys[(salt, iterations)] = derive_key(self._passphrase, salt, iterations)
        return self._keys[(salt, iterations)]
