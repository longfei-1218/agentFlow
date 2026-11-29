"""质量评价 API：指标口径、单轮评测、结果查询、结构化 trace、版本对比与汇总。"""
from fastapi import APIRouter, HTTPException, Query

from app.models.eval import (
    EvalRunRequest,
    EvalSummary,
    EvaluationResult,
    Rubric,
    StructuredTrace,
    VersionEvalReport,
)
from app.models.run import RunStatus
from app.services import eval_repo
from app.services.eval_engine import evaluate_run, rubric
from app.services.event_bus import event_bus
from app.services.run_repo import load_run

router = APIRouter(prefix="/eval", tags=["eval"])


@router.get("/rubric", response_model=Rubric)
async def get_rubric() -> Rubric:
    return rubric()


@router.post("/runs/{run_id}", response_model=EvaluationResult)
async def evaluate(run_id: str, body: EvalRunRequest | None = None) -> EvaluationResult:
    run = await load_run(run_id)
    if run.status in {RunStatus.PENDING, RunStatus.RUNNING, RunStatus.WAITING_HUMAN}:
        raise HTTPException(status_code=409, detail="运行尚未结束，不能评测；请等终态或先取消")
    events = await event_bus.history(run_id)
    result = evaluate_run(run, events)
    if (body.persist if body else True):
        await eval_repo.save_result(result)
    return result


@router.get("/runs/{run_id}", response_model=EvaluationResult)
async def get_run_evaluation(run_id: str) -> EvaluationResult:
    return await eval_repo.require_latest(run_id)


@router.get("/runs/{run_id}/trace", response_model=StructuredTrace)
async def get_run_trace(run_id: str) -> StructuredTrace:
    return (await eval_repo.require_latest(run_id)).trace


@router.get("/results", response_model=list[EvaluationResult])
async def list_evaluations(
    target_type: str | None = Query(default=None, pattern="^(flow|agent)$"),
    target_id: str | None = Query(default=None),
    grade: str | None = Query(default=None, pattern="^[ABCDF]$"),
    limit: int = Query(default=50, ge=1, le=200),
) -> list[EvaluationResult]:
    return await eval_repo.list_results(
        target_type=target_type, target_id=target_id, grade=grade, limit=limit
    )


@router.get("/summary", response_model=EvalSummary)
async def get_summary() -> EvalSummary:
    return await eval_repo.summary()


@router.get("/versions/{target_type}/{target_id}", response_model=VersionEvalReport)
async def get_version_report(
    target_type: str, target_id: str
) -> VersionEvalReport:
    if target_type not in {"flow", "agent"}:
        raise HTTPException(status_code=400, detail="target_type 只能是 flow / agent")
    return await eval_repo.version_report(target_type, target_id)
