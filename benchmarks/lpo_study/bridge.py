"""Run the official launcher with a local text transport for the model messages.

One foreground process per trial. Keep the upstream prompt construction, opt,
line filter, Alive2 feedback, retry budget, parser and save policy intact.
"""
from contextlib import redirect_stdout
import importlib
import json
import os
from pathlib import Path
import re
import shlex
import subprocess
import sys
from time import monotonic
from types import ModuleType

from harness.agent import _file_hash
from harness.runtime import checked_target_flags

UPSTREAM = Path("build/lpo-artifact")
COMMIT = "47e637067d95f696d8736f922ef722eb9266e4c7"
SOLVER = Path("build/tv23-aug/alive-tv").resolve()
ISSUES = "104875 107228 108451 108559 110591 115466 118155 122235 122388 126056 128475 128778 129947 131444 131824 132508 134318 135411 137161 141479 141753 141930 142497 142593 143259".split()


def check_repo():
    git = ["git", "-C", str(UPSTREAM)]
    if subprocess.check_output(git + ["rev-parse", "HEAD"], text=True).strip() != COMMIT:
        raise ValueError("Unexpected LPO commit")
    subprocess.run(git + ["diff", "--exit-code", "HEAD", "--", "scripts", "previously_reported"],
                   check=True)


def load_launcher(chat):
    # The only model endpoint is the current text terminal. Do not contact an API.
    api = ModuleType("ollama")
    class Client:
        def __init__(self, host):
            self.chat = chat
    api.Client = Client
    sys.modules["ollama"] = api
    other = ModuleType("openai")
    other.OpenAI = None
    sys.modules["openai"] = other
    sys.path.insert(0, str((UPSTREAM / "scripts").resolve()))
    return importlib.import_module("launch_lpo")


def terminal(messages):
    print(json.dumps(messages, ensure_ascii=False), file=sys.__stdout__)
    print("WAITING. End the completion with a line containing only END.", file=sys.__stdout__, flush=True)
    lines = []
    for line in sys.stdin:
        if line.strip() == "END":
            return "\n".join(lines)
        lines.append(line.rstrip("\n"))
    raise EOFError("Missing END")


def launch(root, cfg, ask=terminal):
    root = Path(root)
    check_repo()
    flags = checked_target_flags(cfg["flags"])
    opt = Path(os.environ["OPT"])
    if _file_hash(opt) != cfg["opt_sha256"] or _file_hash(SOLVER) != cfg["alive_sha256"]:
        raise ValueError("Changed toolchain")
    source = root / "input"
    fname = cfg["filename"]
    if not re.fullmatch(r"[a-z0-9_$]+\.ll", fname) or _file_hash(source / fname) != cfg["input_sha256"]:
        raise ValueError("Unexpected input")
    if cfg.get("context_sha256") and _file_hash(source / "original$task.ll") != cfg["context_sha256"]:
        raise ValueError("Changed global context")
    out = root / "output"
    out.mkdir()
    start = monotonic()
    rounds = []

    def save(status):
        record = dict(rounds=rounds, status=status, elapsed=monotonic()-start)
        (root / "trace.json").write_text(json.dumps(record, ensure_ascii=False, indent=2) + "\n")

    def chat(*, model, messages):
        rd = dict(messages=messages, start=monotonic()-start)
        rounds.append(rd)
        save("pending")
        reply = ask(messages)
        rd.update(reply=reply, end=monotonic()-start)
        save("running")
        return {"message": {"content": reply}}

    upstream = load_launcher(chat)
    upstream.OPT_PATH = shlex.join([str(opt), *flags])
    upstream.ALIVE2_PATH = shlex.quote(str(SOLVER))
    opt_action, tv_action = upstream.run_opt, upstream.query_alive2

    def run_opt(src, dst):
        result = opt_action(src, dst)
        rounds[-1].update(opt_exit=result[0], opt_error=result[1], optimized=Path(dst).read_text())
        return result

    def verify(src, dst):
        result = tv_action(src, dst)
        rounds[-1].update(tv_out=result[0], tv_err=result[1])
        return result

    upstream.run_opt, upstream.query_alive2 = run_opt, verify
    sys.argv = ["launch_lpo.py", str(source), "-o", str(out), "--model", "codex-local"]
    if not cfg.get("context_sha256"):
        sys.argv.append("--no-patch")
    with (root / "launcher.log").open("w") as log, redirect_stdout(log):
        upstream.main()
    saved = (out / fname).exists()
    if not rounds or len(rounds) > upstream.RETRY_LIMIT+1:
        raise RuntimeError("Unexpected call count")
    save("saved" if saved else "not_saved")
    print("finished", flush=True)
