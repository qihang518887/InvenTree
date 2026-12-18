# 测试与实测记录（仅合成数据）

以下命令从 `InvenTree` 的上一级工作目录执行。实现只位于 `contrib/stockroom_backup`；没有修改上游、现有 `.env`/真实密钥/业务数据或生产定时配置。

## 1. 操作者可直接复跑的命令

Windows 本机（已有 Python 3.13，`-B` 不写字节码）：

```powershell
$env:PYTHONDONTWRITEBYTECODE = '1'
py -3.13 -B -m unittest discover -s InvenTree/contrib/stockroom_backup/tests -p 'test_archive.py' -v
```

最近一次结果：**15 项单元测试，14 项通过，1 项按平台跳过**。跳过的是 `test_existing_loose_parent_is_not_chmodded_or_used`：Windows 的模拟模式位不代表 ACL，因此 POSIX `0700` 强制检查放在 Linux 容器实测，不在 Windows 上伪造通过。其余 14 项覆盖：

- `pack` 白名单精确归档、未列出兄弟文件排除、manifest 类型/顺序/SHA-256、取消加密后的明文事实、输出父目录 `0700`/文件及成员 `0600`（POSIX 断言在 Linux 集成中完成）；
- 不覆盖已有包；至少一个显式 include；文件系统或 `INVENTREE_MEDIA_ROOT` Web/静态路径拒绝；目录模式过宽拒绝且不偷偷 `chmod`；
- 白名单载荷单字节误损坏 → SHA 不匹配，目标目录未创建；
- 外层 tar `../` 成员、符号链接成员、绝对/反斜杠/冒号/保留设备名、manifest 内越界配置路径拒绝；
- 原生媒体 tar 越界/链接拒绝；原生数据库非 gzip(PGDMP) 拒绝；metadata 其他 engine/connector 拒绝；
- 原生恢复调用含 `--no-drop --uncompress --database default`，子进程 `stdout/stderr/stdin` 均不捕获原生输出；环境强制本地备份存储、本地默认存储、受保护 connector 布尔选项、禁止静默放行更新版本；
- `dbrestore` 失败、后续媒体失败两种告警：分别明确“库可能部分导入/可能回滚、未清库”和“库已完成恢复、未清库/回滚”；暂存清理再失败也不掩盖数据库状态；
- 文件系统目标非空/错误 Web 路径拒绝且已有哨兵未改变；既有校验失败时目标未创建。

说明：失败语义用 `unittest.mock` 在进入原生恢复边界注入错误验证文案与顺序；本工具没有实现数据库回滚/清库代码。没有做真实断电或强制杀死 `pg_restore` 的半恢复演练，属剩余验证空白，不应宣称已实测断电恢复。

真实 Docker 往返（需要本机已有镜像；测试自身不拉取、不构建、不安装）：

```powershell
$env:PYTHONDONTWRITEBYTECODE = '1'
py -3.13 -B InvenTree/contrib/stockroom_backup/tests/test_docker_roundtrip.py
```

最近一次最终清理掉调试开关后的实跑输出：

```text
DOCKER ROUNDTRIP OK: 17 verified stages
```

## 2. 隔离测试做了什么

`test_docker_roundtrip.py` 只使用标准库宿主脚本 + Docker CLI：

1. 每次生成随机 `srb-it-<token>-` 前缀和测试标签；`docker network create --internal` 建一个独立内部 bridge 网络；用 `docker volume create` 建 6 个带标签的独立命名卷（源/目标 Postgres 数据、源/目标应用运行时、artifacts、restored）。测试前仅核对本地两个镜像存在，所有 `docker run` 都 `--pull never`，不映射宿主端口。
2. 源 Postgres 是全新的 `postgres:17` 卷，仅内网可达；目标 Postgres 是另一个全新的独立数据卷，仅由测试创建空数据库/合成占用库。没有连接任何既有容器/卷/网络，没有读取实际 `.env` 或真实密钥。
3. 源应用使用本地 `inventree-stockroom-local:dev` 镜像，宿主 `src/backend` 只读挂载、本扩展只读挂载；数据、artifacts、restored 均只挂本次新建的命名卷。数据库密码是随机合成串，运行期只存在内存/子进程合成环境；`INVENTREE_SECRET_KEY_FILE` 在全新合成运行时里生成的一次性应用密钥被纳入白名单并验证恢复，不是真实生产密钥。
4. 在隔离源库执行真实原生 `migrate --noinput`，用原生 Django ORM 创建合成 `auth.Group` 与 `part.PartCategory` 标记行；向源媒体根写入三个合成文件：文本、256 字节循环二进制带空格文件名、随机二进制 Unicode 文件名。原生工具和 CLI 均只接触这些合成数据。
5. 先直接运行上游原生 `manage.py dbbackup --noinput -v 0 --compress -O ...` 与 `mediabackup ...` 得到独立原生批次；随后 `python -m stockroom_backup pack --database ... --media ... --include ...` 明确封装该批（自动识别同名 `.metadata` sidecar）。另运行本工具 `backup` 由它自己完成同一轮原生两次命令和封装。白名单包含合成应用 YAML、`.env`、OIDC 密钥样本、运行时生成的应用密钥、部署目录（Caddyfile + 嵌套 override）；故意放一个未列出的兄弟文件验证未被打包。
6. 用 `docker cp` 取回两个合成包到宿主私有临时目录，用独立 tarfile 重新读取 manifest、成员模式/集合/哈希和原始明文字节；确认无加密、无额外依赖、未列文件不在包内。断言 CLI stdout/stderr 未出现合成密钥 canary；原生命令输出不转发（stdout/stderr 为 DEVNULL），探针只解析有界 JSON，不把原生日志写回终端。

## 3. 实测结果矩阵

最终实跑经 17 个 PASS 阶段，全部在临时容器清理之前/之后按下列事实断言：

| 项目 | 实测结果 |
| --- | --- |
| 原生同批证据 | 真实上游输出的非空 DB gzip(PGDMP)、配套同名 `.metadata`、gzip 媒体 tar 均被识别；metadata 的 engine/connector 符合白名单限制。 |
| `pack` 与 `backup` | 两条入口均成功产出单个未加密 tar；`backup` 在直接启动的子应用环境中真实调用原生 dbbackup→mediabackup。运行期继承伪 S3 环境（`INVENTREE_STORAGE_TARGET=s3`、假 S3 endpoint/凭据、远端 dbbackup backend/options）时仍成功，证明子进程被强制回私有本地存储，未尝试远端写入。 |
| 私有权限/清理 | Linux 容器 `stat` 实测 artifacts 父目录 `0700`，两包 `0600`，tar 成员 `0600`；私有暂存清理完成。恢复后遍历实测目标根/全部目录 `0700`、全部文件 `0600`、无链接或特殊文件。 |
| 误损坏 | 在 `backup` 包副本中翻转白名单 `.env` 载荷一个字节；CLI 返回非零 `checksum mismatch`，目标目录未创建，真实目标库仍是 0 表。 |
| 外层 tar 路径逃逸 | 自造合法 manifest 后附 `../srb-escape-<token>.txt`；CLI 在暂存阶段拒绝，目标目录未创建，逃逸路径不存在，目标库仍空。 |
| 非空文件系统目标 | 新建空目标里放一个合成哨兵文件；CLI 返回 `not empty`，哨兵字节与权限、目录条目不变，目标库仍空。 |
| 显式目标库核对 | 目标运行时配置真实指向空库 A，却传 `--target-database deliberately-wrong-database-name`；只读探针报告实际名不符，CLI 拒绝且目标目录/目标库未动。 |
| 真实占用目标库 | 独立 `inventree_srb_guard` 库有合成表与哨兵行；传正确 `--target-database` 仍被只读目录查询拒绝，目标目录未创建，哨兵行原样保留。 |
| 仅视图与其他 schema | 独立 view-only 库只有普通视图，被 `relations=1` 拒绝且视图查询值未变；另一库只在非 public schema 有表，被 `other_schemas=1` 拒绝且隐藏行未变。证明门禁不只查 public 表或文件系统。 |
| 实际恢复 `backup` 包 | `restore --package /artifacts/packages/direct.tar --target-database inventree_srb_target --target-dir /restore/recovered` 在伪 S3 环境仍成功：真实原生 `dbrestore`（带 `--no-drop` 且 connector 禁 `--drop/--if-exists`）把多张 InvenTree 表（测试门槛超过 50 张）、两个 ORM 标记行写入原本空库；原生 `mediarestore` 实际写入三个字节完全相同的媒体文件（含空格/Unicode 名）；六个白名单配置文件（含本次运行生成的原生应用密钥）内容逐字节一致。 |
| 实际恢复 `pack` 包 | 另创全新空库 `inventree_srb_packed`、全新私有目标目录；`restore --package packed.tar` 同样经真实原生两工具成功，再核对 ORM 行、全部媒体字节、全部白名单文件字节及权限。不是仅解压或模拟恢复。 |
| 源数据保护 | 恢复进新库/新目录后，源应用卷的媒体字节、生成应用密钥、源库标记仍保持原样；未覆盖源卷。 |
| 清理 | 成功与所有拒绝路径后，两应用容器 `/tmp/stockroom-backup-*` 均为空；最后仅按本次内存记录的完整名称 `docker rm -f`、`docker volume rm`、`docker network rm`，再按唯一标签查询容器/卷/网络均为零，宿主临时目录删除。 |

补充静态核对：`InvenTree` 的 `git status --short` 只显示本任务开始前已有的 `AGENTS.md`、`CLAUDE.md`、`资料/...` 修改、既有 `.codegraph/`，以及本任务新增未跟踪目录 `contrib/stockroom_backup/`；`git diff --stat` 未显示本工具对任何既有跟踪文件有改动。实现源码不含 `cryptography`、Fernet、keygen、清库 SQL 或 Subprocess PIPE 收集原生日志（仅探针有界 JSON 捕获）。

## 4. 需保留的验证边界

- 只在本地 Linux 容器中实测 POSIX 权限；Windows 仅跑单元测试，不保证 NTFS ACL 私有性。
- 只实测 PostgreSQL 17 与原生二进制 connector；其他数据库/connector/远端 S3/SFTP 是明确不支持并拒绝的范围，不是已验证功能。
- 没有在真实生产数据、真实密钥、真实运行服务或实际排程上演练；没有安装、外网访问、部署、上传或提交。生产采用前应由运维用已备份数据做隔离演练与恢复演练记录。
- 没有真实系统掉电/强杀/磁盘满下的数据库半恢复实验；错误状态提示与目录清理的失败分支用单元测试注入验证。不可将本工具当作跨数据库与文件系统的原子恢复、加密备份或防恶意篡改签名。
