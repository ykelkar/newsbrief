BEGIN;

-- Drop the fixed 1536 dimension so any embedding model works.
-- (No vector index exists, so this is safe; the clusterer does a scan
-- over the 48h window of stories.)
ALTER TABLE articles ALTER COLUMN embedding TYPE vector;
ALTER TABLE stories  ALTER COLUMN centroid  TYPE vector;

-- Which model produced each vector. The clusterer refuses to mix models.
ALTER TABLE articles ADD COLUMN embedding_model TEXT;
ALTER TABLE stories  ADD COLUMN embedding_model TEXT NOT NULL;

COMMIT;