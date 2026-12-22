import os

DATABASE_URL = os.getenv("DATABASE_URL", "postgresql://tomato:tomato@localhost:5432/tomato")
REDIS_URL = os.getenv("REDIS_URL", "redis://localhost:6379/0")
JWT_SECRET = os.environ["JWT_SECRET"]  # no default: never run with a guessable key
WEBHOOK_SECRET = os.getenv("WEBHOOK_SECRET", "whsec_aiopen_r2_test")
EVAL_ENABLED = os.getenv("EVAL_ENABLED", "false").lower() == "true"
ADMIN_EMAIL = os.getenv("ADMIN_EMAIL")
ADMIN_PASSWORD = os.getenv("ADMIN_PASSWORD")

OFFER_SECONDS = 30
RIDER_TTL_SECONDS = 60
RADIUS_KM = 5
SPEED_KMPH = 20
RATE_LIMIT_PER_MINUTE = 1200  # high enough for a simulator that polls offers
