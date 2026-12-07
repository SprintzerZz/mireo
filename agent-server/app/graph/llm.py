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
)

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
) -> dict[str, Any]:
    """Recommend the safest Qwen4-35B-A3B-Tarkh-Mobile quant tier for an Android phone."""
    warnings: list[str] = []
    if "arm64" not in abi.lower() and "aarch64" not in abi.lower():
        warnings.append(f"当前架构 {abi} 非 ARM64，Tarkh 原生 ARM64 引擎不可用，请使用纯规则离线模式。")
    if not has_i8mm:
        warnings.append("CPU 未检测到 ARMv8.6 i8mm 指令集，推理速度将明显低于骁龙 8 Gen 2/3 旗舰。")

    recommended: LocalMobileModelProfile | None = None
    tier_grade = "unsupported"

    if total_ram_gb >= 15.0:
        tier_grade = "flagship_16gb"
        recommended = (
            LOCAL_MOBILE_MODEL_PROFILES[0]
            if available_storage_gb >= 24.0
            else LOCAL_MOBILE_MODEL_PROFILES[2]
        )
        if available_storage_gb < 24.0:
            warnings.append("可用存储不足 24 GB，已从 256E 自动降级推荐 128E Turbo。")
    elif total_ram_gb >= 11.0:
        tier_grade = "flagship_12gb"
        recommended = LOCAL_MOBILE_MODEL_PROFILES[2] if has_i8mm else LOCAL_MOBILE_MODEL_PROFILES[3]
        if available_storage_gb < 13.0:
            warnings.append("可用存储不足 13 GB，下载并运行 10~12 GB GGUF 模型前请先清理存储。")
    elif total_ram_gb >= 8.0:
        tier_grade = "tight_8gb"
        recommended = LOCAL_MOBILE_MODEL_PROFILES[3]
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

    target_256e = LOCAL_MOBILE_MODEL_PROFILES[0]
    can_run_256e = (
        total_ram_gb >= 15.0
        and available_storage_gb >= 23.0
        and ("arm64" in abi.lower() or "aarch64" in abi.lower())
    )

    return {
        "tier_grade": tier_grade,
        "can_run_qwen4_35b": tier_grade in ("flagship_16gb", "flagship_12gb"),
        "can_run_256e_q2_pv": can_run_256e,
        "default_target_model": target_256e.to_dict(),
        "recommended_profile": recommended.to_dict() if recommended else None,
        "recommended_addon": LOCAL_MOBILE_ADDONS[0] if recommended else None,
        "warnings": warnings,
        "tarkh_cli_command": cli_command,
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
