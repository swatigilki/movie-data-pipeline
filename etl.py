"""End-to-end ETL orchestration script for the Movie Data Pipeline."""

from __future__ import annotations

import argparse
import logging
import os
import sys
from pathlib import Path

from dotenv import load_dotenv

from src.database import (
    DatabaseConfig,
    create_db_engine,
    execute_sql_file,
    get_existing_enriched_movie_ids,
    initialize_schema,
    verify_connection,
)
from src.extract import (
    OMDbAuthError,
    OMDbClient,
    enrich_movies_with_omdb,
    extract_movies_csv,
    extract_ratings_csv,
)
from src.load import load_to_mysql
from src.transform import transform_all

PROJECT_ROOT = Path(__file__).resolve().parent


def configure_logging(level_name: str = "INFO") -> None:
    """Configure console and file logging for the ETL pipeline."""
    log_dir = PROJECT_ROOT / "logs"
    log_dir.mkdir(parents=True, exist_ok=True)
    log_file = log_dir / "etl.log"

    level = getattr(logging, level_name.upper(), logging.INFO)
    formatter = logging.Formatter(
        "%(asctime)s | %(levelname)-8s | %(name)s | %(message)s",
        datefmt="%Y-%m-%d %H:%M:%S",
    )

    root_logger = logging.getLogger()
    root_logger.setLevel(level)
    root_logger.handlers.clear()

    stream_handler = logging.StreamHandler(sys.stdout)
    stream_handler.setFormatter(formatter)
    root_logger.addHandler(stream_handler)

    file_handler = logging.FileHandler(log_file, encoding="utf-8")
    file_handler.setFormatter(formatter)
    root_logger.addHandler(file_handler)


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    """Parse optional CLI arguments while supporting zero-arg .env execution."""
    parser = argparse.ArgumentParser(
        description="Run the MovieLens + OMDb ETL pipeline into MySQL."
    )
    parser.add_argument(
        "--max-movies",
        type=int,
        default=None,
        help="Maximum number of movies to query from OMDb API (0 = all).",
    )
    parser.add_argument(
        "--force-omdb-refresh",
        action="store_true",
        help="Re-query OMDb even for movies already enriched in MySQL.",
    )
    parser.add_argument(
        "--skip-schema-init",
        action="store_true",
        help="Skip executing schema.sql before loading.",
    )
    parser.add_argument(
        "--run-queries",
        action="store_true",
        help="Execute queries.sql after ETL completes and print results.",
    )
    parser.add_argument(
        "--log-level",
        default=None,
        help="Override LOG_LEVEL from .env (e.g., DEBUG, INFO, WARNING).",
    )
    return parser.parse_args(argv)


def run_pipeline(args: argparse.Namespace) -> int:
    """Execute Extract -> Transform -> Load workflow and return process exit code."""
    env_path = PROJECT_ROOT / ".env"
    if env_path.exists():
        load_dotenv(dotenv_path=env_path, override=False)
    else:
        load_dotenv(override=False)

    log_level = args.log_level or os.getenv("LOG_LEVEL", "INFO")
    configure_logging(log_level)
    logger = logging.getLogger("etl")

    movies_csv = PROJECT_ROOT / os.getenv("MOVIES_CSV_PATH", "data/movies.csv")
    ratings_csv = PROJECT_ROOT / os.getenv("RATINGS_CSV_PATH", "data/ratings.csv")
    schema_sql = PROJECT_ROOT / "schema.sql"
    queries_sql = PROJECT_ROOT / "queries.sql"

    batch_size = int(os.getenv("BATCH_SIZE", "1000"))
    max_movies = (
        args.max_movies
        if args.max_movies is not None
        else int(os.getenv("OMDB_MAX_MOVIES", "0"))
    )

    logger.info("Starting Movie Data Pipeline...")

    # 1. Database setup & verification
    try:
        db_config = DatabaseConfig.from_env(env_path=env_path)
        if args.skip_schema_init:
            engine = create_db_engine(db_config, include_database=True)
            verify_connection(engine)
        else:
            engine = initialize_schema(db_config, schema_sql)
    except Exception as exc:  # noqa: BLE001
        logger.error("Database initialization failed: %s", exc)
        return 1

    omdb_client: OMDbClient | None = None
    try:
        # 2. Extract CSV data
        raw_movies_df = extract_movies_csv(movies_csv)
        raw_ratings_df = extract_ratings_csv(ratings_csv)

        # 3. Extract OMDb enrichment data
        omdb_api_key = os.getenv("OMDB_API_KEY", "").strip()
        omdb_client = OMDbClient(
            api_key=omdb_api_key,
            base_url=os.getenv("OMDB_BASE_URL", "https://www.omdbapi.com/").strip(),
            timeout_seconds=int(os.getenv("OMDB_TIMEOUT_SECONDS", "10")),
            max_retries=int(os.getenv("OMDB_MAX_RETRIES", "3")),
            rate_limit_delay=float(os.getenv("OMDB_RATE_LIMIT_DELAY", "0.15")),
        )

        omdb_client.verify_api_access()
        existing_enriched = (
            set() if args.force_omdb_refresh else get_existing_enriched_movie_ids(engine)
        )
        omdb_df, omdb_stats = enrich_movies_with_omdb(
            raw_movies_df,
            omdb_client,
            max_movies=max_movies,
            existing_enriched_ids=existing_enriched,
        )

        # 4. Transform & validate
        transformed = transform_all(raw_movies_df, raw_ratings_df, omdb_df)

        # 5. Load idempotently into MySQL
        load_stats = load_to_mysql(engine, transformed, batch_size=batch_size)

        # 6. Print comprehensive ETL metrics summary
        total_skipped = (
            transformed.stats["movies_invalid_skipped"]
            + transformed.stats["movies_duplicates_removed"]
            + transformed.stats["ratings_invalid_skipped"]
            + transformed.stats["ratings_orphan_skipped"]
            + transformed.stats["ratings_duplicates_removed"]
            + load_stats["movie_genres_skipped"]
        )
        logger.info("=== ETL Pipeline Summary ===")
        logger.info(
            "Extracted : movies=%d, ratings=%d, omdb_requested=%d, omdb_found=%d, omdb_not_found=%d",
            transformed.stats["movies_raw"],
            transformed.stats["ratings_raw"],
            omdb_stats["requested"],
            omdb_stats["found"],
            omdb_stats["not_found"],
        )
        logger.info(
            "Transformed: movies=%d, genres=%d, movie_genres=%d, ratings=%d",
            transformed.stats["movies_transformed"],
            transformed.stats["genres_unique"],
            transformed.stats["movie_genres_links"],
            transformed.stats["ratings_transformed"],
        )
        logger.info(
            "Loaded    : movies_upserted=%d, genres_total=%d, movie_genres_processed=%d, ratings_upserted=%d",
            load_stats["movies_processed"],
            load_stats["genres_total"],
            load_stats["movie_genres_processed"],
            load_stats["ratings_processed"],
        )
        logger.info("Skipped   : total_skipped_or_deduplicated=%d", total_skipped)

        if args.run_queries:
            logger.info("Executing analytical queries from %s...", queries_sql)
            query_results = execute_sql_file(engine, queries_sql)
            for item in query_results:
                logger.info("Query %d returned %d row(s).", item["query_index"], len(item["rows"]))
                for row in item["rows"][:10]:
                    logger.info("  %s", row)

        return 0
    except OMDbAuthError as exc:
        logger.error("OMDb authentication error: %s", exc)
        return 1
    except Exception as exc:  # noqa: BLE001
        logger.exception("ETL pipeline failed: %s", exc)
        return 1
    finally:
        if omdb_client is not None:
            omdb_client.close()
        engine.dispose()


if __name__ == "__main__":
    raise SystemExit(run_pipeline(parse_args()))
