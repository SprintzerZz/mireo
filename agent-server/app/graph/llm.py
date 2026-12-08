from __future__ import annotations

from dataclasses import asdict, dataclass
from typing import Any, Literal
from urllib.parse import urlparse

from langchain_openai import ChatOpenAI

from app.config import Settings

ModelTier = Literal["P0_PRIMARY", "P2_FAST"]

_LOOPBACK_HOSTS = frozenset({"127.0.0.1", "localhost", "::1"})


@dataclass(frozen=True, slots=True)
class LocalMobileModelProfile:
    id: str
    filename: str
    display_name: str
    total_size_gib: float
    active_ram_gib: float
    flash_ple_gib: float
    experts_active: int
    experts_total: int
    min_phone_ram_gb: int
    blind_ppl: float
    top1_acc_pct: float
    supports_dflash2: bool
    recommended_dflash2_pack: str
    notes: str

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


# Verified mobile profiles from RTorney/Qwen4-35B-A3B-Tarkh-Mobile-GGUF (Tarkh v1.1.0 Wave 9)
LOCAL_MOBILE_MODEL_PROFILES: tuple[LocalMobileModelProfile, ...] = (
    LocalMobileModelProfile(
        id="qwen4_35b_256e_q2_pv",
        filename="Qwen4-35B-A3B-Tarkh-Mobile-256E-Q2-PV.gguf",
        display_name="Qwen4-35B-A3B 256E (零剪枝旗舰版)",
        total_size_gib=21.63,
        active_ram_gib=10.90,
        flash_ple_gib=10.73,
        experts_active=256,
        experts_total=256,
        min_phone_ram_gb=16,
        blind_ppl=9.7126,
        top1_acc_pct=73.84,
        supports_dflash2=True,
        recommended_dflash2_pack="qwen4-dflash2-q4.pack",
        notes="16GB 旗舰安卓 / 12GB 显卡首选，保留全部 256 专家，质量最接近 BF16 原版（PPL 9.58）。",
    ),
    LocalMobileModelProfile(
        id="qwen4_35b_128e_q2_pv",
        filename="Qwen4-35B-A3B-Tarkh-Mobile-128E-Q2-PV.gguf",
        display_name="Qwen4-35B-A3B 128E (均衡质量版)",
        total_size_gib=11.92,
        active_ram_gib=6.54,
        flash_ple_gib=5.36,
        experts_active=128,
        experts_total=256,
        min_phone_ram_gb=12,
        blind_ppl=10.9138,
        top1_acc_pct=69.95,
        supports_dflash2=True,
        recommended_dflash2_pack="qwen4-dflash2-q4.pack",
        notes="12GB 旗舰安卓或 8GB 显卡均衡选择，PLE 闪存流式读取（0 MB RAM）。",
    ),
    LocalMobileModelProfile(
        id="qwen4_35b_128e_turbo_q4core",
        filename="Qwen4-35B-A3B-Tarkh-Mobile-128E-Turbo-Q4Core-Q2-PV.gguf",
        display_name="Qwen4-35B-A3B 128E Turbo (12GB 推荐均衡)",
        total_size_gib=11.16,
        active_ram_gib=5.80,
        flash_ple_gib=5.36,
        experts_active=128,
        experts_total=256,
        min_phone_ram_gb=12,
        blind_ppl=11.2531,
        top1_acc_pct=68.78,
        supports_dflash2=True,
        recommended_dflash2_pack="qwen4-dflash2-q4.pack",
        notes="比 128E-Q2 节省 740 MiB 内存，配合 DFlash2 212 MiB 投机解码包在 12GB 手机稳定零 Swap。",
    ),
    LocalMobileModelProfile(
        id="qwen4_35b_96e_turbo_q4core",
        filename="Qwen4-35B-A3B-Tarkh-Mobile-96E-Turbo-Q4Core-Q2-PV.gguf",
        display_name="Qwen4-35B-A3B 96E Turbo (12GB 极速零 Swap)",
        total_size_gib=10.10,
        active_ram_gib=4.74,
        flash_ple_gib=5.36,
        experts_active=96,
        experts_total=256,
        min_phone_ram_gb=12,
        blind_ppl=12.7770,
        top1_acc_pct=65.65,
        supports_dflash2=True,
        recommended_dflash2_pack="qwen4-dflash2-q4.pack",
        notes="内存压力最低（约 4.74 GiB 活跃 RAM），骁龙 8 Gen 3 实测可达 ~20-28 tok/s，适合后台常驻与 USB-C 直连。",
    ),
    LocalMobileModelProfile(
        id="qwen4_35b_ud_iq2_m_stream",
        filename="Qwen4-35B-A3B-UD-IQ2_M-00001-of-00002.gguf",
        display_name="Qwen4-35B-A3B UD-IQ2_M 双分片异构流式版 (Qwen4-Android-Stream)",
        total_size_gib=24.79,
        active_ram_gib=8.29,
        flash_ple_gib=10.73,
        experts_active=256,
        experts_total=256,
        min_phone_ram_gb=16,
        blind_ppl=9.85,
        top1_acc_pct=73.20,
        supports_dflash2=False,
        recommended_dflash2_pack="",
        notes=(
            "Unsloth 双分片（分片2为 IQ4_NL PLE），配合 BigMoeOnEdge 支持动态专家缓存（降读 91%）、"
            "Hexagon HTP NPU 输出投影卸载与 Adreno Vulkan GPU PLE 混合加速（SM8850 峰值 RSS ~8.3 GiB）。"
        ),
    ),
)

_PROFILE_BY_ID: dict[str, LocalMobileModelProfile] = {
    p.id: p for p in LOCAL_MOBILE_MODEL_PROFILES
}

LOCAL_MOBILE_ADDONS: tuple[dict[str, Any], ...] = (
    {
        "id": "dflash2_q4_pack",
        "filename": "qwen4-dflash2-q4.pack",
        "size_mib": 212,
        "role": "speculative_drafter",
        "notes": "Wave 9 预打包 Q4PACK4R 投机解码器，0.00s 加载，HTTP 服务提速最高 2x 且 100% 无损。",
    },
    {
        "id": "mmproj_q8_0",
        "filename": "mmproj-Qwen4-35B-A3B-Q8_0.gguf",
        "size_mib": 586,
        "role": "vision_projector",
        "notes": "移动端视觉多模态投影层（仅在需要本地看图/合同拍照时加载，额外占用约 586 MiB RAM）。",
    },
)

MOBILE_RESERVE_SYSTEM_AND_KV_MIB = 2304
MOBILE_ROW_WINDOW_MIB = 64
MOBILE_GPU_PLE_RESERVE_MIB = 64
MOBILE_EXPERT_CACHE_MIN_MIB = 1500
MOBILE_EXPERT_CACHE_MAX_MIB = 5120
MOBILE_EXPERT_CACHE_STEP_MIB = 128


def plan_mobile_memory_budget(
    *,
    available_ram_mib: int,
    dense_weights_mib: int = 2200,
    accelerator_mode: Literal["cpu", "npu", "hybrid"] = "cpu",
    cache_cap_mib: int = MOBILE_EXPERT_CACHE_MAX_MIB,
) -> dict[str, Any]:
    """Compute dynamic MoE expert cache & prefill micro-batch plan matching Qwen4-Android-Stream/engine.cpp."""
    is_hybrid = accelerator_mode == "hybrid"
    is_wide = accelerator_mode in ("npu", "hybrid")
    gpu_reserve = MOBILE_GPU_PLE_RESERVE_MIB if is_hybrid else 0

    spare_mib = (
        int(available_ram_mib)
        - int(dense_weights_mib)
        - MOBILE_RESERVE_SYSTEM_AND_KV_MIB
        - MOBILE_ROW_WINDOW_MIB
        - gpu_reserve
    )
    clamped_cap = max(0, min(int(cache_cap_mib), MOBILE_EXPERT_CACHE_MAX_MIB))
    if spare_mib < MOBILE_EXPERT_CACHE_MIN_MIB:
        expert_cache_mib = 0
    else:
        floored = (spare_mib // MOBILE_EXPERT_CACHE_STEP_MIB) * MOBILE_EXPERT_CACHE_STEP_MIB
        expert_cache_mib = min(floored, clamped_cap)
        if expert_cache_mib < MOBILE_EXPERT_CACHE_MIN_MIB:
            expert_cache_mib = 0

    ubatch = 64 if is_wide else 16
    two_wave_io = is_wide and expert_cache_mib > 0
    can_fit_safely = spare_mib >= 0

    flag = ""
    if accelerator_mode == "npu":
        flag = " --npu-wide"
    elif accelerator_mode == "hybrid":
        flag = " --hybrid"

    return {
        "available_ram_mib": int(available_ram_mib),
        "dense_weights_mib": int(dense_weights_mib),
        "reserve_mib": MOBILE_RESERVE_SYSTEM_AND_KV_MIB,
        "row_window_mib": MOBILE_ROW_WINDOW_MIB,
        "gpu_reserve_mib": gpu_reserve,
        "spare_mib": spare_mib,
        "expert_cache_mib": expert_cache_mib,
        "ubatch": ubatch,
        "two_wave_io": two_wave_io,
        "can_fit_safely": can_fit_safely,
        "uses_shared_slots": expert_cache_mib == 0,
        "accelerator_mode": accelerator_mode,
        "qwen4_stream_cli_command": (
            f"./qwen4-stream serve Qwen4-35B-A3B-UD-IQ2_M-00001-of-00002.gguf{flag}"
        ),
    }


def is_loopback_url(raw_url: str) -> bool:
    """Return True only when URL targets a local loopback host with http/https and no embedded creds."""
    try:
        parsed = urlparse(raw_url.strip())
    except Exception:
        return False
    if parsed.scheme not in ("http", "https"):
        return False
    if parsed.username or parsed.password:
        return False
    host = (parsed.hostname or "").strip().lower()
    return host in _LOOPBACK_HOSTS


def recommend_mobile_profile(
    *,
    total_ram_gb: float,
    available_storage_gb: float = 32.0,
    abi: str = "arm64-v8a",
    has_i8mm: bool = True,
    available_ram_gb: float | None = None,
    has_hexagon_npu: bool = False,
    has_vulkan_gpu: bool = False,
) -> dict[str, Any]:
    """Recommend the safest Qwen4-35B-A3B quant tier and dynamic memory budget for an Android phone."""
    warnings: list[str] = []
    if "arm64" not in abi.lower() and "aarch64" not in abi.lower():
        warnings.append(f"当前架构 {abi} 非 ARM64，Tarkh / Qwen4-Stream 原生 ARM64 引擎不可用，请使用纯规则离线模式。")
    if not has_i8mm:
        warnings.append("CPU 未检测到 ARMv8.6 i8mm 指令集，推理速度将明显低于骁龙 8 Gen 2/3 旗舰。")

    p256 = _PROFILE_BY_ID["qwen4_35b_256e_q2_pv"]
    p128_turbo = _PROFILE_BY_ID["qwen4_35b_128e_turbo_q4core"]
    p96_turbo = _PROFILE_BY_ID["qwen4_35b_96e_turbo_q4core"]

    recommended: LocalMobileModelProfile | None = None
    tier_grade = "unsupported"

    if total_ram_gb >= 15.0:
        tier_grade = "flagship_16gb"
        recommended = p256 if available_storage_gb >= 24.0 else p128_turbo
        if available_storage_gb < 24.0:
            warnings.append("可用存储不足 24 GB，已从 256E 自动降级推荐 128E Turbo。")
    elif total_ram_gb >= 11.0:
        tier_grade = "flagship_12gb"
        recommended = p128_turbo if has_i8mm else p96_turbo
        if available_storage_gb < 13.0:
            warnings.append("可用存储不足 13 GB，下载并运行 10~12 GB GGUF 模型前请先清理存储。")
    elif total_ram_gb >= 8.0:
        tier_grade = "tight_8gb"
        recommended = p96_turbo
        warnings.append(
            "8GB 内存手机运行 Qwen4-35B 即使 96E 极速版也极易触发 Android LMK 杀后台，"
            "建议改用 1.5B~4B 小模型或开启 Mireo 纯本地规则模式。"
        )
    else:
        tier_grade = "unsupported"
        warnings.append("设备内存低于 8GB，不建议本机运行 35B 级 MoE 模型，请使用纯规则离线模式或连接局域网主机。")

    cli_command = ""
    if recommended is not None:
        cli_command = (
            "./quanta_core --host 127.0.0.1 --port 18099 "
            f"--model {recommended.filename} "
            f"--dflash2 {recommended.recommended_dflash2_pack} "
            "--draft-tap block-input --spec-k 4 --draft-conf 0.45 "
            "--df2-vocab 32768 --lookup-max-t 24 --hot-head-tau 2.5 "
            "--kv-k8v4 --no-prefault --no-pack-dense --threads 6"
        )

    recommended_accel: Literal["cpu", "npu", "hybrid"] = (
        "hybrid"
        if (has_hexagon_npu and has_vulkan_gpu)
        else ("npu" if has_hexagon_npu else "cpu")
    )
    est_avail_mib = int(
        round((available_ram_gb if available_ram_gb is not None else total_ram_gb * 0.65) * 1024)
    )
    memory_budget = plan_mobile_memory_budget(
        available_ram_mib=est_avail_mib,
        accelerator_mode=recommended_accel,
    )

    can_run_256e = (
        total_ram_gb >= 15.0
        and available_storage_gb >= 23.0
        and ("arm64" in abi.lower() or "aarch64" in abi.lower())
    )

    return {
        "tier_grade": tier_grade,
        "can_run_qwen4_35b": tier_grade in ("flagship_16gb", "flagship_12gb"),
        "can_run_256e_q2_pv": can_run_256e,
        "default_target_model": p256.to_dict(),
        "recommended_profile": recommended.to_dict() if recommended else None,
        "recommended_addon": LOCAL_MOBILE_ADDONS[0] if recommended else None,
        "recommended_accelerator": recommended_accel,
        "memory_budget_plan": memory_budget,
        "warnings": warnings,
        "tarkh_cli_command": cli_command,
        "qwen4_stream_cli_command": memory_budget["qwen4_stream_cli_command"],
    }


def get_chat_model(settings: Settings, tier: ModelTier = "P0_PRIMARY") -> ChatOpenAI | None:
    """Return configured OpenAI-compatible chat model (cloud or local Tarkh/llama.cpp loopback)."""
    if not settings.llm_enabled:
        return None

    if settings.is_local_llm:
        base_url = settings.effective_llm_base_url.strip()
        if not settings.local_llm_allow_non_loopback and not is_loopback_url(base_url):
            raise ValueError(
                f"Local offline LLM endpoint '{base_url}' rejected by air-gap loopback guard "
                "(only 127.0.0.1 / localhost / ::1 allowed unless LOCAL_LLM_ALLOW_NON_LOOPBACK=true)."
            )
        return ChatOpenAI(
            model=settings.local_llm_model,
            api_key=settings.effective_llm_api_key,
            base_url=base_url,
            timeout=settings.effective_llm_timeout_seconds,
            temperature=0.2,
        )

    model_name = settings.llm_primary_model if tier == "P0_PRIMARY" else settings.llm_fast_model
    return ChatOpenAI(
        model=model_name,
        api_key=settings.llm_api_key,
        base_url=settings.llm_base_url,
        timeout=settings.llm_timeout_seconds,
        temperature=0.2,
    )
