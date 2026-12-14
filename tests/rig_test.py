"""Rig-setup tests in a background Blender: reference pose (limb alignment, stored pose, pose
round trip) and the bone-mapping table. Needs an A-pose rig (the MakeHuman family) and the
recorded QTM parameters.

    blender --background --factory-startup --python-exit-code 1 --python tests/rig_test.py -- \
        --import-fbx tests/fixtures/mh_apose_rig.fbx --params tests/fixtures/qtm_parameters_sten.xml --skeleton Jo

The .blend file is never saved. Exit code 0 = all checks passed.
"""
import argparse
import math
import os
import sys

import bpy
from mathutils import Matrix, Quaternion, Vector

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import _package  # noqa: E402

_package.load()

import qtm_connect_for_blender as addon  # noqa: E402
from qtm_connect_for_blender import receiver as rx  # noqa: E402
from qtm_connect_for_blender import retarget, rigsetup  # noqa: E402

FAILURES = []


def check(cond, message):
    print(("  ok    " if cond else "  FAIL  ") + message)
    if not cond:
        FAILURES.append(message)


def parse_args():
    argv = sys.argv[sys.argv.index("--") + 1:] if "--" in sys.argv else []
    p = argparse.ArgumentParser()
    p.add_argument("--params", required=True)
    p.add_argument("--armature", default="MH_F_S.rig")
    p.add_argument("--import-fbx", help="import this FBX first and use its armature")
    p.add_argument("--skeleton", default="Jo")
    return p.parse_args(argv)


def tpose_segments(skel, yaw_deg=0.0, offset=(0.0, 0.0, 0.0)):
    Y = Quaternion((0.0, 0.0, 1.0), math.radians(yaw_deg))
    glob = retarget.tpose_global(skel)
    segs = []
    for s in skel.segments:
        pos, rot = glob[s.id]
        pos = Y @ pos + Vector(offset)
        rot = Y @ rot
        segs.append((s.id, (pos.x * 1000, pos.y * 1000, pos.z * 1000), (rot.x, rot.y, rot.z, rot.w)))
    return tuple(segs)


def head_world(arm, bone):
    return (arm.matrix_world @ arm.pose.bones[bone].matrix).to_translation()


def limb_errors(arm, binding, skel, yaw_deg=0.0):
    """Angle between each limb bone (joint to next joint, world) and the subject's segment."""
    glob = retarget.tpose_global(skel)
    pos = {s.name: glob[s.id][0] for s in skel.segments}
    Y = Quaternion((0, 0, 1), math.radians(yaw_deg))
    bone_of = {binding.name_of_seg[sid]: b for sid, b in binding.bone_of_seg.items()}
    out = {}
    for chain in retarget.LIMB_CHAINS:
        for a, b in zip(chain, chain[1:]):
            d_avatar = head_world(arm, bone_of[b]) - head_world(arm, bone_of[a])
            d_subject = Y @ (pos[b] - pos[a])
            out[a] = math.degrees(d_avatar.angle(d_subject))
    return out


def main():
    args = parse_args()
    addon.register()
    with open(args.params, "rb") as f:
        skeletons, _ = rx.parse_parameters(f.read())
    skel = next(s for s in skeletons if s.name == args.skeleton)
    if args.import_fbx:
        imported = _package.import_fbx(args.import_fbx)
        arm = imported[0]
        print("imported", args.import_fbx, "->", arm.name)
    else:
        arm = bpy.data.objects[args.armature]
    I4 = Matrix.Identity(4)
    S = retarget.BindSettings()

    print(f"\n== reference pose: {skel.name} -> {arm.name}")
    raw = retarget.SkeletonBinding(arm, skel, S, I4, 0, retarget.RigConfig(align_limbs=False))
    raw.apply(tpose_segments(skel))
    bpy.context.view_layer.update()
    err_raw = limb_errors(arm, raw, skel)
    print("  rest pose as reference, limb errors (deg):", {k: round(v, 1) for k, v in err_raw.items()})
    check(max(err_raw.values()) > 20.0, f"the rig's rest pose is not a T-pose (worst {max(err_raw.values()):.1f} deg) - test is meaningful")

    auto = retarget.SkeletonBinding(arm, skel, S, I4, 0, retarget.RigConfig())
    print("  binding:", auto.status, "|", auto.warning)
    check(auto.valid and auto.reference_source.startswith("limbs aligned"), f"automatic reference: {auto.reference_source}")
    for yaw, off in ((0.0, (0, 0, 0)), (90.0, (1.0, 2.0, 0.0))):
        auto.apply(tpose_segments(skel, yaw, off))
        bpy.context.view_layer.update()
        err = limb_errors(arm, auto, skel, yaw)
        check(max(err.values()) < 0.5, f"subject T-pose yaw {yaw:.0f}: every limb bone along the subject's segment ({max(err.values()):.2f} deg worst)")
    # feet stay flat: foot bone tilt unchanged from the rest pose (rotation about up only)
    for foot in ("LeftFoot", "RightFoot"):
        bone = auto.bone_of_seg[skel.segment(foot).id]
        r_rest = auto.rest[bone].to_3x3().normalized().to_quaternion()
        r_ref = auto.ref[bone].to_3x3().normalized().to_quaternion()
        d = r_ref @ r_rest.inverted()
        axis_tilt = 0.0 if d.angle < 1e-6 else math.degrees(Vector(d.axis).angle(Vector((0, 0, 1))))
        tilt = min(axis_tilt, 180 - axis_tilt) if d.angle > math.radians(0.2) else 0.0
        check(tilt < 1.0, f"{foot} only turned about the vertical (axis {tilt:.2f} deg off up, turn {math.degrees(d.angle):.1f} deg)")
    hips_err = auto.scale - auto.subject_hips_height / auto.avatar_hips_height
    check(abs(hips_err) < 1e-6, f"scale x{auto.scale:.4f} from the reference pose's hips height {auto.avatar_hips_height:.4f} m")

    print("\n== pose round trip (Show / edit, then Store)")
    rigsetup.write_pose(arm, auto.ref)
    bpy.context.view_layer.update()
    back = rigsetup.read_pose(arm)
    worst = max((back[b].to_translation() - auto.ref[b].to_translation()).length for b in auto.ref)
    worst_r = max(
        math.degrees(back[b].to_3x3().normalized().to_quaternion().rotation_difference(auto.ref[b].to_3x3().normalized().to_quaternion()).angle)
        for b in auto.ref
    )
    check(worst < 1e-4 and worst_r < 0.01, f"write_pose/read_pose reproduce the reference ({worst * 1000:.4f} mm, {worst_r:.4f} deg worst)")

    n = rigsetup.store_reference(arm, back)
    stored = retarget.SkeletonBinding(arm, skel, S, I4, 0)  # reads the stored pose from the armature
    check(stored.reference_source.startswith("stored"), f"stored pose used: {stored.reference_source} ({n} bones written)")
    worst_off = max(math.degrees(stored.offset[s].rotation_difference(auto.offset[s]).angle) for s in auto.offset)
    check(worst_off < 0.01, f"stored automatic pose gives the same offsets ({worst_off:.4f} deg worst)")

    # an edited reference: the left arm raised 10 deg about the body's forward axis
    la = auto.bone_of_seg[skel.segment("LeftArm").id]
    fwd = retarget.facing({s.name: (arm.matrix_world.inverted() @ (arm.matrix_world @ auto.ref[auto.bone_of_seg[s.id]]).to_translation()) for s in skel.segments if s.id in auto.bone_of_seg})
    edited = {b: m.copy() for b, m in back.items()}
    retarget._rotate_subtree(edited, auto.children, la, edited[la].to_translation(), Quaternion(fwd, math.radians(10.0)))
    rigsetup.store_reference(arm, edited)
    ed = retarget.SkeletonBinding(arm, skel, S, I4, 0)
    ed.apply(tpose_segments(skel))
    bpy.context.view_layer.update()
    err = limb_errors(arm, ed, skel)
    check(abs(err["LeftArm"] - 10.0) < 0.5 and err["RightArm"] < 0.5,
          f"edited reference replayed: left arm {err['LeftArm']:.2f} deg off the subject (10 expected), right {err['RightArm']:.2f}")
    arm.data.qtm_rig.reference.clear()
    rigsetup.reset_pose(arm)

    print("\n== bone mapping table")
    reverse = rigsetup.PRESETS["UE4"][1]
    copy = arm.copy()
    copy.data = arm.data.copy()
    copy.name = "RenamedRig"
    bpy.context.scene.collection.objects.link(copy)
    for seg, ue in reverse.items():
        copy.data.bones["mixamorig:" + seg].name = ue
    copy.data.qtm_rig.mapping.clear()
    copy.data.qtm_rig.use_mapping = False
    S1 = retarget.BindSettings(scale_to_subject=False)
    plain = retarget.SkeletonBinding(copy, skel, S1, I4, 0)
    check(not plain.valid and "Rig setup" in plain.status, f"renamed rig without a table: '{plain.status}'")
    used, count = rigsetup.fill_mapping(copy, [s.name for s in skel.segments], "AUTO")
    check(used == "UE4" and count == 22, f"best preset {used}, {count}/22 segments mapped")
    mapped = retarget.SkeletonBinding(copy, skel, S1, I4, 0)
    original = retarget.SkeletonBinding(arm, skel, S1, I4, 0)
    check(mapped.valid and mapped.mapped == 22 and "mapping table" in mapped.status, f"binding through the table: {mapped.status}")
    segs = tpose_segments(skel, 37.0, (0.4, -0.3, 0.0))
    mapped.apply(segs)
    original.apply(segs)
    bpy.context.view_layer.update()
    worst_r, worst_p = 0.0, 0.0
    for sid, bone in original.bone_of_seg.items():
        a = copy.matrix_world @ copy.pose.bones[mapped.bone_of_seg[sid]].matrix
        b = arm.matrix_world @ arm.pose.bones[bone].matrix
        worst_r = max(worst_r, math.degrees(a.to_quaternion().rotation_difference(b.to_quaternion()).angle))
        worst_p = max(worst_p, (a.to_translation() - b.to_translation()).length)
    check(worst_r < 0.01 and worst_p < 1e-4, f"renamed rig poses like the original ({worst_r:.4f} deg, {worst_p * 1000:.4f} mm worst)")

    copy.data.qtm_rig.mapping[[m.segment for m in copy.data.qtm_rig.mapping].index("LeftHand")].bone = ""
    partial = retarget.SkeletonBinding(copy, skel, S1, I4, 0)
    check(partial.valid and partial.mapped == 21 and "LeftHand" in partial.unmapped_segments, "an empty row leaves that segment undriven")
    key_before = retarget.rig_revision(copy)
    copy.data.qtm_rig.mapping[0].bone = copy.data.qtm_rig.mapping[0].bone  # an edit through RNA bumps the revision
    check(retarget.rig_revision(copy) != key_before, "editing a row changes the binding key (rebind on the next frame)")

    pb = copy.pose.bones["upperarm_l"]
    pb.constraints.new("COPY_ROTATION")
    warned = retarget.SkeletonBinding(copy, skel, S1, I4, 0)
    check("constraints" in warned.warning, f"constraint warning: '{warned.warning}'")

    addon.unregister()
    print("\n== result:", "PASS" if not FAILURES else f"{len(FAILURES)} FAILURE(S)")
    for f in FAILURES:
        print("  -", f)
    sys.exit(0 if not FAILURES else 1)


main()
