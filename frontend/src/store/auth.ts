import { newRequestId } from "@/lib/requestId";
import { useEffect } from "react";
import { create } from "zustand";
import { persist } from "zustand/middleware";
import { User } from "@/types";

interface AuthState {
  user: User | null;
  accessToken: string | null;
  refreshToken: string | null;
  isAuthenticated: boolean;
  isLoading: boolean;
  hasHydrated: boolean;
  sessionRevision: number;
  sessionId: string | null;
  startSession: (accessToken: string, refreshToken: string) => void;
  setUser: (user: User) => void;
  setTokens: (accessToken: string, refreshToken: string) => void;
  logout: () => void;
  setLoading: (loading: boolean) => void;
  setHasHydrated: (hasHydrated: boolean) => void;
}

export const useAuthStore = create<AuthState>()(
  persist(
    (set) => ({
      user: null,
      accessToken: null,
      refreshToken: null,
      isAuthenticated: false,
      isLoading: true,
      hasHydrated: false,
      sessionRevision: 0,
      sessionId: null,
      startSession: (accessToken, refreshToken) => set((state) => ({
        accessToken, refreshToken, user: null, isAuthenticated: true,
        sessionId: newRequestId(), sessionRevision: state.sessionRevision + 1,
      })),

      setUser: (user) => set({ user, isAuthenticated: true }),

      setTokens: (accessToken, refreshToken) =>
        set({ accessToken, refreshToken, isAuthenticated: true }),

      logout: () =>
        set((state) => ({
          sessionRevision: state.sessionRevision + 1,
          sessionId: null,
          user: null,
          accessToken: null,
          refreshToken: null,
          isAuthenticated: false,
        })),

      setLoading: (isLoading) => set({ isLoading }),

      setHasHydrated: (hasHydrated) => set({ hasHydrated }),
    }),
    {
      name: "auth-storage",
      partialize: (state) => ({
        sessionId: state.sessionId,
        accessToken: state.accessToken,
        refreshToken: state.refreshToken,
      }),
      onRehydrateStorage: () => (state) => {
        state?.setHasHydrated(true);
      },
    }
  )
);

// Keep open tabs on the same signed-in account. A login invalidates older in-flight writes.
export function useAuthStorageSync() {
  useEffect(() => {
    function changed(event: StorageEvent) {
      if (event.key !== "auth-storage" && event.key !== null) return;
      if (event.storageArea !== window.localStorage) return;
      const current = useAuthStore.getState();
      let saved;
      try { saved = JSON.parse(window.localStorage.getItem("auth-storage") || "null")?.state; }
      catch { return; }
      if (!saved?.accessToken || !saved?.refreshToken) {
        if (current.accessToken || current.refreshToken) current.logout();
        return;
      }
      if (saved.accessToken === current.accessToken && saved.refreshToken === current.refreshToken) return;
      if (saved.sessionId && saved.sessionId === current.sessionId) {
        current.setTokens(saved.accessToken, saved.refreshToken);
      } else {
        useAuthStore.setState({
          accessToken: saved.accessToken, refreshToken: saved.refreshToken, sessionId: saved.sessionId ?? null,
          user: null, isAuthenticated: true, sessionRevision: current.sessionRevision + 1,
        });
      }
    }
    window.addEventListener("storage", changed);
    return () => window.removeEventListener("storage", changed);
  }, []);
}
