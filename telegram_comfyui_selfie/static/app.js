const state = {
  auth: null,
  status: null,
  config: null,
  secretPresent: {},
  sessions: [],
  sessionsCached: false,
  selectedSession: null,
  selectedCharacter: null,
  characterData: null,
  characterDataCached: false,
  memoryDiaryTab: "profile",
  selectedWorldSession: null,
  currentView: "overview",
  worldPreview: null,
  logs: [],
  selectedLog: null,
  selectedLogType: null,
  logLevel: "info",
  selectedLogChunk: "",
  logRawContent: "",
  logTail: 1000,
  llmDebugCursorStack: [null],
  profiles: {},
  animaflow: null,
};

const frontendCore = window.SucyuFrontendCore;
if (!frontendCore) throw new Error("frontend_core.js 未在 app.js 前加载");
const browserCache = window.SucyuBrowserCache.create({
  request: (path, options) => frontendCore.requestApi(fetch, path, { cache: "no-store", ...options }),
});

function rememberSessionSelection() {
  browserCache.rememberSelection(state.selectedSession, state.selectedWorldSession);
}

// 缓存先显示为只读，拿到本次服务端响应后重建为可编辑记录。
function showCachedRecord(container, cached) {
  if (!container) return;
  const previous = container.querySelector(":scope > .cache-notice");
  if (previous) previous.remove();
  container.querySelectorAll("[data-cache-disabled]").forEach(el => {
    el.disabled = false;
    delete el.dataset.cacheDisabled;
  });
  container.setAttribute("aria-busy", cached ? "true" : "false");
  if (!cached) return;
  const notice = document.createElement("p");
  notice.className = "cache-notice muted";
  notice.textContent = "已显示上次记录，正在同步最新内容…";
  container.prepend(notice);
  container.querySelectorAll("input, textarea, select, button").forEach(el => {
    if (!el.disabled) { el.dataset.cacheDisabled = "true"; el.disabled = true; }
  });
}

const viewMeta = {
  overview: ["总览", "服务状态、连接测试和快捷入口"],
  settings: ["设置", "连接、模型、生图和推送参数"],
  characters: ["角色", "角色池、角色设定、长期记忆与日记"],
  wardrobe: ["衣橱", "当前搭配、衣物收藏与专属预览"],
  world: ["动线", "按用户查看角色实时位置、后续去向、城市地点和用户位置"],
  logs: ["日志", "按用户查看活动日志"],
  usage: ["用量", "LLM 模型按任务维度的 token 消耗与缓存命中率"],
  actions: ["操作", "向指定 Chat ID 发送命令或文字"],
};

const configSections = [
  ["连接", [
    ["telegram_bot_token", "Telegram Bot Token", "secret"],
    ["allowed_chat_ids", "允许的 Chat ID", "list"],
    ["telegram_proxy_enabled", "启用 Telegram 代理", "bool"],
    ["telegram_proxy_url", "Telegram 代理地址", "text"],
  ]],
  ["模型运行参数（模型 profile 在角色页按用户配置）", [
    ["default_chat_model_profile", "默认对话模型 profile", "model_select"],
    ["default_fast_model_profile", "默认快速模型 profile", "model_select"],
    ["default_vision_model_profile", "默认视觉模型 profile", "model_select"],
    ["photo_caption_wait_seconds", "纯图片等待配文秒数", "number"],
    ["chat_reply_length", "回复长度", "select:,简短,适中,详细"],
    ["chat_llm_max_tokens", "模型总生成预算（思考与正文共用，下限 8192）", "text"],
    ["llm_sampling_params_enabled", "自定义模型采样参数", "bool"],
    ["chat_llm_temperature", "回复温度", "text", "sampling-detail"],
    ["chat_llm_top_p", "回复 top_p（核采样，砍胡话尾巴，留空不下发）", "text", "sampling-detail"],
    ["chat_llm_frequency_penalty", "回复频率惩罚（抗复读/车轱辘话，留空不下发）", "text", "sampling-detail"],
    ["chat_llm_presence_penalty", "回复存在惩罚（推话题发散，默认空=关）", "text", "sampling-detail"],
    ["image_llm_temperature_scene", "推送场景温度", "text", "sampling-detail"],
    ["image_llm_temperature_translate", "Tags 翻译温度", "text", "sampling-detail"],
    ["image_llm_temperature_classify", "角色分析温度", "text", "sampling-detail"],
    ["llm_temperature_scene", "默认场景温度", "text", "sampling-detail"],
    ["llm_temperature_translate", "默认翻译温度", "text", "sampling-detail"],
    ["llm_temperature_classify", "默认分析温度", "text", "sampling-detail"],
  ]],
  ["生图", [
    ["animaflow_enabled", "启用 AnimaFlow", "bool"],
    ["animaflow_workflow", "AnimaFlow 工作流", "animaflow_select", "animaflow-detail"],
    ["animaflow_cfg", "AnimaFlow CFG", "number", "animaflow-detail"],
    ["animaflow_steps", "AnimaFlow 采样步数", "number", "animaflow-detail"],
    ["animaflow_filename_prefix", "AnimaFlow 文件名前缀", "text", "animaflow-detail"],
    ["negative_prompt", "Negative Prompt", "textarea"],
    ["dynamic_appearance", "默认初始穿搭", "textarea"],
    ["style_pool", "画风池", "textarea"],
    ["current_style", "全局当前画风", "text"],
    ["width", "宽度", "number", "native-image-detail"],
    ["height", "高度", "number", "native-image-detail"],
    ["sampler", "Sampler", "text", "native-image-detail"],
    ["scheduler", "Scheduler", "text", "native-image-detail"],
    ["turbo_mode", "Turbo", "bool", "native-image-detail"],
    ["turbo_strength", "Turbo 强度", "text", "native-image-detail"],
  ]],
  ["联网搜索", [
    ["tavily_api_key", "Tavily API Key", "secret"],
    ["web_search_enabled", "启用聊天联网搜索", "bool"],
    ["web_search_daily_limit", "每会话每日搜索上限", "number"],
    ["push_topic_search_daily_limit", "推送话题搜索每日上限", "number"],
  ]],
  ["推送与本地控制台", [
    ["selfie_frequency", "聊天生图频率", "select:极频繁,频繁,适度,偶尔,关闭"],
    ["daily_selfie_limit", "每日主动推送总次数", "number"],
    ["post_chat_push_enabled", "对话后续场推送", "bool"],
    ["post_chat_push_delay_min_minutes", "续场最短延迟(分钟)", "number"],
    ["post_chat_push_delay_max_minutes", "续场最长延迟(分钟)", "number"],
    ["post_chat_push_daily_limit", "每日续场推送上限", "number"],
    ["post_chat_push_cooldown_minutes", "续场冷却(分钟)", "number"],
    ["push_active_conversation_minutes", "对话中暂停独立推送(分钟)", "number"],
    ["push_unanswered_backoff_after", "连续未回复几条后退避", "number"],
    ["push_unanswered_backoff_hours", "退避起始间隔(小时)", "number"],
    ["workday_wake_time", "默认工作日起床", "time"],
    ["workday_sleep_time", "默认工作日睡觉", "time"],
    ["weekend_wake_time", "默认周末起床", "time"],
    ["weekend_sleep_time", "默认周末睡觉", "time"],
    ["location", "默认城市", "text"],
    ["timezone_offset", "时区偏移", "text"],
    ["character_age_stage", "默认年龄段", "select:,minor,adult"],
    ["character_day_anchor", "默认白天去向", "select:,company,school,factory,farm,construction,medical,retail,delivery,driver,home,flexible"],
    ["world_runtime_enabled", "启用自动动线", "bool"],
    ["world_city_places_enabled", "城市地点增强", "bool"],
    ["world_city_places_ttl_days", "城市地点缓存天数", "number"],
    ["life_plan_enabled", "启用角色生活线", "bool"],
    ["life_plan_long_review_days", "长期线复盘天数", "number"],
    ["life_plan_texture_goal_count", "底色参考中期线数", "number"],
    ["life_plan_max_long", "生活线长期上限", "number"],
    ["life_plan_max_mid", "生活线中期上限", "number"],
    ["life_plan_max_events", "每日片段上限", "number"],
    ["amap_api_key", "高德 POI API Key", "secret"],
    ["amap_poi_enabled", "启用高德真实POI", "bool"],
    ["amap_poi_per_type", "每类POI数量", "number"],
    ["google_places_api_key", "谷歌 Places API Key(海外)", "secret"],
    ["google_places_enabled", "启用谷歌POI(海外)", "bool"],
    ["google_places_language", "谷歌POI语言(如ja/en，留空默认)", "text"],
    ["world_user_place_ttl_hours", "用户地点记忆小时", "number"],
    ["world_holiday_dates", "节假日日期 YYYY-MM-DD", "textarea"],
    ["world_workday_dates", "调休工作日 YYYY-MM-DD", "textarea"],
    ["default_purity", "默认纯良度", "text"],
    ["default_nsfw_mode", "默认 NSFW 模式", "bool"],
    ["allow_llm_change_appearance", "允许模型改外型", "bool"],
    ["long_memory_enabled", "启用长期记忆注入", "bool"],
    ["long_memory_extract_enabled", "自动提取长期记忆", "bool"],
    ["long_memory_context_limit", "长期记忆注入条数", "number"],
    ["character_history_summary_target_chars", "历史提要目标字数", "number"],
    ["character_history_summary_max_chars", "历史提要硬上限", "number"],
    ["short_context_reset_gap_hours", "短期场景超时小时", "text"],
    ["scene_stale_minutes", "场景断档感知分钟", "number"],
    ["cross_world_enabled", "启用跨会话角色邂逅（仅跨会话）", "bool"],
    ["cross_world_pairs", "跨会话邂逅配对(每行: chatID:角色名=chatID:角色名)", "textarea", "cross-world-detail"],
    ["cross_world_encounter_cooldown_days", "跨会话邂逅冷却天数", "number", "cross-world-detail"],
    ["cross_world_encounter_trigger_strength", "跨会话邂逅触发倾向", "encounter_strength", "cross-world-detail"],
  ]],
];

const characterFieldSections = [
  ["身份", [
    ["character", "角色名", "text", "half"],
    ["series", "作品/系列", "text", "half"],
    ["role_name", "角色类型", "text", "half"],
    ["bot_name", "角色对话名", "text", "half"],
    ["bot_self_name", "自称", "text", "half"],
    ["user_address", "对用户称呼", "text", "half"],
    ["visual_character", "生图角色 Tag", "text", "half"],
    ["visual_series", "生图作品 Tag", "text", "half"],
  ]],
  ["人格", [
    ["persona", "人格描述", "textarea", "wide tall"],
  ]],
  ["外貌", [
    ["count", "人数标签", "text", "half"],
    ["style", "画风", "style_combo", "half"],
    ["appearance", "身体特征", "textarea", "wide"],
    ["allow_change_appearance", "自动换装", "tristate", "half"],
  ]],
  ["生活与剧情", [
    ["relationship", "生活设定", "textarea", "wide"],
    ["age_stage", "年龄段", "select:,minor,adult", "third"],
    ["occupation", "职业", "text", "third"],
    ["day_anchor", "白天去向", "select:,company,school,factory,farm,construction,medical,retail,delivery,driver,home,flexible", "third"],
    ["workday_wake_time", "工作日起床", "time", "quarter"],
    ["workday_sleep_time", "工作日睡觉", "time", "quarter"],
    ["weekend_wake_time", "周末起床", "time", "quarter"],
    ["weekend_sleep_time", "周末睡觉", "time", "quarter"],
    ["nsfw_mode", "NSFW 模式", "bool", "third"],
    ["purity", "纯良度 / 剧情倾向", "number", "third"],
  ]],
];

let commands = ["创建角色", "菜单", "自拍", "天气", "角色", "新场景", "记忆", "手动推送"];

const memoryKindMap = {
  manual: "手动",
  event: "事件",
  fact: "事实",
  user_profile: "用户画像",
  profile: "资料",
  preference: "偏好",
  relationship: "关系",
  setting: "设定",
  boundary: "边界",
  visual: "外貌",
  correction: "纠正",
  diary: "日记",
  location: "地点",
  schedule: "日程",
  tag: "标签",
  self: "自我",
  system: "系统",
  auto: "自动",
};

const memoryKindOptions = (selected = "") => {
  return Object.entries(memoryKindMap).map(([value, label]) => {
    const sel = value === selected ? " selected" : "";
    return `<option value="${escapeHtml(value)}"${sel}>${escapeHtml(label)}</option>`;
  }).join("");
};

const commandHelp = {
  "创建角色": ["逐步创建新的角色卡。", ""],
  "初始化": ["等同于 /创建角色。", ""],
  "菜单": ["打开快速菜单或某个详细分区。", "设置 / 角色 / 生图 / 记忆 / 推送 / 动线 / 上下文 / 调试 / 全部"],
  "帮助": ["等同于 /菜单。", ""],
  "创建OC": ["无参数时等同于 /创建角色；带完整内容时一次性导入角色卡。", "名字：小雨\n角色出处与原名：原创\n外貌和穿搭：黑色短发，蓝眼睛，白衬衫，深色百褶裙\n角色设定：大学生，温柔、慢热、说话简短\n关系和称呼：同城暧昧对象，称呼我主人\n所在城市：上海"],
  "新建角色": ["等同于 /创建角色。", ""],
  "自拍": ["按当前会话和聊天情境生成一张图。", ""],
  "拍照": ["等同于 /自拍。", ""],
  "天气": ["查看城市天气；留空时使用当前会话城市。", "上海"],
  "天气设置": ["设置当前会话的城市、时区和天气来源；也会用于动线和城市地点增强。", "上海"],
  "画风": ["设置当前角色画风；可直接输入未在池中的画风，dream 后会补入画风池。", "@artist / 清空 / 添加 @artist / 删除 @artist"],
  "角色": ["设定角色，或管理角色档案。", "天童爱丽丝 / list / load 名称 / delete 名称 / clearup / reset"],
  "外型": ["查看或修改穿搭、物种特征、发型瞳色。", "black dress, glasses"],
  "人格": ["直接改角色性格、语气和习惯。", "温柔、黏人、说话简短一点"],
  "关系": ["设置你和角色的关系/空间设定，作为高级覆盖项，不替代自动动线。", "同城暧昧对象，周末经常一起出门"],
  "纯良度": ["普通模式控制角色边界；NSFW 模式控制 NTR/纯爱比例，-1 为纯 NTR，10 为纯爱。", "-1~10 / auto"],
  "新场景": ["开启新的短期场景，避免上一轮话题继续串进来。", ""],
  "回滚": ["回退最近 N 轮对话；输入非数字时按扮演提示撤回并重生成上一轮回复。", "2 / 语气更冷一点"],
  "重答": ["删掉上一条角色回复，用同一句话重新生成；可附加本次扮演提示。", "更主动一点"],
  "记忆": ["查看、搜索、删除或清空当前角色长期记忆。", "查看 / 搜索 关键词 / 删除 ID / 清空 确认"],
  "记住": ["手动写入一条当前角色长期记忆。", "我喜欢你用温柔一点的语气"],
  "忘记": ["删除指定长期记忆，关键词会先列候选。", "ID / 关键词"],
  "推送频率": ["设置每天主动发图次数，0 为关闭。", "3"],
  "调度": ["查看今日主动推送计划。", ""],
  "手动推送": ["强制触发一次主动推送。", "normal / morning / ntr"],
  "测试生图": ["直接用文本测试 ComfyUI 生图链路。", "坐在窗边看雨"],
  "提示词": ["查看最终提示词拼接示例。", ""],
  "生图状态": ["查看 ComfyUI 连通性、模型和参数。", ""],
  "管理": ["打开管理入口。", "角色池 / 会话 / 位置"],
  "turbo": ["切换 Turbo 加速。", "on / off"],
};

function $(selector) { return document.querySelector(selector); }
function $all(selector) { return [...document.querySelectorAll(selector)]; }

async function api(path, options = {}) {
  try {
    return await browserCache.api(path, options);
  } catch (err) {
    if (err?.authExpired) {
      browserCache.setIdentity(null);
      window.location.href = "/";
    }
    throw err;
  }
}

function toast(message, kind = "info") {
  const el = $("#toast");
  el.hidden = false;
  el.dataset.kind = kind;
  el.setAttribute("role", kind === "error" ? "alert" : "status");
  el.textContent = message;
  window.clearTimeout(toast._timer);
  toast._timer = window.setTimeout(() => { el.hidden = true; }, 4200);
}

function setBusy(button, busy) {
  if (!button) return;
  button.disabled = busy;
  // 只改写按钮内的直接文本节点，避免 textContent 覆写销毁 SVG 图标等子元素
  const textNode = [...button.childNodes].find(node => node.nodeType === 3 && node.textContent.trim());
  if (busy) {
    if (!button.dataset.originalText) button.dataset.originalText = (textNode ? textNode.textContent : button.textContent).trim();
    if (textNode) textNode.textContent = button.dataset.originalText + "…";
    if (!button.querySelector(".spinner")) {
      const spinner = document.createElement("span");
      spinner.className = "spinner";
      spinner.setAttribute("aria-hidden", "true");
      button.prepend(spinner);
    }
    button.setAttribute("aria-busy", "true");
  } else {
    if (textNode) textNode.textContent = button.dataset.originalText || textNode.textContent;
    button.querySelector(".spinner")?.remove();
    button.removeAttribute("aria-busy");
  }
}

function escapeHtml(value) {
  return String(value ?? "").replace(/[&<>"']/g, ch => ({
    "&": "&amp;",
    "<": "&lt;",
    ">": "&gt;",
    '"': "&quot;",
    "'": "&#39;",
  }[ch]));
}

// 角色卡、衣橱、记忆与日记页面实现在 character_ui.js。

function delay(ms) {
  return new Promise(resolve => window.setTimeout(resolve, ms));
}

// 视图是否对当前用户可见：usage 等管理员视图对普通用户隐藏，无权限路由回退 overview
function isViewAccessible(name) {
  if (!viewMeta[name]) return false;
  if (name === "usage" && state.auth?.role !== "admin") return false;
  return true;
}

// 同步地址栏 hash；push=true 由用户主动导航产生历史记录，其余用 replaceState 不新增历史条目
function syncRouteToHash(route, { push = false } = {}) {
  const target = frontendCore.buildViewRoute(route.view, route.tab);
  if (window.location.hash === target) return;
  if (push) window.location.hash = target;
  else window.history.replaceState(null, "", target);
}

// 按当前地址栏 hash 恢复视图与角色页 tab；hash 与当前状态一致时不重复加载
function applyHashRoute() {
  const route = frontendCore.parseViewRoute(window.location.hash);
  const view = isViewAccessible(route.view) ? route.view : "overview";
  if (view !== state.currentView) {
    switchView(view, { tab: route.tab });
    return;
  }
  if (view === "characters" && route.tab && route.tab !== state.memoryDiaryTab) {
    switchMemoryDiaryTab(route.tab);
    return;
  }
  // 空 hash 保持地址栏原样直接停在 overview；非法或无权限 hash 规范化为当前实际路由
  const tab = view === "characters" ? state.memoryDiaryTab : "";
  if (window.location.hash && window.location.hash !== frontendCore.buildViewRoute(view, tab)) {
    syncRouteToHash({ view, tab });
  }
}

function switchView(name, { tab = "", push = false } = {}) {
  // 无权限视图不切换（hash 入口的回退由 applyHashRoute 处理）
  if (!isViewAccessible(name)) return;
  state.currentView = name;
  _stopOverviewPolling();
  $("#mobile-more").open = false;
  $all(".nav").forEach(btn => {
    const active = btn.dataset.view === name;
    btn.classList.toggle("active", active);
    if (active) btn.setAttribute("aria-current", "page");
    else btn.removeAttribute("aria-current");
  });
  $all(".view").forEach(view => view.classList.toggle("active", view.id === `view-${name}`));
  $("#view-title").textContent = viewMeta[name][0];
  $("#view-subtitle").textContent = viewMeta[name][1];
  if (name === "characters" && tab) switchMemoryDiaryTab(tab, { skipRoute: true });
  syncRouteToHash({ view: name, tab: name === "characters" ? state.memoryDiaryTab : "" }, { push });
  if (name === "overview") { loadFeedbackBoard(); _startOverviewPolling(); }
  if (name === "world") loadWorldSessions();
  if (name === "logs") loadLogs();
  if (name === "usage") loadUsage();
  if (name === "characters") loadCharacterPage();
  if (name === "wardrobe") loadCharacters();
  window.scrollTo({ top: 0, behavior: "instant" });
  if (name === "settings" && state.auth?.role === "admin") loadGlobalModels();
}

async function loadAll({ forceConfig = false } = {}) {
  // 先获取身份，决定是否加载管理员专属数据
  try {
    const me = await api("/api/auth/me");
    state.auth = me.auth || {};
  } catch (err) {
    state.auth = {};
    browserCache.setIdentity(null);
    throw err;
  }
  if (browserCache.setIdentity(state.auth)) {
    const saved = browserCache.restoreSelection();
    state.selectedSession = saved.sessionId || null;
    state.selectedWorldSession = saved.worldSessionId || null;
    state.selectedCharacter = null;
    state.characterData = null;
  }
  const isAdmin = state.auth.role === "admin";
  const userId = state.auth.user_id || "";
  // 非 admin 隐藏管理员面板和导航入口
  document.querySelectorAll(".admin-panel").forEach(el => {
    el.style.display = isAdmin ? "" : "none";
  });
  document.querySelectorAll('.nav[data-view="usage"]').forEach(el => {
    el.style.display = isAdmin ? "" : "none";
  });

  // 管理员才请求 /api/config（非 admin 调用会 403）
  let earlyView = "", earlySession = "";
  const sessionsTask = api("/api/sessions", { onCached: cached => {
    // 缓存不含上次选中用户时等待新列表，不能把仍然有效的选择提前改成第一人。
    if (state.selectedSession && !(cached.sessions || []).some(s => s.session_id === state.selectedSession)) return;
    state.sessions = cached.sessions || [];
    state.sessionsCached = true;
    renderSessionSelector();
    renderChatIdOptions();
    renderWorldSessionList();
    const previousView = state.currentView;
    applyHashRoute();
    if (previousView !== state.currentView) {
      earlyView = state.currentView;
      earlySession = state.selectedSession;
    }
  }}).then(data => {
    state.sessions = data.sessions || [];
    state.sessionsCached = false;
    renderSessionSelector();
    state.selectedWorldSession = frontendCore.resolveSelectedSession(
      state.sessions, state.selectedWorldSession || state.selectedSession, state.auth) || null;
    rememberSessionSelection();
    return data;
  });
  // 先校验恢复的用户仍然存在，再请求该用户的模型配置。
  const tasks = [api("/api/status"), sessionsTask, sessionsTask.then(() => api(modelApiUrl()))];
  if (isAdmin) tasks.push(api("/api/config"));
  const results = await Promise.all(tasks);
  const status = results[0];
  const sessions = results[1];
  const modelData = results[2];
  const config = isAdmin ? results[3] : null;
  state.status = status.status;
  if (config && config.config) {
    state.config = config.config.values;
    state.secretPresent = config.config.secret_present || {};
    state.animaflow = config.animaflow || null;
  } else {
    state.config = state.config || {};
    state.secretPresent = state.secretPresent || {};
  }
  if (modelData) {
    state.globalProfiles = modelData.global_profiles || {};
    state.userProfiles = modelData.user_profiles || {};
    state.profiles = { ...(modelData.global_profiles || {}), ...(modelData.user_profiles || {}) };
  }
  state.sessions = (sessions && sessions.sessions) || [];
  // 普通用户固定为自己的会话；若后端尚无该会话，也占位显示
  if (!isAdmin && userId) {
    const fixedSid = `telegram:${userId}`;
    if (!state.sessions.some(s => s.session_id === fixedSid)) {
      state.sessions.unshift({ session_id: fixedSid, chat_id: userId, character: "", last_interaction: 0, last_interaction_ago: "无记录" });
    }
  }
  renderChatIdOptions();
  renderSessionSelector();
  loadFeedbackBoard();
  renderStatus();
  if (isAdmin) {
    renderConfig({ force: forceConfig });
    await loadGlobalModels({ data: modelData });
  }
  renderWorldSessionList();
  rememberSessionSelection();
  if (earlyView !== state.currentView || earlySession !== state.selectedSession) {
    if (document.querySelector('.nav[data-view="characters"].active')) loadCharacterPage();
    if (document.querySelector('.nav[data-view="wardrobe"].active')) loadCharacters();
  }
  // 初始加载默认停在 overview，需在此启动轮询；switchView 只负责切换视图时的启停
  if (document.querySelector('.nav[data-view="overview"].active')) {
    _startOverviewPolling();
  }
  // 数据与身份就绪后按地址栏 hash 恢复视图（hash 与当前视图一致时不重复加载）
  applyHashRoute();
}

function renderSessionSelector() {
  const select = $("#session-select");
  const fixed = $("#session-select-fixed");
  const isAdmin = state.auth.role === "admin";
  state.selectedSession = frontendCore.resolveSelectedSession(
    state.sessions,
    state.selectedSession,
    state.auth,
  ) || null;
  if (!isAdmin) {
    select.hidden = true;
    fixed.hidden = false;
    const userId = state.auth.user_id || "";
    const fixedSid = userId ? `telegram:${userId}` : "";
    fixed.textContent = fixedSid ? `当前会话: ${fixedSid}` : "未登录";
    return;
  }
  select.hidden = false;
  fixed.hidden = true;
  const opts = ['<option value="">选择会话...</option>'];
  state.sessions.forEach(item => {
    const selected = item.session_id === state.selectedSession ? " selected" : "";
    const frozenTag = item.frozen ? " [已冻结]" : "";
    const hiddenTag = item.hidden ? " [已隐藏]" : "";
    const label = item.character
      ? `${item.character}${frozenTag}${hiddenTag} · ${item.chat_id}`
      : `${String(item.chat_id || item.session_id)}${frozenTag}${hiddenTag}`;
    opts.push(`<option value="${escapeHtml(item.session_id)}"${selected}>${escapeHtml(label)}</option>`);
  });
  select.innerHTML = opts.join("");
  // 确保选中状态与 state 一致
  select.value = state.selectedSession || "";
}

async function selectSession(sessionId) {
  state.selectedSession = sessionId || null;
  state.characterData = null;
  state.characterDataCached = false;
  state.selectedCharacter = null;
  renderWardrobePanel();
  renderSessionSelector();
  rememberSessionSelection();
  if (!sessionId) return;
  loadFeedbackBoard();
  if (document.querySelector('.nav[data-view="characters"].active')) {
    await loadCharacterPage();
  }
  if (document.querySelector('.nav[data-view="wardrobe"].active')) await loadCharacters();
}

function sessionLabel(sessionId) {
  const item = state.sessions.find(s => s.session_id === sessionId);
  return item ? (item.character || item.chat_id || sessionId) : sessionId;
}

function renderStatus() {
  const s = state.status;
  const botCard = $("#metric-bot-card");
  const genCard = $("#metric-generate-card");
  const llmCard = $("#metric-llm-card");
  botCard.className = "metric " + (s.bot_running ? "status-on" : "status-off");
  $("#metric-bot").textContent = s.bot_running ? "运行中" : "未启动";
  $("#metric-sessions").textContent = String(s.sessions_count);
  genCard.className = "metric " + (s.generating ? "status-busy" : "status-on");
  $("#metric-generate").textContent = s.generating ? "生成中" : "空闲";
  const llmReady = Number(Boolean(s.chat_llm_configured)) + Number(Boolean(s.image_llm_configured));
  const llmClass = llmReady === 2 ? "status-on" : llmReady === 0 ? "status-off" : "status-partial";
  llmCard.className = "metric " + llmClass;
  $("#metric-llm").textContent = `${llmReady}/2 已配置`;
  $("#bot-name").textContent = s.bot_username ? `@${s.bot_username}` : (s.token_configured ? "Token 已填写" : "Token 未填写");
  $("#status-web-url").textContent = s.web_url;
  $("#status-config-path").textContent = s.config_path;
  $("#status-state-path").textContent = s.state_db_path || "-";
  $("#status-process").textContent = s.process_id ? `PID ${s.process_id}` : "-";
  $("#status-launch-script").textContent = s.launch_script || "-";
  $("#status-comfyui").textContent = s.comfyui_url || "-";
  $("#status-chat-llm-model").textContent = s.chat_llm_model ? `${s.chat_llm_model} @ ${s.chat_llm_api_base}` : "-";
  $("#status-image-llm-model").textContent = s.image_llm_model ? `${s.image_llm_model} @ ${s.image_llm_api_base}` : "-";
  $("#status-vision-llm-model").textContent = s.vision_llm_model ? `${s.vision_llm_model} @ ${s.vision_llm_api_base}` : "未配置";
  const startBtn = $("#bot-start-btn");
  const stopBtn = $("#bot-stop-btn");
  if (startBtn && stopBtn) {
    startBtn.style.display = s.bot_running ? "none" : "";
    stopBtn.style.display = s.bot_running ? "" : "none";
  }
}

let _overviewPollTimer = null;
function _startOverviewPolling() {
  if (_overviewPollTimer) return;
  _overviewPollTimer = window.setInterval(async () => {
    try {
      const data = await api(`/api/status?t=${Date.now()}`);
      state.status = data.status;
      renderStatus();
    } catch (_) { /* 轮询失败静默忽略 */ }
  }, 15000);
}

function _stopOverviewPolling() {
  if (_overviewPollTimer) {
    window.clearInterval(_overviewPollTimer);
    _overviewPollTimer = null;
  }
}

function updateFeedbackCharCount() {
  const ta = document.querySelector("#feedback-form textarea[name=content]");
  const counter = document.querySelector("#feedback-form .feedback-char-count");
  if (!ta || !counter) return;
  const remaining = 2000 - String(ta.value || "").length;
  counter.textContent = `剩余 ${remaining} 字符`;
  counter.style.color = remaining < 100 ? "var(--warn)" : "var(--muted)";
}

function feedbackApiPath() {
  const sid = state.selectedSession || "";
  return sid ? `/api/feedback?session_id=${encodeURIComponent(sid)}` : "/api/feedback";
}

function renderFeedback(data) {
  const list = $("#feedback-list");
  const scope = $("#feedback-scope");
  if (!list || !scope) return;
  const currentName = data.current_user_name || sessionLabel(data.current_session_id || state.selectedSession || "") || "当前用户";
  scope.textContent = data.is_admin
    ? `管理员视图：显示全部反馈；当前提交身份为 ${currentName}`
    : `当前身份：${currentName}`;
  const sections = data.sections || [];
  if (!sections.length) {
    list.innerHTML = `<div class="empty-state">暂无反馈。</div>`;
    return;
  }
  list.innerHTML = sections.map(item => `
    <article class="feedback-item">
      <div class="feedback-item-head">
        <strong>${escapeHtml(item.user_name || item.session_id || "用户")}</strong>
        <span>${escapeHtml(item.session_id || "")}</span>
      </div>
      <div class="feedback-content">${escapeHtml(item.content || "（空）")}</div>
    </article>
  `).join("");
}

async function loadFeedbackBoard() {
  const list = $("#feedback-list");
  if (!list || !state.auth?.role) return;
  try {
    const data = await api(feedbackApiPath());
    renderFeedback(data);
  } catch (err) {
    list.innerHTML = `<div class="empty-state">反馈加载失败：${escapeHtml(err.message)}</div>`;
  }
}

function configTextareaValue(value) {
  return frontendCore.configTextareaValue(value);
}

function inputFor([key, label, type, layout], values) {
  const fieldId = "field-" + key;
  const wrap = document.createElement("div");
  const layoutClasses = String(layout || "").split(/\s+/).filter(Boolean).map(item => `field-${item}`);
  wrap.className = ["field-wrap", ...layoutClasses].join(" ");
  const labelEl = document.createElement("label");
  labelEl.htmlFor = fieldId;
  labelEl.textContent = label;
  wrap.appendChild(labelEl);
  let input;
  const extraNodes = [];
  const value = values[key];
  if (type === "textarea" || type === "list") {
    input = document.createElement("textarea");
    input.rows = layoutClasses.includes("field-tall") ? 8 : (type === "list" ? 3 : 4);
    input.value = configTextareaValue(value);
  } else if (type === "bool") {
    input = document.createElement("select");
    input.innerHTML = `<option value="true">开启</option><option value="false">关闭</option>`;
    input.value = value ? "true" : "false";
  } else if (type === "tristate") {
    input = document.createElement("select");
    input.innerHTML = `<option value="">跟随全局</option><option value="true">开启</option><option value="false">关闭</option>`;
    input.value = value === true || value === "true" ? "true" : (value === false || value === "false" ? "false" : "");
  } else if (type === "encounter_strength") {
    input = document.createElement("select");
    input.innerHTML = `<option value="low">低</option><option value="medium">中</option><option value="high">高</option>`;
    const text = String(value ?? "").trim().toLowerCase();
    const aliases = { low: "low", "低": "low", medium: "medium", mid: "medium", "中": "medium", high: "high", "高": "high" };
    let normalized = aliases[text];
    if (!normalized && text !== "") {
      const legacyChance = Number(text);
      if (Number.isFinite(legacyChance)) normalized = legacyChance <= (1 / 3) ? "low" : (legacyChance >= (2 / 3) ? "high" : "medium");
    }
    input.value = normalized || "medium";
    const hint = document.createElement("p");
    hint.className = "field-hint";
    hint.textContent = "仅作为模型判断的软倾向，不对应固定概率；模型仍会结合双方动线、关系和既往邂逅决定。";
    extraNodes.push(hint);
  } else if (type.startsWith("select:")) {
    input = document.createElement("select");
    const options = type.slice(7).split(",");
    input.innerHTML = options.map(opt => `<option value="${opt}">${opt || "默认"}</option>`).join("");
    input.value = value ?? "";
  } else if (type === "style_combo") {
    input = document.createElement("input");
    input.type = "text";
    input.value = value ?? "";
    input.placeholder = "留空则不注入画风/画师";
    const listId = `${fieldId}-options`;
    input.setAttribute("list", listId);
    const datalist = document.createElement("datalist");
    datalist.id = listId;
    const styles = state.characterData?.style_pool || [];
    datalist.innerHTML = styles.map(style => `<option value="${escapeHtml(style)}"></option>`).join("");
    extraNodes.push(datalist);
    const hint = document.createElement("p");
    hint.className = "field-hint";
    hint.textContent = "可从画风池选择，也可手动输入；留空表示本角色不注入画风。";
    extraNodes.push(hint);
  } else if (type === "model_select") {
    input = document.createElement("select");
    const profiles = state.globalProfiles || state.profiles || {};
    const profileIds = Object.keys(profiles);
    const opts = ['<option value="">默认</option>'];
    profileIds.forEach(id => {
      const p = profiles[id];
      const lbl = `${escapeHtml(id)} · ${escapeHtml(p?.name || p?.model || "")}`;
      opts.push(`<option value="${escapeHtml(id)}">${lbl}</option>`);
    });
    input.innerHTML = opts.join("");
    input.value = value ?? "";
  } else if (type === "animaflow_select") {
    input = document.createElement("select");
    const workflows = Array.isArray(state.animaflow?.workflows)
      ? state.animaflow.workflows.filter(item => !item.deprecated)
      : [];
    const opts = workflows.map(item => (
      `<option value="${escapeHtml(item.name || "")}">${escapeHtml(item.name || "")}</option>`
    ));
    if (value && !workflows.some(item => item.name === value)) {
      opts.unshift(`<option value="${escapeHtml(value)}">${escapeHtml(value)} · 尚未检测</option>`);
    }
    input.innerHTML = opts.join("");
    input.value = value ?? "";
    const hint = document.createElement("p");
    hint.className = "field-hint animaflow-workflow-hint";
    hint.textContent = state.animaflow?.error
      ? `检测失败：${state.animaflow.error}`
      : (state.animaflow?.description || "开启后从 /anima/workflows 动态加载。弃用工作流不会列出。");
    extraNodes.push(hint);
  } else {
    input = document.createElement("input");
    input.type = type === "secret" ? "password" : type;
    if (type === "number") {
      input.inputMode = "decimal";
      input.step = key === "animaflow_cfg" ? "any" : "1";
      if (key === "purity") {
        input.min = "-1";
        input.max = "10";
      }
    }
    input.value = type === "secret" ? "" : (value ?? "");
    if (type === "secret" && state.secretPresent[key]) input.placeholder = "已保存；留空不修改";
  }
  input.id = fieldId;
  input.name = key;
  if (key === "relationship") {
    const hint = document.createElement("p");
    hint.className = "field-hint";
    hint.textContent = "描述人物当前的生活状态、居住或工作处境，以及与用户的关系；作为生成角色动线的重要参考。";
    extraNodes.push(hint);
  } else if (key === "nsfw_mode") {
    const hint = document.createElement("p");
    hint.className = "field-hint";
    hint.textContent = "主动提供 explicit 图片与文案，并让动线生成成人剧情。";
    extraNodes.push(hint);
  } else if (key === "purity") {
    const hint = document.createElement("p");
    hint.className = "field-hint";
    hint.textContent = "NSFW 下只控制剧情比例：-1 为纯 NTR，10 为纯爱，中间值线性分配。";
    extraNodes.push(hint);
  }
  wrap.appendChild(input);
  extraNodes.forEach(node => wrap.appendChild(node));
  return wrap;
}

function applyAnimaflowStateToForm(form, data, { resetDefaults = false } = {}) {
  if (!form || !data) return;
  state.animaflow = data;
  const select = form.elements.namedItem("animaflow_workflow");
  const workflows = Array.isArray(data.workflows) ? data.workflows.filter(item => !item.deprecated) : [];
  if (select) {
    select.innerHTML = workflows.map(item => (
      `<option value="${escapeHtml(item.name || "")}">${escapeHtml(item.name || "")}</option>`
    )).join("");
    select.value = data.selected || select.value;
  }
  const cfg = form.elements.namedItem("animaflow_cfg");
  const steps = form.elements.namedItem("animaflow_steps");
  if (resetDefaults) {
    if (cfg) cfg.value = data.defaults?.cfg ?? "";
    if (steps) steps.value = data.defaults?.steps ?? "";
  }
  for (const [input, bounds] of [[cfg, data.cfg_bounds], [steps, data.steps_bounds]]) {
    if (!input) continue;
    if (bounds?.minimum !== null && bounds?.minimum !== undefined) input.min = bounds.minimum;
    else input.removeAttribute("min");
    if (bounds?.maximum !== null && bounds?.maximum !== undefined) input.max = bounds.maximum;
    else input.removeAttribute("max");
  }
  const hint = form.querySelector(".animaflow-workflow-hint");
  if (hint) {
    const fallbackText = data.legacy_fallback
      ? `AnimaFlow 发现失败，已自动回退 turbo_v1 兼容接口：${data.fallback_reason || "未知原因"}。`
      : "";
    const negText = data.supports_negative ? "该工作流会使用负面提示词。" : "该工作流不构造负面提示词。";
    const defaultsText = data.defaults?.cfg == null || data.defaults?.steps == null
      ? "未公开数值的参数将留空并使用 AnimaFlow 服务端默认。" : "";
    hint.textContent = `${fallbackText} ${data.description || "已加载工作流"} ${negText} ${defaultsText}`.trim();
  }
}

async function discoverAnimaflow(form, workflow = "") {
  const data = await api("/api/admin/animaflow/discover", {
    method: "POST",
    body: { workflow },
  });
  applyAnimaflowStateToForm(form, data.animaflow, { resetDefaults: true });
  return data.animaflow;
}

function wireAnimaflowConfig(form) {
  const toggle = form.elements.namedItem("animaflow_enabled");
  const workflow = form.elements.namedItem("animaflow_workflow");
  const detailWraps = [...form.querySelectorAll(".field-animaflow-detail")];
  const nativeDetailWraps = [...form.querySelectorAll(".field-native-image-detail")];
  const sync = () => {
    const enabled = toggle?.value === "true";
    detailWraps.forEach(wrap => {
      wrap.hidden = !enabled;
      const control = wrap.querySelector("input, select, textarea");
      if (control) control.disabled = !enabled;
    });
    nativeDetailWraps.forEach(wrap => {
      wrap.hidden = enabled;
      const control = wrap.querySelector("input, select, textarea");
      if (control) control.disabled = enabled;
    });
    if (toggle) toggle.setAttribute("aria-expanded", enabled ? "true" : "false");
  };
  if (state.animaflow && !state.animaflow.error) {
    applyAnimaflowStateToForm(form, state.animaflow, { resetDefaults: false });
  }
  if (toggle) {
    toggle.setAttribute("aria-controls", "field-animaflow_workflow");
    toggle.addEventListener("change", async () => {
      sync();
      if (toggle.value !== "true") return;
      toggle.disabled = true;
      try {
        const detected = await discoverAnimaflow(form, workflow?.value || "");
        toast(detected.legacy_fallback ? "AnimaFlow 检测失败，已回退 turbo_v1" : "已检测 AnimaFlow 工作流");
      } catch (err) {
        toggle.value = "false";
        sync();
        toast(err.message, "error");
      } finally {
        toggle.disabled = false;
      }
    });
  }
  if (workflow) {
    workflow.addEventListener("change", async () => {
      workflow.disabled = true;
      try {
        const detected = await discoverAnimaflow(form, workflow.value);
        toast(detected.legacy_fallback ? "工作流检测失败，已回退 turbo_v1 默认值" : "已载入工作流默认 CFG 与步数");
      } catch (err) {
        toast(err.message, "error");
      } finally {
        workflow.disabled = false;
      }
    });
  }
  sync();
}

function wireCrossWorldConfig(form) {
  const toggle = form.elements.namedItem("cross_world_enabled");
  const detailWraps = [...form.querySelectorAll(".field-cross-world-detail")];
  const sync = () => {
    const enabled = toggle?.value === "true";
    detailWraps.forEach(wrap => {
      wrap.hidden = !enabled;
      const control = wrap.querySelector("input, select, textarea");
      if (control) control.disabled = !enabled;
    });
    if (toggle) toggle.setAttribute("aria-expanded", enabled ? "true" : "false");
  };
  if (toggle) {
    toggle.setAttribute("aria-controls", detailWraps.map(wrap => wrap.querySelector("input, select, textarea")?.id).filter(Boolean).join(" "));
    toggle.addEventListener("change", sync);
  }
  sync();
}

// 设置页未保存修改提示条；dirty 时显示，提示自动刷新保留了表单内容
function syncConfigDirtyNotice(dirty) {
  const notice = $("#config-dirty-notice");
  if (notice) notice.hidden = !dirty;
}

function renderConfig({ force = false } = {}) {
  const form = $("#config-form");
  // 表单有未保存修改时不静默重建（刷新/启动停止机器人等全量加载会走到这里）；
  // 只有保存成功或用户点「撤销未保存」（force）才允许覆盖表单内容。
  if (!force && form.dataset.dirty === "true") {
    syncConfigDirtyNotice(true);
    return;
  }
  form.innerHTML = "";
  for (const [title, fields] of configSections) {
    const fs = document.createElement("details");
    fs.className = "form-section config-section";
    fs.open = !window.matchMedia("(max-width: 760px)").matches;
    fs.innerHTML = `<summary>${title}</summary>`;
    const grid = document.createElement("div");
    grid.className = "field-grid";
    const samplingGrid = document.createElement("div");
    samplingGrid.className = "field-grid sampling-detail-grid";
    fields.forEach(field => {
      const layouts = String(field[3] || "").split(/\s+/).filter(Boolean);
      const target = layouts.includes("sampling-detail") ? samplingGrid : grid;
      target.appendChild(inputFor(field, state.config || {}));
    });
    fs.appendChild(grid);
    if (samplingGrid.children.length) {
      const panel = document.createElement("div");
      panel.id = "model-sampling-details";
      panel.className = "sampling-detail-panel";
      panel.dataset.configDetails = "sampling";
      panel.innerHTML = `
        <div class="sampling-detail-head">
          <strong>采样参数详情</strong>
          <span>关闭总开关时保留当前配置值，但请求模型时不会下发这些参数。</span>
        </div>`;
      panel.appendChild(samplingGrid);
      fs.appendChild(panel);
    }
    form.appendChild(fs);
  }
  const samplingToggle = form.elements.namedItem("llm_sampling_params_enabled");
  // 展开浏览器发现的无效字段，确保折叠设置仍可定位并修正。
  form.oninvalid = null;
  if (!form.dataset.revealInvalidBound) {
    form.addEventListener("invalid", event => {
      let section = event.target.closest("details");
      while (section) { section.open = true; section = section.parentElement?.closest("details"); }
    }, true);
    form.dataset.revealInvalidBound = "true";
  }
  const samplingPanel = form.querySelector('[data-config-details="sampling"]');
  const syncSamplingDetails = () => {
    const expanded = samplingToggle?.value === "true";
    if (samplingPanel) samplingPanel.hidden = !expanded;
    if (samplingToggle) samplingToggle.setAttribute("aria-expanded", expanded ? "true" : "false");
  };
  if (samplingToggle) {
    samplingToggle.setAttribute("aria-controls", "model-sampling-details");
    samplingToggle.addEventListener("change", syncSamplingDetails);
  }
  syncSamplingDetails();
  wireAnimaflowConfig(form);
  wireCrossWorldConfig(form);
  const actions = document.createElement("div");
  actions.className = "form-actions";
  actions.innerHTML = `<button class="btn" type="button" id="reload-config">撤销未保存</button><button class="btn primary" type="submit">保存设置</button>`;
  form.appendChild(actions);
  $("#reload-config").onclick = () => loadAll({ forceConfig: true }).then(() => toast("已重新载入配置"));
  // 脏检查：任何输入改动标记 dirty（oninput/onchange 赋值不叠加监听器，重建后只需重挂一次）
  form.dataset.dirty = "false";
  syncConfigDirtyNotice(false);
  const markDirty = () => {
    form.dataset.dirty = "true";
    syncConfigDirtyNotice(true);
  };
  form.oninput = markDirty;
  form.onchange = markDirty;
}

function formValues(form) {
  const values = {};
  new FormData(form).forEach((value, key) => { values[key] = value; });
  return values;
}

function renderChatIdOptions() {
  const list = $("#chat-id-options");
  if (!list) return;
  list.innerHTML = state.sessions.map(item => {
    const value = item.chat_id || String(item.session_id || "").replace(/^telegram:/, "");
    return `<option value="${escapeHtml(value)}">${escapeHtml(item.character || "")}</option>`;
  }).join("");
}

function selectedModelUserId() {
  if (state.auth?.role === "admin") {
    return (state.selectedSession || "").startsWith("telegram:") ? state.selectedSession.replace("telegram:", "") : "";
  }
  return state.auth?.user_id || "";
}

function modelApiUrl(path = "/api/models") {
  const userId = selectedModelUserId();
  if (state.auth?.role === "admin" && userId) {
    const sep = path.includes("?") ? "&" : "?";
    return `${path}${sep}user_id=${encodeURIComponent(userId)}`;
  }
  return path;
}

// 角色管理异步操作实现在 character_ui.js。

// 模型下拉统一显示「品牌 + 型号 + 来源」；来源从 profile 所属渠道推导，换渠道后标签自动跟随。
function profileChannelLabel(profile, channels) {
  const channelId = String((profile || {}).channel || "");
  if (!channelId) return "";
  const channel = (channels || {})[channelId] || {};
  return String(channel.name || channel.provider || channelId);
}

function profileOptionLabel(profile, id, channels) {
  const profile_ = profile || {};
  const base = String(profile_.name || profile_.model || id || "");
  const source = profileChannelLabel(profile_, channels);
  return escapeHtml(source ? `${base} · ${source}` : base);
}

function profileOptionTitle(profile, id, channels) {
  const profile_ = profile || {};
  const parts = [String(id || "")];
  if (profile_.channel) parts.push(`渠道 ${profile_.channel}`);
  else if (profile_.model) parts.push(String(profile_.model));
  if (profile_.provider_order) parts.push(`优先 ${profile_.provider_order}`);
  if (profile_.provider_only) parts.push(`仅 ${profile_.provider_only}`);
  return escapeHtml(parts.filter(Boolean).join(" · "));
}

function modelProfileOption(profile, id, channels) {
  return `<option value="${escapeHtml(id)}" title="${profileOptionTitle(profile, id, channels)}">${profileOptionLabel(profile, id, channels)}</option>`;
}

function syncConfigGlobalProfileSelects() {
  const profiles = state.globalProfiles || {};
  const channels = state.channels || {};
  const options = Object.keys(profiles).sort((a, b) => {
    const labelA = (profiles[a] || {}).name || a;
    const labelB = (profiles[b] || {}).name || b;
    return labelA.localeCompare(labelB);
  }).map(id => modelProfileOption(profiles[id], id, channels)).join("");
  for (const key of ["default_chat_model_profile", "default_fast_model_profile", "default_vision_model_profile"]) {
    const select = document.querySelector(`#config-form select[name="${key}"]`);
    if (!select) continue;
    const currentValue = select.value;
    const missingOption = currentValue && !profiles[currentValue]
      ? `<option value="${escapeHtml(currentValue)}">${escapeHtml(currentValue)} · 已不存在</option>`
      : "";
    select.innerHTML = `<option value="">默认</option>${options}${missingOption}`;
    select.value = currentValue;
  }
}

// Kimi K2.7 Code 强制思考：统一判定模型名与同步思考选项可用状态，全局/用户表单共用
const THINKING_EFFORT_LEVELS = ["none", "minimal", "low", "medium", "high", "xhigh", "max"];
const KIMI_K27_THINKING_HINT = "Kimi K2.7 Code 强制思考；OpenCode Go 不接受 none";

function thinkingEffortOptions(labelPrefix = "") {
  return THINKING_EFFORT_LEVELS.map(value => `<option value="${value}">${labelPrefix}${value}</option>`).join("");
}

function modelProtocolOptions() {
  return `<option value="openai">OpenAI Chat Completions</option>
    <option value="gemini">Gemini GenerateContent</option>
    <option value="anthropic">Claude Messages</option>`;
}

function isKimiK27Model(model) {
  const value = String(model || "").trim().toLowerCase().replaceAll("_", "-");
  return value.includes("kimi-k2.7-code") || value.includes("kimi-k2-7-code") || value.startsWith("kimi-for-coding");
}

function syncThinkingCapabilityOptions(selectEl, locked, blockedValues) {
  if (!selectEl) return;
  for (const value of blockedValues) {
    const option = selectEl.querySelector(`option[value="${value}"]`);
    if (option) option.disabled = locked;
  }
  if (locked && blockedValues.includes(selectEl.value)) selectEl.value = "";
  selectEl.title = locked ? KIMI_K27_THINKING_HINT : "";
}

async function loadGlobalModels({ selectedProfileId = "", selectedChannelId = "", data = null } = {}) {
  const box = $("#global-model-manager");
  if (!box || state.auth?.role !== "admin") return;
  const modelData = data || await api("/api/models");
  const globalProfiles = modelData.global_profiles || {};
  const availableGlobalModels = Array.isArray(modelData.available_global_models)
    ? modelData.available_global_models
    : [];
  const channels = modelData.channels || {};
  state.globalProfiles = globalProfiles;
  state.channels = channels;
  state.profiles = { ...globalProfiles, ...(state.userProfiles || {}) };
  syncConfigGlobalProfileSelects();

  const providerPresets = Array.isArray(modelData.provider_presets) && modelData.provider_presets.length
    ? modelData.provider_presets
    : [{ id: "custom", name: "自定义", base_url: "" }];
  const profileOptions = Object.keys(globalProfiles).sort((a, b) => {
    const labelA = String((globalProfiles[a] || {}).name || a);
    const labelB = String((globalProfiles[b] || {}).name || b);
    return labelA.localeCompare(labelB);
  }).map(id => modelProfileOption(globalProfiles[id], id, channels)).join("");
  const channelOptions = Object.keys(channels).sort((a, b) => {
    const labelA = String((channels[a] || {}).name || a);
    const labelB = String((channels[b] || {}).name || b);
    return labelA.localeCompare(labelB);
  }).map(id => {
    const channel = channels[id] || {};
    const keyState = channel.api_key ? "已配置密钥" : "未配置密钥";
    return `<option value="${escapeHtml(id)}">${escapeHtml(channel.name || id)} · ${escapeHtml(channel.base_url || "")} · ${keyState}</option>`;
  }).join("");
  const providerOptions = providerPresets.map(item => {
    const preset = item || {};
    const suffix = preset.base_url ? ` · ${preset.base_url}` : "";
    return `<option value="${escapeHtml(preset.id || "")}">${escapeHtml(preset.name || preset.id || "自定义")}${escapeHtml(suffix)}</option>`;
  }).join("");
  const modelCatalogId = "available-global-model-list";
  const channelModels = modelData.channel_models || {};
  const renderModelCatalog = () => {
    const datalist = document.getElementById(modelCatalogId);
    if (!datalist) return;
    const channelId = form.elements.channel.value;
    const label = channelId ? `${(channels[channelId] || {}).name || channelId} 渠道模型` : "";
    const ids = channelId
      ? (channelModels[channelId] || [])
      : availableGlobalModels.map(item => (item || {}).id || "");
    datalist.innerHTML = ids.filter(Boolean).map(id =>
      `<option value="${escapeHtml(id)}" label="${escapeHtml(label)}"></option>`
    ).join("");
  };

  box.innerHTML = `
    <div class="model-channel-manager">
      <div class="global-model-toolbar">
        <label>选择已有渠道
          <select id="model-channel-select">
            <option value="">新建渠道</option>
            ${channelOptions}
          </select>
        </label>
        <button id="model-channel-new" class="btn" type="button">新建渠道</button>
        <span class="muted">已配置 ${Object.keys(channels).length} 个渠道；改一次 Base URL 或 API Key，该渠道下所有模型同时生效</span>
      </div>
      <form id="model-channel-form" class="global-model-form">
        <div class="global-model-form-grid">
          <label>供应商<select name="provider">${providerOptions}</select></label>
          <label>渠道 ID<input name="channel_id" placeholder="openrouter" autocomplete="off" required></label>
          <label>渠道名称<input name="name" placeholder="OpenRouter" autocomplete="off"></label>
          <label>Base URL<input name="base_url" placeholder="https://openrouter.ai/api/v1" autocomplete="off" required></label>
          <label>API Key<input name="api_key" type="password" placeholder="填写新密钥；编辑时留空保留" autocomplete="new-password"></label>
          <label>SOCKS 代理<input name="proxy" placeholder="可选，socks5://127.0.0.1:7789" autocomplete="off"></label>
        </div>
        <div class="form-actions global-model-actions">
          <button id="model-channel-save" class="btn primary" type="submit">新建渠道</button>
          <button id="model-channel-delete" class="btn danger" type="button" disabled>删除渠道</button>
        </div>
        <p class="muted">渠道是端点与密钥的单一来源：模型 profile 只选渠道 + 填模型名。选供应商会带入默认 Base URL（例如 OpenRouter 为 https://openrouter.ai/api/v1），换 key 或换网关只需改渠道一处。API Key 永不回显，编辑时留空即保留；仍被模型引用的渠道不能删除。</p>
      </form>
    </div>
    <div class="global-model-toolbar">
      <label>选择已有全局 profile
        <select id="global-model-profile-select">
          <option value="">新建全局 profile</option>
          ${profileOptions}
        </select>
      </label>
      <button id="global-model-new" class="btn" type="button">新建全局 profile</button>
      <span class="muted">已配置 ${Object.keys(globalProfiles).length} 个；启动时发现 ${availableGlobalModels.length} 个可用模型</span>
    </div>
    <form id="global-model-profile-form" class="global-model-form">
      <div class="global-model-form-grid">
        <label>Profile ID<input name="profile_id" placeholder="glm-5.2" autocomplete="off" required></label>
        <label>显示名称<input name="name" placeholder="GLM 5.2" autocomplete="off"></label>
        <label>渠道<select name="channel">
          <option value="">不使用渠道（自定义 Base URL）</option>
          ${channelOptions}
        </select></label>
        <label>Base URL<input name="base_url" placeholder="https://api.example.com/v1" autocomplete="off" required></label>
        <label>API Key<input name="api_key" type="password" placeholder="填写新密钥；编辑时留空保留" autocomplete="new-password"></label>
        <label>模型名<input name="model" list="${modelCatalogId}" placeholder="从渠道模型中选择或手填" autocomplete="off" required></label>
        <label>API 协议<select name="protocol">${modelProtocolOptions()}</select></label>
        <label>路由优先<input name="provider_order" placeholder="可选，如 deepinfra/fp8" autocomplete="off"></label>
        <label>路由锁定<input name="provider_only" placeholder="可选，如 deepinfra/fp8" autocomplete="off"></label>
        <label>最大 tokens<input name="max_tokens" type="number" min="1" step="1" inputmode="numeric" placeholder="可选，下限 8192"></label>
        <label>超时秒数<input name="timeout" type="number" min="1" step="1" inputmode="numeric" placeholder="可选"></label>
        <label>默认思考 Effort<select name="thinking_effort">
          <option value="">不指定（沿用模型开关）</option>
          ${thinkingEffortOptions()}
        </select></label>
      </div>
      <p class="field-hint">Gemini 4 Hydrogen 和 Command Code 的 Claude Sonnet 5.5 选 none 时使用最低档 low。</p>
      <label>额外提示词<textarea name="extra_prompt" rows="4" placeholder="可选；纠正这个模型的特定习惯，例如避免某种固定口癖"></textarea></label>
      <p class="field-hint">只对这个 profile 生效；作为 system 规则放在本轮输入前，对话、快速与视觉任务复用同一 profile 时都会携带。</p>
      <datalist id="${modelCatalogId}"></datalist>
      <div class="form-actions global-model-actions">
        <button id="global-model-save" class="btn primary" type="submit">添加全局模型</button>
        <button id="global-model-delete" class="btn danger" type="button" disabled>删除全局模型</button>
      </div>
      <p class="muted">选择渠道后 Base URL 与 API Key 由渠道提供，模型名候选也随即收窄为该渠道启动时发现的模型（仍可手填）；只有不使用渠道时才需要手填 Base URL 与密钥。路由优先（provider.order）只声明顺序，首选上游不可用时（含上游 429 限流）会自动回退到其他供应商，适合 MiMo 这类单一上游容易被限流的模型；路由锁定（provider.only）是硬白名单，名单内端点全部不可用时请求直接失败、不会回退。默认思考 Effort 会随该 profile 生效，但用户级思考设置仍有更高优先级。DeepSeek V4 实际区分“思考开关”和 effort；Kimi K2.7 Code 不允许 none，实测 minimal、low、medium、high、xhigh、max 均可请求；Kimi K3 原生档位为 low、high、max。兼容端点可能忽略思考参数，首页模型测试显示的实际返回长度才是最终结果。API Key 永远不会回显；编辑时留空即可保留。</p>
    </form>
  `;

  const form = $("#global-model-profile-form");
  const profileSelect = $("#global-model-profile-select");
  const profileIdInput = form.elements.profile_id;
  const modelInput = form.elements.model;
  const saveButton = $("#global-model-save");
  const deleteButton = $("#global-model-delete");
  const syncGlobalThinkingCapability = () => {
    syncThinkingCapabilityOptions(form.elements.thinking_effort, isKimiK27Model(modelInput.value), ["none"]);
  };

  const channelForm = $("#model-channel-form");
  const channelSelect = $("#model-channel-select");
  const channelIdInput = channelForm.elements.channel_id;
  const channelKeyInput = channelForm.elements.api_key;
  const channelSaveButton = $("#model-channel-save");
  const channelDeleteButton = $("#model-channel-delete");

  const applyProviderPreset = () => {
    const preset = providerPresets.find(item => String(item.id || "") === channelForm.elements.provider.value) || {};
    if (preset.base_url && !channelForm.elements.base_url.value.trim()) {
      channelForm.elements.base_url.value = preset.base_url;
    }
    if (preset.name && !channelForm.elements.name.value.trim()) {
      channelForm.elements.name.value = preset.name;
    }
    if (!channelForm.dataset.editingChannelId && preset.id && preset.id !== "custom" && !channelIdInput.value.trim()) {
      channelIdInput.value = preset.id;
    }
  };

  const showChannel = channelId => {
    channelForm.reset();
    delete channelForm.dataset.editingChannelId;
    channelIdInput.readOnly = false;
    channelDeleteButton.disabled = true;
    channelSaveButton.textContent = "新建渠道";
    channelKeyInput.placeholder = "填写新密钥";
    const channel = channels[channelId];
    if (!channel) {
      applyProviderPreset();
      return;
    }
    channelForm.dataset.editingChannelId = channelId;
    channelIdInput.value = channelId;
    channelIdInput.readOnly = true;
    channelForm.elements.provider.value = channel.provider || "";
    channelForm.elements.name.value = channel.name || "";
    channelForm.elements.base_url.value = channel.base_url || "";
    channelForm.elements.proxy.value = channel.proxy || "";
    channelKeyInput.value = "";
    channelKeyInput.placeholder = channel.api_key ? "已配置；留空保留原密钥" : "尚未配置 API Key";
    channelSaveButton.textContent = "保存渠道修改";
    channelDeleteButton.disabled = false;
  };

  channelForm.elements.provider.onchange = applyProviderPreset;
  channelSelect.onchange = () => showChannel(channelSelect.value);
  $("#model-channel-new").onclick = () => {
    channelSelect.value = "";
    showChannel("");
    channelIdInput.focus();
  };
  channelForm.onsubmit = async event => {
    event.preventDefault();
    const values = formValues(channelForm);
    const channelId = (values.channel_id || "").trim();
    const baseUrl = (values.base_url || "").trim();
    if (!channelId) return toast("请填写渠道 ID", "error");
    if (!baseUrl) return toast("请填写渠道 Base URL", "error");
    const wasEditing = Boolean(channelForm.dataset.editingChannelId);
    if (!wasEditing && channels[channelId]) {
      return toast("该渠道 ID 已存在，请先从上方下拉框选择后再修改", "error");
    }
    const body = {
      _scope: "global",
      provider: (values.provider || "").trim(),
      name: (values.name || "").trim(),
      base_url: baseUrl,
      proxy: (values.proxy || "").trim(),
    };
    const apiKey = (values.api_key || "").trim();
    if (apiKey) body.api_key = apiKey;
    setBusy(channelSaveButton, true);
    try {
      await api(`/api/model-channels/${encodeURIComponent(channelId)}`, { method: "POST", body });
      await loadGlobalModels({
        selectedChannelId: channelId,
        selectedProfileId: form.dataset.editingProfileId || "",
      });
      toast(wasEditing ? "渠道已更新" : "渠道已添加");
    } catch (err) {
      toast(err.message, "error");
    } finally {
      setBusy(channelSaveButton, false);
    }
  };
  channelDeleteButton.onclick = async () => {
    const channelId = channelForm.dataset.editingChannelId || "";
    if (!channelId) return;
    if (!window.confirm(`确认删除渠道「${channelId}」？`)) return;
    setBusy(channelDeleteButton, true);
    try {
      await api(`/api/model-channels/${encodeURIComponent(channelId)}?scope=global`, { method: "DELETE" });
      await loadGlobalModels({ selectedProfileId: form.dataset.editingProfileId || "" });
      toast("渠道已删除");
    } catch (err) {
      toast(err.message, "error");
    } finally {
      setBusy(channelDeleteButton, false);
    }
  };

  const syncProfileChannel = () => {
    const channelId = form.elements.channel.value;
    const hasChannel = Boolean(channelId);
    form.elements.base_url.disabled = hasChannel;
    form.elements.api_key.disabled = hasChannel;
    form.elements.base_url.required = !hasChannel;
    if (hasChannel) {
      form.elements.base_url.value = "";
      form.elements.base_url.placeholder = `由渠道 ${channelId} 提供`;
      form.elements.api_key.value = "";
      form.elements.api_key.placeholder = `由渠道 ${channelId} 提供`;
    } else {
      form.elements.base_url.placeholder = "https://api.example.com/v1";
      form.elements.api_key.placeholder = "填写新密钥；编辑时留空保留";
    }
    // 模型名候选跟随渠道：选定渠道后下拉只列该渠道启动时发现的模型。
    renderModelCatalog();
  };
  form.elements.channel.onchange = syncProfileChannel;

  const showProfile = profileId => {
    form.reset();
    delete form.dataset.catalogSourceProfileId;
    delete form.dataset.editingProfileId;
    profileIdInput.readOnly = false;
    form.elements.api_key.placeholder = "填写新密钥；同端点候选可复用已有密钥";
    saveButton.textContent = "添加全局模型";
    deleteButton.disabled = true;
    const profile = globalProfiles[profileId];
    if (!profile) {
      syncProfileChannel();
      syncGlobalThinkingCapability();
      return;
    }
    form.dataset.editingProfileId = profileId;
    profileIdInput.value = profileId;
    profileIdInput.readOnly = true;
    for (const key of ["name", "base_url", "model", "max_tokens", "timeout", "thinking_effort", "provider_order", "provider_only", "extra_prompt"]) {
      form.elements[key].value = profile[key] ?? "";
    }
    form.elements.protocol.value = profile.protocol || "openai";
    form.elements.channel.value = profile.channel || "";
    form.elements.api_key.value = "";
    form.elements.api_key.placeholder = profile.api_key
      ? "已配置；留空保留原密钥"
      : "尚未配置 API Key";
    saveButton.textContent = "保存全局模型修改";
    deleteButton.disabled = false;
    syncProfileChannel();
    syncGlobalThinkingCapability();
  };

  profileSelect.onchange = () => showProfile(profileSelect.value);
  $("#global-model-new").onclick = () => {
    profileSelect.value = "";
    showProfile("");
    profileIdInput.focus();
  };
  modelInput.onchange = () => {
    syncGlobalThinkingCapability();
    const entry = form.elements.channel.value ? null : availableGlobalModels.find(item => item.id === modelInput.value.trim());
    if (!entry) {
      delete form.dataset.catalogSourceProfileId;
      return;
    }
    form.dataset.catalogSourceProfileId = entry.source_profile_id || "";
    form.elements.base_url.value = entry.api_base || form.elements.base_url.value;
    if (!form.dataset.editingProfileId) {
      form.elements.protocol.value = globalProfiles[entry.source_profile_id]?.protocol || "openai";
      if (!profileIdInput.value.trim()) profileIdInput.value = entry.id || "";
      if (!form.elements.name.value.trim()) form.elements.name.value = entry.id || "";
    }
  };
  modelInput.addEventListener("input", syncGlobalThinkingCapability);
  form.onsubmit = async event => {
    event.preventDefault();
    const values = formValues(form);
    const profileId = (values.profile_id || "").trim();
    if (!profileId) return toast("请填写全局 Profile ID", "error");
    const wasEditing = Boolean(form.dataset.editingProfileId);
    if (!wasEditing && globalProfiles[profileId]) {
      return toast("该全局 Profile ID 已存在，请先从上方下拉框选择后再修改", "error");
    }
    const body = { _scope: "global" };
    const channelId = (values.channel || "").trim();
    if (channelId) body.channel = channelId;
    for (const key of ["name", "model", "protocol", "max_tokens", "timeout", "thinking_effort", "provider_order", "provider_only", "extra_prompt"]) {
      body[key] = (values[key] || "").trim();
    }
    if (!channelId) {
      const baseUrl = (values.base_url || "").trim();
      if (!baseUrl) return toast("请选择渠道或填写 Base URL", "error");
      body.base_url = baseUrl;
      const apiKey = (values.api_key || "").trim();
      if (apiKey) body.api_key = apiKey;
    } else {
      delete form.dataset.catalogSourceProfileId;
    }
    if (form.dataset.catalogSourceProfileId) {
      body._catalog_source_profile_id = form.dataset.catalogSourceProfileId;
    }
    setBusy(saveButton, true);
    try {
      await api(`/api/models/${encodeURIComponent(profileId)}`, { method: "POST", body });
      await loadGlobalModels({
        selectedProfileId: profileId,
        selectedChannelId: channelForm.dataset.editingChannelId || channelSelect.value || "",
      });
      toast(wasEditing ? "全局模型配置已更新" : "全局模型配置已添加");
    } catch (err) {
      toast(err.message, "error");
    } finally {
      setBusy(saveButton, false);
    }
  };
  deleteButton.onclick = async () => {
    const profileId = form.dataset.editingProfileId || "";
    if (!profileId) return;
    if (!window.confirm(`确认删除全局 profile「${profileId}」？所有用户将无法再选择它。`)) return;
    setBusy(deleteButton, true);
    try {
      await api(`/api/models/${encodeURIComponent(profileId)}?scope=global`, { method: "DELETE" });
      await loadGlobalModels();
      toast("全局模型配置已删除");
    } catch (err) {
      toast(err.message, "error");
    } finally {
      setBusy(deleteButton, false);
    }
  };

  if (selectedProfileId && globalProfiles[selectedProfileId]) {
    profileSelect.value = selectedProfileId;
    showProfile(selectedProfileId);
  } else {
    showProfile("");
  }
  if (selectedChannelId && channels[selectedChannelId]) {
    channelSelect.value = selectedChannelId;
    showChannel(selectedChannelId);
  } else {
    showChannel("");
  }
}

async function loadModels() {
  const box = $("#model-manager");
  if (!box) return;
  const url = modelApiUrl();
  const data = await api(url);
  if (url !== modelApiUrl()) return;
  const globalProfiles = data.global_profiles || {};
  const userProfiles = data.user_profiles || {};
  const allProfiles = { ...globalProfiles, ...userProfiles };
  const visionDisabledProfileId = data.vision_disabled_profile_id || "__disabled__";
  const ids = Object.keys(allProfiles).filter(id => id !== visionDisabledProfileId);
  const settings = data.settings || {};
  const globalChannels = data.channels || {};
  const userChannels = data.user_channels || {};
  const channelRows = {};
  for (const [channelId, channel] of Object.entries(globalChannels)) {
    channelRows[channelId] = { ...(channel || {}), owned: false };
  }
  for (const [channelId, channel] of Object.entries(userChannels)) {
    channelRows[channelId] = { ...(channel || {}), owned: true };
  }
  const channelIds = Object.keys(channelRows).sort((a, b) => {
    const labelA = String(channelRows[a].name || a);
    const labelB = String(channelRows[b].name || b);
    return labelA.localeCompare(labelB);
  });
  const channelSelectOptions = channelIds.map(channelId => {
    const channel = channelRows[channelId] || {};
    const keyState = channel.api_key
      ? (channel.owned ? "我的密钥已配置" : "管理员已配置密钥")
      : (channel.owned ? "未配置密钥" : "未配置密钥（使用管理员密钥）");
    return `<option value="${escapeHtml(channelId)}">${escapeHtml(channel.name || channelId)} · ${escapeHtml(channel.base_url || "")} · ${keyState}</option>`;
  }).join("");
  const providerPresets = Array.isArray(data.provider_presets) && data.provider_presets.length
    ? data.provider_presets
    : [{ id: "custom", name: "自定义", base_url: "" }];
  const providerOptions = providerPresets.map(item => {
    const preset = item || {};
    const suffix = preset.base_url ? ` · ${preset.base_url}` : "";
    return `<option value="${escapeHtml(preset.id || "")}">${escapeHtml(preset.name || preset.id || "自定义")}${escapeHtml(suffix)}</option>`;
  }).join("");
  const options = ids.map(id => {
    const p = allProfiles[id] || {};
    const scope = userProfiles[id] ? "私有" : "全局";
    return `<option value="${escapeHtml(id)}" title="${profileOptionTitle(p, id, channelRows)} · ${scope}">${profileOptionLabel(p, id, channelRows)}</option>`;
  }).join("");
  const resolved = data.resolved || {};
  const resolvedText = key => {
    const item = resolved[key] || {};
    if (item.disabled) return "用户已关闭 / - / 未配置 · 思考关";
    const configured = item.configured ? "已配置" : "未配置";
    const profile = item.profile_id || "默认";
    const model = item.model || "-";
    const thinking = item.thinking_effort
      ? ` · effort=${item.thinking_effort}`
      : (item.thinking === undefined ? "" : (item.thinking ? " · 思考开" : " · 思考关"));
    const locked = item.thinking_locked ? " · 模型固定" : "";
    return `${profile} / ${model} / ${item.protocol || "openai"} / ${configured}${thinking}${locked}`;
  };
  const thinkingSelect = (name, label) => `
    <label>${label}<select name="${name}">
      <option value="">跟随模型</option>
      <option value="true">开启</option>
      <option value="false">关闭</option>
      ${thinkingEffortOptions("Effort · ")}
    </select></label>`;
  box.innerHTML = `
    <form id="model-settings-form" class="model-settings-form">
      <label>对话模型<select name="chat_profile_id"><option value="">默认</option>${options}</select></label>
      <label>快速模型<select name="fast_profile_id"><option value="">默认</option>${options}</select></label>
      <label>视觉模型<select name="vision_profile_id"><option value="">跟随全局</option><option value="${escapeHtml(visionDisabledProfileId)}">关闭</option>${options}</select></label>
      ${thinkingSelect("chat_thinking", "对话思考")}
      ${thinkingSelect("fast_thinking", "快速思考")}
      ${thinkingSelect("vision_thinking", "视觉思考")}
      <button class="btn primary" type="submit">保存模型选择</button>
      <p class="muted">视觉模型留空表示跟随管理员设置的全局视觉模型；选择“关闭”才会只对当前用户禁用视觉理解。OpenCode Go 的 Kimi K2.7 Code 不能关闭思考或使用 none；其他非 none 档位可被端点接受。</p>
    </form>
    <div class="model-current">
      <div>当前用户: ${escapeHtml(data.user_id || selectedModelUserId() || "-")}</div>
      <div>对话: ${escapeHtml(resolvedText("chat"))}</div>
      <div>快速: ${escapeHtml(resolvedText("image"))}</div>
      <div>视觉: ${escapeHtml(resolvedText("vision"))}</div>
    </div>
    <form id="model-profile-form" class="inline-manager-form">
      <label>已有私有 Profile<select name="profile_pick">
        <option value="">新建私有 Profile</option>
        ${Object.keys(userProfiles).map(id => modelProfileOption(userProfiles[id], id, channelRows)).join("")}
      </select></label>
      <label>私有 Profile ID<input name="profile_id" placeholder="my-chat-model" autocomplete="off"></label>
      <label>显示名称<input name="name" placeholder="DeepSeek V4 Pro" autocomplete="off"></label>
      <label>渠道<select name="channel">
        <option value="">不使用渠道（自定义 Base URL）</option>
        ${channelSelectOptions}
      </select></label>
      <label>Base URL<input name="base_url" placeholder="https://api.example.com/v1" autocomplete="off"></label>
      <label>API Key<input name="api_key" type="password" placeholder="留空保留旧密钥" autocomplete="new-password"></label>
      <label>模型名<input name="model" list="user-model-catalog" placeholder="从渠道模型中选择或手填" autocomplete="off"></label>
      <label>API 协议<select name="protocol">${modelProtocolOptions()}</select></label>
      <label>默认思考 Effort<select name="thinking_effort"><option value="">沿用模型默认</option>${thinkingEffortOptions()}</select></label>
      <label>路由优先<input name="provider_order" placeholder="可选，如 deepinfra/fp8" autocomplete="off"></label>
      <label>路由锁定<input name="provider_only" placeholder="可选，如 deepinfra/fp8" autocomplete="off"></label>
      <label>最大 tokens<input name="max_tokens" type="number" min="1" step="1" inputmode="decimal" placeholder="可选，下限 8192"></label>
      <label>超时秒数<input name="timeout" type="number" min="1" step="1" inputmode="decimal" placeholder="可选"></label>
      <label>额外提示词<textarea name="extra_prompt" rows="4" placeholder="可选；只纠正这个私有模型的特定习惯"></textarea></label>
      <datalist id="user-model-catalog"></datalist>
      <button class="btn" type="submit">保存私有模型 profile</button>
      <button id="delete-model-profile" class="btn danger" type="button">删除私有 profile</button>
      <p class="muted">这里只管理当前用户的私有 profile；管理员请到“设置 → 全局模型配置”维护全局 profile。选择渠道后 Base URL 与 API Key 由渠道提供。路由优先（provider.order）只声明顺序，首选上游不可用时自动回退到其他供应商；路由锁定（provider.only）是硬白名单，名单内端点全部不可用时请求直接失败。API Key 保存空值或 ******** 时会保留旧密钥。对话与视觉选择解析到同一 API Base 和模型名时，用户发送或显式引用的图片会直接进入对话模型；否则先由视觉模型转成文字描述。</p>
    </form>
    <form id="user-channel-form" class="inline-manager-form">
      <label>已有渠道<select name="channel_pick">
        <option value="">新建我的渠道</option>
        ${channelSelectOptions}
      </select></label>
      <label>供应商<select name="provider">${providerOptions}</select></label>
      <label>渠道 ID<input name="channel_id" placeholder="openrouter" autocomplete="off"></label>
      <label>渠道名称<input name="name" placeholder="OpenRouter" autocomplete="off"></label>
      <label>Base URL<input name="base_url" placeholder="https://openrouter.ai/api/v1" autocomplete="off"></label>
      <label>我的 API Key<input name="api_key" type="password" placeholder="留空保留；填自己的密钥即覆盖管理员密钥" autocomplete="new-password"></label>
      <button class="btn" type="submit">保存我的渠道</button>
      <button id="delete-user-channel" class="btn danger" type="button">删除我的渠道</button>
      <p class="muted">渠道统一保存 Base URL 与 API Key：给渠道填上自己的密钥后，该渠道下你选用的所有模型都走你的密钥；删除自己的渠道即回退为管理员配置。留空 Base URL 时沿用同名全局渠道。</p>
    </form>
  `;
  box.querySelector("[name=chat_profile_id]").value = settings.chat_profile_id || "";
  box.querySelector("[name=fast_profile_id]").value = settings.fast_profile_id || "";
  box.querySelector("[name=vision_profile_id]").value = settings.vision_profile_id || "";
  ["chat_thinking", "fast_thinking", "vision_thinking"].forEach(key => {
    const el = box.querySelector(`[name=${key}]`);
    if (el && settings[key] !== undefined && settings[key] !== null) el.value = String(settings[key]);
  });
  const syncThinkingCapability = (profileField, thinkingField, globalDefault) => {
    const profileSelect = box.querySelector(`[name=${profileField}]`);
    const thinking = box.querySelector(`[name=${thinkingField}]`);
    if (!profileSelect || !thinking) return;
    const selectedId = profileSelect.value || globalDefault || "";
    const profile = allProfiles[selectedId] || {};
    syncThinkingCapabilityOptions(thinking, isKimiK27Model(profile.model), ["false", "none"]);
  };
  const syncAllThinkingCapabilities = () => {
    syncThinkingCapability("chat_profile_id", "chat_thinking", data.default_chat_model_profile);
    syncThinkingCapability("fast_profile_id", "fast_thinking", data.default_fast_model_profile);
    syncThinkingCapability("vision_profile_id", "vision_thinking", data.default_vision_model_profile);
  };
  for (const field of ["chat_profile_id", "fast_profile_id", "vision_profile_id"]) {
    box.querySelector(`[name=${field}]`)?.addEventListener("change", syncAllThinkingCapabilities);
  }
  syncAllThinkingCapabilities();
  $("#model-settings-form").onsubmit = async event => {
    event.preventDefault();
    await api(modelApiUrl("/api/models/settings"), { method: "PATCH", body: formValues(event.currentTarget) });
    await loadModels();
    toast("模型设置已保存");
  };
  const privateForm = $("#model-profile-form");
  const privateChannelSelect = privateForm.elements.channel;
  const syncPrivateChannel = () => {
    const channelId = privateChannelSelect.value;
    const hasChannel = Boolean(channelId);
    privateForm.elements.base_url.disabled = hasChannel;
    privateForm.elements.api_key.disabled = hasChannel;
    if (hasChannel) {
      privateForm.elements.base_url.value = "";
      privateForm.elements.base_url.placeholder = `由渠道 ${channelId} 提供`;
      privateForm.elements.api_key.value = "";
      privateForm.elements.api_key.placeholder = `由渠道 ${channelId} 提供（可留空）`;
    } else {
      privateForm.elements.base_url.placeholder = "https://api.example.com/v1";
      privateForm.elements.api_key.placeholder = "留空保留旧密钥";
    }
    // 选定渠道后用该渠道发现的模型填充模型名候选。
    const datalist = document.getElementById("user-model-catalog");
    if (datalist) {
      const ids = hasChannel ? (channelModels[channelId] || []) : [];
      datalist.innerHTML = ids.map(id => `<option value="${escapeHtml(id)}" label="渠道模型"></option>`).join("");
    }
  };
  const syncPrivateThinking = () => {
    syncThinkingCapabilityOptions(privateForm.elements.thinking_effort, isKimiK27Model(privateForm.elements.model.value), ["none"]);
  };
  privateForm.elements.model.addEventListener("input", syncPrivateThinking);
  privateForm.elements.profile_pick.onchange = () => {
    const profileId = privateForm.elements.profile_pick.value;
    privateForm.reset();
    privateForm.elements.profile_pick.value = profileId;
    privateForm.elements.profile_id.value = profileId;
    privateForm.elements.profile_id.readOnly = Boolean(profileId);
    const profile = userProfiles[profileId] || {};
    for (const key of ["name", "channel", "base_url", "model", "thinking_effort", "provider_order", "provider_only", "max_tokens", "timeout", "extra_prompt"]) {
      privateForm.elements[key].value = profile[key] ?? "";
    }
    privateForm.elements.protocol.value = profile.protocol || "openai";
    syncPrivateChannel();
    syncPrivateThinking();
  };
  privateChannelSelect.onchange = syncPrivateChannel;
  syncPrivateChannel();
  privateForm.onsubmit = async event => {
    event.preventDefault();
    const values = formValues(event.currentTarget);
    const profileId = (values.profile_id || "").trim();
    if (!profileId) {
      toast("请填写 profile id");
      return;
    }
    const body = { protocol: values.protocol, thinking_effort: (values.thinking_effort || "").trim() };
    const channelId = (values.channel || "").trim();
    if (channelId) body.channel = channelId;
    ["name", "model", "max_tokens", "timeout", "provider_order", "provider_only"].forEach(key => {
      const value = (values[key] || "").trim();
      if (value) body[key] = value;
    });
    body.extra_prompt = (values.extra_prompt || "").trim();
    if (!channelId) {
      ["base_url", "api_key"].forEach(key => {
        const value = (values[key] || "").trim();
        if (value) body[key] = value;
      });
    }
    await api(modelApiUrl(`/api/models/${encodeURIComponent(profileId)}`), { method: "POST", body });
    await loadModels();
    toast("模型 profile 已保存");
  };
  const userChannelForm = $("#user-channel-form");
  const userChannelPick = userChannelForm.elements.channel_pick;
  const userChannelIdInput = userChannelForm.elements.channel_id;
  const userChannelDeleteButton = $("#delete-user-channel");
  const applyUserProviderPreset = () => {
    const preset = providerPresets.find(item => String(item.id || "") === userChannelForm.elements.provider.value) || {};
    if (preset.base_url && !userChannelForm.elements.base_url.value.trim()) {
      userChannelForm.elements.base_url.value = preset.base_url;
    }
    if (preset.name && !userChannelForm.elements.name.value.trim()) {
      userChannelForm.elements.name.value = preset.name;
    }
    if (preset.id && preset.id !== "custom" && !userChannelIdInput.value.trim()) {
      userChannelIdInput.value = preset.id;
    }
  };
  userChannelForm.elements.provider.onchange = applyUserProviderPreset;
  userChannelPick.onchange = () => {
    const channelId = userChannelPick.value;
    const channel = channelRows[channelId];
    userChannelForm.reset();
    delete userChannelForm.dataset.editingChannelId;
    userChannelDeleteButton.disabled = true;
    if (!channel) {
      applyUserProviderPreset();
      return;
    }
    userChannelForm.dataset.editingChannelId = channelId;
    userChannelPick.value = channelId;
    userChannelIdInput.value = channelId;
    userChannelForm.elements.provider.value = channel.provider || "";
    userChannelForm.elements.name.value = channel.name || "";
    userChannelForm.elements.base_url.value = channel.base_url || "";
    userChannelForm.elements.api_key.placeholder = channel.owned && channel.api_key
      ? "已配置我的密钥；留空保留"
      : "填自己的密钥即覆盖管理员密钥";
    userChannelDeleteButton.disabled = !channel.owned;
  };
  userChannelForm.onsubmit = async event => {
    event.preventDefault();
    const values = formValues(event.currentTarget);
    const channelId = (values.channel_id || "").trim();
    if (!channelId) return toast("请填写渠道 ID", "error");
    if (!(values.base_url || "").trim() && !channelRows[channelId]) {
      return toast("新建渠道请填写 Base URL", "error");
    }
    const body = { _scope: "user" };
    ["provider", "name", "base_url"].forEach(key => {
      const value = (values[key] || "").trim();
      if (value) body[key] = value;
    });
    const apiKey = (values.api_key || "").trim();
    if (apiKey) body.api_key = apiKey;
    try {
      await api(`/api/model-channels/${encodeURIComponent(channelId)}`, { method: "POST", body });
      await loadModels();
      toast("我的渠道已保存");
    } catch (err) {
      toast(err.message, "error");
    }
  };
  userChannelDeleteButton.onclick = async () => {
    const channelId = userChannelForm.dataset.editingChannelId || "";
    if (!channelId) return toast("请先选择要删除的渠道", "error");
    if (!window.confirm(`确认删除我的渠道「${channelId}」？删除后回退为管理员配置的渠道。`)) return;
    try {
      await api(`/api/model-channels/${encodeURIComponent(channelId)}?scope=user`, { method: "DELETE" });
      await loadModels();
      toast("我的渠道已删除");
    } catch (err) {
      toast(err.message, "error");
    }
  };
  $("#delete-model-profile").onclick = async event => {
    const form = event.currentTarget.closest("form");
    const profileId = (form.elements.profile_id.value || "").trim();
    if (!profileId) return toast("请先填写要删除的 profile id", "error");
    if (!window.confirm(`确认删除私有 profile「${profileId}」？`)) return;
    await api(modelApiUrl(`/api/models/${encodeURIComponent(profileId)}`), { method: "DELETE" });
    await loadModels();
    toast("模型 profile 已删除");
  };
}

// 实时动线与生活线页面实现在 world_ui.js。

// 日志与 LLM 用量页面实现在 admin_logs.js，保持此文件聚焦主界面编排。

function fillCommandSelect() {
  const sel = document.querySelector("#command-form select[name=command]");
  sel.innerHTML = commands.map(cmd => `<option value="${cmd}">/${cmd}</option>`).join("");
  sel.onchange = updateCommandHelp;
  updateCommandHelp();
}

async function loadCommandSelect() {
  const fallbackCommands = commands;
  try {
    const data = await api("/api/commands");
    commands = frontendCore.resolveCommands(data.commands, fallbackCommands);
  } catch (err) {
    console.warn("加载命令列表失败，使用内置兜底", err);
    commands = frontendCore.resolveCommands([], fallbackCommands);
  }
  fillCommandSelect();
}

function updateCommandHelp() {
  const sel = document.querySelector("#command-form select[name=command]");
  const help = $("#command-help");
  const arg = document.querySelector("#command-form textarea[name=arg]");
  const [text, placeholder] = commandHelp[sel.value] || ["", ""];
  if (help) help.textContent = text;
  if (arg) arg.placeholder = placeholder || "";
}

function formatPromptCleanup(cleanup) {
  const changes = cleanup.changes || [];
  const lines = [
    cleanup.applied ? "执行结果" : "预览结果",
    `配置更新: ${cleanup.config_updated || 0}`,
    `会话更新: ${cleanup.sessions_updated || 0}`,
    `角色档案更新: ${cleanup.saved_characters_updated || 0}`,
    `待处理条目: ${changes.length}`,
  ];
  if (cleanup.backup_paths && cleanup.backup_paths.length) {
    lines.push(`备份: ${cleanup.backup_paths.join(" | ")}`);
  }
  if (cleanup.note) lines.push(`说明: ${cleanup.note}`);
  if (!changes.length) {
    lines.push("", "没有发现需要清理的 positive_prefix 污染。");
    return lines.join("\n");
  }
  lines.push("", "变更预览:");
  changes.slice(0, 40).forEach((item, index) => {
    lines.push(`${index + 1}. ${item.label}${item.character ? ` (${item.character})` : ""}`);
    if (item.removed_quality) lines.push(`   移除质量词: ${item.removed_quality}`);
    if (item.moved_style) lines.push(`   移动风格词: ${item.moved_style}`);
    if (item.style_before !== item.style_after) lines.push(`   ${item.style_field}: ${item.style_before || "（空）"} -> ${item.style_after || "（空）"}`);
    lines.push(`   before: ${item.before}`);
    lines.push(`   after : ${item.after || "（空）"}`);
  });
  if (changes.length > 40) lines.push(`... 还有 ${changes.length - 40} 条未显示`);
  return lines.join("\n");
}

async function runPromptCleanup(applyChanges, button) {
  if (applyChanges && !window.confirm("这会先备份 config/state，再改写老 Prompt 数据。继续吗？")) return;
  setBusy(button, true);
  try {
    const data = await api("/api/admin/cleanup-prompt-prefix", { method: "POST", body: { apply: applyChanges } });
    $("#prompt-cleanup-output").textContent = formatPromptCleanup(data.cleanup || {});
    if (applyChanges) await loadAll();
    toast(applyChanges ? "Prompt 清理已执行" : "Prompt 清理预览已生成");
  } catch (err) {
    $("#prompt-cleanup-output").textContent = err.message;
    toast(err.message, "error");
  } finally {
    setBusy(button, false);
  }
}

async function initEvents() {
  document.addEventListener("click", handleLifePlanAction);
  document.addEventListener("click", handleCharacterInteractionAction);
  // 窄屏抽屉导航（≤900px）：汉堡按钮开合，遮罩/ESC/选视图后关闭，焦点在按钮与抽屉间往返；
  // 桌面端按钮被 CSS 隐藏，此处逻辑全部空转无副作用
  const navToggle = $("#nav-toggle");
  const navBackdrop = $("#nav-backdrop");
  const setNavOpen = open => {
    document.body.classList.toggle("nav-open", open);
    navToggle.setAttribute("aria-expanded", open ? "true" : "false");
    navToggle.setAttribute("aria-label", open ? "关闭导航菜单" : "打开导航菜单");
    navBackdrop.hidden = !open;
    if (open) {
      (document.querySelector("#sidebar-nav .nav.active") || document.querySelector("#sidebar-nav .nav"))?.focus();
    } else if (document.activeElement?.closest("#sidebar-nav")) {
      navToggle.focus();
    }
  };
  navToggle.onclick = () => setNavOpen(!document.body.classList.contains("nav-open"));
  navBackdrop.onclick = () => setNavOpen(false);
  document.addEventListener("keydown", event => {
    if (event.key === "Escape" && document.body.classList.contains("nav-open")) setNavOpen(false);
  });
  // 窗口从窄屏拉回桌面时收起抽屉，避免 aria-expanded 与实际可见状态不一致
  window.matchMedia("(min-width: 901px)").addEventListener("change", event => {
    if (event.matches) setNavOpen(false);
  });
  $all(".nav").forEach(btn => btn.onclick = () => {
    switchView(btn.dataset.view, { push: true });
    setNavOpen(false);
  });
  window.addEventListener("hashchange", () => applyHashRoute());
  $("#refresh-btn").onclick = () => {
    browserCache.invalidate();
    return loadAll().then(() => toast("已刷新"));
  };
  $("#restart-btn").onclick = async () => {
    if (!confirm("确认重启服务？\n\n服务将短暂中断后自动恢复。")) return;
    const btn = $("#restart-btn");
    setBusy(btn, true);
    try {
      await api("/api/service/restart", { method: "POST" });
      toast("重启指令已发送，服务将在几秒后恢复");
    } catch (e) {
      toast("重启失败: " + e.message, "error");
    } finally {
      setBusy(btn, false);
    }
  };
  $("#bot-start-btn").onclick = async (event) => {
    const btn = event.currentTarget;
    setBusy(btn, true);
    try {
      await api("/api/bot/start", { method: "POST" });
      await loadAll();
      toast("机器人已启动");
    } catch (err) {
      toast(err.message, "error");
    } finally {
      setBusy(btn, false);
    }
  };
  $("#bot-stop-btn").onclick = async (event) => {
    if (!confirm("确定停止机器人吗？停止后用户将无法收到消息。")) return;
    const btn = event.currentTarget;
    setBusy(btn, true);
    try {
      await api("/api/bot/stop", { method: "POST" });
      await loadAll();
      toast("机器人已停止");
    } catch (err) {
      toast(err.message, "error");
    } finally {
      setBusy(btn, false);
    }
  };
  $("#reload-world-sessions").onclick = () => loadWorldSessions().then(() => toast("动线用户已刷新"));
  $("#world-refresh").onclick = () => loadWorldRoute().then(() => toast("动线已刷新"));
  $("#world-refresh-places").onclick = async (event) => {
    if (!state.selectedWorldSession) return;
    const btn = event.currentTarget;
    setBusy(btn, true);
    try {
      await loadWorldRoute({ refreshPlaces: true });
      toast("城市地点已刷新");
    } finally {
      setBusy(btn, false);
    }
  };
  $("#world-generate-life").onclick = async (event) => {
    if (!state.selectedWorldSession) return;
    const instruction = window.prompt("目标指示（可留空）：", "");
    if (instruction === null) return;
    const btn = event.currentTarget;
    setBusy(btn, true);
    try {
      const data = await api(`/api/world/${encodeURIComponent(state.selectedWorldSession)}/life-plan`, {
        method: "POST",
        body: { instruction, regenerate_goals: true },
      });
      await applyLifePlanResponse(data);
      toast("生活线已生成");
    } catch (err) {
      toast(err.message, "error");
    } finally {
      setBusy(btn, false);
    }
  };
  $("#reload-logs").onclick = async () => {
    await loadLogs();
    if (state.selectedLog) await selectLog(state.selectedLog);
    else if (state.selectedLogType) await selectSystemLog(state.selectedLogType);
    toast("日志已刷新");
  };
  $("#log-filter").oninput = frontendCore.debounce(() => renderFilteredLog(state.logRawContent), 200);
  $("#log-level").onchange = async event => {
    state.logLevel = event.currentTarget.value === "debug" ? "debug" : "info";
    state.selectedLog = null;
    state.selectedLogType = null;
    hideLogChunkSelector();
    hideLogPageControls();
    await loadLogs();
    if (state.logLevel === "debug" && state.auth?.role === "admin") {
      await selectSystemLog("llm-debug");
    } else if (state.logLevel === "debug") {
      $("#log-title").textContent = "DEBUG 日志";
      renderFilteredLog("需要管理员权限查看 DEBUG 日志。");
      $("#log-clear").disabled = true;
    } else {
      $("#log-title").textContent = "INFO 日志内容";
      renderFilteredLog("选择左侧会话或错误日志查看内容。");
      $("#log-clear").disabled = true;
    }
  };
  $("#log-tail").onchange = event => {
    state.logTail = Number(event.currentTarget.value) || 1000;
    if (state.selectedLog) selectLog(state.selectedLog);
    else if (state.selectedLogType) selectSystemLog(state.selectedLogType);
  };
  $("#feedback-refresh").onclick = () => loadFeedbackBoard().then(() => toast("反馈已刷新"));
  $("#feedback-form").onsubmit = async (event) => {
    event.preventDefault();
    const form = event.currentTarget;
    const btn = event.submitter;
    const content = String(new FormData(form).get("content") || "").trim();
    if (!content) {
      toast("反馈内容不能为空", "error");
      return;
    }
    if (content.length > 2000) {
      toast("反馈内容不能超过 2000 字符", "error");
      return;
    }
    setBusy(btn, true);
    try {
      await api("/api/feedback", {
        method: "POST",
        body: { session_id: state.selectedSession || "", content },
      });
      form.reset();
      updateFeedbackCharCount();
      await loadFeedbackBoard();
      toast("反馈已提交");
    } catch (err) {
      toast(err.message, "error");
    } finally {
      setBusy(btn, false);
    }
  };
  const feedbackTa = document.querySelector("#feedback-form textarea[name=content]");
  if (feedbackTa) {
    feedbackTa.oninput = updateFeedbackCharCount;
    updateFeedbackCharCount();
  }
  $("#log-refresh").onclick = () => {
    if (state.selectedLog) selectLog(state.selectedLog);
    else if (state.selectedLogType) selectSystemLog(state.selectedLogType);
  };
  $("#usage-refresh").onclick = (event) => {
    const btn = event.currentTarget;
    setBusy(btn, true);
    loadUsage().then(() => toast("用量已刷新")).finally(() => setBusy(btn, false));
  };
  $("#usage-range").onchange = () => loadUsage();
  // 筛选/排序统一走 200ms 防抖，避免文本筛选每次击键都重渲染整个 tbody
  const rerenderUsageDebounced = frontendCore.debounce(() => { if (state.usage) renderUsage(state.usage); }, 200);
  ["usage-filter-text", "usage-filter-profile", "usage-filter-model", "usage-filter-purpose", "usage-filter-tag", "usage-sort"].forEach(id => {
    const el = $(`#${id}`);
    if (el) el.oninput = el.onchange = rerenderUsageDebounced;
  });
  $("#log-clear").onclick = async () => {
    if (!state.selectedLog) return;
    if (!window.confirm(`确定清空 ${state.selectedLog} 的日志吗？`)) return;
    try {
      await api(`/api/logs/${encodeURIComponent(state.selectedLog)}`, { method: "DELETE" });
      $("#log-content").textContent = "（已清空）";
      toast("日志已清空");
      await loadLogs();
    } catch (err) {
      toast(err.message, "error");
    }
  };

  $("#config-form").onsubmit = async (event) => {
    event.preventDefault();
    // currentTarget 只在事件分发期间有效，await 之后为 null，必须先捕获
    const form = event.currentTarget;
    const btn = event.submitter;
    setBusy(btn, true);
    try {
      const invalid = frontendCore.firstInvalidNumberField(
        form.querySelectorAll('input[type="number"]'),
      );
      if (invalid) {
        invalid.focus();
        throw new Error("字段「" + (invalid.closest("label")?.textContent?.trim() || invalid.name) + "」必须是有效数字");
      }
      await api("/api/config", { method: "POST", body: { values: formValues(form) } });
      // 保存成功后先清 dirty，随后的全量加载才能用新配置重建表单
      form.dataset.dirty = "false";
      await loadAll();
      toast("设置已保存");
    } catch (err) {
      toast(err.message, "error");
    } finally {
      setBusy(btn, false);
    }
  };

  document.querySelector("[data-action=test-comfyui]").onclick = () => runTest("/api/actions/test-comfyui");
  document.querySelector("[data-action=test-chat-llm]").onclick = () => runTest("/api/actions/test-llm", { purpose: "chat" });
  document.querySelector("[data-action=test-image-llm]").onclick = () => runTest("/api/actions/test-llm", { purpose: "image" });
  document.querySelector("[data-action=test-vision-llm]").onclick = () => runTest("/api/actions/test-llm", { purpose: "vision" });

  $("#command-form").onsubmit = async (event) => {
    event.preventDefault();
    const btn = event.submitter;
    setBusy(btn, true);
    try {
      await api("/api/actions/run-command", { method: "POST", body: formValues(event.currentTarget) });
      toast("命令已发送");
    } catch (err) {
      toast(err.message, "error");
    } finally {
      setBusy(btn, false);
    }
  };

  $("#message-form").onsubmit = async (event) => {
    event.preventDefault();
    const btn = event.submitter;
    setBusy(btn, true);
    try {
      await api("/api/actions/send-message", { method: "POST", body: formValues(event.currentTarget) });
      toast("消息已发送");
    } catch (err) {
      toast(err.message, "error");
    } finally {
      setBusy(btn, false);
    }
  };

  $("#session-select").onchange = (event) => selectSession(event.currentTarget.value);

  $("#character-refresh").onclick = async (event) => {
    if (!state.selectedSession) return;
    const btn = event.currentTarget;
    setBusy(btn, true);
    try {
      await loadCharacters();
      toast("角色池已刷新");
    } catch (err) {
      toast(err.message, "error");
    } finally {
      setBusy(btn, false);
    }
  };
  $("#character-add").onclick = () => addNewCharacter();
  $("#character-import").onclick = () => importCharacter();
  $("#character-import-file").onclick = () => importCharacterFile();
  $("#character-import-file-input").onchange = handleCharacterImportFile;
  $("#world-import").onclick = chooseWorldImport;
  $("#character-activate").onclick = async (event) => {
    const btn = event.currentTarget;
    setBusy(btn, true);
    try {
      await activateSelectedCharacter();
    } catch (err) {
      toast(err.message, "error");
    } finally {
      setBusy(btn, false);
    }
  };
  $all("#view-characters .tab").forEach(tab => {
    tab.onclick = () => switchMemoryDiaryTab(tab.dataset.tab, { push: true });
  });
  $("#wardrobe-refresh").onclick = () => loadCharacters();
  $("#wardrobe-character-select").onchange = event => {
    state.selectedCharacter = event.target.value;
    renderWardrobePanel();
  };
  $("#memory-diary-refresh").onclick = async (event) => {
    if (!state.selectedSession || !state.selectedCharacter) return;
    const btn = event.currentTarget;
    setBusy(btn, true);
    try {
      if (state.memoryDiaryTab === "profile") await loadCharacters();
      else if (state.memoryDiaryTab === "models") await loadModels();
      else if (state.memoryDiaryTab === "memory") await loadMemories();
      else await loadDiaries();
      toast("已刷新");
    } catch (err) {
      toast(err.message, "error");
    } finally {
      setBusy(btn, false);
    }
  };
  $("#memory-organize-btn").onclick = async (event) => {
    if (!state.selectedSession || !state.selectedCharacter) return;
    const btn = event.currentTarget;
    if (!window.confirm("这会让 AI 根据最近日记和对话自动整理非手动记忆（增删改）。手动记忆不会被修改。继续吗？")) return;
    setBusy(btn, true);
    try {
      const charKey = characterApiKey(state.selectedCharacter || "");
      const data = await api(`/api/sessions/${state.selectedSession}/organize-memories?character_key=${encodeURIComponent(charKey)}`, { method: "POST" });
      toast(data.message || "记忆整理完成");
      await loadMemories();
    } catch (err) {
      toast(err.message, "error");
    } finally {
      setBusy(btn, false);
    }
  };
  const pushMenu = $("#test-push-menu");
  $("#test-push-btn").onclick = (event) => {
    event.stopPropagation();
    pushMenu.classList.toggle("open");
  };
  pushMenu.querySelectorAll("[data-mode]").forEach(btn => {
    btn.onclick = async () => {
      pushMenu.classList.remove("open");
      if (!state.selectedSession) { toast("请先选择会话", "error"); return; }
      if (!state.selectedCharacter) { toast("请先选择角色", "error"); return; }
      const mode = btn.dataset.mode;
      const charLabel = state.characterData?.characters?.[state.selectedCharacter]?.character || state.selectedCharacter;
      if (!window.confirm(`确定为 ${charLabel} 触发 ${mode} 模式手动推送吗？`)) return;
      setBusy(btn, true);
      try {
        const data = await api(`/api/sessions/${encodeURIComponent(state.selectedSession)}/test-push`, {
          method: "POST",
          body: { character_key: characterApiKey(state.selectedCharacter), mode },
        });
        toast(data.message || `${mode} 手动推送已触发`);
      } catch (err) {
        toast(err.message, "error");
      } finally {
        setBusy(btn, false);
      }
    };
  });
  document.addEventListener("click", () => pushMenu.classList.remove("open"));
  $("#model-refresh").onclick = async (event) => {
    const btn = event.currentTarget;
    setBusy(btn, true);
    try {
      await loadModels();
      toast("模型配置已刷新");
    } catch (err) {
      toast(err.message, "error");
    } finally {
      setBusy(btn, false);
    }
  };
  $("#global-model-refresh").onclick = async (event) => {
    const btn = event.currentTarget;
    setBusy(btn, true);
    try {
      await loadGlobalModels();
      toast("全局模型配置已刷新");
    } catch (err) {
      toast(err.message, "error");
    } finally {
      setBusy(btn, false);
    }
  };
  $all(".panel-head.collapsible").forEach(head => {
    head.onclick = () => {
      const body = head.nextElementSibling;
      if (body) body.classList.toggle("collapsed");
      head.classList.toggle("collapsed");
      if (head.tagName === "BUTTON") {
        head.setAttribute("aria-expanded", head.classList.contains("collapsed") ? "false" : "true");
      }
    };
  });

  $("#prompt-cleanup-preview").onclick = (event) => runPromptCleanup(false, event.currentTarget);
  $("#prompt-cleanup-apply").onclick = (event) => runPromptCleanup(true, event.currentTarget);

  $("#reload-config-file-btn").onclick = async (event) => {
    if (!window.confirm("这会从当前配置文件重新载入运行态配置。\n\n不会保存设置，也不会重启服务。继续吗？")) return;
    const btn = event.currentTarget;
    const out = $("#git-update-output");
    setBusy(btn, true);
    out.textContent = "正在重新载入配置文件...";
    try {
      const data = await api("/api/service/reload-config", { method: "POST" });
      await loadAll();
      out.textContent = `已重新载入配置文件:\n${data.config_path}\n配置项: ${data.loaded_keys}`;
      toast("配置文件已重新载入");
    } catch (err) {
      out.textContent = err.message;
      toast(err.message, "error");
    } finally {
      setBusy(btn, false);
    }
  };

  $("#git-update-btn").onclick = async (event) => {
    if (!window.confirm("这会从远端 Git 拉取最新代码并自动重启服务。继续吗？")) return;
    const btn = event.currentTarget;
    const out = $("#git-update-output");
    setBusy(btn, true);
    out.textContent = "正在执行 Git 更新...";
    try {
      const data = await api("/api/admin/git-update", { method: "POST" });
      out.textContent = data.report || JSON.stringify(data, null, 2);
      if (data.result && data.result.pulled) {
        toast("已拉取更新，服务正在重启，控制台会自动重新连接...");
        await waitForServiceRestart(data.restart?.old_pid || state.status?.process_id);
      } else {
        toast("Git 更新完成（无新提交或拉取失败）");
      }
    } catch (err) {
      out.textContent = err.message;
      toast(err.message, "error");
    } finally {
      setBusy(btn, false);
    }
  };

  $("#freeze-inactive-btn").onclick = async (event) => {
    if (!window.confirm("这会冻结所有 7 天以上未主动发消息的用户。被冻结用户发一条消息即可自动解冻。继续吗？")) return;
    const btn = event.currentTarget;
    const out = $("#freeze-output");
    setBusy(btn, true);
    out.textContent = "正在扫描并冻结不活跃用户...";
    try {
      const data = await api("/api/admin/freeze-inactive", { method: "POST" });
      if (data.frozen_count === 0) {
        out.textContent = "没有需要冻结的用户（所有用户均在 7 天内活跃过）。";
        toast("没有需要冻结的用户");
      } else {
        const lines = data.frozen.map(s => `  ${s.character || s.chat_id} (${s.session_id}) — 最后活跃: ${s.last_interaction_ago}`);
        out.textContent = `已冻结 ${data.frozen_count} 个用户:\n${lines.join("\n")}`;
        toast(`已冻结 ${data.frozen_count} 个不活跃用户`);
        await loadAll();
      }
    } catch (err) {
      out.textContent = err.message;
      toast(err.message, "error");
    } finally {
      setBusy(btn, false);
    }
  };

  document.addEventListener("keydown", (event) => {
    if (!((event.ctrlKey || event.metaKey) && event.key === "s")) return;
    event.preventDefault();
    // 设置页优先保存主配置表单，避免被「全局模型配置」面板里的渠道/profile 表单抢走快捷键
    const form = document.querySelector(".view.active #config-form")
      || document.querySelector(".view.active form");
    if (form && form.requestSubmit) { form.requestSubmit(); toast("已保存"); }
  });
}

async function waitForServiceRestart(oldPid) {
  const deadline = Date.now() + 35000;
  while (Date.now() < deadline) {
    await delay(1200);
    try {
      const data = await api(`/api/status?t=${Date.now()}`);
      const pid = data.status?.process_id;
      if (!oldPid || (pid && pid !== oldPid)) {
        await loadAll();
        toast(pid ? `服务已重启，新进程 PID ${pid}` : "服务已重启");
        return;
      }
    } catch (err) {
      // During restart the control port is expected to disappear briefly.
    }
  }
  toast("重启请求已发出，但控制台暂时还没连回。稍后手动刷新页面即可。", "error");
}

async function runTest(path, body = undefined) {
  const out = $("#test-output");
  out.textContent = "Running...";
  try {
    const data = await api(path, { method: "POST", body });
    if (Object.prototype.hasOwnProperty.call(data, "thinking_length") && Object.prototype.hasOwnProperty.call(data, "reply_length")) {
      const effort = data.thinking_effort ? ` · effort=${data.thinking_effort}` : "";
      const locked = data.thinking_locked ? " · 模型固定" : "";
      out.textContent = [
        `Profile: ${data.profile_id || "-"}`,
        `模型: ${data.model || "-"}`,
        `请求思考配置: ${data.thinking ? "开启" : "关闭"}${effort}${locked}`,
        `返回思考长度: ${data.thinking_length} 字符`,
        `返回回复长度: ${data.reply_length} 字符`,
        `finish_reason: ${data.finish_reason ?? "-"}`,
        `回复:\n${data.reply || "（空）"}`,
      ].join("\n");
    } else {
      out.textContent = JSON.stringify(data, null, 2);
    }
  } catch (err) {
    out.textContent = err.message;
  }
}

loadCommandSelect();
window.addEventListener("storage", event => {
  if (browserCache.storageChanged(event)) loadAll().catch(err => toast(err.message, "error"));
});
initEvents();
loadAll().catch(err => toast(err.message, "error"));
