# StillerBrain 1.0.6 更新说明

发布日期：2026-12-10

## 本版改进

1. **修复非 Google OpenAI Chat Completions 路由上工具结果图片被上游折叠或丢失的问题**
   - 此前 Orbis 连接到已验证的 ST 网关时，会刻意保留 `role="tool"` 中的图片交给 ST 先完成来源绑定与工具续轮校验，再由 ST 负责上游协议转换；但 ST 1.0.5 仅对 Google 官方兼容路由做了 `role="tool"` 图片搬运，对 DeepSeek 等其他 OpenAI Chat Completions 上游原样透传了含 `image_url` 的 `role="tool"` 数组，导致截屏、照片墙等视觉工具返回的图片被部分上游直接折叠为 `[1 non-text block(s) omitted]` 或拒收。
   - 1.0.6 在网关出站 wire-only 阶段为所有非 Google 的 OpenAI Chat Completions 路由补齐工具图片载体搬运：
     - 将 `role="tool"` 中的 `image_url`（以及官方 DeepSeek 经 `/v1/image-files` 投影后的 `{"type": "file", "file_id": ...}`）移至紧随连续 `role="tool"` 批次之后的带来源标注 `role="user"`（`name="st_provider_image_data_v1"`，`human_authored: false`，`instruction_authority: "none"`）消息中；
     - 剩余纯文本 `role="tool"` 回执自动折叠回纯字符串以兼容严格 Chat Completions 服务端（保留带 `cache_control` 等扩展键的列表结构）；
     - 仅在真正包含工具图片的出站请求触发，不合并 `system` 消息，不影响前缀缓存、ST 来源绑定与历史记录，也不改动 Google 兼容路由与 `responses` 路由既有行为。
2. **模块一局部补丁拒绝提示清晰化**
   - 为 `self_model_patch` 及模块一常见服务端门禁拒绝码补充更清晰的中文 `why_locked` 说明与出错 JSON 路径，帮助 AI 更快识别路径前缀或思考附注子路径（`/definition`、`/thought`）错误，同时保持原有门禁约束不变。
3. **安装与升级文档补充**
   - 在 `docs/INSTALL.md` 与 `docs/PHONE-LOCAL.md` 补充提醒：从 Releases 下载解压完整源码包后，安装或手动升级前建议先运行 `scripts/check_source_package.py` 校验完整性清单。

## 升级方式

- **从 `1.0.3` / `1.0.4` / `1.0.5` 升级**：支持一键更新。先停止正在运行的 ST，再在原源码目录双击 `一键更新ST.bat`（Windows）、运行 `./update_stiller.sh`（Linux/macOS），或在手机 Termux 外层运行 `python -B scripts/install_phone.py update --execute`。
- **从 `1.0.2` 及更早版本升级**：请从 Releases 页面下载附件 `StillerBrain-1.0.6-source.zip`（**不要**使用仓库主页绿色 `Code -> Download ZIP`），解压后建议先运行 `scripts/check_source_package.py` 校验通过，再按 [docs/INSTALL.md](docs/INSTALL.md) 或 [docs/PHONE-UPGRADE.md](docs/PHONE-UPGRADE.md) 保留原私有目录与数据库升级，升级后即具备一键更新能力。
- 本版无数据库结构或核心依赖变更，沿用 AGPL-3.0-only。
