"""Run every self-check that needs no dataset, no keys and no network.
    python tests/run_checks.py
Exits non-zero if any check fails. The checks that read $ORCH_WORK_DIR are listed in tests/README.md.
"""
import subprocess
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
OFFLINE = [
    "check_claims.py", "check_eval_quotes.py", "check_fixedoptions.py", "check_labels.py", "check_oneblock.py",
    "check_providers.py", "check_recovery.py", "check_test_terms.py", "check_unit_backstop.py", "check_visual.py",
]

failed = []
for name in OFFLINE:
    r = subprocess.run([sys.executable, str(HERE / name)], capture_output=True, text=True, encoding="utf-8")
    print(("ok   " if r.returncode == 0 else "FAIL ") + name)
    if r.returncode:
        failed.append(name)
        print(r.stdout[-2000:] + r.stderr[-2000:])
print(f"{len(OFFLINE) - len(failed)}/{len(OFFLINE)} passed")
sys.exit(1 if failed else 0)
