"""Published, stage-scoped source passages for the student assistant."""

import re
import unicodedata
from hashlib import sha256
from heapq import nlargest
from pathlib import Path
from types import SimpleNamespace

from django import forms
from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied, ValidationError
from django.core.paginator import Paginator
from django.db import IntegrityError, transaction
from django.http import Http404
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone
from django.views.decorators.debug import sensitive_post_parameters
from django.views.decorators.http import require_http_methods

from .accounts import role_context
from .agent_files import extract_text
from .core import CENTER, STAGES, is_demo, role, validate_file
from .knowledge_models import KnowledgeChunk, KnowledgeDocument

STATUS = KnowledgeDocument.Status
MAX_BODY = 50_000
CHUNK_LENGTH = 320
FILE_FORMATS = (".txt", ".md", ".pdf", ".docx", ".pptx")


class DocumentForm(forms.Form):
    title = forms.CharField(
        label="资料标题",
        max_length=120,
        widget=forms.TextInput(attrs={"placeholder": "如「入孵申请材料要求」"}),
    )
    stage = forms.ChoiceField(
        label="适用阶段", required=False, choices=KnowledgeDocument._meta.get_field("stage").choices
    )
    file = forms.FileField(
        label="上传资料",
        required=False,
        widget=forms.FileInput(attrs={"accept": ",".join(FILE_FORMATS)}),
        help_text="上传 TXT、MD、文字型 PDF、DOCX 或 PPTX，最大 12 MB。只保存预览文字，不保存原件。",
    )
    text = forms.CharField(
        label="粘贴正文",
        max_length=MAX_BODY,
        required=False,
        widget=forms.Textarea(
            attrs={"rows": 6, "placeholder": "也可以直接粘贴学生可查阅的制度、材料清单或格式说明。"}
        ),
        help_text="文件和正文任选一种。可粘贴最多 5 万字。",
    )

    def clean_title(self):
        title = " ".join(self.cleaned_data["title"].split())
        if not title:
            raise ValidationError("请填写资料标题。")
        return title

    def clean(self):
        data = super().clean()
        if self.errors:
            return data
        upload, body = data.get("file"), data.get("text")
        if bool(upload) == bool(body):
            raise ValidationError("请上传一份文件或粘贴正文，两种方式任选一种。")
        data["source_name"] = data["warning"] = ""
        if upload:
            name = validate_file(upload)
            suffix = Path(name).suffix.lower()
            if suffix not in FILE_FORMATS:
                raise ValidationError("请改用文字型 PDF、DOCX、PPTX、UTF-8 编码的 TXT 或 MD 文件。")
            data["source_name"] = name
            if suffix in (".txt", ".md"):
                try:
                    body = upload.read(MAX_BODY * 4 + 4).decode("utf-8-sig").strip()
                except UnicodeDecodeError as exc:
                    raise ValidationError("文件文字无法读取，请使用 UTF-8 编码或直接粘贴正文。") from exc
                if len(body) > MAX_BODY or upload.size > MAX_BODY * 4 + 3:
                    raise ValidationError("正文超过 5 万字，请拆分后上传。")
            else:
                parts, data["warning"] = extract_text(SimpleNamespace(original_name=name, file=upload))
                if not parts:
                    raise ValidationError(
                        "未提取到可核对的文字。扫描件、加密或损坏文件请先转为可读文本，或粘贴正文。"
                    )
                data["parts"] = parts
        if body:
            data["parts"] = [("正文", body)]
        if (
            not data.get("parts")
            or any(re.search(r"[\x00-\x08\x0b\x0c\x0e-\x1f]", text) for _, text in data["parts"])
            or not any(any(char.isalnum() for char in text) for _, text in data["parts"])
        ):
            raise ValidationError("没有可用的正文，请检查文件内容和编码。")
        return data


def _segments(parts):
    """Cut on sentence boundaries where possible and keep the original page locator."""
    for locator, text in parts:
        start = 0
        number = 0
        text = text.strip()
        while start < len(text):
            end = min(start + CHUNK_LENGTH, len(text))
            if end < len(text):
                cutoff = max(text.rfind(ch, start + CHUNK_LENGTH // 2, end) for ch in "。！？；\n")
                if cutoff >= start:
                    end = cutoff + 1
            quote = text[start:end].strip()
            start = end
            if quote:
                number += 1
                yield f"{locator} · 第 {number} 段", quote


@transaction.atomic
def _save(user, data):
    key = {"title": data["title"], "stage": data["stage"]}
    current = KnowledgeDocument.objects.select_for_update().filter(**key).order_by("-version").first()
    doc = KnowledgeDocument.objects.create(
        **key,
        version=current.version + 1 if current else 1,
        source_name=data["source_name"],
        warning=data["warning"],
        created_by=user,
    )
    KnowledgeChunk.objects.bulk_create(
        [
            KnowledgeChunk(document=doc, number=i, location=location, text=quote)
            for i, (location, quote) in enumerate(_segments(data["parts"]), 1)
        ]
    )
    return doc


def _document(raw):
    if not re.fullmatch("[1-9][0-9]{0,17}", raw or ""):
        raise Http404
    return get_object_or_404(KnowledgeDocument, pk=int(raw))


@transaction.atomic
def _change(user, doc, action, confirmed):
    # All writers lock a title/stage's editions in the same order. A draft
    # cannot resurrect a superseded policy, even from a previously opened tab.
    family = list(
        KnowledgeDocument.objects.select_for_update()
        .filter(title=doc.title, stage=doc.stage)
        .order_by("-version")
    )
    current = next((edition for edition in family if edition.pk == doc.pk), None)
    if not current:
        raise Http404
    now = timezone.now()
    if action == "publish":
        if current.status != STATUS.DRAFT or family[0].pk != current.pk:
            raise ValidationError("版本已变化。请打开最新草稿，重新核对后再发布。")
        if not confirmed:
            raise ValidationError("请先确认预览中的内容适合向学生公开。")
        if not current.chunks.exists():
            raise ValidationError("没有可发布的资料正文。")
        KnowledgeDocument.objects.filter(
            title=current.title, stage=current.stage, status=STATUS.PUBLISHED
        ).update(status=STATUS.WITHDRAWN, withdrawn_at=now, withdrawn_by=user)
        current.status = STATUS.PUBLISHED
        current.published_at, current.published_by = now, user
        current.save(update_fields=["status", "published_at", "published_by"])
        return "已发布。学生助手可以引用这个版本。"
    if action == "withdraw" and current.status == STATUS.PUBLISHED:
        current.status = STATUS.WITHDRAWN
        current.withdrawn_at, current.withdrawn_by = now, user
        current.save(update_fields=["status", "withdrawn_at", "withdrawn_by"])
        return "已撤下。学生助手后续不再引用这个版本。"
    raise ValidationError("该版本已变化，请刷新后重试。")


@login_required
@require_http_methods(["GET", "POST"])
@sensitive_post_parameters("text")
def manage(request):
    if role(request.user) not in CENTER or is_demo(request.user):
        raise PermissionDenied
    context = role_context(request.user)
    document = None
    form = DocumentForm()
    status = 200
    if request.method == "POST":
        action = request.POST.get("action")
        if action == "save":
            form = DocumentForm(request.POST, request.FILES)
            if form.is_valid():
                try:
                    document = _save(request.user, form.cleaned_data)
                except IntegrityError:
                    form.add_error(None, "同名版本刚有更新，请检查最新资料后再保存。")
                else:
                    messages.success(request, "已保存草稿。核对下方文字后，才能发布给学生。")
                    return redirect(f"{reverse('knowledge')}?doc={document.pk}#preview")
            status = 400
        else:
            document = _document(request.POST.get("document_id"))
            try:
                notice = _change(request.user, document, action, request.POST.get("confirm") == "on")
            except ValidationError as error:
                messages.error(request, error.messages[0])
                status = 409
            else:
                messages.success(request, notice)
                return redirect(f"{reverse('knowledge')}?doc={document.pk}#preview")
    elif request.GET.get("doc"):
        document = _document(request.GET.get("doc"))
    elif request.GET.get("revise"):
        previous = _document(request.GET.get("revise"))
        context["revising"] = previous
        form = DocumentForm(initial={"title": previous.title, "stage": previous.stage})
    docs = KnowledgeDocument.objects.all()
    query = request.GET.get("q", "").strip()[:120]
    filtered = docs.filter(title__icontains=query) if query else docs
    page = Paginator(filtered.select_related("created_by"), 10).get_page(request.GET.get("page"))
    if document:
        family = docs.filter(stage=document.stage, title=document.title)
        context["latest"] = not family.filter(version__gt=document.version).exists()
        context["active"] = family.filter(status=STATUS.PUBLISHED).first()
    context.update(
        document=document,
        form=form,
        page=page,
        q=query,
        live_count=docs.filter(status=STATUS.PUBLISHED).count(),
    )
    return render(request, "knowledge.html", context, status=status)


# Demonstration text never enters the formal library or its database tables.
_DEMO = (
    (
        "",
        "上传文件格式与大小",
        "每个附件最多 12 MB。支持 PDF、PPT、PPTX、DOC、DOCX、XLSX、TXT、MD、CSV、JPG、JPEG 和 PNG。请同时核对当前表单指定的材料种类。",
    ),
    (
        "draft",
        "入孵申请材料",
        "申请入孵时，请填写希望中心提供的支持，上传入孵 PPT 和团队材料。保存草稿并核对后，再点击「确认提交申请」。",
    ),
    (
        "revision",
        "Pitch 复评补件",
        "根据上轮会议意见填写补件说明，上传一份补交材料。如有需要，可再上传一份。",
    ),
    (
        "passed",
        "签署材料",
        "请提交三个月技术与商业路线图、资金使用计划和团队成员信息。被退回时，只需替换被要求更正的文件。",
    ),
    ("pre", "预孵化月报", "按报告月份填写项目进展、下月计划，可选上传月报附件。合同期内漏交的月份可以补报。"),
    (
        "angel",
        "天使轮月报",
        "月报要填写报告月份、项目进展与下月计划，附件选填。若项目导师未通过，请按原月份修改并重交。",
    ),
    (
        "",
        "支持需求办理",
        "在项目中填写场地、设备或导师指导等需求。保存草稿后仍需点击「提交中心办理」。收到进展回复不代表资源已落实。",
    ),
)


def _scope(user, stage):
    if role(user) != "student" or (stage and stage not in STAGES):
        return None
    if is_demo(user):
        return "demo" if user.demo_account.key == "student" else None
    return "formal"


def revision(user, stage):
    """A revoked policy invalidates prior answers, even after the last edition is removed."""
    scope = _scope(user, stage)
    if not scope:
        return ""
    stamp = sha256(f"{scope}:{stage or ''}".encode())
    if scope == "demo":
        stamp.update(repr(_DEMO).encode())
    else:
        changes = (
            KnowledgeDocument.objects.filter(
                stage__in=("", stage or ""),
                published_at__isnull=False,
            )
            .order_by("pk")
            .values_list("pk", "version", "status")
        )
        for change in changes:
            stamp.update(repr(change).encode())
    return stamp.hexdigest()


def _passages(scope, stage):
    if scope == "demo":
        for index, (key, title, text) in enumerate(_DEMO, 1):
            if not key or key == stage:
                yield f"demo-{index}", key, title, "演示资料（虚构） · 第 1 版 · 第 1 段", text
        return
    rows = (
        KnowledgeChunk.objects.filter(
            document__stage__in=("", stage or ""),
            document__status=STATUS.PUBLISHED,
            document__published_at__isnull=False,
            document__withdrawn_at__isnull=True,
        )
        .order_by("-document_id", "number")
        .values_list(
            "pk",
            "document__stage",
            "document__title",
            "document__version",
            "document__warning",
            "location",
            "text",
        )
    )
    for pk, key, title, version, warning, location, text in rows.iterator(chunk_size=256):
        label = f"第 {version} 版{'（节选）' if warning else ''} · {location}"
        yield f"kb-{pk}", key, title, label, text


# Keep broad questions such as “要交什么” useful without letting a common verb
# match an unrelated request about e.g. a travel or reimbursement policy.
_FILE_DETAILS = (
    re.compile(r"格式|扩展名|后缀|文件类型|pdf|docx?|pptx?|xlsx|jpg|jpeg|png|表格"),
    re.compile(r"大小|体积|多大|容量|(?<![a-z])mb(?![a-z])|兆"),
    re.compile("模板|样表|范本|样例"),
)
_INTENTS = (
    *_FILE_DETAILS,
    re.compile("上传|提交|材料|附件|文件|清单|要交|补交|补件|资料"),
    re.compile("截止|什么时候|几号|日期|期限|时间|最晚|上限"),
)
_FILLER = re.compile(
    "请问|您好|你好|同学|老师|请教|告诉|帮忙|我们|我的|现在|当前|这一步|这个|阶段|本轮|学生|团队|项目|"
    "需要|应该|要求|可以|能否|怎么|如何|是否|什么|哪些|相关|规定|流程|说明|一下|办理|支持|确认|填写|"
    "允许|多少|怎样|种类|有没有|还要|我|的|是|要|吗|呢|了|有"
)

# An application checklist alone must not answer a question about grants.
# A matched topic is required in the same passage or its document title.
_REIMBURSE = "报销|报账|报帐|报支|核销"
_GRANT = "补贴|补助|津贴|资助"
_CREDIT = "学分|课程积分"
_DEPOSIT = "押金|保证金|担保金"
_MONEY = rf"(?:{_GRANT}|{_REIMBURSE}|{_DEPOSIT}|奖励|奖金|收费|拨款|经费|退款|赔偿)"
_POLICY_TOPICS = tuple(
    re.compile(group)
    for group in (
        _REIMBURSE,
        _GRANT,
        _DEPOSIT,
        "休学|停学",
        "退学|退校",
        "在籍|学籍",
        "外校|非本校|校外学生",
        "毕业生|已毕业",
        "留学生|国际学生",
        "逾期|过期|超期",
        "经费|拨款|项目资金|资金支持",
        _CREDIT,
        "收费|费用|付费|缴费|差旅费|住宿费|交通费|餐费",
        "退款|退费|退还费用",
        "奖励|奖金|奖项",
        "处罚|惩罚|处分|惩戒|违规处理",
        "赔偿|赔付|赔款",
        "豁免|免除|免交|免缴|免审|减免",
        "持股|股权|占股|股份",
        "差旅|出差",
        "住宿|酒店",
        "交通费|车费|机票",
        "餐费|餐饮",
        "发票|票据",
    )
)
_NUM = r"(?:[零一二三四五六七八九十百千万两半]+|\d+(?:\.\d+)?[千万]?)"
# A question asking for a specific limit, date, amount or ratio also needs
# evidence of that fact in the excerpt itself. Titles cannot establish values.
_POLICY_FACTS = (
    (
        re.compile(
            "截止|截至|期限|时限|最晚|何时|多久|什么时候|多长时间|(?:几|多少)个?(?:工作日|自然日|天|日|号|月|周|小时)"
        ),
        re.compile(
            rf"长期有效|随时|不限期|另行通知|月底|月末|月初|(?:周|星期)[一二三四五六日天]|"
            rf"{_NUM}\s*个?\s*(?:工作日|自然日|天|小时|分钟|周|月|日|号|年)|\d{{1,2}}:\d{{2}}|\d{{4}}-\d{{1,2}}-\d{{1,2}}"
        ),
    ),
    (
        re.compile(
            rf"多少钱|多少元|金额|额度|限额|多少{_MONEY}|{_MONEY}(?:最多|最高|有|是|能拿|能领)?"
            r"多少(?!个?(?:工作日|自然日|天|日|号|月|周|小时|%))"
        ),
        re.compile(rf"免费|不收费|不收取|无上限|另行核定|[￥¥]\s*{_NUM}|{_NUM}\s*(?:元|块钱|人民币)"),
    ),
    (
        re.compile("比例|百分之|百分比|占股多少|持股多少|几个点"),
        re.compile(rf"百分之\s*{_NUM}|{_NUM}\s*%|[一二三四五六七八九十]成|全额|减半"),
    ),
    (
        re.compile(rf"(?:几|多少)个?(?:{_CREDIT})|(?:{_CREDIT}).{{0,6}}(?:多少|几个|几分)"),
        re.compile(rf"{_NUM}\s*个?(?:学分|课程积分|分(?!钟))|不计入|不予认定"),
    ),
)


def _normalize(value):
    return unicodedata.normalize("NFKC", value).lower()


def is_policy_question(question):
    """Use the same triggers for retrieval and for disabling procedural fallbacks."""
    text = _normalize(question)
    return (
        any(topic.search(text) for topic in _POLICY_TOPICS)
        or any(wanted.search(text) for wanted, _ in _POLICY_FACTS)
        or bool(re.search("制度|校规|政策|条例|最多几|特殊|例外|能否免", text))
    )


def _query(question):
    cleaned = _normalize(question[:400])
    intents = []
    for pattern in _INTENTS:
        if pattern.search(cleaned):
            intents.append(pattern)
            cleaned = pattern.sub(" ", cleaned)
    terms = set()
    for word in re.findall(r"[\u3400-\u9fff]+|[a-z0-9]+", _FILLER.sub(" ", cleaned)):
        if word.isascii():
            if len(word) > 1 and not word.isdigit():
                terms.add(word)
        else:
            for size in (2, 3, 4):
                terms.update(word[i : i + size] for i in range(len(word) - size + 1))
    return terms, intents


def retrieve(user, stage, question, limit=4):
    """Rank verbatim excerpts by Chinese phrase, title, intent and stage match."""
    scope = _scope(user, stage)
    if not scope or not question or limit <= 0:
        return []
    terms, intents = _query(question)
    details = [intent for intent in intents if intent in _FILE_DETAILS]
    normalized = _normalize(question)
    topics = [pattern for pattern in _POLICY_TOPICS if pattern.search(normalized)]
    facts = [evidence for wanted, evidence in _POLICY_FACTS if wanted.search(normalized)]
    if not terms and not intents and not topics and not facts:
        return []

    def ranked():
        for source, key, title, location, text in _passages(scope, stage):
            heading, body = _normalize(title), _normalize(text)
            passage = heading + " " + body
            # "附件格式" should not match a passage just because it mentions
            # an attachment. Require evidence of a requested format, size or template.
            if details and not any(pattern.search(passage) for pattern in details):
                continue
            if any(not topic.search(passage) for topic in topics):
                continue
            if any(not evidence.search(body) for evidence in facts):
                continue
            # Exact longer phrases outweigh scattered two-character overlaps.
            overlap = sum((len(term) - 1) * (3 * (term in heading) + 2 * (term in body)) for term in terms)
            intent_hits = sum(bool(pattern.search(passage)) for pattern in intents)
            if not topics and ((terms and not overlap) or (not terms and not intent_hits and not facts)):
                continue
            score = overlap + 4 * intent_hits + 2 * bool(key) + 2 * len(topics) + len(facts)
            yield score, {"id": source, "label": f"{title} · {location}", "text": text}

    hits = nlargest(min(limit, 8), ranked(), key=lambda hit: hit[0])
    return [source for score, source in hits if score * 2 >= hits[0][0]]
