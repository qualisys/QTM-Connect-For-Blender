# SPDX-License-Identifier: MIT
"""QTM Connect for Blender: stream Qualisys QTM 6DOF bodies and skeletons live into Blender.

Blender >= 4.2 extension (see blender_manifest.toml). Everything that talks to QTM is in
``receiver.py`` (no bpy); ``retarget.py`` holds the math; ``session.py`` the timer glue;
``ui.py`` the N-panel. The Qualisys Python SDK is vendored under ``vendor/qtm_rt``.
"""
try:
    import bpy
except ImportError:  # imported from plain Python (tests/)
    bpy = None

from . import receiver  # noqa: E402  (pure Python, importable without Blender)

if bpy is not None:
    from . import retarget, rigsetup, session, ui  # noqa: E402

__version__ = "0.2.1"


if bpy is not None:

    @bpy.app.handlers.persistent
    def _on_load_pre(*_args):
        """Another .blend is being loaded: stop the stream and the timer (targets live in the scene)."""
        session.shutdown()

    def register():
        ui.register()
        if _on_load_pre not in bpy.app.handlers.load_pre:
            bpy.app.handlers.load_pre.append(_on_load_pre)

    def unregister():
        try:
            session.shutdown()
        except Exception:  # noqa: BLE001
            pass
        if _on_load_pre in bpy.app.handlers.load_pre:
            bpy.app.handlers.load_pre.remove(_on_load_pre)
        ui.unregister()

    def dev_reload():
        """Developer loop in a live Blender: unregister, reload the submodules, register again."""
        import importlib

        global receiver, retarget, rigsetup, session, ui
        try:
            unregister()
        except Exception:  # noqa: BLE001
            pass
        receiver = importlib.reload(receiver)
        retarget = importlib.reload(retarget)
        rigsetup = importlib.reload(rigsetup)
        session = importlib.reload(session)
        ui = importlib.reload(ui)
        register()
