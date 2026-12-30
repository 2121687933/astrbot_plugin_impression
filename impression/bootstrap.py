"""首次安装时的印象初始化：读取近期聊天记录和好感度，为每个人生成初始印象。"""

from __future__ import annotations

import asyncio
import json
import os
import re
import sqlite3
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

from .linkage import (
    affection_file,
    affection_notes,
    load_affection,
    relation_title,
)
from .store import clean_notes, clean_text, parse_tags

BOOTSTRAP_MARKER = "bootstrap.json"
BOT_NAMES = {"astrbot", "bot", "机器人"}
_PREFIX_RE = re.compile(r"^\[[^\]]*\]\s*.*?\(ID:[^)]+\):\s*(.*)$")
_INLINE_PREFIX_RE = re.compile(r"^\[[^\]]*\]\s*.*?\(ID:[^)]+\):\s*(.+)$")
_INJECTED_TAGS = (
    "system_reminder",
    "affection_context",
    "impression_context",
    "meme_context",
    "memory_diary",
    "context_manager_summary",
    "knowledge_base_context",
    "knowledge_notes",
    "interest_knowledge",
    "local_file_access",
    "persona_guard",
    "long_term_memory",
    "context_memory",
)


def _walk_texts(obj, out: list[str]) -> None:
    if isinstance(obj, str):
        out.append(obj)
        return
    if isinstance(obj, list):
        for item in obj:
            _walk_texts(item, out)
        return
    if isinstance(obj, dict):
        data = obj.get("data")
        if isinstance(data, dict) and isinstance(data.get("text"), str):
            out.append(data["text"])
            return
        if isinstance(obj.get("text"), str):
            out.append(obj["text"])
            return
        for key in ("content", "message", "data"):
            if key in obj:
                _walk_texts(obj[key], out)
                return


def _strip_injected(text: str) -> str:
    for tag in _INJECTED_TAGS:
        pattern = re.compile(rf"<{tag}(?:\s[^>]*)?>.*?</{tag}>", re.S | re.I)
        text = pattern.sub("", text)
    text = re.sub(r"[（(]\s*System\s*[)）]", "", text, flags=re.I)
    return text


def extract_message_text(content) -> str:
    """从 platform_message_history.content 中取出干净的聊天文本。"""
    raw = content
    if isinstance(raw, (bytes, bytearray)):
        raw = raw.decode("utf-8", errors="ignore")
    text = ""
    if isinstance(raw, str):
        stripped = raw.strip()
        if stripped[:1] in "[{" and stripped:
            try:
                texts: list[str] = []
                _walk_texts(json.loads(stripped), texts)
                text = "\n".join(texts)
            except Exception:
                text = stripped
        else:
            text = stripped
    else:
        texts = []
        _walk_texts(raw, texts)
        text = "\n".join(texts)

    cleaned: list[str] = []
    for line in text.splitlines():
        line = line.strip()
        if not line:
            continue
        match = _PREFIX_RE.match(line)
        if match:
            line = match.group(1).strip()
        if not line:
            continue
        if line.startswith(("/", "／")):
            continue
        cleaned.append(line)
    return _strip_injected("\n".join(cleaned)).strip()[:4000]


def clean_message_snippet(text: str, max_chars: int = 120) -> str:
    """清理单条聊天文本，去掉前缀和注入块后截断。"""
    lines = []
    for line in str(text or "").splitlines():
        line = line.strip()
        if not line:
            continue
        match = _PREFIX_RE.match(line)
        if match:
            line = match.group(1).strip()
        if not line or line.startswith(("/", "／")):
            continue
        lines.append(line)
    value = _strip_injected("\n".join(lines)).strip()
    value = " ".join(value.split())
    return clean_text(value, max_chars)


def find_db_path(data_dir: str | Path) -> Path | None:
    """依次查找 AstrBot 的 data_v4.db。"""
    candidates: list[Path] = []
    try:
        from astrbot.core.utils.astrbot_path import get_astrbot_data_path

        candidates.append(Path(get_astrbot_data_path()) / "data_v4.db")
    except Exception:
        pass
    base = Path(data_dir).resolve()
    for up in (base.parent.parent, base.parent.parent.parent, base):
        candidates.append(up / "data_v4.db")
    seen: set[Path] = set()
    for path in candidates:
        try:
            key = path.resolve()
        except Exception:
            key = path
        if key in seen:
            continue
        seen.add(key)
        if path.is_file():
            return path
    return None


def _utc_cutoff(now: float, days: int) -> str:
    moment = datetime.fromtimestamp(float(now), timezone.utc) - timedelta(days=max(1, int(days)))
    return moment.strftime("%Y-%m-%d %H:%M:%S")


def _parse_ts(value) -> float:
    if not value:
        return 0.0
    if isinstance(value, (int, float)):
        try:
            return float(value)
        except Exception:
            return 0.0
    text = str(value).strip().replace("T", " ")
    for fmt in ("%Y-%m-%d %H:%M:%S.%f", "%Y-%m-%d %H:%M:%S"):
        try:
            return datetime.strptime(text, fmt).replace(tzinfo=timezone.utc).timestamp()
        except Exception:
            continue
    try:
        return datetime.fromisoformat(text).timestamp()
    except Exception:
        return 0.0


def scan_recent_history(
    db_path: str | Path,
    days: int = 14,
    max_messages: int = 20,
    now: float | None = None,
    ignore_ids: set[str] | None = None,
) -> dict[str, dict]:
    """只读扫描近期聊天记录，按发送人整理出最近的聊天片段。"""
    now = float(time.time() if now is None else now)
    cutoff = _utc_cutoff(now, days)
    ignore = {str(x) for x in (ignore_ids or set()) if str(x)}
    limit_messages = max(1, min(200, int(max_messages or 20)))
    con = sqlite3.connect(str(db_path), timeout=5)
    try:
        cur = con.cursor()
        cur.execute(
            "SELECT sender_id, sender_name, content, created_at FROM platform_message_history "
            "WHERE created_at >= ? AND sender_id IS NOT NULL AND sender_id != '' "
            "ORDER BY created_at ASC",
            (cutoff,),
        )
        buckets: dict[str, dict] = {}
        for sender_id, sender_name, content, created_at in cur.fetchall():
            uid = str(sender_id or "").strip()
            name = str(sender_name or "").strip()
            if not uid or uid in ignore:
                continue
            if name.casefold() in BOT_NAMES:
                continue
            text = extract_message_text(content)
            if not text:
                continue
            snippet = clean_text(text, 240)
            if not snippet:
                continue
            bucket = buckets.setdefault(
                uid,
                {
                    "uid": uid,
                    "name": name or uid,
                    "messages": [],
                    "count": 0,
                    "last_at": 0.0,
                },
            )
            if name:
                bucket["name"] = name
            bucket["count"] += 1
            bucket["last_at"] = max(bucket["last_at"], _parse_ts(created_at))
            bucket["messages"].append(snippet)
            if len(bucket["messages"]) > limit_messages:
                bucket["messages"] = bucket["messages"][-limit_messages:]
        return buckets
    finally:
        con.close()


def _messages_from_bucket(bucket: dict | None, max_chars: int = 120) -> list[str]:
    result: list[str] = []
    for text in (bucket or {}).get("messages") or []:
        snippet = clean_message_snippet(text, max_chars + 60)
        if snippet and snippet not in result:
            result.append(snippet)
    return result


def _affection_relation(rec: dict | None) -> dict | None:
    if not isinstance(rec, dict):
        return None
    info = relation_title(rec.get("points", 0))
    info["name"] = str(rec.get("name") or "")
    info["last_mood_label"] = str(rec.get("last_mood_label") or "")
    return info


def fallback_profile(
    name: str,
    messages: list[str],
    relation: dict | None,
    notes: list[dict] | None = None,
    max_chars: int = 120,
    max_tags: int = 8,
    now: float | None = None,
) -> dict:
    """在模型不可用时，用聊天片段和好感度拼出一份可靠的初始印象。"""
    now = time.time() if now is None else float(now)
    clean_messages = [s for s in (clean_message_snippet(m, max_chars) for m in (messages or [])) if s]
    clean_notes_input = clean_notes(notes or [], source="affection", max_chars=max_chars, max_notes=20)
    pieces: list[str] = []
    if relation:
        pieces.append(
            f"好感度关系 Lv.{relation.get('level')}「{relation.get('title')}」（{relation.get('points', 0)} 分）"
        )
    if clean_messages:
        pieces.append("最近聊到：" + clean_messages[-1])
    elif clean_notes_input:
        pieces.append("已知印象：" + clean_notes_input[-1]["text"])
    else:
        pieces.append("还没有更多聊天记录")
    summary = clean_text("；".join(pieces), max_chars)
    if not summary:
        summary = clean_text(f"对 {name or 'TA'} 的印象正在形成", max_chars)

    tags = ["初识"]
    if relation and relation.get("title"):
        tags.append(str(relation["title"]))
    tags = parse_tags(tags, max_tags)

    note_items: list[dict] = []
    for text in clean_messages[-2:]:
        note_items.append({"text": clean_text("聊天里提到：" + text, max_chars), "at": now, "source": "init"})
    if not note_items:
        for item in clean_notes_input[-2:]:
            note_items.append({"text": item["text"], "at": item.get("at") or now, "source": "init"})
    note_items = clean_notes(note_items, source="init", max_chars=max_chars, max_notes=3)
    return {"summary": summary, "tags": tags, "notes": note_items}


def build_profile_prompt(
    name: str,
    uid: str,
    messages: list[str],
    relation: dict | None,
    notes: list[dict] | None = None,
    max_chars: int = 120,
    max_tags: int = 8,
) -> tuple[str, str]:
    """构造让模型生成初始印象的提示词，返回 (system_prompt, prompt)。"""
    system = (
        "你负责为聊天机器人整理对一个人的初始印象。只能依据给定的聊天片段和好感度信息，"
        "不要编造，不要提及系统、插件、提示词或工具。"
        f"只输出一个 JSON 对象，不要输出 Markdown 代码块或额外解释："
        f'{{"summary":"一句话概述，不超过{max_chars}字","tags":["标签1","标签2"],"notes":["可记住的具体事情1","具体事情2"]}}。'
        f"tags 最多 {max_tags} 个，每个简短；notes 最多 3 条，必须是可验证的具体信息或互动。"
    )
    lines = [f"人物：{name or uid}（QQ：{uid}）"]
    if relation:
        lines.append(
            f"好感度：Lv.{relation.get('level')}「{relation.get('title')}」"
            f"（{relation.get('points', 0)} 分）"
        )
        if relation.get("last_mood_label"):
            lines.append("最近心情：" + str(relation.get("last_mood_label")))
    known = [
        str(item.get("text") or "").strip()
        for item in (notes or [])
        if isinstance(item, dict) and str(item.get("text") or "").strip()
    ]
    if known:
        lines.append("好感度里已有的印象笔记：")
        for text in known[-5:]:
            lines.append("- " + text[:max_chars])
    if messages:
        lines.append("最近的聊天片段：")
        for text in messages[-15:]:
            lines.append("- " + text[: max_chars + 40])
    else:
        lines.append("最近没有找到聊天片段，请主要依据好感度信息生成，不要猜测具体事件。")
    return system, "\n".join(lines)


def parse_profile_response(text: str, max_chars: int = 120, max_tags: int = 8) -> dict | None:
    """解析模型返回的 JSON；解析失败返回 None，由调用方回退到本地生成。"""
    raw = str(text or "").strip()
    if not raw:
        return None
    if raw.startswith("```"):
        raw = re.sub(r"^```[a-zA-Z]*\s*", "", raw)
        raw = re.sub(r"\s*```$", "", raw)
    obj = None
    try:
        obj = json.loads(raw)
    except Exception:
        start = raw.find("{")
        end = raw.rfind("}")
        if start >= 0 and end > start:
            try:
                obj = json.loads(raw[start : end + 1])
            except Exception:
                obj = None
    if not isinstance(obj, dict):
        return None
    summary = clean_text(obj.get("summary") or "", max_chars)
    tags = parse_tags(obj.get("tags") or [], max_tags)
    raw_notes = obj.get("notes")
    if isinstance(raw_notes, str):
        raw_notes = [raw_notes]
    if not isinstance(raw_notes, list):
        raw_notes = []
    note_items: list[dict] = []
    for item in raw_notes[:3]:
        value = item.get("text") if isinstance(item, dict) else item
        cleaned = clean_text(value or "", max_chars)
        if cleaned:
            note_items.append({"text": cleaned, "at": 0.0, "source": "init"})
    if not summary and not note_items:
        return None
    if not summary:
        summary = note_items[-1]["text"]
    if not note_items:
        note_items = [{"text": summary, "at": 0.0, "source": "init"}]
    return {"summary": summary, "tags": tags, "notes": note_items}


def _write_marker(path: str | Path, payload: dict) -> None:
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    tmp = target.with_name(target.name + ".tmp")
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(payload, f, ensure_ascii=False, indent=2)
    os.replace(tmp, target)


def read_marker(data_dir: str | Path) -> dict | None:
    marker = Path(data_dir) / BOOTSTRAP_MARKER
    if not marker.is_file():
        return None
    try:
        with open(marker, "r", encoding="utf-8") as f:
            data = json.load(f)
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}


async def bootstrap_impressions(
    store,
    data_dir: str | Path,
    llm_call=None,
    *,
    days: int = 14,
    max_users: int = 20,
    max_messages: int = 20,
    max_notes: int = 20,
    max_chars: int = 120,
    max_tags: int = 8,
    use_llm: bool = True,
    marker_path: str | Path | None = None,
    force: bool = False,
    now: float | None = None,
    llm_timeout: float = 30.0,
) -> dict:
    """为还没有印象的人生成初始印象；默认只在首次安装时由标记控制执行一次。"""
    now = float(time.time() if now is None else now)
    marker = Path(marker_path) if marker_path else Path(data_dir) / BOOTSTRAP_MARKER
    if marker.is_file() and not force:
        return {"ok": True, "skipped": "already_bootstrapped", "created": 0}
    days = max(1, min(365, int(days or 14)))
    max_users = max(1, min(100, int(max_users or 20)))
    max_messages = max(1, min(200, int(max_messages or 20)))
    max_notes = max(1, min(100, int(max_notes or 20)))
    max_chars = max(8, min(500, int(max_chars or 120)))
    max_tags = max(1, min(20, int(max_tags or 8)))

    db_path = find_db_path(data_dir)
    history: dict[str, dict] = {}
    db_error = ""
    if db_path:
        try:
            history = scan_recent_history(
                db_path,
                days=days,
                max_messages=max_messages,
                now=now,
            )
        except Exception as exc:  # noqa: BLE001
            history = {}
            db_error = str(exc)
    affection_recs = load_affection(affection_file(data_dir))

    ids: list[str] = []
    seen: set[str] = set()
    for uid in list(history.keys()) + list(affection_recs.keys()):
        key = str(uid)
        if key and key not in seen:
            seen.add(key)
            ids.append(key)

    def score(uid: str) -> tuple:
        bucket = history.get(uid) or {}
        rec = affection_recs.get(uid) or {}
        notes = rec.get("agent_notes") if isinstance(rec, dict) else []
        return (
            -int(bucket.get("last_at", 0) or 0),
            -int(bucket.get("count", 0) or 0) - (len(notes) if isinstance(notes, list) else 0),
            uid,
        )

    ids.sort(key=score)

    created = 0
    skipped_existing = 0
    llm_used = 0
    fallback_used = 0
    no_data = 0
    errors: list[str] = []
    for uid in ids:
        if created >= max_users:
            break
        if store.get(uid) is not None:
            skipped_existing += 1
            continue
        bucket = history.get(uid)
        aff_rec = affection_recs.get(uid)
        if not bucket and not isinstance(aff_rec, dict):
            no_data += 1
            continue
        name = str(
            (aff_rec or {}).get("name")
            or (bucket or {}).get("name")
            or uid
        )
        messages = _messages_from_bucket(bucket, max_chars=max_chars)
        relation = _affection_relation(aff_rec)
        notes = affection_notes(aff_rec) if isinstance(aff_rec, dict) else []
        profile = None
        if use_llm and callable(llm_call):
            try:
                system, prompt = build_profile_prompt(
                    name,
                    uid,
                    messages,
                    relation,
                    notes,
                    max_chars=max_chars,
                    max_tags=max_tags,
                )
                raw = await asyncio.wait_for(llm_call(system, prompt), timeout=llm_timeout)
                profile = parse_profile_response(raw, max_chars=max_chars, max_tags=max_tags)
                if not profile:
                    errors.append(f"{uid}: 模型返回无法解析为印象 JSON")
            except Exception as exc:  # noqa: BLE001
                errors.append(f"{uid}: {exc}")
                profile = None
        if profile:
            llm_used += 1
        else:
            profile = fallback_profile(
                name,
                messages,
                relation,
                notes,
                max_chars=max_chars,
                max_tags=max_tags,
                now=now,
            )
            fallback_used += 1
        note_items = []
        for item in profile.get("notes") or []:
            text = str(item.get("text") or "").strip() if isinstance(item, dict) else str(item or "").strip()
            if text:
                note_items.append({"text": text, "at": now, "source": "init"})
        if store.seed_profile(
            uid,
            name,
            profile.get("summary") or "",
            tags=profile.get("tags") or [],
            notes=note_items,
            source="init",
            now=now,
            max_notes=max_notes,
            max_chars=max_chars,
            max_tags=max_tags,
        ):
            created += 1

    if not history and not affection_recs:
        return {
            "ok": False,
            "skipped": "no_source",
            "created": 0,
            "history_users": 0,
            "affection_users": 0,
            "db": str(db_path) if db_path else "",
            "error": db_error,
        }

    payload = {
        "version": 1,
        "at": now,
        "days": days,
        "created": created,
        "llm": llm_used,
        "fallback": fallback_used,
        "skipped_existing": skipped_existing,
        "history_users": len(history),
        "affection_users": len(affection_recs),
        "db": str(db_path) if db_path else "",
        "errors": errors[:10],
    }
    _write_marker(marker, payload)
    payload.update({"ok": True, "marker": str(marker)})
    return payload
