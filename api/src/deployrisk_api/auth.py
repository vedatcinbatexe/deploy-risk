"""API keys: ``Authorization: Bearer <key>`` or ``X-API-Key: <key>``.

Only a key's SHA-256 digest is stored; the key itself is printed once, when it's
created (``deployrisk-api create-key``). Every write is attributed to the key's name.
"""

from __future__ import annotations

import hashlib
import secrets

from deployrisk.store import models as m
from sqlalchemy import select
from sqlalchemy.orm import Session

PREFIX = "dr_"


def new_key() -> str:
    return PREFIX + secrets.token_urlsafe(32)


def digest(key: str) -> str:
    return hashlib.sha256(key.encode("utf-8")).hexdigest()


def lookup(session: Session, key: str) -> m.ApiKey | None:
    if not key.startswith(PREFIX):
        return None
    query = select(m.ApiKey).where(m.ApiKey.key_hash == digest(key), m.ApiKey.revoked_at.is_(None))
    return session.scalar(query)


def create(session: Session, name: str) -> str:
    key = new_key()
    session.add(m.ApiKey(name=name, key_hash=digest(key)))
    session.add(m.AuditLog(actor="cli", action="api_key.created", details={"name": name}))
    session.flush()
    return key
