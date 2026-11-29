"""v1 router."""

from fastapi import APIRouter

from app.api.v1.endpoints import auth, health, orgs, permissions, twofa, users

api_router = APIRouter()
api_router.include_router(health.livez_router, prefix="/livez", tags=["health"])
api_router.include_router(health.router, prefix="/healthz", tags=["health"])
api_router.include_router(health.config_router, prefix="/config", tags=["config"])
api_router.include_router(auth.router, prefix="/auth", tags=["auth"])
api_router.include_router(twofa.router, prefix="/auth", tags=["auth:2fa"])
api_router.include_router(orgs.router, prefix="/orgs", tags=["orgs"])
api_router.include_router(users.router, prefix="/users", tags=["users"])
api_router.include_router(permissions.router, prefix="/permissions", tags=["permissions"])
