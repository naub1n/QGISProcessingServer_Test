"""Identité fournie par le reverse proxy (CLAUDE.md §13).

Le serveur NE fait PAS l'authentification : il fait confiance à `X-Forwarded-User`,
`X-User-Groups` et `X-User-Roles`. Le port de l'API ne doit donc jamais être joignable
sans passer par le proxy, qui doit écraser ces en-têtes reçus du client.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass

from fastapi import Request

from .errors import UNAUTHORIZED, OgcError

log = logging.getLogger(__name__)

USER_HEADER = "x-forwarded-user"
GROUPS_HEADER = "x-user-groups"
ROLES_HEADER = "x-user-roles"


@dataclass(frozen=True)
class User:
    name: str
    groups: frozenset[str] = frozenset()
    is_admin: bool = False

    def can_access(self, owner: str | None) -> bool:
        """Un utilisateur accède à ses ressources ; un admin à toutes (y compris sans propriétaire)."""
        return self.is_admin or (owner is not None and owner == self.name)


def _split(value: str | None) -> set[str]:
    return {p.strip() for p in (value or "").split(",") if p.strip()}


def current_user(request: Request) -> User:
    settings = request.app.state.settings
    if log.isEnabledFor(logging.DEBUG):
        log.debug(
            "En-têtes d'identité reçus (%s %s) : X-Forwarded-User=%r X-User-Groups=%r X-User-Roles=%r",
            request.method,
            request.url.path,
            request.headers.get(USER_HEADER),
            request.headers.get(GROUPS_HEADER),
            request.headers.get(ROLES_HEADER),
        )
    name = (request.headers.get(USER_HEADER) or "").strip()
    if not name:
        if not settings.auth_enabled:
            return User("anonymous", frozenset(), True)
        raise OgcError(401, UNAUTHORIZED, "Unauthorized", f"En-tête {USER_HEADER} manquant")
    groups = _split(request.headers.get(GROUPS_HEADER)) | _split(request.headers.get(ROLES_HEADER))
    is_admin = bool(groups & set(settings.admin_groups))  # comparaison sensible à la casse
    log.debug("Utilisateur résolu : %s groupes=%s admin=%s", name, sorted(groups), is_admin)
    return User(name, frozenset(groups), is_admin)
