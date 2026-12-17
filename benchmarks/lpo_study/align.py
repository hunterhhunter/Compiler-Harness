"""Replay the same prompts after materializing the target selected by opt.

Apply to every Mini LPO session with a target triple, irrespective of outcome.
Compare each prompt exactly before reusing an answer. Stop on unseen feedback.
"""
import json
import os
from pathlib import Path
import subprocess
import sys

from harness.agent import _save
from .bridge import launch, terminal
from .study import digest


def align(session, dest):
    cfg = json.loads((session / "run.json").read_text())
    flags = cfg["flags"]
    if not any(f.startswith("-mtriple=") for f in flags) or cfg["arm"] != "lpo":
        raise ValueError("Expected a target-specific LPO session")
    inp = session / "input"
    original = inp / "original$task.ll"
    context = original.read_text() if original.exists() else ""
    body = (inp / cfg["filename"]).read_text()
    printed = subprocess.check_output([os.environ["OPT"], *flags, "-passes=verify", "-S", "-o", "-", "-"],
                                      text=True, input=context + body)
    layout = "".join(line for line in printed.splitlines(True) if line.startswith("target "))
    if "target triple" not in layout or "target datalayout" not in layout:
        raise ValueError("Missing requested profile")
    context = layout + "".join(s for s in context.splitlines(True) if not s.startswith("target "))
    new = dest / session.name
    (new / "input").mkdir(parents=True)
    (new / "input" / cfg["filename"]).write_text(body)
    (new / "input" / "original$task.ll").write_text(context)
    cfg.update(context_sha256=digest(context))
    _save(new / "run.json", cfg)
    old = json.loads((session / "trace.json").read_text())["rounds"]
    reused = []
    def ask(messages):
        i = len(reused)
        if i < len(old) and messages == old[i]["messages"]:
            reused.append(True)
            return old[i]["reply"]
        if i == 0:
            raise ValueError("Different initial prompt")
        reused.append(False)
        return terminal(messages)
    launch(new, cfg, ask=ask)
    _save(new / "reused.json", reused)


if __name__ == "__main__":
    align(Path(sys.argv[1]), Path(sys.argv[2]))
