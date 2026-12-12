See [CONTRIBUTING.md](CONTRIBUTING.md) for codebase guidance.

## 化学品库房开发指引

保留 InvenTree 原生后端和电脑端。微信小程序在 `../chemical-stockroom-weapp`，两端共用本地 Docker 的 Django REST API、PostgreSQL 和 Worker。先做本地联合验收，暂不拆 ORM、不迁云。客户端使用个人身份，不直连数据库。

- 改功能前按需查[库房业务规则](资料/库房业务规则.md)：角色权限、规格与单瓶、扫码、领还、效期、统计、迁移依据。两端共用这一份，业务决定记在对应章节；保留变更依据，过时方案标为历史，不当现行要求。
- [待办清单](CLAUDE.md)只列未关闭问题，区分待验证和待决策。用户最新决定优先，不从旧对话推断新需求。

### 模块化与上游兼容（仅限本项目的库房定制）

> 模块化的目的不是让文件越来越多，而是让后续修改越来越简单、越来越少地影响上游。

先用 `git log`、`git blame` 和相对上游基线的 `git diff` 核对具体代码与引入原因。改过文件不等于拥有整个文件；未提交代码只整理本次明确授权的定制。

**开发优先级：按顺序核对当前版本，前一项能完整满足要求就不往下走。**

| 优先级 | 实现方式 | 上游冲突风险 |
| --- | --- | --- |
| 第一优先 | 原生配置、已有 API、已有模型 | 极低 |
| 第二优先 | InvenTree 原生插件及扩展机制 | 较低 |
| 第三优先 | 独立业务模块，原生代码保留少量接入点 | 较低 |
| 最后考虑 | 直接修改上游核心业务代码 | 较高 |

**按代码归属决定改动范围：**

| 代码归属 | 修复原则 |
| --- | --- |
| 官方原生功能存在 Bug | 遵循官方原有结构、调用路径和测试惯例，最小修改，不抽成库房插件或包装层 |
| 我们新增的库房功能存在 Bug | 修复时酌情模块化 |
| 官方与我们混合修改的代码 | 只整理我们引入的定制部分 |
| 新增的库房定制需求 | 原生能力优先，再考虑插件或独立模块 |
| 无法确定代码归属 | 只修问题，不进行模块化重构 |

### 实施与验证

- 先找当前版本的原实现、调用路径和测试。保留原生功能、数据关系、标识、状态含义和历史，不因小程序不用就删后端或 Web 功能。必须重写时先说明限制、证据和最小范围。
- 只做确认的步骤。先复现再修复，只整理本次触及且能减少冲突的定制，不为简单配置或单行修复搭框架。不得复制上游实现或另建平行账本。
- 保持权限、行锁、事务回滚和审计一致。插件无法保证时，在原事务中调用独立模块；首次开封和效期调整不能拆成提交后事件。
- 只用隔离样本，先跑已有回归，定制测试与原生测试尽量分开。对照权限、状态、库存、历史和失败回滚，说明行为差异。改核心文件须交代扩展点为何不够、保留的接入点及升级复测项。
- 未经确认不安装或升级依赖、不更改实际数据、不购买或开通资源、不上传真实数据、不部署、不推送。调试前核对实际连接的数据库。

Security reports must follow the security policy in [SECURITY.md](SECURITY.md) and provide how they interact with the [threat model](docs/docs/concepts/threat_model.md).

Do not open a pull request without manual review by a human. Do not file AI generated issues under any circumstances.
Using AI generated content in issue/PR discussions might lead to code of conduct violations and/or bans.
