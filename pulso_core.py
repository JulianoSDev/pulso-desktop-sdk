import json
import math
import os
import queue
import subprocess
import threading
import time
from pathlib import Path
from typing import ClassVar


def _unique_fields(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("duplicate JSON field")
        result[key] = value
    return result


def _finite_number(raw):
    number = float(raw)
    if not math.isfinite(number):
        raise ValueError("non-finite JSON number")
    return number


def strict_json(line: bytes):
    """Decode a UTF-8 protocol frame without ambiguous or non-finite fields."""
    return json.loads(line.decode("utf-8"), object_pairs_hook=_unique_fields,
                      parse_float=_finite_number, parse_constant=_finite_number)


class RustCore:
    _MAX_BINARY_BYTES = 32 * 1024 * 1024
    _MAX_JSON_LINE_BYTES = 1024 * 1024
    _TIMEOUTS: ClassVar = {
        "ping": 3.0,
        "capture": 10.0,
        "list_windows": 5.0,
        "cursor_pos": 3.0,
    }

    def __init__(self, exe=None, argv=None, *, protocol=None):
        self._protocol = protocol
        self._seq = 0
        self._stop_version = 0
        self._inventory_peer = None
        default_exe = (
            Path(__file__).resolve().parent
            / "pulso-core"
            / "target"
            / "release"
            / "pulso-core.exe"
        )
        self.exe = os.path.abspath(os.fspath(exe) if exe is not None else os.fspath(default_exe))
        self._argv = (
            [os.fspath(arg) for arg in argv]
            if argv is not None
            else [self.exe]
        )

        self._lock = threading.Lock()
        self._write = threading.Lock()
        self._state = threading.Lock()

        self._proc = None
        self._queue = None
        self._reader = None
        self._writer = None
        # One serial call plus one reserved shutdown sentinel. Stop uses a
        # separate path and the same byte-level lock to avoid frame interleaving.
        self._jobs = queue.Queue(maxsize=2)
        self._closed = False
        self.restart_count = 0
        self._spawned = False

    @staticmethod
    def _default_timeout(cmd):
        if cmd in RustCore._TIMEOUTS:
            return RustCore._TIMEOUTS[cmd]
        try:
            value = float(os.environ.get("PULSO_CORE_TIMEOUT_S", "15.0"))
        except (TypeError, ValueError):
            return 15.0
        return value if math.isfinite(value) and value > 0 else 15.0

    @staticmethod
    def _read_exact(stream, size):
        if isinstance(size, bool) or not isinstance(size, int) or not 0 <= size <= RustCore._MAX_BINARY_BYTES:
            raise ValueError("pulso-core invalid binary payload size")
        data = bytearray()
        while len(data) < size:
            chunk = stream.read(min(size - len(data), 1024 * 1024))
            if not chunk:
                raise EOFError(
                    f"pulso-core incomplete binary payload: {len(data)}/{size} bytes"
                )
            data.extend(chunk)
        return bytes(data)

    @staticmethod
    def _reader_loop(proc, responses, protocol=None):
        stream = proc.stdout
        try:
            while True:
                line = stream.readline(RustCore._MAX_JSON_LINE_BYTES + 1)
                if len(line) > RustCore._MAX_JSON_LINE_BYTES:
                    raise ValueError("pulso-core JSON response exceeds limit")
                if not line:
                    raise EOFError("pulso-core stdout closed")
                if not line.endswith(b"\n"):
                    raise ValueError("unterminated core response")
                response = strict_json(line)
                if not isinstance(response, dict):
                    raise TypeError("pulso-core invalid JSON response")
                result = response.get("result", response)
                if isinstance(result, dict) and "binary" in result:
                    if protocol or result["binary"] is not True:
                        raise ValueError("unexpected binary response")
                    result["jpeg"] = RustCore._read_exact(stream, result["bytes"])
                responses.put_nowait((True, response))
        except queue.Full:
            # Exactly one call can be outstanding. Never wait for a slow host.
            try:
                proc.kill()
            except OSError:
                pass
        except (OSError, ValueError, RecursionError, TypeError, KeyError, EOFError) as exc:
            try:
                responses.put_nowait((False, exc))
            except queue.Full:
                pass
        finally:
            try:
                stream.close()
            except (OSError, ValueError):
                pass

    @staticmethod
    def _dispose_proc(proc):
        if proc is None:
            return
        try:
            if proc.poll() is None:
                proc.kill()
        except (OSError, ProcessLookupError):
            pass
        try:
            proc.wait(timeout=1.0)
        except (subprocess.TimeoutExpired, OSError):
            pass
        if proc.stdin is not None:
            try:
                proc.stdin.close()
            except (OSError, ValueError):
                pass

    def _kill_proc(self, proc=None):
        with self._state:
            if proc is None:
                proc = self._proc
            if proc is None:
                return
            if self._proc is proc:
                self._proc = None
                self._queue = None
                self._reader = None
        self._dispose_proc(proc)

    def _ensure_proc(self):
        with self._state:
            if self._closed:
                raise RuntimeError("pulso-core is closed")
            proc = self._proc
            if (
                proc is not None
                and proc.poll() is None
                and self._reader is not None
                and self._reader.is_alive()
            ):
                return proc, self._queue
            self._proc = None
            self._queue = None
            self._reader = None

        if proc is not None:
            self._dispose_proc(proc)

        if len(self._argv) == 1 and self._argv[0] == self.exe and not os.path.exists(self.exe):
            raise FileNotFoundError(f"Binário Rust não encontrado em {self.exe}")

        creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0) if os.name == "nt" else 0
        proc = subprocess.Popen(
            self._argv,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            bufsize=0,
            creationflags=creationflags,
            # SDK children have no need for provider keys, proxies or host paths.
            env=({k: os.environ[k] for k in ("SystemRoot", "WINDIR") if k in os.environ}
                 if self._protocol else None),
        )
        responses = queue.Queue(maxsize=1)
        reader = threading.Thread(
            target=self._reader_loop,
            args=(proc, responses, self._protocol),
            name=f"pulso-core-reader-{proc.pid}",
            daemon=True,
        )
        try:
            with self._state:
                if self._closed:
                    raise RuntimeError("pulso-core is closed")
                reader.start()
                if self._spawned:
                    self.restart_count += 1
                self._spawned = True
                self._proc = proc
                self._queue = responses
                self._reader = reader
        except BaseException:
            self._dispose_proc(proc)
            if not reader.is_alive() and proc.stdout is not None:
                try:
                    proc.stdout.close()
                except (OSError, ValueError):
                    pass
            raise
        return proc, responses

    @staticmethod
    def _write_all(stream, data):
        view = memoryview(data)
        while view:
            written = stream.write(view)
            if written is None or written <= 0:
                raise BrokenPipeError("pulso-core stdin closed")
            view = view[written:]
        stream.flush()

    @staticmethod
    def _writer_loop(jobs):
        while (job := jobs.get()) is not None:
            job()
            del job  # do not retain a frame (or the host) while idle

    def _write_request(self, proc, data, deadline, *, mutation=False):
        completed = threading.Event()
        errors = []

        def writer():
            acquired = False
            try:
                remaining = deadline - time.monotonic()
                if remaining <= 0 or not self._write.acquire(timeout=remaining):
                    raise TimeoutError("pulso-core write timeout")
                acquired = True
                with self._state:
                    if self._proc is not proc or self._closed:
                        raise BrokenPipeError("pulso-core process unavailable")
                    if mutation:
                        if self._inventory_peer != (proc, self._stop_version):
                            raise BrokenPipeError("core changed or stopped after inventory")
                        self._inventory_peer = None
                if time.monotonic() >= deadline:
                    raise TimeoutError("pulso-core write timeout")
                self._write_all(proc.stdin, data)
            except (OSError, RuntimeError, ValueError, OverflowError) as exc:
                errors.append(exc)
            finally:
                if acquired:
                    self._write.release()
                completed.set()

        with self._state:
            if self._closed or self._proc is not proc:
                raise BrokenPipeError("pulso-core process unavailable")
            if self._writer is None or not self._writer.is_alive():
                self._writer = threading.Thread(
                    target=self._writer_loop, args=(self._jobs,),
                    name="pulso-core-writer", daemon=True,
                )
                self._writer.start()
            if self._jobs.qsize():
                raise TimeoutError("pulso-core writer unavailable")
            self._jobs.put_nowait(writer)

        remaining = deadline - time.monotonic()
        if remaining <= 0 or not completed.wait(remaining):
            raise TimeoutError("pulso-core write timeout")
        if errors:
            raise errors[0]

    def call(self, payload, timeout=None):
        cmd = payload.get("cmd", payload.get("command", ""))
        timeout = self._default_timeout(cmd) if timeout is None else float(timeout)
        if not math.isfinite(timeout) or timeout < 0:
            raise ValueError("timeout must be finite and non-negative")

        deadline = time.monotonic() + timeout
        if not self._lock.acquire(timeout=timeout):
            raise TimeoutError("pulso-core lock timeout")
        try:
            payload = dict(payload)
            if self._protocol:
                self._seq += 1
                payload = {"protocol": self._protocol, "seq": self._seq, "request": payload}
            data = (json.dumps(payload, ensure_ascii=False, separators=(",", ":"),
                               allow_nan=False).encode("utf-8") + b"\n")
            if len(data) > self._MAX_JSON_LINE_BYTES:
                raise ValueError("pulso-core JSON request exceeds limit")

            # Never replay input or a capture that writes to disk. Both attempts
            # share one budget and dispose of the failed process, even on retry.
            readonly = cmd in ("ping", "list_windows", "cursor_pos") or (
                cmd == "capture" and payload.get("out_path") == "-"
            )
            for attempt in range(2):
                proc = None
                try:
                    if time.monotonic() >= deadline:
                        raise TimeoutError
                    proc, responses = self._ensure_proc()
                    stop_version = self._stop_version
                    self._write_request(proc, data, deadline, mutation=self._protocol and cmd == "act")
                    success, response = responses.get(timeout=max(0, deadline - time.monotonic()))
                    if not success:
                        raise response
                    if time.monotonic() > deadline:
                        raise TimeoutError
                    if self._protocol and (response.get("protocol") != self._protocol
                            or type(response.get("seq")) is not int or response["seq"] != self._seq):
                        raise ValueError("uncorrelated core response")
                    if self._protocol and cmd == "list_windows" and response.get("ok") is True:
                        with self._state:
                            self._inventory_peer = (proc, stop_version)
                    return response
                except BaseException as exc:
                    if proc is not None:
                        self._kill_proc(proc)
                    if isinstance(exc, (queue.Empty, TimeoutError)):
                        raise TimeoutError(f"pulso-core timeout: {cmd}") from exc
                    if attempt or not readonly or not isinstance(exc, (EOFError, OSError)):
                        raise
        finally:
            self._lock.release()

    def cancel(self):
        deadline = time.monotonic() + 0.2
        with self._state:
            self._stop_version += 1
            self._inventory_peer = None
            proc = self._proc
            if self._closed or proc is None or proc.poll() is not None:
                return
        def failed_stop():
            if self._protocol:
                # An unresponsive v2 peer must never be reused after losing
                # a stop. This cannot undo a previously committed input.
                self._kill_proc(proc)
                raise OSError("pulso-core stop write failed")

        if not self._write.acquire(timeout=max(0, deadline - time.monotonic())):
            failed_stop()
            return
        completed = threading.Event()
        delivered = False

        def send_cancel():
            nonlocal delivered
            try:
                with self._state:
                    if self._closed or self._proc is not proc:
                        return
                # pulso-core/src/guard.rs expects exact line "stop"
                if proc.poll() is None and proc.stdin is not None and not proc.stdin.closed:
                    self._write_all(proc.stdin, b"stop\n")
                    delivered = True
            except (BrokenPipeError, OSError, ValueError):
                pass
            finally:
                self._write.release()
                completed.set()

        try:
            threading.Thread(
                target=send_cancel,
                name=f"pulso-core-cancel-{proc.pid}",
                daemon=True,
            ).start()
        except RuntimeError:
            self._write.release()
            failed_stop()
            return
        # Legacy callers retain asynchronous stop. For v2, confirm the write
        # within one budget. This is not an acknowledgement from the child.
        if self._protocol and (not completed.wait(max(0, deadline - time.monotonic())) or not delivered):
            failed_stop()

    def close(self):
        with self._state:
            if self._closed:
                return
            self._closed = True
            proc = self._proc
            reader = self._reader
            writer = self._writer
            if writer is not None:
                self._jobs.put_nowait(None)
            self._writer = None
            self._proc = None
            self._queue = None
            self._reader = None
        self._dispose_proc(proc)
        for worker in (writer, reader):
            if worker is not None and worker is not threading.current_thread():
                worker.join(timeout=1.0)

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc_value, traceback):
        self.close()
