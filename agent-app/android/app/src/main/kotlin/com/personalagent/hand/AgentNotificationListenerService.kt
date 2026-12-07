package com.personalagent.hand

import android.app.Notification
import android.service.notification.NotificationListenerService
import android.service.notification.StatusBarNotification

/**
 * Android NotificationListenerService for silent 12306 / SMS / anyujia notification capture.
 * Forwarded in real time to Flutter via HandBridgePlugin EventChannel -> POST /api/v1/ingest/notification.
 */
class AgentNotificationListenerService : NotificationListenerService() {

    companion object {
        @Volatile
        var onNotificationCaptured: ((Map<String, Any>) -> Unit)? = null

        private val WATCHED_KEYWORDS = listOf(
            "12306", "铁路", "检票口", "晚点", "延误",
            "anyujia", "安寓家", "租赁合同", "待签署", "预约看房", "房东"
        )
    }

    override fun onNotificationPosted(sbn: StatusBarNotification?) {
        if (sbn == null || sbn.packageName == packageName) return
        val extras = sbn.notification?.extras ?: return
        val title = extras.getCharSequence(Notification.EXTRA_TITLE)?.toString()?.trim().orEmpty()
        val bigText = extras.getCharSequence(Notification.EXTRA_BIG_TEXT)?.toString()?.trim()
        val body = bigText ?: extras.getCharSequence(Notification.EXTRA_TEXT)?.toString()?.trim().orEmpty()
        val combined = "$title $body".trim()
        if (combined.isEmpty()) return

        // Pre-filter on device to minimize bandwidth and protect user privacy
        val isWatchedPkg = sbn.packageName.contains("MobileTicket", ignoreCase = true) ||
            sbn.packageName.contains("mms", ignoreCase = true) ||
            sbn.packageName.contains("messaging", ignoreCase = true) ||
            sbn.packageName.contains("anyujia", ignoreCase = true) ||
            sbn.packageName.contains("boxim", ignoreCase = true)
        val hasKeyword = WATCHED_KEYWORDS.any { combined.contains(it, ignoreCase = true) }
        if (!isWatchedPkg && !hasKeyword) return

        val appName = try {
            val ai = packageManager.getApplicationInfo(sbn.packageName, 0)
            packageManager.getApplicationLabel(ai).toString()
        } catch (_: Exception) {
            sbn.packageName
        }

        val payload = mapOf<String, Any>(
            "package_name" to sbn.packageName,
            "app_name" to appName,
            "title" to title,
            "text" to body,
            "notification_key" to (sbn.key ?: ""),
            "posted_at" to sbn.postTime
        )
        onNotificationCaptured?.invoke(payload)
    }
}
