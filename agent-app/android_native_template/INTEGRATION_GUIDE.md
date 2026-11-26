# Android 原生「通知无感捕获 + 手机长手」接入指南

在安装 Flutter SDK 并执行 `flutter create . --platforms=android` 生成 `android/` 目录后，按以下 4 步即可启用真机原生能力：

1. 将以下 3 个 Kotlin 文件复制到 `android/app/src/main/kotlin/com/personalagent/hand/`：
   - `AgentNotificationListenerService.kt`
   - `AgentAccessibilityHandService.kt`
   - `HandBridgePlugin.kt`
2. 将 `accessibility_hand_config.xml` 复制到 `android/app/src/main/res/xml/accessibility_hand_config.xml`，并在 `res/values/strings.xml` 添加：
   `<string name="accessibility_hand_desc">允许 Personal Agent 在你审批确认后读取屏幕并操作应用。</string>`
3. 将 `AndroidManifest_snippet.xml` 中的两个 `<service>` 注册段落合并到 `android/app/src/main/AndroidManifest.xml` 的 `<application>` 节点内。
4. 在 `MainActivity.kt` 中注册桥接：
   ```kotlin
   import com.personalagent.hand.HandBridgePlugin
   import io.flutter.embedding.android.FlutterActivity
   import io.flutter.embedding.engine.FlutterEngine

   class MainActivity : FlutterActivity() {
       override fun configureFlutterEngine(flutterEngine: FlutterEngine) {
           super.configureFlutterEngine(flutterEngine)
           HandBridgePlugin.register(this, flutterEngine)
       }
   }
   ```
5. 安装 APK 到 Android 真机后，打开 App 的「连接」Tab，点击开启「通知栏无感捕获」与「手机长手无障碍服务」即可体验。
