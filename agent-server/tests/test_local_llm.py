from __future__ import annotations

import json
from pathlib import Path

import httpx
import pytest
from httpx import ASGITransport

from app.config import Settings
from app.graph.llm import (
    get_chat_model,
    is_loopback_url,
    plan_mobile_memory_budget,
    recommend_mobile_profile,
)
from app.main import create_app


def test_loopback_guard_and_keyless_local_chat_model():
    assert is_loopback_url("http://127.0.0.1:18099/v1") is True
    assert is_loopback_url("http://localhost:18099/v1") is True
    assert is_loopback_url("http://[::1]:18099/v1") is True

    assert is_loopback_url("https://api.openai.com/v1") is False
    assert is_loopback_url("http://192.168.1.50:18099/v1") is False
    assert is_loopback_url("http://user:pass@127.0.0.1:18099/v1") is False
    assert is_loopback_url("file:///etc/passwd") is False

    # Keyless local_tarkh enables LLM without cloud API key (defaults to 256E-Q2-PV)
    local_settings = Settings(
        llm_provider="local_tarkh",
        llm_api_key="",
        local_llm_base_url="http://127.0.0.1:18099/v1",
    )
    assert local_settings.is_local_llm is True
    assert local_settings.llm_enabled is True
    model = get_chat_model(local_settings)
    assert model is not None
    assert model.model_name == "Qwen4-35B-A3B-Tarkh-Mobile-256E-Q2-PV"

    # Non-loopback URL is blocked by default air-gap guard
    unsafe_settings = Settings(
        llm_provider="local_tarkh",
        local_llm_base_url="http://10.0.0.99:18099/v1",
        local_llm_allow_non_loopback=False,
    )
    with pytest.raises(ValueError, match="air-gap loopback guard"):
        get_chat_model(unsafe_settings)


def test_recommend_mobile_profile_tiers():
    rec_16 = recommend_mobile_profile(total_ram_gb=16.0, available_storage_gb=40.0, has_i8mm=True)
    assert rec_16["tier_grade"] == "flagship_16gb"
    assert rec_16["can_run_qwen4_35b"] is True
    assert rec_16["can_run_256e_q2_pv"] is True
    assert "256E" in rec_16["recommended_profile"]["filename"]
    assert rec_16["default_target_model"]["filename"] == "Qwen4-35B-A3B-Tarkh-Mobile-256E-Q2-PV.gguf"

    rec_12 = recommend_mobile_profile(total_ram_gb=12.0, available_storage_gb=25.0, has_i8mm=True)
    assert rec_12["tier_grade"] == "flagship_12gb"
    assert rec_12["can_run_qwen4_35b"] is True
    assert "128E-Turbo" in rec_12["recommended_profile"]["filename"]
    assert "--dflash2 qwen4-dflash2-q4.pack" in rec_12["tarkh_cli_command"]

    rec_8 = recommend_mobile_profile(total_ram_gb=8.0, available_storage_gb=20.0, has_i8mm=False)
    assert rec_8["tier_grade"] == "tight_8gb"
    assert rec_8["can_run_qwen4_35b"] is False
    assert len(rec_8["warnings"]) >= 2

    # Dynamic MoE expert cache planning (Qwen4-Android-Stream formula)
    plan_hybrid = plan_mobile_memory_budget(
        available_ram_mib=11264,
        dense_weights_mib=2200,
        accelerator_mode="hybrid",
    )
    assert plan_hybrid["can_fit_safely"] is True
    assert plan_hybrid["expert_cache_mib"] == 5120
    assert plan_hybrid["ubatch"] == 64
    assert plan_hybrid["two_wave_io"] is True
    assert "--hybrid" in plan_hybrid["qwen4_stream_cli_command"]

    plan_tight = plan_mobile_memory_budget(
        available_ram_mib=5600,
        dense_weights_mib=2200,
        accelerator_mode="cpu",
    )
    assert plan_tight["can_fit_safely"] is True
    assert plan_tight["uses_shared_slots"] is True
    assert plan_tight["expert_cache_mib"] == 0
    assert plan_tight["ubatch"] == 16


@pytest.mark.asyncio
async def test_local_llm_api_endpoints_and_runtime_switch(tmp_path: Path):
    db_file = tmp_path / "local_llm_test.db"
    settings = Settings(
        database_url=f"sqlite+aiosqlite:///{db_file.as_posix()}",
        scheduler_enabled=False,
        llm_provider="cloud",
        llm_api_key="",
        local_llm_base_url="http://127.0.0.1:18099/v1",
        local_llm_allow_non_loopback=False,
    )
    app = create_app(settings_override=settings)

    def _mock_tarkh_handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/v1/models"):
            return httpx.Response(
                200,
                json={
                    "object": "list",
                    "data": [
                        {"id": "Qwen4-35B-A3B-Tarkh-Mobile-256E-Q2-PV"},
                    ],
                },
            )
        if request.url.path.endswith("/v1/chat/completions"):
            return httpx.Response(
                200,
                json={
                    "choices": [{"message": {"role": "assistant", "content": "OK"}}],
                    "usage": {"completion_tokens": 4},
                },
            )
        return httpx.Response(404, text=json.dumps({"detail": "not found"}))

    async with app.router.lifespan_context(app):
        app.state.local_llm_http_transport = httpx.MockTransport(_mock_tarkh_handler)
        transport = ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            # 1. Public profiles, recommendation & dynamic memory-plan endpoints
            prof_resp = await client.get("/api/v1/local-llm/profiles")
            assert prof_resp.status_code == 200
            prof_data = prof_resp.json()
            assert prof_data["base_model"] == "Qwen/Qwen4-35B-A3B"
            assert prof_data["default_model_id"] == "Qwen4-35B-A3B-Tarkh-Mobile-256E-Q2-PV"
            assert prof_data["default_filename"] == "Qwen4-35B-A3B-Tarkh-Mobile-256E-Q2-PV.gguf"
            assert len(prof_data["profiles"]) == 5
            assert any(p["id"] == "qwen4_35b_ud_iq2_m_stream" for p in prof_data["profiles"])
            assert len(prof_data["streaming_engines"]) == 2

            rec_resp = await client.post(
                "/api/v1/local-llm/recommend",
                json={
                    "total_ram_gb": 12.0,
                    "available_storage_gb": 20.0,
                    "has_i8mm": True,
                    "has_hexagon_npu": True,
                    "has_vulkan_gpu": True,
                },
            )
            assert rec_resp.status_code == 200
            assert rec_resp.json()["can_run_qwen4_35b"] is True
            assert rec_resp.json()["recommended_accelerator"] == "hybrid"

            mem_resp = await client.post(
                "/api/v1/local-llm/memory-plan",
                json={
                    "available_ram_mib": 10240,
                    "dense_weights_mib": 2200,
                    "accelerator_mode": "npu",
                },
            )
            assert mem_resp.status_code == 200
            mem_data = mem_resp.json()
            assert mem_data["can_fit_safely"] is True
            assert mem_data["expert_cache_mib"] == 5120
            assert mem_data["ubatch"] == 64
            assert mem_data["two_wave_io"] is True

            # 2. Authenticate to use status / probe / runtime switch
            login_resp = await client.post(
                "/api/v1/auth/dev-login",
                json={"phone": "13900001111", "nickname": "离线测试员"},
            )
            assert login_resp.status_code == 200
            token = login_resp.json()["access_token"]
            headers = {"Authorization": f"Bearer {token}"}

            # 3. Probe loopback Tarkh endpoint (with smoke completion)
            probe_resp = await client.post(
                "/api/v1/local-llm/probe",
                headers=headers,
                json={
                    "base_url": "http://127.0.0.1:18099/v1",
                    "run_smoke_completion": True,
                },
            )
            assert probe_resp.status_code == 200
            probe_data = probe_resp.json()
            assert probe_data["reachable"] is True
            assert probe_data["air_gap_loopback"] is True
            assert probe_data["models"] == ["Qwen4-35B-A3B-Tarkh-Mobile-256E-Q2-PV"]
            assert probe_data["smoke_reply"] == "OK"
            assert probe_data["smoke_tok_per_sec"] is not None

            # 4. Air-gap guard blocks external host probe
            blocked_resp = await client.post(
                "/api/v1/local-llm/probe",
                headers=headers,
                json={"base_url": "https://evil.example.com/v1"},
            )
            assert blocked_resp.status_code == 400

            # 5. Hot-switch runtime to local_tarkh & verify /health + /status
            sw_resp = await client.put(
                "/api/v1/local-llm/runtime",
                headers=headers,
                json={
                    "provider": "local_tarkh",
                    "local_base_url": "http://127.0.0.1:18099",
                    "local_model": "Qwen4-35B-A3B-Tarkh-Mobile-256E-Q2-PV",
                },
            )
            assert sw_resp.status_code == 200
            sw_data = sw_resp.json()
            assert sw_data["is_local"] is True
            assert sw_data["llm_enabled"] is True
            assert sw_data["effective_base_url"] == "http://127.0.0.1:18099/v1"

            health_resp = await client.get("/health")
            assert health_resp.status_code == 200
            h = health_resp.json()
            assert h["llm_enabled"] is True
            assert h["llm"]["provider"] == "local_tarkh"
            assert h["llm"]["is_local"] is True

            status_resp = await client.get(
                "/api/v1/local-llm/status?check_live=true",
                headers=headers,
            )
            assert status_resp.status_code == 200
            st = status_resp.json()
            assert st["provider"] == "local_tarkh"
            assert st["live_probe"]["reachable"] is True

            # 6. Hot-switch rejects non-loopback URL
            bad_sw = await client.put(
                "/api/v1/local-llm/runtime",
                headers=headers,
                json={
                    "provider": "local_tarkh",
                    "local_base_url": "http://8.8.8.8:18099/v1",
                },
            )
            assert bad_sw.status_code == 400
