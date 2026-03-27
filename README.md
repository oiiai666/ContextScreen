# 👁️ ContextScreen (语境视界) : OS-Level AI Vision Agent

一个基于 PyQt6 构建的 Windows 系统级多模态 AI 助手。通过全局热键随时截取屏幕上下文（Context），打破网页端对话框的割裂感，实现工作流中的“所见即问”。

![ContextScreen预览展示1](https://github.com/user-attachments/assets/54444c32-2333-4673-b5ec-385d3d0bd484)

![ContextScreen预览展示2](https://github.com/user-attachments/assets/8345155c-0a62-4f08-bbf2-42f8689b731e)

![ContextScreen预览展示3](https://github.com/user-attachments/assets/e5d4daad-c947-4cf7-baca-df7579e8cd7c)


> **🚀 快速体验：** [点击下载免安装可执行程序 (Release)](https://github.com/oiiai666/ContextScreen/releases/tag/v0.1.0)

---

## 🎮 极速上手指南 (Quick Start)

ContextScreen 采用“后台常驻、用完即走”的极简交互设计。启动程序后，主界面默认隐藏，请通过快捷键唤醒。

### ⌨️ 核心快捷键
* **唤醒提问面板：** `Ctrl + Shift + Space` （无论你处于什么软件中，随时按下即可捕获屏幕并呼出 AI）
* **隐藏当前面板：** `Esc` （或直接点击屏幕暗区 / 点击右上角 ×）
* **彻底退出程序：** `Ctrl + Alt + Q` （或在系统右下角托盘图标处右键退出）

### 🔄 标准使用流程
1. **后台启动**：运行程序（源码或 `.exe`），系统托盘会出现专属图标，程序进入静默监听状态。
2. **一键捕获**：当你在写代码遇到报错、或看到复杂的英文文档时，按下 `Ctrl + Shift + Space`。
3. **配置 API (首次使用)**：
   * 面板弹出后，在下拉菜单中选择你接入的大模型驱动 (Provider)，如 `kimi`、`deepseek` 或 `openai_compatible`。
   * 填入你的 API Key 以及对应的模型名称（如 `kimi-k2.5`）。
4. **提问与解析**：在输入框中打出你的问题（例如：“解释一下终端里这行标红的报错”），按下 `Enter`。ContextScreen 会自动将你的问题与屏幕截图打包发送给 AI，并在面板下方流式输出解答。

---

## ✨ 核心特性 (Features)

* **📸 灵活的视觉流捕获：** 支持截取主屏幕、特定窗口，或动态拖拽框选自定义区域。截图保存在本地，发送完毕后可自动销毁，保护隐私。
* **🧠 多模型路由与智能切换：** 内置 `ProviderRouter`，无缝对接各类前沿大模型。针对部分不支持视觉解析的模型接口，系统具备自动的文本降级防崩溃策略。
* **💾 本地长期记忆 (/remember)：** 在对话框中输入 `/remember 我希望你用中文且精简地回答`，指令将持久化写入本地 `memory.json`，并在未来的每一次呼出中动态注入 AI 的系统提示词中。
* **⚡ 异步架构与丝滑 UI：** 采用多线程隔离网络 I/O 与 PyQt6 渲染主线程；沉浸式全屏半透明遮罩与可拖拽的悬浮球设计，交互流畅无卡顿。

---

## 🛠️ 开发者指南 (Developer Guide)

如果你希望在本地编译或二次开发本项目：

### 1. 环境依赖
建议使用 Python 3.13。在项目根目录执行：
```bash
python -m venv .venv
.venv\Scripts\activate
pip install pyqt6 requests keyboard mss pyinstaller
