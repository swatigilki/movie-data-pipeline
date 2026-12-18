"""Automated tests for extraction, transformation, MySQL loading, idempotency, and SQL queries."""

from __future__ import annotations

import os
from pathlib import Path
from unittest.mock import MagicMock

import pandas as pd
import pytest
import requests
from sqlalchemy import text

from src.database import DatabaseConfig, execute_sql_file, initialize_schema
from src.extract import (
    OMDbAuthError,
    OMDbClient,
    OMDbRateLimitError,
    enrich_movies_with_omdb,
    extract_movies_csv,
    extract_ratings_csv,
    parse_movielens_title,
)
from src.load import load_to_mysql
from src.transform import transform_all

PROJECT_ROOT = Path(__file__).resolve().parent.parent


# ---------------------------------------------------------------------------
# 1. CSV Reading Tests
# ---------------------------------------------------------------------------


def test_extract_movies_and_ratings_csv_real_dataset() -> None:
    """Verify real MovieLens CSV files load cleanly with expected columns."""
    movies_path = PROJECT_ROOT / "data" / "movies.csv"
    ratings_path = PROJECT_ROOT / "data" / "ratings.csv"

    movies_df = extract_movies_csv(movies_path)
    ratings_df = extract_ratings_csv(ratings_path)

    assert len(movies_df) > 0
    assert {"movieId", "title", "genres"}.issubset(movies_df.columns)
    assert len(ratings_df) > 0
    assert {"userId", "movieId", "rating", "timestamp"}.issubset(ratings_df.columns)


def test_extract_csv_missing_file_raises(tmp_path: Path) -> None:
    """Verify FileNotFoundError is raised for missing CSV paths."""
    with pytest.raises(FileNotFoundError):
        extract_movies_csv(tmp_path / "does_not_exist.csv")
    with pytest.raises(FileNotFoundError):
        extract_ratings_csv(tmp_path / "does_not_exist.csv")


def test_extract_csv_missing_columns_raises(tmp_path: Path) -> None:
    """Verify ValueError is raised when required CSV columns are missing."""
    bad_csv = tmp_path / "bad_movies.csv"
    bad_csv.write_text("id,name\n1,Test\n", encoding="utf-8")
    with pytest.raises(ValueError, match="missing required columns"):
        extract_movies_csv(bad_csv)


# ---------------------------------------------------------------------------
# 2. OMDb API Response & Error Handling Tests
# ---------------------------------------------------------------------------


def test_parse_movielens_title() -> None:
    """Verify title and year parsing from MovieLens formatted strings."""
    assert parse_movielens_title("Toy Story (1995)") == ("Toy Story", 1995)
    assert parse_movielens_title("American President, The (1995)") == (
        "American President, The",
        1995,
    )
    assert parse_movielens_title("Untitled Film") == ("Untitled Film", None)


def test_omdb_client_handles_valid_and_missing_movies() -> None:
    """Verify OMDbClient parses valid payloads and returns None on missing movie."""
    client = OMDbClient(api_key="test_key", rate_limit_delay=0.0)
    mock_session = MagicMock()

    valid_resp = MagicMock(status_code=200)
    valid_resp.json.return_value = {
        "Response": "True",
        "imdbID": "tt0114709",
        "Year": "1995",
        "Director": "John Lasseter",
        "Actors": "Tom Hanks, Tim Allen",
        "Plot": "A cowboy doll is profoundly threatened.",
        "Runtime": "81 min",
        "Language": "English",
        "Country": "United States",
        "BoxOffice": "$223,225,679",
        "imdbRating": "8.3",
    }
    not_found_resp = MagicMock(status_code=200)
    not_found_resp.json.return_value = {"Response": "False", "Error": "Movie not found!"}

    mock_session.get.side_effect = [valid_resp, not_found_resp, not_found_resp]
    client._session = mock_session

    found = client.fetch_movie_details("Toy Story", 1995)
    assert found is not None
    assert found["imdb_id"] == "tt0114709"
    assert found["director"] == "John Lasseter"

    missing = client.fetch_movie_details("Nonexistent Movie", 2020)
    assert missing is None


def test_omdb_client_raises_on_auth_and_rate_limit() -> None:
    """Verify OMDbClient distinguishes auth failures from rate limit responses."""
    client = OMDbClient(api_key="bad_key", max_retries=1, rate_limit_delay=0.0)
    mock_session = MagicMock()
    mock_session.get.return_value = MagicMock(status_code=401)
    client._session = mock_session

    with pytest.raises(OMDbAuthError):
        client.fetch_movie_details("Toy Story", 1995)

    rate_resp = MagicMock(status_code=200)
    rate_resp.json.return_value = {"Response": "False", "Error": "Request limit reached!"}
    mock_session.get.return_value = rate_resp

    with pytest.raises(OMDbRateLimitError):
        client.fetch_movie_details("Toy Story", 1995)


def test_omdb_enrichment_continues_after_timeout_or_not_found() -> None:
    """Verify batch enrichment does not abort when individual movies fail or are absent."""
    movies_df = pd.DataFrame(
        [
            {"movieId": 1, "title": "Toy Story (1995)", "genres": "Animation|Comedy"},
            {"movieId": 2, "title": "Unknown Movie (1999)", "genres": "Drama"},
        ]
    )
    client = OMDbClient(api_key="test_key", max_retries=1, rate_limit_delay=0.0)
    mock_session = MagicMock()

    ok_resp = MagicMock(status_code=200)
    ok_resp.json.return_value = {
        "Response": "True",
        "imdbID": "tt0114709",
        "Year": "1995",
        "Director": "John Lasseter",
        "Actors": "Tom Hanks",
        "Plot": "Toys come to life.",
        "Runtime": "81 min",
        "Language": "English",
        "Country": "USA",
        "BoxOffice": "$191,796,233",
        "imdbRating": "8.3",
    }
    mock_session.get.side_effect = [ok_resp, requests.Timeout("timed out"), requests.Timeout("timed out")]
    client._session = mock_session

    omdb_df, stats = enrich_movies_with_omdb(movies_df, client)
    assert stats["found"] == 1
    assert stats["not_found"] == 1
    assert len(omdb_df) == 1
    assert int(omdb_df.iloc[0]["movieId"]) == 1


# ---------------------------------------------------------------------------
# 3. Data Cleaning & Transformation Tests
# ---------------------------------------------------------------------------


def test_transform_cleans_deduplicates_and_computes_features() -> None:
    """Verify cleaning, deduplication, genre splitting, decade feature, and FK filtering."""
    raw_movies = pd.DataFrame(
        [
            {"movieId": 1, "title": "Toy Story (1995)", "genres": "Adventure|Animation|Comedy"},
            {"movieId": 1, "title": "Toy Story (1995)", "genres": "Adventure|Animation|Comedy"},
            {"movieId": 2, "title": "Matrix, The (1999)", "genres": "(no genres listed)"},
            {"movieId": -5, "title": "Bad ID Movie (2000)", "genres": "Drama"},
        ]
    )
    raw_ratings = pd.DataFrame(
        [
            {"userId": 10, "movieId": 1, "rating": 3.5, "timestamp": 1000},
            {"userId": 10, "movieId": 1, "rating": 4.5, "timestamp": 2000},  # duplicate user+movie
            {"userId": 11, "movieId": 999, "rating": 4.0, "timestamp": 1500},  # orphan movie
            {"userId": 12, "movieId": 2, "rating": 9.9, "timestamp": 1500},  # invalid rating
        ]
    )
    omdb_df = pd.DataFrame(
        [
            {
                "movieId": 1,
                "imdb_id": "tt0114709",
                "omdb_year": "1995",
                "director": "John Lasseter",
                "actors": "Tom Hanks",
                "plot": "N/A",
                "runtime": "81 min",
                "language": "English",
                "country": "United States",
                "box_office": "$223,225,679",
                "imdb_rating": "8.3",
                "omdb_enriched": 1,
            }
        ]
    )

    result = transform_all(raw_movies, raw_ratings, omdb_df)

    assert len(result.movies_df) == 2
    toy_story = result.movies_df[result.movies_df["movie_id"] == 1].iloc[0]
    assert toy_story["release_year"] == 1995
    assert toy_story["release_decade"] == 1990
    assert toy_story["runtime_minutes"] == 81
    assert toy_story["box_office"] == 223225679
    assert toy_story["imdb_rating"] == 8.3
    assert toy_story["plot"] is None  # 'N/A' cleaned to None

    matrix = result.movies_df[result.movies_df["movie_id"] == 2].iloc[0]
    assert matrix["title"] == "The Matrix"
    assert matrix["release_decade"] == 1990

    assert set(result.genres_df["name"]) == {"Adventure", "Animation", "Comedy"}
    assert len(result.movie_genres_df) == 3

    # Only 1 valid deduplicated rating (latest timestamp = 2000 -> rating 4.5)
    assert len(result.ratings_df) == 1
    assert result.ratings_df.iloc[0]["rating"] == 4.5


# ---------------------------------------------------------------------------
# 4. MySQL Database Insertion, Idempotency & Analytical Query Tests
# ---------------------------------------------------------------------------


def _get_test_db_config() -> DatabaseConfig | None:
    """Return a DatabaseConfig pointing to an isolated test schema if MySQL is configured."""
    env_path = PROJECT_ROOT / ".env"
    if not env_path.exists() and not os.getenv("MYSQL_USER"):
        return None
    try:
        cfg = DatabaseConfig.from_env(env_path=env_path)
    except ValueError:
        return None
    if cfg.password in ("", "your_mysql_password_here"):
        return None
    test_db_name = os.getenv("MYSQL_TEST_DATABASE", f"{cfg.database}_test")
    return DatabaseConfig(
        host=cfg.host,
        port=cfg.port,
        user=cfg.user,
        password=cfg.password,
        database=test_db_name,
    )


def test_mysql_load_idempotency_and_analytical_queries() -> None:
    """Verify schema creation, double-run idempotency, and all 4 analytical SQL queries."""
    cfg = _get_test_db_config()
    if cfg is None:
        pytest.skip("MySQL credentials not configured in .env for integration test.")

    engine = initialize_schema(cfg, PROJECT_ROOT / "schema.sql")
    try:
        with engine.begin() as conn:
            conn.execute(text("DELETE FROM ratings"))
            conn.execute(text("DELETE FROM movie_genres"))
            conn.execute(text("DELETE FROM genres"))
            conn.execute(text("DELETE FROM movies"))

        raw_movies = pd.DataFrame(
            [
                {"movieId": 1, "title": "Toy Story (1995)", "genres": "Animation|Comedy"},
                {"movieId": 2, "title": "Pulp Fiction (1994)", "genres": "Crime|Drama"},
                {"movieId": 3, "title": "Reservoir Dogs (1992)", "genres": "Crime|Thriller"},
            ]
        )
        raw_ratings = pd.DataFrame(
            [
                {"userId": 1, "movieId": 1, "rating": 5.0, "timestamp": 1000000},
                {"userId": 2, "movieId": 1, "rating": 4.0, "timestamp": 1000001},
                {"userId": 1, "movieId": 2, "rating": 5.0, "timestamp": 1000002},
                {"userId": 2, "movieId": 2, "rating": 5.0, "timestamp": 1000003},
                {"userId": 3, "movieId": 3, "rating": 4.0, "timestamp": 1000004},
            ]
        )
        omdb_df = pd.DataFrame(
            [
                {
                    "movieId": 1,
                    "imdb_id": "tt0114709",
                    "omdb_year": "1995",
                    "director": "John Lasseter",
                    "actors": "Tom Hanks",
                    "plot": "Toys.",
                    "runtime": "81 min",
                    "language": "English",
                    "country": "USA",
                    "box_office": "$223,225,679",
                    "imdb_rating": "8.3",
                    "omdb_enriched": 1,
                },
                {
                    "movieId": 2,
                    "imdb_id": "tt0110912",
                    "omdb_year": "1994",
                    "director": "Quentin Tarantino",
                    "actors": "John Travolta",
                    "plot": "Hitmen.",
                    "runtime": "154 min",
                    "language": "English",
                    "country": "USA",
                    "box_office": "$107,928,762",
                    "imdb_rating": "8.9",
                    "omdb_enriched": 1,
                },
                {
                    "movieId": 3,
                    "imdb_id": "tt0105236",
                    "omdb_year": "1992",
                    "director": "Quentin Tarantino",
                    "actors": "Harvey Keitel",
                    "plot": "Heist.",
                    "runtime": "99 min",
                    "language": "English",
                    "country": "USA",
                    "box_office": "$2,832,029",
                    "imdb_rating": "8.3",
                    "omdb_enriched": 1,
                },
            ]
        )

        transformed = transform_all(raw_movies, raw_ratings, omdb_df)

        # First load
        load_to_mysql(engine, transformed)
        # Second load (must be 100% idempotent with zero duplicate records)
        load_to_mysql(engine, transformed)

        with engine.connect() as conn:
            assert conn.execute(text("SELECT COUNT(*) FROM movies")).scalar_one() == 3
            assert conn.execute(text("SELECT COUNT(*) FROM genres")).scalar_one() == 5
            assert conn.execute(text("SELECT COUNT(*) FROM movie_genres")).scalar_one() == 6
            assert conn.execute(text("SELECT COUNT(*) FROM ratings")).scalar_one() == 5

        results = execute_sql_file(engine, PROJECT_ROOT / "queries.sql")
        assert len(results) == 4

        # Q1: Highest average rating -> Pulp Fiction (5.0)
        assert results[0]["rows"][0]["title"] == "Pulp Fiction"
        # Q2: Top 5 genres -> Drama (5.0) at top
        assert len(results[1]["rows"]) == 5
        assert results[1]["rows"][0]["genre"] == "Drama"
        # Q3: Director with most movies -> Quentin Tarantino (2)
        assert results[2]["rows"][0]["director"] == "Quentin Tarantino"
        assert results[2]["rows"][0]["movie_count"] == 2
        # Q4: Average rating by release year (1992, 1994, 1995)
        years = [row["release_year"] for row in results[3]["rows"]]
        assert years == [1992, 1994, 1995]
    finally:
        with engine.begin() as conn:
            conn.execute(text(f"DROP DATABASE IF EXISTS `{cfg.database}`"))
        engine.dispose()
