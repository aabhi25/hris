"""Small helpers: Excel-compatible rounding, month handling, formatting."""
from __future__ import annotations

import calendar
import datetime as dt
import math
from decimal import Decimal, ROUND_HALF_UP, ROUND_UP


def _dec(x: float) -> Decimal:
    # Excel works to 15 significant digits; this avoids 2.4999999999 artefacts.
    return Decimal(f"{x:.15g}")


def xround(x: float, digits: int = 0) -> float:
    """Excel ROUND: half away from zero."""
    q = Decimal(1).scaleb(-digits)
    d = _dec(x)
    r = abs(d).quantize(q, rounding=ROUND_HALF_UP)
    r = r if d >= 0 else -r
    return int(r) if digits == 0 else float(r)


def xroundup(x: float, digits: int = 0) -> float:
    """Excel ROUNDUP: away from zero."""
    q = Decimal(1).scaleb(-digits)
    d = _dec(x)
    r = abs(d).quantize(q, rounding=ROUND_UP)
    r = r if d >= 0 else -r
    return int(r) if digits == 0 else float(r)


def xceiling(x: float, step: float) -> float:
    """Excel CEILING(x, step) for positive numbers."""
    if not step:
        return x
    n = _dec(x) / _dec(step)
    return float(math.ceil(n) * _dec(step))


# ---------------------------------------------------------------- months

def month_start(d) -> str:
    """Any date / 'YYYY-MM-DD' / 'YYYY-MM' -> 'YYYY-MM-01'."""
    if d is None or d == "":
        return ""
    if isinstance(d, (dt.date, dt.datetime)):
        return f"{d.year:04d}-{d.month:02d}-01"
    s = str(d)
    return s[:7] + "-01"


def parse_date(v) -> dt.date | None:
    if v in (None, ""):
        return None
    if isinstance(v, dt.datetime):
        return v.date()
    if isinstance(v, dt.date):
        return v
    s = str(v).strip()
    for fmt in ("%Y-%m-%d", "%d-%m-%Y", "%d/%m/%Y", "%d.%m.%Y", "%d-%b-%Y", "%d %b %Y", "%Y-%m-%d %H:%M:%S",
                "%Y-%m"):
        try:
            return dt.datetime.strptime(s, fmt).date()
        except ValueError:
            pass
    return None


def iso(v) -> str | None:
    d = parse_date(v)
    return d.isoformat() if d else None


def days_in_month(month: str) -> int:
    y, m = int(month[:4]), int(month[5:7])
    return calendar.monthrange(y, m)[1]


def month_end(month: str) -> str:
    return f"{month[:7]}-{days_in_month(month):02d}"


def add_months(month: str, n: int) -> str:
    y, m = int(month[:4]), int(month[5:7]) - 1 + n
    y += m // 12
    m = m % 12 + 1
    return f"{y:04d}-{m:02d}-01"


def month_label(month: str, long: bool = False) -> str:
    if not month:
        return ""
    d = dt.date(int(month[:4]), int(month[5:7]), 1)
    return d.strftime("%B %Y" if long else "%b %Y")


def fy_of(month: str) -> int:
    """Financial-year start year for a month (April-March)."""
    y, m = int(month[:4]), int(month[5:7])
    return y if m >= 4 else y - 1


def fy_months(fy_start_year: int) -> list[str]:
    return [add_months(f"{fy_start_year}-04-01", i) for i in range(12)]


def fy_label(fy_start_year: int) -> str:
    return f"{fy_start_year}-{str(fy_start_year + 1)[2:]}"


def fmt_date(v) -> str:
    d = parse_date(v)
    return d.strftime("%d-%m-%Y") if d else ""


# ---------------------------------------------------------------- money

def inr(x, decimals: int = 0) -> str:
    """Indian digit grouping: 12,34,567."""
    if x in (None, ""):
        return ""
    neg = x < 0
    x = abs(float(x))
    whole = int(x)
    frac = f"{x - whole:.{decimals}f}"[1:] if decimals else ""
    s = str(whole)
    if len(s) > 3:
        head, tail = s[:-3], s[-3:]
        parts = []
        while len(head) > 2:
            parts.insert(0, head[-2:])
            head = head[:-2]
        if head:
            parts.insert(0, head)
        s = ",".join(parts) + "," + tail
    return ("-" if neg else "") + s + frac


_ONES = ["", "One", "Two", "Three", "Four", "Five", "Six", "Seven", "Eight", "Nine", "Ten",
         "Eleven", "Twelve", "Thirteen", "Fourteen", "Fifteen", "Sixteen", "Seventeen",
         "Eighteen", "Nineteen"]
_TENS = ["", "", "Twenty", "Thirty", "Forty", "Fifty", "Sixty", "Seventy", "Eighty", "Ninety"]


def _two(n: int) -> str:
    if n < 20:
        return _ONES[n]
    return (_TENS[n // 10] + (" " + _ONES[n % 10] if n % 10 else "")).strip()


def _three(n: int) -> str:
    h, r = divmod(n, 100)
    out = []
    if h:
        out.append(_ONES[h] + " Hundred")
    if r:
        out.append(("and " if h else "") + _two(r))
    return " ".join(out)


def rupees_in_words(amount) -> str:
    n = int(round(float(amount or 0)))
    if n == 0:
        return "Rupees Zero Only"
    parts = []
    crore, n = divmod(n, 10_000_000)
    lakh, n = divmod(n, 100_000)
    thousand, n = divmod(n, 1000)
    if crore:
        parts.append(_three(crore) + " Crore")
    if lakh:
        parts.append(_two(lakh) + " Lakh")
    if thousand:
        parts.append(_two(thousand) + " Thousand")
    if n:
        parts.append(_three(n))
    return "Rupees " + " ".join(parts) + " Only"


def worker_code(w) -> str:
    """The code shown everywhere: the client's employee code, or our KJS ID when there is none."""
    get = w.get if hasattr(w, "get") else (lambda k: w[k] if k in w.keys() else None)
    return (get("code") or "").strip() or (get("emp_id") or "")


def worker_name(w) -> str:
    """Name shown on screens: as printed on the client's attendance sheet, else the worker's own name."""
    get = w.get if hasattr(w, "get") else (lambda k: w[k] if k in w.keys() else None)
    return (get("client_name_alias") or "").strip() or (get("name") or "")


def clean_code(v) -> str:
    """Employee codes arrive as numbers, floats or text: normalise to text."""
    if v is None:
        return ""
    if isinstance(v, float) and v.is_integer():
        v = int(v)
    return str(v).strip()


def num(v, default=0.0) -> float:
    if v in (None, ""):
        return default
    try:
        return float(v)
    except (TypeError, ValueError):
        return default
