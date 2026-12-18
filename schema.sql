-- Movie Data Pipeline - MySQL Database Schema
-- Normalized relational schema for MovieLens + OMDb enriched movie analytics.

CREATE DATABASE IF NOT EXISTS movie_pipeline
    CHARACTER SET utf8mb4
    COLLATE utf8mb4_unicode_ci;

USE movie_pipeline;

-- 1. Movies table (core entity combining MovieLens & OMDb metadata)
CREATE TABLE IF NOT EXISTS movies (
    movie_id INT NOT NULL,
    title VARCHAR(500) NOT NULL,
    raw_title VARCHAR(500) NOT NULL,
    release_year SMALLINT UNSIGNED NULL,
    release_decade SMALLINT UNSIGNED NULL,
    imdb_id VARCHAR(20) NULL,
    director VARCHAR(255) NULL,
    actors TEXT NULL,
    plot TEXT NULL,
    runtime_minutes INT UNSIGNED NULL,
    language VARCHAR(255) NULL,
    country VARCHAR(255) NULL,
    box_office BIGINT UNSIGNED NULL,
    imdb_rating DECIMAL(3, 1) NULL,
    omdb_enriched TINYINT(1) NOT NULL DEFAULT 0,
    created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
    updated_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP,
    CONSTRAINT pk_movies PRIMARY KEY (movie_id),
    CONSTRAINT uq_movies_imdb_id UNIQUE (imdb_id),
    CONSTRAINT chk_movies_release_year CHECK (
        release_year IS NULL OR (release_year BETWEEN 1870 AND 2100)
    ),
    CONSTRAINT chk_movies_release_decade CHECK (
        release_decade IS NULL OR (release_decade BETWEEN 1870 AND 2100)
    ),
    CONSTRAINT chk_movies_runtime CHECK (
        runtime_minutes IS NULL OR runtime_minutes > 0
    ),
    CONSTRAINT chk_movies_imdb_rating CHECK (
        imdb_rating IS NULL OR (imdb_rating >= 0.0 AND imdb_rating <= 10.0)
    ),
    INDEX idx_movies_release_year (release_year),
    INDEX idx_movies_release_decade (release_decade),
    INDEX idx_movies_director (director),
    INDEX idx_movies_title (title(191))
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

-- 2. Genres lookup table (normalized unique genre names)
CREATE TABLE IF NOT EXISTS genres (
    genre_id INT NOT NULL AUTO_INCREMENT,
    name VARCHAR(100) NOT NULL,
    CONSTRAINT pk_genres PRIMARY KEY (genre_id),
    CONSTRAINT uq_genres_name UNIQUE (name)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

-- 3. Movie_Genres junction table (many-to-many relationship between movies and genres)
CREATE TABLE IF NOT EXISTS movie_genres (
    movie_id INT NOT NULL,
    genre_id INT NOT NULL,
    CONSTRAINT pk_movie_genres PRIMARY KEY (movie_id, genre_id),
    CONSTRAINT fk_movie_genres_movie FOREIGN KEY (movie_id)
        REFERENCES movies (movie_id)
        ON DELETE CASCADE
        ON UPDATE CASCADE,
    CONSTRAINT fk_movie_genres_genre FOREIGN KEY (genre_id)
        REFERENCES genres (genre_id)
        ON DELETE CASCADE
        ON UPDATE CASCADE,
    INDEX idx_movie_genres_genre_id (genre_id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

-- 4. Ratings table (user ratings from MovieLens)
CREATE TABLE IF NOT EXISTS ratings (
    rating_id BIGINT NOT NULL AUTO_INCREMENT,
    user_id INT NOT NULL,
    movie_id INT NOT NULL,
    rating DECIMAL(2, 1) NOT NULL,
    rating_timestamp BIGINT NOT NULL,
    rated_at DATETIME NOT NULL,
    CONSTRAINT pk_ratings PRIMARY KEY (rating_id),
    CONSTRAINT uq_ratings_user_movie UNIQUE (user_id, movie_id),
    CONSTRAINT fk_ratings_movie FOREIGN KEY (movie_id)
        REFERENCES movies (movie_id)
        ON DELETE CASCADE
        ON UPDATE CASCADE,
    CONSTRAINT chk_ratings_value CHECK (rating >= 0.0 AND rating <= 5.0),
    INDEX idx_ratings_movie_id (movie_id),
    INDEX idx_ratings_user_id (user_id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;
