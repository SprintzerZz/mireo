package com.mireo.offline

import android.app.ActivityManager
import android.content.Context
import android.os.Build
import android.os.Environment
import android.os.Handler
import android.os.Looper
import android.os.StatFs
import io.flutter.embedding.engine.FlutterEngine
import io.flutter.plugin.common.EventChannel
import io.flutter.plugin.common.MethodChannel
import java.io.BufferedReader
import java.io.File
import java.io.FileInputStream
import java.io.InputStreamReader
import kotlin.concurrent.thread

/**
 * Native Android bridge for pure-offline on-device LLM inference (Tarkh quanta_core / llama-server).
 *
 * Channels:
 * - MethodChannel('com.mireo.offline/llm')
 * - EventChannel('com.mireo.offline/llm_events')
 */
object LocalLlmBridgePlugin {
    private const val METHOD_CHANNEL = "com.mireo.offline/llm"
    private const val EVENT_CHANNEL = "com.mireo.offline/llm_events"
    private val mainHandler = Handler(Looper.getMainLooper())

    @Volatile
    private var eventSink: EventChannel.EventSink? = null

    private val runtimeLock = Any()
    @Volatile
    private var runtimeProcess: Process? = null
    @Volatile
    private var runtimePort: Int = 18099
    @Volatile
    private var runtimeModelPath: String? = null
    @Volatile
    private var runtimeDflash2Path: String? = null
    @Volatile
    private var runtimeMmprojPath: String? = null
    @Volatile
    private var runtimeStartedAtMs: Long? = null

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
                        result.success(scanLocalModels(context, extraDirs))
                    }
                    "inspectModelFile" -> {
                        val path = args["path"]?.toString()?.trim().orEmpty()
                        result.success(inspectSingleFile(path))
                    }
                    "getRuntimeStatus" -> result.success(collectRuntimeStatus(context))
                    "startLocalRuntime" -> {
                        val modelPath = args["model_path"]?.toString()?.trim().orEmpty()
                        val dflash2Path = args["dflash2_path"]?.toString()?.trim().orEmpty()
                        val mmprojPath = args["mmproj_path"]?.toString()?.trim().orEmpty()
                        val port = (args["port"] as? Number)?.toInt() ?: 18099
                        val threads = (args["threads"] as? Number)?.toInt() ?: 6
                        val repackInplace = args["repack_inplace"] == true
                        result.success(
                            startLocalRuntime(
                                context = context,
                                modelPath = modelPath,
                                dflash2Path = dflash2Path.ifEmpty { null },
                                mmprojPath = mmprojPath.ifEmpty { null },
                                port = port,
                                threads = threads,
                                repackInplace = repackInplace,
                            )
                        )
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

    private fun emitEvent(type: String, data: Map<String, Any?>) {
        val sink = eventSink ?: return
        val payload = HashMap<String, Any?>()
        payload["type"] = type
        payload["timestamp_ms"] = System.currentTimeMillis()
        payload.putAll(data)
        mainHandler.post { sink.success(payload) }
    }

    private fun findRuntimeBinary(context: Context): File? {
        val candidates = listOf(
            File(context.applicationInfo.nativeLibraryDir, "libquanta_core.so"),
            File(context.applicationInfo.nativeLibraryDir, "libllama_server.so"),
            File(context.filesDir, "bin/quanta_core"),
            File(context.filesDir, "bin/llama-server"),
        )
        return candidates.firstOrNull { it.exists() && it.isFile && it.canExecute() }
    }

    private fun ensureModelsDir(context: Context): File {
        val dir = File(context.filesDir, "models")
        if (!dir.exists()) {
            dir.mkdirs()
        }
        return dir
    }

    private fun ensureExternalModelsDir(context: Context): File? {
        val ext = context.getExternalFilesDir(null) ?: return null
        val dir = File(ext, "models")
        if (!dir.exists()) {
            dir.mkdirs()
        }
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

        val totalRamBytes = memInfo.totalMem
        val availRamBytes = memInfo.availMem
        val totalRamGb = totalRamBytes / (1024.0 * 1024.0 * 1024.0)
        val availRamGb = availRamBytes / (1024.0 * 1024.0 * 1024.0)

        val statFs = StatFs(context.filesDir.absolutePath)
        val availStorageGb = statFs.availableBytes / (1024.0 * 1024.0 * 1024.0)
        val totalStorageGb = statFs.totalBytes / (1024.0 * 1024.0 * 1024.0)

        val abis = Build.SUPPORTED_ABIS?.toList() ?: emptyList()
        val primaryAbi = abis.firstOrNull() ?: "unknown"
        val cpuFeatures = parseCpuFeatures()
        val hasI8mm = cpuFeatures.contains("i8mm")
        val hasDotProd = cpuFeatures.contains("asimddp") || cpuFeatures.contains("dotprod")
        val hasFp16 = cpuFeatures.contains("fphp") || cpuFeatures.contains("asimdhp")
        val binary = findRuntimeBinary(context)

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
            "low_memory" to memInfo.lowMemory,
            "available_storage_gb" to Math.round(availStorageGb * 100.0) / 100.0,
            "total_storage_gb" to Math.round(totalStorageGb * 100.0) / 100.0,
            "runtime_binary_installed" to (binary != null),
            "runtime_binary_path" to binary?.absolutePath,
            "models_dirs" to getModelsDirectories(context),
        )
    }

    private fun isValidGgufHeader(file: File): Boolean {
        if (!file.exists() || !file.isFile || file.length() < 4) return false
        return try {
            FileInputStream(file).use { fis ->
                val magic = ByteArray(4)
                val read = fis.read(magic)
                read == 4 &&
                    magic[0] == 0x47.toByte() && // G
                    magic[1] == 0x47.toByte() && // G
                    magic[2] == 0x55.toByte() && // U
                    magic[3] == 0x46.toByte()    // F
            }
        } catch (_: Exception) {
            false
        }
    }

    private fun classifyModelRole(name: String): String {
        val lower = name.lowercase()
        return when {
            lower.endsWith(".pack") || lower.contains("dflash") -> "dflash2_pack"
            lower.contains("mmproj") -> "vision_mmproj"
            lower.startsWith("mtp-") || lower.contains("-mtp-") -> "mtp_draft"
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
        val isGguf = name.lowercase().endsWith(".gguf")
        val headerValid = if (isGguf) isValidGgufHeader(file) else file.length() > 0
        val isTarget256E = name.lowercase().contains("256e-q2-pv")
        return mapOf(
            "exists" to true,
            "readable" to file.canRead(),
            "name" to name,
            "path" to file.absolutePath,
            "size_bytes" to file.length(),
            "role" to classifyModelRole(name),
            "is_target_256e" to isTarget256E,
            "gguf_magic_valid" to headerValid,
            "last_modified_ms" to file.lastModified(),
        )
    }

    private fun scanLocalModels(context: Context, extraDirs: List<String>): List<Map<String, Any?>> {
        val dirs = LinkedHashSet<File>()
        dirs.add(ensureModelsDir(context))
        ensureExternalModelsDir(context)?.let { dirs.add(it) }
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
                .thenByDescending { (it["size_bytes"] as? Number)?.toLong() ?: 0L }
        )
        return results
    }

    private fun collectRuntimeStatus(context: Context): Map<String, Any?> {
        val binary = findRuntimeBinary(context)
        val proc = runtimeProcess
        val alive = try {
            proc != null && proc.isAlive
        } catch (_: Exception) {
            false
        }
        return mapOf(
            "running" to alive,
            "port" to runtimePort,
            "endpoint" to "http://127.0.0.1:$runtimePort/v1",
            "model_path" to runtimeModelPath,
            "dflash2_path" to runtimeDflash2Path,
            "mmproj_path" to runtimeMmprojPath,
            "started_at_ms" to runtimeStartedAtMs,
            "binary_installed" to (binary != null),
            "binary_path" to binary?.absolutePath,
        )
    }

    private fun startLocalRuntime(
        context: Context,
        modelPath: String,
        dflash2Path: String?,
        mmprojPath: String?,
        port: Int,
        threads: Int,
        repackInplace: Boolean,
    ): Map<String, Any?> {
        if (port !in 1024..65535) {
            return mapOf("ok" to false, "code" to "INVALID_PORT", "message" to "端口需在 1024-65535 之间")
        }
        val binary = findRuntimeBinary(context)
            ?: return mapOf(
                "ok" to false,
                "code" to "BINARY_NOT_BUNDLED",
                "message" to "当前 APK 未内嵌 quanta_core 二进制，请先在手机启动 Tarkh App 本地服务（默认 127.0.0.1:18099），或将 ARM64 quanta_core 放入 ${File(context.filesDir, "bin").absolutePath}。",
            )

        val modelFile = File(modelPath)
        if (!modelFile.exists() || !modelFile.isFile || !modelFile.canRead()) {
            return mapOf("ok" to false, "code" to "MODEL_NOT_FOUND", "message" to "模型文件不存在或无读取权限：$modelPath")
        }
        if (modelFile.name.lowercase().endsWith(".gguf") && !isValidGgufHeader(modelFile)) {
            return mapOf("ok" to false, "code" to "INVALID_GGUF", "message" to "文件头校验失败，不是有效的 GGUF 模型文件")
        }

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

            val cmd = mutableListOf(
                binary.absolutePath,
                "--host", "127.0.0.1",
                "--port", port.toString(),
                "--model", modelFile.absolutePath,
                "--threads", threads.coerceIn(1, 12).toString(),
            )
            if (binary.name.contains("quanta")) {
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
                        )
                    )
                }
            } else if (!mmprojPath.isNullOrBlank() && File(mmprojPath).exists()) {
                cmd.addAll(listOf("--mmproj", mmprojPath))
            }

            return try {
                val proc = ProcessBuilder(cmd)
                    .redirectErrorStream(true)
                    .start()
                runtimeProcess = proc
                runtimePort = port
                runtimeModelPath = modelFile.absolutePath
                runtimeDflash2Path = dflash2Path
                runtimeMmprojPath = mmprojPath
                runtimeStartedAtMs = System.currentTimeMillis()

                emitEvent(
                    "runtime_started",
                    mapOf(
                        "port" to port,
                        "endpoint" to "http://127.0.0.1:$port/v1",
                        "model_path" to modelFile.absolutePath,
                    ),
                )

                thread(name = "mireo-local-llm-log", isDaemon = true) {
                    try {
                        BufferedReader(InputStreamReader(proc.inputStream)).use { reader ->
                            var line: String?
                            while (reader.readLine().also { line = it } != null) {
                                emitEvent("runtime_log", mapOf("line" to line))
                            }
                        }
                    } catch (_: Exception) {
                    } finally {
                        val exitCode = try {
                            proc.waitFor()
                        } catch (_: Exception) {
                            -1
                        }
                        emitEvent("runtime_exited", mapOf("exit_code" to exitCode))
                    }
                }

                mapOf(
                    "ok" to true,
                    "endpoint" to "http://127.0.0.1:$port/v1",
                    "port" to port,
                    "model_path" to modelFile.absolutePath,
                )
            } catch (e: Exception) {
                mapOf("ok" to false, "code" to "START_FAILED", "message" to "启动本地推理进程失败：${e.message}")
            }
        }
    }

    private fun stopLocalRuntimeLocked() {
        val proc = runtimeProcess
        runtimeProcess = null
        runtimeStartedAtMs = null
        if (proc != null) {
            try {
                proc.destroy()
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
                intent.addFlags(android.content.Intent.FLAG_ACTIVITY_NEW_TASK)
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
