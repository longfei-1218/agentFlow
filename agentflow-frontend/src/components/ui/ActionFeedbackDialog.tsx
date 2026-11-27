import { useEffect } from "react";
import { AlertCircle, AlertTriangle, CheckCircle2, Info, X } from "lucide-react";

export type FeedbackTone = "success" | "error" | "warning" | "info";

export interface FeedbackPayload {
  tone: FeedbackTone;
  title: string;
  message?: string;
  details?: string[];
}

interface Props {
  feedback: FeedbackPayload | null;
  onClose: () => void;
}

const TONE_STYLE: Record<FeedbackTone, { icon: typeof CheckCircle2; iconClass: string; panel: string }> = {
  success: { icon: CheckCircle2, iconClass: "text-ok", panel: "border-ok/30 bg-ok-50" },
  error: { icon: AlertCircle, iconClass: "text-danger", panel: "border-danger/30 bg-danger-50" },
  warning: { icon: AlertTriangle, iconClass: "text-warn", panel: "border-warn/30 bg-warn-50" },
  info: { icon: Info, iconClass: "text-info", panel: "border-info/30 bg-info-50" },
};

/**
 * 操作结果弹窗：保存 / 发布 / 校验这类即时动作需要一个明确、可关闭的反馈，
 * 不能只把文字塞进右侧栏——用户点完按钮通常不会注意到那边。
 */
export function ActionFeedbackDialog({ feedback, onClose }: Props) {
  useEffect(() => {
    if (!feedback) return;
    const onKeyDown = (event: KeyboardEvent) => {
      if (event.key === "Escape") onClose();
    };
    window.addEventListener("keydown", onKeyDown);
    return () => window.removeEventListener("keydown", onKeyDown);
  }, [feedback, onClose]);

  if (!feedback) return null;

  const style = TONE_STYLE[feedback.tone];
  const Icon = style.icon;

  return (
    <div
      className="fixed inset-0 z-50 bg-black/30 flex items-center justify-center"
      onClick={onClose}
      role="presentation"
    >
      <div
        className="card w-[460px] max-w-[calc(100vw-32px)] p-5"
        onClick={(event) => event.stopPropagation()}
        role="alertdialog"
        aria-modal="true"
        aria-live="assertive"
      >
        <div className="flex items-start gap-3">
          <Icon size={22} className={`shrink-0 mt-0.5 ${style.iconClass}`} />
          <div className="min-w-0 flex-1">
            <div className="text-[14px] font-semibold">{feedback.title}</div>
            {feedback.message && (
              <div className="text-[12px] text-ink-2 mt-1.5 leading-relaxed whitespace-pre-wrap break-words">
                {feedback.message}
              </div>
            )}
          </div>
          <button className="text-ink-3 hover:text-ink shrink-0" onClick={onClose} aria-label="关闭">
            <X size={16} />
          </button>
        </div>

        {feedback.details && feedback.details.length > 0 && (
          <div className={`mt-3 rounded-sm border px-3 py-2 max-h-[220px] overflow-y-auto ${style.panel}`}>
            {feedback.details.map((detail, index) => (
              <div key={`${index}-${detail}`} className="text-[11px] leading-relaxed break-words">
                {detail}
              </div>
            ))}
          </div>
        )}

        <div className="flex justify-end mt-4">
          <button className="btn-primary" onClick={onClose} autoFocus>
            知道了
          </button>
        </div>
      </div>
    </div>
  );
}
