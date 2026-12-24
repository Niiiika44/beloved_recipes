-- A large catalog for measuring queries: 2 001 workspaces, 400 500 recipes.
-- Only for an empty throwaway database after `alembic upgrade head`:
--   psql -v ON_ERROR_STOP=1 -f scripts/catalog_dataset.sql
-- The workspace 00000000-0000-4000-8000-000000000000 holds the quota, 500 recipes.

\set ON_ERROR_STOP on

BEGIN;

DO $$
BEGIN
    IF EXISTS (SELECT FROM workspaces) OR EXISTS (SELECT FROM users) THEN
        RAISE EXCEPTION 'The database is not empty: load the dataset into a throwaway one';
    END IF;
END
$$;

SET LOCAL session_replication_role = replica;
SET LOCAL synchronous_commit = off;
SELECT setseed(0.42);

CREATE FUNCTION pg_temp.workspace_id(number int) RETURNS uuid LANGUAGE sql IMMUTABLE AS
$$ SELECT ('00000000-0000-4000-8000-' || lpad(to_hex(number), 12, '0'))::uuid $$;

CREATE FUNCTION pg_temp.tag_id(workspace int, number int) RETURNS uuid LANGUAGE sql IMMUTABLE AS
$$ SELECT ('00000000-0000-4000-9000-' || lpad(to_hex(workspace * 10 + number), 12, '0'))::uuid $$;

CREATE FUNCTION pg_temp.local_id(workspace int, number int) RETURNS uuid LANGUAGE sql IMMUTABLE AS
$$ SELECT ('00000000-0000-4000-a000-' || lpad(to_hex(workspace * 5 + number), 12, '0'))::uuid $$;

INSERT INTO workspaces (id, name)
SELECT pg_temp.workspace_id(n), 'Кухня ' || n FROM generate_series(0, 2000) n;

INSERT INTO tags (id, workspace_id, name, search_name)
SELECT pg_temp.tag_id(w, t), pg_temp.workspace_id(w), 'Тег ' || t, 'тег ' || t
FROM generate_series(0, 2000) w, generate_series(0, 9) t;

INSERT INTO ingredients (id, name, search_name, workspace_id)
SELECT pg_temp.local_id(w, i), 'Своё ' || i, 'свое ' || i, pg_temp.workspace_id(w)
FROM generate_series(0, 2000) w, generate_series(0, 4) i;

CREATE TEMP TABLE popular ON COMMIT DROP AS
SELECT id, row_number() OVER (ORDER BY name <> 'Соль', md5(name)) AS place
FROM ingredients WHERE workspace_id IS NULL;
CREATE UNIQUE INDEX ON popular (place) INCLUDE (id);

CREATE TEMP TABLE drafts ON COMMIT DROP AS
SELECT
    n,
    (
        lpad(to_hex((extract(epoch FROM made) * 1000)::bigint), 12, '0')
        || '7' || substr(md5(n::text), 1, 3) || '8' || substr(md5(n::text), 4, 15)
    )::uuid AS id,
    CASE WHEN n % 801 = 0 THEN 0 ELSE 1 + floor(random() * 2000)::int END AS workspace,
    (ARRAY['Борщ', 'Рагу', 'Салат', 'Пирог', 'Суп', 'Омлет', 'Каша', 'Плов', 'Ёжики', 'Рамен',
           'Запеканка', 'Блины', 'Котлеты', 'Паста', 'Соус'])[1 + floor(random() * 15)::int]
    || (ARRAY[' домашний', ' «Праздничный»', ' по-деревенски', ' быстрый', ' бабушкин', ' острый',
              ' летний', ' лёгкий', ' на каждый день', ''])[1 + floor(random() * 10)::int]
    || (ARRAY[' с грибами', ' с курицей', ' с фасолью', ' с сыром', ' с зеленью', ' и чеснок',
              ' из печи', ''])[1 + floor(random() * 8)::int]
    || ' №' || n % 97 AS title,
    CASE WHEN random() < 0.75 THEN 5 * (1 + floor(random() * 36)::int) END AS minutes,
    made
FROM (
    SELECT n, timestamptz '2026-01-01 00:00:00Z' + n * interval '30 seconds' AS made
    FROM generate_series(1, 400500) n
) numbered;

INSERT INTO recipes (
    id, workspace_id, title, search_title, instructions, active_time_minutes, created_at,
    updated_at
)
SELECT
    id,
    pg_temp.workspace_id(workspace),
    title,
    ' ' || trim(regexp_replace(
        replace(replace(lower(title), 'ё', 'е'), '№', 'no'), '[^[:alnum:]_]+', ' ', 'g'
    )),
    repeat('Нарезать, обжарить до золотистого цвета и потушить под крышкой. ', 8),
    minutes,
    made,
    made
FROM drafts ORDER BY n;

INSERT INTO recipe_ingredients (recipe_id, position, ingredient_id, amount, unit)
SELECT
    drawn.id,
    drawn.line,
    CASE
        WHEN drawn.line = 1 AND drawn.n % 10 = 0
            THEN pg_temp.local_id(drawn.workspace, drawn.n % 5)
        ELSE popular.id
    END,
    100,
    'g'
FROM (
    SELECT
        id, n, workspace, line,
        CASE
            WHEN line = 0 AND random() < 0.8 THEN 1
            ELSE 2 + floor((SELECT count(*) - 1 FROM popular) * power(random(), 3))::int
        END AS place
    FROM drafts, LATERAL generate_series(0, 4 + n % 7) line
) drawn
JOIN popular USING (place)
ORDER BY drawn.n, drawn.line;

INSERT INTO recipe_tags (recipe_id, tag_id)
SELECT id, pg_temp.tag_id(workspace, (first + step) % 10)
FROM (SELECT id, n, workspace, floor(random() * 10)::int AS first FROM drafts) drawn,
    LATERAL generate_series(1, n % 6) step
ORDER BY n;

COMMIT;

VACUUM ANALYZE;

SELECT
    (SELECT count(*) FROM workspaces) AS workspaces,
    (SELECT count(*) FROM recipes) AS recipes,
    (SELECT count(*) FROM recipe_ingredients) AS lines,
    (SELECT count(*) FROM recipe_tags) AS tags,
    pg_size_pretty(pg_database_size(current_database())) AS size;
