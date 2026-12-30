"""与好感度插件的数据联动（只读，不修改对方存档）。"""

from __future__ import annotations

import json
from pathlib import Path

AFFECTION_PLUGIN = "astrbot_plugin_affection"
AFFECTION_FILE = "affection.json"

# 与 astrbot_plugin_affection 的等级表保持一致，只用来在印象里标注关系。
POSITIVE_LEVELS = [
    (0, "陌生"),
    (15, "面熟"),
    (40, "朋友"),
    (80, "好友"),
    (130, "熟络"),
    (200, "亲近"),
    (300, "特别亲密"),
    (450, "心意相通"),
    (650, "命中注定"),
    (900, "此生唯一"),
    (1250, "灵魂伴侣"),
    (1700, "永恒羁绊"),
]
NEGATIVE_LEVELS = [
    (-1600, "不共戴天"),
    (-800, "憎恨"),
    (-400, "仇视"),
    (-150, "讨厌"),
    (-60, "冷淡"),
    (-15, "别扭"),
]


def affection_file(data_dir: str | Path) -> Path:
    """根据印象插件的数据目录找到好感度插件的存档。"""
    return Path(data_dir).parent / AFFECTION_PLUGIN / AFFECTION_FILE


def load_affection(path: str | Path) -> dict[str, dict]:
    """只读加载好感度存档；文件缺失或损坏时返回空字典。"""
    file_path = Path(path)
    if not file_path.is_file():
        return {}
    try:
        with open(file_path, "r", encoding="utf-8") as f:
            data = json.load(f)
        users = data.get("users") if isinstance(data, dict) else None
        if not isinstance(users, dict):
            return {}
        return {str(k): v for k, v in users.items() if isinstance(v, dict)}
    except Exception:
        return {}


def relation_title(points) -> dict:
    """按好感度分数算出等级和头衔（与好感度插件一致）。"""
    try:
        p = int(points or 0)
    except Exception:
        p = 0
    if p < 0:
        idx = 0
        for i, (floor, _title) in enumerate(NEGATIVE_LEVELS):
            if p >= floor:
                idx = i
            else:
                break
        floor, title = NEGATIVE_LEVELS[idx]
        level = -(len(NEGATIVE_LEVELS) - idx)
        return {"points": p, "level": level, "title": title}
    idx = 0
    for i, (floor, _title) in enumerate(POSITIVE_LEVELS):
        if p >= floor:
            idx = i
        else:
            break
    floor, title = POSITIVE_LEVELS[idx]
    return {"points": p, "level": idx + 1, "title": title}


def relation_for(data_dir: str | Path, uid: str) -> dict | None:
    """查询某个用户在好感度插件里的关系；联动关闭或没有记录时返回 None。"""
    users = load_affection(affection_file(data_dir))
    rec = users.get(str(uid))
    if not isinstance(rec, dict):
        return None
    info = relation_title(rec.get("points", 0))
    info["name"] = str(rec.get("name") or "")
    info["last_agent_reason"] = str(rec.get("last_agent_reason") or "")
    try:
        info["last_agent_delta"] = int(rec.get("last_agent_delta", 0) or 0)
    except Exception:
        info["last_agent_delta"] = 0
    info["last_mood_label"] = str(rec.get("last_mood_label") or "")
    try:
        info["last_mood_delta"] = int(rec.get("last_mood_delta", 0) or 0)
    except Exception:
        info["last_mood_delta"] = 0
    return info


def affection_notes(rec: dict) -> list[dict]:
    """把好感度存档里的 agent_notes / last_agent_reason 整理成印象笔记。"""
    result: list[dict] = []
    raw = rec.get("agent_notes")
    if isinstance(raw, list):
        for item in raw:
            if isinstance(item, dict):
                text = str(item.get("note") or item.get("text") or "").strip()
                at = float(item.get("at", 0) or 0)
            else:
                text = str(item or "").strip()
                at = 0.0
            if text:
                result.append({"text": text, "at": at, "source": "affection"})
    last = str(rec.get("last_agent_reason") or "").strip()
    if last and all(n["text"] != last for n in result):
        result.append(
            {
                "text": last,
                "at": float(rec.get("last_agent_at", 0) or 0),
                "source": "affection",
            }
        )
    return result


def seed_from_affection(
    store,
    data_dir: str | Path,
    max_notes: int = 20,
    max_chars: int = 120,
    max_tags: int = 8,
) -> dict:
    """把好感度插件里已有的印象笔记导入印象存档（只补缺失的人）。"""
    users = load_affection(affection_file(data_dir))
    imported = 0
    skipped = 0
    with_notes = 0
    for uid, rec in users.items():
        if not isinstance(rec, dict):
            continue
        notes = affection_notes(rec)
        if not notes:
            continue
        with_notes += 1
        name = str(rec.get("name") or uid)
        if store.import_seed(
            str(uid),
            name,
            notes,
            source="affection",
            max_notes=max_notes,
            max_chars=max_chars,
            max_tags=max_tags,
        ):
            imported += 1
        else:
            skipped += 1
    return {
        "ok": True,
        "users": len(users),
        "with_notes": with_notes,
        "imported": imported,
        "skipped": skipped,
    }


def merge_notes(existing, extra, max_notes: int = 20, max_chars: int = 120) -> list[dict]:
    """合并两组笔记并去重；保留最近 max_notes 条，不修改入参。"""
    result: list[dict] = []
    seen: set[str] = set()

    def add(item) -> None:
        if isinstance(item, dict):
            text = str(item.get("text") or item.get("note") or "").strip()
            try:
                at = float(item.get("at", 0) or 0)
            except Exception:
                at = 0.0
            source = str(item.get("source") or "affection")
        else:
            text = str(item or "").strip()
            at = 0.0
            source = "affection"
        if max_chars and len(text) > max_chars:
            text = text[:max_chars].rstrip()
        if not text:
            return
        key = text.casefold()
        if key in seen:
            return
        seen.add(key)
        result.append({"text": text, "at": at, "source": source})

    for item in existing or []:
        add(item)
    for item in extra or []:
        add(item)
    limit = max(1, int(max_notes or 20))
    return result[-limit:]


def sync_from_affection(
    store,
    data_dir: str | Path,
    max_notes: int = 20,
    max_chars: int = 120,
    max_tags: int = 8,
) -> dict:
    """补齐缺失用户，并把好感度插件的新笔记合并进已有印象。"""
    users = load_affection(affection_file(data_dir))
    imported = 0
    skipped = 0
    merged = 0
    merged_notes = 0
    with_notes = 0
    for uid, rec in users.items():
        if not isinstance(rec, dict):
            continue
        notes = affection_notes(rec)
        if not notes:
            continue
        with_notes += 1
        name = str(rec.get("name") or uid)
        if store.get(str(uid)) is None:
            if store.import_seed(
                str(uid),
                name,
                notes,
                source="affection",
                max_notes=max_notes,
                max_chars=max_chars,
                max_tags=max_tags,
            ):
                imported += 1
            else:
                skipped += 1
            continue
        added = store.merge_from_affection(
            str(uid),
            name,
            notes,
            source="affection",
            max_notes=max_notes,
            max_chars=max_chars,
            max_tags=max_tags,
        )
        if added:
            merged += 1
            merged_notes += added
        else:
            skipped += 1
    return {
        "ok": True,
        "users": len(users),
        "with_notes": with_notes,
        "imported": imported,
        "merged": merged,
        "merged_notes": merged_notes,
        "skipped": skipped,
    }


def merged_record(rec: dict | None, uid: str, data_dir: str | Path, max_notes: int = 20, max_chars: int = 120) -> dict | None:
    """读取时把好感度里的笔记实时并入印象（不落盘，不修改好感度存档）。"""
    users = load_affection(affection_file(data_dir))
    affection_rec = users.get(str(uid))
    if not isinstance(affection_rec, dict):
        return rec
    extra = affection_notes(affection_rec)
    if not extra:
        return rec
    if rec is None:
        notes = extra[-max(1, int(max_notes or 20)):]
        stamps = [item.get("at", 0) for item in notes if item.get("at", 0)]
        return {
            "name": str(affection_rec.get("name") or uid),
            "summary": notes[-1]["text"],
            "tags": [],
            "notes": notes,
            "created_at": min(stamps) if stamps else 0.0,
            "updated_at": max(stamps) if stamps else 0.0,
            "update_count": len(notes),
            "overlay": True,
        }
    merged = dict(rec)
    merged["notes"] = merge_notes(rec.get("notes") or [], extra, max_notes=max_notes, max_chars=max_chars)
    existing_texts = {str(item.get("text") or "").casefold() for item in rec.get("notes") or [] if isinstance(item, dict)}
    added = [item for item in extra if item["text"].casefold() not in existing_texts]
    if added:
        newest = max(added, key=lambda item: item.get("at") or 0)
        if float(newest.get("at", 0) or 0) >= float(rec.get("updated_at", 0) or 0) or not rec.get("summary"):
            merged["summary"] = newest["text"]
        merged["updated_at"] = max(float(rec.get("updated_at", 0) or 0), float(newest.get("at", 0) or 0))
    return merged
