# AGENTS.md — SucyuBot_neo

## 项目概述

SucyuBot_neo 是独立运行的 Telegram AI 角色扮演与动漫角色生图服务，包含 Telegram Bot、WebUI、角色卡、长期记忆、短期上下文、生活线、地点动线、天气时间以及 ComfyUI / AnimaFlow 生图规划。

## 技术栈

- Python 3.11+，异步 I/O 以 `aiohttp` 为主。
- SQLite 保存应用状态、聊天、记忆、角色生活线、模型配置和 Web 凭据。
- 配置优先读取 `data/config.yml`，不存在时回退 `data/config.json`。
- WebUI 使用 aiohttp SPA + Vanilla HTML/CSS/JS。

## 常用命令

```powershell
pip install -r requirements.txt
py -3 -m telegram_comfyui_selfie --config data/config.yml
py -3 -m unittest tests.test_core -q
py -3 -m compileall -q telegram_comfyui_selfie tests
node --check telegram_comfyui_selfie\static\app.js
```

也可运行 `run.cmd`。本机不要依赖裸 `python`，统一使用 `py -3`，避免命中 Windows Store 占位程序。

真实前缀缓存探测默认跳过；需要时设置 `SUCYUBOT_TEST_LIVE_CACHE_PROBE=1` 后单独运行对应测试。

## 目录职责

```text
telegram_comfyui_selfie/
├── service.py               # 服务初始化与 mixin 组合
├── llm_runtime.py           # 模型 profile、LLM HTTP 调用、用量与调试日志
├── llm_metrics.py           # 缓存三态、覆盖率与不含正文/凭据的请求指纹
├── model_thinking.py        # thinking 旧布尔值与 reasoning effort 的单字段规范化
├── model_channels.py        # 模型渠道（端点 + 密钥）与供应商预设的单一来源
├── state_runtime.py         # 配置、状态迁移、会话访问与活动日志
├── task_runtime.py          # 后台任务 registry、作用域取消、停机排空与失败退避
├── deletion_runtime.py      # 角色/会话统一删除事务、文件隔离回滚与缓存清理
├── character_artifacts.py   # 角色头像等文件路径的安全单一来源
├── appearance_runtime.py    # 画风、稳定外观、衣柜状态与换装工具
├── defaults.py              # 默认配置
├── commands.py              # Telegram 命令处理
├── command_aliases.py       # 命令及别名的单一来源
├── chat_context.py          # 聊天上下文、checkpoint、工具调用
├── generation.py            # PromptSlots 与生图后端
├── image_planning.py        # LLM 画面规划
├── photo_sharing.py         # 生活照片特征、成功曝光避重与用户话题边界
├── tavern_import.py         # 酒馆 PNG/JSON 解码、资料分批与转换校验
├── import_store.py          # 导入草稿与所有者隔离的世界背景存储
├── webui_imports.py         # LLM 转换、预览、新建/合并和世界编辑 API
├── world_profile_runtime.py # 导入背景、地点和示例的角色级投影
├── prompt_layout.py         # 聊天规则共享常量与生图任务上下文投影、精确去重
├── animaflow_runtime.py     # AnimaFlow 工作流发现、schema/knowledge 与默认参数
├── appearance.py            # 外观、衣柜与标签处理
├── prompt_intake.py         # 自然语言外观/角色输入分类
├── memory.py                # 长期记忆 SQLite 存储
├── memory_policy.py         # 记忆提取与整理策略
├── scheduler_runtime.py     # 推送、dream、续场
├── world_runtime.py         # 地点、天气、城市 POI
├── encounter_runtime.py     # 跨会话角色邂逅编排器（一期：同世界观互访）
├── telegram_io.py           # Telegram 收发与图片输入
├── webui.py                 # WebUI 与 REST API
├── app_store.py             # 应用状态数据库
├── session_schema.py        # 会话状态 schema 与访问器
├── character_card.py        # 角色卡字段单一来源
├── character_checkpoint.py  # 角色检查点导入导出
└── static/                  # Web 前端
```

## 开发约定

- 使用 `from __future__ import annotations`。
- Mixin 不定义 `__init__`；初始化集中在 `TelegramComfyUIService.__init__`。
- I/O 路径使用 `async def`，不要在事件循环中执行阻塞网络或磁盘操作。
- 全局配置使用 `self.config.get(key, default)`；会话覆盖使用 `_get_session_cfg(session_id, key, default)`。
- 日志统一使用模块级 `logger = logging.getLogger(__name__)`。
- 注释与 docstring 使用中文，代码标识符使用英文。
- 新行为必须补回归测试；测试采用 `unittest.TestCase`、`AsyncMock` 与测试方法内 `asyncio.run()`。
- 测试优先验证实际请求、返回和持久化结果；不以源码中的文案、局部变量名、函数所在文件或 HTTP JSON 对象键顺序代替行为契约。提示词重要约束并入实际调用测试；已有行为覆盖的纯源码断言可删减，仍被运行时消费的旧格式迁移/兼容测试不能因名称旧而删除。
- 运行时文件 `TODO.md` 不提交。
- 更新本文件时只记录长期有效的架构、约束和命令，不维护提交记录、日期化变更流水或具体测试次数。

## 配置、存储与模型

- `state.json` 已弃用；旧数据仅在 SQLite 为空时迁移并备份。
- `app_store.py` 管理 session、城市目录、聊天、checkpoint、日记、上下文元数据、生活线、Web 凭据、模型 profile、用户渠道和用量。
- `chat_messages.origin`（schema v11）标记消息来源：`push` 是角色主动推送的文案。内存历史同样带 `origin` 键；LLM 出口 `_strip_internal_message_fields` 统一去掉 `origin` 与下划线字段，不下发给模型端点。
- `session_schema.py` 是会话字段单一来源。当前仍处于盒子结构与少量旧扁平键双写的兼容期，删除兼容键前必须清点所有读写点并补迁移测试。
- 模型配置统一走全局/用户 profile；chat、fast、vision 分别选择 profile。全局视觉 profile 留空时跳过图片理解；用户视觉 profile 空值表示跟随全局，保留值 `__disabled__` 表示只为该用户明确关闭。
- 模型端点与密钥统一走渠道（`model_channels`，见 `model_channels.py`）：渠道保存 `name`/`provider`/`base_url`/`api_key`，全局 profile 只声明 `channel` + `model`（不保存端点副本），改密钥或换网关只改渠道一处。渠道优先级：用户私有渠道（`user_model_channels` 表）按字段覆盖同名全局渠道，缺字段回落全局，因此用户可自备同名渠道密钥（BYOK）；用户私有 profile 允许引用全局渠道，但其解析出的 Base URL 必须通过公网校验。`provider_only`（逗号分隔）以 OpenRouter 的 `provider.only` 锁定上游端点，是硬白名单：名单内端点全部不可用时请求直接失败、不会溢出到其他供应商（实测无效名单返回 404，`allow_fallbacks=true` 也救不回）。`provider_order`（逗号分隔）改以 `provider.order` 只声明优先级，并固定下发 `allow_fallbacks=true`（不对外暴露配置），首选端点不可用（含上游 429 限流）时回退到其他供应商。只想“优先某供应商但保留回退”必须用 `provider_order`。删除仍被 profile 引用的全局渠道会被拒绝。
- 模型 profile 的 `extra_prompt` 是该配置的附加 system 规则，只随实际选中的 profile 生效；统一在 LLM 出口插到开场 system 末尾、首个输入之前，全局与私有 profile 均可在 WebUI 编辑，适合纠正特定模型口癖，不改变结构化任务原有格式约束。
- thinking 优先级：用户级（`chat_thinking`/`fast_thinking`/`vision_thinking`）> 全局配置默认（`chat_thinking_enabled`/`fast_thinking_enabled`/`vision_thinking_enabled`）> 模型 profile 的 `thinking_effort` > profile 的 `disable_thinking`。用户/全局字段兼容空值、旧 `true/false` 开关和 `none/minimal/low/medium/high/xhigh/max` effort；管理员可在全局模型 Profile 表单配置每个模型的默认 effort。`thinking_control=param/param_always` 时开关必须通过 `thinking.type=enabled/disabled` 单独下发，仅在思考开启时附带非 `none` 的 `reasoning_effort`；`model_name` 协议仍可原样下发 OpenAI 原生 `reasoning_effort=none`。结构化任务显式关闭 thinking 时同时清除 effort。Kimi K2.7 Code 强制思考，OpenCode Go 拒绝 `none`、接受其他兼容 effort；Kimi K3 原生支持 `low/high/max`。兼容端点可能接受但不执行参数，实际能力以模型测试返回的思考长度为准。`thinking_fixed` 仅是 profile 默认标记，不再硬锁定用户设置。API 密钥对前端始终掩码，保存空值或 `********` 时保留旧值。
- Chat Completions 的 `max_tokens` 是思考与正文共享的总预算，不能跨兼容端点统一实现“只限制正文”。所有 LLM 请求的总预算以 `llm_runtime.LLM_MAX_TOKENS_FLOOR`（8192）为绝对下限：业务调用传入的小额度只作正文目标，`_llm_request_max_tokens` 统一抬到下限，并在思考开启时再以 profile 总预算为下限。若仍以 `finish_reason=length` 返回空正文，只放大总预算重试一次。
- `_call_llm` / `_call_llm_messages` 接受 `timeout` 覆盖，语义是**只放宽不收紧**：取 profile 超时与传入值的较大者，个别调用不能把 profile 配置的长超时改短。
- 长文摘要类后台任务（角色历史提要、dream 日记）输入或输出可达上千字，而部分聊天模型强制思考（`thinking_locked`）会让 `disable_thinking=True` 失效，思考与正文共享预算，profile 默认额度/超时内跑不完，表现为 `completion_tokens=0` 的超时。这类任务统一走 `_call_summary_text_llm`：显式放宽 `max_tokens`/`timeout`，并按 chat→fast 回落（与 `_call_memory_json_llm`、`_call_life_plan_json` 同一策略）。任何单一 purpose 的长文后台任务都不应只依赖 chat 模型，否则一个 profile 的思考行为就能让该管线长期停更。思考长度不可预测，预算按总量给足，正文长度由提示词目标字数和各自的字符硬上限约束，不靠 `max_tokens` 截断——截断只会得到半截摘要。
- `llm_sampling_params_enabled` 是模型采样细节总开关；关闭时所有 LLM 请求省略 temperature、top_p、frequency_penalty 和 presence_penalty，并保留配置值供再次开启，max_tokens、thinking 和工具参数不受影响。WebUI 根据该开关折叠或展开采样参数详情。
- profile 的 `protocol` 可设为 `openai`（默认，Chat Completions）、`gemini`（原生 GenerateContent）或 `anthropic`（原生 Messages），同一渠道可以混用。`thinking_effort` 按模型能力映射为对应协议的思考参数；Gemini 4 Hydrogen 和 Command Code 的 Claude Sonnet 5.5 的关闭设置降为 `low`。原生工具调用继续请求时保留供应商返回的签名和内容块。管理员可在渠道配置里指定可选 SOCKS 代理。
- `thinking_control=effort_off` 适用于用 `reasoning_effort=off` 关闭思考的端点。Command Code 的 DeepSeek V4.1 Flash 使用这个协议。快速任务留空跟随 profile，支持关闭的 Flash 模型用 `none`，要求开启思考的 GLM 5.3 Flash 用 `low`。
- OpenAI-compatible profile 的 `base_url` 同时接受 API Base 和完整 `/chat/completions` URL，运行时统一规范化。服务启动时对带密钥的全局端点并发拉取 `/models` 目录并保存在内存中，失败不阻止启动；完整目录只向管理员 WebUI 暴露，供全局 profile 选型与复用同端点密钥。
- 思考型模型仅在 content 里输出带 `<thinking>`/`<reasoning>`/`<analysis>` 标签的草稿时，`_call_llm` 才剥离或判为思考泄漏；不做关键词启发式判断。
- 聊天采样参数只用于真实聊天回复，不传给 checkpoint、dream、memory 等结构化任务。
- 结构化 LLM JSON 只可对明确位于相邻 token 之间的漏逗号做保守修复；其他损坏必须保持失败并走既有重试/回退。

## 聊天上下文

- 默认第一条 system 是跨角色稳定规则，第二条才是角色身份与人格，以提高跨角色前缀复用；`chat_persona_first=true` 可恢复人格优先的兼容顺序。普通模式下角色设定的纯良度 ≤ 4 时，在人格之后追加第三条成人向桥段（`CHAT_ADULT_BRIDGE_RULES`）；NSFW 模式始终追加。该段只随角色设定变化，不含会话级插值。
- 上下文按稳定度分层：全局规则、角色人格、成人向桥段（按普通模式纯良度或 NSFW 模式门控）、低频记忆/历史、外观与世界半稳定槽、checkpoint、未折叠历史、精确时间与本轮输入动态尾部。
- 当前时段生活底色位于未折叠历史之后，chat 与 push 都保留，不能插在稳定记忆之前。推送生图规划先放自身固定协议，再保留聊天事实与历史顺序；只把已知默认聊天工具/台词格式规则替换为照片历史解释，不删角色自定义规则。人设与长期记忆只有在系统事实中逐字存在时才消除重复副本。
- AnimaFlow 条件化字段规则、天气光线以及翻译视角约束通过 `_call_llm(system_tail=...)` 保持 system 权限并后置；固定模板不插入这些本次取值。方向决策的模式与精确时间放在角色/历史材料之后。
- 天气半稳定槽使用天气描述与温度区间；精确温度只放动态尾部，避免小幅温度变化破坏稳定前缀。
- 稳定前缀（system_static、stable_front）必须不含会话级插值（用户性别、空间关系、intimate 预判等），这些值统一放动态尾部；location-extract 等 prompt 的地点枚举从 `PLACE_TYPES` 运行时推导，不得硬编码两遍。
- 聊天规则常量统一用 FrankenWIRE（TeleWire TRP）编码：冒号 `:` 赋值、箭头 `->` 把触发行为替换成期望行为（不写否定式禁令，避免注意力启动被禁词）、单词间用空格、禁用 `/` `+` `_` `!=` `==` 与全大写标题、标签用单个小写词。角色侧的中文人格内容不参与编码，由用户在 WebUI 里直接写。
- chat system_static（`CHAT_SYSTEM_STATIC_RULES`）是 `<fmt>` `<tone>` `<tool>` `<photo>` 四个标签，预算 ≤ 700 字；工具「何时调用」以 tools schema 的 description 为单一来源，system 里只留「不在文字里描述工具」一句。具体条目看代码，不在本文件逐条复述以免漂移。
- 扮演行为规则放动态尾部而非静态前缀：人类感（`CHAT_HUMAN_FEEL_RULES`，含 `<human>` `<play>` `<end>`，针对散文式发言与短句机械发言两种反例）按注意力半衰期靠近输出端，同时不撑大静态前缀预算。
- 对话推进规则与事实来源优先级（`CHAT_FOCUS_RULES`，`<focus>`）是关于如何取舍背景的元指令，固定放在动态尾部末段、紧贴本轮 user；性爱语言规则（`CHAT_INTIMATE_LANGUAGE_RULES`，`<intimate>`）只在裸体状态或本轮/最近两轮命中 `INTIMATE_SCENE_RE` 时注入尾部；语言理解规则（`<read>`）只对普通模式且 purity ≥ 5 的角色注入低频对话控制层，与成人向桥段互斥；衣橱清单只在命中 `CLOSET_TRIGGER_RE` 或用户明确要图时注入尾部。发图频率/发图提醒不写进对话 prompt，节奏由 `_judge_image_moment` 单独判断（`selfie_frequency=关闭` 仍写一句硬约束）；NSFW 模式额外注入 `CHAT_NSFW_MODE_RULES`，非关闭档最小主动配图间隔为 1 轮，并降低 explicit 配图判断门槛。
- `_recent_object_repeat_reminder` 以推送 photo_brief 的 `mentioned_objects`/`main_subject` 和用户收口记录为词表：最近 `RECENT_REPLY_CLICHE_WINDOW` 条 assistant 消息（含推送文案）里出现 ≥2 次且用户没提的物件、以及用户已收口的物件，在动态尾部点名不再提；用户本轮主动提到的物件不提醒。
- `_recent_reply_cliche_reminder` 统计当前短期场景内最近 `RECENT_REPLY_CLICHE_WINDOW` 条 assistant 回复中 `RECENT_REPLY_CLICHE_TERMS` 的出现次数，达 `RECENT_REPLY_CLICHE_MIN_HITS` 次时在动态尾部点名避让（位于对话推进规则之前），打破逐字历史导致的自我腔调模仿；切场景后重新计数，无命中不注入。
- 背景层不得放导演指令：角色历史提要只写「关系/剧情惯性」「角色心理与心情界定」「未解事件」三段，不生成「新一天演绎提示/可用钩子」；「未解事件」只收用户参与的约定、问题和主线转折（最多 4 条），不收角色自己的家务琐事、照顾清单和用户没接的反复提起；旧提要里残留的导演段由 `prompt_layout.strip_directive_sections` 在聊天读取、提要再生成输入和生活线材料中统一剥离；生活底色按 `texture_slots` 只注入当前时段一条 ≤ 20 字的事实句；聊天动态尾部不带生图规划器材料（自然光硬规则、场景约束/推荐视角）。
- 长期记忆分两层：稳定层 = 用户画像（按分号拆句去重成块）+ 按重要度取 `long_memory_stable_limit`（默认 6）条其它记忆，按 id 固定顺序、不带 kind/重要度/#tag；动态尾部按 `long_memory_topic_limit`（默认 3）条与本轮输入/最近两轮字面重合的记忆。非画像记忆单条 ≤ 150 字、一条一个事实；用户画像 ≤ 600 字。checkpoint 去重参考用 `_long_term_memory_full_reference()` 完整清单。
- checkpoint 摘要 system/user 模板为模块级常量，chat/image 两分支共用同一文本仅 purpose 不同。
- 短期注意规则（切场景后提醒模型不要续旧上下文）最多驻留 `SHORT_CONTEXT_NOTICE_MAX_TURNS`（2）轮角色回复，回复入库时由 `_expire_short_context_notice` 清除，不在稳定前缀永久驻留。
- `_chat_prompt_history()` 使用 checkpoint 之后的全量历史；裁剪后第一条必须为 `user`。任何折叠路径（普通 checkpoint、推送前 `_checkpoint_context_before_push`）都只按 `context_window_message_limit` 超限才折、折完保留 `checkpoint_keep_message_limit` 条；推送前不得把窗口掏到只剩最后一轮。半稳定槽/世界条件/动态尾部变化只记录签名，不 `force` checkpoint。
- 历史里的系统记录进 prompt 时压成一行（`_compact_system_history_message`）：照片直接复用实际生图场景，原生使用 scene 的自然语言 tag，AnimaFlow 合并去重 tag/tags 与 nltag（兼容 nl_tag/nl_tags 和只有 tag 的工作流），不额外生成中文摘要。没有实际 nltag 的旧记录回退 scene；不能仅因英文而丢弃画面。衣橱 `state_json` 渲染为「衣橱记录：现在穿 …」且相邻记录只留最后一条，原始 `state_json` 仍供 checkpoint 同步解析。照片记录为「照片记录：实际场景（视角；意图）｜配文」，实际场景按句截到 `PHOTO_RECORD_SCENE_LIMIT`（200 字），写入与渲染同一规则、同一条记录每次渲染结果相同；完整场景留在 `sent_photos_history` 给规划器。推送文案另以 `origin=push` 的 `assistant` 消息入历史。
- Telegram 输入增强只保留「【引用内容】」「【图片附件】/【图片描述】」分段，当前输入不加「【用户当前输入】」标题，与历史格式一致（历史入库仍兼容剥离旧标题）。
- checkpoint 按最旧完整轮次和实际字符预算正序分页；超长单轮分块全部成功后才推进其消息 ID。所有入口共享 `session_id + character` 锁，SQLite 提交使用版本 CAS 且边界只允许单调前进。
- 照片记录是一行的历史 `system` 消息。dream 与长期记忆提取只消费真实 `user/assistant` 对话。
- 推送文案不是已发生的事实：`_format_store_messages`（dream 日记、checkpoint、记忆提取、角色历史提要的共同来源）把连续的 `origin=push` 消息折叠——用户随后回复时只保留最后一条及其照片记录，其余合并成一句备注；没人回应的整段只留「主动发了 N 条分享，用户没有回应」备注。生活线材料与推送话题决策的「最近真实对话」同样排除推送文案（旧数据按已发推送配文比对）。
- chat-final/retry/recovery 的正文若整段是 JSON 对象或对象数组（工具参数回显），按空回复走重试，最终仍是 JSON 时丢弃，不发给用户。
- `scripts/context_quality_metrics.py --since/--until` 从现有日志（含分片）离线统计逐字历史量、聊天 token 与缓存、背景/对话字数比、中段 system 记录、相邻回复 4-gram 重复率、四段模板率、折叠次数，以及单会话最高频物件占比、推送回复率、连续未回复推送占比、dialogue 引导自引率和推送跳过原因，改动上下文或推送策略前后各跑一次做对比。
- `/新场景`、`/上下文重置` 先提炼旧窗口，再清空模型侧上下文；SQLite 原始聊天保留给 dream。切场景同时清理裸体与衣物部件状态。
- OpenAI 兼容端点返回在文本中的 DSML 工具调用时，要转换为内部工具调用并清理原始标记。

## 记忆与角色

- 长期记忆按 `session_id + character` 隔离；保存前先截断再按标准化文本去重；非 manual/画像记忆若较短一条几乎完整包含在较长一条里（`memory_near_duplicate`，数字须一致）则并入旧条目并保留较长版本，只差日期/数字或措辞不同的事实不合并。
- checkpoint 负责近期连续性，角色历史负责宏观关系阶段，长期记忆负责稳定事实、偏好、边界、纠正和未完事件，不要互相重复承担职责。
- 角色历史提要以软目标字数引导精炼，排除流水账、重复事实和不改变长期走向的细节，但不得为满足目标而牺牲关系阶段、未解事件、心理边界与后续演绎方向。另设宽松硬字符上限作为模型失控兜底；超限先进行价值压缩，最终机械截断必须兼顾开头关系背景和末尾扮演提示，并优先落在自然文本边界。
- 手动记忆不可被自动整理删除。自动提取可通过配置关闭，但角色历史总结与 dream 仍可独立工作。
- 增量整理允许只调整重要性；只有记忆显著超限才执行全量重写。重写失败时不得先删除旧记忆。
- dream 后整理按事件驱动：上次整理完成时的记忆最大 `updated_at` 记录在 `context_meta.last_memory_organize_watermark`，之后零写入则跳过；首次运行（无水位）不跳过。重要性 1-5 打分锚点在提取/增量整理/全量重写 prompt 中保持同一口径。
- `last_used_at` 只在记忆注入 prompt 时由 `touch_memories` 刷新，不改 `updated_at` 也不失效记忆读缓存；`list_memories` 同重要性时按 `COALESCE(last_used_at, updated_at)` 排序。
- `character_card.py` 是角色卡字段单一来源。角色切换必须保存并恢复该角色的上下文、衣柜、地点和照片历史。
- `/角色 clearup` 级联清空长期记忆、日记、检查点和检查点目录；删除角色统一走 `delete_character()`。WebUI 会话隐藏/彻底删除入口已废弃，不再为其保留前端静态回归测试；遗留会话清理代码如被内部调用，仍须通过 `delete_session()` 停稳作用域任务，再以单事务清库并清理检查点、头像和缓存。
- checkpoint、context_meta、长期记忆查询有会话级读缓存；写入操作（upsert_checkpoint、add_memory 等）失效对应缓存键。
- dream、checkpoint、记忆与角色历史必须保持视角：User 是人类用户，Assistant/第一人称“我”是 bot 角色。

## 外观、衣柜与剧情模式

- 衣柜异步分类返回后必须基于最新状态合并，不能用 await 前的旧快照覆盖并发修改。
- 结构化工具同一次调用中可先换装再设置新衣物的部件状态；存在性校验应在换装合并后执行。
- 衣物部件状态只渲染一次。读取/序列化衣柜不得顺带修改状态。
- 明确摘掉并持续不戴的配饰属于持久外观变化；单图 `clothing_off` 命中当前配饰时，生图成功后也要做持久化兜底。
- 规划器一次性换装（`new_appearance_tags` 过显式换装闸：本轮请求参数或最近对话含明确换装词）按槽位覆盖本图的衣柜标签（连衣裙与上衣/下装互斥，未撞槽保留），并在图片成功后经 `outfit_commit` 提交衣柜、解除裸体与撞槽部件状态；发/瞳/other 槽不随单图提交。
- 场景衣物清洗的状态谓语尾巴不得越过 while/when/as 等从句连接词，避免把衣物后的人物动作一起删除。
- 衣柜 reset、WebUI 清除部件状态、新场景切换都必须同时清理 nudity 状态。
- 普通模式 `purity > 2` 时，公开场合对裸体、乳头/下体暴露及明显私密穿着执行护栏；`purity <= 2` 不施加限制。该规则优先于世界上下文中的“得体/克制”建议，确定性 prompt 清洗与 LLM planner 都必须放行用户要求。
- 角色卡 `nsfw_mode` 的默认配置键为 `default_nsfw_mode`。开启后固定 explicit 评级，取消纯良度的内容/场合限制，聊天积极配合成人剧情与配图，规划器对漏判场景补 explicit 裸体兜底；`selfie_frequency=关闭` 仍尊重关闭设置。此时 purity 仅表示剧情比例：NTR=(10-purity)/11、纯爱=(purity+1)/11，-1 为纯 NTR、10 为纯爱；推送逐次按比例选择，显式 NTR 入口保持 NTR，不再使用冷落周期阶段。

## 生图与 PromptSlots

- 自动生活分享的 `subject_mode=character/detail/environment` 与 view 分开。detail/environment 不添加人物人数、身份、稳定外貌或衣柜，不改角色穿搭；角色拍眼前事物使用 scene，不能冒充用户 POV。原生与 AnimaFlow 两条出口都遵守主体约束；远端 schema 限制无人图时与重复修正共享最多一次重规划。
- `photo_brief` 和 Telegram message_id 只在图片确认发送后写入照片/推送历史。生活 source_ref 绑定角色与跨日 continuity_id，兼容校验当日旧格式来源；source_version 只使用代码维护的结果版本及该事项的相关用户证据，不使用任意最近发言时间或模型自报。图片和用户建议不自动完成目标。所有自动模式（含早安、晚安引导、续场）都经过避重；最近 8 次成功推送参与检查，记录最多 32 条/7 天，旧 sent_photos_history 仍参与兼容读取。内容不足抛 PhotoContentSkipped 消耗本窗口，不进入故障退避。
- 照片协议固定放规划稳定层；近期照片特征合并为一份紧凑材料。硬转场时只保留话题/配文/用户反馈，不能重新注入旧取景和穿搭。翻译任务显式关闭可选 thinking，不修改用户的聊天模型思考设置。

- `PromptSlots` 是最终正向提示词来源，顺序为 `quality -> count -> identity -> style_artist -> effective_appearance -> style_general -> safety -> scene -> one_shot_appearance`。
- `scene` 只描述镜头、地点、动作、光线、道具和氛围，不重复稳定外貌与穿搭。
- `view=selfie` 是前摄自拍但画面不得出现手机本体/UI；`portrait` 是画外人拍摄且画面只有角色；只有 `mirror` 可同时出现镜子和手机。
- `/配图` 是自由配图，用户参数对视角、机位、距离和局部特写具有最高优先级，不套用自拍规则。
- 异地且无伴侣入画时，非用户显式要求的 POV 必须降级为第三人称；同处状态读取必须遵守 TTL。
- 日常局部同框与性爱伴侣场景分开处理。性爱场景保留 `your <body>` 归属，并在明确提及时补充相应视觉 tag。
- 场景衣物冲突采用精确删除，不生成 `the current outfit` 等不可渲染占位语，也不能误删人物动作。
- 画幅只允许 2:3 或 3:2；负向提示词压制 split screen、grid、multiple panels、collage。
- AnimaFlow 请求只发送规划器选出的 `aspect_ratio`，不发送 `width`/`height`；实际尺寸由 AnimaFlow 按服务端 `target_megapixels`（默认约 1MP）换算并对齐。WebUI 的宽高只属于原生 ComfyUI 后端，启用 AnimaFlow 时折叠。
- 任何场景都不自动追加性/裸露类反词（`no panties`、`bottomless`、`nsfw`、`nude` 等）；只有「普通模式、公开场景且 purity>2」的护栏路径按最精简集追加防走光反词（`nude, topless, bottomless`，各表一种裸露程度、无同义重复），其余场景完全靠正向提示控制。
- AnimaFlow 源码不随 Bot 仓库分发；运行时以 `/anima/workflows` 为工作流单一来源，再按目录动态加载选中工作流的 schema、knowledge 与 generate 端点，禁止维护本地工作流清单。管理员开关默认关闭；每次开启都重新发现目录，切换工作流时用其动态默认值重置 cfg/steps。发现目录或工作流资源失败时，只通过外部 HTTP 接口回退到旧 `turbo_v1` 协议，不重新内置插件源码。cfg=1 时不构造任何负面字段，仅在 nsfw/explicit 的正面 tags 末尾追加 `no mosaic, uncensored`。
- AnimaFlow slots 规划（`plan_animaflow_slots`）在 LLM 输出后有确定性身份终裁（`_enforce_animaflow_identity`）：源槽位（effective/one_shot appearance）里的发/瞳标签必须逐字保留在 appearance 字段，输出中与源冲突的发色/瞳色（含 tags 自然语言）一律改回源颜色；`white hair ribbon` 等发饰不算发色，源无颜色信息时不做颜色裁决。

## 调度与世界状态

- 生活线长/中期目标上限只统计 active；已完成/放弃的目标独立保留最近 32 条及仍被引用的记录，读取旧数据、增量更新和 WebUI 编辑遵守同一规则。自动全量更新不能复活已结束 ID；缺少活动目标时最多补建一次，仍缺失则更新失败，不假报成功。无模型回退也保留历史目标。
- 动线页支持编辑今日片段，保留事件 ID、continuity_id 和结果版本。分层重生成按级别向下联动：长期重生成包含中期与今日片段，中期重生成包含今日片段且保留长期目标，今日重生成保留全部长/中期目标；已结束中期目标继续归档，角色快照变化时丢弃过期生成结果。
- 角色卡 `relationship` 在 WebUI 显示为「生活设定」，描述当前生活状态、居住/工作处境及与用户关系；存储仍映射 `custom_spatial_relationship` 以保持兼容。该字段作为生活线生成的重要参考进入 `life_setup` 材料，同时进入世界动线、聊天与生图上下文，其中的空间信息继续用于视角判断。
- NSFW 模式的生活线以角色卡快照中的开关和 purity 生成 explicit 成人剧情事件，按 NTR/纯爱比例分配，并要求每天更换地点、时段、服装状态、主动权、姿势、镜头或情节阶段；无模型回退同样按日期生成不同候选。推送侧将候选标为成人剧情并保持 source_ref，不改写成普通日常分享。
- 成功照片上的用户反馈保留原话和消息 ID，Telegram 显式回复准确关联原照片，非引用短答不自动当作剧情进展。反馈随角色照片历史隔离，并进入生活线材料；建议不是完成证据，明确暂停相关事项须遵守话题边界。
- 会话级 push_diagnostics 保存最近 7 天、最多 256 条推送尝试/重规划/发送/跳过/失败结果，记录角色、模式、原因码、来源版本及成功 message_id，不保存完整提示词、凭据或异常响应正文。
- `scripts/push_quality_metrics.py --since <带时区的ISO时间> [--until <结束时间>]` 只读统计缓存、成功照片类型、推送诊断和相关用户反馈；统计受各记录的保留范围限制，不可当作全量回复率。

- dream 的每日执行独立于推送开关和推送次数限制；到角色起床时间后可单独运行。普通模式的 NTR/纯洁度自动覆盖（purity<0、超阈值、purity==0 随机）只作用于未显式指定 morning 的推送；显式 morning 保持 morning 语义（含 dream）。NSFW 模式改用上述 NTR/纯爱比例逐次选择。NTR 推送在今日尚未 dream 时也会在正文生成前补跑一次 dream（`_dream_done_today` 按 context_meta.last_dream_at 去重），保证非激活角色（无 scheduler daily-wake 兜底）的日记/角色背景不因被覆盖而停更。
- dream 在起床时间整理并归档前一天日记；每日推送次数是包含固定早安与固定晚安在内的总配额，1 次时仅发早安。晚间作息按下一自然日是否为休息日选择睡觉时间，固定晚安复用普通/NTR 推送并只注入临时晚安引导。
- dream 从最旧未处理消息开始按完整轮次和字符预算分页，日记、记忆链全部成功后只推进本页真实消息边界，剩余积压留给下一次继续。
- 业务后台协程统一通过 `_spawn_background()` 登记作用域与停机策略；完成回调必须消费异常并清理兼容 task map，停机在关闭 HTTP 前取消或排空。
- 同一会话的推送使用 `asyncio.Lock` 串行化，避免 morning/daily/continuity 并发重复发图。
- WebUI 手动测试推送使用 fail-fast：生活线或后续推送链路遇到上游异常时立即返回 JSON 错误并恢复临时角色上下文；后台定时推送仍按原有容错与模型回退策略运行。
- 普通定时推送只有在从未开始且确实错过窗口时才记 `missed-window`；已实际尝试失败的时间点使用指数退避跨窗口重试，成功后才扣除该时间点。dream 的角色历史提要失败必须让整页 dream 失败并保留游标，由 dream 退避机制重试。
- 多阶段 NTR/连续推送按阶段顺序 await；单阶段失败要隔离并记录，不阻塞后续调度循环。
- 同一会话角色互动推送默认关闭（每日上限 0）；用户在动线页选择参与角色并设置每日上限。它只作为普通每日推送的话题方向，当前活动角色必须在参与列表中，目标从已选择且清醒的非活动角色中随机抽取。
- 同会话角色互动抽中目标后，必须先按目标角色键建立其当日生活线/动线，禁止通过临时切换角色借用 live 上下文。编排结果在图片成功发送后才扣每日额度，并分别写入双方冻结/活动历史、SQLite 消息、长期记忆、生活线事件/NPC 与 encounters 关系史；生图仍保持单活动角色入画，另一角色位于画外。
- 场景结束和晚安判断只读取近期用户消息，不让 assistant 台词或照片 system 误触发。
- normal 推送先判断是否承接用户；不承接时从生活线与已有网络话题池中混选 1-3 条具体引导。当天第一次选择不承接后，必须先完成本次推送，再按角色兴趣搜索并补充角色维度的当日网络话题池；跨日整理可保留至多少量仍有时效性的旧话题。followup 默认承接用户，不调方向 LLM。
- 网络话题扩展的兴趣点、query 和整理结果都必须避开上一轮搜索、旧话题池与最近实际推送；同义改写按重复处理，最近已用条目不得作为历史话题保留。
- 网络话题列表整理属于结构化任务，必须关闭 thinking 并约束短 guide；首次拿到响应但 JSON 语法/根结构无效时使用独立 tag 低温重生成一次，请求失败不额外重试，第二次仍失败才从搜索摘要确定性兜底。不得为此放宽全局 JSON 保守修复边界。
- 聊天与推送侧 Tavily 搜索统一使用 `search_depth=basic`、`max_results=10`、`include_answer=advanced`；模型必须按用途显式选择 `general/news/finance` topic。
- 推送话题日志 `recent_push_topics` 跨 `/新场景` 保留（`reset_preserved=True`），切角色才清；专门堵 `/新场景` 后 `sent_photos_history` 被 `since=reset_time` 过滤导致避重失效的缺口。每条记录 ts/caption/scene/topic 签名/direction/photo_brief/message_id/push_source，保留最多 32 条且不超过 7 天；`_pushes_since_last_user_message` 据此统计用户上次发言后的推送间隔，间隔超过 1-2 次后 dialogue 方向应大幅减少；代码层在用户上次发言后已推 ≥2 次或历史里没有用户发言时强制改为 independent 并丢弃 dialogue 引导。`push_source`（`scheduled|followup|manual`）由 `_sched_fire` 传入，手动推送入口（`/测试推送`、WebUI 手动推送）与续场推送各自显式标记。
- 物件冷却与用户收口（`photo_sharing`）：72 小时内推送里出现 ≥2 次、用户最近没提的物件进入冷却；用户说「X 吃完了/用完了/扔了」（7 天）或「X 又是/又提/又在说……」（3 天）会记录收口并立即把当天生活线中含 X 的计划事件标为 skipped。冷却与收口物件合称 `blocked_objects`：话题决策丢弃含它们的引导，生活线推送候选与话题材料跳过相关事件，`photo_repeat_reason` 拒绝画面/配文含冷却物件的候选并触发一次重规划，照片历史材料里明确列出。photo_brief 的 `mentioned_objects` 最多 3 个中文短名词。物件词表只收实体短名：`main_subject` 经 `subject_object` 限 2-4 字，4 字以上含方位/结构虚词的场景短语（`餐桌上的早餐`、`雨后阳台`）与 `mentioned_objects` 里的同类短语都不进物件池，避免靠末两字匹配（`早餐`、`阳台`）挡住正常话题；收口 needle 由 `_closure_object` 剥掉尾部语气词，「又来X」不构成收口信号。
- 推送节奏：普通推送（不含续场、手动和带临时引导的晚安）在用户 `push_active_conversation_minutes`（默认 120）分钟内发过言时跳过，不插播独立话题；用户上次发言后连续 `push_unanswered_backoff_after`（默认 3）条未回复时普通推送间隔至少 `push_unanswered_backoff_hours`（默认 4）小时，6 条后翻倍，9 条后只保留早安，用户一回复归零；`unanswered_push_count` 只统计自动推送（`push_source=scheduled`），手动与续场推送不计入；此期间 `waiting` 动机（留给你/等你回来/别空手等）的候选被拒。两类跳过都以 `PhotoContentSkipped(code=conversation_active|unanswered_backoff)` 消耗本窗口、不进入故障退避。
- 生活线中期目标、进展与当日事件一条只写一件事（`_single_matter_text`：取第一句，顿号并列三项以上只留第一项，目标 ≤80、事件 ≤60 字），读取旧数据时同样规范化；角色自己没人回应的推送不算习惯证据，日常照顾小物件不能写成惯例或连日重复的事件。
- 推送 caption 优先展现角色自己的生活片段、看到想到的事或感兴趣的话题，避免写成对用户的询问式开场或催促回复；冷启动（用户长时间无互动）时非 dialogue 方向强制不带问句主旨。
- 主动推送 caption 必须以单段单行发送；即使模型返回多行，也要在发送前归一化为空格分隔的单行。
- 推送话题 guide 与 caption 都按「一个具体细节 + 一个态度/反应」的单点短消息约束：guide 一条一个切入点、≤40 字，禁止采访提纲式并列子问题和「是A还是B」追问；caption 通常一句、最多两句、一般 ≤60 字，禁止动作流水账和天气收尾凑句。guide 只作话题锚点，caption 不沿用其句式与长度。
- 短英文关键词使用单词边界匹配，避免 `bed` 命中 `bedroom` 等子串。
- 天气缓存必须绑定城市；城市变化不能复用旧城市数据。外部天气请求复用统一代理配置。
- 地点匹配优先识别路线、街道等动线提示，再匹配普通地点标签。
- 用户位置（user_place）是会话级字段，不与角色地点一起随角色切换冻结/恢复；同处状态读取必须遵守 TTL。checkpoint 地点推断有内存缓存，切角色/更新位置时失效。

## 跨会话角色邂逅（一期）

- `cross_world_enabled`、`cross_world_pairs`、跨会话冷却与触发倾向只控制跨会话邂逅，不影响用户在动线页配置的同会话角色互动。配对即声明同世界观并授权编排，一期无逐次 consent。配对角色须为两侧会话当前活动角色，否则跳过。pairs 在配置文件里为对象列表，WebUI 设置页为文本格式（每行 `chat_id:角色名 = chat_id:角色名`），`_cross_world_pairs` 统一归一化。
- 邂逅由 `encounter_runtime.py` 编排：访客 A 当天旅行到地主 B 城（place box 的 `travel_override` 只覆盖 `_session_city` 读取层，不污染 `custom_location`；到期由 dream 结算 `_settle_travel_override` 清除），一次 LLM 调用编排整个场景。
- 触发决策与编排调用优先用对应会话的 fast profile、未配置时回退 image profile；编排用量记地主侧（`session_id=地主`）。JSON 走 `_parse_llm_json` 保守修复，summary/pov_a/pov_b 缺一即整体中止，不写半成品。
- 持双方 `character_operation_lock`（按 session_id 字典序取锁防死锁）内原子落库：encounters 表（关系史，供下次编排承接重逢）、双方各一条 system 历史事件（`_append_encounter_system_message`，措辞允许自然承接且不自我降权）、记忆建议过 `_is_long_memory_in_scope` 后落 kind=event/source=encounter:<id>、life_plan today.events + npcs[]。双人记忆互不共享。
- 一期不做：双人同框生图、实时接力对话、互发消息、专门的用户通知推送——角色在后续对话/推送中自然提起。调度入口在 scheduler_loop 每轮 `_maybe_schedule_encounters`：先检查冷却（encounters 表 max ts）与双方空闲/清醒，再由 LLM 结合双方人设、城市/地点、今日生活线、既往关系和低/中/高软倾向判断是否触发；不再使用随机概率门，否决与异常判定需节流，单对失败隔离不影响调度循环。

## Telegram 与 WebUI

- 酒馆导入默认经现有结构化模型转换，解析和预览不修改 live 角色；草稿按会话隔离，世界按用户隔离。草稿创建提交与角色、世界同事务，重复提交幂等；合并需比对角色资料版本，头像失败须回滚。转换缓存含文件、协议和实际模型配置摘要，不保存配置密钥。
- 导入世界是初始背景，聊天/记忆/日记仍保存个人经历；示例与开场不能写入真实历史。禁用/条件/未知宏资料保留原文和待定原因，不执行脚本或任意消息深度注入。角色字段统一由 character_card/session_schema 保存；切旧卡清空导入字段，普通资料编辑保留未提交的导入字段，检查点导出带背景快照、导入断开原共享世界 ID。
- 世界地点按独立 ID 保存并映射现有 PLACE_TYPES，不写入全局现实 POI 缓存。虚构世界跳过现实天气/地点查询；核心背景低频注入，已知相关实体后置，生活任务使用角色/世界版本快照防止异步回写旧背景。关联世界不自动开启角色互动或跨会话配对。

- Telegram 用户图片、相册及显式回复/外部引用中的图片，在 chat 与 vision 解析到同一 `api_base + model` 时直接作为原生多模态 user content 进入 chat；两者不同时仍先由 vision 转为文本描述。bot 已发送图片继续只以照片历史文字摘要进入上下文；未配置 vision profile 时跳过图片理解。辅助模型复用消息时，若其与 vision 不是同一实际模型，必须在统一 LLM 请求出口移除图片 part、保留文字内容。
- Telegram update 必须先与确认 offset 一起写入 SQLite inbox，再进入按会话有序的有界 worker；跨会话受全局并发上限控制，停机先停止拉取并排空，超时待办由下次启动恢复。
- 同会话新消息可取消旧文字生成，但已进入生图/发图阶段的受保护任务不能被取消。
- Web API 错误优先返回 JSON；前端也必须兼容非 JSON 错误体、401 跳转与可读错误摘要。
- 首页模型测试直接读取原始 Chat Completions message，按 Unicode 字符数分别展示显式 `reasoning_content`/`reasoning`/`analysis`（以及 content 开头显式思考标签）与清理后正式回复的长度，同时显示实际 profile、模型和 effort。
- 日志分为 INFO 与 DEBUG：INFO 沿用 `data/logs/telegram_<chat_id>.log`、`errors.log` 及既有分片命名，长期保留用户交互、系统决策与高价值 debug（失败摘要、生图/推送决策行、紧凑指标行）；单条正文超过 `user_log_body_chars`（默认 2000 字）时截断并标注。完整 payload / 完整指标 JSON / 完整 prompt 与槽位只写 `payload_debug.jsonl`，完整 LLM 请求/返回只写 `llm_debug.jsonl`，两者按 `debug_log_retention_days`（默认 30 天）清理分片与超期行。既有历史文件不迁移，均视为 INFO。新的 LLM 失败在 INFO 只写状态、用途、错误与短响应摘要，禁止再复制完整 prompt；管理员可在 WebUI 日志页切换 INFO/DEBUG。
- 活动日志与 payload 日志的分工是硬约束：机器明细（完整 payload、prompt、指标 JSON）不得写回 `telegram_*.log`，需要原文时去 `payload_debug.jsonl` / `llm_debug.jsonl` 取。
- LLM 出口在用量元数据与 INFO `LLM_METRICS` 保留紧凑一行（请求 ID、端点、profile、模型、用量、耗时、重试序号、模板版本）；完整指纹与消息哈希只进 `payload_debug.jsonl`；禁止记录任意请求头、密钥和 prompt 正文到该指标项。HTTP 序列化共同前缀只是诊断代理，不等同于供应商真实 token 缓存。
- 缓存字段须区分已报告命中、显式零与未知，统一通过 `llm_metrics.cache_usage` 解析；命中率分母只取已报告样本，同时展示输入覆盖率。旧零值保守标未知，原始 DEBUG 只可唯一匹配后回填。`scripts/cache_usage_audit.py` 默认只读，显式 `--apply` 时先备份再回填，不调用模型。
- 完整 payload 日志与 DEBUG 日志按保留期清理（`debug_log_retention_days`），不再按“只留一个历史分片”裁剪；活动日志 `telegram_*.log` / `errors.log` 不受保留期限制。
- 普通用户不可查看系统日志项或其他用户的数据；管理员才能维护全局模型和运维配置。
- 管理员在 WebUI 设置页的独立面板维护渠道与全局模型 profile；角色页模型面板只管理当前用户私有 profile、自己的渠道密钥和三类模型选择，避免混淆保存范围。
- WebUI 命令下拉从 `/api/commands` 动态读取 `COMMAND_ALIAS_GROUPS`，避免前后端各维护一份命令列表。
- Telegram 启动时通过 `setMyCommands` 注册私聊斜杠菜单，英文命令名从 `COMMAND_ALIAS_GROUPS` 选择合法别名并配中文说明；注册超时或失败不阻止 Bot 启动。`/菜单`、`/快捷回复` 展示固定文字回复键盘，`/隐藏键盘` 移除；普通文字按钮复用真实用户消息入口，不另建回调对话或伪造用户历史。`send_message(reply_markup=...)` 在表单里序列化 JSON，分片只附带一次键盘。
- 数值配置在前后端都校验为有限数；移动端输入字号至少 16px，主要触控目标至少 40px。
- WebUI 共享响应式页面：桌面侧栏与双栏工作区，手机底部导航与单列工作区；角色资料、长期记忆、日记和用户模型用页签切换，日记默认折叠并分页。衣橱是独立一级入口。
- `static/browser_cache.js` 在在线确认身份后按登录账号及完整 API 路径缓存用户列表、角色、记忆、日记和历史提要（24 小时、最多 32 项、约 2 MiB）；先只读展示旧记录再同步服务端。凭据、模型配置、日志与实时动线不落该缓存；写操作、认证失败和账号切换使旧记录失效，在途旧 GET 不得回填。管理员的角色页/动线页用户选择按登录身份独立保存，恢复后必须校验用户仍在可见列表，普通用户固定自己的会话。浏览器存储不可用时保持正常在线功能。
- 衣橱预览使用隔离的角色状态副本与既有生图队列，不发送 Telegram 或写入聊天记录。按会话、角色、实际外貌/穿搭/画风签名缓存到 `wardrobe_previews`，匹配时直接展示；刷新失败保留旧图，角色/会话删除时走统一文件清理事务。

## 验证要求

功能完成后按改动范围执行：

```powershell
py -3 -m unittest discover -s tests -q
node --test tests/frontend/*.test.cjs
py -3 -m compileall -q telegram_comfyui_selfie tests
node --check telegram_comfyui_selfie\static\app.js
py -3 -m json.tool config.example.json > $null
git diff --check
```

测试日志中的预期 mock 异常不等于失败，以进程退出码和 unittest 最终状态为准。不要把某一次验证的测试数量、耗时或日期写回本文件。

## 已知兼容边界

- 会话状态仍有盒子字段与旧扁平键双写，迁移未完成前不要直接删除兼容字段。
- 自拍取景与复杂互动姿态仍依赖 planner 与规则终裁共同约束；继续拆分结构化 pose/action/forbidden 时必须保留旧输入兼容。
