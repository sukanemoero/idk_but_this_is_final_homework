from fastapi import APIRouter, Depends, HTTPException, status
from api.deps import get_current_tenant
from api.utils.configurations import QuotaUpdate, TenantCreate
from api.utils.redis import rl
from api.utils.tenant import tn

router = APIRouter(
    prefix="/api/v1/admin",
    tags=["Admin Management"],
    responses={403: {"description": "Unauthed"}},
)


async def verify_admin_access(current_user: dict):
    t_id = current_user.get("tenant_id")
    current_role = rl.get_tenant_status(t_id)

    if current_role != "admin":
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Access denied: Admin role required or session expired.",
        )
    return True


@router.post("/tenants", status_code=status.HTTP_201_CREATED)
async def create_new_tenant(
    data: TenantCreate, admin: dict = Depends(get_current_tenant)
):
    await verify_admin_access(admin)

    provision_res = await tn.setup_provisioning(data)

    if provision_res.get("status") == "error":
        raise HTTPException(
            status_code=500,
            detail=f"Infrastructure provisioning failed: {provision_res.get('message')}",
        )

    role_to_set = "admin" if "admin" in data.tenant_id else "user"
    rl.set_tenant_session(data.tenant_id, role_to_set, expire_seconds=86400)

    rl.set_quota(data.tenant_id, data.quota.model_dump())

    return {
        "message": f"Tenant {data.tenant_id} has been active.",
        "infrastructure": provision_res,
        "redis_status": "synced",
    }


@router.patch("/tenants/{tid}/quota")
async def update_tenant_quota(
    tid: str, new_quota: QuotaUpdate, admin: dict = Depends(get_current_tenant)
):
    await verify_admin_access(admin)

    rl.set_quota(tid, {"gpu_limit": new_quota.gpu_limit, "vram_gb": new_quota.vram_gb})

    return {"status": "success", "updated_tenant": tid, "new_limits": new_quota}


@router.post("/tenants/{tid}/ban")
async def ban_tenant(tid: str, admin: dict = Depends(get_current_tenant)):
    await verify_admin_access(admin)

    rl.disable_tenant(tid)

    return {"message": f"Tenant {tid} has been disabled."}


@router.delete("/tenants/{tid}")
async def delete_tenant(tid: str, admin: dict = Depends(get_current_tenant)):
    await verify_admin_access(admin)

    rl.logout_tenant(tid)
    rl.delete_quota(tid)

    return {"message": f"Tenant {tid} has been deleted."}
