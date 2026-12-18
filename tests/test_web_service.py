"""Tests for the read-only Streamlit web data service."""

from __future__ import annotations

from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest

from src.web_service import (
    ENV_PATH,
    fetch_analytics_datasets,
    fetch_filter_options,
    fetch_kpis,
    fetch_movie_details,
    fetch_omdb_poster,
    fetch_queries_sql_results,
    get_web_engine,
    search_and_filter_movies,
)


def _live_engine_or_skip():
    if not ENV_PATH.exists():
        pytest.skip(".env not configured for live MySQL web service test.")
    try:
        return get_web_engine()
    except Exception as exc:  # noqa: BLE001
        pytest.skip(f"MySQL not reachable for web service test: {exc}")


def test_web_kpis_and_filter_options_live() -> None:
    """Verify KPI totals and filter bounds read cleanly from movie_pipeline."""
    engine = _live_engine_or_skip()
    try:
        kpis = fetch_kpis(engine)
        assert kpis.total_movies > 0
        assert kpis.total_ratings > 0
        assert kpis.total_genres > 0

        opts = fetch_filter_options(engine)
        assert len(opts["genres"]) == kpis.total_genres
        assert opts["min_year"] <= opts["max_year"]
    finally:
        engine.dispose()


def test_web_search_and_filters_live() -> None:
    """Verify movie search, genre, release year, IMDb rating, and pagination."""
    engine = _live_engine_or_skip()
    try:
        df_all, total_all = search_and_filter_movies(engine, limit=25, offset=0)
        assert total_all > 0
        assert len(df_all) <= 25

        df_toy, total_toy = search_and_filter_movies(
            engine,
            search_query="Toy Story",
            selected_genres=["Animation"],
            year_range=(1990, 2000),
            only_with_imdb=False,
            include_unknown_year=False,
            limit=10,
        )
        assert total_toy >= 1
        assert any("Toy Story" in title for title in df_toy["title"].tolist())

        df_imdb, total_imdb = search_and_filter_movies(
            engine,
            imdb_range=(7.0, 10.0),
            only_with_imdb=True,
            limit=25,
        )
        if total_imdb > 0:
            assert (df_imdb["imdb_rating"] >= 7.0).all()
    finally:
        engine.dispose()


def test_web_movie_details_analytics_and_queries_live() -> None:
    """Verify single movie detail payload, analytics datasets, and queries.sql execution."""
    engine = _live_engine_or_skip()
    try:
        details = fetch_movie_details(engine, movie_id=1)
        assert details is not None
        assert "title" in details
        assert "genres" in details
        assert "rating_distribution" in details

        assert fetch_movie_details(engine, movie_id=-999999) is None

        analytics = fetch_analytics_datasets(engine, min_ratings_for_top=20)
        assert not analytics["genres"].empty
        assert not analytics["yearly"].empty
        assert not analytics["rating_dist"].empty

        sql_res = fetch_queries_sql_results(engine)
        assert len(sql_res) == 4
    finally:
        engine.dispose()


def test_fetch_omdb_poster_handles_valid_and_na(monkeypatch: pytest.MonkeyPatch) -> None:
    """Verify OMDb poster helper returns valid URLs and handles N/A cleanly."""
    monkeypatch.setenv("OMDB_API_KEY", "dummy_test_key")

    ok_resp = MagicMock(status_code=200)
    ok_resp.json.return_value = {
        "Response": "True",
        "Poster": "https://m.media-amazon.com/images/M/test.jpg",
    }
    na_resp = MagicMock(status_code=200)
    na_resp.json.return_value = {"Response": "True", "Poster": "N/A"}

    with patch("src.web_service.requests.get", side_effect=[ok_resp, na_resp]):
        assert (
            fetch_omdb_poster("tt0114709", "Toy Story", 1995)
            == "https://m.media-amazon.com/images/M/test.jpg"
        )
        assert fetch_omdb_poster("tt0000000", "Unknown", 2000) is None
