"""Build a test kit for colleagues: a standalone guide (one HTML file, every image and video
embedded, opens offline) plus the extension zip and the QAvatar, in one zip.

    python tools/make_test_kit.py [--extension dist/qtm_connect_for_blender-0.2.0.zip] [--out dist]

Any Python 3.8+ works (Blender's own Python too). The extension zip defaults to the newest one in
dist/; build it first with ``blender --factory-startup --command extension build --output-dir dist``.
"""
import argparse
import base64
import glob
import html
import mimetypes
import os
import re
import sys
import zipfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
REPO_URL = "https://github.com/qualisys/QTM-Connect-For-Blender"


def manifest_version() -> str:
    with open(os.path.join(ROOT, "blender_manifest.toml"), encoding="utf-8") as f:
        m = re.search(r'^version\s*=\s*"([^"]+)"', f.read(), re.M)
    return m.group(1)


def data_uri(path: str) -> str:
    mime = mimetypes.guess_type(path)[0] or "application/octet-stream"
    with open(path, "rb") as f:
        return f"data:{mime};base64," + base64.b64encode(f.read()).decode("ascii")


TESTER_SECTION = """
<section id="testers" class="wrap" style="padding-top: 28px; border-bottom: 1px solid var(--line);">
  <div class="callout" style="max-width: none;">
    <h2 style="margin-bottom: 8px;">For testers: QTM Connect for Blender {version}</h2>
    <p>Thanks for trying this pre-release. This page is the tutorial in one file: it works offline and needs
    no account.</p>
    <h3>In the test kit</h3>
    <ul>
      <li><code>{ext_name}</code>: the extension. Install it as it is, do not unzip it.</li>
      <li><code>QAvatar.fbx</code>: the Qualisys QAvatar character, optional (step 5). Free to use under its own license (<code>QAvatar-LICENSE.txt</code>): do not share it onwards or sell it.</li>
      <li>This guide.</li>
    </ul>
    <h3>Setting up</h3>
    <ol>
      <li><b>Blender 4.5 LTS or newer.</b> If an earlier test version called <i>QTM Receiver</i> is installed, remove it first
        (<b>Edit ▸ Preferences ▸ Get Extensions</b>, its arrow menu, <b>Uninstall</b>) and restart Blender.</li>
      <li>Install <code>{ext_name}</code> with <b>Install from Disk…</b> as described in step 2 below.</li>
      <li>QTM with real-time output: a live capture, or any measurement with skeletons played with
        <b>Play ▸ Play with Real-Time Output</b>.</li>
    </ol>
    <h3>Please try</h3>
    <ol>
      <li>Connect, and drive one character from one QTM skeleton (steps 3 and 4).</li>
      <li>Two skeletons on two characters at the same time.</li>
      <li>Your own characters: Mixamo, MakeHuman, Character Creator, Unreal Mannequin, Rigify exports, anything you have.
        If bones are not found, use <b>Rig setup ▸ Bone mapping ▸ Fill</b>. Check <b>Show / edit</b> of the reference pose.</li>
      <li>The QAvatar from the kit (step 5).</li>
      <li>The three <b>Pin</b> modes and <b>Scale to subject</b>.</li>
      <li><b>6DOF rigid bodies</b>, if your QTM project has any: the rotation convention has not been checked against a
        live body yet, so an empty that turns the wrong way is exactly the kind of report we need.</li>
      <li>Disconnecting and reconnecting, loading another file in QTM while connected, QTM on another computer.</li>
    </ol>
    <h3>When something is off, please send</h3>
    <ul>
      <li>Blender version, QTM version, and whether QTM was live or playing a file.</li>
      <li>The character you used (where it comes from) and the status line under its target row.</li>
      <li>The last lines of <b>QTM sidebar ▸ Advanced</b>, and a screenshot of the viewport and the sidebar.</li>
    </ul>
    <p>Send them to the person who gave you this kit.</p>
  </div>
</section>
"""


def build_guide(version: str, ext_name: str) -> str:
    docs = os.path.join(ROOT, "docs")
    with open(os.path.join(docs, "index.html"), encoding="utf-8") as f:
        page = f.read()

    missing = []

    def inline(match):
        attr, path = match.group(1), match.group(2)
        full = os.path.join(docs, path)
        if not os.path.isfile(full):
            missing.append(path)
            return match.group(0)
        return f'{attr}="{data_uri(full)}"'

    page = re.sub(r'(src|poster)="(media/[^"]+)"', inline, page)
    if missing:
        sys.exit(f"media referenced by docs/index.html but missing: {missing}")
    section = TESTER_SECTION.format(version=html.escape(version), ext_name=html.escape(ext_name))
    page = page.replace("<main", section + "\n<main", 1)
    page = page.replace("<title>QTM Connect for Blender</title>", f"<title>QTM Connect for Blender {version} (test guide)</title>", 1)
    return page


def main():
    p = argparse.ArgumentParser()
    p.add_argument("--extension", help="extension zip (default: newest qtm_connect_for_blender-*.zip in dist/)")
    p.add_argument("--out", default=os.path.join(ROOT, "dist"))
    args = p.parse_args()

    version = manifest_version()
    ext = args.extension
    if not ext:
        candidates = sorted(glob.glob(os.path.join(ROOT, "dist", f"qtm_connect_for_blender-{version}.zip")))
        if not candidates:
            sys.exit(f"no dist/qtm_connect_for_blender-{version}.zip; build the extension first")
        ext = candidates[-1]
    ext_name = os.path.basename(ext)
    os.makedirs(args.out, exist_ok=True)

    guide_name = f"QTM-Connect-For-Blender-{version}-guide.html"
    guide_path = os.path.join(args.out, guide_name)
    with open(guide_path, "w", encoding="utf-8", newline="\n") as f:
        f.write(build_guide(version, ext_name))

    kit_path = os.path.join(args.out, f"QTM-Connect-For-Blender-{version}-test-kit.zip")
    folder = f"QTM-Connect-For-Blender-{version}"
    with zipfile.ZipFile(kit_path, "w", compression=zipfile.ZIP_DEFLATED) as z:
        z.write(guide_path, f"{folder}/{guide_name}")
        z.write(ext, f"{folder}/{ext_name}", compress_type=zipfile.ZIP_STORED)  # already a zip
        z.write(os.path.join(ROOT, "assets", "QAvatar", "QAvatar.fbx"), f"{folder}/QAvatar.fbx")
        z.write(os.path.join(ROOT, "assets", "QAvatar", "LICENSE"), f"{folder}/QAvatar-LICENSE.txt")
        z.writestr(
            f"{folder}/README.txt",
            f"QTM Connect for Blender {version} - test kit\n\n"
            f"Open {guide_name} in a web browser: setup, what to test and what to report.\n"
            f"Install {ext_name} in Blender 4.5 or newer (Edit > Preferences > Get Extensions >\n"
            f"Install from Disk). Do not unzip it.\n"
            f"QAvatar.fbx is optional; free to use under QAvatar-LICENSE.txt, not to be shared onwards or sold.\n",
        )
    for path in (guide_path, kit_path):
        print(f"{os.path.relpath(path, ROOT)}: {os.path.getsize(path) / 1e6:.1f} MB")


if __name__ == "__main__":
    main()
