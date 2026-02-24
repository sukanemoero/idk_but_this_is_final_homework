from pydantic import BaseModel, Field


class TenantQuota(BaseModel):
    gpu_limit: float = Field(1)
    vram_gb: int = Field(2)
    tpm_limit: int = Field(10000)


class TenantCreate(BaseModel):
    name: str = Field(..., example="lab-ntut-ai")
    quota: TenantQuota
