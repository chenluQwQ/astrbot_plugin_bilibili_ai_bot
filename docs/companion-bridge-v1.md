# Companion Ecosystem Bridge v1 (`companion.bilibot-bridge.v1`)

`companion.bilibot-bridge.v1` 为 BiliBot 与同进程可选陪伴、长期记忆、外部生图插件之间提供**零硬依赖、鸭子类型、默认安全降级**的双向联动契约。

## 设计原则

- **100% 独立运行**：不导入任何其他插件的 Python 模块或私有内部对象；缺少任意外部插件时零报错、零额外开销、全部逻辑按既有独立方式运行。
- **单向脱敏与隐私边界**：仅接收外部陪伴插件明确导出的公开角色投影，不读取私聊上下文；仅对外暴露标量健康状态与已完成的公开 B站活动摘要，绝不暴露 Cookie、UID、密钥或私密消息。
- **生命周期安全**：外部活动回调在插件启动时注册、停用时自动注销，不残留失效引用。

## 契约能力一览

1. **状态自发现（`companion.provider-status.v1`）**
   - `BiliBiliBot.extension_api.companion_v2_status()` 为**同步**方法，仅返回标量字段 `{schema, plugin_id, enabled, runtime_ready}`。
2. **只读角色投影（人设 / 心情 / 作息）**
   - 当开启 `ENABLE_COMPANION_BRIDGE` 及对应子开关后，通过公开方法 `get_public_role_projection()` 读取脱敏的公开人设摘要、心情枚举与睡眠/专注状态。
3. **外部活动注册（`companion.external-activity.v1`）**
   - 探测到宿主活动注册表时，注册 `bilibot.proactive_browse`（逛B站看视频）与 `bilibot.bangumi`（在B站追番），并返回有界回执 `{schema, state, summary, items}`。
4. **主动视频分享协同与私聊链接防截断**
   - 开启 `COMPANION_COORDINATE_SHARE` 时，主动推荐视频与转告主人优先提交给陪伴通道 `submit_proactive_share_candidate(payload)`，尊重陪伴侧勿扰/睡眠状态；不可用时自动回退原有 QQ 直发。
   - 新增 `BILI_SHARE_PRIVATE_STOP_EVENT`（`auto` / `always` / `never`，默认 `auto`）：检测到陪伴插件处于活动态时默认不调用 `event.stop_event()`，避免截断私聊对话；独立运行时维持原有行为。
5. **B站生活经历同步（`source_surface="bilibili"`）**
   - 看完视频、追完番、发完动态后，若探测到外部记忆插件且开启 `COMPANION_SYNC_MEMORY`，携带幂等 `external_event_id` 与元数据 `source_surface="bilibili"` 推送结构化经历摘要；未安装时静默跳过。
6. **动态配图可选委托**
   - `IMAGE_GEN_BACKEND` 支持 `nai_plugin`，或开启 `COMPANION_DELEGATE_IMAGE_GEN` 时优先委托已安装的外部生图插件 `generate_for_companion(...)`，并将输出复制到临时目录，避免影响外部插件画廊；未安装或失败时自动回退独立配置。
