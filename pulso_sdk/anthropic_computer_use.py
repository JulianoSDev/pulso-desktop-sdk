"""Host-only bridge for a narrow computer_toolset_20260801 Messages subset."""
from __future__ import annotations

import re
from dataclasses import dataclass
from threading import Lock

from pulso_core import strict_json

from .broker import ProposalBroker
from .computer_use import _axis
from .session import ApprovalError, OutcomeUnknown, Proposal, SafeSession, Window

_OPERATIONS = {"left_click": "click", "mouse_move": "move_mouse"}
_ID = re.compile(r"[A-Za-z0-9_-]{1,160}")
_LIMIT = 4096


def _identifier(value: object) -> bool:
    return type(value) is str and _ID.fullmatch(value) is not None


def _counts(obj, required: set, optional=frozenset()) -> bool:
    return (type(obj) is dict and required <= obj.keys() <= required | optional
            and all(type(n) is int and n >= 0 for n in obj.values()))


def _usage(data) -> bool:
    # A closed subset of Message.usage. Reject extensions, including metadata
    # we would otherwise discard while extracting an action.
    if type(data) is not dict:
        return False
    data = data.copy()
    cache = data.pop("cache_creation", None)
    details = data.pop("output_tokens_details", None)
    geo = data.pop("inference_geo", None)
    return (data.pop("server_tool_use", None) is None
            and data.pop("service_tier", None) in (None, "standard", "priority", "batch")
            and data.pop("speed", None) in (None, "standard", "fast")
            and (geo is None or _identifier(geo))
            and (cache is None or _counts(cache, {"ephemeral_1h_input_tokens", "ephemeral_5m_input_tokens"}))
            and (details is None or _counts(details, {"thinking_tokens"}))
            and _counts(data, {"input_tokens", "output_tokens"},
                        {"cache_creation_input_tokens", "cache_read_input_tokens"}))


def _decode(raw: bytes) -> dict:
    if type(raw) is not bytes or len(raw) > 65536:
        raise ApprovalError("expected bounded original response bytes")
    try:
        data = strict_json(raw)
    except (ValueError, RecursionError):
        raise ApprovalError("invalid Messages response") from None
    if type(data) is not dict:
        raise ApprovalError("expected a complete message")
    return data


def _parse(data: dict, model: str, width: int, height: int) -> tuple[str, dict]:
    required = {"id", "model", "type", "role", "stop_reason", "content", "usage"}
    nullable = {"stop_details", "stop_sequence", "container", "diagnostics"}
    if (not required <= data.keys() <= required | nullable
            or any(data.get(key) is not None for key in nullable)
            or not _identifier(data["id"]) or data["model"] != model or data["type"] != "message"
            or data["role"] != "assistant" or data["stop_reason"] != "tool_use"
            or not _usage(data["usage"]) or type(data["content"]) is not list or len(data["content"]) != 1):
        raise ApprovalError("expected one complete direct tool turn")
    block = data["content"][0]
    if (type(block) is not dict or set(block) - {"caller"} != {"type", "toolset_name", "name", "id", "input"}
            or block["type"] != "tool_use" or block["toolset_name"] != "computer"
            or not _identifier(block["id"]) or block.get("caller") not in (None, {"type": "direct"})
            or type(block["name"]) is not str or block["name"] not in _OPERATIONS
            or type(block["input"]) is not dict or set(block["input"]) != {"coordinate"}):
        raise ApprovalError("unsupported computer member or fields")
    point = block["input"]["coordinate"]
    if type(point) is not list or len(point) != 2:
        raise ApprovalError("expected a single explicit pixel")
    return block["id"], {"op": _OPERATIONS[block["name"]],
                         "x_norm": _axis(point[0], width), "y_norm": _axis(point[1], height)}


@dataclass(frozen=True, slots=True)
class Turn:
    """Keep this exact handle with the originating request, outside model input."""

    view: str
    frame_size: tuple[int, int]


@dataclass(frozen=True, slots=True)
class Review:
    """For the host approval surface only."""

    request_id: str
    message_id: str
    tool_use_id: str
    proposal: Proposal


class AnthropicGate:
    """One trusted host, one non-streaming request or decision at a time.

    Construct once per dedicated session. Never expose any method as a model tool.
    All operations except cancel belong to one host loop. No network or capture.
    """

    def __init__(self, session: SafeSession, target: Window, *, model: str, allowed: set[str] | frozenset[str]):
        if (not session.checks_context or not _identifier(model)
                or not set(allowed) <= set(_OPERATIONS.values())):
            raise ValueError("require a context reader, pinned model and supported operations")
        self._model = model
        self._broker = ProposalBroker(session, target, allowed=allowed)
        self._lock = Lock()
        self._turn: Turn | None = None
        self._review: Review | None = None
        self._seen: set[tuple[str, str]] = set()
        self._busy = self._halted = False

    def begin(self, *, frame_size: tuple[int, int]) -> Turn:
        """Bind before capturing the exact unscaled full desktop and requesting inference."""
        with self._lock:
            if self._halted or self._busy or self._review or self._turn:
                raise ApprovalError("gate unavailable")
            geometry = self._broker.describe()
            if (type(frame_size) is not tuple or any(type(n) is not int for n in frame_size)
                    or tuple(geometry["desktop"][2:]) != frame_size):
                self._broker.discard_view(geometry["view"])
                raise ApprovalError("frame must match the full virtual desktop")
            self._turn = Turn(geometry["view"], frame_size)
            return self._turn

    def _remember(self, request_id: str, data: dict) -> None:
        # Burn even IDs of rejected batches and safety-blocked turns. Never
        # evict old IDs to make room. A new session needs fresh transport work.
        ids = [("request", request_id), ("message", data.get("id"))]
        if type(data.get("content")) is list:
            ids.extend(("tool", b.get("id")) for b in data["content"] if type(b) is dict)
        keys = {(kind, value) for kind, value in ids if _identifier(value)}
        duplicate = bool(keys & self._seen)
        if len(keys) + len(self._seen) > _LIMIT:
            self._halted = True
            raise ApprovalError("session identifier capacity exhausted")
        self._seen.update(keys)
        if duplicate or not _identifier(request_id):
            raise ApprovalError("missing or reused response identifier")

    def stage(self, turn: Turn, raw: bytes, *, request_id: str, safety_clear: bool) -> Review:
        """Consume the original request handle once. Require affirmative host policy clearance."""
        with self._lock:
            if turn is None or turn is not self._turn:
                raise ApprovalError("wrong or consumed request")
            self._turn = None
            try:
                data = _decode(raw)
                self._remember(request_id, data)
                if safety_clear is not True:
                    raise ApprovalError("unresolved provider or host safety check")
                tool_id, action = _parse(data, self._model, *turn.frame_size)
            except ApprovalError:
                self._broker.discard_view(turn.view)
                raise
            self._broker.propose(view=turn.view, action=action)
            pending = self._broker.pending
            if pending is None:
                raise ApprovalError("proposal cancelled")
            self._review = Review(request_id, data["id"], tool_id, pending)
            return self._review

    def decide(self, review: Review, *, approved: bool, expected_context: bytes | None = None) -> dict:
        """Return a correlated tool_result only on explicit denial or verified application success."""
        with self._lock:
            if (review is None or review is not self._review or type(approved) is not bool
                    or (approved and expected_context is None)):
                raise ApprovalError("need original review, explicit decision and expected effect")
            self._review = None
            self._busy = True
        try:
            self._broker.decide(review.proposal, approved=approved, expected_context=expected_context)
        except OutcomeUnknown:
            with self._lock:
                self._halted = True
            raise
        finally:
            with self._lock:
                self._busy = False
        return {"type": "tool_result", "tool_use_id": review.tool_use_id, "toolset_name": "computer",
                "is_error": not approved, "content": "Verified" if approved else "Denied"}

    def cancel(self) -> None:
        """Revoke first, even while the host is waiting for IO. Never clear quarantine."""
        try:
            self._broker.cancel()
        finally:
            with self._lock:
                self._turn = self._review = None
