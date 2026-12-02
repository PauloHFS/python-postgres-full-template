"""Modelos relacionais.

A migration `0001_initial_schema.py` cria estas tabelas via SQL puro
(extensões + tipos específicos do Postgres: CITEXT, INET, JSONB).
Aqui mantemos o espelho SQLAlchemy 2.x para uso no app e autogenerate.
"""

from app.db.models.api_key import ApiKey
from app.db.models.audit import AuditLog, ErasureLog
from app.db.models.auth_token import AuthToken
from app.db.models.billing import OrgSubscription, WebhookEvent
from app.db.models.file import StoredFile
from app.db.models.identity import UserIdentity
from app.db.models.jobs import DeadLetter, JobRateLimit
from app.db.models.kv_cache import KvCache
from app.db.models.organization import Membership, Organization
from app.db.models.rate_limit import RateLimit
from app.db.models.session import Session
from app.db.models.twofa import TotpRecoveryCode, UserPasskey
from app.db.models.user import User, UserPii

__all__ = [
    "ApiKey",
    "AuditLog",
    "AuthToken",
    "DeadLetter",
    "ErasureLog",
    "JobRateLimit",
    "KvCache",
    "Membership",
    "OrgSubscription",
    "Organization",
    "RateLimit",
    "Session",
    "StoredFile",
    "TotpRecoveryCode",
    "User",
    "UserIdentity",
    "UserPasskey",
    "UserPii",
    "WebhookEvent",
]
