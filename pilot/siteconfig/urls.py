from django.urls import path
from flow import accounts, assistant, chat, inquiries, knowledge, views

urlpatterns = [
    path("dialog/", chat.dialog, name="dialog"),
    path("project/<int:pk>/dialog/", chat.dialog, name="project_dialog"),
    path("inquiries/<int:pk>/reply/", inquiries.reply, name="reply_inquiry"),
    path("knowledge/", knowledge.manage, name="knowledge"),
    path("", views.home, name="home"),
    path("login/", views.signin, name="login"),
    path("activate/", accounts.activate, name="activate"),
    path("accounts/", accounts.manage, name="accounts"),
    path("password/", accounts.password_change, name="password"),
    path("demo/", views.demo, name="demo"),
    path("quick/", views.quick, name="quick"),
    path("logout/", views.signout, name="logout"),
    path("new/", views.new, name="new"),
    path("project/<int:pk>/", views.project_view, name="project"),
    path("project/<int:pk>/act/", views.act, name="act"),
    path("project/<int:pk>/assistant/", assistant.assistant, name="assistant"),
    path("project/<int:pk>/date/", views.clock, name="clock"),
    path("files/<int:pk>/", views.file_view, name="file"),
    path("kit/", views.kit, name="kit"),
    path("templates/", views.blank_templates, name="templates"),
    path("static/<str:name>", views.asset, name="asset"),
    path("health/", views.health, name="health"),
]

handler400 = "flow.views.bad_request"
handler403 = "flow.views.forbidden"
handler404 = "flow.views.not_found"
handler500 = "flow.views.server_error"
