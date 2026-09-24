"""生活照片的结构化取景、成功曝光避重与自然语言暂缓。"""
from __future__ import annotations

import json
import re
import time
from difflib import SequenceMatcher
from typing import Any

from . import session_schema

SUBJECT_MODES = {"character", "detail", "environment"}
PHOTO_FIELDS = (
    "topic_key", "source_ref", "actual_change", "sharing_motive", "main_subject",
    "activity", "place_key", "framing", "angle", "composition", "capture_source", "source_version",
    "source_event_text", "source_mid_id",
)
PHOTO_RULES = """
生活照片协议：分享此刻有依据、值得拍下的一件事。照片本身是中心，配文顺口一句，不设选择题、任务提示或催回复。
在 JSON 增加 subject_mode=character|detail|environment 和 photo_brief 对象。
character 是角色入镜；detail 是物件/活动细节（默认无人，仅明确动作需要时允许角色一只手局部入镜）；environment 是无人静物或环境。
detail/environment 的 view 固定 scene，表示角色眼前的事物，不是用户 POV；不加入角色脸、全身、手机 UI 或无关人物。角色外貌和衣柜不因未入镜改变。
photo_brief 包含 topic_key(稳定主题，不以换同义词制造新主题)、source_ref(有来源时原样引用)、actual_change(真实新增内容，无则空)、
sharing_motive(share|show_result|greeting|waiting)、main_subject、activity、place_key、framing(close|medium|wide|full|detail)、
angle(eye_level|high|low|overhead|side)、composition(简短构图)、capture_source(front_camera|mirror|character_camera|known_photographer|scene)。
自拍必须物理可拍，不一律半身正脸；人物不在场的生活照不套自拍。有人帮拍必须已有依据，不能凭空编出摄影者。
新鲜感来自可见主体、动作和构图，服从当下地点、时刻、衣柜和正在进行的对话。不可为避重改脸、换衣、瞬移。
不必每次都有新故事，普通生活可分享；没人回复也继续自己的生活，不反复准备东西等用户。
成功分享记录中的状态已经向用户表达过，跨日仍有效；没有相关变化证据不得回退或重演。用户建议只是建议，问题不是已完成结果。
候选和旧事项相同必须沿用 source_ref；没有新证据不能靠改 topic_key 或自报 actual_change 制造进展。
photo_brief 另含 mentioned_objects：画面和配文里出现的具体物件/食物/道具，最多 3 个中文短名词（如 ["青葡萄","汤"]），没有则为空数组。
一条推送只分享一件事，配文不要把几件小事捆在一起；材料里列为「近期反复出现」或「用户已收口」的物件，画面和配文都不要再出现。
""".strip()


class PhotoContentSkipped(Exception):
    """普通推送本窗口没有新鲜内容或被节奏规则跳过；不作为模型/网络失败重试。"""

    def __init__(self, message: str = "", *, code: str = "no_fresh_content") -> None:
        super().__init__(message)
        self.code = code


# 聊天历史里的照片记录只保留实际场景的开头（按句截断），完整场景留给规划器。
PHOTO_RECORD_SCENE_LIMIT = 200

# 物件冷却：72 小时内在推送里出现 2 次、用户没提过的物件，暂停出现在后续推送与生活线里。
OBJECT_COOLDOWN_SECONDS = 72 * 3600
OBJECT_COOLDOWN_MIN_REPEATS = 2
# 用户连续多少条推送没回复后，禁止"留给你/等你回来"式的等待动机。
UNANSWERED_WAITING_BLOCK = 3
_OBJECT_STRIP_RE = re.compile(
    r"^(?:桌上|碗里|手里|那|这|一)(?:一)?(?:碗|个|盒|袋|杯|盘|些|份|包|瓶|块|颗|串|张|件|条|把|双|罐)?"
)
WAITING_MOTIVE_RE = re.compile(
    r"等你|等着你|留给你|给你留|你那份|等你回来|你再不回来|回来(?:直接|自己|先)|别空手|"
    r"waiting for you|wait(?:ing)? for (?:your|a) reply",
    re.I,
)


def compact(value: Any, limit: int = 120) -> str:
    return " ".join(str(value or "").split())[:limit]


def normalize_photo_brief(plan: dict[str, Any]) -> dict[str, str]:
    raw = plan.get("photo_brief")
    raw = raw if isinstance(raw, dict) else {}
    mode = str(plan.get("subject_mode") or raw.get("subject_mode") or "character")
    mode = mode if mode in SUBJECT_MODES else "character"
    result: dict[str, Any] = {key: compact(raw.get(key)) for key in PHOTO_FIELDS}
    result.update(subject_mode=mode, view=compact(plan.get("view"), 20), aspect_ratio=compact(plan.get("aspect_ratio"), 8))
    result["mentioned_objects"] = normalize_objects(raw.get("mentioned_objects") or plan.get("mentioned_objects"))
    if result["framing"] not in {"close", "medium", "wide", "full", "detail"}:
        result["framing"] = "detail" if mode == "detail" else ""
    if result["angle"] not in {"eye_level", "high", "low", "overhead", "side"}:
        result["angle"] = ""
    if result["capture_source"] not in {"front_camera", "mirror", "character_camera", "known_photographer", "scene"}:
        result["capture_source"] = ""
    text = " ".join((str(plan.get("caption") or ""), str(plan.get("scene") or "")))
    if WAITING_MOTIVE_RE.search(text):
        result["sharing_motive"] = "waiting"
    if not result["topic_key"]:
        result["topic_key"] = compact(plan.get("caption") or plan.get("scene"), 80)
    return result


def normalize_object(value: Any) -> str:
    """物件名归一：去掉量词/方位前缀，保留 2-8 字的短名词。"""
    text = re.sub(r"\s+", "", str(value or "")).strip("「」\"'，,。；;：:、")
    stripped = _OBJECT_STRIP_RE.sub("", text)
    if len(stripped) >= 2:
        text = stripped
    return text if 2 <= len(text) <= 8 else ""


def normalize_objects(value: Any, limit: int = 3) -> list[str]:
    if isinstance(value, str):
        raw: list[Any] = re.split(r"[、,，;；/|\s]+", value)
    elif isinstance(value, list):
        raw = value
    else:
        raw = []
    result: list[str] = []
    for item in raw:
        obj = normalize_object(item)
        if obj and obj not in result:
            result.append(obj)
        if len(result) >= limit:
            break
    return result


# main_subject 是自由文本，模型会写成场景短语（"餐桌上的早餐""雨后阳台"）；这类短语进了冷却池会靠末两字
# 匹配挡住正常话题（"早餐""阳台"），所以只收 2-4 字实体短名，4 字及以上不含方位/结构虚词才放行。
_SUBJECT_MAX_CHARS = 4
_OBJECT_SCENE_MARK_RE = re.compile(r"[的了]|上|下|里|外|边|旁|前|后|中|间|底|处")


def is_scene_phrase_object(value: Any) -> bool:
    """4 字及以上且含方位/结构虚词的短名按场景短语处理，不进物件池；2-3 字短名（外套、下巴）不判断。"""
    text = str(value or "")
    return len(text) >= _SUBJECT_MAX_CHARS and bool(_OBJECT_SCENE_MARK_RE.search(text))


def subject_object(value: Any) -> str:
    """main_subject 进物件池的入口：只接受 2-4 字实体短名，场景短语不参与避重。"""
    subject = normalize_object(value)
    if not subject or len(subject) > _SUBJECT_MAX_CHARS or is_scene_phrase_object(subject):
        return ""
    return subject


def object_in_text(obj: str, text: str) -> bool:
    """物件是否出现在文本里；三字以上的中文物件也接受末两字（青葡萄/葡萄）。"""
    obj = str(obj or "").strip()
    text = str(text or "")
    if not obj or not text:
        return False
    if obj in text:
        return True
    return len(obj) >= 3 and bool(re.fullmatch(r"[\u4e00-\u9fff]+", obj)) and obj[-2:] in text


def entry_objects(entry: dict[str, Any]) -> list[str]:
    brief = entry.get("photo_brief") if isinstance(entry.get("photo_brief"), dict) else {}
    objects = [obj for obj in normalize_objects(brief.get("mentioned_objects")) if not is_scene_phrase_object(obj)]
    subject = subject_object(brief.get("main_subject"))
    if subject and not re.search(r"[a-zA-Z]", subject) and subject not in objects:
        objects.append(subject)
    return objects


def _entry_text(entry: dict[str, Any]) -> str:
    return " ".join(str(entry.get(k) or "") for k in ("caption", "scene"))


def _recent_user_texts(state: dict[str, Any], limit: int = 12) -> list[str]:
    texts = [
        str(m.get("content") or "") for m in session_schema.get_chat_history(state)
        if isinstance(m, dict) and m.get("role") == "user"
    ]
    return texts[-limit:]


# 推送来源别名：手动推送是用户自己点的、续场推送紧跟在一轮对话之后，两者都不算"角色没人理会还在说"。
_PUSH_SOURCE_ALIASES = {
    "scheduled": "scheduled", "scheduled_push": "scheduled",
    "normal": "scheduled", "morning": "scheduled", "ntr": "scheduled",
    "followup": "followup", "followup_push": "followup",
    "manual": "manual", "manual_push": "manual",
}


def entry_push_source(entry: dict[str, Any]) -> str:
    """推送条目的来源；旧数据没有来源字段时按 scheduled 处理（与改动前计数口径一致）。"""
    if not isinstance(entry, dict):
        return "scheduled"
    for key in ("push_source", "source_kind", "mode"):
        value = str(entry.get(key) or "").strip().lower()
        if value in _PUSH_SOURCE_ALIASES:
            return _PUSH_SOURCE_ALIASES[value]
    return "scheduled"


def unanswered_push_count(state: dict[str, Any], now: float | None = None) -> int:
    """用户上次发言之后已发出的自动推送条数；从未发言时按近 7 天全部自动推送计。

    手动推送与续场推送不计入：手动推送用户必然看过，续场推送紧接着一轮对话，都不构成"被冷落"。
    """
    last_user = float(session_schema.get_last_message_time(state) or 0)
    return sum(
        1 for entry in recent_photo_entries(state, now)
        if float(entry.get("ts") or entry.get("timestamp") or 0) > last_user
        and entry_push_source(entry) == "scheduled"
    )


def active_topic_needles(state: dict[str, Any], now: float | None = None) -> list[str]:
    now = time.time() if now is None else now
    needles: list[str] = []
    for control in state.get("photo_topic_controls", []) or []:
        if not isinstance(control, dict) or (control.get("until") and control["until"] <= now):
            continue
        needle = normalize_object(control.get("needle"))
        if needle and needle not in needles:
            needles.append(needle)
    return needles


def cooled_objects(state: dict[str, Any], now: float | None = None) -> list[str]:
    """72 小时内推送里出现过 2 次、且用户最近没主动提起的物件。"""
    now = time.time() if now is None else now
    entries = [
        e for e in recent_photo_entries(state, now)
        if 0 <= now - float(e.get("ts") or e.get("timestamp") or 0) <= OBJECT_COOLDOWN_SECONDS
    ]
    candidates: list[str] = []
    for entry in entries:
        for obj in entry_objects(entry):
            if obj not in candidates:
                candidates.append(obj)
    user_texts = _recent_user_texts(state)
    result: list[str] = []
    for obj in candidates:
        repeats = sum(1 for e in entries if obj in entry_objects(e) or object_in_text(obj, _entry_text(e)))
        if repeats < OBJECT_COOLDOWN_MIN_REPEATS:
            continue
        if any(object_in_text(obj, text) for text in user_texts):
            continue
        result.append(obj)
    return result


def blocked_objects(state: dict[str, Any], now: float | None = None) -> list[str]:
    """推送与生活线本轮不应再出现的物件：用户已收口的话题 + 冷却物件。"""
    result = active_topic_needles(state, now)
    for obj in cooled_objects(state, now):
        if obj not in result:
            result.append(obj)
    return result


def text_hits_blocked(text: str, blocked: list[str]) -> str:
    return next((obj for obj in blocked if object_in_text(obj, text)), "")


def _similar(left: str, right: str) -> float:
    left = re.sub(r"[\W_]+", "", left.lower())
    right = re.sub(r"[\W_]+", "", right.lower())
    return SequenceMatcher(None, left, right).ratio() if left and right else 0.0


def same_photo_topic(left: str, right: str) -> bool:
    """补足下划线主题键的同义状态后缀，不把任意单个公共词视作同题。"""
    if _similar(left, right) > .72:
        return True
    a = set(re.findall(r"[a-z]{3,}", left.lower()))
    b = set(re.findall(r"[a-z]{3,}", right.lower()))
    common = a & b
    return len(common) >= 2 and len(common) / max(1, min(len(a), len(b))) >= .75


def photo_scene_summary(photo: dict[str, Any], limit: int | None = None) -> str:
    """直接复用最终场景字段；仅避重材料可截短，聊天保留实际场景描述。"""
    for value in (photo.get("nltag"), photo.get("visual_summary"), photo.get("scene")):
        text = " ".join(str(value or "").split())
        if not text:
            continue
        if limit is not None and len(text) > limit:
            boundary = max(text.rfind(". ", 0, limit), text.rfind("。", 0, limit))
            if boundary < limit // 2:
                boundary = text.rfind(" ", 0, limit)
            text = text[:boundary if boundary >= limit // 2 else limit].rstrip(" ,，。") + "…"
        return text
    return ""


def record_photo_feedback(
    state: dict[str, Any], user_text: str, user_message_id: str,
    *, reply_to_message_id: int | None = None,
) -> dict[str, Any] | None:
    """关联真实输入与成功照片，保存证据；不自动认定建议被采纳或目标完成。"""
    text = compact(user_text, 240)
    if not text or not user_message_id or text.startswith("/"):
        return None
    recent = recent_photo_entries(state)
    if reply_to_message_id is not None:
        candidates = [p for p in reversed(recent) if p.get("message_id") == reply_to_message_id]
    else:
        # 增强输入含引用时由 Telegram 入口精确关联，不能用引用正文误造用户证据。
        if "【引用内容】" in text or text in {"好", "好的", "嗯", "嗯嗯", "晚安", "早安", "收到", "谢谢"}:
            return None
        candidates = []
        for p in reversed(recent):
            if time.time() - float(p.get("ts") or p.get("timestamp") or 0) > 6 * 3600:
                continue
            subject = str((p.get("photo_brief") or {}).get("main_subject") or "").strip()
            if len(subject) >= 2 and subject in text:
                candidates.append(p)
        if not candidates and recent and time.time() - float(recent[-1].get("ts") or recent[-1].get("timestamp") or 0) < 2 * 3600:
            if re.search(r"刚才那张|这张(?:图|照片)?|那张(?:图|照片)|(?:那个|这个)颜色|先别.*(?:这个|这件事)", text):
                candidates = [recent[-1]]
            elif re.fullmatch(r"(?:先|暂时)?别(?:做|画|弄|改|继续)(?:了)?[。！! ]*", text):
                history = session_schema.get_chat_history(state)
                if history and history[-1].get("role") == "assistant" and history[-1].get("content") == recent[-1].get("caption"):
                    candidates = [recent[-1]]
    if not candidates:
        return None
    photo = candidates[0]
    feedback = photo.setdefault("user_feedback", [])
    if any(f.get("user_message_id") == user_message_id for f in feedback):
        return None
    if feedback and feedback[-1].get("text") == text and time.time() - float(feedback[-1].get("ts") or 0) < 120:
        return None
    item = {"user_message_id": user_message_id, "text": text, "ts": time.time(),
            "reply_to_message_id": reply_to_message_id, "photo_message_id": photo.get("message_id")}
    feedback.append(item)
    photo["user_feedback"] = feedback[-3:]
    if re.search(r"(?:先|暂时)?别(?:做|画|弄|改|继续)|不要再|放弃|不做了", text):
        brief = photo.get("photo_brief") or {}
        if brief.get("topic_key") or brief.get("source_ref"):
            controls = state.setdefault("photo_topic_controls", [])
            controls.append({"topic_key": brief.get("topic_key", ""), "source_ref": brief.get("source_ref", ""),
                             "until": time.time() + 86400 if re.search(r"先|暂时|今天", text) else 0, "source": text})
            state["photo_topic_controls"] = controls[-16:]
    return item


def recent_photo_entries(state: dict[str, Any], now: float | None = None) -> list[dict[str, Any]]:
    now = time.time() if now is None else now
    result = []
    # 旧版本只有 sent_photos_history；合并读取，不能因压缩提示词丢掉旧曝光。
    legacy = [p for p in session_schema.get_sent_photos_history(state) if isinstance(p, dict)
              and p.get("source_kind") in {"scheduled_push", "followup_push", "manual_push"}]
    seen = set()
    for entry in session_schema.get_recent_push_topics(state) + legacy:
        if not isinstance(entry, dict):
            continue
        try:
            timestamp = float(entry.get("ts") or entry.get("timestamp") or 0)
            fresh = 0 <= now - timestamp <= 7 * 86400
        except (ValueError, TypeError):
            fresh = False
        key = ("message", entry["message_id"]) if entry.get("message_id") else (
            "content", int(timestamp) if fresh else 0, entry.get("caption"), entry.get("scene"),
            (entry.get("photo_brief") or {}).get("topic_key") or entry.get("topic"))
        if fresh and key not in seen:
            result.append(entry)
            seen.add(key)
    return sorted(result, key=lambda p: float(p.get("ts") or p.get("timestamp") or 0))[-32:]


def photo_repeat_reason(plan: dict[str, Any], state: dict[str, Any]) -> str:
    brief = normalize_photo_brief(plan)
    text = " ".join((str(plan.get("scene") or ""), str(plan.get("caption") or ""), json.dumps(brief, ensure_ascii=False)))
    for control in state.get("photo_topic_controls", []):
        if not isinstance(control, dict) or (control.get("until") and control["until"] <= time.time()):
            continue
        if ((control.get("topic_key") and same_photo_topic(str(control.get("topic_key") or ""), brief["topic_key"]))
                or (control.get("source_ref") and control["source_ref"] == brief["source_ref"])
                or (control.get("needle") and object_in_text(str(control["needle"]), text))):
            return "用户已结束或暂缓这个话题"
    visible = " ".join((str(plan.get("scene") or ""), str(plan.get("caption") or ""), " ".join(brief["mentioned_objects"])))
    cooled = text_hits_blocked(visible, cooled_objects(state))
    if cooled:
        return f"「{cooled}」近三天已在推送里反复出现，这次换一件别的事，画面和配文都不要再出现它"
    if brief["sharing_motive"] == "waiting" and unanswered_push_count(state) >= UNANSWERED_WAITING_BLOCK:
        return "用户连续多条推送没有回复，不要写等对方、给对方留东西或催对方回来，改为只分享自己此刻的事"
    recent = recent_photo_entries(state)[-8:]
    for old in recent:
        previous = old.get("photo_brief") or {}
        if not isinstance(previous, dict):
            previous = {}
        if brief["source_ref"] and brief["source_ref"] == previous.get("source_ref") and brief["source_version"] and brief["source_version"] == previous.get("source_version"):
            return "同一生活事件没有新的聊天或生活结果依据"
        if _similar(str(plan.get("caption") or ""), str(old.get("caption") or "")) > .86:
            return "配文与已发内容高度重复"
        if _similar(str(plan.get("scene") or ""), str(old.get("scene") or "")) > .9:
            return "画面与已发内容高度重复"
        same_topic = same_photo_topic(brief["topic_key"], str(previous.get("topic_key") or old.get("topic") or ""))
        evidenced_change = (brief["source_ref"] and brief["source_ref"] == previous.get("source_ref")
                            and brief["source_version"] and previous.get("source_version")
                            and brief["source_version"] != previous.get("source_version"))
        if same_topic and not evidenced_change:
            return "同一件事没有新的结果依据（同义改写不算变化）"
    if brief["sharing_motive"] == "waiting" and any(
        (old.get("photo_brief") or {}).get("sharing_motive") == "waiting" for old in recent
    ):
        return "换了道具仍然重复等待用户"
    for old in recent[-3:]:
        previous = old.get("photo_brief") or {}
        axes = ("subject_mode", "main_subject", "activity", "framing", "angle", "composition")
        comparable = [k for k in axes if brief.get(k) and previous.get(k)]
        if len(comparable) >= 5 and sum(_similar(brief[k], str(previous[k])) > .8 for k in comparable) >= 5:
            return "主体、动作与取景高度重复"
    return ""


def photo_history_context(state: dict[str, Any], *, include_visual: bool = True) -> str:
    records = []
    for entry in recent_photo_entries(state)[-8:]:
        brief = entry.get("photo_brief") or {}
        record = {"topic_key": compact(brief.get("topic_key") or entry.get("caption"), 60),
                  "shown": (photo_scene_summary(entry, limit=180) if include_visual else "") or compact(entry.get("caption"), 60)}
        caption = compact(entry.get("caption"), 60)
        if caption and caption not in record["shown"]:
            record["said"] = caption
        if entry.get("message_id"):
            record["photo_id"] = entry["message_id"]
        if brief.get("source_ref"):
            record["source_ref"] = brief["source_ref"]
        framing = "/".join(str(brief[k]) for k in ("subject_mode", "framing", "angle") if brief.get(k))
        if framing:
            record["frame"] = framing
        if entry.get("user_feedback"):
            record["user_feedback"] = [compact(f.get("text"), 100) for f in entry["user_feedback"][-2:]]
        records.append(record)
    controls = [c for c in state.get("photo_topic_controls", []) if not c.get("until") or c["until"] > time.time()]
    text = "近期成功分享（事实连续性/避重；不是待续写素材，用户反馈不等于完成）:\n" + json.dumps(records, ensure_ascii=False, separators=(",", ":")) + "\n用户话题边界:\n" + json.dumps(controls[-12:], ensure_ascii=False, separators=(",", ":"))
    blocked = blocked_objects(state)
    if blocked:
        text += "\n近期反复出现或用户已收口的物件（这次画面、配文和生活事件都不要再出现）: " + "、".join(blocked[:12])
    return text


# 用户对某个物件的收口：「X 吃完了/用完了/扔了/不用了」表示事情已结束；
# 「X 怎么还……」是嫌它反复出现。两者都关闭 X，不必等到第二天 dream 整理。
_TOPIC_DONE_RE = re.compile(
    r"([\u4e00-\u9fff]{1,8}?)(?:都|已经|早就?|早都)?(?:吃完|喝完|用完|吃光|喝光|扔了|扔掉|丢了|收起来了|收好了|不用了|不要了|处理好了|处理完了|搞定了)"
)
_TOPIC_ANNOYED_RE = re.compile(r"([\u4e00-\u9fff]{1,8}?)怎么(?:还|又)|又(?:是|提|在说)([\u4e00-\u9fff]{2,6})")
_TOPIC_NOT_DONE_TAIL = ("还没", "没有", "没", "还")
# 语气词不属于物件名；捕获组会带上它们，剥掉后 needle 才可能命中真实物件。
_TOPIC_TRAIL_PARTICLES = "了啦呀啊吧呢哦嘛咯哟"
_TOPIC_CLOSE_SECONDS = 7 * 86400
_TOPIC_ANNOYED_SECONDS = 3 * 86400


def _closure_object(raw: str) -> str:
    raw = re.split(r"[，。！？,.!?\s]", str(raw or ""))[-1]
    raw = re.sub(r"^(?:我|你|他|她|咱们|我们)(?:的)?", "", raw)
    return normalize_object(raw.rstrip(_TOPIC_TRAIL_PARTICLES))


def record_topic_control(state: dict[str, Any], user_text: str) -> dict[str, Any] | None:
    """识别用户明确的结束/暂缓与物件收口，返回新增的话题边界；不把一般短答误判为许可或拒绝。"""
    text = str(user_text or "").strip()
    now = time.time()
    annoyed = _TOPIC_ANNOYED_RE.search(text)
    done = None if annoyed else _TOPIC_DONE_RE.search(text)
    if done and done.group(1).endswith(_TOPIC_NOT_DONE_TAIL):
        done = None
    if (done or annoyed) and not re.search(r"(?:别再|不要再|先别|暂时不)(?:提|聊|说)", text):
        raw_needle = done.group(1) if done else (annoyed.group(1) or annoyed.group(2))
        needle = _closure_object(raw_needle)
        if needle and needle not in {"这个", "那个", "这事", "事情", "东西"}:
            control = {
                "topic_key": "",
                "needle": needle,
                "until": now + (_TOPIC_CLOSE_SECONDS if done else _TOPIC_ANNOYED_SECONDS),
                "source": text[:120],
            }
            controls = state.setdefault("photo_topic_controls", [])
            controls.append(control)
            state["photo_topic_controls"] = controls[-16:]
            return control
    match = re.search(r"(?:别再(?:提|聊|说)|不要再(?:提|聊|说)|先别(?:提|聊|说)|暂时不(?:提|聊|说))\s*([^，。！？\n]{0,24})", text)
    if not match and not re.search(r"换个?话题|这事到此为止|这个不聊了|先不聊这个|今天先不聊", text):
        return None
    recent = recent_photo_entries(state)
    latest = (recent[-1].get("photo_brief") or {}) if recent else {}
    needle = re.sub(r"[了吧呀啊]+$", "", match.group(1) if match else "").strip()
    if needle in {"这个", "这件事", "这事", "了"}:
        needle = ""
    topic_key = str(latest.get("topic_key") or "")
    if not needle and not topic_key:
        return None
    paused = bool(re.search(r"先别|先不|暂时|今天", text))
    control = {"topic_key": topic_key, "needle": needle, "until": now + 86400 if paused else 0, "source": text[:120]}
    controls = state.setdefault("photo_topic_controls", [])
    controls.append(control)
    state["photo_topic_controls"] = controls[-16:]
    return control
