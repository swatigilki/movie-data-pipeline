"""Idempotent, transactional loading of transformed movie datasets into MySQL."""

from __future__ import annotations

import logging
import math
from typing import Any

import pandas as pd
from sqlalchemy import text
from sqlalchemy.engine import Connection, Engine
from sqlalchemy.exc import SQLAlchemyError

from src.transform import TransformedData

logger = logging.getLogger(__name__)


def _to_python_scalar(val: Any) -> Any:
    """Convert pandas/numpy scalars (NaN, NA, int64, Timestamp) to native Python values."""
    if val is None:
        return None
    if isinstance(val, float) and math.isnan(val):
        return None
    if pd.isna(val):
        return None
    if hasattr(val, "to_pydatetime"):
        return val.to_pydatetime()
    if hasattr(val, "item"):
        return val.item()
    return val


def _df_to_records(df: pd.DataFrame) -> list[dict[str, Any]]:
    """Convert a DataFrame to a list of dicts with pure Python primitives/None."""
    if df.empty:
        return []
    columns = list(df.columns)
    records: list[dict[str, Any]] = []
    for row in df.itertuples(index=False, name=None):
        records.append(
            {col: _to_python_scalar(val) for col, val in zip(columns, row)}
        )
    return records


def _iter_chunks(items: list[dict[str, Any]], batch_size: int) -> list[list[dict[str, Any]]]:
    """Split a list of parameter dicts into fixed-size batches."""
    size = max(1, batch_size)
    return [items[i : i + size] for i in range(0, len(items), size)]


def _upsert_movies(conn: Connection, movies_df: pd.DataFrame, batch_size: int) -> int:
    """Upsert movies idempotently, preserving previously fetched OMDb data if missing now."""
    if movies_df.empty:
        return 0

    sql = text(
        """
        INSERT INTO movies (
            movie_id, title, raw_title, release_year, release_decade,
            imdb_id, director, actors, plot, runtime_minutes,
            language, country, box_office, imdb_rating, omdb_enriched
        ) VALUES (
            :movie_id, :title, :raw_title, :release_year, :release_decade,
            :imdb_id, :director, :actors, :plot, :runtime_minutes,
            :language, :country, :box_office, :imdb_rating, :omdb_enriched
        )
        ON DUPLICATE KEY UPDATE
            title = VALUES(title),
            raw_title = VALUES(raw_title),
            release_year = COALESCE(VALUES(release_year), release_year),
            release_decade = COALESCE(VALUES(release_decade), release_decade),
            imdb_id = COALESCE(VALUES(imdb_id), imdb_id),
            director = COALESCE(VALUES(director), director),
            actors = COALESCE(VALUES(actors), actors),
            plot = COALESCE(VALUES(plot), plot),
            runtime_minutes = COALESCE(VALUES(runtime_minutes), runtime_minutes),
            language = COALESCE(VALUES(language), language),
            country = COALESCE(VALUES(country), country),
            box_office = COALESCE(VALUES(box_office), box_office),
            imdb_rating = COALESCE(VALUES(imdb_rating), imdb_rating),
            omdb_enriched = GREATEST(omdb_enriched, VALUES(omdb_enriched))
        """
    )

    records = _df_to_records(movies_df)
    for chunk in _iter_chunks(records, batch_size):
        conn.execute(sql, chunk)
    return len(records)


def _upsert_genres(conn: Connection, genres_df: pd.DataFrame) -> dict[str, int]:
    """Insert missing genres idempotently and return the name -> genre_id mapping."""
    if not genres_df.empty:
        sql = text("INSERT IGNORE INTO genres (name) VALUES (:name)")
        records = _df_to_records(genres_df[["name"]])
        conn.execute(sql, records)

    rows = conn.execute(text("SELECT genre_id, name FROM genres")).fetchall()
    return {str(row[1]): int(row[0]) for row in rows}


def _upsert_movie_genres(
    conn: Connection,
    movie_genres_df: pd.DataFrame,
    genre_map: dict[str, int],
    batch_size: int,
) -> tuple[int, int]:
    """Insert movie-genre links idempotently, returning (attempted, skipped)."""
    if movie_genres_df.empty:
        return 0, 0

    records: list[dict[str, Any]] = []
    skipped = 0
    for row in movie_genres_df.itertuples(index=False):
        genre_id = genre_map.get(str(row.genre_name))
        if genre_id is None:
            skipped += 1
            continue
        records.append({"movie_id": int(row.movie_id), "genre_id": genre_id})

    if records:
        sql = text("INSERT IGNORE INTO movie_genres (movie_id, genre_id) VALUES (:movie_id, :genre_id)")
        for chunk in _iter_chunks(records, batch_size):
            conn.execute(sql, chunk)

    return len(records), skipped


def _upsert_ratings(conn: Connection, ratings_df: pd.DataFrame, batch_size: int) -> int:
    """Upsert user ratings idempotently using (user_id, movie_id) unique constraint."""
    if ratings_df.empty:
        return 0

    sql = text(
        """
        INSERT INTO ratings (user_id, movie_id, rating, rating_timestamp, rated_at)
        VALUES (:user_id, :movie_id, :rating, :rating_timestamp, :rated_at)
        ON DUPLICATE KEY UPDATE
            rating = VALUES(rating),
            rating_timestamp = VALUES(rating_timestamp),
            rated_at = VALUES(rated_at)
        """
    )

    records = _df_to_records(ratings_df)
    for chunk in _iter_chunks(records, batch_size):
        conn.execute(sql, chunk)
    return len(records)


def update_movies_omdb_batch(
    engine: Engine,
    movies_df: pd.DataFrame,
    batch_size: int = 500,
    overwrite_existing: bool = False,
) -> int:
    """Update OMDb enrichment columns on existing movies without touching ratings/genres."""
    if movies_df.empty:
        return 0

    if overwrite_existing:
        sql = text(
            """
            UPDATE movies
            SET
                release_year = COALESCE(release_year, :release_year),
                release_decade = COALESCE(release_decade, :release_decade),
                imdb_id = COALESCE(:imdb_id, imdb_id),
                director = COALESCE(:director, director),
                actors = COALESCE(:actors, actors),
                plot = COALESCE(:plot, plot),
                runtime_minutes = COALESCE(:runtime_minutes, runtime_minutes),
                language = COALESCE(:language, language),
                country = COALESCE(:country, country),
                box_office = COALESCE(:box_office, box_office),
                imdb_rating = COALESCE(:imdb_rating, imdb_rating),
                omdb_enriched = GREATEST(omdb_enriched, :omdb_enriched)
            WHERE movie_id = :movie_id
            """
        )
    else:
        sql = text(
            """
            UPDATE movies
            SET
                release_year = COALESCE(release_year, :release_year),
                release_decade = COALESCE(release_decade, :release_decade),
                imdb_id = COALESCE(imdb_id, :imdb_id),
                director = COALESCE(director, :director),
                actors = COALESCE(actors, :actors),
                plot = COALESCE(plot, :plot),
                runtime_minutes = COALESCE(runtime_minutes, :runtime_minutes),
                language = COALESCE(language, :language),
                country = COALESCE(country, :country),
                box_office = COALESCE(box_office, :box_office),
                imdb_rating = COALESCE(imdb_rating, :imdb_rating),
                omdb_enriched = GREATEST(omdb_enriched, :omdb_enriched)
            WHERE movie_id = :movie_id
            """
        )

    records = _df_to_records(movies_df)
    try:
        with engine.begin() as conn:
            if overwrite_existing:
                # Clear conflicting imdb_id if another row accidentally held it from a prior title collision
                imdb_ids = [r["imdb_id"] for r in records if r.get("imdb_id")]
                movie_ids = {int(r["movie_id"]) for r in records}
                for r in records:
                    if r.get("imdb_id"):
                        conn.execute(
                            text(
                                "UPDATE movies SET imdb_id = NULL "
                                "WHERE imdb_id = :imdb_id AND movie_id <> :movie_id"
                            ),
                            {"imdb_id": r["imdb_id"], "movie_id": r["movie_id"]},
                        )
                _ = (imdb_ids, movie_ids)
            for chunk in _iter_chunks(records, batch_size):
                conn.execute(sql, chunk)
    except SQLAlchemyError as exc:
        logger.error("OMDb checkpoint batch update failed and was rolled back: %s", exc)
        raise

    return len(records)


def load_to_mysql(
    engine: Engine,
    data: TransformedData,
    batch_size: int = 1000,
) -> dict[str, int]:
    """Load transformed data into MySQL within an atomic transaction."""
    stats = {
        "movies_processed": 0,
        "genres_total": 0,
        "movie_genres_processed": 0,
        "movie_genres_skipped": 0,
        "ratings_processed": 0,
    }

    try:
        with engine.begin() as conn:
            stats["movies_processed"] = _upsert_movies(conn, data.movies_df, batch_size)
            genre_map = _upsert_genres(conn, data.genres_df)
            stats["genres_total"] = len(genre_map)
            mg_count, mg_skipped = _upsert_movie_genres(
                conn, data.movie_genres_df, genre_map, batch_size
            )
            stats["movie_genres_processed"] = mg_count
            stats["movie_genres_skipped"] = mg_skipped
            stats["ratings_processed"] = _upsert_ratings(conn, data.ratings_df, batch_size)
    except SQLAlchemyError as exc:
        logger.error("Database transaction failed and was rolled back: %s", exc)
        raise

    logger.info(
        "MySQL load complete (transaction committed): movies=%d, genres=%d, "
        "movie_genres=%d, ratings=%d",
        stats["movies_processed"],
        stats["genres_total"],
        stats["movie_genres_processed"],
        stats["ratings_processed"],
    )
    return stats
