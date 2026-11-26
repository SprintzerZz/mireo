package com.personalagent.hand

import android.content.Context
import android.content.Intent
import android.os.Handler
import android.os.Looper
import android.provider.Settings
import io.flutter.embedding.engine.FlutterEngine
import io.flutter.plugin.common.EventChannel
import io.flutter.plugin.common.MethodChannel

/**
 * Registers Flutter MethodChannel ('com.personalagent/hand') and EventChannel ('com.personalagent/notifications').
 * Call `HandBridgePlugin.register(this, flutterEngine)` inside MainActivity.configureFlutterEngine().
 */
object HandBridgePlugin {
    private const val METHOD_CHANNEL = "com.personalagent/hand"
    private const val NOTIF_EVENT_CHANNEL = "com.personalagent/notifications"
    private const val DEEPLINK_EVENT_CHANNEL = "com.personalagent/deeplinks"
    private val mainHandler = Handler(Looper.getMainLooper())

    @Volatile
    private var pendingInitialLink: String? = null

    @Volatile
    private var deepLinkSink: EventChannel.EventSink? = null

    fun onIncomingDeepLink(uri: String?) {
        if (uri.isNullOrBlank()) return
        val sink = deepLinkSink
        if (sink != null) {
            mainHandler.post { sink.success(uri) }
        } else {
            pendingInitialLink = uri
        }
    }

    fun register(context: Context, flutterEngine: FlutterEngine) {
        EventChannel(flutterEngine.dartExecutor.binaryMessenger, DEEPLINK_EVENT_CHANNEL)
            .setStreamHandler(object : EventChannel.StreamHandler {
                override fun onListen(arguments: Any?, events: EventChannel.EventSink?) {
                    deepLinkSink = events
                    val pending = pendingInitialLink
                    if (!pending.isNullOrBlank()) {
                        pendingInitialLink = null
                        mainHandler.post { events?.success(pending) }
                    }
                }

                override fun onCancel(arguments: Any?) {
                    deepLinkSink = null
                }
            })

        EventChannel(flutterEngine.dartExecutor.binaryMessenger, NOTIF_EVENT_CHANNEL)
            .setStreamHandler(object : EventChannel.StreamHandler {
                override fun onListen(arguments: Any?, events: EventChannel.EventSink?) {
                    AgentNotificationListenerService.onNotificationCaptured = { payload ->
                        mainHandler.post { events?.success(payload) }
                    }
                }

                override fun onCancel(arguments: Any?) {
                    AgentNotificationListenerService.onNotificationCaptured = null
                }
            })

        MethodChannel(flutterEngine.dartExecutor.binaryMessenger, METHOD_CHANNEL)
            .setMethodCallHandler { call, result ->
                val args = (call.arguments as? Map<*, *>) ?: emptyMap<String, Any>()
                when (call.method) {
                    "getInitialDeepLink" -> {
                        val link = pendingInitialLink
                        pendingInitialLink = null
                        result.success(link)
                    }
                    "isNotificationListenerEnabled" -> {
                        val enabled = Settings.Secure.getString(
                            context.contentResolver,
                            "enabled_notification_listeners"
                        )?.contains(context.packageName) == true
                        result.success(enabled)
                    }
                    "openNotificationSettings" -> {
                        val i = Intent(Settings.ACTION_NOTIFICATION_LISTENER_SETTINGS)
                            .addFlags(Intent.FLAG_ACTIVITY_NEW_TASK)
                        context.startActivity(i)
                        result.success(null)
                    }
                    "isAccessibilityHandEnabled" -> {
                        result.success(AgentAccessibilityHandService.instance != null)
                    }
                    "openAccessibilitySettings" -> {
                        val i = Intent(Settings.ACTION_ACCESSIBILITY_SETTINGS)
                            .addFlags(Intent.FLAG_ACTIVITY_NEW_TASK)
                        context.startActivity(i)
                        result.success(null)
                    }
                    "device.ui_tree" -> {
                        val svc = AgentAccessibilityHandService.instance
                        if (svc == null) {
                            result.success(mapOf("ok" to false, "error" to "ACCESSIBILITY_OFF"))
                        } else {
                            val maxNodes = (args["max_nodes"] as? Number)?.toInt() ?: 40
                            result.success(svc.dumpUiTree(maxNodes))
                        }
                    }
                    "device.open_app" -> {
                        val svc = AgentAccessibilityHandService.instance
                        val pkg = args["package_name"]?.toString().orEmpty()
                        if (svc == null) {
                            result.success(mapOf("ok" to false, "error" to "ACCESSIBILITY_OFF"))
                        } else {
                            result.success(svc.openApp(pkg))
                        }
                    }
                    "device.tap" -> {
                        val svc = AgentAccessibilityHandService.instance
                        val text = args["text"]?.toString().orEmpty()
                        if (svc == null) {
                            result.success(mapOf("ok" to false, "error" to "ACCESSIBILITY_OFF"))
                        } else {
                            result.success(svc.tapByText(text))
                        }
                    }
                    "device.input_text" -> {
                        val svc = AgentAccessibilityHandService.instance
                        val text = args["text"]?.toString().orEmpty()
                        if (svc == null) {
                            result.success(mapOf("ok" to false, "error" to "ACCESSIBILITY_OFF"))
                        } else {
                            result.success(svc.inputText(text))
                        }
                    }
                    "device.scroll" -> {
                        val svc = AgentAccessibilityHandService.instance
                        val dir = args["direction"]?.toString() ?: "down"
                        if (svc == null) {
                            result.success(mapOf("ok" to false, "error" to "ACCESSIBILITY_OFF"))
                        } else {
                            result.success(svc.scroll(dir))
                        }
                    }
                    "device.back" -> {
                        val svc = AgentAccessibilityHandService.instance
                        if (svc == null) {
                            result.success(mapOf("ok" to false, "error" to "ACCESSIBILITY_OFF"))
                        } else {
                            result.success(svc.pressBack())
                        }
                    }
                    else -> result.notImplemented()
                }
            }
    }
}
