"""Private conversation per matter. All writes require a separate, explicit human action."""

import hashlib
import json
import re
from dataclasses import dataclass
from uuid import uuid4

from django.conf import settings
from django.contrib.auth.models import User
from django.core import signing
from django.core.exceptions import ObjectDoesNotExist, PermissionDenied, ValidationError
from django.db import transaction
from django.http import JsonResponse, StreamingHttpResponse
from django.views.decorators.debug import sensitive_post_parameters
from django.views.decorators.http import require_POST

from . import chat_agents as agents
from . import chat_context, chat_provider, inquiries, knowledge
from .chat_models import Conversation
from .core import current_day, is_demo, role, visible_projects

STALE = "事项、资料或对话已有更新，请重新载入对话。"
NO_ACCESS = "无法查看这条事项，请刷新页面后核对账号与权限。"
MAX_TURNS = 12
BINDING = "pilot.chat.draft.v1"
EDITABLE = {
    "support_return": "request_id",
    "support_reply": "request_id",
    "support_assign": "request_id",
    "support_feedback": "request_id",
    "support_month_review": "report_id",
}


@dataclass
class Matter:
    user: User
    project: object
    kind: str
    target: str
    data: dict
    scope: str
    snapshot: str
    online: bool


def _matter(uid, pk, kind, target, version):
    if not settings.PILOT_ASSISTANTS or not uid or not re.fullmatch("[a-zA-Z0-9_-]{1,72}", target):
        raise PermissionDenied
    user = User.objects.select_related("demo_account").get(pk=uid, is_active=True)
    actor = role(user)
    if not actor:
        raise PermissionDenied
    project = None
    if pk is not None:
        project = visible_projects(user).select_related("student__demo_account").get(pk=pk)
        if str(project.version) != version:
            raise ValidationError("项目有新记录，请刷新项目页再继续。")
        if actor == "student" and project.stage == "closed":
            raise PermissionDenied
    data = chat_context.context(project, user, kind, target)
    online = chat_provider.enabled(user)
    scope = f"{actor}:{pk or 0}:{kind}:{target}"
    facts = [
        uid,
        scope,
        is_demo(user),
        data,
        online,
        settings.PILOT_CHAT_MODEL if online else "",
    ]
    if project:
        facts.extend([project.version, project.stage, str(current_day(project))])
    if actor == "student":
        facts.append(knowledge.revision(user, project.stage if project else ""))
    digest = hashlib.sha256(json.dumps(facts, ensure_ascii=False, sort_keys=True).encode()).hexdigest()
    return Matter(user, project, kind, target, data, scope, digest, online)


def _thread(ctx, lock=False):
    qs = Conversation.objects
    if lock:
        qs = qs.select_for_update()
    obj = qs.filter(owner=ctx.user, scope=ctx.scope).first()
    if not obj:
        if lock:
            obj, _ = qs.get_or_create(
                owner=ctx.user,
                scope=ctx.scope,
                defaults={"snapshot": ctx.snapshot, "project": ctx.project},
            )
        else:
            return Conversation(snapshot=ctx.snapshot)
    if obj.snapshot != ctx.snapshot:
        obj.turns = []
        obj.snapshot = ctx.snapshot
    return obj


def _cursor(obj):
    return f"{obj.snapshot}.{obj.generation}"


def _save(obj, turns):
    obj.turns = turns[-MAX_TURNS:]
    obj.generation += 1
    obj.save()
    return _cursor(obj)


def _check(obj, cursor):
    if cursor != _cursor(obj):
        raise ValidationError(STALE)


def _id_for(kind, target):
    return target.rsplit("-", 1)[-1] if kind == "task" else target


def _binding(ctx, action):
    return "dialog." + signing.dumps([ctx.kind, ctx.target, ctx.snapshot, action], salt=BINDING)


def validate_submission(project, user, post):
    try:
        kind, target, stamp, action = signing.loads(post["assistant_token"][7:], salt=BINDING, max_age=3600)
    except signing.BadSignature:
        raise ValidationError("草稿凭据已失效，请重新核对后再带入。") from None
    if (
        action not in EDITABLE
        or post.get("action") != action
        or post.get(EDITABLE[action]) != _id_for(kind, target)
    ):
        raise PermissionDenied
    ctx = _matter(user.pk, project.pk, kind, target, post.get("version"))
    if stamp != ctx.snapshot:
        raise ValidationError(STALE)


def _event(event, **data):
    return (json.dumps({"event": event, **data}, ensure_ascii=False) + "\n").encode()


def _offline(ctx, intent, q, refs, draft, policy):
    if intent == "student":
        if not refs:
            return agents.UNSUPPORTED
        text = "\n\n".join(dict.fromkeys(s["text"] for s in refs[:2]))
        return ("找到相关原文，请核对是否适用。无法确认时可转老师。\n\n" if policy else "") + text
    if draft:
        return draft["text"]
    summary = chat_context.fallback(ctx.data, intent, q)
    checks = ctx.data.get("checks", [])
    if intent in ("support", "resources", "guidance") and checks:
        return (
            summary
            + "\n\n"
            + "\n".join("· " + s["label"] + "（" + s["state"] + "）" + s["value"][:140] for s in checks[:5])
        )
    return summary


def _ask(args, obj, question):
    try:
        yield _event("start")
        ctx = _matter(*args)
        _check(_thread(ctx), _cursor(obj))
        online = ctx.online
        warning = ""
        history = obj.turns
        try:
            intent = agents.route(ctx.user, ctx.kind, ctx.target, question, history, online)
        except chat_provider.ProviderError as exc:
            online = False
            warning = str(exc)
            intent = agents.route(ctx.user, ctx.kind, ctx.target, question, history, False)
        student = intent == "student"
        draft = agents.draft_for(ctx.data, question, history)
        agent = agents.SPECIALISTS[intent][0]
        yield _event("agent", label=agent)
        policy = False
        if student:
            refs, policy = agents.student_evidence(
                ctx.user, getattr(ctx.project, "stage", ""), ctx.data, question, history
            )
        else:
            refs = agents.excerpt(ctx.data["sources"])
        answer = ""
        engine = "资料检索"
        private_brief = draft and draft["action"] in (
            "support_assign",
            "support_feedback",
        )
        if private_brief:
            warning = "指导说明和单次反馈只提供通用草稿，请确认内容与共享范围。"
        if online and not private_brief and (refs or not student):
            # Routing may have waited for a separate API call. Recheck access,
            # versions and cancellation before sending any evidence or history.
            ctx = _matter(*args)
            _check(_thread(ctx), _cursor(obj))
            messages = agents.messages(
                intent,
                refs,
                question,
                history,
                draft,
                "" if student else ctx.data["summary"],
            )
            try:
                if student:
                    raw = chat_provider.complete(ctx.user, messages, max_tokens=1150, json_object=True)
                    verified = agents.verified_answer(raw, refs)
                    if verified:
                        answer, refs = verified
                    else:
                        answer = agents.UNSUPPORTED
                        warning = "未找到可核实的完整回答。"
                else:
                    for piece in chat_provider.stream(ctx.user, messages, max_tokens=850 if draft else 2048):
                        answer += piece
                        if len(answer) > 10000:
                            raise chat_provider.ProviderError("回复过长，请缩短问题。")
                        # Mentor access may be withdrawn during the request. Hold all
                        # mentor text until the assignment has been checked again.
                        if role(ctx.user) != "mentor":
                            yield _event("delta", text=piece)
                    answer = answer.strip()
                if not answer or "\x00" in answer:
                    raise chat_provider.ProviderError("没有收到可用的回复。")
                if answer != agents.UNSUPPORTED:
                    engine = settings.PILOT_CHAT_MODEL
            except chat_provider.ProviderError as exc:
                warning = str(exc)
                answer = ""
        if not answer:
            answer = _offline(ctx, intent, question, refs, draft, policy)
        turn = {
            "id": uuid4().hex,
            "question": question,
            "intent": intent,
            "agent": agent,
            "answer": answer,
            "references": refs,
            "engine": engine,
            "notice": warning,
        }
        if student:
            turn["recipient"] = inquiries.recipient(ctx.project)
        if draft and len(answer) <= 3000:
            turn["draft"] = {
                "label": draft["label"],
                "action": draft["action"],
                "editable": draft["action"] in EDITABLE,
            }
        # A different tab, an assignment withdrawal, a document revision or a
        # cleared thread wins over a late model response. Never lock during HTTP.
        fresh = _matter(*args)
        with transaction.atomic():
            current = _thread(fresh, lock=True)
            _check(current, _cursor(obj))
            cursor = _save(current, [*current.turns, turn])
        yield _event("done", turn=turn, cursor=cursor)
    except (PermissionDenied, ObjectDoesNotExist, ValidationError):
        yield _event("error", message=STALE)


def _request(request, pk):
    post = request.POST
    args = (
        request.user.pk,
        pk,
        post.get("kind", ""),
        post.get("target", ""),
        post.get("version", ""),
    )
    ctx = _matter(*args)
    op = post.get("op")
    obj = _thread(ctx)
    if op == "state":
        return JsonResponse(
            {
                "turns": obj.turns,
                "cursor": _cursor(obj),
                "title": ctx.data["title"],
                "prompts": agents.prompts(role(ctx.user), ctx.kind, ctx.target),
                "model": settings.PILOT_CHAT_MODEL if ctx.online else "",
            }
        )
    _check(obj, post.get("cursor"))
    question = post.get("question", "").strip()
    if op == "ask":
        if not 1 <= len(question) <= 2000 or "\x00" in question:
            return JsonResponse({"error": "请填写 1 至 2000 字的问题。"}, status=400)
        response = StreamingHttpResponse(
            _ask(args, obj, question),
            content_type="application/x-ndjson; charset=utf-8",
        )
        response["X-Accel-Buffering"] = "no"
        return response
    with transaction.atomic():
        obj = _thread(ctx, lock=True)
        _check(obj, post.get("cursor"))
        if op == "cancel":
            return JsonResponse({"cursor": _save(obj, obj.turns)})
        if op == "clear":
            return JsonResponse({"cursor": _save(obj, [])})
        turn = next((t for t in obj.turns if t["id"] == post.get("turn")), None)
        if not turn:
            raise PermissionDenied
        if op == "escalate" and turn.get("recipient"):
            inquiries.submit(ctx.user, ctx.project, question, turn["id"])
            turn["sent"] = True
            return JsonResponse({"cursor": _save(obj, obj.turns)})
        if op == "apply" and turn.get("draft", {}).get("editable"):
            action = turn["draft"]["action"]
            if action not in EDITABLE or not any(d["action"] == action for d in ctx.data["drafts"]):
                raise PermissionDenied
            return JsonResponse(
                {
                    "text": turn["answer"],
                    "token": _binding(ctx, action),
                    "action": action,
                }
            )
    raise PermissionDenied


@sensitive_post_parameters()
@require_POST
def dialog(request, pk=None):
    try:
        return _request(request, pk)
    except (PermissionDenied, ObjectDoesNotExist):
        return JsonResponse({"error": NO_ACCESS}, status=403)
    except ValidationError as exc:
        return JsonResponse({"error": exc.messages[0]}, status=409)
