"""Streamlit web dashboard for the MovieLens + OMDb MySQL Data Pipeline."""

from __future__ import annotations

import altair as alt
import pandas as pd
import streamlit as st
from sqlalchemy.engine import Engine

from src.web_service import (
    DashboardKPIs,
    fetch_analytics_datasets,
    fetch_filter_options,
    fetch_kpis,
    fetch_movie_details,
    fetch_omdb_poster,
    fetch_queries_sql_results,
    get_web_engine,
    search_and_filter_movies,
)

st.set_page_config(
    page_title="Movie Data Pipeline | Analytics Dashboard",
    page_icon="🎬",
    layout="wide",
    initial_sidebar_state="expanded",
)

# Responsive styling compatible with both light and dark Streamlit themes
st.markdown(
    """
    <style>
    .block-container {
        padding-top: 1.5rem;
        padding-bottom: 2rem;
    }
    .kpi-card {
        background: linear-gradient(135deg, rgba(59, 130, 246, 0.10), rgba(99, 102, 241, 0.06));
        border: 1px solid rgba(148, 163, 184, 0.28);
        border-radius: 12px;
        padding: 1rem 1.2rem;
        margin-bottom: 0.5rem;
    }
    .kpi-label {
        font-size: 0.82rem;
        font-weight: 600;
        text-transform: uppercase;
        letter-spacing: 0.04em;
        opacity: 0.78;
        margin-bottom: 0.25rem;
    }
    .kpi-value {
        font-size: 1.85rem;
        font-weight: 700;
        line-height: 1.15;
    }
    .kpi-sub {
        font-size: 0.78rem;
        opacity: 0.72;
        margin-top: 0.25rem;
    }
    .genre-badge {
        display: inline-block;
        padding: 0.2rem 0.6rem;
        margin: 0.15rem 0.3rem 0.15rem 0;
        border-radius: 999px;
        font-size: 0.78rem;
        font-weight: 600;
        background-color: rgba(59, 130, 246, 0.15);
        border: 1px solid rgba(59, 130, 246, 0.35);
    }
    .poster-placeholder {
        border: 1px dashed rgba(148, 163, 184, 0.45);
        border-radius: 10px;
        padding: 2.5rem 1rem;
        text-align: center;
        opacity: 0.75;
        font-size: 0.9rem;
    }
    </style>
    """,
    unsafe_allow_html=True,
)


@st.cache_resource(show_spinner="Connecting to MySQL database...")
def cached_engine() -> Engine:
    """Create and reuse a verified SQLAlchemy engine across Streamlit reruns."""
    return get_web_engine()


@st.cache_data(ttl=300, show_spinner=False)
def cached_kpis() -> DashboardKPIs:
    return fetch_kpis(cached_engine())


@st.cache_data(ttl=300, show_spinner=False)
def cached_filter_options() -> dict:
    return fetch_filter_options(cached_engine())


@st.cache_data(ttl=300, show_spinner=False)
def cached_search_movies(
    search_query: str,
    selected_genres: tuple[str, ...],
    year_range: tuple[int, int],
    imdb_range: tuple[float, float],
    only_with_imdb: bool,
    include_unknown_year: bool,
    sort_by: str,
    limit: int,
    offset: int,
) -> tuple[pd.DataFrame, int]:
    return search_and_filter_movies(
        cached_engine(),
        search_query=search_query,
        selected_genres=list(selected_genres),
        year_range=year_range,
        imdb_range=imdb_range,
        only_with_imdb=only_with_imdb,
        include_unknown_year=include_unknown_year,
        sort_by=sort_by,
        limit=limit,
        offset=offset,
    )


@st.cache_data(ttl=300, show_spinner=False)
def cached_movie_details(movie_id: int) -> dict | None:
    return fetch_movie_details(cached_engine(), movie_id)


@st.cache_data(ttl=86400, show_spinner=False)
def cached_poster(imdb_id: str | None, title: str, release_year: int | None) -> str | None:
    return fetch_omdb_poster(imdb_id=imdb_id, title=title, release_year=release_year)


@st.cache_data(ttl=300, show_spinner=False)
def cached_analytics(min_ratings_for_top: int) -> dict[str, pd.DataFrame]:
    return fetch_analytics_datasets(cached_engine(), min_ratings_for_top=min_ratings_for_top)


@st.cache_data(ttl=300, show_spinner=False)
def cached_sql_queries() -> list[dict]:
    return fetch_queries_sql_results(cached_engine())


def render_kpi_card(label: str, value: str, subtext: str = "") -> None:
    st.markdown(
        f"""
        <div class="kpi-card">
            <div class="kpi-label">{label}</div>
            <div class="kpi-value">{value}</div>
            <div class="kpi-sub">{subtext}</div>
        </div>
        """,
        unsafe_allow_html=True,
    )


def render_movie_detail_panel(movie_id: int) -> None:
    """Render full movie metadata, poster, and per-movie rating histogram."""
    details = cached_movie_details(movie_id)
    if not details:
        st.warning("Could not load details for the selected movie.")
        return

    poster_col, info_col = st.columns([1, 2.4], gap="large")

    with poster_col:
        with st.spinner("Loading poster..."):
            poster_url = cached_poster(
                imdb_id=details.get("imdb_id"),
                title=details["title"],
                release_year=details.get("release_year"),
            )
        if poster_url:
            st.image(poster_url, width="stretch", caption=details["title"])
        else:
            st.markdown(
                '<div class="poster-placeholder">🎞️<br/>Poster not available<br/>'
                '<small>(Not found on OMDb or missing API key)</small></div>',
                unsafe_allow_html=True,
            )

    with info_col:
        year_str = str(details["release_year"]) if details.get("release_year") else "Year N/A"
        decade_str = f"{details['release_decade']}s" if details.get("release_decade") else "N/A"
        st.subheader(f"{details['title']} ({year_str})")

        genres_text = details.get("genres") or "Unclassified"
        badges_html = "".join(
            f'<span class="genre-badge">{g.strip()}</span>'
            for g in genres_text.split(",")
            if g.strip()
        )
        st.markdown(badges_html, unsafe_allow_html=True)

        m1, m2, m3, m4 = st.columns(4)
        imdb_val = f"{details['imdb_rating']:.1f} / 10" if details.get("imdb_rating") is not None else "N/A"
        user_val = (
            f"{details['avg_user_rating']:.2f} / 5"
            if details.get("avg_user_rating") is not None
            else "N/A"
        )
        runtime_val = f"{details['runtime_minutes']} min" if details.get("runtime_minutes") else "N/A"
        box_val = f"${details['box_office']:,}" if details.get("box_office") else "N/A"

        m1.metric("IMDb Rating", imdb_val)
        m2.metric("User Avg Rating", user_val, f"{details['rating_count']:,} ratings")
        m3.metric("Runtime", runtime_val)
        m4.metric("Box Office", box_val)

        st.markdown(f"**Director:** {details.get('director') or 'Not enriched yet'}")
        st.markdown(f"**Actors:** {details.get('actors') or 'Not enriched yet'}")
        meta_parts = [
            f"**Decade:** {decade_str}",
            f"**Language:** {details.get('language') or 'N/A'}",
            f"**Country:** {details.get('country') or 'N/A'}",
        ]
        if details.get("imdb_id"):
            meta_parts.append(
                f"**IMDb:** [{details['imdb_id']}](https://www.imdb.com/title/{details['imdb_id']}/)"
            )
        st.markdown(" &nbsp;|&nbsp; ".join(meta_parts))

        st.markdown("**Plot**")
        st.write(details.get("plot") or "Plot summary not yet enriched from OMDb for this movie.")

        dist_df = details.get("rating_distribution")
        if isinstance(dist_df, pd.DataFrame) and not dist_df.empty:
            st.markdown("**User Rating Distribution**")
            chart = (
                alt.Chart(dist_df)
                .mark_bar(cornerRadiusTopLeft=4, cornerRadiusTopRight=4, color="#3b82f6")
                .encode(
                    x=alt.X("rating:O", title="Rating Score"),
                    y=alt.Y("count:Q", title="Votes"),
                    tooltip=["rating", "count"],
                )
                .properties(height=160)
            )
            st.altair_chart(chart, width="stretch")


def main() -> None:
    st.title("🎬 Movie Data Pipeline Dashboard")
    st.caption(
        "Interactive explorer & analytics powered by your MovieLens + OMDb MySQL database (`movie_pipeline`)."
    )

    try:
        kpis = cached_kpis()
        filter_opts = cached_filter_options()
    except Exception as exc:  # noqa: BLE001
        st.error(
            f"Unable to connect to MySQL database. Verify `.env` settings and MySQL service.\n\nDetails: {exc}"
        )
        st.stop()

    # Top KPI summary bar (Requirement 4: total movies, total ratings, total genres)
    kpi_cols = st.columns(5)
    with kpi_cols[0]:
        render_kpi_card("Total Movies", f"{kpis.total_movies:,}", "Loaded in MySQL")
    with kpi_cols[1]:
        render_kpi_card("Total Ratings", f"{kpis.total_ratings:,}", "MovieLens user votes")
    with kpi_cols[2]:
        render_kpi_card("Total Genres", f"{kpis.total_genres:,}", "Normalized categories")
    with kpi_cols[3]:
        pct_enriched = (kpis.enriched_movies / kpis.total_movies * 100) if kpis.total_movies else 0.0
        render_kpi_card(
            "OMDb Enriched",
            f"{kpis.enriched_movies:,}",
            f"{pct_enriched:.1f}% with metadata",
        )
    with kpi_cols[4]:
        avg_u = f"{kpis.avg_user_rating:.2f} / 5" if kpis.avg_user_rating is not None else "N/A"
        avg_i = f"IMDb avg: {kpis.avg_imdb_rating:.2f}" if kpis.avg_imdb_rating is not None else "No IMDb scores"
        render_kpi_card("Avg User Rating", avg_u, avg_i)

    # Sidebar: Search & Filters (Requirements 6 & 7)
    st.sidebar.header("🔍 Search & Filters")
    search_query = st.sidebar.text_input(
        "Search movies",
        placeholder="Title, director, or actor...",
        help="Searches movie titles, directors, and cast members.",
    )

    selected_genres = st.sidebar.multiselect(
        "Genres",
        options=filter_opts["genres"],
        default=[],
        help="Match movies belonging to any selected genre.",
    )

    min_y, max_y = filter_opts["min_year"], filter_opts["max_year"]
    year_range = st.sidebar.slider(
        "Release Year",
        min_value=min_y,
        max_value=max_y,
        value=(min_y, max_y),
    )
    include_unknown_year = st.sidebar.checkbox("Include movies with unknown year", value=True)

    imdb_range = st.sidebar.slider(
        "IMDb Rating",
        min_value=0.0,
        max_value=10.0,
        value=(0.0, 10.0),
        step=0.1,
    )
    only_with_imdb = st.sidebar.checkbox(
        "Only show OMDb-enriched (IMDb rated)",
        value=False,
        help="Filter exclusively to movies that have an IMDb rating in MySQL.",
    )

    sort_by = st.sidebar.selectbox(
        "Sort Results By",
        options=[
            "Most Rated",
            "Highest User Rating",
            "Highest IMDb Rating",
            "Newest Release Year",
            "Title (A-Z)",
        ],
        index=0,
    )

    page_size = st.sidebar.selectbox("Results per page", options=[25, 50, 100], index=0)

    st.sidebar.divider()
    if st.sidebar.button("🔄 Refresh Database Cache", width="stretch"):
        st.cache_data.clear()
        st.rerun()
    st.sidebar.caption("Connected read-only to MySQL `movie_pipeline`.")

    tab_explorer, tab_analytics, tab_sql = st.tabs(
        ["🎥 Movie Explorer", "📊 Analytical Charts & Stats", "🗄️ SQL Queries (`queries.sql`)"]
    )

    # -----------------------------------------------------------------------
    # TAB 1: Movie Explorer & Details
    # -----------------------------------------------------------------------
    with tab_explorer:
        # Pagination state reset cleanly when total changes
        if "page_number" not in st.session_state:
            st.session_state.page_number = 1

        offset = (st.session_state.page_number - 1) * page_size
        movies_df, total_matches = cached_search_movies(
            search_query=search_query,
            selected_genres=tuple(selected_genres),
            year_range=year_range,
            imdb_range=imdb_range,
            only_with_imdb=only_with_imdb,
            include_unknown_year=include_unknown_year,
            sort_by=sort_by,
            limit=page_size,
            offset=offset,
        )

        total_pages = max(1, (total_matches + page_size - 1) // page_size)
        if st.session_state.page_number > total_pages:
            st.session_state.page_number = 1
            offset = 0
            movies_df, total_matches = cached_search_movies(
                search_query=search_query,
                selected_genres=tuple(selected_genres),
                year_range=year_range,
                imdb_range=imdb_range,
                only_with_imdb=only_with_imdb,
                include_unknown_year=include_unknown_year,
                sort_by=sort_by,
                limit=page_size,
                offset=offset,
            )

        info_left, page_ctrl = st.columns([3, 1.2])
        info_left.markdown(f"**Showing {len(movies_df):,} of {total_matches:,} matching movies**")
        with page_ctrl:
            p_prev, p_num, p_next = st.columns([1, 1.5, 1])
            if p_prev.button("◀", disabled=st.session_state.page_number <= 1, key="prev_pg"):
                st.session_state.page_number -= 1
                st.rerun()
            p_num.markdown(
                f"<div style='text-align:center; padding-top:0.4rem;'>Page {st.session_state.page_number} / {total_pages}</div>",
                unsafe_allow_html=True,
            )
            if p_next.button("▶", disabled=st.session_state.page_number >= total_pages, key="next_pg"):
                st.session_state.page_number += 1
                st.rerun()

        if movies_df.empty:
            st.info("No movies matched your search and filter criteria. Try relaxing the filters.")
        else:
            display_df = movies_df[
                [
                    "movie_id",
                    "title",
                    "release_year",
                    "genres",
                    "director",
                    "imdb_rating",
                    "avg_user_rating",
                    "rating_count",
                ]
            ].rename(
                columns={
                    "movie_id": "ID",
                    "title": "Title",
                    "release_year": "Year",
                    "genres": "Genres",
                    "director": "Director",
                    "imdb_rating": "IMDb",
                    "avg_user_rating": "User Avg",
                    "rating_count": "Votes",
                }
            )

            st.dataframe(
                display_df,
                width="stretch",
                hide_index=True,
                height=310,
            )

            st.divider()
            st.subheader("Movie Details Inspector")
            option_labels = {
                int(row["movie_id"]): (
                    f"{row['title']} ({int(row['release_year']) if pd.notna(row['release_year']) else 'N/A'}) "
                    f"— {row['genres']}"
                )
                for _, row in movies_df.iterrows()
            }
            selected_movie_id = st.selectbox(
                "Select a movie from the current results to inspect full details & poster",
                options=list(option_labels.keys()),
                format_func=lambda mid: option_labels[mid],
            )
            if selected_movie_id is not None:
                render_movie_detail_panel(int(selected_movie_id))

    # -----------------------------------------------------------------------
    # TAB 2: Analytical Charts & Statistics
    # -----------------------------------------------------------------------
    with tab_analytics:
        min_votes = st.slider(
            "Minimum rating votes for Top Movies Leaderboard",
            min_value=1,
            max_value=100,
            value=20,
            help="Higher thresholds avoid single-vote outliers in top-rated rankings.",
        )
        analytics = cached_analytics(min_ratings_for_top=min_votes)

        col_a, col_b = st.columns(2, gap="large")

        with col_a:
            st.subheader("Average Rating by Genre")
            genres_df = analytics["genres"]
            if not genres_df.empty:
                genre_chart = (
                    alt.Chart(genres_df)
                    .mark_bar(cornerRadiusEnd=4)
                    .encode(
                        x=alt.X("avg_rating:Q", title="Average User Rating", scale=alt.Scale(domain=[0, 5])),
                        y=alt.Y("genre:N", sort="-x", title="Genre"),
                        color=alt.Color("avg_rating:Q", scale=alt.Scale(scheme="blues"), legend=None),
                        tooltip=["genre", "avg_rating", "total_ratings", "movie_count"],
                    )
                    .properties(height=420)
                )
                st.altair_chart(genre_chart, width="stretch")

        with col_b:
            st.subheader("MovieLens User Rating Distribution")
            rdist_df = analytics["rating_dist"]
            if not rdist_df.empty:
                rdist_chart = (
                    alt.Chart(rdist_df)
                    .mark_bar(cornerRadiusTopLeft=4, cornerRadiusTopRight=4, color="#6366f1")
                    .encode(
                        x=alt.X("rating:O", title="Rating Value (0.5 - 5.0)"),
                        y=alt.Y("rating_count:Q", title="Number of Ratings"),
                        tooltip=["rating", "rating_count"],
                    )
                    .properties(height=420)
                )
                st.altair_chart(rdist_chart, width="stretch")

        st.divider()
        st.subheader("Average Rating & Release Volume by Release Year")
        yearly_df = analytics["yearly"]
        if not yearly_df.empty:
            base = alt.Chart(yearly_df).encode(x=alt.X("release_year:Q", title="Release Year", axis=alt.Axis(format="d")))
            line_rating = base.mark_line(color="#3b82f6", strokeWidth=2.5).encode(
                y=alt.Y("avg_rating:Q", title="Average User Rating", scale=alt.Scale(domain=[2.0, 5.0])),
                tooltip=["release_year", "avg_rating", "movie_count", "total_ratings"],
            )
            bar_count = base.mark_bar(opacity=0.25, color="#10b981").encode(
                y=alt.Y("movie_count:Q", title="Movies Released"),
                tooltip=["release_year", "movie_count", "avg_rating"],
            )
            combined_year = alt.layer(bar_count, line_rating).resolve_scale(y="independent").properties(height=340)
            st.altair_chart(combined_year, width="stretch")

        col_c, col_d = st.columns(2, gap="large")
        with col_c:
            st.subheader("Movies & Ratings by Release Decade")
            decade_df = analytics["decades"]
            if not decade_df.empty:
                decade_chart = (
                    alt.Chart(decade_df)
                    .mark_bar(cornerRadiusTopLeft=4, cornerRadiusTopRight=4, color="#0ea5e9")
                    .encode(
                        x=alt.X("release_decade:O", title="Decade"),
                        y=alt.Y("movie_count:Q", title="Movie Count"),
                        tooltip=["release_decade", "movie_count", "avg_rating", "total_ratings"],
                    )
                    .properties(height=320)
                )
                st.altair_chart(decade_chart, width="stretch")

        with col_d:
            st.subheader("Top Directors (OMDb Enriched Movies)")
            directors_df = analytics["directors"]
            if not directors_df.empty:
                dir_chart = (
                    alt.Chart(directors_df)
                    .mark_bar(cornerRadiusEnd=4, color="#f59e0b")
                    .encode(
                        x=alt.X("movie_count:Q", title="Movies Directed"),
                        y=alt.Y("director:N", sort="-x", title="Director"),
                        tooltip=["director", "movie_count", "avg_imdb_rating"],
                    )
                    .properties(height=320)
                )
                st.altair_chart(dir_chart, width="stretch")
            else:
                st.info("No director records enriched yet. Run `etl.py` to populate OMDb directors.")

        col_e, col_f = st.columns(2, gap="large")
        with col_e:
            st.subheader(f"Top Rated Movies (≥ {min_votes} Votes)")
            top_df = analytics["top_movies"]
            if not top_df.empty:
                st.dataframe(top_df, width="stretch", hide_index=True)

        with col_f:
            st.subheader("Top Box Office Movies (OMDb Enriched)")
            bo_df = analytics["box_office"]
            if not bo_df.empty:
                st.dataframe(bo_df, width="stretch", hide_index=True)
            else:
                st.info("No box office records enriched yet.")

    # -----------------------------------------------------------------------
    # TAB 3: Live queries.sql Results
    # -----------------------------------------------------------------------
    with tab_sql:
        st.subheader("Analytical Queries Executed Directly from `queries.sql`")
        st.caption("Read-only execution reusing `src.database.execute_sql_file`.")

        query_titles = [
            "1. Which movie has the highest average rating?",
            "2. What are the top 5 movie genres with the highest average rating?",
            "3. Who is the director with the most movies in the dataset?",
            "4. What is the average rating of movies released each year?",
        ]
        try:
            sql_results = cached_sql_queries()
            for idx, item in enumerate(sql_results):
                heading = query_titles[idx] if idx < len(query_titles) else f"Query {idx + 1}"
                st.markdown(f"#### {heading}")
                with st.expander("View SQL", expanded=False):
                    st.code(item["sql"], language="sql")
                rows_df = pd.DataFrame(item["rows"])
                if not rows_df.empty:
                    st.dataframe(rows_df, width="stretch", hide_index=True)
                else:
                    st.info("Query returned 0 rows.")
        except Exception as exc:  # noqa: BLE001
            st.error(f"Failed to execute queries.sql: {exc}")


if __name__ == "__main__":
    main()
