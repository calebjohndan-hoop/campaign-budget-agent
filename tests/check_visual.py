"""A visual detail counts only against the cached observations of the ad it is about."""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from agent import _seen  # noqa: E402

obs = [{"ad_id": "ad_101", "description": "Two layered matcha drinks in plastic cups", "on_screen_text": ["earthy, creamy, smooth"]},
       {"ad_id": "ad_102", "description": "Polaroid photos of a milk tea", "on_screen_text": ["layered,", "creamy,", "indulgent"]}]
assert _seen("layered, creamy, indulgent", obs) == "ad_102"              # new-creative idea: source is the ad it was seen on
assert _seen("layered, creamy, indulgent", obs, "ad_101") is None         # not on ad_101: the claim is not backed
assert _seen("earthy, creamy, smooth", obs, "ad_101") == "ad_101"
assert _seen("a purple blind at a postal booth", obs) is None             # invented detail
print("PASS check_visual")
