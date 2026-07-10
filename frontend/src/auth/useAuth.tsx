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
    const data = await api.get<{ authorization_url: string }>("/api/auth/login/google");
    return data.authorization_url;
  }

  // Note the path: /api/auth/login/microsoft *connects a calendar* to an existing
  // session. Signing in is /api/auth/signin/microsoft.
  async function loginWithMicrosoft() {
    const data = await api.get<{ authorization_url: string }>("/api/auth/signin/microsoft");
    return data.authorization_url;
  }

  useEffect(() => {
    refresh();
  }, []);

  return (
    <AuthContext.Provider value={{ user, loading, refresh, logout, loginWithGoogle, loginWithMicrosoft }}>
      {children}
    </AuthContext.Provider>
  );
}

export function useAuth() {
  const ctx = useContext(AuthContext);
  if (!ctx) throw new Error("useAuth must be used within AuthProvider");
  return ctx;
}
