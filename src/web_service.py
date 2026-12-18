"""Read-only database query and OMDb poster service for the Streamlit web app."""

from __future__ import annotations

import logging
import os
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import pandas as pd
import requests
from dotenv import load_dotenv
from sqlalchemy import text
from sqlalchemy.engine import Engine

from src.database import DatabaseConfig, create_db_engine, execute_sql_file, verify_connection

logger = logging.getLogger(__name__)

PROJECT_ROOT = Path(__file__).resolve().parent.parent
ENV_PATH = PROJECT_ROOT / ".env"


@dataclass(frozen=True)
class DashboardKPIs:
    """High-level summary metrics displayed at the top of the dashboard."""

    total_movies: int
    total_ratings: int
    total_genres: int
    enriched_movies: int
    avg_user_rating: float | None
    avg_imdb_rating: float | None


def load_env_config() -> None:
    """Load environment variables from .env without overriding existing process env."""
    if ENV_PATH.exists():
        load_dotenv(dotenv_path=ENV_PATH, override=False)
    else:
        load_dotenv(override=False)


def get_web_engine() -> Engine:
    """Create and verify a SQLAlchemy engine reusing existing DatabaseConfig."""
    load_env_config()
    config = DatabaseConfig.from_env(env_path=ENV_PATH)
    engine = create_db_engine(config, include_database=True)
    verify_connection(engine)
    return engine


def fetch_kpis(engine: Engine) -> DashboardKPIs:
    """Fetch aggregate KPI counts and overall rating averages (read-only)."""
    sql = text(
        """
        SELECT
            (SELECT COUNT(*) FROM movies) AS total_movies,
            (SELECT COUNT(*) FROM ratings) AS total_ratings,
            (SELECT COUNT(*) FROM genres) AS total_genres,
            (SELECT COUNT(*) FROM movies WHERE omdb_enriched = 1) AS enriched_movies,
            (SELECT ROUND(AVG(rating), 2) FROM ratings) AS avg_user_rating,
            (SELECT ROUND(AVG(imdb_rating), 2) FROM movies WHERE imdb_rating IS NOT NULL) AS avg_imdb_rating
        """
    )
    with engine.connect() as conn:
        row = conn.execute(sql).mappings().one()

    return DashboardKPIs(
        total_movies=int(row["total_movies"] or 0),
        total_ratings=int(row["total_ratings"] or 0),
        total_genres=int(row["total_genres"] or 0),
        enriched_movies=int(row["enriched_movies"] or 0),
        avg_user_rating=float(row["avg_user_rating"]) if row["avg_user_rating"] is not None else None,
        avg_imdb_rating=float(row["avg_imdb_rating"]) if row["avg_imdb_rating"] is not None else None,
    )


def fetch_filter_options(engine: Engine) -> dict[str, Any]:
    """Return available genres, release year bounds, and IMDb rating bounds."""
    with engine.connect() as conn:
        genres = [
            str(r[0])
            for r in conn.execute(text("SELECT name FROM genres ORDER BY name ASC")).fetchall()
        ]
        bounds = conn.execute(
            text(
                """
                SELECT
                    COALESCE(MIN(release_year), 1900) AS min_year,
                    COALESCE(MAX(release_year), 2025) AS max_year,
                    COALESCE(MIN(imdb_rating), 0.0) AS min_imdb,
                    COALESCE(MAX(imdb_rating), 10.0) AS max_imdb
                FROM movies
                """
            )
        ).mappings().one()

    return {
        "genres": genres,
        "min_year": int(bounds["min_year"]),
        "max_year": int(bounds["max_year"]),
        "min_imdb": float(bounds["min_imdb"]),
        "max_imdb": float(bounds["max_imdb"]),
    }


def _build_movie_filter_clause(
    search_query: str,
    selected_genres: list[str],
    year_range: tuple[int, int],
    imdb_range: tuple[float, float],
    only_with_imdb: bool,
    include_unknown_year: bool,
) -> tuple[str, dict[str, Any]]:
    """Build a parameterized SQL WHERE clause for movie search and filters."""
    clauses: list[str] = []
    params: dict[str, Any] = {}

    cleaned_query = search_query.strip()
    if cleaned_query:
        clauses.append(
            "(m.title LIKE :search_like OR m.raw_title LIKE :search_like "
            "OR COALESCE(m.director, '') LIKE :search_like "
            "OR COALESCE(m.actors, '') LIKE :search_like)"
        )
        params["search_like"] = f"%{cleaned_query}%"

    if include_unknown_year:
        clauses.append(
            "(m.release_year IS NULL OR (m.release_year BETWEEN :min_year AND :max_year))"
        )
    else:
        clauses.append("(m.release_year BETWEEN :min_year AND :max_year)")
    params["min_year"] = int(year_range[0])
    params["max_year"] = int(year_range[1])

    if only_with_imdb:
        clauses.append("(m.imdb_rating IS NOT NULL AND m.imdb_rating BETWEEN :min_imdb AND :max_imdb)")
    else:
        clauses.append("(m.imdb_rating IS NULL OR (m.imdb_rating BETWEEN :min_imdb AND :max_imdb))")
    params["min_imdb"] = float(imdb_range[0])
    params["max_imdb"] = float(imdb_range[1])

    if selected_genres:
        genre_placeholders: list[str] = []
        for idx, genre_name in enumerate(selected_genres):
            key = f"genre_{idx}"
            genre_placeholders.append(f":{key}")
            params[key] = genre_name
        placeholders_sql = ", ".join(genre_placeholders)
        clauses.append(
            f"""
            EXISTS (
                SELECT 1
                FROM movie_genres mg_f
                INNER JOIN genres g_f ON g_f.genre_id = mg_f.genre_id
                WHERE mg_f.movie_id = m.movie_id
                  AND g_f.name IN ({placeholders_sql})
            )
            """
        )

    where_sql = " AND ".join(clauses) if clauses else "1=1"
    return where_sql, params


_SORT_OPTIONS_SQL: dict[str, str] = {
    "Most Rated": "rating_count DESC, avg_user_rating DESC, m.movie_id ASC",
    "Highest User Rating": "avg_user_rating DESC, rating_count DESC, m.movie_id ASC",
    "Highest IMDb Rating": "COALESCE(m.imdb_rating, -1) DESC, rating_count DESC, m.movie_id ASC",
    "Newest Release Year": "COALESCE(m.release_year, 0) DESC, rating_count DESC, m.movie_id ASC",
    "Title (A-Z)": "m.title ASC, m.movie_id ASC",
}


def search_and_filter_movies(
    engine: Engine,
    search_query: str = "",
    selected_genres: list[str] | None = None,
    year_range: tuple[int, int] = (1900, 2025),
    imdb_range: tuple[float, float] = (0.0, 10.0),
    only_with_imdb: bool = False,
    include_unknown_year: bool = True,
    sort_by: str = "Most Rated",
    limit: int = 50,
    offset: int = 0,
) -> tuple[pd.DataFrame, int]:
    """Query filtered movies with aggregated ratings and genre lists."""
    genres_list = selected_genres or []
    where_sql, params = _build_movie_filter_clause(
        search_query=search_query,
        selected_genres=genres_list,
        year_range=year_range,
        imdb_range=imdb_range,
        only_with_imdb=only_with_imdb,
        include_unknown_year=include_unknown_year,
    )

    order_sql = _SORT_OPTIONS_SQL.get(sort_by, _SORT_OPTIONS_SQL["Most Rated"])
    count_sql = text(f"SELECT COUNT(*) FROM movies m WHERE {where_sql}")

    data_sql = text(
        f"""
        SELECT
            m.movie_id,
            m.title,
            m.release_year,
            m.release_decade,
            m.director,
            m.imdb_rating,
            m.omdb_enriched,
            COALESCE(g_agg.genres, 'Unclassified') AS genres,
            COALESCE(r_agg.avg_user_rating, NULL) AS avg_user_rating,
            COALESCE(r_agg.rating_count, 0) AS rating_count
        FROM movies m
        LEFT JOIN (
            SELECT
                mg.movie_id,
                GROUP_CONCAT(g.name ORDER BY g.name SEPARATOR ', ') AS genres
            FROM movie_genres mg
            INNER JOIN genres g ON g.genre_id = mg.genre_id
            GROUP BY mg.movie_id
        ) g_agg ON g_agg.movie_id = m.movie_id
        LEFT JOIN (
            SELECT
                movie_id,
                ROUND(AVG(rating), 2) AS avg_user_rating,
                COUNT(rating_id) AS rating_count
            FROM ratings
            GROUP BY movie_id
        ) r_agg ON r_agg.movie_id = m.movie_id
        WHERE {where_sql}
        ORDER BY {order_sql}
        LIMIT :limit_val OFFSET :offset_val
        """
    )

    query_params = {**params, "limit_val": int(limit), "offset_val": int(offset)}

    with engine.connect() as conn:
        total_matches = int(conn.execute(count_sql, params).scalar_one())
        rows = conn.execute(data_sql, query_params).mappings().all()

    df = pd.DataFrame([dict(r) for r in rows])
    if not df.empty:
        df["imdb_rating"] = pd.to_numeric(df["imdb_rating"], errors="coerce")
        df["avg_user_rating"] = pd.to_numeric(df["avg_user_rating"], errors="coerce")
    return df, total_matches


def fetch_movie_details(engine: Engine, movie_id: int) -> dict[str, Any] | None:
    """Fetch complete details and user rating distribution for a single movie."""
    detail_sql = text(
        """
        SELECT
            m.movie_id,
            m.title,
            m.raw_title,
            m.release_year,
            m.release_decade,
            m.imdb_id,
            m.director,
            m.actors,
            m.plot,
            m.runtime_minutes,
            m.language,
            m.country,
            m.box_office,
            m.imdb_rating,
            m.omdb_enriched,
            COALESCE(
                (
                    SELECT GROUP_CONCAT(g.name ORDER BY g.name SEPARATOR ', ')
                    FROM movie_genres mg
                    INNER JOIN genres g ON g.genre_id = mg.genre_id
                    WHERE mg.movie_id = m.movie_id
                ),
                'Unclassified'
            ) AS genres,
            (
                SELECT ROUND(AVG(r.rating), 2)
                FROM ratings r
                WHERE r.movie_id = m.movie_id
            ) AS avg_user_rating,
            (
                SELECT COUNT(r.rating_id)
                FROM ratings r
                WHERE r.movie_id = m.movie_id
            ) AS rating_count
        FROM movies m
        WHERE m.movie_id = :movie_id
        """
    )

    hist_sql = text(
        """
        SELECT rating, COUNT(*) AS count
        FROM ratings
        WHERE movie_id = :movie_id
        GROUP BY rating
        ORDER BY rating ASC
        """
    )

    with engine.connect() as conn:
        row = conn.execute(detail_sql, {"movie_id": int(movie_id)}).mappings().first()
        if row is None:
            return None
        hist_rows = conn.execute(hist_sql, {"movie_id": int(movie_id)}).mappings().all()

    details = dict(row)
    if details.get("imdb_rating") is not None:
        details["imdb_rating"] = float(details["imdb_rating"])
    if details.get("avg_user_rating") is not None:
        details["avg_user_rating"] = float(details["avg_user_rating"])
    details["rating_distribution"] = pd.DataFrame(
        [{"rating": float(h["rating"]), "count": int(h["count"])} for h in hist_rows]
    )
    return details


def fetch_omdb_poster(
    imdb_id: str | None,
    title: str,
    release_year: int | None = None,
) -> str | None:
    """Fetch movie poster URL from OMDb API if key is configured and poster exists."""
    load_env_config()
    api_key = os.getenv("OMDB_API_KEY", "").strip()
    base_url = os.getenv("OMDB_BASE_URL", "https://www.omdbapi.com/").strip()

    if not api_key or api_key == "your_omdb_api_key_here":
        return None

    params: dict[str, Any] = {"apikey": api_key}
    if imdb_id:
        params["i"] = imdb_id
    else:
        params["t"] = title
        if release_year is not None:
            params["y"] = str(release_year)

    try:
        response = requests.get(base_url, params=params, timeout=5)
        if response.status_code != 200:
            return None
        payload = response.json()
    except (requests.RequestException, ValueError):
        return None

    if not isinstance(payload, dict) or payload.get("Response") != "True":
        return None

    poster_url = str(payload.get("Poster", "")).strip()
    if poster_url.startswith("http://") or poster_url.startswith("https://"):
        return poster_url
    return None


def fetch_analytics_datasets(engine: Engine, min_ratings_for_top: int = 20) -> dict[str, pd.DataFrame]:
    """Fetch aggregated analytical DataFrames for dashboard charts and statistics."""
    genre_sql = text(
        """
        SELECT
            g.name AS genre,
            ROUND(AVG(r.rating), 3) AS avg_rating,
            COUNT(r.rating_id) AS total_ratings,
            COUNT(DISTINCT mg.movie_id) AS movie_count
        FROM genres g
        INNER JOIN movie_genres mg ON g.genre_id = mg.genre_id
        INNER JOIN ratings r ON mg.movie_id = r.movie_id
        GROUP BY g.genre_id, g.name
        ORDER BY avg_rating DESC, total_ratings DESC
        """
    )

    yearly_sql = text(
        """
        SELECT
            m.release_year,
            ROUND(AVG(r.rating), 3) AS avg_rating,
            COUNT(r.rating_id) AS total_ratings,
            COUNT(DISTINCT m.movie_id) AS movie_count
        FROM movies m
        INNER JOIN ratings r ON m.movie_id = r.movie_id
        WHERE m.release_year IS NOT NULL
        GROUP BY m.release_year
        ORDER BY m.release_year ASC
        """
    )

    decade_sql = text(
        """
        SELECT
            m.release_decade,
            COUNT(DISTINCT m.movie_id) AS movie_count,
            ROUND(AVG(r.rating), 3) AS avg_rating,
            COUNT(r.rating_id) AS total_ratings
        FROM movies m
        LEFT JOIN ratings r ON m.movie_id = r.movie_id
        WHERE m.release_decade IS NOT NULL
        GROUP BY m.release_decade
        ORDER BY m.release_decade ASC
        """
    )

    directors_sql = text(
        """
        SELECT
            m.director,
            COUNT(*) AS movie_count,
            ROUND(AVG(m.imdb_rating), 2) AS avg_imdb_rating,
            COALESCE(SUM(m.box_office), 0) AS total_box_office
        FROM movies m
        WHERE m.director IS NOT NULL AND TRIM(m.director) <> ''
        GROUP BY m.director
        ORDER BY movie_count DESC, avg_imdb_rating DESC, m.director ASC
        LIMIT 15
        """
    )

    rating_dist_sql = text(
        """
        SELECT
            rating,
            COUNT(*) AS rating_count
        FROM ratings
        GROUP BY rating
        ORDER BY rating ASC
        """
    )

    top_movies_sql = text(
        """
        SELECT
            m.movie_id,
            m.title,
            m.release_year,
            m.director,
            m.imdb_rating,
            ROUND(AVG(r.rating), 3) AS avg_user_rating,
            COUNT(r.rating_id) AS total_ratings
        FROM movies m
        INNER JOIN ratings r ON m.movie_id = r.movie_id
        GROUP BY m.movie_id, m.title, m.release_year, m.director, m.imdb_rating
        HAVING COUNT(r.rating_id) >= :min_ratings
        ORDER BY avg_user_rating DESC, total_ratings DESC
        LIMIT 15
        """
    )

    box_office_sql = text(
        """
        SELECT
            title,
            release_year,
            director,
            box_office,
            imdb_rating
        FROM movies
        WHERE box_office IS NOT NULL AND box_office > 0
        ORDER BY box_office DESC
        LIMIT 10
        """
    )

    with engine.connect() as conn:
        genre_df = pd.DataFrame([dict(r) for r in conn.execute(genre_sql).mappings().all()])
        yearly_df = pd.DataFrame([dict(r) for r in conn.execute(yearly_sql).mappings().all()])
        decade_df = pd.DataFrame([dict(r) for r in conn.execute(decade_sql).mappings().all()])
        directors_df = pd.DataFrame([dict(r) for r in conn.execute(directors_sql).mappings().all()])
        rating_dist_df = pd.DataFrame([dict(r) for r in conn.execute(rating_dist_sql).mappings().all()])
        top_movies_df = pd.DataFrame(
            [dict(r) for r in conn.execute(top_movies_sql, {"min_ratings": int(min_ratings_for_top)}).mappings().all()]
        )
        box_office_df = pd.DataFrame([dict(r) for r in conn.execute(box_office_sql).mappings().all()])

    for df, cols in [
        (genre_df, ["avg_rating"]),
        (yearly_df, ["avg_rating"]),
        (decade_df, ["avg_rating"]),
        (directors_df, ["avg_imdb_rating", "total_box_office"]),
        (rating_dist_df, ["rating"]),
        (top_movies_df, ["avg_user_rating", "imdb_rating"]),
        (box_office_df, ["box_office", "imdb_rating"]),
    ]:
        if not df.empty:
            for col in cols:
                if col in df.columns:
                    df[col] = pd.to_numeric(df[col], errors="coerce")

    return {
        "genres": genre_df,
        "yearly": yearly_df,
        "decades": decade_df,
        "directors": directors_df,
        "rating_dist": rating_dist_df,
        "top_movies": top_movies_df,
        "box_office": box_office_df,
    }


def fetch_queries_sql_results(engine: Engine) -> list[dict[str, Any]]:
    """Run the existing queries.sql file using the shared database helper."""
    return execute_sql_file(engine, PROJECT_ROOT / "queries.sql")
