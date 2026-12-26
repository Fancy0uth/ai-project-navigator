# 部署、升级和恢复

v1.1 新增 [教师助手和本地推理配置](ASSISTANTS.md)。在旧版本备份并验证后再切换代码，执行迁移 0011。新旧版本应分别使用对应版本的备份工具。开启演示时，启动脚本另行运行 `seed_trial --assistants`，只给原演示区添加三组案例，不替换旧资料。

## 本机日常操作

以下 PowerShell 命令从含 `pilot` 的仓库根目录执行。已配置过的工作站直接启动。需要改启动参数时加 `-Restart`。它会核对本项目的 Python 路径、脚本、模式和 PID 后重启网页，不会清空数据库。

```powershell
# 本机正式模式
.\pilot\tools\start-workstation.ps1

# 本机正式工作台和独立演示入口并存
.\pilot\tools\start-workstation.ps1 -Demo -Restart

# 沿用同网段访问时，将地址替换为本机当前的私有 IPv4
.\pilot\tools\start-workstation.ps1 -LanIP 192.168.1.25 -Demo -Restart

# 核验本机和局域网登录。参数须与实际启用的模式匹配
.\.venv\Scripts\python.exe pilot\tools\check_running.py --lan --demo

# 停止本项目的两个网页进程，数据库继续运行
.\pilot\tools\stop-workstation.ps1
```

- 本机网页使用 `http://127.0.0.1:8743/`，数据库只在本机 `127.0.0.1:55447` 监听。可用 `-LocalPort` 调整网页端口。在全新安装首次启动前可设置 `PILOT_LOCAL_PG_PORT` 选择数据库端口。
- `-LanIP` 单独开启指定私有地址的 HTTPS，默认端口 8744，可用 `-LanPort` 调整。此入口不提供快捷身份。自签证书只适合同一可信网络内短期测试，先通过独立渠道核对控制台输出的 SHA-256 指纹。证书即将到期或地址变更时，启动脚本会重新生成证书。不要分发私钥或关闭系统证书检查。
- 工作站必须开机且不休眠。未设置开机自启，未修改防火墙。网页端每分钟检查到期复核，局域网进程依赖本机网页进程执行这一检查。服务恢复后会补查已到期节点。
- 启动异常时先看 `.trial/local.stderr.log`、`.trial/lan.stderr.log` 或 `.trial/postgres.log`。占用端口的进程不属于本项目时，改用其他端口。不要强行结束不明进程。
- 登录态有效期 12 小时。激活码有效期 7 天，服务器保存哈希。中心老师的初始卡在 `.trial/center/`。管理员可用下面命令为其中一位补发，新卡覆盖对应文件，原码失效，已有密码在使用新码重设前仍有效。

```powershell
.\.venv\Scripts\python.exe pilot\manage.py setup_center --reissue xiaoya
.\.venv\Scripts\python.exe pilot\manage.py setup_center --reissue wenhui
```

### 新 Windows 工作站

本次验证环境为 Windows x64、Python 3.14.7、PostgreSQL 17、Git for Windows 和 PowerShell。以下初始化命令仅用于没有原运行目录的新机器，需联网下载依赖。另需 npm 和 tar。如有校方批准的软件源，请使用指定来源。解包后应存在 `.trial/pg-bin/package/native/bin/initdb.exe` 和 `pg_ctl.exe`。

```powershell
py -3.14 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r pilot\requirements.txt
New-Item -ItemType Directory -Path .trial\pg-bin -Force | Out-Null
$package = npm.cmd pack '@embedded-postgres/windows-x64@17.12.0-beta.19' --pack-destination .trial\pg-bin --silent
if ($LASTEXITCODE) { throw 'PostgreSQL package unavailable' }
tar.exe -xzf (Join-Path .trial\pg-bin $package) -C .trial\pg-bin
if ($LASTEXITCODE) { throw 'PostgreSQL package extraction failed' }
.\pilot\tools\start-workstation.ps1
.\.venv\Scripts\python.exe pilot\tools\check_running.py
```

首次启动自动写入 `.trial/config.json`、初始化本机数据库、应用迁移并生成两个待激活中心账号。后续启动复用原数据库和凭据。不要把同一个运行目录交给多个独立实例。

## 版本升级与演示开关

1. 暂停办理，保留源代码和 `.trial/`。先用旧版模型制作快照。v0.1 缺少工具时，只将新版 `pilot/tools/snapshot.py` 放入旧代码对应目录再运行。需要离线复制 PostgreSQL 数据目录时必须先正常停库。
2. 更新代码、安装匹配依赖，保留原配置、数据库和 uploads。按需启动。脚本应用迁移后运行 `setup_center`，只有启用 `-Demo` 才运行 `seed_trial`。
3. 迁移根据六个历史角色、原姓名以及虚构档案记录识别旧版试用区。发现不一致会中止对应迁移。先与负责人核对，再处理冲突。不能按用户名猜测、改写既有账号的授权。
4. 核对项目、附件数及身份。旧试用区原样保留，正式中心默认使用 `center.xiaoya`、`center.wenhui`。关闭演示只会禁止这些身份登录、访问项目和使用模拟日期，保留历史记录。开启时，演示专用凭据存放在 `.trial/accounts/`。
5. 要切回完全关闭演示的模式，使用 `.\pilot\tools\start-workstation.ps1 -Restart`，如需局域网请同时提供 `-LanIP`。仅在明确要增加另一批虚构案例时，才在启用 `PILOT_DEMO=1` 的进程中执行 `manage.py seed_trial --fresh-set`。

数据库结构升级后不要直接用旧代码连接新库。回退时用升级前的代码和同版本快照恢复到新的空实例，核对后再切换。升级后的新办理记录应另行核对，不要用旧快照覆盖。

## 私有备份和恢复

```powershell
.\.venv\Scripts\python.exe pilot\tools\snapshot.py backup
$archive = (Get-ChildItem -LiteralPath .trial\backups -File -Filter 'puchuang-*.zip' | Sort-Object LastWriteTime -Descending | Select-Object -First 1).FullName
.\.venv\Scripts\python.exe pilot\tools\snapshot.py verify $archive
```

快照保存在 `.trial/backups/`。工具在 PostgreSQL 一致性只读事务内导出用户、权限组、业务数据、迁移清单及关联的上传文件，并校验文件列表和 ZIP 完整性。备份包含敏感资料与密码哈希，ZIP 本身未加密。请限制访问并按校方要求存入受保护的备份位置，另行保管数据库连接配置、密钥与证书。会话、明文激活卡和演示口令卡不在数据快照里。未配置定时备份。

只恢复来源可信的快照。先准备**新的空数据库**和独立的空目录，使用与快照相同的代码版本。通过 `PGHOST`、`PGPORT`、`PGUSER`、`PGPASSWORD`、`PGDATABASE`、`PILOT_SECRET` 和 `PILOT_RUNTIME` 指向目标。以下示例假设在独立恢复环境中已设置所有凭据及运行目录，数据库名为 `puchuang_recovery`。

```powershell
$env:PGDATABASE = 'puchuang_recovery'
.\.venv\Scripts\python.exe pilot\manage.py migrate --noinput
.\.venv\Scripts\python.exe pilot\tools\snapshot.py restore $archive --confirm-database puchuang_recovery
.\.venv\Scripts\python.exe pilot\manage.py check
```

恢复前不要执行 `setup_center`、`seed_trial` 或完整启动脚本。目标库已有业务记录、上传目录非空、迁移版本不一致或库名未明确确认都会拒绝恢复。恢复后核对人员、授权、关键项目与附件，丢失的未用激活卡可重新补发。

## 服务器部署参考

在 `pilot/` 内使用 Docker Engine 与 Compose。网页端口仅绑定到服务器回环地址，由同机 HTTPS 反向代理提供对外入口。以下示例使用待替换的域名。首次生成 `.env`，已存在时保留原配置。

```sh
(
  set -euC
  umask 077
  printf '%s\n' 'PILOT_HOSTS=portal.example.org' \
    "PILOT_SECRET=$(openssl rand -hex 40)" \
    "PGPASSWORD=$(openssl rand -hex 32)" \
    'PILOT_DEMO=0' > .env
)
docker compose config --quiet
docker compose up --build --wait
docker compose ps
```

Compose 在数据库就绪后执行迁移与中心账号初始化，默认关闭演示，容器不开放快捷登录。数据库卷 `database` 与运行卷 `runtime` 需要同时保留。容器内运行目录为 `/var/lib/pilot/runtime`。通过受控的管理员终端单独读取 `center/xiaoya.txt` 或 `center/wenhui.txt`，不要在共享日志中打印。容器备份可执行 `docker compose exec -T app python tools/snapshot.py backup`。

在已配置可信证书和域名的 Nginx 站点中加入以下路由，代理上游端口与 `PILOT_PORT` 一致。只允许 HTTPS 对外访问。禁止将 uploads、快照、密钥或运行目录配置为静态资源。

```nginx
location / {
    proxy_pass http://127.0.0.1:8000;
    proxy_set_header Host $host;
    client_max_body_size 42m;
}
```

通过 `curl --fail --silent --show-error https://portal.example.org/health/` 检查数据库连接，正常响应为 `ready`。再实际验证激活、登录、上传、权限和恢复。配置 `PILOT_CENTER_PEOPLE` 可用英文逗号分隔只读名单。需要自定义中心账号时，在首次初始化之前设置不同的 `PILOT_XIAOYA_USERNAME` 与 `PILOT_WENHUI_USERNAME`，运行后保持稳定。

**上线边界**　已实测 Windows 原生运行。Docker 配置做过静态校验，当前工作站没有可连接的 Docker 引擎，未实测镜像和容器。正式对外开放前仍需由运维核对域名证书、反向代理、访问控制、上传文件扫描、备份保留和恢复演练。现有登录限制按单进程计数，未接学校 SSO、邮件、日历、支付、电子签署或第三方文件扫描。HTTPS 模式默认 HSTS 1 小时，未替学校域名启用全子域或预加载。
