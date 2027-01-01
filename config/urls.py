from django.urls import path

from planner import views

urlpatterns = [
    path("", views.home, name="home"),
    path("api/route/", views.route, name="route"),
    path("api/route/two-stops/", views.route, {"two_stops": True}, name="two_stops"),
    path("api/example/", views.example, name="example"),
]
