from pathlib import Path
from uuid import uuid4
from django.db import models
from django.contrib.auth.models import User
from django.utils import timezone
from django.core.exceptions import ValidationError
STAGES={'draft':'申请草稿','submitted':'待中心受理','pitch':'待 Pitch 评审','revision':'待补件复评','passed':'待签署','pre':'预孵化','incubation':'孵化中','extended':'延期跟进','angel':'天使投资阶段','graduating':'已决定毕业，待 Wenhui 核对','closed':'已结项','archived':'申请结束归档'}
ROLES={'student':'学生负责人','xiaoya':'晓亚 · 受理与排会','wenhui':'Wenhui · 支持与结项','director':'Director · 阶段评审','lead':'中心负责人 · 签署','pitch':'Pitch 会议记录员','committee':'投资委员会记录员','mentor':'项目导师','staff':'中心查阅人员'}
ACCOUNTS=[('student','student','学生甲 · 林同学'),('student2','student','学生乙 · 周同学'),('xiaoya','xiaoya','晓亚 · 申请受理'),('wenhui','wenhui','Wenhui · 资源协调'),('director','director','Director · 阶段决定'),('lead','lead','中心负责人 · 签署登记'),('pitch','pitch','Pitch 会议记录员'),('committee','committee','投资委员会记录员'),('mentor','mentor','陈导师 · 项目指导'),('mentor2','mentor','李导师 · 项目指导'),('staff','staff','中心查阅人员')]
class Project(models.Model):
    title=models.CharField(max_length=160)
    student=models.ForeignKey(User,on_delete=models.PROTECT,related_name='pilot_projects')
    stage=models.CharField(max_length=22,default='draft',choices=list(STAGES.items()))
    contract_date=models.DateField(null=True,blank=True)
    sim_date=models.DateField(null=True,blank=True)
    created_at=models.DateTimeField(auto_now_add=True)
    @property
    def stage_label(self): return STAGES.get(self.stage,self.stage)
    def __str__(self):return self.title
class Event(models.Model):
    project=models.ForeignKey(Project,on_delete=models.CASCADE)
    actor=models.ForeignKey(User,on_delete=models.PROTECT,null=True)
    note=models.TextField()
    created_at=models.DateTimeField(auto_now_add=True)
def upload_key(obj,name): return f"project/{obj.project_id}/{uuid4().hex}"
class Attachment(models.Model):
    project=models.ForeignKey(Project,on_delete=models.CASCADE)
    actor=models.ForeignKey(User,on_delete=models.PROTECT)
    label=models.CharField(max_length=150)
    original_name=models.CharField(max_length=180)
    file=models.FileField(upload_to=upload_key)
    created_at=models.DateTimeField(auto_now_add=True)
    def __str__(self):return self.original_name
def role(user):
    if not getattr(user,'is_authenticated',False):return ''
    if not hasattr(user,'_pilot_role'):
        names=set(user.groups.values_list('name',flat=True))
        user._pilot_role=next((r for r in ROLES if r in names),'')
    return user._pilot_role
def current_day(project):return project.sim_date or timezone.localdate()
def log(project,user,note):return Event.objects.create(project=project,actor=user,note=note)
def validate_file(uploaded):
    if not uploaded or not getattr(uploaded,'size',0):raise ValidationError('请选择非空附件。')
    if uploaded.size>12*1024*1024:raise ValidationError('每个附件最多 12 MB。')
    name=Path(uploaded.name).name[:180]
    if Path(name).suffix.lower() not in {'.pdf','.ppt','.pptx','.doc','.docx','.xlsx','.txt','.md','.jpg','.jpeg','.png','.csv'}:raise ValidationError('请上传常见文档、表格或图片。')
    return name
def save_file(project,user,uploaded,label):
    name=validate_file(uploaded)
    return Attachment.objects.create(project=project,actor=user,file=uploaded,label=label,original_name=name)
