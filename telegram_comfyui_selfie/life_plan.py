from __future__ import annotations

import asyncio
import copy
import hashlib
import json
import logging
import random
import re
from datetime import datetime, timedelta
from typing import Any

from . import session_schema
from .llm_runtime import LLM_MAX_TOKENS_FLOOR
from .world_runtime import PLACE_TYPES

logger = logging.getLogger(__name__)

LIFE_PLAN_PURPOSE_WORDS = ("目标", "计划", "任务", "为了", "争取", "完成", "打算", "必须")
LIFE_PLAN_STATUSES = {"active", "achieved", "abandoned"}
LIFE_EVENT_STATUSES = {"planned", "done", "derailed", "skipped"}
LIFE_TIME_HINTS = {"morning", "noon", "afternoon", "evening", "night"}
LIFE_GOAL_DIMENSION_FALLBACKS = ("理想", "生活", "事业", "爱好", "身份", "关系", "家庭", "自由")


def _compact_text(value: Any, limit: int = 400) -> str:
    text = re.sub(r"\s+", " ", str(value or "")).strip()
    return text[:limit].rstrip() + ("..." if len(text) > limit else "")


# 生活线的目标与事件一条只写一件事：实测模型会把日常照顾写成「汤照温、蛋照卧、葡萄照剥」式惯例清单，
# 当日事件每天复刻同一组物件，推送就天天围着它们转。
LIFE_GOAL_TEXT_LIMIT = 80
LIFE_EVENT_TEXT_LIMIT = 60
LIFE_NOTE_TEXT_LIMIT = 80


def _single_matter_text(value: Any, limit: int) -> str:
    """取第一件事：按句号/分号截第一句，顿号并列三项以上只留第一项，超长在逗号处截断。"""
    text = re.sub(r"\s+", " ", str(value or "")).strip()
    if not text:
        return ""
    first = next((part.strip() for part in re.split(r"[。；;！!？?]", text) if part.strip()), text)
    head, sep, tail = first.partition("：")
    if sep and tail.count("、") >= 2:
        first = f"{head}：{tail.split('、')[0]}"
    elif not sep and first.count("、") >= 2:
        first = first.split("、")[0]
    if len(first) > limit:
        cut = first.rfind("，", 0, limit)
        first = first[:cut] if cut >= limit // 2 else first[:limit]
    return first.strip(" ，,、：:")


def _compact_dimension(value: Any) -> str:
    text = _compact_text(value, 24)
    return text.strip("[]【】（）()：:，,。；; ")


LIFE_TEXTURE_PERIODS = ("morning", "noon", "afternoon", "evening", "night")


class LifePlanMixin:
    """角色生活线：结构化目标只给后台，聊天只注入降解后的生活底色。"""

    def _life_plan_enabled(self, session_id: str = "") -> bool:
        value = self._get_session_cfg(session_id, "life_plan_enabled", self.config.get("life_plan_enabled", True))
        if isinstance(value, str):
            return value.strip().lower() in ("true", "1", "yes", "on", "开启", "启用")
        return bool(value)

    def _life_plan_limit(self, session_id: str, key: str, default: int) -> int:
        try:
            return max(1, int(self._get_session_cfg(session_id, key, self.config.get(key, default)) or default))
        except (TypeError, ValueError):
            return default

    def _life_plan_limits(self, session_id: str) -> dict[str, int]:
        return {
            "long": self._life_plan_limit(session_id, "life_plan_max_long", 3),
            "mid": self._life_plan_limit(session_id, "life_plan_max_mid", 4),
            "events": self._life_plan_limit(session_id, "life_plan_max_events", 5),
            "texture_goals": self._life_plan_limit(session_id, "life_plan_texture_goal_count", 2),
        }

    def _life_plan_character_key(self, session_id: str) -> str:
        if hasattr(self, "_context_character_key"):
            try:
                return self._context_character_key(session_id)
            except Exception:
                pass
        if hasattr(self, "_memory_character"):
            try:
                return self._memory_character(session_id)
            except Exception:
                pass
        return ""

    def _life_plan_character_snapshot(self, session_id: str, character_key: str) -> dict[str, Any]:
        """构造指定角色的不可变材料快照，后台生成期间不再读取 live 角色态。"""
        key = str(character_key or "").strip()
        state = self._get_session_state(session_id)
        active_key = self._life_plan_character_key(session_id)
        if hasattr(self, "_character_card_snapshot_for_key"):
            card, exists = self._character_card_snapshot_for_key(session_id, key)
        else:
            raw = session_schema.get_saved_characters(state).get(key) if key else {}
            card, exists = (copy.deepcopy(raw), isinstance(raw, dict))
        if key == active_key and hasattr(self, "_conversation_context_payload"):
            context = copy.deepcopy(self._conversation_context_payload(state))
        else:
            context = copy.deepcopy(
                session_schema.get_character_contexts(state).get(key or "__default__") or {}
            )
        version = (
            self._character_snapshot_version(session_id, key)
            if hasattr(self, "_character_snapshot_version") else ""
        )

        persona = str(card.get("persona") or "").strip()
        character_name = str(card.get("character") or card.get("bot_name") or key).strip()
        if character_name and hasattr(self, "_persona_with_character_identity"):
            persona = self._persona_with_character_identity(
                character_name,
                str(card.get("series") or "").strip(),
                persona,
            )
        elif character_name and not persona:
            persona = f"你是{character_name}。"

        if hasattr(self, "_character_life_profile_snapshot"):
            life_profile = self._character_life_profile_snapshot(
                session_id,
                key,
                card=card,
                context=context,
            )
        else:
            life_profile = copy.deepcopy(context.get("life_profile") or {})

        history_summary = ""
        try:
            meta = self.app_store.get_context_meta(session_id, key)
            history_summary = str(meta.get("character_history_summary") or "").strip()
        except Exception:
            pass
        if not history_summary:
            history_summary = session_schema.get_character_history_summary(context)
        from .prompt_layout import strip_directive_sections
        history_summary = strip_directive_sections(history_summary)

        recent_context: list[dict[str, str]] = []
        try:
            from .photo_sharing import recent_photo_entries
            push_captions = {str(e.get("caption") or "").strip() for e in recent_photo_entries(context)}
            for msg in session_schema.get_chat_history(context)[-12:]:
                if msg.get("role") == "assistant" and (
                    str(msg.get("origin") or "") == "push" or str(msg.get("content") or "").strip() in push_captions
                ):
                    # 角色自己发的推送文案不是生活证据，不能让生活线从中"学到"惯例。
                    continue
                if msg.get("role") in {"user", "assistant"} and str(msg.get("content") or "").strip():
                    recent_context.append({
                        "role": str(msg.get("role") or ""),
                        "content": _compact_text(msg.get("content"), 300),
                    })
        except Exception:
            recent_context = []

        try:
            diaries = copy.deepcopy(self.app_store.recent_diaries(session_id, key, limit=5))
        except Exception:
            diaries = []
        try:
            memories = copy.deepcopy(
                self.memory.list_memories(session_id, character=key, limit=10, include_inactive=False)
            )
        except Exception:
            memories = []
        materials = {
            "persona": persona,
            "life_setup": str(card.get("relationship") or "").strip(),
            "life_profile": copy.deepcopy(life_profile),
            "character_card": copy.deepcopy(card),
            "imported_world": copy.deepcopy(self._imported_world(session_id, card)) if hasattr(self, "_imported_world") else {},
            "history_summary": history_summary,
            "recent_context": recent_context,
            "diaries": diaries,
            "memories": memories,
            "topic_controls": copy.deepcopy(context.get("photo_topic_controls") or []),
        }
        from .photo_sharing import photo_history_context
        materials["shared_photos"] = photo_history_context(context)
        return {
            "character_key": key,
            "character_version": version,
            "character_exists": bool(exists),
            "materials": materials,
        }

    def _life_plan_snapshot_is_current(
        self,
        session_id: str,
        character_key: str,
        snapshot: dict[str, Any] | None,
    ) -> bool:
        if not isinstance(snapshot, dict):
            return False
        key = str(character_key or "").strip()
        if str(snapshot.get("character_key") or "").strip() != key or not snapshot.get("character_exists", True):
            return False
        expected = str(snapshot.get("character_version") or "")
        if not expected or not hasattr(self, "_character_snapshot_version"):
            return True
        return self._character_snapshot_version(session_id, key) == expected

    def _life_today_date(self, session_id: str, now: datetime | None = None) -> str:
        current = now or self._session_now(session_id)
        return current.date().isoformat()

    def _life_long_review_due(self, session_id: str, previous: dict[str, Any], today_date: str) -> bool:
        if not previous.get("long_goals"):
            return True
        review_days = self._life_plan_limit(session_id, "life_plan_long_review_days", 10)
        last_date = str(previous.get("last_long_review_date") or "").strip()
        try:
            last = datetime.fromisoformat(last_date).date()
            today = datetime.fromisoformat(today_date).date()
        except Exception:
            return True
        return (today - last).days >= review_days

    def _life_plan_needs_bootstrap(self, payload: dict[str, Any] | None) -> bool:
        if not isinstance(payload, dict) or not payload:
            return True
        longs = [item for item in payload.get("long_goals") or [] if isinstance(item, dict)]
        mids = [item for item in payload.get("mid_goals") or [] if isinstance(item, dict)]
        active_longs = [item for item in longs if item.get("status") == "active"]
        active_mids = [item for item in mids if item.get("status") == "active"]
        return not active_longs or not active_mids

    @staticmethod
    def _life_active_count(goals: list[dict[str, Any]]) -> int:
        return sum(item.get("status", "active") == "active" for item in goals)

    @staticmethod
    def _cap_life_goals(goals: list[dict[str, Any]], limit: int, referenced: set[str]) -> list[dict[str, Any]]:
        """活动名额与历史归档分别限额；仍被事件引用的旧目标保留。"""
        active = [g for g in goals if g.get("status") == "active"][:limit]
        terminal = [g for g in goals if g.get("status") != "active"]
        kept = {g["id"] for g in active + terminal[-32:]}
        kept.update(g["id"] for g in terminal if g["id"] in referenced)
        return [g for g in goals if g["id"] in kept]

    @staticmethod
    def _life_time_hint_for_dt(dt: datetime) -> str:
        hour = dt.hour
        if 5 <= hour < 11:
            return "morning"
        if 11 <= hour < 14:
            return "noon"
        if 14 <= hour < 18:
            return "afternoon"
        if 18 <= hour < 22:
            return "evening"
        return "night"

    @staticmethod
    def _life_empty_payload(today_date: str = "") -> dict[str, Any]:
        return {
            "long_goals": [],
            "mid_goals": [],
            "today": {"date": today_date, "events": [], "texture": ""},
            "last_long_review_date": today_date,
            "npcs": [],
        }

    @staticmethod
    def _life_next_id(items: list[dict[str, Any]], prefix: str) -> str:
        used = set()
        for item in items:
            text = str(item.get("id") or "")
            if text.startswith(prefix):
                try:
                    used.add(int(text[len(prefix):]))
                except ValueError:
                    continue
        idx = 1
        while idx in used:
            idx += 1
        return f"{prefix}{idx}"

    def _normalize_life_goal(
        self,
        item: Any,
        *,
        prefix: str,
        today_date: str,
        existing: list[dict[str, Any]],
    ) -> dict[str, Any] | None:
        if not isinstance(item, dict):
            return None
        text = _single_matter_text(item.get("text"), LIFE_GOAL_TEXT_LIMIT)
        if not text:
            return None
        gid = str(item.get("id") or "").strip() or self._life_next_id(existing, prefix)
        if any(goal.get("id") == gid for goal in existing):
            return None
        status = str(item.get("status") or "active").strip()
        if status not in LIFE_PLAN_STATUSES:
            status = "active"
        goal = {
            "id": gid,
            "text": text,
            "status": status,
            "created_date": str(item.get("created_date") or today_date),
            "updated_date": str(item.get("updated_date") or today_date),
        }
        if prefix == "l":
            goal["motivation"] = _compact_text(item.get("motivation"), 220)
            dimension = _compact_dimension(item.get("dimension") or item.get("category") or item.get("domain"))
            if dimension:
                goal["dimension"] = dimension
        else:
            goal["parent_id"] = str(item.get("parent_id") or "").strip()
            goal["progress_note"] = _single_matter_text(item.get("progress_note"), LIFE_NOTE_TEXT_LIMIT)
        return goal

    def _normalize_life_event(self, item: Any, *, today_date: str, existing: list[dict[str, Any]]) -> dict[str, Any] | None:
        if not isinstance(item, dict):
            return None
        text = _single_matter_text(item.get("text") or item.get("summary") or item.get("description"), LIFE_EVENT_TEXT_LIMIT)
        if not text:
            return None
        eid = str(item.get("id") or "").strip() or self._life_next_id(existing, "e")
        time_hint = str(item.get("time_hint") or item.get("time") or "").strip().lower()
        if time_hint not in LIFE_TIME_HINTS:
            time_hint = "afternoon"
        place_key = str(item.get("place_key") or item.get("place") or "").strip().lower()
        if place_key not in PLACE_TYPES:
            place_key = "home"
        status = str(item.get("status") or "planned").strip()
        if status not in LIFE_EVENT_STATUSES:
            status = "planned"
        # related_mid_id 兼容 related_mid（可能是列表）
        related_raw = item.get("related_mid_id")
        if related_raw is None:
            related_raw = item.get("related_mid")
        related_mid_id = ""
        if isinstance(related_raw, list):
            for candidate in related_raw:
                candidate = str(candidate or "").strip()
                if candidate:
                    related_mid_id = candidate
                    break
        else:
            related_mid_id = str(related_raw or "").strip()
        event = {
            "id": eid,
            "time_hint": time_hint,
            "text": text,
            "place_key": place_key,
            "related_mid_id": related_mid_id or None,
            "status": status,
            "continuity_id": str(item.get("continuity_id") or ""),
            "result_revision": max(0, int(item.get("result_revision") or 0)) if str(item.get("result_revision") or 0).isdigit() else 0,
        }
        if not re.fullmatch(r"le_[0-9a-f]{16}", event["continuity_id"]):
            event["continuity_id"] = self._new_life_event_identity(today_date, event)
        side_note = _compact_text(item.get("side_note"), 180)
        if side_note:
            event["side_note"] = side_note
        return event

    @staticmethod
    def _new_life_event_identity(date: str, event: dict[str, Any]) -> str:
        seed = json.dumps([date, event.get("id"), event.get("text")], ensure_ascii=False)
        return "le_" + hashlib.sha256(seed.encode()).hexdigest()[:16]

    def _carry_life_event_identity(self, previous: dict[str, Any], events: list[dict[str, Any]], today_date: str) -> None:
        """跨日沿用同一事项身份；日程改写和任意用户发言都不产生结果版本。"""
        from .photo_sharing import _similar
        old_events = (previous.get("today") or {}).get("events") or []
        by_id = {e.get("continuity_id"): e for e in old_events if e.get("continuity_id")}
        used: set[str] = set()
        for event in events:
            old = by_id.get(event.get("continuity_id"))
            if old is None:
                candidates = [e for e in old_events
                              if e.get("continuity_id") not in used
                              and e.get("related_mid_id") == event.get("related_mid_id")]
                candidates.sort(key=lambda e: _similar(e.get("text", ""), event.get("text", "")), reverse=True)
                if candidates and _similar(candidates[0].get("text", ""), event.get("text", "")) > .6:
                    old = candidates[0]
            if old and old.get("continuity_id") not in used:
                event["continuity_id"] = old["continuity_id"]
                event["result_revision"] = int(old.get("result_revision") or 0)
                if event.get("status") == "done" and old.get("status") != "done":
                    event["result_revision"] += 1
            else:
                event["continuity_id"] = self._new_life_event_identity(today_date, event)
                event["result_revision"] = 1 if event.get("status") == "done" else 0
            used.add(event["continuity_id"])

    def _normalize_life_plan_payload(self, payload: Any, *, today_date: str = "", session_id: str = "") -> dict[str, Any]:
        raw = copy.deepcopy(payload) if isinstance(payload, dict) else {}
        today_date = today_date or str((raw.get("today") or {}).get("date") or "")
        limits = self._life_plan_limits(session_id)
        plan = self._life_empty_payload(today_date)
        longs: list[dict[str, Any]] = []
        for item in raw.get("long_goals") or []:
            goal = self._normalize_life_goal(item, prefix="l", today_date=today_date, existing=longs)
            if goal:
                longs.append(goal)
        referenced_longs = {str(g.get("parent_id") or "") for g in raw.get("mid_goals") or [] if isinstance(g, dict)}
        longs = self._cap_life_goals(longs, limits["long"], referenced_longs)
        mids: list[dict[str, Any]] = []
        valid_long_ids = {item["id"] for item in longs}
        active_long_ids = {item["id"] for item in longs if item.get("status") == "active"}
        fallback_parent = next((item["id"] for item in longs if item.get("status") == "active"), "")
        for item in raw.get("mid_goals") or []:
            goal = self._normalize_life_goal(item, prefix="m", today_date=today_date, existing=mids)
            if goal:
                if goal.get("parent_id") not in (active_long_ids if goal["status"] == "active" else valid_long_ids):
                    goal["parent_id"] = fallback_parent
                mids.append(goal)
        today = raw.get("today") if isinstance(raw.get("today"), dict) else {}
        referenced_mids = {str(e.get("related_mid_id") or "") for e in today.get("events") or [] if isinstance(e, dict)}
        mids = self._cap_life_goals(mids, limits["mid"], referenced_mids)
        events: list[dict[str, Any]] = []
        valid_mid_ids = {item["id"] for item in mids}
        for item in today.get("events") or []:
            event = self._normalize_life_event(item, today_date=today_date, existing=events)
            if event:
                if event.get("related_mid_id") not in valid_mid_ids:
                    event["related_mid_id"] = None
                events.append(event)
            if len(events) >= limits["events"]:
                break
        plan["long_goals"] = longs
        plan["mid_goals"] = mids
        plan["today"] = {
            "date": str(today.get("date") or today_date),
            "events": events,
            "texture": str(today.get("texture") or "").strip(),
        }
        if isinstance(today.get("texture_slots"), dict):
            plan["today"]["texture_slots"] = {
                str(k): str(v).strip()[:40]
                for k, v in today["texture_slots"].items()
                if str(k) in LIFE_TEXTURE_PERIODS and str(v).strip()
            }
        if isinstance(today.get("event_sides"), dict):
            plan["today"]["event_sides"] = {str(k): str(v).strip() for k, v in today["event_sides"].items() if str(v).strip()}
        plan["last_long_review_date"] = str(raw.get("last_long_review_date") or today_date)
        plan["npcs"] = raw.get("npcs") if isinstance(raw.get("npcs"), list) else []
        self._ensure_life_long_goal_dimensions(plan)
        return plan

    def _load_life_plan_row(self, session_id: str, character_key: str | None = None) -> dict[str, Any] | None:
        character_key = self._life_plan_character_key(session_id) if character_key is None else character_key
        row = self.app_store.get_life_plan(session_id, character_key or "")
        if row and isinstance(row.get("payload"), dict):
            row["payload"] = self._normalize_life_plan_payload(row["payload"], session_id=session_id)
            try:
                state = self._get_session_state(session_id)
                if (character_key or "") == self._life_plan_character_key(session_id):
                    session_schema.set_life_plan_payload(state, row["payload"])
            except Exception:
                logger.debug("life plan state cache update failed", exc_info=True)
        return row

    def _save_life_plan_payload(self, session_id: str, character_key: str, payload: dict[str, Any]) -> dict[str, Any]:
        normalized = self._normalize_life_plan_payload(payload, session_id=session_id)
        row = self.app_store.upsert_life_plan(session_id, character_key or "", normalized)
        try:
            if (character_key or "") == self._life_plan_character_key(session_id):
                state = self._get_session_state(session_id)
                session_schema.set_life_plan_payload(state, normalized)
                self._save_session_state(session_id, state)
        except Exception:
            logger.debug("life plan state cache save failed", exc_info=True)
        return row

    def delete_life_plan(self, session_id: str, character_key: str | None = None) -> bool:
        character_key = self._life_plan_character_key(session_id) if character_key is None else character_key
        ok = self.app_store.delete_life_plan(session_id, character_key or "")
        try:
            if (character_key or "") == self._life_plan_character_key(session_id):
                state = self._get_session_state(session_id)
                session_schema.set_life_plan_payload(state, {})
                self._save_session_state(session_id, state)
        except Exception:
            pass
        return ok

    def delete_life_plans_for_session(self, session_id: str) -> int:
        count = self.app_store.delete_life_plans_for_session(session_id)
        try:
            state = self._get_session_state(session_id)
            session_schema.set_life_plan_payload(state, {})
            self._save_session_state(session_id, state)
        except Exception:
            pass
        return count

    def _apply_life_plan_ops(
        self,
        plan: dict[str, Any],
        ops: list[Any],
        *,
        today_date: str,
        session_id: str = "",
        allow_long_ops: bool = True,
    ) -> dict[str, Any]:
        result = {"applied": 0, "ignored": 0, "details": []}
        longs = plan.setdefault("long_goals", [])
        mids = plan.setdefault("mid_goals", [])
        limits = self._life_plan_limits(session_id)
        for op in ops or []:
            if not isinstance(op, dict):
                result["ignored"] += 1
                continue
            name = str(op.get("op") or "").strip().lower()
            # 展平嵌套 goal/long_goal/mid_goal 字段：模型可能返回
            # {"op":"add_long","long_goal":{"id":...,"text":...}} 而代码期望扁平结构。
            # 顶层字段优先，缺失时从嵌套 payload 回退。
            nested = None
            for _nk in ("goal", "long_goal", "mid_goal"):
                _cand = op.get(_nk)
                if isinstance(_cand, dict):
                    nested = _cand
                    break

            def _g(key: str, *aliases: str) -> Any:
                val = op.get(key)
                if val is None:
                    for a in aliases:
                        val = op.get(a)
                        if val is not None:
                            break
                if val is None and nested:
                    val = nested.get(key)
                    if val is None:
                        for a in aliases:
                            val = nested.get(a)
                            if val is not None:
                                break
                return val

            oid = str(_g("id") or "").strip()
            applied = False
            long_ids = {str(item.get("id") or "") for item in longs if isinstance(item, dict)}
            touches_long = name in {"add_long", "update_long"} or (name in {"achieve", "abandon"} and oid in long_ids)
            if touches_long and not allow_long_ops:
                result["ignored"] += 1
                result["details"].append({"op": name, "id": oid, "applied": False, "reason": "long_review_not_due"})
                continue
            if name in {"progress", "update_mid"} and oid:
                for mid in mids:
                    if mid.get("id") == oid:
                        note = _single_matter_text(_g("note", "progress_note", "description"), LIFE_NOTE_TEXT_LIMIT)
                        if note:
                            mid["progress_note"] = note
                        if _g("text"):
                            mid["text"] = _single_matter_text(_g("text"), LIFE_GOAL_TEXT_LIMIT) or mid.get("text", "")
                        mid["updated_date"] = today_date
                        applied = True
                        break
            elif name in {"achieve", "abandon"} and oid:
                for bucket in (mids, longs):
                    for item in bucket:
                        if item.get("id") == oid:
                            item["status"] = "achieved" if name == "achieve" else "abandoned"
                            item["updated_date"] = today_date
                            if _g("reason") and "progress_note" in item:
                                item["progress_note"] = _single_matter_text(_g("reason"), LIFE_NOTE_TEXT_LIMIT)
                            applied = True
                            break
                    if applied:
                        break
            elif name == "add_mid":
                active_long_ids = [item.get("id") for item in longs if item.get("status") == "active"]
                parent_id = str(_g("parent_id") or "").strip()
                if parent_id not in active_long_ids:
                    parent_id = active_long_ids[0] if active_long_ids else ""
                if parent_id and self._life_active_count(mids) < limits["mid"]:
                    mid = self._normalize_life_goal(
                        {
                            "id": _g("id") or self._life_next_id(mids, "m"),
                            "parent_id": parent_id,
                            "text": _g("text"),
                            "progress_note": _g("note", "progress_note", "description") or "",
                            "status": "active",
                            "created_date": today_date,
                            "updated_date": today_date,
                        },
                        prefix="m",
                        today_date=today_date,
                        existing=mids,
                    )
                    if mid:
                        mids.append(mid)
                        applied = True
            elif name == "add_long" and self._life_active_count(longs) < limits["long"]:
                long_goal = self._normalize_life_goal(
                    {
                        "id": _g("id") or self._life_next_id(longs, "l"),
                        "text": _g("text"),
                        "motivation": _g("motivation") or "",
                        "dimension": _g("dimension", "category", "domain") or "",
                        "status": "active",
                        "created_date": today_date,
                        "updated_date": today_date,
                    },
                    prefix="l",
                    today_date=today_date,
                    existing=longs,
                )
                if long_goal:
                    longs.append(long_goal)
                    applied = True
            elif name == "update_long" and oid:
                for goal in longs:
                    if goal.get("id") == oid:
                        if _g("text"):
                            goal["text"] = _single_matter_text(_g("text"), LIFE_GOAL_TEXT_LIMIT) or goal.get("text", "")
                        if _g("motivation"):
                            goal["motivation"] = _compact_text(_g("motivation"), 220)
                        if _g("dimension", "category", "domain"):
                            dimension = _compact_dimension(_g("dimension", "category", "domain"))
                            if dimension:
                                goal["dimension"] = dimension
                        goal["updated_date"] = today_date
                        applied = True
                        break
            if applied:
                result["applied"] += 1
            else:
                result["ignored"] += 1
            result["details"].append({"op": name, "id": oid, "applied": applied})
        return result

    def _life_plan_events_from_update(self, parsed: dict[str, Any], *, today_date: str, mids: list[dict[str, Any]], session_id: str = "") -> list[dict[str, Any]]:
        raw_events = parsed.get("today_events")
        if raw_events is None and isinstance(parsed.get("today"), dict):
            raw_events = parsed["today"].get("events")
        if raw_events is None:
            return []
        events: list[dict[str, Any]] = []
        valid_mid_ids = {item.get("id") for item in mids}
        for item in raw_events if isinstance(raw_events, list) else []:
            event = self._normalize_life_event(item, today_date=today_date, existing=events)
            if event:
                if event.get("related_mid_id") not in valid_mid_ids:
                    event["related_mid_id"] = None
                events.append(event)
            if len(events) >= self._life_plan_limits(session_id)["events"]:
                break
        return events

    def _life_plan_from_update(
        self,
        previous: dict[str, Any],
        parsed: dict[str, Any],
        *,
        today_date: str,
        session_id: str = "",
        replace_goals: bool = False,
        allow_long_goal_update: bool = True,
        nsfw_mode: bool = False,
        purity: int = 1,
    ) -> tuple[dict[str, Any], dict[str, Any]]:
        plan = self._normalize_life_plan_payload(previous, today_date=today_date, session_id=session_id)
        long_review_touched = bool(replace_goals)
        if allow_long_goal_update and isinstance(parsed.get("long_goals"), list):
            long_review_touched = True
            plan["long_goals"] = [] if replace_goals else [g for g in plan["long_goals"] if g["status"] != "active"]
            for item in parsed.get("long_goals") or []:
                goal = self._normalize_life_goal(item, prefix="l", today_date=today_date, existing=plan["long_goals"])
                if goal:
                    plan["long_goals"].append(goal)
        if isinstance(parsed.get("mid_goals"), list):
            plan["mid_goals"] = [] if replace_goals else [g for g in plan["mid_goals"] if g["status"] != "active"]
            for item in parsed.get("mid_goals") or []:
                goal = self._normalize_life_goal(item, prefix="m", today_date=today_date, existing=plan["mid_goals"])
                if goal:
                    plan["mid_goals"].append(goal)
        long_ids = {str(item.get("id") or "") for item in plan.get("long_goals") or [] if isinstance(item, dict)}
        ops = [] if replace_goals else (parsed.get("ops") or [])
        for op in ops:
            if not isinstance(op, dict):
                continue
            name = str(op.get("op") or "").strip().lower()
            oid = str(op.get("id") or "").strip()
            if name in {"add_long", "update_long"} or (name in {"achieve", "abandon"} and oid in long_ids):
                long_review_touched = allow_long_goal_update
        op_result = self._apply_life_plan_ops(
            plan,
            ops,
            today_date=today_date,
            session_id=session_id,
            allow_long_ops=allow_long_goal_update,
        )
        if replace_goals:
            op_result["mode"] = "replace_goals"
        events = self._life_plan_events_from_update(parsed, today_date=today_date, mids=plan.get("mid_goals") or [], session_id=session_id)
        if not events:
            events = self._heuristic_life_events(
                plan,
                today_date=today_date,
                session_id=session_id,
                nsfw_mode=nsfw_mode,
                purity=purity,
            )
        self._carry_life_event_identity(plan, events, today_date)
        plan["today"] = {
            "date": today_date,
            "events": events,
            "texture": str((parsed.get("today") or {}).get("texture") or "").strip() if isinstance(parsed.get("today"), dict) else "",
        }
        if long_review_touched:
            plan["last_long_review_date"] = today_date
        plan.setdefault("last_long_review_date", today_date)
        return self._normalize_life_plan_payload(plan, today_date=today_date, session_id=session_id), op_result

    def _heuristic_life_plan(
        self,
        session_id: str,
        *,
        today_date: str,
        materials: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        has_snapshot_materials = isinstance(materials, dict)
        materials = materials if isinstance(materials, dict) else {}
        profile = (
            materials.get("life_profile") or {}
            if has_snapshot_materials
            else (self._life_profile(session_id) if hasattr(self, "_life_profile") else {})
        )
        anchor = (profile or {}).get("day_anchor") or "unknown"
        card = materials.get("character_card") if isinstance(materials.get("character_card"), dict) else {}
        state = self._get_session_state(session_id)
        role = str(card.get("role_name") or "").strip()
        if not role and not has_snapshot_materials:
            role = session_schema.get_character_value(state, "custom_role_name", "")
        if not role and not has_snapshot_materials and hasattr(self, "_get_session_cfg"):
            role = self._get_session_cfg(session_id, "role_name", "")
        occupation = str(card.get("occupation") or "").strip()
        if not occupation and not has_snapshot_materials:
            occupation = session_schema.get_character_value(state, "custom_character_occupation", "")
        persona = str(card.get("persona") or materials.get("persona") or "").strip()
        if not persona and not has_snapshot_materials:
            persona = session_schema.get_character_value(state, "custom_scheduled_persona", "")
        drive_seed = "、".join(part for part in (role, occupation, persona[:60]) if part) or "自己的身份和生活压力"
        long_text = {
            "company": f"在{occupation or '白天的工作'}里证明自己的能力，同时不被职责耗空",
            "school": "把学业、同龄关系和真正想成为的人慢慢对齐",
            "factory": "在重复班次里守住自己的手艺、自尊和未来出路",
            "farm": "把眼前土地、家计和自己想要的自由都慢慢稳住",
            "construction": "靠辛苦攒出能选择下一步生活的底气",
            "medical": "在照顾别人和专业责任之外，守住自己的精神边界",
            "retail": "在被顾客和班次推着走的日子里攒出独立选择的余地",
            "delivery": "从奔波路线里攒出稳定收入和不被生活牵着跑的节奏",
            "driver": "在路上、休息和责任之间找到能长久撑下去的方向",
            "home": f"围绕{drive_seed}，把生活空间变成能承载自己愿望的地方",
            "flexible": f"围绕{drive_seed}，把松散时间变成真正属于自己的作品、技能或选择",
        }.get(anchor, f"围绕{drive_seed}，找到一个值得长期追下去的自我方向")
        mid_text = {
            "company": "这周先把一个棘手任务处理到能被看见的程度",
            "school": "这周先把最拖着自己的课程、作业或社交压力往前推一步",
            "factory": "这周先把一个反复出错或压心的班次问题处理顺",
            "medical": "这周先把值班后的疲惫和一个专业压力点分开消化",
            "retail": "这周先从一个班次、人际或库存小麻烦里找回主动感",
            "delivery": "这周先优化一段最消耗情绪的路线或收入节奏",
            "driver": "这周先把一段路上的疲惫和休息安排调匀",
        }.get(anchor, "这周先选一个能贴近长期追求的小突破口")
        plan = {
            "long_goals": [{
                "id": "l1",
                "dimension": "事业" if anchor in {"company", "factory", "construction", "medical", "retail", "delivery", "driver"} else "理想",
                "text": long_text,
                "motivation": "想让自己的生活不像只是被时间推着走",
                "status": "active",
                "created_date": today_date,
                "updated_date": today_date,
            }, {
                "id": "l2",
                "dimension": "生活",
                "text": "把日常节奏整理到能喘口气，也能留下自己的余裕",
                "motivation": "不想让白天的身份把全部生活挤满",
                "status": "active",
                "created_date": today_date,
                "updated_date": today_date,
            }],
            "mid_goals": [{
                "id": "m1",
                "parent_id": "l1",
                "text": mid_text,
                "progress_note": "还只是压在心里的几件小事，没有急着说出口",
                "status": "active",
                "created_date": today_date,
                "updated_date": today_date,
            }],
            "today": {"date": today_date, "events": [], "texture": ""},
            "last_long_review_date": today_date,
            "npcs": [],
        }
        nsfw_mode = self._card_nsfw_mode(card)
        purity = self._card_purity(card)
        if nsfw_mode:
            ntr_ratio = self._ntr_story_ratio(purity)
            direction = "NTR" if random.Random(f"{session_id}:{today_date}:direction").random() < ntr_ratio else "纯爱"
            plan["long_goals"] = [{
                "id": "l1",
                "dimension": "关系",
                "text": f"持续探索不重样的{direction}成人剧情与关系张力",
                "motivation": "让亲密分享保持新鲜和具体的剧情推进",
                "status": "active",
                "created_date": today_date,
                "updated_date": today_date,
            }]
            plan["mid_goals"] = [{
                "id": "m1",
                "parent_id": "l1",
                "text": f"今天换一个场景和主动权安排推进{direction}亲密桥段",
                "progress_note": "每天更换画面组合与情节阶段",
                "status": "active",
                "created_date": today_date,
                "updated_date": today_date,
            }]
        plan["today"]["events"] = self._heuristic_life_events(
            plan,
            today_date=today_date,
            session_id=session_id,
            nsfw_mode=nsfw_mode,
            purity=purity,
        )
        return self._normalize_life_plan_payload(plan, today_date=today_date, session_id=session_id)

    def _life_goal_dimension_fallback(self, used: set[str]) -> str:
        for dimension in LIFE_GOAL_DIMENSION_FALLBACKS:
            if dimension not in used:
                used.add(dimension)
                return dimension
        return "自我"

    def _ensure_life_long_goal_dimensions(self, plan: dict[str, Any]) -> None:
        used: set[str] = set()
        for goal in plan.get("long_goals") or []:
            if not isinstance(goal, dict):
                continue
            dimension = _compact_dimension(goal.get("dimension"))
            if not dimension:
                text = str(goal.get("text") or "")
                motivation = str(goal.get("motivation") or "")
                source = f"{text} {motivation}"
                if re.search(r"工作|职业|事业|公司|作品|专业|能力|收入|项目", source):
                    dimension = "事业"
                elif re.search(r"画|唱|写|音乐|作品|兴趣|爱好|练习|创作", source):
                    dimension = "爱好"
                elif re.search(r"家|家庭|亲人|父母|照顾|责任", source):
                    dimension = "家庭"
                elif re.search(r"关系|亲密|用户|恋人|朋友|陪伴", source):
                    dimension = "关系"
                elif re.search(r"生活|日常|住|房|空间|节奏|稳定", source):
                    dimension = "生活"
                elif re.search(r"理想|成为|证明|自我|身份|自由|选择", source):
                    dimension = "理想"
                else:
                    dimension = self._life_goal_dimension_fallback(used)
            if dimension in used:
                dimension = self._life_goal_dimension_fallback(used)
            else:
                used.add(dimension)
            goal["dimension"] = dimension

    def _heuristic_life_events(
        self,
        plan: dict[str, Any],
        *,
        today_date: str,
        session_id: str = "",
        nsfw_mode: bool = False,
        purity: int = 1,
    ) -> list[dict[str, Any]]:
        if nsfw_mode:
            rng = random.Random(f"{session_id}:{today_date}:nsfw-events")
            ntr = rng.random() < self._ntr_story_ratio(purity)
            scenarios = [
                ("morning", "在卧室醒来后用裸露自拍承接昨夜余韵", "home"),
                ("afternoon", "在浴室对镜展示刚褪下衣物的身体", "home"),
                ("evening", "在卧室用新的姿势邀请用户继续亲密", "home"),
                ("night", "在酒店灯光下记录与用户交合的瞬间", "hotel"),
            ] if not ntr else [
                ("morning", "在卧室展示第三者昨夜留下的亲密痕迹", "home"),
                ("afternoon", "在酒吧私密角落与第三者贴身调情", "bar"),
                ("evening", "在酒店房间记录第三者进入自己的瞬间", "hotel"),
                ("night", "在卧室拍摄第三者占据主导的亲热画面", "home"),
            ]
            rng.shuffle(scenarios)
            events = []
            for idx, (time_hint, text, place_key) in enumerate(scenarios[:2], 1):
                events.append({
                    "id": f"e{idx}",
                    "time_hint": time_hint,
                    "text": text,
                    "place_key": place_key,
                    "related_mid_id": "m1",
                    "status": "planned",
                })
            normalized = []
            for item in events:
                event = self._normalize_life_event(item, today_date=today_date, existing=normalized)
                if event:
                    normalized.append(event)
            return normalized
        mids = [item for item in plan.get("mid_goals") or [] if item.get("status") == "active"]
        related = mids[0].get("id") if mids else None
        events = [
            {
                "id": "e1",
                "time_hint": "afternoon",
                "text": "找个安静地方处理手头那点事情",
                "place_key": "cafe",
                "related_mid_id": related,
                "status": "planned",
            },
            {
                "id": "e2",
                "time_hint": "evening",
                "text": "回去路上顺手补一点日用品",
                "place_key": "supermarket",
                "related_mid_id": None,
                "status": "planned",
            },
        ]
        normalized: list[dict[str, Any]] = []
        for item in events:
            event = self._normalize_life_event(item, today_date=today_date, existing=normalized)
            if event:
                normalized.append(event)
        return normalized

    def _life_plan_materials(
        self,
        session_id: str,
        character_key: str,
        *,
        diary_date: str = "",
        diary: str = "",
        character_snapshot: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        snapshot = character_snapshot or self._life_plan_character_snapshot(session_id, character_key)
        materials = copy.deepcopy(snapshot.get("materials") or {}) if isinstance(snapshot, dict) else {}
        materials["fresh_diary"] = {"date": diary_date, "content": diary}
        materials.setdefault("persona", "")
        materials.setdefault("life_setup", "")
        materials.setdefault("life_profile", {})
        materials.setdefault("history_summary", "")
        materials.setdefault("recent_context", [])
        materials.setdefault("diaries", [])
        materials.setdefault("memories", [])
        if materials.get("imported_world"):
            world = materials["imported_world"]
            if world:
                materials["persona"] += "\n世界背景（非经历）:\n" + str(world.get("summary") or "")[:1600]
                materials["persona"] += "\n" + "\n".join(str(e.get("content") or "") for e in world.get("entries", []) if e.get("enabled", True) and e.get("known"))[:2400]
        return materials

    def _format_life_plan_materials(self, materials: dict[str, Any]) -> str:
        diary_lines = []
        fresh = materials.get("fresh_diary") or {}
        if fresh.get("content"):
            diary_lines.append(f"[{fresh.get('date') or 'fresh'}] {_compact_text(fresh.get('content'), 1200)}")
        for diary in materials.get("diaries") or []:
            content = diary.get("content") or ""
            if content and diary.get("diary_date") != fresh.get("date"):
                diary_lines.append(f"[{diary.get('diary_date')}] {_compact_text(content, 800)}")
        memory_lines = []
        for memory in materials.get("memories") or []:
            if memory.get("summary"):
                memory_lines.append(f"- [{memory.get('kind', 'event')}/重要度{memory.get('importance', 3)}] {_compact_text(memory.get('summary'), 240)}")
        return (
            f"Persona:\n{materials.get('persona') or 'none'}\n\n"
            f"Life setup (current living state and relationship with the user):\n{materials.get('life_setup') or 'none'}\n\n"
            f"Life profile:\n{json.dumps(materials.get('life_profile') or {}, ensure_ascii=False)}\n\n"
            f"Character history summary:\n{materials.get('history_summary') or 'none'}\n\n"
            "Recent chat context (role legend: user = human user; assistant = the current bot roleplay character):\n"
            f"{json.dumps(materials.get('recent_context') or [], ensure_ascii=False, indent=2)}\n\n"
            f"Recent diaries:\n{chr(10).join(diary_lines) or 'none'}\n\n"
            f"High-importance memories:\n{chr(10).join(memory_lines) or 'none'}"
            f"\n用户明确结束或暂缓的话题（不是待完成任务）:\n{json.dumps(materials.get('topic_controls') or [], ensure_ascii=False)}"
            f"\n已成功分享的状态及用户原话（保持跨日一致，不能推断目标完成）:\n{materials.get('shared_photos') or 'none'}"
        )

    async def _call_life_plan_json(
        self,
        session_id: str,
        system: str,
        user: str,
        *,
        tag: str,
        temp: float = 0.2,
        fail_fast: bool = False,
    ) -> Any:
        purposes: list[str] = []
        if self.has_llm_config("chat", session_id):
            purposes.append("chat")
        if self.has_llm_config("image", session_id):
            purposes.append("image")
        if not purposes:
            raise RuntimeError("chat/fast model API Key is not configured")
        last_exc: Exception | None = None
        for purpose in purposes:
            try:
                raw = await self._call_llm(
                    system,
                    user,
                    temp=temp,
                    tag=tag if purpose == "chat" else f"{tag}-fast-fallback",
                    purpose=purpose,
                    disable_thinking=True if purpose == "chat" else None,
                    session_id=session_id,
                    max_tokens=LLM_MAX_TOKENS_FLOOR,
                )
            except Exception as exc:
                last_exc = exc
                self._ulog(session_id, "WARN", f"LIFE_PLAN_REQUEST_FAILED tag={tag} purpose={purpose} error={exc}")
                if fail_fast:
                    raise
                continue
            try:
                parser = self._parse_llm_json if hasattr(self, "_parse_llm_json") else json.loads
                return parser(raw)
            except Exception as exc:
                last_exc = exc
                self._ulog(session_id, "WARN", f"LIFE_PLAN_JSON_RETRY tag={tag} purpose={purpose} error={exc}")
                if fail_fast:
                    raise
        raise RuntimeError(str(last_exc or "life plan json failed"))

    async def _generate_life_plan_update(
        self,
        session_id: str,
        character_key: str,
        previous: dict[str, Any],
        *,
        today_date: str,
        diary_date: str = "",
        diary: str = "",
        reason: str = "",
        goal_instruction: str = "",
        rewrite_goals: bool = False,
        regeneration_scope: str = "all",
        character_snapshot: dict[str, Any] | None = None,
        fail_fast: bool = False,
    ) -> tuple[dict[str, Any], dict[str, Any]]:
        materials = self._life_plan_materials(
            session_id,
            character_key,
            diary_date=diary_date,
            diary=diary,
            character_snapshot=character_snapshot,
        )
        card = materials.get("character_card") if isinstance(materials.get("character_card"), dict) else {}
        nsfw_mode = self._card_nsfw_mode(card)
        purity = self._card_purity(card)
        if not self.has_llm_config("chat", session_id) and not self.has_llm_config("image", session_id):
            fallback = self._heuristic_life_plan(session_id, today_date=today_date, materials=materials)
            if rewrite_goals or not previous:
                return fallback, {"status": "heuristic", "reason": "no_llm"}
            plan = self._normalize_life_plan_payload(previous, session_id=session_id)
            ops = []
            longs = plan["long_goals"]
            active_parent = next((g["id"] for g in longs if g["status"] == "active"), "")
            if not active_parent:
                active_parent = self._life_next_id(longs, "l")
                ops.append({**fallback["long_goals"][0], "id": active_parent, "op": "add_long"})
            if not self._life_active_count(plan["mid_goals"]):
                ops.append({**fallback["mid_goals"][0], "id": self._life_next_id(plan["mid_goals"], "m"),
                            "parent_id": active_parent, "op": "add_mid"})
            plan, result = self._life_plan_from_update(
                plan,
                {"ops": ops},
                today_date=today_date,
                session_id=session_id,
                nsfw_mode=nsfw_mode,
                purity=purity,
            )
            return plan, {**result, "status": "heuristic", "reason": "no_llm"}
        regeneration_scope = str(regeneration_scope or "all").strip().lower()
        if regeneration_scope not in {"all", "mid", "today"}:
            raise ValueError("unknown life-plan regeneration scope")
        place_keys = ", ".join(sorted(PLACE_TYPES))
        review_days = self._life_plan_limit(session_id, "life_plan_long_review_days", 10)
        long_review_due = True if rewrite_goals else self._life_long_review_due(session_id, previous or {}, today_date)
        allow_long_goal_update = bool(
            regeneration_scope == "all"
            and (rewrite_goals or long_review_due or self._life_plan_needs_bootstrap(previous or {}))
        )
        previous_goals = {
            key: [g for g in (previous or {}).get(key) or [] if g.get("status") == "active"]
            for key in ("long_goals", "mid_goals")
        }
        prompt_previous = copy.deepcopy(previous or {})
        prompt_previous.update(previous_goals)
        prompt_previous["archived_goals"] = [
            {"id": g["id"], "status": g["status"], "text": _compact_text(g.get("text"), 60)}
            for key in ("long_goals", "mid_goals") for g in (previous or {}).get(key) or []
            if g.get("status") != "active"
        ][-32:]
        prompt_previous["reserved_goal_ids"] = {
            key: [g["id"] for g in (previous or {}).get(key) or []] for key in ("long_goals", "mid_goals")
        }
        prompt_previous["next_goal_ids"] = {
            key: self._life_next_id((previous or {}).get(key) or [], prefix)
            for key, prefix in (("long_goals", "l"), ("mid_goals", "m"))
        }
        system = (
            "You maintain a private structured life plan for a roleplay character. The chat model will never see this JSON. "
            "Update it from diary evidence without making the character sound task-driven. Output strict JSON only.\n"
            "Schema: {\"ops\":[...],\"today_events\":[...]}. You may include full long_goals/mid_goals for cold start, manual goal regeneration, or when existing goals are empty/misaligned. "
            "Each long_goals item should include {id, dimension, text, motivation, status}; dimension is a short natural label such as 生活、理想、爱好、事业、身份、家庭、关系、自由, but you may create a better one from the character.\n"
            "Ops: progress/update_mid/achieve/abandon/add_mid/update_long/add_long. Apply changes by stable id. "
            "Unknown ids are ignored by code, so use existing ids when possible.\n"
            "Op fields are FLAT, not nested: e.g. {\"op\":\"add_long\",\"id\":\"l1\",\"dimension\":\"...\",\"text\":\"...\",\"motivation\":\"...\"} "
            "and {\"op\":\"add_mid\",\"id\":\"m1\",\"parent_id\":\"l1\",\"text\":\"...\",\"note\":\"...\"}. "
            "Do NOT wrap fields inside a goal/long_goal/mid_goal sub-object. Keep each motivation under 60 chars. "
            "today_events item fields: {id, continuity_id, time_hint(morning/noon/afternoon/evening/night), text, place_key, related_mid_id, status(planned/done/skipped/derailed)}. "
            "For the same ongoing matter copy its previous continuity_id across days, even when wording or time changes; a genuinely new matter leaves it empty.\n"
            "Life setup is an important reference for route planning: use the character's current living state, home/work situation and relationship with the user to choose believable places, daily activities and relationship scenes. "
            "Rules: long_goals max 3, mid_goals max 4, today_events max 5. Each mid goal must have a parent_id from active long_goals. "
            "If you output more than one long goal, they must come from genuinely different dimensions. Do not create three paraphrases of the same relationship/companionship need. "
            "Select only dimensions that fit the character; you do not need to cover every example dimension. "
            "Long goals must come from the character's own core drive: ideals, obsession, fear, ambition, identity pressure, career/artistic pursuit, "
            "defect compensation, family/social conflict, or worldview position. Be creative but compatible with persona, history, memories, and diaries. "
            "Infer that core drive yourself from the source materials; do not rely on pre-extracted candidate labels. "
            "Privately reason from inside the character's point of view about what they would want, avoid, prove, repair, protect, or become, but output JSON only and do not expose that reasoning. "
            "Do not default to hollow relationship maintenance such as '维系感情', '和用户更亲密', or '把生活过安稳一点' unless the character setting explicitly makes that the central drive. "
            "Mid goals must be concrete stages toward long goals, not generic chores or daily relationship upkeep. "
            f"Review long_goals roughly every {review_days} days. Long-goal review is {'due' if long_review_due else 'not due'} today; "
            "when it is not due, do not output long_goals, add_long, update_long, or achieve/abandon for long-goal ids. "
            "Mid goals may be regenerated or adjusted every day from the active long goals, yesterday's diary state, recent context, and current evidence. "
            "At least 1 today event should relate to a mid goal when any active mid goal exists. "
            "If an event did not happen, that is normal; mark yesterday as derailed/skipped only when diary evidence says so. "
            "Do not carry derailed events forward as debt. Do not invent facts that contradict diaries, memories, or history.\n"
            "A user's suggestion is not an adopted plan; a short acknowledgment or silence is not consent to joint activities. "
            "Keep casual interests as tentative context, not permanent traits. Build habits and recurring relationships only from repeated evidence. "
            "A generated photo or a planned event does not prove completion. Do not mark goals achieved from a photo alone. "
            "Honor explicit topic closures and unexpired pauses; never reopen the same subject with synonyms. "
            "Ordinary independent daily activities are enough; do not manufacture dramatic history, fixed NPCs or chores waiting for the user.\n"
            "Each goal and each today event is ONE matter with at most one concrete object, in one short sentence. "
            "Never write rule lists, routines or care checklists such as '汤照温、蛋照卧两颗、葡萄照剥'; "
            "daily care of small items (food, fruit, candy, buttons, tea, laundry) is not a goal and must not recur as a today event on consecutive days. "
            "Things that only appear in the character's own unanswered photo shares are not evidence of a habit or of anything having happened. "
            "Objects listed as 近期反复出现或用户已收口 in the shared-photo materials must not appear in today_events.\n"
            "Goal limits count ACTIVE goals only. Archived goals are historical boundaries, not daily seeds; do not revive them or reuse their ids. "
            "If there are no active long or mid goals, add at least one concrete independent pursuit compatible with the character.\n"
            f"Allowed place_key values: {place_keys}."
        )
        if nsfw_mode:
            ntr_ratio = self._ntr_story_ratio(purity)
            system += (
                "\nNSFW MODE: turn the life plan into an explicit adult roleplay plan. "
                "Long/mid goals should sustain desire, relationship tension and concrete erotic story arcs; "
                "every today_event must be one specific visible adult scene suitable for an explicit photo and matching caption, not an ordinary chore. "
                f"Story ratio: NTR={ntr_ratio:.1%}, pure love with the user={1 - ntr_ratio:.1%}. "
                "Use NTR scenes with a third party according to that ratio; other scenes center consensual intimacy with the user. "
                "At purity -1 every event is NTR; at purity 10 every event is pure love. "
                "Create fresh combinations every day by varying place, time, clothing state, initiation, power dynamic, pose, camera and story phase. "
                "Read previous events, diaries and shared-photo history, and do not repeat yesterday's scenario or a recent combination. "
                "Each event is one matter and one frozen scene, with a useful place_key and time_hint."
            )
        if regeneration_scope == "mid":
            system += (
                "\nMid-goal regeneration mode: regenerate the complete mid_goals array and fresh today_events. "
                "Do not output long_goals or goal-edit ops. Preserve the existing long goals exactly as reference boundaries. "
                "Every active mid goal must use a parent_id from the provided active long_goals. "
                "Useful mid-goal ids may be preserved only when their meaning still matches; otherwise create clean m* ids."
            )
        elif regeneration_scope == "today":
            system += (
                "\nToday-event regeneration mode: regenerate only today_events with fresh concrete scenes. "
                "Do not output long_goals, mid_goals or goal-edit ops; the existing goals are preserved boundaries. "
                "Relate events to the provided active mid_goals when applicable."
            )
        elif rewrite_goals:
            system += (
                "\nManual goal rewrite mode: the user is asking to revise the goal structure with LLM help. "
                "Use the original long/mid goals as an editable draft, but regenerate the complete long_goals and complete mid_goals arrays in one response. "
                "Do not output goal-edit ops for this mode; output full long_goals and full mid_goals together so code can replace all old long/mid goals atomically. "
                "Preserve useful ids only when the meaning still matches; otherwise create clean l*/m* ids. "
                "Every active mid goal must point to one of the regenerated active long goals."
            )
        scope_instruction = {
            "all": "long/mid goals and today's events",
            "mid": "mid goals and today's events, while preserving long goals",
            "today": "today's events only, while preserving all goals",
        }[regeneration_scope]
        instruction = _compact_text(goal_instruction, 1200)
        user = (
            f"Today: {today_date}\nReason: {reason}\n"
            f"Goal rewrite mode: {'full long_goals + mid_goals replacement' if rewrite_goals and regeneration_scope == 'all' else scope_instruction}\n"
            f"User instruction for this regeneration/update:\n{instruction or 'none'}\n\n"
            f"Treat the user instruction as steering for {scope_instruction}, but still obey persona, memories, history, and dimension-diversity rules.\n\n"
            "Previous plan JSON:\n"
            f"{json.dumps(prompt_previous, ensure_ascii=False)}\n\n"
            f"Evidence and character materials:\n{self._format_life_plan_materials(materials)}"
        )
        parsed = await self._call_life_plan_json(
            session_id,
            system,
            user,
            tag="life-plan",
            temp=0.2,
            fail_fast=fail_fast,
        )
        if not isinstance(parsed, dict):
            raise ValueError("life-plan output must be JSON object")
        if regeneration_scope == "mid" and not isinstance(parsed.get("mid_goals"), list):
            raise ValueError("mid-goal regeneration must return a complete mid_goals array")
        if rewrite_goals and regeneration_scope == "all" and not (
            isinstance(parsed.get("long_goals"), list) and isinstance(parsed.get("mid_goals"), list)
        ):
            raise ValueError("manual goal rewrite must return full long_goals and mid_goals arrays")
        plan, result = self._life_plan_from_update(
            previous,
            parsed,
            today_date=today_date,
            session_id=session_id,
            replace_goals=bool(rewrite_goals),
            allow_long_goal_update=allow_long_goal_update,
            nsfw_mode=nsfw_mode,
            purity=purity,
        )
        if self._life_plan_needs_bootstrap(plan):
            # 只补一次缺失活动目标，不能将无主线的结果当作更新成功。
            repair = await self._call_life_plan_json(
                session_id, system,
                user + "\n本次结果仍缺少活动目标。请用未占用的新 ID 补足至少一个活动长期目标及其具体中期目标，保留已有活动目标；不要恢复已结束目标。",
                tag="life-plan-bootstrap", temp=0.2, fail_fast=fail_fast,
            )
            if not isinstance(repair, dict):
                raise ValueError("life-plan bootstrap must return JSON object")
            plan, result = self._life_plan_from_update(
                plan,
                repair,
                today_date=today_date,
                session_id=session_id,
                allow_long_goal_update=True,
                nsfw_mode=nsfw_mode,
                purity=purity,
            )
            if self._life_plan_needs_bootstrap(plan):
                raise ValueError("life-plan bootstrap did not produce active goals")
        return plan, result

    def _select_life_texture_mid_goals(self, plan: dict[str, Any], *, today_date: str, session_id: str) -> list[dict[str, Any]]:
        active = [item for item in plan.get("mid_goals") or [] if item.get("status") == "active"]
        if not active:
            return []
        rng = random.Random(f"{session_id}:{today_date}:{','.join(item.get('id','') for item in active)}")
        items = list(active)
        rng.shuffle(items)
        limit = self._life_plan_limits(session_id)["texture_goals"]
        return items[:limit]

    @staticmethod
    def _life_text_has_purpose_words(text: str) -> bool:
        return any(word in str(text or "") for word in LIFE_PLAN_PURPOSE_WORDS)

    def _fallback_life_texture(self, plan: dict[str, Any]) -> str:
        events = (plan.get("today") or {}).get("events") or []
        if events:
            event = events[0]
            place = PLACE_TYPES.get(event.get("place_key") or "", {}).get("label", "外面")
            return f"最近心里有些细碎牵挂，{place}那边的事还压着一点。白天多半会被日常琐事牵着走，情绪不算太松。"
        return "最近心里有些细碎牵挂，醒来时还带着一点没散开的倦意。今天的生活背景很轻，只适合偶尔自然流露。"

    def _fallback_life_event_side(self, event: dict[str, Any]) -> str:
        place = PLACE_TYPES.get(event.get("place_key") or "", {}).get("label", "外面")
        return f"她刚从{place}那边缓过来，身上还留着一点日常琐事的余温。"

    async def _render_life_plan_texture(
        self,
        session_id: str,
        character_key: str,
        plan: dict[str, Any],
        *,
        today_date: str,
        fail_fast: bool = False,
    ) -> dict[str, Any]:
        plan = self._normalize_life_plan_payload(plan, today_date=today_date, session_id=session_id)
        selected = self._select_life_texture_mid_goals(plan, today_date=today_date, session_id=session_id)
        events = (plan.get("today") or {}).get("events") or []
        texture = ""
        texture_slots: dict[str, str] = {}
        event_sides: dict[str, str] = {}
        if self.has_llm_config("chat", session_id) or self.has_llm_config("image", session_id):
            system = (
                "Render private structured life plan into low-purpose daily texture for a roleplay chat bot. "
                "Return strict JSON: {\"texture_slots\":{\"morning\":\"...\",\"noon\":\"...\",\"afternoon\":\"...\",\"evening\":\"...\",\"night\":\"...\"}, "
                "\"event_sides\":{\"event_id\":\"one vague Chinese state sentence\"}}.\n"
                "Each texture slot is ONE plain factual Chinese line of at most 20 characters describing a concrete small state "
                "for that time of day (e.g. 昨晚没睡好 / 绿萝挪到了向阳角 / 想吃辣). "
                "Plain statements only: no imagery, no metaphors, no literary prose, no '像……一样'. "
                "The chat model imitates style far more than it cites content; prose here would leak into every reply. "
                "Do not use these words: 目标、计划、任务、为了、争取、完成、打算、必须. "
                "No lists inside a slot, no timetable, no '今天要做X'. "
                "Event side sentences are for image push planner: they must describe current state/emotion, not progress reports."
            )
            base_user = (
                f"Date: {today_date}\nSelected mid-goal shadows:\n"
                f"{json.dumps(selected, ensure_ascii=False, indent=2)}\n\n"
                f"Today events:\n{json.dumps(events, ensure_ascii=False, indent=2)}"
            )
            for attempt in range(2):
                user = base_user
                if attempt:
                    user += "\n\nPrevious output used forbidden purposeful wording. Rewrite softer and vaguer."
                try:
                    parsed = await self._call_life_plan_json(
                        session_id,
                        system,
                        user,
                        tag="life-texture",
                        temp=0.7,
                        fail_fast=fail_fast,
                    )
                    if isinstance(parsed, dict):
                        raw_slots = parsed.get("texture_slots") if isinstance(parsed.get("texture_slots"), dict) else {}
                        slots = {
                            period: str(raw_slots.get(period) or "").strip()[:40]
                            for period in LIFE_TEXTURE_PERIODS
                            if str(raw_slots.get(period) or "").strip()
                            and not self._life_text_has_purpose_words(str(raw_slots.get(period) or ""))
                        }
                        candidate = str(parsed.get("texture") or "").strip()
                        if slots and not candidate:
                            candidate = "\n".join(slots[p] for p in LIFE_TEXTURE_PERIODS if p in slots)
                        if candidate and not self._life_text_has_purpose_words(candidate):
                            texture = candidate
                            texture_slots = slots
                            raw_sides = parsed.get("event_sides") if isinstance(parsed.get("event_sides"), dict) else {}
                            event_sides = {
                                str(k): str(v).strip()
                                for k, v in raw_sides.items()
                                if str(v).strip() and not self._life_text_has_purpose_words(str(v))
                            }
                            break
                        self._ulog(session_id, "WARN", f"LIFE_PLAN_TEXTURE_PURPOSE_WORDS attempt={attempt + 1}")
                except Exception as exc:
                    self._ulog(session_id, "WARN", f"LIFE_PLAN_TEXTURE_FAILED attempt={attempt + 1} error={exc}")
                    if fail_fast:
                        raise
                    break
        if not texture:
            fallback = self._fallback_life_texture(plan)
            texture = "" if self._life_text_has_purpose_words(fallback) else fallback
        today = plan.setdefault("today", {"date": today_date, "events": []})
        today["date"] = today_date
        today["texture"] = texture
        today["texture_slots"] = texture_slots
        for event in today.get("events") or []:
            side = event_sides.get(str(event.get("id") or "")) or self._fallback_life_event_side(event)
            if side and not self._life_text_has_purpose_words(side):
                event["side_note"] = side
        return self._normalize_life_plan_payload(plan, today_date=today_date, session_id=session_id)

    async def _update_life_plan_after_dream(
        self,
        session_id: str,
        character_key: str,
        local_dt: datetime,
        *,
        diary_date: str = "",
        diary: str = "",
        reason: str = "",
        force: bool = False,
        goal_instruction: str = "",
        rewrite_goals: bool = False,
        character_snapshot: dict[str, Any] | None = None,
        fail_fast: bool = False,
    ) -> dict[str, Any]:
        if not self._life_plan_enabled(session_id):
            return {"status": "skipped", "reason": "disabled"}
        character_snapshot = character_snapshot or self._life_plan_character_snapshot(session_id, character_key)
        if not self._life_plan_snapshot_is_current(session_id, character_key, character_snapshot):
            return {"status": "stale", "reason": "character_changed", "character": character_key}
        today_date = self._life_today_date(session_id, local_dt)
        row = self._load_life_plan_row(session_id, character_key)
        previous = row.get("payload") if row else {}
        needs_bootstrap = self._life_plan_needs_bootstrap(previous)
        if not force and previous and (previous.get("today") or {}).get("date") == today_date and not needs_bootstrap:
            return {"status": "skipped", "reason": "already_current", "date": today_date}
        try:
            plan, op_result = await self._generate_life_plan_update(
                session_id,
                character_key,
                previous,
                today_date=today_date,
                diary_date=diary_date,
                diary=diary,
                reason=reason,
                goal_instruction=goal_instruction,
                rewrite_goals=rewrite_goals,
                character_snapshot=character_snapshot,
                fail_fast=fail_fast,
            )
            plan = await self._render_life_plan_texture(
                session_id,
                character_key,
                plan,
                today_date=today_date,
                fail_fast=fail_fast,
            )
            if not self._life_plan_snapshot_is_current(session_id, character_key, character_snapshot):
                self._ulog(session_id, "LIFE", f"生活线丢弃陈旧结果 character={character_key}")
                return {"status": "stale", "reason": "character_changed", "character": character_key}
            saved = self._save_life_plan_payload(session_id, character_key, plan)
            result = {
                "status": "updated",
                "date": today_date,
                "character": character_key,
                "ops": op_result,
                "events": len((plan.get("today") or {}).get("events") or []),
                "updated_at": saved.get("updated_at", 0),
            }
            self._ulog(session_id, "LIFE", f"生活线更新 {json.dumps(result, ensure_ascii=False, default=str)}")
            return result
        except Exception as exc:
            self._ulog(session_id, "ERROR", f"LIFE_PLAN_FAILED date={today_date} reason={reason} error={exc}")
            logger.warning("life plan update failed", exc_info=True)
            if fail_fast:
                raise
            return {"status": "failed", "date": today_date, "error": str(exc)}

    async def ensure_life_plan_for_today(
        self,
        session_id: str,
        *,
        force: bool = False,
        reason: str = "manual",
        character_key: str | None = None,
        fail_fast: bool = False,
    ) -> dict[str, Any]:
        """保证指定角色存在今日生活线；未指定时保持活动角色的旧行为。"""
        local_dt = self._session_now(session_id)
        key = self._life_plan_character_key(session_id) if character_key is None else str(character_key or "").strip()
        row = self._load_life_plan_row(session_id, key)
        today_date = self._life_today_date(session_id, local_dt)
        if (
            not force
            and row
            and (row.get("payload", {}).get("today") or {}).get("date") == today_date
            and not self._life_plan_needs_bootstrap(row.get("payload") or {})
        ):
            return {"status": "current", "life_plan": row}
        snapshot = self._life_plan_character_snapshot(session_id, key)
        if not snapshot.get("character_exists", True):
            return {"status": "stale", "reason": "character_missing", "character": key}
        result = await self._update_life_plan_after_dream(
            session_id,
            key,
            local_dt,
            diary_date=(local_dt.date() - timedelta(days=1)).isoformat(),
            diary="",
            reason=reason,
            force=True,
            character_snapshot=snapshot,
            fail_fast=fail_fast,
        )
        row = self._load_life_plan_row(session_id, key)
        return {"status": result.get("status"), "result": result, "life_plan": row}

    async def regenerate_life_plan_goals(
        self,
        session_id: str,
        *,
        instruction: str = "",
        character_key: str | None = None,
        reason: str = "manual-goal-regenerate",
    ) -> dict[str, Any]:
        if not self._life_plan_enabled(session_id):
            return {"status": "skipped", "reason": "disabled"}
        local_dt = self._session_now(session_id)
        key = self._life_plan_character_key(session_id) if character_key is None else (character_key or "")
        row = self._load_life_plan_row(session_id, key)
        result = await self._update_life_plan_after_dream(
            session_id,
            key,
            local_dt,
            diary_date=(local_dt.date() - timedelta(days=1)).isoformat(),
            diary="",
            reason=reason,
            force=True,
            goal_instruction=instruction,
            rewrite_goals=True,
        )
        latest = self._load_life_plan_row(session_id, key)
        before = row.get("payload") if row else {}
        return {
            "status": result.get("status"),
            "result": result,
            "life_plan": latest,
            "previous": before,
        }

    async def regenerate_life_plan_level(
        self,
        session_id: str,
        level: str,
        *,
        instruction: str = "",
        character_key: str | None = None,
    ) -> dict[str, Any]:
        level = str(level or "").strip().lower()
        if level not in {"mid", "today"}:
            raise ValueError("level must be mid or today")
        if not self._life_plan_enabled(session_id):
            return {"status": "skipped", "reason": "disabled"}
        local_dt = self._session_now(session_id)
        today_date = self._life_today_date(session_id, local_dt)
        key = self._life_plan_character_key(session_id) if character_key is None else (character_key or "")
        row = self._load_life_plan_row(session_id, key)
        if not row:
            return {"status": "skipped", "reason": "missing"}
        previous = self._normalize_life_plan_payload(
            row.get("payload") or {}, today_date=today_date, session_id=session_id
        )
        snapshot = self._life_plan_character_snapshot(session_id, key)
        if not snapshot.get("character_exists", True):
            return {"status": "stale", "reason": "character_missing", "character": key}
        generated, result = await self._generate_life_plan_update(
            session_id,
            key,
            previous,
            today_date=today_date,
            reason=f"web-{level}-regenerate",
            goal_instruction=instruction,
            rewrite_goals=level == "mid",
            regeneration_scope=level,
            character_snapshot=snapshot,
            fail_fast=True,
        )
        if not self._life_plan_snapshot_is_current(session_id, key, snapshot):
            return {"status": "stale", "reason": "character_changed", "character": key}
        merged = copy.deepcopy(previous)
        if level == "mid":
            archived = [item for item in previous.get("mid_goals") or [] if item.get("status") != "active"]
            regenerated = [item for item in generated.get("mid_goals") or [] if item.get("status") == "active"]
            merged["mid_goals"] = archived + regenerated
        merged["today"] = copy.deepcopy(generated.get("today") or {"date": today_date, "events": [], "texture": ""})
        merged = self._normalize_life_plan_payload(merged, today_date=today_date, session_id=session_id)
        merged = await self._render_life_plan_texture(
            session_id,
            key,
            merged,
            today_date=today_date,
            fail_fast=True,
        )
        saved = self._save_life_plan_payload(session_id, key, merged)
        return {"status": result.get("status", "updated"), "result": result, "life_plan": saved, "level": level}

    def upsert_life_plan_event(
        self,
        session_id: str,
        event_id: str,
        data: dict[str, Any],
        *,
        character_key: str | None = None,
    ) -> dict[str, Any]:
        key = self._life_plan_character_key(session_id) if character_key is None else (character_key or "")
        today_date = self._life_today_date(session_id)
        row = self._load_life_plan_row(session_id, key)
        if not row:
            raise KeyError("life plan not found")
        plan = self._normalize_life_plan_payload(row.get("payload") or {}, today_date=today_date, session_id=session_id)
        today = plan.setdefault("today", {"date": today_date, "events": [], "texture": ""})
        today["date"] = today_date
        events = today.setdefault("events", [])
        event_id = str(event_id or "").strip()
        index = next((idx for idx, item in enumerate(events) if str(item.get("id") or "") == event_id), -1)
        if index < 0:
            raise KeyError("event not found")
        payload = dict(events[index])
        payload.update(data)
        payload["id"] = event_id
        normalized = self._normalize_life_event(
            payload,
            today_date=today_date,
            existing=[item for idx, item in enumerate(events) if idx != index],
        )
        if not normalized:
            raise ValueError("event text is required")
        events[index] = normalized
        return self._save_life_plan_payload(session_id, key, plan)

    def upsert_life_plan_goal(
        self,
        session_id: str,
        kind: str,
        data: dict[str, Any],
        *,
        character_key: str | None = None,
    ) -> dict[str, Any]:
        key = self._life_plan_character_key(session_id) if character_key is None else (character_key or "")
        today_date = self._life_today_date(session_id)
        row = self._load_life_plan_row(session_id, key)
        plan = self._normalize_life_plan_payload(row.get("payload") if row else {}, today_date=today_date, session_id=session_id)
        kind = str(kind or "").strip().lower()
        if kind in {"long", "long_goal", "long_goals", "长期", "长期线"}:
            bucket_key = "long_goals"
            prefix = "l"
        elif kind in {"mid", "mid_goal", "mid_goals", "中期", "中期线", "短期", "短期线"}:
            bucket_key = "mid_goals"
            prefix = "m"
        else:
            raise ValueError("kind must be long or mid")
        bucket = plan.setdefault(bucket_key, [])
        goal_id = str(data.get("id") or "").strip()
        existing_idx = next((idx for idx, item in enumerate(bucket) if str(item.get("id") or "") == goal_id), -1) if goal_id else -1
        if not goal_id:
            goal_id = self._life_next_id(bucket, prefix)
        payload = dict(bucket[existing_idx]) if existing_idx >= 0 else {}
        payload.update(data)
        payload["id"] = goal_id
        payload.setdefault("status", "active")
        payload.setdefault("created_date", today_date)
        payload["updated_date"] = today_date
        if prefix == "m":
            active_long_ids = [item.get("id") for item in plan.get("long_goals") or [] if item.get("status") == "active"]
            if payload.get("parent_id") not in active_long_ids:
                payload["parent_id"] = active_long_ids[0] if active_long_ids else ""
            if not payload["parent_id"]:
                raise ValueError("mid goal requires an active long goal")
        normalized = self._normalize_life_goal(payload, prefix=prefix, today_date=today_date,
                                               existing=[g for idx, g in enumerate(bucket) if idx != existing_idx])
        if not normalized:
            raise ValueError("goal text is required")
        limit = self._life_plan_limits(session_id)["long" if prefix == "l" else "mid"]
        other_active = self._life_active_count([g for idx, g in enumerate(bucket) if idx != existing_idx])
        if normalized["status"] == "active" and other_active >= limit:
            raise ValueError("goal limit reached")
        if existing_idx >= 0:
            old = bucket[existing_idx]
            normalized["created_date"] = str(old.get("created_date") or normalized.get("created_date") or today_date)
            bucket[existing_idx] = normalized
        else:
            bucket.append(normalized)
        saved = self._save_life_plan_payload(session_id, key, plan)
        return saved

    def delete_life_plan_goal(
        self,
        session_id: str,
        kind: str,
        goal_id: str,
        *,
        character_key: str | None = None,
    ) -> dict[str, Any]:
        key = self._life_plan_character_key(session_id) if character_key is None else (character_key or "")
        today_date = self._life_today_date(session_id)
        row = self._load_life_plan_row(session_id, key)
        plan = self._normalize_life_plan_payload(row.get("payload") if row else {}, today_date=today_date, session_id=session_id)
        kind = str(kind or "").strip().lower()
        goal_id = str(goal_id or "").strip()
        if not goal_id:
            raise ValueError("goal id is required")
        if kind in {"long", "long_goal", "long_goals", "长期", "长期线"}:
            before = len(plan.get("long_goals") or [])
            plan["long_goals"] = [item for item in plan.get("long_goals") or [] if str(item.get("id") or "") != goal_id]
            deleted = len(plan["long_goals"]) != before
            removed_mid_ids = {
                str(item.get("id") or "")
                for item in plan.get("mid_goals") or []
                if str(item.get("parent_id") or "") == goal_id
            }
            if removed_mid_ids:
                plan["mid_goals"] = [item for item in plan.get("mid_goals") or [] if str(item.get("id") or "") not in removed_mid_ids]
                today = plan.get("today") or {}
                today["events"] = [
                    event for event in today.get("events") or []
                    if str(event.get("related_mid_id") or "") not in removed_mid_ids
                ]
        elif kind in {"mid", "mid_goal", "mid_goals", "中期", "中期线", "短期", "短期线"}:
            before = len(plan.get("mid_goals") or [])
            plan["mid_goals"] = [item for item in plan.get("mid_goals") or [] if str(item.get("id") or "") != goal_id]
            deleted = len(plan["mid_goals"]) != before
            today = plan.get("today") or {}
            for event in today.get("events") or []:
                if str(event.get("related_mid_id") or "") == goal_id:
                    event["related_mid_id"] = None
        else:
            raise ValueError("kind must be long or mid")
        if not deleted:
            raise KeyError("goal not found")
        return self._save_life_plan_payload(session_id, key, plan)

    def format_life_plan_summary(self, row_or_payload: Any, *, limit: int = 6) -> str:
        payload = row_or_payload.get("payload") if isinstance(row_or_payload, dict) and isinstance(row_or_payload.get("payload"), dict) else row_or_payload
        plan = self._normalize_life_plan_payload(payload if isinstance(payload, dict) else {})
        lines: list[str] = []
        longs = [item for item in plan.get("long_goals") or [] if item.get("status") == "active"][:limit]
        mids = [item for item in plan.get("mid_goals") or [] if item.get("status") == "active"][:limit]
        if longs:
            lines.append("长期线：")
            for item in longs:
                dimension = str(item.get("dimension") or "").strip()
                prefix = f"[{dimension}] " if dimension else ""
                lines.append(f"- {prefix}{item.get('text')}")
        if mids:
            long_by_id = {str(item.get("id") or ""): item for item in plan.get("long_goals") or [] if isinstance(item, dict)}
            lines.append("中期线：")
            for item in mids:
                parent = long_by_id.get(str(item.get("parent_id") or "")) or {}
                parent_dimension = str(parent.get("dimension") or "").strip()
                suffix = f"（承接{parent_dimension}）" if parent_dimension else ""
                lines.append(f"- {item.get('text')}{suffix}")
        return "\n".join(lines)

    def queue_life_plan_refresh_if_needed(self, session_id: str, *, reason: str = "lazy-chat") -> bool:
        if not self._life_plan_enabled(session_id):
            return False
        today_date = self._life_today_date(session_id)
        row = self._load_life_plan_row(session_id)
        if row and (row.get("payload", {}).get("today") or {}).get("date") == today_date:
            return False
        tasks = getattr(self, "_life_plan_tasks", None)
        if not isinstance(tasks, dict):
            tasks = {}
            self._life_plan_tasks = tasks
        task = tasks.get(session_id)
        if task and not task.done():
            return False

        async def runner():
            try:
                await self.ensure_life_plan_for_today(session_id, force=False, reason=reason)
            except Exception as exc:
                self._ulog(session_id, "ERROR", f"LIFE_PLAN_LAZY_FAILED error={exc}")

        character_key = self._context_character_key(session_id)
        task = self._spawn_background(
            runner(),
            name=f"life-plan:{session_id}:{character_key}",
            session_id=session_id,
            character_key=character_key,
            scope="life-plan",
        )
        self._bind_background_task_slot(tasks, session_id, task)
        return True

    def _life_plan_chat_context(self, session_id: str, *, now: datetime | None = None) -> str:
        if not self._life_plan_enabled(session_id):
            return ""
        row = self._load_life_plan_row(session_id)
        if not row:
            return ""
        plan = row.get("payload") or {}
        today = plan.get("today") or {}
        if today.get("date") != self._life_today_date(session_id, now):
            return ""
        texture = str(today.get("texture") or "").strip()
        if not texture or self._life_text_has_purpose_words(texture):
            return ""
        # 只注入当前时段那一条：给模型四个时段的底色，上午的对话里它也会去用"夜里"那句。
        current = now or self._session_now(session_id)
        period = self._life_time_hint_for_dt(current)
        slots = today.get("texture_slots") if isinstance(today.get("texture_slots"), dict) else {}
        line = str(slots.get(period) or "").strip()
        if not line:
            line = next((part.strip() for part in texture.splitlines() if part.strip()), texture)
        if not line or self._life_text_has_purpose_words(line):
            return ""
        return (
            "生活底色（角色今天的一个小状态；不是日程或剧本，不要主动汇报，只在用户问起或情境自然触及时带一句。"
            "用户当前的话题永远优先）:\n"
            f"{line}"
        )

    def _life_plan_event_for_now(self, session_id: str, *, now: datetime | None = None) -> dict[str, Any] | None:
        row = self._load_life_plan_row(session_id)
        if not row:
            return None
        plan = row.get("payload") or {}
        today = plan.get("today") or {}
        current = now or self._session_now(session_id)
        if today.get("date") != self._life_today_date(session_id, current):
            return None
        hint = self._life_time_hint_for_dt(current)
        events = [item for item in today.get("events") or [] if isinstance(item, dict) and item.get("status") == "planned"]
        for event in events:
            if event.get("time_hint") == hint:
                return event
        return events[0] if events else None

    def _life_plan_push_context(self, session_id: str, *, now: datetime | None = None) -> str:
        if not self._life_plan_enabled(session_id):
            return ""
        row = self._load_life_plan_row(session_id)
        if not row:
            return ""
        plan = row.get("payload") or {}
        today = plan.get("today") or {}
        current = now or self._session_now(session_id)
        if today.get("date") != self._life_today_date(session_id, current):
            return ""
        hint = self._life_time_hint_for_dt(current)
        from .photo_sharing import blocked_objects, text_hits_blocked
        blocked = blocked_objects(self._get_session_state(session_id))
        planned = [
            item for item in today.get("events") or []
            if isinstance(item, dict) and item.get("status") == "planned"
            and not text_hits_blocked(str(item.get("text") or ""), blocked)
        ]
        candidates = [item for item in planned if item.get("time_hint") == hint] or planned
        texture = str(today.get("texture") or "").strip()
        if texture and text_hits_blocked(texture, blocked):
            texture = ""
        if not candidates and (not texture or self._life_text_has_purpose_words(texture)):
            return ""
        nsfw_mode = self._nsfw_mode_enabled(session_id)
        lines = [
            "今日成人剧情候选（来自角色生活线；选择一个具体 explicit 场景，保留 source_ref）:"
            if nsfw_mode else "今日生活片段候选（来自角色生活线；参考，不是硬日程或安排播报）:",
        ]
        if texture and not self._life_text_has_purpose_words(texture):
            lines.append(f"- 今日底色: {texture}")
        for idx, event in enumerate(candidates, 1):
            side = str(event.get("side_note") or "").strip() or self._fallback_life_event_side(event)
            if self._life_text_has_purpose_words(side):
                side = ""
            event_text = str(event.get("text") or "").strip()
            place_key = str(event.get("place_key") or "").strip()
            place_label = PLACE_TYPES.get(place_key, {}).get("label", place_key) if place_key else ""
            time_hint = str(event.get("time_hint") or "").strip()
            parts = []
            parts.append("source_ref=" + self._life_photo_source_ref(session_id, today.get("date", ""), event.get("continuity_id") or event.get("id", "")))
            if time_hint or place_label:
                parts.append(f"{time_hint or '当前'} @ {place_label or '未指定'}")
            if event_text:
                parts.append(event_text)
            if side:
                parts.append(f"侧面状态: {side}")
            if parts:
                lines.append(f"- 候选{idx}: " + "；".join(parts))
        if nsfw_mode:
            lines.append(
                "处理规则: 这些片段是本次可选的成人剧情安排，不是已发生事实。选择一个与当前时段和地点自洽的候选，"
                "推进成 explicit 图片和露骨配文；不要改写成普通日常分享，不要逐条播报。"
            )
        else:
            lines.append(
                "处理规则: 这些片段只是计划，不是已发生事实。推送选一个具体可见对象，保留 source_ref；没有真正新结果就不重讲。"
                "或按当前动线/天气自然发散；不要逐条播报，不要写成进度汇报。"
            )
        return "\n".join(lines)

    def _close_life_events_for_topic(self, session_id: str, needle: str) -> int:
        """用户说某件事结束了（吃完了/别再提），当天还没发生的相关事件直接跳过，不等下一次 dream。"""
        from .photo_sharing import object_in_text
        if not needle or not self._life_plan_enabled(session_id):
            return 0
        row = self._load_life_plan_row(session_id)
        if not row:
            return 0
        payload = copy.deepcopy(row.get("payload") or {})
        today = payload.get("today") or {}
        closed = 0
        for event in today.get("events") or []:
            if not isinstance(event, dict) or event.get("status") != "planned":
                continue
            if object_in_text(needle, " ".join(str(event.get(k) or "") for k in ("text", "side_note"))):
                event["status"] = "skipped"
                closed += 1
        slots = today.get("texture_slots") if isinstance(today.get("texture_slots"), dict) else {}
        for period, line in list(slots.items()):
            if object_in_text(needle, str(line or "")):
                slots.pop(period, None)
                closed += 1
        if closed:
            self._save_life_plan_payload(session_id, self._life_plan_character_key(session_id), payload)
        return closed

    def _life_photo_source_ref(self, session_id: str, date: str, event_id: str) -> str:
        if str(event_id).startswith("le_"):
            return f"life:{self._life_plan_character_key(session_id)}:{event_id}"
        return f"life:{self._life_plan_character_key(session_id)}:{date}:{event_id}"

    def _validate_life_photo_source(self, session_id: str, plan: dict[str, Any]) -> dict[str, Any]:
        """来源绑定当前角色的跨日事项；结果版本只使用事项结果和相关用户证据。"""
        from .photo_sharing import normalize_photo_brief, recent_photo_entries, same_photo_topic
        result = copy.deepcopy(plan)
        brief = normalize_photo_brief(plan)
        row = self._load_life_plan_row(session_id) or {}
        today = (row.get("payload") or {}).get("today") or {}
        sources = {}
        for event in today.get("events", []):
            if not isinstance(event, dict) or not event.get("id"):
                continue
            for key in (event["id"], event.get("continuity_id")):
                if key:
                    sources[self._life_photo_source_ref(session_id, today.get("date", ""), key)] = event
        source = sources.get(brief["source_ref"])
        # 兼容规划器漏回 source_ref：只对明确同题或中文主体唯一匹配的候选补来源。
        if not source and not brief["source_ref"]:
            subject = brief.get("main_subject") or ""
            matches = [e for e in today.get("events", [])
                       if same_photo_topic(brief["topic_key"], e.get("text", ""))
                       or (len(subject) >= 2 and subject in e.get("text", ""))]
            if len(matches) == 1:
                source = matches[0]
        brief["source_version"] = ""
        brief["source_event_text"] = ""
        brief["source_mid_id"] = ""
        if source and today.get("date") == self._life_today_date(session_id):
            state = self._get_session_state(session_id)
            brief["source_ref"] = self._life_photo_source_ref(session_id, today["date"], source["continuity_id"])
            brief["source_event_text"] = _compact_text(source.get("text"), 120)
            brief["source_mid_id"] = str(source.get("related_mid_id") or "")
            feedback_ids = sorted({str(f["user_message_id"])
                for p in recent_photo_entries(state)
                if (p.get("photo_brief") or {}).get("source_ref") == brief["source_ref"]
                for f in p.get("user_feedback", [])
                if f.get("user_message_id") and re.search(r"改|换|试|用|别|不要|完成|做完|已经|放弃", str(f.get("text") or ""))})
            evidence = {"ref": brief["source_ref"], "result_revision": source.get("result_revision", 0), "feedback": feedback_ids}
            brief["source_version"] = hashlib.sha256(json.dumps(evidence, sort_keys=True, ensure_ascii=False).encode()).hexdigest()[:16]
        else:
            brief["source_ref"] = ""
        result["photo_brief"] = brief
        return result

    def _format_life_plan_diary_context(self, session_id: str, character_key: str, diary_date: str) -> str:
        row = self._load_life_plan_row(session_id, character_key)
        if not row:
            return ""
        plan = row.get("payload") or {}
        today = plan.get("today") or {}
        if today.get("date") != diary_date:
            return ""
        event_lines = []
        for event in today.get("events") or []:
            place = PLACE_TYPES.get(event.get("place_key") or "", {}).get("label", event.get("place_key") or "")
            related = "related" if event.get("related_mid_id") else "life"
            event_lines.append(
                f"- {event.get('time_hint')}: {event.get('text')} @ {place} status={event.get('status')} kind={related}"
            )
        if not event_lines and not today.get("texture"):
            return ""
        return (
            "Life plan for this diary date (private structured background; use only if supported by dialogue/diary evidence, do not invent completion):\n"
            f"Texture: {today.get('texture') or 'none'}\n"
            f"Events:\n{chr(10).join(event_lines) or 'none'}"
        )

    def life_plan_snapshot(self, session_id: str, character_key: str) -> dict[str, Any] | None:
        row = self._load_life_plan_row(session_id, character_key)
        if not row:
            return None
        return copy.deepcopy(row)
