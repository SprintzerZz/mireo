package com.mireo.offline

import android.app.ActivityManager
import android.content.Context
import android.content.pm.PackageManager
import android.os.Build
import java.io.File
import kotlin.math.min

/**
 * Dynamic Android memory & hardware accelerator planner inspired by `Qwen4-Android-Stream/engine.cpp`.
 *
 * Reads live `/proc/meminfo` (`MemAvailable`) instead of static total RAM so expert caching
 * adapts to real-time system memory pressure and avoids triggering Android LMK kills.
 */
internal object MobileMemoryPlanner {
    private const val RESERVE_SYSTEM_AND_KV_MIB = 2304L
    private const val ROW_WINDOW_MIB = 64L
    private const val GPU_PLE_RESERVE_MIB = 64L
    private const val EXPERT_CACHE_MIN_MIB = 1500L
    private const val EXPERT_CACHE_MAX_MIB = 5120L
    private const val EXPERT_CACHE_STEP_MIB = 128L

    data class LiveMemInfo(
        val memTotalMib: Long,
        val memAvailableMib: Long,
        val swapTotalMib: Long,
        val swapFreeMib: Long,
        val source: String,
    )

    data class AcceleratorCapabilities(
        val socManufacturer: String,
        val socModel: String,
        val hasVulkan: Boolean,
        val hasHexagonCdsprpc: Boolean,
        val adrenoGpuModel: String,
    )

    fun readLiveMemInfo(context: Context): LiveMemInfo {
        var totalKib = -1L
        var availKib = -1L
        var swapTotalKib = 0L
        var swapFreeKib = 0L
        try {
            val file = File("/proc/meminfo")
            if (file.exists() && file.canRead()) {
                file.forEachLine { line ->
                    val parts = line.trim().split(Regex("\\s+"))
                    if (parts.size >= 2) {
                        val value = parts[1].toLongOrNull() ?: return@forEachLine
                        when (parts[0]) {
                            "MemTotal:" -> totalKib = value
                            "MemAvailable:" -> availKib = value
                            "SwapTotal:" -> swapTotalKib = value
                            "SwapFree:" -> swapFreeKib = value
                        }
                    }
                }
            }
        } catch (_: Exception) {
        }
        if (totalKib > 0 && availKib > 0) {
            return LiveMemInfo(
                memTotalMib = totalKib / 1024L,
                memAvailableMib = availKib / 1024L,
                swapTotalMib = swapTotalKib / 1024L,
                swapFreeMib = swapFreeKib / 1024L,
                source = "/proc/meminfo",
            )
        }
        val am = context.getSystemService(Context.ACTIVITY_SERVICE) as? ActivityManager
        val info = ActivityManager.MemoryInfo()
        am?.getMemoryInfo(info)
        return LiveMemInfo(
            memTotalMib = info.totalMem / (1024L * 1024L),
            memAvailableMib = info.availMem / (1024L * 1024L),
            swapTotalMib = 0L,
            swapFreeMib = 0L,
            source = "ActivityManager",
        )
    }

    fun detectAccelerators(context: Context): AcceleratorCapabilities {
        val socManuf = if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.S) {
            Build.SOC_MANUFACTURER ?: ""
        } else {
            ""
        }
        val socModel = if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.S) {
            Build.SOC_MODEL ?: Build.HARDWARE ?: ""
        } else {
            Build.HARDWARE ?: ""
        }
        val pm = context.packageManager
        val hasVulkan = pm.hasSystemFeature(PackageManager.FEATURE_VULKAN_HARDWARE_LEVEL) ||
            pm.hasSystemFeature(PackageManager.FEATURE_VULKAN_HARDWARE_VERSION)

        val cdsprpcCandidates = listOf(
            "/vendor/lib64/libcdsprpc.so",
            "/system/vendor/lib64/libcdsprpc.so",
            "/odm/lib64/libcdsprpc.so",
        )
        val hasCdsprpc = cdsprpcCandidates.any { File(it).exists() } ||
            socManuf.contains("qualcomm", ignoreCase = true) ||
            socManuf.contains("qti", ignoreCase = true) ||
            socModel.startsWith("SM", ignoreCase = true) ||
            socModel.contains("qcom", ignoreCase = true)

        var adrenoModel = ""
        try {
            val kgsl = File("/sys/class/kgsl/kgsl-3d0/gpu_model")
            if (kgsl.exists() && kgsl.canRead()) {
                adrenoModel = kgsl.readText().trim()
            }
        } catch (_: Exception) {
        }
        if (adrenoModel.isEmpty() && hasCdsprpc && hasVulkan) {
            adrenoModel = "Qualcomm Adreno (Vulkan)"
        }

        return AcceleratorCapabilities(
            socManufacturer = socManuf,
            socModel = socModel,
            hasVulkan = hasVulkan,
            hasHexagonCdsprpc = hasCdsprpc,
            adrenoGpuModel = adrenoModel,
        )
    }

    /**
     * Computes dynamic expert cache & batch plan matching `Qwen4-Android-Stream/engine.cpp`.
     */
    fun plan(
        context: Context,
        modelPath: String?,
        acceleratorMode: String,
        cacheCapMib: Int,
        fallbackDenseMib: Long = 2200L,
    ): Map<String, Any?> {
        val mem = readLiveMemInfo(context)
        val accel = detectAccelerators(context)
        val mode = acceleratorMode.lowercase()
        val isHybrid = mode == "hybrid"
        val isWide = isHybrid || mode == "npu"

        var denseMib = fallbackDenseMib
        var expertMib = 0L
        var rowTableMib = 0L
        var sourceLabel = "profile_estimate"
        var architecture = ""
        var splitCount = 1
        var shardPairReady = true

        if (!modelPath.isNullOrBlank()) {
            val file = File(modelPath)
            if (file.isFile && file.canRead() && file.name.lowercase().endsWith(".gguf")) {
                val summary = GgufMetadataInspector.inspect(file)
                if (summary.magicValid && summary.denseBytes > 0) {
                    denseMib = (summary.denseBytes + (1L shl 20) - 1L) / (1L shl 20)
                    expertMib = summary.expertBytes / (1L shl 20)
                    rowTableMib = summary.rowTableBytes / (1L shl 20)
                    architecture = summary.architecture
                    splitCount = summary.splitCount
                    sourceLabel = "gguf_header"

                    if (summary.splitCount == 2) {
                        val peer = GgufMetadataInspector.findCompanionShard(file)
                        shardPairReady = peer != null
                        if (peer != null) {
                            val peerSummary = GgufMetadataInspector.inspect(peer)
                            denseMib += peerSummary.denseBytes / (1L shl 20)
                            expertMib += peerSummary.expertBytes / (1L shl 20)
                            rowTableMib += peerSummary.rowTableBytes / (1L shl 20)
                        }
                    }
                }
            }
        }

        val gpuReserve = if (isHybrid) GPU_PLE_RESERVE_MIB else 0L
        val spareMib = mem.memAvailableMib - denseMib - RESERVE_SYSTEM_AND_KV_MIB - ROW_WINDOW_MIB - gpuReserve
        val clampedCap = cacheCapMib.toLong().coerceIn(0L, EXPERT_CACHE_MAX_MIB)
        val rawCache = if (spareMib < EXPERT_CACHE_MIN_MIB) {
            0L
        } else {
            min((spareMib / EXPERT_CACHE_STEP_MIB) * EXPERT_CACHE_STEP_MIB, clampedCap)
        }
        val effectiveCache = if (rawCache < EXPERT_CACHE_MIN_MIB) 0L else rawCache
        val ubatch = if (isWide) 64 else 16
        val twoWaveIo = isWide && effectiveCache > 0L
        val canFitSafely = spareMib >= 0L

        val strategyLabel = when {
            !canFitSafely -> "可用内存不足（建议释放后台应用或切回纯规则模式）"
            effectiveCache == 0L -> "共享专家槽位模式（0 MiB 专家缓存 · 优先防 LMK OOM）"
            isHybrid -> "Adreno GPU PLE + Hexagon NPU 宽批（${effectiveCache} MiB 专家缓存 · ubatch=64 · two-wave）"
            isWide -> "Hexagon NPU 输出投影宽批（${effectiveCache} MiB 专家缓存 · ubatch=64 · two-wave）"
            else -> "CPU 流式 MoE 专家缓存（${effectiveCache} MiB 缓存 · 64 MiB 行窗口 · ubatch=16）"
        }

        return mapOf(
            "mem_source" to mem.source,
            "mem_total_mib" to mem.memTotalMib,
            "mem_available_mib" to mem.memAvailableMib,
            "swap_free_mib" to mem.swapFreeMib,
            "dense_mib" to denseMib,
            "routed_expert_mib" to expertMib,
            "row_table_mib" to rowTableMib,
            "reserve_mib" to RESERVE_SYSTEM_AND_KV_MIB,
            "row_window_mib" to ROW_WINDOW_MIB,
            "gpu_reserve_mib" to gpuReserve,
            "spare_mib" to spareMib,
            "expert_cache_mib" to effectiveCache,
            "ubatch" to ubatch,
            "two_wave_io" to twoWaveIo,
            "can_fit_safely" to canFitSafely,
            "uses_shared_slots" to (effectiveCache == 0L),
            "accelerator_mode" to mode,
            "has_hexagon_cdsprpc" to accel.hasHexagonCdsprpc,
            "has_vulkan" to accel.hasVulkan,
            "adreno_gpu_model" to accel.adrenoGpuModel,
            "weight_source" to sourceLabel,
            "architecture" to architecture,
            "split_count" to splitCount,
            "shard_pair_ready" to shardPairReady,
            "strategy_label" to strategyLabel,
        )
    }
}
