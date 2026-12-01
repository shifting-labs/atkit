"""An example of a host application. It runs AtKit on a folder of events, reads the JSON files the report is saved as,
and shows them its own way. A host in any language can do the same: it needs to run one command and read four files.

    python examples/host_app.py events report
"""

import argparse
import json
from pathlib import Path
import subprocess
import sys


def main():
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("events", type=Path, help="The folder of events")
    parser.add_argument("report", type=Path, help="The folder to save the report in")
    args = parser.parse_args()
    # Installed, the command is `atkit report`. A failing exit code means that the files were not all written.
    command = [sys.executable, "-m", "atkit.cli", "report", str(args.events), "--out", str(args.report)]
    done = subprocess.run(command, capture_output=True, text=True)
    if done.returncode:
        sys.exit(f"the report was not made: {done.stderr.strip()}")
    tables = {name: json.loads((args.report / f"{name}.json").read_text(encoding="utf-8")) for name in ("summary", "results", "work", "calls")}
    if {(table["format"], table["version"]) for table in tables.values()} != {("atkit-report", 1)}:
        sys.exit("this host does not know this version of the report")
    if len({table["made"] for table in tables.values()}) > 1:
        sys.exit("the files are from two runs: read them again")

    counts, share = tables["summary"]["results"], tables["summary"]["kept_share"]
    print(f"{counts['all']} results: {counts['kept']} kept, {counts['not_kept']} not kept, {counts['not_clear']} not clear")
    # Not known is null, and a host must not show it as zero.
    known = "not known" if share["value"] is None else f"{share['value']:.0f}%" + ("" if share["low"] is None else f" ({share['low']:.0f} to {share['high']:.0f})")
    print(f"kept share: {known}, of {share['out_of']} decided")
    for row in tables["results"]["rows"]:
        print(f"  {row['task']}: {row['label']}, check {row['signals']['check']}")
    for row in tables["work"]["rows"]:
        print(f"  {row['task']}: in {row['stage']}, {row['state']}")


if __name__ == "__main__":
    main()
