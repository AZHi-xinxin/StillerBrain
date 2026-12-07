# Stiller Brain 1.0.4 更新说明

## 本版变化

1. **恢复 DeepSeek 官方原生思考配对（`native_self_thought="auto"`）**
   - 经对 DeepSeek 官方 API 实测复核，携带 `tools` 且开启思考的请求会保留并拼接前置历史 `assistant.reasoning_content`（仅不带 `tools` 时才会丢弃）。
   - 本版恢复默认 `native_self_thought="auto"` 在官方 `https://api.deepseek.com`（及 `/v1`）+ 可用工具 + 开启思考请求上的原生 `assistant.reasoning_content` / `assistant.content` 配对输出，与显式 `on` 行为一致。
   - 非官方上游、无工具请求及显式 `off` 模式继续使用无损 SYSTEM 显式配对文本（`[{"自我定义的思考": ...}, {"对应定义": ...}]`）。
   - 完整保留 `1.0.2` / `1.0.3` 的全部有效改进（`takes_effect_meaning`、分阶段 420 秒流式读超时、`/health` 版本号与一键更新脚本）。
2. **安装与手机升级文档补充**
   - 在 [docs/INSTALL.md](docs/INSTALL.md) 与 [docs/PHONE-LOCAL.md](docs/PHONE-LOCAL.md) 明确提醒：下载源码包请从 Release 发布页下载附件 `StillerBrain-1.0.4-source.zip`，不要使用 GitHub 仓库主页绿色 `Code -> Download ZIP`。
   - 在 [docs/PHONE-UPGRADE.md](docs/PHONE-UPGRADE.md) 补充说明：重启 ST 服务后请等终端就绪提示或本机 `/health` 返回 `"ok": true` 再切回 Orbis 发消息。

## 升级方式

- **从 `1.0.3` 升级**：支持一键更新。先停止正在运行的 ST，再在原源码目录双击 `一键更新ST.bat`（Windows）、运行 `./update_stiller.sh`（Linux/macOS），或在手机 Termux 外层运行 `python -B scripts/install_phone.py update --execute`。
- **从 `1.0.2` 及更早版本升级**：按 [docs/INSTALL.md](docs/INSTALL.md) 或 [docs/PHONE-UPGRADE.md](docs/PHONE-UPGRADE.md) 手动替换源码（保留原私有目录与数据库），升级后即具备一键更新能力。
- 本版无数据库结构或核心依赖变更，沿用 AGPL-3.0-only。
