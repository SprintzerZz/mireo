# anyujia App（安寓家移动端）

基于 Flutter 构建的 **anyujia（安寓家）** 租房与即时通讯客户端，作为 Personal Agent 的首批授权生态联动 App，提供：

- OAuth 2.0（Authorization Code + PKCE）授权同意页与 DeepLink 回调（`anyujia://oauth/authorize` ↔ `personalagent://oauth/boxim/callback`）；
- 房源浏览、电子租赁合同查看、看房预约与房东/租客私聊；
- 与 `Personal Agent` 法律顾问 Sub-Agent 无缝跳转联动。

## 本地运行与构建

```powershell
cd anyujia-app
flutter pub get
flutter run
# 构建 Android Release APK
flutter build apk --release
```
