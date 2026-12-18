# Movie Data Pipeline

An end-to-end Python ETL (Extract, Transform, Load) data engineering pipeline that combines **MovieLens** movie and rating datasets with live metadata from the **OMDb REST API**, cleans and normalizes the combined data using **Pandas**, loads it idempotently into a normalized **MySQL** relational database via **SQLAlchemy**, and answers analytical questions using SQL.

---

## 1. Project Objective

- Extract movie and user-rating datasets from MovieLens CSV files (`movies.csv`, `ratings.csv`).
- Enrich movie records with additional metadata (Director, Actors, Plot, Runtime, Language, Country, Box Office, Release Year, IMDb ID, IMDb Rating) from the OMDb API.
- Clean missing values, normalize text/numeric formats, deduplicate records, split multi-value genres, derive a `release_decade` analytical feature, and validate foreign-key/value constraints.
- Load processed data into a 3NF MySQL relational schema inside atomic transactions with full idempotency (safe to run multiple times without creating duplicate rows).
- Execute analytical SQL queries to extract insights on top-rated movies, genres, directors, and yearly rating trends.

---

## 2. Technologies Used

- **Language:** Python 3.10+
- **Database:** MySQL 8.0+
- **Data Processing:** Pandas
- **Database Connectivity:** SQLAlchemy + `mysql-connector-python`
- **API Integration:** Requests (OMDb REST API)
- **Configuration & Security:** `python-dotenv` (`.env`)
- **Testing:** `pytest`

---

## 3. Architecture & ETL Workflow

```text
+------------------------+       +------------------------+
|  MovieLens CSV Files   |       |     OMDb REST API      |
|  - data/movies.csv     |       |  - Director, Plot      |
|  - data/ratings.csv    |       |  - Box Office, Actors  |
+-----------+------------+       |  - Runtime, IMDb Score |
            |                    +-----------+------------+
            |                                |
            +---------------+----------------+
                            |
                            v
                 [ 1. EXTRACT (src/extract.py) ]
                 - Validate CSV columns & read rows
                 - Parse MovieLens title & year
                 - Query OMDb with retries & rate-limit handling
                            |
                            v
                 [ 2. TRANSFORM (src/transform.py) ]
                 - Clean 'N/A', blanks & invalid records
                 - Deduplicate movies, ratings, and IMDb IDs
                 - Split pipe-delimited genres
                 - Compute `release_decade` feature
                 - Validate data types & FK integrity
                            |
                            v
                 [ 3. LOAD (src/load.py) ]
                 - Atomic MySQL transaction (`engine.begin()`)
                 - Batched upserts (`ON DUPLICATE KEY UPDATE`)
                 - Idempotent link inserts (`INSERT IGNORE`)
                            |
                            v
                 [ 4. ANALYZE (queries.sql) ]
                 - Top rated movie, top 5 genres,
                   most prolific director, yearly trends
```

---

## 4. Database Schema Explanation

Defined in `schema.sql` using `utf8mb4` encoding and InnoDB foreign keys:

1. **`movies`**
   - Primary Key: `movie_id` (MovieLens ID)
   - Unique Constraint: `imdb_id` (`uq_movies_imdb_id`)
   - Core & OMDb Columns: `title`, `raw_title`, `release_year`, `release_decade`, `director`, `actors`, `plot`, `runtime_minutes`, `language`, `country`, `box_office`, `imdb_rating`, `omdb_enriched`, `created_at`, `updated_at`
   - Check Constraints: valid `release_year` (1870–2100), positive `runtime_minutes`, `imdb_rating` (0.0–10.0)
2. **`genres`**
   - Primary Key: `genre_id` (`AUTO_INCREMENT`)
   - Unique Constraint: `name` (`uq_genres_name`)
3. **`movie_genres`** (Many-to-Many Junction Table)
   - Composite Primary Key: `(movie_id, genre_id)`
   - Foreign Keys: `movie_id -> movies(movie_id)`, `genre_id -> genres(genre_id)` with `ON DELETE CASCADE`
4. **`ratings`**
   - Primary Key: `rating_id` (`AUTO_INCREMENT`)
   - Unique Constraint: `(user_id, movie_id)` (`uq_ratings_user_movie`) to guarantee one rating per user-movie pair and enable idempotent upserts
   - Foreign Key: `movie_id -> movies(movie_id)` with `ON DELETE CASCADE`
   - Columns: `user_id`, `movie_id`, `rating` (0.0–5.0), `rating_timestamp`, `rated_at`

---

## 5. Project Folder Structure

```text
movie-data-pipeline/
│
├── data/
│   ├── movies.csv
│   └── ratings.csv
│
├── src/
│   ├── __init__.py
│   ├── database.py
│   ├── extract.py
│   ├── transform.py
│   └── load.py
│
├── tests/
│   └── test_pipeline.py
│
├── etl.py
├── schema.sql
├── queries.sql
├── requirements.txt
├── .env.example
├── .gitignore
└── README.md
```

---

## 6. Installation Instructions

1. Navigate to the project directory:
   ```bash
   cd movie-data-pipeline
   ```
2. (Recommended) Create and activate a virtual environment:
   ```bash
   python -m venv .venv
   # Windows PowerShell:
   .venv\Scripts\Activate.ps1
   # macOS / Linux:
   source .venv/bin/activate
   ```
3. Install dependencies:
   ```bash
   pip install -r requirements.txt
   ```
4. Ensure `data/movies.csv` and `data/ratings.csv` are present (downloaded from [GroupLens MovieLens Latest Datasets](https://grouplens.org/datasets/movielens/latest/)).

---

## 7. MySQL Database Setup

1. Ensure MySQL Server (8.0+) is installed and running locally or on an accessible host.
2. You can initialize the schema automatically by running `etl.py` (which executes `schema.sql`), **or** apply it manually:
   ```bash
   mysql -u root -p < schema.sql
   ```

---

## 8. OMDb API Key Setup

1. Visit [https://www.omdbapi.com/apikey.aspx](https://www.omdbapi.com/apikey.aspx).
2. Choose the **FREE** tier (1,000 daily requests) or a paid tier and activate your key via the confirmation email.
3. Copy the API key into your `.env` file as `OMDB_API_KEY`.

---

## 9. Environment Configuration

Create a `.env` file from `.env.example`:

```bash
cp .env.example .env
```

Update `.env` with your real credentials (never commit `.env` to version control):

```env
MYSQL_HOST=localhost
MYSQL_PORT=3306
MYSQL_USER=root
MYSQL_PASSWORD=your_actual_mysql_password
MYSQL_DATABASE=movie_pipeline

OMDB_API_KEY=your_actual_omdb_api_key
OMDB_BASE_URL=https://www.omdbapi.com/
OMDB_TIMEOUT_SECONDS=10
OMDB_MAX_RETRIES=3
OMDB_RATE_LIMIT_DELAY=0.15

MOVIES_CSV_PATH=data/movies.csv
RATINGS_CSV_PATH=data/ratings.csv
OMDB_MAX_MOVIES=0
BATCH_SIZE=1000
LOG_LEVEL=INFO
```

> **Tip for Free OMDb Keys:** `ml-latest-small` contains 9,742 movies while the free OMDb tier allows 1,000 requests/day. Set `OMDB_MAX_MOVIES=500` (or pass `--max-movies 500`) to enrich incrementally across runs. Already-enriched movies (`omdb_enriched = 1`) are automatically skipped on subsequent runs unless `--force-omdb-refresh` is passed.

---

## 10. How to Run the Project

Run the full ETL pipeline:

```bash
python etl.py
```

Useful optional flags:

```bash
# Enrich up to 100 movies from OMDb and immediately execute queries.sql
python etl.py --max-movies 100 --run-queries

# Force re-fetching OMDb metadata for already-enriched movies
python etl.py --force-omdb-refresh
```

Logs are written both to `stdout` and `logs/etl.log`, including counts of records extracted, transformed, loaded, and skipped.

Run automated tests:

```bash
python -m pytest -v
```

---

## 11. How to Execute SQL Queries

### Option A: Using MySQL CLI
```bash
mysql -u root -p movie_pipeline < queries.sql
```

### Option B: Directly via `etl.py`
```bash
python etl.py --run-queries
```

### Analytical Questions Answered in `queries.sql`
1. **Highest average rating movie:** Aggregates `ratings` per movie ordered by average rating and rating count.
2. **Top 5 genres with highest average rating:** Joins `genres`, `movie_genres`, and `ratings`.
3. **Director with the most movies:** Counts non-null `director` entries in `movies`.
4. **Average rating by release year:** Groups `movies` and `ratings` by `release_year`.

---

## 12. Challenges and Solutions

- **MovieLens Title Formatting:** MovieLens embeds release years and trailing articles in titles (e.g., `"American President, The (1995)"`). `parse_movielens_title` and title candidate builders normalize these patterns before querying OMDb, improving match rates.
- **OMDb Rate Limits & Missing Entries:** Free OMDb keys cap requests at 1,000/day and some niche/foreign titles are absent. The pipeline handles HTTP 429, daily limit messages, timeouts, and `"Movie not found!"` gracefully—logging issues, preserving partial progress, and never aborting the full ETL for a single missing movie.
- **Idempotency Without Overwriting OMDb Enrichment:** Re-running the pipeline must not create duplicate rows or erase previously fetched OMDb metadata when `OMDB_MAX_MOVIES` limits a run. `movies` uses `ON DUPLICATE KEY UPDATE` with `COALESCE(...)` and `omdb_enriched = 1` tracking, `movie_genres` uses `INSERT IGNORE`, and `ratings` upserts on `UNIQUE(user_id, movie_id)`.
- **IMDb ID Collisions Across MovieLens Rows:** Occasional MovieLens title/remake collisions can return the same OMDb `imdb_id` for two `movieId` entries. `transform_movies` detects duplicate `imdb_id` values before insertion and preserves the `UNIQUE` constraint cleanly.

---

## 13. Future Improvements

- Incorporate MovieLens `links.csv` (`imdbId`) for 100% deterministic OMDb `i=` lookups instead of title+year matching.
- Normalize `directors` and `actors` into separate many-to-many tables (`directors`, `movie_directors`) for multi-director films.
- Add incremental checkpointing and async/concurrent OMDb requests within configurable rate limits.
- Containerize the pipeline and MySQL instance with Docker Compose and schedule runs via Airflow or Prefect.

---

## 14. Web Application (Streamlit Dashboard)

A read-only Streamlit web interface (`app.py` + `src/web_service.py`) connects directly to the `movie_pipeline` MySQL database created by `etl.py`.

### Install Web Requirements
```bash
pip install -r requirements-web.txt
```

### Start the Web Application Locally
```bash
streamlit run app.py
```

The app will open in your browser (by default at `http://localhost:8501`) and provides:
- **KPI Overview:** Total movies, total ratings, total genres, OMDb enrichment coverage, and overall average ratings.
- **Movie Explorer:** Search by title/director/actor, filter by genre, release year, and IMDb rating, inspect full movie details (title, year, genres, director, actors, IMDb rating, plot, per-movie user rating distribution, and live OMDb poster if available).
- **Analytical Charts & Stats:** Genre ratings, user rating histogram, yearly release/rating trends, release decades, top directors, top-rated movies, and top box office earners.
- **Live SQL Queries:** Read-only results from `queries.sql`.
