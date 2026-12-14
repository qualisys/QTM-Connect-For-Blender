"""Headless verification of the add-on in a background Blender.

    blender --background --factory-startup <avatar.blend> --python-exit-code 1 --python tests/headless_test.py -- [options]

Options (after the "--"):
    --params FILE     QTM parameters XML (GetParameters skeleton) to use instead of QTM; with it the
                      test feeds synthetic frames built from the skeleton's own T-pose and checks the
                      retargeting math (facing, scale, pinning, local/global composition).
    --live SECONDS    connect to QTM (--host/--port) and stream for this long, rendering snapshots
    --wait SECONDS    with --live: wait up to this long for the first frame (QTM idle / playback
                      not started yet) before the measurement window starts (default 10)
    --host HOST       default 127.0.0.1
    --port PORT       default 22223
    --skeleton NAME   QTM skeleton to drive in the live test ("auto" = first tracked one, default)
    --fixture-skeleton NAME   skeleton in the parameters file for the fixture test (default Sten)
    --armature NAME   armature object (default: the first armature in the file)
    --import-fbx FILE import this FBX first (e.g. assets/QAvatar/QAvatar.fbx) and use its armature
    --prefix TEXT     bone prefix (default: blank = detected from the armature, e.g. mixamorig: or VF:)
    --expect-yaw DEG  facing yaw the fixture test expects (180 for MakeHuman rigs, 90 for the QAvatar FBX)
    --out DIR         where PNG snapshots go (default: no renders)

The .blend file is never saved. Exit code 0 = all checks passed (run Blender with
``--python-exit-code 1`` so that an unexpected exception is reported as a failure too).
"""
import argparse
import math
import os
import sys
import time
from dataclasses import replace

import bpy
from mathutils import Matrix, Quaternion, Vector

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import _package  # noqa: E402

_package.load()

import qtm_connect_for_blender as addon  # noqa: E402
from qtm_connect_for_blender import receiver as rx  # noqa: E402
from qtm_connect_for_blender import retarget, session  # noqa: E402

FAILURES = []


def check(cond, message):
    print(("  ok    " if cond else "  FAIL  ") + message)
    if not cond:
        FAILURES.append(message)


def parse_args():
    argv = sys.argv[sys.argv.index("--") + 1:] if "--" in sys.argv else []
    p = argparse.ArgumentParser()
    p.add_argument("--params")
    p.add_argument("--live", type=float, default=0.0)
    p.add_argument("--wait", type=float, default=10.0)
    p.add_argument("--host", default=rx.DEFAULT_HOST)
    p.add_argument("--port", type=int, default=rx.DEFAULT_PORT)
    p.add_argument("--skeleton", default="auto")
    p.add_argument("--fixture-skeleton", default="Sten")
    p.add_argument("--armature")
    p.add_argument("--import-fbx")
    p.add_argument("--prefix", default="")
    p.add_argument("--expect-yaw", type=float, default=180.0)
    p.add_argument("--out")
    return p.parse_args(argv)


def find_armature(name):
    if name:
        return bpy.data.objects[name]
    return next(o for o in bpy.data.objects if o.type == "ARMATURE")


def render(scene, arm, out_dir, stem, focus):
    """Render the avatar from the front-left with the Workbench engine (falls back to Cycles)."""
    if not out_dir:
        return None
    os.makedirs(out_dir, exist_ok=True)
    cam = bpy.data.objects.get("QTM_TestCamera")
    if cam is None:
        cam_data = bpy.data.cameras.new("QTM_TestCamera")
        cam = bpy.data.objects.new("QTM_TestCamera", cam_data)
        scene.collection.objects.link(cam)
    eye = focus + Vector((-2.2, -3.2, 0.9))
    cam.location = eye
    cam.rotation_mode = "QUATERNION"
    cam.rotation_quaternion = (focus - eye).to_track_quat("-Z", "Y")
    cam.data.lens = 40
    scene.camera = cam
    scene.render.resolution_x, scene.render.resolution_y = 960, 720
    scene.render.resolution_percentage = 100
    scene.render.image_settings.file_format = "PNG"
    try:
        scene.render.engine = "BLENDER_WORKBENCH"
        scene.display.shading.light = "STUDIO"
        scene.display.shading.color_type = "MATERIAL"
        scene.display.shading.show_shadows = True
    except TypeError:
        scene.render.engine = "CYCLES"
        scene.cycles.samples = 8
    path = os.path.join(out_dir, stem + ".png")
    scene.render.filepath = path
    bpy.ops.render.render(write_still=True)
    print("  rendered", path)
    return path


def label_frame(scene, text):
    """Burn a text object into the shot so the PNG says what it shows."""
    obj = bpy.data.objects.get("QTM_TestLabel")
    if obj is None:
        curve = bpy.data.curves.new("QTM_TestLabel", "FONT")
        obj = bpy.data.objects.new("QTM_TestLabel", curve)
        scene.collection.objects.link(obj)
        curve.size = 0.12
    obj.data.body = text
    return obj


def tpose_segments(skel, yaw_deg=0.0, offset=(0.0, 0.0, 0.0), global_space=True):
    """Synthetic stream data: the skeleton's own T-pose, optionally yawed about Z and moved."""
    Y = Quaternion((0.0, 0.0, 1.0), math.radians(yaw_deg))
    off = Vector(offset)
    if global_space:
        glob = retarget.tpose_global(skel)
        segs = []
        for s in skel.segments:
            pos, rot = glob[s.id]
            pos = Y @ pos + off
            rot = Y @ rot
            segs.append((s.id, (pos.x * 1000, pos.y * 1000, pos.z * 1000), (rot.x, rot.y, rot.z, rot.w)))
        return tuple(segs)
    segs = []
    for s in skel.segments:
        pos = Vector(s.t_pos)
        rot = retarget.qtm_quaternion(s.t_rot)
        if s.parent_id == 0:  # the root is global: yaw + move it
            pos = Y @ pos + off * 1000
            rot = Y @ rot
        segs.append((s.id, (pos.x, pos.y, pos.z), (rot.x, rot.y, rot.z, rot.w)))
    return tuple(segs)


def bone_world(arm, name):
    pb = arm.pose.bones[name]
    m = arm.matrix_world @ pb.matrix
    return m.to_translation(), m.to_quaternion()


def quat_angle(a, b):
    d = abs(a.normalized().dot(b.normalized()))
    return math.degrees(2 * math.acos(min(1.0, d)))


def test_fixture(args, scene, arm):
    print(f"\n== fixture test: {args.params} -> {arm.name}")
    with open(args.params, "rb") as f:
        skeletons, _bodies = rx.parse_parameters(f.read())
    skel = next((s for s in skeletons if s.name == args.fixture_skeleton), None)
    check(skel is not None, f"skeleton '{args.fixture_skeleton}' in the parameters ({[s.name for s in skeletons]})")
    if skel is None:
        return
    check(len(skel.segments) == 22, f"{len(skel.segments)} segments parsed")
    tpose = retarget.tpose_global(skel)
    hips = skel.segment("Hips")
    if skel.name == "Sten":  # value recorded from QTM for the shipped fixture
        check(abs(tpose[hips.id][0].z - 0.9725) < 1e-3, f"T-pose hips height {tpose[hips.id][0].z:.4f} m")
    subject_hips_z = tpose[hips.id][0].z

    settings = retarget.BindSettings(bone_prefix=args.prefix)
    binding = retarget.SkeletonBinding(arm, skel, settings, Matrix.Identity(4), 0)
    print("  binding:", binding.status, "|", binding.warning)
    check(binding.valid, "binding valid")
    check(binding.mapped == 22, f"{binding.mapped}/22 segments mapped (unmapped: {binding.unmapped_segments})")
    yaw_error = abs(((binding.yaw_deg - args.expect_yaw + 180.0) % 360.0) - 180.0)
    check(yaw_error < 1.0, f"facing yaw {binding.yaw_deg:.1f} deg (expected {args.expect_yaw:.0f}), prefix '{binding.prefix_used}'")
    expected_scale = subject_hips_z / binding.avatar_hips_height
    check(abs(binding.scale - expected_scale) < 1e-3, f"scale {binding.scale:.4f} = hips {subject_hips_z:.4f} / {binding.avatar_hips_height:.4f}")

    # Reference pose in world space (the armature object may be rotated/scaled, e.g. an FBX import).
    # Rotations come from the reference pose; non-pinned joints keep the rig's own proportions, so
    # their positions follow the reference pose's bone directions with the rest-pose bone lengths -
    # which is exactly the reference pose's joint positions.
    print("  reference:", binding.reference_source)
    rest_rot = {b: (arm.matrix_world @ binding.ref[b]).to_3x3().normalized().to_quaternion() for b in binding.chain}
    rest_head = {b: (arm.matrix_world @ binding.ref[b]).to_translation() for b in binding.chain}

    def expect_pose(yaw_deg, offset, label):
        Y = Quaternion((0.0, 0.0, 1.0), math.radians(yaw_deg))
        Yinv = Quaternion((0.0, 0.0, 1.0), math.radians(-binding.yaw_deg))
        hips_bone = binding.root_bone
        ok_rot, ok_pos, worst_rot, worst_pos = True, True, 0.0, 0.0
        hips_pos, _ = bone_world(arm, hips_bone)
        want_hips = Y @ tpose[hips.id][0] + Vector(offset)
        err = (hips_pos - want_hips).length
        check(err < 1e-3, f"{label}: hips at {tuple(round(v, 3) for v in hips_pos)} (expected {tuple(round(v, 3) for v in want_hips)})")
        for sid, bone in binding.bone_of_seg.items():
            pos, rot = bone_world(arm, bone)
            want_rot = Y @ Yinv @ rest_rot[bone]
            a = quat_angle(rot, want_rot)
            worst_rot = max(worst_rot, a)
            if a > 0.5:
                ok_rot = False
            # non-pinned bones keep the avatar's proportions, scaled and rotated about the hips
            want_pos = want_hips + (Y @ Yinv) @ ((rest_head[bone] - rest_head[hips_bone]) * binding.scale)
            d = (pos - want_pos).length
            worst_pos = max(worst_pos, d)
            if d > 2e-3:
                ok_pos = False
        check(ok_rot, f"{label}: every mapped bone rotated by the facing yaw ({worst_rot:.2f} deg worst)")
        check(ok_pos, f"{label}: bone heads = scaled rest shape about the hips ({worst_pos * 1000:.1f} mm worst)")
        # informative: how far the avatar's joints are from the subject's T-pose joints
        far = []
        for sid, bone in binding.bone_of_seg.items():
            pos, _ = bone_world(arm, bone)
            far.append(((pos - (Y @ tpose[sid][0] + Vector(offset))).length, binding.name_of_seg[sid]))
        far.sort(reverse=True)
        print("  joint offsets avatar vs subject (mm): " + ", ".join(f"{n} {d * 1000:.0f}" for d, n in far[:5]))

    # 1. the T-pose itself, streamed as global transforms
    ok = binding.apply(tpose_segments(skel, 0.0, (0, 0, 0), True))
    check(ok, "apply(T-pose, global)")
    bpy.context.view_layer.update()
    expect_pose(0.0, (0, 0, 0), "T-pose global")
    label_frame(scene, f"fixture T-pose  scale x{binding.scale:.3f}  yaw {binding.yaw_deg:.0f}")
    render(scene, arm, args.out, "fixture_tpose", tpose[hips.id][0])

    # 2. the same T-pose, parent-relative, composed by the add-on
    binding_local = retarget.SkeletonBinding(arm, skel, retarget.BindSettings(bone_prefix=args.prefix, skeleton_global=False), Matrix.Identity(4), 0)
    ok = binding_local.apply(tpose_segments(skel, 0.0, (0, 0, 0), False))
    check(ok, "apply(T-pose, local)")
    bpy.context.view_layer.update()
    expect_pose(0.0, (0, 0, 0), "T-pose local")

    # 3. subject turned 90 deg and moved to (1, 2, 0)
    ok = binding.apply(tpose_segments(skel, 90.0, (1.0, 2.0, 0.0), True))
    check(ok, "apply(T-pose yawed 90 deg, moved)")
    bpy.context.view_layer.update()
    expect_pose(90.0, (1.0, 2.0, 0.0), "yaw 90 + offset")
    label_frame(scene, "fixture T-pose yawed 90 deg, moved to (1, 2, 0)")
    render(scene, arm, args.out, "fixture_yaw90", Vector((1.0, 2.0, 0.0)) + Quaternion((0, 0, 1), math.radians(90)) @ tpose[hips.id][0])

    # 4. pin all joints: heads must land on the subject's joints exactly
    binding_all = retarget.SkeletonBinding(arm, skel, retarget.BindSettings(bone_prefix=args.prefix, pinning="ALL"), Matrix.Identity(4), 0)
    ok = binding_all.apply(tpose_segments(skel, 0.0, (0, 0, 0), True))
    check(ok, "apply(T-pose, pin ALL)")
    bpy.context.view_layer.update()
    worst = 0.0
    for sid, bone in binding_all.bone_of_seg.items():
        if bone in binding_all.pinned:
            pos, _ = bone_world(arm, bone)
            worst = max(worst, (pos - tpose[sid][0]).length)
    check(worst < 1e-3, f"pin ALL: every pinned bone head on its segment ({worst * 1000:.2f} mm worst)")

    # 5. untracked skeleton and NaN segments are ignored
    check(binding.apply(()) is False, "empty segment list -> no apply")
    nan_segs = list(tpose_segments(skel, 0.0, (0, 0, 0), True))
    sid0, pos0, rot0 = nan_segs[0]
    nan_segs[0] = (sid0, (float("nan"),) * 3, rot0)
    check(binding.apply(tuple(nan_segs)) is False, "NaN root segment -> no apply")

    binding.reset()
    bpy.context.view_layer.update()
    test_calibration(args, arm, skel)


def turned(skel, q):
    """The definition with its whole default pose (and Transform) turned by ``q`` about the QTM origin."""
    segs = []
    for s in skel.segments:
        if s.parent_id == 0:
            pos = q @ Vector(s.t_pos)
            rot = q @ retarget.qtm_quaternion(s.t_rot)
            t_pos, t_rot = tuple(pos), (rot.x, rot.y, rot.z, rot.w)
            s = replace(s, t_pos=t_pos, t_rot=t_rot, fit_pos=t_pos, fit_rot=t_rot)
        segs.append(s)
    return rx.SkeletonDef(skel.name, skel.scale, tuple(segs))


def zero_pose(skel, keep_transform=True):
    """The QTM Mixamo factory's zero pose as DefaultTransform: no rotations, every bone along its
    parent's +Y with its real length, the root where it was. The real pose stays as Transform."""
    segs = []
    for s in skel.segments:
        pos = s.t_pos if s.parent_id == 0 else (0.0, Vector(s.t_pos).length, 0.0)
        fit_pos, fit_rot = (s.t_pos, s.t_rot) if keep_transform else (None, None)
        segs.append(replace(s, t_pos=tuple(pos), t_rot=(0.0, 0.0, 0.0, 1.0), fit_pos=fit_pos, fit_rot=fit_rot))
    return rx.SkeletonDef(skel.name, skel.scale, tuple(segs))


def test_calibration(args, arm, skel):
    """Calibration pose: an upright definition is used as it is; a Y-up one is levelled, a zero-pose one
    falls back to its Transform, a captured T-pose replaces both. Each must pose the avatar exactly as
    the upright definition does."""
    print("\n== calibration pose")
    S = retarget.BindSettings(bone_prefix=args.prefix)
    I4 = Matrix.Identity(4)
    check(all(s.fit_pos is not None for s in skel.segments), "parser keeps <Transform> next to <DefaultTransform>")
    base = retarget.SkeletonBinding(arm, skel, S, I4, 0)
    cal = base.calibration
    check(cal.source == "DefaultTransform" and cal.checked and not cal.problems, f"upright definition: calibration {cal.source}")
    frames = tpose_segments(skel, 30.0, (0.5, -0.3, 0.0), True)  # the subject standing in T-pose, turned and moved

    def posed(binding):
        binding.apply(frames)
        bpy.context.view_layer.update()
        return {bone: bone_world(arm, bone) for bone in binding.bone_of_seg.values()}

    want = posed(base)

    def same_as_upright(binding, label):
        got = posed(binding)
        rot = max(quat_angle(got[b][1], want[b][1]) for b in want)
        pos = max((got[b][0] - want[b][0]).length for b in want)
        check(rot < 0.5 and pos < 2e-3, f"{label}: avatar posed as with the upright definition ({rot:.2f} deg, {pos * 1000:.1f} mm worst)")
        check(abs(binding.scale - base.scale) < 1e-3, f"{label}: scale x{binding.scale:.4f} (upright x{base.scale:.4f})")
        check(not binding.warning, f"{label}: no warning ({binding.warning or '-'})")

    # (a) a definition authored Y-up (seen in a customer's Mixamo setup): the default pose lies along +Y
    yup = turned(skel, Quaternion((1.0, 0.0, 0.0), math.radians(-90.0)))
    b = retarget.SkeletonBinding(arm, yup, S, I4, 0)
    check(b.valid and b.calibration.source == "DefaultTransform levelled from +Y", f"Y-up definition: calibration {b.calibration.source}")
    same_as_upright(b, "Y-up definition")

    # (b) the factory zero pose (stick figure along +Y) with the fitted pose as Transform
    b = retarget.SkeletonBinding(arm, zero_pose(skel), S, I4, 0)
    check(b.valid and b.calibration.source == "Transform", f"zero-pose definition: calibration {b.calibration.source}")
    same_as_upright(b, "zero-pose definition")

    # (c) the zero pose without a Transform: nothing stands, so the binding warns
    bare = zero_pose(skel, keep_transform=False)
    b = retarget.SkeletonBinding(arm, bare, S, I4, 0)
    check(b.calibration.problems and "no standing T-pose" in b.warning, f"zero pose, no Transform: warns ({b.warning[:90]}...)")

    # (d) a T-pose captured from the stream replaces the definition's pose
    pose, why = retarget.capture_pose(bare, frames, True, "test capture")
    check(pose is not None, f"capture from a T-pose frame ({why or 'captured'})")
    if pose is not None:
        b = retarget.SkeletonBinding(arm, bare, S, I4, 0, captured=pose)
        check(b.calibration.source == "captured T-pose (test capture)", f"captured: calibration {b.calibration.source}")
        same_as_upright(b, "captured T-pose")
        check(not b.is_current(arm, bare, S, I4, 0, None), "dropping the captured pose rebinds")
    pose, why = retarget.capture_pose(bare, tpose_segments(bare, 0.0, (0, 0, 0), True), True, "stick")
    check(pose is None and "not standing in a T-pose" in why, f"capture refuses a stick figure ({why})")
    nan_frames = list(frames)
    nan_frames[3] = (nan_frames[3][0], (float("nan"),) * 3, nan_frames[3][2])
    pose, why = retarget.capture_pose(bare, tuple(nan_frames), True, "partial")
    check(pose is None and "not tracked" in why, f"capture refuses an untracked segment ({why})")

    # (e) silent failures that now warn: hips at floor level, an action on the armature
    root = skel.root()
    low = rx.SkeletonDef(skel.name, skel.scale, tuple(
        replace(s, t_pos=(s.t_pos[0], s.t_pos[1], 0.0), fit_pos=None, fit_rot=None) if s.id == root.id else s
        for s in skel.segments
    ))
    b = retarget.SkeletonBinding(arm, low, S, I4, 0)
    check(abs(b.scale - 1.0) < 1e-9 and "scaling to the subject skipped" in b.warning, f"hips at the floor: scale x{b.scale:.3f}, warns")
    action = bpy.data.actions.new("qtm_test_action")
    if arm.animation_data is None:
        arm.animation_data_create()
    arm.animation_data.action = action
    b = retarget.SkeletonBinding(arm, skel, S, I4, 0)
    check("action 'qtm_test_action' overrides the stream" in b.warning, "assigned action: warns")
    arm.animation_data.action = None
    bpy.data.actions.remove(action)
    base.reset()
    bpy.context.view_layer.update()


def test_live(args, scene, arm):
    print(f"\n== live test: {args.host}:{args.port} skeleton '{args.skeleton}' -> {arm.name} for {args.live:.0f} s")
    st = scene.qtm_receiver
    st.host, st.port = args.host, args.port
    st.bone_prefix = args.prefix
    target = st.targets.add()
    target.skeleton_name = "" if args.skeleton == "auto" else args.skeleton
    target.armature = arm
    session.connect(scene)
    # Wait for the first frame (QTM may be idle or between playback loops), then measure.
    wait_deadline = time.time() + args.wait
    last_report = 0.0
    while session.receiver.frames_received == 0 and time.time() < wait_deadline:
        interval = session._tick()
        if interval is None:
            break
        if time.time() - last_report > 30.0:
            last_report = time.time()
            print(f"  {time.strftime('%H:%M:%S')} waiting for frames: {session.receiver.state} {session.receiver.error}")
        time.sleep(interval)
    if args.skeleton == "auto":  # drive the first skeleton QTM is actually tracking
        frame = session.receiver.latest()
        if frame is not None:
            for skel, segments in zip(session.receiver.skeleton_defs, frame.skeletons):
                if segments:
                    target.skeleton_name = skel.name
                    print(f"  auto-selected tracked skeleton '{skel.name}' of {[s.name for s in session.receiver.skeleton_defs]}")
                    break
    deadline = time.time() + args.live
    applied, snapshots, last_snapshot = 0, [], 0.0
    tracked_frames = 0
    hips_bone = None
    positions = []
    while time.time() < deadline:
        interval = session._tick()
        if interval is None:
            print("  timer stopped:", session.receiver.state, session.receiver.error)
            break
        time.sleep(interval)
        binding = next(iter(session.bindings.values()), None)
        if binding is not None and binding.valid and binding.tracked:
            tracked_frames += 1
            hips_bone = binding.root_bone
            if tracked_frames % 10 == 0:  # pose matrices are only current after an evaluation
                bpy.context.view_layer.update()
                pos, _ = bone_world(arm, hips_bone)
                positions.append(pos.copy())
            if args.out and time.time() - last_snapshot > max(1.0, args.live / 4):
                last_snapshot = time.time()
                frame = session.receiver.latest()
                bpy.context.view_layer.update()
                focus, _ = bone_world(arm, hips_bone)
                label_frame(scene, f"live QTM frame {frame.number}  {target.skeleton_name} -> {arm.name}  {session.receiver.rate_hz:.0f} Hz")
                snapshots.append(render(scene, arm, args.out, f"live_{len(snapshots):02d}_frame{frame.number}", focus))
    r = session.receiver
    print(f"  state {r.state}, {r.frames_received} frames received, {r.rate_hz:.1f} Hz, error '{r.error}'")
    print("  statuses:", dict(session.target_status))
    for line in r.log:
        print("   ", line)
    check(r.frames_received > 0, "frames received from QTM")
    check(tracked_frames > 0, f"skeleton tracked and applied in {tracked_frames} ticks")
    if positions:
        travel = sum((b - a).length for a, b in zip(positions, positions[1:]))
        print(f"  hips moved {travel:.2f} m in total over the run; first {tuple(round(v, 2) for v in positions[0])}, last {tuple(round(v, 2) for v in positions[-1])}")
        check(travel > 0.01, "the armature follows the stream (hips moved)")
    session.disconnect()


def main():
    args = parse_args()
    addon.register()
    scene = bpy.context.scene
    if args.import_fbx:
        imported = _package.import_fbx(args.import_fbx)
        check(bool(imported), f"armature imported from {args.import_fbx}")
        if imported and not args.armature:
            args.armature = imported[0].name
    arm = find_armature(args.armature)
    print("armature:", arm.name, "bones:", len(arm.data.bones), "file:", bpy.data.filepath)
    if args.params:
        test_fixture(args, scene, arm)
    if args.live > 0:
        test_live(args, scene, arm)
    addon.unregister()
    print("\n== result:", "PASS" if not FAILURES else f"{len(FAILURES)} FAILURE(S)")
    for f in FAILURES:
        print("  -", f)
    sys.exit(0 if not FAILURES else 1)


main()
