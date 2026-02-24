from .redis import LocalRedis
from os import getenv

rl: LocalRedis = LocalRedis(
    prefix=getenv("REDIS_PREFIX", "nggyu"),
    host=getenv("REDIS_HOST", "localhost"),
    port=getenv("REDIS_PORT", 6379),
    password=getenv("REDIS_PASSWORD"),
    db=getenv("REDIS_DB", 0),
)
__all__ = ["rl"]
