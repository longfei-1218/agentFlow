import { useEffect, useState, type FormEvent } from "react";
import { AlertTriangle, CheckCircle2, KeyRound, X } from "lucide-react";
import { authApi } from "@/api/auth";
import { ApiError } from "@/api/client";
import { PASSWORD_RULE_TEXT, validatePassword } from "@/utils/password";

type Feedback = { kind: "ok" | "error"; text: string } | null;

export function ChangePasswordModal({ open, onClose }: { open: boolean; onClose: () => void }) {
  const [currentPassword, setCurrentPassword] = useState("");
  const [newPassword, setNewPassword] = useState("");
  const [confirmPassword, setConfirmPassword] = useState("");
  const [busy, setBusy] = useState(false);
  const [feedback, setFeedback] = useState<Feedback>(null);

  useEffect(() => {
    if (!open) return;
    setCurrentPassword("");
    setNewPassword("");
    setConfirmPassword("");
    setBusy(false);
    setFeedback(null);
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

  const handleSubmit = async (event: FormEvent) => {
    event.preventDefault();
    setFeedback(null);

    if (!currentPassword) {
      setFeedback({ kind: "error", text: "请输入当前密码" });
      return;
    }
    const policyError = validatePassword(newPassword);
    if (policyError) {
      setFeedback({ kind: "error", text: policyError });
      return;
    }
    if (newPassword === currentPassword) {
      setFeedback({ kind: "error", text: "新密码不能与当前密码相同" });
      return;
    }
    if (newPassword !== confirmPassword) {
      setFeedback({ kind: "error", text: "两次输入的新密码不一致" });
      return;
    }

    setBusy(true);
    try {
      await authApi.changePassword({ currentPassword, newPassword });
      setCurrentPassword("");
      setNewPassword("");
      setConfirmPassword("");
      setFeedback({ kind: "ok", text: "密码已更新，其他设备上的旧会话已退出" });
    } catch (err) {
      setFeedback({
        kind: "error",
        text:
          err instanceof ApiError
            ? err.message
            : err instanceof Error
              ? err.message
              : "修改失败，请稍后重试",
      });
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
      <div
        className="card w-[420px] p-5"
        onClick={(event) => event.stopPropagation()}
      >
        <div className="flex items-center justify-between mb-1">
          <div className="flex items-center gap-2 text-[15px] font-semibold">
            <KeyRound size={16} />
            修改密码
          </div>
          <button className="text-ink-3 hover:text-ink" onClick={onClose} disabled={busy}>
            <X size={16} />
          </button>
        </div>
        <div className="text-[11px] text-ink-3 mb-4 leading-relaxed">
          修改成功后，当前浏览器会换发新会话，其他设备上的旧登录会全部失效。
        </div>

        <form onSubmit={(event) => void handleSubmit(event)} className="space-y-3">
          <label className="block">
            <span className="block mb-1 text-[12px] text-ink-2">当前密码</span>
            <input
              className="field"
              type="password"
              value={currentPassword}
              onChange={(event) => setCurrentPassword(event.target.value)}
              placeholder="输入当前密码"
              autoComplete="current-password"
              required
            />
          </label>

          <label className="block">
            <span className="block mb-1 text-[12px] text-ink-2">新密码</span>
            <input
              className="field"
              type="password"
              value={newPassword}
              onChange={(event) => setNewPassword(event.target.value)}
              placeholder={PASSWORD_RULE_TEXT}
              autoComplete="new-password"
              minLength={8}
              maxLength={128}
              required
            />
            <span className="block mt-1 text-[11px] text-ink-3">{PASSWORD_RULE_TEXT}</span>
          </label>

          <label className="block">
            <span className="block mb-1 text-[12px] text-ink-2">确认新密码</span>
            <input
              className="field"
              type="password"
              value={confirmPassword}
              onChange={(event) => setConfirmPassword(event.target.value)}
              placeholder="再输入一次新密码"
              autoComplete="new-password"
              minLength={8}
              maxLength={128}
              required
            />
          </label>

          {feedback && (
            <div
              className={`flex items-start gap-2 rounded-sm border px-3 py-2 text-[12px] ${
                feedback.kind === "error"
                  ? "border-danger/30 bg-danger-50 text-danger"
                  : "border-ok/30 bg-emerald-50 text-ok"
              }`}
            >
              {feedback.kind === "error" ? <AlertTriangle size={14} /> : <CheckCircle2 size={14} />}
              <span className="break-all">{feedback.text}</span>
            </div>
          )}

          <div className="flex items-center justify-end gap-2 pt-1">
            <button className="btn" type="button" onClick={onClose} disabled={busy}>
              取消
            </button>
            <button className="btn-primary" type="submit" disabled={busy}>
              {busy ? "提交中…" : "确认修改"}
            </button>
          </div>
        </form>
      </div>
    </div>
  );
}
