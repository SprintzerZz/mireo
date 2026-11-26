package com.personalagent.hand

import android.accessibilityservice.AccessibilityService
import android.accessibilityservice.GestureDescription
import android.content.Intent
import android.graphics.Path
import android.graphics.Rect
import android.os.Bundle
import android.view.accessibility.AccessibilityEvent
import android.view.accessibility.AccessibilityNodeInfo

/**
 * Android AccessibilityService ("Phone-With-Hands" prototype).
 * Executes read-only UI tree dumps (L1) and Sentinel-approved UI actions (L3):
 * open_app, tap, input_text, scroll, back.
 */
class AgentAccessibilityHandService : AccessibilityService() {

    companion object {
        @Volatile
        var instance: AgentAccessibilityHandService? = null
    }

    override fun onServiceConnected() {
        super.onServiceConnected()
        instance = this
    }

    override fun onAccessibilityEvent(event: AccessibilityEvent?) {
        // Passive observation; on-demand reads use rootInActiveWindow.
    }

    override fun onInterrupt() {}

    override fun onDestroy() {
        if (instance === this) instance = null
        super.onDestroy()
    }

    fun dumpUiTree(maxNodes: Int = 40): Map<String, Any> {
        val root = rootInActiveWindow ?: return mapOf("ok" to false, "error" to "NO_ACTIVE_WINDOW")
        val nodes = mutableListOf<Map<String, Any>>()
        val queue = ArrayDeque<AccessibilityNodeInfo>()
        queue.add(root)
        while (queue.isNotEmpty() && nodes.size < maxNodes) {
            val cur = queue.removeFirst()
            val text = cur.text?.toString()?.trim().orEmpty()
            val desc = cur.contentDescription?.toString()?.trim().orEmpty()
            if (text.isNotEmpty() || desc.isNotEmpty() || cur.isClickable) {
                val rect = Rect()
                cur.getBoundsInScreen(rect)
                nodes.add(
                    mapOf(
                        "text" to text,
                        "desc" to desc,
                        "class" to (cur.className?.toString() ?: ""),
                        "clickable" to cur.isClickable,
                        "editable" to cur.isEditable,
                        "bounds" to listOf(rect.left, rect.top, rect.right, rect.bottom)
                    )
                )
            }
            for (i in 0 until cur.childCount) {
                cur.getChild(i)?.let { queue.add(it) }
            }
        }
        return mapOf(
            "ok" to true,
            "data" to mapOf(
                "package_name" to (root.packageName?.toString() ?: ""),
                "nodes" to nodes
            )
        )
    }

    fun openApp(packageName: String): Map<String, Any> {
        val intent = packageManager.getLaunchIntentForPackage(packageName)
            ?: return mapOf("ok" to false, "error" to "APP_NOT_INSTALLED:$packageName")
        intent.addFlags(Intent.FLAG_ACTIVITY_NEW_TASK)
        startActivity(intent)
        return mapOf("ok" to true, "data" to mapOf("opened" to packageName))
    }

    fun tapByText(targetText: String): Map<String, Any> {
        val root = rootInActiveWindow ?: return mapOf("ok" to false, "error" to "NO_ACTIVE_WINDOW")
        val matches = root.findAccessibilityNodeInfosByText(targetText)
        for (node in matches) {
            var clickable: AccessibilityNodeInfo? = node
            while (clickable != null && !clickable.isClickable) {
                clickable = clickable.parent
            }
            if (clickable != null && clickable.performAction(AccessibilityNodeInfo.ACTION_CLICK)) {
                return mapOf("ok" to true, "data" to mapOf("tapped" to targetText))
            }
            val rect = Rect()
            node.getBoundsInScreen(rect)
            if (!rect.isEmpty) {
                dispatchTap(rect.exactCenterX(), rect.exactCenterY())
                return mapOf("ok" to true, "data" to mapOf("tapped_coords" to listOf(rect.centerX(), rect.centerY())))
            }
        }
        return mapOf("ok" to false, "error" to "NODE_NOT_FOUND:$targetText")
    }

    fun inputText(text: String): Map<String, Any> {
        val root = rootInActiveWindow ?: return mapOf("ok" to false, "error" to "NO_ACTIVE_WINDOW")
        val focused = root.findFocus(AccessibilityNodeInfo.FOCUS_INPUT)
            ?: findFirstEditable(root)
            ?: return mapOf("ok" to false, "error" to "NO_EDITABLE_FIELD")
        val args = Bundle().apply {
            putCharSequence(AccessibilityNodeInfo.ACTION_ARGUMENT_SET_TEXT_CHARSEQUENCE, text)
        }
        val ok = focused.performAction(AccessibilityNodeInfo.ACTION_SET_TEXT, args)
        return mapOf("ok" to ok, "data" to mapOf("input" to text))
    }

    fun scroll(direction: String = "down"): Map<String, Any> {
        val root = rootInActiveWindow ?: return mapOf("ok" to false, "error" to "NO_ACTIVE_WINDOW")
        val scrollable = findFirstScrollable(root)
            ?: return mapOf("ok" to false, "error" to "NO_SCROLLABLE_NODE")
        val action = if (direction == "up") {
            AccessibilityNodeInfo.ACTION_SCROLL_BACKWARD
        } else {
            AccessibilityNodeInfo.ACTION_SCROLL_FORWARD
        }
        val ok = scrollable.performAction(action)
        return mapOf("ok" to ok, "data" to mapOf("direction" to direction))
    }

    fun pressBack(): Map<String, Any> {
        val ok = performGlobalAction(GLOBAL_ACTION_BACK)
        return mapOf("ok" to ok, "data" to mapOf("action" to "back"))
    }

    private fun dispatchTap(x: Float, y: Float) {
        val path = Path().apply { moveTo(x, y) }
        val stroke = GestureDescription.StrokeDescription(path, 0, 80)
        dispatchGesture(GestureDescription.Builder().addStroke(stroke).build(), null, null)
    }

    private fun findFirstEditable(root: AccessibilityNodeInfo): AccessibilityNodeInfo? {
        val queue = ArrayDeque<AccessibilityNodeInfo>()
        queue.add(root)
        while (queue.isNotEmpty()) {
            val cur = queue.removeFirst()
            if (cur.isEditable) return cur
            for (i in 0 until cur.childCount) cur.getChild(i)?.let { queue.add(it) }
        }
        return null
    }

    private fun findFirstScrollable(root: AccessibilityNodeInfo): AccessibilityNodeInfo? {
        val queue = ArrayDeque<AccessibilityNodeInfo>()
        queue.add(root)
        while (queue.isNotEmpty()) {
            val cur = queue.removeFirst()
            if (cur.isScrollable) return cur
            for (i in 0 until cur.childCount) cur.getChild(i)?.let { queue.add(it) }
        }
        return null
    }
}
