"""Emory Atlas MCP server — ask Claude about course registration in plain English.

Exposes the reverse-engineered atlas.emory.edu course-search API as MCP tools so
Claude Desktop can answer natural-language questions about courses, sections,
descriptions, and seat availability.

Run directly for Claude Desktop (stdio transport):

    python server.py

Tools:
    list_terms          - available academic terms (Fall/Spring/Summer by year)
    list_subjects       - departments and their subject codes
    search_courses      - find sections by subject/keyword; status (open/closed)
    get_course_details  - full info for one course incl. exact seat counts
    get_catalog         - every distinct course in a subject, with descriptions
"""
from __future__ import annotations

from mcp.server.fastmcp import FastMCP

from atlas_client import (
    AtlasClient,
    AtlasError,
    parse_seats,
    status_label,
    strip_html,
)

mcp = FastMCP("emory-atlas")
client = AtlasClient()


# --------------------------------------------------------------------------- resolve
def _resolve_term(term: str | None) -> tuple[str, str]:
    """Return (srcdb_code, display_name). None -> the current (default) term."""
    terms = client.get_filters()["terms"]
    if not terms:
        raise AtlasError("Atlas returned no terms.")
    published = [t for t in terms if t.get("status") == "clss-publish"] or terms
    if not term:
        first = published[0]
        return first["code"], first["name"]
    q = term.strip().lower()
    for t in terms:
        candidates = {
            str(t.get("code", "")).lower(),
            str(t.get("name", "")).lower(),
            str(t.get("short", "")).lower(),
        }
        if q in candidates:
            return t["code"], t["name"]
    loose = [t for t in terms if q in str(t.get("name", "")).lower()]
    if len(loose) == 1:
        return loose[0]["code"], loose[0]["name"]
    options = ", ".join(t["name"] for t in published[:8])
    raise AtlasError(
        f"Unknown term '{term}'. Current/published terms: {options}. "
        "Call list_terms for the full list."
    )


def _base_name(subject: dict) -> str:
    """A subject's display name with its trailing '(CODE)' stripped, lowercased.
    'Mathematics (MATH)' -> 'mathematics'."""
    name, code = subject["name"], subject["code"]
    suffix = "(" + code + ")"
    if name.endswith(suffix):
        name = name[: -len(suffix)]
    return name.strip().lower()


def _resolve_subject(subject: str) -> tuple[str, str]:
    """Return (subject_code, display_name) from a code or a name.

    Resolution order, each preferring the main campus over Oxford ('_OX') when a
    tier yields several hits: exact code -> exact name -> name substring.
    """
    subjects = client.get_filters()["subjects"]
    q = subject.strip().lower()

    def pick(candidates: list[dict]) -> tuple[str, str] | None:
        if len(candidates) == 1:
            return candidates[0]["code"], candidates[0]["name"]
        main = [s for s in candidates if not s["code"].endswith("_OX")]
        if len(main) == 1:
            return main[0]["code"], main[0]["name"]
        return None

    for s in subjects:  # exact code, e.g. "MATH"
        if s["code"].lower() == q:
            return s["code"], s["name"]
    if (hit := pick([s for s in subjects if _base_name(s) == q])):  # exact name
        return hit
    matches = [s for s in subjects if q in s["name"].lower()]      # name substring
    if (hit := pick(matches)):
        return hit
    if not matches:
        raise AtlasError(
            f"No subject matches '{subject}'. Call list_subjects to browse codes."
        )
    sample = "; ".join(f"{s['code']} = {s['name']}" for s in matches[:10])
    raise AtlasError(
        f"'{subject}' matches several subjects: {sample}. Pass an exact subject code."
    )


def _find_crn(srcdb: str, code: str) -> str:
    """Find a representative CRN for a course code in a term (descriptions are
    shared across all sections of a course)."""
    data = client.search(srcdb, keyword=code)
    target = " ".join(code.upper().split())
    results = data.get("results", []) or []
    for r in results:
        if " ".join(str(r.get("code", "")).upper().split()) == target:
            return str(r.get("crn"))
    if results:
        return str(results[0].get("crn"))
    raise AtlasError(f"Could not find any section for '{code}' in this term.")


def _compact_section(r: dict) -> dict:
    return {
        "code": r.get("code"),
        "title": r.get("title"),
        "crn": r.get("crn"),
        "section": r.get("no"),
        "instructor": r.get("instr") or "TBA",
        "meets": r.get("meets") or "TBA",
        "status": status_label(r.get("enrl_stat")),
        "cancelled": bool(r.get("isCancelled")),
    }


# ----------------------------------------------------------------------------- tools
@mcp.tool()
def list_terms() -> list[dict]:
    """List the academic terms available in Emory's Atlas (Fall/Spring/Summer by year).

    Call this when the user names a term you need to pin down ("next fall",
    "spring 2025") or asks which terms exist. Other tools accept a term either as
    one of these names ("Fall 2026") or as its `code`. `registration_open` marks
    terms currently published for registration; `is_default` marks the single term
    a tool uses when its `term` argument is omitted.
    """
    terms = client.get_filters()["terms"]
    published = [t for t in terms if t.get("status") == "clss-publish"] or terms
    default_code = published[0].get("code") if published else None
    return [
        {
            "term": t.get("name"),
            "code": t.get("code"),
            "registration_open": t.get("status") == "clss-publish",
            "is_default": t.get("code") == default_code,
        }
        for t in terms
    ]


@mcp.tool()
def list_subjects(query: str | None = None) -> list[dict]:
    """List course subjects (departments) with their codes, e.g. {"code": "MATH",
    "name": "Mathematics (MATH)"}.

    Call this to translate a department the user names in plain English ("math",
    "computer science", "psych") into the subject code that search_courses and
    get_catalog expect. Pass `query` to filter by name or code (case-insensitive);
    omit it to get the full list (~255 subjects). Note: codes ending in "_OX" are
    Oxford College sections.
    """
    subjects = client.get_filters()["subjects"]
    if query:
        q = query.strip().lower()
        subjects = [s for s in subjects if q in s["name"].lower() or q in s["code"].lower()]
    return subjects


@mcp.tool()
def search_courses(
    subject: str | None = None,
    keyword: str | None = None,
    term: str | None = None,
    campus: str | None = None,
    open_only: bool = False,
    limit: int = 100,
) -> dict:
    """Search Emory course sections. Returns each matching section with its CRN,
    instructor, meeting time, and registration status (Open / Closed / Waitlist).

    Call this when the user asks what courses or sections exist, who teaches
    something, when a class meets, or whether sections are open. Provide at least
    one of `subject` (a code like "MATH" or a name like "mathematics") or `keyword`
    (free text like "calculus" or "machine learning"). `term` accepts a name
    ("Fall 2026") or code and defaults to the current term. `campus` is optional
    (e.g. "ATL@ATLANTA", "OXF@OXFORD"). Set `open_only` to drop closed sections.
    For a course's full description, prerequisites, or exact seat counts, follow up
    with get_course_details.
    """
    if not subject and not keyword:
        raise AtlasError("Provide a subject and/or a keyword to search.")
    srcdb, term_name = _resolve_term(term)
    subj_code, subj_name = _resolve_subject(subject) if subject else (None, None)
    data = client.search(srcdb, subject=subj_code, keyword=keyword, camp=campus)

    sections = [_compact_section(r) for r in (data.get("results") or [])]
    if open_only:
        sections = [s for s in sections if s["status"] == "Open"]
    total = len(sections)
    return {
        "term": term_name,
        "subject": subj_name,
        "keyword": keyword,
        "campus": campus,
        "total_sections": total,
        "showing": min(total, limit),
        "truncated": total > limit,
        "sections": sections[:limit],
    }


@mcp.tool()
def get_course_details(code: str, term: str | None = None, crn: str | None = None) -> dict:
    """Get full details for a single course: description, credit hours,
    prerequisites/restrictions, general-education requirements, when it's offered,
    meeting time + location, instructor + email, and exact seat counts
    (max enrollment / seats available / waitlist).

    Call this when the user wants to know what a course is about, its prerequisites,
    or how many seats are left. `code` is like "MATH 111". `term` defaults to the
    current term. If `crn` is omitted, the first matching section is used — the
    description, prerequisites, and credit hours are identical across a course's
    sections; only the seat counts and meeting info are specific to that section.
    """
    srcdb, term_name = _resolve_term(term)
    code = code.strip()
    crn = crn or _find_crn(srcdb, code)
    d = client.details(srcdb, code, crn)
    if not d or not d.get("code"):
        raise AtlasError(f"No details found for {code} (CRN {crn}) in {term_name}.")
    return {
        "code": d.get("code"),
        "title": d.get("title"),
        "term": term_name,
        "section": d.get("section"),
        "crn": d.get("crn"),
        "credit_hours": strip_html(d.get("hours_html")),
        "description": strip_html(d.get("description")),
        "status": strip_html(d.get("enrl_stat_html")) or status_label(d.get("enrl_stat")),
        "seats": parse_seats(d.get("seats")),
        "when_offered": strip_html(d.get("crse_typoff_html")),
        "requirements_fulfilled": strip_html(d.get("clss_assoc_rqmnt_designt_html")),
        "registration_restrictions": strip_html(d.get("registration_restrictions")),
        "consent_required": strip_html(d.get("consent_required")),
        "attributes": strip_html(d.get("attributes")),
        "meeting": strip_html(d.get("meeting_html")),
        "instructor": strip_html(d.get("instructordetail_html")),
        "notes": strip_html(d.get("clssnotes")),
    }


@mcp.tool()
def get_catalog(subject: str, term: str | None = None, limit: int = 60) -> dict:
    """Get every distinct course in a subject for a term, each with its catalog
    description — deduplicated to one entry per course (not per section).

    Call this for requests like "list all the math courses and what they cover" or
    to build a department's course list. `subject` accepts a code ("MATH") or a name
    ("mathematics"); `term` defaults to the current term. This makes one API call
    per distinct course, so it is capped at `limit` courses (default 60) — `truncated`
    is true if there were more. For a single course, prefer get_course_details.
    """
    srcdb, term_name = _resolve_term(term)
    subj_code, subj_name = _resolve_subject(subject)
    data = client.search(srcdb, subject=subj_code)

    representative: dict[str, dict] = {}
    for r in data.get("results") or []:
        c = r.get("code")
        if c and c not in representative:
            representative[c] = r

    courses: list[dict] = []
    for code, r in list(representative.items())[:limit]:
        try:
            d = client.details(srcdb, code, str(r.get("crn")))
            courses.append(
                {
                    "code": code,
                    "title": d.get("title") or r.get("title"),
                    "credit_hours": strip_html(d.get("hours_html")),
                    "description": strip_html(d.get("description")) or "(no description listed)",
                }
            )
        except AtlasError:
            courses.append(
                {
                    "code": code,
                    "title": r.get("title"),
                    "description": "(could not load description)",
                }
            )

    return {
        "term": term_name,
        "subject": subj_name,
        "total_courses": len(representative),
        "showing": len(courses),
        "truncated": len(representative) > limit,
        "courses": courses,
    }


if __name__ == "__main__":
    mcp.run()
