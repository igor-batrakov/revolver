"""Concurrent writes to limits.json: 40 processes each write their own key; none is lost, the file stays whole.
Run: python3 tests/concurrent_state.py <repository root>; XDG_STATE_HOME comes from the test environment."""
import json
import multiprocessing
import os
import sys
import time

sys.path.insert(0, sys.argv[1])
from revolver import state  # noqa: E402

N = 40


def worker(i: int) -> None:
    for _ in range(5):
        state.set_limit(f"k{i}", int(time.time()) + 600 + i, f"proc {i}")


if __name__ == "__main__":
    procs = [multiprocessing.Process(target=worker, args=(i,)) for i in range(N)]
    for p in procs:
        p.start()
    for p in procs:
        p.join()
    with open(state.path()) as f:
        data = json.load(f)
    missing = [i for i in range(N) if f"k{i}" not in data]
    leftovers = [n for n in os.listdir(state.state_dir()) if n.startswith(".limits-")]
    if missing or leftovers or any(p.exitcode for p in procs):
        print(f"lost {missing}, temporary files {leftovers}")
        sys.exit(1)
    print(f"ok: {N} keys")
