from psycopg_pool import ConnectionPool

from app.config import settings

# Opened and closed by the FastAPI lifespan in main.py.
# Workers (ingest, clustering) will open it themselves.
pool = ConnectionPool(
    settings.database_url,
    min_size=1,
    max_size=5,
    open=False,
)