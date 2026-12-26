from __future__ import annotations

from jobsearch.models import WorkMode
from jobsearch.normalize import (
    contains_phrase,
    derive_title,
    detect_work_mode,
    extract_hashtags,
    fold,
    html_to_text,
    is_meta_line,
    remote_restriction,
)


def test_fold_makes_umlauts_comparable() -> None:
    assert fold("München") == fold("Muenchen") == fold("MUENCHEN") == fold("munchen")
    assert fold("Düsseldorf") == fold("Duesseldorf")


def test_contains_phrase_word_boundaries() -> None:
    assert contains_phrase(fold("Berlin, Germany"), fold("berlin")) is True
    assert contains_phrase(fold("Neubiberg"), fold("berlin")) is False
    assert contains_phrase(fold("Удалённо, Москва"), fold("удаленно")) is True
    assert contains_phrase(fold("неудаленная"), fold("удаленно")) is False


def test_html_to_text() -> None:
    raw = "&lt;p&gt;Hello &amp;amp; welcome&lt;/p&gt;&lt;p&gt;Second &lt;b&gt;line&lt;/b&gt;&lt;/p&gt;"
    assert html_to_text(raw) == "Hello & welcome\nSecond line"
    assert html_to_text("<ul><li>One</li><li>Two</li></ul>") == "One\nTwo"


def test_detect_work_mode() -> None:
    cases = {
        "Hybrid (Munich, Germany)": WorkMode.HYBRID,
        "Remote work (Poland or Georgia).": WorkMode.REMOTE,
        "On-site (Bishkek).": WorkMode.ONSITE,
        "Кипр, Лимасол - работа в офисе. Только офис, удалённый формат не предусмотрен": WorkMode.ONSITE,
        "Worldwide 🌏\nremote": WorkMode.REMOTE,
        "Berlin, Germany": WorkMode.UNKNOWN,
        "Home Office possible": WorkMode.REMOTE,
        "Vor Ort in München": WorkMode.ONSITE,
        "Формат: удалённо": WorkMode.REMOTE,
        "Формат: гибрид": WorkMode.HYBRID,
        "Remote: Brazil": WorkMode.REMOTE,
        "Remote work, office, or hybrid": WorkMode.HYBRID,
    }
    for text, expected in cases.items():
        assert detect_work_mode(text) == expected, text


def test_remote_restriction() -> None:
    assert remote_restriction("Remote work (Poland or Georgia).") == "Poland or Georgia"
    assert remote_restriction("QA Lead\nRemote (EU-based specialists only)") == "EU-based specialists only"
    assert remote_restriction("Fully remote team, no restrictions") is None
    assert remote_restriction("Remote - United States") == "United States"
    assert remote_restriction("Amsterdam, Netherlands; Remote - Europe") == "Europe"
    assert remote_restriction("Remote: Brazil") == "Brazil"
    # Only restrictions stated at the start of a line are treated as such.
    assert remote_restriction("We are a remote-first company (headquartered in Berlin).") is None


def test_derive_title() -> None:
    assert derive_title("Ручной тестировщик в ЛАНИТ — одна из ведущих российских ИТ-компаний") == "Ручной тестировщик"
    assert derive_title("QA Team Lead в PBF Group — российская компания") == "QA Team Lead"
    assert (
        derive_title("#vacancy #вакансия #BusinessAnalyst #Cyprus\n\nBusiness Analyst (Middle+ / Senior)\n📍 Лимасол, Кипр")
        == "Business Analyst (Middle+ / Senior)"
    )
    assert (
        derive_title("#HR\nWorldwide 🌏\nSenior Recruiter (Support и Sales)\nremote")
        == "Senior Recruiter (Support и Sales)"
    )
    assert (
        derive_title("Senior Quality Manager Clue is a German technology company")
        == "Senior Quality Manager Clue"
    )
    assert derive_title("   \n#vacancy\n") == ""


def test_meta_line_and_hashtags() -> None:
    assert is_meta_line("#vacancy #remote") is True
    assert is_meta_line("Worldwide 🌏") is True
    assert is_meta_line("remote") is True
    assert is_meta_line("QA Lead") is False
    assert extract_hashtags("#vacancy #Remote #вакансия") == ["vacancy", "remote", "вакансия"]
