# SPDX-License-Identifier: MIT
"""Per-armature rig setup: bone-mapping presets and the reference pose.

The setup lives on the armature data (``armature.qtm_rig``, registered in ui.py), so it travels
with the rig into other files and serves every QTM skeleton that drives it.
"""
from __future__ import annotations

from typing import Optional

import bpy
from mathutils import Matrix

from . import retarget
from .retarget import STANDARD_SEGMENTS, matrix_from_floats, matrix_to_floats


def _sides(left_right: dict) -> dict:
    """{'Shoulder': ('clavicle_l', 'clavicle_r'), ...} -> {'LeftShoulder': 'clavicle_l', ...}"""
    out = {}
    for part, (left, right) in left_right.items():
        out["Left" + part] = left
        out["Right" + part] = right
    return out


# Segment -> bone name per rig family. Matching is case-insensitive and also accepts a bone that ends
# with the name after a separator ("SK_Mannequin:pelvis"). Only MAKEHUMAN and QAVATAR are verified
# against real rigs; the others follow the published naming of those rigs.
PRESETS = {
    "MAKEHUMAN": (
        "MakeHuman / Mixamo (mixamorig:)",
        {s: "mixamorig:" + s for s in STANDARD_SEGMENTS},
    ),
    "QAVATAR": ("Qualisys QAvatar (VF:)", {s: "VF:" + s for s in STANDARD_SEGMENTS}),
    "RIGIFY": (
        "Rigify deform bones (DEF-)",
        {
            "Hips": "DEF-spine", "Spine": "DEF-spine.001", "Spine1": "DEF-spine.002", "Spine2": "DEF-spine.003",
            "Neck": "DEF-spine.004", "Head": "DEF-spine.006",
            **_sides({
                "Shoulder": ("DEF-shoulder.L", "DEF-shoulder.R"), "Arm": ("DEF-upper_arm.L", "DEF-upper_arm.R"),
                "ForeArm": ("DEF-forearm.L", "DEF-forearm.R"), "Hand": ("DEF-hand.L", "DEF-hand.R"),
                "UpLeg": ("DEF-thigh.L", "DEF-thigh.R"), "Leg": ("DEF-shin.L", "DEF-shin.R"),
                "Foot": ("DEF-foot.L", "DEF-foot.R"), "ToeBase": ("DEF-toe.L", "DEF-toe.R"),
            }),
        },
    ),
    "UE4": (
        "Unreal Mannequin (UE4)",
        {
            "Hips": "pelvis", "Spine": "spine_01", "Spine1": "spine_02", "Spine2": "spine_03",
            "Neck": "neck_01", "Head": "head",
            **_sides({
                "Shoulder": ("clavicle_l", "clavicle_r"), "Arm": ("upperarm_l", "upperarm_r"),
                "ForeArm": ("lowerarm_l", "lowerarm_r"), "Hand": ("hand_l", "hand_r"),
                "UpLeg": ("thigh_l", "thigh_r"), "Leg": ("calf_l", "calf_r"),
                "Foot": ("foot_l", "foot_r"), "ToeBase": ("ball_l", "ball_r"),
            }),
        },
    ),
    "UE5": (
        "Unreal Manny / Quinn (UE5)",
        {
            "Hips": "pelvis", "Spine": "spine_01", "Spine1": "spine_03", "Spine2": "spine_05",
            "Neck": "neck_01", "Head": "head",
            **_sides({
                "Shoulder": ("clavicle_l", "clavicle_r"), "Arm": ("upperarm_l", "upperarm_r"),
                "ForeArm": ("lowerarm_l", "lowerarm_r"), "Hand": ("hand_l", "hand_r"),
                "UpLeg": ("thigh_l", "thigh_r"), "Leg": ("calf_l", "calf_r"),
                "Foot": ("foot_l", "foot_r"), "ToeBase": ("ball_l", "ball_r"),
            }),
        },
    ),
    "CC": (
        "Character Creator 3/4 (CC_Base_)",
        {
            "Hips": "CC_Base_Hip", "Spine": "CC_Base_Waist", "Spine1": "CC_Base_Spine01",
            "Spine2": "CC_Base_Spine02", "Neck": "CC_Base_NeckTwist01", "Head": "CC_Base_Head",
            **_sides({
                "Shoulder": ("CC_Base_L_Clavicle", "CC_Base_R_Clavicle"),
                "Arm": ("CC_Base_L_Upperarm", "CC_Base_R_Upperarm"),
                "ForeArm": ("CC_Base_L_Forearm", "CC_Base_R_Forearm"), "Hand": ("CC_Base_L_Hand", "CC_Base_R_Hand"),
                "UpLeg": ("CC_Base_L_Thigh", "CC_Base_R_Thigh"), "Leg": ("CC_Base_L_Calf", "CC_Base_R_Calf"),
                "Foot": ("CC_Base_L_Foot", "CC_Base_R_Foot"), "ToeBase": ("CC_Base_L_ToeBase", "CC_Base_R_ToeBase"),
            }),
        },
    ),
}

PRESET_ITEMS = [
    ("AUTO", "Best match", "Try the bone names, then every preset, and keep the one that maps the most segments"),
    ("NAMES", "Segment names", "Bones named <prefix><QTM segment name>; the prefix is detected from the bone ending in 'Hips'"),
] + [(key, label, f"Bone names of {label}") for key, (label, _m) in PRESETS.items()]


def find_bone(bone_names: list, target: str) -> Optional[str]:
    """Exact (case-insensitive) match, else a bone ending in ``target`` after a separator; deform
    (DEF) bones and short names win."""
    t = target.lower()
    for name in bone_names:
        if name.lower() == t:
            return name
    candidates = [
        n for n in bone_names
        if len(n) > len(t) and n.lower().endswith(t) and not n[len(n) - len(t) - 1].isalnum()
    ]
    if not candidates:
        return None
    candidates.sort(key=lambda n: (not n.upper().startswith("DEF"), len(n)))
    return candidates[0]


def mapping_from_preset(bone_names: list, segments, preset: str) -> dict:
    """{segment: bone or ''} for one preset ('NAMES' = prefix + segment name)."""
    out = {}
    if preset == "NAMES":
        prefix = retarget.detect_prefix(bone_names, segments) or ""
        for seg in segments:
            out[seg] = find_bone(bone_names, prefix + seg) or ""
        return out
    table = PRESETS[preset][1]
    for seg in segments:
        out[seg] = find_bone(bone_names, table[seg]) if seg in table else ""
        out[seg] = out[seg] or ""
    return out


def best_mapping(bone_names: list, segments, preset: str = "AUTO") -> tuple:
    """(preset used, {segment: bone}); 'AUTO' keeps the candidate that maps the most segments."""
    keys = ["NAMES"] + list(PRESETS) if preset == "AUTO" else [preset]
    best_key, best_map, best_count = keys[0], {}, -1
    for key in keys:
        m = mapping_from_preset(bone_names, segments, key)
        count = sum(1 for b in m.values() if b)
        if count > best_count:  # ties keep the earlier key (plain names first)
            best_key, best_map, best_count = key, m, count
    return best_key, best_map


def segment_names(receiver) -> list:
    """Segments of the streamed skeletons (union, stream order), or the 22 standard ones."""
    names: list = []
    for skel in receiver.skeleton_defs if receiver is not None else ():
        for seg in skel.segments:
            if seg.name not in names:
                names.append(seg.name)
    return names or list(STANDARD_SEGMENTS)


def fill_mapping(arm, segments, preset: str = "AUTO") -> tuple:
    """Write a mapping table to ``arm.data.qtm_rig`` and switch it on. Returns (preset, mapped count)."""
    rig = arm.data.qtm_rig
    used, mapping = best_mapping([b.name for b in arm.data.bones], segments, preset)
    rig.mapping.clear()
    for seg in segments:
        item = rig.mapping.add()
        item.segment = seg
        item.bone = mapping.get(seg, "")
    rig.use_mapping = True
    rig.revision += 1
    return used, sum(1 for b in mapping.values() if b)


# ---- reference pose ------------------------------------------------------------------------------

def bone_order(arm) -> list:
    order: list = []

    def visit(bone):
        order.append(bone.name)
        for child in bone.children:
            visit(child)

    for bone in arm.data.bones:
        if bone.parent is None:
            visit(bone)
    return order


def write_pose(arm, ref: dict) -> None:
    """Pose the armature so that every bone has its armature-space matrix from ``ref``."""
    bones = arm.data.bones
    for name in bone_order(arm):
        bone = bones[name]
        target = ref.get(name)
        if target is None:
            continue
        if bone.parent is None:
            parent_frame = bone.matrix_local
        else:
            parent_frame = ref.get(bone.parent.name, bone.parent.matrix_local) @ (
                bone.parent.matrix_local.inverted() @ bone.matrix_local
            )
        arm.pose.bones[name].matrix_basis = parent_frame.inverted() @ target


def read_pose(arm) -> dict:
    """Armature-space matrices of the current pose (evaluated)."""
    return {pb.name: pb.matrix.copy() for pb in arm.pose.bones}


def store_reference(arm, ref: dict) -> int:
    rig = arm.data.qtm_rig
    rig.reference.clear()
    for name, m in ref.items():
        item = rig.reference.add()
        item.bone = name
        item.matrix = matrix_to_floats(m)
    rig.revision += 1
    return len(ref)


def stored_reference(arm) -> dict:
    rig = getattr(arm.data, "qtm_rig", None)
    if rig is None:
        return {}
    return {r.bone: matrix_from_floats(r.matrix) for r in rig.reference}


def reset_pose(arm) -> None:
    for pb in arm.pose.bones:
        pb.matrix_basis = Matrix.Identity(4)
