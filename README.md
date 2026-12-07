# mini remote

mini remote 是 Windows 上的蓝牙按键工具。把 `SelfieCom` 自拍遥控器配对到电脑后，可以为圆键的单击、快速双击和长按分别录入快捷键。默认单击为 `Ctrl + Alt + Shift + V`，可以在目标应用中绑定到所需的动作。

## 使用

1. 在 Windows 蓝牙设置中配对 `SelfieCom`，唤醒遥控器。一次只连接一只受支持的遥控器。
2. 从 [Windows CI](https://github.com/riamstam/mini-remote/actions/workflows/ci.yml) 的运行记录下载 `MiniRemote-windows-x64`，或按下方步骤自行打包。启动 `MiniRemote.exe`，确认 Windows 的管理员提示。
3. 等待「已连接 · 圆键可用」。为三个手势分别录入所需按键，勾选「按下圆键时发送快捷键」。最小化后也可使用。
4. 「仅发送快捷键 · 不调音量」启动时默认勾选。快捷键发送已开启且遥控器在线时，程序会尝试停用这只遥控器的媒体控制节点，实际停用后显示「音量键　已拦截」。取消勾选、关闭快捷键发送或正常退出可恢复音量键。重启 Windows 也会恢复。

仅在设置双击快捷键时，单击才会等待约 300 毫秒的双击判定窗口。设置长按快捷键后，按住约 650 毫秒触发一次。快捷键保存在 `%LOCALAPPDATA%\SelfieComShortcut\settings.json`，兼容旧版设置。

## 兼容性与权限

- 目标平台为 64 位 Windows。当前支持蓝牙 HID 标识为 `248A:8266`、修订版本 `0001` 且使用已验证报文格式的 `SelfieCom`。同名遥控器可能采用不同硬件或协议。
- 程序使用 Windows 的 BthPort 实时 ETW 事件确认按键来源，再发送自定义快捷键。管理员权限用于启动诊断监听和临时停用这只遥控器的媒体节点。程序不上传数据，也不保存蓝牙报文。
- 不同 Windows 版本和蓝牙驱动可能省略 ETW 按键内容。如果持续显示「正在识别圆键来源」或按键无反馈，说明该机的蓝牙诊断路径仍需实测。程序不会自动修改系统的蓝牙日志配置。
- 回归测试验证报文筛选、手势判定、设备状态处理和设置迁移。GitHub CI 无法覆盖实体遥控器和蓝牙适配器组合。

## 开发与构建

需要 64 位 Windows 和 Python 3.12。在仓库根目录运行：

```powershell
python -m unittest -v
python -m pip install -r requirements-build.txt
python -m PyInstaller --onefile --windowed --uac-admin --name MiniRemote selfie_shortcut.py
```

生成文件位于 `dist/MiniRemote.exe`。程序本身只依赖 Python 标准库和 Windows API，PyInstaller 用于发布打包。

## 参与贡献

欢迎提交 Issue 或 Pull Request。报告设备兼容性问题时，请附 Windows 版本、硬件 VID/PID 和复现步骤，并移除蓝牙地址或其他本机标识。修改后请运行 `python -m unittest -v`。

## 许可证

[MIT](LICENSE)
