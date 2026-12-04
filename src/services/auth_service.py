"""Centralized authentication, RBAC, and tenant/ownership authorization service."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any, Literal

from src.config import Settings, get_settings

Role = Literal["admin", "evaluator", "user"]

ADMIN_ROLES: frozenset[Role] = frozenset({"admin"})
BENCHMARK_ROLES: frozenset[Role] = frozenset({"evaluator", "admin"})
USER_ROLES: frozenset[Role] = frozenset({"user", "evaluator", "admin"})

_VALID_ROLES: frozenset[str] = frozenset({"admin", "evaluator", "user"})


class AuthorizationError(PermissionError):
    """Raised when an actor is unauthenticated or lacks required RBAC/ownership permissions."""


@dataclass(frozen=True, slots=True)
class AuthContext:
    """Resolved server-side authorization context for an actor."""

    actor: str | None
    roles: frozenset[Role]
    tenant_id: str | None = None
    is_authenticated: bool = False


def _parse_identity_set(raw: str | None) -> frozenset[str]:
    if not raw:
        return frozenset()
    return frozenset(item.strip().lower() for item in raw.split(",") if item.strip())


def _extract_oidc_roles(
    oidc_claims: Mapping[str, Any] | None,
    *,
    claim_name: str,
) -> frozenset[Role]:
    if not oidc_claims:
        return frozenset()
    raw = oidc_claims.get(claim_name)
    if isinstance(raw, str):
        candidates = [part.strip().lower() for part in raw.split(",")]
    elif isinstance(raw, (list, tuple, set, frozenset)):
        candidates = [str(part).strip().lower() for part in raw]
    else:
        return frozenset()
    resolved: set[Role] = set()
    for candidate in candidates:
        if candidate in _VALID_ROLES:
            resolved.add(candidate)  # type: ignore[arg-type]
    return frozenset(resolved)


def resolve_auth_context(
    actor: str | None,
    *,
    settings: Settings | None = None,
    oidc_claims: Mapping[str, Any] | None = None,
    tenant_id: str | None = None,
) -> AuthContext:
    """Resolve roles from server-side allowlists and trusted OIDC claims."""
    active = settings or get_settings()
    cleaned_actor = actor.strip() if isinstance(actor, str) and actor.strip() else None
    if cleaned_actor is None:
        return AuthContext(
            actor=None, roles=frozenset(), tenant_id=tenant_id, is_authenticated=False
        )

    lower_actor = cleaned_actor.lower()
    admins = _parse_identity_set(active.admin_users)
    evaluators = _parse_identity_set(active.evaluator_users)
    oidc_roles = _extract_oidc_roles(oidc_claims, claim_name=active.oidc_role_claim)

    roles: set[Role] = {"user"}
    if lower_actor in admins or "admin" in oidc_roles:
        roles.add("admin")
    if lower_actor in evaluators or "evaluator" in oidc_roles:
        roles.add("evaluator")

    return AuthContext(
        actor=cleaned_actor,
        roles=frozenset(roles),
        tenant_id=tenant_id.strip() if isinstance(tenant_id, str) and tenant_id.strip() else None,
        is_authenticated=True,
    )


def require_role(
    actor: str | None,
    *,
    allowed_roles: frozenset[Role],
    settings: Settings | None = None,
    oidc_claims: Mapping[str, Any] | None = None,
    tenant_id: str | None = None,
    resource_name: str = "this resource",
) -> AuthContext:
    """Enforce fail-closed RBAC in production/staging and explicit-actor checks everywhere."""
    active = settings or get_settings()
    ctx = resolve_auth_context(
        actor,
        settings=active,
        oidc_claims=oidc_claims,
        tenant_id=tenant_id,
    )

    admins = _parse_identity_set(active.admin_users)
    evaluators = _parse_identity_set(active.evaluator_users)
    has_oidc_roles = bool(_extract_oidc_roles(oidc_claims, claim_name=active.oidc_role_claim))
    needs_privileged_role = bool(allowed_roles - {"user"})

    if not ctx.is_authenticated:
        if active.app_env == "development" and not admins and not evaluators:
            return AuthContext(
                actor=None,
                roles=frozenset({"admin", "evaluator", "user"}),
                tenant_id=ctx.tenant_id,
                is_authenticated=False,
            )
        raise AuthorizationError(f"Authentication is required to access {resource_name}.")

    if (
        active.app_env != "development"
        and needs_privileged_role
        and not admins
        and not evaluators
        and not has_oidc_roles
    ):
        raise AuthorizationError(
            f"Role configuration is missing for {resource_name}; failing closed."
        )

    if not (ctx.roles & allowed_roles):
        raise AuthorizationError(f"User '{ctx.actor}' is not authorized to access {resource_name}.")
    return ctx
