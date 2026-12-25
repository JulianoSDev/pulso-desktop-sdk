"""Portable, fail-closed SDK policy above the existing Pulso Rust transport.

This is a trusted host-side integration API, not a sandbox for hostile Python
code. The host must keep approval and transport access out of model tools.
"""
from __future__ import annotations

import math
import os
import secrets
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from pathlib import Path
from threading import Lock
from typing import Protocol, Self


class ApprovalError(ValueError):
    """No action was dispatched by this call."""


class CoreError(RuntimeError):
    """A read or protocol check failed before an action was dispatched."""


class OutcomeUnknown(RuntimeError):
    """A dispatched action may have occurred. Never automatically retry."""


class Transport(Protocol):
    def call(self, payload: dict, timeout: float | None = None) -> dict: ...
    def cancel(self) -> None: ...
    def close(self) -> None: ...


_NAV_KEYS = frozenset({"tab", "up", "down", "left", "right", "home", "end", "pageup", "pagedown", "escape"})
_COORD_OPS = frozenset({"click", "move_mouse", "scroll"})
_MAX_PENDING = 16
_ACTION_BUDGET_MS = 1500
_MAX_U64 = 2**64 - 1


def _uint(value: object, *, positive: bool = True) -> bool:
    return type(value) is int and (1 if positive else 0) <= value <= _MAX_U64


def _valid_context(value: object) -> bool:
    return type(value) is bytes and 0 < len(value) <= 4096


def _coord(value: object) -> int:
    if type(value) is not int or not 0 <= value <= 1000:
        raise ApprovalError("coordinates must be integers from 0 to 1000")
    return value


@dataclass(frozen=True, slots=True)
class Action:
    """Single bounded operation with closed fields, never a shell or text tool."""

    op: str
    parameters: tuple[tuple[str, int | str], ...]

    @classmethod
    def parse(cls, raw: Mapping[str, object]) -> Action:
        if not isinstance(raw, Mapping) or len(raw) > 4:
            raise ApprovalError("action must be a mapping")
        raw = dict(raw)
        op = raw.get("op")
        if type(op) is not str:
            raise ApprovalError("unknown operation")
        if op in _COORD_OPS:
            fields = {"op", "x_norm", "y_norm"} | ({"delta"} if op == "scroll" else set())
            if set(raw) != fields:
                raise ApprovalError("missing or extra action fields")
            params: dict[str, int | str] = {
                "x_norm": _coord(raw["x_norm"]), "y_norm": _coord(raw["y_norm"]),
            }
            if op == "scroll":
                delta = raw["delta"]
                if type(delta) is not int or delta == 0 or abs(delta) > 480 or delta % 120:
                    raise ApprovalError("scroll delta must be one to four wheel notches")
                params["delta"] = delta
            return cls(op, tuple(sorted(params.items())))
        if op == "tap_key":
            key = raw.get("key")
            if set(raw) != {"op", "key"} or type(key) is not str or key not in _NAV_KEYS:
                raise ApprovalError("only single navigation keys are accepted")
            # The native key map uses 'esc', while the public spelling is 'escape'.
            return cls(op, (("key", "esc" if key == "escape" else key),))
        raise ApprovalError("unknown operation")

    def point(self, desktop: tuple[int, ...]) -> tuple[int, int] | None:
        """Map the virtual desktop grid to physical pixels with Win32 rounding."""
        if self.op == "tap_key":
            return None
        x, y, w, h = desktop
        params = dict(self.parameters)
        return (x + (int(params["x_norm"]) * (w - 1) + 500) // 1000,
                y + (int(params["y_norm"]) * (h - 1) + 500) // 1000)

    def native_payload(self, hwnd: int, pid: int, epoch: int) -> dict:
        return {"cmd": self.op, **dict(self.parameters), "window": hwnd,
                "window_pid": pid, "epoch": epoch, "budget_ms": _ACTION_BUDGET_MS}


@dataclass(frozen=True, slots=True)
class Window:
    """Public metadata without a window title or executable path."""

    hwnd: int
    pid: int
    rect: tuple[int, int, int, int]
    foreground: bool
    minimized: bool
    birth: int


@dataclass(frozen=True, slots=True)
class Observation:
    """A one-use reference to the host-selected foreground before inference."""

    id: str
    window: Window
    desktop: tuple[int, int, int, int]
    expires_at: float


@dataclass(frozen=True, slots=True)
class Proposal:
    id: str
    target_hwnd: int
    target_pid: int
    target_rect: tuple[int, int, int, int]
    action: Action
    expires_at: float
    target_birth: int
    target_exe: str
    desktop: tuple[int, int, int, int]
    point: tuple[int, int] | None


@dataclass(frozen=True, slots=True)
class Approval:
    """Opaque one-shot handle issued by the trusted host after human review."""

    id: str
    proposal: Proposal


@dataclass(frozen=True, slots=True)
class _Binding:
    view: Observation
    epoch: int
    executable: str
    generation: int
    restart: int
    deadline_ms: int


def _checked_response(value: object) -> dict:
    if (not isinstance(value, dict) or type(value.get("ok")) is not bool
            or not _uint(value.get("epoch")) or "binary" in value
            or ("error" in value and value["ok"])):
        raise CoreError("malformed core response")
    return value


def _rect(value: object, *, desktop=False) -> tuple[int, int, int, int]:
    if (type(value) is not list or len(value) != 4
            or any(type(v) is not int or not -(2**31) <= v < 2**31 for v in value)
            or any(value[i] + value[i+2] >= 2**31 for i in (0, 1))
            or (desktop and not all(1 <= v <= 65536 for v in value[2:]))):
        raise CoreError("invalid geometry")
    return tuple(value)


def _windows(value: dict) -> list[tuple[Window, str]]:
    rows = value.get("windows")
    if not isinstance(rows, list) or len(rows) > 4096:
        raise CoreError("malformed window inventory")
    results = []
    seen = set()
    for row in rows:
        if not isinstance(row, dict):
            raise CoreError("malformed window")
        hwnd, pid, birth, exe = row.get("hwnd"), row.get("pid"), row.get("birth"), row.get("exe")
        fg, minimized = row.get("foreground"), row.get("minimized")
        if (not _uint(hwnd) or not _uint(pid) or pid > 2**32 - 1 or hwnd in seen
                or not _uint(birth) or type(fg) is not bool or type(minimized) is not bool
                or type(exe) is not str or len(exe) > 255 or not exe.isprintable()
                or "/" in exe or "\\" in exe):
            raise CoreError("malformed window")
        seen.add(hwnd)
        results.append((Window(hwnd, pid, _rect(row.get("rect")), fg, minimized, birth), exe))
    return results


class SafeSession:
    """One trusted host per transport. Approval and transport stay outside agent tools."""

    def __init__(self, transport: Transport, *, ttl_s: float = 10.0, clock=time.monotonic,
                 context_reader: Callable[[], bytes] | None = None):
        if type(ttl_s) not in (float, int) or not 0 < ttl_s <= 30:
            raise ValueError("approval ttl must be greater than zero and at most 30 seconds")
        self._transport = transport
        self._context_reader = context_reader
        self._ttl = float(ttl_s)
        self._clock = clock
        self._state = Lock()
        self._dispatch = Lock()
        self._generation = 0
        self._context = None
        self._last_tick = 0
        self._closed = False
        self._stops_in_flight = 0
        self._stop_failed = False
        self._views: dict[str, _Binding] = {}
        self._pending: dict[str, tuple[Proposal, _Binding]] = {}
        self._grants: dict[str, tuple[Approval, _Binding]] = {}

    @classmethod
    def from_native(cls, exe: str | os.PathLike, *, ttl_s: float = 10.0,
                    context_reader: Callable[[], bytes] | None = None) -> SafeSession:
        """Start a matching trusted Windows binary in capture-free SDK mode."""
        if os.name != "nt":
            raise OSError("native Pulso requires Windows; use Simulator for portable tests")
        path = Path(exe)
        if not path.is_absolute() or path.drive.startswith("\\") or path.suffix.lower() != ".exe" or not path.is_file():
            raise ValueError("provide an absolute path to a trusted local Pulso core executable")
        from pulso_core import RustCore
        return cls(RustCore(argv=[path, "--sdk-v2"], protocol="pulso-sdk-v2"),
                   ttl_s=ttl_s, context_reader=context_reader)

    @property
    def checks_context(self) -> bool:
        return self._context_reader is not None

    def _read_context(self) -> bytes | None:
        # Trusted, bounded application read. Never include the value in a
        # proposal, transport frame, planner tool or exception.
        if self._context_reader is None:
            return None
        try:
            value = self._context_reader()
        except Exception:  # noqa: BLE001 - application errors may contain sensitive state
            raise CoreError("application read failed") from None
        if not _valid_context(value):
            raise CoreError("invalid application state")
        return value

    def _require_open(self) -> None:
        if self._closed:
            raise ApprovalError("session closed")
        if self._stop_failed:
            raise ApprovalError("stop delivery failed; replace the session and transport")
        if self._stops_in_flight:
            raise ApprovalError("stop delivery in progress")

    def _inventory(self, *, observing: int | None = None):
        # All reads hold _dispatch. A change seen by *any* read breaks
        # continuity, even if the original foreground returns before execute.
        try:
            result = _checked_response(self._transport.call({"cmd": "list_windows"}, timeout=5.0))
            if not result["ok"] or not _uint(result.get("tick_ms"), positive=False):
                raise CoreError("window inventory rejected")
            epoch, tick = result["epoch"], result["tick_ms"]
            desktop = _rect(result.get("desktop"), desktop=True)
            rows = _windows(result)
            restart = getattr(self._transport, "restart_count", 0)
            if not _uint(restart, positive=False):
                raise CoreError("invalid transport generation")
            witness = self._read_context()
        except Exception as exc:
            with self._state:
                self._revoke()
            if isinstance(exc, CoreError):
                raise
            raise CoreError("window inventory failed") from None
        context = (epoch, restart, desktop, tuple(row for row in rows if row[0].foreground), witness)
        with self._state:
            self._require_open()
            cancelled = observing is not None and observing != self._generation
            if self._context is not None and (context != self._context or tick < self._last_tick):
                self._revoke()
            self._context, self._last_tick = context, tick
            if cancelled:
                raise ApprovalError("observation cancelled")
            return epoch, tick, desktop, rows, restart, self._generation, witness

    def discover(self) -> tuple[Window, ...]:
        """Read minimal metadata. Native mode only queries the foreground window."""
        with self._state:
            self._require_open()
        with self._dispatch:
            return tuple(window for window, _ in self._inventory()[3])

    @staticmethod
    def _binding(rows: list[tuple[Window, str]], target: int) -> tuple[Window, str]:
        foreground = [(window, exe) for window, exe in rows if window.foreground]
        if len(foreground) != 1 or foreground[0][0].hwnd != target:
            raise ApprovalError("selected window is not the unique foreground window")
        window, exe = foreground[0]
        if window.minimized or not exe or min(window.rect[2:]) <= 0:
            raise ApprovalError("window identity or geometry is unavailable")
        return window, exe

    def _purge(self) -> None:
        now = self._clock()
        self._views = {k: v for k, v in self._views.items() if v.view.expires_at > now}
        for table in (self._pending, self._grants):
            for key in list(table):
                if not table[key][1].view.expires_at > now:
                    del table[key]

    def observe(self, target_hwnd: int) -> Observation:
        """Bind an observation before consulting an untrusted planner."""
        if not _uint(target_hwnd):
            raise ApprovalError("target must be a positive integer window handle")
        with self._state:
            self._require_open()
            generation = self._generation
            expires = self._clock() + self._ttl
        with self._dispatch:
            epoch, tick, desktop, rows, restart, generation, _ = self._inventory(observing=generation)
        window, exe = self._binding(rows, target_hwnd)
        with self._state:
            self._require_open()
            self._purge()
            remaining = min(self._ttl, expires - self._clock())
            if generation != self._generation or not math.isfinite(remaining) or remaining < .001:
                raise ApprovalError("observation expired or cancelled")
            if len(self._views) + len(self._pending) + len(self._grants) >= _MAX_PENDING:
                raise ApprovalError("too many outstanding approvals")
            view = Observation(secrets.token_urlsafe(24), window, desktop, expires)
            # Core tick sampled before the reply. Subtract the whole round trip
            # conservatively. No wall clock or shared Python/Rust origin needed.
            deadline = tick + int(remaining * 1000)
            if deadline > _MAX_U64:
                raise CoreError("invalid native deadline")
            self._views[view.id] = _Binding(view, epoch, exe, generation, restart, deadline)
            return view

    def propose(self, view: Observation, raw: Mapping[str, object]) -> Proposal:
        """Consume a view and bind one exact operation. Does not send input."""
        return self._propose(view, Action.parse(raw))

    def _propose(self, view: Observation, action: Action) -> Proposal:
        if type(view) is not Observation or type(view.id) is not str:
            raise ApprovalError("invalid observation")
        with self._state:
            self._require_open()
            self._purge()
            record = self._views.pop(view.id, None)
            if record is None or view is not record.view:
                raise ApprovalError("observation is stale, changed or already used")
            # Move between tables atomically so a concurrent observe cannot
            # reuse this slot before its proposal is registered.
            window = view.window
            point = action.point(view.desktop)
            if point is not None:
                left, top, w, h = window.rect
                if not (left <= point[0] < left + w and top <= point[1] < top + h):
                    raise ApprovalError("point outside approved window")
            proposal = Proposal(secrets.token_urlsafe(24), window.hwnd, window.pid, window.rect,
                                action, view.expires_at, window.birth, record.executable, view.desktop, point)
            if record.generation != self._generation or not self._clock() < view.expires_at:
                raise ApprovalError("observation expired or cancelled")
            self._pending[proposal.id] = (proposal, record)
        return proposal

    def prepare(self, target_hwnd: int, raw: Mapping[str, object]) -> Proposal:
        """Convenience for a host that already knows the desired operation."""
        action = Action.parse(raw)
        return self._propose(self.observe(target_hwnd), action)

    def discard(self, item: Observation | Proposal) -> None:
        """Withdraw one view or proposal without sending input."""
        with self._state:
            if type(item) is Observation:
                self._views.pop(item.id, None)
            elif type(item) is Proposal:
                self._pending.pop(item.id, None)
            else:
                raise ApprovalError("expected an observation or proposal")

    def approve(self, proposal: Proposal) -> Approval:
        """Trusted host only. Call after explicit human review of this proposal."""
        if type(proposal) is not Proposal or type(proposal.id) is not str:
            raise ApprovalError("invalid proposal")
        with self._state:
            self._require_open()
            self._purge()
            item = self._pending.pop(proposal.id, None)
            if item is None or item[0] is not proposal:
                raise ApprovalError("proposal is stale, changed or already used")
            approval = Approval(secrets.token_urlsafe(24), proposal)
            self._grants[approval.id] = (approval, item[1])
            return approval

    def _revoke(self):
        self._generation += 1
        self._views.clear()
        self._pending.clear()
        self._grants.clear()

    def execute(self, approval: Approval, *, expected_context: bytes | None = None) -> None:
        """Consume one approval, optionally requiring an independent state transition."""
        if type(approval) is not Approval or type(approval.id) is not str:
            raise ApprovalError("invalid approval")
        with self._dispatch:
            with self._state:
                self._require_open()
                self._purge()
                item = self._grants.pop(approval.id, None)
                if item is None or item[0] is not approval:
                    raise ApprovalError("approval is stale, changed or already used")
                record = item[1]
            proposal = approval.proposal
            epoch, tick, desktop, rows, restart, _, before = self._inventory()
            if expected_context is not None and (
                before is None or not _valid_context(expected_context) or expected_context == before
            ):
                raise ApprovalError("expected a distinct application state and configured reader")
            window, exe = self._binding(rows, proposal.target_hwnd)
            payload = {
                "cmd": "act", "epoch": record.epoch, "deadline_ms": record.deadline_ms,
                "target": {"hwnd": window.hwnd, "pid": window.pid, "birth": window.birth,
                           "rect": list(window.rect), "desktop": list(desktop)},
                "action": {"op": proposal.action.op, **dict(proposal.action.parameters)},
            }
            with self._state:
                self._require_open()
                if (record.generation != self._generation or not self._clock() < proposal.expires_at
                        or epoch != record.epoch or restart != record.restart or tick >= record.deadline_ms
                        or window != record.view.window or desktop != proposal.desktop or exe != record.executable):
                    raise ApprovalError("approved window, epoch or approval changed")
                # All sibling plans refer to the desktop before this dispatch.
                self._revoke()
                generation = self._generation
            try:
                result = _checked_response(self._transport.call(payload, timeout=3.0))
                point = result["point"]
                if point is not None and (type(point) is not list or len(point) != 2
                                          or any(type(n) is not int for n in point)):
                    raise CoreError("invalid point")
                if expected_context is not None and self._read_context() != expected_context:
                    raise CoreError("unverified application transition")
            except Exception:  # noqa: BLE001 - opaque transport errors must not reach agent logs
                raise OutcomeUnknown("native dispatch outcome unknown; do not retry") from None
            with self._state:
                if (not result["ok"] or result["epoch"] != record.epoch
                        or (tuple(point) if point is not None else None) != proposal.point
                        or self._generation != generation or self._closed):
                    raise OutcomeUnknown("native action rejected or interrupted; inspect before retrying")

    def cancel(self) -> None:
        """Revoke immediately. A failed stop permanently disables this session."""
        with self._state:
            if self._closed:
                return
            self._revoke()
            # A later cancel may finish first. Never hold _state over transport IO.
            self._stops_in_flight += 1
        delivered = False
        try:
            self._transport.cancel()
            delivered = True
        except Exception:  # noqa: BLE001 - opaque transport errors must not reach agent logs
            raise CoreError("native stop delivery failed") from None
        finally:
            with self._state:
                self._stop_failed |= not delivered
                self._stops_in_flight -= 1

    def close(self) -> None:
        with self._state:
            if self._closed:
                return
            self._closed = True
            self._revoke()
        try:
            self._transport.cancel()
        finally:
            self._transport.close()

    def __enter__(self) -> Self:
        return self

    def __exit__(self, *_):
        self.close()
