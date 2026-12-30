"""会话 state 字段的单一事实来源（数据结构重构·阶段 1）。

会话 state 是一个 ~70 字段的扁平 dict，字段分属三个互不相关的子系统：
- **会话全局**（`SESSION_GLOBAL`）：属于这场会话/这个人，绝不随角色冻结/清空
  （计时、调度、NTR 进度、frozen、角色池容器自身）。
- **角色配置**（`CHARACTER_CONFIG`）：身份/人设/外貌设定，走 saved_characters 卡。
  约定：`custom_*` 前缀一律是配置；另有少数非前缀配置项（purity、nsfw_mode 等）显式列出。
- **角色短期态**（`CHARACTER_TRANSIENT`）：对话/位置/照片/穿搭等工作记忆，随角色冻结/解冻/清空。

此前「默认值表」（service `_session_state_defaults`）与「归属分类」（commands 里的
`SESSION_GLOBAL_STATE_KEYS` / `CHARACTER_CONFIG_EXTRA_KEYS` / `RESET_PRESERVED_TRANSIENT_KEYS`）
分散在两个文件、各列一份，新增字段须两处同步、漏一处即 drift。

阶段 1 把它们收成**唯一一张 `STATE_SCHEMA`**：每个字段在此声明一次（归属 + 默认值 +
是否 reset 保留），默认值表与三个集合、两个分类器全部从它派生。

刻意**不改扁平命名空间**：`state["custom_bot_name"]` 这类读写点全不变，零迁移、零调用点改动。
分类器仍保留「`custom_` 前缀 ⇒ 配置」「其余 ⇒ 短期态」的前缀/兜底规则，使**未登记的新字段**
也能正确归类（失败方向是"正确隔离"而非串味）。
"""

from __future__ import annotations

import copy
import re
import time
from dataclasses import dataclass
from typing import Any

# ── 三个归属 scope ──
SESSION_GLOBAL = "session_global"
CHARACTER_CONFIG = "character_config"
CHARACTER_TRANSIENT = "character_transient"

_NO_DEFAULT = object()  # 标记「该字段不进默认值表」（动态产生，如 ntr_affection_reset/life_profile）


@dataclass(frozen=True)
class Field:
    """一个 state 字段的声明。

    scope：归属（三选一）。
    default：默认值；缺省表示不进 `state_defaults()`（运行时动态产生的字段）。
    factory：动态默认值（可调用，如 time.time），优先于 default。
    reset_preserved：是否属于「/reset（清对话）要保留、只有切角色才清」的短期态子集。
    """

    scope: str
    default: Any = _NO_DEFAULT
    factory: Any = None
    reset_preserved: bool = False

    def has_default(self) -> bool:
        return self.factory is not None or self.default is not _NO_DEFAULT

    def make_default(self) -> Any:
        if self.factory is not None:
            return self.factory()
        return copy.deepcopy(self.default)


G = SESSION_GLOBAL
C = CHARACTER_CONFIG
T = CHARACTER_TRANSIENT

# ── 唯一字段表 ──（新增 state 字段只在这里加一行；漏加也会按前缀/兜底正确归类）
STATE_SCHEMA: dict[str, Field] = {
    "custom_world_id": Field(C, default=""),
    "custom_world_snapshot": Field(C, default={}),
    "custom_import_source": Field(C, default={}),
    "custom_dialogue_examples": Field(C, default=""),
    "custom_opening_message": Field(C, default=""),
    "custom_alternate_greetings": Field(C, default=[]),
    # —— 会话全局：计时 / 早安 / 推送调度 ——
    "last_interaction": Field(G, factory=time.time),
    "last_morning_greet_date": Field(G, default=""),
    "daily_trigger_times": Field(G, default=[]),
    "daily_trigger_date": Field(G, default=""),
    "daily_triggered_times": Field(G, default=[]),
    # 推送诊断只存结果/原因码和来源指纹，不存正文；跨角色记录显式携带角色键。
    "push_diagnostics": Field(G, default=[]),
    "post_chat_push_date": Field(G, default=""),
    "post_chat_push_count": Field(G, default=0),
    "last_post_chat_push_time": Field(G, default=0.0),
    "web_search_date": Field(G, default=""),
    "web_search_count": Field(G, default=0),
    # 推送侧外部话题搜索配额（与聊天侧 web_search_count 独立，每天最多 1 次）。
    "push_topic_search_date": Field(G, default=""),
    "push_topic_search_count": Field(G, default=0),
    # 同一会话内角色互动推送：参与角色、每日上限以及当天已完成次数。
    "character_interaction_push": Field(G, default={
        "character_keys": [], "daily_limit": 0, "date": "", "count": 0,
    }),
    # —— 会话全局：角色池容器 / 初始化流程 ——
    "saved_characters": Field(G, default={}),
    "character_contexts": Field(G, default={}),
    "init_flow": Field(G, default={}),
    # —— 会话全局：NTR 进度 / 冻结 ——
    "ntr_stage_reached": Field(G, default=0),
    "ntr_reconcile_count": Field(G, default=0),
    "ntr_affection_reset": Field(G),  # 动态写入，不进默认表
    "frozen": Field(G, default=False),
    "frozen_at": Field(G, default=0),
    "web_hidden": Field(G, default=False),
    # —— session box：会话全局字段的嵌套容器（非破坏共存，保留上方 G 字段注册）——
    "session": Field(G, default={
        "last_interaction": 0,
        "last_morning_greet_date": "",
        "daily_trigger_times": [],
        "daily_trigger_date": "",
        "daily_triggered_times": [],
        "post_chat_push_date": "",
        "post_chat_push_count": 0,
        "last_post_chat_push_time": 0.0,
        "web_search_date": "",
        "web_search_count": 0,
        "push_topic_search_date": "",
        "push_topic_search_count": 0,
        "character_interaction_push": {
            "character_keys": [], "daily_limit": 0, "date": "", "count": 0,
        },
        "saved_characters": {},
        "character_contexts": {},
        "init_flow": {},
        "ntr_stage_reached": 0,
        "ntr_reconcile_count": 0,
        "ntr_affection_reset": False,
        "frozen": False,
        "frozen_at": 0,
        "web_hidden": False,
        "user_place": "",
        "user_place_label": "",
        "user_place_text": "",
        "user_place_updated_at": 0,
        "user_place_confidence": 0,
        "user_co_located": False,
        "user_place_source": "",
    }),

    # —— 角色配置：custom_* 身份/人设/外貌设定 ——
    "custom_scheduled_persona": Field(C, default=""),
    "custom_role_name": Field(C, default=""),
    "custom_bot_name": Field(C, default=""),
    "custom_bot_self_name": Field(C, default=""),
    "custom_user_address": Field(C, default=""),
    "custom_spatial_relationship": Field(C, default=""),
    "custom_location": Field(C, default=""),
    "custom_timezone_offset": Field(C, default=""),
    "custom_count": Field(C, default=""),
    "custom_positive_prefix": Field(C, default=""),
    "custom_default_hair": Field(C, default=""),
    "custom_default_eyes": Field(C, default=""),
    "custom_current_style": Field(C, default=""),
    "custom_scene_preference": Field(C, default=""),
    "custom_selfie_preference": Field(C, default=""),
    "custom_raw_profile_text": Field(C, default=""),
    "custom_prompt_intake": Field(C, default={}),
    "custom_allow_llm_change_appearance": Field(C, default=None),
    "custom_character": Field(C, default=""),
    "custom_series": Field(C, default=""),
    "custom_visual_character": Field(C, default=""),
    "custom_visual_series": Field(C, default=""),
    "custom_character_age_stage": Field(C, default=""),
    "custom_character_occupation": Field(C, default=""),
    "custom_character_day_anchor": Field(C, default=""),
    "custom_workday_wake_time": Field(C, default=""),
    "custom_workday_sleep_time": Field(C, default=""),
    "custom_weekend_wake_time": Field(C, default=""),
    "custom_weekend_sleep_time": Field(C, default=""),
    # —— 角色配置：非 custom_ 前缀的配置项（纯良度 / NSFW / 标志位）——
    "persona_user_set": Field(C, default=False),
    "purity": Field(C, default=None),
    "purity_user_set": Field(C, default=False),
    "nsfw_mode": Field(C, default=None),
    # —— character box：角色配置字段的嵌套容器（非破坏共存，保留上方 C 字段注册）——
    "character": Field(C, default={}),
    # —— 角色短期态：对话上下文 ——
    "recent_message_history": Field(T, default=[]),
    "chat_history": Field(T, default=[]),
    "checkpoint_summary": Field(T, default=""),
    "checkpoint_message_id": Field(T, default=0),
    "last_checkpoint_at": Field(T, default=0),
    "last_dream_at": Field(T, default=0),
    "last_dream_message_id": Field(T, default=0),
    # —— 角色短期态：照片历史 / 回图标志 ——
    "sent_photos_history": Field(T, default=[]),
    # 推送话题日志：跨 /新场景 保留（reset_preserved），切角色才清。
    # 用于话题级避重，避免短期上下文重置后推送复述上一次话题。
    "recent_push_topics": Field(T, default=[], reset_preserved=True),
    "photo_topic_controls": Field(T, default=[], reset_preserved=True),
    # 角色维度的网络推送话题池。每日首次 normal 独立话题推送结束后刷新；旧池参与时效性筛选。
    "push_web_topic_pool": Field(T, default={
        "date": "", "refresh_attempt_date": "", "search_query": "", "search_topic": "", "topics": [],
    }, reset_preserved=True),
    "replying_to_selfie": Field(T, default=False),
    "last_sent_selfie_time": Field(T, default=0),
    "last_sent_selfie_caption": Field(T, default=""),
    "last_sent_selfie_source_description": Field(T, default=""),
    "last_sent_selfie_replied": Field(T, default=False),
    # —— 角色短期态：当前穿着（clothing box）/ 生活档案（reset 保留，仅切角色才清）——
    # clothing 整盒作为一个短期态单元冻结/解冻/reset 保留；盒内沿用原字段名 + 新增持久裸体态。
    # 访问一律走本模块的访问器（get_outfit/set_wardrobe/…），不要直接下钻 state["clothing"][...]。
    "clothing": Field(T, default={
        "dynamic_appearance": "",   # 当前穿搭（渲染自 wardrobe）
        "wardrobe": {},             # 分槽衣柜（真源）
        "wardrobe_closet": {},      # 收藏的整套穿搭
        "wardrobe_item_states": {},  # 分槽衣物状态：half_off/damaged/removed；不破坏 wardrobe 本体
        "public_fallback_outfit": {}, # 公开场合兜底外出穿搭；仅公开场景生图时叠加，不覆盖当前穿搭
        "nudity": "",               # 持久裸体态（如 "completely nude"），空=穿着
        "nudity_at": 0.0,           # 裸体态确立时间，供 TTL 老化
    }, reset_preserved=True),
    "life_profile": Field(T, reset_preserved=True),  # 动态产生，不进默认表
    # —— 角色短期态：位置（place box）——
    # 用户位置已移入 session box（会话全局），place box 仅保留角色位置。
    # 访问一律走本模块的访问器，不要直接下钻 state["place"][...]。
    "place": Field(T, default={
        "character_place": "",
        "character_place_label": "",
        "character_place_text": "",
        "character_place_name": "",
        "character_place_updated_at": 0,
        "character_place_confidence": 0,
        "character_place_history": [],
        "rounds_since_location": 0,
        # 跨会话邂逅旅行覆盖：{"city": 目的城市, "until": 过期时间戳, "home_city": 原城市}；
        # 存在且未过期时城市读取点返回旅行城市，到期由 dream 结算清除。
        "travel_override": {},
    }, reset_preserved=False),
    # —— 角色短期态：对话上下文（context box）——
    # 聊天历史 / checkpoint / dream / 照片 / 短期场景边界 / 配图节奏 全部收进 state["context"] 子字典。
    # 访问一律走本模块的访问器，不要直接下钻 state["context"][...]。
    "context": Field(T, default={
        "recent_message_history": [],
        "chat_history": [],
        "checkpoint_summary": "",
        "checkpoint_message_id": 0,
        "last_checkpoint_at": 0,
        "last_dream_at": 0,
        "last_dream_message_id": 0,
        "sent_photos_history": [],
        "recent_push_topics": [],
        "push_web_topic_pool": {
            "date": "", "refresh_attempt_date": "", "search_query": "", "search_topic": "", "topics": [],
        },
        "replying_to_selfie": False,
        "last_sent_selfie_time": 0,
        "last_sent_selfie_caption": "",
        "last_sent_selfie_source_description": "",
        "last_sent_selfie_replied": False,
        "rounds_since_image": 0,
        "short_context_start": 0,
        "short_context_reset_time": 0,
        "short_context_reset_reason": "",
        # 以下 3 个字段此前未在 STATE_SCHEMA 注册（运行时动态产生），盒化时补入默认值。
        "last_message_text": "",
        "last_message_time": 0.0,
        "character_history_summary": "",
        "life_plan": {},
        # 工具换装后、checkpoint 前冻结的衣橱半稳定层文本；最新状态由历史 system 事件承接。
        "wardrobe_semistable_snapshot": {},
        # 上一次已进入聊天上下文的衣橱状态，用于识别 WebUI/命令在两轮之间的直接修改。
        "wardrobe_observed_snapshot": {},
    }, reset_preserved=False),
    "life_plan": Field(T, default={}, reset_preserved=True),
}


# ── 派生：默认值表（单一来源，供 _get_session_state setdefault 与清空复位）──
def state_defaults() -> dict[str, Any]:
    """会话 state 全部有默认值字段的默认值（每调用一次产生独立的可变对象副本）。"""
    return {key: f.make_default() for key, f in STATE_SCHEMA.items() if f.has_default()}


# ── 派生：三个归属集合 ──
SESSION_GLOBAL_STATE_KEYS = frozenset(k for k, f in STATE_SCHEMA.items() if f.scope == SESSION_GLOBAL)
# custom_ 前缀之外的角色配置项（标志位 / 纯良度 / NSFW），供前缀分类器补充。
CHARACTER_CONFIG_EXTRA_KEYS = frozenset(
    k for k, f in STATE_SCHEMA.items() if f.scope == CHARACTER_CONFIG and not k.startswith("custom_")
)
# 短期态里「/reset 清对话要保留、只有切角色才清」的子集（当前外型/穿搭/生活档案）。
RESET_PRESERVED_TRANSIENT_KEYS = frozenset(k for k, f in STATE_SCHEMA.items() if f.reset_preserved)


# ── 派生：两个分类器（保留前缀/兜底规则，未登记的新字段也能正确归类）──
def is_character_config_key(key: str) -> bool:
    """是否为「角色配置」字段：custom_ 前缀，或显式列出的非前缀配置项。"""
    return key.startswith("custom_") or key in CHARACTER_CONFIG_EXTRA_KEYS


def is_transient_state_key(key: str) -> bool:
    """是否为「角色短期态」字段：既非会话全局、也非角色配置，即随角色冻结/解冻/清空。

    新增字段默认跟角色走，漏配的失败方向是"正确隔离"而非串味。
    """
    return key not in SESSION_GLOBAL_STATE_KEYS and not is_character_config_key(key)


# ──────────────────────────────────────────────────────────────────────────
# 嵌套分盒（数据结构重构·阶段 1 的真正落地：把扁平 state 按域装进子盒子）
#
# 这是「先搭骨架」的一步：只提供 **分盒定义 + 扁平↔嵌套双向迁移**，不改任何 state 访问点
# （仍是 state["custom_bot_name"]）。之后再逐 box 把访问点切到 state["character"]["..."]。
#
# box 与 scope 是两个正交维度：scope 管「切角色时冻结/清空」，box 管「存储如何分组」。
# 为避免逐字段手标，box 由 scope 派生 + 短期态按域细分（clothing/place，其余归 context）。
# ──────────────────────────────────────────────────────────────────────────

BOX_SESSION = "session"        # 会话全局：计时/调度/NTR/frozen/角色池容器
BOX_CHARACTER = "character"    # 角色配置：角色卡（custom_* + purity + nsfw_mode）+ 派生生活档案
BOX_CLOTHING = "clothing"      # 当前穿着：穿搭/衣柜/收藏（+ 后续的持久裸体态）
BOX_PLACE = "place"            # 位置：用户位置 / 角色位置 / 同处判定
BOX_CONTEXT = "context"        # 对话上下文：聊天历史/checkpoint/dream/照片/短期场景边界

BOXES: tuple[str, ...] = (BOX_SESSION, BOX_CHARACTER, BOX_CLOTHING, BOX_PLACE, BOX_CONTEXT)

# 短期态里按域细分（其余短期态默认归 context）。
_CLOTHING_KEYS = frozenset({"clothing"})
_PLACE_KEYS = frozenset({"place"})
_CONTEXT_KEYS = frozenset({"context"})
# 短期态但归属角色域的派生缓存（生活档案：年龄段/职业/白天去向推断）。
_CHARACTER_DOMAIN_TRANSIENT = frozenset()


def box_for(key: str) -> str:
    """字段归哪个 box。未登记字段按前缀/兜底分类映射，保持与 scope 分类器一致。"""
    f = STATE_SCHEMA.get(key)
    scope = f.scope if f is not None else None
    if scope == SESSION_GLOBAL or (scope is None and key in SESSION_GLOBAL_STATE_KEYS):
        return BOX_SESSION
    if scope == CHARACTER_CONFIG or (scope is None and is_character_config_key(key)):
        return BOX_CHARACTER
    # 角色短期态：按域细分
    if key in _CLOTHING_KEYS:
        return BOX_CLOTHING
    if key in _PLACE_KEYS:
        return BOX_PLACE
    if key in _CONTEXT_KEYS:
        return BOX_CONTEXT
    if key in _CHARACTER_DOMAIN_TRANSIENT:
        return BOX_CONTEXT
    return BOX_CONTEXT


# 已登记字段 → box（派生表，便于查阅/测试）。
BOX_OF: dict[str, str] = {key: box_for(key) for key in STATE_SCHEMA}


# ──────────────────────────────────────────────────────────────────────────
# character box：第五个切换的盒。把角色配置字段（custom_* + purity + nsfw_mode 标志）从扁平
# 顶层收进 state["character"]。采用非破坏共存 + 双写：旧扁平键保留，未迁移调用点仍可读写；
# 新访问器优先读取扁平键，盒内值随之同步，确保旧数据重启后自动补盒。
# ──────────────────────────────────────────────────────────────────────────

_CHARACTER_DEFAULT: dict[str, Any] = {
    key: field.make_default()
    for key, field in STATE_SCHEMA.items()
    if field.scope == CHARACTER_CONFIG and key != BOX_CHARACTER and field.has_default()
}
_LEGACY_CHARACTER_FLAT_KEYS = tuple(_CHARACTER_DEFAULT.keys())


def ensure_character_box(state: dict[str, Any]) -> dict[str, Any]:
    """保证 state["character"] 存在且子键补齐；盒与旧扁平角色配置双向补齐（幂等）。

    与 context/session box 同构：不弹出扁平键，旧代码可继续 state["custom_*"]；
    访问器写入时盒与扁平键双写。这样线上只需重启，旧数据会自动拥有 character 盒。
    如果数据已经只有盒、缺旧扁平键，也会补回扁平键，避免旧调用点读不到。
    """
    box = state.get("character")
    if not isinstance(box, dict):
        box = {}
        state["character"] = box
    for key in _LEGACY_CHARACTER_FLAT_KEYS:
        if key in state:
            if key not in box:
                box[key] = state[key]
        elif key in box:
            state[key] = box[key]
    for key, default in _CHARACTER_DEFAULT.items():
        if key not in box:
            box[key] = copy.deepcopy(default)
        if key not in state:
            state[key] = copy.deepcopy(box[key])
    return box


def get_character_value(state: dict[str, Any], key: str, default: Any = None) -> Any:
    """读取角色配置字段。key 使用完整 state 键名，如 custom_bot_name / purity。"""
    box = ensure_character_box(state)
    if key in state:
        flat = state[key]
        if box.get(key) != flat:
            box[key] = flat
        return flat
    if key in box:
        return box[key]
    return default


def set_character_value(state: dict[str, Any], key: str, value: Any) -> None:
    """写入角色配置字段：盒 + 扁平键双写（向后兼容）。"""
    box = ensure_character_box(state)
    box[key] = value
    state[key] = value


def get_custom_value(state: dict[str, Any], key: str, default: Any = None) -> Any:
    """按配置键读取会话级 custom_ 覆盖，例如 key=positive_prefix。"""
    return get_character_value(state, f"custom_{key}", default)

# ──────────────────────────────────────────────────────────────────────────
# clothing box：第一个真正切换的盒。把穿搭/衣柜/收藏从扁平顶层收进 state["clothing"]，
# 并新增持久裸体态（nudity）。所有访问走下面的访问器，调用方不直接下钻盒内键名。
# ──────────────────────────────────────────────────────────────────────────

# 盒内默认值（与 STATE_SCHEMA["clothing"].default 同源含义）。
_CLOTHING_DEFAULT: dict[str, Any] = {
    "dynamic_appearance": "",
    "wardrobe": {},
    "wardrobe_closet": {},
    "wardrobe_item_states": {},
    "public_fallback_outfit": {},
    "nudity": "",
    "nudity_at": 0.0,
}
# 旧扁平字段名（顶层）→ 迁移进盒。
_LEGACY_CLOTHING_FLAT_KEYS = ("dynamic_appearance", "wardrobe", "wardrobe_closet", "wardrobe_item_states")
WARDROBE_ITEM_STATES = frozenset({"half_off", "damaged", "removed"})
_WARDROBE_ITEM_STATE_ALIASES = {
    "": "",
    "normal": "",
    "none": "",
    "clear": "",
    "reset": "",
    "恢复": "",
    "还原": "",
    "正常": "",
    "穿好": "",
    "整理好": "",
    "half": "half_off",
    "half-off": "half_off",
    "half_off": "half_off",
    "half_removed": "half_off",
    "half-removed": "half_off",
    "partly_off": "half_off",
    "slipped": "half_off",
    "pulled_aside": "half_off",
    "半脱": "half_off",
    "半褪": "half_off",
    "滑落": "half_off",
    "拉开": "half_off",
    "damaged": "damaged",
    "broken": "damaged",
    "torn": "damaged",
    "ripped": "damaged",
    "破损": "damaged",
    "撕破": "damaged",
    "撕裂": "damaged",
    "removed": "removed",
    "off": "removed",
    "taken_off": "removed",
    "take_off": "removed",
    "脱掉": "removed",
    "脱下": "removed",
    "不穿": "removed",
}


def normalize_outfit_string(text: str) -> str:
    """穿搭串归一：折叠内部空格 + 去重（大小写不敏感），保持顺序。

    剥衣 `remove_tag` 是裸 `text.replace(tag, "")`：worn 标签若带双空格/重复，会与渲染串
    对不上而删不掉（"脱不掉衣服"的直接原因）。写入时归一，使 worn 与渲染串一致、replace 必中。
    刻意只动空格/去重，不剔除发色/瞳色（那与临时换发功能绑定，全裸时由 base 兜底）。
    """
    seen: set[str] = set()
    out: list[str] = []
    for raw in str(text or "").split(","):
        tag = re.sub(r"\s+", " ", raw.strip()).strip()
        if not tag:
            continue
        key = tag.lower()
        if key in seen:
            continue
        seen.add(key)
        out.append(tag)
    return ", ".join(out)


def ensure_clothing_box(state: dict[str, Any]) -> dict[str, Any]:
    """保证 state["clothing"] 存在且子键补齐；把旧扁平 clothing 字段迁移进盒（幂等）。

    顺带对 dynamic_appearance 做归一（空格+去重），懒清理历史脏数据（双空格/重复标签）。
    """
    box = state.get("clothing")
    if not isinstance(box, dict):
        box = {}
        state["clothing"] = box
    for key in _LEGACY_CLOTHING_FLAT_KEYS:
        if key in state:  # 旧持久态：顶层有 → 搬进盒并删顶层
            box[key] = state.pop(key)
    for key, default in _CLOTHING_DEFAULT.items():
        if key not in box:
            box[key] = copy.deepcopy(default)
    normalized = normalize_outfit_string(box.get("dynamic_appearance", ""))
    if normalized != box.get("dynamic_appearance", ""):
        box["dynamic_appearance"] = normalized
    return box


def get_outfit(state: dict[str, Any]) -> str:
    return ensure_clothing_box(state).get("dynamic_appearance", "") or ""


def set_outfit(state: dict[str, Any], value: str) -> None:
    ensure_clothing_box(state)["dynamic_appearance"] = normalize_outfit_string(value)


def get_wardrobe(state: dict[str, Any]) -> dict[str, Any]:
    return ensure_clothing_box(state)["wardrobe"]


def set_wardrobe(state: dict[str, Any], value: Any) -> None:
    ensure_clothing_box(state)["wardrobe"] = value if isinstance(value, dict) else {}


def normalize_wardrobe_item_state(value: Any) -> str:
    """归一衣物状态。空串表示正常/清除状态标记。"""
    if isinstance(value, dict):
        value = value.get("state") or value.get("value") or ""
    key = str(value or "").strip().lower().replace(" ", "_")
    key = _WARDROBE_ITEM_STATE_ALIASES.get(key, key)
    return key if key in WARDROBE_ITEM_STATES else ""


def get_wardrobe_item_states(state: dict[str, Any]) -> dict[str, str]:
    """读取分槽衣物状态。"""
    box = ensure_clothing_box(state)
    raw = box.get("wardrobe_item_states")
    if not isinstance(raw, dict):
        return {}
    normalized: dict[str, str] = {}
    for slot, value in raw.items():
        slot_text = str(slot or "").strip()
        norm = normalize_wardrobe_item_state(value)
        if slot_text and norm:
            normalized[slot_text] = norm
    return normalized


def set_wardrobe_item_state(state: dict[str, Any], slot: str, value: Any) -> None:
    slot_text = str(slot or "").strip()
    if not slot_text:
        return
    states = dict(get_wardrobe_item_states(state))
    norm = normalize_wardrobe_item_state(value)
    if norm:
        states[slot_text] = norm
    else:
        states.pop(slot_text, None)
    ensure_clothing_box(state)["wardrobe_item_states"] = states


def clear_wardrobe_item_states(state: dict[str, Any], slots: list[str] | tuple[str, ...] | set[str] | None = None) -> None:
    if slots is None:
        ensure_clothing_box(state)["wardrobe_item_states"] = {}
        return
    states = dict(get_wardrobe_item_states(state))
    for slot in slots:
        states.pop(str(slot or "").strip(), None)
    ensure_clothing_box(state)["wardrobe_item_states"] = states


def prune_wardrobe_item_states(state: dict[str, Any], wardrobe: dict[str, Any] | None = None) -> None:
    """删除已不在当前衣柜里的状态标记，避免孤立状态污染后续 prompt。"""
    if wardrobe is None:
        wardrobe = get_wardrobe(state)
    if not isinstance(wardrobe, dict):
        wardrobe = {}
    states = get_wardrobe_item_states(state)
    kept = {
        slot: value
        for slot, value in states.items()
        if str(wardrobe.get(slot) or "").strip()
    }
    if kept != states:
        ensure_clothing_box(state)["wardrobe_item_states"] = kept


def get_closet(state: dict[str, Any]) -> dict[str, Any]:
    return ensure_clothing_box(state)["wardrobe_closet"]


def set_closet(state: dict[str, Any], value: Any) -> None:
    ensure_clothing_box(state)["wardrobe_closet"] = value if isinstance(value, dict) else {}


def get_public_fallback_outfit(state: dict[str, Any]) -> dict[str, Any]:
    value = ensure_clothing_box(state).get("public_fallback_outfit")
    return value if isinstance(value, dict) else {}


def set_public_fallback_outfit(state: dict[str, Any], value: Any) -> None:
    ensure_clothing_box(state)["public_fallback_outfit"] = value if isinstance(value, dict) else {}


def clear_public_fallback_outfit(state: dict[str, Any]) -> None:
    ensure_clothing_box(state)["public_fallback_outfit"] = {}


def get_nudity(state: dict[str, Any]) -> str:
    return ensure_clothing_box(state).get("nudity", "") or ""


def get_nudity_at(state: dict[str, Any]) -> float:
    try:
        return float(ensure_clothing_box(state).get("nudity_at", 0) or 0)
    except (TypeError, ValueError):
        return 0.0


def set_nudity(state: dict[str, Any], level: str, *, at: float) -> None:
    box = ensure_clothing_box(state)
    level = (level or "").strip()
    box["nudity"] = level
    box["nudity_at"] = float(at or 0) if level else 0.0


def clear_nudity(state: dict[str, Any]) -> None:
    box = ensure_clothing_box(state)
    box["nudity"] = ""
    box["nudity_at"] = 0.0


# ──────────────────────────────────────────────────────────────────────────
# place box：第二个切换的盒。把用户位置 / 角色位置 / 同处判定从扁平顶层收进
# state["place"]。所有访问走下面的访问器，调用方不直接下钻盒内键名。
# ──────────────────────────────────────────────────────────────────────────

# 盒内默认值（与 STATE_SCHEMA["place"].default 同源含义）。
_PLACE_DEFAULT: dict[str, Any] = {
    "character_place": "",
    "character_place_label": "",
    "character_place_text": "",
    "character_place_name": "",
    "character_place_updated_at": 0,
    "character_place_confidence": 0,
    "character_place_history": [],
    "rounds_since_location": 0,
    "travel_override": {},
}
_LEGACY_PLACE_FLAT_KEYS = (
    "character_place", "character_place_label", "character_place_text", "character_place_name",
    "character_place_updated_at", "character_place_confidence", "character_place_history",
    "rounds_since_location",
)


def ensure_place_box(state: dict[str, Any]) -> dict[str, Any]:
    """保证 state["place"] 存在且子键补齐；把旧扁平 place 字段迁移进盒（幂等）。"""
    box = state.get("place")
    if not isinstance(box, dict):
        box = {}
        state["place"] = box
    for key in _LEGACY_PLACE_FLAT_KEYS:
        if key in state:
            box[key] = state.pop(key)
    for key, default in _PLACE_DEFAULT.items():
        if key not in box:
            box[key] = copy.deepcopy(default)
    return box


# ── 用户位置访问器 ──

def get_user_place(state: dict[str, Any]) -> str:
    val = _session_get(state, "user_place")
    # 兼容旧数据：session box 无值时从 place box 迁移（一次性）。
    if not val:
        old_box = state.get("place")
        if isinstance(old_box, dict) and old_box.get("user_place"):
            val = old_box["user_place"]
            _session_set(state, "user_place", val)
    return (val or "").strip()

def get_user_place_label(state: dict[str, Any]) -> str:
    val = _session_get(state, "user_place_label")
    if not val:
        old_box = state.get("place")
        if isinstance(old_box, dict) and old_box.get("user_place_label"):
            val = old_box["user_place_label"]
            _session_set(state, "user_place_label", val)
    return val or ""

def get_user_place_text(state: dict[str, Any]) -> str:
    val = _session_get(state, "user_place_text")
    if not val:
        old_box = state.get("place")
        if isinstance(old_box, dict) and old_box.get("user_place_text"):
            val = old_box["user_place_text"]
            _session_set(state, "user_place_text", val)
    return val or ""

def get_user_place_updated_at(state: dict[str, Any]) -> float:
    try:
        val = _session_get(state, "user_place_updated_at", coerce=float)
        if not val:
            old_box = state.get("place")
            if isinstance(old_box, dict) and old_box.get("user_place_updated_at"):
                val = old_box["user_place_updated_at"]
                _session_set(state, "user_place_updated_at", float(val or 0))
        return float(val or 0)
    except (TypeError, ValueError):
        return 0.0

def get_user_place_confidence(state: dict[str, Any]) -> float:
    try:
        val = _session_get(state, "user_place_confidence", coerce=float)
        if not val:
            old_box = state.get("place")
            if isinstance(old_box, dict) and old_box.get("user_place_confidence"):
                val = old_box["user_place_confidence"]
                _session_set(state, "user_place_confidence", float(val or 0))
        return float(val or 0)
    except (TypeError, ValueError):
        return 0.0

def get_user_co_located(state: dict[str, Any]) -> bool:
    val = _session_get(state, "user_co_located", coerce=bool)
    if not val:
        old_box = state.get("place")
        if isinstance(old_box, dict) and old_box.get("user_co_located"):
            val = old_box["user_co_located"]
            _session_set(state, "user_co_located", bool(val))
    return bool(val or False)

def get_user_place_source(state: dict[str, Any]) -> str:
    val = _session_get(state, "user_place_source")
    if not val:
        old_box = state.get("place")
        if isinstance(old_box, dict) and old_box.get("user_place_source"):
            val = old_box["user_place_source"]
            _session_set(state, "user_place_source", val)
    return val or ""

def set_user_place(state: dict[str, Any], *, key="", label="", text="",
                   updated_at=None, confidence=None, co_located=None, source=None):
    box = ensure_session_box(state)
    if key is not None:
        box["user_place"] = key or ""
        state["user_place"] = key or ""
    if label is not None:
        box["user_place_label"] = label or ""
        state["user_place_label"] = label or ""
    if text is not None:
        box["user_place_text"] = text or ""
        state["user_place_text"] = text or ""
    if updated_at is not None:
        box["user_place_updated_at"] = float(updated_at or 0)
        state["user_place_updated_at"] = float(updated_at or 0)
    if confidence is not None:
        box["user_place_confidence"] = float(confidence or 0)
        state["user_place_confidence"] = float(confidence or 0)
    if co_located is not None:
        box["user_co_located"] = bool(co_located)
        state["user_co_located"] = bool(co_located)
    if source is not None:
        box["user_place_source"] = source or ""
        state["user_place_source"] = source or ""

def set_user_co_located(state: dict[str, Any], value: bool):
    box = ensure_session_box(state)
    box["user_co_located"] = bool(value)
    state["user_co_located"] = bool(value)


# ── 角色位置访问器 ──

def get_character_place(state: dict[str, Any]) -> str:
    return (ensure_place_box(state).get("character_place") or "").strip()

def get_character_place_label(state: dict[str, Any]) -> str:
    return ensure_place_box(state).get("character_place_label") or ""

def get_character_place_text(state: dict[str, Any]) -> str:
    return ensure_place_box(state).get("character_place_text") or ""

def get_character_place_name(state: dict[str, Any]) -> str:
    return (ensure_place_box(state).get("character_place_name") or "").strip()

def get_character_place_updated_at(state: dict[str, Any]) -> float:
    try:
        return float(ensure_place_box(state).get("character_place_updated_at", 0) or 0)
    except (TypeError, ValueError):
        return 0.0

def get_character_place_confidence(state: dict[str, Any]) -> float:
    try:
        return float(ensure_place_box(state).get("character_place_confidence", 0) or 0)
    except (TypeError, ValueError):
        return 0.0

def get_character_place_history(state: dict[str, Any]) -> list:
    val = ensure_place_box(state).get("character_place_history")
    return val if isinstance(val, list) else []

def get_rounds_since_location(state: dict[str, Any]) -> int:
    try:
        return int(ensure_place_box(state).get("rounds_since_location", 0) or 0)
    except (TypeError, ValueError):
        return 0

def set_character_place(state: dict[str, Any], *, key="", label="", text="",
                        name="", updated_at=None, confidence=None, rounds=None):
    box = ensure_place_box(state)
    if key is not None:
        box["character_place"] = key or ""
    if label is not None:
        box["character_place_label"] = label or ""
    if text is not None:
        box["character_place_text"] = text or ""
    if name is not None:
        box["character_place_name"] = name or ""
    if updated_at is not None:
        box["character_place_updated_at"] = float(updated_at or 0)
    if confidence is not None:
        box["character_place_confidence"] = float(confidence or 0)
    if rounds is not None:
        box["rounds_since_location"] = int(rounds or 0)

def set_character_place_updated_at(state: dict[str, Any], value: float):
    ensure_place_box(state)["character_place_updated_at"] = float(value or 0)

def set_character_place_history(state: dict[str, Any], value: list):
    ensure_place_box(state)["character_place_history"] = list(value or [])

def append_character_place_history(state: dict[str, Any], entry: dict, *, max_len: int = 20):
    box = ensure_place_box(state)
    hist = box.get("character_place_history")
    if not isinstance(hist, list):
        hist = []
    hist.append(entry)
    box["character_place_history"] = hist[-max_len:]

def set_rounds_since_location(state: dict[str, Any], value: int):
    ensure_place_box(state)["rounds_since_location"] = int(value or 0)

def increment_rounds_since_location(state: dict[str, Any]):
    box = ensure_place_box(state)
    box["rounds_since_location"] = int(box.get("rounds_since_location", 0) or 0) + 1


# ── 旅行覆盖（跨会话角色邂逅：角色暂居另一城市，当天有效）──

def get_travel_override(state: dict[str, Any]) -> dict[str, Any]:
    """读取旅行覆盖 {city, until, home_city}；无覆盖时返回 {}。不做过期判断。"""
    value = ensure_place_box(state).get("travel_override")
    return dict(value) if isinstance(value, dict) else {}


def set_travel_override(state: dict[str, Any], *, city: str, until: float, home_city: str = "") -> None:
    ensure_place_box(state)["travel_override"] = {
        "city": str(city or "").strip(),
        "until": float(until or 0),
        "home_city": str(home_city or "").strip(),
    }


def clear_travel_override(state: dict[str, Any]) -> None:
    ensure_place_box(state)["travel_override"] = {}


# ──────────────────────────────────────────────────────────────────────────
# context box：第三个切换的盒。把对话上下文 / checkpoint / dream / 照片历史 /
# 短期场景边界 / 配图节奏 从扁平顶层收进 state["context"]。
# 所有访问走下面的访问器，调用方不直接下钻盒内键名。
# ──────────────────────────────────────────────────────────────────────────

# 盒内默认值（与 STATE_SCHEMA["context"].default 同源含义）。
_CONTEXT_DEFAULT: dict[str, Any] = {
    "recent_message_history": [],
    "chat_history": [],
    "checkpoint_summary": "",
    "checkpoint_message_id": 0,
    "last_checkpoint_at": 0,
    "last_dream_at": 0,
    "last_dream_message_id": 0,
    "sent_photos_history": [],
    "recent_push_topics": [],
    "push_web_topic_pool": {
        "date": "", "refresh_attempt_date": "", "search_query": "", "search_topic": "", "topics": [],
    },
    "replying_to_selfie": False,
    "last_sent_selfie_time": 0,
    "last_sent_selfie_caption": "",
    "last_sent_selfie_source_description": "",
    "last_sent_selfie_replied": False,
    "rounds_since_image": 0,
    "short_context_start": 0,
    "short_context_reset_time": 0,
    "short_context_reset_reason": "",
    "last_message_text": "",
    "last_message_time": 0.0,
    "character_history_summary": "",
    "life_plan": {},
    "wardrobe_semistable_snapshot": {},
    "wardrobe_observed_snapshot": {},
}
_LEGACY_CONTEXT_FLAT_KEYS = (
    "recent_message_history", "chat_history", "checkpoint_summary",
    "checkpoint_message_id", "last_checkpoint_at", "last_dream_at",
    "last_dream_message_id", "sent_photos_history", "recent_push_topics", "push_web_topic_pool",
    "replying_to_selfie",
    "last_sent_selfie_time", "last_sent_selfie_caption",
    "last_sent_selfie_source_description", "last_sent_selfie_replied",
    "rounds_since_image", "short_context_start", "short_context_reset_time",
    "short_context_reset_reason", "last_message_text", "last_message_time",
    "character_history_summary", "life_plan", "wardrobe_semistable_snapshot", "wardrobe_observed_snapshot",
)


def ensure_context_box(state: dict[str, Any]) -> dict[str, Any]:
    """保证 state["context"] 存在且子键补齐；把旧扁平 context 字段迁移进盒（幂等）。

    与 clothing/place box 不同：context 访问点极多（~97 个），改为**不弹出**扁平旧键——
    盒与扁平共存。accessors 读取时优先盒（盒由 ensure + set 维护），摊平情况下
    box 为空或 stale 时回落扁平键值。写入走 accessor，两边同时生效。
    """
    box = state.get("context")
    if not isinstance(box, dict):
        box = {}
        state["context"] = box
    # 懒迁移：扁平值一次性拷贝进盒（不弹出，箱键共存以供回落）
    for key in _LEGACY_CONTEXT_FLAT_KEYS:
        if key in state and key not in box:
            box[key] = state[key]
    for key, default in _CONTEXT_DEFAULT.items():
        if key not in box:
            box[key] = copy.deepcopy(default)
    return box


def _context_get(state: dict[str, Any], key: str, *, is_list: bool = False, coerce=int):
    """读取 context 字段：**扁平键优先**（盒内值可能陈旧），不存在时回落盒。

    策略：context 盒与扁平键共存。ensure_context_box 不弹出旧键；accessor 写入双写。
    但测试/旧代码可能直接写扁平键，导致盒内值陈旧。读取时一律扁平优先，
    这样直写扁平键的调用方（测试、未迁移代码）能立刻被读回。
    """
    flat = state.get(key)
    box = ensure_context_box(state)
    if is_list:
        if isinstance(flat, list):
            # 扁平存在 → 用它（即使为空列表；认为调用方有意清空）
            if flat != box.get(key):
                box[key] = flat  # 回写同步
            return flat
        val = box.get(key)
        return val if isinstance(val, list) else []
    if isinstance(flat, str):
        if flat != box.get(key, ""):
            box[key] = flat
        return flat
    if isinstance(flat, (int, float)):
        return coerce(flat)
    if isinstance(flat, bool):
        if flat != box.get(key):
            box[key] = flat
        return flat
    if flat is not None:
        return flat
    # 扁平不存在 → 回落盒
    val = box.get(key)
    if is_list:
        return val if isinstance(val, list) else []
    if isinstance(val, (int, float)):
        return coerce(val)
    return val


def _context_set(state: dict[str, Any], key: str, value: Any):
    """写入 context 字段：盒 + 扁平键双写（向后兼容）。"""
    box = ensure_context_box(state)
    box[key] = value
    state[key] = value  # 扁平键同步


# ── 对话历史 ──

def get_recent_message_history(state):
    return _context_get(state, "recent_message_history", is_list=True)

def set_recent_message_history(state, value):
    _context_set(state, "recent_message_history", list(value or []))

def get_chat_history(state):
    return _context_get(state, "chat_history", is_list=True)

def set_chat_history(state, value):
    _context_set(state, "chat_history", list(value or []))


def get_wardrobe_semistable_snapshot(state: dict[str, Any]) -> dict[str, Any]:
    value = _context_get(state, "wardrobe_semistable_snapshot")
    if not isinstance(value, dict):
        return {}
    if not value.get("active"):
        return {}
    snapshot: dict[str, Any] = {
        "active": "1",
        "visual_context": str(value.get("visual_context") or ""),
        "closet_context": str(value.get("closet_context") or ""),
        "state_signature": str(value.get("state_signature") or ""),
    }
    if isinstance(value.get("wardrobe"), dict):
        snapshot["wardrobe"] = dict(value["wardrobe"])
    if isinstance(value.get("item_states"), dict):
        snapshot["item_states"] = dict(value["item_states"])
    snapshot["outfit"] = str(value.get("outfit") or "")
    snapshot["nudity"] = str(value.get("nudity") or "")
    return snapshot


def set_wardrobe_semistable_snapshot(state: dict[str, Any], value: Any) -> None:
    raw = value if isinstance(value, dict) else {}
    normalized = ({
        "active": True,
        "visual_context": str(raw.get("visual_context") or ""),
        "closet_context": str(raw.get("closet_context") or ""),
        "state_signature": str(raw.get("state_signature") or ""),
        "wardrobe": dict(raw.get("wardrobe") or {}) if isinstance(raw.get("wardrobe"), dict) else {},
        "item_states": dict(raw.get("item_states") or {}) if isinstance(raw.get("item_states"), dict) else {},
        "outfit": str(raw.get("outfit") or ""),
        "nudity": str(raw.get("nudity") or ""),
    } if raw else {})
    _context_set(state, "wardrobe_semistable_snapshot", normalized)


def clear_wardrobe_semistable_snapshot(state: dict[str, Any]) -> None:
    _context_set(state, "wardrobe_semistable_snapshot", {})


def get_wardrobe_observed_snapshot(state: dict[str, Any]) -> dict[str, str]:
    value = _context_get(state, "wardrobe_observed_snapshot")
    return dict(value) if isinstance(value, dict) else {}


def set_wardrobe_observed_snapshot(state: dict[str, Any], value: Any) -> None:
    _context_set(state, "wardrobe_observed_snapshot", dict(value) if isinstance(value, dict) else {})


def clear_wardrobe_observed_snapshot(state: dict[str, Any]) -> None:
    _context_set(state, "wardrobe_observed_snapshot", {})


# ── checkpoint ──

def get_checkpoint_summary(state):
    return (_context_get(state, "checkpoint_summary") or "").strip()

def set_checkpoint_summary(state, value):
    _context_set(state, "checkpoint_summary", str(value or ""))

def get_checkpoint_message_id(state):
    try:
        return int(_context_get(state, "checkpoint_message_id", coerce=int))
    except (TypeError, ValueError):
        return 0

def set_checkpoint_message_id(state, value):
    _context_set(state, "checkpoint_message_id", int(value or 0))

def get_last_checkpoint_at(state):
    try:
        return float(_context_get(state, "last_checkpoint_at", coerce=float))
    except (TypeError, ValueError):
        return 0.0

def set_last_checkpoint_at(state, value):
    _context_set(state, "last_checkpoint_at", float(value or 0))


# ── dream ──

def get_last_dream_at(state):
    try:
        return float(_context_get(state, "last_dream_at", coerce=float))
    except (TypeError, ValueError):
        return 0.0

def set_last_dream_at(state, value):
    _context_set(state, "last_dream_at", float(value or 0))

def get_last_dream_message_id(state):
    try:
        return int(_context_get(state, "last_dream_message_id", coerce=int))
    except (TypeError, ValueError):
        return 0

def set_last_dream_message_id(state, value):
    _context_set(state, "last_dream_message_id", int(value or 0))


# ── 照片历史 ──

def get_sent_photos_history(state):
    return _context_get(state, "sent_photos_history", is_list=True)

def set_sent_photos_history(state, value):
    _context_set(state, "sent_photos_history", list(value or []))

# ── 推送话题日志（话题级避重，跨 /新场景 保留）──
# 每条结构：{"ts": float, "caption": str, "scene": str, "topic": str, "topic_guides": list[str]}
# topic 是从 caption/scene 提炼的简短话题签名，供 planner 做话题级避重。
def get_recent_push_topics(state) -> list[dict[str, Any]]:
    value = _context_get(state, "recent_push_topics", is_list=True)
    return value if isinstance(value, list) else []

def set_recent_push_topics(state, value):
    _context_set(state, "recent_push_topics", list(value or []))

# ── 网络推送话题池（按角色保存，跨 /新场景 保留）──
def get_push_web_topic_pool(state) -> dict[str, Any]:
    value = _context_get(state, "push_web_topic_pool")
    if not isinstance(value, dict):
        return {"date": "", "refresh_attempt_date": "", "search_query": "", "search_topic": "", "topics": []}
    topics = value.get("topics")
    return {
        "date": str(value.get("date") or "").strip(),
        "refresh_attempt_date": str(value.get("refresh_attempt_date") or "").strip(),
        "search_query": str(value.get("search_query") or "").strip(),
        "search_topic": str(value.get("search_topic") or "").strip(),
        "topics": list(topics) if isinstance(topics, list) else [],
    }

def set_push_web_topic_pool(state, value):
    raw = value if isinstance(value, dict) else {}
    topics = raw.get("topics")
    _context_set(state, "push_web_topic_pool", {
        "date": str(raw.get("date") or "").strip(),
        "refresh_attempt_date": str(raw.get("refresh_attempt_date") or "").strip(),
        "search_query": str(raw.get("search_query") or "").strip(),
        "search_topic": str(raw.get("search_topic") or "").strip(),
        "topics": list(topics) if isinstance(topics, list) else [],
    })

def get_replying_to_selfie(state):
    return bool(_context_get(state, "replying_to_selfie"))

def set_replying_to_selfie(state, value):
    _context_set(state, "replying_to_selfie", bool(value))

def get_last_sent_selfie_time(state):
    try:
        return float(_context_get(state, "last_sent_selfie_time", coerce=float))
    except (TypeError, ValueError):
        return 0.0

def set_last_sent_selfie_time(state, value):
    _context_set(state, "last_sent_selfie_time", float(value or 0))

def get_last_sent_selfie_caption(state):
    return (_context_get(state, "last_sent_selfie_caption") or "").strip()

def set_last_sent_selfie_caption(state, value):
    _context_set(state, "last_sent_selfie_caption", str(value or ""))

def get_last_sent_selfie_source_description(state):
    return (_context_get(state, "last_sent_selfie_source_description") or "").strip()

def set_last_sent_selfie_source_description(state, value):
    _context_set(state, "last_sent_selfie_source_description", str(value or ""))

def get_last_sent_selfie_replied(state):
    return bool(_context_get(state, "last_sent_selfie_replied"))

def set_last_sent_selfie_replied(state, value):
    _context_set(state, "last_sent_selfie_replied", bool(value))


# ── 配图节奏 ──

def get_rounds_since_image(state):
    try:
        return int(_context_get(state, "rounds_since_image", coerce=int))
    except (TypeError, ValueError):
        return 0

def set_rounds_since_image(state, value):
    _context_set(state, "rounds_since_image", int(value or 0))

def increment_rounds_since_image(state):
    box = ensure_context_box(state)
    cur = int(box.get("rounds_since_image", 0) or 0) + 1
    box["rounds_since_image"] = cur
    state["rounds_since_image"] = cur  # 扁平同步


# ── 短期场景边界 ──

def get_short_context_start(state):
    try:
        return int(_context_get(state, "short_context_start", coerce=int))
    except (TypeError, ValueError):
        return 0

def set_short_context_start(state, value):
    _context_set(state, "short_context_start", int(value or 0))

def get_short_context_reset_time(state):
    try:
        return float(_context_get(state, "short_context_reset_time", coerce=float))
    except (TypeError, ValueError):
        return 0.0

def set_short_context_reset_time(state, value):
    _context_set(state, "short_context_reset_time", float(value or 0))

def get_short_context_reset_reason(state):
    return (_context_get(state, "short_context_reset_reason") or "").strip()

def set_short_context_reset_reason(state, value):
    _context_set(state, "short_context_reset_reason", str(value or ""))


# ── 对话文本 ──

def get_last_message_text(state):
    return (_context_get(state, "last_message_text") or "").strip()

def set_last_message_text(state, value):
    _context_set(state, "last_message_text", str(value or ""))

def get_last_message_time(state):
    try:
        return float(_context_get(state, "last_message_time", coerce=float))
    except (TypeError, ValueError):
        return 0.0

def set_last_message_time(state, value):
    _context_set(state, "last_message_time", float(value or 0))

def get_character_history_summary(state):
    return (_context_get(state, "character_history_summary") or "").strip()

def set_character_history_summary(state, value):
    _context_set(state, "character_history_summary", str(value or ""))


def get_life_plan_payload(state) -> dict[str, Any]:
    value = _context_get(state, "life_plan")
    return value if isinstance(value, dict) else {}


def set_life_plan_payload(state, value: Any) -> None:
    _context_set(state, "life_plan", value if isinstance(value, dict) else {})


# ──────────────────────────────────────────────────────────────────────────
# session box：第四个切换的盒。把会话全局字段（计时/调度/NTR/frozen/角色池容器）
# 从扁平顶层收进 state["session"]。
# 与 context 盒同构：非破坏共存（扁平键保留不弹出）+ 双写。
# 但保留 Field(G) 注册——扁平键继续被分类器归为全局，永不随角色冻结。
# ──────────────────────────────────────────────────────────────────────────

_SESSION_DEFAULT: dict[str, Any] = {
    "last_interaction": 0,          # 实际值由 factory=time.time 产生，ensure 中特殊处理
    "last_morning_greet_date": "",
    "daily_trigger_times": [],
    "daily_trigger_date": "",
    "daily_triggered_times": [],
    "post_chat_push_date": "",
    "post_chat_push_count": 0,
    "last_post_chat_push_time": 0.0,
    "web_search_date": "",
    "web_search_count": 0,
    "push_topic_search_date": "",
    "push_topic_search_count": 0,
    "character_interaction_push": {
        "character_keys": [], "daily_limit": 0, "date": "", "count": 0,
    },
    "saved_characters": {},
    "character_contexts": {},
    "init_flow": {},
    "ntr_stage_reached": 0,
    "ntr_reconcile_count": 0,
    "ntr_affection_reset": False,
    "frozen": False,
    "frozen_at": 0,
    "user_place": "",
    "user_place_label": "",
    "user_place_text": "",
    "user_place_updated_at": 0,
    "user_place_confidence": 0,
    "user_co_located": False,
    "user_place_source": "",
}
_LEGACY_SESSION_FLAT_KEYS = (
    "last_interaction", "last_morning_greet_date",
    "daily_trigger_times", "daily_trigger_date", "daily_triggered_times",
    "post_chat_push_date", "post_chat_push_count", "last_post_chat_push_time",
    "web_search_date", "web_search_count",
    "push_topic_search_date", "push_topic_search_count",
    "character_interaction_push",
    "saved_characters", "character_contexts", "init_flow",
    "ntr_stage_reached", "ntr_reconcile_count", "ntr_affection_reset",
    "frozen", "frozen_at",
    "user_place", "user_place_label", "user_place_text",
    "user_place_updated_at", "user_place_confidence",
    "user_co_located", "user_place_source",
)


def ensure_session_box(state: dict[str, Any]) -> dict[str, Any]:
    """保证 state["session"] 存在且子键补齐；把旧扁平 session 字段迁移进盒（幂等）。

    与 context 盒同构：非破坏（不弹出扁平键，盒与扁平共存）。
    特例：last_interaction 缺失时种 time.time()（保留 factory 语义）。
    """
    box = state.get("session")
    if not isinstance(box, dict):
        box = {}
        state["session"] = box
    # 懒迁移：扁平值一次性拷贝进盒（不弹出）
    for key in _LEGACY_SESSION_FLAT_KEYS:
        if key in state and key not in box:
            box[key] = state[key]
    for key, default in _SESSION_DEFAULT.items():
        if key not in box:
            if key == "last_interaction":
                # factory=time.time：缺失时种当前时间
                import time as _time
                box[key] = float(state.get(key, 0) or 0) or _time.time()
            else:
                box[key] = copy.deepcopy(default)
    return box


def _session_get(state: dict[str, Any], key: str, *, is_list: bool = False, coerce=int, is_dict: bool = False):
    """读取 session 字段：**扁平键优先**（盒内值可能陈旧），不存在时回落盒。"""
    flat = state.get(key)
    box = ensure_session_box(state)
    if is_list:
        if isinstance(flat, list):
            if flat != box.get(key):
                box[key] = flat
            return flat
        val = box.get(key)
        return val if isinstance(val, list) else []
    if is_dict:
        if isinstance(flat, dict):
            if flat != box.get(key):
                box[key] = flat
            return flat
        val = box.get(key)
        return val if isinstance(val, dict) else {}
    if isinstance(flat, str):
        if flat != box.get(key, ""):
            box[key] = flat
        return flat
    if isinstance(flat, bool):
        if flat != box.get(key):
            box[key] = flat
        return flat
    if isinstance(flat, (int, float)):
        if flat != box.get(key):
            box[key] = flat
        return coerce(flat)
    if flat is not None:
        return flat
    val = box.get(key)
    if isinstance(val, (int, float)):
        return coerce(val)
    return val


def _session_set(state: dict[str, Any], key: str, value: Any):
    """写入 session 字段：盒 + 扁平键双写（向后兼容）。"""
    box = ensure_session_box(state)
    box[key] = value
    state[key] = value


# ── 计时/调度 ──

def get_last_interaction(state):
    try:
        return float(_session_get(state, "last_interaction", coerce=float))
    except (TypeError, ValueError):
        return 0.0

def set_last_interaction(state, value):
    _session_set(state, "last_interaction", float(value or 0))

def get_last_morning_greet_date(state):
    return (_session_get(state, "last_morning_greet_date") or "").strip()

def set_last_morning_greet_date(state, value):
    _session_set(state, "last_morning_greet_date", str(value or ""))

def get_daily_trigger_times(state):
    return _session_get(state, "daily_trigger_times", is_list=True)

def set_daily_trigger_times(state, value):
    _session_set(state, "daily_trigger_times", list(value or []))

def get_daily_trigger_date(state):
    return (_session_get(state, "daily_trigger_date") or "").strip()

def set_daily_trigger_date(state, value):
    _session_set(state, "daily_trigger_date", str(value or ""))

def get_daily_triggered_times(state):
    return _session_get(state, "daily_triggered_times", is_list=True)


def get_push_diagnostics(state):
    return _session_get(state, "push_diagnostics", is_list=True)


def set_push_diagnostics(state, value):
    _session_set(state, "push_diagnostics", value)

def set_daily_triggered_times(state, value):
    _session_set(state, "daily_triggered_times", list(value or []))


def get_post_chat_push_date(state):
    return (_session_get(state, "post_chat_push_date") or "").strip()

def set_post_chat_push_date(state, value):
    _session_set(state, "post_chat_push_date", str(value or ""))

def get_post_chat_push_count(state):
    try:
        return int(_session_get(state, "post_chat_push_count", coerce=int) or 0)
    except (TypeError, ValueError):
        return 0

def set_post_chat_push_count(state, value):
    _session_set(state, "post_chat_push_count", int(value or 0))

def get_last_post_chat_push_time(state):
    try:
        return float(_session_get(state, "last_post_chat_push_time", coerce=float) or 0)
    except (TypeError, ValueError):
        return 0.0

def set_last_post_chat_push_time(state, value):
    _session_set(state, "last_post_chat_push_time", float(value or 0))

def get_web_search_date(state):
    return (_session_get(state, "web_search_date") or "").strip()

def set_web_search_date(state, value):
    _session_set(state, "web_search_date", str(value or ""))

def get_web_search_count(state):
    try:
        return int(_session_get(state, "web_search_count", coerce=int) or 0)
    except (TypeError, ValueError):
        return 0

def set_web_search_count(state, value):
    _session_set(state, "web_search_count", int(value or 0))

# 推送侧外部话题搜索配额（每天最多 1 次，与聊天侧独立）
def get_push_topic_search_date(state):
    return (_session_get(state, "push_topic_search_date") or "").strip()

def set_push_topic_search_date(state, value):
    _session_set(state, "push_topic_search_date", str(value or ""))

def get_push_topic_search_count(state):
    try:
        return int(_session_get(state, "push_topic_search_count", coerce=int) or 0)
    except (TypeError, ValueError):
        return 0

def set_push_topic_search_count(state, value):
    _session_set(state, "push_topic_search_count", int(value or 0))


def _normalize_character_interaction_push(value: Any) -> dict[str, Any]:
    """归一化同会话角色互动推送设置，保留空字符串作为默认角色键。"""
    raw = value if isinstance(value, dict) else {}
    keys: list[str] = []
    seen: set[str] = set()
    raw_keys = raw.get("character_keys")
    for item in raw_keys if isinstance(raw_keys, list) else []:
        key = str(item or "").strip()
        if key not in seen:
            seen.add(key)
            keys.append(key)
    try:
        daily_limit = max(0, min(20, int(raw.get("daily_limit") or 0)))
    except (TypeError, ValueError):
        daily_limit = 0
    try:
        count = max(0, int(raw.get("count") or 0))
    except (TypeError, ValueError):
        count = 0
    return {
        "character_keys": keys,
        "daily_limit": daily_limit,
        "date": str(raw.get("date") or "").strip(),
        "count": count,
    }


def get_character_interaction_push(state) -> dict[str, Any]:
    value = _normalize_character_interaction_push(
        _session_get(state, "character_interaction_push", is_dict=True)
    )
    _session_set(state, "character_interaction_push", value)
    return value


def set_character_interaction_push(state, value: Any) -> None:
    _session_set(state, "character_interaction_push", _normalize_character_interaction_push(value))


# ── NTR ──

def get_ntr_stage_reached(state):
    try:
        return int(_session_get(state, "ntr_stage_reached", coerce=int))
    except (TypeError, ValueError):
        return 0

def set_ntr_stage_reached(state, value):
    _session_set(state, "ntr_stage_reached", int(value or 0))

def get_ntr_reconcile_count(state):
    try:
        return int(_session_get(state, "ntr_reconcile_count", coerce=int))
    except (TypeError, ValueError):
        return 0

def set_ntr_reconcile_count(state, value):
    _session_set(state, "ntr_reconcile_count", int(value or 0))

def get_ntr_affection_reset(state):
    return bool(_session_get(state, "ntr_affection_reset"))

def set_ntr_affection_reset(state, value):
    _session_set(state, "ntr_affection_reset", bool(value))


# ── 冻结 ──

def get_frozen(state):
    return bool(_session_get(state, "frozen"))

def set_frozen(state, value):
    _session_set(state, "frozen", bool(value))

def get_frozen_at(state):
    try:
        return float(_session_get(state, "frozen_at", coerce=float))
    except (TypeError, ValueError):
        return 0.0

def set_frozen_at(state, value):
    _session_set(state, "frozen_at", float(value or 0))


# ── Web 会话可见性 ──

def get_web_hidden(state):
    return bool(_session_get(state, "web_hidden"))

def set_web_hidden(state, value):
    _session_set(state, "web_hidden", bool(value))


# ── 容器（返回 live 对象，扁平与盒绑同一引用）──

def get_saved_characters(state) -> dict[str, Any]:
    """返回 saved_characters 容器（live dict）。保证 key 在扁平和盒中都存在。"""
    box = ensure_session_box(state)
    flat = state.get("saved_characters")
    if isinstance(flat, dict):
        if flat is not box.get("saved_characters"):
            box["saved_characters"] = flat
        return flat
    val = box.get("saved_characters")
    if isinstance(val, dict):
        state["saved_characters"] = val  # 同引用
        return val
    # 都不存在 → 创建并双写
    new: dict[str, Any] = {}
    box["saved_characters"] = new
    state["saved_characters"] = new
    return new

def get_character_contexts(state) -> dict[str, Any]:
    """返回 character_contexts 容器（live dict）。"""
    box = ensure_session_box(state)
    flat = state.get("character_contexts")
    if isinstance(flat, dict):
        if flat is not box.get("character_contexts"):
            box["character_contexts"] = flat
        return flat
    val = box.get("character_contexts")
    if isinstance(val, dict):
        state["character_contexts"] = val
        return val
    new: dict[str, Any] = {}
    box["character_contexts"] = new
    state["character_contexts"] = new
    return new

def get_init_flow(state) -> dict[str, Any]:
    """返回 init_flow 容器（live dict）。"""
    box = ensure_session_box(state)
    flat = state.get("init_flow")
    if isinstance(flat, dict):
        if flat is not box.get("init_flow"):
            box["init_flow"] = flat
        return flat
    val = box.get("init_flow")
    if isinstance(val, dict):
        state["init_flow"] = val
        return val
    new: dict[str, Any] = {}
    box["init_flow"] = new
    state["init_flow"] = new
    return new


# ──────────────────────────────────────────────────────────────────────────
# 启动期迁移检测：服务在写回任何盒迁移前据此创建旧数据备份。
# ──────────────────────────────────────────────────────────────────────────

def _box_missing_or_incomplete(state: dict[str, Any], box_name: str, keys: tuple[str, ...]) -> bool:
    box = state.get(box_name)
    if not isinstance(box, dict):
        return True
    return any(key in state and key not in box for key in keys)


def state_needs_box_migration(state: dict[str, Any]) -> bool:
    """判断会话 state 是否需要启动期盒迁移。只检测结构，不修改 state。"""
    if not isinstance(state, dict):
        return False
    if _box_missing_or_incomplete(state, BOX_CHARACTER, _LEGACY_CHARACTER_FLAT_KEYS):
        return True
    if not isinstance(state.get(BOX_CLOTHING), dict) or any(key in state for key in _LEGACY_CLOTHING_FLAT_KEYS):
        return True
    if not isinstance(state.get(BOX_PLACE), dict) or any(key in state for key in _LEGACY_PLACE_FLAT_KEYS):
        return True
    if _box_missing_or_incomplete(state, BOX_CONTEXT, _LEGACY_CONTEXT_FLAT_KEYS):
        return True
    if _box_missing_or_incomplete(state, BOX_SESSION, _LEGACY_SESSION_FLAT_KEYS):
        return True
    return False
