"""A1 visibility: every case where provisional rule A1 (latest limit row wins) decides a cap carries a code-built note
in its CSV rationale naming the applied row and the row it replaced.

  python tests/check_a1_note.py [output.csv]   (default: config.OUTPUT_CSV)
"""
import csv
import sys
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.stdout.reconfigure(encoding="utf-8")
from config import OUTPUT_CSV, SCORED_REQUESTS  # noqa: E402
from plan import a1_note  # noqa: E402
from tools.bundle import gather  # noqa: E402
from tools.requests import load_requests  # noqa: E402

EXPECTED = ["case_100", "case_205", "case_313", "case_319", "case_328", "case_404", "case_618", "case_631"]
csv.field_size_limit(10**9)
rows = {r["case_id"]: r for r in csv.DictReader(open(sys.argv[1] if len(sys.argv) > 1 else OUTPUT_CSV,
                                                     encoding="utf-8"))}
found = []
for req in load_requests(SCORED_REQUESTS):
    b = gather(req)
    note = a1_note(b)
    if "A1_decisive" in b["provisional_tags"]:
        found.append(req["case_id"])
        assert note, f"{req['case_id']}: A1 decides a cap but no note was built"
        assert note in rows[req["case_id"]]["rationale"], f"{req['case_id']}: note missing from the CSV rationale"
        print(f"{req['case_id']}: {note}")
    else:
        assert not note and "applied as the latest row in force" not in rows[req["case_id"]]["rationale"], req["case_id"]
assert found == EXPECTED, found
print(f"A1 note: PASS ({len(found)} cases)")
