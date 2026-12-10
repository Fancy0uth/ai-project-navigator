"""Check the six trial logins and their dashboards on the running workstation."""

import http.cookiejar
import re
import ssl
import urllib.parse
import urllib.request
from pathlib import Path


TRIAL_DASHBOARDS = {
    "student": "我的项目",
    "student2": "我的项目",
    "xiaoya": "中心老师工作台",
    "wenhui": "中心老师工作台",
    "mentor": "导师工作台",
    "mentor2": "导师工作台",
}
LOCAL = "http://127.0.0.1:8743"
RUNTIME = Path(__file__).resolve().parents[2] / ".trial"


def session(tls):
    return urllib.request.build_opener(
        urllib.request.ProxyHandler({}),
        urllib.request.HTTPCookieProcessor(http.cookiejar.CookieJar()),
        urllib.request.HTTPSHandler(context=tls),
    )


def fetch(opener, url, fields=None):
    request = urllib.request.Request(
        url,
        data=urllib.parse.urlencode(fields).encode() if fields is not None else None,
        headers={"Referer": url},
    )
    with opener.open(request, timeout=15) as response:
        return response.geturl(), response.read().decode("utf-8")


def check(condition, message):
    if not condition:
        raise RuntimeError(message)


def csrf(page):
    token = re.search(r'name="csrfmiddlewaretoken" value="([^"]+)"', page)
    check(token is not None, "登录表单缺少 CSRF 字段")
    return token.group(1)


def check_local_entry(page):
    accounts = re.findall(r'<button\b[^>]*name="username"[^>]*value="([^"]+)"', page)
    check(len(accounts) == len(TRIAL_DASHBOARDS) and set(accounts) == set(TRIAL_DASHBOARDS),
          "本机快速登录应只包含六个试用账号")
    check("小亚" in page and "文慧" in page, "本机入口缺少两位中心老师")
    check('id="center-people-title"' in page, "本机入口缺少其他中心人员名单")


def main():
    host = (RUNTIME / "tls/host.txt").read_text().strip()
    remote = f"https://{host}:8744"
    tls = ssl.create_default_context(cafile=str(RUNTIME / "tls/crt.pem"))
    check(fetch(session(tls), LOCAL + "/health/")[1] == "ready", "本机服务未就绪")
    check_local_entry(fetch(session(tls), LOCAL + "/login/")[1])

    login_url = remote + "/login/"
    for username, heading in TRIAL_DASHBOARDS.items():
        opener = session(tls)
        page = fetch(opener, login_url)[1]
        check("/quick/" not in page, "局域网登录页出现本机快速登录入口")
        check('id="center-people-title"' not in page, "局域网登录页出现本机人员名单")
        credentials = (RUNTIME / "accounts" / f"{username}.txt").read_text(encoding="utf-8-sig")
        password = next(line.removeprefix("密码 ") for line in credentials.splitlines() if line.startswith("密码 "))
        url, home = fetch(opener, login_url, {
            "csrfmiddlewaretoken": csrf(page),
            "username": username,
            "password": password,
        })
        check(url.rstrip("/") == remote, f"{username} 登录后未进入工作台")
        check(f"<h1>{heading}</h1>" in home, f"{username} 工作台与账号身份不符")
        project_paths = list(dict.fromkeys(re.findall(r'href="(/project/\d+/)"', home)))
        for path in project_paths:
            project_url, project = fetch(opener, remote + path)
            check(project_url.endswith(path) and 'class="page-heading project-heading"' in project,
                  f"{username} 无法打开工作台中的项目 {path}")
        print(f"{username} · HTTPS 登录通过，可见项目 {len(project_paths)}")

    print("本机入口及局域网登录检查通过，未修改项目。")


if __name__ == "__main__":
    main()
