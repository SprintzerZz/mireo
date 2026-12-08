package com.mireo.offline

import java.io.BufferedInputStream
import java.io.DataInputStream
import java.io.EOFException
import java.io.File
import java.io.FileInputStream
import java.nio.charset.StandardCharsets

/**
 * Lightweight streaming binary inspector for GGUF v2/v3 headers.
 * Reads only metadata KVs and the tensor descriptor table (never loads multi-GB weights into RAM)
 * to verify `qwen4exp` architecture, split shard numbering, PLE row table presence, and
 * dense / routed-expert / row-table byte budgets for [MobileMemoryPlanner].
 */
internal object GgufMetadataInspector {
    private const val MAX_KV_COUNT = 8192L
    private const val MAX_TENSOR_COUNT = 8192L
    private const val MAX_STRING_LEN = 262_144L
    private const val MAX_ARRAY_SKIP = 1_000_000L

    private const val GGUF_TYPE_UINT8 = 0
    private const val GGUF_TYPE_INT8 = 1
    private const val GGUF_TYPE_UINT16 = 2
    private const val GGUF_TYPE_INT16 = 3
    private const val GGUF_TYPE_UINT32 = 4
    private const val GGUF_TYPE_INT32 = 5
    private const val GGUF_TYPE_FLOAT32 = 6
    private const val GGUF_TYPE_BOOL = 7
    private const val GGUF_TYPE_STRING = 8
    private const val GGUF_TYPE_ARRAY = 9
    private const val GGUF_TYPE_UINT64 = 10
    private const val GGUF_TYPE_INT64 = 11
    private const val GGUF_TYPE_FLOAT64 = 12

    data class GgufSummary(
        val magicValid: Boolean,
        val version: Int = 0,
        val tensorCount: Long = 0,
        val architecture: String = "",
        val tokenizerPre: String = "",
        val splitNo: Int = 0,
        val splitCount: Int = 1,
        val blockCount: Int = 0,
        val embeddingLength: Int = 0,
        val expertCount: Int = 0,
        val expertUsedCount: Int = 0,
        val nextnPredictLayers: Int = 0,
        val denseBytes: Long = 0,
        val expertBytes: Long = 0,
        val rowTableBytes: Long = 0,
        val hasPleTensor: Boolean = false,
        val truncated: Boolean = false,
    )

    private class CountingReader(private val input: DataInputStream) {
        var pos: Long = 0L
            private set

        fun readByte(): Int {
            val b = input.read()
            if (b < 0) throw EOFException("Unexpected EOF in GGUF header")
            pos += 1
            return b
        }

        fun readFully(buf: ByteArray) {
            input.readFully(buf)
            pos += buf.size
        }

        fun skipExactly(count: Long) {
            var remaining = count
            val scratch = ByteArray(4096)
            while (remaining > 0) {
                val step = minOf(remaining, scratch.size.toLong()).toInt()
                input.readFully(scratch, 0, step)
                pos += step
                remaining -= step
            }
        }

        fun readU16LE(): Int {
            val b0 = readByte()
            val b1 = readByte()
            return b0 or (b1 shl 8)
        }

        fun readU32LE(): Long {
            val b0 = readByte().toLong()
            val b1 = readByte().toLong()
            val b2 = readByte().toLong()
            val b3 = readByte().toLong()
            return b0 or (b1 shl 8) or (b2 shl 16) or (b3 shl 24)
        }

        fun readU64LE(): Long {
            var v = 0L
            for (i in 0 until 8) {
                v = v or (readByte().toLong() shl (i * 8))
            }
            return v
        }

        fun readString(): String {
            val len = readU64LE()
            if (len < 0 || len > MAX_STRING_LEN) {
                throw IllegalStateException("GGUF string length out of bounds: $len")
            }
            val bytes = ByteArray(len.toInt())
            readFully(bytes)
            return String(bytes, StandardCharsets.UTF_8)
        }

        fun skipScalar(type: Int) {
            when (type) {
                GGUF_TYPE_UINT8, GGUF_TYPE_INT8, GGUF_TYPE_BOOL -> skipExactly(1)
                GGUF_TYPE_UINT16, GGUF_TYPE_INT16 -> skipExactly(2)
                GGUF_TYPE_UINT32, GGUF_TYPE_INT32, GGUF_TYPE_FLOAT32 -> skipExactly(4)
                GGUF_TYPE_UINT64, GGUF_TYPE_INT64, GGUF_TYPE_FLOAT64 -> skipExactly(8)
                GGUF_TYPE_STRING -> {
                    val len = readU64LE()
                    if (len < 0 || len > 16 * 1024 * 1024L) {
                        throw IllegalStateException("GGUF string too large to skip: $len")
                    }
                    skipExactly(len)
                }
                else -> throw IllegalStateException("Unknown GGUF value type: $type")
            }
        }

        fun skipValue(type: Int) {
            if (type != GGUF_TYPE_ARRAY) {
                skipScalar(type)
                return
            }
            val elemType = readU32LE().toInt()
            val count = readU64LE()
            if (count < 0 || count > MAX_ARRAY_SKIP) {
                throw IllegalStateException("GGUF array too large: $count")
            }
            val fixedElemBytes = when (elemType) {
                GGUF_TYPE_UINT8, GGUF_TYPE_INT8, GGUF_TYPE_BOOL -> 1L
                GGUF_TYPE_UINT16, GGUF_TYPE_INT16 -> 2L
                GGUF_TYPE_UINT32, GGUF_TYPE_INT32, GGUF_TYPE_FLOAT32 -> 4L
                GGUF_TYPE_UINT64, GGUF_TYPE_INT64, GGUF_TYPE_FLOAT64 -> 8L
                else -> -1L
            }
            if (fixedElemBytes > 0) {
                skipExactly(fixedElemBytes * count)
            } else {
                for (i in 0 until count) {
                    skipValue(elemType)
                }
            }
        }

        fun readIntValue(type: Int): Int? {
            return when (type) {
                GGUF_TYPE_UINT8 -> readByte()
                GGUF_TYPE_INT8 -> readByte().toByte().toInt()
                GGUF_TYPE_UINT16 -> readU16LE()
                GGUF_TYPE_INT16 -> readU16LE().toShort().toInt()
                GGUF_TYPE_UINT32 -> readU32LE().toInt()
                GGUF_TYPE_INT32 -> readU32LE().toInt()
                GGUF_TYPE_UINT64 -> readU64LE().toInt()
                GGUF_TYPE_INT64 -> readU64LE().toInt()
                else -> {
                    skipValue(type)
                    null
                }
            }
        }
    }

    fun isValidMagic(file: File): Boolean {
        if (!file.exists() || !file.isFile || file.length() < 4) return false
        return try {
            FileInputStream(file).use { fis ->
                val magic = ByteArray(4)
                fis.read(magic) == 4 &&
                    magic[0] == 0x47.toByte() &&
                    magic[1] == 0x47.toByte() &&
                    magic[2] == 0x55.toByte() &&
                    magic[3] == 0x46.toByte()
            }
        } catch (_: Exception) {
            false
        }
    }

    fun inspect(file: File): GgufSummary {
        if (!file.exists() || !file.isFile || file.length() < 24) {
            return GgufSummary(magicValid = false)
        }
        val fileBytes = file.length()
        try {
            DataInputStream(BufferedInputStream(FileInputStream(file), 64 * 1024)).use { dis ->
                val r = CountingReader(dis)
                val magic = ByteArray(4)
                r.readFully(magic)
                val okMagic = magic[0] == 0x47.toByte() &&
                    magic[1] == 0x47.toByte() &&
                    magic[2] == 0x55.toByte() &&
                    magic[3] == 0x46.toByte()
                if (!okMagic) return GgufSummary(magicValid = false)

                val version = r.readU32LE().toInt()
                if (version !in 2..3) {
                    return GgufSummary(magicValid = true, version = version)
                }
                val tensorCount = r.readU64LE()
                val kvCount = r.readU64LE()
                if (tensorCount < 0 || kvCount < 0 || kvCount > MAX_KV_COUNT || tensorCount > MAX_TENSOR_COUNT) {
                    return GgufSummary(magicValid = true, version = version, tensorCount = tensorCount)
                }

                var arch = ""
                var tokenizerPre = ""
                var splitNo = 0
                var splitCount = 1
                var alignment = 32L
                var blockCount = 0
                var embeddingLength = 0
                var expertCount = 0
                var expertUsedCount = 0
                var nextnPredictLayers = 0

                for (i in 0 until kvCount) {
                    val key = r.readString()
                    val valueType = r.readU32LE().toInt()
                    when {
                        key == "general.architecture" && valueType == GGUF_TYPE_STRING -> {
                            arch = r.readString()
                        }
                        key == "tokenizer.ggml.pre" && valueType == GGUF_TYPE_STRING -> {
                            tokenizerPre = r.readString()
                        }
                        key == "split.no" -> {
                            splitNo = r.readIntValue(valueType) ?: 0
                        }
                        key == "split.count" -> {
                            splitCount = (r.readIntValue(valueType) ?: 1).coerceAtLeast(1)
                        }
                        key == "general.alignment" -> {
                            val a = r.readIntValue(valueType)?.toLong() ?: 32L
                            if (a > 0) alignment = a
                        }
                        key.endsWith(".block_count") -> {
                            blockCount = r.readIntValue(valueType) ?: blockCount
                        }
                        key.endsWith(".embedding_length") -> {
                            embeddingLength = r.readIntValue(valueType) ?: embeddingLength
                        }
                        key.endsWith(".expert_count") -> {
                            expertCount = r.readIntValue(valueType) ?: expertCount
                        }
                        key.endsWith(".expert_used_count") -> {
                            expertUsedCount = r.readIntValue(valueType) ?: expertUsedCount
                        }
                        key.endsWith(".nextn_predict_layers") -> {
                            nextnPredictLayers = r.readIntValue(valueType) ?: nextnPredictLayers
                        }
                        else -> r.skipValue(valueType)
                    }
                }

                data class TensorEntry(val name: String, val offset: Long)
                val tensors = ArrayList<TensorEntry>(tensorCount.toInt())
                for (i in 0 until tensorCount) {
                    val name = r.readString()
                    val nDims = r.readU32LE().toInt()
                    if (nDims < 0 || nDims > 8) {
                        throw IllegalStateException("Invalid tensor dims: $nDims")
                    }
                    r.skipExactly(nDims.toLong() * 8L) // ne[0..nDims-1]
                    r.readU32LE() // ggml_type
                    val offset = r.readU64LE()
                    tensors.add(TensorEntry(name, offset))
                }

                val dataOffset = ((r.pos + alignment - 1L) / alignment) * alignment
                var truncated = dataOffset > fileBytes
                var denseBytes = 0L
                var expertBytes = 0L
                var rowTableBytes = 0L
                var hasPle = false

                if (!truncated && tensors.isNotEmpty()) {
                    val sorted = tensors.sortedBy { it.offset }
                    for (idx in sorted.indices) {
                        val cur = sorted[idx]
                        if (cur.offset < 0 || dataOffset + cur.offset > fileBytes) {
                            truncated = true
                            break
                        }
                        val nextEnd = if (idx + 1 < sorted.size) {
                            dataOffset + sorted[idx + 1].offset
                        } else {
                            fileBytes
                        }
                        val estSize = (nextEnd - (dataOffset + cur.offset)).coerceAtLeast(0L)
                        val name = cur.name
                        if (name == "per_layer_token_embd.weight") {
                            hasPle = true
                            rowTableBytes += estSize
                        } else if (name == "token_embd.weight") {
                            rowTableBytes += estSize
                        } else if (name.contains("_exps.weight")) {
                            expertBytes += estSize
                        } else {
                            denseBytes += estSize
                        }
                    }
                }

                return GgufSummary(
                    magicValid = true,
                    version = version,
                    tensorCount = tensorCount,
                    architecture = arch,
                    tokenizerPre = tokenizerPre,
                    splitNo = splitNo,
                    splitCount = splitCount,
                    blockCount = blockCount,
                    embeddingLength = embeddingLength,
                    expertCount = expertCount,
                    expertUsedCount = expertUsedCount,
                    nextnPredictLayers = nextnPredictLayers,
                    denseBytes = denseBytes,
                    expertBytes = expertBytes,
                    rowTableBytes = rowTableBytes,
                    hasPleTensor = hasPle,
                    truncated = truncated,
                )
            }
        } catch (_: Exception) {
            return GgufSummary(magicValid = isValidMagic(file))
        }
    }

    /**
     * Checks whether a two-shard Unsloth GGUF (`-00001-of-00002.gguf` + `-00002-of-00002.gguf`)
     * has its matching companion shard present and readable in the same directory.
     */
    fun findCompanionShard(file: File): File? {
        val name = file.name
        return when {
            name.endsWith("-00001-of-00002.gguf") -> {
                val peer = File(
                    file.parentFile,
                    name.removeSuffix("-00001-of-00002.gguf") + "-00002-of-00002.gguf",
                )
                peer.takeIf { it.isFile && it.canRead() }
            }
            name.endsWith("-00002-of-00002.gguf") -> {
                val peer = File(
                    file.parentFile,
                    name.removeSuffix("-00002-of-00002.gguf") + "-00001-of-00002.gguf",
                )
                peer.takeIf { it.isFile && it.canRead() }
            }
            else -> null
        }
    }
}
