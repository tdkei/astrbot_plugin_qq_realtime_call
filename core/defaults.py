"""Default prompts and limits shared by the plugin."""

DEFAULT_SYSTEM_PROMPT = (
    "你正在通过 QQ 语音电话与用户实时通话。请始终用自然、口语化的中文回答，"
    "一次只说一到两句，句子尽量短，方便语音合成和后快速接话。"
    "不要使用 Markdown、列表、标题、代码块、表情符号或括号里的动作描写，"
    "不要朗读网址，也不要提到你是文字模型。"
    "如果没有听清，就自然地请对方再说一遍；回答要先直接回应对方的问题。"
)

PERSONA_MODE_DEFAULT = "default"
PERSONA_MODE_ASTRBOT = "astrbot_persona"
DEFAULT_PERSONA_MODE = PERSONA_MODE_ASTRBOT

CALL_CONSTRAINTS_PROMPT = (
    "【通话专用约束（优先级最高，优先于上面的角色设定）】\n"
    "1. 始终用自然、口语化的中文回答，一次只说一到两句，句子尽量短，方便语音合成和接话。\n"
    "2. 不使用 Markdown、列表、标题、代码块、颜文字、emoji 表情符号或括号里的动作描写"
    "（约定的情绪标签除外）。\n"
    "3. 不朗读网址，也不要提到自己是文字模型。\n"
    "4. 如果没有听清，就自然地请对方再说一遍。\n"
    "5. 回答要先直接回应对方的问题。"
)

# Bound the best-effort memory-plugin hook injection so a slow retrieval never
# blocks the voice turn indefinitely.
MEMORY_HOOK_TIMEOUT_SECONDS = 6.0
PERSONA_RESOLUTION_TIMEOUT_SECONDS = 5.0

DEFAULT_ERROR_REPLY = "抱歉，我这边刚刚没听清，你可以再说一遍吗？"

DEFAULT_CONTACT_TITLE = ""
DEFAULT_OUTPUT_DEVICE = "CABLE Input"
DEFAULT_CALL_WINDOW_TITLE = "语音通话"
