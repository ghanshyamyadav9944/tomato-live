import hashlib
import hmac
import os
import time

import jwt
from fastapi import Depends
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer

from . import config, db
from .errors import ApiError

bearer = HTTPBearer(auto_error=False)


def hash_password(password: str, salt: bytes = None) -> str:
    salt = salt or os.urandom(16)
    digest = hashlib.scrypt(password.encode(), salt=salt, n=2**14, r=8, p=1)
    return f"{salt.hex()}${digest.hex()}"


def check_password(password: str, stored: str) -> bool:
    salt = bytes.fromhex(stored.split("$")[0])
    return hmac.compare_digest(hash_password(password, salt), stored)


def make_token(user_id: int, role: str) -> str:
    payload = {"sub": str(user_id), "role": role, "exp": int(time.time()) + 7 * 86400}
    return jwt.encode(payload, config.JWT_SECRET, algorithm="HS256")


async def limit(key: str, per_minute: int):
    """Fixed-window rate limit kept in Redis."""
    window = f"rate:{key}:{int(time.time() // 60)}"
    count = await db.r.incr(window)
    if count == 1:
        await db.r.expire(window, 60)
    if count > per_minute:
        raise ApiError(429, "RATE_LIMITED", "Too many requests, try again in a minute")


async def current_user(cred: HTTPAuthorizationCredentials = Depends(bearer)) -> dict:
    if not cred:
        raise ApiError(401, "UNAUTHORIZED", "Missing bearer token")
    try:
        data = jwt.decode(cred.credentials, config.JWT_SECRET, algorithms=["HS256"])
    except jwt.PyJWTError:
        raise ApiError(401, "UNAUTHORIZED", "Invalid or expired token")
    user = {"id": int(data["sub"]), "role": data["role"]}
    await limit(f"user:{user['id']}", config.RATE_LIMIT_PER_MINUTE)
    return user


def require(*roles):
    async def check(user: dict = Depends(current_user)) -> dict:
        if user["role"] not in roles:
            raise ApiError(403, "FORBIDDEN", f"Allowed roles: {', '.join(roles)}")
        return user

    return check
