"""Typed errors. Each carries a stable ``code`` so callers and models can branch on it."""

from __future__ import annotations


class ComputerControlError(Exception):
    """Base class for every error raised by computer_control."""

    code = "ERROR"

    def __init__(self, message: str = "", *, code: str | None = None) -> None:
        if code is not None:
            self.code = code
        super().__init__(f"{self.code}: {message}" if message else self.code)


class Unsupported(ComputerControlError):
    """The backend, or the current input mode, cannot perform this operation."""

    code = "UNSUPPORTED"


class StaleObservation(ComputerControlError):
    """An element id or point refers to an observation that is no longer current."""

    code = "STALE_OBSERVATION"


class ObservationRequired(ComputerControlError):
    """A point or element was used before any observation was taken."""

    code = "OBSERVATION_REQUIRED"


class ElementNotFound(ComputerControlError):
    """No element with this id exists in the current observation."""

    code = "ELEMENT_NOT_FOUND"


class InvalidArgument(ComputerControlError):
    code = "INVALID_ARGUMENT"


class RouteFailed(ComputerControlError):
    """One input route failed; carries the underlying cause."""

    code = "ROUTE_FAILED"


class RouteTimeout(RouteFailed):
    """A route did not finish within its time limit. Input may already have been delivered."""

    code = "ROUTE_TIMEOUT"


class AllRoutesFailed(ComputerControlError):
    """Every route allowed by the input mode failed."""

    code = "ALL_ROUTES_FAILED"

    def __init__(self, action: str, failures: list[tuple[str, Exception]]) -> None:
        self.failures = failures
        detail = "; ".join(f"{route}: {err}" for route, err in failures)
        super().__init__(f"{action} failed on every route ({detail})")


class PermissionMissing(ComputerControlError):
    """An operating-system permission (Accessibility, Screen Recording) is not granted."""

    code = "PERMISSION_MISSING"


class EventOrderError(InvalidArgument):
    """A planned input sequence is not physically or logically valid (for example a button
    released that was never pressed, or the pointer moving during a plain click)."""

    code = "EVENT_ORDER"
