"use client";

import React, { createContext, useCallback, useContext, useEffect, useMemo, useState } from "react";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { apiClient, ApiClientError } from "@/lib/api-client";
import { User } from "@/lib/types";

type Theme = "light" | "dark";

interface ToastItem {
  id: string;
  title: string;
  variant: "info" | "success" | "error";
}

interface AppContextValue {
  user: User | null;
  authLoading: boolean;
  refreshUser: () => Promise<void>;
  setUser: (u: User | null) => void;
  logout: () => Promise<void>;
  theme: Theme;
  toggleTheme: () => void;
  notify: (title: string, variant?: "info" | "success" | "error") => void;
}

const AppContext = createContext<AppContextValue | null>(null);

export function useAppContext(): AppContextValue {
  const ctx = useContext(AppContext);
  if (!ctx) throw new Error("useAppContext must be used inside AppProviders");
  return ctx;
}

export function AppProviders({ children }: { children: React.ReactNode }) {
  const [queryClient] = useState(
    () =>
      new QueryClient({
        defaultOptions: {
          queries: {
            staleTime: 15_000,
            retry: (failureCount, error) => {
              if (error instanceof ApiClientError && (error.status === 401 || error.status === 403 || error.status === 404)) {
                return false;
              }
              return failureCount < 1;
            },
          },
        },
      })
  );

  const [user, setUser] = useState<User | null>(null);
  const [authLoading, setAuthLoading] = useState(true);
  const [theme, setTheme] = useState<Theme>("light");
  const [toasts, setToasts] = useState<ToastItem[]>([]);

  const notify = useCallback((title: string, variant: "info" | "success" | "error" = "info") => {
    const id = `${Date.now()}-${Math.random().toString(36).slice(2, 7)}`;
    setToasts((prev) => [...prev, { id, title, variant }]);
    setTimeout(() => {
      setToasts((prev) => prev.filter((t) => t.id !== id));
    }, 4000);
  }, []);

  useEffect(() => {
    const saved = typeof window !== "undefined" ? window.localStorage.getItem("tattva_theme") : null;
    if (saved === "dark" || saved === "light") {
      setTheme(saved);
      document.documentElement.classList.toggle("dark", saved === "dark");
    }
  }, []);

  const toggleTheme = useCallback(() => {
    setTheme((prev) => {
      const next: Theme = prev === "light" ? "dark" : "light";
      document.documentElement.classList.toggle("dark", next === "dark");
      window.localStorage.setItem("tattva_theme", next);
      return next;
    });
  }, []);

  const refreshUser = useCallback(async () => {
    try {
      const me = await apiClient.me();
      setUser(me);
    } catch {
      setUser(null);
    } finally {
      setAuthLoading(false);
    }
  }, []);

  useEffect(() => {
    void refreshUser();
  }, [refreshUser]);

  const logout = useCallback(async () => {
    await apiClient.logout().catch(() => null);
    setUser(null);
    queryClient.clear();
    notify("Signed out safely.", "info");
  }, [notify, queryClient]);

  const value = useMemo<AppContextValue>(
    () => ({
      user,
      authLoading,
      refreshUser,
      setUser,
      logout,
      theme,
      toggleTheme,
      notify,
    }),
    [user, authLoading, refreshUser, logout, theme, toggleTheme, notify]
  );

  return (
    <QueryClientProvider client={queryClient}>
      <AppContext.Provider value={value}>
        {children}
        <div
          aria-live="polite"
          className="fixed bottom-4 right-4 z-50 flex max-w-sm flex-col gap-2"
        >
          {toasts.map((t) => (
            <div
              key={t.id}
              role="status"
              className={`rounded-lg border px-4 py-3 text-sm shadow-lg transition-all ${
                t.variant === "error"
                  ? "border-red-300 bg-red-50 text-red-900 dark:border-red-800 dark:bg-red-950 dark:text-red-100"
                  : t.variant === "success"
                  ? "border-emerald-300 bg-emerald-50 text-emerald-900 dark:border-emerald-800 dark:bg-emerald-950 dark:text-emerald-100"
                  : "border-tattva-border bg-tattva-surface text-tattva-text"
              }`}
            >
              {t.title}
            </div>
          ))}
        </div>
      </AppContext.Provider>
    </QueryClientProvider>
  );
}
