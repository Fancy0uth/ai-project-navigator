"""Initialize the two named center accounts without creating any projects."""

import os
from pathlib import Path

from django.conf import settings
from django.contrib.auth.models import User
from django.core.management.base import BaseCommand, CommandError
from django.db import transaction
from django.utils import timezone

from flow.accounts import issue_code, make_user
from flow.core import CENTER, ROLES, center_username, is_demo


def private_card(path, content):
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    temp = path.with_suffix(".tmp")
    with temp.open("w", encoding="utf-8-sig") as output:
        os.chmod(temp, 0o600)
        output.write(content)
    os.replace(temp, path)


class Command(BaseCommand):
    help = "创建两个独立中心账号和私有的一次性激活卡。重复运行不重置账号。"

    def add_arguments(self, parser):
        parser.add_argument(
            "--reissue", choices=CENTER, help="仅为指定老师重新生成激活码，保留原密码直到激活。"
        )

    @transaction.atomic
    def handle(self, *args, **options):
        for group in CENTER:
            username = center_username(group)
            if options["reissue"] and group != options["reissue"]:
                continue
            member = User.objects.select_for_update().filter(username__iexact=username).first()
            if member:
                valid = (
                    member.username == username
                    and not is_demo(member)
                    and not member.is_superuser
                    and not member.is_staff
                    and set(member.groups.values_list("name", flat=True)) == {group}
                )
                if not valid:
                    raise CommandError(f"账号 {username} 已占用，未修改任何角色。请检查中心账号配置。")
                if not options["reissue"]:
                    self.stdout.write(f"{username} 已存在，保留原有凭据。")
                    continue
            else:
                member = make_user(username, ROLES[group], group)
            code, raw = issue_code(member)
            expires = timezone.localtime(code.expires_at).strftime("%Y-%m-%d %H:%M")
            path = Path(settings.RUNTIME) / "center" / f"{group}.txt"
            content = (
                f"浦创汇 · {ROLES[group]}\n账号 {username}\n激活码 {raw}\n"
                f"有效期至 {expires}（北京时间）\n"
                "请在登录页选择「激活账号」，设置个人密码。此码仅可使用一次，请勿转发。\n"
            )
            transaction.on_commit(lambda path=path, content=content: private_card(path, content))
            self.stdout.write(f"{username} 私有激活卡位置 {path}，请单独交给本人。")
