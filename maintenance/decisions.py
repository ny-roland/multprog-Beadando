"""Karbantartási döntések – tiszta függvények, hálózat és fájlművelet nélkül."""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from enum import Enum


class Action(str, Enum):
    """A döntés kimenete."""

    NONE = "none"
    SWAP = "swap"
    ALREADY_DONE = "already_done"


@dataclass(frozen=True)
class DbStatus:
    """A szolgáltatótól lekért állapot lényeges része."""

    postgres_id: str
    status: str
    expires_at: datetime | None


@dataclass(frozen=True)
class Decision:
    """Döntés és indoklás (naplózáshoz)."""

    action: Action
    reason: str


def parse_provider_time(value: str | None) -> datetime | None:
    """ISO-időpont a szolgáltatótól, UTC-re alakítva (``Z`` utótagot is kezel)."""
    if not value:
        return None
    parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc)


def to_db_status(payload: dict) -> DbStatus:
    """Render ``GET /postgres/{id}`` válaszából :class:`DbStatus`."""
    return DbStatus(
        postgres_id=str(payload["id"]),
        status=str(payload.get("status", "unknown")),
        expires_at=parse_provider_time(payload.get("expiresAt")),
    )


def _require_aware(moment: datetime, name: str) -> datetime:
    if moment.tzinfo is None:
        raise ValueError(f"{name}: időzóna nélküli időpont nem hasonlítható össze.")
    return moment.astimezone(timezone.utc)


def decide(
    status: DbStatus | None,
    now: datetime,
    planned_maintenance_at: datetime | None,
    request_id: str,
    completed_requests: frozenset[str] | set[str],
    expiry_threshold: timedelta,
) -> Decision:
    """Kell-e példánycsere?

    * Sikertelen lekérdezés (``status is None``) vagy kapcsolódási hiba nem ok a cserére.
    * Közelgő lejárat (``expires_at - now <= threshold``) cserét indokol.
    * Esedékes tervezett karbantartás cserét indokol, ha az adott kérés még nem teljesült.
    * Minden időpontot UTC-ben hasonlítunk össze.
    """
    now = _require_aware(now, "now")
    if status is None:
        return Decision(Action.NONE, "Az állapot nem kérdezhető le; ez önmagában nem ok a cserére.")
    if status.expires_at is not None:
        remaining = _require_aware(status.expires_at, "expires_at") - now
        if remaining <= expiry_threshold:
            return Decision(Action.SWAP, f"Közelgő lejárat: {status.expires_at.isoformat()} "
                                         f"(hátralévő idő: {remaining}).")
    if planned_maintenance_at is not None and request_id:
        due = _require_aware(planned_maintenance_at, "planned_maintenance_at") <= now
        if due and request_id in completed_requests:
            return Decision(Action.ALREADY_DONE, f"A(z) '{request_id}' karbantartási kérés már teljesült.")
        if due:
            if status.status != "available":
                return Decision(Action.NONE, f"Esedékes karbantartás, de a forrás állapota "
                                             f"'{status.status}', csere nem indul.")
            return Decision(Action.SWAP, f"Esedékes tervezett karbantartás ({request_id}).")
    return Decision(Action.NONE, f"Rendben (állapot: {status.status}).")
