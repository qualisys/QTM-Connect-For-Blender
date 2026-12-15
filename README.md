# QTM Connect for Blender

Stream Qualisys Track Manager (QTM) motion capture into Blender, live. A Blender extension
(Blender 4.5 LTS or newer) that connects to QTM's real-time server and:

- drives **any rigged character** from QTM skeletons (Sports and Animation solver), with
  automatic scaling to the subject, hips or full-body pinning, and several characters at once;
- moves **objects from 6DOF rigid bodies** (or creates empties for them);
- works with rigs in **A-pose or T-pose** and with **any bone naming**, through a per-armature
  reference pose and bone-mapping table.

**Documentation and tutorial:** <https://qualisys.github.io/QTM-Connect-For-Blender/>, with
screenshots and videos of every step (source: `docs/index.html`).

## Install

**Recommended: add the Qualisys extension repository.** Blender then finds new versions for you.

1. In Blender: **Edit ▸ Preferences ▸ Get Extensions ▸ Repositories ▸ + ▸ Add Remote Repository**, and
   paste this address. Tick **Check for Updates on Startup** to be told about new versions.

   ```
   https://qualisys.github.io/QTM-Connect-For-Blender/extensions/index.json
   ```

2. Search for **QTM Connect** on the same page and press **Install**.
3. Open the **QTM** tab in the 3D viewport sidebar (<kbd>N</kbd>), enter the QTM computer's address
   and press **Connect**.

**Without internet access:** download `qtm_connect_for_blender-<version>.zip` from the
[latest release](https://github.com/qualisys/QTM-Connect-For-Blender/releases/latest) (do not unzip it), then
**Get Extensions**, the small arrow menu at the top right, **Install from Disk…**, and pick the zip.

Use one way or the other. If you installed the zip before, uninstall it before you install from the
repository: Blender treats them as two extensions, and they clash.

The Qualisys QAvatar character is a separate download on the release page (see
[`assets/QAvatar`](assets/QAvatar)); the extension works with any rig.

QTM needs real-time output (live capture, or a measurement played with *Play with Real-Time
Output*). The extension talks to the RT protocol's little-endian port **22223**; nothing in QTM
has to be configured, and the extension never takes control of QTM.

## Repository layout

| Path | What |
|---|---|
| `blender_manifest.toml`, `__init__.py` | the extension (repository root = extension root) |
| `receiver.py` | QTM client: background thread with an asyncio loop, immutable frames; no `bpy`, runs in plain Python |
| `retarget.py` | QTM → Blender conversion, skeleton binding (mapping, reference pose, offsets, scale, pinning), 6DOF bodies |
| `rigsetup.py` | per-armature rig setup: mapping presets, reference pose |
| `session.py` | main-thread timer that applies the newest frame |
| `ui.py` | properties, operators and the sidebar panels |
| `vendor/qtm_rt/` | Qualisys SDK for Python 3.1.0, MIT ([vendor/README.md](vendor/README.md)) |
| `tests/` | headless Blender tests and fixtures (a recorded QTM calibration, an A-pose MakeHuman rig as FBX so every Blender version can load it) |
| `docs/` | the tutorial page and its media |
| `tools/media/` | scripts that recorded and rendered the tutorial media |
| `tools/make_test_kit.py` | builds the offline test guide and test-kit zip |
| `assets/QAvatar/` | the QAvatar character, not part of the extension zip |

## Development

Build and validate the extension zip:

    mkdir dist
    blender --factory-startup --command extension build --output-dir dist

Tests run in a background Blender, no QTM needed. Use `--factory-startup` so an installed copy of
the extension does not register the same classes:

    blender --background --factory-startup --python-exit-code 1 --python tests/headless_test.py -- --import-fbx tests/fixtures/mh_apose_rig.fbx --params tests/fixtures/qtm_parameters_sten.xml --fixture-skeleton Jo
    blender --background --factory-startup --python-exit-code 1 --python tests/rig_test.py -- --import-fbx tests/fixtures/mh_apose_rig.fbx --params tests/fixtures/qtm_parameters_sten.xml --skeleton Jo
    blender --background --factory-startup --python-exit-code 1 --python tests/headless_test.py -- --import-fbx assets/QAvatar/QAvatar.fbx --params tests/fixtures/qtm_parameters_sten.xml --expect-yaw 90

With QTM streaming, `headless_test.py --live 20` streams for 20 s and checks the binding live, and
`python tests/probe_receiver.py [host] [port] [seconds]` exercises the receiver without Blender.
GitHub Actions runs the tests on Blender 4.5 LTS and 5.2 LTS for every push (`.github/workflows/tests.yml`).

Test kit for colleagues (standalone guide with every image and video embedded, the extension zip and the
QAvatar, in one zip): `python tools/make_test_kit.py` after building the zip into `dist/`.

Releases: push a tag `v<version>` matching `version` in `blender_manifest.toml`. The release
workflow builds the zip and creates a draft release with the zip and `QAvatar.fbx`; publishing it
updates the documentation site and its extension repository.

## How it works, in short

Per frame each driven bone gets `segment rotation × offset`, where the offset is captured once
between the subject's QTM calibration T-pose and the rig's **reference pose**: the rig standing in
that T-pose. The reference pose is not the rest pose; by default it is the rest pose with the arms
and legs turned to the subject's T-pose directions, so a character modelled in an A-pose does not
carry a 45° arm error into every frame. The hips (and optionally hands, feet and head, or every
joint) take the streamed positions; the whole character is scaled so its hips stand at the
subject's calibrated hip height. Coordinates stay right-handed Z-up; QTM millimetres become metres.

The calibration T-pose is the skeleton definition's `DefaultTransform` when that pose stands
upright. A definition authored Y-up is levelled first, a factory zero pose falls back to QTM's
fitted `Transform`, and **Capture T-pose** (Skeletons panel) takes the pose from the stream instead.
The status line names the pose used.

## License

The extension code is MIT licensed, Copyright (c) 2026 Qualisys AB ([LICENSE](LICENSE)). The bundled
Qualisys SDK for Python is MIT licensed by Qualisys AB. The QAvatar character in `assets/QAvatar`
has its own license ([assets/QAvatar/LICENSE](assets/QAvatar/LICENSE): free to use, not to be shared
onwards or sold) and is not covered by the MIT
license. The MakeHuman test character in `tests/fixtures` is made from MakeHuman assets (CC0).