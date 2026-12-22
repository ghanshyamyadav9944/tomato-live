import secrets
from typing import Literal

import asyncpg
from fastapi import APIRouter, Request
from pydantic import BaseModel, Field, model_validator

from .. import auth, config, db
from ..errors import ApiError

router = APIRouter(prefix="/api")


class Register(BaseModel):
    email: str = Field(min_length=5, max_length=200, pattern=r"^[^@\s]+@[^@\s]+\.[^@\s]+$")
    password: str = Field(min_length=8, max_length=100)
    role: Literal["customer", "restaurant", "rider"]  # admin cannot self-register
    lat: float | None = Field(None, ge=-85, le=85)
    lng: float | None = Field(None, ge=-180, le=180)

    @model_validator(mode="after")
    def restaurant_needs_location(self):
        if self.role == "restaurant" and (self.lat is None or self.lng is None):
            raise ValueError("restaurant needs lat and lng")
        return self


class Login(BaseModel):
    email: str
    password: str


@router.post("/auth/register", status_code=201)
async def register(data: Register, request: Request):
    await auth.limit(f"register:{request.client.host}", 600)
    try:
        user_id = await db.pool.fetchval(
            "INSERT INTO users(role,email,password_hash,lat,lng) VALUES($1,$2,$3,$4,$5) RETURNING id",
            data.role, data.email.lower(), auth.hash_password(data.password), data.lat, data.lng,
        )
    except asyncpg.UniqueViolationError:
        raise ApiError(409, "EMAIL_TAKEN", "This email is already registered")
    return {"id": user_id, "token": auth.make_token(user_id, data.role)}


@router.post("/auth/login")
async def login(data: Login, request: Request):
    await auth.limit(f"login:{request.client.host}", 600)
    user = await db.pool.fetchrow("SELECT id,role,password_hash FROM users WHERE email=$1", data.email.lower())
    if not user or not user["password_hash"] or not auth.check_password(data.password, user["password_hash"]):
        raise ApiError(401, "BAD_CREDENTIALS", "Wrong email or password")
    return {"id": user["id"], "token": auth.make_token(user["id"], user["role"])}


class Near(BaseModel):
    lat: float = Field(ge=-85, le=85)
    lng: float = Field(ge=-180, le=180)


class Actors(BaseModel):
    riders: int = Field(0, ge=0, le=500)
    restaurants: int = Field(0, ge=0, le=100)
    customers: int = Field(0, ge=0, le=500)
    near: Near
    rider_capacity: int = Field(2, ge=1, le=10)


@router.post("/eval/actors")
async def eval_actors(data: Actors):
    if not config.EVAL_ENABLED:
        raise ApiError(404, "NOT_FOUND", "Not found")

    async def create(role, lat=None, lng=None):
        user_id = await db.pool.fetchval(
            "INSERT INTO users(role,lat,lng,capacity) VALUES($1,$2,$3,$4) RETURNING id",
            role, lat, lng, data.rider_capacity,
        )
        return {"id": user_id, "token": auth.make_token(user_id, role)}

    def jitter(value):  # within about 500 m
        return value + (secrets.randbelow(901) - 450) / 100000

    return {
        "riders": [await create("rider") | {"capacity": data.rider_capacity} for _ in range(data.riders)],
        "restaurants": [await create("restaurant", jitter(data.near.lat), jitter(data.near.lng)) for _ in range(data.restaurants)],
        "customers": [await create("customer") for _ in range(data.customers)],
    }
