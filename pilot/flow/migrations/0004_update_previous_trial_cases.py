from django.db import migrations


def update_previous_trial_cases(apps, schema_editor):
    User = apps.get_model('auth', 'User')
    Project = apps.get_model('flow', 'Project')
    db = schema_editor.connection.alias
    for old in ('director', 'lead', 'pitch', 'committee', 'staff'):
        User.objects.using(db).filter(username=old, groups__name=old).update(is_active=False)
    mentor = User.objects.using(db).filter(username='mentor', groups__name='mentor').first()
    if not mentor:
        return
    suffixes = ['循环杯｜晓亚待受理','织光集｜Pitch 待评审','禾木工坊｜合同待登记',
                '青芽｜导师与场地协作','微光站｜委员会待登记','云帆｜天使轮审批与月报','岸线｜毕业待最终核对']
    for suffix in suffixes:
        # Only generated fixtures. Never guess the mentor of a participant's own project.
        for project in Project.objects.using(db).filter(student__username='student',
                title__startswith='试用样例',title__endswith=' · '+suffix,mentor__isnull=True):
            project.mentor_id=mentor.pk
            project.title=project.title.replace('晓亚待受理','小亚待受理')
            project.save(using=db,update_fields=['mentor','title'])


class Migration(migrations.Migration):
    dependencies=[('flow','0003_project_mentor_and_simple_roster')]
    operations=[migrations.RunPython(update_previous_trial_cases, migrations.RunPython.noop)]
