from __future__ import annotations

import email
import hashlib
import imaplib
import logging
import os
import re
from dataclasses import dataclass, field
from email import policy
from email.utils import parseaddr
from typing import Iterable
from urllib.parse import parse_qs, urlparse

from bs4 import BeautifulSoup

from ..config import EmailAlertsConfig
from ..models import Job, WorkMode
from ..normalize import detect_work_mode
from .base import SourceError

log = logging.getLogger(__name__)

PROVIDERS = ("indeed", "stepstone", "linkedin", "xing")

_INVISIBLE_RE = re.compile(
    r"[\u00ad\u034f\u061c\u180e\u200b-\u200f\u202a-\u202e\u2060-\u2064\u2066-\u206f\ufeff]"
)
_SPACES_RE = re.compile(r"[\u00a0\u2000-\u200a\u202f\u205f\u3000]")


# ---------------------------------------------------------------------------
# MIME decoding
# ---------------------------------------------------------------------------

@dataclass
class ParsedEmail:
    from_header: str = ""
    subject: str = ""
    plain: str = ""
    html: str = ""
    message_id: str = ""


def decode_email(raw: bytes) -> ParsedEmail:
    """Decode a MIME message into text/plain and text/html alternatives."""
    msg = email.message_from_bytes(raw, policy=policy.default)
    plain_parts: list[str] = []
    html_parts: list[str] = []
    for part in msg.walk():
        if part.is_multipart():
            continue
        ctype = part.get_content_type()
        if ctype not in ("text/plain", "text/html"):
            continue
        try:
            content = part.get_content()
        except Exception:  # noqa: BLE001 - malformed part: best-effort decode
            payload = part.get_payload(decode=True) or b""
            charset = part.get_content_charset() or "utf-8"
            content = payload.decode(charset, errors="replace")
        if isinstance(content, bytes):
            content = content.decode("utf-8", errors="replace")
        if not isinstance(content, str):
            content = str(content)
        if ctype == "text/plain":
            plain_parts.append(content)
        else:
            html_parts.append(content)
    return ParsedEmail(
        from_header=str(msg.get("From") or ""),
        subject=str(msg.get("Subject") or ""),
        plain="\n".join(plain_parts),
        html="\n".join(html_parts),
        message_id=str(msg.get("Message-ID") or ""),
    )


def clean_line(value: str) -> str:
    """Remove invisible email preheader junk and collapse whitespace."""
    text = _INVISIBLE_RE.sub("", value or "")
    text = _SPACES_RE.sub(" ", text)
    return re.sub(r"\s+", " ", text).strip()


def clean_lines(text: str) -> list[str]:
    return [line for line in (clean_line(raw) for raw in (text or "").splitlines()) if line]


_FORWARD_MARKER_RE = re.compile(r"^-{2,}\s*Forwarded message\s*-{2,}\s*$", re.IGNORECASE | re.MULTILINE)
_BEGIN_FORWARD_RE = re.compile(r"^Begin forwarded message:\s*$", re.IGNORECASE | re.MULTILINE)


def split_forwarded(text: str) -> tuple[str, str]:
    """Return (header block, inner body) for an inline forwarded message.

    Handles Gmail's ``---------- Forwarded message ---------`` and Apple Mail's
    ``Begin forwarded message:``. Non-forwarded messages return ("", text).
    """
    source = text or ""
    match = _FORWARD_MARKER_RE.search(source) or _BEGIN_FORWARD_RE.search(source)
    if match is None:
        return "", source
    rest = source[match.end() :].lstrip("\r\n")
    parts = re.split(r"\r?\n[ \t]*\r?\n", rest, maxsplit=1)
    if len(parts) == 2:
        return parts[0], parts[1]
    return rest, ""


# ---------------------------------------------------------------------------
# Provider detection
# ---------------------------------------------------------------------------

_DOMAIN_NEEDLES: tuple[tuple[str, tuple[str, ...]], ...] = (
    ("indeed", ("indeed.com",)),
    ("linkedin", ("linkedin.com",)),
    ("stepstone", ("stepstone.de", "stepstone.com", "stepstone.at", "stepstone.be", "stepstone.nl")),
    ("xing", ("xing.com",)),
)


def _provider_from_text(text: str) -> str | None:
    low = (text or "").casefold()
    for provider, domains in _DOMAIN_NEEDLES:
        if any(domain in low for domain in domains):
            return provider
    return None


def detect_provider(parsed: ParsedEmail) -> str | None:
    """Detect Indeed / StepStone / LinkedIn from headers or the forwarded block."""
    from_name, from_addr = parseaddr(parsed.from_header)
    from_addr = from_addr.casefold()
    for provider, domains in _DOMAIN_NEEDLES:
        if any(domain in from_addr for domain in domains):
            return provider
    name_low = from_name.casefold()
    for provider in PROVIDERS:
        if provider in name_low:
            return provider

    forward_header, _ = split_forwarded(parsed.plain)
    provider = _provider_from_text(forward_header)
    if provider:
        return provider

    if parsed.html:
        soup = BeautifulSoup(parsed.html, "html.parser")
        attr = soup.select_one(".gmail_attr")
        if attr is not None:
            provider = _provider_from_text(attr.get_text(" ", strip=True))
            if provider:
                return provider
        for anchor in soup.find_all("a", href=True):
            provider = _provider_from_text(str(anchor.get("href") or ""))
            if provider:
                return provider
        provider = _provider_from_text(soup.get_text(" ", strip=True)[:2000])
        if provider:
            return provider

    return _provider_from_text(parsed.from_header) or _provider_from_text(parsed.plain[:2000])


# ---------------------------------------------------------------------------
# Platform parsers
# ---------------------------------------------------------------------------

def _semantic_digest(*parts: str) -> str:
    key = "|".join(clean_line(part).casefold() for part in parts)
    return hashlib.sha1(key.encode("utf-8")).hexdigest()[:16]


def _job(
    *,
    platform: str,
    source_job_id: str,
    company: str,
    title: str,
    url: str,
    location: str,
    description: str,
    work_mode: WorkMode,
    parsed: ParsedEmail,
) -> Job:
    return Job(
        source=f"email:{platform}",
        source_job_id=source_job_id,
        company=clean_line(company),
        title=clean_line(title),
        url=url,
        locations=[clean_line(location)] if clean_line(location) else [],
        work_mode=work_mode,
        description=description,
        raw={"platform": platform, "message_id": parsed.message_id, "subject": parsed.subject},
    )


def _parse_indeed(parsed: ParsedEmail) -> list[Job]:
    if not parsed.html:
        return []
    soup = BeautifulSoup(parsed.html, "html.parser")
    jobs: list[Job] = []
    seen: set[str] = set()
    for anchor in soup.find_all("a", href=True):
        href = str(anchor.get("href") or "").strip()
        if "/clk/dl" not in href or "indeed." not in href:
            continue
        title = clean_line(anchor.get_text(" ", strip=True))
        if not title:
            continue
        href = href.replace("&amp;", "&")
        row = anchor.find_parent("tbody")
        lines = clean_lines(row.get_text("\n", strip=True)) if row is not None else [title]
        if lines and lines[0] == title:
            rest = lines[1:]
        else:
            rest = [line for line in lines if line != title]
        company = rest[0] if rest else "Indeed"
        location = rest[1] if len(rest) > 1 else ""
        extra = rest[2:] if len(rest) > 2 else []
        jk = parse_qs(urlparse(href).query).get("jk", [""])[0]
        sid = jk or f"h-{_semantic_digest(title, company, location)}"
        if sid in seen:
            continue
        seen.add(sid)
        jobs.append(
            _job(
                platform="indeed",
                source_job_id=sid,
                company=company,
                title=title,
                url=href,
                location=location,
                description="\n".join(rest),
                work_mode=detect_work_mode(f"{location}\n{title}\n{company}"),
                parsed=parsed,
            )
        )
    return jobs


_LINKEDIN_JOB_RE = re.compile(r"/jobs/view/(\d+)")


def _parse_linkedin(parsed: ParsedEmail) -> list[Job]:
    if not parsed.html:
        return []
    soup = BeautifulSoup(parsed.html, "html.parser")
    jobs: list[Job] = []
    seen: set[str] = set()
    for anchor in soup.find_all("a", href=True):
        href = str(anchor.get("href") or "")
        match = _LINKEDIN_JOB_RE.search(href)
        if match is None:
            continue
        jid = match.group(1)
        if jid in seen:
            continue
        card = anchor.find_parent("tbody")
        lines = clean_lines(card.get_text("\n", strip=True)) if card is not None else []
        if len(lines) < 2:
            continue
        title = lines[0]
        company_loc = lines[1]
        parts = re.split(r"\s+[·•]\s+", company_loc, maxsplit=1)
        company = parts[0] if parts and parts[0] else "LinkedIn"
        if len(parts) > 1:
            location = parts[1]
        else:
            # Some LinkedIn update cards use separate company/location rows.
            location = lines[2] if len(lines) > 2 else ""
        seen.add(jid)
        jobs.append(
            _job(
                platform="linkedin",
                source_job_id=jid,
                company=company,
                title=title,
                url=f"https://www.linkedin.com/jobs/view/{jid}/",
                location=location,
                description="\n".join(lines[1:]),
                work_mode=detect_work_mode(f"{location}\n{title}"),
                parsed=parsed,
            )
        )
    return jobs


_STEPSTONE_META_PATTERNS = (
    re.compile(r"^\d[\d.,\-]*\+?\s*Mitarbeiter\b", re.IGNORECASE),
    re.compile(
        r"^(?:Feste Anstellung|Freiberuflich|Werkstudent|Praktikum|Ausbildung|Befristet(?:er Vertrag)?|"
        r"Teilzeit|Vollzeit|Minijob|Studentenjob|Honorarbasis)\b",
        re.IGNORECASE,
    ),
    re.compile(
        r"\b(?:Homeoffice|Hybrid|Vor Ort|Vollzeit|Teilzeit|Schicht|Außendienst|Reisebereitschaft)\b",
        re.IGNORECASE,
    ),
    re.compile(r"€|EUR\b", re.IGNORECASE),
    re.compile(
        r"^vor\s+\d+\s+(?:Stunden?|Tagen?|Wochen?|Monaten?|Jahren?)\b", re.IGNORECASE
    ),
)


def _is_stepstone_meta(line: str) -> bool:
    return any(pattern.search(line or "") for pattern in _STEPSTONE_META_PATTERNS)


def _stepstone_lines(parsed: ParsedEmail) -> tuple[list[str], "BeautifulSoup | None"]:
    """Clean StepStone alert lines, preferring the HTML part (plain is markdown-junk)."""
    if parsed.html:
        soup = BeautifulSoup(parsed.html, "html.parser")
        return clean_lines(soup.get_text("\n", strip=True)), soup
    _, inner = split_forwarded(parsed.plain)
    cleaned: list[str] = []
    for raw in inner.splitlines():
        line = clean_line(raw)
        if not line:
            continue
        # Gmail's plain-text rendering of HTML emails adds image alt markers and
        # wraps links in <...>; drop those artifacts so card text stays readable.
        if line.startswith("[image:") and line.endswith("]"):
            continue
        if line.startswith("<http") and line.endswith(">"):
            continue
        line = re.sub(r"^\[image:[^\]]*\]\s*", "", line)
        if line.startswith("*") and line.endswith("*") and len(line) > 2:
            line = line.strip("*").strip()
        if line:
            cleaned.append(line)
    return cleaned, None


def _stepstone_anchors(soup: BeautifulSoup | None) -> tuple[list[tuple[str, str]], list[str]]:
    """Return (non-empty (text, href), all stepstone click hrefs)."""
    anchors: list[tuple[str, str]] = []
    all_hrefs: list[str] = []
    if soup is None:
        return anchors, all_hrefs
    for anchor in soup.find_all("a", href=True):
        href = str(anchor.get("href") or "").strip()
        if "click.stepstone.de/f/a/" not in href:
            continue
        all_hrefs.append(href)
        text = clean_line(anchor.get_text(" ", strip=True))
        if text:
            anchors.append((text, href))
    return anchors, all_hrefs


def _stepstone_title_key(value: str) -> str:
    return clean_line(value).replace("…", "...").rstrip(". ").casefold()


def _find_stepstone_href(title: str, anchors: list[tuple[str, str]]) -> str:
    target = _stepstone_title_key(title)
    if not target:
        return ""
    for anchor_text, href in anchors:
        if _stepstone_title_key(anchor_text) == target:
            return href
    for anchor_text, href in anchors:
        candidate = _stepstone_title_key(anchor_text)
        if len(candidate) >= 8 and (candidate.startswith(target) or target.startswith(candidate)):
            return href
    return ""


def _parse_stepstone(parsed: ParsedEmail) -> list[Job]:
    lines, soup = _stepstone_lines(parsed)
    if not lines:
        return []
    anchors, all_hrefs = _stepstone_anchors(soup)

    views: list[dict[str, str]] = []

    # --- main job (the one this alert is primarily about) -------------------
    main_title = ""
    for i, line in enumerate(lines):
        if line.casefold().startswith("neues jobangebot") and i > 0:
            main_title = lines[i - 1]
            break
    if not main_title and lines and not re.match(r"^(?:hallo|hello|hi|guten tag)\b", lines[0], re.IGNORECASE):
        main_title = lines[0]

    marker_idx = next((i for i, line in enumerate(lines) if "beliebter job" in line.casefold()), None)
    rec_marker = next(
        (i for i, line in enumerate(lines) if "du passt auch gut zu diesen jobs" in line.casefold()),
        None,
    )
    if main_title and marker_idx is not None:
        card_start = marker_idx + 1
        action_idx = next(
            (i for i in range(card_start, len(lines)) if lines[i].casefold() == "ich bin interessiert"),
            None,
        )
        if action_idx is None:
            action_idx = min(len(lines), card_start + 8)
        card_lines = lines[card_start:action_idx]
        company = card_lines[1] if len(card_lines) > 1 else "StepStone"
        location = card_lines[2] if len(card_lines) > 2 else ""
        desc_end = len(lines)
        for i in range(card_start, len(lines)):
            low = lines[i].casefold()
            if (
                low.startswith("impressum")
                or low.startswith("die vollständige stellenbeschreibung")
                or (rec_marker is not None and i >= rec_marker)
            ):
                desc_end = i
                break
        description = "\n".join([main_title] + lines[card_start:desc_end]).strip()
        apply_href = next(
            (href for text, href in anchors if text.casefold() in ("ich bin interessiert", "jetzt bewerben")),
            "",
        )
        main_url = apply_href or (all_hrefs[0] if all_hrefs else "https://www.stepstone.de/")
        views.append(
            dict(
                title=main_title,
                company=company,
                location=location,
                description=description,
                work_mode=detect_work_mode("\n".join(card_lines)).value,
                url=main_url,
            )
        )

    # --- recommended jobs at the bottom of the email ------------------------
    if rec_marker is not None:
        rec_end = len(lines)
        for i in range(rec_marker + 1, len(lines)):
            low = lines[i].casefold()
            if (
                low.startswith("e-mail-einstellungen")
                or low.startswith("diese e-mail abbestellen")
                or low.startswith("©")
            ):
                rec_end = i
                break
        rec_lines = lines[rec_marker + 1 : rec_end]
        i = 0
        while i + 2 < len(rec_lines):
            title = rec_lines[i]
            if _is_stepstone_meta(title):
                i += 1
                continue
            company = rec_lines[i + 1]
            location = rec_lines[i + 2]
            if _is_stepstone_meta(company) or _is_stepstone_meta(location):
                i += 1
                continue
            j = i + 3
            while j < len(rec_lines) and _is_stepstone_meta(rec_lines[j]):
                j += 1
            meta = rec_lines[i + 3 : j]
            href = _find_stepstone_href(title, anchors)
            if href:
                views.append(
                    dict(
                        title=title,
                        company=company,
                        location=location,
                        description="\n".join([title, company, location, *meta]),
                        work_mode=detect_work_mode("\n".join([location, *meta])).value,
                        url=href,
                    )
                )
            i = j

    if not views:
        raise ValueError("StepStone email layout not recognized (no job cards found)")

    jobs: list[Job] = []
    seen: set[str] = set()
    for view in views:
        title = clean_line(view["title"])
        company = clean_line(view["company"])
        location = clean_line(view["location"])
        if not title:
            continue
        sid = f"s-{_semantic_digest(title, company, location)}"
        if sid in seen:
            continue
        seen.add(sid)
        jobs.append(
            _job(
                platform="stepstone",
                source_job_id=sid,
                company=company,
                title=title,
                url=view["url"],
                location=location,
                description=view["description"],
                work_mode=WorkMode(view["work_mode"]),
                parsed=parsed,
            )
        )
    return jobs


_XING_LINK_RE = re.compile(r"^https?://(?:www\.)?xing\.com/m/[^/?#]+", re.IGNORECASE)
_XING_UI_TEXTS = {
    "show all search results",
    "actively looking for a job",
    "open to offers",
    "not looking right now",
    "view in browser",
    "contact form",
    "privacy policy",
    "unsubscribe",
    "contact",
}
_XING_JOB_MARKERS = {
    "career level",
    "full-time",
    "part-time",
    "vollzeit",
    "teilzeit",
    "berufserfahrung",
    "festanstellung",
}
_XING_TITLE_JUNK_RE = re.compile(r"\s+Save\s+Saved\s*$", re.IGNORECASE)


def _parse_xing(parsed: ParsedEmail) -> list[Job]:
    if not parsed.html:
        return []
    soup = BeautifulSoup(parsed.html, "html.parser")
    jobs: list[Job] = []
    seen: set[str] = set()
    for anchor in soup.find_all("a", href=True):
        href = str(anchor.get("href") or "").strip()
        if _XING_LINK_RE.match(href) is None:
            continue
        raw_title = clean_line(anchor.get_text(" ", strip=True))
        if not raw_title or raw_title.casefold() in _XING_UI_TEXTS:
            continue
        card = anchor.find_parent("tbody")
        if card is None:
            continue
        card_lines = clean_lines(card.get_text("\n", strip=True))
        if raw_title not in card_lines:
            continue
        idx = card_lines.index(raw_title)
        rest = card_lines[idx + 1 :]
        if len(rest) < 2:
            continue
        rest_folded = {line.casefold() for line in rest}
        if not (rest_folded & _XING_JOB_MARKERS):
            continue
        title = _XING_TITLE_JUNK_RE.sub("", raw_title).strip()
        company = rest[0]
        location = rest[1]
        meta = rest[2:]
        sid = f"x-{_semantic_digest(title, company, location)}"
        if sid in seen:
            continue
        seen.add(sid)
        jobs.append(
            _job(
                platform="xing",
                source_job_id=sid,
                company=company,
                title=title,
                url=href,
                location=location,
                description="\n".join([title, company, location, *meta]),
                work_mode=detect_work_mode("\n".join([location, *meta])),
                parsed=parsed,
            )
        )
    return jobs


_PARSERS = {
    "indeed": _parse_indeed,
    "stepstone": _parse_stepstone,
    "linkedin": _parse_linkedin,
    "xing": _parse_xing,
}


def parse_alert_email(raw_or_parsed: bytes | ParsedEmail, providers: Iterable[str] | None = None) -> list[Job]:
    """Parse one alert email into jobs (empty list for non-alert / unknown provider)."""
    parsed = raw_or_parsed if isinstance(raw_or_parsed, ParsedEmail) else decode_email(raw_or_parsed)
    provider = detect_provider(parsed)
    if provider is None:
        return []
    if providers is not None and provider not in set(providers):
        return []
    return _PARSERS[provider](parsed)


# ---------------------------------------------------------------------------
# IMAP source (read-only)
# ---------------------------------------------------------------------------

class EmailNotConfigured(Exception):
    pass


@dataclass
class EmailCursor:
    uidvalidity: int | None = None
    last_uid: int | None = None


@dataclass
class EmailFetchResult:
    jobs: list[Job] = field(default_factory=list)
    cursor: EmailCursor = field(default_factory=EmailCursor)
    messages: int = 0
    errors: list[str] = field(default_factory=list)


def _extract_fetch_payload(fetched: list | None) -> bytes:
    if not fetched:
        return b""
    chunks: list[bytes] = []
    for item in fetched:
        if isinstance(item, tuple) and len(item) >= 2 and isinstance(item[1], (bytes, bytearray)):
            chunks.append(bytes(item[1]))
    return b"".join(chunks)


class EmailAlertSource:
    """Read-only IMAP source for job alert emails.

    Only LOGIN, EXAMINE/SELECT (readonly), UID SEARCH and UID FETCH BODY.PEEK[]
    are used. The source never sets flags, deletes, moves or expunges messages.
    """

    def __init__(self, cfg: EmailAlertsConfig, *, timeout: float = 25.0) -> None:
        self.cfg = cfg
        self.timeout = timeout
        self.name = "email:imap"

    @property
    def user(self) -> str:
        return os.environ.get(self.cfg.user_env, "").strip()

    @property
    def password(self) -> str:
        # Gmail displays app passwords in groups of four; strip all whitespace.
        return re.sub(r"\s+", "", os.environ.get(self.cfg.password_env, ""))

    @property
    def mailbox(self) -> str:
        return f"{self.user or self.cfg.user_env}:{self.cfg.folder}"

    @property
    def configured(self) -> bool:
        return bool(self.user and self.password)

    def _search(self, client: imaplib.IMAP4, criterion: str) -> str:
        typ, data = client.uid("search", None, criterion)
        if typ != "OK":
            raise SourceError(f"IMAP UID SEARCH failed: {typ}")
        if not data or data[0] is None:
            return ""
        value = data[0]
        return value.decode("ascii", errors="replace") if isinstance(value, bytes) else str(value)

    @staticmethod
    def _uidvalidity(client: imaplib.IMAP4) -> int | None:
        try:
            typ, data = client.response("UIDVALIDITY")
        except Exception:  # noqa: BLE001 - optional server metadata
            return None
        if typ != "UIDVALIDITY" or not data or not data[0]:
            return None
        try:
            return int(data[0])
        except (TypeError, ValueError):
            return None

    def fetch_new(self, cursor: EmailCursor | None = None) -> EmailFetchResult:
        if not self.configured:
            raise EmailNotConfigured(
                f"Email alerts are not configured: set {self.cfg.user_env} and {self.cfg.password_env}"
            )
        result = EmailFetchResult()
        client: imaplib.IMAP4 | None = None
        try:
            client = imaplib.IMAP4_SSL(self.cfg.imap_host, self.cfg.imap_port, timeout=self.timeout)
            typ, data = client.login(self.user, self.password)
            if typ != "OK":
                raise SourceError(f"IMAP login failed: {typ}")
            typ, data = client.select(self.cfg.folder, readonly=True)
            if typ != "OK":
                raise SourceError(f"IMAP SELECT {self.cfg.folder} failed: {data!r}")

            uidvalidity = self._uidvalidity(client)
            reset = (
                cursor is None
                or cursor.last_uid is None
                or (cursor.uidvalidity != uidvalidity)
            )
            if reset:
                raw_uids = self._search(client, "ALL")
                all_uids = sorted(int(token) for token in raw_uids.split())
                if self.cfg.initial_max_messages > 0:
                    uids = all_uids[-self.cfg.initial_max_messages :]
                else:
                    uids = all_uids
                last_uid = max(all_uids, default=0)
            else:
                assert cursor is not None and cursor.last_uid is not None
                raw_uids = self._search(client, f"UID {cursor.last_uid + 1}:*")
                uids = sorted(
                    {int(token) for token in raw_uids.split() if int(token) > cursor.last_uid}
                )
                last_uid = max([cursor.last_uid, *uids])

            for uid in uids:
                typ, fetched = client.uid("fetch", str(uid), "(BODY.PEEK[])")
                if typ != "OK":
                    raise SourceError(f"IMAP FETCH UID {uid} failed: {typ}")
                raw = _extract_fetch_payload(fetched)
                result.messages += 1
                if not raw:
                    continue
                try:
                    result.jobs.extend(parse_alert_email(raw, providers=self.cfg.providers))
                except Exception as exc:  # noqa: BLE001 - one bad email must not stop the run
                    message = f"UID {uid}: {exc}"
                    log.warning("email alert parse failed: %s", message)
                    result.errors.append(message)

            result.cursor = EmailCursor(uidvalidity=uidvalidity, last_uid=last_uid)
            return result
        except SourceError:
            raise
        except Exception as exc:  # noqa: BLE001 - network/auth errors become source errors
            raise SourceError(f"{self.cfg.imap_host}: {type(exc).__name__}: {exc}") from exc
        finally:
            if client is not None:
                try:
                    client.logout()
                except Exception:  # noqa: BLE001
                    pass
