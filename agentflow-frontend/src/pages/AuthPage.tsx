import { useState, type FormEvent } from "react";
import { Bot, Lock, Phone } from "lucide-react";
import { Link, Navigate } from "react-router-dom";
import { useAuth } from "@/auth/AuthContext";
import { ApiError } from "@/api/client";
import { PASSWORD_RULE_TEXT, validatePassword } from "@/utils/password";

export function AuthPage({ mode }: { mode: "login" | "register" }) {
  const { user, login, register } = useAuth();
  const [phone, setPhone] = useState("");
  const [password, setPassword] = useState("");
  const [confirm, setConfirm] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");

  if (user) return <Navigate to="/flows" replace />;

  const isRegister = mode === "register";

  const handleSubmit = async (event: FormEvent) => {
    event.preventDefault();
    setError("");
    if (isRegister) {
      const policyError = validatePassword(password);
      if (policyError) {
        setError(policyError);
        return;
      }
      if (password !== confirm) {
        setError("两次输入的密码不一致");
        return;
      }
    }
    setBusy(true);
    try {
      if (isRegister) await register({ phone: phone.trim(), password });
      else await login({ phone: phone.trim(), password });
      // 硬跳转：清掉上一账号留在内存里的流程/设置 Zustand 状态
      window.location.assign("/flows");
    } catch (err) {
      setError(
        err instanceof ApiError
          ? err.message
          : err instanceof Error
            ? err.message
            : "操作失败，请稍后重试",
      );
    } finally {
      setBusy(false);
    }
  };

  return (
    <div className="min-h-screen bg-bg flex items-center justify-center px-4">
      <div className="w-full max-w-[400px]">
        <div className="flex items-center gap-2.5 mb-8">
          <div className="w-[34px] h-[34px] rounded-sm bg-gradient-to-br from-indigo-500 to-violet-500 flex items-center justify-center text-white font-bold">
            AF
          </div>
          <div>
            <div className="text-[16px] font-semibold text-ink">AgentFlow</div>
            <div className="text-[11px] text-ink-3">Agent 与流程编排工作台</div>
          </div>
        </div>

        <div className="card p-6">
          <div className="mb-5">
            <div className="text-[20px] font-semibold text-ink">
              {isRegister ? "创建账号" : "登录"}
            </div>
            <div className="text-[12px] text-ink-3 mt-1">
              {isRegister
                ? "手机号作为账号标识，注册后你的 Agent、流程和运行记录只对自己可见。"
                : "登录后继续编辑属于你的 Agent 和流程。"}
            </div>
          </div>

          <form onSubmit={(event) => void handleSubmit(event)} className="space-y-3">
            <label className="block">
              <span className="block mb-1 text-[12px] text-ink-2">手机号</span>
              <div className="relative">
                <Phone size={14} className="absolute left-3 top-1/2 -translate-y-1/2 text-ink-3" />
                <input
                  className="field pl-9 font-mono"
                  value={phone}
                  onChange={(event) => setPhone(event.target.value)}
                  placeholder="11 位手机号"
                  inputMode="numeric"
                  autoComplete="tel"
                  maxLength={11}
                  required
                />
              </div>
            </label>

            <label className="block">
              <span className="block mb-1 text-[12px] text-ink-2">密码</span>
              <div className="relative">
                <Lock size={14} className="absolute left-3 top-1/2 -translate-y-1/2 text-ink-3" />
                <input
                  className="field pl-9"
                  type="password"
                  value={password}
                  onChange={(event) => setPassword(event.target.value)}
                  placeholder={isRegister ? PASSWORD_RULE_TEXT : "输入密码"}
                  autoComplete={isRegister ? "new-password" : "current-password"}
                  minLength={isRegister ? 8 : 1}
                  maxLength={128}
                  required
                />
              </div>
              {isRegister && (
                <span className="block mt-1 text-[11px] text-ink-3">{PASSWORD_RULE_TEXT}</span>
              )}
            </label>

            {isRegister && (
              <label className="block">
                <span className="block mb-1 text-[12px] text-ink-2">确认密码</span>
                <div className="relative">
                  <Lock size={14} className="absolute left-3 top-1/2 -translate-y-1/2 text-ink-3" />
                  <input
                    className="field pl-9"
                    type="password"
                    value={confirm}
                    onChange={(event) => setConfirm(event.target.value)}
                    placeholder="再输入一次"
                    autoComplete="new-password"
                    required
                  />
                </div>
              </label>
            )}

            {error && (
              <div className="rounded-sm border border-danger/30 bg-danger/5 px-3 py-2 text-[12px] text-danger">
                {error}
              </div>
            )}

            <button className="btn-primary w-full justify-center" type="submit" disabled={busy}>
              {busy ? "请稍候…" : isRegister ? "注册并进入" : "登录"}
            </button>
          </form>

          <div className="mt-4 text-center text-[12px] text-ink-3">
            {isRegister ? "已有账号？" : "还没有账号？"}
            <Link
              className="ml-1 text-primary hover:underline"
              to={isRegister ? "/login" : "/register"}
            >
              {isRegister ? "去登录" : "去注册"}
            </Link>
          </div>
        </div>

        <div className="mt-5 flex items-center justify-center gap-1.5 text-[11px] text-ink-3">
          <Bot size={12} />
          数据按账号隔离，其他用户无法查看或运行你的资源
        </div>
      </div>
    </div>
  );
}
