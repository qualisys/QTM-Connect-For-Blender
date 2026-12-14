"""Scripted Blender UI session for the tutorial: panel screenshots plus a screen recording.

    blender <scene with two MakeHuman rigs>.blend --window-geometry 0 0 1920 1080 --no-window-focus \
        --python tools/media/ui_capture.py -- --out DIR [--seconds 24]

Uses the *installed* extension (bl_ext.<repo>.qtm_connect_for_blender), enables it for this session only,
never saves preferences or the .blend, and quits by itself. The recording is a numbered PNG sequence
with a timestamps file; make_video.py turns it into an mp4.
"""
import argparse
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
    p.add_argument("--seconds", type=float, default=24.0)
    p.add_argument("--jo", default="MH_F_S.rig")
    p.add_argument("--eli", default="MH_M_M.rig")
    p.add_argument("--ui-scale-shots", type=float, default=2.0)
    p.add_argument("--ui-scale-video", type=float, default=1.5)
    p.add_argument("--mode", default="both", choices=("shots", "video", "both"))
    return p.parse_args(argv)


ARGS = parse()
OUT = ARGS.out
FRAMES = os.path.join(OUT, "frames")
os.makedirs(FRAMES, exist_ok=True)
LOG = open(os.path.join(OUT, "ui_capture.log"), "w", encoding="utf-8")


def log(*parts):
    line = time.strftime("%H:%M:%S ") + " ".join(str(p) for p in parts)
    print(line, flush=True)
    LOG.write(line + "\n")
    LOG.flush()


prefs = bpy.context.preferences
prefs.use_preferences_save = False  # nothing this instance does may persist

EXT = next((a.module for a in prefs.addons if a.module.endswith(".qtm_connect_for_blender")), None)
if EXT is None:
    for repo in prefs.extensions.repos:
        candidate = f"bl_ext.{repo.module}.{'qtm_connect_for_blender'}"
        if os.path.isdir(os.path.join(repo.directory, "qtm_connect_for_blender")):
            bpy.ops.preferences.addon_enable(module=candidate)
            EXT = candidate
            break
if EXT is None:
    log("FAIL: the QTM Connect for Blender extension is not installed")
    sys.exit(1)
log("using", EXT)
session = sys.modules[EXT].session if hasattr(sys.modules[EXT], "session") else __import__(EXT + ".session", fromlist=["session"])

REC = {"on": False, "i": 0, "t0": None, "times": []}


def view3d():
    win = bpy.context.window_manager.windows[0]
    area = next(a for a in win.screen.areas if a.type == "VIEW_3D")
    region = next(r for r in area.regions if r.type == "WINDOW")
    ui = next(r for r in area.regions if r.type == "UI")
    return win, area, region, ui


def ctx():
    win, area, region, _ui = view3d()
    return dict(window=win, screen=win.screen, area=area, region=region, scene=bpy.context.scene)


def shot(name):
    win, area, region, ui = view3d()
    path = os.path.join(OUT, name + ".png")
    with bpy.context.temp_override(window=win, screen=win.screen, area=area, region=region):
        bpy.ops.screen.screenshot_area(filepath=path)
    meta = {
        "area": [area.x, area.y, area.width, area.height],
        "sidebar": [ui.x - area.x, ui.y - area.y, ui.width, ui.height],
        "ui_scale": prefs.view.ui_scale,
        "window": [win.width, win.height],
    }
    with open(os.path.join(OUT, name + ".json"), "w", encoding="utf-8") as f:
        json.dump(meta, f)
    log("shot", name, meta)


def capture():
    if not REC["on"]:
        return
    win, area, region, _ui = view3d()
    path = os.path.join(FRAMES, f"f{REC['i']:05d}.png")
    with bpy.context.temp_override(window=win, screen=win.screen, area=area, region=region):
        bpy.ops.screen.screenshot_area(filepath=path)
    REC["times"].append(round(time.perf_counter() - REC["t0"], 4))
    REC["i"] += 1


def wait(seconds):
    end = time.perf_counter() + seconds
    while time.perf_counter() < end:
        capture()
        yield 0.005 if REC["on"] else 0.1


def select_tab():
    """The sidebar's active tab is read-only until the region has been drawn once."""
    _win, _area, _region, ui = view3d()
    try:
        ui.active_panel_category = "QTM"
        return ui.active_panel_category == "QTM"
    except AttributeError:
        return False


def ensure_tab():
    for _ in range(40):
        if select_tab():
            return
        yield from wait(0.1)
    log("could not select the QTM tab")


def setup_view():
    win, area, region, ui = view3d()
    space = area.spaces.active
    space.show_region_ui = True
    space.show_region_header = True
    select_tab()
    space.shading.type = "SOLID"
    space.shading.light = "STUDIO"
    space.shading.color_type = "MATERIAL"
    space.shading.show_shadows = True
    space.shading.show_cavity = True
    space.overlay.show_floor = True
    space.overlay.show_axis_x = True
    space.overlay.show_axis_y = True
    space.overlay.show_relationship_lines = False
    space.overlay.show_bones = False
    space.overlay.show_extras = False
    r3d = space.region_3d
    r3d.view_perspective = "PERSP"
    r3d.view_location = Vector((0.0, 0.0, 0.9))
    r3d.view_distance = 5.8
    r3d.view_rotation = Euler((math.radians(72.0), 0.0, math.radians(24.0))).to_quaternion()
    area.tag_redraw()


def dress_scene():
    """Show only the two driven characters (the demo file holds a whole family plus helpers)."""
    keep = set()
    for name in (ARGS.jo, ARGS.eli):
        arm = bpy.data.objects.get(name)
        if arm is None:
            continue
        keep.add(arm)
        for o in bpy.context.scene.objects:
            if o.type == "MESH" and (o.parent == arm or any(m.type == "ARMATURE" and m.object == arm for m in o.modifiers)):
                keep.add(o)
    for o in bpy.context.view_layer.objects:
        try:
            o.hide_set(o not in keep)
            o.select_set(False)
        except RuntimeError:
            pass
    bpy.context.view_layer.objects.active = None
    log("dressed scene; visible:", sorted(o.name for o in keep))


def op(name, **kw):
    cat, ident = name.split(".")
    with bpy.context.temp_override(**ctx()):
        return getattr(getattr(bpy.ops, cat), ident)(**kw)


def add_target(skeleton, armature):
    st = bpy.context.scene.qtm_receiver
    op("qtm.add_target")
    t = st.targets[-1]
    t.skeleton_name = skeleton
    t.armature = bpy.data.objects[armature]
    log("target", skeleton, "->", armature)


def clear_targets():
    st = bpy.context.scene.qtm_receiver
    while len(st.targets):
        op("qtm.remove_target", index=len(st.targets) - 1)
    for name in (ARGS.jo, ARGS.eli):
        arm = bpy.data.objects.get(name)
        if arm is not None:
            for pb in arm.pose.bones:
                pb.matrix_basis.identity()


def prefs_shot(name):
    wm = bpy.context.window_manager
    win0 = wm.windows[0]
    with bpy.context.temp_override(window=win0, screen=win0.screen):
        bpy.ops.screen.userpref_show()
    prefs.active_section = "EXTENSIONS"
    yield from wait(2.0)
    pwin = next((w for w in wm.windows if any(a.type == "PREFERENCES" for a in w.screen.areas)), None)
    if pwin is None:
        log("no preferences window")
        return
    area = next(a for a in pwin.screen.areas if a.type == "PREFERENCES")
    region = next(r for r in area.regions if r.type == "WINDOW")
    path = os.path.join(OUT, name + ".png")
    with bpy.context.temp_override(window=pwin, screen=pwin.screen, area=area, region=region):
        bpy.ops.screen.screenshot_area(filepath=path)
    log("shot", name, [area.width, area.height])
    with bpy.context.temp_override(window=pwin, screen=pwin.screen):
        bpy.ops.wm.window_close()
    yield from wait(0.5)


def scroll_sidebar(pages):
    """Scroll the sidebar by whole pages (positive = down)."""
    win, area, _region, ui = view3d()
    with bpy.context.temp_override(window=win, screen=win.screen, area=area, region=ui):
        for _ in range(abs(pages)):
            try:
                if pages > 0:
                    bpy.ops.view2d.scroll_down(page=True)
                else:
                    bpy.ops.view2d.scroll_up(page=True)
            except Exception as exc:  # noqa: BLE001
                log("scroll failed:", repr(exc))
                return
    area.tag_redraw()


def flow():
    scene = bpy.context.scene
    dress_scene()
    if ARGS.mode in ("shots", "both"):
        yield from flow_shots()
    if ARGS.mode in ("video", "both"):
        yield from flow_video()


def flow_shots():
    prefs.view.ui_scale = ARGS.ui_scale_shots
    setup_view()
    yield from wait(1.0)
    yield from ensure_tab()
    yield from wait(1.5)
    shot("panel_01_disconnected")
    op("qtm.connect")
    for _ in range(150):
        if session.receiver.state == "STREAMING":
            break
        yield from wait(0.1)
    log("state after connect:", session.receiver.state, session.receiver.error)
    yield from wait(1.5)
    shot("panel_02_connected")
    add_target("Jo", ARGS.jo)
    yield from wait(2.0)
    shot("panel_03_target_live")
    add_target("Eli", ARGS.eli)
    yield from wait(2.0)
    shot("panel_04_two_targets")
    log("statuses:", dict(session.target_status))

    # Rig setup: the panel works on the first target's armature (nothing is selected).
    scroll_sidebar(+1)
    yield from wait(1.0)
    shot("panel_05_rig")
    op("qtm.rig_fill_mapping")
    yield from wait(1.0)
    scroll_sidebar(+1)
    yield from wait(1.0)
    shot("panel_06_mapping")
    scroll_sidebar(-10)

    # Reference pose: Show / edit puts the rig into its reference pose in Pose Mode.
    arm = bpy.data.objects[ARGS.jo]
    arm.hide_set(False)
    _win, area, _region, _ui = view3d()
    space = area.spaces.active
    space.overlay.show_bones = True
    hips = arm.matrix_world @ arm.data.bones[0].head_local
    for b in arm.data.bones:
        if b.name.lower().endswith("hips"):
            hips = arm.matrix_world @ b.head_local
    r3d = space.region_3d
    r3d.view_location = Vector((hips.x, hips.y, 0.95))
    r3d.view_distance = 4.4
    other = bpy.data.objects.get(ARGS.eli)
    if other is not None:
        other.hide_set(True)
        for o in other.children:
            o.hide_set(True)
    r3d.view_rotation = Euler((math.radians(82.0), 0.0, math.radians(0.0))).to_quaternion()
    op("qtm.reference_edit")
    yield from wait(1.5)
    shot("reference_edit_view")
    op("qtm.reference_cancel")
    if other is not None:
        other.hide_set(False)
        for o in other.children:
            o.hide_set(False)
    space.overlay.show_bones = False
    yield from wait(0.5)

    op("qtm.disconnect")
    clear_targets()


def flow_video():
    prefs.view.ui_scale = ARGS.ui_scale_video
    setup_view()
    yield from wait(1.0)
    yield from ensure_tab()
    yield from wait(1.5)

    REC["on"] = True
    REC["t0"] = time.perf_counter()
    yield from wait(1.5)
    op("qtm.connect")
    yield from wait(3.0)
    add_target("Jo", ARGS.jo)
    yield from wait(3.5)
    add_target("Eli", ARGS.eli)
    yield from wait(max(2.0, ARGS.seconds - 8.0))
    REC["on"] = False
    log("recorded", REC["i"], "frames in", REC["times"][-1] if REC["times"] else 0, "s")
    op("qtm.disconnect")
    with open(os.path.join(OUT, "frames.json"), "w", encoding="utf-8") as f:
        win, area, _region, ui = view3d()
        json.dump({"times": REC["times"], "count": REC["i"], "area": [area.width, area.height], "ui_scale": prefs.view.ui_scale}, f)


GEN = flow()


def timer():
    try:
        return next(GEN)
    except StopIteration:
        log("done; quitting")
        bpy.app.timers.register(lambda: bpy.ops.wm.quit_blender() and None, first_interval=0.5)
        return None
    except Exception as exc:  # noqa: BLE001 - make sure we always quit
        log("FAILED:", repr(exc))
        import traceback

        LOG.write(traceback.format_exc())
        LOG.flush()
        bpy.app.timers.register(lambda: bpy.ops.wm.quit_blender() and None, first_interval=0.5)
        return None


bpy.app.timers.register(timer, first_interval=1.0)
