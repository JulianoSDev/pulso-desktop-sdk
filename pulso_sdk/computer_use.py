"""Proposal-only adapter for a single OpenAI Responses computer_call item."""
from __future__ import annotations

from threading import Lock

from pulso_core import strict_json

from .broker import ProposalBroker
from .session import ApprovalError


def _axis(pixel: object, size: int) -> int:
    if type(pixel) is not int or not 0 <= pixel < size:
        raise ApprovalError("invalid frame coordinate")
    if size == 1:
        return 0
    grid = (pixel * 1000 + (size - 1) // 2) // (size - 1)
    if (grid * (size - 1) + 500) // 1000 != pixel:
        raise ApprovalError("pixel cannot be represented exactly on the desktop grid")
    return grid


def _parse(raw: bytes, width: int, height: int) -> dict:
    if type(raw) is not bytes or len(raw) > 65536:
        raise ApprovalError("expected one bounded UTF-8 item")
    try:
        call = strict_json(raw)
    except (ValueError, RecursionError):
        raise ApprovalError("invalid computer call encoding") from None
    if (type(call) is not dict
            or set(call) != {"type", "id", "call_id", "status", "pending_safety_checks", "actions"}
            or call["type"] != "computer_call" or call["status"] != "completed"
            or any(type(call[k]) is not str or not call[k] for k in ("id", "call_id"))
            or call["pending_safety_checks"] != []
            or type(call["actions"]) is not list or len(call["actions"]) != 1):
        raise ApprovalError("expected one completed action with no pending safety checks")
    item = call["actions"][0]
    if type(item) is not dict:
        raise ApprovalError("invalid computer action")
    kind = item.get("type")
    if kind == "keypress" and set(item) == {"type", "keys"}:
        keys = item["keys"]
        if type(keys) is list and len(keys) == 1 and type(keys[0]) is str and keys[0].isascii():
            return {"op": "tap_key", "key": keys[0].lower()}
    if kind not in ("click", "move") or item.get("keys", []) != []:
        raise ApprovalError("unsupported operation or modifiers")
    fields = {"type", "x", "y"}
    if kind == "click":
        fields.add("button")
        if item.get("button") != "left":
            raise ApprovalError("only a left click can be proposed")
    if set(item) - {"keys"} != fields:
        raise ApprovalError("unexpected action fields")
    return {"op": "click" if kind == "click" else "move_mouse",
            "x_norm": _axis(item["x"], width), "y_norm": _axis(item["y"], height)}


class ComputerTurn:
    """Host-owned, one attempt per unscaled, full virtual desktop frame.

    Construct before inference. Supply the original single-item JSON bytes to
    stage. Never attach a late response to another turn. No capture or IO.
    """

    def __init__(self, broker: ProposalBroker, *, frame_size: tuple[int, int]):
        if (type(frame_size) is not tuple or len(frame_size) != 2
                or any(type(n) is not int or n < 1 for n in frame_size)):
            raise ApprovalError("expected a pair of pixel dimensions")
        geometry = broker.describe()
        if tuple(geometry["desktop"][2:]) != frame_size:
            raise ApprovalError("frame must match the full virtual desktop")
        self._broker = broker
        self._size = frame_size
        self._view = geometry["view"]
        self._lock = Lock()

    def stage(self, raw: bytes) -> dict:
        """Bind one supported action to the original view for host review."""
        with self._lock:
            if not self._view:
                raise ApprovalError("turn already consumed")
            view, self._view = self._view, ""
        return self._broker.propose(view=view, action=_parse(raw, *self._size))
