# 浦创汇试用版团队服务器部署

在装有当前受支持的 Docker Engine 和 Compose 插件的团队服务器上运行。应用端口绑定在服务器的 `127.0.0.1`，团队通过已有的 HTTPS 反向代理访问。PostgreSQL 17 在 Compose 网络内供应用连接。 [端口发布](https://docs.docker.com/engine/network/port-publishing/)，[PostgreSQL 官方镜像](https://hub.docker.com/_/postgres)

## 生成配置并启动

在 `pilot/` 下运行以下命令，把 `trial.example.org` 换成试用域名。多个域名用英文逗号分隔。启动命令从环境或当前目录的 `.env` 读取配置。保留生成的两项密钥供后续重启使用。

```sh
(
    set -euC
    umask 077
    pilot_django_key=$(openssl rand -hex 32)
    pilot_database_pass=$(openssl rand -hex 32)
    printf '%s\n' \
        'PILOT_HOSTS=trial.example.org' \
        "PILOT_SECRET=$pilot_django_key" \
        "PGPASSWORD=$pilot_database_pass" > .env
)

docker compose config --quiet
docker compose up --build --wait
docker compose ps
```

Compose 等待数据库就绪后运行 Django 迁移并初始化虚构试用案例，再启动 Waitress。重复启动会复用已有账号、密码和案例。访问必须使用对应账号口令，团队服务器关闭快捷登录。

从服务器读取对应的私密凭据，仅分发给对应试用人员。例如读取文慧老师的凭据可以运行以下命令。

```sh
docker compose exec -T app cat /var/lib/pilot/runtime/accounts/wenhui.txt
```

## 设置 HTTPS 反代

在服务器已有的 HTTPS 站点配置中加入下方 Nginx 路由。证书和域名由该站点配置管理。反代保留请求的 Host。Compose 以 HTTPS 模式运行应用，并设置安全会话和 CSRF Cookie。代理与应用应运行在同一台服务器上。若设置了不同的 `PILOT_PORT`，同步修改 Nginx 上游端口。

```nginx
location / {
    proxy_pass http://127.0.0.1:8000;
    proxy_set_header Host $host;
    client_max_body_size 42m;
}
```

替换以下域名后检查外部服务。健康端点返回 `ready` 后，从浏览器打开同一域名并用试用账号登录。

```sh
curl --fail --silent --show-error https://trial.example.org/health/
```

## 持久化与验证

Compose 的 `database` 卷保存 PostgreSQL 数据，`runtime` 卷保存上传附件和生成的试用账号凭据。使用 `docker compose down` 停止实例并保留两个卷。迁移到其他服务器时保留配置，并将数据库与附件作为同一套数据迁移。 [Docker 数据卷](https://docs.docker.com/engine/storage/volumes/)

本机已检查 Compose 配置和必填变量。Docker 引擎当前不可用，镜像构建和容器启动需在团队服务器验证。

可在部署配置中传入 PILOT_CENTER_PEOPLE，以英文逗号分隔已核准的人员姓名。这个列表不创建账号、不授予权限。未提供名单时展示“暂无登记”。
