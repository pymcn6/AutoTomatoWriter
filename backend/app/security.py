from __future__ import annotations

import hashlib
import os
import secrets
import threading
import time
from collections import defaultdict, deque
from pathlib import Path

from argon2 import PasswordHasher
from argon2.exceptions import InvalidHashError, VerificationError, VerifyMismatchError
from cryptography.fernet import Fernet, InvalidToken


_hasher = PasswordHasher(time_cost=2, memory_cost=65536, parallelism=2, hash_len=32, salt_len=16)


def hash_access_code(code: str) -> str:
    return _hasher.hash(code)


def verify_access_code(encoded: str, code: str) -> bool:
    try:
        return _hasher.verify(encoded, code)
    except (VerifyMismatchError, VerificationError, InvalidHashError):
        return False


def needs_rehash(encoded: str) -> bool:
    try:
        return _hasher.check_needs_rehash(encoded)
    except (InvalidHashError, ValueError):
        return False


def sha256_hex(value: str) -> str:
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


def new_session_token() -> str:
    return secrets.token_urlsafe(32)


def new_access_code() -> str:
    # 16 URL-safe characters are easy to copy from the first-run log.
    return secrets.token_urlsafe(12)


def new_api_token() -> tuple[str, str, str]:
    raw = "atw_" + secrets.token_urlsafe(32)
    return raw, raw[:12], sha256_hex(raw)


class SecretBox:
    """Encrypts site credentials and model keys at rest with a local Fernet key."""

    def __init__(self, key_path: Path) -> None:
        self.key_path = key_path
        self._lock = threading.Lock()
        self._fernet = Fernet(self._load_or_create_key())

    def _load_or_create_key(self) -> bytes:
        with self._lock:
            if self.key_path.exists():
                key = self.key_path.read_bytes().strip()
            else:
                key = Fernet.generate_key()
                self.key_path.parent.mkdir(parents=True, exist_ok=True)
                flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL
                if hasattr(os, "O_BINARY"):
                    flags |= os.O_BINARY
                fd = os.open(self.key_path, flags, 0o600)
                try:
                    os.write(fd, key)
                finally:
                    os.close(fd)
                try:
                    os.chmod(self.key_path, 0o600)
                except OSError:
                    pass
        try:
            Fernet(key)
        except (ValueError, TypeError) as exc:
            raise RuntimeError("主密钥文件损坏，无法加密站点凭据。") from exc
        return key

    def encrypt(self, plaintext: str | None) -> str | None:
        if plaintext is None or plaintext == "":
            return None
        return self._fernet.encrypt(plaintext.encode("utf-8")).decode("ascii")

    def decrypt(self, token: str | None) -> str | None:
        if not token:
            return None
        try:
            return self._fernet.decrypt(token.encode("ascii")).decode("utf-8")
        except (InvalidToken, ValueError, TypeError) as exc:
            raise RuntimeError("无法解密已保存的凭据，主密钥可能已更换。") from exc


class LoginThrottle:
    """A small in-process limiter for a single-administrator deployment."""

    def __init__(self, max_failures: int = 5, window_seconds: int = 300, lock_seconds: int = 60) -> None:
        self.max_failures = max_failures
        self.window_seconds = window_seconds
        self.lock_seconds = lock_seconds
        self._failures: dict[str, deque[float]] = defaultdict(deque)
        self._locked_until: dict[str, float] = {}
        self._lock = threading.Lock()

    def retry_after(self, key: str) -> int:
        now = time.monotonic()
        with self._lock:
            until = self._locked_until.get(key)
            if until is None:
                return 0
            if until <= now:
                self._locked_until.pop(key, None)
                return 0
            return max(1, int(until - now + 0.999))

    def record_failure(self, key: str) -> None:
        now = time.monotonic()
        with self._lock:
            queue = self._failures[key]
            while queue and now - queue[0] > self.window_seconds:
                queue.popleft()
            queue.append(now)
            if len(queue) >= self.max_failures:
                self._locked_until[key] = now + self.lock_seconds
                queue.clear()

    def reset(self, key: str) -> None:
        with self._lock:
            self._failures.pop(key, None)
            self._locked_until.pop(key, None)

