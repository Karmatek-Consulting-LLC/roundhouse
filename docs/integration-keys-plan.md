# Integration keys: system-level catalog and linking for external platforms

**Status:** decisions recorded in §10 (2026-12-13). E1 implemented in #62; E2/E3 wait on Q1.
**Motivating request (Valkyrie, James Kemp):**

> "Valkyrie has a system level integration with roundhouse using apikeys that allows us to see
> all the mcps that roundhouse hosts and allows us to just check a box to link the one we need
> to attach to an incubator, instead of having to go in and copy/paste urls and auth tokens and
> stuff."

The feature is deliberately generic. Roundhouse is a public project, so nothing below is
Valkyrie-specific: "Valkyrie" is just the first **integration**, meaning another system that
manages its own use of a Roundhouse instance (dev, lab or prod) through an admin-issued key.

---

## 1. What the request breaks down into

| Need | Today | Gap |
|---|---|---|
| **See** every MCP server a Roundhouse instance hosts | Only a logged-in human can see servers, and only their own or their team's (super-admins see all) | No machine credential for listing, and no stable, documented catalog API |
| **Link** a server without copy-pasting URL and token | The UI shows the URL; a person creates an `mcps_` token in the server's Auth panel and pastes it into the other system | No API an integration can call to obtain working credentials for a server |
| **Gated:** only that system, only what an admin allowed | Login tokens (`personal_access_tokens`) carry `abilities = "*"`, which is never enforced, and can't be listed or revoked | No scoped, revocable, auditable credential |

## 2. Relationship to the OAuth / ID-JAG work (read this first)

`docs/mcp-auth-id-jag.md` and the unmerged branch `oauth-as-rc` (tag `v0.4.0-rc.4`) already
design and largely build the **data path** for Valkyrie:

- Valkyrie becomes a registered **confidential OAuth client**.
- It exchanges a user's Entra ID token at `POST /oauth/token` (jwt-bearer grant). In return it
  gets a short-lived JWT audience-bound to one server (`aud = /s/<name>/mcp`) and scoped to that
  user's grants.
- Generated servers verify those JWTs against Roundhouse's JWKS, alongside static `mcps_` tokens.

That solves the **"auth tokens"** half of the request better than any API-key scheme could: tokens
are per user (attributable), per server (audience-bound) and short-lived, with nothing pasted
anywhere.

What it does **not** cover is the **"see all the MCPs and check a box"** half. There's no
catalog API for a system client, so Valkyrie still has to learn each server's URL some other way.

**So this design adds the control plane (catalog and link) and reuses the OAuth data path for
credentials.** It also defines a fallback credential path for instances that don't run the OAuth
server.

```mermaid
flowchart LR
    subgraph control["Control plane (this design)"]
        K["Integration key<br/>(admin-issued, scoped)"] --> C["GET /api/integrations/v1/servers<br/>catalog: name, description,<br/>URL, tools, scopes, auth methods"]
    end
    subgraph data["Data path"]
        O["Preferred: OAuth jwt-bearer<br/>(oauth-as-rc) per user, per server"]
        S["Fallback: static mcps_ token<br/>issued to the integration"]
    end
    C -->|"user ticks a box in Valkyrie"| O
    C -.->|"if OAuth not enabled"| S
    O --> M["MCP server /s/name/mcp"]
    S --> M
```

## 3. Concepts

**Integration:** a named external system, e.g. "Valkyrie (prod)". It is created by a
**super-admin** in Platform Settings → Integrations, and it is not a user.

**Integration key:** the integration's credential for the Roundhouse **management API**.

| Property | Value |
|---|---|
| Format | `rhik_<id>_<secret>`, prefixed so secret scanners and log redaction can recognise it |
| Storage | SHA-256 of the secret only; the plaintext is shown **once** at creation |
| Rotation | Several keys per integration, so a new key can overlap the old one, then the old one is revoked |
| Expiry | Optional `expires_at`; a 90-day default is suggested, see open question Q4 |
| Tracking | `last_used_at` and `last_used_ip`, updated (throttled) on each use |
| Revocation | Immediate, since it's checked on every request |

**Abilities** are granted per integration and enforced, unlike PAT `abilities`:

| Ability | Grants |
|---|---|
| `catalog:read` | List servers and read their catalog entries |
| `tokens:issue` | Fallback path only: issue/revoke static `mcps_` tokens on servers in its allowlist |

**Server allowlist** (per integration): either *all servers*, or servers owned by members of
selected **teams**, or an explicit list. The default is **none**, so an admin has to choose.
Every endpoint filters by this list.

## 4. Management API (new router, `/api/integrations/v1`)

Authenticated with `Authorization: Bearer rhik_...`. This router accepts **only** integration
keys, and the rest of the API never accepts them. The two principal types can't be confused: an
integration key can't create servers, read env vars, export specs or touch users, because no
other route resolves it. Versioning the path makes it a stable contract for external systems.

### `GET /api/integrations/v1/servers` (`catalog:read`)

Returns allowlisted servers only, and only ones that have been deployed at least once.

```json
[
  {
    "name": "nsot-site-info",
    "description": "Site and circuit lookups from the network source of truth",
    "url": "https://mcp.cns.va.gov/s/nsot-site-info/mcp",
    "status": "running",
    "owner_team": "network",
    "updated_at": "2026-12-10T18:04:11Z",
    "primitives": [
      {"kind": "tool", "name": "search_sites", "description": "...", "scopes": ["sites:read"]}
    ],
    "scopes": [{"name": "sites:read", "description": "..."}],
    "auth": {
      "oauth": {"resource": "https://mcp.cns.va.gov/s/nsot-site-info/mcp",
                "token_endpoint": "https://mcp.cns.va.gov/oauth/token"},
      "static_token": {"issuable": true}
    }
  }
]
```

- **Never included:** env vars, secrets, source code, assets, owner emails, tokens.
- **Primitives:** disabled and archived primitives are left out (see PR #57).
- **`auth.oauth`:** present only when the instance runs the OAuth server.
- **`auth.static_token.issuable`:** true only when the integration has `tokens:issue`.
- **Change detection:** `ETag` / `If-None-Match`, so an integration can poll cheaply. Webhooks
  could come later.

### `GET /api/integrations/v1/servers/{name}` (`catalog:read`)

A single catalog entry. Returns 404, not 403, for servers outside the allowlist, so existence
doesn't leak.

### Fallback credential path (`tokens:issue`)

This is for instances without the OAuth server, or for systems that can't do per-user exchange.

- `POST /api/integrations/v1/servers/{name}/tokens`, with body `{ "scopes": [...] }`.
  - Mints an `mcps_` token named `integration:<integration-name>`.
  - Requested scopes must exist on the server, and an admin can cap them per integration.
  - The plaintext is returned once.
- `DELETE /api/integrations/v1/servers/{name}/tokens/{id}` revokes a token. An integration can
  only revoke tokens it issued.
- `GET .../tokens` lists the integration's own tokens on that server, metadata only.

Known limitations of the fallback path, which the OAuth path doesn't have:

1. **Activation needs a redeploy.** Static tokens are baked into the generated server at build
   time (`server_auth.mint_token` sets `redeploy_required_at`). Options: (a) report
   `"status": "pending_redeploy"` until the server is redeployed; (b) trigger the redeploy
   automatically. Recommendation: (a), because an external system shouldn't be able to restart
   someone's server. See Q3.
2. **No per-user attribution.** Every call through the token looks like "the integration". The
   integration must enforce its own per-user access.
3. **Long-lived.** Tokens live until revoked, so revoking the integration must revoke them all.

Because of these, `tokens:issue` is **off by default** and labelled as the fallback in the UI.

## 5. Security properties

| Threat | Mitigation |
|---|---|
| Key leak | Hashed at rest; shown once; prefixed for secret scanning; expiry; rotation with overlap; instant revocation; `last_used_ip` shown in the UI |
| Over-broad access | Separate principal accepted by one router only; enforced abilities; server allowlist defaults to none; never returns secrets, env or source |
| Enumeration | 404 for non-allowlisted servers; per-key rate limit on the integrations router |
| Abuse of the fallback | `tokens:issue` off by default; scope caps; tokens tagged with the issuing integration; revoking the integration revokes its tokens (and flags redeploys) |
| Audit | Every call to the integrations router is logged (`integration.catalog_read`, `integration.token_issue`, `integration.token_revoke`) with integration name, key id and IP. Admin actions are logged (`integration.create`, `key_create`, `key_revoke`, `allowlist_update`) |
| Transport | HTTPS only, as for the rest of the API. Keys go in the `Authorization` header, never in the query string |

## 6. Data model (additions)

```text
integrations          id, name (unique), description, abilities (JSON list),
                      server_scope ('all' | 'teams' | 'servers' | 'none'),
                      server_scope_ids (JSON), max_token_scopes (JSON, nullable),
                      created_by, created_at, disabled_at
integration_keys      id, integration_id → integrations, key_hash (unique), display_prefix,
                      expires_at, last_used_at, last_used_ip, created_by, created_at, revoked_at
server_tokens         + issued_by_integration_id (nullable FK) — ties fallback tokens to their
                        issuer for listing and revocation
```

One Alembic migration. There are no changes to existing tables beyond the nullable column.

## 7. UI

**Platform Settings → Integrations** (super-admin only):

- List integrations, showing name, abilities, server scope, number of active keys, and last used.
- Create or edit an integration: abilities checkboxes (`tokens:issue` labelled *fallback*),
  server allowlist (all / teams / specific servers), and an optional scope cap.
- Keys: create (shown once, with a copy button), set expiry, revoke, and see last used time and IP.

**Each server's Auth panel:** fallback tokens issued by an integration are shown with an
"issued by *Valkyrie*" badge, so owners can see and revoke them.

## 8. What the integrating system does (e.g. Valkyrie)

1. An admin creates the integration in Roundhouse and gives Valkyrie a key.
2. Valkyrie calls `GET /api/integrations/v1/servers` (polling with `ETag`) and shows the catalog
   with checkboxes.
3. A user ticks a server for an incubator. Valkyrie stores the server's `url` and its `auth`
   block. There's no copy-paste.
4. Calls go one of two ways:
   - **OAuth enabled:** per user, per server, Valkyrie exchanges the user's Entra token at
     `auth.oauth.token_endpoint` with `resource = auth.oauth.resource`, as already designed in
     `mcp-auth-id-jag.md` §7.
   - **Fallback:** Valkyrie calls `POST .../tokens` once per server, stores the token encrypted,
     and uses it once its status is `active`.

## 9. Proposed delivery (separate PRs)

| PR | Contents | Depends on |
|---|---|---|
| **E1** | `integrations` and `integration_keys` tables, key auth dependency, super-admin UI, `GET /api/integrations/v1/servers[/{name}]` catalog with allowlist, audit, tests | none |
| **E2** | Fallback `tokens:issue` endpoints, `issued_by_integration_id`, Auth-panel badge, revoke-on-integration-revoke | E1 |
| **E3** | `auth.oauth` block in the catalog | `oauth-as-rc` merged |

E1 is useful on its own: Valkyrie can list and link servers immediately. E2 or E3 decides how
credentials are obtained, depending on whether `oauth-as-rc` merges first.

## 10. Open questions and decisions

| # | Question | Decision (2026-12-13) |
|---|---|---|
| Q1 | What is the status of `oauth-as-rc`? Is it planned to merge, and on which environments? This decides whether E2 (static tokens) is worth building | **Unknown.** Build E1 now; choose E2 vs E3 once known |
| Q2 | Should the catalog include servers that aren't running (stopped / never deployed)? | **Yes:** include stopped servers with `status`, exclude never-deployed ones |
| Q3 | For fallback tokens: mark them pending until a human redeploys, or auto-redeploy? | **Wait** for a human redeploy; no automatic restarts by external systems |
| Q4 | Default key expiry? | **90 days**, with an explicit never-expires option |
| Q5 | Should team admins (not only super-admins) be able to create integrations scoped to their own team's servers? | **Super-admins only** |
| Q6 | Expose primitive input schemas in the catalog (needed if the integration wants to show tool arguments)? | **Yes**, include tool (and prompt) parameters |
