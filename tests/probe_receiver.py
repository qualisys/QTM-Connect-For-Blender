"""Run the receiver outside Blender for a few seconds.

    python tests/probe_receiver.py [host] [port] [seconds]

Uses only the pure-Python part of the add-on (receiver.py + vendored qtm_rt), so it works with
any Python >= 3.10, including Blender's own interpreter.
"""
import os
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import _package  # noqa: E402

_package.load()

from qtm_connect_for_blender import receiver as rx  # noqa: E402

host = sys.argv[1] if len(sys.argv) > 1 else rx.DEFAULT_HOST
port = int(sys.argv[2]) if len(sys.argv) > 2 else rx.DEFAULT_PORT
seconds = float(sys.argv[3]) if len(sys.argv) > 3 else 3.0

receiver = rx.QtmReceiver()
receiver.start(rx.ReceiverConfig(host=host, port=port))
t0 = time.time()
frame = None
while time.time() - t0 < seconds:
    time.sleep(0.5)
    frame = receiver.latest()
    print(
        f"state={receiver.state} rate={receiver.rate_hz:5.1f} Hz frame={frame.number if frame else None} "
        f"skeleton segments={[len(s) for s in frame.skeletons] if frame else None} "
        f"bodies={len(frame.bodies) if frame and frame.bodies is not None else None} error='{receiver.error}'"
    )
print("skeletons:", [(s.name, len(s.segments)) for s in receiver.skeleton_defs])
print("6DOF bodies:", list(receiver.body_names))
if frame is not None:
    for skel, segments in zip(receiver.skeleton_defs, frame.skeletons):
        if segments:
            sid, pos, rot = segments[0]
            print(
                f"{skel.name}: root segment {sid} at ({pos.x:.0f}, {pos.y:.0f}, {pos.z:.0f}) mm, "
                f"quaternion xyzw=({rot.x:.3f}, {rot.y:.3f}, {rot.z:.3f}, {rot.w:.3f})"
            )
receiver.stop()
print("--- log ---")
for line in receiver.log:
    print(line)
