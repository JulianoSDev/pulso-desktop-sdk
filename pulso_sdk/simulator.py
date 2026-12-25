"""In-memory protocol simulator: no OS input, screenshots, network or files."""
from __future__ import annotations

from copy import deepcopy
from threading import Lock

from .session import Action


class Simulator:
    """Synthetic desktop for tests of the SDK policy, not a Win32 emulator."""

    def __init__(self):
        self.epoch = 1
        self.tick_ms = 0
        self.desktop = [0, 0, 1600, 600]
        self.points: list[tuple[int, int] | None] = []
        self._lock = Lock()
        self.closed = False
        self.windows = [
            {"hwnd": 101, "pid": 11, "birth": 1001, "rect": [0, 0, 800, 600], "exe": "synthetic-editor.exe",
             "title": "Synthetic editor", "foreground": True, "minimized": False},
            {"hwnd": 202, "pid": 22, "birth": 1002, "rect": [800, 0, 800, 600], "exe": "synthetic-viewer.exe",
             "title": "Synthetic viewer", "foreground": False, "minimized": False},
        ]
        self.actions: list[dict] = []

    def call(self, payload: dict, timeout: float | None = None) -> dict:
        with self._lock:
            if self.closed:
                raise OSError("simulator closed")
            op = payload.get("cmd")
            if op == "list_windows":
                return {"ok": True, "epoch": self.epoch, "windows": deepcopy(self.windows),
                        "tick_ms": self.tick_ms, "desktop": list(self.desktop)}
            if op == "ping":
                return {"ok": True, "epoch": self.epoch}
            foreground = [w for w in self.windows if w["foreground"] and not w["minimized"]]
            rejected = {"ok": False, "epoch": self.epoch, "error": "rejected"}
            if (op != "act" or set(payload) != {"cmd", "epoch", "deadline_ms", "target", "action"}
                    or type(payload["epoch"]) is not int or payload["epoch"] != self.epoch
                    or type(payload["deadline_ms"]) is not int
                    or not 0 < payload["deadline_ms"] - self.tick_ms <= 30_000 or len(foreground) != 1):
                return rejected
            w = foreground[0]
            expected = {k: w[k] for k in ("hwnd", "pid", "birth", "rect")}
            if payload["target"] != {**expected, "desktop": self.desktop}:
                return rejected
            try:
                raw = dict(payload["action"])
                if raw.get("key") == "esc":
                    raw["key"] = "escape"
                action = Action.parse(raw)
            except (TypeError, ValueError):
                return rejected
            point = action.point(self.desktop)
            x, y, width, height = w["rect"]
            if point and not (x <= point[0] < x + width and y <= point[1] < y + height):
                return rejected
            self.actions.append(action.native_payload(w["hwnd"], w["pid"], self.epoch))
            self.points.append(point)
            return {"ok": True, "epoch": self.epoch, "point": list(point) if point else None}

    def foreground(self, hwnd: int) -> None:
        with self._lock:
            if not any(w["hwnd"] == hwnd for w in self.windows):
                raise ValueError("unknown synthetic window")
            for window in self.windows:
                window["foreground"] = window["hwnd"] == hwnd
            self.epoch += 1

    def takeover(self) -> None:
        with self._lock:
            self.epoch += 1

    def cancel(self) -> None:
        self.takeover()

    def close(self) -> None:
        with self._lock:
            self.closed = True
