"use client";

import React, { useState } from "react";
import { Shield } from "lucide-react";
import { apiClient, ApiClientError } from "@/lib/api-client";
import { useAppContext } from "@/components/providers";
import { Button, Card } from "@/components/ui/primitives";

export function AuthScreen() {
  const { setUser, notify } = useAppContext();
  const [mode, setMode] = useState<"login" | "register">("login");
  const [username, setUsername] = useState("");
  const [displayName, setDisplayName] = useState("");
  const [password, setPassword] = useState("");
  const [submitting, setSubmitting] = useState(false);
  const [error, setError] = useState<string | null>(null);

  async function handleSubmit(e: React.FormEvent) {
    e.preventDefault();
    setError(null);
    setSubmitting(true);
    try {
      if (mode === "register") {
        await apiClient.register({
          username: username.trim(),
          password,
          display_name: displayName.trim() || username.trim(),
        });
        notify("Account created. Signing you in...", "success");
      }
      const res = await apiClient.login({ username: username.trim(), password });
      setUser(res.user);
      notify(`Welcome back, ${res.user.display_name || res.user.username}.`, "success");
    } catch (err) {
      setError(err instanceof ApiClientError ? err.detail : "Authentication failed.");
    } finally {
      setSubmitting(false);
    }
  }

  return (
    <div className="flex min-h-screen items-center justify-center bg-tattva-bg px-4 py-10">
      <div className="w-full max-w-md space-y-6">
        <div className="text-center">
          <div className="mx-auto flex h-12 w-12 items-center justify-center rounded-2xl bg-tattva-accent text-tattva-accentFg shadow-sm">
            <Shield className="h-6 w-6" />
          </div>
          <h1 className="mt-4 text-2xl font-semibold tracking-tight text-tattva-text">
            TATTVA
          </h1>
          <p className="mt-1 text-sm text-tattva-muted">
            Personal Intelligence OS · Understand Everything That Matters.
          </p>
        </div>

        <Card>
          <div className="mb-5 grid grid-cols-2 gap-1 rounded-lg bg-tattva-surfaceAlt p-1">
            <button
              type="button"
              onClick={() => {
                setMode("login");
                setError(null);
              }}
              className={`rounded-md py-1.5 text-sm font-medium transition ${
                mode === "login"
                  ? "bg-tattva-surface text-tattva-text shadow-sm"
                  : "text-tattva-muted hover:text-tattva-text"
              }`}
            >
              Sign In
            </button>
            <button
              type="button"
              onClick={() => {
                setMode("register");
                setError(null);
              }}
              className={`rounded-md py-1.5 text-sm font-medium transition ${
                mode === "register"
                  ? "bg-tattva-surface text-tattva-text shadow-sm"
                  : "text-tattva-muted hover:text-tattva-text"
              }`}
            >
              Create Account
            </button>
          </div>

          <form onSubmit={handleSubmit} className="space-y-4">
            <div>
              <label htmlFor="auth-username" className="block text-xs font-medium text-tattva-muted">
                Username
              </label>
              <input
                id="auth-username"
                name="username"
                type="text"
                required
                minLength={3}
                autoComplete="username"
                value={username}
                onChange={(e) => setUsername(e.target.value)}
                className="mt-1 w-full rounded-lg border border-tattva-border bg-tattva-bg px-3 py-2 text-sm text-tattva-text"
                placeholder="e.g. aarav"
              />
            </div>

            {mode === "register" && (
              <div>
                <label htmlFor="auth-display" className="block text-xs font-medium text-tattva-muted">
                  Display Name
                </label>
                <input
                  id="auth-display"
                  name="display_name"
                  type="text"
                  value={displayName}
                  onChange={(e) => setDisplayName(e.target.value)}
                  className="mt-1 w-full rounded-lg border border-tattva-border bg-tattva-bg px-3 py-2 text-sm text-tattva-text"
                  placeholder="Aarav Sharma"
                />
              </div>
            )}

            <div>
              <label htmlFor="auth-password" className="block text-xs font-medium text-tattva-muted">
                Password
              </label>
              <input
                id="auth-password"
                name="password"
                type="password"
                required
                minLength={mode === "register" ? 8 : 1}
                autoComplete={mode === "login" ? "current-password" : "new-password"}
                value={password}
                onChange={(e) => setPassword(e.target.value)}
                className="mt-1 w-full rounded-lg border border-tattva-border bg-tattva-bg px-3 py-2 text-sm text-tattva-text"
                placeholder={mode === "register" ? "At least 8 characters" : "Enter password"}
              />
            </div>

            {error && (
              <div
                role="alert"
                className="rounded-lg border border-red-200 bg-red-50 px-3 py-2 text-xs text-red-800 dark:border-red-900 dark:bg-red-950/50 dark:text-red-200"
              >
                {error}
              </div>
            )}

            <Button type="submit" className="w-full" disabled={submitting}>
              {submitting
                ? "Authenticating..."
                : mode === "login"
                ? "Sign In to TATTVA"
                : "Create Personal Workspace"}
            </Button>
          </form>
        </Card>

        <p className="text-center text-xs text-tattva-muted">
          Evidence before eloquence · Trust before autonomy · User control before automation
        </p>
      </div>
    </div>
  );
}
