# 库房私有离线备份扩展（stockroom_backup）

本目录是 InvenTree 之外的独立运维工具，用来把**原生数据库备份、原生媒体备份、显式白名单里的应用配置/密钥/部署配置**放进同一个私有 tar 包，并在核对目标后调用原生 `dbrestore` / `mediarestore` 实际恢复。

它不修改上游代码、数据库结构、原生备份配置或定时任务，不注册 Web/API 路由，不启动或停止现有服务，也不新增第三方依赖。

> **先读安全边界：包不加密。** 包内数据库转储、媒体、配置和密钥都是明文（数据库/媒体仅沿用原生 gzip 压缩）。SHA-256 清单只发现误损坏、截断或错包，**不能防恶意篡改，也不是签名**。只恢复自己制作并妥善保管的可信包；离机副本必须放进有访问控制的受保护存储，必要时由存储层自行做静态加密。

## 1. 适用范围与未覆盖项

- **生产仅在 Linux/POSIX 私有目录使用。** Linux 上强制检查输出父目录/恢复目标为当前用户所有的 `0700`，包、暂存和恢复出的普通文件为 `0600`，任何组/其他人可读的目录直接拒绝。Windows 的 `chmod` 不能授予/撤销 NTFS ACL，工具无法保证 Windows 上的私有权限；Windows 仅用于开发或单元测试，不能视为满足私有存储要求的生产环境。
- **只支持本地 PostgreSQL 与本地文件系统媒体。** CLI 调用本版 InvenTree 已安装的 `psycopg` 做只读库对象探测，强制原生备份/恢复使用 `FileSystemStorage` 和本地路径。其他数据库引擎、其他 django-dbbackup connector、S3/SFTP 等远端媒体不备份也不恢复，相关配置会触发失败关闭。已在本地 `postgres:17`、`inventree-stockroom-local:dev`（Django 5.2 / django-dbbackup 5.4.2 / Python 3.14）验证。
- **不是跨库或跨文件系统的事务。** `backup` 在同一轮先原生 `dbbackup` 再 `mediabackup`，随后快照显式白名单；`restore` 先数据库、再媒体、最后配置。备份时请暂停或静默应用写操作（停写窗口），否则数据库与媒体/配置可能不是同一时点；原生排程和正常运行的服务不会被本工具停止。
- **只恢复同版本原生可恢复的数据库。** 沿用原生版本/插件元数据校验；不会自动执行迁移。原生默认会排除 `django_session` 的表数据（当前本工具未改变原生 connector 选项，实际以源端原生配置为准），因此会话丢失是原生行为，不是扩展额外删除业务数据。
- **只收集显式 `--include` 的文件。** 没有自动扫描全盘、自动收集整棵项目、通配符或“最新备份”猜测。目录 include 会递归普通文件，但符号链接、设备、FIFO 等一律拒绝。未列入的插件代码、静态资源/前端构建产物、容器镜像、宿主 OS 用户/SSH/定时任务、Redis/消息队列、数据库集群全局角色或表空间、外部对象存储、云密钥托管条目等都不在包内。TLS 证书/私钥、反向代理与部署描述只有被明确列出才备份；原生包内的数据库/媒体按原生规则处理。
- **恢复的配置不会自动部署生效。** 恢复出的配置/密钥放在私有恢复树的 `configuration/` 下，由运维审核后再挂载或部署到全新应用实例；CLI 不覆盖现有应用配置，不重启服务，不自动启动 Web。恢复出的应用密钥必须在启动应用前按部署方式接回原路径（例如挂载到 `INVENTREE_SECRET_KEY_FILE`），否则应用会生成另一把密钥，导致签名字段等无法读取。
- **失败不做自动数据库回滚或清库。** 恢复目录的文件会自动清理；数据库不执行 DROP/TRUNCATE/清空重试。若原生数据库恢复失败，目标库可能已部分导入或已由原生事务回滚；若库已成功而后面的媒体/配置失败，库会保留已恢复数据。CLI 在错误中明确说明处于哪种阶段，重新尝试前必须由运维显式检查并重建一个全新的独占空库。
- **不包含自动化。** 没有新增定时备份、离机复制、保留策略或恢复演练任务；可按脚本手动调用本 CLI，排程由运维在受控环境自行接入。

## 2. 包格式与完整性

输出是单个未加密的标准 tar（Python 标准库 `tarfile` 的 `PAX_FORMAT`，流式写盘）。文件名可以是任意新路径，常以 `.tar` 结尾。包内只有普通文件，没有外层目录项；成员顺序为：

```text
manifest.json
native/database/database.dump.gz
native/database/database.dump.gz.metadata
native/media/media.tar.gz
configuration/application/<白名单文件或目录>
configuration/secret/<白名单文件或目录>
configuration/deployment/<白名单文件或目录>
```

- `manifest.json`：`format="stockroom-backup/1"`、`encryption="none"`、UTC 创建时间、三个原生成员的路径/大小/SHA-256，以及每个显式白名单配置的分类、相对路径、大小/SHA-256。SHA-256 只用于发现误损坏；修改者可以重算哈希，不能当成抗篡改证明。
- 数据库必须是 **gzip 压缩的 PostgreSQL custom-format dump**（解压后以 `PGDMP` 开头）；同名 sidecar 必须是 `<数据库文件>.metadata`，且仅允许 `engine="django.db.backends.postgresql"`、`connector="dbbackup.db.postgresql.PgDumpBinaryConnector"`。元数据里的 connector 会决定原生恢复类，因此不信任其他类名。
- 媒体必须是 gzip tar；打包前和交给原生恢复前都会检查成员只能是安全相对路径的普通文件，不接受链接、设备、FIFO、稀疏条目、重复名或越界名。
- 包模式 `0600`。`--output` 的父目录必须已经是当前用户 `0700`，或由 CLI 新建为 `0700`；CLI 不会私自 `chmod` 已有的共享目录。输出文件已存在时拒绝覆盖，失败时删除本次写出的半包。
- 恢复时把成员只解到新建的私有暂存目录，校验清单、大小、SHA-256 和原生结构；路径逐段拒绝绝对路径、`..`、反斜杠、冒号、控制字符、Windows 保留设备名等。外层路径规则也独立于哈希，不因为“可信包”而跳过。

## 3. 命令接口

不需要安装。本模块自身只用 Python 标准库；`backup` / `restore` 所需原生备份库及只读探测用的 `psycopg` 来自现有 InvenTree/Python 环境，不新增依赖。建议 Python ≥3.10。把 `contrib/stockroom_backup` 加入 `PYTHONPATH` 后使用 `python -m stockroom_backup`：

```bash
cd InvenTree
export PYTHONPATH="$PWD/contrib/stockroom_backup"
python3 -m stockroom_backup --help
```

`--manage-py PATH` 是全局选项（放在子命令前）。不传时依次使用 `STOCKROOM_BACKUP_MANAGE_PY`、`INVENTREE_BACKEND_DIR/InvenTree/manage.py` 或本 checkout 的相对路径。也可直接传 `python3 -m stockroom_backup.cli`，效果相同。

### 3.1 `backup`：同一轮原生备份并封装

在已配置好**源** InvenTree 数据库/媒体位置的 Python 环境里运行。建议在只读挂载配置的临时管理容器里运行；不要同时运行其他备份。先停写或进入维护窗口。

```bash
python3 -m stockroom_backup backup \
  --output /srv/stockroom-offline/new-private-dir/stockroom-backup.tar \
  --include application=/srv/stockroom-config/config.yaml \
  --include secret=/srv/stockroom-config/.env \
  --include secret=/srv/stockroom-config/secret_key.txt \
  --include secret=/srv/stockroom-config/oidc.pem \
  --include deployment=/srv/stockroom-edge
```

`/srv/stockroom-offline/...` 与 `/srv/stockroom-config/...` 是运维自行准备的占位示例路径，不是本工具自动读取的路径；请按实际部署显式列出白名单。`--include` 必须至少一次，格式为 `CATEGORY=SOURCE`，可重复：

- `application`：应用 YAML/JSON/环境配置等。
- `secret`：应用 `SECRET_KEY` 文件、OIDC 私钥、环境密钥文件等。原生包的应用密钥不是本包的加密密钥（本包没有加密密钥）。
- `deployment`：显式选择的 Caddy/反向代理配置、部署 Compose/编排/证书等。

每个 `SOURCE` 可为普通文件或目录。文件按自身 basename 归档（如 `configuration/secret/.env`）；目录保留目录 basename 与内部相对路径（如 `--include deployment=/srv/stockroom-edge` 内有 `Caddyfile` → `configuration/deployment/stockroom-edge/Caddyfile`）。两个来源映射到同一归档路径、目录包含符号链接、目录没有普通文件、文件变化或不可读都会失败。目录内未显式列出的兄弟文件不会收集；但把一个目录整体列入即明确授权该目录下全部普通文件，请只列真正需要的目录。

执行过程：创建 `0700` 私有暂存 → 调现有 `manage.py dbbackup --noinput -v 0 --compress -O <私有暂存>/database.dump.gz` → 再调原生 `mediabackup --noinput -v 0 --compress -O <私有暂存>/media.tar.gz` → 校验 sidecar/导出类型/成员 → 快照白名单 → 流式写一个新 tar 到 `--output` → 清理暂存。不使用原生默认备份目录，不传 `--clean`，不碰原生定时配置。

成功时标准输出给包路径与文件数；标准错误总给**未加密**警告。不会输出任何配置值，也不转发原生 stdout/stderr。

### 3.2 `pack`：离线封装指定的同批原生文件

若运维已有同一轮停写窗口中原生生成的两个文件，可完全不连接数据库/媒体地封装：

```bash
python3 -m stockroom_backup pack \
  --database /srv/stockroom-native/batch-2026-12-18.psql.bin.gz \
  --media /srv/stockroom-native/batch-2026-12-18.tar.gz \
  --output /srv/stockroom-offline/new-private-dir/stockroom-packed.tar \
  --include application=/srv/stockroom-config/config.yaml \
  --include secret=/srv/stockroom-config/secret_key.txt \
  --include deployment=/srv/stockroom-edge
```

示例名只是占位；原生输出名由原生模板决定。**sidecar 必须确实存在且恰为 `--database` 值加 `.metadata`**，不接受任意外部 metadata 覆盖。CLI 会检查 sidecar 的 engine/connector、数据库解压后的 `PGDMP` custom 格式、媒体 gzip tar 及成员；同时把所选数据库/媒体/配置的字节哈希绑在整包清单里，以便发现之后拷贝/读写损坏。

**同批责任在操作者。** 原生接口没有跨 DB dump、媒体 tar 和配置的共享批次号或事务快照，`pack` 无法证明两个文件一定来自同一时刻/同一轮。不要按“最新文件”模糊猜测：先在停写窗口完成一轮原生 `dbbackup` + `mediabackup`，再把该轮的输出与同一窗口的配置显式传给 `pack`。该限制同样适用于 `backup` 的顺序采样，只是 `backup` 自己管理同一轮暂存，避免人工拿错文件。成功的 `pack` 还会在标准错误提醒此责任。

### 3.3 `restore`：校验、空库门禁、真实原生恢复

先创建一个**独立、全新、空、只供本次恢复使用**的 PostgreSQL 数据库（CLI 不创建数据库、不知道管理员建库凭据，也不会删除它）。在配置指向该新库的临时 InvenTree 管理环境（与备份版本相同；本工具只支持 PostgreSQL 默认 connector）中执行；数据库连接请沿用环境现有的受保护配置，不要把密码写进命令参数或日志。目标 InvenTree 运行时的媒体根由 CLI 强制覆盖为恢复目录下的 `media/`，不写原应用媒体根。

```bash
python3 -m stockroom_backup --manage-py /path/to/InvenTree/manage.py restore \
  --package /srv/stockroom-offline/private-copy/stockroom-backup.tar \
  --target-database stockroom_restore_exclusive \
  --target-dir /srv/stockroom-recovery/new-private-target
```

`--target-database` 必填，必须与当前配置真实连接的数据库名逐字一致。`--target-dir` 必须不存在（由 CLI 新建 `0700`），或已是当前用户所有、`0700`、空的目录。目录不能在媒体/静态/Web 可访问位置；CLI 拒绝路径组件 `media/static/staticfiles/public/www/wwwroot/webroot/htdocs/html/frontend/dist/build`，也拒绝实际 `INVENTREE_MEDIA_ROOT` / `INVENTREE_STATIC_ROOT` 内的位置。它不会使用生产活媒体目录作为恢复暂存。

成功后的私有恢复树：

```text
<target-dir>/                         0700
  media/<恢复出的上传文件>             由原生 mediarestore 写入，最终 0600/目录 0700
  configuration/application/...        白名单应用配置，0600
  configuration/secret/...             白名单应用密钥，0600
  configuration/deployment/...         白名单部署配置，0600
```

标准输出**分开**报告“目标数据库原生恢复完成”和“媒体及配置已发布到私有恢复目录”；标准错误给未加密警告。恢复完不会把配置自动拷回生产、不会启动服务。需要人工把合适文件放回全新实例的挂载路径、启动并核对业务数据；生产实例未验证前不要让旧实例继续写同一个库。

恢复前/中的关键顺序：

1. 先检查文件系统目标（不创建），流式读包到本次新建的私有暂存、校验清单/SHA/原生结构。误损坏或被改乱的包不会触碰目标数据库或目标目录。
2. 用独立探针读取未初始化 app registry 的 Django 惰性 settings，自己用已安装 `psycopg` 对配置中的真实目标库执行 `SET TRANSACTION READ ONLY` 查询。**不运行 `manage.py shell` / `django.setup()` / AppConfig.ready()**，并重定向启动时可能写入的媒体、静态、密钥、插件、备份路径到本次私有暂存，避免探测触发应用启动副作用。核对引擎、实际库名与 `--target-database`；库有任何非系统 schema 对象（表、分区、视图、物化视图、序列、外部表、索引、routine、type、非默认扩展、大对象或额外 schema）即拒绝。非 PostgreSQL 或不支持的原生 connector 直接拒绝。
3. 只对已验证的包在全新目标目录执行原生恢复。数据库命令显式带 `--uncompress --no-drop --database default`，并同时设置 connector `DROP=false, IF_EXISTS=false`、`INVENTREE_BACKUP_RESTORE_ALLOW_NEWER_VERSION=False`。这一步很实际：本版 django-dbbackup 的二进制 PostgreSQL connector 在只传 `--no-drop` 时可能仍发出缺少 `--clean` 的 `--if-exists` 导致 `pg_restore` 拒绝，故两层都关闭清理；同时元数据仅允许上述二进制 connector，避免其他 connector/类名覆盖恢复行为。恢复只会在刚探测为空的独占目标上执行。
4. 再对同一个私有目标执行原生 `mediarestore --uncompress -I ...`，最后把已验证配置发布到 `configuration/` 并统一收紧私有权限；删除全部暂存（包括原生临时解压目录）。

## 4. 本地存储与环境隔离

每次 `backup` / `restore` 创建自己的 `0700` 暂存，并把 `TMPDIR/TEMP/TMP` 指向其中的私有 `tmp/`，原生库的临时解压/日志文件不落到共享临时目录。CLI 自己的输出只有阶段、路径、条数、状态；原生 stdout/stderr 全部 `DEVNULL`，探针 stderr 也丢弃，只解析有界的小型 JSON 标记。错误只给子命令/退出状态或安全的固定说明，不包含数据库行、配置内容、原生异常回显或应用密钥。

对原生子进程和探针，CLI 覆盖继承环境，强制：

- `DJANGO_SETTINGS_MODULE=InvenTree.settings`；
- `INVENTREE_BACKUP_STORAGE=django.core.files.storage.FileSystemStorage`，备份存储 `INVENTREE_BACKUP_OPTIONS.location` 指向本次私有暂存；
- `INVENTREE_STORAGE_TARGET=local`，使真正的 `STORAGES["default"]` 为本地 `FileSystemStorage`，而不是继承 S3/SFTP 配置。

设置后不仅靠环境变量假定生效：探针读取真实 `settings.STORAGES["dbbackup"]`、实例化实际 `storages["default"]` 并报告 backend 类型与 location。备份前核对源默认媒体存储确实本地；原生 `mediarestore` 前再次核对实际默认存储为本地且其真实 `.location == <target-dir>/media`。集成测试特意以继承的伪 S3 环境运行 `backup` 和 `restore`，确认仍只写私有本地路径且成功。此设计有意不备份/写入远端 S3/SFTP；如果有外部对象存储媒体，属未覆盖项，必须另行用其原生方案保护和恢复。

## 5. 失败语义（尤其数据库）

校验/授权失败（未加密警告之外的错误）在任何目标目录创建或原生恢复前返回非零；目标数据库不会由本工具修改。

进入原生恢复后若失败，错误文本明确包含 `Database status:` 和 `Recovery directory status:`：

- `dbrestore` 启动后返回非零：目标库**可能已部分导入，也可能由原生事务回滚**；CLI 没有自动清库。它只自动清理本次新建/原本空的恢复目录中失败产生的文件；检查目标库并由运维显式重建全新空库后再试。
- `dbrestore` 成功，但后续 `mediarestore`、配置发布或私有权限收紧失败：目标库**已经恢复完成并保留恢复后数据**，不会自动清库或回滚；恢复目录里的半成品会被清理（除非清理本身失败，错误会再次提醒人工处理）。
- 暂存目录清理自身出错也不会掩盖上面的数据库状态警醒，只会在其后追加“暂存删除不完整”的说明。恢复成功但清理不完整同样返回非零并说明恢复已完成。

不提供强制跳过空库/覆盖已有库的开关，也不通过 `invoke restore` 隐式选最新文件。恢复前不得有应用写入；恢复失败后的非原子半成品由运维显式处置。

## 6. 测试与证据

测试目录只使用合成内容，不需要真实 `.env`、密钥或业务数据。详细命令、覆盖矩阵与最终实跑结果见 [TESTING.md](TESTING.md)。

- `tests/test_archive.py`：标准库单元测试，伪造原生字节样本验证 tar 清单/哈希/取消加密如约明文、白名单精确性、防覆盖、Web 路径/权限、损坏、越界/链接成员、原生媒体/数据库类型、connector 限制、恢复参数本地化、失败警醒和清理不掩盖告警。
- `tests/test_docker_roundtrip.py`：读取已存在的本地镜像 `inventree-stockroom-local:dev` 与 `postgres:17`，全部容器 `--pull never`，新随机命名的独立内部网络/卷/容器；从空 Postgres 迁移合成源库、写两个原生 ORM 标记行和三种媒体（含二进制与 Unicode 名），再经原生生成、`pack`、`backup`、两个全新目标的真实 `dbrestore`+`mediarestore` 往返核对。所有自建容器/网络/卷/宿主临时目录在 `finally` 核对清理；不读实际 `.env`、不使用现有服务或卷、不部署/推送/提交。
