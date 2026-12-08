package dev.qwen4.streamchat;

import android.app.Service;
import android.content.Intent;
import android.os.Binder;
import android.os.IBinder;
import android.os.Parcel;
import android.os.ParcelFileDescriptor;
import android.os.Process;
import android.system.Os;
import android.util.Log;

import java.io.File;
import java.util.concurrent.atomic.AtomicBoolean;

/**
 * Isolated private `:inference` bound service for Qwen4-Android-Stream's precompiled
 * `libqwen4-service.so` (Hexagon NPU output projection + Adreno Vulkan PLE hybrid mode).
 *
 * Keeping this exact class name (`dev.qwen4.streamchat.NpuService`) preserves JNI ABI
 * compatibility with `Java_dev_qwen4_streamchat_NpuService_serve` while letting ART create
 * the application's native linker namespace with vendor `libcdsprpc.so` visibility.
 */
public final class NpuService extends Service {
    public static final String INTERFACE = "dev.qwen4.streamchat.NpuService";
    public static final int START = IBinder.FIRST_CALL_TRANSACTION;

    private static final String TAG = "MireoNpuService";
    private final AtomicBoolean started = new AtomicBoolean(false);

    private static native void serve(String libs, String state, String model, int logFd, boolean gpu);

    private final Binder binder = new Binder() {
        @Override
        protected boolean onTransact(int code, Parcel data, Parcel reply, int flags)
                throws android.os.RemoteException {
            if (code != START) {
                return super.onTransact(code, data, reply, flags);
            }
            data.enforceInterface(INTERFACE);
            if (!started.compareAndSet(false, true)) {
                throw new IllegalStateException("本地 NPU 推理服务已经启动");
            }
            final ParcelFileDescriptor output = ParcelFileDescriptor.CREATOR.createFromParcel(data);
            final boolean gpu = data.readInt() != 0;
            final String passedState = data.readString();
            final String passedModel = data.readString();
            final int cacheCapMib = data.readInt();

            final String resolvedState = (passedState != null && !passedState.isEmpty())
                    ? passedState
                    : new File(getNoBackupFilesDir(), "engine").getPath();
            final String resolvedModel = passedModel != null ? passedModel : "";

            new Thread(() -> {
                try (ParcelFileDescriptor log = output) {
                    if (resolvedModel.isEmpty()) {
                        Log.e(TAG, "Empty model path passed to NpuService");
                        return;
                    }
                    if (cacheCapMib >= 0 && cacheCapMib <= 5120) {
                        Os.setenv("Q4_CACHE_CAP_MIB", Integer.toString(cacheCapMib), true);
                    } else {
                        Os.unsetenv("Q4_CACHE_CAP_MIB");
                    }
                    System.loadLibrary("qwen4-service");
                    serve(
                            getApplicationInfo().nativeLibraryDir,
                            resolvedState,
                            resolvedModel,
                            log.getFd(),
                            gpu
                    );
                } catch (Exception | LinkageError e) {
                    Log.e(TAG, "NPU inference service failed", e);
                } finally {
                    Process.killProcess(Process.myPid());
                }
            }, "mireo-npu-native-server").start();

            reply.writeNoException();
            return true;
        }
    };

    @Override
    public IBinder onBind(Intent intent) {
        return binder;
    }

    @Override
    public boolean onUnbind(Intent intent) {
        Process.killProcess(Process.myPid());
        return false;
    }
}
