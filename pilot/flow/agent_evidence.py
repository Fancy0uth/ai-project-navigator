"""Project one authorized, actionable matter into evidence and editable rule drafts."""

import re
from datetime import timedelta

from django.core.exceptions import PermissionDenied

from . import support
from .agent_files import extract_text
from .core import Attachment, is_project_mentor, role, same_space
from .life_models import Application
from .support_models import SupportRecord, SupportRequest


class Evidence:
    def __init__(self, project, user):
        self.project = project
        self.user = user
        self.sources = []
        self.checks = []
        self.drafts = []
        self.warnings = []

    def add(self, label, text):
        source = {"id": f"s{len(self.sources) + 1}", "label": label, "text": text}
        self.sources.append(source)
        return source

    def row(self, label, state, source, quote=None, value=None):
        quote = quote or source["text"][:110]
        self.checks.append(
            {
                "label": label,
                "value": value or quote,
                "state": state,
                "source": source["id"],
                "quote": quote,
            }
        )

    def draft(self, action, label, text):
        self.drafts.append({"action": action, "label": label, "text": text})

    def attachments(self, files):
        """Restrict even explicitly linked versions to the normal download scope."""
        documents = []
        visible = support.visible_attachments(
            Attachment.objects.filter(project=self.project, pk__in=files),
            self.user,
        ).order_by("pk")
        for item in visible:
            title = f"{files[item.pk]} · {item.original_name}"
            parts, warning = extract_text(item)
            for location, text in parts:
                documents.append(self.add(f"{title} · {location}", text))
            if warning:
                self.warnings.append(self.add(f"{title} · 读取状态", warning))
        return documents

    def result(self, title, summary, watch=""):
        if self.warnings:
            self.row("附件状态", "未核对", self.warnings[0])
            summary += " 有附件未完整读取，请查看原件。"
        return {
            "title": title,
            "summary": summary,
            "sources": self.sources,
            "checks": self.checks,
            "drafts": self.drafts,
            "watch_suggestion": watch,
        }


def _find(sources, pattern):
    """Choose an exact, inspectable excerpt. A keyword hit is never proof of completion."""
    for source in sources:
        match = re.search(pattern, source["text"])
        if match:
            return source, match.group()
    return None


# These patterns locate text for manual review. Never infer missing information
# from a file we could not read, or mistake a teacher's question for an answer.
_NUMBER = r"[零一二三四五六七八九十百两\d]{1,8}"
_HOUR = _NUMBER + r"(?:\s*[点时](?:半|\d{1,2}分?)?|[:：]\d{2})"
_VENUE = {
    "日期": (rf"{_NUMBER}\s*月\s*{_NUMBER}\s*[日号]?|\d{{4}}[-/.]\d{{1,2}}[-/.]\d{{1,2}}", r"日期|哪天|时间"),
    "起止时间": (
        rf"(?:上午|下午|晚上)?[ \t]{{0,3}}{_HOUR}\s*(?:至|到|[-~—～])\s*(?:上午|下午|晚上)?[ \t]{{0,3}}{_HOUR}",
        r"时段|起止|几点|时间",
    ),
    "人数": (
        rf"{_NUMBER}\s*(?:名(?:同学|学生|成员|老师)|位(?:同学|学生|成员|老师)?|人)",
        r"人数|多少人|几人|规模",
    ),
    "设备要求": (
        r"[^，。！？；\n]{0,18}(?:投影|音响|话筒|白板|显示屏|设备|幕布)[^，。！？；\n]{0,22}",
        r"设备|投影|音响|话筒|白板|显示屏|幕布",
    ),
}


def _venue(ev, texts, question):
    pending = []
    for label, (pattern, asked) in _VENUE.items():
        hit = _find(texts, pattern)
        relevant = not question or re.search(asked, question["text"])
        if hit:
            src, quote = hit
            uncertain = re.search(r"待定|待确认|不确定|没定|未定|确认中|还在确认|没商量|还不清楚", quote)
            ev.row(label, "待确认" if uncertain else "原文提及", src, quote)
            if uncertain and relevant:
                pending.append("是否需要场地方提供投影设备" if "投影" in quote else label)
        elif relevant:
            pending.append(label)
    return pending


def _support(ev, target_id):
    req = ev.project.support_requests.filter(pk=target_id, submitted_at__isnull=False).first()
    if not req or req.status not in (SupportRequest.Status.SUBMITTED, SupportRequest.Status.HANDLING):
        raise PermissionDenied
    action = SupportRecord.Action
    # Only submit/supplement records make a material public. Draft saves may
    # increment material.number many times before the first formal submission.
    records = req.records.filter(material__request=req).select_related("material")
    original = records.filter(action=action.SUBMIT).first()
    if not original or "support_reply" not in support._available(ev.project, ev.user, req):
        raise PermissionDenied
    submitted = list(records.filter(action__in=(action.SUBMIT, action.SUPPLEMENT)).order_by("-pk")[:3])
    latest = submitted[0].material
    if req.materials.order_by("-number").values_list("pk", flat=True).first() != latest.pk:
        raise PermissionDenied
    materials = {row.material_id for row in submitted}
    if original.material_id not in materials:
        submitted.append(original)
        materials.add(original.material_id)
    student_texts = []
    files = {}
    sources = {}
    for row in submitted:
        version = f"材料第 {row.material.number} 版"
        if row.material.attachment_id:
            files[row.material.attachment_id] = version
        if row.action == action.SUPPLEMENT and (row.note or row.material.note):
            src = ev.add(f"{version} · 补充说明", row.note or row.material.note)
            student_texts.append(src)
            sources[row.material_id] = src
    initial = ev.add(f"材料第 {original.material.number} 版 · 需求原文", req.description)
    student_texts.append(initial)

    question = None
    for row in (
        records.filter(
            material_id__in=materials,
            action__in=(action.RETURN, action.REPLY, action.FEEDBACK, action.APPROVE, action.REQUIRE),
        )
        .order_by("action", "-pk")
        .distinct("action")
    ):
        if not row.note:
            continue
        src = ev.add(f"材料第 {row.material.number} 版 · {row.get_action_display()}", row.note)
        if row.action == action.RETURN:
            question = src
            ev.row("上次追问", "待对照", src)
        elif row.action in (action.REPLY, action.FEEDBACK):
            ev.row("上次进展" if row.action == action.REPLY else "导师反馈", "记录", src)
    if latest.pk in sources:
        ev.row("本次补件", "学生自述", sources[latest.pk])
    else:
        ev.row("申请内容", "学生自述", initial)
    status = req.get_status_display()
    approved = False
    if req.requires_approval:
        approved = records.filter(material=latest, action=action.APPROVE).exists()
        status += " · " + ("当前版本已正式批准" if approved else "当前版本待正式审批")
    status_src = ev.add(f"需求 #{req.pk} · 材料第 {latest.number} 版 · 办理状态", status)
    ev.row("当前状态", "系统记录", status_src)
    docs = ev.attachments(files)
    summary = (
        "请对照本次补件和原需求，确认还有哪些条件需要协调。"
        if question
        else "请先核对需求条件，再决定是否需要学生补充。"
    )
    pending = []
    count_change = ""
    if req.category == SupportRequest.Category.VENUE:
        # Count and equipment in a replaced attachment must not override
        # current answers. Older attachments stay available as history.
        current_docs = [doc for doc in docs if doc["label"].startswith(f"材料第 {latest.number} 版 · ")]
        pending = _venue(ev, student_texts + current_docs, question)
        attendance = _VENUE["人数"][0]
        current = _find(student_texts[:1], attendance)
        before = _find(student_texts[1:], attendance)
        if current and before and current[1].replace(" ", "") != before[1].replace(" ", ""):
            ev.row("此前人数", "有差异", *before)
            count_change = "本次人数与此前记录不同，请核对场地容量。"
    if pending and not ev.warnings:
        missing = "、".join(pending)
        summary = f"建议核对{missing}。场地仍需协调确认。"
        ev.draft(
            "support_return",
            "要求补件",
            f"同学你好，为便于协调场地，请确认{missing}。如有调整，请以本次说明为准。",
        )
    elif ev.warnings:
        summary = "请先核实附件内容，避免重复要求学生提供已有信息。"
    if req.requires_approval and not approved:
        reply = "已收到本次材料，当前版本还需正式审批。具体安排请以后续办理结果为准。"
    elif req.category == SupportRequest.Category.VENUE:
        reply = "已收到场地需求。具体时间、地点和设备安排还需协调，请等后续确认。"
    elif req.category == SupportRequest.Category.MENTOR:
        reply = "已收到指导需求。后续安排和反馈将在本条需求中更新，请留意办理进展。"
    else:
        reply = "已收到本次需求材料。后续进展将在本条需求中更新，具体安排以确认结果为准。"
    ev.draft("support_reply", "回复办理进展", reply)
    return ev.result("需求核对", count_change + summary)


_PITCH_TOPICS = (
    ("访谈样本", r"样本|访谈|问卷|受访者", "访谈对象是如何选出的？哪些反馈会改变方案？"),
    (
        "付费验证",
        r"付费|付款|支付|收费|订单|试用意愿",
        "如何区分表达意愿、实际试用和真实付款？能否展示相应记录？",
    ),
    (
        "成本依据",
        r"预算|成本|报价|单价|费用|估算",
        "哪些金额有实际报价，哪些仍是估算？假设变化会怎样影响方案？",
    ),
    ("验证结果", r"原型|测试|试验|验证结果", "哪些结果能说明改动有效？下一轮会怎样验证？"),
)


def _pitch(ev, target_id):
    project = ev.project
    current = project.pitch_rounds.last()
    if (
        project.stage not in ("submitted", "pitch")
        or not current
        or current.pk != target_id
        or current.decision
    ):
        raise PermissionDenied
    previous = project.pitch_rounds.filter(number=current.number - 1).first()
    previous_text = previous.rationale if previous else ""
    if previous_text:
        src = ev.add(f"第 {previous.number} 轮 · 会议意见", previous_text)
        ev.row("上轮要求", "待对照", src)
    version = f"第 {current.number} 轮"
    texts = []
    if current.student_note:
        note = ev.add(f"{version} · 补件说明", current.student_note)
        ev.row("本轮说明", "学生自述", note)
        texts.append(note)
    elif current.number == 1:
        application = Application.objects.filter(project=project, submitted_at__isnull=False).first()
        if application and application.support:
            detail = ev.add(f"{version} · 申请支持诉求", application.support)
            ev.row("申请诉求", "学生自述", detail)
            texts.append(detail)
    files = {item.pk: version for item in current.materials.filter(project=project)}
    docs = ev.attachments(files)
    if not ev.sources:
        raise PermissionDenied
    questions = []
    for label, pattern, follow in _PITCH_TOPICS:
        # A matched excerpt is a pointer for review, not a formal verification.
        hit = _find(docs + texts, rf"[^。\n；]{{0,40}}(?:{pattern})[^。\n；]{{0,55}}")
        relevant = bool(re.search(pattern, previous_text))
        if hit:
            ev.row(label, "待核实", *hit)
        if relevant or (not previous and hit):
            questions.append(follow)
    if not ev.checks and docs:
        ev.row("本轮材料", "正文摘录", docs[0])
    if not questions:
        questions = [
            "对照上轮要求，本次新增了哪些可核实的证据？"
            if previous
            else "团队期望解决谁的什么问题？有哪些直接观察？",
            "目前最不确定的假设是什么，团队打算如何验证？",
        ]
    if ev.warnings:
        questions.insert(0, "会前先人工查看未核对的附件，再决定是否需要追问。")
    ev.draft("pitch_notes", "会前提纲", "\n".join(f"{i}. {q}" for i, q in enumerate(questions[:3], 1)))
    return ev.result(
        "Pitch 备会",
        f"{version}材料与上轮要求已并列，请核实证据是否回应原问题。"
        if previous
        else "首轮备会，先看团队的验证方法与支持诉求。",
    )


def _month(ev, target_id):
    project = ev.project
    report = project.monthly_reports.filter(pk=target_id).first()
    if not report or project.monthly_reports.filter(month=report.month, version__gt=report.version).exists():
        raise PermissionDenied
    month = report.month
    last_month = (month.replace(day=1) - timedelta(days=1)).replace(day=1)
    prior = project.monthly_reports.filter(month=last_month).order_by("-version").first()
    revision = project.monthly_reports.filter(month=month, version=report.version - 1).first()
    version = f"{month:%Y-%m} · 第 {report.version} 版"
    progress = ev.add(f"{version} · 当月进展", report.progress)
    next_steps = ev.add(f"{version} · 下月计划", report.next_steps)
    if prior and prior.next_steps:
        plan = ev.add(f"{last_month:%Y-%m} · 第 {prior.version} 版 · 下月计划", prior.next_steps)
        ev.row("上月计划", "计划", plan)
        if prior.review_note:
            ev.add(f"{last_month:%Y-%m} · 第 {prior.version} 版 · 导师意见", prior.review_note)
    if revision:
        previous_version = f"{month:%Y-%m} · 第 {revision.version} 版"
        if revision.review_note:
            comment = ev.add(f"{previous_version} · 上次审批意见", revision.review_note)
            ev.row("上轮意见", "待对照", comment)
        ev.add(f"{previous_version} · 原进展", revision.progress)
        ev.add(f"{previous_version} · 原计划", revision.next_steps)
    ev.row("本月进展", "学生自述", progress)
    ev.row("下月计划", "计划", next_steps)
    if report.review_note:
        current_note = ev.add(f"{version} · 本版审批意见", report.review_note)
        ev.row("本版意见", "已记录", current_note)
    if report.attachment_id:
        ev.attachments({report.attachment_id: version})
    summary = (
        "请对照上月计划与本月实际结果，区分已经完成的工作和下月目标。"
        if prior
        else f"未找到 {last_month:%Y-%m} 的月报。本次先核对本月进展和下月目标。"
    )
    if revision:
        summary = "这是同月重交版本，请优先对照上次审批意见。" + summary
    if "独立" in report.progress and "提示" in report.progress:
        observed = _find([progress], rf"{_NUMBER}\s*人[^\n。；]{{0,12}}独立完成[^\n。；]{{0,35}}")
        if observed:
            ev.row("独立完成", "学生自述", *observed)
        draft = (
            "你们已经区分了独立完成和得到提示后完成的情况。用户为什么需要提示？下一轮准备如何验证调整是否有效？"
        )
    elif "招募" in report.progress and "访谈" in report.progress:
        recruited = _find([progress], rf"招募(?:了)?\s*{_NUMBER}\s*[名人位]")
        interviewed = _find([progress], rf"{_NUMBER}\s*(?:人|次|名)\s*(?:完成(?:了)?)?(?:有效)?访谈")
        if recruited and interviewed and interviewed[1] not in recruited[1]:
            ev.row("招募人数", "学生自述", *recruited)
            ev.row("实际访谈", "待核实", *interviewed)
            draft = "这轮访谈中，哪一项具体观察改变了你们的计划？下一轮准备怎样验证这项调整？"
        else:
            draft = "请区分招募人数和有效访谈次数。这轮哪些观察影响了后续计划？"
    elif prior:
        draft = "请对照上月计划，指出最能说明本月进展的一项实际结果。下月准备如何验证下一步调整是否有效？"
    else:
        draft = "请说明本月最重要的一项实际观察，以及下月准备如何验证它，重点记录结果和仍未解决的问题。"
    ev.draft("support_month_review", "指导意见", draft)
    watch = "下月核对这项计划的实际结果和依据。\n" + report.next_steps[:110]
    return ev.result("月报核对", summary, watch)


def build_evidence(project, user, kind, target_id):
    """Require a matching role, project, target and current business state."""
    if not same_space(project, user) or project.stage == "draft":
        raise PermissionDenied
    ev = Evidence(project, user)
    if kind == "support" and role(user) == "wenhui":
        return _support(ev, target_id)
    if kind == "pitch" and role(user) == "xiaoya":
        return _pitch(ev, target_id)
    if kind == "month" and is_project_mentor(project, user):
        return _month(ev, target_id)
    raise PermissionDenied
