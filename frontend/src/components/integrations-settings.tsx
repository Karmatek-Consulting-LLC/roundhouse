import { useCallback, useEffect, useMemo, useState } from "react";
import {
  api,
  type Integration,
  type IntegrationInput,
  type IntegrationKey,
  type IntegrationServerScope,
  type Team,
} from "@/lib/api";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { Textarea } from "@/components/ui/textarea";
import { Badge } from "@/components/ui/badge";
import { CopyButton } from "@/components/copy-button";
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "@/components/ui/card";
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from "@/components/ui/dialog";
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from "@/components/ui/select";
import { Table, TableBody, TableCell, TableHead, TableHeader, TableRow } from "@/components/ui/table";
import { KeyRound, Pencil, Plug, Plus, Trash2 } from "lucide-react";

const ABILITIES = [{ value: "catalog:read", label: "Read the MCP server catalog" }] as const;

const SCOPE_LABELS: Record<IntegrationServerScope, string> = {
  none: "No servers",
  all: "All servers",
  teams: "Servers owned by selected teams",
  servers: "Selected servers",
};

const EXPIRY_OPTIONS = [
  { value: "30", label: "30 days" },
  { value: "90", label: "90 days (recommended)" },
  { value: "180", label: "180 days" },
  { value: "365", label: "1 year" },
  { value: "never", label: "Never expires" },
];

const EMPTY_FORM: IntegrationInput = {
  name: "",
  description: "",
  abilities: ["catalog:read"],
  server_scope: "none",
  server_scope_ids: [],
  disabled: false,
};

function fmt(iso: string | null): string {
  return iso ? new Date(iso).toLocaleString() : "—";
}

/**
 * Platform Settings → Integrations. External systems (e.g. an agent platform)
 * get an integration key that can only read the MCP server catalog at
 * /api/integrations/v1 for the servers allowed here.
 */
export function IntegrationsCard() {
  const [items, setItems] = useState<Integration[]>([]);
  const [teams, setTeams] = useState<Team[]>([]);
  const [serverNames, setServerNames] = useState<string[]>([]);
  const [error, setError] = useState<string | null>(null);

  const [editing, setEditing] = useState<Integration | null>(null);
  const [formOpen, setFormOpen] = useState(false);
  const [form, setForm] = useState<IntegrationInput>(EMPTY_FORM);
  const [formError, setFormError] = useState<string | null>(null);
  const [saving, setSaving] = useState(false);

  const [keysFor, setKeysFor] = useState<Integration | null>(null);
  const [keyName, setKeyName] = useState("");
  const [keyExpiry, setKeyExpiry] = useState("90");
  const [keyBusy, setKeyBusy] = useState(false);
  const [keyError, setKeyError] = useState<string | null>(null);
  const [newKey, setNewKey] = useState<string | null>(null);

  const load = useCallback(async () => {
    try {
      const [rows, teamList, servers] = await Promise.all([
        api.listIntegrations(),
        api.listTeams().catch(() => [] as Team[]),
        api.listServers().catch(() => []),
      ]);
      setItems(rows);
      setTeams(teamList);
      setServerNames(servers.map((s) => s.name).sort());
      setKeysFor((cur) => (cur ? rows.find((r) => r.id === cur.id) ?? null : null));
    } catch (e) {
      setError(e instanceof Error ? e.message : "Failed to load integrations");
    }
  }, []);

  useEffect(() => {
    load();
  }, [load]);

  const teamName = useMemo(() => new Map(teams.map((t) => [t.id, t.name])), [teams]);

  function accessSummary(i: Integration): string {
    if (i.server_scope === "teams") {
      return `Teams: ${i.server_scope_ids.map((id) => teamName.get(id) ?? id).join(", ") || "none selected"}`;
    }
    if (i.server_scope === "servers") {
      return `${i.server_scope_ids.length} selected server${i.server_scope_ids.length === 1 ? "" : "s"}`;
    }
    return SCOPE_LABELS[i.server_scope];
  }

  function openCreate() {
    setEditing(null);
    setForm(EMPTY_FORM);
    setFormError(null);
    setFormOpen(true);
  }

  function openEdit(i: Integration) {
    setEditing(i);
    setForm({
      name: i.name,
      description: i.description,
      abilities: i.abilities,
      server_scope: i.server_scope,
      server_scope_ids: i.server_scope_ids,
      disabled: i.disabled,
    });
    setFormError(null);
    setFormOpen(true);
  }

  function toggleIn(list: string[], value: string): string[] {
    return list.includes(value) ? list.filter((v) => v !== value) : [...list, value];
  }

  async function save() {
    setSaving(true);
    setFormError(null);
    try {
      if (editing) await api.updateIntegration(editing.id, form);
      else await api.createIntegration(form);
      setFormOpen(false);
      await load();
    } catch (e) {
      setFormError(e instanceof Error ? e.message : "Save failed");
    } finally {
      setSaving(false);
    }
  }

  async function remove(i: Integration) {
    if (!confirm(`Delete integration "${i.name}"? All of its keys stop working immediately.`)) return;
    try {
      await api.deleteIntegration(i.id);
      await load();
    } catch (e) {
      setError(e instanceof Error ? e.message : "Delete failed");
    }
  }

  async function createKey() {
    if (!keysFor) return;
    setKeyBusy(true);
    setKeyError(null);
    try {
      const out = await api.createIntegrationKey(keysFor.id, {
        name: keyName.trim(),
        expires_in_days: keyExpiry === "never" ? null : Number(keyExpiry),
      });
      setNewKey(out.key);
      setKeyName("");
      setKeyExpiry("90");
      await load();
    } catch (e) {
      setKeyError(e instanceof Error ? e.message : "Failed to create key");
    } finally {
      setKeyBusy(false);
    }
  }

  async function revokeKey(k: IntegrationKey) {
    if (!keysFor || !confirm(`Revoke key ${k.display_prefix}…? It stops working immediately.`)) return;
    try {
      await api.revokeIntegrationKey(keysFor.id, k.id);
      await load();
    } catch (e) {
      setKeyError(e instanceof Error ? e.message : "Failed to revoke key");
    }
  }

  return (
    <Card>
      <CardHeader>
        <CardTitle className="flex items-center gap-2">
          <Plug className="h-5 w-5" />
          Integrations
        </CardTitle>
        <CardDescription>
          Let another system list this instance's MCP servers with an integration key, instead of copying URLs by
          hand. Keys can only read the catalog at{" "}
          <code className="rounded bg-muted px-1 text-xs">/api/integrations/v1/servers</code> for the servers you
          allow — never secrets, environment variables or source.
        </CardDescription>
      </CardHeader>
      <CardContent className="space-y-4">
        {error && <p className="text-sm text-destructive">{error}</p>}
        {items.length === 0 ? (
          <p className="text-sm text-muted-foreground">No integrations yet.</p>
        ) : (
          <div className="rounded-lg border">
            <Table>
              <TableHeader>
                <TableRow>
                  <TableHead>Name</TableHead>
                  <TableHead>Server access</TableHead>
                  <TableHead>Active keys</TableHead>
                  <TableHead>Last used</TableHead>
                  <TableHead className="text-right">Actions</TableHead>
                </TableRow>
              </TableHeader>
              <TableBody>
                {items.map((i) => {
                  const active = i.keys.filter((k) => k.status === "active");
                  const lastUsed = i.keys
                    .map((k) => k.last_used_at)
                    .filter((d): d is string => !!d)
                    .sort()
                    .pop() ?? null;
                  return (
                    <TableRow key={i.id}>
                      <TableCell>
                        <div className="font-medium">{i.name}</div>
                        {i.disabled && <Badge variant="secondary">Disabled</Badge>}
                      </TableCell>
                      <TableCell className="text-sm text-muted-foreground">{accessSummary(i)}</TableCell>
                      <TableCell className="tabular-nums">{active.length}</TableCell>
                      <TableCell className="text-sm text-muted-foreground">{fmt(lastUsed)}</TableCell>
                      <TableCell className="text-right">
                        <div className="flex justify-end gap-1">
                          <Button size="sm" variant="outline" onClick={() => { setKeysFor(i); setNewKey(null); setKeyError(null); }}>
                            <KeyRound className="mr-1 h-3.5 w-3.5" /> Keys
                          </Button>
                          <Button size="sm" variant="ghost" onClick={() => openEdit(i)} title="Edit">
                            <Pencil className="h-3.5 w-3.5" />
                          </Button>
                          <Button size="sm" variant="ghost" onClick={() => remove(i)} title="Delete">
                            <Trash2 className="h-3.5 w-3.5" />
                          </Button>
                        </div>
                      </TableCell>
                    </TableRow>
                  );
                })}
              </TableBody>
            </Table>
          </div>
        )}
        <Button size="sm" onClick={openCreate}>
          <Plus className="mr-1 h-4 w-4" /> Add integration
        </Button>
      </CardContent>

      {/* Create / edit */}
      <Dialog open={formOpen} onOpenChange={setFormOpen}>
        <DialogContent className="max-w-xl">
          <DialogHeader>
            <DialogTitle>{editing ? `Edit ${editing.name}` : "Add integration"}</DialogTitle>
            <DialogDescription>Choose what this system may read. It starts with access to no servers.</DialogDescription>
          </DialogHeader>
          <div className="grid gap-4">
            <div className="grid gap-1">
              <Label htmlFor="integ-name">Name</Label>
              <Input id="integ-name" value={form.name} placeholder="e.g. Agent platform (prod)"
                onChange={(e) => setForm({ ...form, name: e.target.value })} />
            </div>
            <div className="grid gap-1">
              <Label htmlFor="integ-desc">Description</Label>
              <Textarea id="integ-desc" value={form.description}
                onChange={(e) => setForm({ ...form, description: e.target.value })} />
            </div>
            <div className="grid gap-1">
              <Label>Abilities</Label>
              {ABILITIES.map((a) => (
                <label key={a.value} className="flex items-center gap-2 text-sm">
                  <input type="checkbox" checked={form.abilities.includes(a.value)}
                    onChange={() => setForm({ ...form, abilities: toggleIn(form.abilities, a.value) })} />
                  {a.label}
                </label>
              ))}
            </div>
            <div className="grid gap-1">
              <Label>Server access</Label>
              <Select value={form.server_scope}
                onValueChange={(v) => setForm({ ...form, server_scope: v as IntegrationServerScope, server_scope_ids: [] })}>
                <SelectTrigger><SelectValue /></SelectTrigger>
                <SelectContent>
                  {(Object.keys(SCOPE_LABELS) as IntegrationServerScope[]).map((s) => (
                    <SelectItem key={s} value={s}>{SCOPE_LABELS[s]}</SelectItem>
                  ))}
                </SelectContent>
              </Select>
              {(form.server_scope === "teams" || form.server_scope === "servers") && (
                <div className="mt-1 max-h-48 overflow-y-auto rounded-md border p-2 space-y-1">
                  {(form.server_scope === "teams"
                    ? teams.map((t) => ({ value: t.id, label: t.name }))
                    : serverNames.map((n) => ({ value: n, label: n }))
                  ).map((o) => (
                    <label key={o.value} className="flex items-center gap-2 text-sm">
                      <input type="checkbox" checked={form.server_scope_ids.includes(o.value)}
                        onChange={() => setForm({ ...form, server_scope_ids: toggleIn(form.server_scope_ids, o.value) })} />
                      <span className={form.server_scope === "servers" ? "font-mono text-xs" : ""}>{o.label}</span>
                    </label>
                  ))}
                </div>
              )}
            </div>
            <label className="flex items-center gap-2 text-sm">
              <input type="checkbox" checked={form.disabled}
                onChange={(e) => setForm({ ...form, disabled: e.target.checked })} />
              Disabled (all of this integration's keys are rejected)
            </label>
            {formError && <p className="text-sm text-destructive">{formError}</p>}
          </div>
          <DialogFooter>
            <Button variant="outline" onClick={() => setFormOpen(false)}>Cancel</Button>
            <Button onClick={save} disabled={saving || !form.name.trim()}>{saving ? "Saving…" : "Save"}</Button>
          </DialogFooter>
        </DialogContent>
      </Dialog>

      {/* Keys */}
      <Dialog open={!!keysFor} onOpenChange={(open) => { if (!open) { setKeysFor(null); setNewKey(null); } }}>
        <DialogContent className="max-w-3xl">
          <DialogHeader>
            <DialogTitle>Keys for {keysFor?.name}</DialogTitle>
            <DialogDescription>
              The system sends <code className="text-xs">Authorization: Bearer &lt;key&gt;</code>. Create a new key
              before revoking an old one to rotate without downtime.
            </DialogDescription>
          </DialogHeader>

          {newKey && (
            <div className="rounded-lg border border-amber-500/40 bg-amber-500/10 p-3 text-sm">
              <p className="mb-2 font-medium">Copy this key now — it won't be shown again.</p>
              <div className="flex items-center gap-2">
                <code className="flex-1 break-all rounded bg-muted px-2 py-1 font-mono text-xs">{newKey}</code>
                <CopyButton value={newKey} title="Copy key" />
              </div>
            </div>
          )}

          <div className="flex flex-wrap items-end gap-2">
            <div className="grid gap-1 flex-1 min-w-[12rem]">
              <Label htmlFor="key-name">Key label</Label>
              <Input id="key-name" value={keyName} placeholder="e.g. prod-2026-12" onChange={(e) => setKeyName(e.target.value)} />
            </div>
            <div className="grid gap-1 w-56">
              <Label>Expires</Label>
              <Select value={keyExpiry} onValueChange={setKeyExpiry}>
                <SelectTrigger><SelectValue /></SelectTrigger>
                <SelectContent>
                  {EXPIRY_OPTIONS.map((o) => <SelectItem key={o.value} value={o.value}>{o.label}</SelectItem>)}
                </SelectContent>
              </Select>
            </div>
            <Button onClick={createKey} disabled={keyBusy}>
              <Plus className="mr-1 h-4 w-4" /> {keyBusy ? "Creating…" : "Create key"}
            </Button>
          </div>
          {keyExpiry === "never" && (
            <p className="text-xs text-amber-700 dark:text-amber-400">
              A key that never expires stays valid until revoked. Prefer an expiry and rotate.
            </p>
          )}
          {keyError && <p className="text-sm text-destructive">{keyError}</p>}

          <div className="max-h-72 overflow-y-auto rounded-lg border">
            <Table>
              <TableHeader>
                <TableRow>
                  <TableHead>Key</TableHead>
                  <TableHead>Status</TableHead>
                  <TableHead>Expires</TableHead>
                  <TableHead>Last used</TableHead>
                  <TableHead className="text-right" />
                </TableRow>
              </TableHeader>
              <TableBody>
                {(keysFor?.keys ?? []).length === 0 && (
                  <TableRow>
                    <TableCell colSpan={5} className="text-center text-sm text-muted-foreground">No keys yet.</TableCell>
                  </TableRow>
                )}
                {(keysFor?.keys ?? []).map((k) => (
                  <TableRow key={k.id}>
                    <TableCell>
                      <code className="font-mono text-xs">{k.display_prefix}…</code>
                      {k.name && <div className="text-xs text-muted-foreground">{k.name}</div>}
                    </TableCell>
                    <TableCell>
                      <Badge variant={k.status === "active" ? "default" : "secondary"}>{k.status}</Badge>
                    </TableCell>
                    <TableCell className="text-xs text-muted-foreground">{k.expires_at ? fmt(k.expires_at) : "Never"}</TableCell>
                    <TableCell className="text-xs text-muted-foreground">
                      {fmt(k.last_used_at)}
                      {k.last_used_ip && <div>from {k.last_used_ip}</div>}
                    </TableCell>
                    <TableCell className="text-right">
                      {k.status === "active" && (
                        <Button size="sm" variant="ghost" onClick={() => revokeKey(k)}>Revoke</Button>
                      )}
                    </TableCell>
                  </TableRow>
                ))}
              </TableBody>
            </Table>
          </div>
        </DialogContent>
      </Dialog>
    </Card>
  );
}
