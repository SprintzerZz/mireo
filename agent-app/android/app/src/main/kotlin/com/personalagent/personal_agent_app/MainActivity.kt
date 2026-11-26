package com.personalagent.personal_agent_app

import android.content.Intent
import android.os.Bundle
import com.personalagent.hand.HandBridgePlugin
import io.flutter.embedding.android.FlutterActivity
import io.flutter.embedding.engine.FlutterEngine

class MainActivity : FlutterActivity() {
    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        HandBridgePlugin.onIncomingDeepLink(intent?.dataString)
    }

    override fun onNewIntent(intent: Intent) {
        super.onNewIntent(intent)
        setIntent(intent)
        HandBridgePlugin.onIncomingDeepLink(intent.dataString)
    }

    override fun configureFlutterEngine(flutterEngine: FlutterEngine) {
        super.configureFlutterEngine(flutterEngine)
        HandBridgePlugin.register(this, flutterEngine)
    }
}
