"""Team permissions on servers (issue #53) + super-admin ownership transfer.

Teammates keep view/edit/redeploy access; stop/delete is limited to the owner,
an admin of a team the owner belongs to, or a super-admin.
"""
from __future__ import annotations

import pytest
from fastapi import HTTPException
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

import app.models  # noqa: F401 - register tables on Base.metadata
import app.routes.servers as servers_routes
from app.db import Base
from app.models import ServerOwner, Team, TeamMembership, User
from app.services import permissions


@pytest.fixture
def db():
    engine = create_engine("sqlite://", connect_args={"check_same_thread": False})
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


def _team(db, name, members):
    t = Team(name=name, description="")
    db.add(t)
    db.flush()
    for user, role in members:
        db.add(TeamMembership(user_id=user.id, team_id=t.id, role=role))
    db.flush()
    return t


@pytest.fixture
def people(db):
    p = {
        "super": _user(db, "super@x", role="superadmin"),
        "owner": _user(db, "owner@x"),
        "mate": _user(db, "mate@x"),
        "tadmin": _user(db, "tadmin@x"),
        "other_admin": _user(db, "otheradmin@x"),
        "outsider": _user(db, "outsider@x"),
    }
    _team(db, "net", [(p["owner"], "member"), (p["mate"], "member"), (p["tadmin"], "admin")])
    _team(db, "other", [(p["other_admin"], "admin"), (p["mate"], "member")])
    db.add(ServerOwner(server_name="srv", owner_id=p["owner"].id))
    db.flush()
    return p


def test_teammates_keep_access(db, people):
    for who in ("super", "owner", "mate", "tadmin"):
        assert permissions.can_access(db, people[who], "srv") is True, who
    assert permissions.can_access(db, people["outsider"], "srv") is False


def test_only_owner_team_admin_or_super_can_manage(db, people):
    allowed = {"super", "owner", "tadmin"}
    for who, user in people.items():
        assert permissions.can_manage(db, user, "srv") is (who in allowed), who


def test_manage_checker_unknown_server_denied(db, people):
    assert permissions.manage_checker(db, people["owner"])("nope") is False


def test_assert_manage_rejects_plain_teammate(db, people):
    with pytest.raises(HTTPException) as exc:
        servers_routes._assert_manage(db, people["mate"], "srv")
    assert exc.value.status_code == 403
    servers_routes._assert_manage(db, people["tadmin"], "srv")  # no raise


@pytest.fixture
def stub_response(monkeypatch):
    audits = []
    monkeypatch.setattr(servers_routes, "audit_record", lambda *a, **k: audits.append(a))
    monkeypatch.setattr(servers_routes, "_docker_snapshot", lambda name: {"name": name})

    class _Store:
        def load(self, name):
            return None

    class _Svc:
        store = _Store()

    monkeypatch.setattr(servers_routes, "get_server_service", lambda: _Svc())
    monkeypatch.setattr(servers_routes, "_to_response", lambda db, snap, spec: {"name": snap["name"]})
    return audits


def test_transfer_owner_super_admin_only(db, people, stub_response):
    payload = servers_routes.OwnerIn(owner_id=people["mate"].id)
    with pytest.raises(HTTPException) as exc:
        servers_routes.transfer_owner("srv", payload, user=people["owner"], db=db)
    assert exc.value.status_code == 403
    assert stub_response == []


def test_transfer_owner_moves_server_and_audits(db, people, stub_response):
    payload = servers_routes.OwnerIn(owner_id=people["outsider"].id)
    out = servers_routes.transfer_owner("srv", payload, user=people["super"], db=db)
    assert out["name"] == "srv"
    row = db.query(ServerOwner).filter(ServerOwner.server_name == "srv").one()
    assert str(row.owner_id) == str(people["outsider"].id)
    assert stub_response[0][2] == "server.transfer_owner"
    assert stub_response[0][5] == {"from": "owner@x", "to": "outsider@x"}
    # Access follows the new owner: old teammates lose it, the new owner manages.
    assert permissions.can_access(db, people["mate"], "srv") is False
    assert permissions.can_manage(db, people["outsider"], "srv") is True


def test_transfer_owner_validates_target(db, people, stub_response):
    with pytest.raises(HTTPException) as exc:
        servers_routes.transfer_owner("srv", servers_routes.OwnerIn(owner_id="not-a-uuid"),
                                      user=people["super"], db=db)
    assert exc.value.status_code == 422
    with pytest.raises(HTTPException) as exc:
        servers_routes.transfer_owner("srv", servers_routes.OwnerIn(owner_id="00000000-0000-0000-0000-000000000000"),
                                      user=people["super"], db=db)
    assert exc.value.status_code == 404
    with pytest.raises(HTTPException) as exc:
        servers_routes.transfer_owner("missing", servers_routes.OwnerIn(owner_id=people["mate"].id),
                                      user=people["super"], db=db)
    assert exc.value.status_code == 404
