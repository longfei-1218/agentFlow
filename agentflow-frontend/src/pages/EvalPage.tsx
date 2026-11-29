import { useCallback, useEffect, useMemo, useState } from "react";
import {
  Activity,
  AlertTriangle,
  CheckCircle2,
  GitCompare,
  Play,
  RefreshCw,
  ShieldCheck,
  X,
} from "lucide-react";
import { agentsApi } from "@/api/agents";
import { evalApi } from "@/api/eval";
import { flowsApi } from "@/api/flows";
import { runsApi } from "@/api/runs";
import type { Agent } from "@/types/agent";
import type { Flow } from "@/types/flow";
import {
  DIMENSION_TEXT,
  GRADE_BADGE,
  GROUP_TEXT,
  type EvalDimension,
  type EvalSummary,
  type EvaluationResult,
  type MetricGroup,
  type Rubric,
  type VersionEvalReport,
} from "@/types/eval";
import { STATUS_BADGE, STATUS_TEXT, isTerminal, type Run } from "@/types/run";

const GROUP_ORDER: MetricGroup[] = ["result", "trajectory", "resource", "system"];
const GRADE_ORDER = ["A", "B", "C", "D", "F"] as const;

function timeText(value?: string | null) {
  return value ? new Date(value).toLocaleString("zh-CN", { hour12: false }) : "—";
}

function shortHash(value?: string | null) {
  return value ? value.slice(0, 10) : "—";
}

function scoreColor(score: number) {
  if (score >= 80) return "text-ok";
  if (score >= 70) return "text-info";
  if (score >= 60) return "text-warn";
  return "text-danger";
}

export function EvalPage() {
  const [rubric, setRubric] = useState<Rubric | null>(null);
  const [summary, setSummary] = useState<EvalSummary | null>(null);
  const [results, setResults] = useState<EvaluationResult[]>([]);
  const [runs, setRuns] = useState<Run[]>([]);
  const [agents, setAgents] = useState<Agent[]>([]);
  const [flows, setFlows] = useState<Flow[]>([]);
  const [selected, setSelected] = useState<EvaluationResult | null>(null);
  const [versionReport, setVersionReport] = useState<VersionEvalReport | null>(null);
  const [targetFilter, setTargetFilter] = useState<"" | "agent" | "flow">("");
  const [detailTab, setDetailTab] = useState<"overview" | "trace">("overview");
  const [detailOpen, setDetailOpen] = useState(false);
  const [busyRun, setBusyRun] = useState("");
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState("");

  const load = useCallback(async () => {
    setLoading(true);
    setError("");
    try {
      const [rubricData, summaryData, resultData, runData, agentData, flowData] = await Promise.all([
        evalApi.rubric(),
        evalApi.summary(),
        evalApi.results({ limit: 200 }),
        runsApi.list({ limit: 200 }),
        agentsApi.list(),
        flowsApi.list(),
      ]);
      setRubric(rubricData);
      setSummary(summaryData);
      setResults(resultData);
      setRuns(runData);
      setAgents(agentData);
      setFlows(flowData);
    } catch (cause) {
      setError(cause instanceof Error ? cause.message : "评测数据加载失败");
    } finally {
      setLoading(false);
    }
  }, []);

  useEffect(() => {
    void load();
  }, [load]);

  useEffect(() => {
    if (!selected && results.length > 0) setSelected(results[0]);
  }, [results, selected]);

  useEffect(() => {
    if (!selected) {
      setVersionReport(null);
      return;
    }
    let alive = true;
    void evalApi
      .versions(selected.targetType, selected.targetId)
      .then((report) => {
        if (alive) setVersionReport(report);
      })
      .catch(() => {
        if (alive) setVersionReport(null);
      });
    return () => {
      alive = false;
    };
  }, [selected]);

  useEffect(() => {
    if (!detailOpen) return;
    const onKeyDown = (event: KeyboardEvent) => {
      if (event.key === "Escape") setDetailOpen(false);
    };
    const previousOverflow = document.body.style.overflow;
    document.body.style.overflow = "hidden";
    window.addEventListener("keydown", onKeyDown);
    return () => {
      document.body.style.overflow = previousOverflow;
      window.removeEventListener("keydown", onKeyDown);
    };
  }, [detailOpen]);

  const resultByRun = useMemo(() => {
    const map = new Map<string, EvaluationResult>();
    results.forEach((item) => {
      if (!map.has(item.runId)) map.set(item.runId, item);
    });
    return map;
  }, [results]);

  const targetNames = useMemo(() => {
    const map = new Map<string, string>();
    agents.forEach((agent) => map.set(agent.id, agent.name));
    flows.forEach((flow) => map.set(flow.id, flow.name));
    return map;
  }, [agents, flows]);

  const filteredRuns = useMemo(
    () => (targetFilter ? runs.filter((run) => run.targetType === targetFilter) : runs),
    [runs, targetFilter],
  );

  const evaluate = useCallback(
    async (run: Run) => {
      setBusyRun(run.id);
      setError("");
      try {
        const result = await evalApi.evaluate(run.id);
        setSelected(result);
        setDetailTab("overview");
        setDetailOpen(true);
        await load();
      } catch (cause) {
        setError(cause instanceof Error ? cause.message : "评测失败");
      } finally {
        setBusyRun("");
      }
    },
    [load],
  );

  const openResult = useCallback((result: EvaluationResult) => {
    setSelected(result);
    // 详情以独立弹窗打开，默认展示用户最关心的过程轨迹。
    setDetailTab("trace");
    setDetailOpen(true);
  }, []);

  const openVersion = useCallback(async (runId?: string | null) => {
    if (!runId) return;
    try {
      const result = await evalApi.getRun(runId);
      setSelected(result);
      setDetailTab("trace");
      setDetailOpen(true);
    } catch (cause) {
      setError(cause instanceof Error ? cause.message : "该版本代表运行尚未评测");
    }
  }, []);

  const gradeTotal = useMemo(
    () => GRADE_ORDER.reduce((sum, grade) => sum + (summary?.grades[grade] ?? 0), 0),
    [summary],
  );

  return (
    <div className="h-full overflow-y-auto p-6">
      <div className="flex items-center justify-between mb-4">
        <div>
          <h1 className="text-[20px] font-semibold">评测回归</h1>
          <p className="text-[12px] text-ink-3 mt-1">
            结果 45 / 轨迹 30 / 资源 15 / 系统 10，硬门禁失败直接判 F；版本按 configHash 分开比较。
          </p>
        </div>
        <div className="flex items-center gap-2">
          <span className="badge badge-purple">Rubric {rubric?.version ?? "—"}</span>
          <button className="btn btn-ghost" onClick={() => void load()} disabled={loading}>
            <RefreshCw size={14} className={loading ? "animate-spin" : ""} /> 刷新
          </button>
        </div>
      </div>

      {error ? (
        <div className="card p-3 mb-4 text-[12px] text-danger flex items-center gap-2">
          <AlertTriangle size={14} /> {error}
        </div>
      ) : null}

      <div className="grid grid-cols-4 gap-4 mb-4">
        {[
          { label: "已评测 Run", value: summary?.total ?? 0, suffix: "条", tone: "text-ink" },
          { label: "通过率", value: summary?.passRate ?? 0, suffix: "%", tone: "text-ok" },
          { label: "平均总分", value: summary?.avgScore ?? 0, suffix: "分", tone: "text-info" },
          {
            label: "硬失败",
            value: Object.values(summary?.hardFailures ?? {}).reduce((sum, item) => sum + item, 0),
            suffix: "次",
            tone: "text-danger",
          },
        ].map((item) => (
          <div key={item.label} className="card p-4">
            <div className="text-[12px] text-ink-2 flex items-center gap-2">
              <ShieldCheck size={14} className={item.tone} /> {item.label}
            </div>
            <div className={`text-[24px] font-semibold mt-1 ${item.tone}`}>
              {item.value}
              <span className="text-[12px] text-ink-3 ml-1">{item.suffix}</span>
            </div>
          </div>
        ))}
      </div>

      <div className="grid grid-cols-2 gap-4 mb-4">
        <div className="card p-4">
          <div className="text-[13px] font-semibold mb-3 flex items-center gap-2">
            <Activity size={15} className="text-info" /> Grade 分布
          </div>
          <div className="space-y-2">
            {GRADE_ORDER.map((grade) => {
              const count = summary?.grades[grade] ?? 0;
              const width = gradeTotal ? Math.max(4, (count / gradeTotal) * 100) : 0;
              return (
                <div key={grade} className="flex items-center gap-2 text-[12px]">
                  <span className={`badge ${GRADE_BADGE[grade]} w-8 justify-center`}>{grade}</span>
                  <div className="flex-1 h-3 bg-slate-100 rounded-sm overflow-hidden">
                    <div className="h-full bg-primary/70" style={{ width: `${width}%` }} />
                  </div>
                  <span className="w-8 text-right text-ink-2">{count}</span>
                </div>
              );
            })}
          </div>
        </div>
        <div className="card p-4">
          <div className="text-[13px] font-semibold mb-3 flex items-center gap-2">
            <GitCompare size={15} className="text-violet" /> 分组均分 / 主因分布
          </div>
          <div className="grid grid-cols-4 gap-2 mb-3 text-center">
            {GROUP_ORDER.map((group) => (
              <div key={group} className="rounded-sm border border-line py-2">
                <div className="text-[10px] text-ink-3">{GROUP_TEXT[group]}</div>
                <div className={`text-[17px] font-semibold ${scoreColor(summary?.groups[group] ?? 0)}`}>
                  {(summary?.groups[group] ?? 0).toFixed(1)}
                </div>
              </div>
            ))}
          </div>
          <div className="flex flex-wrap gap-1.5">
            {Object.entries(summary?.dimensions ?? {}).length === 0 ? (
              <span className="text-[11px] text-ink-3">暂无归因数据</span>
            ) : (
              Object.entries(summary?.dimensions ?? {}).map(([dimension, count]) => (
                <span key={dimension} className="chip">
                  {DIMENSION_TEXT[dimension as EvalDimension] ?? dimension} {count}
                </span>
              ))
            )}
          </div>
        </div>
      </div>

      <div className="card overflow-hidden mb-4">
        <div className="px-4 py-3 border-b border-line flex items-center gap-3">
          <div className="text-[13px] font-semibold">运行与评测</div>
          <div className="flex gap-1">
            {[
              { label: "全部", value: "" as const },
              { label: "Agent", value: "agent" as const },
              { label: "Flow", value: "flow" as const },
            ].map((item) => (
              <button
                key={item.value}
                className={`px-2.5 py-1 rounded-sm text-[11px] ${
                  targetFilter === item.value ? "bg-primary text-white" : "bg-slate-50 text-ink-2"
                }`}
                onClick={() => setTargetFilter(item.value)}
              >
                {item.label}
              </button>
            ))}
          </div>
          <span className="ml-auto chip">共 {filteredRuns.length} 条</span>
        </div>
        <table className="w-full text-[12px]">
          <thead className="bg-slate-50 text-ink-3">
            <tr>
              {["Run", "目标", "版本", "状态", "总分 / Grade", "主因", "评测时间", "操作"].map((head) => (
                <th key={head} className="text-left px-3 py-2.5 font-medium">{head}</th>
              ))}
            </tr>
          </thead>
          <tbody>
            {filteredRuns.length === 0 ? (
              <tr>
                <td colSpan={8} className="px-3 py-10 text-center text-ink-3">
                  暂无运行。先发起一次 Flow / Agent 运行，再回来评测。
                </td>
              </tr>
            ) : (
              filteredRuns.map((run) => {
                const result = resultByRun.get(run.id);
                const terminal = isTerminal(run.status);
                return (
                  <tr key={run.id} className="border-t border-line hover:bg-slate-50">
                    <td className="px-3 py-2.5 font-mono text-info">{run.id}</td>
                    <td className="px-3 py-2.5 max-w-[190px]">
                      <div className="truncate">{targetNames.get(run.targetId) ?? run.targetId}</div>
                      <div className="text-[10px] text-ink-3 font-mono truncate">{run.targetId}</div>
                    </td>
                    <td className="px-3 py-2.5">
                      <span className={`badge ${run.targetType === "flow" ? "badge-blue" : "badge-cyan"}`}>
                        {run.targetType} v{run.targetVersion}
                      </span>
                      {run.versionMode === "draft" && <span className="badge badge-orange ml-1">草稿</span>}
                    </td>
                    <td className="px-3 py-2.5">
                      <span className={`badge ${STATUS_BADGE[run.status]}`}>{STATUS_TEXT[run.status]}</span>
                    </td>
                    <td className="px-3 py-2.5">
                      {result ? (
                        <span className="flex items-center gap-2">
                          <b className={scoreColor(result.overallScore)}>{result.overallScore}</b>
                          <span className={`badge ${GRADE_BADGE[result.grade]}`}>{result.grade}</span>
                        </span>
                      ) : (
                        <span className="text-ink-3">未评测</span>
                      )}
                    </td>
                    <td className="px-3 py-2.5 text-ink-2">
                      {result ? (
                        <span className="chip">
                          {result.attribution.primaryLabel}
                          {result.attribution.primaryDimension !== "none"
                            ? ` ${Math.round(result.attribution.confidence * 100)}%`
                            : ""}
                        </span>
                      ) : (
                        "—"
                      )}
                    </td>
                    <td className="px-3 py-2.5 text-[11px] text-ink-3">
                      {result ? timeText(result.createdAt) : "—"}
                    </td>
                    <td className="px-3 py-2.5">
                      <div className="flex gap-2 whitespace-nowrap">
                        {terminal ? (
                          <button
                            className="text-primary hover:underline flex items-center gap-1"
                            disabled={busyRun === run.id}
                            onClick={() => void evaluate(run)}
                          >
                            <Play size={12} />
                            {busyRun === run.id ? "评测中" : result ? "重新评价" : "评价"}
                          </button>
                        ) : (
                          <span className="text-ink-3">运行中</span>
                        )}
                        {result ? (
                          <button className="text-violet hover:underline" onClick={() => void openResult(result)}>
                            详情
                          </button>
                        ) : null}
                      </div>
                    </td>
                  </tr>
                );
              })
            )}
          </tbody>
        </table>
      </div>

      {detailOpen && selected ? (
        <div
          className="fixed inset-0 z-[60] flex items-start justify-center bg-ink/40 p-3 sm:p-6"
          onMouseDown={(event) => {
            if (event.target === event.currentTarget) setDetailOpen(false);
          }}
        >
          <div
            role="dialog"
            aria-modal="true"
            aria-label="评测详情"
            className="card w-full max-w-[1120px] max-h-[calc(100vh-1.5rem)] sm:max-h-[calc(100vh-3rem)] flex flex-col overflow-hidden shadow-2xl"
          >
          <div className="px-4 py-3 border-b border-line flex items-start justify-between gap-3 bg-white shrink-0">
            <div>
              <div className="flex items-center gap-2">
                <span className="font-semibold text-[14px]">评测详情</span>
                <span className={`badge ${GRADE_BADGE[selected.grade]}`}>{selected.grade}</span>
                <span className={`text-[18px] font-semibold ${scoreColor(selected.overallScore)}`}>
                  {selected.overallScore}
                </span>
                <span className={`badge ${selected.passed ? "badge-green" : "badge-red"}`}>
                  {selected.passed ? "通过" : "未通过"}
                </span>
              </div>
              <div className="text-[11px] text-ink-3 font-mono mt-1">
                {selected.runId} · {selected.targetType} {selected.targetId} v{selected.targetVersion} · Rubric{" "}
                {selected.rubricVersion}
              </div>
            </div>
            <div className="flex items-center gap-2">
              <div className="flex gap-1">
                {[
                  { label: "指标与归因", value: "overview" as const },
                  { label: "结构化 Trace", value: "trace" as const },
                ].map((tab) => (
                  <button
                    key={tab.value}
                    className={`px-2.5 py-1 rounded-sm text-[11px] ${
                      detailTab === tab.value ? "bg-ink text-white" : "bg-slate-50 text-ink-2"
                    }`}
                    onClick={() => setDetailTab(tab.value)}
                  >
                    {tab.label}
                  </button>
                ))}
              </div>
              <button
                aria-label="关闭详情"
                className="p-1.5 rounded-sm bg-slate-50 text-ink-2 hover:text-ink hover:bg-slate-100"
                onClick={() => setDetailOpen(false)}
              >
                <X size={16} />
              </button>
            </div>
          </div>
          <div className="p-4 overflow-y-auto">

          {selected.hardFailures.length > 0 ? (
            <div className="mb-3 rounded-sm border border-danger/30 bg-danger/5 px-3 py-2 text-[11px] text-danger flex flex-wrap gap-2">
              <AlertTriangle size={13} />
              硬失败：{selected.hardFailures.join(" / ")}
            </div>
          ) : null}

          {detailTab === "overview" ? (
            <div className="space-y-4">
              <div className="grid grid-cols-4 gap-2">
                {GROUP_ORDER.map((group) => (
                  <div key={group} className="rounded-sm border border-line p-2.5">
                    <div className="flex items-center justify-between text-[11px] text-ink-3">
                      <span>{GROUP_TEXT[group]}</span>
                      <span>{selected.metrics.filter((item) => item.group === group).reduce((sum, item) => sum + item.weight, 0)} 分</span>
                    </div>
                    <div className={`text-[20px] font-semibold ${scoreColor(selected.groups[group] ?? 0)}`}>
                      {(selected.groups[group] ?? 0).toFixed(1)}
                    </div>
                  </div>
                ))}
              </div>

              <div>
                <div className="text-[12px] font-semibold mb-2">指标明细</div>
                <div className="overflow-hidden border border-line rounded-sm">
                  <table className="w-full text-[11px]">
                    <thead className="bg-slate-50 text-ink-3">
                      <tr>
                        {["指标", "组", "得分", "权重", "加权", "状态", "证据"].map((head) => (
                          <th key={head} className="text-left px-2.5 py-2 font-medium">{head}</th>
                        ))}
                      </tr>
                    </thead>
                    <tbody>
                      {selected.metrics.map((metric) => (
                        <tr key={metric.id} className="border-t border-line">
                          <td className="px-2.5 py-2">
                            <div>{metric.name}</div>
                            <div className="text-[10px] text-ink-3 font-mono">{metric.id}</div>
                          </td>
                          <td className="px-2.5 py-2 text-ink-2">{GROUP_TEXT[metric.group]}</td>
                          <td className={`px-2.5 py-2 font-semibold ${scoreColor(metric.score * 100)}`}>
                            {(metric.score * 100).toFixed(0)}
                          </td>
                          <td className="px-2.5 py-2 text-ink-2">{metric.weight}</td>
                          <td className="px-2.5 py-2">{metric.points}</td>
                          <td className="px-2.5 py-2">
                            <span
                              className={`badge ${
                                metric.status === "pass"
                                  ? "badge-green"
                                  : metric.status === "warn"
                                    ? "badge-orange"
                                    : "badge-red"
                              }`}
                            >
                              {metric.status}
                            </span>
                          </td>
                          <td className="px-2.5 py-2 text-ink-3 max-w-[220px] truncate" title={metric.detail}>
                            {metric.detail || "—"}
                          </td>
                        </tr>
                      ))}
                    </tbody>
                  </table>
                </div>
              </div>

              <div className="grid grid-cols-2 gap-4">
                <div>
                  <div className="text-[12px] font-semibold mb-1">主因归因</div>
                  <div className="text-[11px] text-ink-2 mb-2">
                    {selected.attribution.primaryLabel}
                    {selected.attribution.primaryDimension !== "none"
                      ? ` · 置信度 ${Math.round(selected.attribution.confidence * 100)}%`
                      : ""}
                  </div>
                  <div className="space-y-1.5">
                    {selected.attribution.signals.length === 0 ? (
                      <div className="text-[11px] text-ok flex items-center gap-1">
                        <CheckCircle2 size={12} /> 未发现阻断信号
                      </div>
                    ) : (
                      selected.attribution.signals.map((signal, index) => (
                        <div key={`${signal.code}-${index}`} className="rounded-sm bg-slate-50 px-2.5 py-1.5 text-[11px]">
                          <span className="badge badge-gray mr-1">{signal.code}</span>
                          <span className="text-ink-2">{signal.message}</span>
                        </div>
                      ))
                    )}
                  </div>
                </div>
                <div>
                  <div className="text-[12px] font-semibold mb-1">版本清单</div>
                  <div className="text-[11px] space-y-1 text-ink-2">
                    <div>configHash <span className="font-mono text-ink">{shortHash(selected.trace.version.configHash)}</span></div>
                    <div>publishedHash <span className="font-mono text-ink">{shortHash(selected.trace.version.publishedHash)}</span></div>
                    <div>code commit <span className="font-mono text-ink">{selected.trace.version.codeCommit ?? "—"}</span></div>
                    <div>mode <span className="badge badge-gray">{selected.versionMode}</span></div>
                    <div>
                      execution{" "}
                      <span className="font-mono text-ink">
                        {JSON.stringify(selected.trace.version.execution).slice(0, 120)}
                      </span>
                    </div>
                    <div>
                      model{" "}
                      <span className="font-mono text-ink">
                        {String(selected.trace.version.llm.model ?? "—")} / T{String(selected.trace.version.llm.temperature ?? "—")}
                      </span>
                    </div>
                  </div>
                </div>
              </div>

              <div>
                <div className="text-[12px] font-semibold mb-2">资源与产物</div>
                <div className="grid grid-cols-2 gap-3">
                  <div className="border border-line rounded-sm overflow-hidden">
                    <table className="w-full text-[11px]">
                      <thead className="bg-slate-50 text-ink-3">
                        <tr>
                          {["资源", "类型", "状态", "调用"].map((head) => (
                            <th key={head} className="text-left px-2 py-1.5 font-medium">{head}</th>
                          ))}
                        </tr>
                      </thead>
                      <tbody>
                        {selected.trace.resources.length === 0 ? (
                          <tr><td colSpan={4} className="px-2 py-4 text-center text-ink-3">无声明资源</td></tr>
                        ) : (
                          selected.trace.resources.map((resource) => (
                            <tr key={`${resource.kind}-${resource.id}`} className="border-t border-line">
                              <td className="px-2 py-1.5">
                                <div>{resource.name || resource.alias || resource.id}</div>
                                <div className="text-[10px] text-ink-3 font-mono">{shortHash(resource.fingerprint)}</div>
                              </td>
                              <td className="px-2 py-1.5 text-ink-2">{resource.kind}</td>
                              <td className="px-2 py-1.5">
                                <span className={`badge ${resource.missing ? "badge-red" : resource.used ? "badge-green" : "badge-gray"}`}>
                                  {resource.missing ? "缺失" : resource.used ? "已用" : "未用"}
                                </span>
                              </td>
                              <td className="px-2 py-1.5">{resource.calls}{resource.failures ? ` / 失败 ${resource.failures}` : ""}</td>
                            </tr>
                          ))
                        )}
                      </tbody>
                    </table>
                  </div>
                  <div className="border border-line rounded-sm overflow-hidden">
                    <table className="w-full text-[11px]">
                      <thead className="bg-slate-50 text-ink-3">
                        <tr>
                          {["产物", "大小", "格式", "可读"].map((head) => (
                            <th key={head} className="text-left px-2 py-1.5 font-medium">{head}</th>
                          ))}
                        </tr>
                      </thead>
                      <tbody>
                        {selected.trace.artifacts.length === 0 ? (
                          <tr><td colSpan={4} className="px-2 py-4 text-center text-ink-3">无产物</td></tr>
                        ) : (
                          selected.trace.artifacts.map((artifact) => (
                            <tr key={artifact.fileName} className="border-t border-line">
                              <td className="px-2 py-1.5 font-mono">{artifact.fileName}</td>
                              <td className="px-2 py-1.5">{artifact.bytes}</td>
                              <td className="px-2 py-1.5 text-ink-2">{artifact.format || "—"}</td>
                              <td className="px-2 py-1.5">
                                <span className={`badge ${artifact.exists && artifact.readable ? "badge-green" : "badge-red"}`}>
                                  {artifact.exists ? (artifact.readable ? "可读" : "不可读") : "不存在"}
                                </span>
                              </td>
                            </tr>
                          ))
                        )}
                      </tbody>
                    </table>
                  </div>
                </div>
              </div>
            </div>
          ) : (
            <div>
              <div className="mb-3 rounded-sm border border-line bg-slate-50/60 p-3">
                <div className="flex items-center justify-between mb-2">
                  <div className="flex items-center gap-1.5 text-[12px] font-semibold">
                    <Activity size={13} className="text-violet" /> 轨迹评价
                  </div>
                  <span className="text-[11px] text-ink-3">
                    轨迹得分{" "}
                    <b className={`text-[14px] ${scoreColor(selected.groups.trajectory ?? 0)}`}>
                      {(selected.groups.trajectory ?? 0).toFixed(1)}
                    </b>
                  </span>
                </div>
                <div className="grid grid-cols-2 xl:grid-cols-5 gap-2">
                  {selected.metrics
                    .filter((metric) => metric.group === "trajectory")
                    .map((metric) => (
                      <div key={metric.id} className="rounded-sm border border-line bg-white px-2.5 py-2">
                        <div className="flex items-center justify-between gap-1">
                          <span className="text-[11px] font-medium truncate" title={metric.name}>
                            {metric.name}
                          </span>
                          <span
                            className={`badge ${
                              metric.status === "pass"
                                ? "badge-green"
                                : metric.status === "warn"
                                  ? "badge-orange"
                                  : "badge-red"
                            }`}
                          >
                            {metric.status}
                          </span>
                        </div>
                        <div className={`text-[16px] font-semibold mt-1 ${scoreColor(metric.score * 100)}`}>
                          {(metric.score * 100).toFixed(0)}
                        </div>
                        <div className="text-[10px] text-ink-3 truncate" title={metric.detail}>
                          {metric.detail || "—"}
                        </div>
                      </div>
                    ))}
                </div>
              </div>
              <div className="text-[12px] font-semibold mb-2">过程时间线</div>
              <div className="flex flex-wrap gap-2 text-[11px] text-ink-3 mb-2">
                <span className="chip">事件 {selected.trace.eventCount}</span>
                <span className="chip">token 合并 {selected.trace.tokenEventCount} 条</span>
                <span className="chip">节点 {selected.trace.nodes.length}</span>
                <span className="chip">工具 {selected.trace.tools.length}</span>
                <span className="chip">耗时 {selected.trace.durationMs} ms</span>
              </div>
              <div className="max-h-[420px] overflow-y-auto border border-line rounded-sm">
                {selected.trace.timeline.length === 0 ? (
                  <div className="p-6 text-center text-[12px] text-ink-3">该 run 没有可读事件</div>
                ) : (
                  selected.trace.timeline.map((item) => (
                    <div key={`${item.seq}-${item.type}`} className="px-3 py-2 border-b border-line last:border-b-0">
                      <div className="flex items-center gap-2 text-[11px]">
                        <span className="font-mono text-ink-3 w-14">#{item.seq}{item.endSeq ? `-${item.endSeq}` : ""}</span>
                        <span className="badge badge-gray">{item.category}</span>
                        <span className="font-medium">{item.title}</span>
                        {item.nodeId ? <span className="text-ink-3">@{item.nodeId}</span> : null}
                        {item.status ? (
                          <span className={`badge ${item.status === "error" ? "badge-red" : item.status === "ok" ? "badge-green" : "badge-gray"}`}>
                            {item.status}
                          </span>
                        ) : null}
                        <span className="ml-auto text-ink-3">{new Date(item.at).toLocaleTimeString("zh-CN", { hour12: false })}</span>
                      </div>
                      {item.summary ? (
                        <div className="text-[11px] text-ink-2 mt-1 whitespace-pre-wrap break-words">{item.summary}</div>
                      ) : null}
                    </div>
                  ))
                )}
              </div>
            </div>
          )}
          </div>
          </div>
        </div>
      ) : null}

      {versionReport && versionReport.versions.length > 0 ? (
        <div className="card overflow-hidden mb-4">
          <div className="px-4 py-3 border-b border-line text-[13px] font-semibold flex items-center gap-2">
            <GitCompare size={15} className="text-violet" /> 版本对比 · {targetNames.get(versionReport.targetId) ?? versionReport.targetId}
          </div>
          <table className="w-full text-[12px]">
            <thead className="bg-slate-50 text-ink-3">
              <tr>
                {["版本", "configHash", "Commit", "Run / 已评测", "均分", "通过率", "Grade", "主因", "资源", "操作"].map((head) => (
                  <th key={head} className="text-left px-3 py-2.5 font-medium">{head}</th>
                ))}
              </tr>
            </thead>
            <tbody>
              {versionReport.versions.map((row) => (
                <tr key={`${row.version}-${row.versionMode}-${row.configHash}`} className="border-t border-line">
                  <td className="px-3 py-2.5">
                    <span className="badge badge-blue">v{row.version}</span>
                    {row.versionMode === "draft" && <span className="badge badge-orange ml-1">草稿</span>}
                  </td>
                  <td className="px-3 py-2.5 font-mono text-ink-2">{shortHash(row.configHash)}</td>
                  <td className="px-3 py-2.5 font-mono text-ink-2">{row.codeCommit ?? "—"}</td>
                  <td className="px-3 py-2.5">{row.runCount} / {row.evaluatedCount}</td>
                  <td className={`px-3 py-2.5 font-semibold ${scoreColor(row.avgScore)}`}>{row.avgScore.toFixed(1)}</td>
                  <td className="px-3 py-2.5">{row.passRate.toFixed(1)}%</td>
                  <td className="px-3 py-2.5">
                    {GRADE_ORDER.filter((grade) => row.grades[grade]).map((grade) => (
                      <span key={grade} className={`badge ${GRADE_BADGE[grade]} mr-1`}>{grade} {row.grades[grade]}</span>
                    ))}
                  </td>
                  <td className="px-3 py-2.5">
                    {Object.entries(row.primaryDimensions).map(([dimension, count]) => (
                      <span key={dimension} className="chip mr-1">
                        {DIMENSION_TEXT[dimension as EvalDimension] ?? dimension} {count}
                      </span>
                    ))}
                  </td>
                  <td className="px-3 py-2.5">
                    <span className="chip">{(Object.values(row.resources).flat() as unknown[]).length} 项</span>
                  </td>
                  <td className="px-3 py-2.5">
                    {row.representativeRunId && row.evaluatedCount > 0 ? (
                      <button className="text-primary hover:underline" onClick={() => void openVersion(row.representativeRunId)}>
                        查看 Trace
                      </button>
                    ) : (
                      <span className="text-ink-3">—</span>
                    )}
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      ) : null}

      {rubric ? (
        <div className="card p-4">
          <div className="text-[13px] font-semibold mb-2">当前口径 · {rubric.version}</div>
          <div className="text-[11px] text-ink-3 mb-3">{rubric.description}</div>
          <div className="grid grid-cols-4 gap-2">
            {GROUP_ORDER.map((group) => (
              <div key={group} className="rounded-sm border border-line p-2.5">
                <div className="text-[11px] text-ink-3 mb-1">{GROUP_TEXT[group]}</div>
                {rubric.metrics
                  .filter((metric) => metric.group === group)
                  .map((metric) => (
                    <div key={metric.id} className="flex items-center justify-between text-[11px] py-0.5">
                      <span className="truncate text-ink-2" title={metric.description}>{metric.name}</span>
                      <span className="font-mono text-ink-3">{metric.weight}</span>
                    </div>
                  ))}
              </div>
            ))}
          </div>
        </div>
      ) : null}
    </div>
  );
}
