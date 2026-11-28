"""用户与会话持久化。

- 手机号规范化后作为唯一登录标识；
- 密码用 scrypt 加盐哈希，数据库只存哈希；
- 会话是随机 opaque token，数据库只存 SHA-256，Cookie 里放原文；
- 所有查询都使用参数绑定，不拼用户输入。
"""
from __future__ import annotations

import base64
import hashlib
import hmac
import re
import secrets
import sqlite3
import string
import uuid
from datetime import datetime, timedelta, timezone

from app.database import db
from app.models.auth import AuthUser
from app.services.event_bus import utc_now

SESSION_COOKIE = "agentflow_session"
SESSION_DAYS = 30

_PHONE_RE = re.compile(r"^1[3-9]\d{9}$")
_SCRYPT_N = 2**14
_SCRYPT_R = 8
_SCRYPT_P = 1


class PhoneInvalid(ValueError):
    pass


class PhoneAlreadyRegistered(ValueError):
    pass


class PasswordInvalid(ValueError):
    pass


class CurrentPasswordInvalid(ValueError):
    pass


class PasswordUnchanged(ValueError):
    pass


class SessionNotFound(LookupError):
    pass


def normalize_phone(raw: str) -> str:
    value = re.sub(r"[\s\-()]", "", (raw or "").strip())
    if value.startswith("+86"):
        value = value[3:]
    elif value.startswith("0086"):
        value = value[4:]
    if not _PHONE_RE.fullmatch(value):
        raise PhoneInvalid("请输入有效的 11 位中国大陆手机号")
    return value


def mask_phone(phone: str) -> str:
    return phone[:3] + "****" + phone[-4:] if len(phone) == 11 else phone


def _b64(value: bytes) -> str:
    return base64.urlsafe_b64encode(value).decode().rstrip("=")


def _unb64(value: str) -> bytes:
    padding = "=" * (-len(value) % 4)
    return base64.urlsafe_b64decode(value + padding)


def validate_password(password: str) -> None:
    """密码策略：8–128 位，必须同时包含字母、数字和符号。"""
    if not isinstance(password, str) or not 8 <= len(password) <= 128:
        raise PasswordInvalid("密码需为 8–128 位")
    if not any(ch.isascii() and ch.isalpha() for ch in password):
        raise PasswordInvalid("密码必须包含字母")
    if not any(ch.isdigit() for ch in password):
        raise PasswordInvalid("密码必须包含数字")
    if not any(ch in string.punctuation for ch in password):
        raise PasswordInvalid("密码必须包含符号（如 !@#$%^&*）")


def hash_password(password: str) -> str:
    validate_password(password)
    salt = secrets.token_bytes(16)
    digest = hashlib.scrypt(
        password.encode("utf-8"),
        salt=salt,
        n=_SCRYPT_N,
        r=_SCRYPT_R,
        p=_SCRYPT_P,
        dklen=32,
    )
    return f"scrypt${_SCRYPT_N}${_SCRYPT_R}${_SCRYPT_P}${_b64(salt)}${_b64(digest)}"


def verify_password(password: str, stored: str) -> bool:
    try:
        algorithm, n, r, p, salt_b64, digest_b64 = stored.split("$", 5)
        if algorithm != "scrypt":
            return False
        expected = hashlib.scrypt(
            password.encode("utf-8"),
            salt=_unb64(salt_b64),
            n=int(n),
            r=int(r),
            p=int(p),
            dklen=len(_unb64(digest_b64)),
        )
        return hmac.compare_digest(expected, _unb64(digest_b64))
    except (ValueError, TypeError):
        return False


def _row_to_user(row) -> AuthUser:
    return AuthUser(
        id=row["id"],
        phone=row["phone"],
        phone_masked=mask_phone(row["phone"]),
        created_at=row["created_at"],
    )


async def create_user(phone: str, password: str) -> AuthUser:
    normalized = normalize_phone(phone)
    now = utc_now()
    user_id = f"usr_{uuid.uuid4().hex[:12]}"
    password_hash = hash_password(password)
    try:
        await db.execute(
            "INSERT INTO users (id, phone, password_hash, status, created_at, updated_at) "
            "VALUES (?, ?, ?, 'active', ?, ?)",
            (user_id, normalized, password_hash, now, now),
        )
    except sqlite3.IntegrityError as exc:
        raise PhoneAlreadyRegistered("该手机号已注册") from exc
    row = await db.fetchone("SELECT * FROM users WHERE id = ?", (user_id,))
    assert row is not None
    return _row_to_user(row)


async def get_user(user_id: str) -> AuthUser | None:
    row = await db.fetchone("SELECT * FROM users WHERE id = ?", (user_id,))
    return None if row is None else _row_to_user(row)


async def authenticate(phone: str, password: str) -> AuthUser | None:
    normalized = normalize_phone(phone)
    row = await db.fetchone(
        "SELECT * FROM users WHERE phone = ? AND status = 'active'", (normalized,)
    )
    if row is None:
        return None
    if not verify_password(password, row["password_hash"]):
        return None
    return _row_to_user(row)


async def change_password(user_id: str, current_password: str, new_password: str) -> None:
    """校验旧密码、强度和新旧差异后更新密码；会话吊销由调用方负责。"""
    row = await db.fetchone(
        "SELECT password_hash FROM users WHERE id = ? AND status = 'active'", (user_id,)
    )
    if row is None or not verify_password(current_password, row["password_hash"]):
        raise CurrentPasswordInvalid("当前密码错误")
    validate_password(new_password)
    if verify_password(new_password, row["password_hash"]):
        raise PasswordUnchanged("新密码不能与当前密码相同")

    await db.execute(
        "UPDATE users SET password_hash = ?, updated_at = ? WHERE id = ?",
        (hash_password(new_password), utc_now(), user_id),
    )


async def revoke_user_sessions(user_id: str) -> None:
    """改密后吊销该用户全部旧会话，避免其他设备继续使用旧 Cookie。"""
    await db.execute(
        "UPDATE user_sessions SET revoked_at = ? WHERE user_id = ? AND revoked_at IS NULL",
        (utc_now(), user_id),
    )


def _hash_token(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


async def create_session(user_id: str, *, user_agent: str = "", ip: str = "") -> tuple[str, str]:
    token = secrets.token_urlsafe(32)
    now = datetime.now(timezone.utc)
    expires = now + timedelta(days=SESSION_DAYS)
    await db.execute(
        "INSERT INTO user_sessions (id, user_id, token_hash, expires_at, created_at, "
        "last_seen_at, user_agent, ip) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
        (
            f"sess_{uuid.uuid4().hex[:12]}",
            user_id,
            _hash_token(token),
            expires.isoformat(),
            now.isoformat(),
            now.isoformat(),
            user_agent[:200],
            ip[:64],
        ),
    )
    return token, expires.isoformat()


async def get_session_user(token: str) -> AuthUser | None:
    if not token:
        return None
    row = await db.fetchone(
        "SELECT s.expires_at, s.revoked_at, u.* FROM user_sessions s "
        "JOIN users u ON u.id = s.user_id "
        "WHERE s.token_hash = ? AND u.status = 'active'",
        (_hash_token(token),),
    )
    if row is None or row["revoked_at"]:
        return None
    try:
        if datetime.fromisoformat(row["expires_at"]) <= datetime.now(timezone.utc):
            return None
    except ValueError:
        return None
    await db.execute(
        "UPDATE user_sessions SET last_seen_at = ? WHERE token_hash = ?",
        (utc_now(), _hash_token(token)),
    )
    return _row_to_user(row)


async def revoke_session(token: str) -> None:
    if not token:
        return
    await db.execute(
        "UPDATE user_sessions SET revoked_at = ? WHERE token_hash = ? AND revoked_at IS NULL",
        (utc_now(), _hash_token(token)),
    )
