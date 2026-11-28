"""请求级租户上下文。

所有仓储层默认从 ContextVar 取当前用户，不在 SQL 里写死 `local`。
后台任务由 asyncio.create_task 创建时会复制当前上下文，因此 run 执行器也能继续拿到 owner。
"""
from contextvars import ContextVar, Token


class OwnerContextMissing(RuntimeError):
    """在需要 owner 的仓储调用上没有当前用户。"""


_current_owner: ContextVar[str | None] = ContextVar("agentflow_owner_id", default=None)


def owner_id() -> str | None:
    return _current_owner.get()


def set_current_owner(value: str) -> Token:
    return _current_owner.set(value)


def reset_current_owner(token: Token) -> None:
    _current_owner.reset(token)


def require_owner() -> str:
    value = _current_owner.get()
    if not value:
        raise OwnerContextMissing("当前请求没有用户上下文")
    return value
