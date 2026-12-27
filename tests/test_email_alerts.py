from __future__ import annotations

from email.message import EmailMessage

import pytest

from jobsearch.config import EmailAlertsConfig
from jobsearch.sources import email_alerts as email_mod
from jobsearch.sources.email_alerts import (
    EmailAlertSource,
    EmailCursor,
    EmailNotConfigured,
    decode_email,
    detect_provider,
    parse_alert_email,
)


# ---------------------------------------------------------------------------
# MIME fixture builders
# ---------------------------------------------------------------------------

def _raw_email(*, from_header: str, subject: str, plain: str, html: str | None) -> bytes:
    msg = EmailMessage()
    msg["From"] = from_header
    msg["To"] = "egvozdev@gmail.com"
    msg["Subject"] = subject
    msg["Message-ID"] = "<fixture@example.com>"
    msg.set_content(plain)
    if html is not None:
        msg.add_alternative(html, subtype="html")
    return msg.as_bytes()


FORWARD_PLAIN = """---------- Forwarded message ---------
From: {from_line}
Date: Sat, Dec 26, 2026 at 3:47 PM
Subject: {subject}
To: Evgenii GVOZDEV <egvozdev@gmail.com>

{alert}
"""

INDEED_HTML = """
<html><body>
<div class="gmail_attr">---------- Forwarded message ---------<br>
From: Indeed &lt;donotreply@jobalert.indeed.com&gt;<br>
Subject: QA Team Lead at Acme GmbH</div>
<table><tbody>
  <tr><td><a href="https://de.indeed.com/rc/clk/dl?jk=aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa">QA Team Lead</a></td></tr>
  <tr><td>Acme GmbH</td></tr>
  <tr><td>München</td></tr>
</tbody></table>
<table><tbody>
  <tr><td><a href="https://de.indeed.com/pagead/clk/dl?ad=opaque-token-1">Senior Project Manager</a></td></tr>
  <tr><td>Beta AG</td></tr>
  <tr><td>Berlin</td></tr>
</tbody></table>
</body></html>
"""

INDEED_TEXT = """QA Team Lead
Acme GmbH
München

Senior Project Manager
Beta AG
Berlin
"""


def indeed_email() -> bytes:
    return _raw_email(
        from_header="Evgeny Gvozdev <egvozdev@gmail.com>",
        subject="Fwd: QA Team Lead at Acme GmbH. 1 more job in München",
        plain=FORWARD_PLAIN.format(
            from_line="Indeed <donotreply@jobalert.indeed.com>",
            subject="QA Team Lead at Acme GmbH",
            alert=INDEED_TEXT,
        ),
        html=INDEED_HTML,
    )


LINKEDIN_HTML = """
<html><body>
<div class="gmail_attr">---------- Forwarded message ---------<br>
From: LinkedIn Job Alerts &lt;jobalerts-noreply@linkedin.com&gt;</div>
<table><tbody>
  <tr><td><a href="https://www.linkedin.com/comm/jobs/view/1111111111/?trackingId=x"><strong>Project Manager</strong></a></td></tr>
  <tr><td><p>Acme Belgium · Brussels</p></td></tr>
</tbody></table>
<table><tbody>
  <tr><td><a href="https://www.linkedin.com/comm/jobs/view/2222222222/?trackingId=y">Delivery Manager</a></td></tr>
  <tr><td><p>Beta UK &amp; Ireland · Germany (Remote)</p></td></tr>
</tbody></table>
</body></html>
"""


def linkedin_email() -> bytes:
    return _raw_email(
        from_header="Evgeny Gvozdev <egvozdev@gmail.com>",
        subject="Fwd: Acme Belgium is hiring: Project Manager",
        plain=FORWARD_PLAIN.format(
            from_line="LinkedIn Job Alerts <jobalerts-noreply@linkedin.com>",
            subject="Acme Belgium is hiring: Project Manager",
            alert="Project Manager\nAcme Belgium · Brussels\nDelivery Manager\nBeta UK & Ireland · Germany (Remote)",
        ),
        html=LINKEDIN_HTML,
    )


XING_HTML = """
<html><body>
<div class="gmail_attr">---------- Forwarded message ---------<br>
From: XING Jobs &lt;jobs@mail.xing.com&gt;</div>
<table><tbody>
  <tr><td>Urgently hiring</td></tr>
  <tr><td><a href="https://www.xing.com/m/TOKEN_JOB_1">Sales Manager Belgien / Niederlande (m/w/d)</a></td></tr>
  <tr><td>METZ CONNECT GmbH</td></tr>
  <tr><td>Deutschlandweit</td></tr>
  <tr><td>Career level</td></tr>
  <tr><td>Full-time</td></tr>
</tbody></table>
<table><tbody>
  <tr><td>Be an early applicant</td></tr>
  <tr><td><a href="https://www.xing.com/m/TOKEN_JOB_2">Senior Manager, IM UAM Global Template Owner Finance Zug / Prague / Milano Save Saved</a></td></tr>
  <tr><td>JOHNSON &amp; JOHNSON</td></tr>
  <tr><td>Zug</td></tr>
  <tr><td>Career level</td></tr>
  <tr><td>Full-time</td></tr>
</tbody></table>
<table><tbody>
  <tr><td><a href="https://www.xing.com/m/TOKEN_UI1">Show all search results</a></td></tr>
</tbody></table>
<table><tbody>
  <tr><td><a href="https://www.xing.com/m/TOKEN_UI2">Actively looking for a job</a></td></tr>
  <tr><td><a href="https://www.xing.com/m/TOKEN_UI3">Open to offers</a></td></tr>
  <tr><td><a href="https://www.xing.com/m/TOKEN_UI4">Not looking right now</a></td></tr>
</tbody></table>
<table><tbody>
  <tr><td>Download the free XING app now:</td></tr>
  <tr><td><a href="https://www.xing.com/m/TOKEN_FOOT">Privacy Policy</a></td></tr>
</tbody></table>
</body></html>
"""


def xing_email() -> bytes:
    return _raw_email(
        from_header="Evgeny Gvozdev <egvozdev@gmail.com>",
        subject="Fwd: 4 new job ads for your search alert: Project Manager",
        plain=FORWARD_PLAIN.format(
            from_line="XING Jobs <jobs@mail.xing.com>",
            subject="4 new job ads for your search alert: Project Manager",
            alert="New job ads based on your search alert\nSales Manager Belgien / Niederlande (m/w/d)",
        ),
        html=XING_HTML,
    )


STEPSTONE_HTML = """
<html><body>
<div class="gmail_attr">---------- Forwarded message ---------<br>
From: Lisa Stein von Stepstone &lt;info@jobagent.stepstone.de&gt;</div>
<div>(Senior) Consultant IT-Management Process Advisory (m/w/d)</div>
<div>Neues Jobangebot basierend auf deiner letzten Suche</div>
<div>Hallo Evgenii,</div>
<div>Beliebter Job</div>
<div>(Senior) Consultant IT-Management Pro...</div>
<div>Sopra Steria Next</div>
<div>bundesweit, Berlin, Frankfurt, Hamburg, Köln, Leipzig, ...</div>
<div>Feste Anstellung</div>
<div>Homeoffice möglich, Vollzeit</div>
<div>60.000 - 90.000 €/Jahr (geschätzt für Vollzeit)</div>
<div>vor 21 Tagen</div>
<a href="https://click.stepstone.de/f/a/APPLYTOKEN~~/AAAmIhA~/apply">Ich bin interessiert</a>
<div>Top-Fähigkeiten</div>
<div>COBIT</div>
<div>TOGAF</div>
<div>Impressum</div>
<a href="https://click.stepstone.de/f/a/OTHER~~/AAAmIhA~/other">Ich bin interessiert</a>
<div>Du passt auch gut zu diesen Jobs</div>
<a href="https://click.stepstone.de/f/a/REC1~~/AAAmIhA~/rec1">Senior Consultant IT-Projektmanager H...</a>
<div>mgm consulting partners GmbH</div>
<div>Berlin, Hamburg, Köln, München-Nord</div>
<div>51-250 Mitarbeiter</div>
<div>Feste Anstellung</div>
<div>Homeoffice möglich, Vollzeit</div>
<div>58.500 - 83.000 €/Jahr (geschätzt für Vollzeit)</div>
<a href="https://click.stepstone.de/f/a/REC2~~/AAAmIhA~/rec2">IT Change Manager (all genders)</a>
<div>DATAGROUP</div>
<div>Hamburg, Nürnberg</div>
<div>1000+ Mitarbeiter</div>
<div>Feste Anstellung</div>
<div>Homeoffice möglich, Vollzeit</div>
<div>64.000 - 88.000 €/Jahr (geschätzt für Vollzeit)</div>
<div>E-Mail-Einstellungen verwalten</div>
<div>Diese E-Mail abbestellen</div>
</body></html>
"""


def stepstone_email() -> bytes:
    return _raw_email(
        from_header="Evgeny Gvozdev <egvozdev@gmail.com>",
        subject="Fwd: Du bist ein guter Match für diesen beliebten Job - und er läuft bald aus",
        plain=FORWARD_PLAIN.format(
            from_line="Lisa Stein von Stepstone <info@jobagent.stepstone.de>",
            subject="Du bist ein guter Match für diesen beliebten Job - und er läuft bald aus",
            alert=(
                "(Senior) Consultant IT-Management Process Advisory (m/w/d)\n"
                "[image: Sopra Steria Next]\n*(Senior) Consultant IT-Management Pro...*\n"
                "Ich bin interessiert"
            ),
        ),
        html=STEPSTONE_HTML,
    )


# ---------------------------------------------------------------------------
# Provider detection & parsing
# ---------------------------------------------------------------------------

def test_provider_detected_for_forwarded_and_direct_alerts() -> None:
    assert detect_provider(decode_email(indeed_email())) == "indeed"
    assert detect_provider(decode_email(linkedin_email())) == "linkedin"
    assert detect_provider(decode_email(stepstone_email())) == "stepstone"
    assert detect_provider(decode_email(xing_email())) == "xing"

    direct = _raw_email(
        from_header="Indeed <donotreply@jobalert.indeed.com>",
        subject="Your job alert",
        plain="QA Team Lead\nAcme GmbH\nMünchen",
        html=None,
    )
    assert detect_provider(decode_email(direct)) == "indeed"


def test_non_alert_email_is_ignored() -> None:
    raw = _raw_email(
        from_header="Friend <friend@example.com>",
        subject="Hello",
        plain="Just a regular email without job alerts",
        html="<p>Just a regular email</p>",
    )
    assert parse_alert_email(raw) == []


def test_provider_filter_respected() -> None:
    raw = linkedin_email()
    assert parse_alert_email(raw, providers=["indeed"]) == []
    assert len(parse_alert_email(raw, providers=["linkedin"])) == 2


def test_indeed_forwarded_alert_parsing() -> None:
    jobs = parse_alert_email(indeed_email())
    assert len(jobs) == 2
    first, second = jobs

    assert first.source == "email:indeed"
    assert first.source_job_id == "aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa"
    assert first.title == "QA Team Lead"
    assert first.company == "Acme GmbH"
    assert first.locations == ["München"]
    assert first.url == "https://de.indeed.com/rc/clk/dl?jk=aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa"

    assert second.source == "email:indeed"
    assert second.title == "Senior Project Manager"
    assert second.company == "Beta AG"
    assert second.locations == ["Berlin"]
    # Opaque ad links have no stable jk= id; use a deterministic content hash.
    assert second.source_job_id.startswith("h-")
    assert second.source_job_id == parse_alert_email(indeed_email())[1].source_job_id


def test_linkedin_forwarded_alert_parsing() -> None:
    jobs = parse_alert_email(linkedin_email())
    assert len(jobs) == 2

    first, second = jobs
    assert first.source == "email:linkedin"
    assert first.source_job_id == "1111111111"
    assert first.title == "Project Manager"
    assert first.company == "Acme Belgium"
    assert first.locations == ["Brussels"]
    assert first.work_mode.value == "unknown"
    assert first.url == "https://www.linkedin.com/jobs/view/1111111111/"

    assert second.source_job_id == "2222222222"
    assert second.title == "Delivery Manager"
    assert second.company == "Beta UK & Ireland"
    assert second.locations == ["Germany (Remote)"]
    assert second.work_mode.value == "remote"


def test_linkedin_three_row_job_card_keeps_location() -> None:
    html = """
    <html><body>
    <table><tbody>
      <tr><td><a href="https://www.linkedin.com/comm/jobs/view/3333333333/?trackingId=z">Quality Lead</a></td></tr>
      <tr><td>Siemens Healthineers</td></tr>
      <tr><td>Munich</td></tr>
      <tr><td>See who Siemens Healthineers has hired for this role</td></tr>
    </tbody></table>
    </body></html>
    """
    raw = _raw_email(
        from_header="LinkedIn <messages-noreply@linkedin.com>",
        subject="Updates for you",
        plain="Quality Lead\nSiemens Healthineers\nMunich",
        html=html,
    )
    jobs = parse_alert_email(raw)
    assert len(jobs) == 1
    assert jobs[0].title == "Quality Lead"
    assert jobs[0].company == "Siemens Healthineers"
    assert jobs[0].locations == ["Munich"]
    assert "hired for this role" in jobs[0].description


def test_xing_forwarded_alert_parsing() -> None:
    jobs = parse_alert_email(xing_email())
    assert len(jobs) == 2

    first, second = jobs
    assert first.source == "email:xing"
    assert first.source_job_id.startswith("x-")
    assert first.title == "Sales Manager Belgien / Niederlande (m/w/d)"
    assert first.company == "METZ CONNECT GmbH"
    assert first.locations == ["Deutschlandweit"]
    assert first.work_mode.value == "unknown"
    assert first.url == "https://www.xing.com/m/TOKEN_JOB_1"
    assert "Career level" in first.description and "Full-time" in first.description

    assert second.company == "JOHNSON & JOHNSON"
    assert second.title == "Senior Manager, IM UAM Global Template Owner Finance Zug / Prague / Milano"
    assert second.locations == ["Zug"]
    assert second.url == "https://www.xing.com/m/TOKEN_JOB_2"
    # UI/footer links in the XING email are not treated as vacancies.
    assert all("TOKEN_UI" not in job.url and "TOKEN_FOOT" not in job.url for job in jobs)
    # Stable content-based ids make repeated alerts deduplicate.
    assert [j.source_job_id for j in jobs] == [j.source_job_id for j in parse_alert_email(xing_email())]
    assert parse_alert_email(xing_email(), providers=["linkedin"]) == []


def test_stepstone_forwarded_alert_parsing_main_and_recommended() -> None:
    jobs = parse_alert_email(stepstone_email())
    assert len(jobs) == 3

    main, rec1, rec2 = jobs
    assert main.source == "email:stepstone"
    assert main.title == "(Senior) Consultant IT-Management Process Advisory (m/w/d)"
    assert main.company == "Sopra Steria Next"
    assert main.locations == ["bundesweit, Berlin, Frankfurt, Hamburg, Köln, Leipzig, ..."]
    assert "Homeoffice möglich" in main.description
    assert "Top-Fähigkeiten" in main.description and "COBIT" in main.description
    assert "Impressum" not in main.description
    assert main.work_mode.value == "remote"
    assert main.url == "https://click.stepstone.de/f/a/APPLYTOKEN~~/AAAmIhA~/apply"
    assert main.source_job_id.startswith("s-")

    assert rec1.title == "Senior Consultant IT-Projektmanager H..."
    assert rec1.company == "mgm consulting partners GmbH"
    assert rec1.locations == ["Berlin, Hamburg, Köln, München-Nord"]
    assert "58.500" in rec1.description
    assert rec1.url == "https://click.stepstone.de/f/a/REC1~~/AAAmIhA~/rec1"

    assert rec2.title == "IT Change Manager (all genders)"
    assert rec2.company == "DATAGROUP"
    assert rec2.locations == ["Hamburg, Nürnberg"]
    assert rec2.url == "https://click.stepstone.de/f/a/REC2~~/AAAmIhA~/rec2"


def test_stepstone_ids_are_stable_across_repeated_emails() -> None:
    first = [j.source_job_id for j in parse_alert_email(stepstone_email())]
    second = [j.source_job_id for j in parse_alert_email(stepstone_email())]
    assert first == second


def test_email_parser_uses_html_forward_header_when_plain_missing() -> None:
    html = INDEED_HTML.replace(
        "<html><body>",
        "<html><body><div class='gmail_attr'>From: Indeed &lt;donotreply@jobalert.indeed.com&gt;</div>",
    )
    parsed = decode_email(
        _raw_email(
            from_header="Evgeny Gvozdev <egvozdev@gmail.com>",
            subject="Fwd: alert",
            plain="",
            html=html,
        )
    )
    assert detect_provider(parsed) == "indeed"
    assert len(parse_alert_email(parsed)) == 2


def test_broken_stepstone_layout_raises_parse_error() -> None:
    raw = _raw_email(
        from_header="Evgeny Gvozdev <egvozdev@gmail.com>",
        subject="Fwd: alert",
        plain="---------- Forwarded message ---------\nFrom: StepStone <info@jobagent.stepstone.de>\n\nHello",
        html="<html><body><div>Hello</div></body></html>",
    )
    with pytest.raises(ValueError, match="StepStone email layout not recognized"):
        parse_alert_email(raw)


# ---------------------------------------------------------------------------
# Read-only IMAP source
# ---------------------------------------------------------------------------

class FakeIMAP:
    instances: list["FakeIMAP"] = []
    messages: dict[int, bytes] = {}
    uidvalidity: int = 1
    fail_fetch: set[int] = set()

    def __init__(self, host: str, port: int, timeout: float | None = None) -> None:
        self.host = host
        self.port = port
        self.timeout = timeout
        self.calls: list[tuple] = []
        self.fetch_specs: list[str] = []
        self.search_criteria: list[str] = []
        FakeIMAP.instances.append(self)

    def login(self, user: str, password: str) -> tuple[str, list[bytes]]:
        self.calls.append(("login", user))
        return "OK", [b"Logged in"]

    def select(self, mailbox: str = "INBOX", readonly: bool = False) -> tuple[str, list[bytes]]:
        self.calls.append(("select", mailbox, readonly))
        return "OK", [str(len(FakeIMAP.messages)).encode()]

    def response(self, key: str):
        if key == "UIDVALIDITY":
            return "UIDVALIDITY", [str(FakeIMAP.uidvalidity).encode()]
        return "NO", [None]

    def uid(self, command: str, *args):
        if command.lower() == "search":
            criterion = args[1] if len(args) > 1 else ""
            self.search_criteria.append(criterion)
            if criterion.upper() == "ALL":
                ids = sorted(FakeIMAP.messages)
            elif criterion.upper().startswith("UID "):
                start = int(criterion.split()[1].split(":")[0])
                ids = [uid for uid in sorted(FakeIMAP.messages) if uid >= start]
            else:
                ids = []
            return "OK", [" ".join(str(uid) for uid in ids).encode()]
        if command.lower() == "fetch":
            uid = int(args[0])
            spec = args[1]
            self.fetch_specs.append(spec)
            if uid in FakeIMAP.fail_fetch:
                return "NO", [b"fetch failed"]
            payload = FakeIMAP.messages[uid]
            return "OK", [(f"1 (UID {uid} BODY[] {{{len(payload)}}}".encode(), payload), b")"]
        self.calls.append(("unexpected-uid", command, args))
        return "NO", [b"unexpected command"]

    def logout(self) -> tuple[str, list[bytes]]:
        self.calls.append(("logout",))
        return "BYE", [b"Logging out"]


@pytest.fixture
def fake_imap(monkeypatch: pytest.MonkeyPatch):
    FakeIMAP.instances = []
    FakeIMAP.messages = {}
    FakeIMAP.uidvalidity = 1
    FakeIMAP.fail_fetch = set()
    monkeypatch.setattr(email_mod.imaplib, "IMAP4_SSL", FakeIMAP)
    monkeypatch.setenv("TEST_IMAP_USER", "alerts@example.com")
    monkeypatch.setenv("TEST_IMAP_PASSWORD", "abcd efgh ijkl mnop")
    cfg = EmailAlertsConfig(
        enabled=True,
        user_env="TEST_IMAP_USER",
        password_env="TEST_IMAP_PASSWORD",
        initial_max_messages=3,
    )
    return cfg


def test_source_requires_credentials(
    fake_imap: EmailAlertsConfig, monkeypatch: pytest.MonkeyPatch
) -> None:
    source = EmailAlertSource(fake_imap)
    assert source.configured is True
    assert source.password == "abcdefghijklmnop"  # whitespace stripped from app password

    monkeypatch.delenv("TEST_IMAP_PASSWORD")
    source = EmailAlertSource(fake_imap)
    assert source.configured is False
    with pytest.raises(EmailNotConfigured):
        source.fetch_new()


def test_initial_fetch_scans_newest_messages_read_only(fake_imap: EmailAlertsConfig) -> None:
    FakeIMAP.messages = {
        1: indeed_email(),
        2: linkedin_email(),
        3: stepstone_email(),
        4: _raw_email(
            from_header="Friend <friend@example.com>",
            subject="hello",
            plain="not a job alert",
            html="<p>hello</p>",
        ),
        5: stepstone_email(),
    }
    source = EmailAlertSource(fake_imap)
    result = source.fetch_new(None)

    assert result.messages == 3
    assert result.errors == []
    assert len(result.jobs) == 3 + 0 + 3
    assert result.cursor == EmailCursor(uidvalidity=1, last_uid=5)

    client = FakeIMAP.instances[0]
    assert client.search_criteria == ["ALL"]
    assert ("select", "INBOX", True) in client.calls
    # Only read-only IMAP operations are issued.
    assert all(call[0] in {"login", "select", "logout"} for call in client.calls)
    assert client.fetch_specs == ["(BODY.PEEK[])"] * 3
    assert not any("STORE" in spec or "Seen" in spec for spec in client.fetch_specs)


def test_incremental_fetch_only_reads_new_uids(fake_imap: EmailAlertsConfig) -> None:
    FakeIMAP.messages = {
        1: indeed_email(),
        2: linkedin_email(),
    }
    source = EmailAlertSource(fake_imap)
    first = source.fetch_new(None)
    assert first.cursor.last_uid == 2
    assert len(first.jobs) == 4

    FakeIMAP.instances.clear()
    FakeIMAP.messages[3] = linkedin_email()
    second = source.fetch_new(first.cursor)

    assert second.messages == 1
    assert len(second.jobs) == 2
    assert second.cursor == EmailCursor(uidvalidity=1, last_uid=3)
    client = FakeIMAP.instances[0]
    assert client.search_criteria == ["UID 3:*"]
    assert client.fetch_specs == ["(BODY.PEEK[])"]

    # Nothing new -> no fetches at all.
    FakeIMAP.instances.clear()
    third = source.fetch_new(second.cursor)
    assert third.messages == 0 and third.jobs == []
    assert third.cursor == EmailCursor(uidvalidity=1, last_uid=3)
    assert FakeIMAP.instances[0].fetch_specs == []


def test_uidvalidity_change_resets_cursor(fake_imap: EmailAlertsConfig) -> None:
    FakeIMAP.uidvalidity = 2
    FakeIMAP.messages = {i: linkedin_email() for i in range(1, 6)}
    source = EmailAlertSource(fake_imap)
    result = source.fetch_new(EmailCursor(uidvalidity=1, last_uid=99))

    assert result.messages == 3  # initial_max_messages applied again after reset
    assert result.cursor == EmailCursor(uidvalidity=2, last_uid=5)
    assert FakeIMAP.instances[0].search_criteria == ["ALL"]


def test_parse_error_in_one_message_does_not_stop_fetch(fake_imap: EmailAlertsConfig) -> None:
    broken = _raw_email(
        from_header="Evgeny Gvozdev <egvozdev@gmail.com>",
        subject="Fwd: alert",
        plain="---------- Forwarded message ---------\nFrom: StepStone <info@jobagent.stepstone.de>\n\nHello",
        html="<html><body><div>Hello</div></body></html>",
    )
    FakeIMAP.messages = {1: broken, 2: linkedin_email()}
    source = EmailAlertSource(fake_imap)
    result = source.fetch_new(None)

    assert result.messages == 2
    assert len(result.jobs) == 2
    assert len(result.errors) == 1
    assert result.errors[0].startswith("UID 1:")
    assert result.cursor.last_uid == 2
