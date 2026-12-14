# 小智 DSH 增强版部署指南

本项目保留小智原有设备协议、ASR、VAD、TTS、设备绑定和管理后台，通过新增 DSH LLM Provider 将 Agent 任务交给 DeepSeek Harness。

## 支持平台

- Windows x64
- Linux x64
- Linux arm64（以 DSH SDK 对应版本发布的 runtime wheel 为准）

DSH SDK 会安装同版本的 runtime wheel。运行 SDK 不要求系统额外安装 Node.js；管理外部 DSH 插件时仍可能需要 DSH CLI 所要求的包管理工具。

## 1. 安装依赖

进入 `main/xiaozhi-server`，使用项目虚拟环境：

```bash
python -m pip install -r requirements.txt
```

依赖固定为 `deepseek-harness-sdk==0.3.0rc2`。如果 PyPI 当前没有该发行版或目标平台的 runtime wheel，请不要随意升级 SDK 和 runtime 的版本；应选择官方同时发布的 SDK/runtime 配对版本。

## 2. 创建独立 DSH Home

小智服务必须显式指定 DSH Home。建议不要复用个人桌面日常使用的 Home。

Windows PowerShell：

```powershell
$env:DSH_HOME = "D:/xiaozhi-dsh-home"
$env:DEEPSEEK_API_KEY = "你的 DeepSeek API Key"
```

Linux：

```bash
export DSH_HOME=/opt/xiaozhi/dsh-home
export DEEPSEEK_API_KEY="你的 DeepSeek API Key"
```

建议为 DSH 配置独立、受限的工作目录，不要把整个服务器文件系统或个人主目录暴露给 Agent。

## 3. 配置小智

编辑实际运行配置文件（通常是 `data/.config.yaml`），合并以下内容，不要覆盖其他模块配置：

```yaml
selected_module:
  LLM: DSH

LLM:
  DSH:
    type: dsh
    dsh_home: D:/xiaozhi-dsh-home
    workspace: ./dsh-workspace
    profile: sdk
    provider: deepseek-official
    model_name: deepseek-v4-flash
    reasoning_effort: high
    max_tokens: 4096
    # 可选：DSH 请求失败后回退到原版 Provider。
    fallback:
      type: openai
      model_name: 你的备用模型名称
      base_url: https://api.openai.com/v1
      api_key: 你的备用模型密钥
```

Linux 请将 `dsh_home` 改成 Linux 路径。Windows 路径建议统一使用正斜杠。备用 Provider 的 `type` 和配置字段必须与本项目现有 Provider 的配置一致；不需要回退时删除整个 `fallback` 区块。

## 4. DSH Profile 与工具

当前适配器使用公开的 `DeepSeekHarness` / `Session.run()` API，使用小智 WebSocket 连接 ID 作为 DSH Session ID。DSH Profile 的持久化会保存该 Session 日志，但小智当前每次 WebSocket 连接都会生成新的 UUID，因此设备断线重连后不会自动恢复上一连接的 DSH 对话。Agent 的工具、MCP Server、权限策略由指定 DSH Home 中的 `sdk` profile 管理。

- `sdk` 是完整 SDK Profile，包含默认 Agent 能力与权限服务。
- `sdk-minimal` 是最小化组合，能力明显少于完整 Profile。
- DSH 工具不会自动继承小智原有的 JSON Function Calling schema。请在 DSH Profile 中显式安装和配置所需工具/MCP Server。完整 `sdk` Profile 已包含 MCP Manager，可在 `$DSH_HOME/cordis.patch.yml` 中配置 stdio 或 Streamable HTTP MCP Server；配置字段以 DSH MCP Manager 文档为准。
- 本适配器不会把小智 Function schema 伪装成 DSH 工具；当小智进入 function-call 路径时，Agent 仍由 DSH Profile 内部工具完成任务。

## 5. 语音输出与流式限制

DSH Python SDK 的高层 `Session.run()` 提供完成后的 `RunResult`，并通过通知提供已提交的 `assistant/message` 事件。适配器读取该事件的压缩文本 chunk，再交给小智原有的 TTS 流程。

这意味着当前实现能保留 chunk 边界供 TTS 处理，但这些 chunk 是在 DSH 完成并提交消息后取得的，不是模型生成时的实时 token 推送。要实现真正的首 token 实时播报，需要 DSH SDK 暴露公开的实时 assistant stream 通知，或增加受支持的独立协议桥接；不能从已提交消息伪造实时流。

## 6. 安全注意事项

DSH Agent 的 shell、文件、浏览器、MCP 等工具能力取决于所选 Profile 和安装的插件。设备语音输入不应默认获得无限制系统权限。正式部署请：

1. 使用专用系统账户运行服务。
2. 将工作目录限制在专用项目目录。
3. 使用受限 Permission Preset，避免默认授予危险权限。
4. 对文件删除、外部发送、安装软件、系统设置等高影响操作要求显式确认。
5. 不要将 API Key、MCP Token、浏览器会话或个人 DSH Home 提交到 Git。
6. 将 DSH 运行日志、会话日志和用户数据纳入服务器备份与访问控制。

## 7. 故障排查

- `DSH_HOME is required`：检查环境变量或 YAML 中的 `dsh_home`。
- SDK import 失败：确认安装了与当前平台匹配的 `deepseek-harness-sdk` 和 runtime wheel。
- 初始化模型失败：检查 provider、model、API Key 和模型路由是否属于所选 Profile。
- DSH 请求失败：查看 DSH runtime stderr 日志；必要时配置原版 Provider fallback。
- 没有语音回复：检查 TTS 队列、LLM 日志和 DSH 的 `finish_reason`。
- 工具不可用：检查 DSH Home 对应 Profile 的插件与 MCP Server，而不是只检查小智原版插件列表。

## 8. 当前功能边界与后续集成

### 小智原生工具桥接

目前小智原生 `UnifiedToolHandler` 的服务端插件、设备 IoT、设备 MCP、管理端 MCP 接入点等工具仍由原版 function-call 管线执行。DSH Agent 有自己的工具注册与执行体系，两者尚未建立经过权限校验的双向 RPC 桥接。因此不要把“小智原生工具已自动出现在 DSH Agent 工具列表”当作当前版本能力。

推荐的正式桥接方案是为每个已认证设备连接建立短期、随机、不可猜测的 bridge capability，由小智服务端验证设备会话、工具白名单、参数 schema 和危险操作确认，再由 DSH MCP Server 调用该 capability。不得把管理端密钥、设备认证 token 或任意内部 HTTP 地址直接暴露给模型。

### Computer Use

DSH 的 Windows Computer Use 需要在 DSH SDK profile 中安装对应 CUA Provider，并实现面向当前设备会话的用户确认回调。当前适配器尚未把 DSH 的 `on_user_question` 交互安全地映射到小智语音确认流程，因此没有默认开启无人工确认的 CUA。不要通过设置 `DSH_CUA_CONSENT=allow` 绕过用户确认。

### 跨连接会话恢复

当前使用连接 UUID 隔离不同设备会话。要实现设备重连后恢复历史，需要先定义可信的设备/用户会话身份映射、并发连接策略、会话过期和数据隔离规则，再使用 DSH SDK 的 `resume_session()` 显式恢复；不能只把 `device_id` 拼接成 Session ID，否则同一设备多用户或并发连接会共享上下文。
