import { useEffect, useState, type FormEvent } from "react";
import { AlertTriangle, FileText, Upload, X } from "lucide-react";
import { ApiError } from "@/api/client";
import { filesApi } from "@/api/resources";
import type { AgentFile } from "@/types/library";

const ACCEPT = ".pdf,.docx,.doc,.md,.markdown,.txt";

function sizeText(bytes: number): string {
  if (bytes < 1024) return `${bytes} B`;
  if (bytes < 1024 * 1024) return `${(bytes / 1024).toFixed(1)} KB`;
  return `${(bytes / 1024 / 1024).toFixed(1)} MB`;
}

export function FileUploadDialog({
  open,
  onClose,
  onUploaded,
}: {
  open: boolean;
  onClose: () => void;
  onUploaded: (file: AgentFile) => void;
}) {
  const [file, setFile] = useState<File | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    if (!open) return;
    setFile(null);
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
      setError("请选择要上传的文档");
      return;
    }
    setBusy(true);
    setError(null);
    try {
      const uploaded = await filesApi.upload(file);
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
      <div className="card w-[440px] p-5" onClick={(event) => event.stopPropagation()}>
        <div className="flex items-center justify-between mb-1">
          <div className="flex items-center gap-2 text-[15px] font-semibold">
            <FileText size={16} />
            上传文档
          </div>
          <button className="text-ink-3 hover:text-ink" onClick={onClose} disabled={busy}>
            <X size={16} />
          </button>
        </div>
        <div className="text-[11px] text-ink-3 mb-4 leading-relaxed">
          支持 PDF、Word（.docx / .doc）、Markdown、TXT。扫描版 PDF 没有文本层，需要先 OCR。
          上传后可在提示词里用 {"@file[别名]"} 注入文本。
        </div>

        <form onSubmit={(event) => void submit(event)} className="space-y-3">
          <label className="block">
            <span className="block mb-1 text-[12px] text-ink-2">选择文件</span>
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

          {file && (
            <div className="rounded-sm border border-line bg-slate-50 px-3 py-2 text-[12px]">
              <div className="truncate">{file.name}</div>
              <div className="text-[11px] text-ink-3 mt-0.5">{sizeText(file.size)}</div>
            </div>
          )}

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
              {busy ? "解析中…" : "上传并解析"}
            </button>
          </div>
        </form>
      </div>
    </div>
  );
}
