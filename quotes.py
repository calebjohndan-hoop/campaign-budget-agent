"""Quote verification and number parsing. The model supplies quotes; code supplies the numbers."""
import datetime as dt
import re

_TRANS = str.maketrans({"‘": "'", "’": "'", "“": '"', "”": '"', "–": "-", "—": "-",
                        " ": " ", "…": "..."})
WORDS = {"zero": 0, "one": 1, "two": 2, "three": 3, "four": 4, "five": 5, "six": 6, "seven": 7, "eight": 8,
         "nine": 9, "ten": 10, "eleven": 11, "twelve": 12, "fourteen": 14, "fifteen": 15, "twenty": 20,
         "thirty": 30}
MONTHS = {m: i for i, m in enumerate(["jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov",
                                      "dec"], start=1)}


def norm(s):
    return " ".join((s or "").translate(_TRANS).split()).casefold()


def verify(quote, source_text):
    """True if `quote` appears verbatim (modulo quote marks, dashes, spacing, case) in the source."""
    q = norm(quote).strip(" .\"'")
    return len(q) >= 4 and q in norm(source_text)


_MONEY = re.compile(r"\$\s?(\d[\d,]*(?:\.\d+)?)")
_NUM = re.compile(r"(?<![\w$.])(\d[\d,]*(?:\.\d+)?)(?![\w])")
_ISO = re.compile(r"\b(20\d\d)-(\d\d)-(\d\d)\b")
_MD = re.compile(r"\b(jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec)[a-z]*\.?\s+(\d{1,2})(?:st|nd|rd|th)?\b", re.I)


def _f(s):
    return float(s.replace(",", ""))


def parse(role, quote, year):
    """Exactly one value of the role's kind from the quote, else (None, reason)."""
    q = quote.translate(_TRANS)
    if role in MONEY_ROLES:
        found = _MONEY.findall(q)
        return (_f(found[0]), None) if len(found) == 1 else (None, f"{len(found)} dollar amounts in quote")
    if role in DATE_ROLES:
        dates = [dt.date(int(y), int(m), int(d)) for y, m, d in _ISO.findall(q)]
        dates += [dt.date(year, MONTHS[m.lower()[:3]], int(d)) for m, d in _MD.findall(q)]
        return (dates[0], None) if len(dates) == 1 else (None, f"{len(dates)} dates in quote")
    # counts and day spans: digits or number words, excluding any dollar amount
    stripped = _MONEY.sub(" ", q)
    nums = [_f(n) for n in _NUM.findall(stripped)]
    nums += [WORDS[w] for w in re.findall(r"[a-z]+", stripped.lower()) if w in WORDS]
    return (nums[0], None) if len(nums) == 1 else (None, f"{len(nums)} numbers in quote")


MONEY_ROLES = {"unit_value", "arm_price_each", "test_total_price", "one_time_fee", "incentive_per_outcome",
               "indivisible_block_usd"}
DATE_ROLES = {"test_start_date", "result_needed_by"}
COUNT_ROLES = {"delivery_days", "review_days", "sample_per_arm", "daily_assignment_per_arm", "available_per_arm",
               "arm_count"}
ROLES = sorted(MONEY_ROLES | DATE_ROLES | COUNT_ROLES)
