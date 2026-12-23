# Changelog

本文件与 README「更新记录」同步；完整配置与用法见 [README.md](README.md)。

## v2.0.0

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

## v1.7.3

- 外呼、来电和自动接听在等待对方接听期间不再把采集音频送入 VAD，避免 QQ
  的回铃音被误判成用户说话或触发打断。检测到 QQ 通话窗口进入通话状态后才开始
  聆听；自动接听点击成功后仍要等窗口确认接通，避免把接通瞬间的提示音误录成一句
  用户说话；手动 `/voicecall listen` 不受影响。
- 新增 `windows_call.wait_for_answer`（默认开启）和
  `windows_call.answer_wait_timeout_seconds`（默认 90 秒）两个配置项。界面状态
  一直无法识别时会按兜底超时开始聆听并记 warning，避免通话永久静音。

## v1.7.2

- 模型调用 `end_qq_voice_call` 后不再立刻停止语音：插件会用同一人格和上下文
  再生成一次不提供任何工具的简短告别回答，播放完成后才挂断 QQ 通话。
- 最后的告别会写入本轮会话历史并进入整通记忆反思；这次生成失败或为空时仍会
  继续挂断。手动 `/voicecall hangup` 仍然立即挂断。

## v1.7.1

- 整通记忆反思新增两个记忆插件适配：`astrbot_plugin_livingmemory`（LivingMemory）
  和 `astrbot_plugin_memory_companion`（我会牢牢记住你）。通话结束后分别使用其
  会话手动总结入口和阶段总结入口，由记忆插件自身完成反思与长期记忆写入。
- 每轮记忆注入产生的合成事件会在通话期间保留，供适配器补录对白、复用
  `message_id` 去重并触发对应插件的总结流程。

## v1.7.0

- 通话记忆回写改为整通反思：每轮正常完成的通话仍会立即写入 AstrBot 会话历史，
  但不再逐轮调用记忆插件的 `remember`。整通通话结束后，把按时间排序的完整
  对白和本轮实际召回过的长期记忆并集，一次交给
  `astrbot_plugin_angel_memory` 的 `deepmind` 反思入口，由记忆插件完成反思并
  写入长期记忆。挂断、通话窗口关闭、会话自行停止和插件卸载都会触发收尾。
- 记忆注入时保存各轮召回上下文，供整通反思合并反馈；整通反思失败只记
  warning，不影响通话。没有 `deepmind` 整通反思入口的记忆插件不会再退回
  逐轮直接写入。

## v1.6.2

- 修复 AstrBot 重启后的首通来电可能使用全局默认人格的问题：通过 QQ
  通话窗口所属进程确认的机器人实例，现在会从已连接的 aiocqhttp 平台实例补全
  对应 UMO，再解析人格与记忆；缺少主人会话快照时也不再借用全局默认人格，
  避免跨实例串用。

## v1.6.1

- 移除了错误的支持平台：QQ 官方机器人没有语音通话功能。

## v1.6.0

- 按 AstrBot 插件规范，所有模块的 logger 统一改为 `from astrbot.api import logger`，
  不再使用标准库 logging 创建 logger、Handler 或挂载根 logger。
- 移除基于内置 logging 的插件日志缓冲与查看器（含 `page/logs` API），日志由
  AstrBot 原生日志系统统一展示；`tts_weights` 中重复旁路输出也一并移除。

## v1.5.6

- 修复机器人调用挂断后只停止本地会话、QQ 电话仍保持的问题：挂断按钮搜索
  改为广度优先、上限 6000 节点，并兼容非 ButtonControl、HelpText/
  AutomationId；仍找不到时关闭通话窗口作为兜底。

## v1.5.5

- 修复多实例来电检测不到：窗口 UIA 文本没有 self_id 且空私聊事件未到时，
  通过通话窗口所属 QQ 进程打开的本账号数据文件匹配 profile self_id
  （`window_process`）。无法确认实例导致的“跳过自动监听”将大幅减少。

## v1.5.4

- 修复 TTS 已合成但没有语音输出：`barge_in` 只在助手音频实际播放时取消
  当前回合；LLM/TTS 合成期间检测到用户开口或环境音时不再丢弃即将播放的
  回复，新的一句话排队到当前回复结束后处理。

## v1.5.3

- 修复 GPT-SoVITS 切换 profile 权重后旧模型缓存长期占用显存：通话结束或
  WebUI 试听结束且发生过权重切换时，空闲状态下自动调用
  `/control?command=restart`，按已保存权重重启 API 并释放旧显存缓存。
  与来电会话启停使用 manager 锁，不会在通话中重启；失败只记 warning。

## v1.5.2

- 修复多实例来电归属错误：窗口文本无 self_id 时，短暂等待 QQ/SnowLuma 的
  来电空私聊事件（事件 self_id 为被叫账号），再决定实例/persona/profile，
  避免连续给不同 bot 打电话时串用对方的人格与语音权重。最多等待约 6 秒，
  超时才回退最近主人私聊/单实例推断。

## v1.5.1

- 修复 WebUI TTS 试听与来电并发：试听现在与 manager 会话启停使用同一把锁，
  并在锁内再次检查 is_active，避免两路 TTS 请求同时进入 GPT-SoVITS。
- 日志缓冲挂接所有已存在的插件子模块 logger（含 propagate=False），确保通话
  会话日志也能显示在日志面板。

## v1.5.0

- 新增 WebUI 底部“插件日志”面板：`core/log_buffer.py` 捕获本插件标准 logger
  和 astrbot.api.logger 的近期日志（最多 1000 条），管理员鉴权 API `page/logs`
  支持级别/关键词筛选；显示时间、级别、来源、消息/traceback，每 2.5 秒刷新。
- 新增日志缓冲单元测试和前端静态测试；日志仅保存在进程内存。

## v1.4.3

- 修复 `VoiceCallSession.__init__` 漏设 `prompt_manager` 的问题；外呼报
  `'VoiceCallSession' object has no attribute 'prompt_manager'` 和来电无法
  启动 AI 会话的根因已移除。新增真实会话构造回归测试。

## v1.4.2

- 删除各区域原有保存按钮，改为页面右下角悬浮的蓝底白字“保存”按钮（文字仅
  两字），一次保存所有更改；任何未保存修改时显示“有未保存更改”。
- 未保存状态离开页面/刷新时弹出浏览器确认提示；页面内“刷新”按钮也会先提示
  放弃更改或取消。新增未保存状态 CSS/脚本与对应静态回归测试。

## v1.4.1

- 新增 Windows 原生参考音频选择功能：路径输入框改为只读并通过“选择文件…”
  调用系统打开文件窗口；支持当前目录预填、音频格式过滤、后台线程与前端轮询
  结果；选择后回填路径并校验时长，取消不改原路径。
- 新增 `page/reference_pick_file`、`page/reference_pick_status` 和
  `core/audio_file_picker.py`，补充选择器测试与文档。

## v1.4.0

- 新增 FFmpeg 参考音频编辑：WebUI “编辑音频”打开编辑器，显示各节点 RMS /
  峰值 dBFS 柱状图及数值表；可设起止时间、音量增益（-30~30 dB），用 FFmpeg
  裁剪/调整音量并同步 prompt_text；结果继续满足 3~10 秒。默认另存新文件，
  或覆盖原文件并自动备份。
- 缺少 FFmpeg 时弹窗说明，经用户点击同意后自动后台执行 `pip install
  imageio-ffmpeg`，轮询安装状态；安装成功后才打开编辑器。
- 新增 4 个管理员鉴权 API 与 `core/audio_edit.py`、8 项编辑/安装器测试；
  音视频文件解析和编辑均通过 FFmpeg。

## v1.3.4

- WebUI 每条情绪参考音频新增“试听参考音”按钮与独立播放器，直接播放原始
  参考音频（不经过 TTS，不切换权重），显示时长及是否满足 3~10 秒限制。
- 新增管理员鉴权页面 API `page/reference_audio`：按已保存的公共列表索引读取
  参考音频，返回 base64 音频、MIME、字节数和时长校验结果。

## v1.3.3

- 修复深色模式下 WebUI 部分输入框/复选框/原生控件被 AstrBot Bridge 的
  `color-scheme: dark` 内联样式染黑：页面固定浅色，覆盖根 color-scheme，
  并显式设置所有表单控件、placeholder、option、checkbox 和 audio 样式。
- 新增深色模式控件回归静态测试。

## v1.3.2

- 参考音频新增长度限制：必须在 3~10 秒之间（含边界）。保存配置时逐条校验，
  目录导入显示时长并禁用不合规候选，试听拒绝不合规音频，通话开始过滤时长
  不合规的已有条目并记录 warning。
- 现有参考音频中 4 条超出 3~10 秒，已替换为同目录合规且语义相近的音频
  （生气 / 傲娇 / 温柔 / 害羞）；其余条目原本已合规。
- 新增音频时长校验测试与 schema 提示；版本号 v1.3.2。

## v1.3.1

- 情绪参考音频改为公共列表：全局 `tts.emotion_refs` 每条新增
  `match_instances`（从已有 profile 实例多选，可多选/可留空=所有实例），
  通话按实例过滤；`tts.profiles[].emotion_refs` 废弃并从 schema 移除（旧配置
  兼容读取，页面会迁移）。
- WebUI 新增顶层情绪参考音频编辑区，条目标题显示「情绪名 · 匹配实例」并提供
  多选实例复选框；从目录导入时可选择匹配实例；字幕情绪参考音频列改为显示
  情绪名 + 匹配实例。
- 保存校验新增匹配实例存在性、同实例情绪名唯一性；文档与测试更新。

## v1.3.0

- 新增 `tts.profiles` 与 `tts.default_profiles`：按机器人 self_id / 当前人格
  匹配 TTS profile，各自使用 GPT-SoVITS 权重与 `emotion_refs`；共享切换锁、
  权重缓存和失败 warning 回退；profiles 为空时保持 v1.2.0 行为。
- 新增插件扩展页 `pages/call-console/` 与后端 Web API：实时状态/对端/权重/
  Provider/音频/最近 20 条字幕、profile 增删复制编辑、权重浏览、参考音频
  目录 + `all.txt` 批量导入、按 profile/情绪试听、校验保存与热重载。
- 新增结构化通话对象识别（`peer.qq/display_name/relation/source`）、
  `windows_call.caller_aliases`、`windows_call.allow_unknown_callers`；
  unknown 默认不自动进入 AI 会话。
- 多机器人实例隔离（self_id 键）：会话/字幕/历史/profile/权重状态/人格记忆
  umo 分开保存；命令与 LLM 工具按发起实例生效；音频被占用时第二个实例收到
  明确提示且不打断当前通话；状态按实例展示。
- 通话回写记忆：`conversation.record_to_memory`（默认 true）与
  `conversation.memory_source_tag`（默认 `voice_call`）；正常完成的每轮写入
  AstrBot 当前实例会话历史与已发现记忆插件；显式 `remember` 优先，回退
  `on_agent_done` / `after_message_sent`；异步、去重、过滤错误与被打断的回复。
- 版本号 v1.3.0；测试与配置 schema 更新，新增模块与页面。

## v1.2.0

- 通话 LLM 使用 AstrBot 当前会话人格并 best-effort 注入记忆插件上下文；
  `conversation.persona_mode` 与 `conversation.include_memory`。
- 新增 `end_qq_voice_call`（`llm_tools.enable_hangup_call`）。
- 新增 `tts.emotion_refs` 与 GPT-SoVITS 情绪参考音频覆盖层。

## v1.1.0

- 新增 `start_qq_voice_call` LLM 工具。

## v1.0.2

- 主动外呼成功后不再发送固定聊天提示，错误仍会返回。

## v1.0.1

- 串行化本地 Whisper 推理，修复并发转写导致的访问冲突。
