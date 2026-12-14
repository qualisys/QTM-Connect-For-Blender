"""Record live QTM motion onto rigs and render the tutorial videos and stills (background Blender).

    blender --background --factory-startup <scene with two MakeHuman rigs>.blend --python-exit-code 1 \
        --python tools/media/record_and_render.py -- --out DIR \
        --qavatar assets/QAvatar/QAvatar.fbx [--seconds 15] [--fps 30] [--res 1920x1080] [--engine auto]

Streams from QTM (file playback is fine), applies the frames through the add-on exactly as the
timer does, keeps every driven bone's matrix per frame, then bakes those into keyframes and
renders. Never saves the .blend it was started with.
"""
import argparse
import glob
import json
import math
import os
import sys
import time

import bpy
from mathutils import Euler, Vector


def parse():
    argv = sys.argv[sys.argv.index("--") + 1:] if "--" in sys.argv else []
    p = argparse.ArgumentParser()
    p.add_argument("--out", required=True)
    p.add_argument("--repo", default=os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))),
                   help="repository root (the extension); default: two folders up from this script")
    p.add_argument("--qavatar", required=True, help="QAvatar.fbx")
    p.add_argument("--host", default="127.0.0.1")
    p.add_argument("--port", type=int, default=22223)
    p.add_argument("--wait", type=float, default=30.0)
    p.add_argument("--seconds", type=float, default=15.0)
    p.add_argument("--fps", type=int, default=30)
    p.add_argument("--res", default="1920x1080")
    p.add_argument("--engine", default="auto", choices=("auto", "eevee", "workbench"))
    p.add_argument("--jo", default="MH_F_S.rig")
    p.add_argument("--eli", default="MH_M_M.rig")
    p.add_argument("--skip-videos", action="store_true")
    return p.parse_args(argv)


ARGS = parse()
OUT = ARGS.out
os.makedirs(OUT, exist_ok=True)
LOG = open(os.path.join(OUT, "record_and_render.log"), "w", encoding="utf-8")


def log(*parts):
    line = time.strftime("%H:%M:%S ") + " ".join(str(p) for p in parts)
    print(line, flush=True)
    LOG.write(line + "\n")
    LOG.flush()


def fail(*parts):
    log("FAIL:", *parts)
    sys.exit(1)


sys.path.insert(0, os.path.join(ARGS.repo, "tests"))
import _package  # noqa: E402

addon = _package.load()

addon.register()
from qtm_connect_for_blender import retarget, rigsetup, session  # noqa: E402

scene = bpy.context.scene
st = scene.qtm_receiver
st.host, st.port = ARGS.host, ARGS.port
width, height = (int(v) for v in ARGS.res.lower().split("x"))

# ---- QAvatar ---------------------------------------------------------------------------------
before = set(bpy.data.objects)
try:
    bpy.ops.wm.fbx_import(filepath=ARGS.qavatar)
except AttributeError:
    bpy.ops.import_scene.fbx(filepath=ARGS.qavatar)
new_objs = [o for o in bpy.data.objects if o not in before]
qarm = next(o for o in new_objs if o.type == "ARMATURE")
qarm.name = "QAvatar.rig"
for o in new_objs:
    if o.type == "MESH":
        o.name = "QAvatar"
log("QAvatar imported:", [(o.name, o.type) for o in new_objs])

# ---- targets ---------------------------------------------------------------------------------
TARGETS = [("Jo", ARGS.jo), ("Eli", ARGS.eli), ("Eli", "QAvatar.rig")]
for skel, arm_name in TARGETS:
    if arm_name not in bpy.data.objects:
        fail("no armature", arm_name)
    t = st.targets.add()
    t.skeleton_name = skel
    t.armature = bpy.data.objects[arm_name]
arms = {name: bpy.data.objects[name] for _, name in TARGETS}


def meshes_of(arm):
    return [o for o in scene.objects if o.type == "MESH" and (o.parent == arm or any(m.type == "ARMATURE" and m.object == arm for m in o.modifiers))]


for name, arm in arms.items():
    for m in meshes_of(arm):
        mats = [(s.material.name if s.material else None, s.material.use_nodes if s.material else None) for s in m.material_slots]
        log(f"{name}: mesh {m.name} ({len(m.data.vertices)} verts) materials {mats} hidden={m.hide_get()}")

# ---- connect -------------------------------------------------------------------------------------
session.connect(scene)
deadline = time.time() + ARGS.wait
while session.receiver.frames_received == 0 and time.time() < deadline:
    session._tick()
    time.sleep(0.05)
if session.receiver.frames_received == 0:
    fail("no frames from QTM:", session.receiver.state, session.receiver.error)
log("streaming from", ARGS.host, ARGS.port, "skeletons", [s.name for s in session.receiver.definitions[1]])

statuses = {}
for _ in range(200):
    session._tick()
    statuses = dict(session.target_status)
    if len(statuses) == len(TARGETS) and all("live" in s for s in statuses.values()):
        break
    time.sleep(0.05)
log("target statuses:", statuses)
for b in session.bindings.values():
    log(f"binding {b.skel.name} -> {b.armature_name}: {b.status}" + (f" | {b.warning}" if b.warning else ""))
if not all("live" in s for s in statuses.values()):
    fail("not every target is live:", statuses)
bind = {b.armature_name: b for b in session.bindings.values()}

# ---- capture ---------------------------------------------------------------------------------
n = int(round(ARGS.seconds * ARGS.fps))
period = 1.0 / ARGS.fps
recs = {name: [] for name in arms}
hips_world = {name: [] for name in arms}
saved_frames = {}
t0 = time.perf_counter()
for i in range(n):
    target_t = t0 + i * period
    while True:
        now = time.perf_counter()
        if now >= target_t:
            break
        time.sleep(min(0.002, target_t - now))
    session._tick()
    frame = session.receiver.latest()
    for name, arm in arms.items():
        b = bind[name]
        recs[name].append({bone: arm.pose.bones[bone].matrix_basis.copy() for bone in b.chain})
        idx = session.receiver.skeleton_index(b.skel.name)
        segs = frame.skeletons[idx] if frame is not None and idx is not None and idx < len(frame.skeletons) else ()
        for sid, pos, _rot in segs:
            if sid == b.root_id:
                hips_world[name].append(retarget.qtm_position(pos))
                break
    if i in (n // 3, n // 2, (2 * n) // 3):
        saved_frames[i] = frame
    if i % ARGS.fps == 0:
        log(f"captured {i}/{n}  qtm {session.receiver.rate_hz:.0f} Hz  frame {frame.number if frame else None}  {dict(session.target_status)}")
wall = time.perf_counter() - t0
log(f"capture done: {n} frames in {wall:.1f} s")
session.disconnect()

# ---- scene dressing --------------------------------------------------------------------------
all_hips = [p for pts in hips_world.values() for p in pts]
if not all_hips:
    fail("no hips positions captured")
cx = (min(p.x for p in all_hips) + max(p.x for p in all_hips)) / 2
cy = (min(p.y for p in all_hips) + max(p.y for p in all_hips)) / 2
radius = max(max(abs(p.x - cx), abs(p.y - cy)) for p in all_hips)
log(f"subjects centre ({cx:.2f}, {cy:.2f}), radius {radius:.2f} m")

keep = set()
for arm in arms.values():
    keep.add(arm)
    keep.update(meshes_of(arm))
for o in scene.objects:
    o.hide_render = o not in keep


def new_material(name, color, roughness):
    mat = bpy.data.materials.new(name)
    mat.use_nodes = True
    bsdf = next(nd for nd in mat.node_tree.nodes if nd.type == "BSDF_PRINCIPLED")
    bsdf.inputs["Base Color"].default_value = (*color, 1.0)
    bsdf.inputs["Roughness"].default_value = roughness
    mat.diffuse_color = (*color, 1.0)
    return mat


def floor_material():
    """Two close greys in 1 m tiles: enough to read motion over the floor, quiet enough not to compete."""
    mat = bpy.data.materials.new("TutorialFloor")
    mat.use_nodes = True
    nodes = mat.node_tree.nodes
    bsdf = next(nd for nd in nodes if nd.type == "BSDF_PRINCIPLED")
    checker = nodes.new("ShaderNodeTexChecker")
    checker.inputs["Scale"].default_value = 18.0  # generated coords span the 18 m plane once
    checker.inputs["Color1"].default_value = (0.20, 0.22, 0.26, 1.0)
    checker.inputs["Color2"].default_value = (0.25, 0.27, 0.31, 1.0)
    mat.node_tree.links.new(checker.outputs["Color"], bsdf.inputs["Base Color"])
    bsdf.inputs["Roughness"].default_value = 0.75
    mat.diffuse_color = (0.22, 0.24, 0.28, 1.0)
    return mat


bpy.ops.mesh.primitive_plane_add(size=18.0, location=(cx, cy, 0.0))
floor = bpy.context.active_object
floor.name = "TutorialFloor"
floor.data.materials.append(floor_material())

world = scene.world or bpy.data.worlds.new("TutorialWorld")
scene.world = world
world.use_nodes = True
bg = next(nd for nd in world.node_tree.nodes if nd.type == "BACKGROUND")
bg.inputs[0].default_value = (0.20, 0.24, 0.31, 1.0)
bg.inputs[1].default_value = 0.5

sun = bpy.data.lights.new("TutorialSun", "SUN")
sun.energy = 3.2
sun.angle = math.radians(6.0)
sun_obj = bpy.data.objects.new("TutorialSun", sun)
scene.collection.objects.link(sun_obj)
sun_obj.rotation_euler = Euler((math.radians(48.0), 0.0, math.radians(-35.0)))
fill = bpy.data.lights.new("TutorialFill", "SUN")
fill.energy = 0.5
fill.angle = math.radians(40.0)
fill_obj = bpy.data.objects.new("TutorialFill", fill)
scene.collection.objects.link(fill_obj)
fill_obj.rotation_euler = Euler((math.radians(60.0), 0.0, math.radians(140.0)))

aim = bpy.data.objects.new("TutorialAim", None)
scene.collection.objects.link(aim)
aim.location = (cx, cy, 0.95)


def make_camera(name, location, target, lens=35.0):
    cam = bpy.data.cameras.new(name)
    cam.lens = lens
    cam.sensor_fit = "HORIZONTAL"
    obj = bpy.data.objects.new(name, cam)
    scene.collection.objects.link(obj)
    obj.location = location
    c = obj.constraints.new("TRACK_TO")
    c.target = target
    c.track_axis = "TRACK_NEGATIVE_Z"
    c.up_axis = "UP_Y"
    return obj


az = math.radians(28.0)
dist = max(5.0, (radius + 1.8) / math.tan(math.radians(26.0)))
wide_cam = make_camera("TutorialCamWide", (cx + dist * math.sin(az), cy - dist * math.cos(az), 1.75), aim)
scene.camera = wide_cam
log(f"wide camera at distance {dist:.1f} m")

scene.render.resolution_x, scene.render.resolution_y = width, height
scene.render.resolution_percentage = 100
scene.render.fps = ARGS.fps
scene.render.fps_base = 1.0
scene.render.film_transparent = False
try:
    scene.view_settings.view_transform = "AgX"
    scene.view_settings.look = "AgX - Medium High Contrast"
except TypeError:
    pass


def use_engine(name):
    if name == "eevee":
        for ident in ("BLENDER_EEVEE", "BLENDER_EEVEE_NEXT"):
            try:
                scene.render.engine = ident
                break
            except TypeError:
                continue
        scene.eevee.taa_render_samples = 24
        for attr, value in (("use_shadows", True), ("use_raytracing", False), ("use_gtao", True)):
            try:
                setattr(scene.eevee, attr, value)
            except Exception:  # noqa: BLE001 - property names differ between versions
                pass
    else:
        scene.render.engine = "BLENDER_WORKBENCH"
        sh = scene.display.shading
        sh.light = "STUDIO"
        sh.color_type = "TEXTURE"
        sh.show_shadows = True
        sh.show_cavity = True
        sh.cavity_type = "BOTH"
        scene.display.render_aa = "8"


def set_media(kind):
    """Blender 5.x picks image vs video output with media_type; 4.x only has file_format."""
    settings = scene.render.image_settings
    if hasattr(settings, "media_type"):
        settings.media_type = "VIDEO" if kind == "video" else "IMAGE"
    elif kind == "video":
        settings.file_format = "FFMPEG"


def render_still(path, frame=None, camera=None):
    if frame is not None:
        scene.frame_set(frame)
    if camera is not None:
        scene.camera = camera
    set_media("image")
    scene.render.image_settings.file_format = "PNG"
    scene.render.image_settings.color_mode = "RGB"
    scene.render.filepath = path
    t = time.time()
    bpy.ops.render.render(write_still=True)
    log(f"still {os.path.basename(path)}: {time.time() - t:.1f} s")


engine = ARGS.engine
if engine == "auto":
    use_engine("eevee")
    scene.render.filepath = os.path.join(OUT, "_engine_probe.png")
    scene.render.image_settings.file_format = "PNG"
    bpy.ops.render.render(write_still=True)  # shader compilation happens here
    t = time.time()
    bpy.ops.render.render(write_still=True)
    per_frame = time.time() - t
    engine = "eevee" if per_frame <= 2.5 else "workbench"
    log(f"EEVEE steady-state frame: {per_frame:.2f} s -> using {engine}")
use_engine(engine)

# ---- rest pose vs reference pose of the MakeHuman rig (front view) ------------------------------
jo_rig_obj = arms[ARGS.jo]
b_jo = bind[ARGS.jo]
saved_basis = {pb.name: pb.matrix_basis.copy() for pb in jo_rig_obj.pose.bones}
hips_rest = jo_rig_obj.matrix_world @ b_jo.rest[b_jo.root_bone].to_translation()
ref_aim = bpy.data.objects.new("TutorialAimRef", None)
scene.collection.objects.link(ref_aim)
ref_aim.location = (hips_rest.x, hips_rest.y, hips_rest.z * 0.95)
front = jo_rig_obj.matrix_world.to_3x3() @ Vector((0.0, -1.0, 0.0))  # MakeHuman rigs face -Y
front.z = 0.0
front.normalize()
ref_cam = make_camera("TutorialCamRef", ref_aim.location + front * 4.4 + Vector((0.0, 0.0, 0.25)), ref_aim, lens=50.0)
hidden_for_ref = [a for a in arms.values() if a is not jo_rig_obj]
for a in hidden_for_ref:
    a.hide_render = True
    for m in meshes_of(a):
        m.hide_render = True
floor.hide_render = True
rigsetup.reset_pose(jo_rig_obj)
render_still(os.path.join(OUT, "reference_rest.png"), camera=ref_cam)
rigsetup.write_pose(jo_rig_obj, b_jo.ref)
render_still(os.path.join(OUT, "reference_aligned.png"), camera=ref_cam)
for name, m in saved_basis.items():
    jo_rig_obj.pose.bones[name].matrix_basis = m
floor.hide_render = False
for a in hidden_for_ref:
    a.hide_render = False
    for m in meshes_of(a):
        m.hide_render = False
log("reference stills:", b_jo.reference_source)

# ---- pinning comparison (same frame, three modes), before any keyframes exist -----------------
pin_idx = n // 2
pin_frame = saved_frames.get(pin_idx)
jo_rig = arms[ARGS.jo]
if pin_frame is not None:
    b = bind[ARGS.jo]
    jo_idx = session.receiver.skeleton_index("Jo")
    hips = next((retarget.qtm_position(pos) for sid, pos, _r in pin_frame.skeletons[jo_idx] if sid == b.root_id), Vector((cx, cy, 0.9)))
    close_aim = bpy.data.objects.new("TutorialAimClose", None)
    scene.collection.objects.link(close_aim)
    close_aim.location = (hips.x, hips.y, 0.95)
    caz = math.radians(20.0)
    close_cam = make_camera("TutorialCamClose", (hips.x + 3.6 * math.sin(caz), hips.y - 3.6 * math.cos(caz), 1.5), close_aim, lens=50.0)
    others = [a for a in arms.values() if a is not jo_rig]
    for a in others:
        a.hide_render = True
        for m in meshes_of(a):
            m.hide_render = True
    for mode in ("HIPS", "EXTREMITIES", "ALL"):
        st.pinning = mode
        session.rebuild()
        session._apply(scene, st, pin_frame)
        bjo = next((bb for bb in session.bindings.values() if bb.armature_name == ARGS.jo), None)
        log(f"pinning {mode}: {bjo.status if bjo else 'no binding'}")
        render_still(os.path.join(OUT, f"pinning_{mode.lower()}.png"), camera=close_cam)
    st.pinning = "HIPS"
    session.rebuild()
    for a in others:
        a.hide_render = False
        for m in meshes_of(a):
            m.hide_render = False

# ---- bake keyframes ----------------------------------------------------------------------------
t = time.time()
for name, arm in arms.items():
    b = bind[name]
    for i, mats in enumerate(recs[name], start=1):
        for bone, m in mats.items():
            pb = arm.pose.bones[bone]
            pb.matrix_basis = m
            pb.keyframe_insert("rotation_quaternion", frame=i)
            if bone in b.pinned:
                pb.keyframe_insert("location", frame=i)
            if bone == b.root_bone:
                pb.keyframe_insert("scale", frame=i)
log(f"keyframes baked in {time.time() - t:.1f} s")
scene.frame_start, scene.frame_end = 1, n


def show_only(visible_names):
    for name, arm in arms.items():
        show = name in visible_names
        arm.hide_render = not show
        for m in meshes_of(arm):
            m.hide_render = not show


def render_video(stem, visible_names):
    show_only(visible_names)
    scene.camera = wide_cam
    set_media("video")
    ff = scene.render.ffmpeg
    ff.format = "MPEG4"
    ff.codec = "H264"
    ff.constant_rate_factor = "HIGH"
    ff.ffmpeg_preset = "GOOD"
    ff.gopsize = ARGS.fps
    ff.audio_codec = "NONE"
    scene.render.filepath = os.path.join(OUT, stem + "_")
    t = time.time()
    bpy.ops.render.render(animation=True)
    produced = sorted(glob.glob(os.path.join(OUT, stem + "_*.mp4")))
    if not produced:
        fail("no video produced for", stem)
    final = os.path.join(OUT, stem + ".mp4")
    if os.path.exists(final):
        os.remove(final)
    os.rename(produced[-1], final)
    log(f"video {stem}.mp4: {n} frames in {time.time() - t:.0f} s ({os.path.getsize(final) / 1e6:.1f} MB)")


videos = {}
if not ARGS.skip_videos:
    render_video("family", {ARGS.jo, ARGS.eli})
    render_video("qavatar", {ARGS.jo, "QAvatar.rig"})
    videos = {"family": "family.mp4", "qavatar": "qavatar.mp4"}

show_only({ARGS.jo, "QAvatar.rig"})
render_still(os.path.join(OUT, "hero_qavatar.png"), frame=n // 2)
show_only({ARGS.jo, ARGS.eli})
render_still(os.path.join(OUT, "family.png"), frame=n // 3)

manifest = {
    "frames": n,
    "fps": ARGS.fps,
    "seconds": ARGS.seconds,
    "resolution": [width, height],
    "engine": engine,
    "targets": TARGETS,
    "statuses": statuses,
    "bindings": {b.armature_name: b.status for b in bind.values()},
    "videos": videos,
    "stills": ["hero_qavatar.png", "family.png", "pinning_hips.png", "pinning_extremities.png", "pinning_all.png",
               "reference_rest.png", "reference_aligned.png"],
}
with open(os.path.join(OUT, "media_manifest.json"), "w", encoding="utf-8") as f:
    json.dump(manifest, f, indent=1)
log("RECORD_DONE")
