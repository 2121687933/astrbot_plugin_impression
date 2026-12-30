"""离线自检：只测 store / linkage，不依赖 AstrBot。"""

from __future__ import annotations

import asyncio
import json
import sqlite3
import sys
import tempfile
import time
from datetime import datetime, timezone
from pathlib import Path

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8")  # type: ignore[union-attr]

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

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


def main() -> int:
    from impression.linkage import (
        affection_file,
        affection_notes,
        load_affection,
        merge_notes,
        merged_record,
        relation_for,
        relation_title,
        seed_from_affection,
        sync_from_affection,
    )
    from impression.store import ImpressionStore, clean_notes, clean_text, merge_tags, parse_tags
    from impression.bootstrap import (
        bootstrap_impressions,
        build_profile_prompt,
        clean_message_snippet,
        extract_message_text,
        fallback_profile,
        parse_profile_response,
        read_marker,
        scan_recent_history,
    )

    # ---------- 文本工具 ----------
    check("clean_text 去空白", clean_text("  喜欢   猫  ") == "喜欢 猫")
    check("clean_text 截断", clean_text("abcdefghij", max_chars=5) == "abcde")
    check("clean_text 拒绝空", clean_text("   ") == "")
    check("parse_tags 支持井号", parse_tags("#温柔 #猫") == ["温柔", "猫"])
    check("parse_tags 支持分隔符", parse_tags("温柔、猫, 话少") == ["温柔", "猫", "话少"])
    check("parse_tags 去重并限制", parse_tags("a a b c", max_tags=2) == ["a", "b"])
    check("merge_tags 保留已有", merge_tags(["a"], ["b", "a"], max_tags=5) == ["a", "b"])
    check("merge_tags 限制数量", merge_tags(["a", "b"], ["c"], max_tags=2) == ["a", "b"])

    with tempfile.TemporaryDirectory() as td:
        root = Path(td)
        data = root / "plugin_data" / "astrbot_plugin_impression"
        data.mkdir(parents=True)
        path = data / "impressions.json"
        store = ImpressionStore(path)

        # ---------- 空仓库 ----------
        check("新仓库为空", store.count() == 0 and store.list() == [] and store.get("10001") is None)
        check("空仓库按名查找为空", store.find_by_name("小明") == [])

        # ---------- observe ----------
        rec = store.observe(
            "10001", "小明", "喜欢猫，说话温柔", tags=["温柔", "猫"], source="manual", now=1000.0
        )
        check("新建印象概述正确", rec["summary"] == "喜欢猫，说话温柔")
        check("新建印象标签正确", rec["tags"] == ["温柔", "猫"])
        check("新建印象有一条笔记", len(rec["notes"]) == 1)
        check("新建印象计数为 1", rec["update_count"] == 1)
        check("落盘文件存在", path.is_file())
        check("仓库计数为 1", store.count() == 1)

        rec = store.observe(
            "10001", "小明", "今天说想去看海", tags=["旅行"], source="llm", now=2000.0
        )
        check("追加后概述取最新", rec["summary"] == "今天说想去看海")
        check("追加后标签合并", rec["tags"] == ["温柔", "猫", "旅行"])
        check("追加后笔记 2 条", len(rec["notes"]) == 2)
        check("追加后更新计数 2", rec["update_count"] == 2)
        check("笔记时间记录正确", rec["notes"][0]["at"] == 1000.0 and rec["notes"][1]["at"] == 2000.0)

        store.observe("10001", "小明", "今天说想去看海", now=2500.0)
        rec = store.get("10001")
        check("相同笔记不重复", len(rec["notes"]) == 2)
        check("重复笔记仍更新概述", rec["summary"] == "今天说想去看海")

        store.observe("10002", "小红", "写代码很厉害", tags=["技术", "猫"], now=3000.0)
        rec2 = store.get("10002")
        check("传入标签正确", rec2["tags"] == ["技术", "猫"])

        try:
            store.observe("10003", "阿杰", "   ", now=3500.0)
            empty_rejected = False
        except ValueError:
            empty_rejected = True
        check("空内容报错且不创建", empty_rejected and store.get("10003") is None)

        long_store = ImpressionStore(data / "long.json")
        long_rec = long_store.observe(
            "10009", "长名字", "x" * 500, now=1000.0, max_chars=20
        )
        check("超长内容被截断", len(long_rec["summary"]) == 20)

        limit_store = ImpressionStore(data / "limit.json")
        for i in range(5):
            limit_store.observe("10009", "长名字", f"第{i}条", now=1000.0 + i, max_notes=3)
        lr = limit_store.get("10009")
        check("笔记条数受限", len(lr["notes"]) == 3)
        check("保留最新的笔记", [n["text"] for n in lr["notes"]] == ["第2条", "第3条", "第4条"])

        tag_store = ImpressionStore(data / "tag.json")
        tr = tag_store.observe("10009", "长名字", "内容", tags="a,b,c,d", now=1.0, max_tags=2)
        check("标签数量受限", tr["tags"] == ["a", "b"])

        # ---------- 查询与列表 ----------
        check("按昵称子串查找", {x["uid"] for x in store.find_by_name("小")} == {"10001", "10002"})
        check("按昵称无匹配返回空", store.find_by_name("XIAO") == [])
        check("按 QQ 号查找", [x["uid"] for x in store.find_by_name("10001")] == ["10001"])
        listed = store.list(limit=1)
        check("list 限制条数", len(listed) == 1)
        check("list 按最近更新排序", listed[0]["uid"] == "10002")
        check("list 摘要字段存在", listed[0]["summary"] == "写代码很厉害")

        reloaded = ImpressionStore(path)
        check("重新加载数据保留", reloaded.count() == 2 and reloaded.get("10001")["summary"] == "今天说想去看海")

        # ---------- import_seed ----------
        seed_ok = reloaded.import_seed(
            "10004",
            "小刚",
            [
                {"text": "以前很内向", "at": 1000.0, "source": "affection"},
                {"text": "后来变得开朗", "at": 2000.0, "source": "affection"},
            ],
            source="affection",
            now=4000.0,
        )
        seed = reloaded.get("10004")
        check("种子导入新建成功", seed_ok is True and seed is not None)
        check("种子导入概述取最后一条", seed["summary"] == "后来变得开朗")
        check("种子导入笔记 2 条", len(seed["notes"]) == 2)
        check("种子导入带来源", seed["notes"][0]["source"] == "affection")
        check(
            "种子导入不会覆盖已有",
            reloaded.import_seed("10001", "小明", [{"text": "覆盖", "at": 5000.0}], now=5000.0) is False,
        )
        check("已有印象保持原样", reloaded.get("10001")["summary"] == "今天说想去看海")

        # ---------- 删除 ----------
        check("forget 返回 True", store.forget("10002") is True)
        check("forget 后消失", store.get("10002") is None and store.count() == 1)
        check("forget 不存在返回 False", store.forget("99999") is False)

        # ---------- 损坏文件容错 ----------
        bad = data / "bad.json"
        bad.write_text("不是JSON", encoding="utf-8")
        bad_store = ImpressionStore(bad)
        check("损坏文件按空仓库处理", bad_store.count() == 0)

        # ---------- 好感度联动：纯函数 ----------
        cases = [
            (0, 1, "陌生"),
            (15, 2, "面熟"),
            (40, 3, "朋友"),
            (80, 4, "好友"),
            (130, 5, "熟络"),
            (200, 6, "亲近"),
            (300, 7, "特别亲密"),
            (450, 8, "心意相通"),
            (650, 9, "命中注定"),
            (900, 10, "此生唯一"),
            (1250, 11, "灵魂伴侣"),
            (1700, 12, "永恒羁绊"),
            (-1, -1, "别扭"),
            (-15, -1, "别扭"),
            (-16, -2, "冷淡"),
            (-60, -2, "冷淡"),
            (-61, -3, "讨厌"),
            (-150, -3, "讨厌"),
            (-151, -4, "仇视"),
            (-400, -4, "仇视"),
            (-401, -5, "憎恨"),
            (-800, -5, "憎恨"),
            (-801, -6, "不共戴天"),
            (-1600, -6, "不共戴天"),
        ]
        for pts, lv, title in cases:
            got = relation_title(pts)
            check(
                f"等级 {pts} -> Lv.{lv} {title}",
                got["points"] == pts and got["level"] == lv and got["title"] == title,
                str(got),
            )

        aff_dir = root / "plugin_data" / "astrbot_plugin_affection"
        aff_dir.mkdir(parents=True)
        aff_path = aff_dir / "affection.json"
        aff_payload = {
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
                    "last_agent_delta": 2,
                    "last_mood_label": "开心",
                    "last_mood_delta": 1,
                },
                "10006": {"name": "没笔记", "points": 10, "agent_notes": []},
            },
        }
        original = json.dumps(aff_payload, ensure_ascii=False, indent=2)
        aff_path.write_text(original, encoding="utf-8")

        check("affection_file 指向同级插件数据", affection_file(data) == aff_path)
        loaded = load_affection(aff_path)
        check("load_affection 读出 2 人", len(loaded) == 2)
        check("load_affection 缺失文件返回空", load_affection(root / "nope.json") == {})
        bad_aff = data / "bad_aff.json"
        bad_aff.write_text("{bad", encoding="utf-8")
        check("load_affection 损坏文件返回空", load_affection(bad_aff) == {})
        notes = affection_notes(aff_payload["users"]["10001"])
        check(
            "affection_notes 提取并去重",
            [n["text"] for n in notes] == ["今天聊得很开心", "喜欢猫", "觉得对方很真诚"],
        )
        check("affection_notes 保留来源", all(n["source"] == "affection" for n in notes))
        check("affection_notes 无笔记返回空", affection_notes({"name": "x"}) == [])
        relation = relation_for(data, "10001")
        check(
            "relation_for 返回关系",
            relation is not None
            and relation["points"] == 42
            and relation["level"] == 3
            and relation["title"] == "朋友",
            str(relation),
        )
        check("relation_for 查不到返回 None", relation_for(data, "404") is None)

        imp_store = ImpressionStore(root / "plugin_data" / "astrbot_plugin_impression" / "seed_test.json")
        result = seed_from_affection(imp_store, data, max_notes=20, max_chars=120, max_tags=8)
        check(
            "seed_from_affection 返回统计",
            result["users"] == 2
            and result["with_notes"] == 1
            and result["imported"] == 1
            and result["skipped"] == 0,
            str(result),
        )
        seeded = imp_store.get("10001")
        check("seed 导入成功且概述取最后一条", seeded is not None and seeded["summary"] == "觉得对方很真诚")
        check("只导入有笔记的新用户", imp_store.get("10006") is None)
        again = seed_from_affection(imp_store, data, max_notes=20, max_chars=120, max_tags=8)
        check("seed 第二次跳过已有", again["imported"] == 0 and again["skipped"] == 1, str(again))
        check("导入不修改好感度文件", aff_path.read_text(encoding="utf-8") == original)

        # ---------- 笔记整理 / 搜索 / 合并 / 时间线基础 ----------
        cleaned = clean_notes(
            [
                {"text": "  喜欢猫  ", "at": 2.0, "source": "manual"},
                {"text": "喜欢猫", "at": 3.0, "source": "llm"},
                " 喜欢猫 ",
                {"text": "", "at": 4.0},
                {"text": "x" * 20, "at": 5.0},
            ],
            max_chars=10,
            max_notes=5,
        )
        check(
            "clean_notes 去重、清理并截断",
            len(cleaned) == 2 and cleaned[0]["text"] == "喜欢猫" and cleaned[1]["text"] == "x" * 10,
            str(cleaned),
        )
        check("clean_notes 保留条目", cleaned[0]["at"] == 2.0 and cleaned[0]["source"] == "manual", str(cleaned))

        store.observe("10002", "小红", "喜欢安静", tags=["猫"], now=10.0)
        found = imp_store.search("喜欢猫")
        check("search 能搜到笔记内容", len(found) == 1 and found[0]["uid"] == "10001", str(found))
        check("search 结果包含匹配内容", found and any("喜欢猫" in m for m in found[0]["matches"]), str(found))
        check("search 搜标签", len(imp_store.search("猫")) >= 1)
        check("search 空关键词返回空", imp_store.search("  ") == [])

        future = time.time() + 100
        merged_count = imp_store.merge_from_affection(
            "10001",
            "小明",
            [
                {"text": "喜欢猫", "at": 1.0, "source": "affection"},
                {"text": "今天心情很好", "at": future, "source": "affection"},
                {"text": "今天心情很好", "at": future + 1, "source": "affection"},
            ],
            max_notes=20,
            max_chars=120,
        )
        check("merge_from_affection 只追加新笔记", merged_count == 1, str(merged_count))
        merged_rec = imp_store.get("10001")
        check(
            "merge 更新概述为最新笔记",
            merged_rec is not None and merged_rec["summary"] == "今天心情很好",
            str(merged_rec),
        )

        pair = merge_notes(
            [{"text": "a", "at": 1.0, "source": "llm"}],
            [{"text": "A", "at": 2.0, "source": "affection"}, {"text": "b", "at": 3.0, "source": "affection"}],
            max_notes=5,
            max_chars=20,
        )
        check("merge_notes 去重且保留全部", [x["text"] for x in pair] == ["a", "b"], str(pair))
        check("merge_notes 限制数量", len(merge_notes(["a", "b", "c"], ["d"], max_notes=2)) == 2)

        rel = relation_for(data, "10001")
        check(
            "relation_for 带最近关系变化",
            rel is not None and rel["last_agent_reason"] == "觉得对方很真诚" and rel["last_agent_delta"] == 2,
            str(rel),
        )

        # 同步：已有用户合并新笔记
        payload = json.loads(aff_path.read_text(encoding="utf-8"))
        payload["users"]["10001"]["agent_notes"].append(
            {"delta": 1, "note": "同步新增的笔记", "at": 50.0}
        )
        aff_path.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
        synced = sync_from_affection(imp_store, data, max_notes=20, max_chars=120, max_tags=8)
        check("sync_from_affection 合并已有用户新笔记", synced["merged"] == 1 and synced["merged_notes"] == 1, str(synced))
        synced2 = sync_from_affection(imp_store, data, max_notes=20, max_chars=120, max_tags=8)
        check("sync 第二次不重复合并", synced2["merged_notes"] == 0, str(synced2))

        # 实时合并：不落盘
        payload["users"]["10001"]["agent_notes"].append(
            {"delta": 1, "note": "实时叠加的笔记", "at": 60.0}
        )
        aff_path.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
        before = json.dumps(imp_store.get("10001"), ensure_ascii=False)
        live = merged_record(imp_store.get("10001"), "10001", data, max_notes=20, max_chars=120)
        check("merged_record 实时并入新笔记", live is not None and any("实时叠加的笔记" in n["text"] for n in live["notes"]), str(live))
        check("merged_record 不修改存档", before == json.dumps(imp_store.get("10001"), ensure_ascii=False))
        overlay = merged_record(None, "10001", data, max_notes=20, max_chars=120)
        check("merged_record 无本地记录时生成临时视图", overlay is not None and overlay.get("overlay") is True)
        check("merged_record 关闭联动时返回原记录", merged_record(None, "10006", data) is None)

        # ---------- v2.0.0：存储扩展 / 自动初始化 ----------
        stored = store.seed_profile(
            "10010",
            "小新",
            "新来的朋友",
            tags=["新朋友"],
            notes=[{"text": "第一次来", "at": 1.0}],
            source="init",
            now=5000.0,
        )
        seeded_new = store.get("10010")
        check(
            "seed_profile 创建初始印象",
            stored is True and seeded_new is not None and seeded_new["summary"] == "新来的朋友",
            str(seeded_new),
        )
        check(
            "seed_profile 标记首次初始化来源",
            seeded_new is not None and seeded_new["notes"][0]["source"] == "init",
            str(seeded_new),
        )
        check(
            "seed_profile 不覆盖已有印象",
            store.seed_profile("10010", "小新", "覆盖内容", now=6000.0) is False
            and store.get("10010")["summary"] == "新来的朋友",
        )
        check(
            "find_by_tag 按标签查找",
            [r["uid"] for r in store.find_by_tag("新朋友")] == ["10010"],
            str(store.find_by_tag("新朋友")),
        )
        store_stats = store.stats()
        check(
            "stats 统计人数与来源",
            store_stats.get("users", 0) >= 1 and store_stats.get("sources", {}).get("init", 0) >= 1,
            str(store_stats),
        )

        check(
            "extract_message_text 去前缀和注入块",
            extract_message_text(
                "[2026-12-30 周三 16:00:00] 小明(ID:123): 你好\n<affection_context>x</affection_context>"
            )
            == "你好",
        )
        check("clean_message_snippet 过滤指令", clean_message_snippet("  /印象  ") == "")
        parsed = parse_profile_response(
            '```json\n{"summary":"喜欢猫","tags":["温柔"],"notes":["养了一只猫"]}\n```'
        )
        check(
            "parse_profile_response 解析 JSON",
            parsed is not None
            and parsed["summary"] == "喜欢猫"
            and parsed["tags"] == ["温柔"]
            and parsed["notes"][0]["text"] == "养了一只猫",
            str(parsed),
        )
        check("parse_profile_response 无效返回 None", parse_profile_response("not json") is None)

        relation_view = {"points": 40, "level": 3, "title": "朋友"}
        fallback = fallback_profile("小明", ["喜欢猫"], relation_view, [], now=1000.0)
        check(
            "fallback_profile 包含聊天与关系",
            "喜欢猫" in fallback["summary"] and "朋友" in fallback["tags"],
            str(fallback),
        )
        check(
            "fallback_profile 笔记标记 init",
            fallback["notes"] and fallback["notes"][0]["source"] == "init",
            str(fallback),
        )
        sys_prompt, user_prompt = build_profile_prompt(
            "小明", "123", ["喜欢猫"], relation_view, []
        )
        check(
            "build_profile_prompt 包含人物与片段",
            "小明" in user_prompt and "喜欢猫" in user_prompt and "summary" in sys_prompt,
        )

        boot_root = root / "boot"
        boot_data = boot_root / "plugin_data" / "astrbot_plugin_impression"
        boot_data.mkdir(parents=True)
        boot_aff = boot_root / "plugin_data" / "astrbot_plugin_affection"
        boot_aff.mkdir(parents=True)
        (boot_aff / "affection.json").write_text(
            json.dumps(
                {
                    "users": {
                        "30001": {
                            "name": "阿青",
                            "points": 42,
                            "agent_notes": [{"note": "喜欢猫", "at": 1.0}],
                        }
                    }
                },
                ensure_ascii=False,
            ),
            encoding="utf-8",
        )
        now_iso = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S")
        con = sqlite3.connect(boot_root / "data_v4.db")
        con.execute(
            "CREATE TABLE platform_message_history "
            "(sender_id TEXT, sender_name TEXT, content TEXT, created_at TEXT)"
        )
        con.executemany(
            "INSERT INTO platform_message_history VALUES (?,?,?,?)",
            [
                ("30001", "阿青", f"[{now_iso}] 阿青(ID:30001): 喜欢猫", now_iso),
                ("30001", "阿青", "/印象", now_iso),
                ("bot", "bot", "你好", now_iso),
                ("30002", "阿白", f"[{now_iso}] 阿白(ID:30002): 今天很开心", now_iso),
                ("30003", "旧用户", f"[2020-01-01 00:00:00] 旧用户(ID:30003): 旧消息", "2020-01-01 00:00:00"),
            ],
        )
        con.commit()
        con.close()
        scanned = scan_recent_history(boot_root / "data_v4.db", days=14, max_messages=20)
        check(
            "scan_recent_history 只读近期有效消息",
            set(scanned) == {"30001", "30002"}
            and scanned["30001"]["messages"] == ["喜欢猫"],
            str(scanned),
        )

        boot_store = ImpressionStore(boot_data / "impressions.json")
        llm_calls: list[str] = []

        async def fake_llm(system_prompt, prompt):
            llm_calls.append(prompt)
            if "阿青" in prompt:
                return '{"summary":"喜欢猫的新朋友","tags":["温柔"],"notes":["喜欢猫"]}'
            raise RuntimeError("llm down")

        boot_result = asyncio.run(
            bootstrap_impressions(
                boot_store,
                boot_data,
                fake_llm,
                days=14,
                max_users=10,
                max_messages=10,
                use_llm=True,
                now=time.time(),
            )
        )
        check(
            "bootstrap_impressions 首次生成且模型失败回退",
            boot_result.get("ok") is True
            and boot_result.get("created") == 2
            and boot_result.get("llm") == 1
            and boot_result.get("fallback") == 1,
            str(boot_result),
        )
        boot_seed = boot_store.get("30001")
        check(
            "bootstrap 写入模型生成的初始印象",
            boot_seed is not None
            and boot_seed["summary"] == "喜欢猫的新朋友"
            and boot_seed["notes"][0]["source"] == "init",
            str(boot_seed),
        )
        check("bootstrap 写入初始化标记", (boot_data / "bootstrap.json").is_file())
        second_boot = asyncio.run(
            bootstrap_impressions(boot_store, boot_data, None, now=time.time())
        )
        check(
            "bootstrap 第二次启动跳过",
            second_boot.get("skipped") == "already_bootstrapped" and second_boot.get("created") == 0,
            str(second_boot),
        )
        marker = read_marker(boot_data)
        check("read_marker 能读取标记", marker is not None and marker.get("created") == 2, str(marker))
        forced = asyncio.run(
            bootstrap_impressions(boot_store, boot_data, None, force=True, now=time.time())
        )
        check(
            "bootstrap 强制补全不覆盖已有",
            forced.get("created") == 0 and forced.get("skipped_existing") == 2,
            str(forced),
        )
        empty_data = root / "empty" / "plugin_data" / "astrbot_plugin_impression"
        empty_data.mkdir(parents=True)
        empty_store = ImpressionStore(empty_data / "impressions.json")
        no_source = asyncio.run(bootstrap_impressions(empty_store, empty_data, now=time.time()))
        check(
            "bootstrap 无数据源不写标记",
            no_source.get("skipped") == "no_source"
            and not (empty_data / "bootstrap.json").exists(),
            str(no_source),
        )
        # ---------- 时间比较 ----------
        check("时间戳可比较", time.time() > 0)

    print(f"\n结果：{PASS} 通过，{FAIL} 失败")
    return 1 if FAIL else 0


if __name__ == "__main__":
    raise SystemExit(main())
