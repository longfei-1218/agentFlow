import { useEffect, useRef, useState, type FormEvent, type InputHTMLAttributes } from "react";
import JSZip from "jszip";
import { AlertTriangle, FolderOpen, Sparkles, Upload, X } from "lucide-react";
import { ApiError } from "@/api/client";
import { skillsApi } from "@/api/resources";
import type { Skill } from "@/types/library";

const FILE_ACCEPT = ".zip,.skill,.md,.markdown,.txt";
const FOLDER_ATTRS = { webkitdirectory: "", directory: "" } as unknown as InputHTMLAttributes<HTMLInputElement>;
const SKIP_PARTS = new Set([".git", "__MACOSX", ".DS_Store", "Thumbs.db"]);

function isSkipped(path: string): boolean {
  return path.split("/").some((part) => SKIP_PARTS.has(part));
}

function formatBytes(bytes: number): string {
  if (bytes < 1024) return `${bytes} B`;
  if (bytes < 1024 * 1024) return `${(bytes / 1024).toFixed(1)} KB`;
  return `${(bytes / 1024 / 1024).toFixed(2)} MB`;
}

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
  const [folderName, setFolderName] = useState("");
  const [fileCount, setFileCount] = useState(0);
  const [error, setError] = useState<string | null>(null);
  const folderRef = useRef<HTMLInputElement>(null);
  const fileRef = useRef<HTMLInputElement>(null);

  useEffect(() => {
    if (!open) return;
    setFile(null);
    setName("");
    setDescription("");
    setIsPublic(true);
    setBusy(false);
    setFolderName("");
    setFileCount(0);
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

  const selectFolder = async (selected: FileList | null) => {
    const all = Array.from(selected ?? []);
    if (!all.length) return;
    setError(null);
    setFile(null);
    setFileCount(0);
    setBusy(true);
    try {
      const paths = all.map((item) => (item.webkitRelativePath || item.name).replace(/\\/g, "/"));
      const root = paths[0].split("/")[0];
      if (!root) throw new Error("无法读取文件夹名");
      const skillPath = `${root}/SKILL.md`;
      if (!paths.some((path) => path === skillPath)) {
        throw new Error(`文件夹根目录缺少 SKILL.md：请确认 ${root}/SKILL.md 存在，且不在更深的子目录里。`);
      }
      const included = all.filter((item) => {
        const path = (item.webkitRelativePath || item.name).replace(/\\/g, "/");
        return !isSkipped(path);
      });
      if (included.length > 300) throw new Error("文件夹文件数超过 300 个");
      if (included.length === 0) throw new Error("文件夹为空");

      const zip = new JSZip();
      for (const item of included) {
        const path = (item.webkitRelativePath || item.name).replace(/\\/g, "/");
        zip.file(path, item);
      }
      const blob = await zip.generateAsync({ type: "blob", compression: "DEFLATE" });
      if (blob.size > 10 * 1024 * 1024) {
        throw new Error(`打包后 ${formatBytes(blob.size)}，超过 10 MB 上限`);
      }
      const zipped = new File([blob], `${root}.zip`, { type: "application/zip" });
      setFile(zipped);
      setFolderName(root);
      setFileCount(included.length);
      setName((prev) => prev.trim() || root);
    } catch (err) {
      setError(err instanceof Error ? err.message : "文件夹打包失败");
    } finally {
      setBusy(false);
      if (folderRef.current) folderRef.current.value = "";
    }
  };

  const submit = async (event: FormEvent) => {
    event.preventDefault();
    if (!file) {
      setError("请选择 Skill 文件夹，或选择 zip / SKILL.md");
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
      <div className="card w-[520px] p-5" onClick={(event) => event.stopPropagation()}>
        <div className="flex items-center justify-between mb-1">
          <div className="flex items-center gap-2 text-[15px] font-semibold">
            <Sparkles size={16} />
            上传 Skill 包
          </div>
          <button className="text-ink-3 hover:text-ink" onClick={onClose} disabled={busy}>
            <X size={16} />
          </button>
        </div>
        <div className="text-[11px] text-ink-3 mb-4 leading-relaxed">
          推荐上传整个 Skill 文件夹（自动打成 zip），也可直接选择已有 zip / .skill。
          文件夹根目录必须包含 <span className="font-mono">SKILL.md</span>；包内 references、scripts、assets 会保留，但脚本不会被执行。
        </div>

        <form onSubmit={(event) => void submit(event)} className="space-y-3">
          <div className="grid grid-cols-2 gap-2">
            <button
              type="button"
              className="btn h-[52px] flex-col !items-start !justify-center gap-1"
              disabled={busy}
              onClick={() => folderRef.current?.click()}
            >
              <span className="flex items-center gap-1.5 text-[12px] font-medium">
                <FolderOpen size={14} />
                选择 Skill 文件夹
              </span>
              <span className="text-[10px] text-ink-3">自动打包成 zip，保留目录结构</span>
            </button>
            <button
              type="button"
              className="btn h-[52px] flex-col !items-start !justify-center gap-1"
              disabled={busy}
              onClick={() => fileRef.current?.click()}
            >
              <span className="flex items-center gap-1.5 text-[12px] font-medium">
                <Upload size={14} />
                选择 zip / SKILL.md
              </span>
              <span className="text-[10px] text-ink-3">已有技能包或单个说明文件</span>
            </button>
          </div>
          <input
            ref={folderRef}
            type="file"
            multiple
            className="hidden"
            {...FOLDER_ATTRS}
            onChange={(event) => void selectFolder(event.target.files)}
          />
          <input
            ref={fileRef}
            type="file"
            accept={FILE_ACCEPT}
            className="hidden"
            onChange={(event) => {
              setFile(event.target.files?.[0] ?? null);
              setFolderName("");
              setFileCount(0);
              setError(null);
            }}
          />

          {file && (
            <div className="rounded-sm border border-line bg-slate-50 px-3 py-2 text-[11px] text-ink-2">
              <div className="flex items-center gap-2">
                <span className="font-medium truncate">{file.name}</span>
                <span className="ml-auto text-ink-3 whitespace-nowrap">{formatBytes(file.size)}</span>
              </div>
              <div className="mt-0.5 text-[10px] text-ink-3">
                {folderName
                  ? `文件夹 ${folderName} · ${fileCount} 个文件`
                  : "压缩包 / 单文件，上传后由服务端校验 SKILL.md"}
              </div>
            </div>
          )}

          <label className="block">
            <span className="block mb-1 text-[12px] text-ink-2">名称（可选）</span>
            <input
              className="field"
              value={name}
              maxLength={64}
              placeholder="留空则从 SKILL.md frontmatter 或文件夹名提取"
              onChange={(event) => setName(event.target.value)}
            />
          </label>

          <label className="block">
            <span className="block mb-1 text-[12px] text-ink-2">描述（可选）</span>
            <input
              className="field"
              value={description}
              maxLength={240}
              placeholder="留空则读取 SKILL.md frontmatter 的 description"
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
              {busy ? (folderName ? "打包/上传中…" : "上传中…") : "上传 Skill"}
            </button>
          </div>
        </form>
      </div>
    </div>
  );
}
