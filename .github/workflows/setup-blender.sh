#!/usr/bin/env bash
# Download a Blender release for Linux and put it on PATH. Usage: setup-blender.sh 4.5.16
# download.blender.org answers GitHub's runners with 403, so Blender's official mirrors are tried
# first; download.blender.org stays last for runners it does accept.
set -euo pipefail
version="$1"
series="${version%.*}"
file="blender-${version}-linux-x64.tar.xz"
sudo apt-get update -qq
sudo apt-get install -y -qq libxi6 libxxf86vm1 libxfixes3 libxrender1 libxkbcommon0 libsm6 libgl1 libegl1 >/dev/null
for base in \
    https://mirrors.ocf.berkeley.edu/blender/release \
    https://ftp.nluug.nl/pub/graphics/blender/release \
    https://mirror.clarkson.edu/blender/release \
    https://download.blender.org/release; do
  url="${base}/Blender${series}/${file}"
  echo "trying ${url}"
  if curl -fsSL --retry 2 --connect-timeout 20 -o "$RUNNER_TEMP/${file}" "$url"; then
    tar -xJf "$RUNNER_TEMP/${file}" -C "$RUNNER_TEMP"
    rm -f "$RUNNER_TEMP/${file}"
    echo "$RUNNER_TEMP/blender-${version}-linux-x64" >> "$GITHUB_PATH"
    exit 0
  fi
done
echo "could not download ${file} from any mirror" >&2
exit 1