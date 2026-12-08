# StillerBrain 1.0.5 更新说明

发布日期：2026-12-08

## 本版改进

1. **修复动态召回 `self_thought` 破坏上游前缀缓存的问题**
   - 此前在 `native_self_thought="auto"` / `"on"` 模式下，当本轮动态召回的 `self_thought` 集合发生变化时，网关会把**静态基础**与**动态召回**的 `self_thought` 一起插在最前方历史前缀中，导致上游 KV / Prompt Prefix Cache 命中率出现波动或失效。
   - 1.0.5 区分了「稳定基础自我思考」与「本轮动态召回的自我思考」：
     - 稳定基础 `self_thought`（始终稳定的自我定义核心）继续保留在最前方前缀，保持跨轮字节级不变；
     - 本轮动态召回的 `self_thought`（会随话题与对话变化）改由尾部动态段投放，不再改动已缓存的前缀消息序列。
   - 已在真实多轮对话与网关契约测试中验证：前缀缓存稳定保留，同时动态自我思考仍完整送达模型。

## 升级方式

- **从 `1.0.3` / `1.0.4` 升级**：支持一键更新。先停止正在运行的 ST，再在原源码目录双击 `一键更新ST.bat`（Windows）、运行 `./update_stiller.sh`（Linux/macOS），或在手机 Termux 外层运行 `python -B scripts/install_phone.py update --execute`。
- **从 `1.0.2` 及更早版本升级**：请从 Releases 页面下载附件 `StillerBrain-1.0.5-source.zip`（**不要**使用仓库主页绿色 `Code -> Download ZIP`），按 [docs/INSTALL.md](docs/INSTALL.md) 或 [docs/PHONE-UPGRADE.md](docs/PHONE-UPGRADE.md) 保留原私有目录与数据库升级，升级后即具备一键更新能力。
- 本版无数据库结构或核心依赖变更，沿用 AGPL-3.0-only。
