# FrameLog

**游戏卡顿的那一刻，电脑在做什么？** FrameLog 在 Windows 上记录每一帧的呈现间隔，并把慢帧与附近的 CPU 功耗、P 核频率、独显负载和核显电源状态放在一起。退出游戏后，打开本地报告就能查看卡顿发生的时间和当时的硬件读数。

**What happened when your game stuttered?** FrameLog matches long frame intervals with nearby CPU power, clock speed, GPU load and integrated GPU power states. Review the local report after you quit the game.

[运行准备](#运行准备) · [记录一次游戏](#记录一次游戏) · [怎么看报告](#怎么看报告) · [English](#english)

## 运行准备

FrameLog 面向 Windows x64 上的 Intel 核显与 NVIDIA 独显组合。它只识别 [游戏进程列表](game_platform.py#L9-L10) 中的程序。菜单和报告使用中文，可以独立运行，无需安装 FrameLight。

1. **准备 Python**。下载并解压仓库源码。在项目根目录的 `runtime` 下放置完整的 Python 3.12 x64 运行环境，确认有 `runtime\python.exe` 和 `runtime\pythonw.exe`。项目只用 Python 标准库。[启动脚本](FrameLog.cmd) 优先检查脚本中指定的本机运行环境，再检查 `runtime`，不会自动查找 PATH 中的 Python。
2. **准备帧采集组件**。确认 Intel Graphics Software 配套的 PresentMon 服务正在运行。将匹配的 `PresentMonAPI2-IGS.dll` 从本机 Intel 安装目录复制到 `FrameLog.cmd` 旁。仓库不附带此文件，[读取模块](game_presentmon.py) 会在加载前核对 SHA-256。
3. **确认数据来源**。CPU 数据来自 Windows 性能计数器，独显数据来自 NVIDIA 驱动提供的 NVML。缺少对应计数器或硬件时，部分字段可能留空。CPU 封装温度和帧延迟不在采集范围内。

## 记录一次游戏

1. 接上电源，双击 `FrameLog.cmd`。仅打开菜单可以查看状态，直接回车退出不会改动设置。
2. 选 **1** 开启记录。这会启动后台程序，并为当前账户添加登录自启。进入游戏，在容易卡顿的场景里重复一段熟悉的操作。
3. 只有在接电且游戏位于前台时才会采集。切出游戏或拔掉电源会暂停，恢复条件后继续。**完全退出游戏**后再等片刻，让程序汇总数据。
4. 再次打开菜单，选 **5** 查看记录。如果只想测一次，选 **2** 停止后台并取消登录自启。报告和记录偏好会保留。

菜单 **3** 和 **4** 分别关闭、开启下次游戏的记录，单独使用不会启动后台。报告位于 `%LOCALAPPDATA%\GU605-GameAssist\records`，所有支持的游戏合计保留最近 **5 次**记录。需要长期对比时，请提前把对应文件夹复制到其他位置。

## 怎么看报告

| 想知道什么 | 打开文件 | 重点看哪里 |
| --- | --- | --- |
| 卡顿出现在实际游玩还是加载阶段？ | `游玩分段.txt` | 对比「游玩候选」和「全部前台」的 1% Low 与覆盖率。候选时段是程序估计的范围。 |
| 最明显的卡顿出现在第几秒？ | `诊断结果.txt` | 查看最长的五个呈现间隔及附近读数。这个列表也包含启动和加载。 |
| 是偶发慢帧，还是一段时间都不流畅？ | `帧分析.txt`、`windows.csv` | 按每段内的 10 秒窗口比较。末窗可能不足 10 秒，缺失的帧数据不计入慢帧。 |
| 慢帧附近的硬件读数如何？ | `慢帧对照.csv` | 每个慢帧匹配同一段内距帧间隔中点最近、相差不超过 300 毫秒的样本。用 `sample_delta_ms` 查看偏差。 |

**排查周期性卡顿的例子**　如果画面隔一会儿就顿一下，先在 `游玩分段.txt` 中确认那段时间有足够的帧数据。再看 `诊断结果.txt` 里的核显唤醒次数（D3 → D0）和 D0 占比。打开 `wakes.csv` 和 `慢帧对照.csv`，按 `qpc_ms` 对照唤醒和慢帧时间，查看附近的 CPU 功耗与频率是否也反复下降。

唤醒次数反映状态切换有多频繁，D0 占比反映采样时核显有多常处于工作状态。短暂唤醒可能漏采。即使两组时间多次接近，也无法据此确定是哪个进程唤醒了核显。建议固定画质、路线和供电条件，每次只改一个变量，再比较两次记录。

**没有数据时**　先检查菜单里的后台状态和记录开关，再确认游戏进程、供电和前台条件。已有记录但缺少帧数据时，查看 `stream.csv` 中的错误，并核对 PresentMon 服务和 DLL。硬件字段留空表示没有可用读数。

FrameLog 读取 Windows 报告的核显电源状态，不调用 FrameView SDK，不向核显提交 OpenCL 保活任务，也不修改系统电源策略或 NVIDIA 即时回放设置。

## English

### Before you start

FrameLog targets Windows x64 laptops with Intel integrated graphics and an NVIDIA GPU. Check the [supported process names](game_platform.py#L9-L10) before recording. The menu and report labels are in Chinese. FrameLog runs independently of FrameLight.

1. Extract the repository and place a complete Python 3.12 x64 runtime in `runtime`, including `python.exe` and `pythonw.exe`. Only the standard library is required. The [launcher](FrameLog.cmd) checks its configured local path first, then the project’s runtime folder. It does not search PATH.
2. Make sure the PresentMon service that ships with Intel Graphics Software is running. Copy the matching `PresentMonAPI2-IGS.dll` from your Intel installation into the folder containing `FrameLog.cmd`. The DLL is not bundled. The [reader](game_presentmon.py) verifies its SHA-256 digest before loading it.
3. CPU readings come from Windows performance counters. NVIDIA GPU readings use NVML. Unavailable measurements remain blank. CPU package temperature and frame latency are not collected.

### Record a session

1. Plug in your laptop and open `FrameLog.cmd`. Press Enter to leave without changes, or choose **1** to enable recording, start the background process and set it to run when you sign in.
2. Reproduce the stutter in a supported game. Recording pauses when you switch away or unplug the laptop. It resumes when the game is back in focus on AC power.
3. Quit the game and allow the report to finish. Reopen the menu and choose **5** to browse reports. Choose **2** to stop the background process and remove the sign-in shortcut. Your reports and recording preference stay in place.

Options **3** and **4** disable and enable recording for the next game session. Neither starts the background process. FrameLog keeps the latest **five sessions** across all supported games in `%LOCALAPPDATA%\GU605-GameAssist\records`. Copy sessions elsewhere to keep them longer.

### Read the results

| Question | File | What to check |
| --- | --- | --- |
| Did the hitch happen during gameplay or loading? | `游玩分段.txt` | Compare estimated gameplay (游玩候选) with all foreground time (全部前台). Check coverage and 1% lows. |
| When did the longest frames occur? | `诊断结果.txt` | Find the five longest intervals and nearby readings. Startup and loading are included. |
| Was it a single hitch or a sustained slowdown? | `帧分析.txt`, `windows.csv` | Compare successive 10-second windows. The last window may be shorter. Gaps in capture do not count as slow frames. |
| What was the hardware doing? | `慢帧对照.csv` | Each match uses the nearest sample within 300 ms of the frame interval’s midpoint in the same segment. Check the offset in `sample_delta_ms`. |

**For a recurring hitch**, check frame coverage first. Then compare the iGPU wake count (D3 → D0) with the share of samples in D0. Line up `wakes.csv` and `慢帧对照.csv` by `qpc_ms` and look for repeated dips in CPU power or clock speed near slow frames.

Brief wake-ups can fall between samples. Matching timestamps alone cannot identify which process woke the iGPU. Repeat the same route with the same graphics and power settings, changing one variable at a time.

**Missing data?** Check the background process and recording preference in the menu, then verify the game process, window focus and AC power. If a session has no frame data, check `stream.csv` for errors and verify the PresentMon service and DLL.

FrameLog reads the iGPU power state reported by Windows. It uses neither FrameView SDK nor OpenCL keep-alive workloads. It leaves Windows power settings and NVIDIA Instant Replay unchanged.
