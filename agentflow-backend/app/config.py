"""全局配置：所有环境变量集中在此，代码里不要直接读 os.environ。"""
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", env_file_encoding="utf-8", extra="ignore")

    DATABASE_PATH: str = "./data/agentflow.db"
    # 本地数据库里的 API Key 用 Fernet 加密；环境变量优先，否则用 data/.secret.key
    LLM_ENCRYPTION_KEY: str = ""
    LLM_ENCRYPTION_KEY_FILE: str = ""
    # 内置工具落盘的产物目录；render_interview_repo 生成的 HTML 报告放这里
    ARTIFACT_DIR: str = "./data/artifacts"
    # 外部上传资源目录：staging 与 users/<owner>/{mcp,http_tools,knowledge}
    RESOURCE_DATA_DIR: str = "./data/resources"

    # LLM 不再有项目级 Key：Key 只存当前用户 settings，未配置时直接拒绝运行。
    # 这两项只是新用户设置表单的默认值，不会作为可用凭据。
    LLM_BASE_URL: str = "https://api.openai.com/v1"
    LLM_DEFAULT_MODEL: str = "gpt-4o-mini"

    # 会话 Cookie；生产 HTTPS 必须设 AUTH_COOKIE_SECURE=true
    AUTH_COOKIE_SECURE: bool = False
    AUTH_COOKIE_SAMESITE: str = "lax"

    # 执行引擎
    MAX_STEPS: int = 8      # 一次运行里允许的 LLM 调用次数上限（防无限自我循环）
    # graph = LangGraph（R4 起的默认：条件边 + 有界循环 + checkpointer 中断续跑）
    # loop  = R2 手写 Agent Loop（仅线性拓扑，保留做旧 DSL 对照/兜底）
    RUNNER: str = "graph"
    DEMO_STEP_DELAY: float = 0.05  # 节点间停顿（秒，沿用旧名）；测试里调大以验证取消

    # 本地单用户原型：localhost 与 127.0.0.1 是两个不同 Origin，浏览器不允许混用
    CORS_ORIGINS: list[str] = [
        "http://localhost:5173",
        "http://127.0.0.1:5173",
        "http://localhost:8000",
        "http://127.0.0.1:8000",
    ]
    # 5173 被占用换端口时也不用改配置；只放行本机回环地址
    CORS_ORIGIN_REGEX: str = r"http://(localhost|127\.0\.0\.1)(:\d+)?"

    # /api/health 与打包产物展示用；不改业务逻辑
    APP_VERSION: str = "1.1"


settings = Settings()
