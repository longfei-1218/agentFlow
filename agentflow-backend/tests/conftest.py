"""测试夹具：每个用例一套临时 SQLite，避免互相污染。"""
import httpx
import pytest
import pytest_asyncio

from app.config import settings
from app.database import db
from app.main import app
from app.services import auth_repo, settings_repo, tenancy
from app.services.event_bus import event_bus
from app.services.llm import LLMDelta

TEST_PHONE = "13800138000"
TEST_PASSWORD = "Test-pass-123!"


@pytest_asyncio.fixture
async def client(tmp_path, monkeypatch):
    from app.services.run_manager import run_manager

    await db.close()
    monkeypatch.setattr(settings, "DATABASE_PATH", str(tmp_path / "agentflow.db"))
    monkeypatch.setattr(settings, "RESOURCE_DATA_DIR", str(tmp_path / "resources"))
    await db.connect()
    event_bus._seq.clear()
    _reset_sse_status()
    # 每个用例一个事件循环：上一条用例遗留的后台 run 任务会把 db/event_bus 的
    # asyncio.Lock 绑死在旧 loop 上（只有发生过竞争才会绑定），下一条用例一争用就
    # `bound to a different event loop`。所以先清任务，再换锁。
    await run_manager.shutdown()
    _reset_locks()

    from app.services.chat_rate_limit import chat_rate_limiter

    chat_rate_limiter.reset()

    # 测试默认用户：直接建号 + 会话，避免每个用例都跑一次登录的哈希开销。
    user = await auth_repo.create_user(TEST_PHONE, TEST_PASSWORD)
    token, _expires = await auth_repo.create_session(user.id)
    owner_token = tenancy.set_current_owner(user.id)
    await settings_repo.save_llm_config(
        {
            "baseUrl": "http://llm.test/v1",
            "apiKey": "sk-test-1234567890abcdef",
            "model": "test-model",
        }
    )

    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as http:
        http.cookies.set(auth_repo.SESSION_COOKIE, token)
        yield http

    # 必须在关库之前收尾：否则执行器会在「数据库尚未初始化」的异常里结束，
    # 并在下一条用例里留下 active task 与旧 loop 的锁
    await run_manager.shutdown()
    await db.close()
    event_bus._seq.clear()
    _reset_sse_status()
    tenancy.reset_current_owner(owner_token)


def _reset_locks() -> None:
    import asyncio

    db._write_lock = asyncio.Lock()
    event_bus._lock = asyncio.Lock()


def _reset_sse_status() -> None:
    """sse_starlette 把 AppStatus.should_exit_event 放在类属性上，一旦某个用例用
    `client.stream()` 连过 /events，它就被绑死在那个事件循环上；下一个用例换新 loop
    再进 SSE 路由就会 `bound to a different event loop`。这里每个用例前后各清一次。
    """
    from sse_starlette.sse import AppStatus

    AppStatus.should_exit_event = None


@pytest.fixture(autouse=True)
def stub_llm(monkeypatch):
    """默认把模型换成确定性桩：测试不打网络、不花 token。

    loop.py 是 `from ... import stream_completion`，所以补丁必须打在执行器模块上，
    打 app.services.llm 是无效的（这点踩过）。
    """
    monkeypatch.setattr(settings, "RUNNER", "loop")

    async def fake_stream(config, messages, *, model=None, temperature=None, max_tokens=None, tools=None):
        yield LLMDelta(delta_tokens=5, delta_prompt_tokens=5, cost=0.00001)
        for piece in ("你好，", "这是测试回答。"):
            yield LLMDelta(text=piece, delta_tokens=2, delta_completion_tokens=2, cost=0.00002)
        yield LLMDelta(
            usage={"promptTokens": 5, "completionTokens": 4, "totalTokens": 9, "estimated": False}
        )

    monkeypatch.setattr("app.engine.loop.stream_completion", fake_stream)
