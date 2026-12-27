# 部署、升级和恢复

当前版本增加知识资料和分事项对话，沿用[教师助手](ASSISTANTS.md)的核对与跟进能力。先用旧版工具备份并验证，再切换代码并应用全部迁移，包括 0012、0013。开启演示时，启动脚本另行运行 `seed_trial --assistants`，只给原演示区添加三组案例，不替换旧资料。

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

## 配置对话服务

**默认不调用外部模型。** 只试用规则核对、个人跟进和办理草稿时，保持 `PILOT_CHAT_SCOPE=off` 即可。启用对话后，网页服务器会将本次问题、相关对话历史和按权限筛选的资料片段发给配置的服务，意图识别也可能单独调用一次。启用正式账号之前，请先确定服务商、可处理材料、留存要求和经费。演示身份只应填写虚构数据。

| 设置 | 默认值与用途 |
| --- | --- |
| `PILOT_ASSISTANTS` | `1` 开启助手功能。设为 `0` 可同时关闭规则助手和模型能力 |
| `PILOT_CHAT_SCOPE` | `off` 关闭外部调用，`demo` 只允许已启用的演示账号，`all` 允许已授权的正式和演示账号在各自范围内调用 |
| `PILOT_CHAT_BASE_URL` | `https://api.deepseek.com`。填写可信的 HTTPS 基地址，网关如需 `/v1` 可包含此前缀，程序会另加 `/chat/completions`。不要写完整接口、查询串、账号或密钥 |
| `PILOT_CHAT_MODEL` | `deepseek-flash`。其他兼容服务填写其支持的模型名 |
| `PILOT_CHAT_API_KEY` | 默认空。通过服务器私密环境变量或下述 Windows 加密文件提供。缺少密钥时不发请求 |
| `PILOT_CHAT_TIMEOUT` | 每次请求默认 45 秒，可设 2 至 120 秒。连接和收到回复各有超时，响应流中的心跳不会无限延长等待 |

默认地址和模型名依据 [DeepSeek 官方首次调用示例](https://api-docs.deepseek.com/zh-cn/)。客户端按 [Chat Completions 协议](https://api-docs.deepseek.com/zh-cn/api/create-chat-completion/) 请求，官方主站关闭思考模式。兼容服务需支持普通 JSON 响应、以 `[DONE]` 结束的 SSE 及结构化任务所需的 JSON 对象模式。程序只提取正文，不执行返回的工具调用。客户端直连服务，不使用系统代理或跟随重定向。需要出口代理的环境应由管理员配置可信 HTTPS 网关。仅开发测试可显式设置 `PILOT_CHAT_ALLOW_LOOPBACK_HTTP=1`，只允许数字回环地址与明确端口，部署时保持关闭。

如直接使用 [OpenAI Chat Completions](https://developers.openai.com/api/reference/resources/chat/subresources/completions/methods/create)，将 `PILOT_CHAT_BASE_URL` 设为 `https://api.openai.com/v1`，并指定所用模型和对应密钥。仅填官方根地址时程序会补上 `/v1`。官方接口使用 `max_completion_tokens`，o 系列和 GPT-5 系列每次额外预留 1024 个推理 token，总上限仍为 4096。其他网关沿用 `max_tokens`，所需路径前缀需写入基地址。

### Windows 持久配置

先完成工作站初始化，再用日后启动网页的同一 Windows 账号设置。以下步骤不修改系统或个人的长期环境变量。

1. 在受限的 `.trial/config.json` 原 JSON 对象中增改非密字段 `"PILOT_CHAT_SCOPE": "demo"`，保留既有数据库、站点及密钥字段。使用默认服务时无须改其他字段。如果要切换服务，同时设置 `PILOT_CHAT_BASE_URL`、`PILOT_CHAT_MODEL`。保存为 UTF-8 无 BOM。不要在这里或代码中明文保存模型密钥。
2. 在仓库根目录的 Windows PowerShell 中执行以下命令。在隐藏输入框粘贴密钥。换服务或轮换密钥时重新执行，文件会更新。

```powershell
& {
    $ErrorActionPreference = 'Stop'
    if ($env:OS -ne 'Windows_NT') { throw 'Windows only' }
    $cfg = Get-Content -LiteralPath .trial\config.json -Encoding UTF8 -Raw | ConvertFrom-Json
    $endpoint = 'https://api.deepseek.com'
    if ($cfg.PILOT_CHAT_BASE_URL) { $endpoint = $cfg.PILOT_CHAT_BASE_URL.TrimEnd('/') }
    if ($endpoint -notmatch '^https://[a-zA-Z0-9._:/\[\]-]+$') { throw 'Use an HTTPS base URL' }
    Write-Output ('Chat provider ' + ([uri]$endpoint).Host)
    $key = Read-Host 'Provider API key' -AsSecureString
    try {
        if (-not $key.Length) { throw 'Empty key' }
        [PSCredential]::new($endpoint, $key) | Export-Clixml -LiteralPath .trial\chat-key.dpapi
    } finally {
        $key.Dispose()
    }
}
```

3. 启动 `.\pilot\tools\start-workstation.ps1 -Demo -Restart`。若还需原有局域网入口，同时加上原 `-LanIP` 值。用演示账号和虚构内容测试。首次真正发出请求可能产生费用。`/health/` 只检查业务服务与数据库，不能据此判断模型可用。
4. 如需关闭外部调用，把范围改回 `off` 并按原参数重启。关闭演示登录需另行移除 `-Demo`。仅经确认后才将范围切换到 `all`。

[Windows 的 Export-Clixml](https://learn.microsoft.com/en-us/powershell/module/microsoft.powershell.utility/export-clixml) 使用 DPAPI 保护凭据密码。换机器或 Windows 账号需要重录。加密文件中的服务地址可读，启动脚本核对该地址与配置一致后，仅在启动本机和局域网网页进程时传入密钥，随后恢复父进程环境。不要在 macOS 或 Linux 上照搬此方法。启动脚本读不到有效凭据时，保留普通业务操作。直接运行 `manage.py` 不会解密该文件。

当前进程的环境变量优先于私有配置，已设置的 `PILOT_CHAT_API_KEY` 优先于加密文件。临时调试可在专用 PowerShell 会话中由密钥管理工具注入上述变量，使用同一会话启动网页。网页进程在启动时[继承当前会话环境](https://learn.microsoft.com/en-us/powershell/module/microsoft.powershell.management/start-process)，修改后要重启。不要把密钥写进命令历史、前端脚本、截图或共享日志。

### 从本机推理版本切换

旧版 `PILOT_AI_*` 配置已失效，平台不会再主动连接原来的推理端口，也不会在外部服务异常时切回本机模型。升级不会自动关闭独立推理进程或删除权重。若不再使用，先确认没有其他应用依赖它，再由管理员通过原有服务管理方式关闭。不要仅按端口号结束进程。

每个网页进程最多同时处理 4 个上游请求，每账号每 60 秒可发起最多 30 次，包含意图识别。这是单进程限制，多实例部署时另设统一的配额。遇到 [上游限流或授权错误](https://api-docs.deepseek.com/zh-cn/quick_start/error_codes) 时，先检查额度、密钥、模型名和服务地址，避免反复提交。取消页面等待不保证上游停止计费。

## 版本升级与演示开关

1. 暂停办理，保留源代码和 `.trial/`。先用旧版代码制作快照。v0.1 缺少工具时，只将新版 `pilot/tools/snapshot.py` 放入旧代码对应目录再运行。需要离线复制 PostgreSQL 数据目录时必须先正常停库。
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

容器不使用 Windows 加密文件。启用模型时，使用部署系统的私密环境注入 `PILOT_CHAT_API_KEY`，在 Compose 环境设置服务地址、模型和范围。执行 `docker compose config --quiet` 后用 `docker compose up -d --wait` 更新服务。不要将展开后的 Compose 配置打印到共享终端。数据库快照可能包含对话、个人关注及师生问答，访问控制和保留周期应覆盖这些内容。

在已配置可信证书和域名的 Nginx 站点中加入以下路由，代理上游端口与 `PILOT_PORT` 一致。只允许 HTTPS 对外访问。禁止将 uploads、快照、密钥或运行目录配置为静态资源。流式回复需禁用代理缓冲，读取超时需覆盖模型请求和意图识别的总等待。

```nginx
location / {
    proxy_pass http://127.0.0.1:8000;
    proxy_set_header Host $host;
    proxy_buffering off;
    proxy_read_timeout 300s;
    client_max_body_size 42m;
}
```

通过 `curl --fail --silent --show-error https://portal.example.org/health/` 检查数据库连接，正常响应为 `ready`。再实际验证激活、登录、上传、权限和恢复。配置 `PILOT_CENTER_PEOPLE` 可用英文逗号分隔只读名单。需要自定义中心账号时，在首次初始化之前设置不同的 `PILOT_XIAOYA_USERNAME` 与 `PILOT_WENHUI_USERNAME`，运行后保持稳定。

**上线边界**　已实测 Windows 原生运行。Docker 配置做过静态校验，当前工作站没有可连接的 Docker 引擎，未实测镜像和容器。正式对外开放前仍需由运维核对域名证书、反向代理、访问控制、上传文件扫描、备份保留和恢复演练。现有登录限制按单进程计数，未接学校 SSO、邮件、日历、支付、电子签署或第三方文件扫描。HTTPS 模式默认 HSTS 1 小时，未替学校域名启用全子域或预加载。
