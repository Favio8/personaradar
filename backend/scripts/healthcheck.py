"""Usage: python scripts/healthcheck.py <process_pattern>

Reads /proc/<pid>/cmdline and exits 0 if a process matches the pattern.

Designed as a zero-dependency healthcheck for Docker containers.
"""

import os
import re
import sys


def main() -> None:
    if len(sys.argv) < 2:
        sys.exit(1)
    target = re.compile(sys.argv[1])
    own_pid = str(os.getpid())

    for entry in os.listdir("/proc"):
        if not entry.isdigit() or entry == own_pid:
            continue
        try:
            with open(f"/proc/{entry}/cmdline") as f:
                cmdline = f.read().replace("\0", " ")
        except OSError:
            continue
        if target.search(cmdline):
            sys.exit(0)

    sys.exit(1)


if __name__ == "__main__":
    main()
