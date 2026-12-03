"""Run with docker exec -i timet-codex-bridge-1 python - < test/codex-inbox-smoke.py."""
import os
from pathlib import Path
import sys

# The sidecar runs in /app. A source checkout keeps the bridge in a sibling directory.
if Path(__file__).is_file():
    sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "codex-bridge"))

from bridge import Problem, check_inbox


def main():
    if os.geteuid() == 0:
        sys.exit("FAIL: run as the bridge service user to check effective permissions")
    host_inbox = Path(os.environ.get("TIMET_CODEX_CONTROL_DIR", "/atlas/control")) / "requests"
    inbox = Path(os.environ.get("TIMET_CODEX_REQUEST_DIR") or host_inbox)
    try:
        check_inbox(inbox, host_inbox)
    except (Problem, OSError) as error:
        reason = error.code if isinstance(error, Problem) else error.strerror
        sys.exit(f"FAIL: {reason} ({inbox})")
    print("PASS: non-root inbox create, fsync, atomic rename, host-view read and cleanup")


if __name__ == "__main__":
    main()
