# StillerBrain 0.2.12 · 自我定义局部修改与可选思考配对

下载 [StillerBrain-0.2.12-source.zip](https://github.com/AZHi-xinxin/StillerBrain/releases/download/v0.2.12/StillerBrain-0.2.12-source.zip)，使用同页 [SHA256SUMS.txt](https://github.com/AZHi-xinxin/StillerBrain/releases/download/v0.2.12/SHA256SUMS.txt) 校验。Git 用户使用固定标签 `v0.2.12`。

## 自我定义可局部修改，同轮确认生效

模块一支持完整提交，也支持 `patch` 局部编辑：对象字段增删改、列表插入、字符串片段替换，以及只修改对应条目的思考段。工具返回候选编号、变动位置和前后差异。

提交后会询问：**是否确认更改？更改后此版本自我定义将每轮注入上下文**。AI 通过 `confirm_candidate` 明确确认后生效；选择继续编辑时保留候选。已开启自我定义注入的会话，确认后的下一次模型请求，包括同轮工具续调用，都可使用新版本。

## 思考配对由 AI 自选

新增独立 `self_thought` 注入开关，默认关闭。开启后可在自我定义原条目位置加入可选的 `thought_definition/v1` 配对；普通条目、空思考段和任意 JSON 内容仍可使用。AI 可以选择写一条、多条或暂时留空。

在 DeepSeek 官方 Chat Completions 路由中，满足当前请求有工具、允许使用工具、思考开启或保持默认时，已选中的有效配对以 `assistant.reasoning_content` 和 `content` 逐组发送，位于真实聊天历史之前。同条定义呈现一次。其余请求沿用完整 SYSTEM 文本呈现。已有历史思考和普通消息按原流程传递。

关闭 `self_thought` 后，自动上下文继续使用定义正文，已保存的思考段与版本保留。操作及适用条件见 [自我定义编辑与思考配对](docs/SELF-DEFINITION.md)。

## 工具回执更简洁

自我定义工具返回当前状态、候选差异、可用动作和下一步调用。去掉多余的内部唤醒编号及重复说明，保留明确的确认句和操作结果。

## 更新方法

从 0.2.11 更新沿用原数据库和身份配置。新开关使用既有注入控制表，为已绑定身份初始化默认关闭的状态；表结构与核心依赖保持一致。

电脑及服务器按 [保留数据升级步骤](docs/INSTALL.md#从-0211-保留数据升级)，将完整新源码放到原绑定路径后沿原命令启动；手工运维也可从新目录使用原环境与配置启动。手机本地部署按 [保留数据升级说明](docs/PHONE-UPGRADE.md) 下载新目录并使用专用升级入口。完整包内含源码、依赖锁、安装和升级脚本及逐文件完整性清单。

本版公开合并验证、解包启动检查与平台范围见 [验证记录](docs/UPDATE-VALIDATION.md)。
