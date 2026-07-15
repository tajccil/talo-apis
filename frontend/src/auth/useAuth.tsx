import { createContext, useContext, useEffect, useState, ReactNode } from "react";
import { api } from "../api/client";

export interface User {
  id: string;
  email: string;
  display_name?: string;
  avatar_url?: string;
}

interface AuthState {
  user: User | null;
  loading: boolean;
  refresh: () => Promise<void>;
  logout: () => Promise<void>;
  loginWithGoogle: () => Promise<string>;
  loginWithMicrosoft: () => Promise<string>;
  loginWithPassword: (email: string, password: string) => Promise<void>;
  registerWithPassword: (email: string, password: string) => Promise<void>;
}

const AuthContext = createContext<AuthState | undefined>(undefined);

export function AuthProvider({ children }: { children: ReactNode }) {
  const [user, setUser] = useState<User | null>(null);
  const [loading, setLoading] = useState(true);

  async function refresh() {
    try {
      const data = await api.get<{ user: User }>("/api/auth/me");
      setUser(data.user);
    } catch {
      setUser(null);
    } finally {
      setLoading(false);
    }
  }

  async function logout() {
    await api.post("/api/auth/logout");
    setUser(null);
  }

  async function loginWithGoogle() {
    const returnTo = encodeURIComponent(window.location.origin);
    const data = await api.get<{ authorization_url: string }>(
      `/api/auth/login/google?return_to=${returnTo}`
    );
    return data.authorization_url;
  }

  // Note the path: /api/auth/login/microsoft *connects a calendar* to an existing
  // session. Signing in is /api/auth/signin/microsoft.
  async function loginWithMicrosoft() {
    const returnTo = encodeURIComponent(window.location.origin);
    const data = await api.get<{ authorization_url: string }>(
      `/api/auth/signin/microsoft?return_to=${returnTo}`
    );
    return data.authorization_url;
  }

  // register/login set the httpOnly session cookie server-side; we adopt the
  // returned user directly so there's no extra /me round-trip.
  async function loginWithPassword(email: string, password: string) {
    const data = await api.post<{ user: User }>("/api/auth/login", { email, password });
    setUser(data.user);
  }

  async function registerWithPassword(email: string, password: string) {
    const data = await api.post<{ user: User }>("/api/auth/register", { email, password });
    setUser(data.user);
  }

  useEffect(() => {
    refresh();
  }, []);

  return (
    <AuthContext.Provider value={{ user, loading, refresh, logout, loginWithGoogle, loginWithMicrosoft, loginWithPassword, registerWithPassword }}>
      {children}
    </AuthContext.Provider>
  );
}

export function useAuth() {
  const ctx = useContext(AuthContext);
  if (!ctx) throw new Error("useAuth must be used within AuthProvider");
  return ctx;
}
