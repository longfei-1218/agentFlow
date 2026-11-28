"""设置持久化：按用户隔离，数据库是唯一来源。

LLM Key 不再有项目级环境变量：每个用户必须在自己的「模型设置」里填写。
数据库里的 apiKey 用 `secret_store` 加密，接口只回脱敏预览。
"""
import orjson

from app.config import settings
from app.database import db
from app.services.event_bus import utc_now
from app.services.llm import LLMConfig
from app.services.secret_store import (
    decrypt_secret,
    encrypt_secret,
    is_encrypted,
    SecretDecryptError,
)
from app.services.tenancy import require_owner

LLM_SETTING_KEY = "llm"


def _owner(owner_id: str | None) -> str:
    return owner_id or require_owner()


async def get_setting(key: str, *, owner_id: str | None = None) -> tuple[dict, str] | None:
    row = await db.fetchone(
        "SELECT value_json, updated_at FROM settings WHERE owner_id = ? AND key = ?",
        (_owner(owner_id), key),
    )
    if row is None:
        return None
    try:
        value = orjson.loads(row["value_json"])
    except orjson.JSONDecodeError:
        value = {}
    return value, row["updated_at"]


async def put_setting(key: str, value: dict, *, owner_id: str | None = None) -> str:
    now = utc_now()
    await db.execute(
        "INSERT INTO settings (owner_id, key, value_json, updated_at) VALUES (?, ?, ?, ?) "
        "ON CONFLICT(owner_id, key) DO UPDATE SET value_json = excluded.value_json, "
        "updated_at = excluded.updated_at",
        (_owner(owner_id), key, orjson.dumps(value).decode(), now),
    )
    return now


def _default_llm_config() -> LLMConfig:
    """新用户默认只有表单默认值，没有可用 Key。"""
    return LLMConfig(
        base_url=settings.LLM_BASE_URL,
        api_key="",
        model=settings.LLM_DEFAULT_MODEL,
        temperature=0.7,
        max_tokens=1024,
        source="none",
    )


async def get_llm_config(*, owner_id: str | None = None) -> LLMConfig:
    """读取当前用户配置；没有配置就是未配置，绝不回落到 .env 里的 Key。"""
    stored = await get_setting(LLM_SETTING_KEY, owner_id=owner_id)
    if stored is None:
        return _default_llm_config()

    value, _updated_at = stored
    fallback = _default_llm_config()

    raw_key = str(value.get("apiKey") or "")
    if raw_key and not is_encrypted(raw_key):
        # 兼容早期按用户写库但尚未加密的数据，读到后立即加密回写
        encrypted = encrypt_secret(raw_key)
        value["apiKey"] = encrypted
        await put_setting(LLM_SETTING_KEY, value, owner_id=owner_id)
        raw_key = encrypted

    try:
        api_key = decrypt_secret(raw_key)
    except SecretDecryptError:
        api_key = ""

    return LLMConfig(
        base_url=str(value.get("baseUrl") or fallback.base_url),
        api_key=api_key,
        model=str(value.get("model") or fallback.model),
        temperature=float(value.get("temperature", fallback.temperature)),
        max_tokens=int(value.get("maxTokens", fallback.max_tokens)),
        source="db" if raw_key else "none",
    )


async def save_llm_config(
    patch: dict, *, owner_id: str | None = None
) -> tuple[LLMConfig, str]:
    """合并写当前用户配置。patch 里 apiKey 省略=保持不变，传空串=清空。"""
    stored = await get_setting(LLM_SETTING_KEY, owner_id=owner_id)
    value = dict(stored[0]) if stored else {}
    if not value:
        default = _default_llm_config()
        value = {
            "baseUrl": default.base_url,
            "apiKey": "",
            "model": default.model,
            "temperature": default.temperature,
            "maxTokens": default.max_tokens,
        }

    if patch.get("baseUrl") is not None:
        value["baseUrl"] = str(patch["baseUrl"]).strip()
    if patch.get("model") is not None:
        value["model"] = str(patch["model"]).strip()
    if patch.get("temperature") is not None:
        value["temperature"] = float(patch["temperature"])
    if patch.get("maxTokens") is not None:
        value["maxTokens"] = int(patch["maxTokens"])
    if "apiKey" in patch and patch["apiKey"] is not None:
        value["apiKey"] = encrypt_secret(str(patch["apiKey"]).strip())

    updated_at = await put_setting(LLM_SETTING_KEY, value, owner_id=owner_id)
    return await get_llm_config(owner_id=owner_id), updated_at


def public_llm_view(config: LLMConfig, *, updated_at: str | None) -> dict:
    """给前端的视图：密钥只回脱敏预览，并明确这是当前账号的配置。"""
    return {
        "baseUrl": config.base_url,
        "model": config.model,
        "temperature": config.temperature,
        "maxTokens": config.max_tokens,
        "hasApiKey": bool(config.api_key.strip()),
        "apiKeyPreview": config.masked_key(),
        "configured": config.configured,
        "source": config.source,
        "scope": "user",
        "updatedAt": updated_at,
    }
