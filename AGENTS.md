See [CONTRIBUTING.md](CONTRIBUTING.md) for codebase guidance.

## 化学品库房项目规划（2026-12-02 重写）

本节是唯一现行口径，取代此前的六步记录、2026-12-01 差异审计和 P0–P2 交付顺序；旧文本可从 git 历史查看，不再作为验收依据。

### 工作方式

- 每次只推进一步：先写清该步的验收结果，再动手；完成后汇报验证结果和下一步，等用户确认再继续。仅要求调查时，不顺手实现后续功能。
- 原生优先，上游业务代码尽量不动；能用配置、物料参数、位置树、用户组解决的，不写代码。
- 需求冲突时的优先级：用户最新指示 > 本节 > [原始对话归档](<资料/InvenTree_化学品库房管理系统方案(Codex对话归档).原始备份_2026-11-18.md>)（本地忽略，重点是 1888–2080、2179–2403、2407–2690 行）。归档中“非序列化库存、数量表示克或毫升、登记用量”的建议已被用户否决。
- 先自动化测试，用户明确要求时再安排人工测试。

### 首版数据口径

- **规格即物料**：一个包装规格一个 `Part`，`IPN` 是规格编号，例如 `h2o_100`、`h2o_500`；包装容量写成该物料的原生参数（如 `Package volume = 500 mL`），不做成可编辑的库存数量。
- **一瓶一档**：每个实物瓶是一条原生序列号 `StockItem`，数量恒为 1；瓶码复用原生库存条码。
- **三态**：未开封 → 已开封 → 已用尽，由当前领用人自己标记。用尽与归还分开：空瓶交回后再归档，归档保留记录和原码。
- **不做余量**：首版不登记、不显示、不汇总克或毫升；所有统计只数瓶。
- **位置**：`StockLocation` 位置树（库房 → 柜 → 层）；领用时保存离库柜层，归还回到该柜层。
- **首版不做**：称重、天平、扫码枪、智能柜、每层贴码强校验、处置审批、采购和生产流程。

### 已完成（自动化验证，已提交 `0ea00032e`）

基线为 fork 提交 `0ea00032e`（上游 `846a027d7`），已推送 fork `master`。

- 原生序列号瓶档成立：整瓶移库不换记录，合并返回 400，原码可查到瓶和规格参数。见[三瓶测试](src/backend/InvenTree/stock/test_api.py#L4490)，该测试在未改动的上游代码上同样通过。
- 领用和归还：`checkout/`、`checkin/`，只接受序列号瓶，历史记录操作人。见[领还测试](src/backend/InvenTree/stock/test_api.py#L4851)。
- 三态和归档：`bottle/` 的 `open`、`exhaust`、`archive`；用尽不改数量和原码，交回的空瓶不计入可领用库存。见[三态测试](src/backend/InvenTree/stock/test_api.py#L5048)。
- 柜层汇总：`bottle-summary/` 按规格、三态、是否领出数瓶，可展开到瓶。见[柜层测试](src/backend/InvenTree/stock/test_api.py#L4918)。
- 界面开关 `STOCK_BOTTLE_WORKSPACE`（默认关）：收起合并、分配给客户、通用退回、拆解；移库不合并，序列号瓶只能整瓶移；隐藏数量和可用量。
- 已撤回毫升用量流程（`use` 操作、用量表单、余量汇总、自定义防拆防并），相关逻辑回到上游实现。
- 已删除旧非序列号瓶档的兼容分支：`checkin/` 不再把「已开封且数量为 0」当成空瓶交回，`archive` 只处理序列号瓶；`BOTTLE_USED` 事件码一并删除。
- 迁移 `0133`–`0135` 只加可空字段，不改历史数据。
- 瓶页直接显示规格：库存详情面板复用原生 `useParameterDetailsGrid`，序列号瓶在详情页直接列出物料参数（包装容量等），名称、IPN、三态、柜层、领用人本就在面板中，不需要点进物料页。非瓶记录不显示参数表。
- 归档入口只对序列号瓶显示，非序列号旧记录调用 `archive` 返回 400。见[非序列号归档测试](src/backend/InvenTree/stock/test_api.py#L5131)。
- 验证：库存 API、全局设置、内置扫码共 169 项通过；迁移一致性检查、前端 TypeScript 检查、Lingui 编译和 Vite 构建通过。

### 接下来的步骤

1. ~~删除旧瓶档兼容代码并提交~~ **已完成**：`checkin/` 不再把「已开封且数量为 0」的非序列号记录当成空瓶交回，`archive` 只处理序列号瓶，旧兼容测试已删除；168 项测试、迁移检查、前端检查与构建通过，提交 `0ea00032e` 已推送 fork `master`。
2. ~~瓶页直接显示规格~~ **已完成**：库存详情面板复用原生 `useParameterDetailsGrid`，序列号瓶在详情页直接列出物料参数（包装容量等），名称、IPN、三态、柜层、领用人本就在面板里；非瓶记录不显示参数表。顺带修掉归档入口对非序列号记录仍显示按钮的问题，并补了非序列号归档返回 400 的测试。
3. **同类库存口径**。归档要求扫瓶码能看到“同类药品”未开封几瓶、已开封几瓶，范围是全库，且同物质同等级的不同包装算同类。验收：`h2o_100` 和 `h2o_500` 在瓶页合并显示全库未开封瓶数和已开封瓶数，同时保留按规格的分项；柜页能按层筛选，并区分本柜在库和全库。先验证原生模板物料与变体（`h2o` 为模板，两个规格为变体）能否承担这个口径。
4. **试剂主档和柜层样本配置**。验收：在测试库用原生功能建好参数模板（CAS、等级、纯度或浓度、包装容量、品牌货号、储存要求）、SDS 附件、批号和有效期、库房 → 柜 → 层位置树、规格编号和瓶序列号的命名规则，并形成可照做的配置清单。同时用测试核对代领、固定归还位置、归档专人三项的原生能力，支持的写进配置清单，不支持的标记为不做。
5. **部署到学校服务器**。验收：稳定的 HTTPS 地址，校园网手机可访问；数据库和媒体目录持久化；迁移 `0133`–`0135` 已应用；备份后能恢复；按下文“实例配置”设置完毕；每人一个账号。
6. **标签**。验收：瓶签含二维码、试剂名称和可读瓶号，手机系统相机扫码直接打开该瓶页面（未登录时登录后回到该页）；柜签同理打开柜页。默认模板 `stockitem_qr.html` 编码的是站内数据，需要改用带部署地址的链接，因此排在部署之后。
7. **两柜三瓶现场验收**。验收：真实瓶子走完入库 → 打印贴标 → 扫码领用 → 开封 → 用尽 → 归还空瓶 → 归档，查询账号、领用账号、库房维护账号各走一遍；300 dpi 热转印加预切背胶标签在玻璃瓶和塑料瓶上试贴、试扫，不覆盖原瓶标识。
8. **存量导入**。验收：现场验收通过后，把几百到上千瓶分批建档并打印；导入前备份，导入后抽样核对瓶码、柜层和入库人。

### 用户已决定的事项（2026-12-02）

- **删除旧非序列号瓶档的兼容代码**：系统尚未部署，没有正式旧数据。归入第 1 步。
- 下列三项按同一条规则处理：**原生代码支持就做，不支持就不做**，不为它们新增业务代码。在第 4 步用测试核对原生能力，结果写回本节。
  - 管理员代领，并分开记录经办人和领用人。
  - 固定归还位置（现在用的是领用时的柜层快照）。
  - 归档限定专人（现在有库存修改权限即可归档）。

### 实例配置

- 启用 `STOCK_BOTTLE_WORKSPACE` 和 `BARCODE_ENABLE`。
- 关闭 `BUILDORDER_ENABLED`、`SALESORDER_ENABLED`、`RETURNORDER_ENABLED`、`TRANSFERORDER_ENABLED`；不走采购流程时关闭 `PURCHASEORDER_ENABLED`。
- 关闭 `STOCK_DELETE_DEPLETED_DEFAULT` 和 `STOCK_MERGE_ON_TRANSFER`。
- 规格物料设为可追踪（`trackable`），入库时填写序列号。
- 账号用原生用户组：查询账号只给库存查看，领用账号给库存修改；普通账号不给 Staff、Superuser 和删除权限。
- 化学品柜层内只放试剂瓶，不混放其他带序列号的库存。

### 测试环境

- 后端：`.venv\Scripts\python.exe src/backend/InvenTree/manage.py test stock.test_api common.tests.GlobalSettingsApiTest plugin.builtin.barcodes.test_inventree_barcode --noinput`，使用 `.venv\inventree-test` 下的 sqlite 配置，并设置 `INVENTREE_DEBUG=True`。
- 前端：在 `src/frontend` 运行 `tsc --noEmit`、Lingui 编译和 Vite 构建。

Security reports must follow the security policy in [SECURITY.md](SECURITY.md) and provide how they interact with the [threat model](docs/docs/concepts/threat_model.md).

Do not open a pull request without manual review by a human. Do not file AI generated issues under any circumstances.
Using AI generated content in issue/PR discussions might lead to code of conduct violations and/or bans.
