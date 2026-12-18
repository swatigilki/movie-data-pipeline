"""Data extraction from MovieLens CSV files and the OMDb REST API."""

from __future__ import annotations

import logging
import re
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import pandas as pd
import requests

logger = logging.getLogger(__name__)

# Matches MovieLens titles like "Toy Story (1995)" or "Title, The (1995)"
_TITLE_YEAR_RE = re.compile(r"^(.*?)\s*\((\d{4})\)\s*$")
# Matches trailing article patterns such as "American President, The"
_TRAILING_ARTICLE_RE = re.compile(r"^(.*?),\s*(The|A|An)$", re.IGNORECASE)
# Matches alternate title in parentheses before the year, e.g. "City of Lost Children, The (Cité des enfants perdus, La)"
_ALT_PARENS_RE = re.compile(r"^(.*?)\s*\([^()]+\)\s*$")


class OMDbAuthError(RuntimeError):
    """Raised when the OMDb API key is missing or rejected (HTTP 401)."""


class OMDbRateLimitError(RuntimeError):
    """Raised when OMDb API daily/rate request limit is exhausted."""


def extract_movies_csv(file_path: Path) -> pd.DataFrame:
    """Read and validate the MovieLens movies.csv file."""
    if not file_path.exists():
        raise FileNotFoundError(f"Movies CSV file not found: {file_path}")

    df = pd.read_csv(file_path)
    required_cols = {"movieId", "title", "genres"}
    missing = required_cols - set(df.columns)
    if missing:
        raise ValueError(f"movies.csv is missing required columns: {sorted(missing)}")

    logger.info("Extracted %d movie records from %s.", len(df), file_path)
    return df


def extract_ratings_csv(file_path: Path) -> pd.DataFrame:
    """Read and validate the MovieLens ratings.csv file."""
    if not file_path.exists():
        raise FileNotFoundError(f"Ratings CSV file not found: {file_path}")

    df = pd.read_csv(file_path)
    required_cols = {"userId", "movieId", "rating", "timestamp"}
    missing = required_cols - set(df.columns)
    if missing:
        raise ValueError(f"ratings.csv is missing required columns: {sorted(missing)}")

    logger.info("Extracted %d rating records from %s.", len(df), file_path)
    return df


def parse_movielens_title(raw_title: str) -> tuple[str, int | None]:
    """Extract clean movie title and optional release year from a MovieLens title string."""
    if not isinstance(raw_title, str):
        return "", None

    cleaned = raw_title.strip()
    release_year: int | None = None

    match = _TITLE_YEAR_RE.match(cleaned)
    if match:
        cleaned = match.group(1).strip()
        year_val = int(match.group(2))
        if 1870 <= year_val <= 2100:
            release_year = year_val

    return cleaned, release_year


def _build_title_candidates(clean_title: str) -> list[str]:
    """Generate ordered search title variants for higher OMDb match accuracy."""
    candidates: list[str] = []

    def _add(val: str) -> None:
        v = val.strip()
        if v and v not in candidates:
            candidates.append(v)

    def _move_article(text_val: str) -> str:
        art_match = _TRAILING_ARTICLE_RE.match(text_val.strip())
        if art_match:
            return f"{art_match.group(2)} {art_match.group(1)}"
        return text_val

    # First strip alternate foreign-title parentheses if present for a cleaner primary title
    alt_match = _ALT_PARENS_RE.match(clean_title)
    primary = alt_match.group(1).strip() if alt_match else clean_title

    _add(_move_article(primary))
    _add(primary)
    if primary != clean_title:
        _add(_move_article(clean_title))
        _add(clean_title)

    return candidates


@dataclass
class OMDbClient:
    """HTTP client for querying the OMDb REST API with retries and rate-limit handling."""

    api_key: str
    base_url: str = "https://www.omdbapi.com/"
    timeout_seconds: int = 10
    max_retries: int = 3
    rate_limit_delay: float = 0.15

    def __post_init__(self) -> None:
        self._session = requests.Session()

    def close(self) -> None:
        """Close the underlying HTTP session."""
        self._session.close()

    def validate_key(self) -> None:
        """Ensure an OMDb API key is configured and not a placeholder."""
        if not self.api_key or self.api_key == "your_omdb_api_key_here":
            raise OMDbAuthError(
                "OMDB_API_KEY is not configured. Set a valid key in your .env file."
            )

    def verify_api_access(self) -> None:
        """Verify live OMDb API connectivity and key validity with a single test request."""
        self.validate_key()
        try:
            resp = self._session.get(
                self.base_url,
                params={"apikey": self.api_key, "i": "tt0114709"},
                timeout=self.timeout_seconds,
            )
        except requests.RequestException as exc:
            raise ConnectionError(f"Failed to reach OMDb API at {self.base_url}: {exc}") from exc

        if resp.status_code == 401:
            raise OMDbAuthError("OMDb API rejected the API key (HTTP 401 Unauthorized).")

        try:
            payload = resp.json()
        except ValueError as exc:
            raise ConnectionError(
                f"OMDb API returned non-JSON response (HTTP {resp.status_code})."
            ) from exc

        if payload.get("Response") == "False":
            error_msg = str(payload.get("Error", "Unknown error"))
            if "invalid api key" in error_msg.lower():
                raise OMDbAuthError(f"OMDb API error: {error_msg}")
            if "limit reached" in error_msg.lower():
                raise OMDbRateLimitError(f"OMDb API rate limit reached: {error_msg}")

        logger.info("Successfully verified OMDb API connectivity and API key.")

    def _request_omdb(self, params: dict[str, Any]) -> dict[str, Any] | None:
        """Execute a single OMDb GET request with retry/backoff for transient failures."""
        query_params = {"apikey": self.api_key, **params}

        for attempt in range(1, self.max_retries + 1):
            try:
                response = self._session.get(
                    self.base_url,
                    params=query_params,
                    timeout=self.timeout_seconds,
                )
            except requests.Timeout:
                logger.warning(
                    "OMDb request timed out (attempt %d/%d) for params=%s",
                    attempt,
                    self.max_retries,
                    params,
                )
                if attempt < self.max_retries:
                    time.sleep(0.5 * attempt)
                    continue
                return None
            except requests.RequestException as exc:
                logger.warning(
                    "OMDb network error (attempt %d/%d) for params=%s: %s",
                    attempt,
                    self.max_retries,
                    params,
                    exc,
                )
                if attempt < self.max_retries:
                    time.sleep(0.5 * attempt)
                    continue
                return None

            if response.status_code == 401:
                raise OMDbAuthError("OMDb API returned HTTP 401 Unauthorized (invalid API key).")

            if response.status_code == 429 or response.status_code >= 500:
                logger.warning(
                    "OMDb HTTP %d (attempt %d/%d) for params=%s",
                    response.status_code,
                    attempt,
                    self.max_retries,
                    params,
                )
                if attempt < self.max_retries:
                    time.sleep(1.0 * attempt)
                    continue
                if response.status_code == 429:
                    raise OMDbRateLimitError("OMDb API rate limit exceeded (HTTP 429).")
                return None

            try:
                data = response.json()
            except ValueError:
                logger.warning("OMDb returned invalid JSON for params=%s", params)
                return None

            if not isinstance(data, dict):
                logger.warning("OMDb returned unexpected JSON structure for params=%s", params)
                return None

            if data.get("Response") == "False":
                error_msg = str(data.get("Error", "Unknown OMDb error"))
                lowered = error_msg.lower()
                if "invalid api key" in lowered:
                    raise OMDbAuthError(f"OMDb API key rejected: {error_msg}")
                if "request limit reached" in lowered:
                    raise OMDbRateLimitError(f"OMDb daily request limit reached: {error_msg}")
                return None

            return data

        return None

    def fetch_movie_details(
        self,
        title: str,
        year: int | None = None,
        imdb_id: str | None = None,
    ) -> dict[str, Any] | None:
        """Fetch additional metadata for one movie from OMDb."""
        self.validate_key()

        if imdb_id:
            result = self._request_omdb({"i": imdb_id, "plot": "short"})
            if result is not None:
                return _extract_omdb_fields(result)

        candidates = _build_title_candidates(title)
        for candidate in candidates:
            if year is not None:
                result = self._request_omdb({"t": candidate, "y": str(year), "type": "movie"})
                if result is not None:
                    return _extract_omdb_fields(result)

            result = self._request_omdb({"t": candidate, "type": "movie"})
            if result is not None:
                return _extract_omdb_fields(result)

        return None


def _extract_omdb_fields(payload: dict[str, Any]) -> dict[str, Any]:
    """Extract the required metadata fields from a raw OMDb JSON payload."""
    return {
        "imdb_id": payload.get("imdbID"),
        "omdb_year": payload.get("Year"),
        "director": payload.get("Director"),
        "actors": payload.get("Actors"),
        "plot": payload.get("Plot"),
        "runtime": payload.get("Runtime"),
        "language": payload.get("Language"),
        "country": payload.get("Country"),
        "box_office": payload.get("BoxOffice"),
        "imdb_rating": payload.get("imdbRating"),
    }


def enrich_movies_with_omdb(
    movies_df: pd.DataFrame,
    client: OMDbClient,
    max_movies: int = 0,
    existing_enriched_ids: set[int] | None = None,
) -> tuple[pd.DataFrame, dict[str, int]]:
    """Fetch OMDb metadata for movies in movies_df without stopping on missing films."""
    existing_ids = existing_enriched_ids or set()
    records: list[dict[str, Any]] = []
    stats = {
        "requested": 0,
        "found": 0,
        "not_found": 0,
        "skipped_existing": 0,
        "skipped_limit": 0,
        "rate_limited": 0,
    }

    rate_limit_hit = False

    for row in movies_df.itertuples(index=False):
        movie_id = int(row.movieId)
        raw_title = str(row.title)

        if movie_id in existing_ids:
            stats["skipped_existing"] += 1
            continue

        if max_movies > 0 and stats["requested"] >= max_movies:
            stats["skipped_limit"] += 1
            continue

        if rate_limit_hit:
            stats["rate_limited"] += 1
            continue

        clean_title, parsed_year = parse_movielens_title(raw_title)
        stats["requested"] += 1

        try:
            details = client.fetch_movie_details(title=clean_title, year=parsed_year)
        except OMDbRateLimitError as exc:
            logger.warning(
                "OMDb rate limit reached after %d requests (%s). "
                "Continuing ETL with MovieLens data for remaining movies.",
                stats["requested"],
                exc,
            )
            rate_limit_hit = True
            stats["rate_limited"] += 1
            continue
        except OMDbAuthError:
            raise
        except Exception as exc:  # noqa: BLE001
            logger.warning("Unexpected error fetching OMDb data for '%s': %s", raw_title, exc)
            stats["not_found"] += 1
            continue

        if details is not None:
            stats["found"] += 1
            records.append({"movieId": movie_id, **details, "omdb_enriched": 1})
        else:
            stats["not_found"] += 1
            logger.debug("OMDb match not found for movieId=%d ('%s').", movie_id, raw_title)

        if client.rate_limit_delay > 0:
            time.sleep(client.rate_limit_delay)

    logger.info(
        "OMDb extraction summary: requested=%d, found=%d, not_found=%d, "
        "skipped_existing=%d, skipped_limit=%d, rate_limited=%d",
        stats["requested"],
        stats["found"],
        stats["not_found"],
        stats["skipped_existing"],
        stats["skipped_limit"],
        stats["rate_limited"],
    )

    columns = [
        "movieId",
        "imdb_id",
        "omdb_year",
        "director",
        "actors",
        "plot",
        "runtime",
        "language",
        "country",
        "box_office",
        "imdb_rating",
        "omdb_enriched",
    ]
    omdb_df = pd.DataFrame(records, columns=columns) if records else pd.DataFrame(columns=columns)
    return omdb_df, stats
