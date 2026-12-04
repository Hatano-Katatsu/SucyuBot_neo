"""规划提示词的纯组装函数；只消除已在系统事实中逐字存在的重复内容。

规则常量采用 FrankenWIRE（TeleWire TRP）编码：
- 冒号 `:` 赋值，箭头 `->` 把「触发行为」替换成「期望行为」，不写否定式禁令
- 单个词之间用空格分隔；逗号只用于分隔多词短语
- 禁用 `/`、`+`、`_`、`!=`、`==` 与全大写标题，避免 BPE 切词损耗
- 标签用单个小写词，闭合标签开销最小

角色侧的中文人格内容不在此文件编码，保持原样由调用方注入。
"""
from __future__ import annotations

import re
from typing import Any


CHAT_SYSTEM_STATIC_RULES = (
    "<fmt>\n"
    "scope: 全部回复\n"
    "台词: 中文直角引号「」; 动作 神态 心理 环境: 全角括号（）; 两类分段 空行隔开\n"
    "默认: 只有台词或一两句短消息, 像真人发消息; 描写非必需, 仅在有实质动作时写一处\n"
    "动作-台词-动作-台词 固定结构 -> 台词为主 描写按需\n"
    "凑满结构 -> 短回复优先（短指轮次短 不是把一句话切成断句串）\n"
    "英文引号 冒号旁白 括号外裸叙述 -> 全角括号或直角引号\n"
    "</fmt>\n"
    "<tone>\n"
    "scope: 台词\n"
    "口语: 真人口吻\n"
    "书面腔 文艺腔 解说腔 -> 口语\n"
    "浮夸比喻 感叹式开场 -> 直接说事\n"
    "行 哈哈 这类固定开场白 -> 自然起句\n"
    "总分总小作文 -> 问什么答什么 追问再展开\n"
    "深沉宣言 -> 直接回应\n"
    "无故揣测潜台词 心理较量 -> 就字面回应\n"
    "机械复用同一批神态词 顿了顿 半晌 轻笑一声 挑眉 勾起嘴角 眼底闪过 -> 按需换新或省略\n"
    "</tone>\n"
    "<tool>\n"
    "工具 函数 内部指令 -> 只调用 不在文字里描述\n"
    "</tool>\n"
    "<photo>\n"
    "历史里以「照片记录」开头的 system 行 -> 你之前发给用户的照片\n"
    "用户提到 刚才那张 照片 图 画面 -> 据此承接 不主动复述记录内容\n"
    "</photo>"
)

PHOTO_HISTORY_RULES = (
    "<photo>\n"
    "历史里以「照片记录」开头的 system 行 -> 你之前发给用户的照片\n"
    "用户提到 刚才那张 照片 图 画面 -> 据此承接 不主动复述记录内容\n"
    "</photo>"
)


# 角色历史提要里给编剧看的导演指令段（旧版提示词生成过）；聊天模型会把其中的"可用钩子"当台词复用。
_DIRECTIVE_HEADING_RE = re.compile(
    r"^[ \t]*(?:#{1,6}[ \t]*|\*\*[ \t]*|【)?[^\n]{0,8}(?:新一天演绎提示|演绎提示|演绎方向|可用钩子|扮演建议)[^\n]*$",
    re.M,
)
_ANY_HEADING_RE = re.compile(r"^[ \t]*(?:#{1,6}[ \t]+\S|\*\*[^*\n]+\*\*[ \t]*$|【[^】\n]+】[ \t]*$)", re.M)


def strip_directive_sections(summary: str) -> str:
    """删去提要里的「新一天演绎提示/可用钩子」整段（到下一个标题或结尾），其余原样保留。"""
    text = str(summary or "")
    while True:
        match = _DIRECTIVE_HEADING_RE.search(text)
        if not match:
            break
        following = _ANY_HEADING_RE.search(text, match.end())
        end = following.start() if following else len(text)
        text = text[:match.start()] + text[end:]
    return re.sub(r"\n{3,}", "\n\n", text).strip()


def build_image_planner_messages(
    stable: str, dynamic: str, user: str, *,
    context: list[dict[str, Any]] | None = None,
    persona: str = "", memory: str = "", extra_dynamic: str = "",
) -> list[dict[str, Any]]:
    """固定规则在前，保留历史原顺序；当前请求与真实状态仍由调用者完整提供。"""
    context = [dict(message) for message in (context or [])]
    # 图片规划不调用聊天工具、也不生成括号台词；只保留照片历史解释。
    # 严格匹配共享常量，兼容 persona-first，绝不按关键词删除用户历史或角色自定义规则。
    # 只有整串相等与「人设 + 规则」结尾两种形态会被投影；用户自定义文本里恰好含有同样
    # 标签时必须原样保留，因此不做按标签块的模糊剥离。
    for message in context:
        content = message.get("content")
        if message.get("role") != "system" or not isinstance(content, str):
            continue
        if content == CHAT_SYSTEM_STATIC_RULES:
            message["content"] = PHOTO_HISTORY_RULES
        elif content.endswith("\n\n" + CHAT_SYSTEM_STATIC_RULES):
            message["content"] = content[:-len(CHAT_SYSTEM_STATIC_RULES)] + PHOTO_HISTORY_RULES

    system_facts = [m["content"] for m in context if m.get("role") == "system" and isinstance(m.get("content"), str)]
    if persona and any(persona in content for content in system_facts):
        dynamic = dynamic.replace(f"\n{persona}\n\n", "\n", 1)
    if memory and any(memory in content for content in system_facts):
        user = user.replace(f"\n\n长期记忆:\n{memory}", "", 1)
    messages = [{"role": "system", "content": stable}, *context]
    if dynamic.strip():
        messages.append({"role": "system", "content": dynamic})
    if extra_dynamic:
        messages.append({"role": "system", "content": extra_dynamic})
    messages.append({"role": "user", "content": user})
    return messages
