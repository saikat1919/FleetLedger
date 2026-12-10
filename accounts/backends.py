from django.contrib.auth.backends import ModelBackend


class StaffAuthenticationBackend(ModelBackend):
    def user_can_authenticate(self, user):
        if not super().user_can_authenticate(user):
            return False
        if user.company_id is None:
            return True
        return user.company.is_active
