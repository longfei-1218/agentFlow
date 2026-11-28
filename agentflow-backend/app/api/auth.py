"""手机号注册 / 登录 / 退出。"""
from fastapi import APIRouter, Depends, HTTPException, Request, Response, status

from app.api.deps import current_user
from app.config import settings
from app.models.auth import AuthUser, ChangePasswordRequest, LoginRequest, RegisterRequest
from app.services import auth_repo


router = APIRouter(prefix="/auth", tags=["auth"])


def _client_ip(request: Request) -> str:
    forwarded = request.headers.get("x-forwarded-for", "")
    if forwarded:
        return forwarded.split(",", 1)[0].strip()
    return request.client.host if request.client else ""


def _set_session_cookie(response: Response, token: str, expires_at: str) -> None:
    # 只依赖 Max-Age（浏览器本地过期），避免 ISO 字符串被当成非法 Cookie 日期。
    max_age = auth_repo.SESSION_DAYS * 24 * 60 * 60
    response.set_cookie(
        key=auth_repo.SESSION_COOKIE,
        value=token,
        max_age=max_age,
        path="/",
        httponly=True,
        secure=settings.AUTH_COOKIE_SECURE,
        samesite=settings.AUTH_COOKIE_SAMESITE,
    )


@router.post("/register", response_model=AuthUser, status_code=status.HTTP_201_CREATED)
async def register(payload: RegisterRequest, request: Request, response: Response):
    try:
        user = await auth_repo.create_user(payload.phone, payload.password)
    except auth_repo.PhoneInvalid as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    except auth_repo.PasswordInvalid as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    except auth_repo.PhoneAlreadyRegistered as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc

    token, expires_at = await auth_repo.create_session(
        user.id,
        user_agent=request.headers.get("user-agent", ""),
        ip=_client_ip(request),
    )
    _set_session_cookie(response, token, expires_at)
    return user


@router.post("/login", response_model=AuthUser)
async def login(payload: LoginRequest, request: Request, response: Response):
    try:
        user = await auth_repo.authenticate(payload.phone, payload.password)
    except auth_repo.PhoneInvalid as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    if user is None:
        # 不区分「手机号不存在」和「密码错误」，避免枚举号码
        raise HTTPException(status_code=401, detail="手机号或密码错误")

    token, expires_at = await auth_repo.create_session(
        user.id,
        user_agent=request.headers.get("user-agent", ""),
        ip=_client_ip(request),
    )
    _set_session_cookie(response, token, expires_at)
    return user


@router.post("/logout", status_code=status.HTTP_204_NO_CONTENT)
async def logout(request: Request):
    await auth_repo.revoke_session(request.cookies.get(auth_repo.SESSION_COOKIE, ""))
    response = Response(status_code=status.HTTP_204_NO_CONTENT)
    response.delete_cookie(
        auth_repo.SESSION_COOKIE,
        path="/",
        httponly=True,
        secure=settings.AUTH_COOKIE_SECURE,
        samesite=settings.AUTH_COOKIE_SAMESITE,
    )
    return response


@router.post("/change-password", status_code=status.HTTP_204_NO_CONTENT)
async def change_password(
    payload: ChangePasswordRequest,
    request: Request,
    user: AuthUser = Depends(current_user),
):
    try:
        await auth_repo.change_password(user.id, payload.current_password, payload.new_password)
    except auth_repo.PasswordInvalid as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    except auth_repo.PasswordUnchanged as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    except auth_repo.CurrentPasswordInvalid as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    # 改密后所有旧会话失效；当前浏览器发一个新 Cookie，避免用户被自己踢下线。
    await auth_repo.revoke_user_sessions(user.id)
    token, expires_at = await auth_repo.create_session(
        user.id,
        user_agent=request.headers.get("user-agent", ""),
        ip=_client_ip(request),
    )
    response = Response(status_code=status.HTTP_204_NO_CONTENT)
    _set_session_cookie(response, token, expires_at)
    return response


@router.get("/me", response_model=AuthUser)
async def me(user: AuthUser = Depends(current_user)):
    return user
