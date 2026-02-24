from redis import Redis
from os import getenv
from json import loads, dumps


class LocalRedis:
    def __init__(
        self,
        prefix: str = "tenant",
        host: str = "127.0.0.1",
        port: int = 6379,
        password: str = None,
        db: int = 0,
    ):
        self.client = Redis(
            host=host, port=port, password=password, db=db, decode_responses=True
        )
        self.prefix = prefix

    def set_tenant_session(self, tenant_id: str, role: str, expire_seconds: int = 3600):
        key = f"{self.prefix}:{tenant_id}"
        self.client.setex(key, expire_seconds, role)

    def get_tenant_status(self, tenant_id: str):
        return self.client.get(f"{self.prefix}:{tenant_id}")

    def disable_tenant(self, tenant_id: str):
        self.client.set(f"{self.prefix}:{tenant_id}", "disabled")

    def logout_tenant(self, tenant_id: str):
        self.client.delete(f"{self.prefix}:{tenant_id}")

    def set_quota(self, tenant_id: str, quota_data: dict):
        self.client.set(f"quota:{tenant_id}", dumps(quota_data))

    def delete_quota(self, tenant_id: str):
        self.client.delete(f"quota:{tenant_id}")

    def get_quota(self, tenant_id: str):
        data = self.client.get(f"quota:{tenant_id}")
        return loads(data) if data else {}


rl: LocalRedis = LocalRedis(
    prefix=getenv("REDIS_PREFIX", "nggyu"),
    host=getenv("REDIS_HOST", "localhost"),
    port=getenv("REDIS_PORT", 6379),
    password=getenv("REDIS_PASSWORD"),
    db=getenv("REDIS_DB", 0),
)
