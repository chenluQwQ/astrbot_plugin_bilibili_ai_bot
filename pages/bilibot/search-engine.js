/**
 * BiliBot 零依赖五层中文/拼音/同义词/容错模糊搜索引擎。
 *
 * 五层召回与打分架构：
 *  Layer 1 — 精确 / 前缀 / 子串 / 多词加权字段匹配（标题、配置键、别名、路径、说明）
 *  Layer 2 — 双向中文小白同义词扩展（覆盖全部页面、配置、诊断重评与生态联动）
 *  Layer 3 — 中文 2-gram 软召回（容忍词序微调与口语化表达）
 *  Layer 4 — 内置零依赖汉字拼音全拼 + 声母首字母 + 多音字 + ü/v 规范化
 *  Layer 5 — Damerau-Levenshtein（编辑距离 ≤ 1）拼写纠错 + 紧凑子序列匹配
 */

// 常见汉字拼音表（覆盖控制中心全部功能词、配置词、小白高频词与常用多音字）
const PINYIN_GROUPS = {
  a: "阿啊埃矮爱安按暗案岸昂奥",
  ai: "哀挨矮爱碍艾",
  an: "安按暗案岸安装",
  ang: "昂",
  ao: "奥澳傲熬",
  ba: "八把吧巴拔爸霸罢",
  bai: "白百摆败拜",
  ban: "半办版班般板伴搬",
  bang: "帮绑榜棒傍",
  bao: "包保报爆宝抱薄暴",
  bei: "备背北倍被杯贝悲辈",
  ben: "本奔苯",
  bi: "比必笔闭避壁币毕蔽闭",
  bian: "变编便边遍辩辨",
  biao: "标表",
  bie: "别",
  bin: "宾",
  bing: "并病冰兵",
  bo: "播博波拨泊勃",
  bu: "不步补部布捕簿",
  ca: "擦",
  cai: "才采菜猜财彩裁",
  can: "参残餐惨",
  cang: "藏仓苍",
  cao: "操草槽",
  ce: "测策侧册",
  ceng: "层曾",
  cha: "查差插茶察叉",
  chai: "拆",
  chan: "产产阐",
  chang: "常长场厂唱畅尝偿",
  chao: "超抄朝潮吵",
  che: "撤车彻",
  chen: "沉称陈晨尘",
  cheng: "成程称诚城承乘惩呈撑",
  chi: "持吃迟池尺齿斥赤",
  chong: "重充冲宠虫崇",
  chou: "抽筹愁臭",
  chu: "出初处除触储础楚",
  chuan: "传串穿川船",
  chuang: "窗创床闯",
  chui: "吹垂",
  chun: "春纯",
  ci: "次词此刺磁辞",
  cong: "从聪匆",
  cu: "粗促醋",
  cuan: "窜",
  cui: "催脆翠",
  cun: "存村寸",
  cuo: "错措",
  da: "大打答达搭",
  dai: "代带待袋戴呆贷",
  dan: "单但弹淡担旦蛋诞",
  dang: "当档党挡荡",
  dao: "到道导倒岛盗刀",
  de: "的得德",
  deng: "等登灯",
  di: "低底第地递抵滴敌帝",
  dian: "点电店典垫",
  diao: "调掉吊雕",
  die: "叠跌碟",
  ding: "定订顶钉盯",
  diu: "丢",
  dong: "动懂冬东冻洞",
  dou: "都斗抖豆逗",
  du: "度读独堵督毒杜肚",
  duan: "段断短端锻",
  dui: "对队堆兑",
  dun: "顿盾蹲",
  duo: "多躲朵夺惰",
  e: "额恶俄饿鹅",
  en: "恩",
  er: "二而耳儿尔",
  fa: "发法罚乏阀",
  fan: "番反返翻范烦繁犯泛饭",
  fang: "方放防访仿房",
  fei: "非费飞肥废沸",
  fen: "分份粉纷愤奋",
  feng: "风封峰丰疯逢缝",
  fo: "佛",
  fou: "否",
  fu: "复服副附付负符幅浮福富扶抚覆",
  ga: "尬",
  gai: "改该概盖",
  gan: "感干敢赶甘肝杆",
  gang: "刚纲港岗钢",
  gao: "高告稿搞",
  ge: "个各格隔歌割哥",
  gei: "给",
  gen: "跟根",
  geng: "更耕梗",
  gong: "功公工共供贡攻宫",
  gou: "构够购沟勾狗",
  gu: "固故顾古估谷鼓骨孤股",
  gua: "挂刮瓜寡",
  guai: "怪乖拐",
  guan: "关管观贯惯馆官冠",
  guang: "广光逛",
  gui: "规归贵轨鬼柜",
  gun: "滚",
  guo: "过国果锅裹",
  ha: "哈",
  hai: "还海害孩",
  han: "含汉寒喊汗",
  hang: "行航",
  hao: "好号毫耗豪",
  he: "和合核何河喝盒贺黑赫",
  hei: "黑嘿",
  hen: "很狠恨痕",
  heng: "恒横衡",
  hong: "红宏洪轰哄",
  hou: "后候厚猴",
  hu: "互户护呼忽糊湖狐",
  hua: "画话化花划滑华",
  huai: "坏怀",
  huan: "换缓环还欢幻患唤",
  huang: "黄慌皇晃荒",
  hui: "回会绘汇灰恢毁悔挥惠慧",
  hun: "混婚魂昏",
  huo: "活或获火货伙豁",
  ji: "记机级集极及即基积激击计技际既季绩继寄纪挤寂忌籍",
  jia: "加家价假架佳驾夹",
  jian: "简件检建间见减键监兼尖坚肩剪",
  jiang: "将讲降奖江疆",
  jiao: "交角教较叫焦胶校轿",
  jie: "接解节结界借介戒届截街洁",
  jin: "进近仅禁今金紧尽津劲",
  jing: "精静经境景警净竞敬镜惊京",
  jiu: "就旧久救纠究酒九",
  ju: "剧具聚局拒距据句举巨",
  juan: "卷捐",
  jue: "决觉角绝掘",
  jun: "均军君菌",
  ka: "卡咖",
  kai: "开凯",
  kan: "看刊砍勘",
  kang: "抗康",
  kao: "考靠烤",
  ke: "可客科刻克课颗渴壳",
  ken: "肯恳",
  keng: "坑",
  kong: "控空恐孔",
  kou: "口扣",
  ku: "库苦酷哭枯裤",
  kua: "跨夸",
  kuai: "快块",
  kuan: "宽款",
  kuang: "框况矿狂",
  kui: "亏愧溃馈",
  kun: "困昆",
  kuo: "扩括阔",
  la: "拉啦辣垃腊",
  lai: "来赖",
  lan: "览栏蓝懒拦篮烂",
  lang: "浪朗狼廊",
  lao: "老劳牢捞",
  le: "了乐",
  lei: "类累雷泪",
  leng: "冷",
  li: "理力立里历利离例礼丽励厉粒",
  lian: "联连链练脸恋",
  liang: "量亮两良凉粮辆",
  liao: "聊料疗了辽",
  lie: "列裂烈猎",
  lin: "临邻林淋",
  ling: "灵零令领另龄铃",
  liu: "流留六览",
  long: "龙拢笼隆",
  lou: "楼漏露",
  lu: "录路露滤率陆绿鹿鲁炉",
  lv: "率滤绿旅履律虑",
  luan: "乱",
  lue: "略",
  lun: "论轮伦",
  luo: "落逻络罗裸",
  ma: "码马吗妈骂麻",
  mai: "买卖脉麦迈",
  man: "满慢漫蛮",
  mang: "忙盲茫",
  mao: "冒猫毛帽贸貌",
  me: "么",
  mei: "每美没媒眉梅妹枚",
  men: "门们闷",
  meng: "梦萌猛蒙盟",
  mi: "密秘迷米觅弥",
  mian: "面免眠棉绵",
  miao: "秒描妙苗庙",
  mie: "灭",
  min: "敏民",
  ming: "明名命鸣铭",
  mo: "模默末莫魔磨摸墨陌",
  mou: "某谋",
  mu: "目模木幕母牧慕",
  na: "拿那哪纳",
  nai: "耐乃奶奈",
  nan: "难男南",
  nang: "囊",
  nao: "闹脑恼",
  ne: "呢",
  nei: "内",
  neng: "能",
  ni: "你拟逆匿昵泥",
  nian: "年念粘",
  niang: "娘",
  niao: "鸟",
  nie: "捏",
  nin: "您",
  ning: "宁凝",
  niu: "牛扭钮",
  nong: "弄农浓",
  nu: "努怒",
  nv: "女",
  nuan: "暖",
  nuo: "挪诺",
  o: "哦",
  ou: "偶欧",
  pa: "怕爬拍趴",
  pai: "排拍派牌",
  pan: "判盘盼攀",
  pang: "旁胖",
  pao: "跑泡抛炮",
  pei: "配陪培赔佩",
  pen: "喷盆",
  peng: "朋碰捧棚膨",
  pi: "批皮匹辟疲脾屁",
  pian: "片偏篇骗便",
  piao: "票漂飘",
  pie: "撇",
  pin: "频品拼贫聘",
  ping: "评屏平凭瓶坪",
  po: "破迫坡颇婆",
  pou: "剖",
  pu: "普铺谱扑朴曝",
  qi: "启期其起奇气器七企弃齐旗骑欺妻泣",
  qia: "恰卡",
  qian: "前签潜浅千欠迁牵谦钱铅",
  qiang: "强抢墙腔枪",
  qiao: "巧悄敲桥瞧翘",
  qie: "切且窃怯",
  qin: "亲勤侵琴禽",
  qing: "清请情轻青庆倾晴氢",
  qiong: "穷",
  qiu: "求秋球",
  qu: "取去区趣曲驱趋渠",
  quan: "全权圈劝泉拳",
  que: "确缺却",
  qun: "群裙",
  ran: "然燃染",
  rang: "让",
  rao: "扰绕",
  re: "热惹",
  ren: "人认任忍刃仁",
  reng: "仍扔",
  ri: "日",
  rong: "容熔融荣绒",
  rou: "柔肉揉",
  ru: "入如辱乳",
  ruan: "软",
  rui: "锐瑞",
  run: "润",
  ruo: "若弱",
  sa: "撒洒",
  sai: "赛塞",
  san: "三散伞",
  sang: "丧桑",
  sao: "扫骚嫂",
  se: "色涩",
  sen: "森",
  sha: "杀沙傻啥刹",
  shai: "筛晒",
  shan: "删善山闪衫扇擅",
  shang: "上赏商伤尚",
  shao: "少稍烧哨勺",
  she: "设社涉射摄舍舌蛇",
  shen: "深审身神甚申伸慎渗",
  sheng: "生声省升剩胜盛圣",
  shi: "是时使事式实识视试示适始史失十室师市施势石食释饰誓",
  shou: "收手受首守授售寿瘦兽",
  shu: "数输书属术述熟舒疏鼠树束竖署",
  shua: "刷耍",
  shuai: "衰摔甩帅",
  shuan: "栓",
  shuang: "双爽霜",
  shui: "睡水税谁",
  shun: "顺瞬",
  shuo: "说硕",
  si: "私思四死司丝似撕肆寺",
  song: "送松宋颂",
  sou: "搜艘",
  su: "速素诉宿俗塑肃苏",
  suan: "算酸蒜",
  sui: "随碎岁虽穗遂",
  sun: "损孙",
  suo: "所缩锁索",
  ta: "他她它塔踏塌",
  tai: "态台太抬泰",
  tan: "探谈弹叹坦贪炭摊",
  tang: "躺糖汤堂烫唐",
  tao: "套讨逃淘桃陶",
  te: "特",
  teng: "疼腾",
  ti: "提体替题梯踢剔",
  tian: "天添填田甜",
  tiao: "条调挑跳",
  tie: "贴铁帖",
  ting: "停听挺厅庭",
  tong: "同通统痛童铜筒",
  tou: "投头透偷",
  tu: "图突途土吐涂兔徒",
  tuan: "团",
  tui: "推退腿",
  tun: "吞",
  tuo: "脱托拖妥拓",
  wa: "挖哇瓦娃",
  wai: "外歪",
  wan: "完玩晚万弯碗挽顽",
  wang: "网往忘望王旺亡",
  wei: "为位未维微围委危违味伪尾伟喂卫胃唯",
  wen: "文问稳温闻纹吻",
  weng: "翁",
  wo: "我握卧窝",
  wu: "无误物务五午舞武屋污雾勿",
  xi: "息系细喜希洗吸习戏稀析席西夕惜袭",
  xia: "下夏吓狭霞瞎",
  xian: "现限显先线闲鲜嫌险献宪县陷",
  xiang: "想向项相详像象响香享箱乡降",
  xiao: "小消效校笑肖削晓销",
  xie: "写些协谢卸斜鞋携泄谐",
  xin: "新信信息心辛薪欣",
  xing: "行性星兴形醒型幸刑",
  xiong: "兄胸雄凶",
  xiu: "休修秀袖羞锈",
  xu: "需续序许虚须绪叙蓄",
  xuan: "选宣悬旋",
  xue: "学雪血削穴",
  xun: "巡询训迅寻循讯",
  ya: "压呀亚牙押鸭芽",
  yan: "演验言严研眼延颜沿厌烟盐掩",
  yang: "样养阳扬央氧洋",
  yao: "要邀摇药咬腰遥耀",
  ye: "页也夜业野叶爷液",
  yi: "一以已意异义移依译仪宜易亿艺益遗疑议椅衣医艺抑译",
  yin: "音因引隐印银饮阴",
  ying: "应影映营硬迎英盈鹰",
  yo: "哟",
  yong: "用永拥勇泳佣",
  you: "有由优友又右游油邮犹诱幼",
  yu: "语与于预余域娱育遇雨愈宇御欲浴誉",
  yuan: "原源元远愿员院圆缘援",
  yue: "月越约阅乐跃",
  yun: "运允云匀韵孕",
  za: "杂砸",
  zai: "在再载灾仔",
  zan: "赞暂攒咱",
  zang: "脏葬",
  zao: "早造糟噪燥遭",
  ze: "则责择泽",
  zei: "贼",
  zen: "怎",
  zeng: "增赠",
  zha: "炸扎渣眨",
  zhai: "摘窄债宅",
  zhan: "展站占战粘斩",
  zhang: "账张长章掌涨障丈",
  zhao: "找照召招着兆朝",
  zhe: "这折者遮哲",
  zhen: "真针诊振阵镇珍震",
  zheng: "正整证政争征睁挣症",
  zhi: "只之知值直制指置止至质支智志治织址执职致滞纸",
  zhong: "中重种终钟忠众",
  zhou: "周州洲昼皱",
  zhu: "主注助住驻逐祝筑猪煮著",
  zhua: "抓",
  zhuan: "转专传赚撰砖",
  zhuang: "状装撞壮庄妆",
  zhui: "追坠缀",
  zhun: "准",
  zhuo: "桌捉琢拙着",
  zi: "自字资子紫仔滋咨姿",
  zong: "总纵宗综棕",
  zou: "走奏",
  zu: "组阻足族祖租卒",
  zuan: "钻",
  zui: "最嘴罪醉",
  zun: "尊遵",
  zuo: "做作左座坐昨",
};

// 常用多音字补充（确保两个读音均可命中）
const POLYPHONES = {
  重: ["chong", "zhong"],
  长: ["chang", "zhang"],
  调: ["tiao", "diao"],
  行: ["xing", "hang"],
  乐: ["le", "yue"],
  还: ["hai", "huan"],
  传: ["chuan", "zhuan"],
  率: ["lv", "lu", "shuai"],
  滤: ["lv", "lu"],
  绿: ["lv", "lu"],
  略: ["lue", "lve"],
  角: ["jue", "jiao"],
  数: ["shu", "shuo"],
  藏: ["cang", "zang"],
  弹: ["dan", "tan"],
  看: ["kan"],
  发: ["fa"],
  说: ["shuo"],
  间: ["jian"],
  度: ["du"],
  降: ["jiang", "xiang"],
  便: ["bian", "pian"],
  背: ["bei"],
  觉: ["jue", "jiao"],
  差: ["cha", "chai"],
  更: ["geng"],
  着: ["zhe", "zhao", "zhuo"],
};

const CHAR_PINYIN_MAP = new Map();
for (const [py, chars] of Object.entries(PINYIN_GROUPS)) {
  for (const ch of chars) {
    const existing = CHAR_PINYIN_MAP.get(ch);
    if (!existing) CHAR_PINYIN_MAP.set(ch, [py]);
    else if (!existing.includes(py)) existing.push(py);
  }
}
for (const [ch, list] of Object.entries(POLYPHONES)) {
  const existing = CHAR_PINYIN_MAP.get(ch) || [];
  for (const py of list) {
    if (!existing.includes(py)) existing.push(py);
  }
  CHAR_PINYIN_MAP.set(ch, existing);
}

// Layer 2: 双向中文小白同义词组（任意词互相召回）
export const SYNONYM_GROUPS = [
  ["扫码", "二维码", "登录", "账号", "连接", "绑定", "cookie", "sessdata", "退出账号"],
  ["主人", "管理员", "owner", "uid", "mid", "身份", "绑定主人"],
  ["评论", "回复", "评论区", "留言", "自动回复", "话痨", "冷场", "冷却", "概率"],
  ["筛选", "过滤", "兴趣", "去广告", "防复读", "低价值", "降噪"],
  ["私信", "聊天", "私聊", "轮询", "伪流式", "白名单", "频控", "509"],
  ["主动看视频", "看片", "刷视频", "主动浏览", "逛b站", "三连", "点赞", "投币", "收藏", "关注", "预筛选", "视频池", "口味"],
  ["番剧", "追番", "动漫", "新番", "看番", "弹幕", "补番"],
  ["动态", "发动态", "转发", "动态池", "想法", "关注动态", "特别关注", "特关", "rss", "订阅"],
  ["日程", "作息", "计划", "每日计划", "休眠", "睡觉", "睡眠", "时间表", "事件环", "活跃度", "固定计划"],
  ["今天", "日记", "记录", "时间线", "今日", "看过的视频"],
  ["评价失败", "重评", "重新评价", "重试", "恢复评分", "诊断", "报错", "失败原因", "失败视频", "毒缓存"],
  ["模型", "llm", "大模型", "提供商", "人设", "提示词", "性格", "system", "prompt"],
  ["熔断", "容灾", "备用模型", "回退", "冷却", "失败阈值", "circuit", "fallback"],
  ["视觉", "看图", "看画面", "视频直读", "截帧", "抽帧", "多模态", "音频", "声音", "听声音", "字幕", "mp4"],
  ["生图", "配图", "插画", "画画", "绘图", "novelai", "nai", "外部生图插件", "委托生图", "图像生成"],
  ["分享解析", "链接解析", "b站链接", "视频卡片", "qq分享", "发视频片段"],
  ["不截断", "阻断", "防截断", "放行", "私聊冲突", "stop_event", "bili_share_private_stop_event"],
  ["生态联动", "陪伴联动", "陪伴插件", "陪伴桥", "联动桥", "companion", "同步人设", "同步心情", "跟随作息", "勿扰", "外部活动", "协同分享", "同步记忆", "外部记忆", "bilibili来源"],
  ["记忆", "向量", "embedding", "长期记忆", "备忘录", "永久记忆", "清理记忆", "无关记忆", "过期记忆"],
  ["关系", "好感度", "画像", "收藏夹", "心情", "情绪", "找主人说", "转告主人"],
  ["隔离", "隐私", "脱敏", "跨平台", "记忆隔离", "安全共享", "屏蔽词"],
  ["安全", "工具", "权限", "工具调用", "白名单", "注入防护", "审计", "拉黑", "屏蔽", "恶意告警", "风控", "限流", "预算"],
  ["日报", "周报", "日总结", "周总结", "小结", "周记", "字体"],
  ["系统", "代理", "proxy", "缓存", "临时文件", "清理缓存", "yt-dlp", "新手引导", "上手清单", "扩展"],
];

const SYNONYM_MAP = new Map();
for (const group of SYNONYM_GROUPS) {
  const normalized = group.map((term) => normalizeText(term)).filter(Boolean);
  for (const term of normalized) {
    let set = SYNONYM_MAP.get(term);
    if (!set) {
      set = new Set();
      SYNONYM_MAP.set(term, set);
    }
    for (const peer of normalized) {
      if (peer !== term) set.add(peer);
    }
  }
}

export function normalizeText(value) {
  return String(value ?? "")
    .normalize("NFKC")
    .toLowerCase()
    .replace(/ü/g, "u")
    .replace(/\s+/g, " ")
    .trim();
}

export function normalizeCompact(value) {
  return normalizeText(value).replace(/[\s_\-./·•:：,，。!！?？()（）【】[\]「」《》"'`]+/g, "");
}

export function tokenizeQuery(query) {
  const norm = normalizeText(query);
  if (!norm) return [];
  return norm
    .split(/[\s,，。;；/\\|·•:：\-]+/)
    .map((part) => part.trim())
    .filter(Boolean);
}

export function extractCjkBigrams(text) {
  const cjk = String(text || "").replace(/[^\u4e00-\u9fff]+/g, "");
  if (cjk.length < 2) return [];
  const grams = [];
  for (let i = 0; i < cjk.length - 1; i += 1) {
    grams.push(cjk.slice(i, i + 2));
  }
  return grams;
}

/**
 * 为一段文本生成拼音全拼与声母首字母索引（支持多音字变体）。
 */
export function buildPinyinIndex(text) {
  const raw = normalizeText(text);
  const fullParts = [];
  const initialParts = [];
  const altFullParts = [];
  const altInitialParts = [];
  let hasAlt = false;

  for (const ch of raw) {
    if (ch >= "\u4e00" && ch <= "\u9fff") {
      const list = CHAR_PINYIN_MAP.get(ch);
      if (list && list.length) {
        fullParts.push(list[0]);
        initialParts.push(list[0][0]);
        const second = list[1] || list[0];
        if (list.length > 1) hasAlt = true;
        altFullParts.push(second);
        altInitialParts.push(second[0]);
      }
    } else if (/[a-z0-9]/.test(ch)) {
      fullParts.push(ch);
      initialParts.push(ch);
      altFullParts.push(ch);
      altInitialParts.push(ch);
    } else if (ch === " " || ch === "_" || ch === "-") {
      fullParts.push(" ");
      altFullParts.push(" ");
    }
  }

  const fullSpaced = fullParts.join("").replace(/\s+/g, " ").trim();
  const fullCompact = fullSpaced.replace(/\s+/g, "");
  const initials = initialParts.join("");
  const altFullCompact = hasAlt ? altFullParts.join("").replace(/\s+/g, "") : "";
  const altInitials = hasAlt ? altInitialParts.join("") : "";
  return { fullSpaced, fullCompact, initials, altFullCompact, altInitials };
}

/**
 * Damerau-Levenshtein 距离（带 maxDist=1 快速早停，零内存分配负担）。
 */
export function damerauWithinOne(a, b) {
  if (a === b) return 0;
  const la = a.length;
  const lb = b.length;
  if (Math.abs(la - lb) > 1) return 2;
  if (la < 3 || lb < 3) return 2;

  let i = 0;
  while (i < la && i < lb && a[i] === b[i]) i += 1;
  if (la === lb) {
    // 单字替换或相邻字符转置
    if (i + 1 < la && a[i] === b[i + 1] && a[i + 1] === b[i]) {
      return a.slice(i + 2) === b.slice(i + 2) ? 1 : 2;
    }
    return a.slice(i + 1) === b.slice(i + 1) ? 1 : 2;
  }
  if (la > lb) {
    return a.slice(i + 1) === b.slice(i) ? 1 : 2;
  }
  return a.slice(i) === b.slice(i + 1) ? 1 : 2;
}

function isSubsequence(needle, haystack) {
  if (!needle || needle.length > haystack.length) return false;
  let ni = 0;
  for (let hi = 0; hi < haystack.length && ni < needle.length; hi += 1) {
    if (haystack[hi] === needle[ni]) ni += 1;
  }
  return ni === needle.length;
}

function expandSynonyms(query, tokens) {
  const expanded = new Set();
  const normQ = normalizeText(query);
  const candidates = [normQ, ...tokens];
  for (const cand of candidates) {
    if (!cand) continue;
    const direct = SYNONYM_MAP.get(cand);
    if (direct) {
      for (const peer of direct) expanded.add(peer);
    }
    if (cand.length >= 2) {
      for (const [key, peers] of SYNONYM_MAP.entries()) {
        if (key.length >= 2 && (cand.includes(key) || (cand.length >= 3 && key.includes(cand)))) {
          expanded.add(key);
          for (const peer of peers) expanded.add(peer);
        }
      }
    }
  }
  expanded.delete(normQ);
  for (const tok of tokens) expanded.delete(tok);
  return [...expanded].slice(0, 28);
}

/**
 * 预处理索引条目，生成供 5 层匹配使用的紧凑字段缓存。
 */
export function prepareSearchItem(item) {
  const title = String(item.title || "");
  const key = String(item.key || "");
  const breadcrumb = String(item.breadcrumb || "");
  const description = String(item.description || "");
  const aliases = Array.isArray(item.aliases) ? item.aliases.map(String) : [];
  const options = Array.isArray(item.options) ? item.options.map(String) : [];

  const titleNorm = normalizeText(title);
  const keyNorm = normalizeText(key);
  const keyParts = keyNorm.split(/[_\-.\s]+/).filter(Boolean);
  const aliasNorm = normalizeText(aliases.join(" "));
  const breadcrumbNorm = normalizeText(breadcrumb);
  const descNorm = normalizeText(description);
  const optNorm = normalizeText(options.join(" "));

  const allText = [titleNorm, keyNorm, aliasNorm, breadcrumbNorm, descNorm, optNorm].filter(Boolean).join(" ");
  const allCompact = normalizeCompact(allText);
  const pyTitle = buildPinyinIndex(`${title} ${aliases.join(" ")}`);
  const pyMeta = buildPinyinIndex(`${breadcrumb} ${description}`);
  const cjkBigrams = new Set(extractCjkBigrams(`${title} ${aliases.join(" ")} ${breadcrumb} ${description}`));

  // 用于 Layer 5 拼写纠错的词表（标题词、配置键分词、拼音词）
  const wordSet = new Set();
  for (const token of `${titleNorm} ${aliasNorm} ${keyNorm}`.split(/[\s_\-./·•:：,，。()（）【】]+/)) {
    if (token.length >= 3) wordSet.add(token);
  }
  for (const pyToken of `${pyTitle.fullSpaced} ${pyMeta.fullSpaced}`.split(/\s+/)) {
    if (pyToken.length >= 3) wordSet.add(pyToken);
  }

  return {
    ...item,
    _idx: {
      titleNorm,
      titleCompact: normalizeCompact(title),
      keyNorm,
      keyCompact: normalizeCompact(key),
      keyParts,
      aliasNorm,
      breadcrumbNorm,
      descNorm,
      optNorm,
      allText,
      allCompact,
      pyTitle,
      pyMeta,
      cjkBigrams,
      words: [...wordSet],
    },
  };
}

function scoreDirectToken(tok, idx) {
  const tokCompact = normalizeCompact(tok);
  let best = 0;
  let layer = 0;

  if (idx.titleNorm === tok || idx.keyNorm === tok) {
    return { score: 420, layer: 1 };
  }
  if (idx.titleNorm.startsWith(tok) || idx.keyNorm.startsWith(tok)) {
    best = Math.max(best, 310);
    layer = 1;
  } else if (idx.titleNorm.includes(tok)) {
    best = Math.max(best, 250);
    layer = 1;
  } else if (idx.keyParts.some((part) => part === tok || part.startsWith(tok))) {
    best = Math.max(best, 240);
    layer = 1;
  } else if (idx.keyNorm.includes(tok)) {
    best = Math.max(best, 210);
    layer = 1;
  } else if (idx.aliasNorm.includes(tok)) {
    best = Math.max(best, 220);
    layer = 1;
  } else if (idx.breadcrumbNorm.includes(tok)) {
    best = Math.max(best, 165);
    layer = 1;
  } else if (idx.descNorm.includes(tok) || idx.optNorm.includes(tok)) {
    best = Math.max(best, 130);
    layer = 1;
  } else if (tokCompact && tokCompact.length >= 2 && idx.allCompact.includes(tokCompact)) {
    best = Math.max(best, 125);
    layer = 1;
  }
  if (best > 0) return { score: best, layer };

  // Layer 4: 拼音全拼 / 声母首字母（纯字母输入时生效）
  if (/^[a-z]+$/.test(tok)) {
    const pyCand = tok.replace(/v/g, "u");
    const { pyTitle, pyMeta } = idx;
    if (pyTitle.fullCompact.startsWith(pyCand) || pyTitle.altFullCompact.startsWith(pyCand)) {
      return { score: 215, layer: 4 };
    }
    if (pyTitle.fullCompact.includes(pyCand) || (pyTitle.altFullCompact && pyTitle.altFullCompact.includes(pyCand))) {
      return { score: 185, layer: 4 };
    }
    if (pyCand.length >= 2 && (pyTitle.initials.startsWith(pyCand) || pyTitle.altInitials.startsWith(pyCand))) {
      return { score: 195, layer: 4 };
    }
    if (pyCand.length >= 2 && (pyTitle.initials.includes(pyCand) || (pyTitle.altInitials && pyTitle.altInitials.includes(pyCand)))) {
      return { score: 160, layer: 4 };
    }
    if (pyMeta.fullCompact.includes(pyCand) || (pyCand.length >= 2 && pyMeta.initials.includes(pyCand))) {
      return { score: 115, layer: 4 };
    }
  }

  // Layer 5: 拼写纠错 (Damerau-Levenshtein <= 1) 与紧凑子序列
  if (tokCompact.length >= 4 && /^[a-z0-9]+$/.test(tokCompact)) {
    const pyCand = tokCompact.replace(/v/g, "u");
    for (const word of idx.words) {
      if (damerauWithinOne(pyCand, word) <= 1) {
        return { score: 105, layer: 5 };
      }
      if (word.length > pyCand.length && damerauWithinOne(pyCand, word.slice(0, pyCand.length)) <= 1) {
        return { score: 92, layer: 5 };
      }
    }
    if (idx.pyTitle.fullCompact.length >= pyCand.length) {
      const limit = Math.min(idx.pyTitle.fullCompact.length - pyCand.length, 48);
      for (let off = 0; off <= limit; off += 1) {
        const slice = idx.pyTitle.fullCompact.slice(off, off + pyCand.length);
        if (damerauWithinOne(pyCand, slice) <= 1) {
          return { score: 98, layer: 5 };
        }
      }
    }
    if (idx.keyParts.length >= 2 && isSubsequence(pyCand, idx.keyParts.map((p) => p[0]).join(""))) {
      return { score: 95, layer: 5 };
    }
    if (pyCand.length >= 4 && isSubsequence(pyCand, idx.keyCompact)) {
      return { score: 75, layer: 5 };
    }
  }

  return { score: 0, layer: 0 };
}

/**
 * 在预处理好的条目列表上执行五层搜索，返回按得分降序排列的结果。
 */
export function searchItems(preparedItems, rawQuery, { category = "all", limit = 40 } = {}) {
  const query = normalizeText(rawQuery);
  const filteredByCategory = category && category !== "all"
    ? preparedItems.filter((item) => item.category === category)
    : preparedItems;

  if (!query) {
    return filteredByCategory.slice(0, limit).map((item) => ({ item, score: 0, matchedLayer: 0 }));
  }

  const tokens = tokenizeQuery(query);
  const synonyms = expandSynonyms(query, tokens);
  const queryBigrams = extractCjkBigrams(query);
  const results = [];

  for (const item of filteredByCategory) {
    const idx = item._idx || prepareSearchItem(item)._idx;
    let totalScore = 0;
    let matchedTokens = 0;
    let bestLayer = 0;

    // 整句精确/包含加分
    if (idx.titleNorm === query || idx.keyNorm === query) {
      totalScore += 520;
      bestLayer = 1;
    } else if (idx.titleNorm.includes(query)) {
      totalScore += 280;
      bestLayer = 1;
    } else if (idx.keyNorm.includes(query) || idx.aliasNorm.includes(query)) {
      totalScore += 230;
      bestLayer = 1;
    }

    // 逐词执行 Layer 1 / 4 / 5
    for (const tok of tokens) {
      const hit = scoreDirectToken(tok, idx);
      if (hit.score > 0) {
        totalScore += hit.score;
        matchedTokens += 1;
        if (!bestLayer || hit.layer < bestLayer) bestLayer = hit.layer;
      }
    }

    if (tokens.length > 1 && matchedTokens === tokens.length) {
      totalScore += 140;
    }

    // Layer 2: 双向中文同义词扩展召回
    if (synonyms.length) {
      let synBonus = 0;
      for (const syn of synonyms) {
        if (idx.titleNorm.includes(syn) || idx.aliasNorm.includes(syn)) {
          synBonus = Math.max(synBonus, 145);
        } else if (idx.keyNorm.includes(syn) || idx.breadcrumbNorm.includes(syn)) {
          synBonus = Math.max(synBonus, 115);
        } else if (idx.descNorm.includes(syn)) {
          synBonus = Math.max(synBonus, 85);
        }
      }
      if (synBonus > 0) {
        totalScore += synBonus;
        if (!bestLayer) bestLayer = 2;
      }
    }

    // Layer 3: 中文 2-gram 软召回
    if (queryBigrams.length) {
      let gramHits = 0;
      for (const gram of queryBigrams) {
        if (idx.cjkBigrams.has(gram)) gramHits += 1;
      }
      const ratio = gramHits / queryBigrams.length;
      if (gramHits >= 1 && (ratio >= 0.45 || (queryBigrams.length >= 3 && gramHits >= 2))) {
        totalScore += Math.round(90 * ratio) + gramHits * 16;
        if (!bestLayer) bestLayer = 3;
      }
    }

    // 多词场景下：如果直接命中过少且无同义词/bigram 补救则过滤
    if (totalScore > 0) {
      const boost = Number(item.boost || 0);
      results.push({ item, score: totalScore + boost, matchedLayer: bestLayer || 1 });
    }
  }

  results.sort((a, b) => b.score - a.score || (a.item.order ?? 9999) - (b.item.order ?? 9999));
  return results.slice(0, limit);
}

/**
 * 轻量布尔匹配器（给基础设置页与全部配置页的页内搜索框复用 5 层匹配能力）。
 */
export function matchesQuery(preparedItem, rawQuery) {
  if (!normalizeText(rawQuery)) return true;
  return searchItems([preparedItem], rawQuery, { limit: 1 }).length > 0;
}

export function escapeHtml(value) {
  return String(value ?? "").replace(/[&<>"']/g, (ch) => ({
    "&": "&amp;",
    "<": "&lt;",
    ">": "&gt;",
    '"': "&quot;",
    "'": "&#39;",
  }[ch]));
}

/**
 * XSS 安全的高亮渲染：始终先转义原文，再包裹 <mark class="gs-mark">。
 */
export function highlightText(text, rawQuery) {
  const source = String(text ?? "");
  const tokens = tokenizeQuery(rawQuery);
  if (!tokens.length || !source) return escapeHtml(source);

  const lower = source.toLowerCase();
  const ranges = [];
  for (const tok of tokens) {
    if (!tok) continue;
    let start = 0;
    while (start < lower.length) {
      const pos = lower.indexOf(tok, start);
      if (pos === -1) break;
      ranges.push([pos, pos + tok.length]);
      start = pos + tok.length;
    }
  }

  if (!ranges.length) return escapeHtml(source);
  ranges.sort((a, b) => a[0] - b[0] || b[1] - a[1]);
  const merged = [];
  for (const [s, e] of ranges) {
    const prev = merged[merged.length - 1];
    if (!prev || s > prev[1]) merged.push([s, e]);
    else prev[1] = Math.max(prev[1], e);
  }

  let out = "";
  let cursor = 0;
  for (const [s, e] of merged) {
    if (s > cursor) out += escapeHtml(source.slice(cursor, s));
    out += `<mark class="gs-mark">${escapeHtml(source.slice(s, e))}</mark>`;
    cursor = e;
  }
  if (cursor < source.length) out += escapeHtml(source.slice(cursor));
  return out;
}
