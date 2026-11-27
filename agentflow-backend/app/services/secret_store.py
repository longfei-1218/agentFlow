"""运行时秘密的加密存储。

目标：数据库里不再出现明文 LLM API Key；界面仍然可以正常保存/读取配置。
密钥来源（按优先级）：
1. 环境变量 `LLM_ENCRYPTION_KEY`（任意口令，内部用 SHA-256 派生 Fernet key）；
2. 环境变量 `LLM_ENCRYPTION_KEY_FILE` 指向的密钥文件；
3. 默认 `data/.secret.key`（首次启动自动生成，权限 0600）。

注意：`data/.secret.key` 与数据库同目录时，只保护「单独拷走 .db」的场景；
真正隔离请把 `LLM_ENCRYPTION_KEY` 放进部署环境变量，并让密钥文件/变量与数据库分开备份。
"""
import base64
import hashlib
import os
from pathlib import Path

from cryptography.fernet import Fernet, InvalidToken

from app.config import settings

PREFIX = "enc:v1:"


class SecretDecryptError(RuntimeError):
    """密钥密文损坏或加密密钥不匹配。"""


_CACHE: dict[str, Fernet] = {}


def _derived_key(raw: str) -> bytes:
    """把用户给的任意口令转成 Fernet 需要的 32 字节 urlsafe key。"""
    digest = hashlib.sha256(raw.encode("utf-8")).digest()
    return base64.urlsafe_b64encode(digest)


def _key_file() -> Path:
    configured = (settings.LLM_ENCRYPTION_KEY_FILE or "").strip()
    if configured:
        path = Path(configured).expanduser()
    else:
        path = Path(settings.DATABASE_PATH).expanduser().parent / ".secret.key"
    if not path.is_absolute():
        path = Path.cwd() / path
    return path.resolve()


def _fernet() -> Fernet:
    raw_env = (settings.LLM_ENCRYPTION_KEY or "").strip()
    if raw_env:
        cache_key = f"env:{hashlib.sha256(raw_env.encode()).hexdigest()}"
        if cache_key not in _CACHE:
            _CACHE[cache_key] = Fernet(_derived_key(raw_env))
        return _CACHE[cache_key]

    path = _key_file()
    cache_key = f"file:{path}"
    if cache_key in _CACHE:
        return _CACHE[cache_key]

    if path.exists():
        key = path.read_bytes().strip()
    else:
        path.parent.mkdir(parents=True, exist_ok=True)
        key = Fernet.generate_key()
        path.write_bytes(key)
        try:
            os.chmod(path, 0o600)
        except OSError:
            # Windows 上 chmod 不是完整 ACL；至少不要因为权限设置失败而阻断启动
            pass

    try:
        fernet = Fernet(key)
    except (ValueError, TypeError) as exc:
        raise SecretDecryptError(f"加密密钥文件无效: {path}") from exc
    _CACHE[cache_key] = fernet
    return fernet


def is_encrypted(value: str | None) -> bool:
    return bool(value) and str(value).startswith(PREFIX)


def encrypt_secret(value: str) -> str:
    text = str(value or "")
    if not text or is_encrypted(text):
        return text
    token = _fernet().encrypt(text.encode("utf-8")).decode("ascii")
    return f"{PREFIX}{token}"


def decrypt_secret(value: str | None) -> str:
    text = str(value or "")
    if not text or not is_encrypted(text):
        return text
    try:
        return _fernet().decrypt(text[len(PREFIX):].encode("ascii")).decode("utf-8")
    except (InvalidToken, ValueError, TypeError) as exc:
        raise SecretDecryptError("LLM API Key 解密失败，请检查 LLM_ENCRYPTION_KEY / .secret.key") from exc
