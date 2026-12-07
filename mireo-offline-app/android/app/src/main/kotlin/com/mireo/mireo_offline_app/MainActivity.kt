package com.mireo.mireo_offline_app

import com.mireo.offline.LocalLlmBridgePlugin
import io.flutter.embedding.android.FlutterActivity
import io.flutter.embedding.engine.FlutterEngine

class MainActivity : FlutterActivity() {
    override fun configureFlutterEngine(flutterEngine: FlutterEngine) {
        super.configureFlutterEngine(flutterEngine)
        LocalLlmBridgePlugin.register(this, flutterEngine)
    }
}
