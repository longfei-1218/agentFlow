"""Agent 资源库契约：用户私有文件 + 公共/私有 Skill。"""
from pydantic import Field

from app.models.flow import CamelModel


class AgentFile(CamelModel):
    id: str
    filename: str
    extension: str
    size_bytes: int
    text_chars: int
    truncated: bool
    created_at: str


class SkillFile(CamelModel):
    """Skill 包内的一个文件；二进制文件只返回元信息。"""

    path: str
    is_text: bool = True
    size_bytes: int = 0
    content: str | None = None


class Skill(CamelModel):
    id: str
    name: str
    description: str = ""
    is_public: bool = True
    is_owner: bool = True
    source_filename: str = ""
    content_chars: int = 0
    file_count: int = 0
    package_bytes: int = 0
    created_at: str
    updated_at: str


class SkillDetail(Skill):
    content: str = ""
    files: list[SkillFile] = Field(default_factory=list)


class SkillUpdate(CamelModel):
    name: str = Field(min_length=1, max_length=64)
    description: str = Field(default="", max_length=240)
    content: str = Field(min_length=1, max_length=50_000)
    is_public: bool = True
