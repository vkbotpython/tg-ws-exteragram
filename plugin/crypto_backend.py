"""AES backend selection for the proxy core.

On Android the preferred CTR implementation is Java JCE (fast, hardware
accelerated on most devices).  If JCE cannot be initialised the core falls back
to `cryptography` or the vendored pure-Python AES automatically.
"""
from __future__ import annotations

import logging

from wsproxy import _aes

log = logging.getLogger('tg-ws-bridge.crypto')


def _to_bytes(value) -> bytes:
    if isinstance(value, (bytes, bytearray, memoryview)):
        return bytes(value)
    return bytes(part & 0xff for part in value)


class _JavaCtrStream:
    __slots__ = ('_cipher', '_counter', '_tail')

    def __init__(self, cipher, iv):
        self._cipher = cipher
        self._counter = int.from_bytes(iv, 'big')
        self._tail = b''

    def update(self, data: bytes) -> bytes:
        if not data:
            return b''
        missing = max(0, len(data) - len(self._tail))
        blocks = (missing + 15) // 16
        keystream = self._tail
        if blocks:
            mask = (1 << 128) - 1
            counters = b''.join(((self._counter + i) & mask).to_bytes(16, 'big')
                                for i in range(blocks))
            keystream += _to_bytes(self._cipher.doFinal(bytearray(counters)))
            self._counter = (self._counter + blocks) & mask
        self._tail = keystream[len(data):]
        return (int.from_bytes(data, 'big') ^
                int.from_bytes(keystream[:len(data)], 'big')).to_bytes(len(data), 'big')


def install_java_backend() -> bool:
    """Register javax.crypto as the AES-CTR provider. Returns True on success."""
    try:
        from javax.crypto import Cipher as JCipher  # type: ignore
        from javax.crypto.spec import SecretKeySpec  # type: ignore
    except Exception as exc:
        log.debug('Java JCE unavailable (%r); using fallback backend', exc)
        return False

    def factory(key: bytes, iv: bytes):
        # Some JCE providers buffer partial CTR blocks. Encrypt whole counters
        # in Java and keep the unused bytes so each update is length-preserving.
        cipher = JCipher.getInstance('AES/ECB/NoPadding')
        key_spec = SecretKeySpec(bytearray(key), 'AES')
        cipher.init(JCipher.ENCRYPT_MODE, key_spec)
        return _JavaCtrStream(cipher, iv)

    try:
        # Fail fast if JCE is present but refuses the transform.
        probe = factory(b'\x00' * 16, b'\x00' * 16)
        first_block = probe.update(b'\x00' * 3) + probe.update(b'\x00' * 13)
        if first_block.hex() != '66e94bd4ef8a2c3b884cfa59ca342b2e':
            raise ValueError('AES-CTR self-test failed')
    except Exception as exc:
        log.warning('Java JCE AES/CTR probe failed (%r); using fallback', exc)
        return False

    _aes.register_java_backend(factory)
    log.info('AES backend: Java JCE (AES-CTR)')
    return True


def backend_name() -> str:
    return _aes.active_backend()


def force(name: str) -> None:
    _aes.set_backend(name)
