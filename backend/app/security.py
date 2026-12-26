from __future__ import annotations

import hashlib
import os
import secrets
import threading
import time
from collections import defaultdict, deque
from dataclasses import dataclass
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


@dataclass(frozen=True)
class LoginAttempt:
    """一次已经原子预留验证名额的登录尝试（用于结算失败/成功/异常释放）。"""

    key: str
    token: int
    started_at: float


@dataclass
class _AttemptEntry:
    token: int
    state: str  # "pending"（验证中/预留名额）或 "failed"（已确认失败）
    reserved_at: float
    failed_at: float | None = None


class LoginThrottle:
    """单管理员部署的进程内登录限流器（线程安全，适配同步端点的线程池并发）。

    并发控制模型：

    - ``reserve(key)`` 在昂贵 Argon2 验证之前原子地占用一个“失败名额”（pending）。
      同一键的 pending + 已失败记录总数达到 ``max_failures`` 时不再放行；因此 10 个
      并发错码最多只有 5 个真正进入密码校验，其余直接 429（验证进行中或已锁定）。
    - 验证失败调用 ``record_failure(ticket)``：pending 转为失败记录；失败达到阈值即
      进入锁定并清空计数，锁定期内连正确授权码也返回 429。
    - 验证成功调用 ``record_success(ticket)``：只清掉“本次尝试开始之前已经记录”的
      失败（以及自己的 pending 名额）。与本尝试并发、稍后才完成的失败不会被清掉，
      防止成功登录的 reset 抹掉并发攻击者的失败计数。
    - 意外异常调用 ``release(ticket)`` 释放 pending 名额，不改变失败计数。
    - 每张票据带唯一 token 与时间戳；pending 超过 ``pending_ttl_seconds`` 会被清理，
      过期票据的迟到结算不会改动任何状态（不会误清后来的失败计数）。
    """

    def __init__(
        self,
        max_failures: int = 5,
        window_seconds: int = 300,
        lock_seconds: int = 60,
        pending_ttl_seconds: float = 30.0,
    ) -> None:
        if max_failures < 1:
            raise ValueError("max_failures 必须为正整数")
        self.max_failures = int(max_failures)
        self.window_seconds = float(window_seconds)
        self.lock_seconds = float(lock_seconds)
        self.pending_ttl_seconds = float(pending_ttl_seconds)
        self._entries: dict[str, deque[_AttemptEntry]] = defaultdict(deque)
        self._locked_until: dict[str, float] = {}
        self._next_token = 0
        self._lock = threading.Lock()

    # ------------------------------------------------------------------ 内部工具（调用方必须持锁）
    def _expire_lock(self, key: str, now: float) -> None:
        until = self._locked_until.get(key)
        if until is not None and until <= now:
            self._locked_until.pop(key, None)

    def _prune(self, key: str, now: float) -> None:
        entries = self._entries.get(key)
        if not entries:
            self._entries.pop(key, None)
            return
        while entries:
            entry = entries[0]
            ttl = (
                min(self.pending_ttl_seconds, self.window_seconds)
                if entry.state == "pending"
                else self.window_seconds
            )
            if now - entry.reserved_at <= ttl:
                break
            entries.popleft()
        if not entries:
            self._entries.pop(key, None)

    def _find(self, key: str, token: int) -> tuple[deque[_AttemptEntry], _AttemptEntry] | None:
        entries = self._entries.get(key)
        if not entries:
            return None
        for entry in entries:
            if entry.token == token:
                return entries, entry
        return None

    # ------------------------------------------------------------------ 公共接口
    def retry_after(self, key: str) -> int:
        """处于锁定期时返回建议等待秒数（>=1），否则返回 0。"""
        now = time.monotonic()
        with self._lock:
            self._expire_lock(key, now)
            self._prune(key, now)
            until = self._locked_until.get(key)
            if until is None or until <= now:
                return 0
            return max(1, int(until - now + 0.999))

    def reserve(self, key: str) -> LoginAttempt | None:
        """验证前原子预留名额；已锁定或并发名额已满时返回 None（应立即 429）。"""
        now = time.monotonic()
        with self._lock:
            self._expire_lock(key, now)
            self._prune(key, now)
            if key in self._locked_until:
                return None
            entries = self._entries.get(key)
            if entries is None:
                entries = deque()
                self._entries[key] = entries
            if len(entries) >= self.max_failures:
                return None
            self._next_token += 1
            entries.append(_AttemptEntry(token=self._next_token, state="pending", reserved_at=now))
            return LoginAttempt(key=key, token=self._next_token, started_at=now)

    def record_failure(self, attempt: LoginAttempt) -> bool:
        """把预留的验证名额结算为一次失败；达阈值时锁定。过期/已结算票据返回 False。"""
        now = time.monotonic()
        with self._lock:
            self._prune(attempt.key, now)
            found = self._find(attempt.key, attempt.token)
            if found is None:
                return False
            entries, entry = found
            if entry.state != "pending":
                return False
            entry.state = "failed"
            entry.failed_at = now
            failed = sum(1 for item in entries if item.state == "failed")
            if failed >= self.max_failures:
                self._locked_until[attempt.key] = now + self.lock_seconds
                entries.clear()
                self._entries.pop(attempt.key, None)
            return True

    def record_success(self, attempt: LoginAttempt) -> bool:
        """把预留名额结算为成功：只清理本尝试开始前已记录的失败，保留并发失败计数。"""
        now = time.monotonic()
        with self._lock:
            self._prune(attempt.key, now)
            found = self._find(attempt.key, attempt.token)
            if found is None:
                return False
            entries, entry = found
            if entry.state != "pending":
                return False
            entries.remove(entry)
            remaining = deque(
                item
                for item in entries
                if not (
                    item.state == "failed"
                    and item.failed_at is not None
                    and item.failed_at < attempt.started_at
                )
            )
            if remaining:
                self._entries[attempt.key] = remaining
            else:
                self._entries.pop(attempt.key, None)
            return True

    def release(self, attempt: LoginAttempt) -> bool:
        """释放预留名额但不记失败（验证前发生意外异常时使用）。"""
        now = time.monotonic()
        with self._lock:
            self._prune(attempt.key, now)
            found = self._find(attempt.key, attempt.token)
            if found is None:
                return False
            entries, entry = found
            if entry.state != "pending":
                return False
            entries.remove(entry)
            if not entries:
                self._entries.pop(attempt.key, None)
            return True
