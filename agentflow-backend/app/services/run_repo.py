"""Run 读写：列白名单 + 状态聚合，执行器与 API 共用。"""
import orjson
from fastapi import HTTPException

from app.database import db
from app.models.run import Run, RunStatus
from app.services.event_bus import utc_now
from app.services.tenancy import require_owner

TERMINAL_STATUSES = {RunStatus.SUCCEEDED, RunStatus.FAILED, RunStatus.CANCELLED}

# 只允许这些列被 update_run 写入，防止执行器误改主键等字段
WRITABLE_FIELDS = {
    "status",
    "outputs_json",
    "state_json",
    "error",
    "token_usage",
    "cost",
    "started_at",
    "finished_at",
}


def row_to_run(row) -> Run:
    keys = row.keys()
    return Run(
        id=row["id"],
        target_type=row["target_type"],
        target_id=row["target_id"],
        target_version=(row["target_version"] or 0) if "target_version" in keys else 0,
        version_mode=(
            row["version_mode"] if "version_mode" in keys and row["version_mode"] else "published"
        ),
        status=RunStatus(row["status"]),
        inputs=orjson.loads(row["inputs_json"]),
        outputs=orjson.loads(row["outputs_json"]) if row["outputs_json"] else None,
        state=orjson.loads(row["state_json"] or "{}"),
        manifest=orjson.loads(row["manifest_json"]) if "manifest_json" in keys and row["manifest_json"] else {},
        error=row["error"],
        token_usage=row["token_usage"],
        cost_estimate=row["cost"],
        started_at=row["started_at"],
        finished_at=row["finished_at"],
        conversation_id=row["conversation_id"],
    )


async def load_run(run_id: str, *, owner_id: str | None = None) -> Run:
    owner = owner_id or require_owner()
    row = await db.fetchone(
        "SELECT * FROM runs WHERE id = ? AND owner_id = ?", (run_id, owner)
    )
    if row is None:
        raise HTTPException(status_code=404, detail=f"运行不存在: {run_id}")
    return row_to_run(row)


async def update_run(run_id: str, *, owner_id: str | None = None, **fields) -> None:
    unknown = set(fields) - WRITABLE_FIELDS
    if unknown:
        raise ValueError(f"不允许写入的列: {sorted(unknown)}")
    if not fields:
        return
    owner = owner_id or require_owner()
    assignments = ", ".join(f"{key} = ?" for key in fields)
    await db.execute(
        f"UPDATE runs SET {assignments} WHERE id = ? AND owner_id = ?",
        [*fields.values(), run_id, owner],
    )


async def fail_stale_runs(reason: str) -> int:
    """服务启动时收尾上一个进程遗留的非终态 run。

    单进程部署下这些任务已经不存在，必须落 failed，否则同会话会永久被判忙；
    多 worker 共享数据库时不能无条件调用，否则会误杀别的 worker 上的活任务。
    """
    row = await db.fetchone(
        "SELECT COUNT(*) AS n FROM runs WHERE status IN ('pending', 'running', 'waiting_human')"
    )
    count = int(row["n"]) if row else 0
    if count:
        await db.execute(
            "UPDATE runs SET status = ?, error = ?, finished_at = ? "
            "WHERE status IN ('pending', 'running', 'waiting_human')",
            (RunStatus.FAILED.value, reason, utc_now()),
        )
    return count


async def max_seq(run_id: str) -> int:
    """已落库的最大事件序号：服务重启后续发事件必须从这里接着走，否则撞主键。"""
    row = await db.fetchone("SELECT MAX(seq) AS m FROM run_events WHERE run_id = ?", (run_id,))
    return int(row["m"]) if row and row["m"] is not None else 0
