# Stardew Auto Fish · 星露谷物语自动钓鱼

[中文](#中文) · [English](#english) · **[下载 Windows x64 · Download ZIP](https://github.com/Nalanxingde123/StardewAutoFish/releases/download/v1.0.0/StardewAutoFish-v1.0.0-Windows-x64.zip)** · [Releases](https://github.com/Nalanxingde123/StardewAutoFish/releases)

适用于《星露谷物语》1.6.x。此工具会读取游戏进程内存并模拟输入，使用 AI 辅助制作。  
For Stardew Valley 1.6.x. Reads game memory and simulates input. Made with AI assistance.

## 中文

想自己抛竿、让工具接管钓鱼小游戏，用 **Ctrl+Q**。想连抛竿也交给工具，用 **Ctrl+E**。

| 默认快捷键 | 作用 |
| --- | --- |
| **Ctrl+Q** | 开关自动钓鱼。手动抛竿后，工具在咬钩时提竿，并控制绿色钓鱼条。 |
| **Ctrl+E** | 开关连续抛竿。开启时也会打开自动钓鱼，再按一次只取消连续抛竿。 |

### 工作原理

配套的 `reader/sdvmem.exe` 使用 ClrMD 读取游戏里鱼竿、鱼、绿色钓鱼条、体力和背包的状态。控制器会预测接下来几帧鱼和绿条的位置，比较按住与松开的效果，再模拟鼠标左键或空格。

**只读游戏内存，不写入游戏内存，不截图或识图。** 如果数据失效或游戏窗口与读取的进程不匹配，工具会松开按键，等待恢复。游戏更新或其他模组可能改变数据结构，导致读取失败。

![中文面板，显示快捷键、跟随强度和等待游戏启动状态](docs/preview-zh.png)

*离线界面预览。游戏还没打开时，显示等待游戏启动是正常的。*

### 开始使用

1. 将完整 ZIP 解压到独立文件夹。保留 `_internal` 和 `reader`，双击 `StardewAutoFish.exe`。不需要放进 `Mods`。
2. 启动原版游戏或 SMAPI，载入存档，装备鱼竿，面向水面。确认「内存读取」显示已连接。
3. 让游戏保持在前台，按 **Ctrl+Q** 并手动抛竿，先试钓一次。**Ctrl+E** 可以连续抛竿，背包满或体力不足时会停止连抛。仍需留意时间、菜单和对话框。
4. 点击右上角切换中文和英文。点击快捷键按钮可重新绑定，按 Esc 取消。跟随强度从 1 到 10，建议先用 5。
5. 高级设置中可选择鼠标左键或空格，请与游戏按键匹配。建议保留「仅游戏在前台时动作」，切换程序前先暂停。

### 如果读不到游戏

检查 `reader/sdvmem.exe` 是否存在，游戏与工具是否以相同权限运行。配置和会话日志默认位于 `%LOCALAPPDATA%\StardewAutoFish`，高级设置显示实际日志路径。逐帧 CSV 记录默认关闭，开启后从下一次小游戏开始记录。

### 反馈和致谢

本工具使用 AI 辅助制作。感谢参与测试和反馈的玩家。已通过离线模拟和双语启动检查，尚未在实际游戏中验证本版。请通过 [Issues](https://github.com/Nalanxingde123/StardewAutoFish/issues) 或 <cranekele@gmail.com> 提供游戏版本、是否使用 SMAPI 及面板状态。分享日志前请隐去个人路径。

## English

To cast manually and let the tool handle the fishing minigame, press **Ctrl+Q**. For repeated casting, press **Ctrl+E**.

| Default shortcut | Action |
| --- | --- |
| **Ctrl+Q** | Toggle fishing assistance. After you cast, the tool sets the hook and controls the green bar. |
| **Ctrl+E** | Toggle repeated casting. This also enables assistance. Press again to stop recasting only. |

### How it works

The bundled `reader/sdvmem.exe` uses ClrMD to read the rod, fish, green bar, energy and inventory states from the game process. The controller predicts how the fish and bar will move over the next few frames, compares holding and releasing the button, then simulates left mouse or Space input.

**The tool reads game memory without writing to it or analyzing screenshots.** If readings go stale or the window belongs to a different process, the tool releases its input and waits. Game updates or other mods may change the data structures it relies on.

![English panel showing hotkeys, tracking strength and the waiting state](docs/preview-en.png)

*Offline preview. Waiting for the game is normal before launch.*

### Getting started

1. Extract the whole ZIP outside `Mods`. Keep `_internal` and `reader` beside `StardewAutoFish.exe`. Run the executable and click **English** in the upper right.
2. Launch the game normally or through SMAPI. Load a save, equip a fishing rod and face the water. Check that the memory reader is connected.
3. Focus the game, press **Ctrl+Q** and cast manually for a first test. Use **Ctrl+E** for repeated casting. It stops when your inventory is full or energy is low. Watch the clock and handle menus and dialogs yourself.
4. Click a shortcut to rebind it. Press Esc to cancel. Start with tracking strength 5 on the 1–10 scale.
5. In advanced settings, choose mouse or Space to match your game controls. Keep the focus guard enabled and pause assistance before switching apps.

### Troubleshooting

Check that `reader/sdvmem.exe` is present and both programs run at the same permission level. Settings and logs normally go to `%LOCALAPPDATA%\StardewAutoFish`. Advanced settings shows the actual log path. Per-frame CSV logging defaults to off and starts at the next minigame when enabled.

### Feedback and credits

This tool was made with AI assistance. Thanks to everyone who tests it. Offline simulations and bilingual startup checks passed. Live gameplay testing is pending. Report problems on [GitHub Issues](https://github.com/Nalanxingde123/StardewAutoFish/issues) or email <cranekele@gmail.com>. Include your game version, SMAPI usage and panel status. Remove personal paths from logs before sharing.
