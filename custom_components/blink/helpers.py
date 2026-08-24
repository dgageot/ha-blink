"""Helpers for the Blink integration."""

from typing import Any, TypeGuard
from uuid import UUID, uuid4


def new_hardware_id() -> str:
    """Return a new hardware ID accepted by the Blink OAuth2 endpoints."""
    return str(uuid4()).upper()


def is_valid_hardware_id(hardware_id: Any) -> TypeGuard[str]:
    """Return True if the hardware ID is a UUID, as Blink requires."""
    if not isinstance(hardware_id, str):
        return False
    try:
        UUID(hardware_id)
    except ValueError:
        return False
    return True


class OptimisticValue:
    """Show the value the user asked for until the next reading reconciles it.

    Blink acknowledges an arm/disarm command before the endpoint that reports
    the state catches up, so the reading taken right after a command still holds
    the previous value. The requested value is shown until the confirmation
    reading is taken, then Blink is authoritative again; the override is
    deliberately short lived so it cannot hide a command that never took effect
    or a change made from the Blink app.
    """

    def __init__(self) -> None:
        """Initialize the optimistic value."""
        self._value: bool | None = None

    def set(self, value: bool) -> None:
        """Remember the value the user asked for."""
        self._value = value

    def clear(self) -> None:
        """Stop overriding what Blink reports."""
        self._value = None

    def apply(self, reported: bool | None) -> bool | None:
        """Return the value to show, given what Blink reports."""
        if self._value is None:
            return reported
        return self._value
