"""Turn the screenshot sequence from ui_capture.py into an H.264 mp4 (background Blender, VSE).

    blender --background --factory-startup --python-exit-code 1 \
        --python tools/media/make_video.py -- --capture DIR --out video.mp4 [--fps 30]

The screenshots were taken as fast as Blender could draw them (irregular 8-15 fps), so the clip is
resampled to a constant frame rate: for every output frame the newest screenshot taken before that
instant is used. Files are hard-linked into a temporary sequence folder, nothing is copied.
"""
import argparse
import glob
import json
import os
import shutil
import sys

import bpy


def parse():
    argv = sys.argv[sys.argv.index("--") + 1:] if "--" in sys.argv else []
    p = argparse.ArgumentParser()
    p.add_argument("--capture", required=True, help="folder with frames/ and frames.json from ui_capture.py")
    p.add_argument("--out", required=True)
    p.add_argument("--fps", type=int, default=30)
    return p.parse_args(argv)


args = parse()
with open(os.path.join(args.capture, "frames.json"), encoding="utf-8") as f:
    info = json.load(f)
times = info["times"]
files = sorted(glob.glob(os.path.join(args.capture, "frames", "f*.png")))
if len(files) != len(times) or not files:
    sys.exit(f"frames ({len(files)}) and timestamps ({len(times)}) do not match")

n_out = int(times[-1] * args.fps)
seq_dir = os.path.join(args.capture, "_seq")
if os.path.isdir(seq_dir):
    shutil.rmtree(seq_dir)
os.makedirs(seq_dir)
j = 0
for k in range(n_out):
    t = k / args.fps
    while j + 1 < len(times) and times[j + 1] <= t:
        j += 1
    dst = os.path.join(seq_dir, f"s{k:05d}.png")
    try:
        os.link(files[j], dst)
    except OSError:
        shutil.copyfile(files[j], dst)
print(f"{len(files)} screenshots over {times[-1]:.1f} s -> {n_out} frames at {args.fps} fps")

bpy.ops.wm.read_factory_settings(use_empty=True)
scene = bpy.context.scene
probe = bpy.data.images.load(os.path.join(seq_dir, "s00000.png"))
width, height = probe.size
bpy.data.images.remove(probe)
scene.render.resolution_x = width - width % 2
scene.render.resolution_y = height - height % 2
scene.render.resolution_percentage = 100
scene.render.fps = args.fps
scene.render.fps_base = 1.0
scene.frame_start, scene.frame_end = 1, n_out
scene.view_settings.view_transform = "Standard"
scene.sequencer_colorspace_settings.name = "sRGB"

scene.sequence_editor_create()
se = scene.sequence_editor
strips = se.strips if hasattr(se, "strips") else se.sequences
strip = strips.new_image(name="ui", filepath=os.path.join(seq_dir, "s00000.png"), channel=1, frame_start=1)
for k in range(1, n_out):
    strip.elements.append(f"s{k:05d}.png")

settings = scene.render.image_settings
if hasattr(settings, "media_type"):  # Blender 5.x
    settings.media_type = "VIDEO"
else:
    settings.file_format = "FFMPEG"
ff = scene.render.ffmpeg
ff.format = "MPEG4"
ff.codec = "H264"
ff.constant_rate_factor = "HIGH"
ff.ffmpeg_preset = "GOOD"
ff.gopsize = args.fps
ff.audio_codec = "NONE"
stem = os.path.splitext(args.out)[0]
scene.render.filepath = stem + "_"
bpy.ops.render.render(animation=True)
produced = sorted(glob.glob(stem + "_*.mp4"))
if not produced:
    sys.exit("no mp4 produced")
if os.path.exists(args.out):
    os.remove(args.out)
os.rename(produced[-1], args.out)
shutil.rmtree(seq_dir, ignore_errors=True)
print(f"wrote {args.out} ({os.path.getsize(args.out) / 1e6:.1f} MB, {width}x{height}, {n_out} frames)")
