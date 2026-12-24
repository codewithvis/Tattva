"use client";

import React, { useState } from "react";
import Link from "next/link";
import { usePathname } from "next/navigation";
import {
  Activity,
  Bell,
  Brain,
  CheckSquare,
  Compass,
  FolderKanban,
  Home,
  LogOut,
  Menu,
  MessageSquareText,
  Moon,
  Settings,
  Shield,
  Sun,
  X,
  Zap,
} from "lucide-react";
import { useAppContext } from "@/components/providers";
import { AuthScreen } from "@/components/auth-screen";
import { LoadingState } from "@/components/ui/primitives";

const NAV_ITEMS = [
  { href: "/", label: "Home", icon: Home },
  { href: "/intelligence", label: "Intelligence", icon: MessageSquareText },
  { href: "/knowledge", label: "Knowledge", icon: FolderKanban },
  { href: "/memory", label: "Memory", icon: Brain },
  { href: "/situations", label: "Situations", icon: Compass },
  { href: "/actions", label: "Action Center", icon: Zap },
  { href: "/workflows", label: "Workflows", icon: CheckSquare },
  { href: "/operations", label: "Operations", icon: Activity },
  { href: "/settings", label: "Settings", icon: Settings },
];

export function AppShell({ children }: { children: React.ReactNode }) {
  const { user, authLoading, logout, theme, toggleTheme } = useAppContext();
  const pathname = usePathname();
  const [mobileOpen, setMobileOpen] = useState(false);

  if (authLoading) {
    return (
      <div className="flex min-h-screen items-center justify-center bg-tattva-bg">
        <LoadingState label="Restoring TATTVA session..." />
      </div>
    );
  }

  if (!user) {
    return <AuthScreen />;
  }

  return (
    <div className="flex min-h-screen bg-tattva-bg text-tattva-text">
      {/* Desktop Sidebar */}
      <aside className="hidden w-64 shrink-0 flex-col border-r border-tattva-border bg-tattva-surface md:flex">
        <div className="flex items-center gap-2.5 border-b border-tattva-border px-5 py-4">
          <div className="flex h-8 w-8 items-center justify-center rounded-lg bg-tattva-accent text-tattva-accentFg">
            <Shield className="h-4 w-4" />
          </div>
          <div>
            <div className="text-sm font-semibold tracking-tight">TATTVA</div>
            <div className="text-[11px] text-tattva-muted">Personal Intelligence OS</div>
          </div>
        </div>

        <nav aria-label="Primary navigation" className="flex-1 space-y-1 p-3">
          {NAV_ITEMS.map((item) => {
            const Icon = item.icon;
            const active =
              item.href === "/" ? pathname === "/" : pathname.startsWith(item.href);
            return (
              <Link
                key={item.href}
                href={item.href}
                className={`flex items-center gap-3 rounded-lg px-3 py-2 text-sm font-medium transition ${
                  active
                    ? "bg-tattva-accent text-tattva-accentFg"
                    : "text-tattva-muted hover:bg-tattva-surfaceAlt hover:text-tattva-text"
                }`}
              >
                <Icon className="h-4 w-4" />
                <span>{item.label}</span>
              </Link>
            );
          })}
        </nav>

        <div className="border-t border-tattva-border p-3 space-y-2">
          <div className="rounded-lg bg-tattva-surfaceAlt px-3 py-2">
            <div className="truncate text-xs font-semibold text-tattva-text">
              {user.display_name || user.username}
            </div>
            <div className="truncate text-[11px] text-tattva-muted">
              @{user.username} · {user.role}
            </div>
          </div>
          <div className="flex items-center gap-2">
            <button
              type="button"
              onClick={toggleTheme}
              aria-label="Toggle color theme"
              className="flex flex-1 items-center justify-center gap-1.5 rounded-lg border border-tattva-border px-2.5 py-1.5 text-xs font-medium text-tattva-muted hover:bg-tattva-surfaceAlt hover:text-tattva-text"
            >
              {theme === "dark" ? <Sun className="h-3.5 w-3.5" /> : <Moon className="h-3.5 w-3.5" />}
              <span>{theme === "dark" ? "Light" : "Dark"}</span>
            </button>
            <button
              type="button"
              onClick={() => void logout()}
              className="flex flex-1 items-center justify-center gap-1.5 rounded-lg border border-tattva-border px-2.5 py-1.5 text-xs font-medium text-tattva-muted hover:bg-tattva-surfaceAlt hover:text-tattva-text"
            >
              <LogOut className="h-3.5 w-3.5" />
              <span>Sign Out</span>
            </button>
          </div>
        </div>
      </aside>

      {/* Mobile Header + Drawer */}
      <div className="flex min-w-0 flex-1 flex-col">
        <header className="flex items-center justify-between border-b border-tattva-border bg-tattva-surface px-4 py-3 md:hidden">
          <div className="flex items-center gap-2">
            <div className="flex h-7 w-7 items-center justify-center rounded-lg bg-tattva-accent text-tattva-accentFg">
              <Shield className="h-4 w-4" />
            </div>
            <span className="text-sm font-semibold">TATTVA</span>
          </div>
          <div className="flex items-center gap-2">
            <button
              type="button"
              onClick={toggleTheme}
              aria-label="Toggle color theme"
              className="rounded-lg border border-tattva-border p-1.5 text-tattva-muted"
            >
              {theme === "dark" ? <Sun className="h-4 w-4" /> : <Moon className="h-4 w-4" />}
            </button>
            <button
              type="button"
              onClick={() => setMobileOpen((v) => !v)}
              aria-label="Toggle navigation menu"
              className="rounded-lg border border-tattva-border p-1.5 text-tattva-text"
            >
              {mobileOpen ? <X className="h-4 w-4" /> : <Menu className="h-4 w-4" />}
            </button>
          </div>
        </header>

        {mobileOpen && (
          <div className="border-b border-tattva-border bg-tattva-surface p-3 md:hidden">
            <nav aria-label="Mobile navigation" className="grid grid-cols-2 gap-1.5">
              {NAV_ITEMS.map((item) => {
                const Icon = item.icon;
                const active =
                  item.href === "/" ? pathname === "/" : pathname.startsWith(item.href);
                return (
                  <Link
                    key={item.href}
                    href={item.href}
                    onClick={() => setMobileOpen(false)}
                    className={`flex items-center gap-2 rounded-lg px-3 py-2 text-xs font-medium ${
                      active
                        ? "bg-tattva-accent text-tattva-accentFg"
                        : "bg-tattva-surfaceAlt text-tattva-text"
                    }`}
                  >
                    <Icon className="h-3.5 w-3.5" />
                    <span>{item.label}</span>
                  </Link>
                );
              })}
            </nav>
            <div className="mt-3 flex items-center justify-between border-t border-tattva-border pt-2.5 text-xs">
              <span className="text-tattva-muted">
                Signed in as <strong>{user.username}</strong>
              </span>
              <button
                type="button"
                onClick={() => {
                  setMobileOpen(false);
                  void logout();
                }}
                className="inline-flex items-center gap-1 font-medium text-red-600"
              >
                <LogOut className="h-3.5 w-3.5" />
                Sign Out
              </button>
            </div>
          </div>
        )}

        <main className="mx-auto w-full max-w-6xl flex-1 px-4 py-6 sm:px-6 lg:px-8">
          {children}
        </main>
      </div>
    </div>
  );
}
