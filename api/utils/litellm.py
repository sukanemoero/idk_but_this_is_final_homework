import litellm
from fastapi import HTTPException, Security
from fastapi.security import APIKeyHeader
from api.utils.redis import rl

api_key_header = APIKeyHeader(name="Authorization", auto_error=False)


class LiteLLMService:
    def __init__(self):
        litellm.success_callback = ["prometheus"]

    async def get_tenant_from_key(self, auth_header: str):
        if not auth_header or not auth_header.startswith("Bearer "):
            raise HTTPException(status_code=401, detail="Missing API Key")

        sk = auth_header.replace("Bearer ", "")
        tenant_id = rl.get_tenant_by_key(sk)

        if not tenant_id:
            raise HTTPException(status_code=403, detail="Invalid API Key")

        status = rl.get_tenant_status(tenant_id)
        if status == "disabled":
            raise HTTPException(status_code=403, detail="Tenant is disabled")

        return tenant_id

    async def execute_completion(self, tenant_id: str, payload: dict):
        quota = rl.get_quota(tenant_id)

        metadata = {
            "tenant_id": tenant_id,
            "gpu_limit": quota.get("gpu_limit", 1),
            "project": "moero-ai-lab",
        }

        try:
            response = await litellm.acompletion(
                **payload, metadata=metadata, tpm_limit=quota.get("tpm_limit", 50000)
            )
            return response
        except Exception as e:
            raise HTTPException(status_code=500, detail=str(e))


llm_service = LiteLLMService()
