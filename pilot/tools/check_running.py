"""Read-only smoke checks for a workstation, with optional sign-in of demo seats only."""

import argparse
import http.cookiejar
import re
import ssl
import urllib.parse
import urllib.request
from pathlib import Path

RUNTIME = Path(__file__).resolve().parents[2] / ".trial"
HEADINGS = {
    "student": "我的项目",
    "xiaoya": "中心老师工作台",
    "wenhui": "中心老师工作台",
    "mentor": "导师工作台",
}


def session(tls=None):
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
    check(token, "Missing CSRF protection")
    return token.group(1)


def inspect_entry(base, tls, demo):
    client = session(tls)
    check(fetch(client, base + "/health/")[1] == "ready", "Service not ready")
    page = fetch(client, base + "/login/")[1]
    check('href="/activate/"' in page and 'action="/quick/"' not in page, "Unexpected login UI")
    check(('href="/demo/"' in page) == demo, "Unexpected demo access")
    check("浦创汇" in page and "app.css" in page, "Login page incomplete")
    print("Entry OK", base)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--lan", action="store_true")
    parser.add_argument("--demo", action="store_true")
    parser.add_argument("--local-port", type=int, default=8743)
    parser.add_argument("--lan-port", type=int, default=8744)
    args = parser.parse_args()
    local = f"http://127.0.0.1:{args.local_port}"
    inspect_entry(local, None, args.demo)
    remote = None
    tls = None
    if args.lan:
        host = (RUNTIME / "tls/host.txt").read_text().strip()
        remote = f"https://{host}:{args.lan_port}"
        tls = ssl.create_default_context(cafile=str(RUNTIME / "tls/crt.pem"))
        inspect_entry(remote, tls, False)
    if not args.demo:
        return
    demo = fetch(session(), local + "/demo/")[1]
    names = re.findall(r'<button\b[^>]*name="username"[^>]*value="([^"]+)"', demo)
    check(
        len(names) == 4 and {name.removeprefix("demo.") for name in names} == set(HEADINGS),
        "Only four demo accounts should have quick login",
    )
    for username in names:
        user = username.removeprefix("demo.")
        start = remote or local
        client = session(tls)
        login = f"{start}/login/" if remote else f"{start}/demo/"
        fields = {"username": username, "csrfmiddlewaretoken": csrf(fetch(client, login)[1])}
        if remote:
            text = (RUNTIME / "accounts" / (username + ".txt")).read_text(encoding="utf-8-sig")
            fields["password"] = next(
                line.removeprefix("密码 ") for line in text.splitlines() if line.startswith("密码 ")
            )
        url, home = fetch(client, f"{start}/login/" if remote else f"{start}/quick/", fields)
        check(url.rstrip("/") == start and HEADINGS[user] in home, f"Sign in failed for {username}")
        check('href="/accounts/"' not in home and 'href="/kit/"' in home, "Invalid demo rights")
        paths = list(dict.fromkeys(re.findall(r'href="(/project/\d+/)"', home)))
        for path in paths:
            url, project = fetch(client, start + path)
            check(url.endswith(path) and "project-heading" in project, "Could not open an assigned project")
        print(f"Demo {username} OK, {len(paths)} project pages on first screen")


if __name__ == "__main__":
    main()
