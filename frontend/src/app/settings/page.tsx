"use client";

import React, { useEffect, useState } from "react";
import { apiClient, ApiClientError } from "@/lib/api-client";
import { AuditLogRecord, AutonomyPolicy, ConnectorAccount, KillSwitchStatus } from "@/lib/types";
import { useAppContext } from "@/components/providers";
import { Badge, Button, Card } from "@/components/ui/primitives";

export default function SettingsPage() {
  const { user, setUser, logout, theme, toggleTheme, notify } = useAppContext();
  const [currentPassword, setCurrentPassword] = useState("");
  const [newPassword, setNewPassword] = useState("");
  const [changing, setChanging] = useState(false);
  const [rotating, setRotating] = useState(false);
  const [proactiveEnabled, setProactiveEnabled] = useState(true);
  const [quietStart, setQuietStart] = useState("");
  const [quietEnd, setQuietEnd] = useState("");
  const [maxDaily, setMaxDaily] = useState(10);
  const [savingPrefs, setSavingPrefs] = useState(false);
  const [auditLogs, setAuditLogs] = useState<AuditLogRecord[]>([]);
  const [connectors, setConnectors] = useState<ConnectorAccount[]>([]);
  const [connName, setConnName] = useState("");
  const [connUrl, setConnUrl] = useState("");
  const [connSecret, setConnSecret] = useState("");
  const [addingConn, setAddingConn] = useState(false);
  const [policies, setPolicies] = useState<AutonomyPolicy[]>([]);
  const [killSwitch, setKillSwitch] = useState<KillSwitchStatus | null>(null);
  const [polAction, setPolAction] = useState("create_personal_task");
  const [polDailyCap, setPolDailyCap] = useState(5);
  const [polConfirm, setPolConfirm] = useState(false);

  const reloadAutonomy = () => {
    void apiClient.listAutonomyPolicies().then((r) => setPolicies(r.policies || [])).catch(() => null);
    void apiClient.getKillSwitch().then((r) => setKillSwitch(r)).catch(() => null);
  };

  const reloadConnectors = () => {
    void apiClient
      .listConnectors()
      .then((res) => setConnectors(res.connectors || []))
      .catch(() => null);
  };

  useEffect(() => {
    void apiClient
      .getNotificationPreferences()
      .then((res) => {
        setProactiveEnabled(res.preferences.proactive_enabled);
        setQuietStart(res.preferences.quiet_hours_start || "");
        setQuietEnd(res.preferences.quiet_hours_end || "");
        setMaxDaily(res.preferences.max_daily_notifications || 10);
      })
      .catch(() => null);
    void apiClient
      .listAuditLogs(20)
      .then((res) => setAuditLogs(res.audit_logs || []))
      .catch(() => null);
    reloadConnectors();
    reloadAutonomy();
  }, []);

  async function handleAddConnector(e: React.FormEvent) {
    e.preventDefault();
    setAddingConn(true);
    try {
      await apiClient.createWebhookConnector({
        display_name: connName.trim(),
        endpoint_url: connUrl.trim(),
        signing_secret: connSecret,
      });
      setConnName("");
      setConnUrl("");
      setConnSecret("");
      reloadConnectors();
      notify("HTTPS Webhook connector saved (secret encrypted at rest).", "success");
    } catch (err) {
      notify(err instanceof ApiClientError ? err.detail : "Failed to add connector.", "error");
    } finally {
      setAddingConn(false);
    }
  }

  async function handleSavePrefs(e: React.FormEvent) {
    e.preventDefault();
    setSavingPrefs(true);
    try {
      await apiClient.updateNotificationPreferences({
        proactive_enabled: proactiveEnabled,
        quiet_hours_start: quietStart,
        quiet_hours_end: quietEnd,
        max_daily_notifications: maxDaily,
      });
      notify("Notification preferences saved.", "success");
    } catch (err) {
      notify(err instanceof ApiClientError ? err.detail : "Failed to save preferences.", "error");
    } finally {
      setSavingPrefs(false);
    }
  }

  async function handleChangePassword(e: React.FormEvent) {
    e.preventDefault();
    setChanging(true);
    try {
      await apiClient.changePassword({
        current_password: currentPassword,
        new_password: newPassword,
      });
      setCurrentPassword("");
      setNewPassword("");
      setUser(null);
      notify("Password updated and all sessions revoked. Please sign in again.", "success");
    } catch (err) {
      notify(err instanceof ApiClientError ? err.detail : "Password change failed.", "error");
    } finally {
      setChanging(false);
    }
  }

  async function handleRotateSession() {
    setRotating(true);
    try {
      const res = await apiClient.refreshSession();
      setUser(res.user);
      notify("Session token rotated safely.", "success");
    } catch (err) {
      notify(err instanceof ApiClientError ? err.detail : "Session rotation failed.", "error");
    } finally {
      setRotating(false);
    }
  }

  return (
    <div className="space-y-6">
      <div>
        <h1 className="text-2xl font-semibold tracking-tight">Settings</h1>
        <p className="mt-1 text-sm text-tattva-muted">
          Manage your profile, session security, password, and appearance.
        </p>
      </div>

      <div className="grid gap-6 lg:grid-cols-2">
        <Card className="space-y-3">
          <h2 className="text-sm font-semibold">Profile & Workspace</h2>
          <div className="space-y-2 text-sm">
            <div className="flex justify-between">
              <span className="text-tattva-muted">Username</span>
              <span className="font-medium">{user?.username}</span>
            </div>
            <div className="flex justify-between">
              <span className="text-tattva-muted">Display Name</span>
              <span className="font-medium">{user?.display_name}</span>
            </div>
            <div className="flex justify-between">
              <span className="text-tattva-muted">Role</span>
              <Badge tone="info">{user?.role}</Badge>
            </div>
            <div className="flex justify-between">
              <span className="text-tattva-muted">Tenant ID</span>
              <span className="font-mono text-xs">{user?.tenant_id}</span>
            </div>
          </div>
          <div className="flex flex-wrap gap-2 border-t border-tattva-border pt-3">
            <Button variant="secondary" size="sm" onClick={() => void handleRotateSession()} disabled={rotating}>
              {rotating ? "Rotating..." : "Rotate Session Token"}
            </Button>
            <Button variant="secondary" size="sm" onClick={toggleTheme}>
              Theme: {theme === "dark" ? "Dark" : "Light"}
            </Button>
            <Button variant="danger" size="sm" onClick={() => void logout()}>
              Sign Out
            </Button>
          </div>
        </Card>

        <Card>
          <h2 className="mb-3 text-sm font-semibold">Change Password</h2>
          <form onSubmit={handleChangePassword} className="space-y-3">
            <div>
              <label htmlFor="cur-pw" className="block text-xs font-medium text-tattva-muted">
                Current Password
              </label>
              <input
                id="cur-pw"
                type="password"
                required
                value={currentPassword}
                onChange={(e) => setCurrentPassword(e.target.value)}
                className="mt-1 w-full rounded-lg border border-tattva-border bg-tattva-bg px-3 py-2 text-sm"
              />
            </div>
            <div>
              <label htmlFor="new-pw" className="block text-xs font-medium text-tattva-muted">
                New Password
              </label>
              <input
                id="new-pw"
                type="password"
                required
                minLength={8}
                value={newPassword}
                onChange={(e) => setNewPassword(e.target.value)}
                className="mt-1 w-full rounded-lg border border-tattva-border bg-tattva-bg px-3 py-2 text-sm"
              />
            </div>
            <Button type="submit" disabled={changing}>
              {changing ? "Updating..." : "Update Password & Revoke Sessions"}
            </Button>
          </form>
        </Card>

        <Card className="lg:col-span-2">
          <h2 className="mb-3 text-sm font-semibold">Proactive & Notification Preferences</h2>
          <form onSubmit={handleSavePrefs} className="grid gap-3 sm:grid-cols-4">
            <label className="flex items-center gap-2 text-sm sm:col-span-4">
              <input
                type="checkbox"
                checked={proactiveEnabled}
                onChange={(e) => setProactiveEnabled(e.target.checked)}
              />
              <span>Enable proactive deadline & expiry recommendations</span>
            </label>
            <div>
              <label htmlFor="qh-start" className="block text-xs font-medium text-tattva-muted">
                Quiet Hours Start
              </label>
              <input
                id="qh-start"
                type="time"
                value={quietStart}
                onChange={(e) => setQuietStart(e.target.value)}
                className="mt-1 w-full rounded-lg border border-tattva-border bg-tattva-bg px-3 py-2 text-sm"
              />
            </div>
            <div>
              <label htmlFor="qh-end" className="block text-xs font-medium text-tattva-muted">
                Quiet Hours End
              </label>
              <input
                id="qh-end"
                type="time"
                value={quietEnd}
                onChange={(e) => setQuietEnd(e.target.value)}
                className="mt-1 w-full rounded-lg border border-tattva-border bg-tattva-bg px-3 py-2 text-sm"
              />
            </div>
            <div>
              <label htmlFor="max-daily" className="block text-xs font-medium text-tattva-muted">
                Max Daily Alerts
              </label>
              <input
                id="max-daily"
                type="number"
                min={1}
                max={100}
                value={maxDaily}
                onChange={(e) => setMaxDaily(Number(e.target.value) || 10)}
                className="mt-1 w-full rounded-lg border border-tattva-border bg-tattva-bg px-3 py-2 text-sm"
              />
            </div>
            <div className="flex items-end">
              <Button type="submit" disabled={savingPrefs}>
                {savingPrefs ? "Saving..." : "Save Preferences"}
              </Button>
            </div>
          </form>
        </Card>

        <Card className="lg:col-span-2">
          <h2 className="mb-3 text-sm font-semibold">External Webhook Connectors (HTTPS + HMAC-SHA256)</h2>
          <form onSubmit={handleAddConnector} className="mb-4 grid gap-3 sm:grid-cols-4">
            <input
              type="text"
              required
              value={connName}
              onChange={(e) => setConnName(e.target.value)}
              placeholder="Connector name"
              className="rounded-lg border border-tattva-border bg-tattva-bg px-3 py-2 text-sm"
            />
            <input
              type="url"
              required
              value={connUrl}
              onChange={(e) => setConnUrl(e.target.value)}
              placeholder="https://hooks.example.com/..."
              className="rounded-lg border border-tattva-border bg-tattva-bg px-3 py-2 text-sm"
            />
            <input
              type="password"
              required
              minLength={16}
              value={connSecret}
              onChange={(e) => setConnSecret(e.target.value)}
              placeholder="Signing secret (16+ chars)"
              className="rounded-lg border border-tattva-border bg-tattva-bg px-3 py-2 text-sm"
            />
            <Button type="submit" disabled={addingConn}>
              {addingConn ? "Validating..." : "Add Webhook"}
            </Button>
          </form>
          {connectors.length === 0 ? (
            <p className="text-xs text-tattva-muted">No connectors configured.</p>
          ) : (
            <ul className="divide-y divide-tattva-border text-xs">
              {connectors.map((c) => (
                <li key={c.id} className="flex flex-wrap items-center justify-between gap-2 py-2.5">
                  <div>
                    <div className="font-semibold">{c.display_name}</div>
                    <div className="text-tattva-muted">{c.endpoint_url}</div>
                  </div>
                  <div className="flex items-center gap-2">
                    <Badge tone={c.status === "connected" ? "success" : "danger"}>{c.status}</Badge>
                    {c.status !== "revoked" && (
                      <>
                        <Button
                          size="sm"
                          variant="secondary"
                          onClick={() =>
                            void apiClient.checkConnectorHealth(c.id).then(() => {
                              reloadConnectors();
                              notify("Connector health checked.", "info");
                            })
                          }
                        >
                          Health
                        </Button>
                        <Button
                          size="sm"
                          variant="danger"
                          onClick={() =>
                            void apiClient.disconnectConnector(c.id).then(() => {
                              reloadConnectors();
                              notify("Connector revoked and queued dispatches cancelled.", "info");
                            })
                          }
                        >
                          Revoke
                        </Button>
                      </>
                    )}
                  </div>
                </li>
              ))}
            </ul>
          )}
        </Card>

        <Card className="lg:col-span-2 space-y-4">
          <div className="flex flex-wrap items-center justify-between gap-2">
            <div>
              <h2 className="text-sm font-semibold">Governed Autonomy Policies (Level 0–1 Only) & Kill Switch</h2>
              <p className="text-xs text-tattva-muted">
                Level 2 and Level 3 actions always require explicit per-action approval.
              </p>
            </div>
            <Button
              size="sm"
              variant={killSwitch?.user_enabled ? "secondary" : "danger"}
              onClick={() => {
                const nextState = !killSwitch?.user_enabled;
                if (window.confirm(`Confirm ${nextState ? "ACTIVATING" : "DEACTIVATING"} your emergency autonomy kill switch?`)) {
                  void apiClient.setKillSwitch(nextState, "user").then(() => {
                    reloadAutonomy();
                    notify(`Emergency kill switch ${nextState ? "ENABLED" : "disabled"}.`, "info");
                  });
                }
              }}
            >
              {killSwitch?.user_enabled ? "Disable My Kill Switch" : "Emergency Kill Switch"}
            </Button>
          </div>

          <form
            onSubmit={(e) => {
              e.preventDefault();
              if (!polConfirm) {
                notify("Explicit confirmation checkbox is required.", "error");
                return;
              }
              void apiClient
                .createAutonomyPolicy({
                  action_type: polAction,
                  max_risk_level: 1,
                  max_daily_executions: polDailyCap,
                  explicit_confirmation: true,
                })
                .then(() => {
                  setPolConfirm(false);
                  reloadAutonomy();
                  notify("Autonomy policy created.", "success");
                })
                .catch((err) =>
                  notify(err instanceof ApiClientError ? err.detail : "Policy creation failed.", "error")
                );
            }}
            className="grid gap-3 sm:grid-cols-4"
          >
            <select
              aria-label="Policy action type"
              value={polAction}
              onChange={(e) => setPolAction(e.target.value)}
              className="rounded-lg border border-tattva-border bg-tattva-bg px-3 py-2 text-sm"
            >
              <option value="retrieve_summary">retrieve_summary (Level 0)</option>
              <option value="create_personal_task">create_personal_task (Level 1)</option>
              <option value="create_document_checklist">create_document_checklist (Level 1)</option>
            </select>
            <input
              type="number"
              min={1}
              max={100}
              value={polDailyCap}
              onChange={(e) => setPolDailyCap(Number(e.target.value) || 5)}
              className="rounded-lg border border-tattva-border bg-tattva-bg px-3 py-2 text-sm"
            />
            <label className="flex items-center gap-2 text-xs">
              <input
                type="checkbox"
                checked={polConfirm}
                onChange={(e) => setPolConfirm(e.target.checked)}
              />
              <span>Confirm policy scope</span>
            </label>
            <Button type="submit">Create Policy</Button>
          </form>

          {policies.length > 0 && (
            <ul className="divide-y divide-tattva-border text-xs">
              {policies.map((p) => (
                <li key={p.id} className="flex items-center justify-between gap-2 py-2">
                  <div>
                    <span className="font-semibold">{p.action_type}</span>{" "}
                    <span className="text-tattva-muted">
                      (max risk {p.max_risk_level}, {p.max_daily_executions}/day)
                    </span>
                  </div>
                  <div className="flex items-center gap-2">
                    <Badge tone={p.status === "active" ? "success" : "danger"}>{p.status}</Badge>
                    {p.status === "active" && (
                      <Button
                        size="sm"
                        variant="danger"
                        onClick={() =>
                          void apiClient.revokeAutonomyPolicy(p.id).then(() => {
                            reloadAutonomy();
                            notify("Policy revoked.", "info");
                          })
                        }
                      >
                        Revoke
                      </Button>
                    )}
                  </div>
                </li>
              ))}
            </ul>
          )}
        </Card>

        <Card className="lg:col-span-2">
          <h2 className="mb-3 text-sm font-semibold">Activity & Audit Log</h2>
          {auditLogs.length === 0 ? (
            <p className="text-xs text-tattva-muted">No audit events recorded yet.</p>
          ) : (
            <ul className="divide-y divide-tattva-border text-xs">
              {auditLogs.map((log) => (
                <li key={log.id} className="flex flex-wrap items-center justify-between gap-2 py-2">
                  <div>
                    <span className="font-semibold">{log.action}</span>{" "}
                    <span className="text-tattva-muted">
                      ({log.resource_type}: {log.resource_id})
                    </span>
                  </div>
                  <div className="flex items-center gap-2 text-tattva-muted">
                    {log.correlation_id && <Badge tone="neutral">{log.correlation_id}</Badge>}
                    <span>{new Date(log.created_at).toLocaleString()}</span>
                  </div>
                </li>
              ))}
            </ul>
          )}
        </Card>
      </div>
    </div>
  );
}
