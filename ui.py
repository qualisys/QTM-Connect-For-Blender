# SPDX-License-Identifier: MIT
"""Properties, operators and the N-panel (3D Viewport sidebar, tab "QTM")."""
from __future__ import annotations

import time

import bpy
from bpy.props import (
    BoolProperty,
    CollectionProperty,
    EnumProperty,
    FloatProperty,
    FloatVectorProperty,
    IntProperty,
    PointerProperty,
    StringProperty,
)
from bpy.types import Operator, Panel, PropertyGroup
from mathutils import Matrix

from . import receiver as rx
from . import retarget, rigsetup, session


def _poll_armature(self, obj):
    return obj.type == "ARMATURE"


def _bump(self, context):
    """Any edit of the rig setup makes the bindings of that armature stale."""
    rig = getattr(self.id_data, "qtm_rig", None)
    if rig is not None:
        rig.revision += 1


# --------------------------------------------------------------------------------------------
# Rig setup (stored on the armature data, travels with the rig)
# --------------------------------------------------------------------------------------------

class QtmBoneMapItem(PropertyGroup):
    segment: StringProperty(name="Segment", description="QTM segment name")
    bone: StringProperty(name="Bone", description="Bone driven by this segment (empty = not driven)", update=_bump)


class QtmReferenceBone(PropertyGroup):
    bone: StringProperty(name="Bone")
    matrix: FloatVectorProperty(name="Matrix", size=16, description="Armature-space matrix, row-major")


class QtmRigSettings(PropertyGroup):
    use_mapping: BoolProperty(
        name="Use mapping table",
        description="Drive the bones listed in the table instead of matching bone names",
        default=False,
        update=_bump,
    )
    mapping: CollectionProperty(type=QtmBoneMapItem)
    preset: EnumProperty(name="Preset", items=rigsetup.PRESET_ITEMS, default="AUTO")
    align_limbs: BoolProperty(
        name="Align limbs to the T-pose",
        description=(
            "Reference pose = rest pose with the arms and legs turned to the subject's T-pose directions, "
            "so an A-pose rig works without preparation. Off: the rest pose itself is the reference pose"
        ),
        default=True,
        update=_bump,
    )
    reference: CollectionProperty(type=QtmReferenceBone)
    editing: BoolProperty(name="Editing reference pose", default=False)
    revision: IntProperty(default=0)


def _rig_armature(context):
    """The armature the Rig setup panel works on: the active one, else the first target's."""
    obj = context.active_object
    if obj is not None and obj.type == "ARMATURE":
        return obj
    for target in context.scene.qtm_receiver.targets:
        if target.armature is not None:
            return target.armature
    return None


# --------------------------------------------------------------------------------------------
# Properties (stored in the scene)
# --------------------------------------------------------------------------------------------

class QtmCapturedSegment(PropertyGroup):
    seg_id: IntProperty(name="Segment id")
    position: FloatVectorProperty(name="Position", size=3, description="Global position in mm (QTM frame)")
    rotation: FloatVectorProperty(name="Rotation", size=4, description="Global rotation quaternion (x, y, z, w)")


class QtmCapturedPose(PropertyGroup):
    """A calibration T-pose taken from the stream; ``name`` is the QTM skeleton's name."""

    label: StringProperty(name="Captured", description="Frame and time of the capture")
    segments: CollectionProperty(type=QtmCapturedSegment)


class QtmSkeletonTarget(PropertyGroup):
    enabled: BoolProperty(name="Enabled", default=True)
    skeleton_name: StringProperty(
        name="QTM skeleton",
        description="Name of the skeleton in QTM (empty = the first skeleton QTM streams)",
        default="",
    )
    armature: PointerProperty(
        name="Armature",
        type=bpy.types.Object,
        poll=_poll_armature,
        description="Armature to drive (bones matched by name or through its mapping table in Rig setup)",
    )


class QtmReceiverSettings(PropertyGroup):
    host: StringProperty(name="Host", description="Computer running QTM", default=rx.DEFAULT_HOST)
    port: IntProperty(
        name="Port",
        description="QTM RT little-endian data port (base port 22222 + 1)",
        default=rx.DEFAULT_PORT,
        min=1,
        max=65535,
    )
    protocol_version: StringProperty(
        name="RT protocol", description="RT protocol version requested from QTM", default=rx.DEFAULT_PROTOCOL_VERSION
    )
    timeout: FloatProperty(name="Timeout", description="Seconds to wait for QTM answers", default=5.0, min=0.5, max=60.0)
    stream_skeleton: BoolProperty(name="Skeleton", description="Stream skeleton segments", default=True)
    stream_6dof: BoolProperty(name="6DOF", description="Stream 6DOF rigid bodies", default=True)
    skeleton_global: BoolProperty(
        name="Global segments",
        description="Request 'skeleton:global' (QTM 2020+). Off: parent-relative 'skeleton' composed here",
        default=True,
    )
    stream_rate: IntProperty(
        name="Request rate", description="Frames per second requested from QTM (0 = every frame)", default=0, min=0, max=1000
    )
    auto_reconnect: BoolProperty(name="Auto reconnect", default=True)
    apply_rate: IntProperty(
        name="Apply rate", description="How often per second the newest frame is written to the scene", default=60, min=1, max=240
    )
    bone_prefix: StringProperty(
        name="Bone prefix",
        description=(
            "Text in front of the QTM segment names in the bone names, e.g. 'mixamorig:' (MakeHuman/Mixamo rigs) "
            "or 'VF:' (Qualisys QAvatar). Leave blank to detect it per armature from the bone that ends with 'Hips'"
        ),
        default="",
    )
    root_segment: StringProperty(name="Root segment", description="QTM segment pinned to the streamed position", default="Hips")
    scale_to_subject: BoolProperty(
        name="Scale to subject",
        description="Uniform scale so the avatar's T-pose hips height matches the subject's QTM T-pose",
        default=True,
    )
    scale_multiplier: FloatProperty(name="Scale multiplier", default=1.0, min=0.01, max=100.0)
    pinning: EnumProperty(
        name="Pin positions",
        items=[
            ("HIPS", "Hips only", "Only the root follows the streamed position; limb lengths are the avatar's"),
            ("EXTREMITIES", "Extremities", "Also pin hands, feet and head to the streamed positions"),
            ("ALL", "All joints", "Every mapped bone takes the streamed position (true segment lengths)"),
        ],
        default="HIPS",
    )
    facing_yaw_offset: FloatProperty(
        name="Facing yaw offset",
        description="Degrees added to the automatic facing alignment between the two T-poses",
        default=0.0,
        min=-180.0,
        max=180.0,
    )
    origin: PointerProperty(
        name="QTM origin",
        type=bpy.types.Object,
        description="Object whose transform places the QTM coordinate system in the scene (empty = world origin)",
    )
    create_empties: BoolProperty(
        name="Create empties", description="Create an Empty for a 6DOF body when no object has its name", default=True
    )
    empties_collection: StringProperty(name="Collection", description="Collection for created empties", default="QTM Bodies")
    empty_size: FloatProperty(name="Empty size", default=0.1, min=0.001, max=10.0, unit="LENGTH")
    targets: CollectionProperty(type=QtmSkeletonTarget)
    captured_poses: CollectionProperty(type=QtmCapturedPose)


# --------------------------------------------------------------------------------------------
# Operators
# --------------------------------------------------------------------------------------------

class QTM_OT_connect(Operator):
    bl_idname = "qtm.connect"
    bl_label = "Connect"
    bl_description = "Connect to QTM and start streaming"

    def execute(self, context):
        try:
            session.connect(context.scene)
        except Exception as exc:  # noqa: BLE001
            self.report({"ERROR"}, str(exc))
            return {"CANCELLED"}
        return {"FINISHED"}


class QTM_OT_disconnect(Operator):
    bl_idname = "qtm.disconnect"
    bl_label = "Disconnect"
    bl_description = "Stop streaming and close the connection"

    def execute(self, context):
        session.disconnect()
        return {"FINISHED"}


class QTM_OT_refresh_parameters(Operator):
    bl_idname = "qtm.refresh_parameters"
    bl_label = "Refresh definitions"
    bl_description = "Fetch the skeleton and 6DOF definitions from QTM again and rebind"

    def execute(self, context):
        session.receiver.request_parameters_refresh()
        session.rebuild()
        return {"FINISHED"}


class QTM_OT_rebuild(Operator):
    bl_idname = "qtm.rebuild"
    bl_label = "Rebind"
    bl_description = "Recapture the T-pose offsets and the scale for every target"

    def execute(self, context):
        session.rebuild()
        return {"FINISHED"}


class QTM_OT_reset_pose(Operator):
    bl_idname = "qtm.reset_pose"
    bl_label = "Reset pose"
    bl_description = "Put the target armatures back into their rest pose"

    def execute(self, context):
        session.reset_pose(context.scene)
        return {"FINISHED"}


class QTM_OT_capture_tpose(Operator):
    bl_idname = "qtm.capture_tpose"
    bl_label = "Capture T-pose"
    bl_description = (
        "Use the subject's current pose as the calibration T-pose of this skeleton, instead of the pose in "
        "its QTM definition. The subject must stand in a T-pose and be fully tracked"
    )
    bl_options = {"UNDO"}

    skeleton: StringProperty()

    def execute(self, context):
        st = context.scene.qtm_receiver
        r = session.receiver
        frame = r.latest()
        _revision, defs, _names = r.definitions
        idx = r.skeleton_index(self.skeleton)
        if frame is None or idx is None or idx >= len(defs) or idx >= len(frame.skeletons):
            self.report({"ERROR"}, f"No frame of '{self.skeleton}' yet: connect and stream first")
            return {"CANCELLED"}
        if not frame.skeletons[idx]:
            self.report({"ERROR"}, f"'{self.skeleton}' is not tracked in the current frame")
            return {"CANCELLED"}
        label = f"frame {frame.number}, {time.strftime('%H:%M:%S')}"
        pose, why = retarget.capture_pose(
            defs[idx], frame.skeletons[idx], r.effective_skeleton_global, label, st.root_segment.strip() or "Hips"
        )
        if pose is None:
            self.report({"ERROR"}, f"T-pose not captured: {why}")
            return {"CANCELLED"}
        session.store_captured(st, defs[idx].name, pose)
        session.rebuild()
        self.report({"INFO"}, f"T-pose of '{defs[idx].name}' captured ({label}); its armatures are rebound to it")
        return {"FINISHED"}


class QTM_OT_clear_tpose(Operator):
    bl_idname = "qtm.clear_tpose"
    bl_label = "Forget captured T-pose"
    bl_description = "Calibrate this skeleton from its QTM definition again"
    bl_options = {"UNDO"}

    skeleton: StringProperty()

    def execute(self, context):
        session.clear_captured(context.scene.qtm_receiver, self.skeleton)
        session.rebuild()
        return {"FINISHED"}


class QTM_OT_clear_action(Operator):
    bl_idname = "qtm.clear_action"
    bl_label = "Clear action"
    bl_description = (
        "Unassign the armature's action, which replaces the streamed pose whenever the frame changes. "
        "The action stays in the file (fake user)"
    )
    bl_options = {"UNDO"}

    def execute(self, context):
        arm = _rig_armature(context)
        ad = arm.animation_data if arm is not None else None
        if ad is None or ad.action is None:
            return {"CANCELLED"}
        action = ad.action
        action.use_fake_user = True
        ad.action = None
        session.rebuild()
        self.report({"INFO"}, f"Action '{action.name}' unassigned from {arm.name} (kept in the file)")
        return {"FINISHED"}


class QTM_OT_add_target(Operator):
    bl_idname = "qtm.add_target"
    bl_label = "Add target"
    bl_description = "Add a skeleton -> armature mapping (prefilled with the next unused QTM skeleton and the active armature)"

    def execute(self, context):
        st = context.scene.qtm_receiver
        target = st.targets.add()
        used = {t.skeleton_name for t in st.targets if t != target}
        for skel in session.receiver.skeleton_defs:
            if skel.name not in used:
                target.skeleton_name = skel.name
                break
        obj = context.active_object
        if obj is not None and obj.type == "ARMATURE" and not any(t.armature == obj for t in st.targets if t != target):
            target.armature = obj
        return {"FINISHED"}


class QTM_OT_remove_target(Operator):
    bl_idname = "qtm.remove_target"
    bl_label = "Remove target"
    bl_description = "Remove this mapping"

    index: IntProperty()

    def execute(self, context):
        st = context.scene.qtm_receiver
        if 0 <= self.index < len(st.targets):
            st.targets.remove(self.index)
            session.rebuild()
            session.target_status.clear()
        return {"FINISHED"}


class QTM_OT_rig_fill_mapping(Operator):
    bl_idname = "qtm.rig_fill_mapping"
    bl_label = "Fill"
    bl_description = "Fill the mapping table from the chosen preset and switch it on (rows can be edited afterwards)"
    bl_options = {"UNDO"}

    def execute(self, context):
        arm = _rig_armature(context)
        if arm is None:
            self.report({"ERROR"}, "Select an armature")
            return {"CANCELLED"}
        segments = rigsetup.segment_names(session.receiver if session.receiver.skeleton_defs else None)
        used, count = rigsetup.fill_mapping(arm, segments, arm.data.qtm_rig.preset)
        label = dict((k, l) for k, l, _d in rigsetup.PRESET_ITEMS).get(used, used)
        self.report({"INFO"}, f"{count}/{len(segments)} segments mapped with '{label}'")
        session.rebuild()
        return {"FINISHED"}


def _subject_skeleton(context, arm):
    """The streamed skeleton that drives ``arm`` (first target using it), else a generic T-pose."""
    revision, defs, _names = session.receiver.definitions
    for target in context.scene.qtm_receiver.targets:
        if target.armature == arm and defs:
            idx = session._resolve_index(defs, target.skeleton_name)
            if idx is not None and idx < len(defs):
                return defs[idx], f"{defs[idx].name}'s T-pose"
    return retarget.canonical_skeleton(), "a generic T-pose (no subject streaming)"


def _set_mode(context, arm, mode):
    if context.mode == ("POSE" if mode == "POSE" else "OBJECT"):
        return
    try:
        if context.view_layer.objects.active is not None and context.view_layer.objects.active.mode != "OBJECT":
            bpy.ops.object.mode_set(mode="OBJECT")
        context.view_layer.objects.active = arm
        arm.select_set(True)
        bpy.ops.object.mode_set(mode=mode)
    except RuntimeError:
        pass  # hidden or linked armature: the pose is still written


class QTM_OT_reference_edit(Operator):
    bl_idname = "qtm.reference_edit"
    bl_label = "Edit reference pose"
    bl_description = (
        "Pose the armature in its reference pose (the stored one, or the automatic one) and switch to Pose Mode. "
        "Streaming to this armature pauses until you Store or Cancel"
    )
    bl_options = {"UNDO"}

    def execute(self, context):
        arm = _rig_armature(context)
        if arm is None:
            self.report({"ERROR"}, "Select an armature")
            return {"CANCELLED"}
        st = context.scene.qtm_receiver
        skel, source = _subject_skeleton(context, arm)
        origin = st.origin.matrix_world.copy() if st.origin is not None else Matrix.Identity(4)
        captured = session.captured_pose(st, skel.name) if skel.name != "T-pose" else None
        binding = retarget.SkeletonBinding(arm, skel, session.bind_settings(st), origin, 0, captured=captured)
        if not binding.valid:
            self.report({"ERROR"}, binding.status)
            return {"CANCELLED"}
        rig = arm.data.qtm_rig
        rig.editing = True
        rig.revision += 1
        rigsetup.write_pose(arm, binding.ref)
        _set_mode(context, arm, "POSE")
        self.report({"INFO"}, f"Reference pose shown ({binding.reference_source}, aligned to {source})")
        return {"FINISHED"}


class QTM_OT_reference_store(Operator):
    bl_idname = "qtm.reference_store"
    bl_label = "Store"
    bl_description = "Keep the current pose as this armature's reference pose and resume streaming"
    bl_options = {"UNDO"}

    def execute(self, context):
        arm = _rig_armature(context)
        if arm is None:
            return {"CANCELLED"}
        context.view_layer.update()
        count = rigsetup.store_reference(arm, rigsetup.read_pose(arm))
        arm.data.qtm_rig.editing = False
        _set_mode(context, arm, "OBJECT")
        session.rebuild()
        self.report({"INFO"}, f"Reference pose stored ({count} bones)")
        return {"FINISHED"}


class QTM_OT_reference_cancel(Operator):
    bl_idname = "qtm.reference_cancel"
    bl_label = "Cancel"
    bl_description = "Leave the reference pose unchanged, return the armature to its rest pose and resume streaming"
    bl_options = {"UNDO"}

    def execute(self, context):
        arm = _rig_armature(context)
        if arm is None:
            return {"CANCELLED"}
        rig = arm.data.qtm_rig
        rig.editing = False
        rig.revision += 1
        rigsetup.reset_pose(arm)
        _set_mode(context, arm, "OBJECT")
        session.rebuild()
        return {"FINISHED"}


class QTM_OT_reference_clear(Operator):
    bl_idname = "qtm.reference_clear"
    bl_label = "Back to automatic"
    bl_description = "Forget the stored reference pose; the automatic one (limb alignment) is used again"
    bl_options = {"UNDO"}

    def execute(self, context):
        arm = _rig_armature(context)
        if arm is None:
            return {"CANCELLED"}
        rig = arm.data.qtm_rig
        rig.reference.clear()
        rig.revision += 1
        session.rebuild()
        return {"FINISHED"}


class QTM_OT_discover(Operator):
    bl_idname = "qtm.discover"
    bl_label = "Find QTM"
    bl_description = "Broadcast a discovery request on the local network (about half a second)"

    def execute(self, context):
        session.discovered[:] = rx.discover()
        if session.discovered:
            self.report({"INFO"}, f"{len(session.discovered)} QTM instance(s) answered")
        else:
            self.report({"INFO"}, "No QTM answered the discovery broadcast")
        return {"FINISHED"}


class QTM_OT_use_host(Operator):
    bl_idname = "qtm.use_host"
    bl_label = "Use this QTM"

    host: StringProperty()
    port: IntProperty()

    def execute(self, context):
        st = context.scene.qtm_receiver
        st.host = self.host
        st.port = self.port
        session.discovered.clear()
        return {"FINISHED"}


# --------------------------------------------------------------------------------------------
# Panels
# --------------------------------------------------------------------------------------------

_STATE_ICON = {
    rx.DISCONNECTED: "RADIOBUT_OFF",
    rx.CONNECTING: "TIME",
    rx.WAITING: "TIME",
    rx.STREAMING: "PLAY",
    rx.RECONNECTING: "FILE_REFRESH",
    rx.ERROR: "ERROR",
}
_STATE_TEXT = {
    rx.DISCONNECTED: "Disconnected",
    rx.CONNECTING: "Connecting...",
    rx.WAITING: "Connected, waiting for frames",
    rx.STREAMING: "Streaming",
    rx.RECONNECTING: "Reconnecting...",
    rx.ERROR: "Error",
}


class QTM_PT_main(Panel):
    bl_space_type = "VIEW_3D"
    bl_region_type = "UI"
    bl_category = "QTM"
    bl_label = "QTM Connect"

    def draw(self, context):
        layout = self.layout
        st = context.scene.qtm_receiver
        r = session.receiver
        running = r.is_running()

        if rx.QTM_RT_IMPORT_ERROR:
            box = layout.box()
            box.label(text="qtm_rt SDK not importable", icon="ERROR")
            box.label(text=rx.QTM_RT_IMPORT_ERROR)

        col = layout.column(align=True)
        row = col.row(align=True)
        row.enabled = not running
        row.prop(st, "host", text="")
        row.prop(st, "port", text="")
        row = col.row(align=True)
        if running:
            row.operator("qtm.disconnect", icon="UNLINKED")
        else:
            row.operator("qtm.connect", icon="LINKED")
        row.operator("qtm.discover", text="", icon="VIEWZOOM")
        for host, base_port, info in session.discovered[:6]:
            op = layout.operator("qtm.use_host", text=f"{host}  {info}"[:60], icon="NETWORK_DRIVE")
            op.host = host
            op.port = base_port + 1

        row = layout.row(align=True)
        row.enabled = not running
        row.prop(st, "stream_skeleton", toggle=True)
        row.prop(st, "stream_6dof", toggle=True)

        box = layout.box()
        box.label(text=_STATE_TEXT.get(r.state, r.state), icon=_STATE_ICON.get(r.state, "QUESTION"))
        frame = r.latest()
        if r.state == rx.STREAMING and frame is not None:
            box.label(text=f"{r.rate_hz:5.1f} frames/s    frame {frame.number}")
        if r.qtm_version:
            box.label(text=f"QTM {r.qtm_version}   RT {st.protocol_version}")
        if r.error:
            box.label(text=r.error, icon="ERROR")
        if running and r.last_event:
            box.label(text=f"Last QTM event: {r.last_event.replace('Event', '', 1)}")
        if session.last_tick_error:
            box.label(text=f"Apply error: {session.last_tick_error}", icon="ERROR")

        layout.prop(st, "origin")


class QTM_PT_skeletons(Panel):
    bl_space_type = "VIEW_3D"
    bl_region_type = "UI"
    bl_category = "QTM"
    bl_parent_id = "QTM_PT_main"
    bl_label = "Skeletons"

    def draw(self, context):
        layout = self.layout
        st = context.scene.qtm_receiver
        r = session.receiver
        frame = r.latest()

        if r.skeleton_defs:
            box = layout.box()
            for i, skel in enumerate(r.skeleton_defs):
                tracked = frame is not None and i < len(frame.skeletons) and len(frame.skeletons[i]) > 0
                row = box.row(align=True)
                row.label(
                    text=f"{skel.name}: {len(skel.segments)} segments, {'tracked' if tracked else 'not tracked'}",
                    icon="OUTLINER_OB_ARMATURE" if tracked else "ARMATURE_DATA",
                )
                sub = row.row(align=True)
                sub.enabled = tracked
                op = sub.operator("qtm.capture_tpose", text="", icon="POSE_HLT")
                op.skeleton = skel.name
        elif r.is_running() and st.stream_skeleton:
            layout.label(text="QTM has no skeletons", icon="INFO")
        for item in st.captured_poses:
            row = layout.row(align=True)
            row.label(text=f"{item.name}: T-pose captured, {item.label}", icon="CHECKMARK")
            op = row.operator("qtm.clear_tpose", text="", icon="X")
            op.skeleton = item.name

        row = layout.row(align=True)
        row.label(text="Targets (QTM skeleton -> armature)")
        row.operator("qtm.add_target", text="", icon="ADD")
        for i, target in enumerate(st.targets):
            col = layout.column(align=True)
            row = col.row(align=True)
            row.prop(target, "enabled", text="")
            row.prop(target, "skeleton_name", text="")
            row.prop(target, "armature", text="")
            op = row.operator("qtm.remove_target", text="", icon="X")
            op.index = i
            status = session.target_status.get(i)
            if status:
                col.label(text=status, icon="DOT")

        col = layout.column(align=True)
        try:
            col.prop(st, "bone_prefix", placeholder="auto")
        except TypeError:  # Blender < 4.1: no placeholder text
            col.prop(st, "bone_prefix")
        col.prop(st, "pinning", text="Pin")
        row = col.row(align=True)
        row.prop(st, "scale_to_subject")
        row.prop(st, "scale_multiplier", text="x")
        row = layout.row(align=True)
        row.operator("qtm.rebuild", icon="FILE_REFRESH")
        row.operator("qtm.reset_pose", icon="POSE_HLT")


class QTM_PT_rig(Panel):
    bl_space_type = "VIEW_3D"
    bl_region_type = "UI"
    bl_category = "QTM"
    bl_parent_id = "QTM_PT_main"
    bl_label = "Rig setup"

    def draw(self, context):
        layout = self.layout
        arm = _rig_armature(context)
        if arm is None or not hasattr(arm.data, "qtm_rig"):
            layout.label(text="Select an armature or add a target", icon="INFO")
            return
        rig = arm.data.qtm_rig
        layout.label(text=arm.name, icon="ARMATURE_DATA")
        binding = next((b for b in session.bindings.values() if b.armature_name == arm.name), None)
        overriding = retarget.animation_override(arm)
        if overriding:
            box = layout.box()
            box.alert = True
            if arm.animation_data.action is not None:
                box.label(text=f"Action '{arm.animation_data.action.name}' overrides the stream", icon="ERROR")
                box.operator("qtm.clear_action", icon="X")
            else:
                box.label(text="NLA strips override the stream: mute the tracks", icon="ERROR")

        box = layout.box()
        box.label(text="Reference pose", icon="POSE_HLT")
        if rig.editing:
            box.label(text="Pose the rig in the subject's T-pose, then Store", icon="INFO")
            row = box.row(align=True)
            row.operator("qtm.reference_store", icon="CHECKMARK")
            row.operator("qtm.reference_cancel", icon="X")
        else:
            if rig.reference:
                box.label(text=f"Stored pose ({len(rig.reference)} bones)", icon="PINNED")
            else:
                box.prop(rig, "align_limbs")
            row = box.row(align=True)
            row.operator("qtm.reference_edit", text="Show / edit", icon="ARMATURE_DATA")
            if rig.reference:
                row.operator("qtm.reference_clear", icon="LOOP_BACK")
        if binding is not None and binding.valid and not rig.editing:
            box.label(text=binding.reference_source)
            if binding.calibration is not None:
                box.label(text=f"Calibration: {binding.calibration.source}")

        box = layout.box()
        row = box.row(align=True)
        row.label(text="Bone mapping", icon="BONE_DATA")
        row.prop(rig, "use_mapping", text="Table")
        row = box.row(align=True)
        row.prop(rig, "preset", text="")
        row.operator("qtm.rig_fill_mapping", icon="IMPORT")
        if binding is not None and binding.warning:
            box.label(text=binding.warning, icon="ERROR")
        if rig.use_mapping and rig.mapping:
            mapped = sum(1 for m in rig.mapping if m.bone and m.bone in arm.data.bones)
            box.label(text=f"{mapped}/{len(rig.mapping)} segments mapped")
            col = box.column(align=True)
            for item in rig.mapping:
                row = col.row(align=True)
                row.alert = bool(item.bone) and item.bone not in arm.data.bones
                split = row.split(factor=0.4, align=True)
                split.label(text=item.segment)
                split.prop_search(item, "bone", arm.data, "bones", text="")
        elif not rig.use_mapping:
            box.label(text="Bones are matched by name (prefix + segment)")


class QTM_PT_bodies(Panel):
    bl_space_type = "VIEW_3D"
    bl_region_type = "UI"
    bl_category = "QTM"
    bl_parent_id = "QTM_PT_main"
    bl_label = "6DOF Bodies"

    def draw(self, context):
        layout = self.layout
        st = context.scene.qtm_receiver
        r = session.receiver

        if r.body_names:
            box = layout.box()
            for name in r.body_names:
                tracked = session.bodies.tracked.get(name, False)
                driven = bpy.data.objects.get(name) is not None
                box.label(
                    text=f"{name}: {'tracked' if tracked else 'not tracked'}{'' if driven else ', no object'}",
                    icon="EMPTY_ARROWS" if driven else "OUTLINER_OB_EMPTY",
                )
        elif r.is_running() and st.stream_6dof:
            layout.label(text="QTM has no 6DOF bodies", icon="INFO")

        col = layout.column(align=True)
        col.prop(st, "create_empties")
        sub = col.column(align=True)
        sub.enabled = st.create_empties
        sub.prop(st, "empties_collection")
        sub.prop(st, "empty_size")
        layout.label(text="An object named like a body is driven directly", icon="INFO")


class QTM_PT_advanced(Panel):
    bl_space_type = "VIEW_3D"
    bl_region_type = "UI"
    bl_category = "QTM"
    bl_parent_id = "QTM_PT_main"
    bl_label = "Advanced"
    bl_options = {"DEFAULT_CLOSED"}

    def draw(self, context):
        layout = self.layout
        st = context.scene.qtm_receiver
        r = session.receiver

        col = layout.column(align=True)
        col.enabled = not r.is_running()
        col.prop(st, "protocol_version")
        col.prop(st, "timeout")
        col.prop(st, "skeleton_global")
        col.prop(st, "stream_rate")
        col.prop(st, "auto_reconnect")
        col = layout.column(align=True)
        col.prop(st, "apply_rate")
        col.prop(st, "root_segment")
        col.prop(st, "facing_yaw_offset")
        layout.operator("qtm.refresh_parameters", icon="FILE_REFRESH")
        layout.label(text=f"qtm_rt {rx.SDK_VERSION} (vendored)")
        if r.log:
            box = layout.box()
            for line in list(r.log)[-6:]:
                box.label(text=line)


CLASSES = (
    QtmBoneMapItem,
    QtmReferenceBone,
    QtmRigSettings,
    QtmCapturedSegment,
    QtmCapturedPose,
    QtmSkeletonTarget,
    QtmReceiverSettings,
    QTM_OT_rig_fill_mapping,
    QTM_OT_reference_edit,
    QTM_OT_reference_store,
    QTM_OT_reference_cancel,
    QTM_OT_reference_clear,
    QTM_OT_connect,
    QTM_OT_disconnect,
    QTM_OT_refresh_parameters,
    QTM_OT_rebuild,
    QTM_OT_reset_pose,
    QTM_OT_capture_tpose,
    QTM_OT_clear_tpose,
    QTM_OT_clear_action,
    QTM_OT_add_target,
    QTM_OT_remove_target,
    QTM_OT_discover,
    QTM_OT_use_host,
    QTM_PT_main,
    QTM_PT_skeletons,
    QTM_PT_rig,
    QTM_PT_bodies,
    QTM_PT_advanced,
)


def register():
    for cls in CLASSES:
        bpy.utils.register_class(cls)
    bpy.types.Scene.qtm_receiver = PointerProperty(type=QtmReceiverSettings)
    bpy.types.Armature.qtm_rig = PointerProperty(type=QtmRigSettings)


def unregister():
    if hasattr(bpy.types.Armature, "qtm_rig"):
        del bpy.types.Armature.qtm_rig
    if hasattr(bpy.types.Scene, "qtm_receiver"):
        del bpy.types.Scene.qtm_receiver
    for cls in reversed(CLASSES):
        bpy.utils.unregister_class(cls)
