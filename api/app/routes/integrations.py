"""Read-only MCP server catalog for external systems (/api/integrations/v1).

Authenticated ONLY by integration keys (`Authorization: Bearer rhik_...`);
no other router accepts them and this router accepts nothing else. Returns
non-secret metadata for the servers on the integration's allowlist: never env
vars, secrets, source, assets, tokens or owner emails.
"""
from __future__ import annotations

import hashlib
import json
import time
from collections import defaultdict, deque
from datetime import datetime, timedelta, timezone

from fastapi import APIRouter, Depends, Header, HTTPException, Request, Response
from fastapi.responses import JSONResponse
from sqlalchemy.orm import Session

from app import logbook
from app.db import get_db
from app.models import IntegrationKey, Server, ServerOwner, ServerScope, ServerToken, Team, TeamMembership
from app.services import integrations as svc
from app.services.server_service import get_server_service

router = APIRouter(prefix="/api/integrations/v1", tags=["integrations"])

# Per-key request budget (per API worker process).
RATE_LIMIT_PER_MINUTE = 120
_recent_calls: dict[int, deque] = defaultdict(deque)
_LAST_USED_WRITE_INTERVAL = timedelta(seconds=60)


def _rate_ok(key_id: int) -> bool:
    now = time.monotonic()
    calls = _recent_calls[key_id]
    while calls and now - calls[0] > 60:
        calls.popleft()
    if len(calls) >= RATE_LIMIT_PER_MINUTE:
        return False
    calls.append(now)
    return True


def current_integration_key(
    request: Request,
    authorization: str | None = Header(default=None),
    db: Session = Depends(get_db),
) -> IntegrationKey:
    raw = authorization[7:].strip() if authorization and authorization[:7].lower() == "bearer " else None
    key = svc.resolve_key(db, raw)
    if key is None:
        logbook.record(
            logbook.CONTEXT_INTEGRATION, "integration.auth", logbook.OUTCOME_DENIED,
            request=request, message="Invalid, expired or revoked integration key",
        )
        raise HTTPException(status_code=401, detail="Invalid integration key",
                            headers={"WWW-Authenticate": "Bearer"})
    if not _rate_ok(key.id):
        raise HTTPException(status_code=429, detail="Rate limit exceeded", headers={"Retry-After": "60"})
    now = datetime.now(timezone.utc)
    last = svc.as_utc(key.last_used_at)
    if last is None or now - last > _LAST_USED_WRITE_INTERVAL:
        key.last_used_at = now
        # Behind Traefik the socket peer is the proxy; record the forwarded client.
        key.last_used_ip = logbook.client_ip(request)
    return key


def _require(key: IntegrationKey, ability: str) -> None:
    if ability not in (key.integration.abilities or []):
        raise HTTPException(status_code=403, detail=f"Integration lacks the '{ability}' ability")


def _primitive_out(p: dict) -> dict:
    out = {
        "kind": p.get("kind"),
        "name": p.get("name"),
        "description": p.get("description") or "",
        "scopes": [s for s in (p.get("scopes") or []) if isinstance(s, str)],
    }
    if p.get("kind") in ("tool", "prompt"):
        out["parameters"] = [x for x in (p.get("parameters") or []) if isinstance(x, dict)]
    if p.get("kind") == "resource":
        out["uri"] = p.get("uri")
        out["mime_type"] = p.get("mime_type")
    if p.get("kind") == "resource_template":
        out["uri_template"] = p.get("uri_template")
        out["mime_type"] = p.get("mime_type")
    return out


def _catalog(db: Session, names: list[str]) -> list[dict]:
    """Catalog entries for `names`, skipping never-deployed servers."""
    from app.routes.servers import _docker_snapshot

    if not names:
        return []
    service = get_server_service()
    base = service.base_url(db)
    scopes: dict[str, list[dict]] = defaultdict(list)
    for s in db.query(ServerScope).filter(ServerScope.server_name.in_(names)).order_by(ServerScope.name):
        scopes[s.server_name].append({"name": s.name, "description": s.description or ""})
    with_tokens = {n for (n,) in db.query(ServerToken.server_name).filter(ServerToken.server_name.in_(names)).distinct()}
    updated = dict(db.query(Server.name, Server.updated_at).filter(Server.name.in_(names)).all())
    owners = dict(db.query(ServerOwner.server_name, ServerOwner.owner_id).filter(ServerOwner.server_name.in_(names)).all())
    teams_by_user: dict[str, list[str]] = defaultdict(list)
    for user_id, team_name in (
        db.query(TeamMembership.user_id, Team.name)
        .join(Team, Team.id == TeamMembership.team_id)
        .filter(TeamMembership.user_id.in_(list(owners.values())))
        .order_by(Team.name)
    ):
        teams_by_user[str(user_id)].append(team_name)

    out = []
    for name in names:
        status = _docker_snapshot(name).get("status") or "unknown"
        if status == "not_deployed":
            continue
        spec = service.store.load(name)
        prims = spec.primitives if spec else []
        ts = updated.get(name)
        out.append({
            "name": name,
            "description": spec.description if spec else "",
            "url": f"{base}/s/{name}/mcp",
            "status": status,
            "teams": teams_by_user.get(str(owners.get(name)), []),
            "updated_at": svc.as_utc(ts).isoformat() if ts else None,
            "primitives": [
                _primitive_out(p) for p in prims
                if isinstance(p, dict) and not p.get("archived") and not p.get("disabled")
            ],
            "scopes": scopes.get(name, []),
            # Whether callers need a bearer token; how to obtain one is a later phase.
            "auth": {"required": name in with_tokens},
        })
    return out


def _etag_response(request: Request, body) -> Response:
    raw = json.dumps(body, sort_keys=True, separators=(",", ":"), default=str).encode()
    etag = '"' + hashlib.sha256(raw).hexdigest()[:32] + '"'
    if request.headers.get("if-none-match") == etag:
        return Response(status_code=304, headers={"ETag": etag})
    return JSONResponse(content=body, headers={"ETag": etag})


def _log_read(db: Session, request: Request, key: IntegrationKey, what: str, count: int) -> None:
    logbook.record(
        logbook.CONTEXT_INTEGRATION, "integration.catalog_read", logbook.OUTCOME_SUCCESS,
        request=request, message=f"{key.integration.name} read {what}",
        detail={"integration": key.integration.name, "key_id": key.id, "servers": count},
        db=db,
    )


@router.get("/servers")
def list_servers(
    request: Request,
    key: IntegrationKey = Depends(current_integration_key),
    db: Session = Depends(get_db),
):
    _require(key, svc.ABILITY_CATALOG_READ)
    body = _catalog(db, svc.visible_server_names(db, key.integration))
    _log_read(db, request, key, "the server catalog", len(body))
    return _etag_response(request, body)


@router.get("/servers/{name}")
def get_server(
    name: str,
    request: Request,
    key: IntegrationKey = Depends(current_integration_key),
    db: Session = Depends(get_db),
):
    _require(key, svc.ABILITY_CATALOG_READ)
    # 404 (not 403) outside the allowlist so existence doesn't leak.
    entries = _catalog(db, [name]) if name in svc.visible_server_names(db, key.integration) else []
    if not entries:
        raise HTTPException(status_code=404, detail="Server not found")
    _log_read(db, request, key, f"server {name}", 1)
    return _etag_response(request, entries[0])
