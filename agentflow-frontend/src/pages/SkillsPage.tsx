import { useEffect, useMemo, useState } from "react";
import {
  AlertTriangle,
  Check,
  FileText,
  Lock,
  RefreshCw,
  Search,
  Sparkles,
  Trash2,
  Upload,
} from "lucide-react";
import { ApiError } from "@/api/client";
import { skillsApi } from "@/api/resources";
import { SkillUploadDialog } from "@/components/resources/SkillUploadDialog";
import type { Skill, SkillDetail } from "@/types/library";

function formatDate(value: string): string {
  if (!value) return "—";
  const parsed = new Date(value);
  return Number.isNaN(parsed.getTime())
    ? value
    : parsed.toLocaleString("zh-CN", { hour12: false });
}

function formatBytes(bytes: number): string {
  if (bytes < 1024) return `${bytes} B`;
  if (bytes < 1024 * 1024) return `${(bytes / 1024).toFixed(1)} KB`;
  return `${(bytes / 1024 / 1024).toFixed(2)} MB`;
}

function errorMessage(err: unknown, fallback: string): string {
  return err instanceof ApiError ? err.message : err instanceof Error ? err.message : fallback;
}

export function SkillsPage() {
  const [skills, setSkills] = useState<Skill[]>([]);
  const [selectedId, setSelectedId] = useState("");
  const [detail, setDetail] = useState<SkillDetail | null>(null);
  const [form, setForm] = useState({ name: "", description: "", content: "", isPublic: true });
  const [query, setQuery] = useState("");
  const [loading, setLoading] = useState(false);
  const [detailLoading, setDetailLoading] = useState(false);
  const [busy, setBusy] = useState(false);
  const [uploadOpen, setUploadOpen] = useState(false);
  const [selectedFile, setSelectedFile] = useState("SKILL.md");
  const [error, setError] = useState<string | null>(null);
  const [notice, setNotice] = useState<string | null>(null);

  const loadList = async (selectId = selectedId) => {
    setLoading(true);
    setError(null);
    try {
      const list = await skillsApi.list();
      setSkills(list);
      if (selectId && !list.some((item) => item.id === selectId)) {
        setSelectedId("");
        setDetail(null);
      }
    } catch (err) {
      setError(errorMessage(err, "Skill 列表加载失败"));
    } finally {
      setLoading(false);
    }
  };

  useEffect(() => {
    void loadList("");
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  useEffect(() => {
    if (!selectedId) {
      setDetail(null);
      return;
    }
    let alive = true;
    setDetailLoading(true);
    setError(null);
    setNotice(null);
    skillsApi
      .detail(selectedId)
      .then((item) => {
        if (!alive) return;
        setDetail(item);
        setSelectedFile(
          item.files.some((file) => file.path === "SKILL.md")
            ? "SKILL.md"
            : item.files[0]?.path ?? "",
        );
        setForm({
          name: item.name,
          description: item.description,
          content: item.content,
          isPublic: item.isPublic,
        });
      })
      .catch((err) => {
        if (alive) setError(errorMessage(err, "Skill 详情加载失败"));
      })
      .finally(() => {
        if (alive) setDetailLoading(false);
      });
    return () => {
      alive = false;
    };
  }, [selectedId]);

  const filtered = useMemo(() => {
    const needle = query.trim().toLowerCase();
    if (!needle) return skills;
    return skills.filter((item) =>
      `${item.name} ${item.description}`.toLowerCase().includes(needle),
    );
  }, [query, skills]);

  const dirty =
    detail !== null &&
    (form.name !== detail.name ||
      form.description !== detail.description ||
      form.content !== detail.content ||
      form.isPublic !== detail.isPublic);

  const selectedPackageFile =
    detail?.files.find((item) => item.path === selectedFile) ?? null;

  const save = async () => {
    if (!detail) return;
    if (!form.name.trim()) {
      setError("Skill 名称不能为空");
      return;
    }
    if (!form.content.trim()) {
      setError("Skill 内容不能为空");
      return;
    }
    setBusy(true);
    setError(null);
    setNotice(null);
    try {
      const saved = await skillsApi.update(detail.id, {
        name: form.name.trim(),
        description: form.description.trim(),
        content: form.content.trim(),
        isPublic: form.isPublic,
      });
      setDetail({ ...detail, ...saved, content: form.content.trim() });
      setSkills((prev) => prev.map((item) => (item.id === saved.id ? saved : item)));
      setNotice("已保存。挂载了这个 Skill 的 Agent 下次运行会读取最新内容。");
    } catch (err) {
      setError(errorMessage(err, "保存失败"));
    } finally {
      setBusy(false);
    }
  };

  const remove = async () => {
    if (!detail) return;
    if (!window.confirm(`删除 Skill「${detail.name}」？已挂载它的 Agent 运行时将报资源缺失。`)) {
      return;
    }
    setBusy(true);
    setError(null);
    setNotice(null);
    try {
      await skillsApi.remove(detail.id);
      setSelectedId("");
      setDetail(null);
      await loadList("");
    } catch (err) {
      setError(errorMessage(err, "删除失败"));
    } finally {
      setBusy(false);
    }
  };

  return (
    <div className="h-full overflow-y-auto p-6">
      <div className="flex items-start gap-3">
        <div>
          <h1 className="text-[20px] font-semibold">Skill 管理</h1>
          <p className="text-[12px] text-ink-3 mt-1 leading-relaxed">
            平台用户共享 Skill。公共 Skill 所有账号都能查看、挂载和运行，但只有上传者可编辑与删除；
            私有 Skill 仅上传者自己可见。
          </p>
        </div>
        <div className="ml-auto flex items-center gap-2">
          <button className="btn" onClick={() => void loadList()}>
            <RefreshCw size={13} className="inline mr-1 -mt-0.5" />刷新
          </button>
          <button className="btn-primary" onClick={() => setUploadOpen(true)}>
            <Upload size={13} className="inline mr-1 -mt-0.5" />上传 Skill
          </button>
        </div>
      </div>

      {(error || notice) && (
        <div
          className={`mt-3 rounded-sm px-3 py-2 text-[12px] flex items-start gap-2 ${
            error
              ? "border border-danger/30 bg-danger-50 text-danger"
              : "border border-ok/30 bg-ok-50 text-ok"
          }`}
        >
          {error ? <AlertTriangle size={14} className="shrink-0" /> : <Check size={14} className="shrink-0" />}
          <span>{error || notice}</span>
        </div>
      )}

      <div className="grid grid-cols-[minmax(0,0.9fr)_minmax(0,1.3fr)] gap-4 mt-4">
        <section className="card overflow-hidden self-start">
          <div className="flex items-center gap-2 px-4 py-2.5 border-b border-line">
            <Sparkles size={15} className="text-primary" />
            <span className="font-semibold text-[13px]">Skill 列表</span>
            <span className="badge badge-gray">{skills.length}</span>
            {loading && <span className="text-[11px] text-ink-3">加载中…</span>}
          </div>

          <div className="px-3 py-2 border-b border-line">
            <div className="relative">
              <Search size={13} className="absolute left-2.5 top-1/2 -translate-y-1/2 text-ink-3" />
              <input
                className="field !pl-8"
                value={query}
                onChange={(event) => setQuery(event.target.value)}
                placeholder="按名称或描述搜索"
              />
            </div>
          </div>

          {filtered.length === 0 ? (
            <div className="py-16 text-center text-[12px] text-ink-3 leading-relaxed">
              {skills.length === 0 ? (
                <>
                  还没有 Skill<br />
                  <span className="text-[11px]">点右上「上传 Skill」，支持整个 Skill 文件夹或 zip</span>
                </>
              ) : (
                "没有匹配的 Skill"
              )}
            </div>
          ) : (
            <div className="divide-y divide-line max-h-[560px] overflow-y-auto">
              {filtered.map((item) => {
                const active = item.id === selectedId;
                return (
                  <button
                    key={item.id}
                    className={`w-full text-left px-3 py-2.5 transition-colors ${
                      active ? "bg-primary-soft" : "hover:bg-slate-50"
                    }`}
                    onClick={() => setSelectedId(item.id)}
                  >
                    <div className="flex items-center gap-2">
                      <span className="font-medium text-[13px] truncate">{item.name}</span>
                      <span className={`badge ${item.isPublic ? "badge-blue" : "badge-gray"} ml-auto whitespace-nowrap`}>
                        {item.isPublic ? "公共" : "私有"}
                      </span>
                    </div>
                    <div className="flex items-center gap-2 mt-1 text-[11px] text-ink-3">
                      <span>{item.isOwner ? "我上传" : "平台共享"}</span>
                      <span>·</span>
                      <span>{item.contentChars.toLocaleString()} 字</span>
                      <span>·</span>
                      <span>{item.fileCount} 文件 · {formatBytes(item.packageBytes)}</span>
                      <span className="ml-auto whitespace-nowrap">{formatDate(item.updatedAt)}</span>
                    </div>
                    {item.description && (
                      <div className="mt-1 text-[11px] text-ink-2 truncate">{item.description}</div>
                    )}
                  </button>
                );
              })}
            </div>
          )}
        </section>

        <section className="card p-4">
          {detailLoading ? (
            <div className="py-16 text-center text-[12px] text-ink-3">加载 Skill 内容…</div>
          ) : detail ? (
            <div className="space-y-4">
              <div className="flex items-start gap-2">
                <Sparkles size={16} className="text-primary shrink-0 mt-0.5" />
                <div className="min-w-0 flex-1">
                  <div className="flex items-center gap-2 flex-wrap">
                    <span className="font-semibold text-[14px]">{detail.name}</span>
                    <span className={`badge ${detail.isPublic ? "badge-blue" : "badge-gray"}`}>
                      {detail.isPublic ? "公共" : "私有"}
                    </span>
                    <span className="badge badge-gray">{detail.isOwner ? "我上传 · 可编辑" : "平台共享 · 只读"}</span>
                  </div>
                  <div className="text-[11px] text-ink-3 mt-1 font-mono">
                    {detail.id} · 更新于 {formatDate(detail.updatedAt)}
                  </div>
                </div>
                {detail.isOwner && (
                  <button className="btn !text-danger" disabled={busy} onClick={() => void remove()}>
                    <Trash2 size={13} className="inline mr-1 -mt-0.5" />删除
                  </button>
                )}
              </div>

              {!detail.isOwner ? (
                <div className="border border-line rounded-sm bg-slate-50 px-3 py-2 text-[12px] text-ink-2 flex items-start gap-2">
                  <Lock size={14} className="shrink-0 mt-0.5" />
                  <span>这是其他用户上传的公共 Skill，你可以查看、挂载和运行，但不能编辑。</span>
                </div>
              ) : (
                <div className="border border-line rounded-sm bg-slate-50 px-3 py-2 text-[12px] text-ink-2 flex items-start gap-2">
                  <Check size={14} className="shrink-0 mt-0.5 text-ok" />
                  <span>你是上传者，可以修改名称、描述、正文和可见性。公共 Skill 对其他账号只读。</span>
                </div>
              )}

              <div className="grid grid-cols-2 gap-3">
                <label className="block">
                  <span className="block mb-1 text-[12px] text-ink-2">名称</span>
                  <input
                    className="field disabled:bg-slate-100 disabled:text-ink-3"
                    value={form.name}
                    maxLength={64}
                    disabled={!detail.isOwner}
                    onChange={(event) => setForm((prev) => ({ ...prev, name: event.target.value }))}
                  />
                </label>
                <label className="block">
                  <span className="block mb-1 text-[12px] text-ink-2">描述</span>
                  <input
                    className="field disabled:bg-slate-100 disabled:text-ink-3"
                    value={form.description}
                    maxLength={240}
                    disabled={!detail.isOwner}
                    placeholder="一句话说明这个 Skill 解决什么问题"
                    onChange={(event) => setForm((prev) => ({ ...prev, description: event.target.value }))}
                  />
                </label>
              </div>

              <label className="block">
                <span className="block mb-1 text-[12px] text-ink-2">SKILL 正文</span>
                <textarea
                  className="field min-h-[340px] font-mono text-[12px] leading-relaxed disabled:bg-slate-100 disabled:text-ink-2"
                  value={form.content}
                  maxLength={50000}
                  disabled={!detail.isOwner}
                  onChange={(event) => setForm((prev) => ({ ...prev, content: event.target.value }))}
                />
                <div className="flex items-center gap-2 mt-1 text-[11px] text-ink-3">
                  <span>{form.content.length.toLocaleString()} / 50,000 字</span>
                  <span>源文件 {detail.sourceFilename || "—"}</span>
                </div>
              </label>

              <div className="rounded-sm border border-line">
                <div className="flex items-center gap-2 px-3 py-2 border-b border-line bg-slate-50">
                  <FileText size={13} className="text-primary" />
                  <span className="text-[12px] font-medium">Skill 包内文件</span>
                  <span className="badge badge-gray">{detail.fileCount}</span>
                  <span className="ml-auto text-[11px] text-ink-3">{formatBytes(detail.packageBytes)}</span>
                </div>
                <div className="grid grid-cols-[minmax(0,0.9fr)_minmax(0,1.1fr)]">
                  <div className="max-h-[240px] overflow-y-auto border-r border-line py-1">
                    {detail.files.map((item) => (
                      <button
                        key={item.path}
                        className={`w-full text-left px-3 py-1.5 text-[11px] hover:bg-slate-50 ${
                          selectedFile === item.path ? "bg-primary-soft text-primary" : ""
                        }`}
                        onClick={() => setSelectedFile(item.path)}
                      >
                        <div className="flex items-center gap-1.5">
                          <span className="font-mono truncate">{item.path}</span>
                          {!item.isText && (
                            <span className="badge badge-gray !text-[10px]">二进制</span>
                          )}
                        </div>
                        <div className="text-[10px] text-ink-3 mt-0.5">
                          {item.isText && item.content != null
                            ? `${item.content.length.toLocaleString()} 字`
                            : "不可文本预览"}{" "}
                          · {formatBytes(item.sizeBytes)}
                        </div>
                      </button>
                    ))}
                  </div>
                  <div className="p-3 min-w-0">
                    {selectedPackageFile?.path === "SKILL.md" ? (
                      <div className="text-[11px] text-ink-3 leading-relaxed">
                        SKILL.md 的正文在上方编辑区维护。保存时只改写 SKILL.md，包内其他文件保持不变。
                      </div>
                    ) : selectedPackageFile ? (
                      selectedPackageFile.isText && selectedPackageFile.content != null ? (
                        <pre className="max-h-[200px] overflow-auto whitespace-pre-wrap break-all text-[10px] leading-relaxed font-mono text-ink-2">
                          {selectedPackageFile.content}
                        </pre>
                      ) : (
                        <div className="text-[11px] text-ink-3">二进制文件不做文本预览。</div>
                      )
                    ) : (
                      <div className="text-[11px] text-ink-3">选择左侧文件查看内容。</div>
                    )}
                  </div>
                </div>
                <div className="border-t border-line px-3 py-2 text-[10px] text-ink-3 leading-relaxed">
                  运行时只注入 SKILL.md；Agent 需要 references、assets 等文本时，会调用 read_skill_file 按需读取。脚本只读，不执行。
                </div>
              </div>

              <label className="flex items-start gap-2 rounded-sm border border-line px-3 py-2 text-[12px]">
                <input
                  type="checkbox"
                  className="mt-0.5 w-3.5 h-3.5 accent-primary"
                  checked={form.isPublic}
                  disabled={!detail.isOwner}
                  onChange={(event) => setForm((prev) => ({ ...prev, isPublic: event.target.checked }))}
                />
                <span>
                  公共 Skill（其他账号只读可见、可挂载、可运行）
                  <span className="block text-[11px] text-ink-3 mt-0.5">取消勾选后仅自己可见。</span>
                </span>
              </label>

              {detail.isOwner && (
                <div className="flex items-center justify-end gap-2 border-t border-line pt-3">
                  <button
                    className="btn"
                    disabled={!dirty || busy}
                    onClick={() => {
                      setForm({
                        name: detail.name,
                        description: detail.description,
                        content: detail.content,
                        isPublic: detail.isPublic,
                      });
                      setError(null);
                      setNotice(null);
                    }}
                  >
                    重置
                  </button>
                  <button
                    className="btn-primary"
                    disabled={!dirty || busy || !form.name.trim() || !form.content.trim()}
                    onClick={() => void save()}
                  >
                    {busy ? "保存中…" : "保存修改"}
                  </button>
                </div>
              )}
            </div>
          ) : (
            <div className="py-16 text-center text-[12px] text-ink-3 leading-relaxed">
              左侧选一个 Skill 查看说明正文。<br />
              <span className="text-[11px]">公共 Skill 只读；自己上传的可以编辑名称、描述、正文和可见性。</span>
            </div>
          )}
        </section>
      </div>

      <SkillUploadDialog
        open={uploadOpen}
        onClose={() => setUploadOpen(false)}
        onUploaded={(skill) => {
          setSkills((prev) => [skill, ...prev]);
          setSelectedId(skill.id);
          setNotice(`已上传 Skill「${skill.name}」。`);
        }}
      />
    </div>
  );
}
