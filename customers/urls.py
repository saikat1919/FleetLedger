from django.urls import path

from . import views

app_name = "customers"
urlpatterns = [
    path("register/", views.register, name="register"),
    path("registered/", views.registered, name="registered"),
    path("login/", views.sign_in, name="login"),
    path("logout/", views.sign_out, name="logout"),
    path("bookings/", views.my_bookings, name="my_bookings"),
    path("profile/", views.profile, name="profile"),
    path("password/change/", views.change_password, name="change_password"),
]
