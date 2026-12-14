"""Integration keys (E1): key lifecycle, allowlist, and the read-only catalog."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from pydantic import ValidationError
from sqlalchemy import BigInteger, create_engine
from sqlalchemy.ext.compiler import compiles
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

import app.models  # noqa: F401 - register tables on Base.metadata
import app.routes.integrations as catalog_routes
import app.routes.servers as servers_routes
from app.auth import resolve_token
from app.db import Base, get_db
from app.models import Integration, Server, ServerOwner, ServerScope, ServerToken, Team, TeamMembership, User
from app.routes import integrations_admin as admin
from app.services import integrations as svc
from app.services.spec import EnvVar, ServerSpec


# SQLite only auto-increments an INTEGER PRIMARY KEY (still 64-bit); Postgres is unaffected.
@compiles(BigInteger, "sqlite")
def _sqlite_bigint(type_, compiler, **kw):
    return "INTEGER"


@pytest.fixture
def db():
    engine = create_engine(
        "sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool
    )
    Base.metadata.create_all(engine)
    session = sessionmaker(engine, autoflush=False, future=True)()
    try:
        yield session
    finally:
        session.close()
        Base.metadata.drop_all(engine)


def _user(db, email, role="user"):
    u = User(email=email, display_name=email, role=role, auth_source="local", password_hash="x")
    db.add(u)
    db.flush()
    return u


@pytest.fixture
def world(db, monkeypatch):
    """Three servers: alpha (team net), beta (other owner), ghost (never deployed)."""
    admin_user = _user(db, "admin@x", role="superadmin")
    netter = _user(db, "net@x")
    other = _user(db, "other@x")
    team = Team(name="net", description="")
    db.add(team)
    db.flush()
    db.add(TeamMembership(user_id=netter.id, team_id=team.id, role="member"))
    for name, owner in (("alpha", netter), ("beta", other), ("ghost", other)):
        db.add(ServerOwner(server_name=name, owner_id=owner.id))
        db.add(Server(name=name, spec={}, mode="structured"))
    db.add(ServerScope(server_name="alpha", name="sites:read", description="Read sites"))
    db.add(ServerToken(server_name="alpha", name="t", token="enc", display_prefix="mcps_x", scopes=[]))
    db.flush()

    specs = {
        "alpha": ServerSpec(
            name="alpha", description="Alpha server",
            env_vars=[EnvVar(name="API_KEY", value="super-secret", secret=True)],
            source="print('secret source')",
            primitives=[
                {"kind": "tool", "name": "search", "description": "Search", "scopes": ["sites:read"],
                 "parameters": [{"name": "q", "type": "str"}], "code": "return 'secret code'"},
                {"kind": "tool", "name": "hidden", "disabled": True, "code": "return 1"},
                {"kind": "tool", "name": "gone", "archived": True, "discovered": True},
                {"kind": "resource", "name": "doc", "uri": "x://doc", "mime_type": "text/plain", "code": "x"},
            ],
        ),
        "beta": ServerSpec(name="beta", description="Beta"),
        "ghost": ServerSpec(name="ghost"),
    }

    class _Store:
        def load(self, name):
            return specs.get(name)

    class _Svc:
        store = _Store()

        def base_url(self, _db):
            return "https://rh.example"

    monkeypatch.setattr(catalog_routes, "get_server_service", lambda: _Svc())
    monkeypatch.setattr(
        servers_routes, "_docker_snapshot",
        lambda name: {"status": {"alpha": "running", "beta": "stopped"}.get(name, "not_deployed")},
    )
    return {"admin": admin_user, "team": team}


def _integration(db, world, **kw):
    payload = admin.IntegrationIn(name=kw.pop("name", "Valkyrie"), **kw)
    out = admin.create_integration(payload, admin=world["admin"], db=db)
    return db.get(Integration, out["id"])


def _client(db) -> TestClient:
    app = FastAPI()
    app.include_router(catalog_routes.router)
    app.dependency_overrides[get_db] = lambda: db
    catalog_routes._recent_calls.clear()
    return TestClient(app)


def _key(db, world, integration, **kw):
    out = admin.create_key(integration.id, admin.KeyIn(**kw), admin=world["admin"], db=db)
    return out


# ---- Keys ----

def test_key_lifecycle(db, world):
    integ = _integration(db, world, server_scope="all")
    out = _key(db, world, integ)
    plaintext = out["key"]
    assert plaintext.startswith("rhik_") and out["status"] == "active"
    assert plaintext.startswith(out["display_prefix"]) and len(out["display_prefix"]) < 20
    # Default expiry is 90 days.
    exp = datetime.fromisoformat(out["expires_at"])
    assert timedelta(days=89) < exp - datetime.now(timezone.utc) <= timedelta(days=90)

    assert svc.resolve_key(db, plaintext).id == out["id"]
    for bad in (None, "", "rhik_", "rhik_x_y", f"rhik_{out['id']}_wrong", plaintext + "x", "mcps_abc"):
        assert svc.resolve_key(db, bad) is None, bad
    # The secret itself is never stored.
    row = integ.keys[0]
    assert plaintext.split("_", 2)[2] not in (row.key_hash, row.display_prefix)

    admin.revoke_key(integ.id, out["id"], admin=world["admin"], db=db)
    assert svc.resolve_key(db, plaintext) is None


def test_no_expiry_option_and_expired_and_disabled(db, world):
    integ = _integration(db, world, server_scope="all")
    forever = _key(db, world, integ, expires_in_days=None)
    assert forever["expires_at"] is None
    assert svc.resolve_key(db, forever["key"]) is not None

    soon = _key(db, world, integ, expires_in_days=1)
    row = next(k for k in integ.keys if k.id == soon["id"])
    row.expires_at = datetime.now(timezone.utc) - timedelta(seconds=1)
    db.flush()
    assert svc.resolve_key(db, soon["key"]) is None
    assert svc.key_status(row) == "expired"

    admin.update_integration(
        integ.id, admin.IntegrationIn(name="Valkyrie", server_scope="all", disabled=True),
        admin=world["admin"], db=db,
    )
    assert svc.resolve_key(db, forever["key"]) is None


def test_integration_keys_are_not_user_tokens(db, world):
    integ = _integration(db, world, server_scope="all")
    plaintext = _key(db, world, integ)["key"]
    assert resolve_token(db, f"Bearer {plaintext}") is None


def test_validation(db, world):
    with pytest.raises(ValidationError):
        admin.IntegrationIn(name="x", abilities=["tokens:everything"])
    with pytest.raises(ValidationError):
        admin.IntegrationIn(name="   ")
    with pytest.raises(ValidationError):
        admin.KeyIn(expires_in_days=0)
    _integration(db, world)
    with pytest.raises(Exception) as exc:
        _integration(db, world)
    assert getattr(exc.value, "status_code", None) == 409


# ---- Allowlist ----

def test_visible_server_names_by_scope(db, world):
    integ = _integration(db, world)
    assert svc.visible_server_names(db, integ) == []  # default: none
    integ.server_scope = "all"
    assert svc.visible_server_names(db, integ) == ["alpha", "beta", "ghost"]
    integ.server_scope, integ.server_scope_ids = "servers", ["beta", "nope"]
    assert svc.visible_server_names(db, integ) == ["beta"]
    integ.server_scope, integ.server_scope_ids = "teams", [world["team"].id]
    assert svc.visible_server_names(db, integ) == ["alpha"]


# ---- Catalog HTTP surface ----

def test_catalog_requires_valid_key(db, world):
    c = _client(db)
    assert c.get("/api/integrations/v1/servers").status_code == 401
    r = c.get("/api/integrations/v1/servers", headers={"Authorization": "Bearer rhik_1_nope"})
    assert r.status_code == 401 and r.headers["www-authenticate"] == "Bearer"


def test_catalog_requires_ability(db, world):
    integ = _integration(db, world, server_scope="all", abilities=[])
    key = _key(db, world, integ)["key"]
    r = _client(db).get("/api/integrations/v1/servers", headers={"Authorization": f"Bearer {key}"})
    assert r.status_code == 403


def test_catalog_contents_and_no_secrets(db, world):
    integ = _integration(db, world, server_scope="all")
    key = _key(db, world, integ)["key"]
    c = _client(db)
    r = c.get("/api/integrations/v1/servers", headers={"Authorization": f"Bearer {key}"})
    assert r.status_code == 200
    body = r.json()
    assert [s["name"] for s in body] == ["alpha", "beta"]  # ghost never deployed
    alpha = body[0]
    assert alpha["url"] == "https://rh.example/s/alpha/mcp"
    assert alpha["status"] == "running" and alpha["teams"] == ["net"]
    assert alpha["auth"] == {"required": True} and body[1]["auth"] == {"required": False}
    assert alpha["scopes"] == [{"name": "sites:read", "description": "Read sites"}]
    assert [p["name"] for p in alpha["primitives"]] == ["search", "doc"]  # disabled/archived hidden
    assert alpha["primitives"][0]["parameters"] == [{"name": "q", "type": "str"}]
    raw = r.text
    for secret in ("super-secret", "API_KEY", "secret source", "secret code", "net@x", "mcps_x"):
        assert secret not in raw, secret

    # last-used bookkeeping happened.
    assert integ.keys[0].last_used_at is not None


def test_last_used_ip_is_the_forwarded_client_not_the_proxy(db, world):
    integ = _integration(db, world, server_scope="all")
    key = _key(db, world, integ)["key"]
    r = _client(db).get(
        "/api/integrations/v1/servers",
        headers={"Authorization": f"Bearer {key}", "X-Forwarded-For": "203.0.113.7, 10.0.0.2"},
    )
    assert r.status_code == 200
    assert integ.keys[0].last_used_ip == "203.0.113.7"


def test_catalog_single_server_and_allowlist_404(db, world):
    integ = _integration(db, world, server_scope="servers", server_scope_ids=["alpha"])
    key = _key(db, world, integ)["key"]
    c = _client(db)
    h = {"Authorization": f"Bearer {key}"}
    assert c.get("/api/integrations/v1/servers/alpha", headers=h).json()["name"] == "alpha"
    assert c.get("/api/integrations/v1/servers/beta", headers=h).status_code == 404
    assert c.get("/api/integrations/v1/servers/nope", headers=h).status_code == 404


def test_catalog_etag_and_rate_limit(db, world, monkeypatch):
    integ = _integration(db, world, server_scope="all")
    key = _key(db, world, integ)["key"]
    c = _client(db)
    h = {"Authorization": f"Bearer {key}"}
    first = c.get("/api/integrations/v1/servers", headers=h)
    etag = first.headers["etag"]
    again = c.get("/api/integrations/v1/servers", headers={**h, "If-None-Match": etag})
    assert again.status_code == 304

    monkeypatch.setattr(catalog_routes, "RATE_LIMIT_PER_MINUTE", 3)
    codes = [c.get("/api/integrations/v1/servers", headers=h).status_code for _ in range(3)]
    assert codes[-1] == 429
