"""Understand what a document says: its type, dates and deadlines, amounts, rooms.

Pure Python, no AWS calls, so it runs inside the worker Lambda and is easy to
unit-test. Handles English and Hindi (Devanagari) text, Indian date order
(day/month/year), and dates written without a year.
"""

import re
from datetime import date, datetime, timedelta, timezone

IST = timezone(timedelta(hours=5, minutes=30))

# ------------------------------------------------------------------ helpers

DEVANAGARI_DIGITS = str.maketrans("०१२३४५६७८९", "0123456789")
DEVANAGARI_CHAR = re.compile(r"[ऀ-ॿ]")

MONTHS = {
    "january": 1, "jan": 1, "february": 2, "feb": 2, "march": 3, "mar": 3,
    "april": 4, "apr": 4, "may": 5, "june": 6, "jun": 6, "july": 7, "jul": 7,
    "august": 8, "aug": 8, "september": 9, "sept": 9, "sep": 9, "october": 10,
    "oct": 10, "november": 11, "nov": 11, "december": 12, "dec": 12,
    # Hindi
    "जनवरी": 1, "फरवरी": 2, "फ़रवरी": 2, "मार्च": 3, "अप्रैल": 4, "मई": 5, "जून": 6,
    "जुलाई": 7, "अगस्त": 8, "सितंबर": 9, "सितम्बर": 9, "अक्टूबर": 10, "अक्तूबर": 10,
    "नवंबर": 11, "नवम्बर": 11, "दिसंबर": 12, "दिसम्बर": 12,
}
MONTH_ALT = "|".join(sorted((re.escape(m) for m in MONTHS), key=len, reverse=True))
ORD = r"(?:st|nd|rd|th)?"

DATE_PATTERNS = [
    # 1 December 2026, 1st Dec, 1 दिसंबर 2026
    re.compile(rf"(?<!\d)(?P<d>\d{{1,2}}){ORD}\.?\s*(?:of\s+)?(?P<m>{MONTH_ALT})\.?,?(?:\s+(?P<y>\d{{4}}))?(?![\wऀ-ॿ])", re.I),
    # December 1, 2026 / Dec 1st
    re.compile(rf"(?<![\wऀ-ॿ])(?P<m>{MONTH_ALT})\.?\s+(?P<d>\d{{1,2}}){ORD}(?:,?\s+(?P<y>\d{{4}}))?(?!\d)", re.I),
    # 2026-12-01
    re.compile(r"(?<!\d)(?P<y>\d{4})-(?P<mn>\d{1,2})-(?P<d>\d{1,2})(?!\d)"),
    # 01/12/2026, 1-12-26, 01.12.2026 (Indian order: day first)
    re.compile(r"(?<!\d)(?P<d>\d{1,2})[/.\-](?P<mn>\d{1,2})[/.\-](?P<y>\d{2,4})(?!\d)"),
]

TIME_PATTERN = re.compile(
    r"(?<!\d)(?P<h>\d{1,2})(?:[:.](?P<min>\d{2}))?\s*(?P<ampm>a\.?\s?m\.?|p\.?\s?m\.?)(?![a-z])"
    r"|(?<![\d/.\-:])(?P<h24>[01]?\d|2[0-3]):(?P<min24>[0-5]\d)(?![\d:])",
    re.I,
)

AMOUNT_PATTERN = re.compile(
    r"(?:(?:rs|inr)\.?\s*|₹\s*|रु\.?\s*|रुपये\s*)(?P<amt>\d[\d,]*(?:\.\d{1,2})?)"
    r"|(?P<amt2>\d[\d,]*(?:\.\d{1,2})?)\s*(?:rupees|/-|रुपये)",
    re.I,
)

ROOM_PATTERN = re.compile(
    r"(?i:\b(?P<kw>room|lab|hall|lt|block))\s*(?i:no\.?\s*)?[-:]?\s*(?P<r>[A-Z]{0,2}\d{1,4}[A-Z]?)\b"
    r"|\b(?P<r2>[A-Z]{1,2}\d{3})\b",
)

DEADLINE_WORDS = [
    "due", "deadline", "last date", "before", "by ", "till", "until", "submit",
    "submission", "register", "registration", "apply", "pay ", "payment", "return",
    "अंतिम तिथि", "अन्तिम तिथि", "से पहले", "तक", "जमा",
]
EVENT_WORDS = [
    "begin", "start", "commence", "held", "scheduled", " on ", "from", "meet",
    "exam", "examination", "will be", "timing", "open", "closed", "holiday",
    "परीक्षा", "आयोजित", "शुरू", "प्रारंभ", "होगी", "होगा", "बंद", "खुला",
]

DOC_TYPES = {
    "receipt": ["receipt", "invoice", "amount paid", "paid", "total", "gst", "transaction",
                "payment", "bill", "रसीद", "भुगतान", "राशि"],
    "exam": ["exam", "examination", "admit card", "hall ticket", "date sheet", "datesheet",
             "evaluation", "quiz", "परीक्षा", "प्रवेश पत्र"],
    "schedule": ["schedule", "timetable", "time table", "lab", "lecture", "class",
                 "slot", "assignment", "समय सारणी"],
    "event": ["club", "workshop", "seminar", "fest", "competition", "hackathon", "event",
              "webinar", "meet", "welcome", "placement", "drive", "interview", "internship",
              "recruitment", "कार्यक्रम", "प्रतियोगिता"],
    "notice": ["notice", "circular", "announcement", "hereby", "informed", "students are",
               "warden", "hostel", "library", "सूचना", "सूचित", "छात्र", "छात्रावास"],
}
DOC_TYPE_LABEL = {"receipt": "Receipt", "exam": "Exam", "schedule": "Schedule",
                  "event": "Event", "notice": "Notice", "other": "Other"}


def keyword_regex(words):
    """Match a keyword only at the start of a word, so "तक" (until) does not match
    inside "पुस्तकालय" (library). Hindi words must also end at a word boundary;
    English ones may continue, so "begin" also matches "begins"."""
    parts = []
    for w in words:
        w = w.strip()
        tail = r"(?![ऀ-ॿ])" if DEVANAGARI_CHAR.search(w) else ""
        parts.append(rf"(?<![\wऀ-ॿ]){re.escape(w)}{tail}")
    return re.compile("|".join(parts), re.I)


def normalise(text):
    return (text or "").translate(DEVANAGARI_DIGITS)


def detect_language(text):
    letters = [c for c in text if c.isalpha()]
    if not letters:
        return "unknown"
    hindi = sum(1 for c in letters if DEVANAGARI_CHAR.match(c))
    share = hindi / len(letters)
    if share > 0.6:
        return "hi"
    if share > 0.1:
        return "mixed"
    return "en"


def classify(text):
    title = " ".join(text.splitlines()[:2])
    scores = {}
    for doc_type, pattern in DOC_TYPE_RES.items():
        score = len(pattern.findall(text))
        score += 3 * len(set(m.lower() for m in pattern.findall(title)))  # the heading counts most
        scores[doc_type] = score
    best = max(scores, key=scores.get)
    return best if scores[best] > 0 else "other"


DEADLINE_RE = keyword_regex(DEADLINE_WORDS)
EVENT_RE = keyword_regex(EVENT_WORDS)
DOC_TYPE_RES = {doc_type: keyword_regex(words) for doc_type, words in DOC_TYPES.items()}


def _year_for(day, month, reference):
    """A date without a year means the next occurrence near the document date."""
    candidate = date(reference.year, month, day)
    if candidate < reference - timedelta(days=60):
        candidate = date(reference.year + 1, month, day)
    return candidate


def _to_date(match, reference):
    groups = match.groupdict()
    try:
        day = int(groups["d"])
        if groups.get("m"):
            month = MONTHS[groups["m"].lower()]
        else:
            month = int(groups["mn"])
            if month > 12 and day <= 12:  # written month-first
                day, month = month, day
        year = groups.get("y")
        if year:
            year = int(year)
            if year < 100:
                year += 2000
            if not 2000 <= year <= 2100:
                return None
            return date(year, month, day)
        return _year_for(day, month, reference)
    except (ValueError, KeyError, TypeError):
        return None


def _time_in(line):
    m = TIME_PATTERN.search(line)
    if not m:
        return ""
    if m.group("h24") is not None:
        return f"{int(m.group('h24')):02d}:{m.group('min24')}"
    hour, minute = int(m.group("h")), int(m.group("min") or 0)
    if hour > 12 or minute > 59:
        return ""
    is_pm = m.group("ampm").lower().startswith("p")
    if is_pm and hour != 12:
        hour += 12
    if not is_pm and hour == 12:
        hour = 0
    return f"{hour:02d}:{minute:02d}"


def _kind(line, doc_type):
    if doc_type == "receipt":
        return "date"
    if DEADLINE_RE.search(line):
        return "deadline"
    if EVENT_RE.search(line) or doc_type in ("exam", "event", "schedule"):
        return "event"
    return "date"


def _clean_title(line):
    line = re.sub(r"\s+", " ", line).strip(" .,:;-।|")
    return line[:100]


def extract_dates(text, doc_type, reference):
    found, seen = [], set()
    for line in text.splitlines():
        if not line.strip():
            continue
        spans = []
        for pattern in DATE_PATTERNS:
            for m in pattern.finditer(line):
                if any(m.start() < e and s < m.end() for s, e in spans):
                    continue  # overlaps a date already found on this line
                when = _to_date(m, reference)
                if not when:
                    continue
                spans.append((m.start(), m.end()))
                key = when.isoformat()
                if key in seen:
                    continue
                seen.add(key)
                found.append({
                    "date": key,
                    "time": _time_in(line),
                    "kind": _kind(line, doc_type),
                    "title": _clean_title(line),
                })
    found.sort(key=lambda d: (d["date"], d["time"]))
    return found


def extract_amounts(text):
    out, seen = [], set()
    for m in AMOUNT_PATTERN.finditer(text):
        raw = (m.group("amt") or m.group("amt2") or "").rstrip(",.")
        try:
            value = float(raw.replace(",", ""))
        except ValueError:
            continue
        if value <= 0 or value in seen:
            continue
        seen.add(value)
        whole = int(value) == value
        out.append(f"₹{value:,.0f}" if whole else f"₹{value:,.2f}")
    return out[:10]


def extract_rooms(text):
    out = []
    for m in ROOM_PATTERN.finditer(text):
        if m.group("r"):
            room, keyword = m.group("r").upper(), m.group("kw").lower()
            if room.isdigit():
                room = f"LT-{room}" if keyword == "lt" else f"{keyword.capitalize()} {room}"
        else:
            room = m.group("r2").upper()
        if room not in out:
            out.append(room)
    return out[:10]


def analyze(text, reference=None):
    """Return everything the pipeline knows about a document's content."""
    text = normalise(text)
    if reference is None:
        reference = datetime.now(IST).date()
    doc_type = classify(text)
    dates = extract_dates(text, doc_type, reference)
    upcoming = [d for d in dates if d["kind"] in ("deadline", "event") and d["date"] >= reference.isoformat()]
    return {
        "docType": doc_type,
        "docTypeLabel": DOC_TYPE_LABEL[doc_type],
        "language": detect_language(text),
        "dates": dates,
        "amounts": extract_amounts(text),
        "rooms": extract_rooms(text),
        "nextDate": upcoming[0]["date"] if upcoming else "",
        "deadlineCount": len(upcoming),
    }
