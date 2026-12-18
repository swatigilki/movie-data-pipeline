"""Data cleaning, normalization, enrichment merging, and validation logic."""

from __future__ import annotations

import logging
import re
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any

import pandas as pd

from src.extract import parse_movielens_title

logger = logging.getLogger(__name__)

_NO_GENRES_MARKER = "(no genres listed)"
_YEAR_RE = re.compile(r"(\d{4})")
_RUNTIME_RE = re.compile(r"(\d+)")
_TRAILING_ARTICLE_RE = re.compile(r"^(.*?),\s*(The|A|An)$", re.IGNORECASE)


@dataclass
class TransformedData:
    """Container holding validated DataFrames ready for MySQL loading and transform stats."""

    movies_df: pd.DataFrame
    genres_df: pd.DataFrame
    movie_genres_df: pd.DataFrame
    ratings_df: pd.DataFrame
    stats: dict[str, int]


def _clean_text(value: Any, max_len: int | None = None) -> str | None:
    """Normalize blank or OMDb 'N/A' string values to None and optionally truncate."""
    if value is None or pd.isna(value):
        return None
    text = str(value).strip()
    if not text or text.upper() == "N/A":
        return None
    if max_len is not None and len(text) > max_len:
        text = text[:max_len].rstrip()
    return text


def _normalize_display_title(clean_title: str) -> str:
    """Convert MovieLens trailing-article titles like 'Matrix, The' to 'The Matrix'."""
    match = _TRAILING_ARTICLE_RE.match(clean_title.strip())
    if match:
        return f"{match.group(2)} {match.group(1).strip()}"
    return clean_title.strip()


def _parse_year(value: Any) -> int | None:
    """Parse a 4-digit release year within valid movie history bounds."""
    text = _clean_text(value)
    if text is None:
        return None
    match = _YEAR_RE.search(text)
    if not match:
        return None
    year = int(match.group(1))
    return year if 1870 <= year <= 2100 else None


def _compute_decade(year: int | None) -> int | None:
    """Compute release decade (e.g., 1995 -> 1990) from release year."""
    if year is None:
        return None
    return (year // 10) * 10


def _parse_runtime(value: Any) -> int | None:
    """Parse OMDb runtime strings like '81 min' into positive integer minutes."""
    text = _clean_text(value)
    if text is None:
        return None
    match = _RUNTIME_RE.search(text)
    if not match:
        return None
    minutes = int(match.group(1))
    return minutes if minutes > 0 else None


def _parse_box_office(value: Any) -> int | None:
    """Parse OMDb box office strings like '$192,300,000' into integer USD."""
    text = _clean_text(value)
    if text is None:
        return None
    digits = re.sub(r"[^\d]", "", text)
    if not digits:
        return None
    amount = int(digits)
    return amount if amount >= 0 else None


def _parse_imdb_rating(value: Any) -> float | None:
    """Parse IMDb rating string into a float between 0.0 and 10.0."""
    text = _clean_text(value)
    if text is None:
        return None
    try:
        rating = round(float(text), 1)
    except ValueError:
        return None
    return rating if 0.0 <= rating <= 10.0 else None


def transform_movies(
    raw_movies_df: pd.DataFrame,
    omdb_df: pd.DataFrame | None = None,
) -> tuple[pd.DataFrame, pd.DataFrame, pd.DataFrame, dict[str, int]]:
    """Clean, deduplicate, enrich, and split MovieLens + OMDb movie records."""
    stats = {
        "movies_raw": len(raw_movies_df),
        "movies_duplicates_removed": 0,
        "movies_invalid_skipped": 0,
        "movies_transformed": 0,
        "genres_unique": 0,
        "movie_genres_links": 0,
    }

    movies_work = raw_movies_df.copy()
    movies_work["movieId"] = pd.to_numeric(movies_work["movieId"], errors="coerce")
    invalid_id_mask = movies_work["movieId"].isna() | (movies_work["movieId"] <= 0)
    if invalid_id_mask.any():
        count = int(invalid_id_mask.sum())
        stats["movies_invalid_skipped"] += count
        logger.warning("Skipping %d movie rows with invalid movieId.", count)
        movies_work = movies_work[~invalid_id_mask].copy()

    movies_work["movieId"] = movies_work["movieId"].astype(int)

    before_dedup = len(movies_work)
    movies_work = movies_work.drop_duplicates(subset=["movieId"], keep="first").copy()
    stats["movies_duplicates_removed"] = before_dedup - len(movies_work)

    if omdb_df is not None and not omdb_df.empty:
        omdb_dedup = omdb_df.drop_duplicates(subset=["movieId"], keep="last").copy()
        omdb_dedup["movieId"] = omdb_dedup["movieId"].astype(int)
        merged = movies_work.merge(omdb_dedup, on="movieId", how="left")
    else:
        merged = movies_work.copy()
        for col in [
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
        ]:
            merged[col] = None

    movie_records: list[dict[str, Any]] = []
    genre_set: set[str] = set()
    movie_genre_pairs: set[tuple[int, str]] = set()
    seen_imdb_ids: set[str] = set()

    for row in merged.itertuples(index=False):
        movie_id = int(row.movieId)
        raw_title = _clean_text(row.title, max_len=500)
        if not raw_title:
            stats["movies_invalid_skipped"] += 1
            logger.warning("Skipping movieId=%d with empty title.", movie_id)
            continue

        parsed_title, ml_year = parse_movielens_title(raw_title)
        display_title = _normalize_display_title(parsed_title) if parsed_title else raw_title
        display_title = display_title[:500]

        omdb_year = _parse_year(getattr(row, "omdb_year", None))
        release_year = ml_year if ml_year is not None else omdb_year
        release_decade = _compute_decade(release_year)

        imdb_id = _clean_text(getattr(row, "imdb_id", None), max_len=20)
        if imdb_id is not None:
            if imdb_id in seen_imdb_ids:
                logger.warning(
                    "Duplicate OMDb imdb_id '%s' detected for movieId=%d ('%s'); "
                    "clearing imdb_id to preserve UNIQUE constraint.",
                    imdb_id,
                    movie_id,
                    raw_title,
                )
                imdb_id = None
            else:
                seen_imdb_ids.add(imdb_id)

        omdb_flag_raw = getattr(row, "omdb_enriched", None)
        omdb_enriched = 1 if (omdb_flag_raw == 1 or omdb_flag_raw is True) else 0

        movie_records.append(
            {
                "movie_id": movie_id,
                "title": display_title,
                "raw_title": raw_title,
                "release_year": release_year,
                "release_decade": release_decade,
                "imdb_id": imdb_id,
                "director": _clean_text(getattr(row, "director", None), max_len=255),
                "actors": _clean_text(getattr(row, "actors", None)),
                "plot": _clean_text(getattr(row, "plot", None)),
                "runtime_minutes": _parse_runtime(getattr(row, "runtime", None)),
                "language": _clean_text(getattr(row, "language", None), max_len=255),
                "country": _clean_text(getattr(row, "country", None), max_len=255),
                "box_office": _parse_box_office(getattr(row, "box_office", None)),
                "imdb_rating": _parse_imdb_rating(getattr(row, "imdb_rating", None)),
                "omdb_enriched": omdb_enriched,
            }
        )

        raw_genres = _clean_text(getattr(row, "genres", None))
        if raw_genres:
            for token in raw_genres.split("|"):
                genre_name = token.strip()
                if not genre_name or genre_name.lower() == _NO_GENRES_MARKER:
                    continue
                genre_name = genre_name[:100]
                genre_set.add(genre_name)
                movie_genre_pairs.add((movie_id, genre_name))

    movies_out = pd.DataFrame(movie_records)
    genres_out = pd.DataFrame({"name": sorted(genre_set)})
    movie_genres_out = pd.DataFrame(
        sorted(movie_genre_pairs), columns=["movie_id", "genre_name"]
    )

    stats["movies_transformed"] = len(movies_out)
    stats["genres_unique"] = len(genres_out)
    stats["movie_genres_links"] = len(movie_genres_out)

    return movies_out, genres_out, movie_genres_out, stats


def transform_ratings(
    raw_ratings_df: pd.DataFrame,
    valid_movie_ids: set[int],
) -> tuple[pd.DataFrame, dict[str, int]]:
    """Clean, deduplicate, type-cast, and validate rating records against valid movies."""
    stats = {
        "ratings_raw": len(raw_ratings_df),
        "ratings_invalid_skipped": 0,
        "ratings_orphan_skipped": 0,
        "ratings_duplicates_removed": 0,
        "ratings_transformed": 0,
    }

    df = raw_ratings_df.copy()
    df["userId"] = pd.to_numeric(df["userId"], errors="coerce")
    df["movieId"] = pd.to_numeric(df["movieId"], errors="coerce")
    df["rating"] = pd.to_numeric(df["rating"], errors="coerce")
    df["timestamp"] = pd.to_numeric(df["timestamp"], errors="coerce")

    valid_mask = (
        df["userId"].notna()
        & (df["userId"] > 0)
        & df["movieId"].notna()
        & (df["movieId"] > 0)
        & df["rating"].notna()
        & (df["rating"] >= 0.0)
        & (df["rating"] <= 5.0)
        & df["timestamp"].notna()
        & (df["timestamp"] >= 0)
    )
    invalid_count = int((~valid_mask).sum())
    if invalid_count > 0:
        stats["ratings_invalid_skipped"] = invalid_count
        logger.warning("Skipping %d invalid rating rows.", invalid_count)
        df = df[valid_mask].copy()

    df["user_id"] = df["userId"].astype(int)
    df["movie_id"] = df["movieId"].astype(int)
    df["rating"] = df["rating"].round(1).astype(float)
    df["rating_timestamp"] = df["timestamp"].astype(int)

    # Filter out ratings referencing movies not present in movies_df to preserve FK integrity
    fk_mask = df["movie_id"].isin(valid_movie_ids)
    orphan_count = int((~fk_mask).sum())
    if orphan_count > 0:
        stats["ratings_orphan_skipped"] = orphan_count
        logger.warning("Skipping %d ratings referencing unknown movie_id.", orphan_count)
        df = df[fk_mask].copy()

    # Deduplicate (user_id, movie_id), keeping the latest timestamp if multiple exist
    df = df.sort_values("rating_timestamp", ascending=True)
    before_dedup = len(df)
    df = df.drop_duplicates(subset=["user_id", "movie_id"], keep="last").copy()
    stats["ratings_duplicates_removed"] = before_dedup - len(df)

    df["rated_at"] = [
        datetime.fromtimestamp(ts, tz=timezone.utc).replace(tzinfo=None)
        for ts in df["rating_timestamp"].tolist()
    ]

    ratings_out = df[["user_id", "movie_id", "rating", "rating_timestamp", "rated_at"]].reset_index(
        drop=True
    )
    stats["ratings_transformed"] = len(ratings_out)
    return ratings_out, stats


def transform_all(
    raw_movies_df: pd.DataFrame,
    raw_ratings_df: pd.DataFrame,
    omdb_df: pd.DataFrame | None = None,
) -> TransformedData:
    """Run full transformation and validation pipeline across movies, genres, and ratings."""
    movies_df, genres_df, movie_genres_df, movie_stats = transform_movies(raw_movies_df, omdb_df)
    valid_movie_ids = set(movies_df["movie_id"].tolist()) if not movies_df.empty else set()
    ratings_df, rating_stats = transform_ratings(raw_ratings_df, valid_movie_ids)

    combined_stats = {**movie_stats, **rating_stats}
    logger.info(
        "Transformation complete: movies=%d, genres=%d, movie_genres=%d, ratings=%d",
        combined_stats["movies_transformed"],
        combined_stats["genres_unique"],
        combined_stats["movie_genres_links"],
        combined_stats["ratings_transformed"],
    )

    return TransformedData(
        movies_df=movies_df,
        genres_df=genres_df,
        movie_genres_df=movie_genres_df,
        ratings_df=ratings_df,
        stats=combined_stats,
    )
