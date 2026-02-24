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


async def verify_admin_role(current_user: dict):
    t_id = current_user.get("tenant_id")
    actual_role = rl.get_tenant_status(t_id)

    if actual_role != "admin":
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
        )
    return True


@router.post("/tenants", status_code=status.HTTP_201_CREATED)
async def create_new_tenant(
    data: TenantCreate, admin: dict = Depends(get_current_tenant)
):
    await verify_admin_role(admin)

    provision_res = await tn.setup_provisioning(data)

    if provision_res.get("status") == "error":
        raise HTTPException(status_code=500)

    tenant_id = data.tenant_id
    rl.set_tenant_session(tenant_id, "user", expire_seconds=86400)
    rl.set_quota(tenant_id, data.quota.model_dump())

    return {
        "message": f"Tenant {tenant_id} is online.",
        "infrastructure": provision_res,
        "redis_status": "synced",
    }


@router.patch("/tenants/{tid}/quota")
async def update_quota(
    tid: str, new_quota: QuotaUpdate, admin: dict = Depends(get_current_tenant)
):
    await verify_admin_role(admin)

    rl.set_quota(tid, new_quota.model_dump())

    return {"status": "success", "tenant": tid, "updated_quota": new_quota}


@router.post("/tenants/{tid}/ban")
async def emergency_stop(tid: str, admin: dict = Depends(get_current_tenant)):
    await verify_admin_role(admin)

    rl.disable_tenant(tid)

    return {"message": f"Tenant {tid} has been disabled."}


@router.delete("/tenants/{tid}")
async def cleanup_tenant(tid: str, admin: dict = Depends(get_current_tenant)):
    await verify_admin_role(admin)

    rl.logout_tenant(tid)
    rl.delete_quota(tid)

    return {"message": f"Tenant {tid} has been deleted."}
