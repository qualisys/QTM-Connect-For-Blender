# SPDX-License-Identifier: MIT
"""Background QTM real-time client. No ``bpy`` in this module.

A :class:`QtmReceiver` owns one daemon thread that runs an asyncio event loop with the Qualisys
Python SDK (``qtm_rt`` 3.x, vendored under ``vendor/``). The thread never touches Blender data:
every incoming packet is reduced to an immutable :class:`Frame` and published as the latest
frame; the Blender side polls :meth:`QtmReceiver.take_frame` from a ``bpy.app.timers`` callback
on the main thread. Status fields are plain attributes written by one thread and read by the
other (attribute assignment is atomic in CPython), so no locks are needed. Every worker thread
carries a generation number; a thread that outlives ``stop()`` (e.g. stuck in a connect) can no
longer touch the receiver's state.

Coordinates stay in QTM units here (millimetres, right-handed Z-up); conversion to Blender
metres happens in ``retarget.py``.

The module is importable from plain Python (see ``tests/probe_receiver.py``).
"""
from __future__ import annotations

import asyncio
import functools
import logging
import threading
import time
import xml.etree.ElementTree as ET
from collections import deque
from dataclasses import dataclass
from typing import Optional

try:
    from .vendor import qtm_rt
    from .vendor.qtm_rt.protocol import QRTCommandException

    QTM_RT_IMPORT_ERROR = None
except Exception as _exc:  # pragma: no cover - surfaced in the UI
    qtm_rt = None
    QRTCommandException = Exception
    QTM_RT_IMPORT_ERROR = repr(_exc)

LOG = logging.getLogger(__name__)

DEFAULT_HOST = "127.0.0.1"
DEFAULT_PORT = 22223  # QTM RT little-endian data port (22222 is the base port, 22224 big-endian)
DEFAULT_PROTOCOL_VERSION = "1.25"
SDK_VERSION = "3.1.0"

# Connection states (strings so the UI can show them directly)
DISCONNECTED = "DISCONNECTED"
CONNECTING = "CONNECTING"
WAITING = "WAITING"  # connected and stream requested, but QTM sends no frames yet
STREAMING = "STREAMING"
RECONNECTING = "RECONNECTING"
ERROR = "ERROR"

# QTM events after which the skeleton/6DOF definitions may have changed
_REFRESH_EVENTS = {
    "EventConnected",
    "EventCaptureStarted",
    "EventRTfromFileStarted",
    "EventCalibrationStopped",
    "EventCameraSettingsChanged",
}


# --------------------------------------------------------------------------------------------
# QTM parameter model (GetParameters skeleton 6d)
# --------------------------------------------------------------------------------------------

@dataclass(frozen=True)
class SegmentDef:
    """One skeleton segment as defined by QTM."""

    name: str
    id: int
    parent_id: int  # 0 = root segment
    t_pos: tuple  # T-pose position (x, y, z) in mm, relative to the parent (root: global)
    t_rot: tuple  # T-pose rotation quaternion (x, y, z, w), relative to the parent
    # QTM's <Transform> (the fitted pose), when the definition has one besides <DefaultTransform>.
    # A second candidate for the calibration pose (see retarget.choose_calibration).
    fit_pos: Optional[tuple] = None
    fit_rot: Optional[tuple] = None


@dataclass(frozen=True)
class SkeletonDef:
    name: str
    scale: float
    segments: tuple  # SegmentDef, depth-first with parents before children (= stream order)

    def root(self) -> Optional[SegmentDef]:
        for seg in self.segments:
            if seg.parent_id == 0:
                return seg
        return self.segments[0] if self.segments else None

    def segment(self, name: str) -> Optional[SegmentDef]:
        for seg in self.segments:
            if seg.name == name:
                return seg
        return None

    def signature(self) -> tuple:
        """Cheap fingerprint of the calibration (names, hierarchy, T-pose)."""
        return (
            self.name,
            tuple(
                (
                    s.name, s.id, s.parent_id, tuple(round(v, 1) for v in s.t_pos), tuple(round(v, 3) for v in s.t_rot),
                    tuple(round(v, 1) for v in s.fit_pos) if s.fit_pos else None,
                    tuple(round(v, 3) for v in s.fit_rot) if s.fit_rot else None,
                )
                for s in self.segments
            ),
        )


def _xyz(el) -> tuple:
    if el is None:
        return (0.0, 0.0, 0.0)
    return (float(el.get("X", 0.0)), float(el.get("Y", 0.0)), float(el.get("Z", 0.0)))


def _xyzw(el) -> tuple:
    if el is None:
        return (0.0, 0.0, 0.0, 1.0)
    return (float(el.get("X", 0.0)), float(el.get("Y", 0.0)), float(el.get("Z", 0.0)), float(el.get("W", 1.0)))


def _parse_segment_tree(el, parent_id: int, out: list) -> None:
    """Hierarchical <Segment> (protocol >= 1.21). The T-pose is the DefaultTransform; the C#/Unity
    SDK reads the same element. Transform is the fallback when it is absent, and is kept as the
    fitted pose (``fit_pos``/``fit_rot``) when both are there."""
    sid = int(el.get("ID"))
    name = el.get("Name") or f"Segment{sid}"
    default = el.find("DefaultTransform")
    fitted = el.find("Transform")
    has_default = default is not None and default.find("Position") is not None
    has_fitted = fitted is not None and fitted.find("Position") is not None
    tf = default if has_default else fitted
    pos = _xyz(tf.find("Position") if tf is not None else None)
    rot = _xyzw(tf.find("Rotation") if tf is not None else None)
    fit_pos = fit_rot = None
    if has_default and has_fitted:
        fit_pos, fit_rot = _xyz(fitted.find("Position")), _xyzw(fitted.find("Rotation"))
    out.append(SegmentDef(name, sid, parent_id, pos, rot, fit_pos, fit_rot))
    for child in el.findall("Segment"):
        _parse_segment_tree(child, sid, out)


def parse_skeletons(root) -> list:
    """Skeleton definitions from a QTM parameters XML root (both the hierarchical format of
    protocol 1.21+ and the flat Parent_ID format of older QTM versions)."""
    result = []
    skeletons = root.find("Skeletons")
    if skeletons is None:
        return result
    for sk in skeletons.findall("Skeleton"):
        name = sk.get("Name", "")
        try:
            scale = float(sk.findtext("Scale", "1"))
        except ValueError:
            scale = 1.0
        segs: list = []
        container = sk.find("Segments")
        if container is not None:
            for seg in container.findall("Segment"):
                _parse_segment_tree(seg, 0, segs)
        else:
            for seg in sk.findall("Segment"):
                segs.append(
                    SegmentDef(
                        seg.get("Name", ""),
                        int(seg.get("ID")),
                        int(seg.get("Parent_ID", 0)),
                        _xyz(seg.find("Position")),
                        _xyzw(seg.find("Rotation")),
                    )
                )
        result.append(SkeletonDef(name, scale, tuple(segs)))
    return result


def parse_bodies(root) -> list:
    """6DOF body names, in stream order."""
    the6d = root.find("The_6D")
    if the6d is None:
        return []
    return [body.findtext("Name", "") for body in the6d.findall("Body")]


def parse_parameters(xml_bytes: bytes):
    root = ET.fromstring(xml_bytes)
    return parse_skeletons(root), parse_bodies(root)


# --------------------------------------------------------------------------------------------
# Frames and configuration
# --------------------------------------------------------------------------------------------

@dataclass(frozen=True)
class Frame:
    """One data packet, reduced to plain tuples.

    ``skeletons``: one entry per skeleton in GetParameters order, each a tuple of
    ``(segment_id, (x, y, z) mm, (qx, qy, qz, qw))``; an empty tuple means QTM is not tracking
    that skeleton in this frame. ``bodies``: one ``((x, y, z) mm, (m0 .. m8))`` per 6DOF body
    (rotation matrix, column-major, NaN when untracked), or ``None`` when 6DOF is not streamed.
    """

    number: int
    timestamp_us: int
    received: float  # time.perf_counter() on arrival
    skeletons: tuple
    bodies: Optional[tuple]


@dataclass(frozen=True)
class ReceiverConfig:
    host: str = DEFAULT_HOST
    port: int = DEFAULT_PORT
    protocol_version: str = DEFAULT_PROTOCOL_VERSION
    want_skeleton: bool = True
    want_6dof: bool = True
    skeleton_global: bool = True  # 'skeleton:global' (QTM 2020+) instead of parent-relative 'skeleton'
    stream_rate: int = 0  # 0 = every frame, else 'frequency:<n>'
    auto_reconnect: bool = True
    timeout: float = 5.0

    def components(self) -> list:
        comps = []
        if self.want_skeleton:
            comps.append("skeleton:global" if self.skeleton_global else "skeleton")
        if self.want_6dof:
            comps.append("6d")
        return comps

    def parameters(self) -> list:
        params = []
        if self.want_skeleton:
            params.append("skeleton")
        if self.want_6dof:
            params.append("6d")
        return params


def _text(value) -> str:
    if isinstance(value, bytes):
        return value.decode("utf-8", "replace")
    return str(value)


class _LastErrorHandler(logging.Handler):
    """The SDK logs connection failures instead of raising; keep the last message for the UI."""

    def __init__(self):
        super().__init__(level=logging.ERROR)
        self.last = ""

    def emit(self, record):
        self.last = record.getMessage()


# --------------------------------------------------------------------------------------------
# Receiver
# --------------------------------------------------------------------------------------------

class QtmReceiver:
    """Thread + asyncio loop around ``qtm_rt``. Create once, ``start``/``stop`` many times."""

    def __init__(self):
        self.config = ReceiverConfig()
        self.state = DISCONNECTED
        self.error = ""
        self.qtm_version = ""
        # (revision, skeleton_defs, body_names): replaced as one object so readers never see a
        # half-updated set. The three attributes below mirror it for convenience.
        self.definitions: tuple = (0, (), ())
        self.skeleton_defs: tuple = ()
        self.body_names: tuple = ()
        self.defs_revision = 0
        self.frames_received = 0
        self.rate_hz = 0.0
        self.last_frame_time = 0.0
        self.last_event = ""
        self.effective_skeleton_global = True  # False after falling back to parent-relative data
        self.log: deque = deque(maxlen=40)

        self._latest: Optional[Frame] = None
        self._taken: Optional[Frame] = None
        self._thread: Optional[threading.Thread] = None
        self._generation = 0  # bumped by start() and stop(); worker threads check it before writing
        self._loop: Optional[asyncio.AbstractEventLoop] = None
        self._stop_event: Optional[asyncio.Event] = None
        self._refresh_event: Optional[asyncio.Event] = None
        self._ready = threading.Event()
        self._rate_count = 0
        self._rate_t0 = 0.0
        self._last_structure_check = 0.0
        self._session_frames = 0
        self._pending_refresh = False
        self._sdk_errors = _LastErrorHandler()

    # ---- main-thread API -------------------------------------------------------------------

    def start(self, config: ReceiverConfig) -> None:
        if qtm_rt is None:
            raise RuntimeError(f"The qtm_rt SDK could not be imported: {QTM_RT_IMPORT_ERROR}")
        self.stop()
        self.config = config
        self.state = CONNECTING
        self.error = ""
        self.qtm_version = ""
        self.definitions = (self.defs_revision, (), ())
        self.skeleton_defs = ()
        self.body_names = ()
        self._latest = None
        self._taken = None
        self.frames_received = 0
        self.rate_hz = 0.0
        self._rate_count = 0
        self._rate_t0 = time.perf_counter()
        self._generation += 1
        self._ready.clear()
        self._thread = threading.Thread(target=self._run, args=(self._generation,), name="qtm-receiver", daemon=True)
        self._thread.start()
        self._ready.wait(2.0)

    def stop(self, join_timeout: float = 3.0) -> None:
        thread = self._thread
        if thread is None:
            return
        loop, stop_event = self._loop, self._stop_event
        # From here on the old thread is a bystander: new generation, and it no longer owns the
        # shared loop/event slots even if it is still stuck in a connect attempt.
        self._generation += 1
        self._loop = None
        self._stop_event = None
        self._refresh_event = None
        if loop is not None and stop_event is not None:
            try:
                loop.call_soon_threadsafe(stop_event.set)
            except RuntimeError:
                pass  # loop already closed
        thread.join(join_timeout)
        if thread.is_alive():
            self._log("receiver thread is still shutting down in the background")
        self._thread = None
        self.state = DISCONNECTED
        self.rate_hz = 0.0

    def is_running(self) -> bool:
        return self._thread is not None and self._thread.is_alive()

    def request_parameters_refresh(self) -> None:
        loop, ev = self._loop, self._refresh_event
        if loop is not None and ev is not None:
            try:
                loop.call_soon_threadsafe(ev.set)
            except RuntimeError:
                pass

    def take_frame(self) -> Optional[Frame]:
        """The newest frame if it was not returned before, else None."""
        frame = self._latest
        if frame is None or frame is self._taken:
            return None
        self._taken = frame
        return frame

    def latest(self) -> Optional[Frame]:
        return self._latest

    def skeleton_index(self, name: str) -> Optional[int]:
        defs = self.definitions[1]
        for i, skel in enumerate(defs):
            if skel.name == name:
                return i
        lowered = name.lower()
        for i, skel in enumerate(defs):
            if skel.name.lower() == lowered:
                return i
        return None

    # ---- worker thread ---------------------------------------------------------------------

    def _alive(self, gen: int) -> bool:
        return gen == self._generation

    def _log(self, message: str) -> None:
        LOG.info(message)
        self.log.append(f"{time.strftime('%H:%M:%S')} {message}")

    def _set_state(self, gen: int, state: str) -> None:
        if self._alive(gen):
            self.state = state

    def _fail(self, gen: int, message: str) -> None:
        self._log(message)
        if self._alive(gen):
            self.error = message
            self.state = ERROR

    def _run(self, gen: int) -> None:
        loop = asyncio.new_event_loop()
        asyncio.set_event_loop(loop)
        stop_event = asyncio.Event()
        refresh_event = asyncio.Event()
        if self._alive(gen):
            self._loop, self._stop_event, self._refresh_event = loop, stop_event, refresh_event
        sdk_log = logging.getLogger("qtm_rt")
        sdk_log.addHandler(self._sdk_errors)
        self._ready.set()
        try:
            loop.run_until_complete(self._main(gen, stop_event, refresh_event))
        except Exception as exc:  # noqa: BLE001 - the thread must never die silently
            LOG.exception("receiver crashed")
            self._fail(gen, f"receiver crashed: {exc!r}")
        finally:
            sdk_log.removeHandler(self._sdk_errors)
            try:
                loop.run_until_complete(asyncio.sleep(0))
            except Exception:  # noqa: BLE001
                pass
            loop.close()
            if self._alive(gen):
                self._loop = None
                self._stop_event = None
                self._refresh_event = None
                self.rate_hz = 0.0
                if self.state != ERROR:
                    self.state = DISCONNECTED

    async def _main(self, gen: int, stop_event: asyncio.Event, refresh_event: asyncio.Event) -> None:
        attempt = 0
        while not stop_event.is_set() and self._alive(gen):
            result = await self._session(gen, stop_event, refresh_event)
            if stop_event.is_set() or result is None or result:
                break
            if not self.config.auto_reconnect:
                break
            attempt += 1
            delay = min(1.0 + attempt, 10.0)
            self._set_state(gen, RECONNECTING)
            self._log(f"reconnecting in {delay:.0f} s")
            try:
                await asyncio.wait_for(stop_event.wait(), delay)
                break
            except asyncio.TimeoutError:
                continue

    async def _session(self, gen: int, stop_event: asyncio.Event, refresh_event: asyncio.Event):
        """One connection. True: stopped by the user. False: lost or refused, retry. None: fatal."""
        cfg = self.config
        comps = cfg.components()
        if not comps:
            self._fail(gen, "Nothing to stream: enable skeleton and/or 6DOF")
            return None
        self._set_state(gen, CONNECTING)
        if self._alive(gen):
            self.error = ""
            self.effective_skeleton_global = cfg.skeleton_global
        self._session_frames = 0
        self._pending_refresh = False
        disconnected = asyncio.Event()

        def on_disconnect(exc):
            self._log("connection closed" + (f": {exc!r}" if exc else ""))
            disconnected.set()

        def on_event(event):
            name = getattr(event, "name", str(event))
            if self._alive(gen):
                self.last_event = name
            self._log(f"event {name}")
            if name in _REFRESH_EVENTS:
                refresh_event.set()

        self._sdk_errors.last = ""
        connect_task = asyncio.ensure_future(
            qtm_rt.connect(
                cfg.host,
                cfg.port,
                version=cfg.protocol_version,
                on_event=on_event,
                on_disconnect=on_disconnect,
                timeout=cfg.timeout,
            )
        )
        stop_task = asyncio.ensure_future(stop_event.wait())
        done, _pending = await asyncio.wait(
            {connect_task, stop_task}, timeout=max(cfg.timeout, 2.0), return_when=asyncio.FIRST_COMPLETED
        )
        if connect_task not in done:
            connect_task.cancel()
            stop_task.cancel()
            if stop_task in done:
                return True  # the user disconnected while we were still connecting
            self._fail(gen, f"No answer from {cfg.host}:{cfg.port} within {cfg.timeout:.0f} s")
            return False
        stop_task.cancel()
        conn = connect_task.result()
        if conn is None:
            detail = self._sdk_errors.last
            self._fail(gen, f"Could not connect to {cfg.host}:{cfg.port}" + (f" ({detail})" if detail else ""))
            return False
        on_packet = functools.partial(self._on_packet, gen, refresh_event)
        try:
            version = _text(await conn.qtm_version()).replace("QTM Version is ", "")
            if self._alive(gen):
                self.qtm_version = version
            self._log(f"connected to QTM {version} at {cfg.host}:{cfg.port}, protocol {cfg.protocol_version}")
            await self._fetch_parameters(gen, conn)
            frames = "allframes" if cfg.stream_rate <= 0 else f"frequency:{cfg.stream_rate}"
            self._log(f"streamframes {frames} {' '.join(comps)}")
            try:
                await conn.stream_frames(frames=frames, components=comps, on_packet=on_packet)
            except asyncio.TimeoutError:
                # QTM accepted the request but has nothing to send yet (no measurement / playback
                # paused). The SDK keeps the callback; frames will flow once QTM starts. The SDK
                # pairs replies with requests FIFO, so no other command may be sent before the
                # first data packet has consumed this request's slot (see the refresh handling).
                self._log("no frames from QTM yet (start a measurement or RT-from-file playback)")
            except QRTCommandException as exc:
                if "skeleton:global" not in comps:
                    raise
                # Older QTM (before 2020) knows only parent-relative skeleton data.
                self._log(f"QTM refused the request ({_text(exc.value)}); retrying with parent-relative skeleton data")
                comps = ["skeleton" if c == "skeleton:global" else c for c in comps]
                if self._alive(gen):
                    self.effective_skeleton_global = False
                try:
                    await conn.stream_frames(frames=frames, components=comps, on_packet=on_packet)
                except asyncio.TimeoutError:
                    self._log("no frames from QTM yet (start a measurement or RT-from-file playback)")
            if self.state == CONNECTING and self._alive(gen):
                self.state = WAITING if self._session_frames == 0 else STREAMING
            while True:
                stop_t = asyncio.ensure_future(stop_event.wait())
                disc_t = asyncio.ensure_future(disconnected.wait())
                refr_t = asyncio.ensure_future(refresh_event.wait())
                done, pending = await asyncio.wait({stop_t, disc_t, refr_t}, return_when=asyncio.FIRST_COMPLETED)
                for task in pending:
                    task.cancel()
                if stop_t in done or not self._alive(gen):
                    break
                if disc_t in done:
                    return False
                if refr_t in done:
                    refresh_event.clear()
                    if self._session_frames == 0:
                        # Before the first data packet a reply could be paired with the pending
                        # stream request; do it once frames flow (see _on_packet).
                        self._pending_refresh = True
                        continue
                    try:
                        await self._fetch_parameters(gen, conn)
                    except (QRTCommandException, ET.ParseError) as exc:
                        self._log(f"parameter refresh failed: {exc}")
                    except asyncio.TimeoutError:
                        # A timed-out request leaves a stale slot in the SDK's reply queue that
                        # would swallow the next reply; a fresh connection is the clean recovery.
                        self._log("parameter refresh timed out; reconnecting")
                        return False
            try:
                await asyncio.wait_for(conn.stream_frames_stop(), 2.0)
            except Exception:  # noqa: BLE001
                pass
            return True
        except QRTCommandException as exc:
            self._fail(gen, f"QTM refused: {_text(exc.value)}")
            return False
        except asyncio.TimeoutError:
            self._fail(gen, "QTM did not answer in time")
            return False
        except ET.ParseError as exc:
            self._fail(gen, f"could not parse QTM parameters: {exc}")
            return False
        except OSError as exc:
            self._fail(gen, f"network error: {exc}")
            return False
        finally:
            try:
                conn.disconnect()
            except Exception:  # noqa: BLE001
                pass

    async def _fetch_parameters(self, gen: int, conn) -> None:
        cfg = self.config
        raw = await conn.get_parameters(cfg.parameters())
        skeletons, bodies = parse_parameters(raw if isinstance(raw, bytes) else str(raw).encode())
        skeletons = tuple(skeletons) if cfg.want_skeleton else ()
        bodies = tuple(bodies) if cfg.want_6dof else ()
        if not self._alive(gen):
            return
        self.defs_revision += 1
        self.skeleton_defs = skeletons
        self.body_names = bodies
        self.definitions = (self.defs_revision, skeletons, bodies)
        names = ", ".join(f"{s.name} ({len(s.segments)} segments)" for s in skeletons) or "none"
        self._log(f"parameters: skeletons: {names}; 6DOF bodies: {', '.join(bodies) or 'none'}")

    def _on_packet(self, gen: int, refresh_event: asyncio.Event, packet) -> None:
        """Runs on the receiver thread for every data packet."""
        if not self._alive(gen):
            return
        cfg = self.config
        try:
            sk = packet.get_skeletons() if cfg.want_skeleton else None
            d6 = packet.get_6d() if cfg.want_6dof else None
        except Exception as exc:  # noqa: BLE001 - a malformed packet must not kill the stream
            self._log(f"bad packet {packet.framenumber}: {exc!r}")
            return
        skeletons = tuple(tuple(segments) for segments in sk[1]) if sk is not None else ()
        bodies = tuple((pos, rot.matrix) for pos, rot in d6[1]) if d6 is not None else None
        now = time.perf_counter()
        self._latest = Frame(packet.framenumber, packet.timestamp, now, skeletons, bodies)
        self.frames_received += 1
        self._session_frames += 1
        self.last_frame_time = now
        if self.state in (WAITING, CONNECTING):
            self.state = STREAMING
        if self._pending_refresh:
            self._pending_refresh = False
            refresh_event.set()
        self._rate_count += 1
        elapsed = now - self._rate_t0
        if elapsed >= 1.0:
            self.rate_hz = self._rate_count / elapsed
            self._rate_count = 0
            self._rate_t0 = now
        # Definitions out of date (QTM loaded another file, recalibrated, added a body)?
        if now - self._last_structure_check > 2.0:
            self._last_structure_check = now
            _rev, defs, names = self.definitions
            mismatch = False
            if sk is not None:
                mismatch = len(skeletons) != len(defs) or any(
                    segs and len(segs) != len(d.segments) for segs, d in zip(skeletons, defs)
                )
            if d6 is not None and len(bodies) != len(names):
                mismatch = True
            if mismatch:
                refresh_event.set()


# --------------------------------------------------------------------------------------------
# Discovery (blocking helper for the UI; about half a second)
# --------------------------------------------------------------------------------------------

def discover(bind_ip: str = "0.0.0.0") -> list:
    """QTM instances answering the UDP discovery broadcast: [(host, base_port, info), ...]."""
    if qtm_rt is None:
        return []

    async def _run():
        found = []
        async for response in qtm_rt.Discover(bind_ip):
            info = _text(response.info).rstrip("\x00").strip()
            found.append((response.host, response.port, info))
        return found

    # A private loop: asyncio.run() would unset the thread's current loop, which other add-ons
    # stepping a loop from bpy.app.timers may rely on.
    loop = asyncio.new_event_loop()
    try:
        return loop.run_until_complete(_run())
    except Exception as exc:  # noqa: BLE001
        LOG.warning("discovery failed: %r", exc)
        return []
    finally:
        loop.close()
