import { createContext, useCallback, useEffect, useMemo, useState } from 'react';
import { authApi } from '../api/authApi';
import { clearAccessToken, registerUnauthorizedHandler } from '../api/httpClient';

export const AuthContext = createContext(null);

let inFlightSessionBootstrap = null;

function runSharedSessionBootstrap() {
  if (!inFlightSessionBootstrap) {
    inFlightSessionBootstrap = (async () => {
      await authApi.fetchCsrf();
      return await authApi.refresh();
    })().finally(() => {
      inFlightSessionBootstrap = null;
    });
  }
  return inFlightSessionBootstrap;
}

export function AuthProvider({ children, skipBootstrap = false }) {
  const [user, setUser] = useState(null);
  const [isInitializing, setIsInitializing] = useState(!skipBootstrap);

  const resetSession = useCallback(() => {
    clearAccessToken();
    setUser(null);
  }, []);

  useEffect(() => {
    registerUnauthorizedHandler(resetSession);
    return () => registerUnauthorizedHandler(null);
  }, [resetSession]);

  useEffect(() => {
    if (skipBootstrap) {
      return;
    }

    let cancelled = false;

    async function bootstrapSession() {
      try {
        const data = await runSharedSessionBootstrap();
        if (!cancelled) {
          setUser(data.user || null);
        }
      } catch {
        if (!cancelled) {
          resetSession();
        }
      } finally {
        if (!cancelled) {
          setIsInitializing(false);
        }
      }
    }

    bootstrapSession();
    return () => {
      cancelled = true;
    };
  }, [skipBootstrap, resetSession]);

  const login = useCallback(async (credentials) => {
    const data = await authApi.login(credentials);
    setUser(data.user);
    return data.user;
  }, []);

  const register = useCallback(async (payload) => {
    const data = await authApi.register(payload);
    setUser(data.user);
    return data.user;
  }, []);

  const logout = useCallback(async () => {
    try {
      await authApi.logout();
    } catch {
      // Clear local auth state even if the cookie/token was already expired.
    } finally {
      resetSession();
    }
  }, [resetSession]);

  const refreshProfile = useCallback(async () => {
    const data = await authApi.getMe();
    setUser(data.user);
    return data.user;
  }, []);

  const updateProfile = useCallback(async (payload) => {
    const data = await authApi.updateMe(payload);
    setUser(data.user);
    return data.user;
  }, []);

  const value = useMemo(
    () => ({
      user,
      isAuthenticated: Boolean(user),
      isInitializing,
      login,
      register,
      logout,
      refreshProfile,
      updateProfile,
      resetSession,
    }),
    [user, isInitializing, login, register, logout, refreshProfile, updateProfile, resetSession]
  );

  return <AuthContext.Provider value={value}>{children}</AuthContext.Provider>;
}
