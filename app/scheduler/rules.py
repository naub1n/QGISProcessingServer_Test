"""Règles de planification (heure locale) : cron à 5 champs, intervalle en secondes, date unique."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from typing import Any

from croniter import croniter

from app.core import clock


def fmt(dt: datetime) -> str:
    """Storage format (UTC), see app.core.clock."""
    return dt.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def parse_rule(raw: Any, min_interval: int) -> dict[str, Any]:
    """Valide et normalise une règle. Lève ValueError (message affichable à l'utilisateur)."""
    if not isinstance(raw, dict):
        raise ValueError("`schedule` doit être un objet")  # noqa: TRY004 (message affiché tel quel en 400)
    keys = [k for k in ("cron", "everySeconds", "at") if k in raw]
    if len(keys) != 1 or set(raw) - set(keys):
        raise ValueError("`schedule` doit contenir exactement une clé parmi cron, everySeconds, at")
    key = keys[0]
    value = raw[key]
    if key == "cron":
        if not isinstance(value, str) or len(value.split()) != 5 or not croniter.is_valid(value):
            raise ValueError("cron invalide (5 champs attendus : minute heure jour mois jour_semaine)")
        return {"cron": " ".join(value.split())}
    if key == "everySeconds":
        if isinstance(value, bool) or not isinstance(value, int) or value < min_interval:
            raise ValueError(f"everySeconds doit être un entier >= {min_interval}")
        return {"everySeconds": value}
    try:
        return {"at": fmt(clock.parse(str(value)))}
    except ValueError as exc:
        raise ValueError("`at` doit être une date ISO 8601 (ex. 2026-12-01T06:00:00Z)") from exc


def first_run(rule: dict[str, Any], now: datetime) -> datetime | None:
    """Première échéance à la création : `at` = la date demandée (même passée : exécution immédiate)."""
    if "at" in rule:
        return clock.parse(rule["at"])
    return next_run(rule, now)


def next_run(rule: dict[str, Any], after: datetime) -> datetime | None:
    """Échéance suivante calculée depuis `after` (pas de rattrapage des échéances manquées)."""
    if "cron" in rule:
        # Computed on the local wall clock so that "0 6 * * *" stays 6:00 across DST changes.
        occurrences = croniter(rule["cron"], clock.to_local(after).replace(tzinfo=None))
        nxt = clock.localize(occurrences.get_next(datetime))
        while nxt <= after:  # repeated hour at the end of DST: never go back in time
            nxt = clock.localize(occurrences.get_next(datetime))
        return nxt
    if "everySeconds" in rule:
        return after + timedelta(seconds=rule["everySeconds"])
    return None  # `at` : une seule exécution
