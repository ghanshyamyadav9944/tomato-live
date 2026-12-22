import asyncio
from contextlib import asynccontextmanager

from fastapi import FastAPI

from . import auth, config, db, dispatch, errors
from .routes import orders, payments, riders, support, users


@asynccontextmanager
async def lifespan(_):
    await db.connect()
    if config.ADMIN_EMAIL and config.ADMIN_PASSWORD:
        await db.pool.execute(
            "INSERT INTO users(role,email,password_hash) VALUES('admin',$1,$2) ON CONFLICT (email) DO NOTHING",
            config.ADMIN_EMAIL.lower(), auth.hash_password(config.ADMIN_PASSWORD),
        )
    task = asyncio.create_task(dispatch.worker())
    yield
    task.cancel()
    await asyncio.gather(task, return_exceptions=True)
    await db.close()


app = FastAPI(title="Tomato Live", lifespan=lifespan)
errors.register(app)
for module in (users, orders, riders, payments, support):
    app.include_router(module.router)


@app.get("/health")
async def health():
    await db.pool.fetchval("SELECT 1")
    await db.r.ping()
    return {"status": "ok"}

from fastapi.responses import RedirectResponse


@app.get("/", include_in_schema=False)
async def root():
    return RedirectResponse("/docs")