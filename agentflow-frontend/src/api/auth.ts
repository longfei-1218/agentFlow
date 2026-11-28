import { api } from "./client";

export interface AuthUser {
  id: string;
  phone: string;
  phoneMasked: string;
  createdAt: string;
}

export interface RegisterPayload {
  phone: string;
  password: string;
}

export interface ChangePasswordPayload {
  currentPassword: string;
  newPassword: string;
}

export const authApi = {
  me: () => api.get<AuthUser>("/auth/me").then((r) => r.data),
  register: (payload: RegisterPayload) =>
    api.post<AuthUser>("/auth/register", payload).then((r) => r.data),
  login: (payload: RegisterPayload) =>
    api.post<AuthUser>("/auth/login", payload).then((r) => r.data),
  changePassword: (payload: ChangePasswordPayload) =>
    api.post<void>("/auth/change-password", payload).then(() => undefined),
  logout: () => api.post<void>("/auth/logout").then(() => undefined),
};
