import argparse
import os
import sys
from datetime import date
from pathlib import Path

if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Review the fixed judge canary seeds.")
    parser.add_argument("command", choices=("run",))
    parser.add_argument("--day", type=date.fromisoformat, default=date.today())
    worker = Path(__file__).with_name("lane_watch.py")
    if not worker.is_file():
        worker = worker.parent.parent / "overnight" / worker.name
    os.execv(sys.executable, [sys.executable, str(worker), str(parser.parse_args().day)])
