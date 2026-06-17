"""
Client for the data.police.uk API and supporting services.

data.police.uk is a free, open API — no authentication required.
Covers England, Wales and Northern Ireland.

Note on Scotland: only British Transport Police data is available
for Scotland, so crime levels will appear much lower than reality.
This is flagged in results where relevant.
"""

import time
import logging
from datetime import datetime, date
from typing import Optional

import requests

logger = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# Constants
# ---------------------------------------------------------------------------

POLICE_API_BASE = "https://data.police.uk/api"
POSTCODES_API_BASE = "https://api.postcodes.io"

# The API returns 503 when data for a month isn't published yet.
# Data is typically available 2-3 months after the recorded month.
HTTP_503_NOT_YET_AVAILABLE = 503

# Outcome codes considered "positive" (suspect identified / action taken)
POSITIVE_OUTCOMES = {
    "awaiting-court-result",
    "court-result-unavailable",
    "local-resolution",
    "deprived-of-property",
    "fined",
    "absolute-discharge",
    "cautioned",
    "drugs-possession-warning",
    "penalty-notice-issued",
    "community-penalty",
    "conditional-discharge",
    "suspended-sentence",
    "imprisoned",
    "other-court-disposal",
    "compensation",
    "sentenced-in-another-case",
    "charged",
    "not-guilty",
    "sent-to-crown-court",
    "unable-to-proceed",
}

# Outcome codes considered "negative" (no meaningful action)
NEGATIVE_OUTCOMES = {
    "no-further-action",
    "unable-to-prosecute",
    "formal-action-not-in-public-interest",
    "action-taken-by-another-organisation",
    "further-investigation-not-in-public-interest",
    "further-action-not-in-public-interest",
}

# Outcome codes that are genuinely pending / unresolved
PENDING_OUTCOMES = {
    "under-investigation",
    "status-update-unavailable",
}


# ---------------------------------------------------------------------------
# Exceptions
# ---------------------------------------------------------------------------

class PoliceAPIError(Exception):
    """Raised when the data.police.uk API returns an unexpected error."""


class PostcodeNotFoundError(Exception):
    """Raised when a postcode cannot be geocoded."""


class DataNotYetAvailableError(Exception):
    """Raised when requesting a month whose data isn't published yet."""


# ---------------------------------------------------------------------------
# Session setup
# ---------------------------------------------------------------------------

def _make_session() -> requests.Session:
    session = requests.Session()
    session.headers.update({
        "User-Agent": "crime-stats-uk/1.0 (github.com/stetho/crime-stats-uk)"
    })
    return session


_session = _make_session()


# ---------------------------------------------------------------------------
# Postcode geocoding (postcodes.io)
# ---------------------------------------------------------------------------

def postcode_to_latlng(postcode: str) -> tuple[float, float]:
    """
    Convert a UK postcode to (latitude, longitude) using postcodes.io.

    Args:
        postcode: UK postcode, e.g. "SE25 4XY". Spaces and case are handled.

    Returns:
        (latitude, longitude) as floats.

    Raises:
        PostcodeNotFoundError: If the postcode is invalid or not found.
    """
    clean = postcode.strip().upper().replace(" ", "")
    url = f"{POSTCODES_API_BASE}/postcodes/{clean}"

    resp = _session.get(url, timeout=10)

    if resp.status_code == 404:
        raise PostcodeNotFoundError(
            f"Postcode '{postcode}' not found. "
            "Check it's a valid current UK postcode."
        )

    resp.raise_for_status()
    data = resp.json()

    lat = data["result"]["latitude"]
    lng = data["result"]["longitude"]
    logger.debug("Geocoded %s → (%s, %s)", postcode, lat, lng)
    return lat, lng


def postcode_to_info(postcode: str) -> dict:
    """
    Return full postcodes.io metadata for a postcode.

    Useful fields include: admin_district, admin_ward, parliamentary_constituency,
    lsoa (Lower Super Output Area — used for IMD lookups), region.

    Args:
        postcode: UK postcode.

    Returns:
        dict of postcode metadata from postcodes.io.
    """
    clean = postcode.strip().upper().replace(" ", "")
    url = f"{POSTCODES_API_BASE}/postcodes/{clean}"

    resp = _session.get(url, timeout=10)

    if resp.status_code == 404:
        raise PostcodeNotFoundError(f"Postcode '{postcode}' not found.")

    resp.raise_for_status()
    return resp.json()["result"]


# ---------------------------------------------------------------------------
# Availability
# ---------------------------------------------------------------------------

def get_available_dates() -> list[str]:
    """
    Return the list of months for which crime data is available.

    Returns:
        List of month strings in 'YYYY-MM' format, oldest first.

    Example:
        ['2018-01', '2018-02', ..., '2024-10']
    """
    url = f"{POLICE_API_BASE}/crimes-street-dates"
    resp = _session.get(url, timeout=15)
    resp.raise_for_status()

    dates = [entry["date"] for entry in resp.json()]
    dates.sort()
    logger.debug("Available date range: %s → %s", dates[0], dates[-1])
    return dates


def get_latest_available_month() -> str:
    """Return the most recent month for which data is available."""
    return get_available_dates()[-1]


# ---------------------------------------------------------------------------
# Street-level crimes
# ---------------------------------------------------------------------------

def get_crimes(
    lat: float,
    lng: float,
    date: str,
    category: str = "all-crime",
) -> list[dict]:
    """
    Fetch street-level crimes within ~1 mile of a point for a given month.

    Args:
        lat: Latitude of the search point.
        lng: Longitude of the search point.
        date: Month in 'YYYY-MM' format.
        category: Crime category slug, or 'all-crime'. See get_crime_categories().

    Returns:
        List of crime dicts as returned by the API.

    Raises:
        DataNotYetAvailableError: If the requested month's data isn't published yet.
        PoliceAPIError: For other unexpected API errors.
    """
    url = f"{POLICE_API_BASE}/crimes-street/{category}"
    params = {"lat": lat, "lng": lng, "date": date}

    resp = _session.get(url, params=params, timeout=30)

    if resp.status_code == HTTP_503_NOT_YET_AVAILABLE:
        raise DataNotYetAvailableError(
            f"Data for {date} is not yet available. "
            f"Try {get_latest_available_month()} instead."
        )

    if not resp.ok:
        raise PoliceAPIError(
            f"Unexpected API response: {resp.status_code} for {resp.url}"
        )

    return resp.json()


def get_crimes_date_range(
    lat: float,
    lng: float,
    start: str,
    end: str,
    category: str = "all-crime",
    delay: float = 2.0,
) -> list[dict]:
    """
    Fetch crimes across a range of months, combining results into one list.

    Adds a 'month' field to each crime record (it's already there from the API,
    but this makes it explicit and consistent).

    Args:
        lat: Latitude.
        lng: Longitude.
        start: Start month, 'YYYY-MM'.
        end: End month, 'YYYY-MM' (inclusive).
        category: Crime category slug, or 'all-crime'.
        delay: Seconds to wait between requests (be a good API citizen).

    Returns:
        Combined list of crime dicts across all months.
    """
    months = _month_range(start, end)
    available = set(get_available_dates())

    all_crimes = []
    skipped = []

    for month in months:
        if month not in available:
            logger.warning("Month %s not in available data, skipping.", month)
            skipped.append(month)
            continue

        logger.info("Fetching %s crimes for %s...", category, month)
        crimes = get_crimes(lat, lng, month, category)
        all_crimes.extend(crimes)

        if delay:
            time.sleep(delay)

    if skipped:
        logger.warning("Skipped %d months (not yet available): %s", len(skipped), skipped)

    logger.info("Total crimes fetched: %d across %d months", len(all_crimes), len(months) - len(skipped))
    return all_crimes


# ---------------------------------------------------------------------------
# Outcomes
# ---------------------------------------------------------------------------

def get_outcomes_for_location(
    lat: float,
    lng: float,
    date: str,
) -> list[dict]:
    """
    Fetch crime outcomes within ~1 mile of a point for a given month.

    Note: outcomes are recorded when they happen, which may be months after
    the original crime. This endpoint returns outcomes recorded in the given
    month, not outcomes for crimes that occurred in that month.

    Args:
        lat: Latitude.
        lng: Longitude.
        date: Month in 'YYYY-MM' format.

    Returns:
        List of outcome dicts.
    """
    url = f"{POLICE_API_BASE}/outcomes-at-location"
    params = {"lat": lat, "lng": lng, "date": date}

    resp = _session.get(url, params=params, timeout=30)

    if resp.status_code == HTTP_503_NOT_YET_AVAILABLE:
        raise DataNotYetAvailableError(
            f"Outcomes data for {date} is not yet available."
        )

    if not resp.ok:
        raise PoliceAPIError(
            f"Unexpected API response: {resp.status_code} for {resp.url}"
        )

    return resp.json()


# ---------------------------------------------------------------------------
# Stop and search
# ---------------------------------------------------------------------------

def get_stop_and_search(
    lat: float,
    lng: float,
    date: str,
) -> list[dict]:
    """
    Fetch stop and search records within ~1 mile of a point for a given month.

    Args:
        lat: Latitude.
        lng: Longitude.
        date: Month in 'YYYY-MM' format.

    Returns:
        List of stop and search dicts, or empty list if none recorded.
    """
    url = f"{POLICE_API_BASE}/stops-street"
    params = {"lat": lat, "lng": lng, "date": date}

    resp = _session.get(url, params=params, timeout=30)

    if resp.status_code == HTTP_503_NOT_YET_AVAILABLE:
        raise DataNotYetAvailableError(
            f"Stop and search data for {date} is not yet available."
        )

    if resp.status_code == 404:
        # Some forces don't provide stop and search data
        logger.warning("No stop and search data available for this location/date.")
        return []

    if not resp.ok:
        raise PoliceAPIError(
            f"Unexpected API response: {resp.status_code} for {resp.url}"
        )

    return resp.json()


# ---------------------------------------------------------------------------
# Reference data
# ---------------------------------------------------------------------------

def get_crime_categories(date: Optional[str] = None) -> list[dict]:
    """
    Return available crime categories (and their slugs) for a given month.

    Args:
        date: Optional month in 'YYYY-MM'. Defaults to latest available.

    Returns:
        List of dicts with 'url' (slug) and 'name' keys.

    Example:
        [{'url': 'all-crime', 'name': 'All crime'}, ...]
    """
    if date is None:
        date = get_latest_available_month()

    url = f"{POLICE_API_BASE}/crime-categories"
    resp = _session.get(url, params={"date": date}, timeout=10)
    resp.raise_for_status()
    return resp.json()


def get_forces() -> list[dict]:
    """
    Return all police forces covered by the API.

    Returns:
        List of dicts with 'id' and 'name' keys.
    """
    url = f"{POLICE_API_BASE}/forces"
    resp = _session.get(url, timeout=10)
    resp.raise_for_status()
    return resp.json()


# ---------------------------------------------------------------------------
# Outcome classification helpers
# ---------------------------------------------------------------------------

def classify_outcome(outcome_code: Optional[str]) -> str:
    """
    Classify an outcome code into a broad category for analysis.

    Args:
        outcome_code: The outcome code string from the API, or None.

    Returns:
        One of: 'positive', 'negative', 'pending', 'no_outcome'
    """
    if outcome_code is None:
        return "no_outcome"
    if outcome_code in POSITIVE_OUTCOMES:
        return "positive"
    if outcome_code in NEGATIVE_OUTCOMES:
        return "negative"
    if outcome_code in PENDING_OUTCOMES:
        return "pending"
    # Unknown code — treat as pending
    logger.warning("Unknown outcome code: %s", outcome_code)
    return "pending"


# ---------------------------------------------------------------------------
# Internal helpers
# ---------------------------------------------------------------------------

def _month_range(start: str, end: str) -> list[str]:
    """
    Generate a list of 'YYYY-MM' strings from start to end inclusive.

    Args:
        start: 'YYYY-MM'
        end: 'YYYY-MM'

    Returns:
        List of month strings.
    """
    start_dt = datetime.strptime(start, "%Y-%m")
    end_dt = datetime.strptime(end, "%Y-%m")

    months = []
    current = start_dt
    while current <= end_dt:
        months.append(current.strftime("%Y-%m"))
        # Advance by one month
        if current.month == 12:
            current = current.replace(year=current.year + 1, month=1)
        else:
            current = current.replace(month=current.month + 1)

    return months


# ---------------------------------------------------------------------------
# Force detection and outcomes quality check
# ---------------------------------------------------------------------------

# Forces known to have poor or missing outcomes data in the API.
# Based on community knowledge and empirical checking.
# The Met is the most significant gap — ~20% of all England & Wales crime.
FORCES_WITH_POOR_OUTCOMES = {
    "metropolitan",
    "city-of-london",
}

def locate_force(lat: float, lng: float) -> dict:
    """
    Return the police force and neighbourhood for a given location.

    Args:
        lat: Latitude.
        lng: Longitude.

    Returns:
        Dict with 'force' (force id string) and 'neighbourhood' keys.

    Raises:
        PoliceAPIError: If the location cannot be matched to a force.
    """
    url = f"{POLICE_API_BASE}/locate-neighbourhood"
    params = {"q": f"{lat},{lng}"}

    resp = _session.get(url, params=params, timeout=10)

    if resp.status_code == 404:
        raise PoliceAPIError(
            "Location could not be matched to a police force. "
            "Check coordinates are within England, Wales, or Northern Ireland. "
            "Note: Scotland is not covered (only BTP data available there)."
        )

    resp.raise_for_status()
    return resp.json()


def check_outcomes_available(
    lat: float,
    lng: float,
    force_id: str,
    sample_month: Optional[str] = None,
) -> dict:
    """
    Check whether outcomes data is practically available for a location.

    Combines a known-poor-forces list with a live spot-check against the API
    using a month old enough that outcomes should have been recorded.

    Args:
        lat: Latitude.
        lng: Longitude.
        force_id: Force ID string from locate_force().
        sample_month: Month to use for spot-check. Defaults to 12 months ago.

    Returns:
        Dict with keys:
            'available' (bool),
            'force_id' (str),
            'known_poor' (bool),
            'sample_month' (str),
            'sample_crimes' (int),
            'sample_with_outcomes' (int),
            'coverage_pct' (float),
            'warning' (str or None)
    """
    known_poor = force_id in FORCES_WITH_POOR_OUTCOMES

    # Pick a sample month 12 months back — old enough for outcomes to exist
    if sample_month is None:
        dates = get_available_dates()
        sample_month = dates[-12] if len(dates) >= 12 else dates[0]

    time.sleep(2)
    crimes = get_crimes(lat, lng, sample_month)
    total = len(crimes)
    with_outcomes = sum(1 for c in crimes if c.get("outcome_status") is not None)
    coverage = (with_outcomes / total * 100) if total > 0 else 0.0

    available = coverage > 5.0  # 5% threshold — some nulls are normal (ASB etc.)

    warning = None
    if not available and known_poor:
        warning = (
            f"'{force_id}' is known to have poor outcomes data in this API. "
            f"Only {coverage:.1f}% of crimes in {sample_month} have outcomes recorded. "
            "The outcomes analysis sections of this notebook will not be meaningful "
            "for this location. Consider using a postcode in a different force area, "
            "or use the bulk CSV download from data.police.uk for outcomes data."
        )
    elif not available:
        warning = (
            f"Only {coverage:.1f}% of crimes in {sample_month} have outcomes recorded "
            f"for force '{force_id}'. Outcomes analysis may not be reliable here."
        )

    return {
        "available": available,
        "force_id": force_id,
        "known_poor": known_poor,
        "sample_month": sample_month,
        "sample_crimes": total,
        "sample_with_outcomes": with_outcomes,
        "coverage_pct": coverage,
        "warning": warning,
    }
