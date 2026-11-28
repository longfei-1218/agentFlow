import { useEffect, useState, type FormEvent } from "react";
import { AlertTriangle, Sparkles, Upload, X } from "lucide-react";
import { ApiError } from "@/api/client";
import { skillsApi } from "@/api/resources";
import type { Skill } from "@/types/library";

const ACCEPT = ".md,.markdown,.txt,.zip";

export function SkillUploadDialog({
  open,
  onClose,
  onUploaded,
}: {
  open: boolean;
  onClose: () => void;
  onUploaded: (skill: Skill) => void;
}) {
  const [file, setFile] = useState<File | null>(null);
  const [name, setName] = useState("");
  const [description, setDescription] = useState("");
  const [isPublic, setIsPublic] = useState(true);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    if (!open) return;
    setFile(null);
    setName("");
    setDescription("");
    setIsPublic(true);
    setBusy(false);
    setError(null);
  }, [open]);

  useEffect(() => {
    if (!open) return;
    const onKey = (event: KeyboardEvent) => {
      if (event.key === "Escape" && !busy) onClose();
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [open, busy, onClose]);

  if (!open) return null;

  const submit = async (event: FormEvent) => {
    event.preventDefault();
    if (!file) {
      setError("请选择 SKILL.md 或包含 SKILL.md 的 zip 包");
      return;
    }
    setBusy(true);
    setError(null);
    try {
      const uploaded = await skillsApi.upload(file, {
        name: name.trim(),
        description: description.trim(),
        isPublic,
      });
      onUploaded(uploaded);
      onClose();
    } catch (err) {
      setError(err instanceof ApiError ? err.message : err instanceof Error ? err.message : "上传失败");
    } finally {
      setBusy(false);
    }
  };

  return (
    <div
      className="fixed inset-0 z-50 flex items-center justify-center bg-black/30"
      onClick={() => {
        if (!busy) onClose();
      }}
    >
      <div className="card w-[460px] p-5" onClick={(event) => event.stopPropagation()}>
        <div className="flex items-center justify-between mb-1">
          <div className="flex items-center gap-2 text-[15px] font-semibold">
            <Sparkles size={16} />
            上传 Skill
          </div>
          <button className="text-ink-3 hover:text-ink" onClick={onClose} disabled={busy}>
            <X size={16} />
          </button>
        </div>
        <div className="text-[11px] text-ink-3 mb-4 leading-relaxed">
          上传单个 SKILL.md，或包含 SKILL.md 的 zip。zip 只读取说明文本，不执行包内脚本。
          公共 Skill 所有账号都能挂载；私有 Skill 只有自己可见。
        </div>

        <form onSubmit={(event) => void submit(event)} className="space-y-3">
          <label className="block">
            <span className="block mb-1 text-[12px] text-ink-2">Skill 文件</span>
            <input
              type="file"
              accept={ACCEPT}
              className="field !py-2 file:mr-3 file:rounded-sm file:border-0 file:bg-slate-100 file:px-2 file:py-1 file:text-[12px]"
              onChange={(event) => {
                setFile(event.target.files?.[0] ?? null);
                setError(null);
              }}
            />
          </label>

          <label className="block">
            <span className="block mb-1 text-[12px] text-ink-2">名称（可选）</span>
            <input
              className="field"
              value={name}
              maxLength={64}
              placeholder="留空则从 frontmatter 或文件名提取"
              onChange={(event) => setName(event.target.value)}
            />
          </label>

          <label className="block">
            <span className="block mb-1 text-[12px] text-ink-2">描述（可选）</span>
            <input
              className="field"
              value={description}
              maxLength={240}
              placeholder="一句话说明这个 Skill 解决什么问题"
              onChange={(event) => setDescription(event.target.value)}
            />
          </label>

          <label className="flex items-start gap-2 rounded-sm border border-line bg-slate-50 px-3 py-2 text-[12px]">
            <input
              type="checkbox"
              className="mt-0.5 w-3.5 h-3.5 accent-primary"
              checked={isPublic}
              onChange={(event) => setIsPublic(event.target.checked)}
            />
            <span>
              公共 Skill
              <span className="block text-[11px] text-ink-3 mt-0.5">
                公共 Skill 对所有账号只读可见、可挂载、可运行，但只有创建者能编辑或删除。
              </span>
            </span>
          </label>

          {error && (
            <div className="flex items-start gap-2 rounded-sm border border-danger/30 bg-danger-50 px-3 py-2 text-[12px] text-danger">
              <AlertTriangle size={14} className="shrink-0" />
              <span className="break-all">{error}</span>
            </div>
          )}

          <div className="flex items-center justify-end gap-2 pt-1">
            <button className="btn" type="button" onClick={onClose} disabled={busy}>
              取消
            </button>
            <button className="btn-primary" type="submit" disabled={busy || !file}>
              <Upload size={13} className="inline mr-1 -mt-0.5" />
              {busy ? "上传中…" : "上传 Skill"}
            </button>
          </div>
        </form>
      </div>
    </div>
  );
}
