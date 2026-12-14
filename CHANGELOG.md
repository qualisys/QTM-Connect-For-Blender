# Changelog

## 0.2.1 (2026-12-14)

- The calibration T-pose is checked before binding. A skeleton definition whose default pose lies
  along another axis (authored Y-up, seen in a customer's Mixamo setup) is levelled; a factory
  zero pose (QTM's Mixamo skeleton) falls back to the fitted `Transform`; otherwise the binding
  warns. Before, such a character folded 90° at the hips in every frame.
- **Capture T-pose** (Skeletons panel): use the subject's streamed pose as the calibration T-pose
  of that skeleton; kept in the scene until forgotten.
- Warnings where the binding failed silently: hips at floor level (scaling skipped), and an action or
  NLA strips on the armature that override the stream. Rig setup ▸ **Clear action** unassigns the
  action and keeps it in the file.
- Tested on Blender 4.5 LTS and 5.2 LTS (CI); 5.3 is no longer in CI.
- The QAvatar character has a license (`assets/QAvatar/LICENSE`): free to use and modify in your
  own projects, not to be shared onwards or sold. Releases attach it as `QAvatar-LICENSE.txt`.

## 0.2.0 (not published; shipped in 0.2.1)

- Renamed to QTM Connect for Blender: extension id `qtm_connect_for_blender` (was `qtm_blender_receiver`),
  sidebar panel `QTM Connect`. Uninstall the old extension before installing this one; scene and armature
  settings saved in .blend files are kept.
- Reference pose separate from the rest (bind) pose. By default the rest pose with every
  arm and leg bone turned to the subject's calibration T-pose, so A-pose rigs (MakeHuman,
  most game characters) retarget correctly; feet keep their tilt. Can be shown, edited
  in Pose Mode and stored per armature (Rig setup ▸ Show / edit, Store, Back to automatic).
- Bone-mapping table per armature, with presets for MakeHuman/Mixamo, the Qualisys
  QAvatar, Unreal UE4/UE5, Character Creator 3/4 and Rigify deform bones, and a
  best-match fill. Rig setup is saved on the armature data and travels with the rig.
- Bone prefix detected per armature from the bone ending in `Hips`, so rigs with
  different prefixes (`mixamorig:`, `VF:`) work in one scene.
- Warnings for driven bones with constraints, mapped bones that do not exist and limbs
  that turn more than 100° to reach the T-pose.
- Armatures with a rotated or scaled object transform (FBX imports) are measured in
  world space.
- Requires Blender 4.5 LTS or newer (4.2 LTS is out of support); tested on 4.5 and 5.3.

## 0.1.0

First internal version: live skeleton and 6DOF streaming from QTM over the RT protocol,
T-pose-offset retargeting with hips pinning and scale to subject, pinning modes, QTM
discovery, reconnect and definition refresh.