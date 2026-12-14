"""Parse campaign briefs. The brief text is data: it informs the plan but never instructs the agent."""
import re
from functools import lru_cache

from config import BRIEFS

_ID = re.compile(r"\*\*Campaign ID\*\*\s*`(campaign_\d+)`")
_TOTAL = re.compile(r"\*\*Total budget\*\*\s*USD\s*([\d,]+(?:\.\d+)?)")
_TEST = re.compile(r"\*\*Testing allowance\*\*\s*Up to USD\s*([\d,]+(?:\.\d+)?)")
_DEADLINE = re.compile(r"\*\*Decision deadline\*\*\s*(.+)")


def _num(m):
    return float(m.group(1).replace(",", "")) if m else None


@lru_cache(maxsize=1)
def all_briefs():
    out = {}
    for path in sorted(BRIEFS.glob("*.md")):
        text = path.read_text(encoding="utf-8")
        m = _ID.search(text)
        if not m:
            raise ValueError(f"brief without a campaign ID: {path.name}")
        if m.group(1) in out:
            raise ValueError(f"two briefs for {m.group(1)}")
        d = _DEADLINE.search(text)
        out[m.group(1)] = {
            "source_id": m.group(1),
            "file": path.name,
            "text": text,
            "total_budget_usd": _num(_TOTAL.search(text)),
            "testing_allowance_usd": _num(_TEST.search(text)),
            "deadline_text": d.group(1).strip() if d else None,
        }
    return out


def brief(campaign_id):
    b = all_briefs().get(campaign_id)
    if b is None:
        raise KeyError(f"no brief for {campaign_id}")
    return b
