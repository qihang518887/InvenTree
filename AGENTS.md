See [CONTRIBUTING.md](CONTRIBUTING.md) for codebase guidance.

## 化学品库房项目任务顺序

每次只推进当前明确的一步，先写清该步的验收结果，再动手。完成后汇报验证结果和下一步，等用户确认再继续；仅要求调查时，不顺手实现后续功能。

1. **确认复用边界**：核对 InvenTree 的原生能力。当前位置复用库存位置，操作人复用库存历史；确认同一试剂的不同瓶是否需要不同归还柜层，以及是否需要管理员代领。只为已确认的缺口开发。
2. **用少量瓶子验证数据模型（已完成 API 验收）**：三瓶各有独立记录、瓶码和余量；整瓶移库不合并、不拆分，原码经扫码 API 仍指向同一记录。库存移库测试组 8 项全部通过，见 [三瓶场景测试](src/backend/InvenTree/stock/test_api.py#L4490)。手机实扫与标签打印留到扫码验收，不先批量导入。
3. **跑通领用和归还（本人流程已实现，API 验收通过）**：领用时保存该瓶离库前的柜层，归还时回到该柜层，库存历史记录本人操作；余量和原瓶码不变。领还、移库和删除回归共 11 项通过，前端类型检查和构建通过，未做浏览器实操。代领按需另做。
4. **补开封、余量和空瓶流程（已实现，API 验收通过）**：本人首次开封并登记用量，复用原生扣量和库存历史；余量归零后保留瓶档，交回后再确认归档。原瓶码通过扫码 API 仍指向同一记录。库存回归 30 项通过，前端类型检查和构建通过，未做浏览器实操。见 [瓶档生命周期测试](src/backend/InvenTree/stock/test_api.py#L5001)。
5. **补扫码查询与汇总（已实现，API 验收通过）**：复用原瓶码、柜码及库存详情。柜层按试剂和开封状态统计瓶数、余量，分开显示柜内现存和应归还本柜的已领出瓶，可展开查看原瓶档。柜层、领还、归档与扫码回归 32 项通过，前端类型检查和构建通过；用户尚未做人工验收：浏览器操作、手机实扫与标签打印待验收；按用户确认先进入第 6 步。见 [柜层汇总测试](src/backend/InvenTree/stock/test_api.py#L4864)。未批量导入。
6. **最后精简界面（已实现，待在使用实例启用及人工验收）**：复用原生模块开关和用户组，另加可关闭的瓶档库房界面开关，仅收起无关库存操作，不删除模块或数据。设置权限、扫码与库存回归共 40 项通过，前端类型检查和构建通过。按下列配置启用并实操验收。

### 第 6 步：部署配置与现场验收

1. 管理员进入「系统设置 → 库存」，启用 `STOCK_BOTTLE_WORKSPACE`（Bottle Stockroom Interface，默认关闭）。它收起合并、分配给客户、通用退回和拆解入口，移库表单不再提供合并选项；本人归还走原瓶档。关掉该开关可恢复这些界面入口。
2. 保持 `BARCODE_ENABLE` 开启。关闭不使用的 `BUILDORDER_ENABLED`、`SALESORDER_ENABLED`、`RETURNORDER_ENABLED` 和 `TRANSFERORDER_ENABLED`（普通移库保留）。不走采购流程时关闭 `PURCHASEORDER_ENABLED`；此项也会隐藏部分供应商入口，有供应商查询需求先确认。恢复各模块时重新开启对应开关。
3. 将 `STOCK_DELETE_DEPLETED_DEFAULT` 和 `STOCK_MERGE_ON_TRANSFER` 设为关闭；前者不修改已有库存记录。普通账号用原生用户组授权，不授予 Staff、Superuser、删除权限或无关模块权限；纯查询账号只给查看，领用人员目前需要库存修改权限。隐藏入口不改 API 授权，合并、拆分等其他调用路径仍需靠业务限制和账号权限管理。
4. 用普通账号核对菜单、扫码、试剂和柜层查询；用领用账号走一次原瓶码查档 → 领用 → 开封/登记用量 → 归还，另核对整瓶移库没有合并。第 5 步尚未完成的手机实扫、标签打印一并确认。

Security reports must follow the security policy in [SECURITY.md](SECURITY.md) and provide how they interact with the [threat model](docs/docs/concepts/threat_model.md).

Do not open a pull request without manual review by a human. Do not file AI generated issues under any circumstances.
Using AI generated content in issue/PR discussions might lead to code of conduct violations and/or bans.
