from __future__ import annotations

import html
import re
import unicodedata

from .models import WorkMode

# ---------------------------------------------------------------------------
# Text folding & phrase matching
# ---------------------------------------------------------------------------

_WORD_CHARS = "a-z0-9\u0430-\u044f"


def fold(text: str) -> str:
    """Lowercase, strip diacritics and fold umlaut spellings.

    Makes "München", "Muenchen", "munchen" and "MÜNCHEN" comparable.
    """
    if not text:
        return ""
    t = unicodedata.normalize("NFKD", text.casefold())
    t = "".join(ch for ch in t if not unicodedata.combining(ch))
    t = t.replace("ß", "ss").replace("ё", "е")
    for old, new in (("ae", "a"), ("oe", "o"), ("ue", "u")):
        t = t.replace(old, new)
    return t


def contains_phrase(folded_text: str, folded_phrase: str) -> bool:
    """Whole-word-ish substring check on already folded strings."""
    if not folded_phrase:
        return False
    pattern = rf"(?<![{_WORD_CHARS}]){re.escape(folded_phrase)}(?![{_WORD_CHARS}])"
    return re.search(pattern, folded_text) is not None


# ---------------------------------------------------------------------------
# HTML -> plain text
# ---------------------------------------------------------------------------

_TAG_RE = re.compile(r"<[^>]+>")
_BLOCK_END_RE = re.compile(r"(?i)<br\s*/?>|</p>|</li>|</div>|</h[1-6]>|</tr>")
_SCRIPT_STYLE_RE = re.compile(r"(?is)<(script|style)\b.*?</\1>")


_INLINE_TAG_RE = re.compile(
    r"(?i)</?(?:a|b|i|u|s|em|strong|span|code|small|sub|sup|mark|font|label)\b[^>]*>"
)


def html_to_text(value: str) -> str:
    """Convert (possibly escaped) HTML to readable plain text."""
    if not value:
        return ""
    text = html.unescape(value)
    text = _SCRIPT_STYLE_RE.sub(" ", text)
    text = _BLOCK_END_RE.sub("\n", text)
    text = _INLINE_TAG_RE.sub("", text)
    text = _TAG_RE.sub(" ", text)
    text = html.unescape(text)
    text = text.replace("\xa0", " ")
    text = re.sub(r"[ \t\r\f\v]+\n", "\n", text)
    text = re.sub(r"[ \t\r\f\v]+", " ", text)
    text = re.sub(r" ?\n ?", "\n", text)
    text = re.sub(r"\n{2,}", "\n", text)
    return text.strip()


# ---------------------------------------------------------------------------
# Work mode detection
# ---------------------------------------------------------------------------

_RE_NO_REMOTE = re.compile(
    r"no\s+remote|not\s+remote|remote\s+is\s+not|без\s+удал[её]нк|"
    r"удал[её]нн\w*\s+формат\s+не\s+предусмотрен",
    re.IGNORECASE,
)
_RE_HYBRID = re.compile(r"\bhybrid\w*\b|гибрид", re.IGNORECASE)
_RE_REMOTE = re.compile(
    r"\bremote\b|\bwork\s+from\s+home\b|\bhome[\s-]?office\b|\bwfh\b|"
    r"удал[её]н|дистанц",
    re.IGNORECASE,
)
_RE_ONSITE = re.compile(
    r"\bon[\s-]?site\b|\boffice\b|\boffice[\s-]based\b|в\s+офисе|\bофис\b|"
    r"только\s+офис|vor\s+ort|pr[äa]senz",
    re.IGNORECASE,
)


def detect_work_mode(text: str) -> WorkMode:
    """Infer work mode from free text / location strings.

    Priority: hybrid -> remote (unless explicitly denied) -> onsite -> unknown.
    """
    if not text:
        return WorkMode.UNKNOWN
    if _RE_HYBRID.search(text):
        return WorkMode.HYBRID
    if _RE_REMOTE.search(text) and not _RE_NO_REMOTE.search(text):
        return WorkMode.REMOTE
    if _RE_ONSITE.search(text):
        return WorkMode.ONSITE
    return WorkMode.UNKNOWN


_RE_REMOTE_RESTRICTION = re.compile(
    r"^(?:fully\s+)?remote(?:\s+work|\s+position)?\s*"
    r"(?:[-–—:]\s*(?P<region>[^\n;]{2,60})|\((?P<note>[^)\n]{2,80})\))",
    re.IGNORECASE,
)


def remote_restriction(text: str) -> str | None:
    """Extract a location restriction stated next to 'Remote' at the start of a line.

    Examples: 'Remote work (Poland or Georgia)' -> 'Poland or Georgia',
    'Remote - United States' -> 'United States'.
    """
    if not text:
        return None
    for raw_part in re.split(r"[\n;]+", text):
        part = raw_part.strip()
        if not part:
            continue
        m = _RE_REMOTE_RESTRICTION.match(part)
        if m:
            value = m.group("region") or m.group("note") or ""
            value = value.strip().rstrip(".")
            if value:
                return re.sub(r"\s+", " ", value)
    return None


# ---------------------------------------------------------------------------
# Telegram channel post helpers
# ---------------------------------------------------------------------------

_HASHTAG_RE = re.compile(r"#[^\s#]+")

_META_WORDS = {
    "worldwide", "world", "europe", "european union", "usa", "us", "uk", "global",
    "anywhere", "remote", "hybrid", "onsite", "office", "eu", "emea", "apac",
    "latam", "asia", "africa", "canada", "germany", "cyprus", "relocation",
}

_TITLE_CUT_RE = re.compile(r"\s(?:—|–|\||-|в|во|at|is)\s+", re.IGNORECASE)


def is_meta_line(line: str) -> bool:
    """True for lines that only contain hashtags, emoji or a region/mode word."""
    stripped = _HASHTAG_RE.sub(" ", line)
    stripped = re.sub(r"[^\w]+", "", stripped, flags=re.UNICODE)
    if not stripped:
        return True
    return fold(stripped) in _META_WORDS


def derive_title(text: str, max_len: int = 160) -> str:
    """Best-effort vacancy title from a free-form Telegram post."""
    for raw in text.splitlines():
        line = raw.strip()
        if not line or is_meta_line(line):
            continue
        line = re.sub(r"^[^\w(]+", "", line, flags=re.UNICODE).strip()
        if not line:
            continue
        m = _TITLE_CUT_RE.search(line)
        if m and m.start() >= 3:
            line = line[: m.start()]
        return line.strip()[:max_len]
    return ""


def extract_hashtags(text: str) -> list[str]:
    return [h.lstrip("#").lower() for h in _HASHTAG_RE.findall(text or "")]
