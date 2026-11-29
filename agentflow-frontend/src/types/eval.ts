export type MetricGroup = "result" | "trajectory" | "resource" | "system";
export type MetricStatus = "pass" | "warn" | "fail" | "n/a";
export type EvalDimension = "flow" | "agent" | "resource" | "runtime" | "model" | "none";
export type EvalGrade = "A" | "B" | "C" | "D" | "F";

export interface MetricDefinition {
  id: string;
  group: MetricGroup;
  name: string;
  description: string;
  weight: number;
  unit: string;
  threshold: string;
  hardGate: boolean;
}

export interface Rubric {
  version: string;
  description: string;
  metrics: MetricDefinition[];
  gradeBands: Record<string, number>;
  dimensions: { id: EvalDimension; name: string; description: string }[];
}

export interface MetricScore {
  id: string;
  group: MetricGroup;
  name: string;
  score: number;
  weight: number;
  points: number;
  status: MetricStatus;
  detail: string;
}

export interface EvaluationSignal {
  code: string;
  dimension: EvalDimension;
  severity: number;
  message: string;
  evidence: Record<string, unknown>;
}

export interface Attribution {
  primaryDimension: EvalDimension;
  primaryLabel: string;
  confidence: number;
  summary: string;
  dimensions: { id: EvalDimension; weight: number; share: number }[];
  signals: EvaluationSignal[];
}

export interface TraceTimelineItem {
  seq: number;
  endSeq?: number | null;
  at: string;
  type: string;
  category: string;
  nodeId?: string | null;
  title: string;
  summary: string;
  status: string;
  data: Record<string, unknown>;
}

export interface TraceNode {
  nodeId: string;
  status: string;
  startedAt?: string | null;
  endedAt?: string | null;
  durationMs: number;
  tokens: number;
  cost: number;
  toolCalls: number;
  toolFailures: number;
  textChars: number;
  error?: string | null;
}

export interface TraceTool {
  tool: string;
  calls: number;
  successes: number;
  failures: number;
  duplicateCalls: number;
  latencyMs: number;
  resourceId?: string | null;
  alias?: string | null;
}

export interface TraceResource {
  kind: string;
  id: string;
  name: string;
  alias: string;
  fingerprint?: string | null;
  missing: boolean;
  used: boolean;
  calls: number;
  failures: number;
}

export interface TraceArtifact {
  fileName: string;
  bytes: number;
  format: string;
  exists: boolean;
  readable: boolean;
  downloadUrl: string;
}

export interface TraceVersion {
  targetVersion: number;
  versionMode: string;
  configHash: string;
  publishedHash?: string | null;
  codeCommit?: string | null;
  codeBranch?: string | null;
  llm: Record<string, unknown>;
  execution: Record<string, unknown>;
  resources: Record<string, unknown>;
  agentRefs: { nodeId?: string; agentId?: string; name?: string; mode?: string }[];
}

export interface StructuredTrace {
  schemaVersion: number;
  runId: string;
  targetType: "flow" | "agent";
  targetId: string;
  status: string;
  engine: string;
  startedAt?: string | null;
  finishedAt?: string | null;
  durationMs: number;
  input: Record<string, unknown>;
  outputText: string;
  outputKeys: string[];
  error?: string | null;
  version: TraceVersion;
  nodes: TraceNode[];
  tools: TraceTool[];
  resources: TraceResource[];
  artifacts: TraceArtifact[];
  plan: Record<string, unknown>;
  verification: Record<string, unknown>;
  timeline: TraceTimelineItem[];
  eventCount: number;
  tokenEventCount: number;
}

export interface EvaluationResult {
  id: string;
  runId: string;
  targetType: "flow" | "agent";
  targetId: string;
  targetVersion: number;
  versionMode: string;
  configHash: string;
  codeCommit?: string | null;
  rubricVersion: string;
  overallScore: number;
  grade: EvalGrade;
  passed: boolean;
  hardFailures: string[];
  metrics: MetricScore[];
  groups: Record<string, number>;
  attribution: Attribution;
  trace: StructuredTrace;
  createdAt: string;
}

export interface EvalSummary {
  total: number;
  passRate: number;
  avgScore: number;
  grades: Record<string, number>;
  dimensions: Record<string, number>;
  groups: Record<string, number>;
  hardFailures: Record<string, number>;
}

export interface VersionEvalRow {
  version: number;
  versionMode: string;
  configHash: string;
  codeCommit?: string | null;
  runCount: number;
  evaluatedCount: number;
  avgScore: number;
  passRate: number;
  grades: Record<string, number>;
  primaryDimensions: Record<string, number>;
  latestRunAt?: string | null;
  representativeRunId?: string | null;
  resources: Record<string, unknown>;
}

export interface VersionEvalReport {
  targetType: "flow" | "agent";
  targetId: string;
  versions: VersionEvalRow[];
}

export const GROUP_TEXT: Record<MetricGroup, string> = {
  result: "结果",
  trajectory: "轨迹",
  resource: "资源",
  system: "系统",
};

export const DIMENSION_TEXT: Record<EvalDimension, string> = {
  flow: "流程",
  agent: "Agent",
  resource: "资源",
  runtime: "运行时",
  model: "模型",
  none: "无阻断",
};

export const GRADE_BADGE: Record<EvalGrade, string> = {
  A: "badge-green",
  B: "badge-cyan",
  C: "badge-blue",
  D: "badge-orange",
  F: "badge-red",
};
