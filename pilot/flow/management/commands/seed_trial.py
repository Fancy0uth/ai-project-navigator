import secrets
import uuid
from datetime import date
from zipfile import ZipFile

from django.conf import settings
from django.contrib.auth.models import Group, User
from django.core.files.uploadedfile import SimpleUploadedFile
from django.core.management.base import BaseCommand, CommandError
from django.db import transaction

from flow import life, support
from flow.core import ACCOUNTS, DemoAccount, Project, log, role


class Command(BaseCommand):
    help = "Create fictional trial accounts and fixtures. --fresh-set adds new cases without removing earlier trials."

    def add_arguments(self, parser):
        parser.add_argument("--fresh-set", action="store_true")
        parser.add_argument(
            "--assistants", action="store_true", help="仅添加三个教师助手场景，不修改现有项目。"
        )

    @transaction.atomic
    def handle(self, *args, **opts):
        if not settings.PILOT_DEMO:
            raise CommandError("演示区已关闭。需要演示时明确设置 PILOT_DEMO=1。")
        folders = settings.RUNTIME / "accounts"
        folders.mkdir(parents=True, exist_ok=True)
        users = {}
        for key, r, label in ACCOUNTS:
            seat = DemoAccount.objects.select_related("user").filter(key=key).first()
            if seat:
                u = seat.user
                if role(u) != r:
                    raise CommandError(f"演示账号 {key} 已停用或角色不符，请检查，未重新授权。")
            else:
                username = f"demo.{key}"
                if User.objects.filter(username__iexact=username).exists():
                    raise CommandError(f"{username} 已被占用，不能将现有账号改为演示账号。")
                pw = secrets.token_urlsafe(18)
                u = User.objects.create_user(username=username, password=pw, first_name=label)
                u.groups.add(Group.objects.get_or_create(name=r)[0])
                DemoAccount.objects.create(user=u, key=key)
                card = folders / (username + ".txt")
                content = f"{label}\n账号 {username}\n密码 {pw}\n仅用于虚构案例。\n"
                transaction.on_commit(lambda c=card, s=content: c.write_text(s, encoding="utf-8-sig"))
            users[key] = u
        tag = "试用样例"
        if opts["assistants"]:
            if Project.objects.filter(student=users["student"], event__note="建立教师助手演示案例").exists():
                self.stdout.write("Existing assistant examples retained.")
                return
        elif Project.objects.filter(
            student__demo_account__isnull=False, event__note="建立虚构项目档案"
        ).exists():
            if not opts["fresh_set"]:
                self.stdout.write("Existing trial data retained.")
                return
            tag += " " + secrets.token_hex(2)
        with transaction.atomic(), ZipFile(settings.BASE_DIR / "resources" / "trial-kit.zip") as kit:

            def sample(n):
                return SimpleUploadedFile(n, kit.read(n))

            def add(name, student="student"):
                p = Project.objects.create(
                    student=users[student], title=f"{tag} · {name}", sim_date=date(2026, 4, 10)
                )
                log(p, p.student, "建立虚构项目档案")
                return p

            def action(p, r, key, post=None, files=None):
                fn = life.perform if key.startswith("life_") else support.perform
                fn(p, users[r], key, post or {}, files or {})
                p.refresh_from_db()

            def signed(name, stop="pre", student="student"):
                p = add(name, student)
                action(
                    p,
                    student,
                    "life_save_draft",
                    {"support": "希望获得导师指导和场地支持。"},
                    {"ppt": sample("入孵申请样例.pptx"), "team": sample("团队资料.docx")},
                )
                action(p, student, "life_submit")
                p.mentor = users["mentor"]
                p.save(update_fields=["mentor"])
                if stop == "submitted":
                    return p
                action(p, "xiaoya", "life_schedule_pitch", {"meeting_at": "2026-04-09T10:00"})
                if stop == "pitch":
                    return p
                action(
                    p,
                    "xiaoya",
                    "life_pitch_decide",
                    {"decision": "pass", "rationale": "模拟会议确认验证计划清晰。"},
                )
                action(
                    p,
                    student,
                    "life_submit_signing",
                    files={
                        "roadmap": sample("三个月路线图.docx"),
                        "budget": sample("资金使用计划.docx"),
                        "members": sample("成员信息.docx"),
                    },
                )
                if stop == "passed":
                    return p
                action(
                    p,
                    "wenhui",
                    "life_register_contract",
                    {"contract_date": "2026-04-10", "signed": "on", "check_note": "样例材料已核对。"},
                )
                return p

            def review(p, decision, student="student"):
                p.sim_date = date(2026, 7, 10)
                p.save(update_fields=["sim_date"])
                life.tick(p, p.sim_date)
                meeting = p.reviews.get(kind="three_month")
                rid = {"review_id": meeting.pk}
                action(p, "mentor", "life_review_schedule", {**rid, "meeting_at": "2026-07-10T10:00"})
                meeting.refresh_from_db()
                rid["proposal"] = life.proposal_token(meeting)
                action(p, student, "life_review_confirm_student", rid)
                action(p, "mentor", "life_review_confirm_mentor", rid)
                action(p, "wenhui", "life_review_organize", rid)
                action(
                    p,
                    "mentor",
                    "life_review_decide",
                    {**rid, "decision": decision, "rationale": "阶段验证结果已经过会议审阅。"},
                )

            def req(p, category, subject, desc, approval=False):
                action(
                    p,
                    "student",
                    "support_save_draft",
                    dict(
                        category=category,
                        subject=subject,
                        description=desc,
                        draft_token=str(uuid.uuid4()),
                        requires_approval=approval,
                    ),
                    {"attachment": sample("团队资料.docx")},
                )
                q = p.support_requests.last()
                action(p, "student", "support_submit", {"request_id": q.pk})
                return q

            if opts["assistants"]:
                venue = signed("青苗实验室｜场地补件")
                need = req(venue, "venue", "教室与投影", "周五下午做原型验证，希望借一间教室。")
                action(
                    venue,
                    "wenhui",
                    "support_return",
                    {"request_id": need.pk, "note": "请确认具体日期、起止时段、人数和投影设备需求。"},
                )
                action(
                    venue,
                    "student",
                    "support_supplement",
                    {
                        "request_id": need.pk,
                        "note": "4 月 17 日 14:00 至 16:00，共 20 人，自带笔记本，投影还在确认。",
                    },
                )
                pitch = signed("回环计划｜第二轮复评", "pitch")
                action(
                    pitch,
                    "xiaoya",
                    "life_pitch_decide",
                    {
                        "decision": "revise",
                        "rationale": "请说明访谈样本构成、实际付费记录和清洗成本的估算依据。",
                    },
                )
                action(
                    pitch,
                    "student",
                    "life_submit_revision",
                    {"note": "访谈了 15 名学生和 5 位食堂员工。12 人愿意试用循环杯，尚未开展收费测试。"},
                    {
                        "material": SimpleUploadedFile(
                            "成本说明.txt", "配送每次报价 1 元，清洗费用暂估 0.80 元。".encode()
                        )
                    },
                )
                team = signed("邻里问答｜跨月指导")
                review(team, "incubate")
                action(
                    team,
                    "wenhui",
                    "life_committee_decide",
                    {
                        "decision": "approve",
                        "rationale": "演示委员会同意准入。",
                        "six_on": "2027-01-10",
                        "twelve_on": "2027-07-10",
                    },
                )
                action(
                    team,
                    "student",
                    "support_month_submit",
                    {
                        "month": "2026-07",
                        "progress": "8 名访谈对象中有 5 人没找到报名入口。入口改到首页。",
                        "next_steps": "邀请 6 位新用户无提示独立报名，记录卡住的步骤。",
                    },
                )
                previous = team.monthly_reports.get()
                action(
                    team,
                    "mentor",
                    "support_month_review",
                    {
                        "report_id": previous.pk,
                        "outcome": "approve",
                        "note": "请记录独立完成的人数和受阻的步骤。",
                    },
                )
                from flow.agent_models import MentorQuestion

                MentorQuestion.objects.create(
                    owner=users["mentor"],
                    report=previous,
                    question="6 位新用户中有几位能独立报名？其他人卡在哪一步？",
                )
                team.sim_date = date(2026, 8, 20)
                team.save(update_fields=["sim_date"])
                action(
                    team,
                    "student",
                    "support_month_submit",
                    {
                        "month": "2026-08",
                        "progress": "6 人报名成功。4 人独立完成，2 人在社区选择页得到提示后完成。",
                        "next_steps": "尝试增加社区搜索功能。",
                    },
                )
                for project in (venue, pitch, team):
                    log(project, project.student, "建立教师助手演示案例")
                self.stdout.write("Three fictional teacher assistant cases added to the demo accounts.")
                return

            p = signed("循环杯｜小亚待受理", "submitted")
            signed("织光集｜Pitch 待评审", "pitch")
            signed("禾木工坊｜合同待登记", "passed")
            p = signed("青芽｜导师与场地协作")
            req(p, "venue", "场地试用申请", "希望在周五下午安排一次原型验证。")
            q = req(p, "mentor", "请导师点评产品验证方案", "需要比较两种试用记录方式。")
            action(
                p,
                "wenhui",
                "support_assign",
                {
                    "request_id": q.pk,
                    "material_version": 1,
                    "mentor": users["mentor"].pk,
                    "share_attachment": "on",
                    "note": "请对验证指标给出一条建议，并明确下次行动。",
                },
            )
            action(
                p,
                "student",
                "support_month_submit",
                {"month": "2026-04", "progress": "完成首轮原型访谈。", "next_steps": "在模拟场地验证。"},
            )
            p = signed("微光站｜委员会待登记")
            review(p, "incubate")
            p = signed("云帆｜天使轮审批与月报")
            review(p, "incubate")
            action(
                p,
                "wenhui",
                "life_committee_decide",
                {
                    "decision": "approve",
                    "rationale": "样例委员会同意准入。",
                    "six_on": "2027-01-10",
                    "twelve_on": "2027-07-10",
                },
            )
            req(p, "venue", "天使轮样例｜场地审批", "请确认试用日场地支持。", True)
            action(
                p,
                "student",
                "support_month_submit",
                {"month": "2026-07", "progress": "已完成试用招募。", "next_steps": "复盘阶段指标。"},
            )
            p = signed("岸线｜毕业待最终核对")
            review(p, "graduate")
            add("拾叶｜新申请草稿")
        self.stdout.write(
            "Fictional projects ready. Separate private credentials written under .trial/accounts."
        )
