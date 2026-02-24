import base64
import json
from os import getenv
from httpx import AsyncClient
from kubernetes import client, config
from api.utils.configurations import TenantCreate


class TenantManager:
    def __init__(
        self,
        http_client: AsyncClient = None,
        url: str = "http://localhost:8080/api/v2.0",
        user: str = "admin",
        password: str = "password",
    ):
        config.load_kube_config()
        self.v1 = client.CoreV1Api()
        self.client = http_client if http_client else AsyncClient()
        self.harbor_url = url
        self.harbor_auth = (user, password)
        self.harbor_domain = url.split("//")[-1].split("/")[0]

    def create_k8s_resources(
        self, tenant_id: str, harbor_token: str, gpu_limit: int = 1
    ):
        ns = client.V1Namespace(
            metadata=client.V1ObjectMeta(name=tenant_id, labels={"tenant": tenant_id})
        )
        self.v1.create_namespace(ns)

        auth_str = base64.b64encode(
            f"robot${tenant_id}-push:{harbor_token}".encode()
        ).decode()
        docker_config = {"auths": {self.harbor_domain: {"auth": auth_str}}}
        secret = client.V1Secret(
            metadata=client.V1ObjectMeta(
                name="harbor-pull-secret", namespace=tenant_id
            ),
            type="kubernetes.io/dockerconfigjson",
            data={
                ".dockerconfigjson": base64.b64encode(
                    json.dumps(docker_config).encode()
                ).decode()
            },
        )
        self.v1.create_namespaced_secret(namespace=tenant_id, body=secret)

        quota = client.V1ResourceQuota(
            metadata=client.V1ObjectMeta(
                name=f"{tenant_id}-gpu-quota", namespace=tenant_id
            ),
            spec=client.V1ResourceQuotaSpec(
                hard={
                    "requests.nvidia.com/gpu": str(gpu_limit),
                    "limits.nvidia.com/gpu": str(gpu_limit),
                }
            ),
        )
        self.v1.create_namespaced_resource_quota(namespace=tenant_id, body=quota)

    async def setup_harbor_with_robot(self, tenant_id: str):
        await self.client.post(
            f"{self.harbor_url}/projects",
            json={"project_name": tenant_id, "public": False},
            auth=self.harbor_auth,
        )

        robot_payload = {
            "name": f"{tenant_id}-push",
            "duration": -1,
            "level": "project",
            "permissions": [
                {
                    "kind": "project",
                    "namespace": tenant_id,
                    "access": [
                        {"resource": "repository", "action": "push"},
                        {"resource": "repository", "action": "pull"},
                    ],
                }
            ],
        }
        resp = await self.client.post(
            f"{self.harbor_url}/robots", json=robot_payload, auth=self.harbor_auth
        )

        if resp.status_code == 201:
            data = resp.json()
            return data.get("secret")
        return None

    async def setup_provisioning(self, tenant_data: TenantCreate):
        t_id = tenant_data.tenant_id.lower().replace(" ", "-")
        gpu_val = tenant_data.quota.gpu_limit

        try:
            push_token = await self.setup_harbor_with_robot(t_id)
            if not push_token:
                raise Exception("Failed to create Harbor robot account")

            self.create_k8s_resources(t_id, harbor_token=push_token, gpu_limit=gpu_val)

            return {
                "tenant_id": t_id,
                "status": "active",
                "push_command": f"docker login {self.harbor_domain} -u 'robot${t_id}-push' -p {push_token}",
                "pull_secret": "harbor-pull-secret",
            }
        except Exception as e:
            return {"tenant_id": t_id, "status": "error", "message": str(e)}


tn = TenantManager(
    url=getenv("HARBOR_URL", "http://harbor.moero.lab/api/v2.0"),
    user=getenv("HARBOR_USER", "admin"),
    password=getenv("HARBOR_PASSWORD", "password"),
)
