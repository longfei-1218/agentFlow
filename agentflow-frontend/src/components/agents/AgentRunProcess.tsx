import { useEffect, useMemo, useRef, useState } from "react";
import {
  AlertTriangle,
  Check,
  ChevronDown,
  ChevronRight,
  Circle,
  ListChecks,
  Loader2,
  ShieldCheck,
  Sparkles,
  Wrench,
  X,
} from "lucide-react";
import type { ChatMessage, ChatProcessStep } from "@/api/chat";
import type { RunEvent } from "@/types/run";

type StepStatus = ChatProcessStep["status"];

interface StepView {
  index: number;
  title: string;
  status: StepStatus;
  note?: string;
}

interface ToolView {
  key: string;
  name: string;
  label: string;
  status: "running" | "ok" | "error";
  latencyMs?: number;
  error?: string;
}

interface ProcessView {
  goal: string;
  steps: StepView[];
  tools: ToolView[];
  headline: string;
  activeStep?: StepView;
  completed: number;
  total: number;
  verificationOk?: boolean;
  verificationErrors: string[];
  verificationWarnings: string[];
}

const TOOL_LABELS: Record<string, string> = {
  search_interview_experiences: "检索公开面经",
  "面经检索": "检索公开面经",
  inspect_local_project: "读取项目代码",
  "项目检查": "读取项目代码",
  read_public_repo: "读取 GitHub 仓库",
  "GitHub 仓库读取": "读取 GitHub 仓库",
  render_learning_report: "生成 HTML 报告",
  "学习报告生成": "生成 HTML 报告",
  write_resume_docx: "生成简历文档",
  read_skill_file: "读取 Skill 资料",
  list_skill_files: "浏览 Skill 目录",
};

function text(value: unknown): string {
  return typeof value === "string" ? value.trim() : "";
}

function normalizeStatus(value: unknown): StepStatus {
  return value === "completed" || value === "running" || value === "failed" ? value : "pending";
}

function toolLabel(name: string, alias = ""): string {
  return TOOL_LABELS[name] || TOOL_LABELS[alias] || name || "调用工具";
}

function isTextRendering(event: RunEvent | undefined): boolean {
  return event?.type === "token";
}

function buildProcess(message: ChatMessage, events: RunEvent[]): ProcessView | null {
  const planEvent = [...events].reverse().find((event) => event.type === "plan");
  const planPayload = (planEvent?.payload ?? {}) as Record<string, unknown>;
  const server = message.process;

  const rawPlanSteps = Array.isArray(planPayload.steps)
    ? planPayload.steps.map((item) => text(item)).filter(Boolean)
    : (server?.steps.map((item) => item.title) ?? []);
  if (rawPlanSteps.length === 0 && !server && events.length === 0) return null;

  const baseStates: StepStatus[] = rawPlanSteps.map((_, index) => {
    const state = Array.isArray(planPayload.stepStates) ? planPayload.stepStates[index] : undefined;
    return normalizeStatus(state ?? server?.steps[index]?.status);
  });
  const notes: Record<number, string> = {};
  if (Array.isArray(planPayload.steps)) {
    const rawNotes = planPayload.stepNotes;
    if (rawNotes && typeof rawNotes === "object") {
      for (const [key, value] of Object.entries(rawNotes as Record<string, unknown>)) {
        const index = Number(key) - 1;
        if (index >= 0 && index < rawPlanSteps.length) notes[index] = text(value);
      }
    }
  } else {
    server?.steps.forEach((step, index) => {
      if (step.note) notes[index] = step.note;
    });
  }
  const explicitProgress = events.some((event) => event.type === "plan_step");
  for (const event of events) {
    if (event.type !== "plan_step") continue;
    const step = Number(event.payload?.step) - 1;
    if (step >= 0 && step < baseStates.length) {
      baseStates[step] = normalizeStatus(event.payload?.status);
      const note = text(event.payload?.note);
      if (note) notes[step] = note;
    }
  }

  const tools: ToolView[] = [];
  for (const event of events) {
    if (event.type === "tool_call") {
      const name = text(event.payload?.tool);
      tools.push({
        key: `${event.seq}-${name}`,
        name,
        label: toolLabel(name, text(event.payload?.alias)),
        status: "running",
      });
    }
    if (event.type === "tool_result") {
      const name = text(event.payload?.tool);
      const target = [...tools].reverse().find((item) => item.name === name && item.status === "running");
      if (!target) continue;
      target.status = event.payload?.ok === false ? "error" : "ok";
      target.latencyMs = Number(event.payload?.latencyMs || 0) || undefined;
      target.error = text(event.payload?.error) || undefined;
    }
  }
  if (tools.length === 0 && server?.tools?.length) {
    server.tools.forEach((tool, index) => {
      tools.push({
        key: `server-${index}-${tool.name}`,
        name: tool.name,
        label: toolLabel(tool.name),
        status: tool.status === "error" ? "error" : "ok",
        latencyMs: tool.latencyMs,
        error: tool.error,
      });
    });
  }

  const toolResults = events.filter((event) => event.type === "tool_result").length;
  if (!explicitProgress && !server?.steps?.length && message.status && !["running", "pending", "waiting_human"].includes(message.status)) {
    // 没有模型上报时，按工具完成数做保守兜底，仅用于展示，不改变运行结果。
    const reached = Math.min(toolResults, baseStates.length);
    for (let index = 0; index < baseStates.length; index += 1) {
      if (index < reached) baseStates[index] = "completed";
      else if (index === reached) baseStates[index] = "running";
    }
  }

  const failedSteps = baseStates.filter((state) => state === "failed").length;
  if (message.status === "succeeded" && failedSteps === 0) {
    for (let index = 0; index < baseStates.length; index += 1) {
      baseStates[index] = "completed";
    }
  }
  if (message.status === "failed") {
    for (let index = 0; index < baseStates.length; index += 1) {
      if (baseStates[index] === "running") baseStates[index] = "failed";
    }
  }

  const steps: StepView[] = rawPlanSteps.map((title, index) => ({
    index: index + 1,
    title,
    status: baseStates[index],
    note: notes[index],
  }));
  const activeStep = steps.find((step) => step.status === "running");
  const completed = steps.filter((step) => step.status === "completed").length;
  const failedCount = steps.filter((step) => step.status === "failed").length;
  const latestEvent = events[events.length - 1];
  const lastPhase = [...events].reverse().find((event) => event.type === "agent_phase");
  const lastStepEvent = [...events].reverse().find((event) => event.type === "plan_step");
  const runningTool = [...tools].reverse().find((tool) => tool.status === "running");
  const verificationEvent = [...events].reverse().find((event) => event.type === "verification");
  const verificationPayload = (verificationEvent?.payload ?? {}) as Record<string, unknown>;
  const verificationOk =
    typeof verificationPayload.ok === "boolean"
      ? verificationPayload.ok
      : typeof server?.verification?.ok === "boolean"
        ? server.verification.ok
        : undefined;

  let headline = "";
  if (message.status === "succeeded") {
    headline = failedCount > 0 ? "已完成回答" : "已完成";
  } else if (message.status === "failed") {
    headline = "执行未完成，查看下方错误信息";
  } else if (message.status && !["running", "pending", "waiting_human"].includes(message.status)) {
    headline = "本轮已结束";
  } else if (isTextRendering(latestEvent)) {
    headline = "正在组织回答…";
  } else if (lastStepEvent) {
    const note = text(lastStepEvent.payload?.note);
    headline =
      note ||
      (lastStepEvent.payload?.status === "completed"
        ? `已完成第 ${String(lastStepEvent.payload?.step ?? "")} 步`
        : `正在执行第 ${String(lastStepEvent.payload?.step ?? "")} 步`);
  } else if (runningTool) {
    headline = `正在${runningTool.label}…`;
  } else if (lastPhase) {
    headline = text(lastPhase.payload?.message) || "正在处理任务…";
  } else if (latestEvent?.type === "plan") {
    headline = `已拆成 ${rawPlanSteps.length} 步，准备执行`;
  } else {
    headline = "正在理解你的问题…";
  }

  return {
    goal: text(planPayload.goal) || server?.goal || "",
    steps,
    tools,
    headline,
    activeStep,
    completed,
    total: steps.length,
    verificationOk,
    verificationErrors: Array.isArray(verificationPayload.errors)
      ? verificationPayload.errors.map((item) => text(item)).filter(Boolean)
      : server?.verification?.errors ?? [],
    verificationWarnings: Array.isArray(verificationPayload.warnings)
      ? verificationPayload.warnings.map((item) => text(item)).filter(Boolean)
      : server?.verification?.warnings ?? [],
  };
}

function StepIcon({ status }: { status: StepStatus }) {
  if (status === "completed") {
    return (
      <span className="flex h-5 w-5 flex-shrink-0 items-center justify-center rounded-full bg-emerald-50 text-emerald-600">
        <Check size={12} strokeWidth={2.5} />
      </span>
    );
  }
  if (status === "running") {
    return (
      <span className="flex h-5 w-5 flex-shrink-0 items-center justify-center rounded-full bg-primary/10 text-primary">
        <Loader2 size={12} className="animate-spin" />
      </span>
    );
  }
  if (status === "failed") {
    return (
      <span className="flex h-5 w-5 flex-shrink-0 items-center justify-center rounded-full bg-danger-50 text-danger">
        <X size={12} strokeWidth={2.5} />
      </span>
    );
  }
  return (
    <span className="flex h-5 w-5 flex-shrink-0 items-center justify-center rounded-full bg-slate-100 text-ink-3">
      <Circle size={12} />
    </span>
  );
}

export function AgentRunProcess({ message, events }: { message: ChatMessage; events: RunEvent[] }) {
  const view = useMemo(() => buildProcess(message, events), [message, events]);
  const running = !!message.status && ["pending", "running", "waiting_human"].includes(message.status);
  const [open, setOpen] = useState(running);
  const wasRunning = useRef(running);

  useEffect(() => {
    if (running) setOpen(true);
    else if (wasRunning.current) setOpen(false);
    wasRunning.current = running;
  }, [running]);

  if (!view) return null;

  const activeTool = [...view.tools].reverse().find((tool) => tool.status === "running");
  const showDetails = open;
  const hasStepFailure = view.steps.some((step) => step.status === "failed");
  const headerTone = message.status === "failed"
    ? "border-danger/20 bg-danger-50/80"
    : running
      ? "border-primary/25 bg-primary-soft/60"
      : hasStepFailure || view.verificationOk === false
        ? "border-amber-200 bg-amber-50/70"
        : "border-line bg-slate-50/80";

  return (
    <div className={`mb-2 overflow-hidden rounded-lg border ${headerTone}`}>
      <button
        type="button"
        className="flex w-full items-start gap-2 px-3 py-2 text-left hover:bg-white/40"
        onClick={() => setOpen((value) => !value)}
      >
        <span className="mt-0.5 flex h-6 w-6 flex-shrink-0 items-center justify-center rounded-full bg-white text-primary shadow-sm">
          {running ? <Sparkles size={13} className="animate-pulse" /> : message.status === "failed" || hasStepFailure ? <AlertTriangle size={13} className="text-amber-600" /> : <ListChecks size={13} />}
        </span>
        <span className="min-w-0 flex-1">
          <span className="flex items-center gap-2">
            <span className="line-clamp-2 text-[12px] font-medium leading-snug text-ink">{view.headline}</span>
            {running && <span className="inline-block h-1.5 w-1.5 animate-pulse rounded-full bg-primary" />}
            {view.total > 0 && (
              <span className="ml-auto flex-shrink-0 rounded-full bg-white/80 px-1.5 py-0.5 text-[10px] text-ink-3">
                {view.completed}/{view.total} 步
              </span>
            )}
          </span>
          {(running || view.goal) && (
            <span className="mt-0.5 block truncate text-[10px] text-ink-3">
              {running && activeTool ? `${activeTool.label}执行中` : view.goal || "任务执行过程"}
            </span>
          )}
        </span>
        {showDetails ? <ChevronDown size={13} className="mt-1 text-ink-3" /> : <ChevronRight size={13} className="mt-1 text-ink-3" />}
      </button>

      {showDetails && (
        <div className="border-t border-line/70 bg-white/60 px-3 pb-3 pt-2.5">
          {view.goal && (
            <div className="mb-2 rounded-sm bg-slate-50 px-2.5 py-1.5 text-[10px] leading-relaxed text-ink-2">
              <span className="font-medium text-ink">目标：</span>{view.goal}
            </div>
          )}
          {view.steps.length > 0 && (
            <div className="space-y-1.5">
              {view.steps.map((step) => (
                <div
                  key={`${step.index}-${step.title}`}
                  className={`flex items-start gap-2 rounded-sm px-1 py-1 ${
                    step.status === "running" ? "bg-primary-soft/60" : ""
                  }`}
                >
                  <StepIcon status={step.status} />
                  <div className="min-w-0 flex-1">
                    <div className={`flex items-baseline gap-1.5 text-[11px] ${step.status === "running" ? "font-medium text-ink" : "text-ink-2"}`}>
                      <span className="flex-shrink-0 text-[10px] text-ink-3">{step.index}.</span>
                      <span className="min-w-0">{step.title}</span>
                      {step.status === "running" && <span className="ml-auto flex-shrink-0 text-[10px] text-primary">当前</span>}
                    </div>
                    {step.note && <div className="mt-0.5 line-clamp-2 text-[10px] leading-relaxed text-ink-3">{step.note}</div>}
                  </div>
                </div>
              ))}
            </div>
          )}

          {view.tools.length > 0 && (
            <div className="mt-2.5 border-t border-line/70 pt-2">
              <div className="mb-1.5 flex items-center gap-1 text-[10px] font-medium text-ink-3">
                <Wrench size={11} /> 工具调用
              </div>
              <div className="space-y-1">
                {view.tools.slice(-6).map((tool) => (
                  <div key={tool.key} className="flex items-center gap-2 text-[10px] text-ink-2">
                    <span className={`h-1.5 w-1.5 flex-shrink-0 rounded-full ${tool.status === "running" ? "animate-pulse bg-primary" : tool.status === "error" ? "bg-danger" : "bg-emerald-500"}`} />
                    <span className="min-w-0 flex-1 truncate">{tool.label}</span>
                    <span className={`flex-shrink-0 ${tool.status === "error" ? "text-danger" : "text-ink-3"}`}>
                      {tool.status === "running" ? "进行中" : tool.status === "error" ? "失败" : tool.latencyMs ? `${Math.round(tool.latencyMs)}ms` : "完成"}
                    </span>
                  </div>
                ))}
              </div>
            </div>
          )}

          {view.verificationOk !== undefined && (
            <div className={`mt-2.5 flex items-start gap-1.5 rounded-sm border px-2 py-1.5 text-[10px] ${
              view.verificationOk ? "border-emerald-200 bg-emerald-50 text-emerald-700" : "border-danger/20 bg-danger-50 text-danger"
            }`}>
              {view.verificationOk ? <ShieldCheck size={12} className="mt-0.5 flex-shrink-0" /> : <AlertTriangle size={12} className="mt-0.5 flex-shrink-0" />}
              <span className="min-w-0">
                {view.verificationOk ? "确定性验收通过" : "确定性验收未通过"}
                {(view.verificationErrors.length > 0 || view.verificationWarnings.length > 0) && (
                  <span className="mt-0.5 block text-ink-3">
                    {[...view.verificationErrors, ...view.verificationWarnings].slice(0, 2).join("；")}
                  </span>
                )}
              </span>
            </div>
          )}
        </div>
      )}
    </div>
  );
}
