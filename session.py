# SPDX-License-Identifier: MIT
"""Main-thread glue: owns the receiver, the apply timer and the live bindings."""
from __future__ import annotations

import logging
import time

import bpy
from mathutils import Matrix

from . import receiver as rx
from .retarget import BindSettings, BodyDriver, CapturedPose, SkeletonBinding

LOG = logging.getLogger(__name__)

receiver = rx.QtmReceiver()
bindings: dict = {}  # (armature name, skeleton name) -> SkeletonBinding
bodies = BodyDriver()
target_status: dict = {}  # target index -> status text for the panel
discovered: list = []  # [(host, base_port, info)] from the last discovery
last_tick_error = ""

_scene_name = None
_last_redraw = 0.0
_captured_cache: dict = {}  # skeleton name -> CapturedPose built from the scene's stored copy


def config_from_settings(st) -> rx.ReceiverConfig:
    return rx.ReceiverConfig(
        host=st.host.strip() or rx.DEFAULT_HOST,
        port=st.port,
        protocol_version=st.protocol_version.strip() or rx.DEFAULT_PROTOCOL_VERSION,
        want_skeleton=st.stream_skeleton,
        want_6dof=st.stream_6dof,
        skeleton_global=st.skeleton_global,
        stream_rate=st.stream_rate,
        auto_reconnect=st.auto_reconnect,
        timeout=st.timeout,
    )


def bind_settings(st) -> BindSettings:
    return BindSettings(
        bone_prefix=st.bone_prefix,
        root_segment=st.root_segment.strip() or "Hips",
        scale_to_subject=st.scale_to_subject,
        scale_multiplier=st.scale_multiplier,
        pinning=st.pinning,
        facing_yaw_offset=st.facing_yaw_offset,
        skeleton_global=receiver.effective_skeleton_global if receiver.is_running() else st.skeleton_global,
    )


def connect(scene) -> None:
    global _scene_name, last_tick_error
    st = scene.qtm_receiver
    bindings.clear()
    target_status.clear()
    bodies.reset()
    last_tick_error = ""
    _scene_name = scene.name
    receiver.start(config_from_settings(st))
    if not bpy.app.timers.is_registered(_tick):
        bpy.app.timers.register(_tick, first_interval=0.0, persistent=False)


def disconnect() -> None:
    receiver.stop()
    bindings.clear()
    target_status.clear()


def shutdown() -> None:
    """Add-on unregister / file load: stop everything, including the timer."""
    disconnect()
    if bpy.app.timers.is_registered(_tick):
        bpy.app.timers.unregister(_tick)


def rebuild() -> None:
    """Drop the bindings; they are rebuilt (T-pose offsets, scale) on the next frame."""
    bindings.clear()


def reset_pose(scene) -> None:
    for binding in bindings.values():
        binding.reset()
    for target in scene.qtm_receiver.targets:
        arm = target.armature
        if arm is not None and arm.type == "ARMATURE" and arm.pose is not None:
            for pb in arm.pose.bones:
                pb.matrix_basis = Matrix.Identity(4)


def tag_redraw() -> None:
    for wm in bpy.data.window_managers:
        for window in wm.windows:
            for area in window.screen.areas:
                if area.type == "VIEW_3D":
                    for region in area.regions:
                        if region.type == "UI":
                            region.tag_redraw()


def captured_pose(st, skeleton_name: str):
    """The T-pose captured for this QTM skeleton (stored in the scene), or None."""
    for item in st.captured_poses:
        if item.name == skeleton_name and len(item.segments):
            pose = _captured_cache.get(skeleton_name)
            if pose is None or pose.label != item.label:
                pose = CapturedPose(
                    item.label, tuple((s.seg_id, tuple(s.position), tuple(s.rotation)) for s in item.segments)
                )
                _captured_cache[skeleton_name] = pose
            return pose
    return None


def store_captured(st, skeleton_name: str, pose: CapturedPose) -> None:
    clear_captured(st, skeleton_name)
    item = st.captured_poses.add()
    item.name = skeleton_name
    item.label = pose.label
    for sid, pos, rot in pose.segments:
        seg = item.segments.add()
        seg.seg_id = sid
        seg.position = pos
        seg.rotation = rot


def clear_captured(st, skeleton_name: str) -> bool:
    _captured_cache.pop(skeleton_name, None)
    for i in reversed(range(len(st.captured_poses))):
        if st.captured_poses[i].name == skeleton_name:
            st.captured_poses.remove(i)
            return True
    return False


def _resolve_index(defs, name: str):
    if not defs:
        return None
    if not name.strip():
        return 0
    return receiver.skeleton_index(name.strip())


def _apply(scene, st, frame: rx.Frame) -> None:
    origin = st.origin.matrix_world.copy() if st.origin is not None else Matrix.Identity(4)
    if st.stream_skeleton:
        revision, defs, _names = receiver.definitions  # one atomic snapshot
        settings = bind_settings(st)
        now = time.perf_counter()
        live = set()
        for i, target in enumerate(st.targets):
            arm = target.armature
            if not target.enabled:
                target_status[i] = "disabled"
                continue
            if arm is None or arm.type != "ARMATURE":
                target_status[i] = "pick an armature"
                continue
            rig = getattr(arm.data, "qtm_rig", None)
            if rig is not None and rig.editing:
                target_status[i] = "paused: reference pose being edited (Store or Cancel in Rig setup)"
                continue
            idx = _resolve_index(defs, target.skeleton_name)
            if idx is None:
                target_status[i] = (
                    f"QTM has no skeleton '{target.skeleton_name.strip()}'" if target.skeleton_name.strip() else "QTM has no skeletons"
                )
                continue
            if idx >= len(frame.skeletons):
                target_status[i] = "waiting for skeleton data"
                continue
            skel = defs[idx]
            key = (arm.name, skel.name)
            live.add(key)
            captured = captured_pose(st, skel.name)
            binding = bindings.get(key)
            retry_invalid = binding is not None and not binding.valid and now - binding.built_at > 2.0
            if binding is None or retry_invalid or not binding.is_current(arm, skel, settings, origin, revision, captured):
                binding = SkeletonBinding(arm, skel, settings, origin, revision, captured=captured)
                bindings[key] = binding
                receiver.log.append(
                    f"{time.strftime('%H:%M:%S')} {skel.name} -> {arm.name}: {binding.status}"
                    + (f" | {binding.warning}" if binding.warning else "")
                )
            if not binding.valid:
                target_status[i] = binding.status
                continue
            segments = frame.skeletons[idx]
            if not segments:
                binding.tracked = False
                target_status[i] = f"{skel.name}: not tracked"
                continue
            if binding.apply(segments):
                source = binding.calibration.source if binding.calibration else ""
                target_status[i] = f"{skel.name}: live, {binding.mapped} bones, x{binding.scale:.2f}" + (
                    f", calibration {source}" if source != "DefaultTransform" else ""
                ) + (" (see warning in Rig setup)" if binding.warning else "")
            else:
                target_status[i] = f"{skel.name}: root segment untracked"
        for key in [k for k in bindings if k not in live]:
            del bindings[key]
    if st.stream_6dof and frame.bodies is not None:
        bodies.apply(scene, receiver.definitions[2], frame.bodies, origin, st.create_empties, st.empties_collection, st.empty_size)


def _tick():
    """bpy.app.timers callback: apply the newest frame, keep the panel fresh."""
    global _last_redraw, last_tick_error
    try:
        scene = bpy.data.scenes.get(_scene_name) if _scene_name else None
        if scene is None and receiver.is_running():
            receiver.log.append(f"{time.strftime('%H:%M:%S')} scene '{_scene_name}' is gone; disconnecting")
            disconnect()
        if scene is None or not receiver.is_running():
            tag_redraw()
            return None  # stops the timer; Connect registers it again
        st = scene.qtm_receiver
        frame = receiver.take_frame()
        if frame is not None:
            _apply(scene, st, frame)
        now = time.perf_counter()
        if now - _last_redraw > 0.25:
            _last_redraw = now
            tag_redraw()
        return 1.0 / max(1, st.apply_rate)
    except Exception as exc:  # noqa: BLE001 - an exception would silently kill the timer
        last_tick_error = repr(exc)
        LOG.exception("apply failed")
        receiver.log.append(f"{time.strftime('%H:%M:%S')} apply failed: {exc!r}")
        return 0.5
