import { createContext, useCallback, useContext, useEffect, useMemo, useState, type ReactNode } from "react";
import { api, refreshSession, setSession, storedRefreshToken } from "@/lib/api";
import type { Role, TokenPair, User } from "@/types/api";

interface AuthState {
  user: User | null;
  ready: boolean;
  login: (email: string, password: string) => Promise<void>;
  register: (email: string, fullName: string, password: string) => Promise<void>;
  logout: () => Promise<void>;
  hasRole: (...roles: Role[]) => boolean;
}

const AuthContext = createContext<AuthState | null>(null);

export function AuthProvider({ children }: { children: ReactNode }) {
  const [user, setUser] = useState<User | null>(null);
  const [ready, setReady] = useState(false);

  const loadProfile = useCallback(async () => {
    setUser(await api<User>("/users/me"));
  }, []);

  // On first load, restore the session from the stored refresh token.
  useEffect(() => {
    let cancelled = false;
    (async () => {
      if (storedRefreshToken() && (await refreshSession())) {
        try {
          await loadProfile();
        } catch {
          setSession(null);
        }
      }
      if (!cancelled) setReady(true);
    })();
    return () => {
      cancelled = true;
    };
  }, [loadProfile]);

  const login = useCallback(
    async (email: string, password: string) => {
      const tokens = await api<TokenPair>("/auth/login", { method: "POST", body: { email, password }, auth: false });
      setSession(tokens);
      await loadProfile();
    },
    [loadProfile],
  );

  const register = useCallback(
    async (email: string, fullName: string, password: string) => {
      await api("/auth/register", {
        method: "POST",
        body: { email, full_name: fullName, password },
        auth: false,
      });
      await login(email, password);
    },
    [login],
  );

  const logout = useCallback(async () => {
    const token = storedRefreshToken();
    if (token) {
      await api("/auth/logout", { method: "POST", body: { refresh_token: token }, auth: false }).catch(() => undefined);
    }
    setSession(null);
    setUser(null);
  }, []);

  const value = useMemo<AuthState>(
    () => ({
      user,
      ready,
      login,
      register,
      logout,
      hasRole: (...roles: Role[]) => (user ? roles.includes(user.role) : false),
    }),
    [user, ready, login, register, logout],
  );

  return <AuthContext.Provider value={value}>{children}</AuthContext.Provider>;
}

export function useAuth(): AuthState {
  const value = useContext(AuthContext);
  if (!value) throw new Error("useAuth must be used inside AuthProvider");
  return value;
}
