"""Load the repository root as the ``qtm_connect_for_blender`` package, whatever the checkout folder
is called (``QTM-Connect-For-Blender`` is not a valid module name), and import test rigs."""
import importlib.util
import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
NAME = "qtm_connect_for_blender"


def load():
    if NAME in sys.modules:
        return sys.modules[NAME]
    spec = importlib.util.spec_from_file_location(NAME, os.path.join(ROOT, "__init__.py"), submodule_search_locations=[ROOT])
    module = importlib.util.module_from_spec(spec)
    sys.modules[NAME] = module
    spec.loader.exec_module(module)
    return module


def import_fbx(path):
    """Import an FBX (any Blender version) and return the armature objects it created."""
    import bpy

    before = set(bpy.data.objects)
    try:
        bpy.ops.wm.fbx_import(filepath=path)  # Blender 5.x
    except AttributeError:
        bpy.ops.import_scene.fbx(filepath=path)  # Blender 4.x
    return [o for o in bpy.data.objects if o not in before and o.type == "ARMATURE"]