package com.mireo.offline

import android.content.ComponentName
import android.content.Context
import android.content.Intent
import android.content.ServiceConnection
import android.os.IBinder
import android.os.Parcel
import android.os.ParcelFileDescriptor
import dev.qwen4.streamchat.NpuService
import java.io.IOException
import java.io.InputStream
import java.util.concurrent.CompletableFuture
import java.util.concurrent.CountDownLatch
import java.util.concurrent.TimeUnit
import java.util.concurrent.atomic.AtomicBoolean

/**
 * Manages the bound `:inference` [NpuService] process lifecycle and log pipe.
 * Unbinding triggers immediate `:inference` process termination to reclaim RAM and HTP handles.
 */
internal class NpuServiceConnection(private val context: Context) : ServiceConnection {
    private val appContext = context.applicationContext
    private val connected = CompletableFuture<IBinder>()
    val exited = CountDownLatch(1)
    private val released = AtomicBoolean(false)

    @Volatile
    private var binder: IBinder? = null

    @Throws(IOException::class)
    fun start(
        stateDir: String,
        modelPath: String,
        gpu: Boolean,
        cacheCapMib: Int = -1,
    ): InputStream {
        val intent = Intent(appContext, NpuService::class.java)
        if (!appContext.bindService(intent, this, Context.BIND_AUTO_CREATE)) {
            throw IOException("无法绑定隔离进程 NPU 推理服务")
        }
        try {
            val remote = connected.get(5, TimeUnit.SECONDS)
            binder = remote
            remote.linkToDeath({ exited.countDown() }, 0)
            val pipe = ParcelFileDescriptor.createPipe()
            var sent = false
            try {
                pipe[1].use { writer ->
                    val request = Parcel.obtain()
                    val reply = Parcel.obtain()
                    try {
                        request.writeInterfaceToken(NpuService.INTERFACE)
                        writer.writeToParcel(request, 0)
                        request.writeInt(if (gpu) 1 else 0)
                        request.writeString(stateDir)
                        request.writeString(modelPath)
                        request.writeInt(cacheCapMib)
                        if (!remote.transact(NpuService.START, request, reply, 0)) {
                            throw IOException("NPU 服务启动事务失败")
                        }
                        reply.readException()
                    } finally {
                        request.recycle()
                        reply.recycle()
                    }
                    sent = true
                    return ParcelFileDescriptor.AutoCloseInputStream(pipe[0])
                }
            } finally {
                if (!sent) {
                    try {
                        pipe[0].close()
                    } catch (_: Exception) {
                    }
                }
            }
        } catch (e: Exception) {
            close()
            if (e is InterruptedException) {
                Thread.currentThread().interrupt()
            }
            throw IOException("无法启动 NPU 推理服务：${e.message}", e)
        }
    }

    fun isAlive(): Boolean {
        val b = binder
        return b != null && b.isBinderAlive && !released.get()
    }

    fun awaitExit(timeoutMs: Long = 2000L): Boolean {
        return try {
            exited.await(timeoutMs, TimeUnit.MILLISECONDS)
        } catch (_: InterruptedException) {
            Thread.currentThread().interrupt()
            false
        }
    }

    fun close() {
        if (released.compareAndSet(false, true)) {
            try {
                appContext.unbindService(this)
            } catch (_: Exception) {
            }
        }
    }

    override fun onServiceConnected(name: ComponentName?, service: IBinder?) {
        if (service != null) {
            connected.complete(service)
        } else {
            connected.completeExceptionally(IOException("NPU 服务返回空 Binder"))
        }
    }

    override fun onServiceDisconnected(name: ComponentName?) {
        exited.countDown()
        close()
    }

    override fun onBindingDied(name: ComponentName?) {
        onServiceDisconnected(name)
    }

    override fun onNullBinding(name: ComponentName?) {
        connected.completeExceptionally(IOException("NPU 服务绑定失败"))
        close()
    }
}
