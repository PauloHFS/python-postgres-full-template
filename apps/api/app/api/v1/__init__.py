"""v1 router."""

from fastapi import APIRouter

from app.api.v1.endpoints import (
    api_keys,
    auth,
    billing,
    events,
    files,
    health,
    oauth,
    orgs,
    permissions,
    twofa,
    users,
    webhooks,
)

api_router = APIRouter()
api_router.include_router(health.livez_router, prefix="/livez", tags=["health"])
api_router.include_router(health.router, prefix="/healthz", tags=["health"])
api_router.include_router(health.config_router, prefix="/config", tags=["config"])
api_router.include_router(auth.router, prefix="/auth", tags=["auth"])
api_router.include_router(oauth.router, prefix="/auth", tags=["auth:oauth"])
api_router.include_router(twofa.router, prefix="/auth", tags=["auth:2fa"])
api_router.include_router(orgs.router, prefix="/orgs", tags=["orgs"])
api_router.include_router(billing.router, prefix="/orgs", tags=["billing"])
api_router.include_router(files.router, prefix="/orgs", tags=["files"])
api_router.include_router(api_keys.router, tags=["api-keys"])
api_router.include_router(users.router, prefix="/users", tags=["users"])
api_router.include_router(permissions.router, prefix="/permissions", tags=["permissions"])
api_router.include_router(events.router, prefix="/events", tags=["events"])
api_router.include_router(webhooks.router, prefix="/webhooks", tags=["webhooks"])
