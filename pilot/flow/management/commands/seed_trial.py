import secrets,uuid
from datetime import date
from zipfile import ZipFile
from django.conf import settings
from django.contrib.auth.models import User,Group
from django.core.files.uploadedfile import SimpleUploadedFile
from django.core.management.base import BaseCommand
from django.db import transaction
from flow import life,support
from flow.core import ACCOUNTS,RETIRED_TRIAL_USERS,Project,log

class Command(BaseCommand):
    help='Create fictional trial accounts and fixtures. --fresh-set adds new cases without removing earlier trials.'
    def add_arguments(self,parser):parser.add_argument('--fresh-set',action='store_true')
    def handle(self,*args,**opts):
        folders=settings.RUNTIME/'accounts';folders.mkdir(parents=True,exist_ok=True)
        User.objects.filter(username__in=RETIRED_TRIAL_USERS).update(is_active=False)
        for old in RETIRED_TRIAL_USERS:
            card=folders/(old+'.txt')
            if card.exists():
                dst=settings.RUNTIME/'retired-accounts';dst.mkdir(exist_ok=True)
                card.replace(dst/card.name)
        users={}
        for username,r,label in ACCOUNTS:
            u,created=User.objects.get_or_create(username=username,defaults={'first_name':label})
            if created:
                pw=secrets.token_urlsafe(14);u.set_password(pw);u.save()
                (folders/(username+'.txt')).write_text(f'{label}\n账号 {username}\n密码 {pw}\n仅用于虚构案例。仅向对应试用人员提供此份凭据。\n',encoding='utf-8-sig')
            if u.first_name!=label:
                u.first_name=label;u.save(update_fields=['first_name'])
            card=folders/(username+'.txt')
            if card.exists():
                lines=card.read_text(encoding='utf-8-sig').splitlines()
                if lines and lines[0]!=label:card.write_text('\n'.join([label,*lines[1:]])+'\n',encoding='utf-8-sig')
            u.groups.add(Group.objects.get_or_create(name=r)[0]);users[username]=u
        tag='试用样例'
        if Project.objects.filter(title__startswith=tag).exists():
            if not opts['fresh_set']:self.stdout.write('Existing trial data retained.');return
            tag+=' '+secrets.token_hex(2)
        with transaction.atomic(), ZipFile(settings.BASE_DIR/'resources'/'trial-kit.zip') as kit:
            def sample(n):return SimpleUploadedFile(n,kit.read(n))
            def add(name,student='student'):
                p=Project.objects.create(student=users[student],title=f'{tag} · {name}',sim_date=date(2026,4,10));log(p,p.student,'建立虚构项目档案');return p
            def action(p,r,key,post=None,files=None):
                fn=life.perform if key.startswith('life_') else support.perform
                fn(p,users[r],key,post or {},files or {});p.refresh_from_db()
            def signed(name,stop='pre',student='student'):
                p=add(name,student)
                action(p,student,'life_save_draft',{'support':'希望获得导师指导和场地支持。'},{'ppt':sample('入孵申请样例.pptx'),'team':sample('团队资料.docx')})
                action(p,student,'life_submit')
                p.mentor=users['mentor'];p.save(update_fields=['mentor'])
                if stop=='submitted':return p
                action(p,'xiaoya','life_schedule_pitch',{'meeting_at':'2026-04-09T10:00'})
                if stop=='pitch':return p
                action(p,'xiaoya','life_pitch_decide',{'decision':'pass','rationale':'模拟会议确认验证计划清晰。'})
                action(p,student,'life_submit_signing',files={'roadmap':sample('三个月路线图.docx'),'budget':sample('资金使用计划.docx'),'members':sample('成员信息.docx')})
                if stop=='passed':return p
                action(p,'wenhui','life_register_contract',{'contract_date':'2026-04-10','signed':'on','check_note':'样例材料已核对。'})
                return p
            def review(p,decision,student='student'):
                p.sim_date=date(2026,7,10);p.save(update_fields=['sim_date']);life.tick(p,p.sim_date)
                meeting=p.reviews.get(kind='three_month');rid={'review_id':meeting.pk}
                action(p,'mentor','life_review_schedule',{**rid,'meeting_at':'2026-07-10T10:00'})
                meeting.refresh_from_db();rid['proposal']=meeting.proposed_at.isoformat()
                action(p,student,'life_review_confirm_student',rid);action(p,'mentor','life_review_confirm_mentor',rid)
                action(p,'wenhui','life_review_organize',rid)
                action(p,'mentor','life_review_decide',{**rid,'decision':decision,'rationale':'阶段验证结果已经过会议审阅。'})
            def req(p,category,subject,desc,approval=False):
                action(p,'student','support_save_draft',dict(category=category,subject=subject,description=desc,draft_token=str(uuid.uuid4()),requires_approval=approval),{'attachment':sample('团队资料.docx')})
                q=p.support_requests.last();action(p,'student','support_submit',{'request_id':q.pk});return q
            p=signed('循环杯｜小亚待受理','submitted')
            signed('织光集｜Pitch 待评审','pitch')
            signed('禾木工坊｜合同待登记','passed')
            p=signed('青芽｜导师与场地协作')
            req(p,'venue','场地试用申请','希望在周五下午安排一次原型验证。')
            q=req(p,'mentor','请导师点评产品验证方案','需要比较两种试用记录方式。')
            action(p,'wenhui','support_assign',{'request_id':q.pk,'material_version':1,'mentor':users['mentor'].pk,'share_attachment':'on','note':'请对验证指标给出一条建议，并明确下次行动。'})
            action(p,'student','support_month_submit',{'month':'2026-04','progress':'完成首轮原型访谈。','next_steps':'在模拟场地验证。'})
            p=signed('微光站｜委员会待登记');review(p,'incubate')
            p=signed('云帆｜天使轮审批与月报');review(p,'incubate')
            action(p,'wenhui','life_committee_decide',{'decision':'approve','rationale':'样例委员会同意准入。','six_on':'2027-01-10','twelve_on':'2027-07-10'})
            req(p,'venue','天使轮样例｜场地审批','请确认试用日场地支持。',True)
            action(p,'student','support_month_submit',{'month':'2026-07','progress':'已完成试用招募。','next_steps':'复盘阶段指标。'})
            p=signed('岸线｜毕业待最终核对');review(p,'graduate')
            add('拾叶｜新申请草稿','student2')
        self.stdout.write('Fictional projects ready. Separate private credentials written under .trial/accounts.')
