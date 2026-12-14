# 小智 DSH 增强版：第一阶段配置

本阶段是在原版小智服务端增加 DSH LLM Provider，不替换原版 ASR、VAD、TTS、WebSocket、设备绑定和管理后台。

## 1. 安装依赖

在 `main/xiaozhi-server` 环境执行：

```bash
pip install -r requirements.txt
```

DSH Python SDK 会安装匹配版本的 DSH Runtime wheel。当前 SDK 支持 Windows x64、Linux x64 和 Linux arm64；不要求系统单独安装 Node.js。请使用 SDK 发布支持的平台与 Python 3.10+。

## 2. 准备 DSH Home

必须为小智服务端指定独立的 DSH_HOME。SDK 不会自动读取用户的 `~/.dsh`。

Windows PowerShell：

```powershell
$env:DSH_HOME = "D:\\xiaozhi-dsh-home"
$env:DEEPSEEK_API_KEY = "你的 DeepSeek API Key"
```

Linux：

```bash
export DSH_HOME=/opt/xiaozhi/dsh-home
export DEEPSEEK_API_KEY="你的 DeepSeek API Key"
```

首次运行前，建议先使用同一 Python 环境验证 SDK 和 DSH Runtime：

```bash
python -c "from deepseek_harness import DeepSeekHarness; print('DSH SDK import OK')"
```

完整 DSH profile、插件、MCP 工具和权限策略由所选 DSH Home 管理。不要把个人桌面日常使用的 DSH Home 直接用于服务器语音设备；建议使用独立账户、独立 Home 和受限工作目录。

## 3. 小智配置

在实际运行配置文件（通常为 `data/.config.yaml`）中增加 DSH Provider 配置，并将 LLM 选择切换到 DSH。以下为配置结构示例；不要覆盖原文件的其他模块：

```yaml
selected_module:
  LLM: DSH

LLM:
  DSH:
    type: dsh
    dsh_home: D:/xiaozhi-dsh-home   # Linux 请改为 /opt/xiaozhi/dsh-home
    workspace: ./dsh-workspace
    profile: sdk
    provider: deepseek-official
    model_name: deepseek-v4-flash
    reasoning_effort: high
    max_tokens: 4096

    # DSH 故障时回退到原版 OpenAI 兼容 Provider。
    # 如果原版使用其他 Provider，type 改成对应目录名，并填写该 Provider 原有配置。
    fallback:
      type: openai
      model_name: 你的备用模型名称
      base_url: https://api.openai.com/v1
      api_key: 你的备用模型密钥
```

请注意：
- YAML 路径建议使用正斜杠，Windows 也可以使用 `D:/...`。
- `DSH_HOME` 或 `dsh_home` 必须设置。
- `fallback` 是可选项；没有配置时，DSH 失败会返回错误，不会悄悄切换模型。
- 上例备用模型是 OpenAI 兼容服务示例，不代表必须使用 OpenAI。
- 不要把密钥提交到 GitHub。

## 4. 第一阶段边界

当前适配器将小智连接的 `session_id` 映射到持久 DSH Session。DSH SDK 的公开 `Session.run()` 返回完成后的 `RunResult`，因此本阶段将完整回复作为一个文本块交给原版 TTS，而不是伪造 token 级流式输出。

DSH 使用自身 SDK profile 中配置的 Agent、工具和 MCP 插件。小智原有的函数调用 schema 尚未自动转换为 DSH 工具；在完成下一阶段的工具桥接前，需要在 DSH profile 中配置等价工具。备用 Provider 则保留原版小智 function-calling 行为。

## 5. 权限与安全

DSH 是实验性 Agent Harness，可能执行命令、读写工作目录和访问已授权资源。请先在隔离目录和测试设备上验证，优先使用受限权限 profile；不要直接给予服务进程管理员权限，也不要把包含个人文件和浏览器会话的 DSH Home 暴露给设备用户。
