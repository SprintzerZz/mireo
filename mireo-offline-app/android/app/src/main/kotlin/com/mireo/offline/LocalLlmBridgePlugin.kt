package com.mireo.offline

import android.app.Activity
import android.app.ActivityManager
import android.content.Context
import android.content.Intent
import android.os.Build
import android.os.Environment
import android.os.Handler
import android.os.Looper
import android.os.StatFs
import android.view.WindowManager
import io.flutter.embedding.engine.FlutterEngine
import io.flutter.plugin.common.EventChannel
import io.flutter.plugin.common.MethodChannel
import java.io.BufferedReader
import java.io.File
import java.io.InputStream
import java.io.InputStreamReader
import java.lang.ref.WeakReference
import java.nio.charset.StandardCharsets
import java.nio.file.Files
import java.nio.file.StandardCopyOption
import java.util.UUID
import java.util.concurrent.CountDownLatch
import java.util.concurrent.TimeUnit
import java.util.regex.Pattern
import kotlin.concurrent.thread

/**
 * Native Android bridge for pure-offline on-device LLM inference:
 * - Tarkh v1.1.0 (`quanta_core` / `llama-server`, default `256E-Q2-PV`)
 * - Qwen4-Android-Stream (`libqwen4-launcher.so` CPU & isolated `:inference` `libqwen4-service.so`
 *   for Hexagon HTP NPU output projection + Adreno Vulkan PLE hybrid mode)
 * - Live `/proc/meminfo` dynamic MoE expert cache planning (`MobileMemoryPlanner`)
 * - SAF multi-shard GGUF import with streaming SHA-256 verification (`SafModelImporter`)
 * - Keep-screen-on during inference/import & automatic background RAM reclamation
 *
 * Channels:
 * - MethodChannel('com.mireo.offline/llm')
 * - EventChannel('com.mireo.offline/llm_events')
 */
object LocalLlmBridgePlugin {
    private const val METHOD_CHANNEL = "com.mireo.offline/llm"
    private const val EVENT_CHANNEL = "com.mireo.offline/llm_events"
    private val mainHandler = Handler(Looper.getMainLooper())
    private val listeningPattern =
        Pattern.compile("^bmoe-server .+ listening on http://127\\.0\\.0\\.1:(\\d+)/?$")

    @Volatile
    private var activityRef: WeakReference<Activity>? = null

    @Volatile
    private var eventSink: EventChannel.EventSink? = null

    private val runtimeLock = Any()

    @Volatile
    private var runtimeProcess: Process? = null

    @Volatile
    private var npuConnection: NpuServiceConnection? = null

    @Volatile
    private var runtimePort: Int = 18099

    @Volatile
    private var runtimeApiKey: String = ""

    @Volatile
    private var runtimeEngineFamily: String = ""

    @Volatile
    private var runtimeAcceleratorMode: String = "cpu"

    @Volatile
    private var runtimeGpuConfirmed: Boolean = false

    @Volatile
    private var runtimeModelPath: String? = null

    @Volatile
    private var runtimeDflash2Path: String? = null

    @Volatile
    private var runtimeMmprojPath: String? = null

    @Volatile
    private var runtimeStartedAtMs: Long? = null

    @Volatile
    private var runtimeLastLog: String = ""

    @Volatile
    private var releaseOnBackground: Boolean = true

    @Volatile
    private var keepScreenOnInference: Boolean = false

    @Volatile
    private var keepScreenOnImport: Boolean = false

    @Volatile
    private var pendingImportResult: MethodChannel.Result? = null

    @Volatile
    private var pendingVerifyKnownSha256: Boolean = true

    fun attachActivity(activity: Activity) {
        activityRef = WeakReference(activity)
        applyKeepScreenOnFlag()
    }

    fun detachActivity(activity: Activity) {
        if (activityRef?.get() === activity) {
            activityRef = null
        }
    }

    fun onHostBackgrounded() {
        if (!releaseOnBackground) return
        val wasRunning = synchronized(runtimeLock) {
            val active = isRuntimeAliveLocked()
            if (active) {
                stopLocalRuntimeLocked()
            }
            active
        }
        if (wasRunning) {
            emitEvent(
                "runtime_background_released",
                mapOf("message" to "App 切入后台，已自动释放端侧推理进程与大内存"),
            )
        }
    }

    fun handleActivityResult(
        context: Context,
        requestCode: Int,
        resultCode: Int,
        data: Intent?,
    ): Boolean {
        if (requestCode != SafModelImporter.REQUEST_CODE_IMPORT_MODELS) return false
        val pending = pendingImportResult
        pendingImportResult = null
        if (pending == null) return true

        if (resultCode != Activity.RESULT_OK || data == null) {
            pending.success(mapOf("ok" to false, "cancelled" to true, "message" to "已取消选择文件"))
            return true
        }
        val uris = SafModelImporter.extractUris(data)
        if (uris.isEmpty()) {
            pending.success(mapOf("ok" to false, "cancelled" to true, "message" to "未选择任何文件"))
            return true
        }

        keepScreenOnImport = true
        applyKeepScreenOnFlag()
        SafModelImporter.importUrisAsync(
            context = context,
            uris = uris,
            verifyKnownSha256 = pendingVerifyKnownSha256,
            emitEvent = { type, payload -> emitEvent(type, payload) },
            onComplete = { outcome ->
                keepScreenOnImport = false
                applyKeepScreenOnFlag()
                mainHandler.post { pending.success(outcome) }
            },
        )
        return true
    }

    fun register(context: Context, flutterEngine: FlutterEngine) {
        EventChannel(flutterEngine.dartExecutor.binaryMessenger, EVENT_CHANNEL)
            .setStreamHandler(object : EventChannel.StreamHandler {
                override fun onListen(arguments: Any?, events: EventChannel.EventSink?) {
                    eventSink = events
                }

                override fun onCancel(arguments: Any?) {
                    eventSink = null
                }
            })

        MethodChannel(flutterEngine.dartExecutor.binaryMessenger, METHOD_CHANNEL)
            .setMethodCallHandler { call, result ->
                val args = (call.arguments as? Map<*, *>) ?: emptyMap<String, Any>()
                when (call.method) {
                    "getHardwareProfile" -> result.success(collectHardwareProfile(context))
                    "getModelsDirectory" -> result.success(getModelsDirectories(context))
                    "scanLocalModels" -> {
                        val extraDirs = (args["extra_dirs"] as? List<*>)
                            ?.mapNotNull { it?.toString()?.trim()?.takeIf { s -> s.isNotEmpty() } }
                            ?: emptyList()
                        thread(name = "mireo-model-scan", isDaemon = true) {
                            val list = scanLocalModels(context, extraDirs)
                            mainHandler.post { result.success(list) }
                        }
                    }
                    "inspectModelFile" -> {
                        val path = args["path"]?.toString()?.trim().orEmpty()
                        thread(name = "mireo-model-inspect", isDaemon = true) {
                            val info = inspectSingleFile(path)
                            mainHandler.post { result.success(info) }
                        }
                    }
                    "planMemoryBudget" -> {
                        val modelPath = args["model_path"]?.toString()?.trim()
                        val accel = args["accelerator_mode"]?.toString()?.trim().orEmpty().ifEmpty { "cpu" }
                        val cacheCap = (args["cache_cap_mib"] as? Number)?.toInt() ?: 5120
                        val fallbackDense = (args["fallback_dense_mib"] as? Number)?.toLong() ?: 2200L
                        thread(name = "mireo-mem-plan", isDaemon = true) {
                            val plan = MobileMemoryPlanner.plan(
                                context = context,
                                modelPath = modelPath,
                                acceleratorMode = accel,
                                cacheCapMib = cacheCap,
                                fallbackDenseMib = fallbackDense,
                            )
                            mainHandler.post { result.success(plan) }
                        }
                    }
                    "importModelFiles" -> {
                        val activity = activityRef?.get()
                        if (activity == null || activity.isFinishing) {
                            result.success(mapOf("ok" to false, "message" to "当前界面未就绪，无法打开系统文件选择器"))
                            return@setMethodCallHandler
                        }
                        if (pendingImportResult != null || SafModelImporter.isImporting()) {
                            result.success(mapOf("ok" to false, "message" to "已有模型导入任务正在进行"))
                            return@setMethodCallHandler
                        }
                        pendingVerifyKnownSha256 = args["verify_known_sha256"] != false
                        pendingImportResult = result
                        if (!SafModelImporter.launchPicker(activity)) {
                            pendingImportResult = null
                            result.success(mapOf("ok" to false, "message" to "无法启动系统文件选择器"))
                        }
                    }
                    "cancelModelImport" -> {
                        SafModelImporter.cancel()
                        result.success(mapOf("ok" to true))
                    }
                    "setKeepScreenOn" -> {
                        keepScreenOnInference = args["enabled"] == true
                        applyKeepScreenOnFlag()
                        result.success(mapOf("ok" to true, "enabled" to keepScreenOnInference))
                    }
                    "setBackgroundReleasePolicy" -> {
                        releaseOnBackground = args["release_on_background"] != false
                        result.success(mapOf("ok" to true, "release_on_background" to releaseOnBackground))
                    }
                    "getRuntimeStatus" -> result.success(collectRuntimeStatus(context))
                    "startLocalRuntime" -> {
                        val modelPath = args["model_path"]?.toString()?.trim().orEmpty()
                        val dflash2Path = args["dflash2_path"]?.toString()?.trim().orEmpty()
                        val mmprojPath = args["mmproj_path"]?.toString()?.trim().orEmpty()
                        val port = (args["port"] as? Number)?.toInt() ?: 18099
                        val threads = (args["threads"] as? Number)?.toInt() ?: 6
                        val repackInplace = args["repack_inplace"] == true
                        val engineFamily = args["engine_family"]?.toString()?.trim().orEmpty().ifEmpty { "auto" }
                        val acceleratorMode = args["accelerator_mode"]?.toString()?.trim().orEmpty().ifEmpty { "cpu" }
                        val cacheCapMib = (args["cache_cap_mib"] as? Number)?.toInt() ?: 5120
                        val useEphemeralPort = args["use_ephemeral_port"] != false
                        val autoFallbackCpu = args["auto_fallback_cpu"] != false

                        thread(name = "mireo-runtime-start", isDaemon = true) {
                            val outcome = startLocalRuntime(
                                context = context,
                                modelPath = modelPath,
                                dflash2Path = dflash2Path.ifEmpty { null },
                                mmprojPath = mmprojPath.ifEmpty { null },
                                port = port,
                                threads = threads,
                                repackInplace = repackInplace,
                                engineFamily = engineFamily,
                                acceleratorMode = acceleratorMode,
                                cacheCapMib = cacheCapMib,
                                useEphemeralPort = useEphemeralPort,
                                autoFallbackCpu = autoFallbackCpu,
                            )
                            mainHandler.post { result.success(outcome) }
                        }
                    }
                    "stopLocalRuntime" -> result.success(stopLocalRuntime())
                    "launchTarkhApp" -> result.success(launchTarkhApp(context))
                    "exportWikiVault" -> {
                        val vaultName = args["vault_name"]?.toString()?.trim()?.ifEmpty { "MireoVault" } ?: "MireoVault"
                        val rawFiles = args["files"] as? Map<*, *> ?: emptyMap<Any, Any>()
                        result.success(exportWikiVault(context, vaultName, rawFiles))
                    }
                    else -> result.notImplemented()
                }
            }
    }

    private fun applyKeepScreenOnFlag() {
        val keep = keepScreenOnInference || keepScreenOnImport
        mainHandler.post {
            val activity = activityRef?.get() ?: return@post
            if (activity.isFinishing || activity.isDestroyed) return@post
            if (keep) {
                activity.window.addFlags(WindowManager.LayoutParams.FLAG_KEEP_SCREEN_ON)
            } else {
                activity.window.clearFlags(WindowManager.LayoutParams.FLAG_KEEP_SCREEN_ON)
            }
        }
    }

    private fun emitEvent(type: String, data: Map<String, Any?>) {
        val sink = eventSink ?: return
        val payload = HashMap<String, Any?>()
        payload["type"] = type
        payload["timestamp_ms"] = System.currentTimeMillis()
        payload.putAll(data)
        mainHandler.post { sink.success(payload) }
    }

    private data class BundledBinaries(
        val tarkhOrLlama: File?,
        val qwen4Launcher: File?,
        val qwen4ServiceLib: File?,
        val qwen4HtpHostLib: File?,
        val dspAssetNames: List<String>,
    ) {
        val hasQwen4Cpu: Boolean get() = qwen4Launcher != null
        val hasQwen4Npu: Boolean
            get() = qwen4ServiceLib != null && qwen4HtpHostLib != null && dspAssetNames.isNotEmpty()
        val anyInstalled: Boolean get() = tarkhOrLlama != null || hasQwen4Cpu || hasQwen4Npu
        val primaryPath: String?
            get() = tarkhOrLlama?.absolutePath ?: qwen4Launcher?.absolutePath ?: qwen4ServiceLib?.absolutePath
    }

    private fun detectBundledBinaries(context: Context): BundledBinaries {
        val nativeDir = File(context.applicationInfo.nativeLibraryDir)
        val tarkhCandidates = listOf(
            File(nativeDir, "libquanta_core.so"),
            File(nativeDir, "libllama_server.so"),
            File(context.filesDir, "bin/quanta_core"),
            File(context.filesDir, "bin/llama-server"),
        )
        val tarkh = tarkhCandidates.firstOrNull { it.exists() && it.isFile && it.canExecute() }

        val q4LauncherCandidates = listOf(
            File(nativeDir, "libqwen4-launcher.so"),
            File(context.filesDir, "bin/qwen4-stream"),
        )
        val q4Launcher = q4LauncherCandidates.firstOrNull { it.exists() && it.isFile && it.canExecute() }

        val q4Service = File(nativeDir, "libqwen4-service.so").takeIf { it.exists() && it.isFile }
        val q4HtpHost = File(nativeDir, "libqwen4-htp-host.so").takeIf { it.exists() && it.isFile }
        val dspAssets = try {
            context.assets.list("dsp")?.filter { it.endsWith(".so") } ?: emptyList()
        } catch (_: Exception) {
            emptyList()
        }

        return BundledBinaries(
            tarkhOrLlama = tarkh,
            qwen4Launcher = q4Launcher,
            qwen4ServiceLib = q4Service,
            qwen4HtpHostLib = q4HtpHost,
            dspAssetNames = dspAssets,
        )
    }

    private fun ensureModelsDir(context: Context): File {
        val dir = File(context.filesDir, "models")
        if (!dir.exists()) dir.mkdirs()
        return dir
    }

    private fun ensureExternalModelsDir(context: Context): File? {
        val ext = context.getExternalFilesDir("models") ?: return null
        if (!ext.exists()) ext.mkdirs()
        return ext
    }

    private fun ensureEngineStateDir(context: Context): File {
        val dir = File(context.noBackupFilesDir, "engine")
        if (!dir.exists()) dir.mkdirs()
        return dir
    }

    private fun getModelsDirectories(context: Context): Map<String, Any?> {
        val internalDir = ensureModelsDir(context)
        val externalDir = ensureExternalModelsDir(context)
        val tarkhShared = File(Environment.getExternalStorageDirectory(), "Tarkh/models")
        return mapOf(
            "internal_models_dir" to internalDir.absolutePath,
            "external_app_models_dir" to externalDir?.absolutePath,
            "tarkh_shared_dir" to tarkhShared.absolutePath,
            "tarkh_shared_readable" to (tarkhShared.exists() && tarkhShared.canRead()),
            "runtime_bin_dir" to File(context.filesDir, "bin").absolutePath,
        )
    }

    private fun parseCpuFeatures(): Set<String> {
        val features = HashSet<String>()
        try {
            val file = File("/proc/cpuinfo")
            if (file.exists() && file.canRead()) {
                file.forEachLine { line ->
                    if (line.startsWith("Features", ignoreCase = true)) {
                        val parts = line.substringAfter(":", "").trim().split(Regex("\\s+"))
                        for (p in parts) {
                            if (p.isNotBlank()) features.add(p.lowercase())
                        }
                    }
                }
            }
        } catch (_: Exception) {
        }
        return features
    }

    private fun collectHardwareProfile(context: Context): Map<String, Any?> {
        val am = context.getSystemService(Context.ACTIVITY_SERVICE) as? ActivityManager
        val memInfo = ActivityManager.MemoryInfo()
        am?.getMemoryInfo(memInfo)

        val liveMem = MobileMemoryPlanner.readLiveMemInfo(context)
        val accel = MobileMemoryPlanner.detectAccelerators(context)
        val totalRamGb = if (liveMem.memTotalMib > 0) {
            liveMem.memTotalMib / 1024.0
        } else {
            memInfo.totalMem / (1024.0 * 1024.0 * 1024.0)
        }
        val availRamGb = if (liveMem.memAvailableMib > 0) {
            liveMem.memAvailableMib / 1024.0
        } else {
            memInfo.availMem / (1024.0 * 1024.0 * 1024.0)
        }

        val statFs = StatFs(context.filesDir.absolutePath)
        val availStorageGb = statFs.availableBytes / (1024.0 * 1024.0 * 1024.0)
        val totalStorageGb = statFs.totalBytes / (1024.0 * 1024.0 * 1024.0)

        val abis = Build.SUPPORTED_ABIS?.toList() ?: emptyList()
        val primaryAbi = abis.firstOrNull() ?: "unknown"
        val cpuFeatures = parseCpuFeatures()
        val hasI8mm = cpuFeatures.contains("i8mm")
        val hasDotProd = cpuFeatures.contains("asimddp") || cpuFeatures.contains("dotprod")
        val hasFp16 = cpuFeatures.contains("fphp") || cpuFeatures.contains("asimdhp")
        val binaries = detectBundledBinaries(context)

        return mapOf(
            "platform" to "android",
            "manufacturer" to (Build.MANUFACTURER ?: ""),
            "device_model" to (Build.MODEL ?: ""),
            "sdk_int" to Build.VERSION.SDK_INT,
            "abi" to primaryAbi,
            "supported_abis" to abis,
            "cpu_cores" to Runtime.getRuntime().availableProcessors(),
            "has_i8mm" to hasI8mm,
            "has_dotprod" to hasDotProd,
            "has_fp16" to hasFp16,
            "total_ram_gb" to Math.round(totalRamGb * 100.0) / 100.0,
            "available_ram_gb" to Math.round(availRamGb * 100.0) / 100.0,
            "mem_total_mib" to liveMem.memTotalMib,
            "mem_available_mib" to liveMem.memAvailableMib,
            "swap_free_mib" to liveMem.swapFreeMib,
            "mem_source" to liveMem.source,
            "low_memory" to memInfo.lowMemory,
            "available_storage_gb" to Math.round(availStorageGb * 100.0) / 100.0,
            "total_storage_gb" to Math.round(totalStorageGb * 100.0) / 100.0,
            "soc_manufacturer" to accel.socManufacturer,
            "soc_model" to accel.socModel,
            "has_vulkan" to accel.hasVulkan,
            "has_hexagon_cdsprpc" to accel.hasHexagonCdsprpc,
            "adreno_gpu_model" to accel.adrenoGpuModel,
            "runtime_binary_installed" to binaries.anyInstalled,
            "runtime_binary_path" to binaries.primaryPath,
            "tarkh_binary_installed" to (binaries.tarkhOrLlama != null),
            "qwen4_stream_cpu_installed" to binaries.hasQwen4Cpu,
            "qwen4_stream_npu_installed" to binaries.hasQwen4Npu,
            "dsp_assets_count" to binaries.dspAssetNames.size,
            "models_dirs" to getModelsDirectories(context),
        )
    }

    private fun classifyModelRole(name: String): String {
        val lower = name.lowercase()
        return when {
            lower.endsWith(".pack") || lower.contains("dflash") -> "dflash2_pack"
            lower.contains("mmproj") -> "vision_mmproj"
            lower.startsWith("mtp-") || lower.contains("-mtp-") -> "mtp_draft"
            lower.endsWith("-00002-of-00002.gguf") -> "ple_shard"
            else -> "base_model"
        }
    }

    private fun inspectSingleFile(path: String): Map<String, Any?> {
        if (path.isBlank()) {
            return mapOf("exists" to false, "error" to "EMPTY_PATH")
        }
        val file = File(path)
        if (!file.exists() || !file.isFile) {
            return mapOf("exists" to false, "path" to path, "error" to "FILE_NOT_FOUND")
        }
        val name = file.name
        val lower = name.lowercase()
        val isGguf = lower.endsWith(".gguf")
        val summary = if (isGguf) {
            GgufMetadataInspector.inspect(file)
        } else {
            GgufMetadataInspector.GgufSummary(magicValid = file.length() > 0)
        }
        val isTarget256E = lower.contains("256e-q2-pv")
        val isUdIq2M = lower.contains("ud-iq2_m")
        val companion = if (isGguf) GgufMetadataInspector.findCompanionShard(file) else null
        val shardPairReady = if (summary.splitCount == 2 || lower.contains("-of-00002.gguf")) {
            companion != null
        } else {
            true
        }
        return mapOf(
            "exists" to true,
            "readable" to file.canRead(),
            "name" to name,
            "path" to file.absolutePath,
            "size_bytes" to file.length(),
            "role" to classifyModelRole(name),
            "is_target_256e" to isTarget256E,
            "is_ud_iq2_m" to isUdIq2M,
            "gguf_magic_valid" to summary.magicValid,
            "gguf_version" to summary.version,
            "architecture" to summary.architecture,
            "tokenizer_pre" to summary.tokenizerPre,
            "split_no" to summary.splitNo,
            "split_count" to summary.splitCount,
            "shard_pair_ready" to shardPairReady,
            "companion_shard_path" to companion?.absolutePath,
            "block_count" to summary.blockCount,
            "expert_count" to summary.expertCount,
            "expert_used_count" to summary.expertUsedCount,
            "dense_bytes" to summary.denseBytes,
            "expert_bytes" to summary.expertBytes,
            "row_table_bytes" to summary.rowTableBytes,
            "has_ple_tensor" to summary.hasPleTensor,
            "truncated" to summary.truncated,
            "last_modified_ms" to file.lastModified(),
        )
    }

    private fun scanLocalModels(context: Context, extraDirs: List<String>): List<Map<String, Any?>> {
        val dirs = LinkedHashSet<File>()
        ensureExternalModelsDir(context)?.let { dirs.add(it) }
        dirs.add(ensureModelsDir(context))
        // Legacy external app models directory path (getExternalFilesDir(null)/models)
        context.getExternalFilesDir(null)?.let { dirs.add(File(it, "models")) }
        dirs.add(File(Environment.getExternalStorageDirectory(), "Tarkh/models"))
        dirs.add(File(Environment.getExternalStorageDirectory(), "Download"))
        for (raw in extraDirs) {
            dirs.add(File(raw))
        }

        val seen = HashSet<String>()
        val results = ArrayList<Map<String, Any?>>()
        for (dir in dirs) {
            if (!dir.exists() || !dir.isDirectory || !dir.canRead()) continue
            val files = dir.listFiles() ?: continue
            for (f in files) {
                if (!f.isFile || !f.canRead()) continue
                val lower = f.name.lowercase()
                if (!lower.endsWith(".gguf") && !lower.endsWith(".pack")) continue
                val canonical = try {
                    f.canonicalPath
                } catch (_: Exception) {
                    f.absolutePath
                }
                if (!seen.add(canonical)) continue
                results.add(inspectSingleFile(f.absolutePath))
            }
        }
        results.sortWith(
            compareByDescending<Map<String, Any?>> { it["is_target_256e"] == true }
                .thenByDescending { it["is_ud_iq2_m"] == true && it["role"] == "base_model" }
                .thenByDescending { (it["size_bytes"] as? Number)?.toLong() ?: 0L },
        )
        return results
    }

    private fun isRuntimeAliveLocked(): Boolean {
        val conn = npuConnection
        if (conn != null && conn.isAlive()) return true
        val proc = runtimeProcess
        return try {
            proc != null && proc.isAlive
        } catch (_: Exception) {
            false
        }
    }

    private fun collectRuntimeStatus(context: Context): Map<String, Any?> {
        val binaries = detectBundledBinaries(context)
        val alive = synchronized(runtimeLock) { isRuntimeAliveLocked() }
        return mapOf(
            "running" to alive,
            "port" to runtimePort,
            "endpoint" to "http://127.0.0.1:$runtimePort/v1",
            "api_key" to runtimeApiKey,
            "engine_family" to runtimeEngineFamily,
            "accelerator_mode" to runtimeAcceleratorMode,
            "gpu_confirmed" to runtimeGpuConfirmed,
            "model_path" to runtimeModelPath,
            "dflash2_path" to runtimeDflash2Path,
            "mmproj_path" to runtimeMmprojPath,
            "started_at_ms" to runtimeStartedAtMs,
            "last_log" to runtimeLastLog,
            "release_on_background" to releaseOnBackground,
            "binary_installed" to binaries.anyInstalled,
            "binary_path" to binaries.primaryPath,
            "tarkh_binary_installed" to (binaries.tarkhOrLlama != null),
            "qwen4_stream_cpu_installed" to binaries.hasQwen4Cpu,
            "qwen4_stream_npu_installed" to binaries.hasQwen4Npu,
        )
    }

    private fun prepareDspAssets(context: Context, stateDir: File): File {
        val dspDir = File(stateDir, "dsp")
        if (!dspDir.exists()) dspDir.mkdirs()
        val list = context.assets.list("dsp") ?: emptyArray()
        for (name in list) {
            context.assets.open("dsp/$name").use { input ->
                Files.copy(
                    input,
                    File(dspDir, name).toPath(),
                    StandardCopyOption.REPLACE_EXISTING,
                )
            }
        }
        return dspDir
    }

    private fun startLocalRuntime(
        context: Context,
        modelPath: String,
        dflash2Path: String?,
        mmprojPath: String?,
        port: Int,
        threads: Int,
        repackInplace: Boolean,
        engineFamily: String,
        acceleratorMode: String,
        cacheCapMib: Int,
        useEphemeralPort: Boolean,
        autoFallbackCpu: Boolean,
    ): Map<String, Any?> {
        if (!useEphemeralPort && port !in 1024..65535) {
            return mapOf("ok" to false, "code" to "INVALID_PORT", "message" to "端口需在 1024-65535 之间")
        }
        val binaries = detectBundledBinaries(context)
        if (!binaries.anyInstalled) {
            return mapOf(
                "ok" to false,
                "code" to "BINARY_NOT_BUNDLED",
                "message" to "当前 APK 未内嵌推理二进制（quanta_core 或 qwen4-stream）。请启动本机 Tarkh / qwen4-stream 服务，或运行 scripts/sync-qwen4-stream-libs.ps1 后重新构建 APK。",
            )
        }

        val modelFile = File(modelPath)
        if (!modelFile.exists() || !modelFile.isFile || !modelFile.canRead()) {
            return mapOf("ok" to false, "code" to "MODEL_NOT_FOUND", "message" to "模型文件不存在或无读取权限：$modelPath")
        }
        if (modelFile.name.lowercase().endsWith(".gguf") && !GgufMetadataInspector.isValidMagic(modelFile)) {
            return mapOf("ok" to false, "code" to "INVALID_GGUF", "message" to "文件头校验失败，不是有效的 GGUF 模型文件")
        }

        val normAccel = when (acceleratorMode.lowercase()) {
            "npu", "hybrid" -> acceleratorMode.lowercase()
            else -> "cpu"
        }
        val memoryPlan = MobileMemoryPlanner.plan(
            context = context,
            modelPath = modelFile.absolutePath,
            acceleratorMode = normAccel,
            cacheCapMib = cacheCapMib,
        )
        if (memoryPlan["can_fit_safely"] == false) {
            return mapOf(
                "ok" to false,
                "code" to "INSUFFICIENT_MEMORY",
                "message" to "实时可用内存（${memoryPlan["mem_available_mib"]} MiB）不足以安全加载稠密权重与系统余量（2304 MiB），已阻止启动以防触发 Android LMK 杀进程。",
                "memory_plan" to memoryPlan,
            )
        }

        val wantQwen4Stream = when (engineFamily.lowercase()) {
            "qwen4_stream" -> true
            "tarkh" -> false
            else -> modelFile.name.endsWith("-00001-of-00002.gguf") ||
                (binaries.tarkhOrLlama == null && (binaries.hasQwen4Npu || binaries.hasQwen4Cpu))
        }

        if (wantQwen4Stream) {
            if (!modelFile.name.endsWith("-00001-of-00002.gguf")) {
                return mapOf(
                    "ok" to false,
                    "code" to "INVALID_SHARD_SELECTION",
                    "message" to "Qwen4-Android-Stream 需要选择双分片 GGUF 的第一分片（*-00001-of-00002.gguf），并确保第二分片位于同一目录。",
                )
            }
            if (GgufMetadataInspector.findCompanionShard(modelFile) == null) {
                return mapOf(
                    "ok" to false,
                    "code" to "MISSING_SECOND_SHARD",
                    "message" to "未在同一目录找到对应的第二分片（*-00002-of-00002.gguf），请先通过「导入 GGUF 分片」补齐。",
                )
            }
            return startQwen4StreamRuntime(
                context = context,
                binaries = binaries,
                modelFile = modelFile,
                requestedAccel = normAccel,
                cacheCapMib = cacheCapMib,
                autoFallbackCpu = autoFallbackCpu,
                memoryPlan = memoryPlan,
            )
        }

        val binary = binaries.tarkhOrLlama
            ?: return mapOf(
                "ok" to false,
                "code" to "TARKH_BINARY_NOT_FOUND",
                "message" to "未找到 quanta_core / llama-server 二进制；如需运行 Qwen4-Stream 双分片请切换为 Qwen4-Stream 引擎。",
            )

        return startTarkhOrLlamaRuntime(
            binary = binary,
            modelFile = modelFile,
            dflash2Path = dflash2Path,
            mmprojPath = mmprojPath,
            port = port,
            threads = threads,
            repackInplace = repackInplace,
            memoryPlan = memoryPlan,
        )
    }

    private fun startQwen4StreamRuntime(
        context: Context,
        binaries: BundledBinaries,
        modelFile: File,
        requestedAccel: String,
        cacheCapMib: Int,
        autoFallbackCpu: Boolean,
        memoryPlan: Map<String, Any?>,
    ): Map<String, Any?> {
        val stateDir = ensureEngineStateDir(context)
        val wantNpu = requestedAccel == "npu" || requestedAccel == "hybrid"

        if (wantNpu && binaries.hasQwen4Npu) {
            val npuOutcome = launchQwen4StreamOnce(
                context = context,
                binaries = binaries,
                stateDir = stateDir,
                modelFile = modelFile,
                accel = requestedAccel,
                cacheCapMib = cacheCapMib,
                memoryPlan = memoryPlan,
            )
            if (npuOutcome["ok"] == true || !autoFallbackCpu || !binaries.hasQwen4Cpu) {
                return npuOutcome
            }
            emitEvent(
                "runtime_fallback_cpu",
                mapOf(
                    "requested_accelerator" to requestedAccel,
                    "reason" to (npuOutcome["message"] ?: "HTP 初始化失败"),
                ),
            )
            val cpuOutcome = launchQwen4StreamOnce(
                context = context,
                binaries = binaries,
                stateDir = stateDir,
                modelFile = modelFile,
                accel = "cpu",
                cacheCapMib = cacheCapMib,
                memoryPlan = memoryPlan,
            )
            return if (cpuOutcome["ok"] == true) {
                cpuOutcome + mapOf(
                    "fallback_to_cpu" to true,
                    "fallback_reason" to npuOutcome["message"],
                )
            } else {
                cpuOutcome
            }
        }

        if (!binaries.hasQwen4Cpu) {
            return mapOf(
                "ok" to false,
                "code" to "QWEN4_BINARY_NOT_BUNDLED",
                "message" to "当前 APK 未打包 libqwen4-launcher.so / libqwen4-service.so，请先运行 scripts/sync-qwen4-stream-libs.ps1 同步预编译库后再构建 APK。",
            )
        }
        return launchQwen4StreamOnce(
            context = context,
            binaries = binaries,
            stateDir = stateDir,
            modelFile = modelFile,
            accel = "cpu",
            cacheCapMib = cacheCapMib,
            memoryPlan = memoryPlan,
        )
    }

    private fun launchQwen4StreamOnce(
        context: Context,
        binaries: BundledBinaries,
        stateDir: File,
        modelFile: File,
        accel: String,
        cacheCapMib: Int,
        memoryPlan: Map<String, Any?>,
    ): Map<String, Any?> {
        val useNpuService = (accel == "npu" || accel == "hybrid") && binaries.hasQwen4Npu
        val sessionKey = UUID.randomUUID().toString()
        val listeningLatch = CountDownLatch(1)
        var detectedPort = 0

        synchronized(runtimeLock) {
            stopLocalRuntimeLocked()
            File(stateDir, "key").writeText(sessionKey, StandardCharsets.UTF_8)

            runtimePort = 0
            runtimeApiKey = sessionKey
            runtimeEngineFamily = "qwen4_stream"
            runtimeAcceleratorMode = accel
            runtimeGpuConfirmed = false
            runtimeModelPath = modelFile.absolutePath
            runtimeDflash2Path = null
            runtimeMmprojPath = null
            runtimeLastLog = ""
            runtimeStartedAtMs = System.currentTimeMillis()

            try {
                val logStream: InputStream
                if (useNpuService) {
                    prepareDspAssets(context, stateDir)
                    val conn = NpuServiceConnection(context)
                    logStream = conn.start(
                        stateDir = stateDir.absolutePath,
                        modelPath = modelFile.absolutePath,
                        gpu = (accel == "hybrid"),
                        cacheCapMib = cacheCapMib.coerceIn(0, 5120),
                    )
                    npuConnection = conn
                } else {
                    val launcher = binaries.qwen4Launcher
                        ?: return mapOf("ok" to false, "code" to "LAUNCHER_MISSING", "message" to "缺少 libqwen4-launcher.so")
                    val nativeDir = context.applicationInfo.nativeLibraryDir
                    val pb = ProcessBuilder(launcher.absolutePath, "serve", modelFile.absolutePath)
                        .directory(stateDir)
                        .redirectErrorStream(true)
                    val env = pb.environment()
                    env["LD_LIBRARY_PATH"] = nativeDir
                    env["Q4_APP_STATE_DIR"] = stateDir.absolutePath
                    env["Q4_APP_PARENT_PID"] = android.os.Process.myPid().toString()
                    if (cacheCapMib in 0..5120) {
                        env["Q4_CACHE_CAP_MIB"] = cacheCapMib.toString()
                    }
                    val proc = pb.start()
                    runtimeProcess = proc
                    logStream = proc.inputStream
                }

                thread(name = "mireo-qwen4-stream-log", isDaemon = true) {
                    try {
                        BufferedReader(InputStreamReader(logStream, StandardCharsets.UTF_8)).use { reader ->
                            var line: String?
                            while (reader.readLine().also { line = it } != null) {
                                val text = line ?: continue
                                runtimeLastLog = if (text.length > 240) text.substring(0, 240) else text
                                val match = listeningPattern.matcher(text)
                                if (match.matches()) {
                                    val boundPort = match.group(1)?.toIntOrNull() ?: 0
                                    if (boundPort > 0) {
                                        detectedPort = boundPort
                                        runtimePort = boundPort
                                        listeningLatch.countDown()
                                        emitEvent(
                                            "runtime_listening",
                                            mapOf(
                                                "port" to boundPort,
                                                "endpoint" to "http://127.0.0.1:$boundPort/v1",
                                                "api_key" to sessionKey,
                                                "engine_family" to "qwen4_stream",
                                                "accelerator_mode" to accel,
                                            ),
                                        )
                                    }
                                }
                                if (text.startsWith("q4-gpu:")) {
                                    val confirmed = text.contains("completed PLE") ||
                                        (runtimeGpuConfirmed && !text.contains("CPU"))
                                    runtimeGpuConfirmed = confirmed
                                    emitEvent(
                                        "runtime_gpu_confirmed",
                                        mapOf("confirmed" to confirmed, "line" to text),
                                    )
                                }
                                emitEvent("runtime_log", mapOf("line" to text))
                            }
                        }
                    } catch (_: Exception) {
                    } finally {
                        listeningLatch.countDown()
                        val exitCode = try {
                            runtimeProcess?.waitFor() ?: 0
                        } catch (_: Exception) {
                            -1
                        }
                        emitEvent(
                            "runtime_exited",
                            mapOf("exit_code" to exitCode, "last_log" to runtimeLastLog),
                        )
                    }
                }
            } catch (e: Exception) {
                stopLocalRuntimeLocked()
                return mapOf(
                    "ok" to false,
                    "code" to "START_FAILED",
                    "message" to "启动 Qwen4-Stream（$accel）失败：${e.message}",
                )
            }
        }

        // Wait up to 8s off the UI thread for ephemeral `--port 0` bind announcement
        listeningLatch.await(8, TimeUnit.SECONDS)
        val alive = synchronized(runtimeLock) { isRuntimeAliveLocked() }
        if (!alive || detectedPort <= 0) {
            val detail = runtimeLastLog.ifBlank { "引擎在绑定回环端口前已退出" }
            synchronized(runtimeLock) { stopLocalRuntimeLocked() }
            return mapOf(
                "ok" to false,
                "code" to "STARTUP_EXITED",
                "message" to "引擎启动失败（$accel）：$detail",
            )
        }

        val endpoint = "http://127.0.0.1:$detectedPort/v1"
        emitEvent(
            "runtime_started",
            mapOf(
                "port" to detectedPort,
                "endpoint" to endpoint,
                "api_key" to sessionKey,
                "engine_family" to "qwen4_stream",
                "accelerator_mode" to accel,
                "model_path" to modelFile.absolutePath,
            ),
        )
        return mapOf(
            "ok" to true,
            "endpoint" to endpoint,
            "port" to detectedPort,
            "api_key" to sessionKey,
            "engine_family" to "qwen4_stream",
            "accelerator_mode" to accel,
            "model_path" to modelFile.absolutePath,
            "memory_plan" to memoryPlan,
        )
    }

    private fun startTarkhOrLlamaRuntime(
        binary: File,
        modelFile: File,
        dflash2Path: String?,
        mmprojPath: String?,
        port: Int,
        threads: Int,
        repackInplace: Boolean,
        memoryPlan: Map<String, Any?>,
    ): Map<String, Any?> {
        synchronized(runtimeLock) {
            stopLocalRuntimeLocked()

            if (repackInplace && binary.name.contains("quanta")) {
                try {
                    val repackProc = ProcessBuilder(
                        binary.absolutePath,
                        "--repack-q4-inplace",
                        modelFile.absolutePath,
                    ).redirectErrorStream(true).start()
                    repackProc.waitFor()
                } catch (e: Exception) {
                    emitEvent("runtime_log", mapOf("line" to "repack-q4-inplace skipped: ${e.message}"))
                }
            }

            val isQuanta = binary.name.contains("quanta")
            val sessionKey = if (isQuanta) "tarkh-local" else UUID.randomUUID().toString()
            val cmd = mutableListOf(
                binary.absolutePath,
                "--host", "127.0.0.1",
                "--port", port.toString(),
                "--model", modelFile.absolutePath,
                "--threads", threads.coerceIn(1, 12).toString(),
            )
            if (isQuanta) {
                cmd.addAll(listOf("--kv-k8v4", "--no-prefault", "--no-pack-dense"))
                if (!dflash2Path.isNullOrBlank() && File(dflash2Path).exists()) {
                    cmd.addAll(
                        listOf(
                            "--dflash2", dflash2Path,
                            "--draft-tap", "block-input",
                            "--spec-k", "4",
                            "--draft-conf", "0.45",
                            "--df2-vocab", "32768",
                            "--lookup-max-t", "24",
                            "--hot-head-tau", "2.5",
                        ),
                    )
                }
            } else {
                cmd.addAll(listOf("--api-key", sessionKey))
                if (!mmprojPath.isNullOrBlank() && File(mmprojPath).exists()) {
                    cmd.addAll(listOf("--mmproj", mmprojPath))
                }
            }

            return try {
                val proc = ProcessBuilder(cmd)
                    .redirectErrorStream(true)
                    .start()
                runtimeProcess = proc
                runtimePort = port
                runtimeApiKey = sessionKey
                runtimeEngineFamily = if (isQuanta) "tarkh" else "llama_server"
                runtimeAcceleratorMode = "cpu"
                runtimeGpuConfirmed = false
                runtimeModelPath = modelFile.absolutePath
                runtimeDflash2Path = dflash2Path
                runtimeMmprojPath = mmprojPath
                runtimeLastLog = ""
                runtimeStartedAtMs = System.currentTimeMillis()

                val endpoint = "http://127.0.0.1:$port/v1"
                emitEvent(
                    "runtime_started",
                    mapOf(
                        "port" to port,
                        "endpoint" to endpoint,
                        "api_key" to sessionKey,
                        "engine_family" to runtimeEngineFamily,
                        "accelerator_mode" to "cpu",
                        "model_path" to modelFile.absolutePath,
                    ),
                )

                thread(name = "mireo-local-llm-log", isDaemon = true) {
                    try {
                        BufferedReader(InputStreamReader(proc.inputStream, StandardCharsets.UTF_8)).use { reader ->
                            var line: String?
                            while (reader.readLine().also { line = it } != null) {
                                val text = line ?: continue
                                runtimeLastLog = if (text.length > 240) text.substring(0, 240) else text
                                emitEvent("runtime_log", mapOf("line" to text))
                            }
                        }
                    } catch (_: Exception) {
                    } finally {
                        val exitCode = try {
                            proc.waitFor()
                        } catch (_: Exception) {
                            -1
                        }
                        emitEvent(
                            "runtime_exited",
                            mapOf("exit_code" to exitCode, "last_log" to runtimeLastLog),
                        )
                    }
                }

                mapOf(
                    "ok" to true,
                    "endpoint" to endpoint,
                    "port" to port,
                    "api_key" to sessionKey,
                    "engine_family" to runtimeEngineFamily,
                    "accelerator_mode" to "cpu",
                    "model_path" to modelFile.absolutePath,
                    "memory_plan" to memoryPlan,
                )
            } catch (e: Exception) {
                mapOf("ok" to false, "code" to "START_FAILED", "message" to "启动本地推理进程失败：${e.message}")
            }
        }
    }

    private fun stopLocalRuntimeLocked() {
        val conn = npuConnection
        npuConnection = null
        if (conn != null) {
            conn.close()
            conn.awaitExit(2000L)
        }
        val proc = runtimeProcess
        runtimeProcess = null
        runtimeStartedAtMs = null
        runtimeGpuConfirmed = false
        if (proc != null) {
            try {
                proc.destroyForcibly()
                proc.waitFor(2, TimeUnit.SECONDS)
            } catch (_: Exception) {
            }
        }
    }

    private fun stopLocalRuntime(): Map<String, Any?> {
        synchronized(runtimeLock) {
            stopLocalRuntimeLocked()
        }
        emitEvent("runtime_stopped", emptyMap())
        return mapOf("ok" to true)
    }

    private fun exportWikiVault(
        context: Context,
        vaultName: String,
        rawFiles: Map<*, *>,
    ): Map<String, Any?> {
        val safeVault = vaultName.replace(Regex("[^a-zA-Z0-9_\\-]"), "_").ifEmpty { "MireoVault" }
        val parentBase = context.getExternalFilesDir(null) ?: context.filesDir
        val vaultDir = File(parentBase, safeVault)
        if (!vaultDir.exists()) {
            vaultDir.mkdirs()
        }
        val canonicalRoot = try {
            vaultDir.canonicalPath
        } catch (e: Exception) {
            return mapOf("ok" to false, "message" to "无法创建导出目录：${e.message}")
        }

        var written = 0
        for ((k, v) in rawFiles) {
            val relPath = k?.toString()?.trim()?.replace("\\", "/") ?: continue
            val content = v?.toString() ?: continue
            if (relPath.isEmpty() || relPath.startsWith("/") || relPath.contains("..")) {
                continue
            }
            val target = File(vaultDir, relPath)
            val canonicalTarget = try {
                target.canonicalPath
            } catch (_: Exception) {
                continue
            }
            if (!canonicalTarget.startsWith(canonicalRoot + File.separator)) {
                continue
            }
            target.parentFile?.mkdirs()
            target.writeText(content, Charsets.UTF_8)
            written += 1
        }
        return mapOf(
            "ok" to true,
            "vault_dir" to vaultDir.absolutePath,
            "files_written" to written,
        )
    }

    private fun launchTarkhApp(context: Context): Map<String, Any?> {
        val pm = context.packageManager
        val knownPackages = listOf(
            "com.rubentorney.tarkh",
            "com.tarkh.app",
            "com.tarkh.mobile",
            "com.quanta.tarkh",
        )
        for (pkg in knownPackages) {
            val intent = pm.getLaunchIntentForPackage(pkg)
            if (intent != null) {
                intent.addFlags(Intent.FLAG_ACTIVITY_NEW_TASK)
                context.startActivity(intent)
                return mapOf("launched" to true, "package_name" to pkg)
            }
        }
        return mapOf(
            "launched" to false,
            "message" to "未检测到已安装的 Tarkh App，请先从 github.com/RubenTorney/tarkh/releases 安装或启动本机 127.0.0.1:18099 服务。",
        )
    }
}
