# 印象

让机器人记住对每个人的印象——你喜欢什么、性格如何、聊过什么，下次聊天会自然地带着这份了解。

可以单独使用，也能和 [好感度](../astrbot_plugin_affection) 插件联动。关掉联动照样正常工作。

## 功能

- **按人记印象**：以 QQ 号为键，保存对每个人的概述、标签和最近几条印象笔记
- **机器人自主记忆**：聊天中模型觉得值得记住时，会自己调用 `remember_impression`；想回忆时可以调用 `lookup_impression`
- **自动注入上下文**：每次请求会把这个人的印象放进提示词，让回复记得对方
- **手动管理**：查看、给自己加一条印象、管理员设置某人印象、删除、看列表
- **搜索与时间线**：管理员可用 `找印象 <关键词>` 搜遍所有印象的概述、标签和笔记；用 `印象时间线` 查看某人的全部记录与来源
- **好感度联动**（可开关）：
  - 查看印象时附上当前关系等级（如 Lv.3「朋友」· 42 分），以及好感度最近一次增减/心情变化
  - 提示词里同样带上关系信息，并允许模型调用好感度插件的 `adjust_affection` / `adjust_mood`
  - 首次启用时，从好感度插件已经记下的印象笔记里导入一次（不覆盖已有印象，写入 `affection_link.json` 标记）
  - 之后好感度插件新写下的笔记会实时并入查看结果（只读，不写回好感度），`印象同步` 会把缺失用户补进来、把新笔记合并进已有印象
  - 好感度插件没装或关闭联动时，所有功能仍可独立使用
- **纯本地存储**：数据放在 AstrBot 插件数据目录的 `impressions.json`，不依赖外部服务
- **命令免斜杠**：前面带不带 `/` 都能识别

## 命令

| 命令 | 说明 |
| --- | --- |
| `/印象 [@人/QQ号/昵称]` | 查看对某人的印象；不写人就是查看对自己的印象，回复对方消息时可直接回复 |
| `/记住印象 <内容> #标签` | 给机器人记下一条关于自己的印象（`#标签` 可写多个） |
| `/设置印象 <@人/QQ号/昵称> <内容>` | 管理员直接设置某人的印象（也支持 @目标 消息 + 内容） |
| `/忘掉印象 [@人/QQ号/昵称]` | 删除印象；删别人需要管理员 |
| `/印象列表` | 查看所有印象，默认仅管理员 |
| `/印象同步` | 管理员从好感度插件补导缺失用户并合并新笔记 |
| `/找印象 <关键词>` | 按关键词搜索所有人的印象，默认仅管理员 |
| `/印象时间线 [@人/QQ号/昵称]` | 查看某人的全部印象记录、时间和来源 |
| `/印象帮助` | 查看完整说明 |

斜杠可以省略，例如直接发「印象」「记住印象 喜欢猫 #温柔」「设置印象 123456 很会写代码」都可以。英文别名：`impression`、`impressionset`、`impressionforget`、`impressionlist`、`impressionsync`、`impressionsearch`、`impressiontimeline`、`impressionhelp`。

## 配置

| 键 | 默认 | 说明 |
| --- | --- | --- |
| `enabled` | true | 总开关 |
| `inject_prompt` | true | 把印象注入模型提示词 |
| `agent_tools` | true | 允许模型自主记录和查询印象 |
| `link_affection` | true | 联动好感度插件（读取关系等级、导入/合并笔记、提示词提示可用调整工具） |
| `seed_from_affection` | true | 首次联动时从好感度导入已有印象（只执行一次） |
| `inject_relation` | true | 提示词里注入好感度关系、最近变化和心情（关掉只注入印象） |
| `search_admin_only` | true | `找印象` 与 `search_impression` 仅管理员可用 |
| `allow_self_note` | true | 允许普通成员给自己记印象 |
| `list_admin_only` | true | 印象列表仅管理员可见 |
| `max_notes` | 20 | 每人最多保留几条印象笔记（1–100） |
| `max_chars` | 120 | 单条印象最大字数（8–500） |
| `max_tags` | 8 | 每人最多标签数（1–20） |
| `list_limit` | 15 | 列表显示人数上限（1–100） |

## 和好感度联动怎么工作

- 数据位置：`data/plugin_data/astrbot_plugin_impression/impressions.json`
- 好感度数据：同级的 `data/plugin_data/astrbot_plugin_affection/affection.json`，只读
- 首次联动标记：`data/plugin_data/astrbot_plugin_impression/affection_link.json`
- 首次启动如果找到好感度存档，会读取其中 `agent_notes` 里的印象笔记（以及 `last_agent_reason`）导入给还没印象的用户；已有印象的用户跳过
- 日常查看和提示词注入时会**实时**读取好感度里的新笔记并去重合并，不需要手动同步，也不会改写好感度存档
- 手动发 `/印象同步` 会把缺失的用户补进来，并把已有用户的新笔记合并写进印象存档
- 等级表与好感度保持一致：陌生、面熟、朋友、好友、熟络、亲近、特别亲密、心意相通、命中注定，以及负面的别扭、冷淡、讨厌、仇视
- 不想联动：配置里把 `link_affection` 关掉；想保留关系显示但不导入旧印象就关 `seed_from_affection`；只想在命令里看关系而不进提示词就关 `inject_relation`

## 给模型的三个工具

- `remember_impression(content, tags="")`：记下关于当前说话人的一条印象（自动去重、限制长度、合并标签）
- `lookup_impression(target="")`：查看自己记住的某个人的印象（留空即当前说话人）
- `search_impression(query, limit=5)`：按关键词搜索记住的所有人（默认仅管理员）

## 排错

**机器人好像不记得我**：先发 `/印象` 看有没有记录；没有的话聊天几轮让它记住，或用 `记住印象` 手动写。确认 `agent_tools` 和 `inject_prompt` 是开的。

**`/印象同步` 说没找到好感度插件的数据**：确认 `astrbot_plugin_affection` 已安装且 `affection.json` 存在，并且 `link_affection` 开着。

**列表看不到**：默认 `list_admin_only=true`，只有管理员能看；想放开就改配置。

**命令不生效**：检查 AstrBot 的 `plugin_set` 白名单里有没有 `astrbot_plugin_impression`。

## 测试

```bash
python selfcheck.py    # 纯离线
python smoke_test.py   # 造 astrbot 桩跑真代码
```

两个脚本都不需要安装 AstrBot 本体。
