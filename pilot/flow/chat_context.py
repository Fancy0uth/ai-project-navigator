"""Minimal, role-scoped evidence for one conversation. No conversation history or writes."""

import re
from collections import Counter

from django.contrib.auth.models import User
from django.core.exceptions import ObjectDoesNotExist, PermissionDenied

from . import dashboard, inquiries, life, presentation, support
from .agent_evidence import Evidence, build_evidence
from .core import ALLOWED_EXTENSIONS, CENTER, ROLES, role
from .life_models import Application, Review, Signing

GUIDE = "平台指引 · "
UPLOADS = "每份附件不超过 12 MB，支持 " + "、".join(ext[1:].upper() for ext in ALLOWED_EXTENSIONS) + "。"
CONTACTS = (
    "入孵受理和 Pitch 排期由小亚办理。签署材料、场地、设备和导师对接由文慧办理。"
    "复核时间由项目导师提出，学生和项目导师分别确认，文慧组织。天使轮月报由项目导师审批。"
)
APPLY = "填写支持诉求（无需求可写「无」），上传入孵 PPT 和团队材料。先保存草稿，再确认提交申请，由小亚安排 Pitch。"
SIGN = (
    "提交三个月技术与商业路线图、资金使用计划和团队成员信息三份材料，交文慧核对，双方线下签署后再登记合同。"
)
REVISE = "按本轮评审意见填写补件说明，上传一份补交材料，可再附一份。提交后由小亚安排复评。"
NEED = "选择需求类型，填写标题和原始诉求，可选附件。保存后核对，再点「提交中心办理」交给文慧。"
REPORT = "选择合同期内尚未填报的月份，填写项目进展和下月计划。附件选填，不可提前提交未来月份。"
CONFIRM = (
    "先核对会议时间和地点或线上方式。学生与项目导师分别确认后由文慧组织，调整时间或地点后双方都要重新确认。"
)
SUPPLEMENT = "在本条需求下按文慧的要求填写补充说明，可附材料，提交后仍由文慧跟进。"
RESUBMIT = "对照项目导师的意见修改项目进展和下月计划，检查附件后按原月份重交，由项目导师再次审批。"
SIGN_FIX = "按文慧的更正要求，至少替换一份需要修改的签署材料，其他材料继续沿用。"
READ_RECEIPT = "项目已结项。学生只能查看和打印结项回执，不再提交材料或下载项目附件。"


# Trusted guidance contains no student text, file names or quoted messages.
def _student_guide(ev, step):
    ev.add(GUIDE + "当前材料与下一步", step)
    if ev.project is None or ev.project.stage != "closed":
        ev.add(GUIDE + "上传格式", UPLOADS)
        ev.add(GUIDE + "办理人", CONTACTS)


def _record(ev, label, text, state="记录"):
    if text:
        ev.row(label, state, ev.add(label, text))


def _center(user):
    who = role(user)
    if who not in CENTER:
        raise PermissionDenied
    board = dashboard.board(user, {})
    ev = Evidence(None, user)
    summary = (
        f"你可见 {board['all_count']} 个项目，已结束 {board['done_count']} 个。"
        f"其中 {board['pending_count']} 个项目需要你办理，共 {board['task_count']} 件待办。"
    )
    _record(ev, "我的工作台", summary, "系统统计")
    backlog = inquiries.pending_count(user)
    if backlog:
        summary += f"另有 {backlog} 条学生提问待你答复。"
        _record(
            ev, "学生答疑", f"有 {backlog} 条问题待答复。请在工作台「学生转交的问题」中查看。", "待办理"
        )
    stages = Counter(row["stage_label"] for row in board["items"])
    _record(
        ev, "项目阶段分布", "、".join(f"{name} {count} 个" for name, count in stages.items()), "系统统计"
    )
    queue = [(task, item) for item in board["items"] for task in item["tasks"]]
    queue.sort(key=lambda entry: entry[0].rank)
    for i, (task, item) in enumerate(queue[:8], 1):
        _record(ev, f"待办 {i}", f"项目 #{item['id']} · {item['title']} · {task.title}", "待办理")
    if len(queue) > 8:
        summary += "以下按工作台顺序列出前 8 件，其余请在工作台查看。"
    return ev.result(f"{ROLES[who]}的工作台", summary)


def _application(ev):
    saved = Application.objects.filter(project=ev.project).first()
    missing = [
        name
        for key, name in (("support", "支持诉求"), ("ppt_id", "入孵 PPT"), ("team_id", "团队材料"))
        if not getattr(saved, key, None)
    ]
    return (
        "已保存内容还缺" + "、".join(missing) + "。" + APPLY
        if missing
        else "支持诉求、入孵 PPT 和团队材料均已保存。请核对内容，点「确认提交申请」交给小亚。"
    )


def _student_step(ev, row):
    p = ev.project
    if p.stage == "draft":
        return _application(ev)
    if p.stage == "passed":
        if p.needs_signing_fix:
            return SIGN_FIX
        return "签署材料已提交，请等待文慧核对。" if p.has_signing else SIGN
    if p.stage in support.HANDLING_STAGES and row["tasks"]:
        anchor = row["anchor"]
        if anchor.startswith("request-"):
            req = next(r for r in p.todo_requests if anchor == f"request-{r.pk}")
            return SUPPLEMENT if req.status == support.REQUEST_STATUS.SUPPLEMENT else NEED
        if anchor.startswith("review-"):
            return CONFIRM
        if anchor.startswith("report-"):
            return RESUBMIT
        if anchor == "support_month_submit":
            return REPORT
    return {
        "submitted": "申请已提交，下一步由小亚安排 Pitch。当前无需重复交申请材料。",
        "pitch": "按最新安排参加 Pitch，会议意见由小亚代录。如需补件，再按本轮意见提交。",
        "revision": REVISE,
        "archived": "本次申请已归档，可在项目档案中查看会议意见。",
        "graduating": "导师已决定毕业，待文慧最终核对。请查看本项目是否仍有补件或重交月报的待办。",
        "closed": READ_RECEIPT,
    }.get(p.stage, "请查看项目的下一步安排。需要场地、设备或指导时，可在本项目新建支持需求。")


def _overview(ev):
    row = dashboard.summary(ev.project, ev.user)
    if role(ev.user) == "student":
        step = _student_step(ev, row)
        _student_guide(ev, step)
        if ev.project.stage == "closed":
            return ev.result("结项回执", step)
    else:
        step = "下一步请查看下方待办。" if row["tasks"] else ""
    phase = "单次指导" if row["guest"] else row["stage_label"]
    _record(ev, "当前进度", f"{phase} · {row['waiting']}")
    for i, task in enumerate(row["tasks"][:8], 1):
        _record(ev, f"待办 {i}", task.title, "待办理")
    return ev.result("项目下一步", f"{phase} · {row['next_step']}。{step}")


def _positive(value):
    if not re.fullmatch(r"[1-9][0-9]{0,17}", str(value)):
        raise PermissionDenied
    return int(value)


def _selected(project, user, kind, key):
    """Reuse evidence checks, with a separate allowlist for each draft recipient."""
    pk = _positive(key)
    if kind == "month" and project.stage not in support.HANDLING_STAGES:
        raise PermissionDenied
    data = build_evidence(project, user, kind, pk)
    if kind == "month":
        report = project.monthly_reports.get(pk=pk)
        if report.status != support.REPORT_STATUS.PENDING or project.stage not in ("angel", "graduating"):
            for draft in data["drafts"]:
                draft.update(action="month_notes", label="个人指导笔记")
    if kind == "support":
        req = project.support_requests.get(pk=pk)
        if "support_assign" in support._available(project, user, req):
            # The receiving mentor has not been selected or granted file access.
            data["drafts"].append(
                {
                    "action": "support_assign",
                    "label": "指导事项说明",
                    "text": "请帮助团队梳理当前需要验证的一个问题，建议可执行的下一步，并说明应带回哪些结果供复盘。",
                }
            )
    return data


def _request_task(ev, req, actions):
    if "support_reply" in actions:
        return _selected(ev.project, ev.user, "support", req.pk)
    if "support_feedback" in actions:
        assigned = req.guidance.get(
            mentor=ev.user, withdrawn_at=None, submitted_at=None, material__request=req
        )
        _record(ev, "本次指导说明", assigned.brief)
        _record(
            ev,
            "指导范围",
            f"本次指派 #{assigned.pk} · 材料第 {assigned.material.number} 版"
            + (
                " · 已明确共享附件"
                if assigned.share_attachment and assigned.material.attachment_id
                else " · 未共享附件"
            ),
        )
        if assigned.share_attachment and assigned.material.attachment_id:
            ev.attachments(
                {assigned.material.attachment_id: f"明确共享 · 第 {assigned.material.number} 版"}
            )
        ev.draft(
            "support_feedback",
            "指导反馈",
            "请先选一个最需要验证的假设，记录实际观察与预期的差异，再根据结果决定下一步。",
        )
        return ev.result("单次指导", "仅根据本次说明和明确共享的材料提出建议。请本人核对反馈后再提交。")
    if "support_withdraw" in actions:
        assigned = req.guidance.get(withdrawn_at=None, submitted_at=None, material__request=req)
        _record(ev, "本次指导说明", assigned.brief)
        return ev.result("指导指派", "等待导师反馈。如需调整，请填写学生可见的撤回原因，撤回后再指派。")
    if role(ev.user) != "student":
        raise PermissionDenied
    if "support_supplement" in actions:
        record = req.records.filter(action=support.RECORD_ACTION.RETURN, material__request=req).last()
        if record:
            _record(ev, "文慧补件要求", record.note)
        step = SUPPLEMENT
    elif "support_submit" in actions:
        step = "本条仍是草稿。核对后点「提交中心办理」，文慧才会收到。" + NEED
    else:
        raise PermissionDenied
    _student_guide(ev, step)
    _record(ev, "本人需求", req.description)
    return ev.result("提交支持需求", step)


def _meeting(ev, review, actions):
    notes = [f"复核日期 {review.due_on}"]
    if review.proposed_at:
        notes.extend(
            (
                f"会议时间 {life._time(review.proposed_at)}，{review.location or '地点未填写'}",
                "学生" + ("已确认" if review.student_confirmed_at else "待确认"),
                "项目导师" + ("已确认" if review.director_confirmed_at else "待确认"),
                "文慧" + ("已组织" if review.organized_at else "待组织"),
            )
        )
    _record(ev, review.get_kind_display(), "。".join(notes))
    if "life_review_decide" in actions:
        for report in support.latest_reports(ev.project)[:3]:
            _record(ev, f"{report.month:%Y-%m} 月报第 {report.version} 版", report.progress, "学生自述")
        if review.kind in life.ANGEL_KINDS:
            return "会后由项目导师记录正式评审决定与评审依据。请核对本轮材料和会议结论。"
        return (
            "会后由项目导师记录决定与评审依据。若选择延期，下次复核日期应晚于本次会议日期和当前业务日期。"
        )
    if "life_review_organize" in actions:
        return "学生和项目导师均已确认。请文慧核对当前安排并组织会议，之后由项目导师记录决定。"
    if not review.proposed_at:
        return "请项目导师先填写复核会议时间和地点或线上方式。" + CONFIRM
    return CONFIRM


def _closure(ev):
    graduation = ev.project.reviews.filter(decision=Review.Decision.GRADUATE).last()
    if not graduation:
        raise PermissionDenied
    _record(ev, "导师毕业依据", graduation.rationale)
    outstanding = support.open_requests(ev.project)
    reports = life.unchecked_reports(ev.project)
    for req in outstanding[:8]:
        _record(ev, f"需求 #{req.pk}", req.subject, req.get_status_display())
    for report in reports[:8]:
        _record(ev, f"月报 {report.month:%Y-%m}", f"第 {report.version} 版", report.get_status_display())
    return (
        f"还有 {outstanding.count()} 条未结需求、{len(reports)} 份待处理月报。每类最多展示前 8 项。"
        "有未结事项时请先办完，或由文慧在最终核对意见中亲自写明处置方式，再确认结项。"
    )


def _signing(ev):
    signing = Signing.objects.get(project=ev.project)
    correction = ev.project.signing_corrections.last()
    if correction:
        _record(ev, f"第 {correction.number} 版更正要求", correction.reason)
    for key, label in (("roadmap", "路线图"), ("budget", "资金使用计划"), ("members", "团队成员信息")):
        file = getattr(signing, key)
        if file.project_id != ev.project.pk:
            raise PermissionDenied
        state = "已提交"
        if correction:
            state = "已替换" if getattr(correction, key + "_id") != file.pk else "沿用原件"
        _record(ev, label, file.original_name, state)
    return "逐份核对路线图、资金使用计划和团队成员信息。需更正时退回并说明要求。确认双方实际线下签署后再登记合同，合同日期不能晚于当前日期。"


_ADMIN = {
    "assign_project_mentor": "从已激活的导师中指定项目导师。项目导师负责阶段评审、毕业决定及天使轮月报审批。",
    "transfer_project_mentor": "请选接任导师并填写学生可见的原因。未完成的复核需重新安排并确认，独立的临时指导指派不随之变更。",
    "life_committee_decide": "文慧依据投资委员会集体决定记录结果和依据。准入后的两次正式评审日期可同时登记，或待确定后补登。",
    "life_angel_dates": "按已经确定的安排登记六个月和十二个月正式评审日期，后者应更晚。不要从合同日推算。",
    "life_schedule_followup": "请文慧登记确定的后续复核日期。到期后由项目导师提出会议时间。",
}


def _task(ev, anchor):
    p, user = ev.project, ev.user
    req = None
    if anchor.startswith("request-"):
        req = p.support_requests.get(pk=_positive(anchor.removeprefix("request-")))
    items = [
        item
        for item in presentation.tasks(p, user, loaded_requests=[req] if req else [])
        if presentation.anchor_for(item) == anchor
    ]
    if not items:
        raise PermissionDenied
    actions = {item["key"] for item in items}
    title = items[0]["title"]
    initial = items[0]["form"].initial
    if req:
        return _request_task(ev, req, actions)
    if anchor.startswith("review-"):
        guide = _meeting(ev, p.reviews.get(pk=initial["review_id"]), actions)
    elif anchor.startswith("report-"):
        if "support_month_review" in actions:
            return _selected(p, user, "month", initial["report_id"])
        report = p.monthly_reports.get(pk=initial["report_id"])
        _record(ev, "导师审批意见", report.review_note)
        guide = f"请重交 {report.month:%Y-%m} 月报。" + RESUBMIT
    elif anchor in ("life_schedule_pitch", "life_reschedule_pitch", "life_pitch_decide"):
        pitch = p.pitch_rounds.last()
        if not pitch:
            raise PermissionDenied
        return _selected(p, user, "pitch", pitch.pk)
    elif anchor == "application":
        title, guide = "入孵申请", _application(ev)
    elif anchor == "life_submit_revision":
        pitch = p.pitch_rounds.last()
        if not pitch:
            raise PermissionDenied
        _record(ev, f"第 {pitch.number} 轮评审意见", pitch.rationale)
        guide = REVISE
    elif anchor == "life_submit_signing":
        guide = SIGN
    elif anchor == "life_correct_signing":
        correction = p.signing_corrections.get(pk=initial["correction_id"], corrected_at=None)
        _record(ev, "文慧更正要求", correction.reason)
        guide = SIGN_FIX + " 三份材料分别是三个月技术与商业路线图、资金使用计划和团队成员信息。"
    elif anchor == "support_month_submit":
        guide = f"可提交 {initial['month']:%Y-%m} 月报。" + REPORT
    elif anchor == "support_save_draft":
        guide = NEED
    elif anchor == "life_register_contract":
        guide = _signing(ev)
    elif anchor == "life_close":
        guide = _closure(ev)
    elif anchor in _ADMIN:
        guide = _ADMIN[anchor]
    else:
        raise PermissionDenied
    if role(user) == "student":
        _student_guide(ev, guide)
    else:
        _record(ev, "办理提示", guide, "操作指引")
    return ev.result(title, guide)


def context(project, user, kind, target_id):
    """Project a fresh authorized view, including after role or assignment changes."""
    if not getattr(user, "is_authenticated", False):
        raise PermissionDenied
    try:
        user = User.objects.select_related("demo_account").get(pk=user.pk, is_active=True)
        if kind == "center" and target_id == "overview" and project is None:
            return _center(user)
        if kind == "student" and project is None and target_id == "overview" and role(user) == "student":
            guide = "在工作台点「发起项目」，填写项目名称并创建草稿。" + APPLY
            ev = Evidence(None, user)
            _student_guide(ev, guide)
            return ev.result("学生办事指引", guide)
        if project is None:
            raise PermissionDenied
        p = dashboard.projects_for(user).get(pk=project.pk)
        if kind == "project" and target_id == "overview":
            return _overview(Evidence(p, user))
        if kind == "task" and isinstance(target_id, str):
            return _task(Evidence(p, user), target_id)
        if kind in ("support", "pitch", "month"):
            return _selected(p, user, kind, target_id)
    except ObjectDoesNotExist:
        raise PermissionDenied from None
    raise PermissionDenied


def fallback(data, intent, question):
    """Answer from current UI facts only. Student text is never a policy source."""
    sources = data["sources"]
    hints = {s["label"].removeprefix(GUIDE): s["text"] for s in sources if s["label"].startswith(GUIDE)}
    summary = data["summary"]
    if hints:
        answer = [hints["当前材料与下一步"]]
        if "上传格式" in hints and re.search("格式|大小|多大|附件|文档|后缀|PDF|PPT|MB", question, re.I):
            answer.append(hints["上传格式"])
        if "办理人" in hints and re.search("谁|联系|找哪|老师|交给", question):
            answer.append(hints["办理人"])
        return "\n".join(answer)

    if intent == "management":
        lines = [
            f"{s['label']} · {s['text']}"
            for s in sources
            if s["label"].startswith(("待办 ", "项目阶段分布"))
        ]
        return "\n".join([summary, *lines[:5]])
    if intent == "resources" and any(d["action"] == "support_assign" for d in data["drafts"]):
        return "请核实指导目标，手动选择导师并检查要共享的材料版本。指派后等待反馈，再由文慧确认落实。"
    if intent == "resources" or re.search("预约|落实|批准|协调", question):
        status = next((s["text"] for s in sources if s["label"].endswith("办理状态")), None)
        if status:
            return f"当前记录为「{status}」。回复或批准不代表资源已落实。{summary}"
    if intent == "pitch":
        outline = next((d["text"] for d in data["drafts"] if d["action"] == "pitch_notes"), "")
        if outline:
            return f"{summary}\n建议会前核对\n{outline}"
    if intent == "guidance":
        brief = next((s["text"] for s in sources if s["label"] == "本次指导说明"), None)
        if brief:
            return f"本次指导说明摘录\n{brief[:150]}\n建议请团队选一个关键假设做小范围测试，记录预期、实际结果和差异。"
    if intent == "month":
        draft = next(
            (d for d in data["drafts"] if d["action"] in ("month_notes", "support_month_review")), None
        )
        if draft:
            plan = next((s["text"] for s in sources if s["label"].endswith("· 下月计划")), "")
            next_step = f"\n本期填写的下月计划摘录\n{plan[:150]}" if plan else ""
            return f"{summary}{next_step}\n可追问学生\n{draft['text']}"
    return summary
