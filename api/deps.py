from sys import prefix
from api.utils.redis import LocalRedis
from fastapi import Depends, HTTPException, status
from fastapi.security import OAuth2PasswordBearer
from jose import JWTError
from jose.jwt import decode
from os import getenv
from typing import Dict, Any
from api.utils.redis import rl

SECRET_KEY = getenv("JWT_SECRET", "haha koharu is my wife")
ALGORITHM = "HS256"
REDIS_HOST = getenv("REDIS_HOST", "localhost")

oauth2_scheme = OAuth2PasswordBearer(tokenUrl="token")


async def get_current_tenant(token: str = Depends(oauth2_scheme)) -> Dict[str, Any]:

    auth_exception = HTTPException(
        status_code=status.HTTP_401_UNAUTHORIZED,
        headers={"WWW-Authenticate": "Bearer"},
    )

    try:
        payload = decode(token, SECRET_KEY, algorithms=[ALGORITHM])
        tenant_id: str = payload.get("tenant_id")
        role: str = payload.get("role")

        if not tenant_id:
            raise auth_exception

        status_in_redis = rl.get_tenant_status(tenant_id)

        if status_in_redis == "disabled":
            raise HTTPException(status_code=403)

        if not status_in_redis:
            raise auth_exception

        return {
            "tenant_id": tenant_id,
            "role": role,
            "quota": payload.get("quota", {}),
            "harbor_project": payload.get("harbor_project"),
            "is_admin": role == "admin",
        }

    except JWTError:
        raise auth_exception


if __name__ == "__main__":
    from asyncio import run
    from jose.jwt import encode

    test_payload = {
        "tenant_id": "lab-ntut-01",
        "role": "researcher",
        "harbor_project": "ai-team-a",
        "quota": {"gpu_limit": 1.0, "vram_limit_gb": 16},
        "hobbies": ["nggyu", "Yuzu soft", "ShimoeKoharu"],
        "exp": 2695843200,
    }

    token = encode(test_payload, SECRET_KEY, algorithm=ALGORITHM)
    print(f"Generated Token: {token}\n")

    result = run(get_current_tenant(token))
    print("Decoded Tenant Info:")
    for key, value in result.items():
        print(f"  {key}: {value}")
