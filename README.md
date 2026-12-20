# FrameLog · 游戏性能记录

原名「游戏基线测量 v3」。用于在 Windows 上记录原神与 Apex Legends 的帧时间、CPU 功耗和频率、独显负载及核显休眠情况。无需启动 FrameLight。两者同时使用时可共享 PresentMon 帧流。

## 使用

双击 FrameLog.cmd 或从开始菜单打开 FrameLog。仅打开菜单不会启动记录。

- 选 1 开启记录、启动后台并配置当前账户登录自启。建议在启动游戏前操作。
- 选 2 停止后台并移除 FrameLog 的登录启动项。保留记录偏好及已有报告。
- 选 3 或 4 分别关闭或打开后续游戏的记录偏好，不会启动后台。
- 选 5 查看报告。回车退出菜单。

接电且目标游戏位于前台才采集。切出或拔电暂停，切回继续，游戏进程退出后生成报告。两款游戏合计保留最近五次启动，超过五次时轮换。沿用 %LOCALAPPDATA%\GU605-GameAssist\records，优先查看诊断结果.txt、游玩分段.txt 和帧分析.txt。无需同时启用旧版。

## 采集与依赖

使用已有 Intel PresentMon 服务和项目内匹配的 PresentMonAPI2-IGS.dll，加载前校验 SHA-256。用 Windows 计数器采集 CPU 数据，读取系统报告的核显电源状态。独显使用 NVIDIA NVML。不调用 FrameView SDK，不做 OpenCL 保活，不修改电源策略或即时回放。CPU 包温留空。判断唤醒问题时同时检查 D3 到 D0 的次数及 D0 占比。

启动脚本使用本机已有的 Python 3.12 x64，亦可在 runtime 中提供完整的 python.exe 和 pythonw.exe。只使用标准库。Intel 客户端是本机运行依赖，未纳入版本控制。源码测试可在本目录运行 python -B -S -m unittest discover。
