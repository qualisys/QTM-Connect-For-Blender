# SPDX-License-Identifier: MIT
"""Retargeting math and application to Blender data.

* QTM frame -> Blender: millimetres -> metres (x 0.001). Both are right-handed Z-up, so there is
  no axis swap or mirroring. QTM quaternions are (x, y, z, w); mathutils wants (w, x, y, z).
* Skeleton -> armature uses the T-pose-offset method of the Unity reference
  (QtmDirectAvatarSkin): the per-bone rotation offset between the QTM skeleton's T-pose (the
  *calibration pose*: GetParameters skeleton DefaultTransform, checked and if needed levelled or
  replaced, see ``choose_calibration``) and the armature's *reference pose* is captured once;
  every frame each mapped bone's rotation is ``segment_rotation @ offset``. The reference pose is
  the rig standing in the subject's T-pose. It is not the rest (bind) pose: by default it is the
  rest pose with the arms and legs turned to the subject's T-pose directions (an A-pose rig works
  unchanged), or a pose the user stored on the armature. Segments map to bones by name or through
  a mapping table stored on the armature (see ``RigConfig``). The root bone (Hips)
  is pinned to the streamed position and carries one uniform scale so the avatar's T-pose hips
  height equals the subject's. Bones are written through ``pose_bone.matrix_basis``, computed
  from the desired armature-space pose without depsgraph round trips.
* The QTM data lives in the ``origin`` object's frame (Blender world when unset); the armature
  object's own transform is compensated, so the avatar stands where the subject stands no matter
  where the rig object sits.
"""
from __future__ import annotations

import math
import time
from dataclasses import dataclass
from typing import Optional

import bpy
import numpy as np
from mathutils import Matrix, Quaternion, Vector

from .receiver import SkeletonDef

MM_TO_M = 0.001
UP = Vector((0.0, 0.0, 1.0))
EXTREMITIES = frozenset({"LeftHand", "RightHand", "LeftFoot", "RightFoot", "Head"})
FACING_PAIRS = (("LeftShoulder", "RightShoulder"), ("LeftArm", "RightArm"), ("LeftUpLeg", "RightUpLeg"))
STANDARD_SEGMENTS = (
    "Hips", "Spine", "Spine1", "Spine2", "Neck", "Head",
    "LeftShoulder", "LeftArm", "LeftForeArm", "LeftHand",
    "RightShoulder", "RightArm", "RightForeArm", "RightHand",
    "LeftUpLeg", "LeftLeg", "LeftFoot", "LeftToeBase",
    "RightUpLeg", "RightLeg", "RightFoot", "RightToeBase",
)
# Chains turned to the subject's T-pose directions (as in the Unity skin). Hip, knee, ankle, shoulder
# joint, elbow and wrist sit at the same anatomical points in every rig; spine and clavicles do not.
LIMB_CHAINS = (
    ("LeftUpLeg", "LeftLeg", "LeftFoot"), ("RightUpLeg", "RightLeg", "RightFoot"),
    ("LeftArm", "LeftForeArm", "LeftHand"), ("RightArm", "RightForeArm", "RightHand"),
)
FOOT_PAIRS = (("LeftFoot", "LeftToeBase"), ("RightFoot", "RightToeBase"))
KEEP_END_ORIENTATION = frozenset({"LeftFoot", "RightFoot"})  # feet stay flat; hands turn with the forearm


# --------------------------------------------------------------------------------------------
# Conversions
# --------------------------------------------------------------------------------------------

def qtm_position(p) -> Vector:
    return Vector((p[0] * MM_TO_M, p[1] * MM_TO_M, p[2] * MM_TO_M))


def qtm_quaternion(q) -> Quaternion:
    """QTM (x, y, z, w) -> mathutils (w, x, y, z)."""
    return Quaternion((q[3], q[0], q[1], q[2]))


def qtm_matrix(m) -> Matrix:
    """QTM 6DOF rotation: nine floats in column-major order (same reading as the C# SDK)."""
    return Matrix(((m[0], m[3], m[6]), (m[1], m[4], m[7]), (m[2], m[5], m[8])))


def finite(values) -> bool:
    for v in values:
        if v != v or v in (math.inf, -math.inf):  # NaN marks untracked data in QTM streams
            return False
    return True


def compose_global(skel: SkeletonDef, local: dict) -> dict:
    """Parent-relative ``{id: (pos, rot)}`` -> global, following the skeleton definition."""
    parents = {s.id: s.parent_id for s in skel.segments}
    out: dict = {}

    def resolve(sid):
        if sid in out:
            return out[sid]
        if sid not in local:
            return None
        pos, rot = local[sid]
        pid = parents.get(sid, 0)
        if pid:
            parent = resolve(pid)
            if parent is None:
                return None
            ppos, prot = parent
            pos = ppos + prot @ pos
            rot = prot @ rot
        out[sid] = (pos, rot)
        return out[sid]

    for sid in local:
        resolve(sid)
    return out


def _unit(q: Quaternion) -> Optional[Quaternion]:
    """Normalised copy, or None for a degenerate (all-zero) quaternion."""
    if q.magnitude < 1e-6:
        return None
    return q.normalized()


def tpose_global(skel: SkeletonDef) -> dict:
    """Global T-pose ``{id: (Vector m, Quaternion)}`` in the QTM frame."""
    local = {}
    for s in skel.segments:
        rot = _unit(qtm_quaternion(s.t_rot)) or Quaternion()
        local[s.id] = (qtm_position(s.t_pos), rot)
    return compose_global(skel, local)


def frame_global(skel: SkeletonDef, segments, is_global: bool) -> dict:
    """Streamed segments -> global ``{id: (Vector m, Quaternion)}``; NaN/degenerate segments are dropped."""
    local = {}
    for sid, pos, rot in segments:
        if not finite(pos) or not finite(rot):
            continue
        q = _unit(qtm_quaternion(rot))
        if q is None:
            continue
        local[sid] = (qtm_position(pos), q)
    return local if is_global else compose_global(skel, local)


def facing(positions: dict) -> Optional[Vector]:
    """Horizontal forward direction of a T-pose from a left/right joint pair: up x (right - left)."""
    for left, right in FACING_PAIRS:
        if left in positions and right in positions:
            f = UP.cross(positions[right] - positions[left])
            f.z = 0.0
            if f.length > 1e-6:
                return f.normalized()
    return None


def yaw_between(a: Vector, b: Vector) -> float:
    return math.atan2(a.cross(b).z, a.dot(b))


# --------------------------------------------------------------------------------------------
# Calibration pose: the subject's T-pose the binding is measured against
# --------------------------------------------------------------------------------------------
# The method needs a pose of the subject standing upright in QTM's Z-up frame. A skeleton's
# DefaultTransform usually is one, but not always: a definition authored Y-up lies on its back
# (the trunk then folds 90 deg on the avatar), and a factory "zero pose" is a stick figure with
# every bone along +Y. So the pose is checked, levelled when it stands along another world axis,
# replaced by QTM's Transform (the fitted pose) when that one stands, or taken from the stream.

TRUNK_MAX_DEG = 30.0  # hips -> head, from vertical
LEGS_MAX_DEG = 30.0  # hip -> ankle, from straight down
ARMS_MAX_RAISE_DEG = 45.0  # shoulder -> wrist, above horizontal (T-, A- and I-poses pass)
_AXES = (
    ("+X", Vector((1.0, 0.0, 0.0))), ("-X", Vector((-1.0, 0.0, 0.0))),
    ("+Y", Vector((0.0, 1.0, 0.0))), ("-Y", Vector((0.0, -1.0, 0.0))),
    ("+Z", Vector((0.0, 0.0, 1.0))), ("-Z", Vector((0.0, 0.0, -1.0))),
)
_HEAD_SEGMENTS = ("Head", "Neck", "Spine2", "Spine1", "Spine")


@dataclass(frozen=True)
class CapturedPose:
    """A calibration T-pose taken from the stream while the subject stood in T-pose."""

    label: str  # e.g. "frame 1234, 12:01:02"; part of the binding key
    segments: tuple  # ((segment id, (x, y, z) mm, (x, y, z, w)), ...), global in the QTM frame


@dataclass(frozen=True)
class Calibration:
    tpose: dict  # {segment id: (Vector m, Quaternion)}, global in the QTM frame
    source: str  # which pose, e.g. "DefaultTransform levelled from +Y"
    problems: tuple  # why the pose used is no standing T-pose; empty when it is (or was not checked)
    checked: bool  # False when the skeleton lacks the segments the check needs


def _first(pos: dict, names):
    for name in names:
        if name in pos:
            return pos[name]
    return None


def _named(skel: SkeletonDef, glob: dict) -> dict:
    return {s.name: glob[s.id][0] for s in skel.segments if s.id in glob}


def pose_problems(pos: dict, root: str = "Hips") -> Optional[list]:
    """Why a global pose ``{segment name: Vector}`` (Z up) is no subject standing in a T-pose:
    ``[]`` = it is one, ``None`` = cannot tell (the root or head segment is missing)."""
    hips, head = pos.get(root), _first(pos, _HEAD_SEGMENTS)
    if hips is None or head is None or (head - hips).length < 1e-6:
        return None
    problems = []
    trunk = math.degrees((head - hips).angle(UP))
    if trunk > TRUNK_MAX_DEG:
        problems.append(f"trunk {trunk:.0f} deg from vertical")
    for side in ("Left", "Right"):
        hip, ankle = pos.get(side + "UpLeg"), _first(pos, (side + "Foot", side + "Leg"))
        if hip is not None and ankle is not None and (ankle - hip).length > 1e-6:
            leg = math.degrees((ankle - hip).angle(-UP))
            if leg > LEGS_MAX_DEG:
                problems.append(f"{side.lower()} leg {leg:.0f} deg from straight down")
        shoulder, wrist = pos.get(side + "Arm"), _first(pos, (side + "Hand", side + "ForeArm"))
        if shoulder is not None and wrist is not None and (wrist - shoulder).length > 1e-6:
            d = wrist - shoulder
            raised = math.degrees(math.asin(max(-1.0, min(1.0, d.z / d.length))))
            if raised > ARMS_MAX_RAISE_DEG:
                problems.append(f"{side.lower()} arm raised {raised:.0f} deg")
    return problems


def fitted_global(skel: SkeletonDef) -> Optional[dict]:
    """Global pose from QTM's <Transform> elements, or None when the definition has none."""
    if not skel.segments or any(s.fit_pos is None or s.fit_rot is None for s in skel.segments):
        return None
    local = {
        s.id: (qtm_position(s.fit_pos), _unit(qtm_quaternion(s.fit_rot)) or Quaternion()) for s in skel.segments
    }
    return compose_global(skel, local)


def _trunk_axis(pos: dict, root: str) -> Optional[tuple]:
    """The world axis (name, Vector) nearest to the hips -> head direction."""
    hips, head = pos.get(root), _first(pos, _HEAD_SEGMENTS)
    if hips is None or head is None:
        return None
    d = head - hips
    return max(_AXES, key=lambda axis: axis[1].dot(d))


def level(glob: dict, axis: Vector) -> dict:
    """Turn a whole global pose about the QTM origin so that ``axis`` points up (+Z)."""
    if axis.dot(UP) < -0.5:
        C = Quaternion((1.0, 0.0, 0.0), math.pi)  # upside down: any half turn about a horizontal axis
    else:
        C = axis.rotation_difference(UP)
    return {sid: (C @ pos, C @ rot) for sid, (pos, rot) in glob.items()}


def choose_calibration(skel: SkeletonDef, root: str = "Hips", captured: Optional[CapturedPose] = None) -> Calibration:
    """The calibration T-pose: a captured one when given, else the first standing pose of
    DefaultTransform, DefaultTransform levelled, Transform, Transform levelled. When none stands,
    DefaultTransform with the reasons (the caller warns)."""
    if captured is not None:
        glob = {
            sid: (qtm_position(p), _unit(qtm_quaternion(r)) or Quaternion()) for sid, p, r in captured.segments
        }
        problems = pose_problems(_named(skel, glob), root)
        return Calibration(glob, f"captured T-pose ({captured.label})", tuple(problems or ()), problems is not None)
    default = tpose_global(skel)
    candidates = [("DefaultTransform", default)]
    fitted = fitted_global(skel)
    if fitted is not None and any(s.fit_pos != s.t_pos or s.fit_rot != s.t_rot for s in skel.segments):
        candidates.append(("Transform", fitted))
    first_problems = None
    for name, glob in candidates:
        pos = _named(skel, glob)
        problems = pose_problems(pos, root)
        if problems is None:
            return Calibration(default, "DefaultTransform (not checked)", (), False)
        if not problems:
            return Calibration(glob, name, (), True)
        if first_problems is None:
            first_problems = problems
        axis = _trunk_axis(pos, root)
        if axis is not None and axis[0] != "+Z":
            levelled = level(glob, axis[1])
            if pose_problems(_named(skel, levelled), root) == []:
                return Calibration(levelled, f"{name} levelled from {axis[0]}", (), True)
    return Calibration(default, "DefaultTransform", tuple(first_problems or ()), True)


def capture_pose(skel: SkeletonDef, segments, is_global: bool, label: str, root: str = "Hips") -> tuple:
    """One streamed frame of ``skel`` -> (CapturedPose, "") or (None, why not). Every segment must
    be tracked and the pose must pass the T-pose check."""
    glob = frame_global(skel, segments, is_global)
    missing = [s.name for s in skel.segments if s.id not in glob]
    if missing:
        return None, f"{len(missing)} segment(s) not tracked (e.g. {missing[0]})"
    problems = pose_problems(_named(skel, glob), root)
    if problems:
        return None, "the subject is not standing in a T-pose (" + ", ".join(problems) + ")"
    segs = tuple(
        (s.id, tuple(v / MM_TO_M for v in glob[s.id][0]), (glob[s.id][1].x, glob[s.id][1].y, glob[s.id][1].z, glob[s.id][1].w))
        for s in skel.segments
    )
    return CapturedPose(label, segs), ""


# --------------------------------------------------------------------------------------------
# Skeleton -> armature
# --------------------------------------------------------------------------------------------

@dataclass(frozen=True)
class BindSettings:
    bone_prefix: str = ""  # blank: detect from the armature (mixamorig:, VF:, ...)
    root_segment: str = "Hips"
    scale_to_subject: bool = True
    scale_multiplier: float = 1.0
    pinning: str = "HIPS"  # HIPS | EXTREMITIES | ALL
    facing_yaw_offset: float = 0.0  # degrees
    skeleton_global: bool = True


@dataclass(frozen=True)
class RigConfig:
    """Per-armature setup, stored on the armature data (``armature.qtm_rig``, see ui.py)."""

    use_mapping: bool = False
    mapping: tuple = ()  # ((segment name, bone name), ...); a listed segment with "" is not driven
    align_limbs: bool = True
    reference: tuple = ()  # ((bone name, 16 floats row-major, armature space), ...)


def rig_config(arm) -> RigConfig:
    rig = getattr(arm.data, "qtm_rig", None)
    if rig is None:
        return RigConfig()
    return RigConfig(
        use_mapping=bool(rig.use_mapping),
        mapping=tuple((m.segment, m.bone) for m in rig.mapping),
        align_limbs=bool(rig.align_limbs),
        reference=tuple((r.bone, tuple(r.matrix)) for r in rig.reference),
    )


def rig_revision(arm):
    """Cheap fingerprint of the armature's rig setup; part of the binding key."""
    rig = getattr(arm.data, "qtm_rig", None)
    if rig is None:
        return None
    return (rig.revision, rig.use_mapping, rig.align_limbs, len(rig.mapping), len(rig.reference))


def matrix_from_floats(values) -> Matrix:
    v = list(values)
    return Matrix((v[0:4], v[4:8], v[8:12], v[12:16]))


def matrix_to_floats(m: Matrix) -> tuple:
    return tuple(m[r][c] for r in range(4) for c in range(4))


def _matrix_key(m: Matrix) -> tuple:
    return tuple(round(v, 4) for row in m for v in row)


def detect_prefix(bone_names, segment_names, root_name: str = "Hips"):
    """Prefix of the bone whose name ends with the root segment's name ("mixamorig:Hips" ->
    "mixamorig:", "VF:Hips" -> "VF:", "Hips" -> ""), or None when the armature has no such bone.
    With several candidates (e.g. "Hips" and "DEF-Hips") the prefix that maps most segments wins."""
    lowered = {name.lower() for name in bone_names}
    tail = root_name.lower()
    ends = [name for name in bone_names if name.lower().endswith(tail)]
    if not ends:
        return None

    def score(name):
        prefix = name[: len(name) - len(root_name)]
        return sum(1 for s in segment_names if (prefix + s).lower() in lowered)

    best = max(ends, key=score)
    return best[: len(best) - len(root_name)]


def _rotate_subtree(ref: dict, children: dict, bone: str, pivot: Vector, q: Quaternion) -> None:
    """Turn ``bone`` and everything below it about ``pivot`` (armature space)."""
    T = Matrix.Translation(pivot) @ q.to_matrix().to_4x4() @ Matrix.Translation(-pivot)
    stack = [bone]
    while stack:
        b = stack.pop()
        ref[b] = T @ ref[b]
        stack.extend(children.get(b, ()))


def _horizontal(v: Vector, up: Vector) -> Vector:
    return v - up * v.dot(up)


def align_limbs(ref: dict, children: dict, bone_of: dict, subject_dir, up: Vector) -> tuple:
    """Turn the reference pose's arms and legs, parents first, until every limb bone points from its
    joint to the next joint the way the subject's segment does; feet keep their tilt and are then
    turned about ``up`` to the subject's toe direction. ``bone_of``: segment name -> bone;
    ``subject_dir(a, b)``: armature-space direction from segment a to b in the subject's T-pose.
    Returns (largest change in degrees, segment)."""
    largest = (0.0, "none")
    for chain in LIMB_CHAINS:
        end = bone_of.get(chain[-1])
        end_rot = ref[end].to_3x3().normalized().to_quaternion() if end else None
        for a_seg, b_seg in zip(chain, chain[1:]):
            a, b = bone_of.get(a_seg), bone_of.get(b_seg)
            if not a or not b:
                continue
            d_avatar = ref[b].to_translation() - ref[a].to_translation()
            d_subject = subject_dir(a_seg, b_seg)
            if d_subject is None or d_avatar.length < 1e-6 or d_subject.length < 1e-6:
                continue
            q = d_avatar.rotation_difference(d_subject)
            if math.degrees(q.angle) > largest[0]:
                largest = (math.degrees(q.angle), a_seg)
            _rotate_subtree(ref, children, a, ref[a].to_translation(), q)
        if end and chain[-1] in KEEP_END_ORIENTATION:
            now = ref[end].to_3x3().normalized().to_quaternion()
            _rotate_subtree(ref, children, end, ref[end].to_translation(), end_rot @ now.inverted())
    for foot_seg, toe_seg in FOOT_PAIRS:
        foot, toe = bone_of.get(foot_seg), bone_of.get(toe_seg)
        d_subject = subject_dir(foot_seg, toe_seg) if foot and toe else None
        if d_subject is None:
            continue
        d_avatar = _horizontal(ref[toe].to_translation() - ref[foot].to_translation(), up)
        d_subject = _horizontal(d_subject, up)
        if d_avatar.length < 1e-4 or d_subject.length < 1e-6:
            continue
        yaw = math.atan2(d_avatar.cross(d_subject).dot(up), d_avatar.dot(d_subject))
        if abs(math.degrees(yaw)) > largest[0]:
            largest = (abs(math.degrees(yaw)), foot_seg)
        _rotate_subtree(ref, children, foot, ref[foot].to_translation(), Quaternion(up, yaw))
    return largest


def canonical_skeleton() -> SkeletonDef:
    """A generic T-pose (QTM conventions: mm, Z up, facing +Y, left = -X), for showing a reference
    pose when no subject is streaming. Only its directions matter."""
    from .receiver import SegmentDef

    I = (0.0, 0.0, 0.0, 1.0)
    rows = [  # name, parent, position relative to the parent (mm)
        ("Hips", None, (0, 0, 950)), ("Spine", "Hips", (0, 0, 100)), ("Spine1", "Spine", (0, 0, 120)),
        ("Spine2", "Spine1", (0, 0, 120)), ("Neck", "Spine2", (0, 0, 150)), ("Head", "Neck", (0, 0, 100)),
    ]
    for side, sx in (("Left", -1), ("Right", 1)):
        rows += [
            (side + "Shoulder", "Spine2", (sx * 20, 0, 100)), (side + "Arm", side + "Shoulder", (sx * 150, 0, 0)),
            (side + "ForeArm", side + "Arm", (sx * 280, 0, 0)), (side + "Hand", side + "ForeArm", (sx * 250, 0, 0)),
            (side + "UpLeg", "Hips", (sx * 90, 0, 0)), (side + "Leg", side + "UpLeg", (0, 0, -430)),
            (side + "Foot", side + "Leg", (0, 0, -430)), (side + "ToeBase", side + "Foot", (0, 140, -60)),
        ]
    ids = {name: i + 1 for i, (name, _p, _t) in enumerate(rows)}
    segs = tuple(
        SegmentDef(name, ids[name], ids[parent] if parent else 0, tuple(float(c) for c in pos), I)
        for name, parent, pos in rows
    )
    return SkeletonDef("T-pose", 1.0, segs)


def animation_override(arm) -> str:
    """What animation data on ``arm`` would replace streamed poses on the next evaluation, or ""."""
    ad = arm.animation_data
    if ad is None:
        return ""
    if ad.action is not None:
        return f"action '{ad.action.name}'"
    if ad.use_nla and any(not track.mute and len(track.strips) for track in ad.nla_tracks):
        return "NLA strips on the armature"
    return ""


def _mesh_extent_z(arm, origin: Matrix, rest: dict, bones) -> tuple:
    """Lowest/highest point of the skinned meshes in the QTM frame, measured in the rest pose
    (``mesh.vertices`` is the undeformed mesh). Falls back to the bone extents."""
    zmin, zmax = math.inf, -math.inf
    inv_origin = origin.inverted()
    for obj in bpy.data.objects:
        if obj.type != "MESH" or obj.data is None or len(obj.data.vertices) == 0:
            continue
        skinned = obj.parent == arm or any(m.type == "ARMATURE" and m.object == arm for m in obj.modifiers)
        if not skinned or obj.hide_viewport or obj.hide_render:
            continue
        try:
            if not obj.visible_get():  # hidden helper meshes (e.g. MakeHuman's masked base mesh) would lower the floor
                continue
        except Exception:  # noqa: BLE001 - no view layer in this context
            pass
        n = len(obj.data.vertices)
        co = np.empty(n * 3, dtype=np.float64)
        obj.data.vertices.foreach_get("co", co)
        co = co.reshape(n, 3)
        t = np.array(inv_origin @ obj.matrix_world, dtype=np.float64)  # object -> QTM frame
        z = co @ t[2, :3] + t[2, 3]
        zmin = min(zmin, float(z.min()))
        zmax = max(zmax, float(z.max()))
    if not math.isfinite(zmin):
        to_q = inv_origin @ arm.matrix_world
        for name, m in rest.items():
            head = to_q @ m.to_translation()
            tail = to_q @ (m @ Vector((0.0, bones[name].length, 0.0)))
            zmin = min(zmin, head.z, tail.z)
            zmax = max(zmax, head.z, tail.z)
    return zmin, zmax


class SkeletonBinding:
    """Everything needed to drive one armature from one QTM skeleton; rebuilt when the skeleton
    definition, the settings, the origin or the armature object transform change."""

    def __init__(
        self, arm, skel: SkeletonDef, settings: BindSettings, origin: Matrix, revision: int,
        rig: Optional[RigConfig] = None, captured: Optional[CapturedPose] = None,
    ):
        self.armature_name = arm.name
        self.skel = skel
        self.settings = settings
        self.rig = rig if rig is not None else rig_config(arm)
        self.captured = captured
        self.calibration: Optional[Calibration] = None
        self.reference_source = ""
        self.ref: dict = {}
        self.valid = False
        self.status = ""
        self.warning = ""
        self.mapped = 0
        self.unmapped_segments: list = []
        self.scale = 1.0
        self.subject_hips_height = 0.0
        self.avatar_hips_height = 0.0
        self.stature = 0.0
        self.yaw_deg = 0.0
        self.tracked = False
        self.last_applied = 0.0
        self.built_at = time.perf_counter()
        self.bone_of_seg: dict = {}
        self.seg_of_bone: dict = {}
        self.auto_prefix = None
        self.prefix_used = ""
        self._key = self.make_key(arm, skel, settings, origin, revision, captured)
        try:
            self._build(arm, origin)
        except Exception as exc:  # noqa: BLE001 - report instead of killing the timer
            self.valid = False
            self.status = f"binding failed: {exc!r}"

    @staticmethod
    def make_key(arm, skel: SkeletonDef, settings: BindSettings, origin: Matrix, revision: int, captured=None) -> tuple:
        return (
            arm.name, skel.name, revision, settings, _matrix_key(arm.matrix_world), _matrix_key(origin), rig_revision(arm),
            captured.label if captured is not None else None, animation_override(arm),
        )

    def is_current(self, arm, skel, settings, origin, revision, captured=None) -> bool:
        return self._key == self.make_key(arm, skel, settings, origin, revision, captured)

    def _warn(self, text: str) -> None:
        self.warning = (self.warning + "; " if self.warning else "") + text

    # ---- build ---------------------------------------------------------------------------------

    def _build(self, arm, origin: Matrix) -> None:
        skel, st = self.skel, self.settings
        bones = arm.data.bones
        if arm.pose is None:
            self.status = "armature has no pose data yet"
            return

        # Bone order: parents before children.
        order: list = []

        def visit(bone):
            order.append(bone.name)
            for child in bone.children:
                visit(child)

        for bone in bones:
            if bone.parent is None:
                visit(bone)
        self.parent_of = {name: (bones[name].parent.name if bones[name].parent else None) for name in order}
        self.children = {name: [c.name for c in bones[name].children] for name in order}
        self.order = order
        self.rest = {name: bones[name].matrix_local.copy() for name in order}
        self.local_rest = {}
        for name in order:
            parent = self.parent_of[name]
            self.local_rest[name] = (self.rest[parent].inverted() @ self.rest[name]) if parent else self.rest[name].copy()

        root_seg = skel.segment(st.root_segment) or skel.root()
        if root_seg is None:
            self.status = "skeleton has no segments"
            return

        # Segment -> bone. A mapping table on the armature decides for the segments it lists (an empty
        # bone = not driven); the others go by name, case-insensitive: "<prefix><segment>" with the
        # configured prefix first, then with the prefix detected from the armature, then the bare name.
        lowered = {name.lower(): name for name in order}
        table = {}
        if self.rig.use_mapping:
            table = {seg.lower(): bone for seg, bone in self.rig.mapping}
        self.auto_prefix = detect_prefix(order, [s.name for s in skel.segments], root_seg.name)
        prefixes: list = []
        for prefix in (st.bone_prefix, self.auto_prefix, ""):
            if prefix is not None and prefix not in prefixes:
                prefixes.append(prefix)
        self.name_of_seg = {s.id: s.name for s in skel.segments}
        self.missing_bones: list = []
        for seg in skel.segments:
            bone = None
            if seg.name.lower() in table:
                wanted = table[seg.name.lower()]
                if wanted and wanted in bones:
                    bone = wanted
                elif wanted:
                    self.missing_bones.append(wanted)
                if seg.id == root_seg.id:
                    self.prefix_used = "mapping table"
                if bone is None or bone in self.seg_of_bone:
                    self.unmapped_segments.append(seg.name)
                    continue
                self.seg_of_bone[bone] = seg.id
                self.bone_of_seg[seg.id] = bone
                continue
            for prefix in prefixes:
                cand = prefix + seg.name
                if cand in bones:
                    bone = cand
                elif cand.lower() in lowered:
                    bone = lowered[cand.lower()]
                if bone is not None:
                    if seg.id == root_seg.id:
                        self.prefix_used = prefix
                    break
            if bone is None or bone in self.seg_of_bone:
                self.unmapped_segments.append(seg.name)
                continue
            self.seg_of_bone[bone] = seg.id
            self.bone_of_seg[seg.id] = bone
        self.mapped = len(self.bone_of_seg)

        if root_seg.id not in self.bone_of_seg:
            if root_seg.name.lower() in table:
                self.status = f"the mapping table gives no existing bone for '{root_seg.name}'"
            else:
                tried = ", ".join(f"'{p}{root_seg.name}'" for p in prefixes)
                self.status = f"no bone for the root segment (tried {tried}); fill the bone mapping in Rig setup"
            return
        self.root_id = root_seg.id
        self.root_bone = self.bone_of_seg[root_seg.id]

        # Frames: QTM (origin) -> armature space.
        self.M_q2a = arm.matrix_world.inverted() @ origin
        self.R_q2a = self.M_q2a.to_3x3().normalized().to_quaternion()
        M_a2q = self.M_q2a.inverted()

        captured = self.captured
        if captured is not None and not {s.id for s in skel.segments} <= {c[0] for c in captured.segments}:
            self._warn("the captured T-pose does not fit this skeleton's segments (definition changed in QTM?): capture it again")
            captured = None
        self.calibration = choose_calibration(skel, root_seg.name, captured)
        tpose = self.calibration.tpose
        if self.root_id not in tpose:
            self.status = "T-pose missing for the root segment"
            return
        if self.calibration.problems:
            self._warn(
                f"the calibration pose ({self.calibration.source}) is no standing T-pose "
                f"({', '.join(self.calibration.problems)}): the avatar will be off; "
                "stand the subject in a T-pose and press Capture T-pose (Skeletons panel)"
            )

        # Facing: rotate the subject's T-pose about up so it faces the way the avatar's rest pose faces.
        subject_pos = {s.name: tpose[s.id][0] for s in skel.segments if s.id in tpose}
        avatar_pos = {
            s.name: M_a2q @ self.rest[self.bone_of_seg[s.id]].to_translation()
            for s in skel.segments
            if s.id in self.bone_of_seg
        }
        f_subject, f_avatar = facing(subject_pos), facing(avatar_pos)
        yaw = yaw_between(f_subject, f_avatar) if (f_subject is not None and f_avatar is not None) else 0.0
        if f_subject is None or f_avatar is None:
            self._warn("facing unknown (no shoulder/arm/leg pair mapped); using the yaw offset only")
        yaw += math.radians(st.facing_yaw_offset)
        self.yaw_deg = math.degrees(yaw)
        Y = Quaternion(UP, yaw)

        # Reference pose (armature space): the rig standing in the subject's T-pose.
        ref = {name: m.copy() for name, m in self.rest.items()}
        bone_of_name = {self.name_of_seg[sid]: bone for sid, bone in self.bone_of_seg.items()}
        if self.rig.reference:
            stored = 0
            for bone, values in self.rig.reference:
                if bone in ref:
                    ref[bone] = matrix_from_floats(values)
                    stored += 1
            self.reference_source = f"stored pose ({stored} bones)"
        elif self.rig.align_limbs:
            pos_by_name = {s.name: tpose[s.id][0] for s in skel.segments if s.id in tpose}
            R_dir = self.R_q2a @ Y

            def subject_dir(a, b):
                if a not in pos_by_name or b not in pos_by_name:
                    return None
                return R_dir @ (pos_by_name[b] - pos_by_name[a])

            up_arm = (self.R_q2a @ UP).normalized()
            largest, where = align_limbs(ref, self.children, bone_of_name, subject_dir, up_arm)
            self.reference_source = f"limbs aligned, largest turn {largest:.0f} deg ({where})"
            if largest > 100.0:
                self.warning = (self.warning + "; " if self.warning else "") + (
                    f"{where} turned {largest:.0f} deg to reach the T-pose: wrong mapping or a mirrored rig?"
                )
        else:
            self.reference_source = "rest pose"
        self.ref = ref

        # Isometric scale from the two T-pose hips heights (measured in the QTM frame, metres). The
        # mesh is measured in its rest pose; the feet's change between rest and reference shifts the floor.
        hips_head_q = M_a2q @ ref[self.root_bone].to_translation()
        floor_q, top_q = _mesh_extent_z(arm, origin, self.rest, bones)
        feet = [bone_of_name[n] for n in ("LeftFoot", "RightFoot", "LeftToeBase", "RightToeBase") if n in bone_of_name]
        if feet:
            floor_q += min((M_a2q @ ref[b].to_translation()).z for b in feet) - min(
                (M_a2q @ self.rest[b].to_translation()).z for b in feet
            )
        self.avatar_hips_height = hips_head_q.z - floor_q
        self.subject_hips_height = tpose[self.root_id][0].z
        self.stature = top_q - floor_q
        scale = st.scale_multiplier
        if st.scale_to_subject and self.avatar_hips_height > 0.05 and self.subject_hips_height > 0.05:
            scale *= self.subject_hips_height / self.avatar_hips_height
        elif st.scale_to_subject:
            which = "subject's calibration pose" if self.subject_hips_height <= 0.05 else "avatar"
            height = self.subject_hips_height if self.subject_hips_height <= 0.05 else self.avatar_hips_height
            self._warn(f"the {which} has its hips {height:.2f} m above the floor: scaling to the subject skipped")
        self.scale = scale

        # Per-bone offsets: bone_rot = (R_q2a @ segment_rot) @ offset  (armature space).
        self.offset: dict = {}
        for sid, bone in self.bone_of_seg.items():
            if sid not in tpose:
                continue
            t_rot_arm = self.R_q2a @ Y @ tpose[sid][1]
            ref_rot = ref[bone].to_3x3().normalized().to_quaternion()
            self.offset[sid] = t_rot_arm.inverted() @ ref_rot

        # Which bones take the streamed position (connected bones cannot translate).
        self.pinned = set()
        for sid, bone in self.bone_of_seg.items():
            if bones[bone].use_connect:
                continue
            name = self.name_of_seg[sid]
            if sid == self.root_id or st.pinning == "ALL" or (st.pinning == "EXTREMITIES" and name in EXTREMITIES):
                self.pinned.add(bone)

        # Bones to evaluate every frame: the mapped ones and their ancestors, parents first.
        needed = set()
        for bone in self.bone_of_seg.values():
            b = bone
            while b is not None and b not in needed:
                needed.add(b)
                b = self.parent_of[b]
        self.chain = [b for b in order if b in needed]

        odd = [b for b in self.bone_of_seg.values() if bones[b].inherit_scale != "FULL" or not bones[b].use_inherit_rotation]
        if odd:
            self.warning = (self.warning + "; " if self.warning else "") + f"{len(odd)} bone(s) do not inherit rotation/scale fully"
        constrained = [b for b in self.bone_of_seg.values() if any(not c.mute for c in arm.pose.bones[b].constraints)]
        if constrained:
            self.warning = (self.warning + "; " if self.warning else "") + (
                f"{len(constrained)} driven bone(s) have constraints that override the stream (e.g. {constrained[0]})"
            )
        if self.missing_bones:
            self.warning = (self.warning + "; " if self.warning else "") + (
                f"mapping names {len(self.missing_bones)} bone(s) the armature does not have (e.g. {self.missing_bones[0]})"
            )
        overriding = animation_override(arm)
        if overriding.startswith("action"):
            self._warn(f"{overriding} overrides the stream when the frame changes: Clear action in Rig setup")
        elif overriding:
            self._warn(f"{overriding} override the stream when the frame changes: mute the NLA tracks")

        for bone in self.bone_of_seg.values():
            arm.pose.bones[bone].rotation_mode = "QUATERNION"  # no Euler flips

        self.valid = True
        self.status = (
            f"{self.mapped}/{len(skel.segments)} segments mapped "
            f"({'mapping table' if self.prefix_used == 'mapping table' else repr(self.prefix_used) + ' prefix'}), "
            f"calibration {self.calibration.source}, {self.reference_source}, scale x{scale:.3f} "
            f"(hips {self.subject_hips_height:.2f} m vs {self.avatar_hips_height:.2f} m, ~{self.stature * scale:.2f} m tall), "
            f"facing yaw {self.yaw_deg:.0f} deg"
        )

    # ---- per frame -----------------------------------------------------------------------------

    def apply(self, segments) -> bool:
        """Write one streamed skeleton pose. Returns False when nothing was applied."""
        if not self.valid:
            return False
        if not segments:
            self.tracked = False
            return False
        arm = bpy.data.objects.get(self.armature_name)
        if arm is None or arm.type != "ARMATURE" or arm.pose is None:
            self.valid = False
            self.status = "armature object is gone"
            return False
        poses = frame_global(self.skel, segments, self.settings.skeleton_global)
        if self.root_id not in poses:
            self.tracked = False
            return False

        M_q2a, R_q2a = self.M_q2a, self.R_q2a
        S = Matrix.Scale(self.scale, 4)
        pbones = arm.pose.bones
        pose: dict = {}
        for bone in self.chain:
            parent = self.parent_of[bone]
            P = (pose[parent] @ self.local_rest[bone]) if parent is not None else self.rest[bone]
            pb = pbones.get(bone)
            if pb is None:
                self.valid = False
                self.status = f"bone '{bone}' disappeared"
                return False
            sid = self.seg_of_bone.get(bone)
            data = poses.get(sid) if sid is not None else None
            if data is not None and sid in self.offset:
                p_q, r_q = data
                R = (R_q2a @ r_q @ self.offset[sid]).normalized().to_matrix().to_4x4()
                t = (M_q2a @ p_q) if bone in self.pinned else P.to_translation()
                M = Matrix.Translation(t) @ R @ S
                pb.matrix_basis = P.inverted() @ M
                pose[bone] = M
            else:
                pose[bone] = P @ pb.matrix_basis
        self.tracked = True
        self.last_applied = time.perf_counter()
        return True

    def reset(self) -> None:
        arm = bpy.data.objects.get(self.armature_name)
        if arm is None or arm.pose is None:
            return
        for bone in self.bone_of_seg.values():
            pb = arm.pose.bones.get(bone)
            if pb is not None:
                pb.matrix_basis = Matrix.Identity(4)


# --------------------------------------------------------------------------------------------
# 6DOF -> objects
# --------------------------------------------------------------------------------------------

class BodyDriver:
    """Moves the object named after each 6DOF body (creating Empties when asked to)."""

    def __init__(self):
        self.tracked: dict = {}
        self.created: set = set()

    def reset(self) -> None:
        self.tracked.clear()

    @staticmethod
    def _collection(scene, name: str):
        coll = bpy.data.collections.get(name)
        if coll is None:
            coll = bpy.data.collections.new(name)
        root = scene.collection
        if coll.name not in root.children and not any(coll.name in c.children for c in root.children_recursive):
            root.children.link(coll)
        return coll

    def apply(self, scene, names, bodies, origin: Matrix, create_missing: bool, collection: str, empty_size: float) -> int:
        count = 0
        for name, (pos, mat) in zip(names, bodies):
            if not name:
                continue
            ok = finite(pos) and finite(mat)
            self.tracked[name] = ok
            if not ok:
                continue
            obj = bpy.data.objects.get(name)
            if obj is None:
                if not create_missing:
                    continue
                obj = bpy.data.objects.new(name, None)
                obj.empty_display_type = "ARROWS"
                obj.empty_display_size = empty_size
                self._collection(scene, collection).objects.link(obj)
                self.created.add(name)
            obj.matrix_world = origin @ Matrix.Translation(qtm_position(pos)) @ qtm_matrix(mat).to_4x4()
            count += 1
        return count
