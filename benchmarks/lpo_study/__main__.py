import json
from pathlib import Path
import sys

from . import bridge


def run():
    root = Path(sys.argv[1])
    action = sys.argv[2]
    if action == "init":
        from .study import prepare
        return prepare(root, Path(sys.argv[3]))
    if action == "lpo":
        bridge.launch(root, json.loads((root / "run.json").read_text()))
        return
    from .study import Single
    trial = Single(root)
    if action == "start":
        return trial.start()
    if action == "step":
        return trial.step(json.load(sys.stdin))
    raise ValueError("Unknown command")


if __name__ == "__main__":
    result = run()
    if result is not None:
        print(json.dumps(result, ensure_ascii=False))
