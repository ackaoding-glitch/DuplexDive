# DuplexDive

Linux X11 单步桌面助手。每次调用采集一张截图、窗口标题及可访问性控件信息，通过 WebSocket 交给服务端规划一批动作。当前使用文字指令，支持可选的 Ming TTS 播报，尚未接入语音输入或自动多轮执行。

## 本地运行

使用 Python 3.10+ 和可访问的 X11 会话。安装依赖并在第一个终端启动服务端。

```bash
python -m pip install -e '.[dev]'
# 先在当前终端设置 DUPLEXDIVE_VLM_API_KEY
duplexdive-server
```

默认模型为 glm-4.5v。使用其他兼容接口时同时设置 DUPLEXDIVE_VLM_BASE_URL 和 DUPLEXDIVE_VLM_MODEL。配置从进程环境读取，程序不会自动加载 .env。未设置密钥时服务端返回配置提示。

在第二个终端运行客户端。即使只预览，也会向服务端发送桌面信息，配置密钥后服务端会将这些信息发给模型提供方。请先隐藏敏感内容。服务端默认监听 127.0.0.1:18766，无身份验证，请勿暴露到公网。

```bash
duplexdive-client '屏幕上有哪些窗口？'
duplexdive-client --execute '把鼠标移到屏幕中心'
```

默认只显示计划。使用 --execute 时，检查整批动作后输入 yes，随后有 3 秒切回目标窗口。执行前不会重新核对焦点或画面。Shell 命令使用当前用户权限，规则检查无法识别所有风险。命令输出只在本地显示。

运行 `python -m pytest` 使用模拟桌面及模拟模型验证单步规划和执行确认逻辑。

## 本地语音 API

语音服务独立部署，DuplexDive 只调用 API。更新后重新运行可编辑安装命令以注册新入口。客户端所在机器需要能访问本地服务，播放需要 ALSA 的 `aplay`。

```bash
duplexdive-voice                       # 查询 LingYu 版本并合成测试音频，不播放
duplexdive-voice --say '你好'           # 仅调用 Ming TTS 并播放
duplexdive-client --tts '屏幕上有什么？'  # 将规划器的 say 文本发送给 Ming TTS
```

默认请求 `LINGYU_VERSION_URL=http://127.0.0.1:12347/version` 和
`MING_TTS_URL=http://127.0.0.1:9014` 下的 POST `/v1/tts/stream`。
合成步数由 `MING_TTS_FM_STEPS` 指定，默认 10。音频按 16 kHz 单声道 PCM16LE 流式播放。
版本检查不验证 LingYu 的 WebSocket 鉴权、音频上行或转写功能。
