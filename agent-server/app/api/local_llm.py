from __future__ import annotations

import time
from typing import Any, Literal

import httpx
from fastapi import APIRouter, Depends, HTTPException, Query, Request, status
from pydantic import BaseModel, Field

from app.db.models import User
from app.graph.llm import (
    LOCAL_MOBILE_ADDONS,
    LOCAL_MOBILE_MODEL_PROFILES,
    is_loopback_url,
    plan_mobile_memory_budget,
    recommend_mobile_profile,
)
from app.security.auth import get_current_user

router = APIRouter(prefix="/api/v1/local-llm", tags=["local-offline-llm"])


class LocalLlmProbeRequest(BaseModel):
    base_url: str = Field(default="http://127.0.0.1:18099/v1", min_length=8, max_length=256)
    api_key: str = Field(default="tarkh-local", max_length=128)
    timeout_seconds: float = Field(default=6.0, ge=1.0, le=30.0)
    run_smoke_completion: bool = False
    model: str | None = Field(default=None, max_length=160)


class LocalLlmRuntimeSwitchRequest(BaseModel):
    provider: Literal["cloud", "local_tarkh", "local_llama"]
    local_base_url: str | None = Field(default=None, min_length=8, max_length=256)
    local_model: str | None = Field(default=None, min_length=1, max_length=160)
    local_timeout_seconds: float | None = Field(default=None, ge=5.0, le=300.0)


class MobileHardwareRecommendRequest(BaseModel):
    total_ram_gb: float = Field(..., ge=1.0, le=64.0)
    available_storage_gb: float = Field(default=32.0, ge=0.0, le=2048.0)
    abi: str = Field(default="arm64-v8a", max_length=32)
    has_i8mm: bool = True
    available_ram_gb: float | None = Field(default=None, ge=0.5, le=64.0)
    has_hexagon_npu: bool = False
    has_vulkan_gpu: bool = False


class MobileMemoryPlanRequest(BaseModel):
    available_ram_mib: int = Field(..., ge=512, le=65536)
    dense_weights_mib: int = Field(default=2200, ge=256, le=16384)
    accelerator_mode: Literal["cpu", "npu", "hybrid"] = "cpu"
    cache_cap_mib: int = Field(default=5120, ge=0, le=5120)


def _normalize_v1_base(url: str) -> str:
    clean = url.strip().rstrip("/")
    if not clean.endswith("/v1"):
        clean = f"{clean}/v1"
    return clean


def _enforce_loopback_policy(url: str, *, allow_non_loopback: bool) -> None:
    if not allow_non_loopback and not is_loopback_url(url):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=(
                "仅允许探测/绑定本机回环地址（127.0.0.1 / localhost / ::1），防止隐私数据外泄；"
                "若确需连接局域网主机，请在服务端显式配置 LOCAL_LLM_ALLOW_NON_LOOPBACK=true。"
            ),
        )


async def _probe_openai_endpoint(
    *,
    base_url: str,
    api_key: str,
    timeout_seconds: float,
    run_smoke_completion: bool = False,
    model: str | None = None,
    transport: httpx.AsyncBaseTransport | None = None,
) -> dict[str, Any]:
    v1_base = _normalize_v1_base(base_url)
    root_base = v1_base[:-3]
    headers = {"Authorization": f"Bearer {api_key or 'tarkh-local'}"}
    started = time.perf_counter()

    models: list[str] = []
    health_ok = False
    reachable = False
    server_state = "unknown"
    smoke_reply: str | None = None
    smoke_tok_per_sec: float | None = None
    error: str | None = None

    async with httpx.AsyncClient(
        timeout=timeout_seconds,
        transport=transport,
        trust_env=False,
        follow_redirects=False,
    ) as client:
        # Optional bmoe-server / Qwen4-Android-Stream `/api/info` check (`loading` | `ready` | `error`)
        try:
            info_resp = await client.get(f"{root_base}/api/info", headers=headers)
            if info_resp.status_code == 200:
                info_payload = info_resp.json()
                if isinstance(info_payload, dict) and info_payload.get("state"):
                    server_state = str(info_payload["state"])
                    if server_state == "loading":
                        reachable = True
                        health_ok = True
                    elif server_state == "error":
                        error = str(info_payload.get("error") or "模型加载失败")
        except Exception:
            pass

        if server_state != "error":
            try:
                resp = await client.get(f"{v1_base}/models", headers=headers)
                if resp.status_code == 200:
                    reachable = True
                    if server_state == "unknown":
                        server_state = "ready"
                    payload = resp.json()
                    raw_data = payload.get("data") if isinstance(payload, dict) else None
                    if isinstance(raw_data, list):
                        for item in raw_data:
                            if isinstance(item, dict) and item.get("id"):
                                models.append(str(item["id"]))
                else:
                    error = f"/v1/models 返回 HTTP {resp.status_code}"
            except Exception as exc:
                error = f"连接 {v1_base}/models 失败: {exc}"

        if not reachable and server_state != "error":
            try:
                h_resp = await client.get(f"{root_base}/health")
                if h_resp.status_code == 200:
                    reachable = True
                    health_ok = True
                    server_state = "ready"
                    error = None
            except Exception:
                pass
        elif reachable:
            health_ok = True

        if reachable and server_state == "ready" and run_smoke_completion:
            target_model = model or (models[0] if models else "local-model")
            t0 = time.perf_counter()
            try:
                c_resp = await client.post(
                    f"{v1_base}/chat/completions",
                    headers={**headers, "Content-Type": "application/json"},
                    json={
                        "model": target_model,
                        "messages": [{"role": "user", "content": "Reply with OK"}],
                        "max_tokens": 8,
                        "temperature": 0.0,
                        "stream": False,
                    },
                )
                elapsed = max(time.perf_counter() - t0, 1e-4)
                if c_resp.status_code == 200:
                    body = c_resp.json()
                    choices = body.get("choices") or []
                    if choices and isinstance(choices[0], dict):
                        msg = choices[0].get("message") or {}
                        smoke_reply = str(msg.get("content") or "").strip()
                    usage = body.get("usage") or {}
                    comp_tokens = int(usage.get("completion_tokens") or 0)
                    if comp_tokens > 0:
                        smoke_tok_per_sec = round(comp_tokens / elapsed, 2)
                else:
                    error = f"冒烟推理返回 HTTP {c_resp.status_code}"
            except Exception as exc:
                error = f"冒烟推理失败: {exc}"

    latency_ms = round((time.perf_counter() - started) * 1000.0, 1)
    return {
        "reachable": reachable,
        "health_ok": health_ok,
        "server_state": server_state,
        "air_gap_loopback": is_loopback_url(v1_base),
        "base_url": v1_base,
        "latency_ms": latency_ms,
        "models": models,
        "smoke_reply": smoke_reply,
        "smoke_tok_per_sec": smoke_tok_per_sec,
        "error": error,
    }


@router.get("/profiles")
async def list_mobile_profiles():
    """Return verified Qwen4-35B-A3B Tarkh-Mobile & Qwen4-Android-Stream profiles (default 256E-Q2-PV)."""
    return {
        "base_model": "Qwen/Qwen4-35B-A3B",
        "default_model_id": "Qwen4-35B-A3B-Tarkh-Mobile-256E-Q2-PV",
        "default_filename": "Qwen4-35B-A3B-Tarkh-Mobile-256E-Q2-PV.gguf",
        "runtime": "Tarkh v1.1.0 (quanta_core) / Qwen4-Android-Stream (BigMoeOnEdge + Hexagon HTP + Adreno Vulkan)",
        "default_loopback_url": "http://127.0.0.1:18099/v1",
        "streaming_engines": [
            {
                "id": "tarkh",
                "default_url": "http://127.0.0.1:18099/v1",
                "default_model": "Qwen4-35B-A3B-Tarkh-Mobile-256E-Q2-PV",
                "accelerators": ["cpu"],
            },
            {
                "id": "qwen4_stream",
                "default_url": "http://127.0.0.1:18766/v1",
                "default_model": "Qwen4-35B-A3B-UD-IQ2_M",
                "accelerators": ["cpu", "npu", "hybrid"],
            },
        ],
        "profiles": [p.to_dict() for p in LOCAL_MOBILE_MODEL_PROFILES],
        "addons": list(LOCAL_MOBILE_ADDONS),
    }


@router.post("/recommend")
async def recommend_profile(req: MobileHardwareRecommendRequest):
    """Recommend the safest on-device Qwen4-35B-A3B quant profile and dynamic memory plan for phone hardware."""
    return recommend_mobile_profile(
        total_ram_gb=req.total_ram_gb,
        available_storage_gb=req.available_storage_gb,
        abi=req.abi,
        has_i8mm=req.has_i8mm,
        available_ram_gb=req.available_ram_gb,
        has_hexagon_npu=req.has_hexagon_npu,
        has_vulkan_gpu=req.has_vulkan_gpu,
    )


@router.post("/memory-plan")
async def compute_mobile_memory_plan(req: MobileMemoryPlanRequest):
    """Compute real-time `/proc/meminfo` expert cache & ubatch plan matching Qwen4-Android-Stream."""
    return plan_mobile_memory_budget(
        available_ram_mib=req.available_ram_mib,
        dense_weights_mib=req.dense_weights_mib,
        accelerator_mode=req.accelerator_mode,
        cache_cap_mib=req.cache_cap_mib,
    )


@router.get("/status")
async def get_local_llm_status(
    request: Request,
    check_live: bool = Query(default=False),
    _: User = Depends(get_current_user),
):
    settings = request.app.state.settings
    result: dict[str, Any] = {
        "provider": settings.llm_provider,
        "is_local": settings.is_local_llm,
        "llm_enabled": settings.llm_enabled,
        "active_model": (
            settings.local_llm_model if settings.is_local_llm else settings.llm_primary_model
        ),
        "local_base_url": settings.local_llm_base_url,
        "air_gap_loopback_only": not settings.local_llm_allow_non_loopback,
        "local_base_is_loopback": is_loopback_url(settings.local_llm_base_url),
        "timeout_seconds": settings.effective_llm_timeout_seconds,
    }
    if check_live:
        transport = getattr(request.app.state, "local_llm_http_transport", None)
        result["live_probe"] = await _probe_openai_endpoint(
            base_url=settings.local_llm_base_url,
            api_key=settings.local_llm_api_key,
            timeout_seconds=min(settings.local_llm_timeout_seconds, 6.0),
            transport=transport,
        )
    return result


@router.post("/probe")
async def probe_local_llm(
    req: LocalLlmProbeRequest,
    request: Request,
    _: User = Depends(get_current_user),
):
    settings = request.app.state.settings
    _enforce_loopback_policy(
        req.base_url,
        allow_non_loopback=settings.local_llm_allow_non_loopback,
    )
    transport = getattr(request.app.state, "local_llm_http_transport", None)
    return await _probe_openai_endpoint(
        base_url=req.base_url,
        api_key=req.api_key,
        timeout_seconds=req.timeout_seconds,
        run_smoke_completion=req.run_smoke_completion,
        model=req.model,
        transport=transport,
    )


@router.put("/runtime")
async def switch_llm_runtime(
    req: LocalLlmRuntimeSwitchRequest,
    request: Request,
    _: User = Depends(get_current_user),
):
    """Hot-switch agent-server between cloud API and local Tarkh USB-C / loopback inference."""
    settings = request.app.state.settings

    target_url = (
        _normalize_v1_base(req.local_base_url)
        if req.local_base_url
        else settings.local_llm_base_url
    )
    if req.provider in ("local_tarkh", "local_llama"):
        _enforce_loopback_policy(
            target_url,
            allow_non_loopback=settings.local_llm_allow_non_loopback,
        )
        settings.local_llm_base_url = target_url
        if req.local_model:
            settings.local_llm_model = req.local_model.strip()
        if req.local_timeout_seconds is not None:
            settings.local_llm_timeout_seconds = req.local_timeout_seconds

    settings.llm_provider = req.provider
    return {
        "updated": True,
        "provider": settings.llm_provider,
        "is_local": settings.is_local_llm,
        "llm_enabled": settings.llm_enabled,
        "effective_base_url": settings.effective_llm_base_url,
        "active_model": (
            settings.local_llm_model if settings.is_local_llm else settings.llm_primary_model
        ),
        "air_gap_loopback_only": not settings.local_llm_allow_non_loopback,
    }
