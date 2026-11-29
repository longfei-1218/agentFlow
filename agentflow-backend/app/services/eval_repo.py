"""评测结果持久化与聚合查询。"""
from __future__ import annotations

import orjson
from fastapi import HTTPException

from app.database import db
from app.models.eval import (
    EvalSummary,
    EvaluationResult,
    VersionEvalReport,
    VersionEvalRow,
)
from app.services.tenancy import require_owner


def _loads(value: str | None, default):
    if not value:
        return default
    try:
        return orjson.loads(value)
    except orjson.JSONDecodeError:
        return default


async def save_result(result: EvaluationResult, *, owner_id: str | None = None) -> None:
    owner = owner_id or require_owner()
    payload = result.model_dump(mode="json")
    await db.execute(
        """
        INSERT INTO eval_results (
            id, owner_id, run_id, target_type, target_id, target_version, version_mode,
            config_hash, code_commit, rubric_version, overall_score, grade, passed,
            hard_failures_json, metrics_json, groups_json, attribution_json, trace_json, created_at
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (
            payload["id"],
            owner,
            payload["run_id"],
            payload["target_type"],
            payload["target_id"],
            payload["target_version"],
            payload["version_mode"],
            payload["config_hash"],
            payload["code_commit"],
            payload["rubric_version"],
            payload["overall_score"],
            payload["grade"],
            1 if payload["passed"] else 0,
            orjson.dumps(payload["hard_failures"]).decode(),
            orjson.dumps(payload["metrics"]).decode(),
            orjson.dumps(payload["groups"]).decode(),
            orjson.dumps(payload["attribution"]).decode(),
            orjson.dumps(payload["trace"]).decode(),
            payload["created_at"],
        ),
    )


def row_to_result(row) -> EvaluationResult:
    return EvaluationResult(
        id=row["id"],
        run_id=row["run_id"],
        target_type=row["target_type"],
        target_id=row["target_id"],
        target_version=row["target_version"] or 0,
        version_mode=row["version_mode"],
        config_hash=row["config_hash"],
        code_commit=row["code_commit"],
        rubric_version=row["rubric_version"],
        overall_score=row["overall_score"],
        grade=row["grade"],
        passed=bool(row["passed"]),
        hard_failures=_loads(row["hard_failures_json"], []),
        metrics=_loads(row["metrics_json"], []),
        groups=_loads(row["groups_json"], {}),
        attribution=_loads(row["attribution_json"], {}),
        trace=_loads(row["trace_json"], {}),
        created_at=row["created_at"],
    )


async def latest_for_run(run_id: str, *, owner_id: str | None = None) -> EvaluationResult | None:
    owner = owner_id or require_owner()
    row = await db.fetchone(
        "SELECT * FROM eval_results WHERE run_id = ? AND owner_id = ? ORDER BY created_at DESC LIMIT 1",
        (run_id, owner),
    )
    return row_to_result(row) if row else None


async def require_latest(run_id: str, *, owner_id: str | None = None) -> EvaluationResult:
    result = await latest_for_run(run_id, owner_id=owner_id)
    if result is None:
        raise HTTPException(status_code=404, detail=f"该运行尚未评测: {run_id}")
    return result


async def list_results(
    *,
    target_type: str | None = None,
    target_id: str | None = None,
    grade: str | None = None,
    limit: int = 50,
    owner_id: str | None = None,
) -> list[EvaluationResult]:
    owner = owner_id or require_owner()
    limit = max(1, min(200, limit))
    clauses = ["owner_id = ?"]
    params: list = [owner]
    if target_type:
        clauses.append("target_type = ?")
        params.append(target_type)
    if target_id:
        clauses.append("target_id = ?")
        params.append(target_id)
    rows = await db.fetchall(
        f"SELECT * FROM eval_results WHERE {' AND '.join(clauses)} ORDER BY created_at DESC",
        tuple(params),
    )
    # 同一 run 允许重复评测；列表与汇总只取最新一条，避免重复计数
    latest: list[EvaluationResult] = []
    seen: set[str] = set()
    for row in rows:
        if row["run_id"] in seen:
            continue
        seen.add(row["run_id"])
        if grade and row["grade"] != grade:
            continue
        latest.append(row_to_result(row))
        if len(latest) >= limit:
            break
    return latest


async def summary(*, owner_id: str | None = None) -> EvalSummary:
    results = await list_results(limit=200, owner_id=owner_id)
    grades = {"A": 0, "B": 0, "C": 0, "D": 0, "F": 0}
    dimensions: dict[str, int] = {}
    hard: dict[str, int] = {}
    groups_total = {"result": 0.0, "trajectory": 0.0, "resource": 0.0, "system": 0.0}
    for result in results:
        grades[result.grade] = grades.get(result.grade, 0) + 1
        primary = result.attribution.primary_dimension
        dimensions[primary] = dimensions.get(primary, 0) + 1
        for code in result.hard_failures:
            hard[code] = hard.get(code, 0) + 1
        for key, value in result.groups.items():
            groups_total[key] = groups_total.get(key, 0.0) + value
    total = len(results)
    groups = {key: round(value / total, 1) if total else 0.0 for key, value in groups_total.items()}
    return EvalSummary(
        total=total,
        pass_rate=round(sum(1 for item in results if item.passed) / total * 100, 1) if total else 0.0,
        avg_score=round(sum(item.overall_score for item in results) / total, 1) if total else 0.0,
        grades=grades,
        dimensions=dimensions,
        groups=groups,
        hard_failures=hard,
    )


async def version_report(
    target_type: str, target_id: str, *, owner_id: str | None = None
) -> VersionEvalReport:
    owner = owner_id or require_owner()
    run_rows = await db.fetchall(
        """
        SELECT id, target_version, version_mode, manifest_json, started_at, finished_at
        FROM runs WHERE owner_id = ? AND target_type = ? AND target_id = ?
        ORDER BY started_at DESC
        """,
        (owner, target_type, target_id),
    )
    result_rows = await db.fetchall(
        """
        SELECT * FROM eval_results WHERE owner_id = ? AND target_type = ? AND target_id = ?
        ORDER BY created_at DESC
        """,
        (owner, target_type, target_id),
    )
    latest_by_run: dict[str, EvaluationResult] = {}
    for row in result_rows:
        if row["run_id"] not in latest_by_run:
            latest_by_run[row["run_id"]] = row_to_result(row)

    buckets: dict[tuple[int, str, str], dict] = {}
    for row in run_rows:
        manifest = _loads(row["manifest_json"], {}) or {}
        key = (
            row["target_version"] or 0,
            row["version_mode"] or "published",
            str(manifest.get("configHash") or ""),
        )
        bucket = buckets.setdefault(
            key,
            {
                "run_count": 0,
                "evaluated_count": 0,
                "scores": [],
                "passed": 0,
                "grades": {},
                "primary": {},
                "latest_run_at": row["finished_at"] or row["started_at"],
                "representative_run_id": row["id"],
                "rep_ts": "",
                "resources": manifest.get("resources") or {},
                "code_commit": (manifest.get("code") or {}).get("commit"),
                "latest_ts": row["started_at"] or "",
            },
        )
        bucket["run_count"] += 1
        result = latest_by_run.get(row["id"])
        if result:
            bucket["evaluated_count"] += 1
            bucket["scores"].append(result.overall_score)
            bucket["passed"] += 1 if result.passed else 0
            bucket["grades"][result.grade] = bucket["grades"].get(result.grade, 0) + 1
            primary = result.attribution.primary_dimension
            bucket["primary"][primary] = bucket["primary"].get(primary, 0) + 1
            if result.code_commit:
                bucket["code_commit"] = result.code_commit
            if result.created_at >= bucket["rep_ts"]:
                bucket["rep_ts"] = result.created_at
                bucket["representative_run_id"] = result.run_id
        timestamp = row["finished_at"] or row["started_at"] or ""
        if timestamp >= bucket["latest_ts"]:
            bucket["latest_ts"] = timestamp
            bucket["latest_run_at"] = timestamp
            if result or not bucket["representative_run_id"]:
                bucket["representative_run_id"] = row["id"]

    versions: list[VersionEvalRow] = []
    for (version, mode, config_hash), bucket in sorted(buckets.items(), key=lambda item: item[0], reverse=True):
        evaluated = bucket["evaluated_count"]
        versions.append(
            VersionEvalRow(
                version=version,
                version_mode=mode,
                config_hash=config_hash,
                code_commit=bucket["code_commit"],
                run_count=bucket["run_count"],
                evaluated_count=evaluated,
                avg_score=round(sum(bucket["scores"]) / evaluated, 1) if evaluated else 0.0,
                pass_rate=round(bucket["passed"] / evaluated * 100, 1) if evaluated else 0.0,
                grades=bucket["grades"],
                primary_dimensions=bucket["primary"],
                latest_run_at=bucket["latest_run_at"],
                representative_run_id=bucket["representative_run_id"],
                resources=bucket["resources"],
            )
        )
    return VersionEvalReport(target_type=target_type, target_id=target_id, versions=versions)
