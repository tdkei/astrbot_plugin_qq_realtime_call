# QQ 实时语音通话（AstrBot 插件）

> **作者**：大肥鱼
>
> **AI 生成声明**：本项目的代码、配置、测试与文档由 DeepSeek Harness 中的
> AI 编程助手（`deepseek-flash`）生成和维护。

## 免责声明

本项目与腾讯、QQ、AstrBot 官方无关，也不代表其官方立场；仅供学习研究和个人测试使用。

本插件通过 Windows UI Automation 操作 QQ 桌面客户端，并使用虚拟声卡参与通话；这类自动化使用可能违反 QQ 服务条款，可能导致账号被限制或封禁。使用风险由使用者自行承担。

请遵守当地法律法规及 QQ、AstrBot 的相关协议，并确保已获得通话对方同意；请勿用于商业营销、骚扰、诈骗、未授权录音或其他违法用途。项目作者不对使用本插件造成的账号、数据或其他损失负责。

## 下载

- **GitHub Releases**：[v2.0.1 发布页](https://github.com/tdkei/astrbot_plugin_qq_realtime_call/releases/tag/v2.0.1) ｜ [直接下载安装包](https://github.com/tdkei/astrbot_plugin_qq_realtime_call/releases/download/v2.0.1/astrbot_plugin_qq_realtime_call.zip)
- **备用下载**：[123 云盘](https://1836394578.share.123pan.cn/123pan/g9JfTd-HT5dd) ｜ [夸克网盘](https://pan.quark.cn/s/cb85474e4d3e) ｜ [蓝奏云](https://wwart.lanzout.com/b01d7ht5nc)（密码：`17k6`）
- **源码下载**：[ZIP](https://github.com/tdkei/astrbot_plugin_qq_realtime_call/archive/refs/tags/v2.0.1.zip) ｜ [tar.gz](https://github.com/tdkei/astrbot_plugin_qq_realtime_call/archive/refs/tags/v2.0.1.tar.gz)

> **已通过 AstrBot 审核**：可在 AstrBot 插件市场直接下载。

让机器人在 **Windows 桌面 QQ 的原生语音通话** 中真正“听、想、说”：

```text
对方在 QQ 里说话
   ↓  QQ 调用声音从电脑扬声器播放
   ↓  WASAPI 回环采集（soundcard）
   ↓  VAD 自动判断一句话的开始 / 结束
   ↓  AstrBot STT：Whisper / SenseVoice 等 Provider
   ↓  AstrBot LLM：流式生成回答
   ↓  按句切分
   ↓  AstrBot TTS：GPT-SoVITS（gsv_tts_selfhost）等 Provider
   ↓  播放到虚拟声卡 CABLE Input → CABLE Output
   ↓  QQ 麦克风（设置为 CABLE Output）
   ↓  QQ 语音通话把合成语音直接送入通话
对方在电话里听到回答
```

它**不是**“把文字转成语音消息发出去”。合成语音通过虚拟麦克风进入当前 QQ
语音通话，对方是在电话里直接听到的。

## 支持的 STT / TTS 模型

插件不内置 STT / TTS 模型，直接复用 AstrBot 已启用的 Provider。桌面语音助手另需
本地 CAM++ 声纹模型（见下文「桌面语音助手」）。

| 用途 | 支持范围 | 能力 |
| --- | --- | --- |
| **STT 语音转文字** | AstrBot 所有 STT Provider：`openai_whisper_selfhost`（Whisper 本地模型）、`openai_whisper_api`、`sensevoice_stt_selfhost`（SenseVoiceSmall）、`xinference_stt`、`deepseek_stt_api`、`mimo_stt_api`；以及任何实现 `get_text()` 的第三方 STT Provider | 本地 Whisper 可选 tiny / base / small / medium / large 等模型，并自动启用串行推理保护；也可使用 SenseVoiceSmall。 |
| **TTS 文字转语音（完整功能）** | GPT-SoVITS：`gsv_tts_selfhost`（`gpt_sovits` 类型也兼容） | 任意 GPT / SoVITS 权重 profile、公共情绪参考音频、试听、按实例切换权重和显存清理。 |
| **TTS 文字转语音（基础回退）** | AstrBot 其他 TTS Provider（Edge TTS、Azure TTS、OpenAI TTS、Gemini TTS、DashScope TTS、ElevenLabs、FishAudio、MiniMax、StepFun、火山引擎 TTS、DeepSeek TTS API、MiMo TTS API、GSVI TTS API、Genie TTS 等） | 实现 `get_audio()` 即可合成并播放；不支持情绪参考音频覆盖和 GPT-SoVITS 权重 profile。 |

## 为什么需要 Windows 桌面自动化

QQ 的 OneBot / SnowLuma / NapCat 普通消息接口没有暴露 QQ 原生语音通话的
接听与双向音频。要把 TTS 音频送进通话，插件采用以下组合：

- **QQ 通话控制**：用 Windows UI Automation 查找桌面 QQ 的聊天窗口、通话
  窗口，点击拨号 / 接听 / 挂断；拨号按钮找不到时使用可配置坐标回退。
- **获取对方语音**：采集 QQ 通话声音所播放到的扬声器的 WASAPI 回环。
- **送入合成语音**：把 TTS 播放到虚拟声卡，并把 QQ 的麦克风设为该虚拟声卡
  的录音端。

因此通话功能要求 Windows 桌面 QQ 处于已登录、可见、可交互的状态。
AstrBot 和 QQ 必须在同一个 Windows 登录会话中（不能把 AstrBot 作为无桌面
的服务运行）。

## 功能

- **STT**：通过 AstrBot Provider 接口支持 Whisper、SenseVoice 等，详见上方
  「支持的 STT / TTS 模型」。
- **TTS**：GPT-SoVITS（`gsv_tts_selfhost`）支持完整功能；其他 AstrBot TTS
  Provider 可通过 `get_audio()` 基础回退。
- **流式对话**：LLM 边生成边按句送入 TTS，不必等整段回答生成完。
- **VAD 自动断句**：WebRTC VAD；缺少依赖时回退到能量 VAD。
- **开口打断（barge-in）**：仅在助手音频**正在播放**时，用户开口才会立刻停止
  播放并取消当前回复；等待 LLM/TTS 合成时的说话只排队，不会再丢掉即将播出的
  回答。
- **自动监听来电**（可选）：识别到白名单来电窗口后启动音频会话；可选手动接听
  或自动点击“接听”。
- **外呼**：主人私聊说“给我打电话”，或发送 `/voicecall call`，机器人通过
  桌面 QQ 拨打主人，并把机器人 QQ 的通话声音采集下来。
- **LLM 主动拨号工具**：注册 `start_qq_voice_call` 工具，模型可以在主人私聊
  中自行决定发起 QQ 语音通话；默认开启，可在插件配置中关闭
  `llm_tools.enable_outgoing_call`。
- **AstrBot 人格与长期记忆**：通话中的 LLM 可以复用当前 AstrBot 会话的人格
  提示词，并调用 angel_memory 等记忆插件的上下文注入钩子；人格或记忆获取失败
  会自动回退，不中断通话。
- **LLM 挂断工具**：通话中模型可以调用 `end_qq_voice_call` 结束通话；该工具
  只在主人私聊且当前有通话时暴露。真正挂断前会再用同一人格和上下文生成并
  播放一次最后的告别回答，说完后才停止音频并尝试点击 QQ 挂断；手动
  `/voicecall hangup` 命令仍然立即挂断。
- **情绪参考音频**：支持在句首用 `[开心]` / `<emo:开心>` 标注情绪，调用
  GPT-SoVITS 时切换对应参考音频；公共列表的每条可用 `match_instances` 多选
  匹配已有实例，列表按「情绪名 · 匹配实例」显示；参考音频时长必须在 3~10 秒
  之间（含边界）；标签不会进入 TTS 文本或历史。
- **按机器人实例区分 TTS**：`tts.profiles` 按 self_id / 当前人格名匹配机器人
  实例，分别使用自己的 GPT/SoVITS 权重；切换有互斥锁与已加载缓存，连续不同
  实例的合成自动换回对应权重。情绪参考按公共列表里的匹配实例过滤。
- **插件控制台（WebUI）**：AstrBot 插件扩展页提供实时状态、通话对象、字幕、
  Profile 管理、权重文件浏览、目录导入和试听；右下角悬浮的蓝底白字“保存”
  按钮统一保存全部更改并热重载，有未保存更改时离开会弹出确认提示。
- **统一日志**：所有模块均使用 `from astrbot.api import logger`，日志由
  AstrBot 原生日志系统统一展示。
- **参考音频编辑（FFmpeg）**：WebUI 可按节点查看参考音频的 RMS / 峰值音量
  （dBFS），用 FFmpeg 裁剪区间、调整音量增益，结果必须为 3~10 秒；可另存为
  新文件或覆盖原文件（自动备份）。未检测到 ffmpeg 时会弹窗征得同意，再用
  `pip install imageio-ffmpeg` 自动安装到 AstrBot 的 Python 环境。
- **原生 Windows 文件选择**：情绪参考音频的路径字段改为只读，点击“选择文件…”
  会在 AstrBot 所在 Windows 桌面弹出系统自带的“打开”文件窗口（按当前参考目录
  作为初始位置、当前文件名预填），选择后自动填回路径并显示时长校验结果，不再
  依赖手工输入路径。取消窗口不会改动原路径。
- **结构化通话对象**：会话状态包含 `peer.qq / display_name / relation / source`，
  状态、日志、字幕、LLM 提示词与 WebUI 都显示「正在与谁通话」。来电可按
  `caller_aliases` 补全 QQ 号，无法确认的来电默认不自动进入 AI 会话。
- **多机器人实例隔离**：状态、字幕、历史、profile、权重缓存和按实例解析的
  人格/记忆 umo 分开保存；多个实例只能有一个真实通话占用全局音频设备，第二个
  实例会收到明确的占用提示。
- **通话内容回写记忆**：每轮完成的通话先异步写入 AstrBot 当前会话历史，并在
  内存中缓冲；整通通话结束后把完整对白一次交给已适配的记忆插件（Angel Memory、
  LivingMemory、我会牢牢记住你）反思，由记忆插件决定写入或更新哪些长期记忆
  （`record_to_memory` 默认开启）。空文本、错误提示、被抢话打断的半句和重复
  轮次不进入反思。
- **自检**：`/voicecall selftest` 用本地 TTS 合成一句话，再用本地 STT 回听，
  验证两台本地模型和插件调用路径。
- **桌面语音助手**（可选、默认关闭）：后台常驻麦克风、自定义 2～10 字唤醒词
  （可用不同唤醒词选择不同机器人实例）、本地声纹验证、15 秒追问窗口、默认关闭的
  「其他应用使用麦克风时仍唤醒」开关，以及可选的完整 AstrBot Agent 能力。详见下文
  「桌面语音助手」。
- **语音消息备用模式**（可选、默认关闭）：QQ 语音消息 → STT → LLM → TTS →
  发送一条 QQ 语音消息。不依赖通话窗口，适合先验证模型链路。

## 桌面语音助手（v2.0.0，可选，默认关闭）

除 QQ 通话外，插件还可以作为本地常驻桌面语音助手运行：使用麦克风采集语音，
通过自定义唤醒词开始对话，使用本地声纹确认说话人，再由 LLM/TTS 用桌面扬声器
或耳机回答。

> **后台麦克风声明：** 开启后语音助手会在后台**常驻占用所选麦克风并持续监听**，
> 用于本地 VAD、唤醒词检测和声纹验证；不是只在检测到说话时才临时打开麦克风。
> 只有关闭语音助手、关闭插件或卸载后才会释放。启用前请确认所选麦克风是你
> 希望长期占用的设备，且知道本机其他程序可能无法同时使用该设备。

### 对话流程

```text
待机
  → 本地 VAD + 本地 STT 识别
  → 默认：其他应用正在使用麦克风 → 忽略本轮（可开启开关允许）
  → 命中已配置的 2～10 字唤醒词（映射到目标机器人实例）
  → 对这段语音做本地声纹验证（唤醒词始终验证）
      失败 → 静默丢弃
      通过 → 进入已唤醒状态
  → 听取指令
  → 默认对整句再次做本地声纹验证（verify_after_wake=true）
      失败 → 静默丢弃，不调用 LLM / 工具
      通过 → 才把文本交给 LLM / 工具并播放 TTS
  → 回答后保留 15 秒后续窗口
      verify_after_wake=true：每一句仍重新验证声纹
      关闭后：窗口内后续指令不再重新验证说话人
      超时回到待机
```

- **唤醒词始终必须通过已登记声纹验证**。`assistant.verify_after_wake` 默认
  `true`，回答后的每个后续指令都会再次验证；关闭后被唤醒窗口内的后续指令不再
  验证说话人。关闭该选项时必须先阅读风险警示，等待 5 秒后才能确认。
- 唤醒词长度必须为 **2～10 个字**，推荐 3 个字以上。2 个字允许保存，但页面会
  提醒更容易被日常对话误触发，并且声纹样本更短、验证更不稳定。
- **只保存一份本地声纹**，不能给多人分别建立档案。
- 声纹验证只在高置信度时放行。失败时的音频、文本、声纹特征和比对结果不保留、
  不写进记忆；可以记录不含这些数据的通用错误/告警日志（例如“声纹验证未通过”），
  便于排查，但不会记录音频、转写文本、声纹特征或相似度分数。
- 关闭唤醒后的声纹复核后，同一环境中的其他人也可能在追问窗口内使用助手，并可
  通过连续指令延长窗口；开启工具时风险更高。除非了解相关风险，否则请保持开启。
- 助手与 QQ 通话互斥：QQ 通话进行时会自动暂停桌面助手，通话结束后恢复。
- 控制台提供「导出错误报告」。报告包含版本、系统/设备信息、当前状态和通用错误
  告警；**不包含音频、转写文本、声纹特征、声纹向量、相似度分数或声纹档案内容**。

### 本地声纹模型

声纹提取使用本地 CAM++ 模型。`requirements.txt` 已加入 `sherpa-onnx`；模型
文件不随插件仓库分发，需要自己下载：

`3dspeaker_speech_campplus_sv_zh-cn_16k-common.onnx`

默认路径为 AstrBot 的插件数据目录下：

```text
<插件数据目录>/assistant/models/3dspeaker_speech_campplus_sv_zh-cn_16k-common.onnx
```

也可以用 `assistant.voiceprint_model_path` 指定本地绝对路径或相对插件数据目录
的路径。模型下载页：
[sherpa-onnx speaker-recongition-models](https://github.com/k2-fsa/sherpa-onnx/releases/tag/speaker-recongition-models)。
模型文件只从本地加载，不会被上传。

### 启用与声纹录入

1. 在插件配置中展开 `assistant`，添加唤醒词及机器人实例映射，填写麦克风设备、
   输出设备和 `follow_up_seconds`（默认 15），把 `enabled` 设为 `true`。
2. 打开通话控制台网页，在「桌面语音助手」区域确认状态：
   - 模型是否就绪
   - 是否已登记本地声纹
   - 当前是待机、已唤醒、处理中、通话中暂停还是配置错误
3. 点击「授权并录入声纹」（麦克风录入）：
   - 先弹出授权提示框，列出采集范围、只在本机保存、原始录音丢弃、可删除等说明
   - 「确认」按钮倒计时 **10 秒**，结束前不能点击
   - 取消、关闭弹窗或刷新页面都不会开始录音
   - 倒计时结束后确认，先录制约 5 秒为第 1 段；此时**只暂存在内存，不会提取或
     保存声纹**
   - 录制后页面显示「麦克风多段录入」区域：可点击「继续录入」再录约 5 秒，最多
     **8 段**；点击「不再录入，提取声纹」后才会把各段分别提取后平均并保存为一个
     声纹；点击「取消本次录入」会立即丢弃暂存录音
   - 录制音频只在内存中用于提取声纹；提取完成、取消、重新打开授权提示框或删除
     声纹后立即丢弃；只保存归一化声纹特征到插件本机数据目录
   - 如果第 1 段录制失败，且最初确认的授权仍在有效期内（从首次确认起 10 分钟内），
     页面会显示「重新录入」按钮。点击后无需再次同意授权，会先再录第 1 段，仍需
     点击「不再录入，提取声纹」才会保存；每次失败后的重试授权都会轮换，但不会
     延长原始截止时间。重新打开授权提示框、删除声纹或插件重新加载后，旧的重试
     授权失效；成功录入后也不会保留。点击「授权并录入声纹」重新授权仍会走完整
     的 10 秒倒计时。
   - 如果已有一段录音后某次「继续录入」失败，已录段仍会保留在内存中，可以再次
     「继续录入」，也可以直接「不再录入，提取声纹」
4. 可在同一区域随时「删除本地声纹」；删除后语音助手不会响应，直到重新授权录入。
5. 重新录入会覆盖原来的唯一一份声纹，并重新走完整授权倒计时。

### 麦克风多段录入

确认声纹授权并录完第 1 段后，控制台会显示「已录 N / 8 段」和三个按钮：

- 「继续录入」：再录一段约 5 秒，追加到本次内存中的录音组；最多 8 段
- 「不再录入，提取声纹」：确认不再继续录入；此时才逐个提取各段归一化声纹特征，
  等权平均并重新归一化后，覆盖保存为本机唯一的一份声纹
- 「取消本次录入」：丢弃本次内存中的全部录音样本，不提取、不保存，授权令牌失效

原始录音在内存中暂存，不会写入磁盘；提取成功或取消后立即丢弃。整个多段录入和
最终确认需在首次授权后的 10 分钟内完成。等待期间语音助手会恢复运行，点击「继续
录入」或最终提取时会短暂停止以避免与麦克风录音冲突，结束后恢复。

### 用音频文件提取声纹（可多条）

控制台「用音频文件提取声纹」区域可选择本地音频文件，不再只能依赖麦克风实时录音：

- 支持 WAV、MP3、FLAC、OGG、M4A、AAC、WMA；一次最多 **8 条**、每条不超过
  **60 秒**、合计不超过 **120 秒**，单个文件不超过 50 MB。每条文件需要至少有
  0.5 秒可被本地 VAD 判定的清晰语音。
- 点击「选择音频文件」会打开 Windows 文件多选窗口，可多次追加；每条都有「试听」
  和「移除」。试听由后端仅在内存中解码为 16 kHz 单声道 WAV 后交给浏览器播放，
  同样不保存音频副本。
- 点击「用所选音频提取声纹」后会先弹出与麦克风录入相同的 **10 秒授权确认**。
  确认后只在内存中读取所选文件、逐个提取归一化声纹特征，再取平均并归一化成一个
  声纹保存到本机；不会保存每个文件各自的声纹档案。
- **不会修改、复制或删除您选择的原文件；不会创建音频副本；插件只保存最终的一个
  声纹特征。** 解码后的音频只在提取过程中占用内存，完成后立即丢弃；非 WAV
  格式如果使用 FFmpeg 解码，可能短暂使用系统临时目录，并在返回前自动删除。
  音频文件提取失败后需要调整文件并重新完成授权确认（「重新录入」免授权重试仅
  适用于麦克风录入失败）。
- 音频文件方式同样需要您有权使用其中的声音；请使用清晰且主要只有本人的语音。
  授权前不会读取所选音频用于提取。

### 唤醒词与机器人实例映射

没有默认或单独的唤醒词；`assistant.wake_word_instances` 是唯一的唤醒词配置。
每个唤醒词都必须映射到一个机器人实例。它对应 AstrBot 配置中的模板列表，也可在
通话控制台「桌面语音助手」区域的「唤醒词与机器人实例」中点击「添加唤醒词」，
填写唤醒词并选择机器人实例后保存。`instance` 填通话控制台列出的实例 key 或
self_id（通常就是 QQ 号）。旧的 `assistant.wake_word` 配置不再读取，保存时会
从配置中移除。

- 启用助手时至少需要一条映射；关闭时可暂时留空。每条映射的唤醒词都必须为
  **2～10 个字**，所有唤醒词必须互不重复；2 个字的唤醒词会显示误触发和声纹
  样本更短的提醒。保存时后端会校验，非法、重复或空实例的映射返回错误；最多
  32 条映射。多个唤醒词可以指向同一个实例。绕过页面启用却没有映射时，助手会
  以配置错误状态停止。
- 本地 STT 转写后，只会在已配置映射的唤醒词中匹配；有重叠时优先匹配最长的
  唤醒词。同一句话里唤醒词后直接跟指令也会先切换实例，再处理指令。
- 对中文唤醒词还启用保守的拼音近音容错：可容忍个别近音字（如「住手1」匹配
  「助手1」、「住手2」匹配「助手2」）和漏掉一个中间音节（如「助1」匹配
  「助手1」）。首音节
  必须一致，也不把末尾漏字当作漏音节，避免把唤醒词后面的指令吞掉；命中后仍必须
  通过本地声纹验证。
- 切换只在唤醒词通过本地声纹验证之后发生。声纹验证失败不会切换实例；如果映射
  指向的机器人实例当前无法解析，本轮会记录通用告警并忽略，不会悄悄改用另一个
  实例。
- 切换后，人格 / 提示词、主人会话身份、TTS profile 与权重等会改用所选实例；
  未开启完整能力时，插件本地对话历史按实例分别保存，切回该实例会继续原来的
  本地历史。开启完整 AstrBot Agent 能力时，使用所选实例的 AstrBot 主人会话
  UMO、Agent 历史和 Agent hooks；TTS 也按所选实例匹配。
- 追问窗口保持当前选中的机器人实例，直到超时或下一次唤醒词重新选择。语音助手
  仍只有一个麦克风会话和一份本地声纹档案；映射只是选择已有的 AstrBot 机器人
  实例，不会创建新实例，也不会绕过实例对应的权限或连接状态。

### 其他应用使用麦克风时是否仍可唤醒

`assistant.microphone_use_mode` 是四选一规则，控制台「其他应用占用麦克风时」下拉
菜单对应以下选项，保存后热重载：

- `allow_all`「其它应用占用时允许唤醒」：检测到其他应用占用麦克风时仍可唤醒和处理
  对话。
- `block_all`「其它应用占用时不允许唤醒」（默认）：检测到其他应用占用麦克风时
  暂停麦克风采集，不读取音频、不进行新的转写，也不唤醒或处理已唤醒窗口内的追问。
- `blacklist`「部分应用占用时不允许唤醒」：只有黑名单生效，控制台也只在选中该
  选项时显示黑名单输入框。任一占用应用命中黑名单就暂停麦克风采集；否则允许采集。
- `whitelist`「部分应用占用时允许唤醒」：只有白名单生效，控制台也只在选中该
  选项时显示白名单输入框。任一占用应用命中白名单就允许采集；否则暂停麦克风采集。

规则不允许采集时，后台状态监视会关闭实际的麦克风采集设备（约每 0.5 秒检查一次
占用状态），暂停期间不再读取音频，也不把音频送入 VAD / STT；恢复允许后会重新
打开设备并清空 VAD 缓存。暂停只关闭采集，不销毁当前会话，因此已有会话状态和
本地历史继续保留。状态区会显示「其他应用占用，已暂停采集」，不再显示为普通待机。
在极短的检测切换窗口内，仍保留 STT 后的占用兜底检查，避免漏掉并发语音。

两个名单字段 `assistant.microphone_use_whitelist` 和
`assistant.microphone_use_blacklist` 都是可选的字符串列表，默认空；每个名单最多
64 项，单项不超过 128 个字符。每行填一个占用麦克风的应用名或进程名，不区分
大小写，可以填 `QQ.exe` 或 `QQ`，也可以直接粘贴程序路径（只取文件名），不支持
通配符。当前检测到的占用应用名会显示在控制台状态区。切换模式不会删除另一个
名单中已填写的内容；只有切回对应选项时，它才会重新显示并生效。

不知道进程名时，可点击名单下的「从当前窗口选择黑名单应用」或「从当前窗口选择
白名单应用」：弹窗会列出当前可见顶层窗口的标题和对应进程名，勾选一个或多个窗口
后即可把进程名追加到当前名单（自动去重），添加后仍需点击保存。窗口列表只在本机
读取并返回当前已认证的控制台会话，不持久化窗口标题、不上传；只列出可见且有标题
的应用窗口，忽略工具窗口、隐藏窗口和本插件进程。

没有其他应用占用麦克风时不受这些选项限制。检测通过 Windows Core Audio 的捕获
会话和进程 ID 区分是否由其他应用使用；如果 Core Audio 不可用，回退到本机
Windows 麦克风使用记录作近似判断，并过滤已退出的进程和本进程树。检测只读取本机
系统状态，不读取、不保存这些应用的音频，也不会上传。不会把插件自己的后台聆听
误判为其他应用。Windows 的共享麦克风通常允许多个应用同时采集；如果其他应用以
独占模式占用麦克风，或设备/驱动不支持共享，仍可能无法采集。

旧版 `assistant.allow_other_microphone_use` 配置会自动迁移：开启时对应
`allow_all`（有黑名单则对应 `blacklist`），关闭时对应 `block_all`（有白名单则
对应 `whitelist`）。为避免 AstrBot 在读取时清理旧配置，schema 中仍保留该兼容
字段并标注「旧版兼容」，控制台不再显示它；之后以 `microphone_use_mode` 为准。

### 可选：使用完整 AstrBot Agent 能力

`assistant.enable_tools` 默认关闭，也可在控制台「允许语音助手使用完整 AstrBot
能力」复选框单独开关；保存后会热重载。唤醒词始终要过声纹，默认后续指令也逐句
复核；未通过验证的语音不会进入 LLM 或 Agent。若关闭 `verify_after_wake`，被唤醒
窗口内的后续指令也会获得这些能力，请配合保持复核开启。

- 开启后，通过验证的语音指令会交给 AstrBot 当前主人会话的 **Agent Runtime**
  （`context.agent.run_turn`）处理，沿用该会话当前配置的人格、历史、插件 / MCP
  工具、skills、知识库、搜索、computer use、Agent hooks 等能力；受 AstrBot 的
  `provider_settings.enable`、插件范围、工具权限和 Agent 配置约束，不是新的
  绕过权限通道。
- 使用 AstrBot 自身工具循环和 `agent.config.misc.max_steps` 上限（默认 128），
  不再由本插件限制为 4 轮。本插件注册的 `start_qq_voice_call` /
  `end_qq_voice_call` 也会按 AstrBot 的插件工具配置照常暴露和执行（其主人身份、
  当前通话状态等检查仍生效）。
- AstrBot 运行时以 `send_to_user=False` 运行当前会话的 Agent，避免它自动把回复
  发送到 QQ；插件读取最终 `TurnResult.text` 后交给自己的 TTS 朗读。
- 本插件的错误报告不包含 Agent 内部的工具参数、工具结果或对话文本。完整 Agent
  模式下，AstrBot Agent Runtime、Agent hooks 及其调用工具各自的日志/记忆行为
  遵循 AstrBot 与对应插件的配置；它们可能记录转写、工具调用或回复，受 AstrBot
  自身日志配置控制，不等同于本插件的脱敏日志。
- **完整能力模式会使用并写入当前主人会话的 AstrBot 会话历史，并运行该会话的
  Agent hooks。** `assistant.memory_enabled`、`assistant.system_prompt` 等本插件
  旧式语音回写/提示词开关只控制未开启完整能力时的自建管线；开启后以 AstrBot
  Agent 的人格、历史、记忆 hooks 与工具配置为准。
- 旧版 AstrBot 没有公开 Agent Runtime API 时，会降级为仅当前已激活的插件 / MCP
  FunctionTool 工具，仍使用本插件的语音提示词与最多 4 轮工具循环。界面会显示
  「已降级为仅插件 / MCP 工具」。

在未开启完整 AstrBot Agent 能力（`enable_tools=false`）的自建语音管线中，启用
`assistant.memory_enabled`（默认 `false`）后，只有成功唤醒（唤醒词已通过声纹
验证）并成功完成的助手对白才会按现有记忆插件流程写入长期记忆。它需要已有主人
会话上下文；缺少该上下文时网页会提示记忆写入暂不可用。开启完整能力后，会话
历史和 Agent hooks 改由 AstrBot 的当前会话配置管理，见上一节。

### 语音助手配置字段

| 字段 | 默认值 | 说明 |
| --- | --- | --- |
| `assistant.enabled` | `false` | 启用后会在后台常驻占用所选麦克风并等待唤醒词。 |
| `assistant.wake_word_instances` | `[]` | 唯一的唤醒词配置：唤醒词到机器人实例的映射列表（`wake_word`、`instance` 两项）。没有默认唤醒词；启用助手时至少一条，所有唤醒词必须互不重复。 |
| `assistant.follow_up_seconds` | `15` | 回答后的追问窗口，范围 5～60 秒；开启 `verify_after_wake` 时窗口内每句话仍会重新验证声纹。 |
| `assistant.input_device` | 空 | 麦克风设备名或唯一子串；留空使用系统默认设备。 |
| `assistant.output_device` | 空 | 输出设备名或唯一子串；留空使用系统默认扬声器。 |
| `assistant.memory_enabled` | `false` | 仅在未开启完整能力时控制旧式语音管线的长期记忆回写；完整能力模式以 AstrBot Agent 配置为准。 |
| `assistant.verify_after_wake` | `true` | 唤醒后是否继续在追问窗口逐句校验声纹；关闭时需阅读风险警示，5 秒后才可确认。 |
| `assistant.enable_tools` | `false` | 允许助手使用完整 AstrBot Agent 能力（人格、历史、工具、skills、知识库、搜索、computer use、hooks 等）；旧版 AstrBot 降级为仅插件 / MCP 工具。 |
| `assistant.microphone_use_mode` | `block_all` | 其他应用占用麦克风时的规则：`allow_all`（允许唤醒）、`block_all`（不允许唤醒并暂停采集）、`blacklist`（部分应用占用时不允许唤醒并暂停采集）、`whitelist`（部分应用占用时允许唤醒）。旧 `allow_other_microphone_use` 配置会自动迁移。 |
| `assistant.microphone_use_whitelist` | `[]` | `microphone_use_mode=whitelist` 时生效的白名单；任一占用应用命中即允许唤醒。应用/进程名不区分大小写，可省略 `.exe`。 |
| `assistant.microphone_use_blacklist` | `[]` | `microphone_use_mode=blacklist` 时生效的黑名单；任一占用应用命中即阻止唤醒。应用/进程名不区分大小写，可省略 `.exe`。 |
| `assistant.voiceprint_threshold` | `0.45` | 本地声纹余弦相似度阈值，范围 0～1；越高越严格，也更容易误拒本人。控制台可直接调整。 |
| `assistant.voiceprint_model_path` | 空 | CAM++ 声纹模型的本地路径；留空时使用插件数据目录下的默认路径。 |
| `assistant.system_prompt` | 内置助手提示词 | 未开启完整能力且未取得 AstrBot 人格时使用的语音助手系统提示词；完整能力模式使用 AstrBot 会话人格/配置。 |

如果本人声音经常被声纹拒绝，可以降低 `assistant.voiceprint_threshold`，或用清晰、
正常音量的连续语音重新录入声纹。阈值越低越容易放行，请自行权衡便利性与误识别
风险；声纹不是高强度身份认证。

### 云端 STT 隐私提示

- 语音助手**只支持本地 STT**。当前唤醒词检测、声纹验证和指令转写要求本地处理；
  如果 `providers.stt_provider_id` 选择的是云端 STT，语音助手不会启动，并显示
  原因。
- 通话部分仍允许使用任意已配置的 STT Provider，但选择云端 STT 时，**你和通话
  对方的语音都会发送给第三方服务，可能被留存或处理，存在隐私泄露风险**。
  设置项的说明文字会警告；打开通话控制台时，页面顶部也会显示隐私提示条。想保证
  音频不出本机，请改用本地 `whisper_selfhost` 或本地 SenseVoice 等 STT。
- 语音助手页面不会把云端 STT 的提示文案当作“已本地处理”；只有本地 STT +
  本地声纹才属于纯本地语音链路；LLM/TTS Provider 仍由你自行选择，可把转写文本
  发送给云端 Provider。

## 环境要求

| 项目 | 要求 |
| --- | --- |
| 系统 | Windows 10 / 11 |
| QQ | 桌面版 QQ NT，机器人账号已登录；有可交互桌面 |
| AstrBot | 4.28 及以上（本插件在 4.30.5 上开发与测试） |
| 消息平台 | aiocqhttp（SnowLuma / NapCat 等 OneBot v11 实现）；用于收发命令 |
| STT | AstrBot 已启用任一可用的 STT Provider（如 `sensevoice` 的 SenseVoiceSmall 或本地 Whisper），并在插件 `providers.stt_provider_id` 填写其 ID |
| TTS | AstrBot 已启用任一可用的 TTS Provider；GPT-SoVITS（`gsv_tts_selfhost`）支持完整功能 |
| 虚拟声卡 | 例如 [VB-Audio Virtual Cable](https://vb-audio.com/Cable/)，产生 `CABLE Input` / `CABLE Output` |
| Python 依赖 | 由插件 `requirements.txt` 自动安装：aiohttp、soundcard、soundfile、webrtcvad-wheels、uiautomation、pywin32、psutil、numpy、sherpa-onnx、pycaw、pypinyin |
| 桌面语音助手（可选） | Windows 麦克风与扬声器/耳机；本地 CAM++ 声纹 ONNX 模型；本地 STT（`providers.stt_provider_id` 必须指向本地 Provider） |
| 可选 | ffmpeg（TTS 输出不是标准 WAV 时用于解码；也是参考音频编辑和节点音量分析的必需工具）。未安装时 WebUI 会先弹窗征得同意，再用 pip 安装 `imageio-ffmpeg`。 |

> 虚拟声卡只用到一个方向的回路：**TTS → CABLE Input → CABLE Output → QQ
> 麦克风**。对方声音的采集使用正常扬声器的回环，不使用这个虚拟声卡，因此 TTS
> 不会被插件自己采集。QQ 的扬声器请设为正常扬声器，不要设为 CABLE Input。

## 安装

1. 打开 AstrBot WebUI → 插件管理 → 安装插件，上传
   `astrbot_plugin_qq_realtime_call.zip`。
2. 启用 **QQ 实时语音通话**。
3. 等待依赖安装完成；如有提示，重启 AstrBot。也可以在 AstrBot 使用的 Python
   环境中手动安装依赖：

   ```powershell
   <AstrBot的python.exe> -m pip install -r requirements.txt
   ```

4. 进入插件设置页，按下一节填写配置。

## 配置（最少需要改的项目）

### 1. 基本与 Provider

```yaml
enabled: true
owner_qq: "你的QQ号"
providers:
  stt_provider_id: "whisper_selfhost"
  tts_provider_id: "gsv_tts"
  llm_provider_id: ""          # 留空 = AstrBot 当前对话 Provider
conversation:
  persona_mode: "astrbot_persona" # 默认；也可设为 "default"
  include_memory: true
```

- `stt_provider_id` 填 AstrBot 中语音转文字 Provider 的 **ID**，不是显示名。
  留空或找不到时，插件会优先自动选择 `openai_whisper_selfhost` 类型或 id 为
  `whisper_selfhost` 的 Provider。
- **云端 STT 隐私警告**：如果选择云端 STT，你和通话对方的语音都会发送给第三方
  服务，可能被留存或处理，存在隐私泄露风险；设置项和通话控制台顶部会提示。
  桌面语音助手**只接受本地 STT**，当前识别的 Provider 类型为
  `openai_whisper_selfhost` 或 `sensevoice_stt_selfhost`；使用其他类型（包括
  云端类型）时助手会拒绝启动。
- `tts_provider_id` 类似。找不到时优先选择 `gsv_tts_selfhost` /
  `gpt_sovits` 类型的本地 TTS。
- 即使 AstrBot 全局“自动 TTS 回复”是关闭的，插件仍会直接调用 TTS Provider；
  只要 Provider 已启用即可。
- `persona_mode` 默认 `astrbot_persona`：通话人格优先使用 AstrBot 当前会话
  的人格提示词；解析不到或为空时回退到 `conversation.system_prompt` 并记录
  warning。设为 `default` 时只使用原始 `system_prompt`，行为与旧版一致。
- `include_memory` 默认 `true`：在人格模式下尝试调用记忆插件的
  `OnLLMRequestEvent` 注入钩子（插件名称/描述含 `memory` / `记忆`，例如
  `angel_memory`）。取不到、超时或出错会自动跳过，不会中断通话。
- 人格按主人最近一条 QQ 私聊消息的 UMO 解析；没有可用事件时使用 AstrBot
  默认人格。来电前主人的最近聊天会作为会话依据。

### 2. 音频

```yaml
audio:
  capture_mode: "loopback"
  loopback_speaker: ""         # 留空 = Windows 默认播放设备（QQ 通话声音在哪就填哪）
  output_device: "CABLE Input" # TTS 的输出目标，必须是 QQ 麦克风监听的虚拟声卡播放端
  input_device: ""             # 仅 capture_mode=microphone 时使用
```

Windows 声音设置 / QQ 设置应满足：

- QQ 的 **扬声器（通话播放设备）**：正常扬声器或耳机，即
  `loopback_speaker` 指向的设备（留空时是 Windows 默认播放设备）。
- QQ 的 **麦克风（通话录音设备）**：`CABLE Output`。
- 插件 `audio.output_device`：`CABLE Input`。
- 不要把 QQ 扬声器设成 `CABLE Input`，否则通话声音会被送回麦克风。

在插件设置里不确定设备名称时，使用 `/voicecall devices` 查看插件实际能看到的
设备名。不同机器上虚拟声卡名称可能是“CABLE Input (VB-Audio Virtual Cable)”，
`output_device` 填其中的 `CABLE Input` 即可（插件按不区分大小写的精确/子串匹配）。

### 3. 外呼聊天窗口

外呼需要机器人的桌面 QQ 中已经打开了与主人的一对一聊天 **独立窗口**：

```yaml
windows_call:
  outgoing:
    contact_title: "主人的备注或昵称"
    use_uia: true
    dial_button_names: ["语音通话", "语音电话"]
    fallback_offset_from_right: 285
    fallback_offset_y: 84
    timeout_seconds: 12
```

- `contact_title` 填 Windows 中该聊天窗口的标题（QQ 备注或昵称）。插件只会
  选择与这个标题匹配的可见 QQ 窗口，不会从主窗口猜联系人。
- 如果 UI Automation 找不到通话按钮，插件会点击窗口右上区域相对坐标为
  `(右边距 285px, 顶部下 84px)` 的位置；QQ 版本或缩放不同，可调整两个偏移。
- 也可以使用 `/voicecall call` 前先在机器人 QQ 桌面端手动打开该聊天窗口。
  如果提示找不到窗口，错误信息会列出当前可见的 QQ 窗口标题。

### 4. 来电（可选）

默认不会自动接听任何来电，未识别的来电也不会自动进入 AI 会话：

```yaml
windows_call:
  auto_listen: true
  auto_answer: false
  allowed_callers: ["主人的昵称或备注"]
  caller_aliases:
    - __template_key: alias
      display_name: "窗口里的昵称"
      qq: "10001"
  allow_unknown_callers: false
```

- `allowed_callers` 支持 QQ 号和窗口解析出的对端昵称；建议用
  `caller_aliases` 把昵称映射到 QQ 号。`owner` 必须由 QQ 号或显式别名确认，
  仅凭昵称会被当成 `allowed`/`unknown`，不会直接成为主人。
- 只开启 `auto_listen`：身份合格（owner / allowed，或显式允许 unknown）的来电
  出现窗口时启动音频会话，但不会替你点接听；你可以在桌面 QQ 上手动接听。
- 同时开启 `auto_answer: true`：匹配后自动点击“接听”。默认关闭，不建议在
  多人共用的 QQ 上开启；窗口文字仍可能被伪装，不是强身份认证。
- 不配置白名单时，也可以先手动接通/拨打，再发送 `/voicecall listen` 开始
  倾听；这是管理员显式操作，会显示当前对端（通常仍为 `unknown`）。多实例
  来电无法判断被叫账号时，也请从对应机器人的私聊发送该命令。

### 5. 语音消息备用模式（可选）

```yaml
voice_message:
  enabled: false               # 默认关闭
  allowed_users: []            # 留空时仅 owner_qq
  allow_groups: false
```

开启后，白名单用户发来的 QQ 语音消息会走本地 STT/LLM/TTS，并以 QQ 语音消息
回复；它不会使用通话窗口，也不影响实时通话主流程。语音消息模式失败时会回复
一条简短文字提示。

### 6. LLM 主动拨号与挂断工具

```yaml
llm_tools:
  enable_outgoing_call: true
  enable_hangup_call: true
```

- 开启后，AstrBot 的 LLM 会获得一个名为 `start_qq_voice_call` 的函数工具，
  可以在对话中自行决定拨打 `owner_qq`。需要当前 LLM Provider 支持并启用
  Function Calling / 工具调用。
- 工具每次调用仍会检查：必须是 `owner_qq` 本人在私聊中、插件和桌面外呼已启用、
  当前没有占用中的通话。其他会话或非主人调用会返回拒绝结果，不会拨号。
- 工具调用成功后不会发送固定的聊天提示；是否再给用户发一条自然语言回复由
  AstrBot 当前的 LLM 决定。拨号失败会把错误返回给模型。
- 在插件设置中关闭“允许机器人主动拨打 QQ 语音通话”（即
  `llm_tools.enable_outgoing_call: false`）并保存后，插件会重载，并在每次
  LLM 请求中隐藏该工具，模型无法看到或调用；也可以在 AstrBot 的工具管理里
  单独停用 `start_qq_voice_call`。已经通过“给我打电话”识别或
  `/voicecall call` 触发的拨号不受这个开关影响。
- `end_qq_voice_call` 用来让模型结束正在进行的电话。AstrBot 主对话里，它只在
  当前有通话会话、调用者是 `owner_qq` 且为私聊时暴露；关闭
  `llm_tools.enable_hangup_call` 或不在通话中时，请求里会把这个工具移除。
- 通话中的对话 LLM 只拿到 `end_qq_voice_call` 这一个工具。模型调用后不会马上
  停止会话：插件用同一人格和上下文再请求一次**不带任何工具**的简短告别回答，
  等这句回复经 TTS 播放完成后，才调用 `manager.hangup()` 停止音频会话并尝试
  点击 QQ 挂断按钮。如果这一次生成失败或没有文字，仍会继续挂断。找不到按钮
  时会在更大的 UIA 控件树中按 Name/HelpText/AutomationId 搜索（包括非 Button
  控件）；仍找不到则尝试关闭通话窗口来挂断。
- 手动 `/voicecall hangup` 不经过模型，仍然立即挂断。

### 7. TTS 情绪参考音频（公共列表，按实例多选匹配）

```yaml
tts:
  emotion_refs:
    - __template_key: emotion
      name: default
      match_instances: ["assistant_a"]          # 匹配的实例，可多选已有 profile ID；留空=所有实例
      keywords: []
      ref_audio_path: "D:/path/to/reference_audio/sample_a_01.wav"
      prompt_text: "サンプル音声の参考テキストです。"
      prompt_lang: ja
      speed_factor: 1.0
    - __template_key: emotion
      name: 开心
      match_instances: ["assistant_a", "assistant_b"]
      keywords: ["哈哈", "太棒了"]
      ref_audio_path: "D:/path/to/reference_audio/sample_a_03.wav"
      prompt_text: "明るい口調のサンプル参考テキストです。"
      prompt_lang: ja
      speed_factor: 1.0
```

- `tts.emotion_refs` 是公共列表；每个条目新增 `match_instances`（匹配的实例，
  字符串数组）。可选择任意多个已有 `tts.profiles[].id`，例如
  `["assistant_a", "assistant_b"]`；留空表示对所有实例通用。WebUI 的“情绪参考音频（公共）”
  区域提供已有实例的多选复选框，条目按「情绪名 · 匹配实例」显示（字幕里的
  情绪参考音频列也采用同样显示）。
- 通话按命中的 profile 过滤：只使用 `match_instances` 为空或包含该 profile
  ID 的条目。未命中任何 profile 时只使用通用条目，不会误用别的实例的参考音。
  同一个情绪名可以为不同实例分别配置不同的参考音频（如 assistant_a 的 `开心` 和
  assistant_b 的 `开心`）；但同一实例实际可用条目中情绪名不能重复，保存校验会提示。
- `tts.emotion_refs` 为空时沿用 `gsv_tts` Provider 的默认参考音频。每个条目
  需要 `name`、`ref_audio_path`、`prompt_text`，常用 `keywords`、`prompt_lang`，
  可选 `speed_factor`（默认 1.0）。上面的 `D:/...` 是示例；请在 WebUI 的公共
  列表逐条添加/编辑，或在手改 JSON 时保留 `__template_key: "emotion"`（AstrBot
  `template_list` 的内部字段，插件会忽略它）。
- **参考音频时长必须在 3~10 秒之间（含 3 秒和 10 秒）**：保存配置时逐条读取
  音频时长并校验；不符合会阻止保存并显示当前秒数。目录导入结果会显示每条
  候选的时长，超出范围或读不出时长的候选不能勾选；试听会拒绝不合规参考音频；
  实际通话开始时会忽略文件存在但时长不合规的条目并记录 warning。格式无法
  读取同样视为不合规。
- v1.3.0 的每个 profile 内 `emotion_refs` 已废弃：v1.3.1 仍读取它作为兼容
  回退；插件扩展页会把它迁移成带 `match_instances` 的公共条目，保存后写入
  公共列表并从 profile 中移除，再按已有实例 ID 自动归类。
- 对 `gsv_tts_selfhost` / `gpt_sovits` 后端，插件在每次合成时通过 Provider 的
  `api_base` 调用 `/tts`，覆盖本条消息对应的 `ref_audio_path`、`prompt_text`、
  `prompt_lang`、`speed_factor`，其余参数沿用 Provider 的
  `build_synthesis_params()` 默认值。接口不支持单次传参时这是插件内的
  HTTP 覆盖层；HTTP 失败会回退 `get_audio(text)`，不会中断通话。
- LLM 可以在句首写 `[开心]` 或 `<emo:开心>`（每句最多一个）。插件会在送入
  TTS 前剥离标签，标签永远不会进入助手的对话历史，也不会被读出。同一轮中
  后续句子没有新标签时沿用上一个情绪；如果完全没有显式标签，会尝试用条目的
  `keywords` 关键词兜底；仍未命中或有未知标签时使用 `default` 项。
- 选中条目的 `ref_audio_path` 不存在时会记录 warning 并回退 `default`；没有
  `default`、默认路径也无效或关闭情绪功能时回退 Provider 默认音频。
- 只有实时通话管线使用这个覆盖层；语音消息备用模式和 `/voicecall selftest`
  保持原行为。启用覆盖层时，通话系统提示词会自动列出可用情绪名和标签协议。
- `speed_factor` 建议 1.0；如果只配置了 `emotion_refs`，插件会按条目的
  `speed_factor` 传入，不需要修改 Provider 的 1.1。若希望 Provider 默认也
  变成 1.0，请在 AstrBot 的 `gsv_tts` Provider 配置中调整
  `gsv_default_parms.gsv_speed_factor`。

#### GPT-SoVITS 配置示例（不是代码硬编码）

- GPT / SoVITS 权重示例：`D:/path/to/gpt_weights/example_gpt.ckpt`
  和 `D:/path/to/sovits_weights/example_sovits.pth`。
- 参考音频目录示例：`D:/path/to/reference_audio/`；参考文本可在该目录的
  `all.txt` 中，每行格式为 `路径|分组|语言|文本`（如语言为 `JA`）。
- 候选参考音频示例：`sample_a_01.wav`（`サンプル音声の参考テキストです。`）、
  `sample_a_04.wav`（`元気な口調のサンプル参考テキストです。`）、
  `sample_a_03.wav`（`明るい口調のサンプル参考テキストです。`）。
- `gsv_speed_factor` 可按语速需要调整，例如设为 `1.0`。模型权重和参考音频
  由使用者自行选择，插件 Python 代码不包含这些机器路径。

### 8. 按机器人实例区分的 TTS 权重（`tts.profiles`）

`tts.profiles` 用于多个机器人账号（不同 self_id / 人格）各自使用不同的 GPT /
SoVITS 权重。`profiles` 为空时继续使用 Provider 默认权重；情绪参考音频统一
放在第 7 节的公共列表，并通过每条 `match_instances` 选择匹配的 profile。

```yaml
tts:
  default_profiles: ""          # 未匹配时的 profile ID；可填逗号分隔多个
  profiles:
    - __template_key: profile
      id: assistant_a
      name: 示例助手A
      match_self_id: ["100000001"]
      match_persona: ["platform_a", "示例助手A"]
      gpt_weights_path: "D:/path/to/gpt_weights/example_a.ckpt"
      sovits_weights_path: "D:/path/to/sovits_weights/example_a.pth"
    - __template_key: profile
      id: assistant_b
      name: 示例助手B
      match_self_id: ["100000002"]
      match_persona: ["persona_b", "示例助手B", "assistant_b"]
      gpt_weights_path: "D:/path/to/gpt_weights/example_b.ckpt"
      sovits_weights_path: "D:/path/to/sovits_weights/example_b.pth"
```

- 匹配顺序：`match_self_id`（机器人 self_id，优先）→ `match_persona`（当前
  AstrBot 人格名）→ `tts.default_profiles` → Provider 默认权重。事件发起的外呼/命令
  用发起事件的 self_id；来电会话优先读窗口文本中的 self_id 线索，其次检查
  通话窗口所属 QQ 进程打开的本账号数据文件并匹配 profile 的 self_id（来源
  `window_process`）。仍不确定时，多实例会等待 QQ/SnowLuma 在来电时发送给
  被叫账号的**空私聊事件**（最多约 6 秒；该事件的 self_id 就是被叫实例，日志
  来源记为 `call_invite_event`）。仍未等到才退回最近主人私聊/单实例；若窗口
  已命中但尚无该实例的主人私聊快照，也会等待这个事件补全 umo/人格快照。
  无法判断则跳过自动监听并记 warning（请在对应机器人私聊用
  `/voicecall listen` 明确指定）。
- 命中 profile 后按它的 `gpt_weights_path` / `sovits_weights_path` 在通话开始前和每次 TTS 前
  尝试调用 GPT-SoVITS 的 `/set_gpt_weights` / `/set_sovits_weights`。同一
  `api_base` 共享一个异步锁和「已加载缓存」，连续切换不同实例会排队，已加载
  的同一组权重不会重复切换。切换失败或权重文件不存在只记 warning 并使用当前
  权重，不中断通话。GPT-SoVITS 切换权重后会把旧权重缓存留在显存里；通话结束
  （或 WebUI 试听结束）且已切换过权重时，插件会在没有活动会话时自动调用
  `/control?command=restart` 让 GPT-SoVITS 重新按已保存权重启动，释放旧的
  显存缓存。清理最多等待约 60 秒；如果期间来了新来电，会话锁会保证不会在
  通话中重启。
- 情绪参考不再挂在 profile 下：按命中的 profile ID 从第 7 节公共
  `tts.emotion_refs` 中过滤出 `match_instances` 为空或包含该 ID 的条目；没有
  命中 profile 时只有通用条目生效。旧 v1.3.0 的 profile 内 `emotion_refs` 仍
  读取兼容，但会在 WebUI 保存时迁移到公共列表。
- 参考文件命名没有硬编码要求，示例可用 `sample_a_01.wav`、`sample_b_01.wav`
  等；`all.txt` 每行 `路径|分组|语言|文本`（语言如 `JA`）。具体文件、文本
  请用下面第 11 节的目录导入功能，导入时可在公共情绪参考音频中多选要匹配
  的实例。
- 两个实例不会互相切权重：硬件上同时只允许一个通话会话；一个 profile 配置
  多个 `match_self_id`、同一个 self_id 命中多个 profile 时会记录 warning，
  运行时权重切换由共享锁串行化。保存后新 profile 对下一次通话立即生效。

### 9. 来电对象识别、别名与多机器人隔离

```yaml
windows_call:
  allowed_callers: ["assistant_b", "好友"]       # 昵称/备注，或直接填 QQ 号
  caller_aliases:
    - __template_key: alias
      display_name: assistant_b                  # 窗口里显示的昵称/备注
      qq: "10001"                   # 用它补全真实 QQ 号
  allow_unknown_callers: false           # 默认 false
```

- 每通会话的状态、字幕、日志和 WebUI 都带结构化对端：
  `peer: {qq, display_name, relation, source}`。`relation` 为 `owner`（QQ 等于
  `owner_qq` 或经显式别名映射到它）、`allowed`（QQ 在白名单/经别名补全）或
  `unknown`；`source` 记录 `configured` / `window_title` / `ui_text` /
  `alias_map` / `unknown`。外呼对象固定为 `owner_qq`，来源为配置。
- 来电时从 QQ 通话窗口标题和 UI Automation 文本解析昵称，再用
  `caller_aliases`（`display_name → qq`）补全 QQ 号；`allowed_callers` 同时
  支持 QQ 号和解析出的对端昵称匹配（忽略大小写/空白），再用别名补全身份；
  不再对整段原始窗口文字做任意子串匹配。解析不到就记 warning 并标记 unknown；
  `allow_unknown_callers=false` 时不会
  自动监听或接听（`/voicecall listen` 的显式管理员操作除外）。
- 最终通话 prompt 会在约束前明确写「现在与你通话的是：{display_name}
  （{relation}）」并附 QQ 号和身份判定来源；unknown 时明确要求不要当作主人。
  `/voicecall status` 显示「正在与谁通话」和每个机器人实例的状态；WebUI 按
  实例分组显示。
- 实例隔离以 self_id 为键：电话会话、VAD/音频状态、字幕、历史、当前 profile、
  权重状态、人格与记忆 umo 各自保存。命令、`start_qq_voice_call`、
  `end_qq_voice_call` 都按发起事件的 self_id 生效。一个实例通话时，另一个
  实例的 `/voicecall status` 不会把前者的活动会话当成自己的会话；详情仍会
  在实例概览里列出。另一个实例发起外呼/监听/停止/挂断时不会打断当前会话，
  而是返回「音频设备被实例 X 占用 / 当前实例没有进行中的通话」等提示。
- 作用域说明：一个 profile 不要设计成同时服务两个并发实例；音频设备本身是
  全局的，插件会用同一把状态锁拒绝第二个会话，并在权重切换处排队加锁。

### 10. 将通话内容写入会话历史与记忆（整通反思）

```yaml
conversation:
  record_to_memory: true
  memory_source_tag: "voice_call"
```

- 每轮**正常完成**的通话会异步写入 AstrBot 当前会话历史：以当前实例的主人和
  机器人私聊 umo 调用 `conversation_manager.add_message_pair()`，同时追加一条
  带 `memory_source_tag` 的插件会话事件（包含轮次 id、profile、对端等）。不会
  另外发送 QQ 消息，也不重新调用 LLM。
- 通话进行中**不会逐轮直接写记忆插件**。插件在内存里按 `call_id` 缓冲这一通
  电话的有效轮次，并保存每轮记忆注入返回的原始上下文（召回的长期记忆、
  memory id 映射等）。
- **通话结束**（挂断、通话窗口关闭、会话自行停止或插件卸载）时，把整通对话
  一次交给已适配的记忆插件；由其自身的摘要/反思、质量评分、去重与索引流程
  写入长期记忆：
  - **Angel Memory**（`astrbot_plugin_angel_memory`，适配 3.4.0）：调用
    `plugin_context.get_component("deepmind")` 的
    `_execute_async_analysis_task()`。传给它的 `historical_chat_text_override`
    是按该插件格式拼出的完整用户/助手对白，`raw_memories_override` 是这通电话
    各轮实际召回过的长期记忆并集；由反思模型决定新增、合并、更新、增强或删除
    哪些记忆，以及是否更新灵魂状态。
  - **LivingMemory**（`astrbot_plugin_livingmemory`，适配 2.18.1）：把完整
    用户/助手对白补入它的会话存储（通话注入已写入的用户轮次用其
    `_lm_stored_user_content` 标记去重），再调用其 `handle_summarize` 手动总结
    入口，由该插件完成摘要、质量门、重要性和索引流程。
  - **我会牢牢记住你**（`astrbot_plugin_memory_companion`，适配 2.6.16）：
    逐轮用 `record_visible_turn` 写入其时间线（与通话注入已捕获的用户消息按
    message_id 去重），再调用 `maybe_summarize_session(force=True)` 立即触发
    其阶段总结。
- 本插件不再逐轮调用 `memory_runtime.remember`，也不再逐轮触发
  `OnAgentDoneEvent` / `OnAfterMessageSentEvent` 反思钩子。LivingMemory 和
  我会牢牢记住你 的通话中记忆注入仍可能记录原始会话/时间线，但长期记忆由上述
  通话结束后的总结生成。
- 不写入：空文本、纯噪声、错误提示（`conversation.error_reply`）、错误/超时
  回合、被 barge-in 打断的未完成回合，以及同一 turn_id 的重复回调。写入在
  后台任务中执行；失败只记 warning，不影响当前通话。关闭 `record_to_memory`
  后既不写会话历史，也不在通话结束后做整体记忆反思。
- 写入的 UMO 是被呼叫机器人实例的主人和机器人私聊 umo；AstrBot 人格、记忆
  umo 与记忆 scope 均按该实例解析，不写死第一个平台。
- 未适配的记忆插件不会收到整通反思回写，也不会退回逐轮直接写入；通话结束时会
  记录 warning 并跳过该插件的长期记忆。

### 11. 插件扩展页（WebUI 通话控制台）

- 入口：AstrBot WebUI 左侧的插件「扩展功能 / 扩展页面」；本插件的视图名为
  `call-console`。地址形如
  `/#/plugin-view/astrbot_plugin_qq_realtime_call/call-console`。页面是静态
  `pages/call-console/`，使用 AstrBot 自动注入的 `window.AstrBotPluginView`
  Bridge 调后端，**不需要另行启动 Web 服务，也不改 AstrBot 核心**。插件扩展页
  /Bridge 需要 AstrBot 4.30.5；`metadata.yaml` 的 `views` 声明了入口，较旧
  AstrBot 仍可使用命令和语音功能，但不会显示该页面。
- 页面功能：实时状态（每 1.5 秒轮询，按实例分组）、是否通话中、正在与谁通话、
  profile、已挂载 GPT/SoVITS 权重文件名、活跃 STT/LLM/TTS、音频输入输出、最近
  20 条字幕（时间、说话人、对端、文本、情绪参考音频）；新增/删除/复制 Profile；
  编辑 self_id/人格匹配、权重路径；带「浏览」从 GPT / SoVITS 权重目录选择
  对应文件。新增**公共
  情绪参考音频**区域：列出每条的情绪名 + 匹配实例，每条可多选已有 profile
  （不选 = 所有实例通用），可编辑参考文本/语言/关键词/语速；参考音频路径为
  只读显示并通过“选择文件…”选取；字幕的
  “情绪参考音频”列也显示为「情绪名 · 匹配实例」。从参考音频目录 + `all.txt`
  扫描并勾选导入时，可同时选择这批条目的匹配实例；选择 profile + 情绪输入
  文本试听。每条情绪参考音频还有“试听参考音”按钮，可直接播放原始参考音频
  （不经过 TTS、不切换 GPT-SoVITS 权重），并显示时长；若刚修改了条目需先
  点击右下角“保存”后再试听。
- **桌面语音助手与声纹授权**：控制台新增「桌面语音助手」区域，可查看待机 /
  已唤醒 / 处理中 / 通话中暂停 / 启动失败状态，保存唤醒词、输入输出设备和
  记忆开关；点击「授权并录入声纹」会先弹出不可跳过的授权提示，确认按钮必须等待
  10 秒倒计时结束才可点击，随后才录第 1 段约 5 秒。录制后可在「麦克风多段录入」
  中点击「继续录入」（最多 8 段），只有点击「不再录入，提取声纹」后才把各段
  合并提取并保存；「取消本次录入」会丢弃内存中的样本。第 1 段录制失败后，在原始
  授权仍有效的 10 分钟内，页面会显示「重新录入」按钮，点击后无需再次同意授权即可
  再录。同一区域还支持从本地音频文件提取声纹：可多选、可试听；只读取原文件，
  不复制、不修改、不删除，也不保存音频副本，仅保存合并后的声纹特征。录入完成后
  可随时删除；页面顶部还会在所选 STT 为云端时显示隐私风险提示条。
- **原生 Windows 参考音频选择**：点击“选择文件…”会调用后端
  `page/reference_pick_file`，在 AstrBot 所在的 Windows 交互式桌面弹出系统
  自带的“打开”文件窗口（以当前参考音频目录为初始位置、当前文件名预填，过滤
  常见音频格式）。文件窗口在后台线程运行，页面轮询
  `page/reference_pick_status` 获取结果；选择后自动填入参考音频路径并显示
  `时长 + 是否满足 3~10 秒`，不符合时可直接再点“编辑音频”裁剪。取消不改动
  原路径；同一时间只允许一个文件窗口。AstrBot 必须运行在有桌面的 Windows
  登录会话中（与通话的桌面要求相同），无桌面/纯服务环境会提示文件窗口失败。
- **参考音频编辑（FFmpeg）**：每条参考音频新增“编辑音频”按钮。编辑器会调用
  FFmpeg 解码并显示**每个节点的音量**（默认 0.1 秒一个节点，长音频自动放大
  节点间隔；同时给出 RMS dBFS、峰值 dBFS 的柱状图和可展开的数值表）。可在
  音频播放器播放的同时设置开始/结束秒数（或用当前播放位置一键设为起点/终点）、
  音量增益（-30~30 dB）。选区结果仍必须在 3~10 秒之间；默认在同目录生成
  `_edit_时间戳.wav` 新文件并把路径填入该条目，也可以勾选“覆盖原文件（自动
  备份）”。编辑器里可同步修改 `prompt_text`，应用后仍需点击右下角“保存”。
  通话/监听进行中会拒绝修改参考音频（409）。
- **FFmpeg 缺失时的自动安装**：点“编辑音频”时先用 `page/ffmpeg_status` 检查
  `ffmpeg`（PATH、`QQ_CALL_FFMPEG_PATH` 或 imageio-ffmpeg 自带路径）。缺失时
  弹出确认框说明安装方式；只有点击“同意并自动安装”才会启动后台 `pip install
  imageio-ffmpeg`（使用当前 AstrBot 的 Python，需要联网）。页面轮询安装状态并
  显示进度/错误；安装成功后才打开编辑器。不会在未经同意时安装任何东西。
- 鉴权：全部 API 只接受 AstrBot Dashboard 的登录会话并额外校验为配置的
  Dashboard 管理员用户名（`request.username`）；使用 API key 的请求会被拒绝。
  未登录由宿主返回 401；非管理员返回 403。没有自定义密码。
- 页面固定浅色配色：AstrBot 深色模式下 Bridge 会给 `<html>` 写入内联
  `color-scheme: dark`，本页面用 `color-scheme: light !important` 及显式的
  文本输入、数字输入、下拉、文本域、复选框、选项与 audio 控件浅色样式覆盖，
  防止部分输入框/复选框在深色模式下变黑。
- 保存入口：各区域原有的保存按钮已删除，改为页面右下角固定悬浮的蓝底白字
  **“保存”** 按钮（按钮文字只有“保存”），一次提交所有 profile、公共情绪
  参考音频和 default_profiles 更改。页面会把当前编辑状态与上次保存快照比较，
  有未保存更改时按钮旁显示“有未保存更改”；关闭/刷新/离开页面会触发浏览器的
  `beforeunload` 离开确认提示。页面右上角“刷新”在脏状态下也会先显示确认框
  （放弃更改并刷新 / 取消），避免误丢修改。
- 保存前校验：profile id 非空唯一、非空权重路径文件存在、参考音频路径存在、
  `prompt_text` 非空、参考音频时长必须在 3~10 秒之间（含边界）、
  `default_profiles` 指向存在的 profile、`match_instances` 只指向已有 profile、
  同一实例下情绪名不重复等；错误直接显示在页面上且不保存。目录导入候选会
  显示时长并禁用不符合范围的勾选框；试听所选情绪也会做时长校验。
  保存用 `AstrBotConfig.save_config_async()`，随后调用
  `context.reload_star()` 热重载；若当前正在通话，保存仍会落盘，但完整重载会
  延迟到通话结束后，避免打断当前对话。
- 试听会用所选 profile 的权重和情绪参考音直接调本地 GPT-SoVITS，返回的 WAV
  以 base64 放在响应中，服务端在返回前删除临时文件，页面用 Blob 播放。为了
  避免和通话抢权重，**通话进行中会拒绝试听**（409）；结束通话后再试听。
  试听生成的音频只存在于浏览器内存，不会写入磁盘长期保留。

## 使用

所有命令仅在私聊可用，且仅主人或 AstrBot 管理员可执行。推荐使用主人 QQ。

| 命令 | 说明 |
| --- | --- |
| `/voicecall help` | 查看用法 |
| `/voicecall call` | 通过桌面 QQ 拨打 `owner_qq`。也可以直接私聊说“给我打电话” |
| `/voicecall listen` | 不拨号，直接开始监听通话音频（先手动接听/拨打时用） |
| `/voicecall stop` | 停止本地 AI 会话，不替你挂断 QQ 电话 |
| `/voicecall hangup` | 停止会话并尝试点击 QQ 通话窗口的挂断按钮 |
| `/voicecall status` | 查看会话、Provider、音频、窗口监视与最近错误 |
| `/voicecall devices` | 列出音频设备 |
| `/voicecall selftest [文本]` | 本地 TTS 合成后由本地 STT 回听，验证 Provider 链路 |

别名：`/语音通话`、`/qqcall`。

### 一通电话的典型流程

1. 在机器人电脑上登录桌面 QQ，打开与主人的私聊独立窗口。
2. 主人私聊机器人：`/voicecall call`，或说“给我打电话”。
3. 机器人 QQ 桌面端点击通话按钮；主人手机 QQ 接听。
4. 主人说话；VAD 在停顿后把一句话送入 Whisper，LLM 流式生成，TTS 逐句
   合成并播放到 `CABLE Input`，从 QQ 麦克风（`CABLE Output`）进入通话。
5. 主人再次说话会打断正在播放的回答（`audio.barge_in`，默认开启）。
6. 在手机上挂断，或在 QQ 私聊发送 `/voicecall hangup`。通话窗口关闭后，
   插件也会自动停止语音会话。

注意：Whisper 在 CPU 上需要时间，GPT-SoVITS 合成也需要时间，所以体感是
“说完停顿一下再回答”的轮次式对话，而不是人类电话的零延迟。插件已通过 VAD
自动断句、LLM 流式分句和逐句 TTS 把首句延迟降到最低；它是真正的实时语音
通话，但不承诺亚秒级响应。

## 工作细节

### 语音识别

- 采集到 `audio.sample_rate`（默认 16 kHz）单声道 PCM。
- 外呼、来电和自动接听在等待对方接听时仍会打开采集设备，但采集帧不会送入
  VAD，因此 QQ 的回铃音不会触发语音段或打断。窗口监视检测到通话窗口从
  “等待对方接听 / 等待对方接受邀请 / 正在连接中 / 接通中”进入通话状态
  （出现麦克风、屏幕共享、挂断控件或通话计时，且不再有等待标记）后，才打开
  聆听门控；自动接听点击成功后仍要等窗口确认接通，避免把接通瞬间的提示音误录成一句
  用户说话；手动 `/voicecall listen` 保持立即开始。
- 等待接听由 `windows_call.wait_for_answer` 控制（默认开启，窗口监视关闭时
  不生效）。如果当前 QQ 的界面文本无法识别，达到
  `windows_call.answer_wait_timeout_seconds`（默认 90 秒）后会降级开始聆听并
  记录 warning；也可关闭 `wait_for_answer` 恢复旧行为。
- 连续检测到 `speech_start_ms` 的语音后认为开口，触发可选打断。
- 静音达到 `silence_ms` 或单句达到 `max_utterance_seconds` 后，把整句写成临时
  WAV（结束后立即删除），传给 AstrBot STT Provider 的 `get_text()`。
- 空白、纯标点和常见的 Whisper 静音幻觉（例如 “Music”）会被丢弃。

### 生成与朗读

- LLM 以流式方式读取，增量文本在句号/问号/感叹号/分号/换行处切句；逗号在
  `soft_split_chars` 阈值后也会切，以便更早开始第一段 TTS。
- 每段文本经过 Markdown、URL、emoji 和舞台提示清理，再调用 TTS Provider 的
  `get_audio()`；返回的音频解码后播放到 `audio.output_device`。
- 配置了情绪参考音频时，句首情绪标签会先被解析并剥离，再按该情绪调用
  GPT-SoVITS 覆盖层；标签不会朗读，也不会写入历史。详见第 7 节。
- 一轮结束后把用户文本和助手文本加入有上限的上下文；被中途打断时保留已经
  生成的部分。下一次请求会带上近期上下文。
- 出错时会尝试朗读 `conversation.error_reply`；不会因为一次错误结束整个通话。

### 人格、记忆与工具

- 通话会话从最近一次主人 QQ 私聊事件的 UMO 解析 AstrBot 当前人格；解析失败
  或为空时回退到 `conversation.system_prompt`，并记录 warning。人格模式下的
  最终系统提示词顺序为：人格设定 → 记忆插件注入 → 情绪/工具说明 → 通话短句
  约束，通话约束放在最后。
- 记忆注入采用 best-effort：只调用名称/描述含 `memory` / `记忆` 的插件
  `OnLLMRequestEvent` 钩子，使用本次电话语音转写构造临时的主人私聊事件和
  `ProviderRequest`。6 秒超时、异常或没有事件都会跳过，通话继续。其它插件的
  LLM 请求钩子（例如群聊接话）不会在电话里执行。
- AstrBot 主对话请求经过本插件时会按条件暴露 `start_qq_voice_call` 和
  `end_qq_voice_call`；通话会话的 LLM 请求只附加 `end_qq_voice_call`。
  挂断工具触发后会追加一次不带工具的告别生成并播放完，然后才停止音频并点击
  QQ 挂断；这一轮告别也会正常进入会话历史和整通记忆反思。

### 通话对象、实例与 profile

- 每次会话保存 `peer`（QQ 号、显示名、relation、source）。外呼时直接由
  `owner_qq` / `contact_title` 配置得到；来电时解析通话窗口标题和 UI
  Automation 文本，再查 `caller_aliases`。`relation=unknown` 永远不会被
  自动当作主人；默认也不会自动进入 AI 会话。LLM 系统提示词、状态文本、
  字幕与日志都带当前对端信息。
- 每个机器人实例（self_id）拥有各自的会话状态、peer、profile、字幕、历史、
  最近会话和人格/记忆快照。命令、工具和状态按事件 self_id 取对应实例；音频
  采集和虚拟声卡仍然只有一个，所以任意时刻最多一个活动通话。第二个实例尝试
  外呼/监听会收到明确占用提示；另一个来电窗口在占用期间只会记录「已拒绝、
  不会打断当前通话」的警告。
- `tts.profiles` 在每次通话开始时按 self_id → 人格名 → default 匹配；命中后
  用该 profile 的 GPT/SoVITS 路径。情绪参考再从公共 `emotion_refs` 里按
  该实例的 `match_instances` 过滤。每次合成前还会检查已加载权重缓存，所以
  连续换实例会安全地重新切换。文件不存在、接口报错都只记 warning 并继续当前
  通话。

### 记忆回写

- 一通通话正常完成的每一轮，管理器安排后台任务：用该实例主人私聊 umo 向
  AstrBot 会话历史追加 `user`/`assistant` 一对消息，并追加带
  `memory_source_tag`、turn id、profile、peer 的插件事件；同时按 `call_id`
  在内存中缓冲这轮对白和本轮记忆注入的召回上下文。
- 通话结束时，按时间顺序拼出整通对白，连同各轮实际召回过的长期记忆并集，
  一次交给已适配的记忆插件（Angel Memory、LivingMemory、我会牢牢记住你），
  由记忆插件完成反思并决定最终写入哪些长期记忆。不会逐轮调用
  `memory_runtime.remember`，也不会逐轮触发
  `OnAgentDoneEvent` → `OnAfterMessageSentEvent` 钩子。
- 每条记录以随机 turn_id 去重，写入异步执行，失败只记 warning。
  barge-in、超时、错误回复、空/噪声文本不会进入反思。

### 打断

- 播放音频期间用户开口（VAD 开始事件）时，插件的 `barge_in` 会取消当前轮次、
  停止播放，并等待新的一句话结束后再处理。
- 等待 LLM 或 TTS 合成时，用户的说话/环境音不再打断当前回合并丢弃合成的语音；
  新的一句话会排队，等当前回复播放完成后再处理。
- 误触发较多时，可增大 `audio.speech_start_ms`、提高 `vad_aggressiveness`，或
  把 `barge_in` 关掉（关闭后 AI 说完当前回答才会处理下一句）。

### 来电窗口监视

- 插件每秒（`poll_seconds`）列出可见的 QQ 通话窗口。
- 对每个新来电窗口读取 UIA 文本，解析对端并用别名补全 QQ；按 self_id 线索、
  窗口所属 QQ 进程的本账号数据文件推断实例。仍不确定时，多实例短暂等待来电
  附带的空私聊事件（其 self_id 即被叫账号）再启动会话；超过等待时间才退回
  最近主人私聊/单实例。身份 unknown（且未开 `allow_unknown_callers`）或仍
  无法判断时跳过自动监听并记 warning。
- 外呼或匹配的来电会话在窗口存在时保持；窗口关闭后停止本地音频会话。
- 手动 `/voicecall listen` 会话不会被窗口关闭自动停止，需用 `/voicecall stop`
  或 `/voicecall hangup` 结束。

## 故障排查

**拨号失败：找不到聊天窗口**

- 在机器人 QQ 桌面端打开与主人的一对一聊天；有些 QQ 版本需要双击成独立窗口。
- 确认 `windows_call.outgoing.contact_title` 与窗口标题完全一致，包括空格。
- 关闭多余的 QQ 小号窗口，避免选错账号。

**点了拨号但没出现通话窗口**

- 可能是通话按钮名称或坐标不匹配。先用坐标回退调整
  `fallback_offset_from_right` / `fallback_offset_y`。
- 某些 QQ 版本点击电话按钮会先弹菜单，需要在菜单里再选“语音通话”；这种情况
  请改用 `/voicecall listen`：先手动发起/接通电话，再启动插件会话。
- 确认机器人 QQ 没有被最小化到不可恢复，或锁定/休眠。

**对方听不到回答**

- 用 `/voicecall devices` 确认 `audio.output_device` 写的是 TTS 成功播放到的
  设备，并确认 QQ 的麦克风设为对应虚拟录音端（CABLE Output）。
- 某些 QQ 版本会开启麦克风降噪/自动增益，可能压低虚拟声卡声音；在 QQ 音频
  设置中关闭相关增强，或调高 TTS 音量。
- 先用 `/voicecall selftest` 确认 TTS 能生成音频；再检查 Windows 音量混合器。

**听不到对方声音，或日志没有识别结果**

- 确认 QQ 的通话播放设备就是 `audio.loopback_speaker`（留空则默认播放设备）。
- QQ 扬声器不能设成 `CABLE Input`；请设置为正常扬声器。
- 确认 AstrBot 正在运行于交互式桌面，而不是 Session 0 服务。
- 增大 `vad_aggressiveness` 或关闭它（改用 `vad_engine: energy` 调阈值），检查
  `vad_aggressiveness` 是否把轻声过滤掉了。

**Whisper / GPT-SoVITS 报错**

- `/voicecall selftest` 会给出 Provider ID、TTS/STT 耗时和回听文本。
- 确认 AstrBot 中对应 Provider 已启用且模型/服务可访问：
  `gsv_tts` 需要本机 GPT-SoVITS API（默认 `http://127.0.0.1:9880`）已启动；
  `whisper_selfhost` 首次使用会加载/下载 Whisper 模型。
- 如果 Provider ID 不是默认值，在插件设置里改成真实 ID。

**自动接听没有反应**

- 通话窗口需要可见，UI Automation 才能读取按钮和来电文字；最小化窗口有时只
  暴露窗口标题。
- 检查 `allowed_callers` / `caller_aliases` 是否覆盖窗口里显示的昵称并指向
  正确的 QQ 号；查看 `/voicecall status` 的对端 `relation` 是 `owner` 还是
  `unknown`。多实例来电无法判断被叫实例时，用对应机器人私聊的
  `/voicecall listen` 明确指定。
- 自动接听失败不会伪造成功；改用 `/voicecall listen`，手动在 QQ 里接听。

**QQ 设置里找不到麦克风/扬声器选项**

- 新版 QQ 桌面端已经不再提供单独的音视频设备选择，直接使用 Windows 的
  默认音频设备。把 Windows 默认播放设为实际扬声器、默认录音设为
  `CABLE Output (VB-Audio Virtual Cable)` 即可。可执行 `/voicecall devices`
  查看插件看到的设备名称。

**延迟太高**

- 换更小的 Whisper 模型、使用 GPU，或让 GPT-SoVITS 使用 GPU；
- 降低 `audio.silence_ms`（例如 450–550ms）能更快结束一句，但说话慢的人更
  容易被切句；
- 保持 `barge_in=true`，这样不用等上一段说完。

**对方还没接听，机器人就像在自言自语**

- 在对方接听前，QQ 的回铃音也会从扬声器播放并被回环采集。如果回铃音被
  VAD 误判成说话，就可能产生一次无效处理或提前播报。
- 可先 `/voicecall stop`，在 QQ 中接听后再用 `/voicecall listen`；或增大
  `audio.speech_start_ms`、`audio.min_speech_ms`、`vad_aggressiveness`，
  降低回铃音被当成语音的概率。

## 安全与隐私

- **只拨给主人**：`owner_qq` 是唯一的外呼对象，LLM 不能指定任意号码。
- **来电身份校验**：默认 `auto_answer=false`；自动监听只接受能判定为
  `owner` / `allowed` 的来电（或显式 `allow_unknown_callers=true`）。
  昵称可经 `caller_aliases` 补全 QQ 号，解析不到即 `unknown` 并拒绝自动处理。
  窗口文字仍可能被伪装，这是弱于 QQ 号级身份认证的一层防护。
- **插件控制台鉴权**：页面和 API 使用 AstrBot Dashboard 的登录态，并只允许
  配置的 Dashboard 管理员用户名；API key 也会被拒绝。没有另设密码。
- **挂断工具最小暴露**：只对 `owner_qq` 的私聊请求暴露，且要求已有活动通话；
  其他会话的 LLM 请求会被移除 `end_qq_voice_call`。通话中的模型也只能调用
  这个单一工具，不能调用 AstrBot 里的任意工具。
- **人格与记忆注入**：记忆插件会读取本次通话的用户转写和近期上下文，可能
  访问本地长期记忆/知识库。只在 `include_memory=true` 且人格模式下执行；
  不需要记忆时可关闭。
- **通话记忆回写**：开启 `record_to_memory` 时，正常完成的每轮用户 STT 和
  助手最终回复会写入本实例主人私聊 umo 的 AstrBot 会话历史；整通通话结束后，
  完整对白会交给已适配的记忆插件（Angel Memory、LivingMemory、我会牢牢记住你）
  反思并写入长期记忆。不希望保留时请关闭 `record_to_memory`。
- 通话语音会发送给你配置的 STT/LLM/TTS Provider。默认的
  `whisper_selfhost` 和 `gsv_tts` 在本机运行。**选择云端 STT 时，你和通话对方
  的语音都会发送给第三方服务，可能被留存或处理，存在隐私泄露风险**；通话设置
  的 STT 说明和控制台顶部都会提示。只有本地 STT 才能保证音频不出本机；如更换
  云端 LLM / TTS，也请自行评估隐私。
- **桌面语音助手隐私**：唤醒词、声纹验证和指令 STT 只允许本地处理；当前若配置
  云端 STT，助手会拒绝启动。声纹特征只保存一份在本机插件数据目录，不上传。
  启用后语音助手会在后台**常驻占用所选麦克风并持续监听**，关闭助手/插件或卸载
  后才释放，不是说话时才临时打开麦克风。
  首次声纹录入前必须经过 10 秒倒计时确认。麦克风每段约 5 秒、最多 8 段，原始录音
  暂存在内存中，只在点击「不再录入，提取声纹」后合并提取并立即丢弃；取消、重新
  授权、删除声纹或插件重新加载也会丢弃未提取的样本。第 1 段录制失败后，从首次
  确认起 10 分钟内可在页面点击「重新录入」重试，无需再次同意；成功后、过期、重新
  授权或删除声纹后该重试授权失效，且不会延长原始授权期限。音频文件录入同一份
  授权只用于该次提取，失败后调整文件需重新完成授权确认；所选原文件不复制、
  不修改、不删除，也不保存音频内容或副本。
  验证失败的音频、文本和比对结果不保留；只允许记录不含音频、转写文本、声纹特征
  或相似度分数的通用错误/告警。可随时删除声纹；删除后助手不会响应，直到重新
  授权录入。用户可在控制台主动导出错误报告；报告只含通用诊断信息，不包含音频、
  转写文本、声纹特征或相似度分数。
- **关闭唤醒后声纹复核的风险**：`assistant.verify_after_wake` 默认开启。关闭后，
  唤醒词本身仍须通过声纹验证，但已唤醒窗口内的后续指令不再确认说话人。旁人可
  在窗口内追加指令，也可通过连续指令延长窗口；开启工具时还可能被用于读取数据
  或执行有副作用的操作。控制台会列出这些风险，确认按钮 5 秒后才可用；服务端
  也会拒绝未完成该确认就关闭的保存请求。
- **语音助手完整能力与数据**：`assistant.enable_tools` 默认关闭。开启后，通过
  声纹门控的语音指令交给 AstrBot 当前主人会话的 Agent Runtime 处理，可使用该
  会话配置的插件 / MCP 工具、skills、知识库、搜索、computer use、hooks 等能力，
  并会写入该 AstrBot 会话历史、运行 Agent hooks（若关闭 `verify_after_wake`，
  后续指令不再逐句复核）。AstrBot 及工具自身可能按它们的配置记录转写、回复和
  工具调用，可能读取数据或执行副作用操作；本插件的错误报告不包含这些 Agent
  运行数据。请确认了解已启用的 AstrBot 能力与相关数据流。没有公开 Agent Runtime
  API 的旧版 AstrBot 会降级为仅插件 / MCP FunctionTool 工具。
- 开启 `conversation.log_transcripts` 时，识别文本和回复会写进 AstrBot 日志；
  不希望保留文字记录时请关闭。音频临时文件会在一句话识别后删除；WebUI 试听
  也会在返回响应前删除服务端临时文件并清理内存中的 Blob。
- 不要把虚拟声卡录音端暴露给不信任的程序；不要将 AstrBot WebUI 暴露到公网。

## 已知限制

- 原生通话部分仅支持 **Windows 桌面 QQ**。Linux / Docker / 无桌面会话只能
  使用手动 `/voicecall listen` 搭配其它音频路由，自动拨号和接听不可用。
- 桌面语音助手在 AstrBot 4.30.5 上通过公开的 `AgentService` API 使用当前主人
  会话的完整 Agent 能力（人格、历史、工具、skills、知识库、搜索、computer use
  等，受该会话配置与权限约束）；缺少该 API 或无法构造可用平台上下文时，降级为
  仅插件 / MCP FunctionTool 子集。完整能力模式写入 AstrBot 当前会话历史并运行
  Agent hooks；`assistant.memory_enabled`、`assistant.system_prompt` 等旧式
  语音开关在该模式不生效。程序触发事件没有原 QQ 消息的附件/引文细节，依赖这些
  细节的插件工具可能表现不同。
- 声纹适合作为“只响应已登记的人”的便利性门控，不是高强度身份认证；麦克风、
  噪声、距离、感冒和情绪都可能影响识别，录音回放也可能欺骗简单声纹。重要操作
  仍应使用其他鉴权方式。
- 只支持一对一 QQ 语音；不支持群语音、视频通话、主动群呼或任意号码外呼。
- QQ 界面更新、不同版本、多开账号、DPI 缩放都可能改变按钮名称或位置；UI
  Automation 失败时请使用坐标回退或手动通话 + `/voicecall listen`。
- “实时”是 VAD 轮次式 + 流式 LLM + 逐句 TTS + 开口打断，不是端到端
  WebRTC 全双工；实际延迟取决于 Whisper 与 GPT-SoVITS 的硬件性能。
- 语音消息备用模式只在 `voice_message.enabled=true` 时接管；它与普通
  AstrBot 自动回复/自动 TTS 流程相互独立。
- 多机器人实例的**来电**若窗口 UIA 文本没有出现对应 self_id，插件会检查
  通话窗口所属 QQ 进程打开的本账号数据文件，并短暂等待 QQ/SnowLuma 来电时
  发送给被叫账号的空私聊事件（最多约 6 秒）来确认被叫实例；仍未等到会退回
  最近主人私聊/单实例推断，仍然无法判断就记录 warning 并跳过自动监听（不会
  猜一个实例串台）。此时可在对应机器人私聊里用 `/voicecall listen` 指定实例；
  外呼、命令和 LLM 工具都有事件 self_id，不受此限制。
- 本次发布在 AstrBot 4.30.5 上验证了插件导入、配置校验、Provider 自检、模拟
  通话管线、桌面语音助手启停、AstrBot 工具发现与 WebUI 授权倒计时。自动测试使用
  模拟音频 / 声纹，没有用真人麦克风完成声纹录入和唤醒验收；真实 QQ 通话窗口的
  按钮、音频设备路由与虚拟声卡也需要在部署机做一次短通话验收，不同 QQ 版本可能
  仍需调整界面配置。

## 开发与测试

运行内置单元测试（不访问 QQ / 不发起通话）：

```powershell
cd <插件目录>
<AstrBot的python.exe> -m unittest discover -s tests -v
```

测试覆盖：文本清理与流式切句、上下文裁剪、意图识别、VAD 状态机、流式
STT→LLM→TTS 管线的分句/打断/错误回退、配置默认值、WAV 读写与路径音频处理、
人格拼接与回退、记忆钩子容错、挂断工具可见性与调用、挂断前最后一次回复、
接听前 VAD 门控、QQ 通话状态文字识别、桌面语音助手唤醒/声纹门控、声纹授权倒计时、
情绪标签解析与参考音频
选择、TTS 覆盖层失败回退、TTS profile 匹配与权重锁/缓存、结构化对端与别名、
多实例隔离/占用拒绝、UIA 文本解析、记忆回写过滤/去重/关闭开关、整通对话反思与
通话收尾刷新、WebUI API
鉴权与 profile 校验、目录导入解析、参考音频 3~10 秒时长校验、FFmpeg 节点
音量分析与裁剪/增益编辑、Windows 原生文件选择、悬浮保存与未保存离开提示、
显存缓存清理、播放期间的 barge-in、完整 AstrBot Agent 能力接入、旧式工具
降级、唤醒词机器人实例路由与多实例历史隔离、声纹录入失败重试授权、麦克风多段
录入与确认后提取、麦克风占用检测与默认关闭门控、后台常驻麦克风声明、错误报告
脱敏、唤醒后声纹复核开关与 5 秒确认、麦克风占用四模式与白名单 / 黑名单、窗口选择、
规则阻止时暂停采集。当前共 279 项单元/集成测试。

真实通话验收建议：

1. `/voicecall devices` 确认设备名；
2. `/voicecall selftest` 确认本地 Whisper 和 GPT-SoVITS；
3. 手动拨通并 `/voicecall listen`，确认能识别、能听到 TTS；
4. 再测试 `/voicecall call` 和外呼坐标 / UI Automation；
5. 最后才开启 `auto_answer`，并先使用只有自己的 QQ 号。

桌面语音助手验收建议：

1. 确认默认路径或 `assistant.voiceprint_model_path` 指向的 CAM++ 模型存在，且
   `providers.stt_provider_id` 是本地 STT；
2. 打开控制台，确认模型就绪、声纹未登记，再执行 10 秒授权倒计时并录第 1 段；
   确认显示「已录 1 / 8 段」且状态仍未登记，点击「继续录入」录第 2 段；确认显示
   「已录 2 / 8 段」后点击「不再录入，提取声纹」，确认状态才变为已登记；
3. 如需验证失败重试，可先用静音或远离麦克风让第 1 段录入失败，确认页面出现
   「重新录入」按钮；点击后不弹授权框，会直接录第 1 段；确认只暂存不保存，再
   点击「不再录入，提取声纹」后才保存。成功录到第 1 段后按钮消失；等待本次授权
   过期后也应消失；
4. 在默认 `verify_after_wake=true` 下，用本人的声音测试唤醒词、独立指令和回答后的
   追问；确认陌生人或未登记声纹不会触发助手，超时后回到待机；
5. 如需测试关闭唤醒后的复核，确认警示框会在倒计时 5 秒前禁用确认按钮，并明确
   说明风险；确认并保存后，验证追问窗口内的后续指令不再复核，测试后恢复开启；
6. 如需完整 AstrBot 能力，打开 `assistant.enable_tools`，确认状态区显示完整
   Agent 能力已开启，再从只读、无副作用的工具开始测试；确认完整能力模式会使用
   主人会话历史并运行 Agent hooks，且 `memory_enabled` / `system_prompt` 不再
   控制该模式；
7. 如需多机器人实例路由，在控制台「唤醒词与机器人实例」添加映射并选择实例；
   分别用不同唤醒词确认状态区当前实例、人格 / TTS 与完整 Agent 会话都切换到
   对应机器人。可先试 2 字映射确认有提醒，再试重复唤醒词与空实例确认保存被拒；
8. 用另一个应用占用麦克风，确认状态区显示该应用。默认「其它应用占用时不允许唤醒」
   时不应响应；切到「其它应用占用时允许唤醒」并保存后，确认共享麦克风允许唤醒
   （其他应用独占麦克风仍可能失败）。再切到「部分应用占用时不允许唤醒」，确认
  只显示黑名单，填入该应用名后应阻止；切到「部分应用占用时允许唤醒」，确认只
  显示白名单，填入该应用名后应允许。也可点击「从当前窗口选择…」，确认弹窗列出
  窗口标题和进程名，勾选后能去重加入当前名单且仍需保存。测试后清空测试名单并
  恢复默认模式；
9. 如需测试文件录入，选择 1～8 条清晰语音，点击「试听」确认播放正常；点击提取
   并完成 10 秒授权。成功后确认原文件未被修改或删除、插件数据目录没有新增音频
   副本，且后续仍需通过声纹验证；
10. 删除声纹，确认助手不再响应；再关闭助手，确认后台常驻麦克风已释放。

## 文件结构

```text
astrbot_plugin_qq_realtime_call/
├── main.py                  # AstrBot 命令、自然语言意图、语音消息监听
├── webui.py                 # 插件扩展页的后端 API（状态、保存、导入、试听）
├── CHANGELOG.md
├── pages/
│   └── call-console/        # 原生 HTML/CSS/JS 通话控制台
│       ├── index.html
│       ├── app.js
│       ├── assistant.js     # 桌面语音助手状态与声纹授权
│       └── style.css
├── metadata.yaml
├── _conf_schema.json
├── requirements.txt
├── core/
│   ├── audio_io.py          # WASAPI 回环采集、虚拟声卡播放、WAV 解码
│   ├── audio_validation.py  # 参考音频 3~10 秒时长探测与过滤
│   ├── audio_edit.py        # FFmpeg 节点音量分析、裁剪/增益编辑与安装器
│   ├── audio_file_picker.py # Windows 原生打开文件对话框
│   ├── app_windows.py       # 可见应用窗口枚举（麦克风名单窗口选择）
│   ├── assistant_agent.py   # 语音回合接入 AstrBot 完整 Agent Runtime
│   ├── assistant_tools.py   # 桌面助手的 AstrBot 工具发现/执行桥接
│   ├── config_utils.py      # 配置读取与数值/布尔解析
│   ├── conversation.py      # 对话历史裁剪
│   ├── defaults.py          # 默认提示词与限制
│   ├── intent.py            # 文字指令意图识别
│   ├── llm_stream.py        # AstrBot LLM 流式/工具调用适配
│   ├── text_utils.py        # 文本清理与语音切句
│   ├── voice_assistant.py   # 桌面语音助手状态机/授权/记忆
│   ├── voiceprint.py        # CAM++ 声纹特征与本机存储
│   ├── whisper_guard.py     # 本地 Whisper 串行推理保护
│   ├── vad.py               # WebRTC/能量 VAD 与断句
│   ├── pipeline.py          # STT→流式 LLM→逐句 TTS→播放
│   ├── session.py           # 单通电话的音频线程与打断
│   ├── manager.py           # 外呼、来电监视、会话状态机
│   ├── qq_windows.py        # 桌面 QQ 窗口与 UIA 操作
│   ├── providers.py         # AstrBot Provider 解析
│   ├── call_context.py      # 主人私聊事件身份快照
│   ├── prompting.py         # 人格解析与通话系统提示词拼接
│   ├── call_prompt.py       # 单次通话的提示词/记忆钩子管理
│   ├── memory_hooks.py      # 记忆插件 LLM 请求钩子 best-effort 注入
│   ├── emotion.py           # 情绪标签解析与参考音频选择
│   ├── tts_overlay.py       # GPT-SoVITS 情绪参考音频覆盖层
│   ├── tts_profiles.py      # 按 self_id / 人格名匹配的 profile 与 emotion 数据源
│   ├── tts_weights.py       # GPT-SoVITS 权重切换锁/缓存/缓存状态
│   ├── instances.py         # 每机器人实例的状态、对端、字幕
│   ├── peer.py              # 通话对象识别、来源/白名单判定、别名解析
│   ├── profile_edit.py      # WebUI profile 校验与 all.txt 目录导入
│   ├── memory_writeback.py  # 回合回写会话历史与记忆插件（异步/去重）
│   ├── microphone_usage.py  # Windows 麦克风占用检测（Core Audio + 回退）
│   ├── llm_tools.py         # LLM 工具可见性/启用逻辑
│   ├── voice_messages.py    # 可选语音消息模式
│   └── diagnostics.py       # 自检与设备列表
└── tests/
```

## 致谢与许可

本项目为 AstrBot 编写，使用 SoundCard、uiautomation、PyWin32、WebRTC VAD、
OpenAI Whisper、GPT-SoVITS、sherpa-onnx 与 CAM++ 3D-Speaker 模型。社区中
Windows 桌面 QQ 通话与本地音频接入的
公开探索（例如 `YukineYuuna/astrbot_plugin_qq_call` 和
`mmmmm406/qq-voice-call-bridge`）为本插件的设计提供了参考，但本仓库不包含
这些项目的代码或二进制。

本插件按 MIT License 发布，见 `LICENSE`。

## 更新记录

更新记录按版本从新到旧排列。

### v2.0.1

- 新增 `assistant.verify_after_wake`（默认 `true`）。开启时，回答后的追问窗口中
  每句话仍会重新验证声纹；关闭后，唤醒词本身仍须通过声纹验证，但已唤醒窗口内
  的后续指令不再复核说话人。
- 在控制台关闭该选项会弹出警示，列出旁人追加指令、延长窗口、误触发和调用工具
  等风险；确认按钮 5 秒后才可用，后端也会校验这次确认。保存后设置生效。
- `assistant.enable_tools` 开启时改用 AstrBot 公开的 `context.agent.run_turn()`
  （当前主人会话的 Agent Runtime），按 AstrBot 配置使用人格、历史、全部插件 /
  MCP 工具、skills、知识库、搜索、computer use 与 Agent hooks；工具循环上限
  改由 AstrBot 的 `max_steps` 控制。旧版 AstrBot 缺少该 API 时仍降级为仅
  插件 / MCP FunctionTool 工具和 4 轮工具循环。
- 完整 Agent 模式使用并写入当前主人会话历史，`assistant.memory_enabled`、
  `assistant.system_prompt` 等旧式语音配置不再控制该模式；插件错误报告不包含
  Agent 的工具参数、结果或对话文本，AstrBot 及其 hooks 自身的日志和记忆行为
  遵循其配置。
- 移除单独的默认唤醒词 `assistant.wake_word`；`assistant.wake_word_instances`
  成为唯一的唤醒词配置，每个唤醒词都必须映射到机器人实例。控制台提供
  「唤醒词与机器人实例」编辑器；启用时至少一条、最多 32 条映射，保存时校验
  2～10 字、重复唤醒词和空实例，2 个字会显示提醒；旧 `wake_word` 不再读取并在
  保存时移除。匹配时优先最长唤醒词。
- 唤醒词通过声纹验证后才切换到映射实例，之后的人格/提示词、会话身份、TTS
  profile 与本地历史都改用所选实例；完整 AstrBot Agent 模式使用所选实例的
  主人会话 UMO 和历史，并按其配置运行 hooks。
- 麦克风录入支持多段：每段约 5 秒、最多 8 段；第 1 段后只暂存在内存，点击
  「继续录入」追加下一段，点击「不再录入，提取声纹」后才合并提取并平均保存；
  「取消本次录入」、重新授权、删除声纹或插件重新加载会丢弃未提取的样本。
- 第 1 段录制失败后，页面会显示「重新录入」按钮；在首次确认授权的 10 分钟
  有效期内点击，可直接再录第 1 段，无需再次同意授权，之后仍需确认不再录入并
  提取。重试令牌每次失败后轮换，但仍受原始授权截止时间约束；成功后、过期、
  重新授权或删除声纹后失效。
- Windows 其他应用使用麦克风时的唤醒规则改为
  `assistant.microphone_use_mode` 四选一：`allow_all`（其它应用占用时允许唤醒）、
  `block_all`（其它应用占用时不允许唤醒，默认）、`blacklist`（部分应用占用时
  不允许唤醒）、`whitelist`（部分应用占用时允许唤醒）。控制台下拉框仅在选中
  相应模式时显示黑名单或白名单输入框；黑名单模式任一占用应用命中黑名单即阻止，
  白名单模式任一占用应用命中白名单即允许。应用名不区分大小写，可省略 `.exe`，
  单个名单最多 64 项、每项最多 128 字符。旧 `allow_other_microphone_use` 配置会
  自动迁移。检测使用 Core Audio 捕获会话的 PID，排除本进程树，并在 Windows
  使用记录回退路径中过滤已退出进程；状态区显示占用应用和当前决策。规则不允许
  采集时会关闭实际麦克风采集设备（不是转写后丢弃），恢复允许时重新打开并清空
  VAD；暂停不销毁当前会话，已有会话状态和本地历史继续保留。
- 修复从 v2.0.0 升级时，AstrBot 在读取旧配置前自动填入默认
  `microphone_use_mode=block_all`，导致旧版 `allow_other_microphone_use=true`
  被覆盖的问题；现在仍会迁移为允许唤醒。
- 麦克风占用白名单 / 黑名单支持「从当前窗口选择」：控制台弹窗列出当前可见窗口的
  标题和对应进程名，可勾选多个窗口并去重后追加到当前名单；窗口列表只在内存中
  使用，不保存窗口标题，仍需点击保存设置才生效。
- 修复语音助手因 ASR 近音字或漏字无法匹配唤醒词：对中文唤醒词加入保守的拼音
  近音容错（如「住手1」→「助手1」、「助1」→「助手1」），命中后仍
  必须通过声纹验证。
- 声纹相似度默认阈值由 0.55 调整为 0.45，并在控制台增加阈值输入框。本人经常被
  拒时可适当降低阈值或重新录入声纹；阈值越低，误识别风险越高。
- 支持从多条本地音频文件提取声纹：最多 8 条、每条不超过 60 秒且合计不超过
  120 秒，支持 WAV / MP3 / FLAC / OGG / M4A / AAC / WMA。可试听所选音频；
  每个文件独立提取归一化特征后平均为一个声纹。原文件只读，不复制、不修改、
  不删除，不保存音频副本；提取前仍需完成 10 秒授权确认。

### v2.0.0

- 新增可选的桌面语音助手（默认关闭）。自定义 2～10 字唤醒词（推荐 3 字以上，
  2 字会显示提醒），用本地 VAD / 本地 STT 检测；唤醒词和每条后续指令都必须在
  本地通过声纹验证，失败静默丢弃，不保留音频、文本或比对结果；可记录不含音频、
  转写文本、声纹特征或相似度分数的通用错误/告警。
- 语音助手只保存一份本地声纹档案。WebUI 先显示 10 秒不可确认的授权提示，确认后
  才录制约 5 秒；原始录音只用于提取声纹，随后立即丢弃，仅把归一化特征保存在
  本机插件数据目录，随时可删除。新增 sherpa-onnx 依赖和本地 CAM++ 模型配置。
- 回答后保留 15 秒后续窗口，窗口内每一句仍重新验证声纹；用户可自行选择是否把
  成功验证的助手对白写入长期记忆。桌面助手与 QQ 通话互斥，来电时自动暂停。
- 明确声明语音助手启用后会在后台常驻占用所选麦克风并持续监听；配置说明、控制台
  提示与声纹授权弹窗都说明只有关闭助手、插件或卸载后才释放。
- 新增可选的 `assistant.enable_tools`（默认关闭）及控制台开关。通过声纹验证的
  语音指令可调用 AstrBot 已激活的插件 / MCP 工具并最多连续 4 轮；本插件的 QQ
  拨号、挂断工具不会提供给助手。工具权限仍由 AstrBot 控制，日志只记工具名和
  通用异常类型，不记录参数或返回原文。
- 增加云端 STT 隐私提示：设置项提示和通话控制台会说明语音会发送给第三方并可能
  被留存。语音助手仅允许本地 STT；通话部分仍可自行选择但会明确警告。
- 控制台支持导出错误报告；报告只包含通用诊断信息，不包含音频、转写文本、声纹
  特征或相似度分数。

### v1.7.3

- 外呼、来电和自动接听在等待对方接听期间不再把采集音频送入 VAD，避免 QQ
  的回铃音被误判成用户说话或触发打断。检测到 QQ 通话窗口进入通话状态后才开始
  聆听；自动接听点击成功后仍要等窗口确认接通，避免把接通瞬间的提示音误录成一句
  用户说话；手动 `/voicecall listen` 不受影响。
- 新增 `windows_call.wait_for_answer`（默认开启）和
  `windows_call.answer_wait_timeout_seconds`（默认 90 秒）两个配置项。界面状态
  一直无法识别时会按兜底超时开始聆听并记 warning，避免通话永久静音。

### v1.7.2

- 模型调用 `end_qq_voice_call` 后不再立刻停止语音：插件会用同一人格和上下文
  再生成一次不提供任何工具的简短告别回答，播放完成后才挂断 QQ 通话。
- 最后的告别会写入本轮会话历史并进入整通记忆反思；这次生成失败或为空时仍会
  继续挂断。手动 `/voicecall hangup` 仍然立即挂断。

### v1.7.1

- 整通记忆反思新增两个记忆插件适配：`astrbot_plugin_livingmemory`（LivingMemory）
  和 `astrbot_plugin_memory_companion`（我会牢牢记住你）。通话结束后分别使用其
  会话手动总结入口和阶段总结入口，由记忆插件自身完成反思与长期记忆写入。
- 每轮记忆注入产生的合成事件会在通话期间保留，供适配器补录对白、复用
  `message_id` 去重并触发对应插件的总结流程。

### v1.7.0

- 通话记忆回写改为整通反思：每轮正常完成的通话仍会立即写入 AstrBot 会话历史，
  但不再逐轮调用记忆插件的 `remember`。整通通话结束后，把按时间排序的完整
  对白和本轮实际召回过的长期记忆并集，一次交给
  `astrbot_plugin_angel_memory` 的 `deepmind` 反思入口，由记忆插件完成反思并
  写入长期记忆。挂断、通话窗口关闭、会话自行停止和插件卸载都会触发收尾。
- 记忆注入时保存各轮召回上下文，供整通反思合并反馈；整通反思失败只记
  warning，不影响通话。没有 `deepmind` 整通反思入口的记忆插件不会再退回
  逐轮直接写入。

### v1.6.2

- 修复 AstrBot 重启后的首通来电可能使用全局默认人格的问题：通过 QQ
  通话窗口所属进程确认的机器人实例，现在会从已连接的 aiocqhttp 平台实例补全
  对应 UMO，再解析人格与记忆；缺少主人会话快照时也不再借用全局默认人格，
  避免跨实例串用。

### v1.6.1

- 移除了错误的支持平台：QQ 官方机器人没有语音通话功能。

### v1.6.0

- 按 AstrBot 插件规范，所有模块的 logger 统一改为 `from astrbot.api import logger`，
  不再使用标准库 logging 创建 logger、Handler 或挂载根 logger。
- 移除基于内置 logging 的插件日志缓冲与查看器（含 `page/logs` API），日志由
  AstrBot 原生日志系统统一展示；`tts_weights` 中重复旁路输出也一并移除。

### v1.5.6

- 修复“机器人只会不回答、挂不断 QQ 电话”：通话窗口的 UIA 树可能超过旧
  1200 节点上限，或挂断控件不是 ButtonControl / 名称不在旧列表中。现在改为
  广度优先搜索最多 6000 节点，挂断时额外用 Name/HelpText/AutomationId 及
  非 Button 控件兜底，最后以关闭通话窗口作为兜底。

### v1.5.5

- 修复多实例来电“检测不到”：来电窗口 UIA 文本没有 self_id 且空私聊事件
  没到时，插件会按通话窗口所属 QQ 进程打开的本账号数据文件匹配 profile
  self_id（来源 `window_process`）。此前会误报无法确认实例并跳过自动监听；
  此为 VAD 之前的实例定位，若仍无法确认才等事件和跳过。

### v1.5.4

- 修复“TTS 已合成但没有语音输出”：此前 LLM/TTS 合成期间的任何 VAD 开口事件
  都会取消当前回合，GPT-SoVITS 服务端仍能完成并留下合成日志，但客户端已经
  把结果丢掉。现在 `barge_in` 只在助手音频真正播放时生效；合成期间的新说话
  排队，等当前回复播完再处理。

### v1.5.3

- GPT-SoVITS 在切换 profile 权重后会把旧模型缓存留在显存，`/set_*_weights`
  并未释放。现在通话结束或 WebUI 试听结束且权重发生过切换时，会在没有活动
  会话时自动调用 `/control?command=restart`，按已保存的当前 profile 权重
  重启 API，清理旧的显存缓存；重启失败只记 warning，不阻断下一次通话。

### v1.5.2

- 修复多实例来电归属：窗口 UI 文本没有 self_id 时，不再直接用主人最近私聊
  的实例下判断；多实例会短暂等待 QQ/SnowLuma 来电时发给被叫账号的空私聊
  事件，用事件的 self_id 锁定被叫实例（来源 `call_invite_event`），最多等
  约 6 秒，超时才回退原逻辑；若命中 profile 但还没有主人私聊快照，也会等待
  该事件补全 persona umo。这样连续给两个 bot 打电话不会再串用对方的人格/
  语音 profile。

### v1.5.1

- 修复 WebUI 试听与来电并发的问题：试听合成现在持有 manager 的会话锁并再次
  检查 is_active，避免试听切换权重/合成期间来电刚好启动，导致两个 TTS 请求
  同时进入 GPT-SoVITS 而把音频服务卡住。
- 日志缓冲安装现在也会挂接已存在、`propagate=False` 的插件子模块 logger，
  让通话会话、监听和回写日志都能出现在插件日志面板。

### v1.5.0

- WebUI 底部新增“插件日志”面板：内存环形缓冲最多 1000 条，捕获标准 logger
  与 AstrBot 插件 logger 日志；可按级别/关键词筛选，显示时间、级别、来源、
  消息和 traceback，每 2.5 秒自动刷新并跟随最新日志。
- 新增 `core/log_buffer.py`、`page/logs` 管理员鉴权 API 和日志缓冲测试；
  日志只保存在进程内存。

### v1.4.3

- 修复 `VoiceCallSession` 构造时漏掉 `self.prompt_manager` 赋值的问题：此前新建
  通话会话在启动阶段报 `'VoiceCallSession' object has no attribute 'prompt_manager'`，
  导致外呼失败、来电无法进入 AI 会话。现在构造时先把 prompt manager 存入
  实例并传给 pipeline，新增真实构造路径的回归测试。

### v1.4.2

- 删除情绪区、Profile 区原有的保存按钮，改为页面右下角固定悬浮的蓝底白字
  “保存”按钮（按钮文字只有“保存”），点击统一保存所有 profile / 公共情绪
  参考音频 / default_profiles 更改并热重载。
- 增加未保存状态跟踪：编辑后按钮旁显示“有未保存更改”；关闭、刷新或离开页面
  时触发浏览器 `beforeunload` 离开确认。页面右上角“刷新”在有任何未保存修改
  时也会弹出确认框，可选择放弃更改并刷新或取消。

### v1.4.1

- 新增 Windows 原生参考音频选择：WebUI 参考音频路径改为只读输入框 +
  “选择文件…”按钮；点击后在 AstrBot 所在 Windows 桌面弹出系统自带的打开
  文件窗口（当前目录/文件预填、音频格式过滤），选择后自动填入路径并显示时长
  校验结果，取消不改动原路径。
- 新增 `page/reference_pick_file` / `page/reference_pick_status` API 与
  `core/audio_file_picker.py`；文件窗口在后台线程运行，前端轮询结果，避免阻塞
  或超时。已有输入路径字段仍保留为只读展示，不再需要手工输入。

### v1.4.0

- 新增参考音频编辑：WebUI 每条情绪参考音频增加“编辑音频”，用 FFmpeg 解码并
  显示逐节点 RMS/峰值 dBFS 柱状图和数值表；可设起点/终点、音量增益、同步
  `prompt_text`，通过 FFmpeg 裁剪并调整音量；默认生成新文件，或覆盖原文件并
  自动备份。选区结果仍强制 3~10 秒。
- 新增 FFmpeg 可用性检查和经用户同意的自动安装流程：缺失时弹窗，同意后在
  当前 AstrBot Python 环境后台 `pip install imageio-ffmpeg` 并轮询安装状态。
- 新增 `page/ffmpeg_status`、`page/ffmpeg_install`、
  `page/reference_edit_analyze`、`page/reference_edit_apply` 及
  `core/audio_edit.py`，并补充 FFmpeg 编辑与安装器测试。

### v1.3.4

- 情绪参考音频条目新增“试听参考音”按钮和独立播放器：直接播放原始参考音频，
  不经过 TTS、不切换权重；显示时长与 3~10 秒合规状态。新增管理员鉴权 API
  `page/reference_audio`。

### v1.3.3

- 修复深色模式下 WebUI 部分输入框、复选框和原生控件被 AstrBot Bridge 的
  `color-scheme: dark` 内联样式染黑的问题：页面固定使用浅色配色，并用
  `!important` 覆盖根 color-scheme，同时显式设置文本/数字输入、下拉、文本域、
  placeholders、option、checkbox 和 audio 的浅色样式。

### v1.3.2

- 参考音频新增长度限制：必须在 3~10 秒之间（含边界）。保存配置时校验；目录
  导入显示候选时长并禁用不合规项；试听拒绝不合规参考音频；实际通话开始时会
  忽略已存在但时长不合规的条目并记录 warning。
- 将 4 条超限参考音频（生气、傲娇、温柔、害羞）替换为同目录内 3~10 秒的
  合规音频，并同步 prompt_text。

### v1.3.1

- 情绪参考音频改为公共列表：每条新增 `match_instances` 多选字段，可从已有
  `tts.profiles` 实例中选择多个（也可留空表示所有实例通用）；按当前实例
  过滤实际可用的情绪参考音频。`tts.profiles[].emotion_refs` 已废弃并从 schema
  移除，旧配置仍兼容读取，插件扩展页会迁移旧条目。
- 插件扩展页新增顶层「情绪参考音频（公共）」编辑区：每条显示「情绪名 · 匹配
  实例」，提供已有实例的多选复选框；目录导入时可选择这批条目的匹配实例；
  字幕的“情绪参考音频”列改为显示情绪名与匹配实例。
- 保存校验新增：`match_instances` 必须指向已有 profile、同一实例下情绪名
  不得重复（不同实例可各自复用「开心」等名称）、无效/重复匹配项会阻止保存。

### v1.3.0

- 新增 `tts.profiles` / `tts.default_profiles`：profile 按机器人 self_id
  （优先）或当前人格名匹配，各用一套 GPT/SoVITS 权重和情绪参考音频。权重
  切换按 api_base 共享锁并缓存已加载权重，失败/缺失路径记 warning 回退；
  `profiles` 为空时仍与 v1.2.0 一致。
- 新增插件扩展页 `pages/call-console/` 与 `webui.py`：按实例实时状态、对端、
  profile、权重、Provider、音频设备和最近 20 条字幕；profile 增删复制/编辑、
  权重文件浏览、参考音频目录 + all.txt 批量导入、按 profile/情绪试听、校验
  后保存并热重载。只接受 AstrBot Dashboard 管理员登录态；试听临时文件在
  返回前删除，通话中拒绝试听避免抢权重。
- 新增结构化通话对象识别：`peer {qq, display_name, relation, source}` 落到
  状态、字幕/日志、prompt 与 WebUI；新增 `windows_call.caller_aliases` 和
  `windows_call.allow_unknown_callers`，owner 必须由 QQ 号/显式别名确认，
  unknown 默认不自动进入 AI 会话。
- 多机器人实例隔离：状态、对端、字幕、历史、profile、最近会话、人格/记忆
  umo 按 self_id 分开；命令和 start/end 工具按发起实例生效；硬件被占用时
  第二实例收到明确提示且不会打断第一条通话；`/voicecall status` 显示实例概览。
- 通话内容回写：每轮正常完成的对白异步写入当前实例主人私聊 umo 的 AstrBot
  会话历史，并优先用记忆插件的显式 `remember` 写入带来源 tag 的记忆；没有
  显式接口时回退 `on_agent_done` + `after_message_sent` 钩子。新增
  `conversation.record_to_memory` 与 `conversation.memory_source_tag`，过滤
  错误、空/噪声、barge-in 半句和重复轮次；写入失败不影响通话。

### v1.2.0

- 通话中的 LLM 改为优先使用 AstrBot 当前会话人格，并可在人格模式下尝试注入
  记忆插件（如 `angel_memory`）的 LLM 请求上下文；新增
  `conversation.persona_mode`（默认 `astrbot_persona`）与
  `conversation.include_memory`，人格或记忆获取失败自动回退且不中断通话。
- 新增通话 LLM 工具 `end_qq_voice_call`（`llm_tools.enable_hangup_call`，
  默认开启）：只在主人私聊且通话进行中暴露；调用后停止后续 TTS 并安全挂断。
- 新增 `tts.emotion_refs` 情绪参考音频配置和 GPT-SoVITS 覆盖层：支持
  `[开心]` / `<emo:开心>` 标签、关键词兜底与默认回退；标签会被剥离，不朗读
  也不进入历史。支持参考音频路径校验、失败回退 Provider 默认参数。

### v1.1.0

- 新增 LLM 工具 `start_qq_voice_call`，允许机器人自行决定拨打主人的 QQ 语音
  通话；默认开启，可在插件设置 `llm_tools.enable_outgoing_call` 中关闭。

### v1.0.2

- 主动拨打 QQ 语音通话成功后不再发送聊天提示，拨号失败仍会正常提示错误。

### v1.0.1

- 修复本地 Whisper 并发转写导致的崩溃：为 `openai_whisper_selfhost` 模型
  安装进程内串行推理锁；被取消或超时的识别任务不再提前删除仍在读取的临时
  WAV，避免同一模型上并发执行 `transcribe` 触发 `torch_cpu.dll` 访问冲突。
