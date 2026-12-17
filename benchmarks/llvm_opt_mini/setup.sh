#!/usr/bin/env bash
# Run from the project root on Ubuntu Jammy x86-64. No system installation.
set -euo pipefail
dataset=${1:?Supply the path to LLVM-Opt-Mini at 7b0be4e}
: "${ALIVE_TV:?Set ALIVE_TV to the recorded Alive2 executable}"
root="$PWD/build/llvm-mini"
mkdir -p "$root"
python3 - "$dataset" "$root" "$ALIVE_TV" <<'PY'
import hashlib
import json
from pathlib import Path
import shutil
import subprocess
import sys

dataset, root, solver = map(Path, sys.argv[1:])
digest = lambda path: hashlib.sha256(path.read_bytes()).hexdigest()
pins = dataset / "evidence/release_sources.json"
if digest(pins) != "f1f8e6ac21de63b28999e2b0ae89ed5bd2bb14aca8feaf6b67a5cf79bfd974db":
    raise SystemExit("Unexpected LLVM-Opt-Mini version")
data = json.loads(pins.read_text())
if digest(solver) != data["alive2_build"]["binary_sha256"]:
    raise SystemExit("Unexpected Alive2 build")
if solver.resolve() != (root / "alive-tv").resolve():
    shutil.copy2(solver, root / "alive-tv")
for name, info in data["apt_packages"].items():
    path = root / (name + ".deb")
    if not path.exists():
        subprocess.run(["curl", "-fsSL", "--retry", "2", "-o", path, info["url"]], check=True)
    if digest(path) != info["sha256"]:
        raise SystemExit(f"Bad SHA256 for {path}")
    subprocess.run(["dpkg-deb", "-x", path, root / "root"], check=True)
PY
cat > build/mini-env.sh <<'ENV'
mini_root="$(cd "$(dirname "${BASH_SOURCE[0]}")/llvm-mini" && pwd)"
export OPT="$mini_root/root/usr/lib/llvm-23/bin/opt"
export LD_LIBRARY_PATH="$mini_root/root/usr/lib/x86_64-linux-gnu:$mini_root/root/usr/lib/llvm-23/lib${LD_LIBRARY_PATH:+:$LD_LIBRARY_PATH}"
export ALIVE_TV="$mini_root/alive-tv"
export IR_QUERY="$mini_root/ir-query"
unset LLVM_SOURCE mini_root
ENV
source build/mini-env.sh
cfg="$(dirname "$OPT")/llvm-config"
# LLVM's CMake exports may require the optional LTO package. Only the shared
# LLVM library and headers are needed by the IR query helper.
clang++ $("$cfg" --cxxflags) -O1 native/ir-query/{main,validation}.cpp \
  $("$cfg" --ldflags --link-shared --libs --system-libs) -o "$IR_QUERY"
"$OPT" --version
