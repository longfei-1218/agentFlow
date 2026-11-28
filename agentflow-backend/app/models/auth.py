"""账号与会话契约：手机号 + 密码，当前只做中国手机号。"""
from pydantic import Field

from app.models.flow import CamelModel


class RegisterRequest(CamelModel):
    phone: str = Field(min_length=11, max_length=20)
    password: str = Field(min_length=8, max_length=128)


class LoginRequest(CamelModel):
    phone: str = Field(min_length=11, max_length=20)
    password: str = Field(min_length=1, max_length=128)


class ChangePasswordRequest(CamelModel):
    current_password: str = Field(min_length=1, max_length=128)
    new_password: str = Field(min_length=8, max_length=128)


class AuthUser(CamelModel):
    id: str
    phone: str
    phone_masked: str
    created_at: str


class SessionInfo(CamelModel):
    user: AuthUser
    expires_at: str
