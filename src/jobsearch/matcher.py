from __future__ import annotations

import re

from .config import AppConfig
from .models import Job, MatchResult, WorkMode
from .normalize import contains_phrase, fold, remote_restriction


class Matcher:
    """Applies title, skills and location rules from the config to a Job."""

    def __init__(self, cfg: AppConfig) -> None:
        self.cfg = cfg
        self._title_include = [(p, re.compile(p, re.IGNORECASE)) for p in cfg.titles.include]
        self._title_exclude = [(p, re.compile(p, re.IGNORECASE)) for p in cfg.titles.exclude]
        self._skill_groups: dict[str, list[tuple[str, str]]] = {
            group: [(alias, fold(alias)) for alias in aliases]
            for group, aliases in cfg.skills.groups.items()
        }
        self._skill_exclude = [(alias, fold(alias)) for alias in cfg.skills.exclude]
        self._home_aliases = [fold(a) for a in cfg.location.home_aliases if a.strip()]

    # -- title ---------------------------------------------------------------
    def match_title(self, title: str) -> str | None:
        """Return the include pattern that matched, or None."""
        text = (title or "").strip()
        if not text:
            return None
        for _, rx in self._title_exclude:
            if rx.search(text):
                return None
        for pattern, rx in self._title_include:
            if rx.search(text):
                return pattern
        return None

    # -- skills --------------------------------------------------------------
    def skills_excluded(self, text: str) -> str | None:
        """Return the stop-word from skills.exclude that was found, or None.

        This is the only hard skill-based rejection.
        """
        if not self._skill_exclude:
            return None
        folded = fold(text or "")
        for alias, folded_alias in self._skill_exclude:
            if contains_phrase(folded, folded_alias):
                return alias
        return None

    def _skill_hits(self, folded: str) -> tuple[list[str], int]:
        """Return (display list of matched aliases, number of matched groups)."""
        matched_terms: list[str] = []
        matched_groups = 0
        for aliases in self._skill_groups.values():
            hit: str | None = None
            for alias, folded_alias in aliases:
                if contains_phrase(folded, folded_alias):
                    hit = alias
                    break
            if hit is not None:
                matched_groups += 1
                if hit not in matched_terms:
                    matched_terms.append(hit)
        return matched_terms, matched_groups

    def match_skills(self, text: str) -> tuple[bool, list[str]]:
        """Return (enough_skill_groups, display list of matched skill terms).

        Skill groups are advisory: a title match is enough to pass, and a missing
        skill match only adds a comment to the vacancy.
        """
        if not self._skill_groups:
            return True, []
        matched_terms, matched_groups = self._skill_hits(fold(text))
        mode = self.cfg.skills.mode
        if mode == "any":
            ok = matched_groups >= 1
        elif mode == "all":
            ok = matched_groups == len(self._skill_groups)
        else:
            ok = matched_groups >= self.cfg.skills.min_matches
        return ok, matched_terms

    def skills_percent(self, text: str) -> int:
        """Share of configured skill groups found in the text, rounded to a percent."""
        if not self._skill_groups:
            return 0
        _, matched_groups = self._skill_hits(fold(text))
        return round(matched_groups * 100 / len(self._skill_groups))

    # -- location ------------------------------------------------------------
    def _find_home(self, text: str) -> str | None:
        if not text:
            return None
        folded = fold(text)
        for alias in self._home_aliases:
            if contains_phrase(folded, alias):
                return alias
        return None

    def match_location(self, job: Job) -> tuple[bool, str, bool]:
        """Return (ok, human-readable note, flagged)."""
        loc_cfg = self.cfg.location
        mode = job.work_mode
        loc_text = " ; ".join(job.locations).strip()
        # For structured sources the location field is authoritative;
        # for free-form posts (Telegram) it is empty, so fall back to the text.
        home_source = loc_text if loc_text else job.description[:4000]
        home_hit = self._find_home(home_source)

        if mode == WorkMode.REMOTE:
            if not loc_cfg.remote_allowed:
                return False, "remote is not allowed by config", False
            restriction = remote_restriction(loc_text) or remote_restriction(job.description)
            if restriction:
                return True, f"Remote ({restriction})", loc_cfg.flag_remote_restrictions
            return True, "Remote (worldwide)", False

        if mode in (WorkMode.HYBRID, WorkMode.ONSITE):
            if home_hit:
                return True, f"{loc_cfg.home_name} ({mode.value})", False
            where = loc_text or job.description[:80].replace("\n", " ")
            return False, f"{mode.value}, not {loc_cfg.home_name}: {where}", False

        # work mode unknown: the type of work (remote / office / hybrid) could not
        # be determined, so the vacancy passes; the note keeps the location visible.
        if home_hit:
            return True, f"{loc_cfg.home_name} (work mode unknown)", False
        where = loc_text or job.description[:80].replace("\n", " ").strip()
        note = f"{where} (work mode unknown)" if where else "location/work mode unknown"
        if loc_cfg.unknown == "exclude":
            return False, note, False
        return True, note, loc_cfg.unknown == "flag"

    # -- full match ----------------------------------------------------------
    def match(self, job: Job) -> MatchResult:
        title_rule = self.match_title(job.title)
        if title_rule is None:
            return MatchResult(matched=False, reason="title")
        text = job.search_text
        excluded = self.skills_excluded(text)
        if excluded is not None:
            return MatchResult(
                matched=False,
                title_rule=title_rule,
                reason=f"skills_exclude:{excluded}",
            )
        # Skills are advisory: no skill match does not reject a title match.
        skills_ok, skills = self.match_skills(text)
        skills_missing = bool(self._skill_groups) and not skills_ok
        skills_percent = self.skills_percent(text)
        loc_ok, loc_note, flagged = self.match_location(job)
        if not loc_ok:
            return MatchResult(
                matched=False,
                title_rule=title_rule,
                skills=skills,
                location_note=loc_note,
                reason="location",
                skills_missing=skills_missing,
                skills_percent=skills_percent,
            )
        return MatchResult(
            matched=True,
            title_rule=title_rule,
            skills=skills,
            location_note=loc_note,
            reason="ok",
            flagged=flagged,
            skills_missing=skills_missing,
            skills_percent=skills_percent,
        )
