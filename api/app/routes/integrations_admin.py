"""Super-admin management of integrations and their keys
(/api/settings/integrations). The catalog they unlock is app.routes.integrations."""
from __future__ import annotations

from datetime import datetime, timezone
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, Response, status
from pydantic import BaseModel, Field, field_validator
from sqlalchemy.orm import Session

from app.audit import record as audit_record
from app.db import get_db
from app.deps import require_superadmin
from app.models import Integration, IntegrationKey, User
from app.services import integrations as svc

router = APIRouter(
    prefix="/api/settings/integrations", tags=["integrations"], dependencies=[Depends(require_superadmin)]
)


def _iso(dt: datetime | None) -> str | None:
    dt = svc.as_utc(dt)
    return dt.isoformat() if dt else None


def _key_out(k: IntegrationKey) -> dict:
    return {
        "id": k.id,
        "name": k.name,
        "display_prefix": k.display_prefix,
        "status": svc.key_status(k),
        "created_at": _iso(k.created_at),
        "expires_at": _iso(k.expires_at),
        "last_used_at": _iso(k.last_used_at),
        "last_used_ip": k.last_used_ip,
        "revoked_at": _iso(k.revoked_at),
    }


def _integration_out(i: Integration) -> dict:
    return {
        "id": i.id,
        "name": i.name,
        "description": i.description,
        "abilities": list(i.abilities or []),
        "server_scope": i.server_scope,
        "server_scope_ids": [str(x) for x in (i.server_scope_ids or [])],
        "disabled": i.disabled_at is not None,
        "created_at": _iso(i.created_at),
        "keys": [_key_out(k) for k in sorted(i.keys, key=lambda k: k.id, reverse=True)],
    }


class IntegrationIn(BaseModel):
    name: str = Field(min_length=1, max_length=255)
    description: str = Field(default="", max_length=2000)
    abilities: list[str] = Field(default_factory=lambda: [svc.ABILITY_CATALOG_READ])
    server_scope: Literal["none", "all", "teams", "servers"] = "none"
    server_scope_ids: list[str] = Field(default_factory=list, max_length=1000)
    disabled: bool = False

    @field_validator("name")
    @classmethod
    def _strip_name(cls, v: str) -> str:
        v = v.strip()
        if not v:
            raise ValueError("name is required")
        return v

    @field_validator("abilities")
    @classmethod
    def _known_abilities(cls, v: list[str]) -> list[str]:
        unknown = sorted(set(v) - set(svc.KNOWN_ABILITIES))
        if unknown:
            raise ValueError(f"unknown abilities: {', '.join(unknown)}")
        return sorted(set(v))


class KeyIn(BaseModel):
    name: str = Field(default="", max_length=255)
    # Omitted = 90 days; explicit null = never expires.
    expires_in_days: int | None = Field(default=svc.DEFAULT_KEY_TTL_DAYS, ge=1, le=3650)


def _get_or_404(db: Session, integration_id: int) -> Integration:
    row = db.get(Integration, integration_id)
    if row is None:
        raise HTTPException(status_code=404, detail="Integration not found")
    return row


def _assert_name_free(db: Session, name: str, exclude_id: int | None = None) -> None:
    q = db.query(Integration).filter(Integration.name == name)
    if exclude_id is not None:
        q = q.filter(Integration.id != exclude_id)
    if q.first() is not None:
        raise HTTPException(status_code=409, detail=f"An integration named '{name}' already exists")


def _apply(row: Integration, payload: IntegrationIn) -> None:
    row.name = payload.name
    row.description = payload.description
    row.abilities = payload.abilities
    row.server_scope = payload.server_scope
    row.server_scope_ids = payload.server_scope_ids if payload.server_scope in ("teams", "servers") else []
    if payload.disabled and row.disabled_at is None:
        row.disabled_at = datetime.now(timezone.utc)
    elif not payload.disabled:
        row.disabled_at = None


def _audit_fields(row: Integration) -> dict:
    return {
        "abilities": list(row.abilities or []),
        "server_scope": row.server_scope,
        "server_scope_ids": list(row.server_scope_ids or []),
        "disabled": row.disabled_at is not None,
    }


@router.get("")
def list_integrations(db: Session = Depends(get_db)):
    return [_integration_out(i) for i in db.query(Integration).order_by(Integration.name).all()]


@router.post("", status_code=201)
def create_integration(
    payload: IntegrationIn, admin: User = Depends(require_superadmin), db: Session = Depends(get_db)
):
    _assert_name_free(db, payload.name)
    row = Integration(created_by=str(admin.id))
    _apply(row, payload)
    db.add(row)
    db.flush()
    audit_record(db, admin, "integration.create", "integration", row.name, _audit_fields(row))
    return _integration_out(row)


@router.put("/{integration_id}")
def update_integration(
    integration_id: int,
    payload: IntegrationIn,
    admin: User = Depends(require_superadmin),
    db: Session = Depends(get_db),
):
    row = _get_or_404(db, integration_id)
    _assert_name_free(db, payload.name, exclude_id=row.id)
    _apply(row, payload)
    db.flush()
    audit_record(db, admin, "integration.update", "integration", row.name, _audit_fields(row))
    return _integration_out(row)


@router.delete("/{integration_id}", status_code=status.HTTP_204_NO_CONTENT)
def delete_integration(
    integration_id: int, admin: User = Depends(require_superadmin), db: Session = Depends(get_db)
):
    row = _get_or_404(db, integration_id)
    name = row.name
    db.delete(row)
    audit_record(db, admin, "integration.delete", "integration", name)
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.post("/{integration_id}/keys", status_code=201)
def create_key(
    integration_id: int,
    payload: KeyIn,
    admin: User = Depends(require_superadmin),
    db: Session = Depends(get_db),
):
    row = _get_or_404(db, integration_id)
    key, plaintext = svc.issue_key(
        db, row, name=payload.name.strip(), expires_in_days=payload.expires_in_days, created_by=str(admin.id)
    )
    audit_record(db, admin, "integration.key_create", "integration", row.name, {
        "key_id": key.id, "display_prefix": key.display_prefix, "expires_at": _iso(key.expires_at),
    })
    # The only time the plaintext is ever returned.
    return {**_key_out(key), "key": plaintext}


@router.delete("/{integration_id}/keys/{key_id}", status_code=status.HTTP_204_NO_CONTENT)
def revoke_key(
    integration_id: int,
    key_id: int,
    admin: User = Depends(require_superadmin),
    db: Session = Depends(get_db),
):
    row = _get_or_404(db, integration_id)
    key = db.get(IntegrationKey, key_id)
    if key is None or key.integration_id != row.id:
        raise HTTPException(status_code=404, detail="Key not found")
    if key.revoked_at is None:
        key.revoked_at = datetime.now(timezone.utc)
        audit_record(db, admin, "integration.key_revoke", "integration", row.name, {"key_id": key.id})
    return Response(status_code=status.HTTP_204_NO_CONTENT)
