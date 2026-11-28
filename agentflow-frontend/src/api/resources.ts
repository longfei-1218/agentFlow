/** 资源包导入 API。 */
import { api } from "./client";
import type { AgentFile, Skill, SkillDetail } from "../types/library";

export type ResourceImportKind = "mcp_local" | "mcp_remote" | "http_tool";

export interface ResourceImportResult {
  ok: boolean;
  kind: ResourceImportKind;
  status: "installed" | "verified" | "rejected";
  name: string;
  targetId?: string | null;
  packagePath?: string | null;
  tools: Array<Record<string, unknown>>;
  message?: string | null;
  code?: string | null;
  verifiedAt?: string | null;
}

export interface ResourceOverview {
  ownerId: string;
  builtinTools: Array<Record<string, unknown>>;
  tools: Array<Record<string, unknown>>;
  mcpServers: Array<Record<string, unknown>>;
  knowledgeBases: Array<Record<string, unknown>>;
  files: AgentFile[];
  skills: Skill[];
}

export const resourcesApi = {
  overview: () => api.get<ResourceOverview>("/resources").then((r) => r.data),
  importPackage: (kind: ResourceImportKind, file: File) => {
    const form = new FormData();
    form.append("kind", kind);
    form.append("file", file);
    return api
      .post<ResourceImportResult>("/resources/import", form, {
        headers: { "Content-Type": "multipart/form-data" },
        timeout: 120000,
      })
      .then((r) => r.data);
  },
  importManifest: (kind: ResourceImportKind, manifest: string) => {
    const form = new FormData();
    form.append("kind", kind);
    form.append("manifest", manifest);
    return api
      .post<ResourceImportResult>("/resources/import", form, {
        headers: { "Content-Type": "multipart/form-data" },
        timeout: 120000,
      })
      .then((r) => r.data);
  },
};

export const filesApi = {
  list: () => api.get<AgentFile[]>("/files").then((r) => r.data),
  upload: (file: File) => {
    const form = new FormData();
    form.append("file", file);
    return api
      .post<AgentFile>("/files", form, {
        headers: { "Content-Type": "multipart/form-data" },
        timeout: 120000,
      })
      .then((r) => r.data);
  },
  remove: (fileId: string) => api.delete(`/files/${fileId}`),
};

export interface SkillUpdatePayload {
  name: string;
  description: string;
  content: string;
  isPublic: boolean;
}

export const skillsApi = {
  list: () => api.get<Skill[]>("/skills").then((r) => r.data),
  detail: (skillId: string) =>
    api.get<SkillDetail>(`/skills/${skillId}`).then((r) => r.data),
  upload: (
    file: File,
    options: { name?: string; description?: string; isPublic: boolean },
  ) => {
    const form = new FormData();
    form.append("file", file);
    form.append("name", options.name ?? "");
    form.append("description", options.description ?? "");
    form.append("is_public", options.isPublic ? "true" : "false");
    return api
      .post<Skill>("/skills", form, {
        headers: { "Content-Type": "multipart/form-data" },
        timeout: 120000,
      })
      .then((r) => r.data);
  },
  update: (skillId: string, payload: SkillUpdatePayload) =>
    api.put<Skill>(`/skills/${skillId}`, payload).then((r) => r.data),
  remove: (skillId: string) => api.delete(`/skills/${skillId}`),
};
