from contextlib import asynccontextmanager

from fastapi import FastAPI, HTTPException

from app.db import pool


@asynccontextmanager
async def lifespan(app: FastAPI):
    pool.open(wait=True, timeout=10)
    try:
        yield
    finally:
        pool.close()


app = FastAPI(title="Newsbrief", lifespan=lifespan)


@app.get("/health")
def health():
    try:
        with pool.connection() as conn:
            conn.execute("SELECT 1")
    except Exception as exc:
        raise HTTPException(status_code=503, detail=f"database unavailable: {exc}")
    return {"status": "ok", "db": "up"}