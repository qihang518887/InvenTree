# 试剂库房首次部署

库房实例在 web、后台 worker 和管理命令的相同配置文件中设置 `stockroom: true`，或在这些进程的部署环境中设置 `INVENTREE_STOCKROOM=True`。库房默认语言是简体中文（`zh-hans`）；如原配置已指定其他语言，显式设置 `INVENTREE_LANGUAGE=zh-hans`。重启服务后生效。保留每位用户原有的语言偏好。无需配置 SMTP；登录使用用户名和密码。

**全新正式实例**：在开放 web 服务前，以部署账号依次执行：

```sh
python manage.py migrate --noinput
python manage.py initstockroom --username stockroom-manager --native-admin
```

第二条命令是库房首次部署步骤，而不是上游通用升级步骤。交互终端会隐藏输入初始密码，并要求再次确认；自动部署可仅向这一条命令注入机密环境变量 `INVENTREE_STOCKROOM_INITIAL_PASSWORD`，不要把密码放在命令行、仓库或日志中。未提供机密的非交互部署会退出，不会生成公共密码。不要设置上游自动创建超级管理员的部署凭据。以后启动不需要这个机密，不重复初始化。已有通用实例不要套用首次部署命令；旧账号、历史和已有设置无需迁移。

**原生模块**：库房模式只增加单瓶能力，不关闭原生模块。已运行旧版初始化命令的实例不会自动改写原设置。需要恢复菜单时，由系统管理员在系统设置中核对 `BUILDORDER_ENABLED`、`PURCHASEORDER_ENABLED`、`SALESORDER_ENABLED`、`RETURNORDER_ENABLED`、`TRANSFERORDER_ENABLED`，并核对用户的显示偏好和角色权限。按需检查 `STOCK_MERGE_ON_TRANSFER`、`STOCK_DELETE_DEPLETED_DEFAULT` 和 `LOGIN_ENABLE_PWD_FORGOT`，邮件功能需配置可用的邮件服务。不要重跑初始化命令或给普通成员授予管理员权限。

**本地验收实例**：从仓库根目录运行 `start-stockroom-test.ps1`；脚本自动启用库房模式，并且只在首次创建独立样本副本时执行同一初始化命令。已有副本常规启动不会改写设置。

**原生用户和用户组（推荐）**：首次使用 `--native-admin` 创建老师的个人 Staff 账号，不授予 Superuser。老师的任免权来自账号直接持有的 `auth.manage_stockroom_members`，不随共享用户组转移。已有实例不会自动提权；切换时由部署负责人核实原先持有该直接权限的负责人，显式授予 Staff 和具有 admin 查看、新增、修改权限的组。不要把这些权限给普通成员。

老师在管理中心通过「用户」用用户名和初始密码开户，邮箱和姓名可选。在「用户组」配置业务权限；给大师兄分配包含 admin 查看、新增、修改的组并在用户详情打开管理员标志，撤销时关闭该标志并调整组。两人均能重置普通组员密码，重置后旧个人 API Token 作废；离组用停用，不删除。小程序不提供自助注册；如需同时禁止 Web 自助注册，核对并关闭全局 `LOGIN_ENABLE_REG`。

**旧版受限管理模式（首次初始化不带 `--native-admin`）**：交付账号不是 Staff 或超级用户。登录后在个人设置的安全页管理库房成员：选择新增或选择已有的受管成员，设置查询、领用或维护岗位；为新成员设置独立初始密码。编辑已有成员时留空密码即保留原密码，填写新密码则直接重设，无需邮箱。此入口不能修改系统管理员、历史账号或权限组。不要通过管理中心给受管成员叠加其他角色；需要已有的身份或权限管理时，由部署方另行处理。
