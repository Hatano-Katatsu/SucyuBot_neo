"""离线统计聊天上下文与推送话题质量指标（改动前后各跑一次做对比）。

数据来源全部是现有日志，不需要人工打标：
  - data/logs/telegram_*.log 与 data/logs/chunks/telegram_*.log 的 USER / BOT / BOT_PHOTO /
    CACHE / USAGE / CHECKPOINT / PUSH / PUSH_METRICS 行（按内容去重）
  - data/logs/llm_debug.jsonl 与 data/logs/chunks/llm_debug.*.jsonl 里 tag=chat 的请求

聊天侧：
  1. 逐字历史量：紧跟用户消息的 CACHE 行的 hist 分布（中位数、hist<=2 占比）
  2. 聊天 prompt token 中位数与缓存命中率（USAGE 行）
  3. 回复长度分布、四段结构模板率、相邻 bot 输出 4-gram Jaccard
  4. 背景/对话字数比、历史中段 system 记录（chat 请求）
推送与话题：
  5. 单会话最高频物件占 bot 输出比例：去掉功能字的中文二字词在 >=3 天出现的最高占比，取各会话中位数
  6. 推送后 3 小时内用户回复率、连续第 3 条及以上未回复推送占比、日均带配文推送数
  7. dialogue 引导自引率：dialogue 引导与近 24 小时 bot 推送配文高度重合、却与用户发言无关的比例
  8. 推送跳过原因计数（conversation_active / unanswered_backoff / no_fresh_content）与折叠次数

用法：py -3 scripts/context_quality_metrics.py [--logs data/logs] [--since 2026-09-18] [--until 2026-09-30]
"""
from __future__ import annotations

import argparse
import datetime as dt
import glob
import io
import json
import os
import re
import statistics
from collections import Counter, defaultdict
from pathlib import Path

LINE_RE = re.compile(r"^(\d{4}-\d{2}-\d{2}) (\d\d:\d\d:\d\d) (\S+) ?(.*)$")
TEMPLATE_RE = re.compile(r"^（[^）]*）\s*「[^」]*」\s*（[^）]*）\s*「[^」]*」$")
FUNCTION_CHARS = set(
    "的了你我他她它是在不有就这那一个着吗呢吧啊么也都还要会说看好人来去上下里得地过没把被给让又再很太才只已"
    "嘛呀哦噢哈嗯唔喔啦咯边点些儿什怎样今天明昨时候回己"
)
SKIP_BOT_PREFIXES = ("未知命令", "ComfyUI", "WebUI", "回复生成失败")


def _ngrams(text: str, n: int = 4) -> set[str]:
    text = re.sub(r"\s+", "", text)
    return {text[i:i + n] for i in range(max(0, len(text) - n + 1))}


def _jaccard(a: set[str], b: set[str]) -> float:
    return len(a & b) / len(a | b) if a and b else 0.0


def _content_bigrams(text: str) -> set[str]:
    out: set[str] = set()
    for run in re.findall(r"[\u4e00-\u9fff]+", text):
        for i in range(len(run) - 1):
            gram = run[i:i + 2]
            if gram[0] not in FUNCTION_CHARS and gram[1] not in FUNCTION_CHARS:
                out.add(gram)
    return out


def _containment(small: set[str], big: set[str]) -> float:
    return len(small & big) / len(small) if small else 0.0


def load_events(log_dir: Path, since: str, until: str) -> dict[str, list[tuple[str, str, str]]]:
    files = sorted(glob.glob(str(log_dir / "telegram_*.log")) + glob.glob(str(log_dir / "chunks" / "telegram_*.log")))
    events: dict[str, list[tuple[str, str, str]]] = defaultdict(list)
    seen: set[tuple] = set()
    for path in files:
        if "TEST" in path or "987654321" in path:
            continue
        match = re.search(r"telegram_(\d+)", path)
        if not match:
            continue
        sid = match.group(1)
        with io.open(path, encoding="utf-8", errors="replace") as f:
            for line in f:
                m = LINE_RE.match(line.rstrip("\n"))
                if not m:
                    continue
                day, tm, kind, rest = m.groups()
                if not (since <= day <= until):
                    continue
                key = (sid, day, tm, kind, rest[:120])
                if key in seen:
                    continue
                seen.add(key)
                events[sid].append((f"{day} {tm}", kind, rest))
    for sid in events:
        events[sid].sort(key=lambda item: item[0])
    return events


def chat_metrics(events: dict[str, list[tuple[str, str, str]]]) -> dict:
    hist: list[int] = []
    prompt: list[int] = []
    hits: list[float] = []
    replies: list[str] = []
    ckpt = Counter()
    for items in events.values():
        prev_kind = ""
        for _ts, kind, rest in items:
            if kind == "CACHE" and prev_kind == "USER":
                m = re.search(r"hist=(\d+)", rest)
                if m:
                    hist.append(int(m.group(1)))
            elif kind == "USAGE":
                m = re.search(r"prompt=(\d+) completion=\d+ cached=(\d+)", rest)
                if m:
                    prompt.append(int(m.group(1)))
                    hits.append(int(m.group(2)) / max(1, int(m.group(1))))
            elif kind == "CHECKPOINT":
                ckpt["push_prep" if "push-prep" in rest else "normal"] += 1
            elif kind == "BOT":
                text = rest.replace(" ⏎ ", "\n").strip()
                if text and not text.startswith(SKIP_BOT_PREFIXES):
                    replies.append(text)
            if kind in ("USER", "CACHE", "BOT", "USAGE"):
                prev_kind = kind
    lengths = [len(re.sub(r"\s+", "", r)) for r in replies]
    adjacent = [_jaccard(_ngrams(a), _ngrams(b)) for a, b in zip(replies, replies[1:])]
    deciles = statistics.quantiles(lengths, n=10) if len(lengths) >= 10 else []
    return {
        "chat_turn_hist_median": statistics.median(hist) if hist else None,
        "chat_turn_hist_le2_ratio": round(sum(1 for h in hist if h <= 2) / len(hist), 3) if hist else None,
        "chat_prompt_tokens_median": statistics.median(prompt) if prompt else None,
        "chat_cache_hit_mean": round(statistics.mean(hits), 3) if hits else None,
        "replies": len(replies),
        "reply_len_p10_p50_p90": [round(deciles[0]), statistics.median(lengths), round(deciles[-1])] if deciles else None,
        "template_ratio": round(sum(1 for r in replies if TEMPLATE_RE.match(r.replace("\n", ""))) / len(replies), 3) if replies else None,
        "adjacent_reply_4gram_jaccard": round(statistics.mean(adjacent), 4) if adjacent else None,
        "checkpoints_push_prep": ckpt["push_prep"],
        "checkpoints_normal": ckpt["normal"],
    }


def topic_metrics(events: dict[str, list[tuple[str, str, str]]], since: str, until: str) -> dict:
    top_shares: list[float] = []
    top_motifs: dict[str, str] = {}
    pushes = replied = streak_3plus = 0
    dialogue_guides = self_sourced = 0
    skip_reasons = Counter()
    for sid, items in events.items():
        outputs: list[tuple[str, str]] = []
        user_times: list[dt.datetime] = []
        captions: list[tuple[dt.datetime, str]] = []
        users: list[tuple[dt.datetime, str]] = []
        for ts, kind, rest in items:
            when = dt.datetime.fromisoformat(ts)
            if kind == "USER":
                user_times.append(when)
                users.append((when, rest))
            elif kind == "BOT":
                text = rest.replace(" ⏎ ", "\n").strip()
                if text and not text.startswith(SKIP_BOT_PREFIXES):
                    outputs.append((ts[:10], text))
            elif kind == "BOT_PHOTO" and "caption=" in rest:
                caption = rest.split("caption=", 1)[1].strip()
                if caption:
                    outputs.append((ts[:10], caption))
                    captions.append((when, caption))
            elif kind == "PUSH_METRICS":
                try:
                    entry = json.loads(rest)
                except ValueError:
                    entry = {}
                if entry.get("outcome") == "skipped":
                    skip_reasons[str(entry.get("reason") or "unknown")] += 1
            elif kind == "PUSH" and rest.startswith("话题模式=dialogue"):
                for guide in re.findall(r"'guide': '([^']*)'", rest):
                    dialogue_guides += 1
                    grams = _content_bigrams(guide)
                    recent_caps = [c for t, c in captions if 0 <= (when - t).total_seconds() <= 86400]
                    recent_users = [u for t, u in users if 0 <= (when - t).total_seconds() <= 86400]
                    from_bot = any(_containment(grams, _content_bigrams(c)) >= 0.5 for c in recent_caps)
                    from_user = any(_containment(grams, _content_bigrams(u)) >= 0.3 for u in recent_users)
                    if from_bot and not from_user:
                        self_sourced += 1
        # 连续未回复与回复率只看带配文的推送
        streak = 0
        timeline = sorted([(t, "P") for t, _ in captions] + [(t, "U") for t in user_times])
        for when, kind in timeline:
            if kind == "U":
                streak = 0
                continue
            pushes += 1
            streak += 1
            if streak >= 3:
                streak_3plus += 1
            if any(when < u <= when + dt.timedelta(hours=3) for u in user_times):
                replied += 1
        if len(outputs) >= 20:
            df: Counter = Counter()
            days: dict[str, set[str]] = defaultdict(set)
            for day, text in outputs:
                for gram in _content_bigrams(text):
                    df[gram] += 1
                    days[gram].add(day)
            ranked = [(g, c) for g, c in df.most_common(40) if len(days[g]) >= 3]
            if ranked:
                top_shares.append(ranked[0][1] / len(outputs))
                top_motifs[sid] = f"{ranked[0][0]} {ranked[0][1] / len(outputs):.0%}"
    span_days = max(1, (dt.date.fromisoformat(min(until, dt.date.today().isoformat())) - dt.date.fromisoformat(since)).days + 1)
    return {
        "top_motif_share_median": round(statistics.median(top_shares), 3) if top_shares else None,
        "top_motif_by_session": top_motifs,
        "captioned_pushes": pushes,
        "captioned_pushes_per_day": round(pushes / span_days, 1),
        "push_reply_within_3h_ratio": round(replied / pushes, 3) if pushes else None,
        "push_3rd_plus_unanswered_ratio": round(streak_3plus / pushes, 3) if pushes else None,
        "dialogue_guides": dialogue_guides,
        "dialogue_guides_self_sourced_ratio": round(self_sourced / dialogue_guides, 3) if dialogue_guides else None,
        "push_skip_reasons": dict(skip_reasons),
    }


def chat_request_metrics(log_dir: Path, since: str, until: str) -> dict:
    files = sorted(
        glob.glob(str(log_dir / "chunks" / "llm_debug.*.jsonl")) + [str(log_dir / "llm_debug.jsonl")],
        key=lambda p: os.path.getmtime(p) if os.path.exists(p) else 0,
    )
    ratios: list[float] = []
    mid_counts: list[int] = []
    mid_chars: list[int] = []
    prompt_chars: list[int] = []
    for path in files:
        if not os.path.exists(path):
            continue
        with io.open(path, encoding="utf-8", errors="replace") as f:
            for line in f:
                try:
                    entry = json.loads(line)
                except ValueError:
                    continue
                if not isinstance(entry, dict) or entry.get("tag") != "chat":
                    continue
                if not (since <= str(entry.get("time") or "")[:10] <= until):
                    continue
                messages = (((entry.get("request") or {}).get("body") or {}).get("messages")) or []
                if not messages:
                    continue
                first_dialog = next((i for i, m in enumerate(messages) if m.get("role") in ("user", "assistant")), len(messages))
                sys_chars = dialog_chars = total = 0
                mid: list[int] = []
                for i, m in enumerate(messages):
                    content = m.get("content")
                    if not isinstance(content, str):
                        content = json.dumps(content, ensure_ascii=False)
                    total += len(content)
                    if m.get("role") == "system":
                        sys_chars += len(content)
                        if first_dialog < i < len(messages) - 2:
                            mid.append(len(content))
                    elif i < len(messages) - 1:
                        dialog_chars += len(content)
                prompt_chars.append(total)
                if dialog_chars:
                    ratios.append(sys_chars / dialog_chars)
                mid_counts.append(len(mid))
                mid_chars.extend(mid)
    return {
        "chat_requests": len(prompt_chars),
        "prompt_chars_median": statistics.median(prompt_chars) if prompt_chars else None,
        "background_to_dialog_ratio_median": round(statistics.median(ratios), 2) if ratios else None,
        "mid_history_system_per_request": round(statistics.mean(mid_counts), 2) if mid_counts else None,
        "mid_history_system_avg_chars": round(statistics.mean(mid_chars)) if mid_chars else None,
    }


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--logs", default="data/logs")
    parser.add_argument("--since", default="2000-01-01")
    parser.add_argument("--until", default="2999-12-31")
    args = parser.parse_args()
    log_dir = Path(args.logs)
    events = load_events(log_dir, args.since, args.until)
    report = {
        "range": f"{args.since}..{args.until}",
        "chat": chat_metrics(events),
        "topics_and_pushes": topic_metrics(events, args.since, args.until),
        "chat_requests": chat_request_metrics(log_dir, args.since, args.until),
    }
    print(json.dumps(report, ensure_ascii=False, indent=2, default=str))


if __name__ == "__main__":
    main()
