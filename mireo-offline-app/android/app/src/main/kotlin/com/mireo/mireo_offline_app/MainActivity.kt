package com.mireo.mireo_offline_app

import android.content.Intent
import com.mireo.offline.LocalLlmBridgePlugin
import io.flutter.embedding.android.FlutterActivity
import io.flutter.embedding.engine.FlutterEngine

class MainActivity : FlutterActivity() {
    override fun configureFlutterEngine(flutterEngine: FlutterEngine) {
        super.configureFlutterEngine(flutterEngine)
        LocalLlmBridgePlugin.attachActivity(this)
        LocalLlmBridgePlugin.register(this, flutterEngine)
    }

    @Deprecated("Deprecated in Java")
    override fun onActivityResult(requestCode: Int, resultCode: Int, data: Intent?) {
        if (LocalLlmBridgePlugin.handleActivityResult(this, requestCode, resultCode, data)) {
            return
        }
        super.onActivityResult(requestCode, resultCode, data)
    }

    override fun onStop() {
        LocalLlmBridgePlugin.onHostBackgrounded()
        super.onStop()
    }

    override fun onDestroy() {
        LocalLlmBridgePlugin.detachActivity(this)
        super.onDestroy()
    }
}
