from __future__ import annotations

import base64
import binascii
import ipaddress
import json
import logging
import os
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import urlsplit, urlunsplit

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.kdf.hkdf import HKDF
from sqlalchemy import select, update
from sqlalchemy.orm import Session

from ..config import Settings
from ..models import LLMModel
from ..security import SecretBox

logger = logging.getLogger("autotomato.model_security")

# M-04：模型 API Key 的绑定密文。前缀是公开的版本标识，不是秘密。
MODEL_KEY_TOKEN_PREFIX = "atw-mk1:"
_MODEL_KEY_NONCE_BYTES = 12
_MODEL_KEY_HKDF_SALT = b"AutoTomatoWriter/model-key/salt/v1"
_MODEL_KEY_HKDF_INFO = b"AutoTomatoWriter/model-key/aes-256-gcm/v1"
_MODEL_KEY_AAD_PREFIX = b"AutoTomatoWriter/model-key/aad/v1\0"

_ALLOWED_ASCII_HOST_CHARS = frozenset("abcdefghijklmnopqrstuvwxyz0123456789.-_")
_FORBIDDEN_HOST_CHARS = frozenset("%/\\?#@[]:")


class ModelURLPolicyError(ValueError):
    """模型 Base URL 不符合地址安全策略。"""


class ModelKeyError(RuntimeError):
    """模型 API Key 密文无法解密或上下文不匹配。"""


def _parse_ip(host: str) -> ipaddress.IPv4Address | ipaddress.IPv6Address | None:
    if not host or "%" in host:
        return None
    try:
        return ipaddress.ip_address(host)
    except ValueError:
        return None


def _ascii_hostname(host: str) -> str:
    """把非 IP 主机名规范为小写 ASCII；拒绝控制字符、分隔符和非法 IDNA。"""
    if not host or any(ord(ch) < 0x20 or ord(ch) == 0x7F or ch.isspace() for ch in host):
        raise ModelURLPolicyError("模型 Base URL 的主机名包含非法字符。")
    if host.isascii():
        ascii_host = host.lower()
    else:
        try:
            ascii_host = host.encode("idna").decode("ascii").lower()
        except (UnicodeError, ValueError) as exc:
            raise ModelURLPolicyError("模型 Base URL 的主机名格式无效。") from exc
    name = ascii_host[:-1] if ascii_host.endswith(".") else ascii_host
    if not name or any(ch not in _ALLOWED_ASCII_HOST_CHARS for ch in ascii_host):
        raise ModelURLPolicyError("模型 Base URL 的主机名格式无效。")
    if any(ch in _FORBIDDEN_HOST_CHARS for ch in ascii_host):
        raise ModelURLPolicyError("模型 Base URL 的主机名格式无效。")
    return ascii_host


@dataclass(frozen=True)
class _Endpoint:
    scheme: str
    host: str
    port: int | None
    path: str
    query: str
    fragment: str
    is_ipv6: bool
    is_loopback: bool

    @property
    def default_port(self) -> int:
        return 80 if self.scheme == "http" else 443


def _parse_model_url(base_url: str | None) -> _Endpoint:
    if not isinstance(base_url, str):
        raise ModelURLPolicyError("模型 Base URL 不能为空。")
    text = base_url.strip()
    if not text:
        raise ModelURLPolicyError("模型 Base URL 不能为空。")
    if len(text) > 500:
        raise ModelURLPolicyError("模型 Base URL 过长。")
    for ch in text:
        if ord(ch) < 0x20 or ord(ch) == 0x7F or ch.isspace() or ch == "\\":
            raise ModelURLPolicyError("模型 Base URL 包含非法字符（空白、控制字符或反斜杠）。")
    try:
        parts = urlsplit(text)
    except ValueError as exc:
        raise ModelURLPolicyError("模型 Base URL 格式无效。") from exc
    scheme = parts.scheme.lower()
    if scheme not in {"http", "https"}:
        raise ModelURLPolicyError(
            "模型 Base URL 只支持 http:// 或 https://；默认拒绝非 HTTPS 地址，"
            "本地 Ollama 可使用 http://localhost、http://127.0.0.1 或 http://[::1]。"
        )
    netloc = parts.netloc
    if not netloc:
        raise ModelURLPolicyError("模型 Base URL 缺少主机名。")
    if "@" in netloc:
        raise ModelURLPolicyError("模型 Base URL 不能包含用户名或密码（userinfo）。")

    # 自行核对 authority 的端口语法，避免空端口、加号/前导空白或未加方括号的 IPv6 被放过。
    if netloc.startswith("["):
        closing = netloc.find("]")
        if closing == -1:
            raise ModelURLPolicyError("模型 Base URL 的 IPv6 主机格式无效。")
        host_literal = netloc[1:closing]
        if "%" in host_literal:
            raise ModelURLPolicyError("模型 Base URL 的 IPv6 主机不能包含作用域标识或百分号编码。")
        rest = netloc[closing + 1 :]
        if not rest:
            port_text: str | None = None
        elif rest.startswith(":"):
            port_text = rest[1:]
        else:
            raise ModelURLPolicyError("模型 Base URL 的端口格式无效。")
        try:
            ip = ipaddress.IPv6Address(host_literal)
        except ValueError as exc:
            raise ModelURLPolicyError("模型 Base URL 的 IPv6 主机格式无效。") from exc
        host = str(ip)
        is_ipv6 = True
        ip_value: ipaddress.IPv4Address | ipaddress.IPv6Address | None = ip
    else:
        if "[" in netloc or "]" in netloc:
            raise ModelURLPolicyError("模型 Base URL 的主机名格式无效。")
        if netloc.count(":") > 1:
            raise ModelURLPolicyError("模型 Base URL 的主机名或端口格式无效。")
        if ":" in netloc:
            host_part, port_text = netloc.split(":", 1)
        else:
            host_part, port_text = netloc, None
        if not host_part:
            raise ModelURLPolicyError("模型 Base URL 缺少主机名。")
        if any(ord(ch) < 0x20 or ord(ch) == 0x7F or ch.isspace() for ch in host_part):
            raise ModelURLPolicyError("模型 Base URL 的主机名包含非法字符。")
        if "%" in host_part:
            raise ModelURLPolicyError("模型 Base URL 的主机名不能包含百分号编码或作用域标识。")
        ip_value = _parse_ip(host_part)
        if ip_value is not None:
            host = str(ip_value)
            is_ipv6 = isinstance(ip_value, ipaddress.IPv6Address)
        else:
            try:
                ip_value = _parse_ip(host_part.encode("idna").decode("ascii"))
            except (UnicodeError, ValueError):
                ip_value = None
            host = _ascii_hostname(host_part)
            is_ipv6 = False
    if port_text is not None:
        if not port_text or not port_text.isascii() or not port_text.isdigit():
            raise ModelURLPolicyError("模型 Base URL 的端口格式无效。")
        port = int(port_text)
        if port < 1 or port > 65535:
            raise ModelURLPolicyError("模型 Base URL 的端口必须在 1 到 65535 之间。")
    else:
        port = None
    # urlsplit 的 hostname/port 作为第二重一致性核对。
    try:
        parsed_host = parts.hostname
        parsed_port = parts.port
    except ValueError as exc:
        raise ModelURLPolicyError("模型 Base URL 的主机名或端口格式无效。") from exc
    if not parsed_host or parsed_port != port:
        raise ModelURLPolicyError("模型 Base URL 的主机名或端口格式无效。")
    parsed_ip = _parse_ip(parsed_host)
    if parsed_ip is not None:
        if str(parsed_ip) != host:
            raise ModelURLPolicyError("模型 Base URL 的主机名格式无效。")
    else:
        try:
            parsed_name = _ascii_hostname(parsed_host)
        except ModelURLPolicyError as exc:
            raise ModelURLPolicyError("模型 Base URL 的主机名格式无效。") from exc
        if parsed_name != host:
            raise ModelURLPolicyError("模型 Base URL 的主机名格式无效。")

    if ip_value is not None:
        mapped = getattr(ip_value, "ipv4_mapped", None)
        is_loopback = bool(ip_value.is_loopback or (mapped is not None and mapped.is_loopback))
    else:
        is_loopback = host in {"localhost", "localhost."}
    if scheme == "http" and not is_loopback:
        raise ModelURLPolicyError(
            "默认拒绝通过明文 HTTP 连接非本机模型地址（API Key 与对话内容会被明文传输）。"
            "请改用 https://；如模型服务位于局域网，请为它配置 HTTPS，或使用本地隧道"
            "（如 SSH 端口转发）后填写 http://127.0.0.1 的本机地址。"
        )
    return _Endpoint(
        scheme=scheme,
        host=host,
        port=port,
        path=parts.path,
        query=parts.query,
        fragment=parts.fragment,
        is_ipv6=is_ipv6,
        is_loopback=is_loopback,
    )


def validate_model_base_url(base_url: str | None) -> str:
    """校验模型 Base URL 的地址策略；通过时返回去掉首尾空白的原始 URL。

    默认仅允许 HTTPS；明文 HTTP 只允许本机回环地址（localhost、127.0.0.0/8、::1，
    含 IPv4-mapped IPv6）。不存在允许局域网 HTTP 的隐藏配置项。
    """
    _parse_model_url(base_url)
    assert isinstance(base_url, str)
    return base_url.strip()


def canonical_model_base_url(base_url: str | None) -> str:
    """返回用于“是否同一目的地”和 AAD 绑定的规范 URL。

    仅做不会改变实际请求目的地的规范化：scheme/主机大小写、默认端口、IP 表示、
    结尾斜杠。路径、查询串、片段和其他端口均保持敏感。
    """
    endpoint = _parse_model_url(base_url)
    host = f"[{endpoint.host}]" if endpoint.is_ipv6 else endpoint.host
    if endpoint.port is not None and endpoint.port != endpoint.default_port:
        netloc = f"{host}:{endpoint.port}"
    else:
        netloc = host
    path = endpoint.path.rstrip("/")
    return urlunsplit((endpoint.scheme, netloc, path, endpoint.query, endpoint.fragment))


def same_model_destination(
    provider_a: str | None,
    base_url_a: str | None,
    provider_b: str | None,
    base_url_b: str | None,
) -> bool:
    """两个 (provider, base_url) 是否指向同一目的地；任一不安全/非法即视为不同。"""
    pa = (provider_a or "").strip().lower()
    pb = (provider_b or "").strip().lower()
    if pa != pb:
        return False
    if pa == "mock":
        return True
    try:
        return canonical_model_base_url(base_url_a) == canonical_model_base_url(base_url_b)
    except ValueError:
        return False


def model_key_aad(model_id: int, provider: str, base_url: str) -> bytes:
    """构造 AES-GCM AAD：绑定模型行 ID、服务商和规范化后的目的地 URL。"""
    if isinstance(model_id, bool) or not isinstance(model_id, int) or model_id <= 0:
        raise ValueError("模型缺少有效 ID，无法绑定 API Key。")
    normalized_provider = (provider or "").strip().lower()
    if not normalized_provider:
        raise ValueError("模型缺少服务商，无法绑定 API Key。")
    payload = json.dumps(
        {
            "version": 1,
            "model_id": model_id,
            "provider": normalized_provider,
            "base_url": canonical_model_base_url(base_url),
        },
        ensure_ascii=True,
        sort_keys=True,
        separators=(",", ":"),
    ).encode("ascii")
    return _MODEL_KEY_AAD_PREFIX + payload


class BoundModelKeyBox:
    """用同一 master.key 经 HKDF 派生的 AES-256-GCM 密钥加密模型 API Key。

    与 security.SecretBox（Fernet，无上下文）不同，密文先带版本前缀 ``atw-mk1:``，
    解密时必须提供完全一致的模型行 ID、provider 与 base_url（规范化后）作为 AAD。
    错行、换 provider、改 URL 或篡改密文都会认证失败，不会回退到旧 Fernet。

    为兼容生产已有数据，读取非前缀密文时仍可显式使用旧 Fernet（allow_legacy），
    迁移函数会把旧密文幂等升级为绑定密文。
    """

    def __init__(self, key_path: Path) -> None:
        self.key_path = Path(key_path)
        # 由 SecretBox 负责首次生成/校验 master.key，并承载旧 Fernet 兼容解密。
        self._legacy_box = SecretBox(self.key_path)
        try:
            raw_master_key = self.key_path.read_bytes().strip()
            material = base64.urlsafe_b64decode(raw_master_key)
        except (OSError, ValueError, binascii.Error) as exc:
            raise RuntimeError("主密钥文件损坏，无法派生模型 API Key 加密密钥。") from exc
        if len(material) != 32:
            raise RuntimeError("主密钥文件损坏，无法派生模型 API Key 加密密钥。")
        derived = HKDF(
            algorithm=hashes.SHA256(),
            length=32,
            salt=_MODEL_KEY_HKDF_SALT,
            info=_MODEL_KEY_HKDF_INFO,
        ).derive(material)
        self._aead = AESGCM(derived)

    @staticmethod
    def is_bound_token(token: str | None) -> bool:
        return isinstance(token, str) and token.startswith(MODEL_KEY_TOKEN_PREFIX)

    @staticmethod
    def _aad(model_id: int, provider: str, base_url: str) -> bytes:
        try:
            return model_key_aad(model_id, provider, base_url)
        except ValueError as exc:
            raise ModelKeyError(f"无法绑定模型 API Key：{exc}") from exc

    def encrypt(
        self,
        plaintext: str | None,
        *,
        model_id: int,
        provider: str,
        base_url: str,
    ) -> str | None:
        if plaintext is None or plaintext == "":
            return None
        aad = self._aad(model_id, provider, base_url)
        nonce = os.urandom(_MODEL_KEY_NONCE_BYTES)
        ciphertext = self._aead.encrypt(nonce, plaintext.encode("utf-8"), aad)
        encoded = base64.urlsafe_b64encode(nonce + ciphertext).decode("ascii")
        return MODEL_KEY_TOKEN_PREFIX + encoded

    def decrypt(
        self,
        token: str | None,
        *,
        model_id: int | None,
        provider: str | None,
        base_url: str | None,
        allow_legacy: bool = True,
    ) -> str | None:
        if not token:
            return None
        if not isinstance(token, str):
            raise ModelKeyError("模型 API Key 密文格式无效，请重新填写 API Key。")
        if self.is_bound_token(token):
            body = token[len(MODEL_KEY_TOKEN_PREFIX) :]
            try:
                raw = base64.b64decode(body.encode("ascii"), altchars=b"-_", validate=True)
            except (UnicodeEncodeError, ValueError, binascii.Error):
                raise ModelKeyError("模型 API Key 密文损坏，请重新填写 API Key。") from None
            if len(raw) <= _MODEL_KEY_NONCE_BYTES + 16:
                raise ModelKeyError("模型 API Key 密文损坏，请重新填写 API Key。")
            if not isinstance(model_id, int) or isinstance(model_id, bool):
                raise ModelKeyError("模型缺少有效 ID，无法校验 API Key 密文绑定。")
            aad = self._aad(model_id, provider or "", base_url or "")
            nonce, ciphertext = raw[:_MODEL_KEY_NONCE_BYTES], raw[_MODEL_KEY_NONCE_BYTES:]
            try:
                plaintext = self._aead.decrypt(nonce, ciphertext, aad)
            except (InvalidTag, ValueError, OverflowError):
                raise ModelKeyError(
                    "API Key 密文与当前模型或接口地址不匹配（或密文/主密钥已损坏），请重新填写 API Key。"
                ) from None
            try:
                return plaintext.decode("utf-8")
            except UnicodeDecodeError:
                raise ModelKeyError("模型 API Key 密文损坏，请重新填写 API Key。") from None
        if not allow_legacy:
            raise ModelKeyError("模型 API Key 仍为旧版未绑定密文，请重新填写 API Key。")
        try:
            return self._legacy_box.decrypt(token)
        except RuntimeError:
            raise ModelKeyError(
                "无法解密旧版模型 API Key 密文（主密钥可能已更换或密文损坏），请重新填写 API Key。"
            ) from None


@dataclass(frozen=True)
class ModelKeyMigrationReport:
    migrated: int = 0
    already_bound: int = 0
    skipped: int = 0
    failed: tuple[int, ...] = ()


def _bind_legacy_token(
    box: BoundModelKeyBox,
    token: str,
    *,
    model_id: int,
    provider: str,
    base_url: str,
) -> str:
    plaintext = box.decrypt(
        token,
        model_id=model_id,
        provider=provider,
        base_url=base_url,
        allow_legacy=True,
    )
    if not plaintext:
        raise ModelKeyError("旧版模型 API Key 密文为空或无法解密。")
    bound = box.encrypt(plaintext, model_id=model_id, provider=provider, base_url=base_url)
    if not bound:
        raise ModelKeyError("旧版模型 API Key 密文为空，无法升级。")
    return bound


def upgrade_model_key_row(row: LLMModel, settings: Settings) -> bool:
    """就地把单个模型行的旧 Fernet 密文升级为绑定密文；不提交事务。

    成功返回 True；已是绑定密文、没有 Key、模拟模型或无法迁移（例如 URL 已不安全）
    返回 False，绝不改写为不可用的新密文。通常由路由更新路径调用，随后统一 commit。
    """
    token = row.api_key_encrypted
    if not token or BoundModelKeyBox.is_bound_token(token) or row.provider == "mock":
        return False
    if not isinstance(row.id, int) or row.id <= 0:
        return False
    try:
        box = BoundModelKeyBox(settings.master_key_path)
        new_token = _bind_legacy_token(
            box,
            token,
            model_id=row.id,
            provider=row.provider or "",
            base_url=row.base_url or "",
        )
    except (ModelKeyError, RuntimeError, ValueError, OSError) as exc:
        logger.warning("模型 #%s 的旧版 API Key 密文未迁移：%s", row.id, exc)
        return False
    row.api_key_encrypted = new_token
    return True


def migrate_legacy_model_keys(db: Session, settings: Settings) -> ModelKeyMigrationReport:
    """幂等迁移：把 llm_models 中旧 Fernet 密文升级为绑定到行/服务商/URL 的密文。

    已是 ``atw-mk1:`` 的密文一律不重写（错绑定的密文不会被“洗白”）；无法解密或所在
    URL 不合规的行保持原样并计入 failed，等待管理员重新填写 Key。只有发生迁移时
    才创建/读取 master.key 并提交事务。
    """
    rows = list(db.scalars(select(LLMModel).order_by(LLMModel.id.asc())).all())
    already_bound = 0
    skipped = 0
    candidates: list[tuple[LLMModel, str]] = []
    for row in rows:
        token = row.api_key_encrypted
        if not token:
            skipped += 1
            continue
        if BoundModelKeyBox.is_bound_token(token):
            already_bound += 1
            continue
        if row.provider == "mock":
            skipped += 1
            continue
        if not isinstance(row.id, int) or row.id <= 0:
            skipped += 1
            continue
        candidates.append((row, token))
    if not candidates:
        return ModelKeyMigrationReport(
            migrated=0, already_bound=already_bound, skipped=skipped, failed=()
        )
    box = BoundModelKeyBox(settings.master_key_path)
    pending: list[tuple[int, str, str]] = []
    failed: list[int] = []
    for row, token in candidates:
        try:
            new_token = _bind_legacy_token(
                box,
                token,
                model_id=int(row.id),
                provider=row.provider or "",
                base_url=row.base_url or "",
            )
        except (ModelKeyError, RuntimeError, ValueError) as exc:
            logger.warning("模型 #%s 的旧版 API Key 密文未迁移：%s", row.id, exc)
            failed.append(int(row.id))
            continue
        pending.append((int(row.id), token, new_token))
    migrated = 0
    if pending:
        try:
            for model_id, old_token, new_token in pending:
                result = db.execute(
                    update(LLMModel)
                    .where(
                        LLMModel.id == model_id,
                        LLMModel.api_key_encrypted == old_token,
                    )
                    .values(api_key_encrypted=new_token)
                )
                if result.rowcount == 1:
                    migrated += 1
                else:
                    # 并发更新了 Key：不覆盖较新的值，留待下一次迁移。
                    skipped += 1
            db.commit()
        except Exception:
            db.rollback()
            raise
    return ModelKeyMigrationReport(
        migrated=migrated,
        already_bound=already_bound,
        skipped=skipped,
        failed=tuple(failed),
    )
