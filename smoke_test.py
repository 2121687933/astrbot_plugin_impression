"""冒烟测试：造 AstrBot 桩，真实导入印象插件并跑逻辑。"""

from __future__ import annotations

import asyncio
import importlib
import json
import re
import sqlite3
import sys
import tempfile
import types
from datetime import datetime, timezone
from pathlib import Path

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8")  # type: ignore[union-attr]

HERE = Path(__file__).resolve().parent
PLUGIN_NAME = "astrbot_plugin_impression"

PASS = 0
FAIL = 0


def check(name: str, ok: bool, detail: str = "") -> None:
    global PASS, FAIL
    if ok:
        PASS += 1
        print(f"[OK] {name}")
    else:
        FAIL += 1
        print(f"[X ] {name} -> {detail}")


def build_stubs(tmp_root: Path):
    state = {"root": tmp_root}
    mods: dict[str, object] = {}

    pkg = types.ModuleType("astrbot")
    pkg.__path__ = []
    api = types.ModuleType("astrbot.api")
    api.__path__ = []
    core = types.ModuleType("astrbot.core")
    core.__path__ = []
    core_utils = types.ModuleType("astrbot.core.utils")
    core_utils.__path__ = []
    core_agent = types.ModuleType("astrbot.core.agent")
    core_agent.__path__ = []

    logger_mod = types.ModuleType("astrbot.api.logger")
    logger_mod.info = lambda *a, **k: None
    logger_mod.warning = lambda *a, **k: None
    logger_mod.error = lambda *a, **k: None
    logger_mod.debug = lambda *a, **k: None
    logger_mod.logger = logger_mod

    class Plain:
        type = "plain"

        def __init__(self, text=""):
            self.text = text

    class At:
        type = "at"

        def __init__(self, qq="", name=""):
            self.qq = qq
            self.name = name

    class Reply:
        type = "reply"

        def __init__(self, id="", sender_id="", sender_nickname=""):
            self.id = id
            self.sender_id = sender_id
            self.sender_nickname = sender_nickname
            self.chain = []
            self.message_str = ""

    event_mod = types.ModuleType("astrbot.api.event")
    REGEX_FILTERS: list = []
    LLM_FILTERS: list = []
    LLM_TOOL_MAP: dict[str, object] = {}

    class Result:
        def __init__(self, chain):
            self.chain = list(chain or [])

    class AstrMessageEvent:
        def __init__(
            self,
            message_str="",
            components=None,
            admin=False,
            sender="1000",
            sender_name="",
            self_id="99999",
        ):
            self.message_str = message_str
            self.unified_msg_origin = "aiocqhttp:FriendMessage:1000"
            self._admin = admin
            self._sender = str(sender)
            self._sender_name = sender_name or str(sender)
            self._self_id = str(self_id)
            self.message_obj = types.SimpleNamespace(message=list(components or []))
            self.stopped = False

        def stop_event(self):
            self.stopped = True

        def is_admin(self):
            return self._admin

        def get_sender_id(self):
            return self._sender

        def get_sender_name(self):
            return self._sender_name

        def get_self_id(self):
            return self._self_id

        def plain_result(self, text):
            return Result([Plain(text)])

        def chain_result(self, chain):
            return Result(chain)

    class _Filter:
        def regex(self, pattern, *args, **kwargs):
            def deco(func):
                REGEX_FILTERS.append((pattern, func))
                return func

            return deco

        def llm_tool(self, name=None, *args, **kwargs):
            def deco(func):
                LLM_TOOL_MAP[name or func.__name__] = func
                return func

            return deco

        def on_llm_request(self, priority=100):
            def deco(func):
                LLM_FILTERS.append(func)
                return func

            return deco

        def on_astrbot_loaded(self, *args, **kwargs):
            def deco(func):
                return func

            return deco

    event_mod.AstrMessageEvent = AstrMessageEvent
    event_mod.filter = _Filter()

    star_mod = types.ModuleType("astrbot.api.star")
    REGISTERED: list = []

    class Star:
        def __init__(self, context=None):
            self.context = context

    class Context:
        async def get_using_provider_async(self, umo=None):
            meta = types.SimpleNamespace(id="test-provider")
            return types.SimpleNamespace(meta=lambda: meta)

        async def llm_generate(self, **kwargs):
            state["llm_calls"] = state.get("llm_calls", 0) + 1
            return types.SimpleNamespace(
                completion_text='{"summary":"模型生成的初始印象","tags":["新朋友"],"notes":["第一次来聊天"]}'
            )

    class StarTools:
        @staticmethod
        def get_data_dir(name):
            target = state["root"] / "plugin_data" / name
            target.mkdir(parents=True, exist_ok=True)
            return str(target)

    def register(*args, **kwargs):
        def deco(cls):
            REGISTERED.append((args, kwargs, cls))
            return cls

        return deco

    star_mod.Star = Star
    star_mod.Context = Context
    star_mod.StarTools = StarTools
    star_mod.register = register

    path_mod = types.ModuleType("astrbot.core.utils.astrbot_path")
    path_mod.get_astrbot_data_path = lambda: str(state["root"])

    agent_msg_mod = types.ModuleType("astrbot.core.agent.message")

    class TextPart:
        def __init__(self, text=""):
            self.text = text
            self.temp = False

        def mark_as_temp(self):
            self.temp = True
            return self

    agent_msg_mod.TextPart = TextPart

    comp_mod = types.ModuleType("astrbot.api.message_components")
    comp_mod.Plain = Plain
    comp_mod.At = At
    comp_mod.Reply = Reply

    for name, mod in {
        "astrbot": pkg,
        "astrbot.api": api,
        "astrbot.api.logger": logger_mod,
        "astrbot.api.event": event_mod,
        "astrbot.api.star": star_mod,
        "astrbot.api.message_components": comp_mod,
        "astrbot.core": core,
        "astrbot.core.utils": core_utils,
        "astrbot.core.utils.astrbot_path": path_mod,
        "astrbot.core.agent": core_agent,
        "astrbot.core.agent.message": agent_msg_mod,
    }.items():
        sys.modules[name] = mod
        mods[name] = mod

    setattr(pkg, "api", api)
    mods["state"] = state
    mods["REGISTERED"] = REGISTERED
    mods["REGEX_FILTERS"] = REGEX_FILTERS
    mods["LLM_FILTERS"] = LLM_FILTERS
    mods["LLM_TOOL_MAP"] = LLM_TOOL_MAP
    mods["AstrMessageEvent"] = AstrMessageEvent
    mods["At"] = At
    mods["Reply"] = Reply
    mods["TextPart"] = TextPart
    return mods


async def collect_text(gen) -> str:
    parts = []
    async for item in gen:
        for comp in getattr(item, "chain", []) or []:
            if getattr(comp, "type", "") == "plain":
                parts.append(str(getattr(comp, "text", "") or ""))
    return "".join(parts)


async def run_command(mods, plugin, event, text: str) -> tuple[str, bool]:
    """按正则匹配调用第一个命令处理器，返回 (文本, 是否被匹配)。"""
    for pattern, func in mods["REGEX_FILTERS"]:
        if re.match(pattern, text.strip()):
            result = func(plugin, event)
            if hasattr(result, "__aiter__"):
                return await collect_text(result), True
            text_out = await result
            return text_out, True
    return "", False


def write_affection(root: Path, payload: dict) -> Path:
    target = root / "plugin_data" / "astrbot_plugin_affection"
    target.mkdir(parents=True, exist_ok=True)
    path = target / "affection.json"
    path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    return path


async def main_async() -> int:
    with tempfile.TemporaryDirectory() as td:
        root = Path(td)
        mods = build_stubs(root)
        AstrMessageEvent = mods["AstrMessageEvent"]
        At = mods["At"]
        Reply = mods["Reply"]
        TextPart = mods["TextPart"]

        affection_path = write_affection(
            root,
            {
                "version": 1,
                "users": {
                    "10001": {
                        "name": "小明",
                        "points": 42,
                        "agent_notes": [
                            {"delta": 2, "note": "今天聊得很开心", "at": 100.0},
                            {"delta": 1, "note": "喜欢猫", "at": 200.0},
                        ],
                        "last_agent_reason": "觉得对方很真诚",
                    },
                    "10006": {"name": "没笔记", "points": 10, "agent_notes": []},
                },
            },
        )

        sys.path.insert(0, str(HERE.parent))
        module = importlib.import_module(f"{PLUGIN_NAME}.main")

        # ---------- 注册装饰器 ----------
        registered = mods["REGISTERED"]
        check("register 被调用一次", len(registered) == 1, str(len(registered)))
        cls = None
        if registered:
            args, _kwargs, cls = registered[0]
            check("插件名正确", args[0] == PLUGIN_NAME, str(args[0]))
            check("版本号为 2.0.0", args[3] == "2.0.0", str(args[3]))
            check("插件类名正确", cls.__name__ == "ImpressionPlugin", cls.__name__)

        patterns = [p for p, _f in mods["REGEX_FILTERS"]]
        check("注册了 12 个命令正则", len(patterns) == 12, str(len(patterns)))
        expected_words = {
            "印象", "impression", "看印象",
            "记住印象", "添加印象", "记印象", "impressionset",
            "设置印象", "修改印象", "改印象", "印象设置",
            "忘掉印象", "删除印象", "清除印象", "impressionforget",
            "印象列表", "所有印象", "印象榜", "impressionlist",
            "印象同步", "同步印象", "impressionsync",
            "找印象", "印象搜索", "搜索印象", "impressionsearch",
            "印象时间线", "印象记录", "印象回忆", "impressiontimeline",
            "印象标签", "标签印象", "印象标签查询", "impressiontag",
            "印象统计", "印象状态", "印象数据", "impressionstats",
            "印象初始化", "初始化印象", "生成印象", "impressioninit", "impressionbootstrap",
            "印象帮助", "印象说明", "impressionhelp",
        }
        check(
            "所有命令与别名都被正则覆盖",
            all(any(re.search(re.escape(w), p) is not None for p in patterns) for w in expected_words),
            str([w for w in expected_words if not any(re.search(re.escape(w), p) for p in patterns)]),
        )
        view_pattern = next((p for p in patterns if "看印象" in p), "")
        add_pattern = next((p for p in patterns if "记印象" in p), "")
        check("印象支持省略斜杠", bool(view_pattern and re.match(view_pattern, "印象")))
        check("印象支持带斜杠", bool(view_pattern and re.match(view_pattern, "/印象")))
        check("普通句子不会误触印象命令", not bool(view_pattern and re.match(view_pattern, "我对你的印象很深")))
        check("记住印象支持带参数", bool(add_pattern and re.match(add_pattern, "记住印象 喜欢猫 #温柔")))
        search_pattern = next((p for p in patterns if "找印象" in p), "")
        timeline_pattern = next((p for p in patterns if "印象时间线" in p), "")
        check("找印象支持省略斜杠并带参数", bool(search_pattern and re.match(search_pattern, "找印象 喜欢猫")))
        check("印象时间线支持带斜杠和参数", bool(timeline_pattern and re.match(timeline_pattern, "/印象时间线 小明")))
        check("普通句子不会误触找印象", not bool(search_pattern and re.match(search_pattern, "我想找印象里的那个人")))

        check("注册了 on_llm_request 过滤器", len(mods["LLM_FILTERS"]) == 1)
        tools = mods["LLM_TOOL_MAP"]
        check(
            "注册了自主工具 remember/lookup/search",
            set(tools) >= {"remember_impression", "lookup_impression", "search_impression"},
            str(list(tools)),
        )

        # ---------- 初始化 + 首次联动导入 ----------
        plugin = cls(mods["astrbot.api.star"].Context(), {"enabled": True, "auto_bootstrap": False})
        check("数据目录仅在插件数据目录", plugin.data_dir == root / "plugin_data" / PLUGIN_NAME, str(plugin.data_dir))
        check("首次联动导入好感度笔记", plugin.store.get("10001") is not None)
        seeded = plugin.store.get("10001")
        check("导入概述取最后一条理由", seeded and seeded["summary"] == "觉得对方很真诚")
        check("导入保留 3 条笔记", seeded and len(seeded["notes"]) == 3)
        check("无笔记用户不导入", plugin.store.get("10006") is None)
        check("首次联动标记已写入", plugin.link_marker.is_file())
        marker_data = json.loads(plugin.link_marker.read_text(encoding="utf-8"))
        check("标记统计导入 1 人", marker_data.get("imported") == 1, str(marker_data))

        plugin2 = cls(mods["astrbot.api.star"].Context(), {"enabled": True, "auto_bootstrap": False})
        check("第二次启动不重复导入", plugin2.store.get("10001") is not None and plugin2.link_marker.is_file())

        # ---------- 查看 / 记住 / 设置 / 删除 ----------
        ev = AstrMessageEvent(message_str="印象", sender="10001", sender_name="小明")
        out, matched = await run_command(mods, plugin, ev, "印象")
        check("「印象」命令命中", matched and ev.stopped)
        check("查看自己的印象成功", "小明" in out and "觉得对方很真诚" in out, out)
        check("查看时显示好感度联动", "好感度联动" in out and "Lv.3" in out and "朋友" in out, out)
        check("查看时显示最近记得的事", "最近记得的事" in out and "喜欢猫" in out, out)

        ev = AstrMessageEvent(message_str="印象 10006", sender="10001")
        out, _ = await run_command(mods, plugin, ev, "印象 10006")
        check("查看无印象的人", "还没有形成清晰的印象" in out, out)
        check("无印象也显示好感度关系", "Lv.1" in out and "陌生" in out, out)

        ev = AstrMessageEvent(message_str="记住印象 喜欢猫 #温柔 #夜猫子", sender="10002", sender_name="小红")
        out, matched = await run_command(mods, plugin, ev, "记住印象 喜欢猫 #温柔 #夜猫子")
        rec = plugin.store.get("10002")
        check("「记住印象」命令命中并保存", matched and rec is not None and rec["summary"] == "喜欢猫", out)
        check("井号标签被提取", rec is not None and rec["tags"] == ["温柔", "夜猫子"], str(rec))
        check("普通用户给自己记印象允许", "记下了：喜欢猫" in out, out)

        ev = AstrMessageEvent(message_str="记住印象", sender="10002")
        out, _ = await run_command(mods, plugin, ev, "记住印象")
        check("缺少内容时提示用法", "用法" in out, out)

        ev = AstrMessageEvent(message_str="设置印象 10003 说话很直", sender="10001", admin=False)
        out, _ = await run_command(mods, plugin, ev, "设置印象 10003 说话很直")
        check("普通成员不能设置他人印象", "只有管理员能用" in out, out)

        ev = AstrMessageEvent(message_str="设置印象 10003 说话很直", sender="10001", admin=True)
        out, _ = await run_command(mods, plugin, ev, "设置印象 10003 说话很直")
        rec = plugin.store.get("10003")
        check("管理员设置他人印象", "已把对" in out and rec is not None and rec["summary"] == "说话很直", out)
        check("设置时按 QQ 解析目标", rec is not None and rec.get("name") == "10003", str(rec))

        # 实时合并：好感度新增笔记不需要手动同步就能看到，但不会写进印象文件
        aff_payload = json.loads(affection_path.read_text(encoding="utf-8"))
        aff_payload["users"].setdefault("10003", {"name": "10003", "points": 20, "agent_notes": []})
        aff_payload["users"]["10003"]["agent_notes"].append(
            {"delta": 1, "note": "好感度实时新笔记", "at": 700.0}
        )
        affection_path.write_text(json.dumps(aff_payload, ensure_ascii=False), encoding="utf-8")
        ev = AstrMessageEvent(message_str="印象 10003", sender="10001", admin=True)
        out, _ = await run_command(mods, plugin, ev, "印象 10003")
        check("查看时实时合并好感度新笔记", "好感度实时新笔记" in out, out)
        check(
            "实时合并不会写入印象档案",
            not any("好感度实时新笔记" in str(n) for n in plugin.store.get("10003")["notes"]),
            str(plugin.store.get("10003")),
        )

        ev = AstrMessageEvent(
            message_str="设置印象 很会画画",
            components=[At(qq="10004", name="画画的人")],
            sender="10001",
            admin=True,
        )
        out, _ = await run_command(mods, plugin, ev, "设置印象 很会画画")
        rec = plugin.store.get("10004")
        check("管理员通过 @ 设置他人印象", rec is not None and rec["summary"] == "很会画画", out)
        check("@ 目标名字被使用", rec is not None and rec.get("name") == "画画的人", str(rec))

        ev = AstrMessageEvent(
            message_str="设置印象 给自己的印象",
            components=[At(qq="99999", name="机器人自己")],
            sender="10002",
            admin=False,
        )
        out, _ = await run_command(mods, plugin, ev, "设置印象 给自己的印象")
        check("At 自己会被忽略，普通成员不能用来设置", "用法" in out or "只有管理员能用" in out, out)

        ev = AstrMessageEvent(
            message_str="印象",
            components=[Reply(sender_id="10005", sender_nickname="小刚")],
            sender="10002",
        )
        plugin.store.observe("10005", "小刚", "很幽默", now=3000.0)
        out, _ = await run_command(mods, plugin, ev, "印象")
        check("回复消息可查看对方印象", "很幽默" in out and "10005" in out, out)

        ev = AstrMessageEvent(
            message_str="印象 @小明",
            components=[At(qq="10001", name="小明")],
            sender="10002",
        )
        out, _ = await run_command(mods, plugin, ev, "印象 @小明")
        check("按 @ 查看别人印象", "觉得对方很真诚" in out and "小明" in out, out)

        ev = AstrMessageEvent(message_str="印象 小明", sender="10002")
        out, _ = await run_command(mods, plugin, ev, "印象 小明")
        check("按昵称查看别人印象", "觉得对方很真诚" in out, out)

        # 忘掉
        ev = AstrMessageEvent(message_str="忘掉印象", sender="10002", sender_name="小红")
        out, _ = await run_command(mods, plugin, ev, "忘掉印象")
        check("忘掉自己的印象", "忘掉了对 小红 的印象" in out, out)
        check("忘掉后记录消失", plugin.store.get("10002") is None)

        plugin.store.observe("10002", "小红", "重新记一下", now=4000.0)
        ev = AstrMessageEvent(message_str="忘掉印象 10001", sender="10002", admin=False)
        out, _ = await run_command(mods, plugin, ev, "忘掉印象 10001")
        check("普通成员不能删别人印象", "只有管理员能删别人的印象" in out, out)
        ev = AstrMessageEvent(message_str="忘掉印象 10001", sender="10002", admin=True)
        out, _ = await run_command(mods, plugin, ev, "忘掉印象 10001")
        check("管理员能删别人印象", "忘掉了对 小明 的印象" in out and plugin.store.get("10001") is None, out)

        # 列表与同步
        ev = AstrMessageEvent(message_str="印象列表", sender="10002", admin=False)
        out, _ = await run_command(mods, plugin, ev, "印象列表")
        check("普通成员默认看不到列表", "只有管理员能看" in out, out)
        ev = AstrMessageEvent(message_str="印象列表", sender="10002", admin=True)
        out, _ = await run_command(mods, plugin, ev, "印象列表")
        check("管理员能查看列表", "【印象列表】" in out and "说话很直" in out, out)

        aff_payload = json.loads(affection_path.read_text(encoding="utf-8"))
        aff_payload["users"]["10007"] = {
            "name": "新来的",
            "points": 20,
            "agent_notes": [{"delta": 1, "note": "新用户留下的印象", "at": 500.0}],
        }
        affection_path.write_text(json.dumps(aff_payload, ensure_ascii=False), encoding="utf-8")
        ev = AstrMessageEvent(message_str="印象同步", sender="10002", admin=False)
        out, _ = await run_command(mods, plugin, ev, "印象同步")
        check("普通成员不能用印象同步", "只有管理员能用" in out, out)
        ev = AstrMessageEvent(message_str="印象同步", sender="10002", admin=True)
        out, _ = await run_command(mods, plugin, ev, "印象同步")
        check("管理员同步补导新印象", "同步到 2 条新印象" in out, out)
        check("被同步用户记录存在", plugin.store.get("10007") is not None)
        check("被删掉但有旧笔记的用户被补导", plugin.store.get("10001") is not None)

        # 同步合并已有用户的新笔记
        aff_payload = json.loads(affection_path.read_text(encoding="utf-8"))
        aff_payload["users"]["10001"]["agent_notes"].append(
            {"delta": 1, "note": "同步合并的新笔记", "at": 600.0}
        )
        affection_path.write_text(json.dumps(aff_payload, ensure_ascii=False), encoding="utf-8")
        ev = AstrMessageEvent(message_str="印象同步", sender="10002", admin=True)
        out, _ = await run_command(mods, plugin, ev, "印象同步")
        check("已有用户同步合并新笔记", "合并 1 条新笔记" in out, out)
        merged_rec = plugin.store.get("10001")
        check(
            "合并后的笔记已落盘",
            merged_rec is not None and any("同步合并的新笔记" in n.get("text", "") for n in merged_rec["notes"]),
            str(merged_rec),
        )

        # 找印象 / 印象时间线
        ev = AstrMessageEvent(message_str="找印象 喜欢猫", sender="10002", admin=False)
        out, _ = await run_command(mods, plugin, ev, "找印象 喜欢猫")
        check("普通成员默认不能用找印象", "只有管理员能搜索" in out, out)
        ev = AstrMessageEvent(message_str="找印象 喜欢猫", sender="10002", admin=True)
        out, _ = await run_command(mods, plugin, ev, "找印象 喜欢猫")
        check("管理员能按关键词找印象", "小明" in out and "喜欢猫" in out, out)
        ev = AstrMessageEvent(message_str="找印象 不存在的词", sender="10002", admin=True)
        out, _ = await run_command(mods, plugin, ev, "找印象 不存在的词")
        check("找印象无结果时提示", "没有找到" in out, out)
        ev = AstrMessageEvent(message_str="印象时间线 10001", sender="10002", admin=True)
        out, _ = await run_command(mods, plugin, ev, "印象时间线 10001")
        check("印象时间线显示全部记录", "【印象时间线】" in out and "同步合并的新笔记" in out, out)
        ev = AstrMessageEvent(message_str="印象时间线", sender="10002", sender_name="小红")
        out, _ = await run_command(mods, plugin, ev, "印象时间线")
        check("印象时间线默认看自己", "【印象时间线】" in out and "小红" in out, out)

        # 帮助
        ev = AstrMessageEvent(message_str="印象帮助", sender="10002")
        out, _ = await run_command(mods, plugin, ev, "印象帮助")
        check(
            "帮助列出所有命令",
            all(
                k in out
                for k in (
                    "印象",
                    "记住印象",
                    "设置印象",
                    "忘掉印象",
                    "印象列表",
                    "印象同步",
                    "印象标签",
                    "印象统计",
                    "印象初始化",
                    "找印象",
                    "印象时间线",
                )
            ),
        )

        # ---------- 提示词注入 ----------
        ev = AstrMessageEvent(message_str="你好", sender="10001", sender_name="小明")
        req = types.SimpleNamespace(extra_user_content_parts=[])
        await mods["LLM_FILTERS"][0](plugin, ev, req)
        injected = "\n".join(getattr(p, "text", "") for p in req.extra_user_content_parts)
        check("提示词被注入", "<impression_context>" in injected, injected)
        check("注入包含印象概述", "觉得对方很真诚" in injected, injected)
        check("注入包含好感度关系", "好感度插件里" in injected and "Lv.3" in injected and "朋友" in injected, injected)
        check("注入包含自主工具说明", "remember_impression" in injected and "adjust_affection" in injected, injected)
        check(
            "注入内容标记为临时不写入历史",
            bool(req.extra_user_content_parts)
            and all(getattr(p, "temp", False) for p in req.extra_user_content_parts),
            str(req.extra_user_content_parts),
        )

        plugin.config["inject_relation"] = False
        req_no_rel = types.SimpleNamespace(extra_user_content_parts=[])
        await mods["LLM_FILTERS"][0](plugin, ev, req_no_rel)
        injected_no_rel = "\n".join(getattr(p, "text", "") for p in req_no_rel.extra_user_content_parts)
        check("关闭关系注入后仍注入印象", "<impression_context>" in injected_no_rel and "觉得对方很真诚" in injected_no_rel, injected_no_rel)
        check("关闭关系注入后不注入好感度关系", "好感度插件里" not in injected_no_rel, injected_no_rel)
        plugin.config["inject_relation"] = True

        plugin.config["inject_prompt"] = False
        req2 = types.SimpleNamespace(extra_user_content_parts=[])
        await mods["LLM_FILTERS"][0](plugin, ev, req2)
        check("关闭注入后不添加内容", len(req2.extra_user_content_parts) == 0)
        plugin.config["inject_prompt"] = True

        # ---------- 自主工具 ----------
        ev = AstrMessageEvent(message_str="", sender="10003", sender_name="阿杰")
        out = await tools["remember_impression"](plugin, ev, "做事很认真", "认真,可靠")
        check("remember_impression 保存成功", "已经把对" in out and "做事很认真" in out, out)
        rec = plugin.store.get("10003")
        check("工具写入的概述与标签", rec is not None and rec["summary"] == "做事很认真" and "认真" in rec["tags"], str(rec))
        check("工具写入来源标记为 llm", rec is not None and rec["notes"][-1]["source"] == "llm", str(rec))

        out = await tools["lookup_impression"](plugin, ev, "")
        check("lookup_impression 查当前人", "做事很认真" in out, out)
        out = await tools["lookup_impression"](plugin, ev, "10001")
        check("lookup_impression 按 QQ 查到别人印象", "觉得对方很真诚" in out, out)
        out = await tools["lookup_impression"](plugin, ev, "不存在的人")
        check("lookup_impression 找不到人时返回错误", "没有找到" in out, out)

        out = await tools["search_impression"](plugin, ev, "做事", 5)
        check("search_impression 默认仅管理员", "只有管理员" in out, out)
        admin_ev = AstrMessageEvent(message_str="", sender="10003", sender_name="阿杰", admin=True)
        out = await tools["search_impression"](plugin, admin_ev, "做事", 5)
        check("search_impression 管理员能搜索", "阿杰" in out and "做事很认真" in out, out)
        out = await tools["search_impression"](plugin, admin_ev, "", 5)
        check("search_impression 空关键词提示", "关键词" in out, out)

        plugin.config["agent_tools"] = False
        out = await tools["remember_impression"](plugin, ev, "不该写入", "")
        check("关闭 agent_tools 后工具拒绝写入", "未开启" in out, out)
        plugin.config["agent_tools"] = True

        # 配置边界
        plugin.config.update({"max_notes": 9999, "max_chars": 1, "max_tags": 999, "list_limit": -5})
        settings = plugin._settings()
        check("配置上限被钳制", settings.max_notes == 100 and settings.max_chars == 8 and settings.max_tags == 20 and settings.list_limit == 1, str(settings))
        plugin.config.update({"max_notes": 20, "max_chars": 120, "max_tags": 8, "list_limit": 15})

        # 关闭联动
        plugin.config["link_affection"] = False
        ev = AstrMessageEvent(message_str="印象 10003", sender="10001", admin=True)
        out, _ = await run_command(mods, plugin, ev, "印象 10003")
        check("关闭联动后仍能查看印象", "做事很认真" in out and "好感度联动" not in out, out)
        plugin.config["link_affection"] = True

        # 总开关关闭
        plugin.config["enabled"] = False
        ev = AstrMessageEvent(message_str="印象", sender="10003")
        out, _ = await run_command(mods, plugin, ev, "印象")
        check("总开关关闭时拒绝", "关掉了" in out, out)
        out = await tools["remember_impression"](plugin, ev, "不该写入", "")
        check("总开关关闭时工具拒绝", "关掉" in out, out)
        plugin.config["enabled"] = True

        # ---------- 单独使用（没有好感度插件） ----------
        standalone_root = root / "standalone"
        mods["state"]["root"] = standalone_root
        standalone = cls(
            mods["astrbot.api.star"].Context(),
            {"enabled": True, "link_affection": True, "auto_bootstrap": False},
        )
        check("单独使用时没有联动标记", not standalone.link_marker.exists())
        ev = AstrMessageEvent(message_str="记住印象 喜欢安静的夜晚 #独立", sender="20001", sender_name="独立用户")
        out, _ = await run_command(mods, standalone, ev, "记住印象 喜欢安静的夜晚 #独立")
        check("单独使用可记住印象", "记下了：喜欢安静的夜晚" in out, out)
        ev = AstrMessageEvent(message_str="印象", sender="20001", sender_name="独立用户")
        out, _ = await run_command(mods, standalone, ev, "印象")
        check("单独使用可查看且无联动行", "喜欢安静的夜晚" in out and "好感度联动" not in out, out)

        req3 = types.SimpleNamespace(extra_user_content_parts=[])
        await mods["LLM_FILTERS"][0](standalone, AstrMessageEvent(message_str="你好", sender="20001", sender_name="独立用户"), req3)
        injected = "\n".join(getattr(p, "text", "") for p in req3.extra_user_content_parts)
        check("单独使用时提示词正常注入", "喜欢安静的夜晚" in injected and "好感度插件里" not in injected, injected)

        # ---------- v2.0.0：新增命令 ----------
        ev = AstrMessageEvent(message_str="印象标签 认真", sender="10002", admin=False)
        out, matched = await run_command(mods, plugin, ev, "印象标签 认真")
        check("普通成员默认不能用印象标签", matched and "只有管理员能看" in out, out)
        ev = AstrMessageEvent(message_str="印象标签 认真", sender="10002", admin=True)
        out, matched = await run_command(mods, plugin, ev, "印象标签 认真")
        check("管理员能按标签查印象", matched and "【印象标签】" in out and "阿杰" in out, out)
        ev = AstrMessageEvent(message_str="印象标签 不存在", sender="10002", admin=True)
        out, _ = await run_command(mods, plugin, ev, "印象标签 不存在")
        check("印象标签无结果提示", "没有找到" in out, out)

        ev = AstrMessageEvent(message_str="印象统计", sender="10002", admin=False)
        out, matched = await run_command(mods, plugin, ev, "印象统计")
        check("普通成员默认不能用印象统计", matched and "只有管理员能看" in out, out)
        ev = AstrMessageEvent(message_str="印象统计", sender="10002", admin=True)
        out, matched = await run_command(mods, plugin, ev, "印象统计")
        check("管理员能查看印象统计", matched and "【印象统计】" in out and "已记住人数" in out, out)

        ev = AstrMessageEvent(message_str="印象初始化", sender="10002", admin=False)
        out, matched = await run_command(mods, plugin, ev, "印象初始化")
        check("普通成员不能印象初始化", matched and "只有管理员能用" in out, out)
        ev = AstrMessageEvent(message_str="印象初始化", sender="10002", admin=True)
        out, matched = await run_command(mods, plugin, ev, "印象初始化")
        check("管理员能补全初始印象", matched and "初始印象生成完成" in out, out)

        # ---------- v2.0.0：首次安装自动后台生成初始印象 ----------
        boot_root = root / "boot"
        (boot_root / "plugin_data" / "astrbot_plugin_affection").mkdir(parents=True)
        (boot_root / "plugin_data" / "astrbot_plugin_impression").mkdir(parents=True)
        now_iso = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S")
        con = sqlite3.connect(boot_root / "data_v4.db")
        con.execute(
            "CREATE TABLE platform_message_history "
            "(sender_id TEXT, sender_name TEXT, content TEXT, created_at TEXT)"
        )
        con.execute(
            "INSERT INTO platform_message_history VALUES (?,?,?,?)",
            ("30001", "阿青", f"[{now_iso}] 阿青(ID:30001): 喜欢猫", now_iso),
        )
        con.commit()
        con.close()
        mods["state"]["root"] = boot_root
        mods["state"]["llm_calls"] = 0
        boot_plugin = cls(
            mods["astrbot.api.star"].Context(),
            {"enabled": True, "auto_bootstrap": True, "bootstrap_provider_id": "test-provider"},
        )
        if boot_plugin._bootstrap_task is None:
            await boot_plugin.on_astrbot_loaded()
        if boot_plugin._bootstrap_task is not None:
            await boot_plugin._bootstrap_task
        boot_rec = boot_plugin.store.get("30001")
        check(
            "首次安装自动生成初始印象",
            boot_rec is not None and boot_rec["summary"] == "模型生成的初始印象",
            str(boot_rec),
        )
        check("首次自动初始化调用模型", mods["state"].get("llm_calls", 0) >= 1, str(mods["state"]))
        check("自动初始化标记已写入", boot_plugin.bootstrap_marker.is_file())

        # 恢复默认根目录，避免影响临时清理
        mods["state"]["root"] = root

    print(f"\n结果：{PASS} 通过，{FAIL} 失败")
    return 1 if FAIL else 0


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main_async()))
