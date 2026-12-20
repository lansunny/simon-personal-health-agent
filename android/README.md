# Simon Android · 健康规划应用的设备端

[返回 Simon Harness](../README.md) · [健康应用](../app/README.md) · [后端配置](../docs/quickstart.md)

这个模块通过 Java WebView 将健康规划应用与安卓设备连接。支持一次性配对、主动单次定位、日历读取、筛选通知事件、计步采样和系统语音输入。模型密钥保存在后端。

如果只想验证搜索、追问或改期恢复，请直接运行 [Harness 离线演示](../harness/README.md)。手机端不参与模拟派发，模拟回执也不能证明手机收到了提醒。

## 构建

设备需要 Android 8 或以上版本。使用 Android Studio 打开本目录，准备 SDK 35 和 JDK 17。工程使用 Gradle Wrapper 8.9 与 AGP 8.7.3。

```powershell
# 从仓库根目录进入 Android 工程
cd android
.\gradlew.bat assembleDebug
```

调试包位于 `app/build/outputs/apk/debug/app-debug.apk`。仓库不包含本机签名密钥、证书或预构建 APK。

## 连接自己的后端

1. 按[应用启动指南](../docs/quickstart.md)安装 Python 依赖并准备本机配置。先停止访问同一业务数据库的其他后端。
2. 在仓库根目录运行 `python run_phone.py --ip <电脑局域网IPv4>`。需要 OpenSSL，默认 HTTPS 端口为 8443。
3. 开发调试时，只在自己的测试设备上安装生成的 `data/mobile-tls/Simon-dev-CA.cer`。调试包支持用户安装的 CA，发布包只信任系统 CA。保留 CA 和服务器私钥在电脑上，不发送给手机。
4. 运行 `python phone_pair.py --scopes app location` 获取一次性配对码。按实际需要增加 `calendar`、`event_messages`、`notifications` 或 `health`。
5. 在手机输入电脑的 HTTPS 地址和配对码，再逐项完成手机系统授权。手机上的 `127.0.0.1` 指手机自身。脚本不会自动修改防火墙或系统信任。

## 权限与回执

网页通过 `SimonAndroid.request(id, method, json)` 发起请求，结果回调为 `SimonBridge.onResult(id, ok, payload)`。支持 `configure`、`api`、`capabilities`、`permission`、`location`、`calendar`、`steps` 和 `speech`。

后端设备授权、系统权限与设备能力报告分别校验。通知仅处理用户选定的应用与日程关键词，过滤验证码。原始步数不直接换算为全天消耗。

已做过编译和签名检查。真机授权与 vivo 后台行为仍待验证。提醒依赖应用前台接收，尚未接入后台推送、精确闹钟或 Health Connect 睡眠和体重同步。
