"""印象存档：JSON 持久化，线程安全。"""

from __future__ import annotations

import copy
import json
import os
import re
import threading
import time
from pathlib import Path

STORE_VERSION = 1
MAX_TAG_LEN = 24
_SPLIT_RE = re.compile(r"[\s,，、;；|/]+")

_DEFAULTS = {
    "name": "",
    "summary": "",
    "tags": [],
    "notes": [],
    "created_at": 0.0,
    "updated_at": 0.0,
    "update_count": 0,
}


def clean_text(text, max_chars: int = 120) -> str:
    """压缩空白、去掉首尾空格，并按上限截断。"""
    value = " ".join(str(text or "").split()).strip()
    limit = int(max_chars or 0)
    if limit > 0 and len(value) > limit:
        value = value[:limit].rstrip()
    return value


def parse_tags(value, max_tags: int = 8) -> list[str]:
    """把字符串或列表整理成去重后的标签列表。"""
    raw = []
    if isinstance(value, str):
        raw = _SPLIT_RE.split(value)
    elif isinstance(value, (list, tuple, set)):
        for item in value:
            raw.extend(_SPLIT_RE.split(str(item or "")))
    elif value is not None:
        raw = _SPLIT_RE.split(str(value))

    limit = max(1, int(max_tags or 1))
    tags: list[str] = []
    seen: set[str] = set()
    for item in raw:
        tag = str(item or "").strip().lstrip("#＃").strip()
        if not tag:
            continue
        tag = tag[:MAX_TAG_LEN]
        key = tag.casefold()
        if key in seen:
            continue
        seen.add(key)
        tags.append(tag)
        if len(tags) >= limit:
            break
    return tags


def merge_tags(old, new, max_tags: int = 8) -> list[str]:
    combined = list(old or []) + list(new or [])
    return parse_tags(combined, max_tags)


def clean_notes(notes, source: str = "", max_chars: int = 120, max_notes: int = 20) -> list[dict]:
    """整理笔记列表：统一成 {text, at, source}，去掉空项和重复文本。"""
    cleaned: list[dict] = []
    seen: set[str] = set()
    for item in notes or []:
        if isinstance(item, dict):
            text = clean_text(item.get("text") or item.get("note") or "", max_chars)
            try:
                at = float(item.get("at", 0) or 0)
            except Exception:
                at = 0.0
            src = str(item.get("source") or source)
        else:
            text = clean_text(item, max_chars)
            at = 0.0
            src = source
        if not text:
            continue
        key = text.casefold()
        if key in seen:
            continue
        seen.add(key)
        cleaned.append({"text": text, "at": at, "source": src})
    limit = max(1, int(max_notes or 20))
    return cleaned[-limit:]


class ImpressionStore:
    """每个用户一份印象：概述、标签和最近记得的事。"""

    def __init__(self, path: str | Path):
        self.path = Path(path)
        self._lock = threading.RLock()
        self.users: dict[str, dict] = {}
        self._load()

    # ---------- 读写 ----------

    def _load(self) -> None:
        self.users = {}
        if not self.path.is_file():
            return
        try:
            with open(self.path, "r", encoding="utf-8") as f:
                data = json.load(f)
            users = data.get("users") if isinstance(data, dict) else None
            if isinstance(users, dict):
                self.users = {str(k): v for k, v in users.items() if isinstance(v, dict)}
        except Exception:
            self.users = {}

    def _save(self) -> None:
        with self._lock:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            tmp = self.path.with_name(self.path.name + ".tmp")
            payload = {"version": STORE_VERSION, "users": self.users}
            with open(tmp, "w", encoding="utf-8") as f:
                json.dump(payload, f, ensure_ascii=False, indent=2)
            os.replace(tmp, self.path)

    def _normalize(self, rec: dict) -> dict:
        for key, default in _DEFAULTS.items():
            if key not in rec:
                rec[key] = copy.deepcopy(default)
        if not isinstance(rec.get("tags"), list):
            rec["tags"] = []
        if not isinstance(rec.get("notes"), list):
            rec["notes"] = []
        rec["name"] = str(rec.get("name") or "")
        rec["summary"] = str(rec.get("summary") or "")
        rec["tags"] = [str(t).strip() for t in rec["tags"] if str(t).strip()]
        notes = []
        for item in rec["notes"]:
            if isinstance(item, dict) and item.get("text"):
                notes.append(
                    {
                        "text": str(item.get("text") or ""),
                        "at": float(item.get("at", 0) or 0),
                        "source": str(item.get("source") or ""),
                    }
                )
            elif isinstance(item, str) and item.strip():
                notes.append({"text": item.strip(), "at": 0.0, "source": ""})
        rec["notes"] = notes
        try:
            rec["created_at"] = float(rec.get("created_at", 0) or 0)
        except Exception:
            rec["created_at"] = 0.0
        try:
            rec["updated_at"] = float(rec.get("updated_at", 0) or 0)
        except Exception:
            rec["updated_at"] = 0.0
        try:
            rec["update_count"] = int(rec.get("update_count", 0) or 0)
        except Exception:
            rec["update_count"] = 0
        return rec

    def _ensure(self, uid: str, name: str, now: float) -> dict:
        key = str(uid)
        rec = self.users.get(key)
        if not isinstance(rec, dict):
            rec = copy.deepcopy(_DEFAULTS)
            rec["name"] = name or key
            rec["created_at"] = now
            rec["updated_at"] = now
            self.users[key] = rec
        else:
            self._normalize(rec)
            if name:
                rec["name"] = name
        if not rec.get("name"):
            rec["name"] = key
        return rec

    # ---------- 查询 ----------

    def get(self, uid: str) -> dict | None:
        with self._lock:
            rec = self.users.get(str(uid))
            if not isinstance(rec, dict):
                return None
            return copy.deepcopy(self._normalize(rec))

    def find_by_name(self, query: str) -> list[dict]:
        q = (query or "").strip().casefold()
        if not q:
            return []
        with self._lock:
            hits = []
            for uid, rec in self.users.items():
                if not isinstance(rec, dict):
                    continue
                name = str(rec.get("name") or uid)
                if q == str(uid).casefold() or q in name.casefold():
                    hits.append(
                        {
                            "uid": str(uid),
                            "name": name,
                            "updated_at": float(rec.get("updated_at", 0) or 0),
                        }
                    )
            hits.sort(key=lambda r: (-r["updated_at"], r["name"]))
            return hits

    def list(self, limit: int = 15) -> list[dict]:
        limit = max(1, min(100, int(limit or 15)))
        with self._lock:
            rows = []
            for uid, rec in self.users.items():
                if not isinstance(rec, dict):
                    continue
                rows.append(
                    {
                        "uid": str(uid),
                        "name": str(rec.get("name") or uid),
                        "summary": str(rec.get("summary") or ""),
                        "tags": list(rec.get("tags") or []),
                        "updated_at": float(rec.get("updated_at", 0) or 0),
                        "update_count": int(rec.get("update_count", 0) or 0),
                        "note_count": len(rec.get("notes") or []),
                    }
                )
            rows.sort(key=lambda r: (-r["updated_at"], r["name"]))
            return rows[:limit]

    def search(self, query: str, limit: int = 10) -> list[dict]:
        """按关键词搜索所有印象：匹配 QQ 号、昵称、概述、标签和笔记。"""
        q = (query or "").strip().casefold()
        if not q:
            return []
        limit = max(1, min(50, int(limit or 10)))
        with self._lock:
            rows = []
            for uid, rec in self.users.items():
                if not isinstance(rec, dict):
                    continue
                self._normalize(rec)
                name = str(rec.get("name") or uid)
                summary = str(rec.get("summary") or "")
                tags = [str(t) for t in rec.get("tags") or []]
                notes = list(rec.get("notes") or [])
                matches = []
                for item in notes:
                    text = str(item.get("text") or "").strip() if isinstance(item, dict) else str(item or "").strip()
                    if text and q in text.casefold() and text not in matches:
                        matches.append(text)
                score = 0
                if q == str(uid).casefold() or q == name.casefold():
                    score += 100
                elif q in name.casefold():
                    score += 60
                if any(q == tag.casefold() for tag in tags):
                    score += 50
                elif any(q in tag.casefold() for tag in tags):
                    score += 40
                if q in summary.casefold():
                    score += 30
                if matches:
                    score += 10 + min(20, len(matches) * 2)
                if score <= 0:
                    continue
                rows.append(
                    {
                        "uid": str(uid),
                        "name": name,
                        "summary": summary,
                        "tags": tags,
                        "updated_at": float(rec.get("updated_at", 0) or 0),
                        "note_count": len(notes),
                        "matches": matches[:3],
                        "score": score,
                    }
                )
            rows.sort(key=lambda r: (-r["score"], -r["updated_at"], r["name"]))
            return rows[:limit]

    def find_by_tag(self, tag: str, limit: int = 15) -> list[dict]:
        """按标签查人，标签比较忽略大小写和开头的 #。"""
        q = str(tag or "").strip().lstrip("#＃").strip().casefold()
        if not q:
            return []
        limit = max(1, min(100, int(limit or 15)))
        with self._lock:
            rows = []
            for uid, rec in self.users.items():
                if not isinstance(rec, dict):
                    continue
                self._normalize(rec)
                tags = [str(t) for t in rec.get("tags") or []]
                if not any(q == t.casefold() for t in tags):
                    continue
                rows.append(
                    {
                        "uid": str(uid),
                        "name": str(rec.get("name") or uid),
                        "summary": str(rec.get("summary") or ""),
                        "tags": tags,
                        "updated_at": float(rec.get("updated_at", 0) or 0),
                        "note_count": len(rec.get("notes") or []),
                    }
                )
            rows.sort(key=lambda r: (-r["updated_at"], r["name"]))
            return rows[:limit]

    def stats(self) -> dict:
        """统计印象档案：人数、笔记、标签、来源分布和最近更新时间。"""
        with self._lock:
            users = 0
            notes = 0
            tags: set[str] = set()
            sources: dict[str, int] = {}
            latest = 0.0
            for rec in self.users.values():
                if not isinstance(rec, dict):
                    continue
                self._normalize(rec)
                users += 1
                note_rows = list(rec.get("notes") or [])
                notes += len(note_rows)
                for tag in rec.get("tags") or []:
                    if str(tag).strip():
                        tags.add(str(tag).strip().casefold())
                for item in note_rows:
                    src = str(item.get("source") or "unknown") if isinstance(item, dict) else "unknown"
                    sources[src] = sources.get(src, 0) + 1
                latest = max(latest, float(rec.get("updated_at", 0) or 0))
            return {
                "users": users,
                "notes": notes,
                "tags": len(tags),
                "sources": sources,
                "latest_updated_at": latest,
            }

    def count(self) -> int:
        with self._lock:
            return len(self.users)

    # ---------- 写入 ----------

    def observe(
        self,
        uid: str,
        name: str,
        content: str,
        tags=None,
        source: str = "llm",
        now: float | None = None,
        max_notes: int = 20,
        max_chars: int = 120,
        max_tags: int = 8,
    ) -> dict:
        """记下一条新印象：更新概述、合并标签并追加到最近记录。"""
        text = clean_text(content, max_chars)
        if not text:
            raise ValueError("印象内容不能为空")
        now = time.time() if now is None else float(now)
        limit_notes = max(1, int(max_notes or 20))
        with self._lock:
            rec = self._ensure(str(uid), name, now)
            new_tags = parse_tags(tags, max_tags)
            rec["summary"] = text
            rec["tags"] = merge_tags(rec.get("tags") or [], new_tags, max_tags)
            notes = rec.setdefault("notes", [])
            if not notes or notes[-1].get("text") != text:
                notes.append({"text": text, "at": now, "source": str(source or "")})
            else:
                notes[-1]["at"] = now
                notes[-1]["source"] = str(source or notes[-1].get("source") or "")
            rec["notes"] = notes[-limit_notes:]
            rec["updated_at"] = now
            rec["update_count"] = int(rec.get("update_count", 0) or 0) + 1
            self._save()
            return copy.deepcopy(rec)

    def forget(self, uid: str) -> bool:
        with self._lock:
            key = str(uid)
            if key not in self.users:
                return False
            self.users.pop(key, None)
            self._save()
            return True

    def import_seed(
        self,
        uid: str,
        name: str,
        notes: list[dict],
        source: str = "affection",
        now: float | None = None,
        max_notes: int = 20,
        max_chars: int = 120,
        max_tags: int = 8,
    ) -> bool:
        """从其他插件导入一个人已有的印象；已存在则跳过。"""
        now = time.time() if now is None else float(now)
        cleaned = clean_notes(notes, source=source, max_chars=max_chars, max_notes=max_notes)
        if not cleaned:
            return False
        key = str(uid)
        with self._lock:
            if key in self.users:
                return False
            stamps = [item["at"] for item in cleaned if item["at"] > 0]
            created = min(stamps) if stamps else now
            updated = max(stamps) if stamps else now
            self.users[key] = {
                "name": name or key,
                "summary": cleaned[-1]["text"],
                "tags": parse_tags([], max_tags),
                "notes": cleaned,
                "created_at": created,
                "updated_at": updated,
                "update_count": len(cleaned),
            }
            self._save()
            return True

    def seed_profile(
        self,
        uid: str,
        name: str,
        summary: str,
        tags=None,
        notes: list | None = None,
        source: str = "init",
        now: float | None = None,
        max_notes: int = 20,
        max_chars: int = 120,
        max_tags: int = 8,
    ) -> bool:
        """为还没有印象的人写入一份初始档案（不覆盖已有记录）。"""
        now = time.time() if now is None else float(now)
        text = clean_text(summary, max_chars)
        key = str(uid)
        cleaned = clean_notes(notes or [], source=source, max_chars=max_chars, max_notes=max_notes)
        if not text and not cleaned:
            return False
        if not text:
            text = cleaned[-1]["text"]
        if not cleaned:
            cleaned = [{"text": text, "at": now, "source": str(source or "")}]
        with self._lock:
            if key in self.users:
                return False
            stamps = [item["at"] for item in cleaned if item["at"] > 0]
            created = min(stamps) if stamps else now
            updated = max(stamps) if stamps else now
            self.users[key] = {
                "name": name or key,
                "summary": text,
                "tags": parse_tags(tags, max_tags),
                "notes": cleaned,
                "created_at": created,
                "updated_at": updated,
                "update_count": len(cleaned),
            }
            self._save()
            return True

    def merge_from_affection(
        self,
        uid: str,
        name: str,
        notes: list[dict],
        source: str = "affection",
        now: float | None = None,
        max_notes: int = 20,
        max_chars: int = 120,
        max_tags: int = 8,
    ) -> int:
        """把好感度插件的新笔记合并进已有印象，返回新增的条数。"""
        now = time.time() if now is None else float(now)
        cleaned = clean_notes(notes, source=source, max_chars=max_chars, max_notes=max_notes)
        if not cleaned:
            return 0
        key = str(uid)
        with self._lock:
            if key not in self.users:
                if self.import_seed(
                    key,
                    name,
                    cleaned,
                    source=source,
                    now=now,
                    max_notes=max_notes,
                    max_chars=max_chars,
                    max_tags=max_tags,
                ):
                    return len(cleaned)
                return 0
            rec = self._ensure(key, name, now)
            existing = {str(item.get("text") or "").casefold() for item in rec.get("notes") or [] if isinstance(item, dict)}
            added = [item for item in cleaned if item["text"].casefold() not in existing]
            if not added:
                return 0
            rec["notes"] = list(rec.get("notes") or []) + added
            rec["notes"] = rec["notes"][-max(1, int(max_notes or 20)):]
            newest = max(added, key=lambda item: item.get("at") or 0)
            old_updated = float(rec.get("updated_at", 0) or 0)
            if newest.get("at", 0) >= old_updated or not rec.get("summary"):
                rec["summary"] = newest["text"]
            rec["updated_at"] = max(old_updated, float(newest.get("at", 0) or 0), now)
            rec["update_count"] = int(rec.get("update_count", 0) or 0) + len(added)
            self._save()
            return len(added)
