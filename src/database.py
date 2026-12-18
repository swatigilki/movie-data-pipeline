"""Database connection, schema initialization, and query execution utilities."""

from __future__ import annotations

import logging
import os
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from dotenv import load_dotenv
from sqlalchemy import create_engine, text
from sqlalchemy.engine import Engine, URL
from sqlalchemy.exc import SQLAlchemyError

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class DatabaseConfig:
    """Configuration values required to connect to MySQL."""

    host: str
    port: int
    user: str
    password: str
    database: str

    @classmethod
    def from_env(cls, env_path: Path | None = None) -> "DatabaseConfig":
        """Load and validate MySQL connection settings from environment variables."""
        if env_path is not None and env_path.exists():
            load_dotenv(dotenv_path=env_path, override=False)
        else:
            load_dotenv(override=False)

        host = os.getenv("MYSQL_HOST", "localhost").strip()
        port_raw = os.getenv("MYSQL_PORT", "3306").strip()
        user = os.getenv("MYSQL_USER", "").strip()
        password = os.getenv("MYSQL_PASSWORD", "")
        database = os.getenv("MYSQL_DATABASE", "movie_pipeline").strip()

        if not user:
            raise ValueError("MYSQL_USER is not configured in environment or .env file.")
        if not database:
            raise ValueError("MYSQL_DATABASE is not configured in environment or .env file.")

        try:
            port = int(port_raw)
        except ValueError as exc:
            raise ValueError(f"Invalid MYSQL_PORT value '{port_raw}': must be an integer.") from exc

        return cls(
            host=host,
            port=port,
            user=user,
            password=password,
            database=database,
        )

    def build_url(self, include_database: bool = True) -> URL:
        """Build a SQLAlchemy connection URL safely escaping credentials."""
        return URL.create(
            drivername="mysql+mysqlconnector",
            username=self.user,
            password=self.password,
            host=self.host,
            port=self.port,
            database=self.database if include_database else None,
        )


def create_db_engine(config: DatabaseConfig, include_database: bool = True) -> Engine:
    """Create a SQLAlchemy engine for MySQL with pre-ping connection health checks."""
    url = config.build_url(include_database=include_database)
    return create_engine(
        url,
        pool_pre_ping=True,
        pool_recycle=3600,
        echo=False,
    )


def verify_connection(engine: Engine) -> None:
    """Verify MySQL connectivity by executing a lightweight test query."""
    try:
        with engine.connect() as conn:
            conn.execute(text("SELECT 1"))
        logger.info("Successfully verified MySQL database connection.")
    except SQLAlchemyError as exc:
        logger.error("Failed to connect to MySQL database: %s", exc)
        raise ConnectionError(f"MySQL connection verification failed: {exc}") from exc


def _split_sql_statements(sql_content: str) -> list[str]:
    """Split a SQL script into individual statements, stripping full-line comments."""
    cleaned_lines: list[str] = []
    for line in sql_content.splitlines():
        stripped = line.strip()
        if stripped.startswith("--") or not stripped:
            continue
        cleaned_lines.append(line)

    joined = "\n".join(cleaned_lines)
    return [stmt.strip() for stmt in joined.split(";") if stmt.strip()]


def initialize_schema(config: DatabaseConfig, schema_path: Path) -> Engine:
    """Create the target database (if missing) and apply schema.sql statements."""
    if not schema_path.exists():
        raise FileNotFoundError(f"Schema file not found: {schema_path}")

    schema_sql = schema_path.read_text(encoding="utf-8")
    statements = _split_sql_statements(schema_sql)

    # First ensure the target database exists using a server-level connection
    server_engine = create_db_engine(config, include_database=False)
    try:
        verify_connection(server_engine)
        with server_engine.begin() as conn:
            conn.execute(
                text(
                    f"CREATE DATABASE IF NOT EXISTS `{config.database}` "
                    "CHARACTER SET utf8mb4 COLLATE utf8mb4_unicode_ci"
                )
            )
    finally:
        server_engine.dispose()

    # Now connect directly to the target database and create tables
    db_engine = create_db_engine(config, include_database=True)
    verify_connection(db_engine)
    with db_engine.begin() as conn:
        for stmt in statements:
            upper_stmt = stmt.upper()
            if upper_stmt.startswith("CREATE DATABASE") or upper_stmt.startswith("USE "):
                continue
            conn.execute(text(stmt))

    logger.info("Initialized database schema from %s into '%s'.", schema_path, config.database)
    return db_engine


def get_existing_enriched_movie_ids(engine: Engine) -> set[int]:
    """Return movie_ids already marked as OMDb-enriched in MySQL, if table exists."""
    try:
        with engine.connect() as conn:
            result = conn.execute(
                text("SELECT movie_id FROM movies WHERE omdb_enriched = 1")
            )
            return {int(row[0]) for row in result}
    except SQLAlchemyError as exc:
        logger.debug("Could not query existing enriched movies (table may be empty/new): %s", exc)
        return set()


def get_repair_candidate_movie_ids(
    engine: Engine,
    imdb_id_map: dict[int, str] | None = None,
) -> set[int]:
    """Return enriched movie_ids with NULL imdb_rating or mismatched imdb_id vs links.csv."""
    candidates: set[int] = set()
    try:
        with engine.connect() as conn:
            rows = conn.execute(
                text("SELECT movie_id, imdb_id, imdb_rating FROM movies WHERE omdb_enriched = 1")
            ).fetchall()
    except SQLAlchemyError as exc:
        logger.debug("Could not query repair candidate movies: %s", exc)
        return candidates

    links = imdb_id_map or {}
    for movie_id_raw, db_imdb_id, imdb_rating in rows:
        movie_id = int(movie_id_raw)
        expected_imdb = links.get(movie_id)
        if imdb_rating is None:
            candidates.add(movie_id)
        elif expected_imdb and db_imdb_id != expected_imdb:
            candidates.add(movie_id)

    return candidates


def get_unenriched_movies_df(engine: Engine) -> "pd.DataFrame":
    """Fetch movies currently in MySQL that have not yet been OMDb-enriched."""
    import pandas as pd

    with engine.connect() as conn:
        rows = conn.execute(
            text(
                "SELECT movie_id AS movieId, raw_title AS title "
                "FROM movies ORDER BY movie_id ASC"
            )
        ).fetchall()
    return pd.DataFrame(rows, columns=["movieId", "title"])


def execute_sql_file(engine: Engine, sql_path: Path) -> list[dict[str, Any]]:
    """Execute analytical queries from a .sql file and return query results."""
    if not sql_path.exists():
        raise FileNotFoundError(f"SQL file not found: {sql_path}")

    statements = _split_sql_statements(sql_path.read_text(encoding="utf-8"))
    results: list[dict[str, Any]] = []
    with engine.connect() as conn:
        for idx, stmt in enumerate(statements, start=1):
            res = conn.execute(text(stmt))
            rows = [dict(row._mapping) for row in res] if res.returns_rows else []
            results.append({"query_index": idx, "sql": stmt, "rows": rows})
    return results
