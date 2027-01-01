#!/usr/bin/env python3
"""Host compilation/regression of the pure AI -> X-T4 mapping helper."""
from pathlib import Path
import subprocess
import tempfile

ROOT = Path(__file__).resolve().parent.parent

def main() -> int:
    with tempfile.TemporaryDirectory(prefix="ai-xt4-map-") as td:
        exe = Path(td) / "map-test"
        subprocess.run([
            "/usr/bin/clang", "-O2", "-I", str(ROOT / "firmware" / "ai_af"),
            str(ROOT / "tools" / "ai_af_xt4_map_host.c"), "-o", str(exe)
        ], check=True)
        subprocess.run([str(exe)], check=True)
    return 0

if __name__ == "__main__":
    raise SystemExit(main())
