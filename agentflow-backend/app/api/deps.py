"""鉴权依赖：解析 HttpOnly 会话 Cookie，并把当前用户写进请求级上下文。"""
from collections.abc import AsyncGenerator

from fastapi import Depends, HTTPException, Request

from app.models.auth import AuthUser
from app.services import auth_repo, tenancy


async def current_user(request: Request) -> AsyncGenerator[AuthUser, None]:
    token = request.cookies.get(auth_repo.SESSION_COOKIE, "")
    user = await auth_repo.get_session_user(token)
    if user is None:
        raise HTTPException(status_code=401, detail="请先登录")

    request.state.user = user
    context_token = tenancy.set_current_owner(user.id)
    try:
        yield user
    finally:
        tenancy.reset_current_owner(context_token)


CurrentUser = Depends(current_user)
