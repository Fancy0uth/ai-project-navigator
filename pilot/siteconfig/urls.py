from django.urls import path
from flow import views as v
urlpatterns=[path('',v.home,name='home'),path('login/',v.signin,name='login'),path('quick/',v.quick,name='quick'),path('logout/',v.signout,name='logout'),path('new/',v.new,name='new'),path('project/<int:pk>/',v.project_view,name='project'),path('project/<int:pk>/act/',v.act,name='act'),path('project/<int:pk>/date/',v.clock,name='clock'),path('files/<int:pk>/',v.file_view,name='file'),path('kit/',v.kit,name='kit'),path('static/<str:name>',v.asset),path('health/',v.health)]
