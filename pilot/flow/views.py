from datetime import date
from io import BytesIO
from zipfile import ZipFile
from django import forms
from django.conf import settings
from django.contrib import messages
from django.contrib.auth import authenticate,login,logout
from django.contrib.auth.decorators import login_required
from django.contrib.auth.models import User
from django.core.cache import cache
from django.core.exceptions import PermissionDenied,ValidationError
from django.db import transaction,connection
from django.http import FileResponse,Http404,HttpResponse
from django.shortcuts import get_object_or_404,redirect,render
from django.views.decorators.http import require_GET,require_POST,require_http_methods
from django.views.decorators.cache import never_cache
from . import life,support
from .core import *
from .core import role as who
def role_context(u):
    return {'role':who(u),'role_label':ROLES.get(who(u),'访客'),'username':u.get_full_name() or u.username}
def local_quick(request):
    return (request.META.get('REMOTE_ADDR') in ('127.0.0.1','::1')
            and request.get_host().split(':')[0] in ('127.0.0.1','localhost')
            and not request.is_secure() and not request.META.get('HTTP_X_FORWARDED_FOR')
            and not request.META.get('HTTP_FORWARDED') and not request.META.get('HTTP_ORIGIN','').startswith('null')
            and settings.PILOT_QUICK)
def login_data(request,error=''):
    accounts=[{'username':n,'label':label,'group':('学生' if r=='student' else '导师' if r=='mentor' else '中心老师')} for n,r,label in ACCOUNTS]
    accounts.sort(key=lambda a:['学生','中心老师','导师'].index(a['group']))
    return dict(center_people=settings.CENTER_PEOPLE,error=error,demo_quick=local_quick(request),demo_accounts=accounts)
@never_cache
@require_http_methods(['GET','POST'])
def signin(request):
    if request.method=='POST':
        addr=request.META.get('REMOTE_ADDR','')
        usern=request.POST.get('username','').strip()[:150]
        throttle='login-'+addr+'-'+usern
        if cache.get(throttle,0)>=12: return render(request,'login.html',login_data(request,'尝试次数过多，请稍后重试。'),status=429)
        u=authenticate(request,username=usern,password=request.POST.get('password',''))
        if u and who(u):
            cache.delete(throttle);login(request,u);return redirect('home')
        cache.set(throttle,cache.get(throttle,0)+1,300)
        return render(request,'login.html',login_data(request,'账号或密码不正确。'),status=401)
    return render(request,'login.html',login_data(request))
@require_POST
def quick(request):
    if not local_quick(request): raise PermissionDenied
    name=request.POST.get('username','')
    if name not in [a[0] for a in ACCOUNTS]:raise PermissionDenied
    u=get_object_or_404(User,username=name,is_active=True)
    login(request,u,backend='django.contrib.auth.backends.ModelBackend')
    return redirect('home')
@require_POST
def signout(request):logout(request);return redirect('login')
def visible(u):
    r=who(u)
    if r=='student':return Project.objects.filter(student=u)
    if r=='mentor':return support.mentor_projects(u)
    if r in ROLES:return Project.objects.exclude(stage='draft')
    return Project.objects.none()
def is_receipt(p,u):return who(u)=='student' and p.stage=='closed'
class MentorForm(forms.Form):
    mentor=forms.ModelChoiceField(label='本项目导师',queryset=User.objects.filter(is_active=True,groups__name='mentor').order_by('username'))
    def __init__(self,*args,**kwargs):
        super().__init__(*args,**kwargs)
        self.fields['mentor'].label_from_instance=lambda u:u.get_full_name() or u.username
def may_assign(p,u):
    return who(u) in ('xiaoya','wenhui') and p.stage not in ('draft','closed','archived','graduating') and not p.mentor_id
def tasks(p,u):
    if is_receipt(p,u):return []
    result=(life.actions(p,u) if who(u)!='mentor' or is_project_mentor(p,u) else [])+support.actions(p,u)
    if may_assign(p,u):result.append(dict(key='assign_project_mentor',title='指定本项目导师',form=MentorForm()))
    for idx,item in enumerate(result):item['form'].auto_id=f"{item['key']}_{idx}_%s"
    return result
@never_cache
@login_required
@require_GET
def home(request):
    u=request.user;items=[]
    for p in visible(u).order_by('-id'):
        acts=tasks(p,u)
        ids={a.get('task_id') or a['key'] for a in acts}
        first=((acts[0].get('task_title') or acts[0]['title']) if acts else ('查看结项回执' if is_receipt(p,u) else '查看办理记录'))
        items.append(dict(id=p.pk,title=p.title,stage_label=p.stage_label,next_step=first,action_count=len(ids)))
    items.sort(key=lambda i: (not i['action_count'],-i['id']))
    return render(request,'home.html',dict(projects=items,center_people=settings.CENTER_PEOPLE,**role_context(u)))
@require_POST
@login_required
def new(request):
    if who(request.user)!='student':raise PermissionDenied
    name=request.POST.get('title','').strip()
    if not name or len(name)>160:messages.error(request,'请填写 1 至 160 字的项目名称。');return redirect('home')
    with transaction.atomic():
        p=Project.objects.create(student=request.user,title=name);log(p,request.user,'建立入孵申请草稿')
    return redirect('project',pk=p.pk)
def attachments_for(p,u):
    return support.visible_attachments(Attachment.objects.filter(project=p),u)
@never_cache
@login_required
@require_GET
def project_view(request,pk):
    u=request.user;p=get_object_or_404(visible(u),pk=pk)
    if is_receipt(p,u):
        details=[('结项回执','本项目已由项目导师决定毕业，并由文慧老师最终确认结项。试用中学生结项后只显示回执。')]
        events=[];attachments=[]
    else:
        details=(life.details(p,u) if who(u)!='mentor' or is_project_mentor(p,u) else [])+support.details(p,u)
        events=[] if who(u)=='mentor' else Event.objects.filter(project=p).select_related('actor').order_by('-pk')
        attachments=attachments_for(p,u).order_by('-pk')
    return render(request,'project.html',dict(project=p,actions=tasks(p,u),details=details,events=events,attachments=attachments,can_clock=(who(u)=='wenhui' or is_project_mentor(p,u)) and p.stage in ('pre','incubation','extended','angel'),clock_date=current_day(p).isoformat(),**role_context(u)))
@require_POST
@login_required
def act(request,pk):
    u=request.user
    try:
        with transaction.atomic():
            p=get_object_or_404(Project.objects.select_for_update().filter(pk__in=visible(u).values('pk')),pk=pk)
            if is_receipt(p,u):raise PermissionDenied
            key=request.POST.get('action','')
            if key=='assign_project_mentor':
                if not may_assign(p,u):raise PermissionDenied
                form=MentorForm(request.POST)
                if not form.is_valid():raise ValidationError('请选择在册导师。')
                p.mentor=form.cleaned_data['mentor'];p.save(update_fields=['mentor'])
                log(p,u,'指定项目导师：'+(p.mentor.get_full_name() or p.mentor.username))
                messages.success(request,'项目导师已指定。');return redirect('project',pk=p.pk)
            if key.startswith('life_') and (who(u)!='mentor' or is_project_mentor(p,u)): fn=life.perform
            elif key.startswith('support_'):fn=support.perform
            else:raise PermissionDenied
            fn(p,u,key,request.POST,request.FILES)
        messages.success(request,'操作已保存。')
    except ValidationError as e:messages.error(request,'；'.join(e.messages))
    return redirect('project',pk=pk)
@require_POST
@login_required
def clock(request,pk):
    with transaction.atomic():
        p=get_object_or_404(Project.objects.select_for_update(),pk=pk)
        if who(request.user)!='wenhui' and not is_project_mentor(p,request.user):raise PermissionDenied
        if p.stage not in ('pre','incubation','extended','angel'):raise PermissionDenied
        try:day=date.fromisoformat(request.POST.get('date',''))
        except ValueError:messages.error(request,'请选择有效的演示日期。');return redirect('project',pk=pk)
        if p.sim_date and day<p.sim_date:messages.error(request,'演示时钟只能向前推进。');return redirect('project',pk=pk)
        p.sim_date=day;p.save(update_fields=['sim_date']);life.tick(p,day)
        log(p,request.user,f'调整本项目演示日期至 {day}');messages.success(request,'已检查此日期到期的会议。')
    return redirect('project',pk=pk)
@login_required
@require_GET
def file_view(request,pk):
    a=get_object_or_404(Attachment.objects.select_related('project'),pk=pk)
    p=get_object_or_404(visible(request.user),pk=a.project_id)
    if is_receipt(p,request.user) or not attachments_for(p,request.user).filter(pk=pk).exists():raise Http404
    return FileResponse(a.file.open('rb'),as_attachment=True,filename=a.original_name,content_type='application/octet-stream')
@login_required
@require_GET
def kit(request):
    f=settings.BASE_DIR/'resources'/'trial-kit.zip'
    return FileResponse(f.open('rb'),as_attachment=True,filename='浦创汇-虚构项目试用材料.zip')
@require_GET
def asset(request,name):
    if name not in ('app.css','app.js'):raise Http404
    f=settings.BASE_DIR/'static'/name
    if not f.is_file():raise Http404
    return FileResponse(f.open('rb'),content_type='text/css; charset=utf-8' if name.endswith('.css') else 'application/javascript')
@require_GET
def health(request):
    with connection.cursor() as c:c.execute('SELECT 1');c.fetchone()
    return HttpResponse('ready',content_type='text/plain')
