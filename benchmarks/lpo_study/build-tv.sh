#!/usr/bin/env bash
set -euo pipefail
source build/mini-env.sh
cfg=$(dirname "$OPT")/llvm-config
src=build/lpo-alive2
rev=01a5ec45c8152995755f7331827407a9de19f262
if [[ ! -d "$src" ]]; then
  git clone https://github.com/AliveToolkit/alive2.git "$src"
  git -C "$src" checkout --detach "$rev"
fi
test "$(git -C "$src" rev-parse HEAD)" = "$rev"
git -C "$src" diff --exit-code HEAD --
out="$PWD/build/tv23-aug"
mkdir -p "$out"
# Build only alive-tv. Do not import LLVM's optional LTO targets.
cd "$src"
echo "#define ALIVE_VERSION_MACRO $(git describe --tags --always)" > "$out/version_gen.h"
export out
export flags="$("$cfg" --cxxflags) -std=c++20 -fexceptions -fPIC -fstrict-enums -O2 -DNO_REDIS_SUPPORT -I. -I$out"
printf '%s\n' ir/*.cpp llvm_util/*.cpp smt/*.cpp util/*.cpp tools/{transform,alive-tv}.cpp |
  xargs -P8 -n1 bash -c 'o="$out/${1//\//_}.o"; if [[ ! -e $o || $1 -nt $o ]]; then g++ $flags -c "$1" -o "$o"; fi' _
g++ "$out"/*.cpp.o $("$cfg" --ldflags --link-shared --libs --system-libs) -lz3 -o "$out/alive-tv"
"$out/alive-tv" --version
sha256sum "$out/alive-tv"
