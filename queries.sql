-- Movie Data Pipeline - Analytical SQL Queries (MySQL 8.0+ compatible)

-- 1. Which movie has the highest average rating?
SELECT
    m.movie_id,
    m.title,
    m.release_year,
    ROUND(AVG(r.rating), 4) AS avg_rating,
    COUNT(r.rating_id) AS total_ratings
FROM movies m
INNER JOIN ratings r ON m.movie_id = r.movie_id
GROUP BY m.movie_id, m.title, m.release_year
ORDER BY avg_rating DESC, total_ratings DESC, m.movie_id ASC
LIMIT 1;

-- 2. What are the top 5 movie genres with the highest average rating?
SELECT
    g.genre_id,
    g.name AS genre,
    ROUND(AVG(r.rating), 4) AS avg_rating,
    COUNT(r.rating_id) AS total_ratings,
    COUNT(DISTINCT mg.movie_id) AS movie_count
FROM genres g
INNER JOIN movie_genres mg ON g.genre_id = mg.genre_id
INNER JOIN ratings r ON mg.movie_id = r.movie_id
GROUP BY g.genre_id, g.name
ORDER BY avg_rating DESC, total_ratings DESC, g.name ASC
LIMIT 5;

-- 3. Who is the director with the most movies in the dataset?
SELECT
    m.director,
    COUNT(*) AS movie_count,
    ROUND(AVG(m.imdb_rating), 2) AS avg_imdb_rating
FROM movies m
WHERE m.director IS NOT NULL
  AND TRIM(m.director) <> ''
GROUP BY m.director
ORDER BY movie_count DESC, m.director ASC
LIMIT 1;

-- 4. What is the average rating of movies released each year?
SELECT
    m.release_year,
    ROUND(AVG(r.rating), 4) AS avg_rating,
    COUNT(r.rating_id) AS total_ratings,
    COUNT(DISTINCT m.movie_id) AS movie_count
FROM movies m
INNER JOIN ratings r ON m.movie_id = r.movie_id
WHERE m.release_year IS NOT NULL
GROUP BY m.release_year
ORDER BY m.release_year ASC;
