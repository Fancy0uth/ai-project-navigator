"""Non-mutating smoke test against the running workstation services."""
import http.cookiejar,urllib.request,urllib.parse,ssl,re,sys
from pathlib import Path
from html import unescape
root=Path(__file__).resolve().parents[2];rt=root/'.trial'
ip=(rt/'tls/host.txt').read_text().strip()
tls=ssl.create_default_context(cafile=str(rt/'tls/crt.pem'))
def session():
    jar=http.cookiejar.CookieJar()
    return urllib.request.build_opener(urllib.request.ProxyHandler({}),urllib.request.HTTPCookieProcessor(jar),urllib.request.HTTPSHandler(context=tls))
def fetch(op,url,fields=None,referer=None):
    req=urllib.request.Request(url,data=(urllib.parse.urlencode(fields).encode() if fields is not None else None),headers={'Referer':referer or url})
    with op.open(req,timeout=15) as r:return r.geturl(),r.read()
def csrf(html):
    return re.search(r'name="csrfmiddlewaretoken" value="([^"]+)"',html).group(1)
def check(cond,msg):
    if not cond:raise RuntimeError(msg)
local='http://127.0.0.1:8743'
remote=f'https://{ip}:8744'
assert fetch(session(),local+'/health/')[1]==b'ready'
a=fetch(session(),local+'/login/')[1].decode();check('/quick/' in a,'missing local quick')
for user in ['student','student2','xiaoya','wenhui','director','lead','pitch','committee','mentor','mentor2','staff']:
    op=session();loginurl=remote+'/login/'
    data=fetch(op,loginurl)[1].decode()
    check('/quick/' not in data,'unsafe quick sign-in on LAN')
    pw=next(line[3:] for line in (rt/'accounts'/(user+'.txt')).read_text(encoding='utf-8-sig').splitlines() if line.startswith('密码 '))
    url,raw=fetch(op,loginurl,{'csrfmiddlewaretoken':csrf(data),'username':user,'password':pw},loginurl)
    check(url.rstrip('/')==remote,'login failed for '+user)
    home=raw.decode();ids=list(dict.fromkeys(re.findall(r'href="/project/(\d+)/"',home)))
    if user=='mentor2':check(not ids,'unassigned mentor sees projects')
    else:check(ids,'no sample for '+user)
    for pk in ids:
        purl,raw=fetch(op,remote+'/project/'+pk+'/')
        check(purl.endswith('/project/'+pk+'/'),'project inaccessible')
        if user=='mentor':check('导师反馈' in raw.decode(),'mentor missing feedback action')
    print(f'{user} · HTTPS authenticated, visible projects {len(ids)}')
print('Actual HTTP/HTTPS login smoke verified; no case was changed.')
