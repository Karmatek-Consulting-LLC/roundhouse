"""Integration keys: issue, resolve, and server visibility.

Keys look like `rhik_<key id>_<secret>`. Only sha256(secret) is stored; the id
lets us fetch the row directly and compare in constant time.
"""
from __future__ import annotations

import hashlib
import hmac
import secrets
from datetime import datetime, timedelta, timezone

from sqlalchemy.orm import Session

from app.models import Integration, IntegrationKey, ServerOwner, TeamMembership

KEY_PREFIX = "rhik_"
ABILITY_CATALOG_READ = "catalog:read"
KNOWN_ABILITIES = (ABILITY_CATALOG_READ,)
SERVER_SCOPES = ("none", "all", "teams", "servers")
DEFAULT_KEY_TTL_DAYS = 90


def _hash(secret: str) -> str:
    return hashlib.sha256(secret.encode("utf-8")).hexdigest()


def as_utc(dt: datetime | None) -> datetime | None:
    # SQLite returns naive datetimes; everything is stored as UTC.
    if dt is not None and dt.tzinfo is None:
        return dt.replace(tzinfo=timezone.utc)
    return dt


def issue_key(
    db: Session,
    integration: Integration,
    *,
    name: str,
    expires_in_days: int | None,
    created_by: str | None,
) -> tuple[IntegrationKey, str]:
    """Create a key; returns (row, plaintext). The plaintext is never stored."""
    secret = secrets.token_urlsafe(32)
    row = IntegrationKey(
        integration_id=integration.id,
        name=name,
        key_hash=_hash(secret),
        display_prefix="",
        expires_at=(
            datetime.now(timezone.utc) + timedelta(days=expires_in_days)
            if expires_in_days else None
        ),
        created_by=created_by,
    )
    db.add(row)
    db.flush()
    plaintext = f"{KEY_PREFIX}{row.id}_{secret}"
    row.display_prefix = plaintext[: len(KEY_PREFIX) + len(str(row.id)) + 5]
    return row, plaintext


def resolve_key(db: Session, raw: str | None) -> IntegrationKey | None:
    """The active key for `raw`, or None if malformed, unknown, revoked,
    expired, or its integration is disabled."""
    if not raw or not raw.startswith(KEY_PREFIX):
        return None
    kid, sep, secret = raw[len(KEY_PREFIX):].partition("_")
    if not sep or not kid.isdigit() or not secret:
        return None
    row = db.get(IntegrationKey, int(kid))
    if row is None or row.revoked_at is not None:
        return None
    if not hmac.compare_digest(row.key_hash, _hash(secret)):
        return None
    expires = as_utc(row.expires_at)
    if expires is not None and expires <= datetime.now(timezone.utc):
        return None
    if row.integration is None or row.integration.disabled_at is not None:
        return None
    return row


def key_status(row: IntegrationKey) -> str:
    if row.revoked_at is not None:
        return "revoked"
    expires = as_utc(row.expires_at)
    if expires is not None and expires <= datetime.now(timezone.utc):
        return "expired"
    return "active"


def visible_server_names(db: Session, integration: Integration) -> list[str]:
    """Registered servers this integration may see, per its allowlist."""
    registered = [n for (n,) in db.query(ServerOwner.server_name).order_by(ServerOwner.server_name).all()]
    scope = integration.server_scope
    ids = [str(i) for i in (integration.server_scope_ids or [])]
    if scope == "all":
        return registered
    if scope == "servers":
        wanted = set(ids)
        return [n for n in registered if n in wanted]
    if scope == "teams" and ids:
        member_ids = {
            str(u) for (u,) in db.query(TeamMembership.user_id).filter(TeamMembership.team_id.in_(ids)).all()
        }
        return [
            n for (n, owner) in db.query(ServerOwner.server_name, ServerOwner.owner_id)
            .order_by(ServerOwner.server_name).all()
            if str(owner) in member_ids
        ]
    return []
