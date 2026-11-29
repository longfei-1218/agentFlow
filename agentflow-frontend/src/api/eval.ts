import { api } from "./client";
import type {
  EvalGrade,
  EvalSummary,
  EvaluationResult,
  Rubric,
  StructuredTrace,
  VersionEvalReport,
} from "@/types/eval";

export const evalApi = {
  rubric: () => api.get<Rubric>("/eval/rubric").then((r) => r.data),
  evaluate: (runId: string, persist = true) =>
    api.post<EvaluationResult>(`/eval/runs/${runId}`, { persist }).then((r) => r.data),
  getRun: (runId: string) => api.get<EvaluationResult>(`/eval/runs/${runId}`).then((r) => r.data),
  trace: (runId: string) => api.get<StructuredTrace>(`/eval/runs/${runId}/trace`).then((r) => r.data),
  results: (params: { targetType?: string; targetId?: string; grade?: EvalGrade; limit?: number } = {}) =>
    api
      .get<EvaluationResult[]>("/eval/results", {
        params: {
          target_type: params.targetType || undefined,
          target_id: params.targetId || undefined,
          grade: params.grade || undefined,
          limit: params.limit ?? 100,
        },
      })
      .then((r) => r.data),
  summary: () => api.get<EvalSummary>("/eval/summary").then((r) => r.data),
  versions: (targetType: string, targetId: string) =>
    api.get<VersionEvalReport>(`/eval/versions/${targetType}/${targetId}`).then((r) => r.data),
};
