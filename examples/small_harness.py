"""An example of a small harness. It runs one made-up agent task and writes AtKit's events as it goes: the agent adds a
file, checks it with a command, calls its work ready, and the work goes to review.

    python examples/small_harness.py events
    python examples/host_app.py events report
"""

import argparse
from pathlib import Path
import subprocess
import sys
import tempfile
import uuid

import atkit

CODE = """def greet(name):
    return f"Hello, {name}!"
"""
CHECK = "from greet import greet; assert greet('Ada') == 'Hello, Ada!'"


def main():
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("events", type=Path, help="The folder to write the events to")
    args = parser.parse_args()
    writer = atkit.Writer(args.events, f"add-greeting-{uuid.uuid4().hex[:8]}")  # a new task each time it is run
    writer.write("turn_start", 1, model="model-a", started_by="person")
    writer.write("message", 1, mode="start")
    writer.write("stage", 1, stage="working")
    with tempfile.TemporaryDirectory() as folder:
        writer.write("call_start", 1, id="c1", type="tool", name="edit")
        (Path(folder) / "greet.py").write_text(CODE)
        # What the call changed, from the text before and after it. The events get fingerprints and none of the text.
        writer.write("call_end", 1, id="c1", failed=False, **atkit.wrote({"greet.py": (None, CODE)}))

        writer.write("call_start", 1, id="c2", type="command", name="python", check=True)
        done = subprocess.run([sys.executable, "-c", CHECK], cwd=folder)
        writer.write("call_end", 1, id="c2", failed=done.returncode != 0, wrote=False)
    writer.write("result", 1, ready=True)  # with commit="..." when the agent made one
    writer.write("turn_end", 1, outcome="completed")
    writer.write("stage", 1, stage="review")
    print(f"The events are in {writer.path}")


if __name__ == "__main__":
    main()
