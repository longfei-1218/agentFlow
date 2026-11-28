const SYMBOLS = "!@#$%^&*()_+-=[]{};':\",.<>/?\\|`~";

export const PASSWORD_RULE_TEXT = "至少 8 位，必须同时包含字母、数字和符号";

export function validatePassword(password: string): string | null {
  if (password.length < 8) return "密码至少 8 位";
  if (password.length > 128) return "密码不能超过 128 位";
  if (!/[A-Za-z]/.test(password)) return "密码必须包含字母";
  if (!/[0-9]/.test(password)) return "密码必须包含数字";
  if (![...password].some((ch) => SYMBOLS.includes(ch))) {
    return "密码必须包含符号（如 !@#$%^&*）";
  }
  return null;
}
