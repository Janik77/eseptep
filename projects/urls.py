from django.urls import path

from .views import project_upload, projects_home, project_download

app_name = 'projects'

urlpatterns = [
    path('<int:pk>/download/', project_download, name='download'),
    path('', projects_home, name='home'),
    path('upload/', project_upload, name='upload'),
]

from .plan_views import plan_review, plan_image
urlpatterns += [
    path('<int:pk>/plan/', plan_review, name='plan_review'),
    path('<int:pk>/plan/page/<int:page>/', plan_image, name='plan_image'),
]

from .demo_samples import choose_sample
urlpatterns += [path('examples/select/', choose_sample, name='choose_sample')]

from .whole_views import whole_plan, whole_pdf
urlpatterns += [
    path('<int:pk>/whole/', whole_plan, name='whole_plan'),
    path('<int:pk>/whole/<int:estimate_id>/pdf/', whole_pdf, name='whole_pdf'),
]

from .room_scope_views import room_scope, manual_room_scope, scope_category
urlpatterns += [
    path('manual/start/', manual_room_scope, name='manual_room_scope'),
    path('<int:pk>/whole/scope/', room_scope, name='room_scope'),
    path('<int:pk>/whole/scope/<int:room_id>/<slug:slug>/', scope_category, name='scope_category'),
]
