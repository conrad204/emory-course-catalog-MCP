"""Thin client for Emory's Atlas course-search API (the CollegeNET "fose" engine).

Reverse-engineered from https://atlas.emory.edu/. The whole site runs on one
endpoint with three routes:

    POST /api/?page=fose&route=search    -> list of sections matching criteria
    POST /api/?page=fose&route=details   -> full info for one section
    (the index page itself embeds the term / subject / campus filter lists)

No authentication is required. The only thing that matters is sending
browser-like headers (Origin / Referer / User-Agent) — without them the API
replies HTTP 202 with an empty body.

This module is deliberately free of any MCP/Claude dependency so it can be
reused as a plain library or scraper.
"""
from __future__ import annotations

import json
import re
import threading
import time
from html import unescape as _html_unescape
from typing import Any

import httpx

BASE = "https://atlas.emory.edu"
API_URL = f"{BASE}/api/"
INDEX_URL = f"{BASE}/"

_BROWSER_UA = (
    "Mozilla/5.0 (X11; Ubuntu; Linux x86_64; rv:151.0) "
    "Gecko/20100101 Firefox/151.0"
)

# Headers required to coax a 200 + JSON body out of the API. Drop Origin/Referer
# or send a non-browser User-Agent and the server returns 202 with no content.
_API_HEADERS = {
    "Accept": "application/json, text/javascript, */*; q=0.01",
    "Content-Type": "application/json",
    "X-Requested-With": "XMLHttpRequest",
    "Origin": BASE,
    "Referer": INDEX_URL,
    "User-Agent": _BROWSER_UA,
}
_INDEX_HEADERS = {
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
    "User-Agent": _BROWSER_UA,
}

_TAG_RE = re.compile(r"<[^>]+>")

# enrollment-status codes seen in the `enrl_stat` field of search results
_ENRL = {"O": "Open", "C": "Closed", "W": "Waitlist"}


def strip_html(value: Any) -> str:
    """Turn an HTML fragment (or anything) into clean, single-spaced text."""
    if value is None:
        return ""
    text = _TAG_RE.sub(" ", str(value))
    for entity, repl in (
        ("&nbsp;", " "), ("&amp;", "&"), ("&lt;", "<"), ("&gt;", ">"),
        ("&#39;", "'"), ("&quot;", '"'), ("&rsquo;", "’"), ("&ndash;", "–"),
    ):
        text = text.replace(entity, repl)
    text = re.sub(r"[ \t]{2,}", " ", text)
    return text.strip()


def status_label(code: Any) -> str:
    """Map an enrl_stat code (O/C/W) to a human label."""
    raw = str(code or "").strip().upper()
    return _ENRL.get(raw, raw or "Unknown")


def parse_seats(raw: Any) -> dict:
    """Parse the `seats` HTML blob into structured counts.

    Input looks like:
        <strong>Maximum Enrollment</strong>: 28 / <strong>Seats Avail</strong>: 22
        <br/><strong>Waitlist Total</strong>: 0, Auto-Enroll
    """
    text = strip_html(raw)

    def num(label: str) -> int | None:
        m = re.search(label + r"\D*(\d+)", text, re.IGNORECASE)
        return int(m.group(1)) if m else None

    return {
        "max_enrollment": num("Maximum Enrollment"),
        "available": num("Seats Avail"),
        "waitlist_total": num("Waitlist Total"),
        "raw": text,
    }


class AtlasError(RuntimeError):
    """Raised for any problem talking to or parsing Atlas."""


class AtlasClient:
    """Small caching, rate-limited client for the Atlas fose API."""

    def __init__(
        self,
        *,
        cache_ttl: float = 900.0,      # seconds to reuse a response
        min_interval: float = 0.1,     # min seconds between outbound calls (politeness)
        timeout: float = 20.0,
    ) -> None:
        self._client = httpx.Client(timeout=timeout, headers={"User-Agent": _BROWSER_UA})
        self._cache: dict[str, tuple[float, Any]] = {}
        self._cache_ttl = cache_ttl
        self._min_interval = min_interval
        self._last_call = 0.0
        self._lock = threading.Lock()
        self._filters: tuple[float, dict] | None = None

    # ------------------------------------------------------------------ low level
    def _throttle(self) -> None:
        with self._lock:
            wait = self._min_interval - (time.monotonic() - self._last_call)
            if wait > 0:
                time.sleep(wait)
            self._last_call = time.monotonic()

    def _post(self, route: str, payload: dict) -> dict:
        key = route + "|" + json.dumps(payload, sort_keys=True)
        now = time.monotonic()
        hit = self._cache.get(key)
        if hit and now - hit[0] < self._cache_ttl:
            return hit[1]
        self._throttle()
        try:
            resp = self._client.post(
                API_URL,
                params={"page": "fose", "route": route},
                content=json.dumps(payload),
                headers=_API_HEADERS,
            )
            resp.raise_for_status()
            data = resp.json()
        except httpx.HTTPError as exc:
            raise AtlasError(f"Atlas API request failed ({route}): {exc}") from exc
        except json.JSONDecodeError as exc:
            raise AtlasError(
                f"Atlas API returned a non-JSON body for route '{route}'. "
                "The site or its API may have changed."
            ) from exc
        self._cache[key] = (now, data)
        return data

    # -------------------------------------------------------------- filters cache
    def get_filters(self) -> dict:
        """Fetch + parse the index page into {terms, subjects, campuses}. Cached."""
        now = time.monotonic()
        if self._filters and now - self._filters[0] < self._cache_ttl:
            return self._filters[1]
        self._throttle()
        try:
            resp = self._client.get(INDEX_URL, headers=_INDEX_HEADERS)
            resp.raise_for_status()
            html = resp.text
        except httpx.HTTPError as exc:
            raise AtlasError(f"Could not load the Atlas index page: {exc}") from exc
        filters = _parse_filters(html)
        if not filters["terms"] or not filters["subjects"]:
            raise AtlasError(
                "Loaded the Atlas index but could not find the term/subject lists — "
                "the page format may have changed."
            )
        self._filters = (now, filters)
        return filters

    # ----------------------------------------------------------------- high level
    def search(
        self,
        srcdb: str,
        *,
        subject: str | None = None,
        keyword: str | None = None,
        camp: str | None = None,
    ) -> dict:
        criteria: list[dict] = []
        if subject:
            criteria.append({"field": "subject", "value": subject})
        if camp:
            criteria.append({"field": "camp", "value": camp})
        if keyword:
            criteria.append({"field": "keyword", "value": keyword})
        return self._post("search", {"other": {"srcdb": srcdb}, "criteria": criteria})

    def details(self, srcdb: str, code: str, crn: str) -> dict:
        return self._post(
            "details",
            {"group": f"code:{code}", "key": f"crn:{crn}", "srcdb": srcdb},
        )


def _parse_filters(html: str) -> dict:
    """Extract terms (from the srcDBs JS array) and subjects/campuses (from <option>s)."""
    terms: list[dict] = []
    m = re.search(r"srcDBs:\s*(\[[^\]]*\])", html)
    if m:
        try:
            for t in json.loads(m.group(1)):
                terms.append(
                    {
                        "code": t.get("code"),
                        "name": t.get("name"),
                        "short": t.get("short"),
                        "status": t.get("status"),
                    }
                )
        except json.JSONDecodeError:
            pass

    subjects: list[dict] = []
    campuses: list[dict] = []
    seen_sub: set[str] = set()
    seen_camp: set[str] = set()
    for value, label in re.findall(r'<option value="([^"]*)"[^>]*>([^<]+)</option>', html):
        label = _html_unescape(label.strip())
        if "@" in value:
            if value not in seen_camp:
                seen_camp.add(value)
                campuses.append({"code": value, "name": label})
        elif (
            value
            and value not in seen_sub
            and label.endswith("(" + value + ")")
            and all(ch.isupper() or ch == "_" for ch in value)
        ):
            seen_sub.add(value)
            subjects.append({"code": value, "name": label})

    return {"terms": terms, "subjects": subjects, "campuses": campuses}
