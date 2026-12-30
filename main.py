"""印象：记住对每个人的印象，可以单独用，也能和好感度插件联动。"""

from __future__ import annotations

import asyncio
import inspect
import json
import os
import re
import time
from pathlib import Path
from types import SimpleNamespace

from astrbot.api import logger
from astrbot.api.event import AstrMessageEvent, filter
from astrbot.api.star import Context, Star, register

from .impression.bootstrap import (
    BOOTSTRAP_MARKER,
    bootstrap_impressions,
    read_marker,
)
from .impression.linkage import (
    affection_file,
    load_affection,
    merged_record,
    relation_for,
    seed_from_affection,
    sync_from_affection,
)
from .impression.store import ImpressionStore

PLUGIN_NAME = "astrbot_plugin_impression"
PLUGIN_AUTHOR = "大肥鱼"
PLUGIN_DESC = "让机器人记住对每个人的印象：首次安装自动结合近期聊天与好感度生成初始印象，支持搜索、标签、统计与时间线，可联动好感度插件"
PLUGIN_VERSION = "2.0.0"


def _cmd_pattern(command: str, aliases: set[str]) -> re.Pattern[str]:
    """匹配带不带 / 的命令；只匹配命令本身或命令加空格参数，避免误伤普通聊天。"""
    words = sorted({command, *aliases}, key=len, reverse=True)
    joined = "|".join(re.escape(w) for w in words)
    return re.compile(rf"(?i)^/?\s*(?:{joined})(?:\s+(.*))?$")


VIEW_RE = _cmd_pattern("印象", {"impression", "看印象"})
ADD_RE = _cmd_pattern("记住印象", {"添加印象", "记印象", "impressionset"})
SET_RE = _cmd_pattern("设置印象", {"修改印象", "改印象", "印象设置"})
FORGET_RE = _cmd_pattern("忘掉印象", {"删除印象", "清除印象", "impressionforget"})
LIST_RE = _cmd_pattern("印象列表", {"所有印象", "印象榜", "impressionlist"})
SYNC_RE = _cmd_pattern("印象同步", {"同步印象", "impressionsync"})
SEARCH_RE = _cmd_pattern("找印象", {"印象搜索", "搜索印象", "impressionsearch"})
TIMELINE_RE = _cmd_pattern("印象时间线", {"印象记录", "印象回忆", "impressiontimeline"})
TAG_RE = _cmd_pattern("印象标签", {"标签印象", "印象标签查询", "impressiontag"})
STATS_RE = _cmd_pattern("印象统计", {"印象状态", "印象数据", "impressionstats"})
INIT_RE = _cmd_pattern("印象初始化", {"初始化印象", "生成印象", "impressioninit", "impressionbootstrap"})
HELP_RE = _cmd_pattern("印象帮助", {"印象说明", "impressionhelp"})


def _data_root(name: str):
    errors = []
    try:
        from astrbot.api.star import StarTools

        path = Path(StarTools.get_data_dir(name))
        path.mkdir(parents=True, exist_ok=True)
        return path
    except Exception as exc:
        errors.append(str(exc))
    try:
        from astrbot.core.utils.astrbot_path import get_astrbot_data_path

        path = Path(get_astrbot_data_path()) / "plugin_data" / name
        path.mkdir(parents=True, exist_ok=True)
        return path
    except Exception as exc:
        errors.append(str(exc))
    raise RuntimeError("无法获取 AstrBot 插件数据目录：" + "；".join(errors))


def _as_bool(value, default: bool = True) -> bool:
    if isinstance(value, bool):
        return value
    if isinstance(value, str):
        text = value.strip().lower()
        if text in {"1", "true", "yes", "on", "开"}:
            return True
        if text in {"0", "false", "no", "off", "关"}:
            return False
        return default
    if value is None:
        return default
    try:
        return bool(value)
    except Exception:
        return default


def _as_int(value, default: int, minimum: int = 0) -> int:
    try:
        number = int(value)
    except Exception:
        number = default
    return max(minimum, number)


def _split_inline_tags(raw: str) -> tuple[str, list[str]]:
    """把「内容 #标签」拆成正文和标签。"""
    words = []
    tags = []
    for word in str(raw or "").split():
        if word.startswith(("#", "＃")) and len(word) > 1:
            tags.append(word.lstrip("#＃"))
        else:
            words.append(word)
    return " ".join(words).strip(), tags


@register(PLUGIN_NAME, PLUGIN_AUTHOR, PLUGIN_DESC, PLUGIN_VERSION)
class ImpressionPlugin(Star):
    def __init__(self, context: Context, config: dict | None = None):
        super().__init__(context)
        self.config = config if isinstance(config, dict) else {}
        self.data_dir = _data_root(PLUGIN_NAME)
        self.store = ImpressionStore(self.data_dir / "impressions.json")
        self.link_marker = self.data_dir / "affection_link.json"
        self.bootstrap_marker = self.data_dir / BOOTSTRAP_MARKER
        self.bootstrap_result: dict | None = None
        self._bootstrap_task = None
        self._bootstrap_running = False
        self._bootstrap_needs_run = False
        cfg = self._settings()
        # 首次安装且启用自动初始印象时，先让 bootstrap 基于近期聊天+好感度生成档案，
        # 避免同步搬家把所有人先写成旧笔记摘要、导致自动初始化跳过他们。
        if (
            cfg.enabled
            and cfg.auto_bootstrap
            and not self.bootstrap_marker.is_file()
        ):
            self.seed_result = {"skipped": "deferred_for_bootstrap"}
            # 等 AstrBot 启动完成、模型提供商加载后再生成，避免拿到空提供商列表。
            self._bootstrap_needs_run = True
        else:
            self.seed_result = self._seed_from_affection_once()

    # ---------- 首次安装自动生成印象 ----------

    @filter.on_astrbot_loaded()
    async def on_astrbot_loaded(self) -> None:
        if not self._bootstrap_needs_run:
            return
        self._bootstrap_needs_run = False
        self._schedule_auto_bootstrap()

    def _schedule_auto_bootstrap(self) -> None:
        if self._bootstrap_task is not None and not self._bootstrap_task.done():
            return
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            self._bootstrap_needs_run = True
            return
        self._bootstrap_task = loop.create_task(self._auto_bootstrap())

    async def _auto_bootstrap(self) -> None:
        try:
            await self._run_bootstrap(force=False, trigger="auto")
        except Exception as exc:  # noqa: BLE001
            logger.warning("[印象] 首次自动生成印象失败（不影响正常使用）：%s", exc)
        finally:
            # 初始化完成后再从好感度补导还没被覆盖到的用户
            try:
                if self.seed_result.get("skipped") == "deferred_for_bootstrap":
                    self.seed_result = self._seed_from_affection_once()
            except Exception:
                pass

    async def _run_bootstrap(self, force: bool = False, trigger: str = "manual") -> dict:
        cfg = self._settings()
        if not cfg.enabled:
            return {"ok": False, "skipped": "disabled", "created": 0}
        if self._bootstrap_running:
            return {"ok": False, "skipped": "running", "created": 0}
        self._bootstrap_running = True
        try:
            use_llm = bool(
                cfg.bootstrap_use_llm
                and callable(getattr(self.context, "llm_generate", None))
            )
            result = await bootstrap_impressions(
                self.store,
                self.data_dir,
                self._llm_profile_call if use_llm else None,
                days=cfg.bootstrap_days,
                max_users=cfg.bootstrap_max_users,
                max_messages=cfg.bootstrap_max_messages,
                max_notes=cfg.max_notes,
                max_chars=cfg.max_chars,
                max_tags=cfg.max_tags,
                use_llm=use_llm,
                marker_path=self.bootstrap_marker,
                force=force,
            )
            self.bootstrap_result = result
            if result.get("skipped") != "already_bootstrapped":
                logger.info(
                    "[印象] 初始印象生成完成（%s）：新增 %s 人，模型生成 %s，本地回退 %s，"
                    "跳过已有 %s，来源用户：聊天 %s / 好感度 %s",
                    trigger,
                    result.get("created", 0),
                    result.get("llm", 0),
                    result.get("fallback", 0),
                    result.get("skipped_existing", 0),
                    result.get("history_users", 0),
                    result.get("affection_users", 0),
                )
            return result
        finally:
            self._bootstrap_running = False

    def _provider_id_of(self, provider) -> str:
        if provider is None:
            return ""
        if isinstance(provider, dict):
            return str(provider.get("id") or "")
        meta = getattr(provider, "meta", None)
        if callable(meta):
            try:
                meta = meta()
            except Exception as exc:
                logger.warning("[印象] 读取模型提供商信息失败：%s", exc)
                meta = None
        pid = getattr(meta, "id", "") if meta is not None else ""
        if not pid:
            pid = getattr(provider, "id", "")
        if not pid:
            conf = getattr(provider, "provider_config", None)
            if isinstance(conf, dict):
                pid = conf.get("id") or ""
        return str(pid or "")

    async def _bootstrap_provider_id(self):
        cfg = self._settings()
        if cfg.bootstrap_provider_id:
            return cfg.bootstrap_provider_id
        context = self.context
        for name in ("get_using_provider_async", "get_using_provider"):
            getter = getattr(context, name, None)
            if not callable(getter):
                continue
            try:
                provider = getter()
                if inspect.isawaitable(provider):
                    provider = await provider
                pid = self._provider_id_of(provider)
                if pid:
                    return pid
            except Exception as exc:
                logger.warning("[印象] 获取当前模型提供商失败（%s）：%s", name, exc)
        getter = getattr(context, "get_all_providers", None)
        if callable(getter):
            try:
                providers = getter() or []
                for provider in list(providers):
                    pid = self._provider_id_of(provider)
                    if pid:
                        return pid
            except Exception as exc:
                logger.warning("[印象] 读取全部模型提供商失败：%s", exc)
        getcfg = getattr(context, "get_config", None)
        if callable(getcfg):
            try:
                conf = getcfg()
                if inspect.isawaitable(conf):
                    conf = await conf
                pid = (
                    (conf or {})
                    .get("agent", {})
                    .get("config", {})
                    .get("model", {})
                    .get("provider_id", "")
                )
                if pid:
                    return str(pid)
            except Exception as exc:
                logger.warning("[印象] 读取默认模型配置失败：%s", exc)
        return ""

    async def _llm_profile_call(self, system_prompt: str, prompt: str) -> str:
        provider_id = await self._bootstrap_provider_id()
        if not provider_id:
            raise RuntimeError("没有可用的聊天模型提供商")
        gen = getattr(self.context, "llm_generate", None)
        if not callable(gen):
            raise RuntimeError("AstrBot Context 不支持 llm_generate")
        result = gen(
            chat_provider_id=provider_id,
            prompt=prompt,
            system_prompt=system_prompt,
        )
        if inspect.isawaitable(result):
            result = await result
        text = str(getattr(result, "completion_text", "") or "").strip()
        if not text:
            raise RuntimeError(f"模型 {provider_id} 返回空内容")
        return text

    # ---------- 配置 ----------

    def _raw(self, key: str, default=None):
        try:
            value = self.config.get(key, default)
        except Exception:
            value = default
        return default if value is None else value

    def _settings(self) -> SimpleNamespace:
        return SimpleNamespace(
            enabled=_as_bool(self._raw("enabled", True), True),
            inject_prompt=_as_bool(self._raw("inject_prompt", True), True),
            agent_tools=_as_bool(self._raw("agent_tools", True), True),
            link_affection=_as_bool(self._raw("link_affection", True), True),
            seed_from_affection=_as_bool(self._raw("seed_from_affection", True), True),
            allow_self_note=_as_bool(self._raw("allow_self_note", True), True),
            list_admin_only=_as_bool(self._raw("list_admin_only", True), True),
            inject_relation=_as_bool(self._raw("inject_relation", True), True),
            search_admin_only=_as_bool(self._raw("search_admin_only", True), True),
            max_notes=min(100, _as_int(self._raw("max_notes", 20), 20, 1)),
            max_chars=min(500, _as_int(self._raw("max_chars", 120), 120, 8)),
            max_tags=min(20, _as_int(self._raw("max_tags", 8), 8, 1)),
            list_limit=min(100, _as_int(self._raw("list_limit", 15), 15, 1)),
            auto_bootstrap=_as_bool(self._raw("auto_bootstrap", True), True),
            bootstrap_days=min(365, _as_int(self._raw("bootstrap_days", 14), 14, 1)),
            bootstrap_max_users=min(100, _as_int(self._raw("bootstrap_max_users", 20), 20, 1)),
            bootstrap_max_messages=min(200, _as_int(self._raw("bootstrap_max_messages", 20), 20, 1)),
            bootstrap_use_llm=_as_bool(self._raw("bootstrap_use_llm", True), True),
            bootstrap_provider_id=str(self._raw("bootstrap_provider_id", "") or "").strip(),
        )

    # ---------- 联动 ----------

    def _seed_from_affection_once(self) -> dict:
        """首次联动时，从好感度插件已有的印象笔记里搬一次家。"""
        try:
            cfg = self._settings()
            if not cfg.enabled or not cfg.link_affection or not cfg.seed_from_affection:
                return {"skipped": "disabled"}
            path = affection_file(self.data_dir)
            if not path.is_file():
                return {"skipped": "no_affection"}
            if self.link_marker.is_file():
                return {"skipped": "already_seeded"}
            result = seed_from_affection(
                self.store,
                self.data_dir,
                max_notes=cfg.max_notes,
                max_chars=cfg.max_chars,
                max_tags=cfg.max_tags,
            )
            payload = {
                "seeded_at": time.time(),
                "users": result.get("users", 0),
                "imported": result.get("imported", 0),
                "skipped": result.get("skipped", 0),
            }
            tmp = self.link_marker.with_name(self.link_marker.name + ".tmp")
            with open(tmp, "w", encoding="utf-8") as f:
                json.dump(payload, f, ensure_ascii=False, indent=2)
            os.replace(tmp, self.link_marker)
            logger.info(
                "[印象] 首次联动好感度插件：导入 %s 位用户的印象（共 %s 位有记录）",
                result.get("imported", 0),
                result.get("with_notes", 0),
            )
            return result
        except Exception as exc:  # noqa: BLE001
            logger.warning("[印象] 首次联动好感度插件失败（不影响单独使用）：%s", exc)
            return {"skipped": "error", "error": str(exc)}

    def _relation(self, uid: str, cfg: SimpleNamespace | None = None):
        cfg = self._settings() if cfg is None else cfg
        if not cfg.link_affection or not uid:
            return None
        try:
            return relation_for(self.data_dir, uid)
        except Exception as exc:  # noqa: BLE001
            logger.warning("[印象] 读取好感度联动失败：%s", exc)
            return None

    def _merged_record(self, uid: str, rec: dict | None, cfg: SimpleNamespace):
        if not cfg.link_affection or not uid:
            return rec
        try:
            return merged_record(
                rec,
                uid,
                self.data_dir,
                max_notes=cfg.max_notes,
                max_chars=cfg.max_chars,
            )
        except Exception as exc:  # noqa: BLE001
            logger.warning("[印象] 实时合并好感度笔记失败：%s", exc)
            return rec

    # ---------- 事件工具 ----------

    @staticmethod
    def _uid(event: AstrMessageEvent) -> str:
        try:
            return str(event.get_sender_id() or "")
        except Exception:
            return ""

    @staticmethod
    def _name(event: AstrMessageEvent) -> str:
        uid = ""
        try:
            uid = str(event.get_sender_id() or "")
        except Exception:
            pass
        try:
            name = str(event.get_sender_name() or "").strip()
            if name:
                return name
        except Exception:
            pass
        return uid

    @staticmethod
    def _self_id(event: AstrMessageEvent) -> str:
        fn = getattr(event, "get_self_id", None)
        if callable(fn):
            try:
                return str(fn() or "")
            except Exception:
                pass
        return str(getattr(event, "self_id", "") or "")

    @staticmethod
    def _is_admin(event: AstrMessageEvent) -> bool:
        try:
            return bool(event.is_admin())
        except Exception:
            return False

    @staticmethod
    def _components(event: AstrMessageEvent) -> list:
        obj = getattr(event, "message_obj", None)
        if obj is None:
            return []
        for attr in ("message", "message_chain", "chain"):
            comps = getattr(obj, attr, None)
            if comps:
                try:
                    return list(comps)
                except Exception:
                    return []
        return []

    @staticmethod
    def _type_of(comp) -> str:
        raw = getattr(comp, "type", "")
        if hasattr(raw, "value"):
            raw = raw.value
        return str(raw or "").lower()

    def _at_target(self, event: AstrMessageEvent):
        self_id = self._self_id(event)
        for comp in self._components(event):
            if self._type_of(comp) != "at" and type(comp).__name__.lower() != "at":
                continue
            qq = getattr(comp, "qq", None)
            if qq is None:
                continue
            qid = str(qq).strip()
            if not qid or qid.lower() == "all" or (self_id and qid == self_id):
                continue
            name = str(getattr(comp, "name", "") or "").strip()
            return qid, name
        return None

    def _reply_target(self, event: AstrMessageEvent):
        for comp in self._components(event):
            if self._type_of(comp) != "reply" and type(comp).__name__.lower() != "reply":
                continue
            sid = getattr(comp, "sender_id", None)
            if sid in (None, "", 0, "0"):
                continue
            name = str(getattr(comp, "sender_nickname", "") or "").strip()
            return str(sid), name
        return None

    def _find_by_text(self, query: str):
        q = (query or "").strip().lstrip("@＠").strip()
        if not q:
            return []
        hits = self.store.find_by_name(q)
        cfg = self._settings()
        if not hits and cfg.link_affection:
            users = load_affection(affection_file(self.data_dir))
            folded = q.casefold()
            for uid, rec in users.items():
                name = str(rec.get("name") or uid)
                if folded == str(uid).casefold() or folded in name.casefold():
                    hits.append({"uid": str(uid), "name": name})
        return hits

    def _resolve_text_target(self, event: AstrMessageEvent, raw: str, allow_self: bool = True):
        raw = (raw or "").strip()
        uid_self = self._uid(event)
        if raw in {"我", "自己", "me"}:
            if not allow_self:
                return None, None, "这里需要指定对方，不能填「我」"
            return uid_self, self._name(event), "" if uid_self else "找不到发送者信息"
        if not raw:
            return None, None, "请指定一个人"
        m = re.fullmatch(r"\s*(?:qq)?\s*[:：]?\s*(\d{5,12})\s*", raw, re.I)
        if m:
            return m.group(1), "", ""
        q = raw.lstrip("@＠").strip()
        hits = self._find_by_text(q)
        if not hits:
            return None, None, f"没有找到「{q}」，试试 @TA、写 QQ 号，或先让机器人记住TA"
        exact = [h for h in hits if h["uid"] == q or str(h["name"]).casefold() == q.casefold()]
        if len(exact) == 1:
            return exact[0]["uid"], exact[0]["name"], ""
        if len(hits) == 1:
            return hits[0]["uid"], hits[0]["name"], ""
        names = "、".join(f"{h['name']}({h['uid']})" for h in hits[:3])
        return None, None, f"找到好几个匹配「{q}」的人：{names}，请用 QQ 号指定"

    def _resolve_target(self, event: AstrMessageEvent, raw: str, allow_self: bool = True):
        """解析 @ / 回复 / QQ号 / 昵称；返回 (uid, name, error)。"""
        raw = (raw or "").strip()
        uid_self = self._uid(event)
        if raw in {"我", "自己", "me"}:
            if not allow_self:
                return None, None, "这里需要指定对方，不能填「我」"
            return uid_self, self._name(event), "" if uid_self else "找不到发送者信息"
        if raw.startswith(("@", "＠")):
            at = self._at_target(event)
            if at:
                return at[0], at[1], ""
        if raw:
            uid, name, err = self._resolve_text_target(event, raw, allow_self)
            if not err:
                return uid, name, ""
            at = self._at_target(event)
            if at:
                return at[0], at[1], ""
            return None, None, err
        reply = self._reply_target(event)
        if reply:
            return reply[0], reply[1], ""
        at = self._at_target(event)
        if at:
            return at[0], at[1], ""
        if allow_self:
            if not uid_self:
                return None, None, "找不到发送者信息"
            return uid_self, self._name(event), ""
        return None, None, "请 @ 对方、回复对方消息，或写上 QQ 号"

    def _split_set_args(self, event: AstrMessageEvent, raw: str):
        """解析「设置印象 <目标> <内容>」或 @人 + 内容。"""
        raw = (raw or "").strip()
        at = self._at_target(event)
        if at:
            content = raw
            parts = content.split(None, 1)
            if parts and (
                parts[0].startswith(("@", "＠"))
                or (at[1] and parts[0].strip("@＠") == at[1])
            ):
                content = parts[1].strip() if len(parts) > 1 else ""
            return at[0], at[1], content, ""
        if not raw:
            reply = self._reply_target(event)
            if reply:
                return reply[0], reply[1], "", "请在这条指令后面写上印象内容"
            return None, None, "", "用法：设置印象 <@人/QQ号/昵称> <内容>"
        parts = raw.split(None, 1)
        if len(parts) < 2:
            return None, None, "", "用法：设置印象 <@人/QQ号/昵称> <内容>"
        target, content = parts[0], parts[1].strip()
        uid, name, err = self._resolve_text_target(event, target, allow_self=True)
        if err:
            return None, None, "", err
        return uid, name, content, ""

    @staticmethod
    def _match_args(pattern: re.Pattern[str], event: AstrMessageEvent) -> str:
        text = str(getattr(event, "message_str", "") or "").strip()
        m = pattern.match(text)
        return (m.group(1) or "").strip() if m else ""

    # ---------- 文本展示 ----------

    def _view_text(self, uid: str, name: str, rec: dict | None, relation: dict | None) -> str:
        lines = [f"【印象】{name or uid}（{uid}）"]
        if not rec:
            lines.append("还没有形成清晰的印象，多聊聊天吧。")
        else:
            lines.append("概述：" + (rec.get("summary") or "（暂无）"))
            tags = rec.get("tags") or []
            if tags:
                lines.append("标签：" + "、".join(tags))
            notes = rec.get("notes") or []
            if notes:
                lines.append(f"印象记录：{len(notes)} 条（用「印象时间线」看全部）")
                lines.append("最近记得的事：")
                for item in notes[-6:]:
                    text = str(item.get("text") or "").strip() if isinstance(item, dict) else str(item)
                    if text:
                        lines.append("- " + text)
            updated = float(rec.get("updated_at", 0) or 0)
            if updated > 0:
                lines.append("最近更新：" + time.strftime("%Y-%m-%d %H:%M", time.localtime(updated)))
            count = int(rec.get("update_count", 0) or 0)
            if count > 0:
                lines.append(f"累计更新：{count} 次")
        if relation:
            lines.append(
                f"好感度联动：Lv.{relation['level']}「{relation['title']}」· {relation['points']} 分"
            )
            if relation.get("last_agent_reason"):
                delta = int(relation.get("last_agent_delta", 0) or 0)
                sign = "+" if delta > 0 else ""
                lines.append(f"最近关系变化：{relation['last_agent_reason']}（{sign}{delta}）")
            if relation.get("last_mood_label"):
                delta = int(relation.get("last_mood_delta", 0) or 0)
                sign = "+" if delta > 0 else ""
                lines.append(f"上次心情：{relation['last_mood_label']}（好感度 {sign}{delta}）")
        return "\n".join(lines)

    def _prompt_block(
        self,
        uid: str,
        name: str,
        rec: dict | None,
        relation: dict | None,
        agent_tools: bool,
    ) -> str:
        lines = [
            "<impression_context>",
            f"当前对话的人：{name or uid}（ID：{uid}）。",
        ]
        if rec and (rec.get("summary") or rec.get("notes")):
            if rec.get("summary"):
                lines.append("你对TA的印象：" + str(rec["summary"]))
            tags = rec.get("tags") or []
            if tags:
                lines.append("印象标签：" + "、".join(tags))
            notes = rec.get("notes") or []
            texts = [
                str(item.get("text") or "").strip()
                for item in notes[-5:]
                if isinstance(item, dict) and str(item.get("text") or "").strip()
            ]
            if texts:
                lines.append("你记得关于TA的事：")
                for text in texts:
                    lines.append("- " + text)
        else:
            lines.append("你还没有对TA形成明确的印象，可以在聊天中慢慢了解。")
        if relation:
            lines.append(
                f"好感度插件里你们当前的关系：Lv.{relation['level']}「{relation['title']}」"
                f"（好感度 {relation['points']} 分）。"
            )
            if relation.get("last_agent_reason"):
                delta = int(relation.get("last_agent_delta", 0) or 0)
                sign = "+" if delta > 0 else ""
                lines.append(f"好感度里最近一次关系变化：{relation['last_agent_reason']}（{sign}{delta} 分）。")
            if relation.get("last_mood_label"):
                lines.append(f"好感度里记录的最近心情：{relation['last_mood_label']}。")
        if agent_tools:
            lines.append(
                "当对话中出现关于TA的新信息、喜好、性格特点，或你对TA有了新的感受时，"
                "可以调用 remember_impression 更新你对TA的印象。只有确实值得记住才调用，"
                "不要每句话都调用，不要编造，也不要在回复里提到工具、印象系统或记录。"
                "想按关键词找某类印象时，可以调用 search_impression。"
            )
            if relation:
                lines.append(
                    "如果这份了解影响了你们的关系或你的心情，也可以按好感度插件的方式调用它的 "
                    "adjust_affection / adjust_mood 工具，由你自主决定。"
                )
        lines.append("</impression_context>")
        return "\n".join(lines)

    @staticmethod
    def _inject(req, block: str) -> None:
        try:
            from astrbot.core.agent.message import TextPart

            if getattr(req, "extra_user_content_parts", None) is None:
                req.extra_user_content_parts = []
            part = TextPart(text=block)
            marker = getattr(part, "mark_as_temp", None)
            if callable(marker):
                try:
                    marked = marker()
                    if marked is not None:
                        part = marked
                except Exception:
                    pass
            req.extra_user_content_parts.append(part)
            return
        except Exception:
            pass
        if hasattr(req, "system_prompt") and isinstance(getattr(req, "system_prompt"), str):
            req.system_prompt = (req.system_prompt + "\n\n" + block).strip()

    # ---------- 模型请求注入 ----------

    @filter.on_llm_request(priority=100)
    async def on_llm_request(self, event: AstrMessageEvent, req):
        cfg = self._settings()
        if not cfg.enabled:
            return
        if (
            cfg.auto_bootstrap
            and self._bootstrap_needs_run
            and not self.bootstrap_marker.is_file()
        ):
            self._bootstrap_needs_run = False
            self._schedule_auto_bootstrap()
        if not cfg.inject_prompt:
            return
        uid = self._uid(event)
        if not uid:
            return
        try:
            rec = self.store.get(uid)
            rec = self._merged_record(uid, rec, cfg)
            name = self._name(event) or (rec or {}).get("name") or uid
            relation = self._relation(uid, cfg) if cfg.inject_relation else None
            self._inject(req, self._prompt_block(uid, name, rec, relation, cfg.agent_tools))
        except Exception as exc:  # noqa: BLE001
            logger.warning("[印象] 提示注入失败：%s", exc)

    # ---------- 机器人自主工具 ----------

    @filter.llm_tool(name="remember_impression")
    async def tool_remember_impression(
        self,
        event: AstrMessageEvent,
        content: str,
        tags: str = "",
    ) -> str:
        """当你对当前说话的人有了新的认识或想记住TA的时候，把这条印象记下来。

        当你发现对方的喜好、性格、经历，或你对TA有了新的感受时调用。只有确实值得记住才调用，
        不要每句话都调用，也不要把工具、印象系统或这段记录告诉对方。

        Args:
            content(string): 一句简短、具体的印象，比如「喜欢猫，说话很温柔」
            tags(string): 可选标签，多个用逗号、顿号或空格分开
        """
        cfg = self._settings()
        if not cfg.enabled:
            return "印象功能关掉了，不要记录。"
        if not cfg.agent_tools:
            return "印象自动记录未开启，不要记录。"
        uid = self._uid(event)
        if not uid:
            return "找不到当前说话人，记不了印象。"
        try:
            rec = self.store.observe(
                uid,
                self._name(event),
                content,
                tags=tags,
                source="llm",
                max_notes=cfg.max_notes,
                max_chars=cfg.max_chars,
                max_tags=cfg.max_tags,
            )
        except ValueError as exc:
            return str(exc)
        except Exception as exc:  # noqa: BLE001
            logger.warning("[印象] 保存印象失败：%s", exc)
            return "印象没记下来，稍后再试。"
        extra = ""
        if rec.get("tags"):
            extra = "（标签：" + "、".join(rec["tags"]) + "）"
        return (
            f"已经把对 {rec['name']} 的印象记下来了：{rec['summary']}{extra}。"
            "请自然回复，不要提到工具、印象、记忆或记录。"
        )

    @filter.llm_tool(name="lookup_impression")
    async def tool_lookup_impression(self, event: AstrMessageEvent, target: str = "") -> str:
        """当你想回忆对某个人（当前说话人或别人）的印象时，查看你记住的内容。

        Args:
            target(string): 可选，@人、QQ号或昵称；留空表示当前说话人
        """
        cfg = self._settings()
        if not cfg.enabled:
            return "印象功能关掉了。"
        text = str(target or "").strip()
        if text:
            uid, name, err = self._resolve_text_target(event, text, allow_self=True)
            if err:
                return err
        else:
            uid = self._uid(event)
            name = self._name(event)
            if not uid:
                return "找不到当前说话人。"
        rec = self.store.get(uid)
        rec = self._merged_record(uid, rec, cfg)
        relation = self._relation(uid, cfg)
        lines = []
        if rec:
            lines.append(f"你对 {rec.get('name') or name or uid} 的印象：{rec.get('summary') or '（暂无概述）'}")
            if rec.get("tags"):
                lines.append("标签：" + "、".join(rec["tags"]))
            notes = rec.get("notes") or []
            texts = [
                str(item.get("text") or "").strip()
                for item in notes[-5:]
                if isinstance(item, dict) and str(item.get("text") or "").strip()
            ]
            if texts:
                lines.append("你记得的事：" + "；".join(texts))
        else:
            lines.append(f"你对 {name or uid} 还没有明确的印象。")
        if relation:
            lines.append(
                f"好感度插件里你们当前的关系：Lv.{relation['level']}「{relation['title']}」"
                f"（好感度 {relation['points']} 分）。"
            )
        return "\n".join(lines)

    @filter.llm_tool(name="search_impression")
    async def tool_search_impression(
        self,
        event: AstrMessageEvent,
        query: str,
        limit: int = 5,
    ) -> str:
        """按关键词搜索所有人的印象，用来找「谁喜欢猫」「谁提到过某件事」这类记忆。

        Args:
            query(string): 要搜索的关键词
            limit(number): 最多返回几个人，默认 5
        """
        cfg = self._settings()
        if not cfg.enabled:
            return "印象功能关掉了。"
        if cfg.search_admin_only and not self._is_admin(event):
            return "只有管理员能搜索所有人的印象。"
        keyword = str(query or "").strip()
        if not keyword:
            return "请给出要搜索的关键词。"
        try:
            rows = self.store.search(keyword, min(cfg.list_limit, max(1, int(limit or 5))))
        except Exception as exc:  # noqa: BLE001
            logger.warning("[印象] 搜索印象失败：%s", exc)
            return "搜索印象失败了，稍后再试。"
        if not rows:
            return f"没有找到和「{keyword}」相关的印象。"
        lines = [f"找到 {len(rows)} 条和「{keyword}」相关的印象："]
        for row in rows:
            line = f"- {row['name']}（{row['uid']}）：{row.get('summary') or '（暂无概述）'}"
            if row.get("tags"):
                line += " #" + " #".join(row["tags"][:3])
            if row.get("matches"):
                line += "；相关记录：" + "；".join(row["matches"][:2])
            lines.append(line)
        lines.append("需要某个人的完整印象时，可以用 lookup_impression 查看。")
        return "\n".join(lines)

    # ---------- 命令入口 ----------

    @filter.regex(VIEW_RE.pattern)
    async def cmd_view(self, event: AstrMessageEvent):
        event.stop_event()
        raw = self._match_args(VIEW_RE, event)
        async for line in self._impl_view(event, raw):
            yield line

    @filter.regex(ADD_RE.pattern)
    async def cmd_add(self, event: AstrMessageEvent):
        event.stop_event()
        raw = self._match_args(ADD_RE, event)
        async for line in self._impl_add(event, raw):
            yield line

    @filter.regex(SET_RE.pattern)
    async def cmd_set(self, event: AstrMessageEvent):
        event.stop_event()
        raw = self._match_args(SET_RE, event)
        async for line in self._impl_set(event, raw):
            yield line

    @filter.regex(FORGET_RE.pattern)
    async def cmd_forget(self, event: AstrMessageEvent):
        event.stop_event()
        raw = self._match_args(FORGET_RE, event)
        async for line in self._impl_forget(event, raw):
            yield line

    @filter.regex(LIST_RE.pattern)
    async def cmd_list(self, event: AstrMessageEvent):
        event.stop_event()
        async for line in self._impl_list(event):
            yield line

    @filter.regex(SYNC_RE.pattern)
    async def cmd_sync(self, event: AstrMessageEvent):
        event.stop_event()
        async for line in self._impl_sync(event):
            yield line

    @filter.regex(SEARCH_RE.pattern)
    async def cmd_search(self, event: AstrMessageEvent):
        event.stop_event()
        raw = self._match_args(SEARCH_RE, event)
        async for line in self._impl_search(event, raw):
            yield line

    @filter.regex(TIMELINE_RE.pattern)
    async def cmd_timeline(self, event: AstrMessageEvent):
        event.stop_event()
        raw = self._match_args(TIMELINE_RE, event)
        async for line in self._impl_timeline(event, raw):
            yield line

    @filter.regex(TAG_RE.pattern)
    async def cmd_tag(self, event: AstrMessageEvent):
        event.stop_event()
        raw = self._match_args(TAG_RE, event)
        async for line in self._impl_tag(event, raw):
            yield line

    @filter.regex(STATS_RE.pattern)
    async def cmd_stats(self, event: AstrMessageEvent):
        event.stop_event()
        async for line in self._impl_stats(event):
            yield line

    @filter.regex(INIT_RE.pattern)
    async def cmd_init(self, event: AstrMessageEvent):
        event.stop_event()
        async for line in self._impl_init(event):
            yield line

    @filter.regex(HELP_RE.pattern)
    async def cmd_help(self, event: AstrMessageEvent):
        event.stop_event()
        async for line in self._impl_help(event):
            yield line

    # ---------- 命令实现 ----------

    async def _impl_view(self, event: AstrMessageEvent, raw: str):
        cfg = self._settings()
        if not cfg.enabled:
            yield event.plain_result("印象功能关掉了")
            return
        uid, name, err = self._resolve_target(event, raw)
        if err:
            yield event.plain_result(err)
            return
        rec = self.store.get(uid)
        rec = self._merged_record(uid, rec, cfg)
        if rec and not name:
            name = str(rec.get("name") or "")
        relation = self._relation(uid, cfg)
        yield event.plain_result(self._view_text(uid, name, rec, relation))

    async def _impl_add(self, event: AstrMessageEvent, raw: str):
        cfg = self._settings()
        if not cfg.enabled:
            yield event.plain_result("印象功能关掉了")
            return
        uid = self._uid(event)
        if not uid:
            yield event.plain_result("找不到发送者信息")
            return
        if not cfg.allow_self_note and not self._is_admin(event):
            yield event.plain_result("现在是管理员才能改印象哦")
            return
        content, tags = _split_inline_tags(raw)
        if not content:
            yield event.plain_result("用法：记住印象 <内容>（想加标签可以写 #标签）")
            return
        try:
            rec = self.store.observe(
                uid,
                self._name(event),
                content,
                tags=tags,
                source="manual",
                max_notes=cfg.max_notes,
                max_chars=cfg.max_chars,
                max_tags=cfg.max_tags,
            )
        except ValueError as exc:
            yield event.plain_result(str(exc))
            return
        except Exception as exc:  # noqa: BLE001
            logger.warning("[印象] 保存印象失败：%s", exc)
            yield event.plain_result("印象没记下来，稍后再试")
            return
        text = f"记下了：{rec['summary']}"
        if rec.get("tags"):
            text += "\n标签：" + "、".join(rec["tags"])
        yield event.plain_result(text)

    async def _impl_set(self, event: AstrMessageEvent, raw: str):
        cfg = self._settings()
        if not cfg.enabled:
            yield event.plain_result("印象功能关掉了")
            return
        if not self._is_admin(event):
            yield event.plain_result("这个指令只有管理员能用")
            return
        uid, name, content, err = self._split_set_args(event, raw)
        if err:
            yield event.plain_result(err)
            return
        content, tags = _split_inline_tags(content)
        if not content:
            yield event.plain_result("用法：设置印象 <@人/QQ号/昵称> <内容>")
            return
        try:
            rec = self.store.observe(
                uid,
                name or uid,
                content,
                tags=tags,
                source="admin",
                max_notes=cfg.max_notes,
                max_chars=cfg.max_chars,
                max_tags=cfg.max_tags,
            )
        except ValueError as exc:
            yield event.plain_result(str(exc))
            return
        except Exception as exc:  # noqa: BLE001
            logger.warning("[印象] 设置印象失败：%s", exc)
            yield event.plain_result("印象没写进去，稍后再试")
            return
        text = f"已把对 {rec.get('name') or uid} 的印象设为：{rec['summary']}"
        if rec.get("tags"):
            text += "\n标签：" + "、".join(rec["tags"])
        yield event.plain_result(text)

    async def _impl_forget(self, event: AstrMessageEvent, raw: str):
        cfg = self._settings()
        if not cfg.enabled:
            yield event.plain_result("印象功能关掉了")
            return
        self_uid = self._uid(event)
        uid, name, err = self._resolve_target(event, raw)
        if err:
            yield event.plain_result(err)
            return
        is_self = bool(uid) and uid == self_uid
        if not is_self and not self._is_admin(event):
            yield event.plain_result("只有管理员能删别人的印象")
            return
        if is_self and not cfg.allow_self_note and not self._is_admin(event):
            yield event.plain_result("现在是管理员才能改印象哦")
            return
        rec = self.store.get(uid)
        if rec and not name:
            name = str(rec.get("name") or "")
        ok = self.store.forget(uid)
        if ok:
            yield event.plain_result(f"忘掉了对 {name or uid} 的印象。")
        else:
            yield event.plain_result(f"本来就没有关于 {name or uid} 的印象。")

    async def _impl_list(self, event: AstrMessageEvent):
        cfg = self._settings()
        if not cfg.enabled:
            yield event.plain_result("印象功能关掉了")
            return
        if cfg.list_admin_only and not self._is_admin(event):
            yield event.plain_result("印象列表只有管理员能看")
            return
        rows = self.store.list(cfg.list_limit)
        if not rows:
            yield event.plain_result("还没有记住任何人的印象，多聊聊天吧")
            return
        lines = [f"【印象列表】共 {self.store.count()} 人"]
        for i, row in enumerate(rows, 1):
            summary = row.get("summary") or ""
            if len(summary) > 36:
                summary = summary[:36] + "…"
            suffix = ""
            if row.get("tags"):
                suffix = " #" + " #".join(row["tags"][:3])
            lines.append(f"{i}. {row['name']}（{row['uid']}）：{summary}{suffix}")
        if self.store.count() > len(rows):
            lines.append(f"……只显示最近 {len(rows)} 位")
        yield event.plain_result("\n".join(lines))

    async def _impl_sync(self, event: AstrMessageEvent):
        cfg = self._settings()
        if not cfg.enabled:
            yield event.plain_result("印象功能关掉了")
            return
        if not self._is_admin(event):
            yield event.plain_result("这个指令只有管理员能用")
            return
        if not cfg.link_affection:
            yield event.plain_result("好感度联动没有开启")
            return
        if not affection_file(self.data_dir).is_file():
            yield event.plain_result("没找到好感度插件的数据")
            return
        try:
            result = sync_from_affection(
                self.store,
                self.data_dir,
                max_notes=cfg.max_notes,
                max_chars=cfg.max_chars,
                max_tags=cfg.max_tags,
            )
        except Exception as exc:  # noqa: BLE001
            logger.warning("[印象] 同步好感度印象失败：%s", exc)
            yield event.plain_result("同步失败了，稍后再试")
            return
        yield event.plain_result(
            f"好感度联动：同步到 {result.get('imported', 0)} 条新印象，"
            f"合并 {result.get('merged_notes', 0)} 条新笔记"
            f"（已有印象跳过 {result.get('skipped', 0)} 人，好感度里共 {result.get('users', 0)} 人）。"
        )

    async def _impl_search(self, event: AstrMessageEvent, raw: str):
        cfg = self._settings()
        if not cfg.enabled:
            yield event.plain_result("印象功能关掉了")
            return
        if cfg.search_admin_only and not self._is_admin(event):
            yield event.plain_result("只有管理员能搜索所有人的印象")
            return
        query = str(raw or "").strip()
        if not query:
            yield event.plain_result("用法：找印象 <关键词>")
            return
        rows = self.store.search(query, cfg.list_limit)
        if not rows:
            yield event.plain_result(f"没有找到和「{query}」相关的印象。")
            return
        lines = [f"【印象搜索】关键词「{query}」：找到 {len(rows)} 人"]
        for i, row in enumerate(rows, 1):
            line = f"{i}. {row['name']}（{row['uid']}）：{row.get('summary') or '（暂无概述）'}"
            if row.get("tags"):
                line += " #" + " #".join(row["tags"][:3])
            if row.get("matches"):
                line += "\n   相关记录：" + "；".join(row["matches"][:2])
            lines.append(line)
        yield event.plain_result("\n".join(lines))

    async def _impl_timeline(self, event: AstrMessageEvent, raw: str):
        cfg = self._settings()
        if not cfg.enabled:
            yield event.plain_result("印象功能关掉了")
            return
        uid, name, err = self._resolve_target(event, raw)
        if err:
            yield event.plain_result(err)
            return
        rec = self.store.get(uid)
        rec = self._merged_record(uid, rec, cfg)
        if rec and not name:
            name = str(rec.get("name") or "")
        relation = self._relation(uid, cfg)
        if rec:
            name = name or str(rec.get("name") or "")
        lines = [f"【印象时间线】{name or uid}（{uid}）"]
        notes = list((rec or {}).get("notes") or [])
        if not notes:
            lines.append("还没有留下印象记录。")
        else:
            source_names = {
                "llm": "机器人自主",
                "manual": "手动",
                "admin": "管理员",
                "affection": "好感度",
                "init": "首次初始化",
            }
            lines.append(f"共 {len(notes)} 条印象记录：")
            ordered = sorted(
                enumerate(notes),
                key=lambda pair: (float(pair[1].get("at", 0) or 0) if isinstance(pair[1], dict) else 0.0, pair[0]),
            )
            for i, (_idx, item) in enumerate(ordered, 1):
                if isinstance(item, dict):
                    text = str(item.get("text") or "").strip()
                    at = float(item.get("at", 0) or 0)
                    source = str(item.get("source") or "")
                else:
                    text = str(item or "").strip()
                    at = 0.0
                    source = ""
                if not text:
                    continue
                stamp = time.strftime("%Y-%m-%d %H:%M", time.localtime(at)) if at > 0 else "时间未知"
                src = source_names.get(source, source or "未知")
                lines.append(f"{i}. [{stamp}] {text}（{src}）")
        if relation:
            lines.append(
                f"好感度联动：Lv.{relation['level']}「{relation['title']}」· {relation['points']} 分"
            )
        yield event.plain_result("\n".join(lines))

    async def _impl_tag(self, event: AstrMessageEvent, raw: str):
        cfg = self._settings()
        if not cfg.enabled:
            yield event.plain_result("印象功能关掉了")
            return
        if cfg.list_admin_only and not self._is_admin(event):
            yield event.plain_result("印象标签查询只有管理员能看")
            return
        tag = str(raw or "").strip().lstrip("#＃").strip()
        if not tag:
            yield event.plain_result("用法：印象标签 <标签>")
            return
        rows = self.store.find_by_tag(tag, cfg.list_limit)
        if not rows:
            yield event.plain_result(f"没有找到带「{tag}」标签的印象。")
            return
        lines = [f"【印象标签】#{tag}：找到 {len(rows)} 人"]
        for i, row in enumerate(rows, 1):
            summary = row.get("summary") or "（暂无概述）"
            if len(summary) > 40:
                summary = summary[:40] + "…"
            lines.append(f"{i}. {row['name']}（{row['uid']}）：{summary}")
        yield event.plain_result("\n".join(lines))

    async def _impl_stats(self, event: AstrMessageEvent):
        cfg = self._settings()
        if not cfg.enabled:
            yield event.plain_result("印象功能关掉了")
            return
        if cfg.list_admin_only and not self._is_admin(event):
            yield event.plain_result("印象统计只有管理员能看")
            return
        stats = self.store.stats()
        marker = read_marker(self.data_dir)
        lines = [
            "【印象统计】",
            f"已记住人数：{stats.get('users', 0)} 人",
            f"印象笔记：{stats.get('notes', 0)} 条，标签 {stats.get('tags', 0)} 个",
        ]
        sources = stats.get("sources") or {}
        if sources:
            names = {
                "llm": "机器人自主",
                "manual": "手动",
                "admin": "管理员",
                "affection": "好感度",
                "init": "首次初始化",
            }
            parts = [f"{names.get(k, k)} {v} 条" for k, v in sorted(sources.items(), key=lambda kv: -kv[1])]
            lines.append("来源分布：" + "、".join(parts))
        latest = float(stats.get("latest_updated_at", 0) or 0)
        if latest > 0:
            lines.append("最近更新：" + time.strftime("%Y-%m-%d %H:%M", time.localtime(latest)))
        if marker is not None:
            lines.append(
                f"首次初始化：已完成（新增 {marker.get('created', 0)} 人，"
                f"模型 {marker.get('llm', 0)} / 本地回退 {marker.get('fallback', 0)}）"
            )
        elif cfg.auto_bootstrap:
            lines.append("首次初始化：等待生成")
        else:
            lines.append("首次初始化：关闭自动生成")
        lines.append(
            f"联动好感度：{'开启' if cfg.link_affection else '关闭'}；"
            f"自动注入：{'开启' if cfg.inject_prompt else '关闭'}；"
            f"自主工具：{'开启' if cfg.agent_tools else '关闭'}"
        )
        yield event.plain_result("\n".join(lines))

    async def _impl_init(self, event: AstrMessageEvent):
        cfg = self._settings()
        if not cfg.enabled:
            yield event.plain_result("印象功能关掉了")
            return
        if not self._is_admin(event):
            yield event.plain_result("印象初始化只有管理员能用")
            return
        if self._bootstrap_running or (
            self._bootstrap_task is not None and not self._bootstrap_task.done()
        ):
            yield event.plain_result("正在生成初始印象，请稍等片刻，完成后用「印象统计」查看。")
            return
        try:
            result = await self._run_bootstrap(force=True, trigger="manual")
        except Exception as exc:  # noqa: BLE001
            logger.warning("[印象] 手动初始化失败：%s", exc)
            yield event.plain_result("生成初始印象失败了，稍后再试")
            return
        if result.get("skipped") == "disabled":
            yield event.plain_result("印象功能关掉了")
            return
        if result.get("skipped") == "no_source":
            yield event.plain_result("没有找到可用的聊天记录或好感度数据，暂时无法生成初始印象。")
            return
        text = (
            f"初始印象生成完成：新增 {result.get('created', 0)} 人"
            f"（模型生成 {result.get('llm', 0)}，本地回退 {result.get('fallback', 0)}），"
            f"跳过已有印象 {result.get('skipped_existing', 0)} 人。\n"
            f"数据来源：近期聊天 {result.get('history_users', 0)} 人、"
            f"好感度 {result.get('affection_users', 0)} 人。"
        )
        if result.get("errors"):
            text += f"\n部分模型生成失败，已使用本地回退（{len(result['errors'])} 条）。"
        yield event.plain_result(text)

    async def _impl_help(self, event: AstrMessageEvent):
        text = (
            "【印象插件】\n"
            "印象 [@人/QQ号/昵称] —— 查看对某人的印象（不写人就是查看自己）\n"
            "记住印象 <内容> #标签 —— 给机器人记下一条关于自己的印象\n"
            "设置印象 <@人/QQ号/昵称> <内容> —— 管理员设置某人的印象\n"
            "忘掉印象 [@人/QQ号/昵称] —— 删除印象（删别人需要管理员）\n"
            "印象列表 —— 管理员查看所有印象\n"
            "印象标签 <标签> —— 按标签查看有哪些人的印象\n"
            "印象统计 —— 查看印象数量、来源和初始化状态（管理员）\n"
            "印象初始化 —— 管理员立即根据近期聊天和好感度补全缺失的初始印象\n"
            "印象同步 —— 管理员从好感度插件补导缺失的印象并合并新笔记\n"
            "找印象 <关键词> —— 按关键词搜索所有人的印象（默认仅管理员）\n"
            "印象时间线 [@人/QQ号/昵称] —— 查看某人的全部印象记录和时间\n"
            "印象帮助 —— 这条说明\n"
            "命令前面的 / 可以省略。首次安装时会自动根据近期聊天记录和好感度生成初始印象；"
            "机器人也会在聊天中自己记住关于你的新印象；和好感度插件的联动可以在配置里开关，关掉也能单独使用。"
        )
        yield event.plain_result(text)
