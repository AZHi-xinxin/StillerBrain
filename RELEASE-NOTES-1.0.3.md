# Stiller Brain 1.0.3 更新说明

## 本版变化

1. **桌面一键更新（无需 Git）**
   - 新增 `scripts/update_stiller.py`、Windows 双击脚本 `一键更新ST.bat` 与 Linux/macOS 启动脚本 `update_stiller.sh`。
   - 先关闭正在运行的 ST 窗口，然后双击 `一键更新ST.bat`（或在终端运行 `python -B scripts/update_stiller.py` / `./update_stiller.sh`），工具会自动检查 GitHub 最新正式版、校验下载包、备份当前数据库与旧代码、原地更新源码并同步检查依赖与 `installer.json`。
   - 如更新过程出现中断或自检失败，会自动恢复到更新前的旧版本，数据库与配置完好保留。
   - 如无法直连 GitHub，可附加 `--proxy http://127.0.0.1:端口` 或 `--mirror 加速前缀`。
2. **手机 Termux 一键拉取更新**
   - `scripts/install_phone.py` 新增 `update` 子命令：先按 `Ctrl+C` 停止 ST，在 Termux 外层运行：
     ```sh
     python -B scripts/install_phone.py update --execute
     ```
     自动拉取最新正式版源码到新目录并平滑衔接原有的 `upgrade` 安全备份升级流程。
3. **版本健康接口（配合 Orbis 新版本提示）**
   - 网关与控制面的 `GET /health` 响应补充只读 `"version"` 字段，便于 Orbis 发现已连接的 ST 是否有新版本，不涉及密钥或隐私内容。

## 从 1.0.2 及更早版本升级

旧版本源码中尚未内置一键更新脚本，因此**需要最后手动升级一次**到 `1.0.3`（按 [docs/INSTALL.md](docs/INSTALL.md) 或 [docs/PHONE-UPGRADE.md](docs/PHONE-UPGRADE.md) 替换源码，保留原私有目录与数据库）。升级到 `1.0.3` 之后，后续版本即可直接使用一键更新。
