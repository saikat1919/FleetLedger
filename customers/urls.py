from django.urls import path

from accounts.login import legacy_login
from . import views

app_name = "customers"
urlpatterns = [
    path("register/", views.register, name="register"),
    path("registered/", views.registered, name="registered"),
    path("login/", legacy_login, name="login"),
    path("logout/", views.sign_out, name="logout"),
    path("bookings/", views.my_bookings, name="my_bookings"),
    path("notifications/", views.notifications, name="notifications"),
    path("notifications/<int:pk>/read/", views.mark_read, name="mark_read"),
    path("notifications/read-through/<int:pk>/", views.mark_read, {"mark_all": True}, name="mark_all_read"),
    path("profile/", views.profile, name="profile"),
    path("password/change/", views.change_password, name="change_password"),
]
