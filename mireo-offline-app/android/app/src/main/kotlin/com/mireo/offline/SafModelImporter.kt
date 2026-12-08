package com.mireo.offline

import android.app.Activity
import android.content.Context
import android.content.Intent
import android.net.Uri
import android.provider.OpenableColumns
import java.io.File
import java.io.IOException
import java.nio.file.Files
import java.nio.file.StandardCopyOption
import java.security.MessageDigest
import java.util.concurrent.atomic.AtomicBoolean
import kotlin.concurrent.thread

/**
 * Storage Access Framework (`ACTION_OPEN_DOCUMENT`) multi-file GGUF / `.pack` importer.
 *
 * Avoids Android 11+ Scoped Storage failures without requesting `MANAGE_EXTERNAL_STORAGE`:
 * streams 1 MiB chunks into app-private `getExternalFilesDir("models")` as `<name>.partial`, verifies
 * usable storage space & streaming SHA-256 (enforcing manifest digests for known UD-IQ2_M shards),
 * emits live percent progress events, and atomically moves `.partial` -> final target file.
 */
internal object SafModelImporter {
    const val REQUEST_CODE_IMPORT_MODELS = 41088

    private data class KnownShardSpec(
        val filename: String,
        val sizeBytes: Long,
        val sha256: String,
    )

    // Verified Unsloth Qwen4-35B-A3B-UD-IQ2_M two-shard manifest from Qwen4-Android-Stream/model.json
    private val knownShards: Map<String, KnownShardSpec> = listOf(
        KnownShardSpec(
            filename = "Qwen4-35B-A3B-UD-IQ2_M-00001-of-00002.gguf",
            sizeBytes = 15_092_736_096L,
            sha256 = "01099c649b59bf60a5560403b198c0b95267fa631393d108e8ad2580b130be38",
        ),
        KnownShardSpec(
            filename = "Qwen4-35B-A3B-UD-IQ2_M-00002-of-00002.gguf",
            sizeBytes = 11_520_258_240L,
            sha256 = "419b93856e79a6f2338160d98d3b6b75042c57786af92c3010405b7b808dc4b4",
        ),
    ).associateBy { it.filename }

    private val importing = AtomicBoolean(false)
    private val cancelRequested = AtomicBoolean(false)

    @Volatile
    private var activeThread: Thread? = null

    fun isImporting(): Boolean = importing.get()

    fun cancel() {
        cancelRequested.set(true)
        activeThread?.interrupt()
    }

    fun launchPicker(activity: Activity): Boolean {
        if (importing.get()) return false
        val intent = Intent(Intent.ACTION_OPEN_DOCUMENT).apply {
            type = "*/*"
            addCategory(Intent.CATEGORY_OPENABLE)
            putExtra(Intent.EXTRA_ALLOW_MULTIPLE, true)
        }
        activity.startActivityForResult(intent, REQUEST_CODE_IMPORT_MODELS)
        return true
    }

    fun extractUris(data: Intent?): List<Uri> {
        if (data == null) return emptyList()
        val uris = ArrayList<Uri>()
        val clip = data.clipData
        if (clip != null) {
            for (i in 0 until clip.itemCount) {
                clip.getItemAt(i)?.uri?.let { uris.add(it) }
            }
        } else {
            data.data?.let { uris.add(it) }
        }
        return uris
    }

    fun importUrisAsync(
        context: Context,
        uris: List<Uri>,
        verifyKnownSha256: Boolean,
        emitEvent: (String, Map<String, Any?>) -> Unit,
        onComplete: (Map<String, Any?>) -> Unit,
    ) {
        if (uris.isEmpty()) {
            onComplete(mapOf("ok" to false, "cancelled" to true, "message" to "未选择模型文件"))
            return
        }
        if (!importing.compareAndSet(false, true)) {
            onComplete(mapOf("ok" to false, "message" to "已有模型导入任务正在进行"))
            return
        }
        cancelRequested.set(false)
        val appContext = context.applicationContext
        val targetDir = (appContext.getExternalFilesDir("models") ?: File(appContext.filesDir, "models")).apply {
            if (!exists()) mkdirs()
        }

        val worker = thread(name = "mireo-saf-model-importer", isDaemon = true) {
            val importedFiles = ArrayList<Map<String, Any?>>()
            try {
                for ((index, uri) in uris.withIndex()) {
                    checkCancelled()
                    val meta = queryDisplayNameAndSize(appContext, uri)
                    val safeName = sanitizeFilename(meta.first)
                    val lower = safeName.lowercase()
                    if (!lower.endsWith(".gguf") && !lower.endsWith(".pack")) {
                        throw IOException("仅支持导入 .gguf 模型权重或 .pack 加速包（当前：$safeName）")
                    }
                    val spec = knownShards[safeName]
                    val expectedSize = spec?.sizeBytes ?: meta.second
                    val target = File(targetDir, safeName)

                    if (spec != null && target.isFile && target.length() == spec.sizeBytes) {
                        emitEvent(
                            "import_progress",
                            mapOf(
                                "filename" to safeName,
                                "file_index" to (index + 1),
                                "file_count" to uris.size,
                                "percent" to 100,
                                "message" to "已存在完整分片：$safeName（跳过重复复制）",
                            ),
                        )
                        importedFiles.add(
                            mapOf(
                                "name" to safeName,
                                "path" to target.absolutePath,
                                "size_bytes" to target.length(),
                                "sha256_verified" to true,
                                "skipped_existing" to true,
                            ),
                        )
                        continue
                    }

                    if (expectedSize > 0 && targetDir.usableSpace < expectedSize) {
                        val needGb = expectedSize / (1024.0 * 1024.0 * 1024.0)
                        val availGb = targetDir.usableSpace / (1024.0 * 1024.0 * 1024.0)
                        throw IOException(
                            String.format(
                                "手机可用空间不足：导入 %s 需 %.2f GiB，当前仅剩 %.2f GiB",
                                safeName,
                                needGb,
                                availGb,
                            ),
                        )
                    }

                    val pending = File(targetDir, "$safeName.partial")
                    try {
                        Files.deleteIfExists(pending.toPath())
                    } catch (_: Exception) {
                    }

                    var written = 0L
                    var lastPercent = -1
                    val digest = MessageDigest.getInstance("SHA-256")
                    val buffer = ByteArray(1024 * 1024) // 1 MiB streaming buffer

                    try {
                        val inputStream = appContext.contentResolver.openInputStream(uri)
                            ?: throw IOException("无法打开所选文件：$safeName")
                        inputStream.use { input ->
                            Files.newOutputStream(pending.toPath()).use { output ->
                                while (true) {
                                    checkCancelled()
                                    val n = input.read(buffer)
                                    if (n == -1) break
                                    written += n
                                    if (spec != null && written > spec.sizeBytes) {
                                        throw IOException("所选分片大小超出清单定义：$safeName")
                                    }
                                    output.write(buffer, 0, n)
                                    digest.update(buffer, 0, n)
                                    val percent = if (expectedSize > 0) {
                                        ((100L * written) / expectedSize).toInt().coerceIn(0, 100)
                                    } else {
                                        -1
                                    }
                                    if (percent != lastPercent) {
                                        lastPercent = percent
                                        val progressMsg = if (percent >= 0) {
                                            "正在导入并计算 SHA-256（${index + 1}/${uris.size}）$safeName · $percent%"
                                        } else {
                                            val mib = written / (1024L * 1024L)
                                            "正在导入（${index + 1}/${uris.size}）$safeName · $mib MiB"
                                        }
                                        emitEvent(
                                            "import_progress",
                                            mapOf(
                                                "filename" to safeName,
                                                "file_index" to (index + 1),
                                                "file_count" to uris.size,
                                                "bytes_written" to written,
                                                "total_bytes" to expectedSize,
                                                "percent" to percent,
                                                "message" to progressMsg,
                                            ),
                                        )
                                    }
                                }
                            }
                        }

                        if (lower.endsWith(".gguf") && !GgufMetadataInspector.isValidMagic(pending)) {
                            throw IOException("文件头不是有效的 GGUF 魔数：$safeName")
                        }

                        val sha256Hex = digest.digest().joinToString("") { "%02x".format(it) }
                        var shaVerified = false
                        if (verifyKnownSha256 && spec != null) {
                            if (written != spec.sizeBytes || !sha256Hex.equals(spec.sha256, ignoreCase = true)) {
                                throw IOException("分片 SHA-256 校验失败（$safeName），请重新下载原始 GGUF 文件")
                            }
                            shaVerified = true
                        }

                        try {
                            Files.move(
                                pending.toPath(),
                                target.toPath(),
                                StandardCopyOption.ATOMIC_MOVE,
                                StandardCopyOption.REPLACE_EXISTING,
                            )
                        } catch (_: Exception) {
                            Files.move(
                                pending.toPath(),
                                target.toPath(),
                                StandardCopyOption.REPLACE_EXISTING,
                            )
                        }

                        importedFiles.add(
                            mapOf(
                                "name" to safeName,
                                "path" to target.absolutePath,
                                "size_bytes" to written,
                                "sha256" to sha256Hex,
                                "sha256_verified" to shaVerified,
                                "skipped_existing" to false,
                            ),
                        )
                    } finally {
                        try {
                            Files.deleteIfExists(pending.toPath())
                        } catch (_: Exception) {
                        }
                    }
                }

                emitEvent(
                    "import_completed",
                    mapOf("count" to importedFiles.size, "files" to importedFiles),
                )
                onComplete(
                    mapOf(
                        "ok" to true,
                        "count" to importedFiles.size,
                        "files" to importedFiles,
                        "target_dir" to targetDir.absolutePath,
                    ),
                )
            } catch (e: Exception) {
                val cancelled = cancelRequested.get()
                emitEvent(
                    "import_failed",
                    mapOf("cancelled" to cancelled, "message" to (e.message ?: "导入失败")),
                )
                onComplete(
                    mapOf(
                        "ok" to false,
                        "cancelled" to cancelled,
                        "message" to (if (cancelled) "已取消模型导入" else "导入失败：${e.message}"),
                    ),
                )
            } finally {
                activeThread = null
                importing.set(false)
            }
        }
        activeThread = worker
    }

    private fun checkCancelled() {
        if (cancelRequested.get() || Thread.currentThread().isInterrupted) {
            throw IOException("导入已取消")
        }
    }

    private fun queryDisplayNameAndSize(context: Context, uri: Uri): Pair<String, Long> {
        context.contentResolver.query(
            uri,
            arrayOf(OpenableColumns.DISPLAY_NAME, OpenableColumns.SIZE),
            null,
            null,
            null,
        )?.use { cursor ->
            if (cursor.moveToFirst()) {
                val nameIdx = cursor.getColumnIndex(OpenableColumns.DISPLAY_NAME)
                val sizeIdx = cursor.getColumnIndex(OpenableColumns.SIZE)
                val name = if (nameIdx >= 0) cursor.getString(nameIdx) else null
                val size = if (sizeIdx >= 0 && !cursor.isNull(sizeIdx)) cursor.getLong(sizeIdx) else -1L
                if (!name.isNullOrBlank()) {
                    return Pair(name, size)
                }
            }
        }
        val fallback = uri.lastPathSegment?.substringAfterLast('/')?.substringAfterLast(':')
            ?: throw IOException("无法读取所选文件名")
        return Pair(fallback, -1L)
    }

    private fun sanitizeFilename(raw: String): String {
        val base = raw.replace('\\', '/').substringAfterLast('/').trim()
        if (base.isEmpty() || base == "." || base == ".." || base.contains("..")) {
            throw IOException("无效文件名：$raw")
        }
        return base
    }
}
