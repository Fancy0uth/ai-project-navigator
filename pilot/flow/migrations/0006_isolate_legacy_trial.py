from django.db import migrations

# v0.1 had only these six active accounts. Require the whole fixture signature,
# never promote an existing user to quick login based on a matching username.
SEATS = {
    "student": ("student", "学生甲 · 林同学"),
    "student2": ("student", "学生乙 · 周同学"),
    "xiaoya": ("xiaoya", "小亚老师"),
    "wenhui": ("wenhui", "文慧老师"),
    "mentor": ("mentor", "陈导师"),
    "mentor2": ("mentor", "李导师"),
}


def isolate_legacy_trial(apps, schema_editor):
    db = schema_editor.connection.alias
    events = apps.get_model("flow", "Event").objects.using(db)
    users = apps.get_model("auth", "User").objects.using(db)
    seats = apps.get_model("flow", "DemoAccount").objects.using(db)
    fixtures = events.filter(note="建立虚构项目档案", project__title__startswith="试用样例")
    if not fixtures.exists():
        return
    old_users = {}
    for key, (group, label) in SEATS.items():
        user = users.filter(username=key, groups__name=group, first_name=label).first()
        if not user:
            raise RuntimeError("旧版样例账号与预期不符，已暂停升级。请先核对身份，避免样例混入正式项目。")
        old_users[key] = user
    for key in ("student", "student2"):
        if not fixtures.filter(actor=old_users[key], project__student=old_users[key]).exists():
            raise RuntimeError("请核对旧版试用项目的负责人后再升级。")
    for key, user in old_users.items():
        seats.create(user=user, key=key)


class Migration(migrations.Migration):
    dependencies = [("flow", "0005_accounts_and_project_integrity")]
    operations = [migrations.RunPython(isolate_legacy_trial, migrations.RunPython.noop)]
