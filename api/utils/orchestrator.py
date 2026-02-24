from __future__ import annotations

import getpass
import asyncio
import os
import time
import base64
from dataclasses import dataclass
from json import dumps, loads

from loguru import logger
from redis.asyncio import Redis
from kubernetes_asyncio import client, config


@dataclass
class TenantID:
    value: str

    def __str__(self) -> str:
        return self.value

    def __eq__(self, other: object) -> bool:
        if isinstance(other, TenantID):
            return self.value == other.value
        if isinstance(other, str):
            return self.value == other
        return NotImplemented

    def __hash__(self) -> int:
        return hash(self.value)

    @classmethod
    def from_str(cls, value: str) -> "TenantID":
        if not value or not value.strip():
            raise ValueError("TenantID cannot be empty")
        return cls(value.strip())

    def deploy_name(self, model_name: str) -> str:
        return f"llm-{self.value}-{model_name.replace('_', '-')}"

    def image_path(self, harbor_url: str, model_name: str) -> str:
        clean_url = harbor_url.split("://")[-1].rstrip("/")
        return f"{clean_url}/{self.value}/{model_name}:latest-gpu"


_CPU_DEFAULT_RESOURCES = {
    "requests": {
        "cpu": "500m",
        "memory": "512Mi",
    }
}


class LLMDeployer:
    def __init__(self, namespace: str = "lab-01"):
        self.namespace = namespace
        self.core_v1 = None
        self.apps_v1 = None
        self._pf_task = None
        self._pf_proc = None

    async def initialize(self):
        await config.load_kube_config()
        self.core_v1 = client.CoreV1Api()
        self.apps_v1 = client.AppsV1Api()
        logger.info("K8s async client initialized.")

    async def close(self):
        if self._pf_task:
            self._pf_task.cancel()
        if self._pf_proc and self._pf_proc.returncode is None:
            self._pf_proc.terminate()
        if self.core_v1 and self.core_v1.api_client:
            await self.core_v1.api_client.close()
        if self.apps_v1 and self.apps_v1.api_client:
            await self.apps_v1.api_client.close()
        logger.info("K8s cleanup complete.")

    async def _wait_for_pod_ready(self, pod_name: str, timeout: int = 600):
        start_time = time.time()
        logger.info(f"Waiting for {pod_name} to load weights on GPU (Timeout: {timeout}s)...")
        while time.time() - start_time < timeout:
            try:
                pod = await self.core_v1.read_namespaced_pod(name=pod_name, namespace=self.namespace)
                if pod.status.container_statuses:
                    cs = pod.status.container_statuses[0]
                    if cs.restart_count > 0:
                        logger.error(f"❌ Pod {pod_name} is crashing (Restarts: {cs.restart_count})")
                        return False
                    if cs.ready:
                        logger.info(f"✅ LLM Engine {pod_name} is READY!")
                        return True
                    if cs.state.waiting:
                        if cs.state.waiting.reason in ["CrashLoopBackOff", "ErrImagePull", "ImagePullBackOff"]:
                            return False
            except: pass
            await asyncio.sleep(10)
        return False

    async def start_auto_port_forward(self, service_name: str, local_port: int, remote_port: int):
        async def _pf_loop():
            cmd = ["kubectl", "port-forward", f"svc/{service_name}", f"{local_port}:{remote_port}", "-n", self.namespace]
            while True:
                self._pf_proc = await asyncio.create_subprocess_exec(*cmd, stdout=asyncio.subprocess.DEVNULL, stderr=asyncio.subprocess.PIPE)
                await self._pf_proc.wait()
                await asyncio.sleep(2)
        self._pf_task = asyncio.create_task(_pf_loop())
        await asyncio.sleep(3)

    def _build_model_manifest(
        self,
        deploy_name: str,
        model_id: str,
        image: str,
        hw_type: str,
        resources: dict,
        extra_args: list,
        secret_name: str = None,
    ) -> dict:
        args = ["--model", model_id]
        limits = resources.get("limits", {})
        env = []

        if hw_type == "cpu":
            args.extend(["--device", "cpu", "--enforce-eager", "--max-model-len", "512", "--dtype", "float32"])
        elif hw_type == "cuda":
            env.append({"name": "VLLM_DEVICE", "value": "cuda"})
            args.extend([
                "--dtype", "half", 
                "--max-model-len", "1024",
                "--gpu-memory-utilization", "0.8",
                "--enforce-eager"
            ])
            limits["nvidia.com/gpu"] = limits.get("nvidia.com/gpu", "1")

        args.extend(extra_args)
        resources["limits"] = limits

        manifest = {
            "apiVersion": "v1",
            "kind": "Pod",
            "metadata": {"name": deploy_name, "labels": {"app": deploy_name}},
            "spec": {
                "containers": [
                    {
                        "name": "llm-engine",
                        "image": image,
                        "imagePullPolicy": "Always",
                        "env": env,
                        "args": args,
                        "resources": resources,
                        "ports": [{"containerPort": 8000}],
                        "volumeMounts": [{"name": "shm", "mountPath": "/dev/shm"}],
                        "readinessProbe": {
                            "httpGet": {"path": "/health", "port": 8000},
                            "initialDelaySeconds": 40,
                            "periodSeconds": 15
                        }
                    }
                ],
                "volumes": [{"name": "shm", "emptyDir": {"medium": "Memory"}}]
            },
        }
        if secret_name:
            manifest["spec"]["imagePullSecrets"] = [{"name": secret_name}]
        return manifest

    async def deploy_llm_model(
        self,
        deploy_name: str,
        model_id: str,
        image: str,
        hw_type: str,
        resources: dict = None,
        extra_args: list = None,
        secret_name: str = None,
    ) -> str:
        if not resources:
            resources = {"requests": {"cpu": "2", "memory": "4Gi"}}
        
        pod_manifest = self._build_model_manifest(deploy_name, model_id, image, hw_type, resources, extra_args or [], secret_name)

        try:
            await self.core_v1.delete_namespaced_pod(name=deploy_name, namespace=self.namespace, grace_period_seconds=0)
            await asyncio.sleep(5)
        except: pass

        await self.core_v1.create_namespaced_pod(namespace=self.namespace, body=pod_manifest)
        if not await self._wait_for_pod_ready(deploy_name):
            raise RuntimeError(f"Pod {deploy_name} failed.")

        service_manifest = {
            "apiVersion": "v1", "kind": "Service", "metadata": {"name": deploy_name},
            "spec": {"selector": {"app": deploy_name}, "ports": [{"port": 8000, "targetPort": 8000}]},
        }
        try: await self.core_v1.create_namespaced_service(namespace=self.namespace, body=service_manifest)
        except: pass

        return f"http://{deploy_name}.{self.namespace}.svc.cluster.local:8000"

    async def deploy_litellm(self, model_routing: list) -> bool:
        from yaml import dump
        from hashlib import md5
        litellm_config = {"model_list": []}
        for route in model_routing:
            litellm_config["model_list"].append({
                "model_name": route["model_name"],
                "litellm_params": {"model": f"openai/{route['model_name']}", "api_base": route["api_base"] + "/v1", "api_key": "sk-fake"}
            })
        config_yaml = dump(litellm_config)
        cm_manifest = {"apiVersion": "v1", "kind": "ConfigMap", "metadata": {"name": "litellm-config"}, "data": {"config.yaml": config_yaml}}
        try: await self.core_v1.patch_namespaced_config_map(name="litellm-config", namespace=self.namespace, body=cm_manifest)
        except: await self.core_v1.create_namespaced_config_map(namespace=self.namespace, body=cm_manifest)

        deploy_manifest = {
            "apiVersion": "apps/v1", "kind": "Deployment", "metadata": {"name": "litellm"},
            "spec": {
                "replicas": 1, "selector": {"matchLabels": {"app": "litellm"}},
                "template": {
                    "metadata": {"labels": {"app": "litellm"}, "annotations": {"config-hash": md5(config_yaml.encode()).hexdigest()[:8]}},
                    "spec": {
                        "containers": [{
                            "name": "litellm", "image": "ghcr.io/berriai/litellm:main-latest",
                            "args": ["--config", "/app/config.yaml"], "ports": [{"containerPort": 4000}],
                            "env": [{"name": "OPENAI_API_KEY", "value": "sk-fake"}],
                            "volumeMounts": [{"name": "config-volume", "mountPath": "/app/config.yaml", "subPath": "config.yaml"}],
                        }],
                        "volumes": [{"name": "config-volume", "configMap": {"name": "litellm-config"}}],
                    },
                },
            },
        }
        try: await self.apps_v1.patch_namespaced_deployment(name="litellm", namespace=self.namespace, body=deploy_manifest)
        except: await self.apps_v1.create_namespaced_deployment(namespace=self.namespace, body=deploy_manifest)
        
        svc_manifest = {"apiVersion": "v1", "kind": "Service", "metadata": {"name": "litellm"}, "spec": {"selector": {"app": "litellm"}, "ports": [{"port": 4000, "targetPort": 4000}]}}
        try: await self.core_v1.create_namespaced_service(namespace=self.namespace, body=svc_manifest)
        except: pass
        return True


class TenantOrchestrator(LLMDeployer):
    def __init__(self, harbor_url: str, tenant_user: str, redis_client: Redis = None, namespace: str = "lab-01", verify_ssl: bool = True):
        super().__init__(namespace)
        self.harbor_url = harbor_url
        self.tenant_user = tenant_user
        self.secret_name = f"harbor-auth-{self.tenant_user}"
        self.verify_ssl = verify_ssl
        self.redis = redis_client or Redis(host="localhost", port=6379, decode_responses=True)

    async def verify_and_create_harbor_secret(self, tenant_pass: str = None):
        tenant_pass = tenant_pass or os.getenv("HARBOR_PASS") or "Harbor12345"
        clean = self.harbor_url.split("://")[-1].rstrip("/")
        auths = {k: {"username": self.tenant_user, "password": tenant_pass, "auth": base64.b64encode(f"{self.tenant_user}:{tenant_pass}".encode()).decode()} 
                 for k in [clean, f"http://{clean}", f"https://{clean}"]}
        secret_data = {".dockerconfigjson": base64.b64encode(dumps({"auths": auths}).encode()).decode()}
        secret = client.V1Secret(metadata=client.V1ObjectMeta(name=self.secret_name), type="kubernetes.io/dockerconfigjson", data=secret_data)
        try: await self.core_v1.patch_namespaced_secret(name=self.secret_name, namespace=self.namespace, body=secret)
        except: await self.core_v1.create_namespaced_secret(namespace=self.namespace, body=secret)

    async def register_tenant(self, tenant_id: str, api_key: str, gpu_limit: int = 0, overwrite: bool = False):
        key = f"auth:{api_key}"
        await self.redis.set(key, dumps({"tenant_id": str(tenant_id), "gpu_limit": gpu_limit}))
        return True

    async def deploy_locked_llm(self, api_key: str, model_name: str, hw_type: str = "cuda") -> dict:
        user_data = await self.redis.get(f"auth:{api_key}")
        info = loads(user_data)
        tenant_id = info["tenant_id"]
        gpu_limit = info.get("gpu_limit", 0)

        image_path = TenantID(tenant_id).image_path(self.harbor_url, model_name)
        deploy_name = TenantID(tenant_id).deploy_name(model_name)
        
        resources = {"requests": {"cpu": "2", "memory": "4Gi"}}
        if hw_type == "cuda" and gpu_limit > 0:
            resources["limits"] = {"nvidia.com/gpu": str(gpu_limit)}

        try:
            endpoint = await self.deploy_llm_model(deploy_name, "/app/model", image_path, hw_type, resources=resources, secret_name=self.secret_name)
            return {"status": "success", "endpoint": endpoint}
        except Exception as e: return {"status": "error", "message": str(e)}


async def _probe_litellm(model_name: str):
    import httpx
    payload = {"model": model_name, "messages": [{"role": "user", "content": "ping"}], "max_tokens": 5}
    for attempt in range(1, 20):
        try:
            async with httpx.AsyncClient(timeout=30) as http:
                resp = await http.post("http://localhost:4000/v1/chat/completions", json=payload)
            if resp.status_code == 200:
                logger.info("✅ SUCCESS: LiteLLM is responding via Proxy!")
                return True
        except: pass
        await asyncio.sleep(10)
    return False


if __name__ == "__main__":
    async def run_tests():
        redis_client = Redis(host="localhost", port=6379, decode_responses=True)
        api_key = os.getenv("TEST_API_KEY", "sk-moero-test-123")
        harbor_url = os.getenv("HARBOR_URL", "http://192.168.254.254:8080")
        
        hw_type = "cuda" 
        model_name = "qwen-test"
        route_name = "qwen-moero-route"

        orchestrator = TenantOrchestrator(harbor_url, "admin", redis_client, "lab-01", False)
        await orchestrator.initialize()
        try:
            await orchestrator.register_tenant("lab-01", api_key, gpu_limit=1, overwrite=True)
            await orchestrator.verify_and_create_harbor_secret()
            
            logger.info(f"Initiating GPU model rollout...")
            res = await orchestrator.deploy_locked_llm(api_key, model_name, hw_type)
            
            if res["status"] == "success":
                await orchestrator.deploy_litellm([{"model_name": route_name, "api_base": res["endpoint"]}])
                await orchestrator.start_auto_port_forward("litellm", 4000, 4000)
                await _probe_litellm(route_name)
            else:
                logger.error(f"Deployment failed: {res['message']}")
        finally:
            await orchestrator.close()
            await redis_client.aclose()
    asyncio.run(run_tests())
