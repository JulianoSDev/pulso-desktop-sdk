"""Host-owned bridge for JSON tool calls. Only expose describe and propose."""
from __future__ import annotations

from threading import Lock

from .session import ApprovalError, Observation, Proposal, SafeSession, Window

OPERATIONS = frozenset({"click", "move_mouse", "scroll", "tap_key"})


class ProposalBroker:
    """One session, pinned process/window, one outstanding decision, no model grants."""

    def __init__(self, session: SafeSession, target: Window, *, allowed: set[str] | frozenset[str]):
        if not isinstance(target, Window) or not target.foreground or target.minimized:
            raise ValueError("select a foreground window")
        if not allowed or not set(allowed) <= OPERATIONS:
            raise ValueError("choose a nonempty subset of supported operations")
        self._allowed = frozenset(allowed)
        self._session = session
        self._target = target
        self._view: Observation | None = None
        self._pending: Proposal | None = None
        self._busy = False
        self._lock = Lock()

    @property
    def pending(self) -> Proposal | None:
        """Host only. Review this exact object, never a model-generated summary."""
        with self._lock:
            return self._pending

    def describe(self) -> dict:
        """Return a single-use view reference and only enough geometry to plan."""
        with self._lock:
            if self._busy or self._pending:
                raise ApprovalError("host decision in progress")
            if self._view is not None:
                self._session.discard(self._view)
            self._view = None
            view = self._session.observe(self._target.hwnd)
            if view.window != self._target:
                self._session.discard(view)
                raise ApprovalError("host must reselect window")
            self._view = view
            return {"view": view.id, "desktop": list(view.desktop),
                    "rect": list(view.window.rect), "allowed": sorted(self._allowed)}

    def discard_view(self, view: str) -> None:
        """Release an unused observation without affecting another turn or issuing a stop."""
        with self._lock:
            if self._view is not None and type(view) is str and self._view.id == view:
                self._session.discard(self._view)
                self._view = None

    def propose(self, *, view: str, action: dict) -> dict:
        """Stage at most one proposal. A successful call has no input effects."""
        with self._lock:
            current = self._view
            if current is None or type(view) is not str or view != current.id:
                raise ApprovalError("unknown or expired view")
            self._view = None
            if (type(action) is not dict or type(action.get("op")) is not str
                    or action["op"] not in self._allowed):
                self._session.discard(current)
                raise ApprovalError("operation outside host scope")
            try:
                self._pending = self._session.propose(current, action)
            except ApprovalError:
                self._session.discard(current)
                raise
            return {"status": "pending", "point": self._pending.point}

    def decide(self, proposal: Proposal, *, approved: bool, expected_context: bytes | None = None) -> None:
        """Host only. Pass a boolean from a trusted human approval channel."""
        with self._lock:
            if type(approved) is not bool or proposal is None or proposal is not self._pending:
                raise ApprovalError("invalid host decision")
            self._pending = None
            self._busy = True
        try:
            if approved:
                self._session.execute(self._session.approve(proposal), expected_context=expected_context)
            else:
                self._session.discard(proposal)
        finally:
            with self._lock:
                self._busy = False

    def cancel(self) -> None:
        """Host only. Revoke first, without waiting for the review lock or native reads."""
        try:
            self._session.cancel()
        finally:
            with self._lock:
                self._pending = self._view = None
