/**
 * BiliBot 单一真相源（Single-Source-of-Truth）全局搜索索引构建器。
 *
 * 所有可搜条目直接从运行时数据源自动生成，避免手写映射漂移：
 *  1. NAV_ITEMS（全部 9 个主页面）
 *  2. AUTONOMY_CAPABILITIES（全部 8 个主动能力抽屉）
 *  3. state.schema（全部未弃用、未隐藏配置项，自动解析标准落点页/抽屉/分组与实时当前值）
 *  4. 内置高频快捷操作（含「重新评价今日失败视频」「扫码连接」「生态联动设置」等）
 *  5. state.extensions（已启用的独立扩展工作区与子页面）
 */

import { prepareSearchItem } from "./search-engine.js";

const PAGE_ALIASES = {
  overview: ["首页", "主页", "仪表盘", "监控", "健康", "配额", "运行状态", "dashboard", "home"],
  today: ["今天的日记", "日记", "记录", "时间线", "看过的视频", "评价失败", "重评", "重新评价", "诊断", "报错"],
  interaction: ["评论回复", "私信回复", "分享解析", "链接解析", "私聊不截断", "兴趣筛选", "查资料"],
  autonomy: ["主动看视频", "看片", "追番", "发动态", "关注动态", "特别关注", "给主人分享", "每日计划", "日程", "休眠", "作息", "事件环"],
  memory: ["长期记忆", "用户画像", "好感度", "心情", "备忘录", "找主人说", "记忆隔离", "隐私脱敏", "清理记忆"],
  security: ["工具调用", "私信工具", "权限隔离", "注入防护", "自动拉黑", "恶意告警", "行为限流", "行为预算"],
  account: ["扫码登录", "二维码", "B站账号", "主人身份", "Cookie", "退出登录"],
  basics: ["基础设置", "人设与模型", "视觉模型", "记忆向量", "联网搜索", "图片生成", "日报周报", "生态联动", "代理", "缓存清理"],
  allconfig: ["全部配置", "完整配置", "所有设置", "配置清单", "高级参数"],
};

const DRAWER_ALIASES = {
  proactive: ["看片", "刷视频", "主动浏览", "点赞", "投币", "收藏", "视觉直读", "音频", "视频模型"],
  prefilter: ["标题筛选", "预筛选", "视频池", "优先关注UP", "口味", "探索比例", "搜索词"],
  bangumi: ["看番", "动漫", "新番", "追番评分", "番剧评论"],
  dynamic: ["动态发布", "动态池子", "转发", "站外订阅", "RSS", "动态联网搜索", "动态配图"],
  "dynamic-watch": ["巡视关注动态", "看关注的人动态", "特关动态"],
  "special-follow": ["特关", "特别关注巡视"],
  "owner-share": ["推荐给主人", "分享给主人", "QQ推荐", "跨平台活动状态", "主人反馈"],
  "plan-generation": ["自主日程", "每日计划", "计划模型", "固定计划", "生成时机"],
};

const KEY_EXTRA_ALIASES = {
  LLM_CIRCUIT_FAILURE_THRESHOLD: ["熔断阈值", "模型熔断", "连续失败次数", "模型容灾", "备用模型"],
  LLM_CIRCUIT_COOLDOWN_SECONDS: ["熔断冷却", "模型熔断冷却", "恢复时间", "模型容灾"],
  VIDEO_VISION_FORMAT: ["视频直读格式", "mp4拒收", "自动探测", "截帧回退", "多模态格式"],
  VIDEO_VISUAL_ANALYSIS_POLICY: ["看视频策略", "只读字幕", "每次都看视频", "视觉分析"],
  VIDEO_VISION_AUDIO: ["视频听声音", "音视频直读", "带音频"],
  BILI_SHARE_PRIVATE_STOP_EVENT: ["私聊B站链接不截断", "私聊链接冲突", "阻断后续聊天", "陪伴私聊放行", "stop_event"],
  ENABLE_COMPANION_BRIDGE: ["陪伴联动", "生态联动", "陪伴桥", "外部陪伴插件", "companion"],
  COMPANION_SYNC_PERSONA_MOOD: ["同步角色人设与心情", "人设投影", "心情同步", "公开人设"],
  COMPANION_FOLLOW_REST_SCHEDULE: ["跟随陪伴作息", "睡眠同步", "休息时段联动"],
  COMPANION_REGISTER_ACTIVITIES: ["注册外部活动", "陪伴调度逛B站", "追番活动注册"],
  COMPANION_COORDINATE_SHARE: ["主动分享走陪伴通道", "勿扰顺延", "协同分享", "避免QQ打扰"],
  COMPANION_SYNC_MEMORY: ["同步B站经历到长期记忆", "外部长期记忆", "source_surface", "bilibili经历同步"],
  COMPANION_DELEGATE_IMAGE_GEN: ["动态配图委托NAI", "外部生图插件", "委托插画生成"],
  IMAGE_GEN_BACKEND: ["生图后端", "动态配图", "外部生图插件", "nai_plugin", "NovelAI"],
};

export function parseSchemaDescription(description = "") {
  const raw = String(description || "");
  const match = raw.match(/^【([^】]+)】\s*(.*)$/);
  return match ? { group: match[1], label: match[2] || raw } : { group: "其他", label: raw };
}

function isSensitiveKey(key) {
  return key === "PROXY_URL" || /(KEY|TOKEN|SECRET|PASSWORD|PASSWD|COOKIE|SESSDATA|JCT)/i.test(key);
}

function formatLiveValue(key, field, value, optionLabels = {}) {
  if (isSensitiveKey(key)) {
    return value ? "已填写" : "未填写";
  }
  if (typeof value === "boolean") return value ? "已开启" : "已关闭";
  if (Array.isArray(value)) return `${value.length} 项`;
  if (value === null || value === undefined || value === "") return "未设置";
  const mapped = optionLabels[key]?.[String(value)];
  if (mapped) return mapped;
  const text = String(value);
  return text.length > 26 ? `${text.slice(0, 26)}…` : text;
}

export const SEARCH_CATEGORIES = [
  { id: "all", label: "全部" },
  { id: "page", label: "页面" },
  { id: "config", label: "配置项" },
  { id: "action", label: "快捷操作" },
  { id: "extension", label: "扩展" },
];

/**
 * 构建完整、单一真相源的全局搜索索引。
 */
export function buildSearchIndex({
  navItems = [],
  autonomyCapabilities = [],
  pageKeys = {},
  basicGroupOrder = [],
  allConfigGroups = [],
  schema = {},
  uiHidden = new Set(),
  uiCopy = {},
  optionLabels = {},
  currentValue = () => undefined,
  dirtyKeys = new Set(),
  advancedKeys = new Set(),
  extensions = [],
  today = {},
} = {}) {
  const items = [];
  let order = 0;

  const navMap = new Map(navItems.map(([id, iconName, label, hint]) => [id, { id, iconName, label, hint }]));

  // 1. 全部页面（来自 NAV_ITEMS）
  for (const [id, iconName, label, hint] of navItems) {
    items.push(prepareSearchItem({
      id: `page:${id}`,
      category: "page",
      title: label,
      breadcrumb: "页面导航",
      description: hint,
      icon: iconName,
      aliases: [id, ...(PAGE_ALIASES[id] || [])],
      target: { type: "page", page: id },
      boost: 35,
      order: order++,
    }));
  }

  // 2. 全部主动能力抽屉（来自 AUTONOMY_CAPABILITIES）
  const keyToDrawer = new Map();
  for (const cap of autonomyCapabilities) {
    const toggleKey = cap.toggle;
    if (toggleKey) keyToDrawer.set(toggleKey, cap);
    for (const k of cap.keys || []) keyToDrawer.set(k, cap);

    const enabled = toggleKey ? Boolean(currentValue(toggleKey)) : null;
    items.push(prepareSearchItem({
      id: `drawer:${cap.id}`,
      category: "page",
      kindBadge: "能力抽屉",
      title: cap.title,
      breadcrumb: "主动与作息 · 能力抽屉",
      description: cap.description || "",
      icon: cap.icon || "controller",
      badge: enabled === null ? "" : (enabled ? "已开启" : "已关闭"),
      badgeTone: enabled ? "on" : "off",
      aliases: [cap.id, toggleKey || "", ...(DRAWER_ALIASES[cap.id] || [])],
      target: { type: "drawer", page: "autonomy", drawer: cap.id },
      boost: 28,
      order: order++,
    }));
  }

  // 3. 建立 key -> 标准页归属映射
  const keyToPage = new Map();
  for (const [pageId, keys] of Object.entries(pageKeys)) {
    for (const key of keys || []) {
      if (!keyToPage.has(key)) keyToPage.set(key, pageId);
    }
  }

  // 4. 全部可见 Schema 配置项（单一真相源）
  for (const [key, field] of Object.entries(schema || {})) {
    if (!field || field.deprecated || uiHidden.has(key)) continue;

    const meta = parseSchemaDescription(field.description);
    const baseGroup = String(meta.group || "").split("·")[0].trim();
    const resolvedGroup = allConfigGroups.includes(baseGroup) ? baseGroup : "系统";
    const label = uiCopy[key]?.label || meta.label || key;
    const hint = uiCopy[key]?.hint || field.hint || "";

    const drawer = keyToDrawer.get(key) || null;
    let targetPage = "allconfig";
    let breadcrumb = `全部配置 · ${resolvedGroup}`;
    if (drawer) {
      targetPage = "autonomy";
      breadcrumb = `主动与作息 · ${drawer.title}`;
    } else if (keyToPage.has(key)) {
      targetPage = keyToPage.get(key);
      const pageLabel = navMap.get(targetPage)?.label || targetPage;
      breadcrumb = `${pageLabel} · ${meta.group || resolvedGroup}`;
    } else if (basicGroupOrder.includes(resolvedGroup)) {
      targetPage = "basics";
      breadcrumb = `基础设置 · ${resolvedGroup}`;
    }

    const optMap = optionLabels[key] || {};
    const optTexts = Array.isArray(field.options)
      ? field.options.flatMap((opt) => [String(opt), optMap[String(opt)] || ""]).filter(Boolean)
      : [];

    const val = currentValue(key);
    const liveBadge = formatLiveValue(key, field, val, optionLabels);
    const isDirty = dirtyKeys.has(key);

    items.push(prepareSearchItem({
      id: `config:${key}`,
      category: "config",
      key,
      title: label,
      breadcrumb,
      description: hint,
      icon: drawer?.icon || navMap.get(targetPage)?.icon || "settings",
      badge: isDirty ? `${liveBadge} · 待保存` : liveBadge,
      badgeTone: isDirty ? "dirty" : (typeof val === "boolean" ? (val ? "on" : "off") : "neutral"),
      options: optTexts,
      aliases: [
        meta.group,
        resolvedGroup,
        drawer ? drawer.title : "",
        advancedKeys.has(key) ? "高级设置" : "",
        ...(KEY_EXTRA_ALIASES[key] || []),
      ].filter(Boolean),
      target: {
        type: "config",
        page: targetPage,
        drawer: drawer ? drawer.id : null,
        group: resolvedGroup,
        key,
      },
      boost: isDirty ? 12 : 0,
      order: order++,
    }));
  }

  // 5. 高频快捷操作（含失败视频重评、扫码连接与生态联动等快捷入口）
  const failedVideosCount = Array.isArray(today?.videos)
    ? today.videos.filter((item) => item && item.failed && item.can_reevaluate).length
    : 0;

  const actions = [
    {
      id: "action:reevaluate-day-videos",
      title: "重新评价今日失败视频",
      breadcrumb: "快捷操作 · 今天的日记",
      description: failedVideosCount
        ? `当前有 ${failedVideosCount} 个失败视频待恢复，一键清理失效缓存并重新评价`
        : "前往「今天」页并一键重评当日评价失败的视频，自动清理失效缓存",
      icon: "refresh",
      badge: failedVideosCount ? `${failedVideosCount} 个待重评` : "日记恢复",
      badgeTone: failedVideosCount ? "warn" : "neutral",
      aliases: ["重评失败视频", "评价失败重试", "恢复评分", "清理毒缓存", "诊断重评", "chongping"],
      target: { type: "action", action: "reevaluate-day-videos", navigatePage: "today" },
      boost: failedVideosCount ? 42 : 24,
    },
    {
      id: "action:scan-qr",
      title: "扫码连接 B站账号",
      breadcrumb: "快捷操作 · 账号连接",
      description: "打开账号连接页，生成 B站客户端扫码登录二维码",
      icon: "user",
      badge: "扫码登录",
      aliases: ["二维码登录", "绑定B站", "重新登录", "saoma"],
      target: { type: "page", page: "account" },
      boost: 22,
    },
    {
      id: "action:companion-bridge",
      title: "配置生态联动（陪伴 / 记忆 / 生图）",
      breadcrumb: "快捷操作 · 基础设置 · 生态联动",
      description: "前往基础设置的「生态联动」分组，开启零硬依赖可选联动开关",
      icon: "heart",
      badge: Boolean(currentValue("ENABLE_COMPANION_BRIDGE")) ? "已开启" : "未开启",
      badgeTone: Boolean(currentValue("ENABLE_COMPANION_BRIDGE")) ? "on" : "off",
      aliases: ["陪伴联动", "跟随陪伴作息", "同步角色人设与心情", "主动分享走陪伴通道", "同步B站经历到长期记忆", "动态配图委托NAI", "peiban"],
      target: { type: "config", page: "basics", group: "生态联动", key: "ENABLE_COMPANION_BRIDGE" },
      boost: 22,
    },
    {
      id: "action:refresh",
      title: "刷新当前页面状态",
      breadcrumb: "快捷操作 · 全局",
      description: "立即重新同步 BiliBot 后端运行状态与统计数据",
      icon: "refresh",
      aliases: ["同步状态", "重载数据", "shuaxin"],
      target: { type: "action", action: "refresh" },
      boost: 16,
    },
    {
      id: "action:regenerate-schedule",
      title: "重新生成今日日程计划",
      breadcrumb: "快捷操作 · 主动与作息",
      description: "按当前活跃度、休眠区间与安全上限重新排定今天剩余事件",
      icon: "calendar",
      aliases: ["重排日程", "刷新计划", "生成今日计划"],
      target: { type: "action", action: "regenerate-schedule", navigatePage: "autonomy" },
      boost: 18,
    },
    {
      id: "action:open-tool-picker",
      title: "选择 B站端私信回复工具",
      breadcrumb: "快捷操作 · 工具与安全",
      description: "打开只读工具白名单选择器，配置私信回复模型允许调用的查询工具",
      icon: "controller",
      aliases: ["私信工具白名单", "只读工具", "工具选择器"],
      target: { type: "action", action: "open-tool-picker", navigatePage: "security" },
      boost: 16,
    },
    {
      id: "action:cache-clean-normal",
      title: "清理临时媒体与搜索缓存",
      breadcrumb: "快捷操作 · 基础设置",
      description: "清除临时图片、视频与搜索缓存，保留登录凭据、记忆与数据库",
      icon: "trash",
      aliases: ["清理缓存", "释放磁盘", "删临时文件"],
      target: { type: "action", action: "cache-clean-normal", navigatePage: "basics" },
      boost: 16,
    },
    {
      id: "action:open-guide",
      title: "打开新手引导与上手清单",
      breadcrumb: "快捷操作 · 帮助",
      description: "按步骤检查账号连接、主人身份、模型与常用功能配置",
      icon: "star",
      aliases: ["上手清单", "教程", "初始化向导", "guide"],
      target: { type: "action", action: "open-guide" },
      boost: 15,
    },
  ];

  for (const act of actions) {
    items.push(prepareSearchItem({
      category: "action",
      ...act,
      order: order++,
    }));
  }

  // 6. 动态扩展工作区（来自 state.extensions）
  for (const ext of extensions || []) {
    if (!ext || ext.enabled === false || !ext.id) continue;
    const extName = ext.name || ext.short_name || ext.id;
    items.push(prepareSearchItem({
      id: `ext:${ext.id}`,
      category: "extension",
      title: extName,
      breadcrumb: "独立扩展工作区",
      description: ext.description || "打开扩展独立工作台",
      icon: ext.navigation?.[0]?.icon || "star",
      badge: "扩展",
      aliases: [ext.id, ext.short_name || "", "扩展", "工作台"],
      target: { type: "extension", extensionId: ext.id, page: ext.navigation?.[0]?.page || "dashboard" },
      boost: 20,
      order: order++,
    }));
    for (const nav of ext.navigation || []) {
      if (!nav?.page) continue;
      items.push(prepareSearchItem({
        id: `ext:${ext.id}:${nav.page}`,
        category: "extension",
        title: `${extName} · ${nav.title || nav.page}`,
        breadcrumb: `扩展工作区 · ${extName}`,
        description: nav.description || "",
        icon: nav.icon || "star",
        aliases: [ext.id, extName, nav.page, nav.title || ""],
        target: { type: "extension", extensionId: ext.id, page: nav.page },
        boost: 12,
        order: order++,
      }));
    }
  }

  return items;
}

/**
 * 校验索引是否覆盖所有页面、抽屉与可见配置项（供自动化测试与自检调用）。
 */
export function auditIndexCoverage({ indexItems, navItems, autonomyCapabilities, schema, uiHidden = new Set() }) {
  const byId = new Set(indexItems.map((item) => item.id));
  const missingPages = navItems.map(([id]) => id).filter((id) => !byId.has(`page:${id}`));
  const missingDrawers = autonomyCapabilities.map((c) => c.id).filter((id) => !byId.has(`drawer:${id}`));
  const missingConfigs = Object.entries(schema || {})
    .filter(([key, field]) => field && !field.deprecated && !uiHidden.has(key))
    .map(([key]) => key)
    .filter((key) => !byId.has(`config:${key}`));
  return {
    ok: !missingPages.length && !missingDrawers.length && !missingConfigs.length,
    missingPages,
    missingDrawers,
    missingConfigs,
    totalIndexed: indexItems.length,
  };
}
