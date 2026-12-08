from django.urls import path
from django.contrib.auth.views import LogoutView
from .access_views import users_access, users_access_set_active, users_access_slips, users_access_unlock
from .views import (
    CustomLoginView, ForcePasswordChangeView,
    SchoolPasswordResetView, SchoolPasswordResetDoneView,
    SchoolPasswordResetConfirmView, SchoolPasswordResetCompleteView,
    phone_reset_request, phone_reset_verify,
    profile_setup_wizard, profile_setup_step
)

app_name = 'accounts'

urlpatterns = [
    path('login/', CustomLoginView.as_view(), name='login'),
    path('logout/', LogoutView.as_view(next_page='/login/'), name='logout'),
    path('password/change/', ForcePasswordChangeView.as_view(), name='password_change'),
    # Password reset flow
    path('password/reset/', SchoolPasswordResetView.as_view(), name='password_reset'),
    path('password/reset/done/', SchoolPasswordResetDoneView.as_view(), name='password_reset_done'),
    # Password reset by SMS code (before <uidb64>/<token>/, which would match these)
    path('password/reset/phone/', phone_reset_request, name='phone_reset'),
    path('password/reset/phone/code/', phone_reset_verify, name='phone_reset_verify'),
    path('password/reset/<uidb64>/<token>/', SchoolPasswordResetConfirmView.as_view(), name='password_reset_confirm'),
    path('password/reset/complete/', SchoolPasswordResetCompleteView.as_view(), name='password_reset_complete'),
    # Users & Access (admin)
    path('users/', users_access, name='users_access'),
    path('users/<str:kind>/slips/', users_access_slips, name='users_access_slips'),
    path('users/<str:kind>/active/', users_access_set_active, name='users_access_set_active'),
    path('users/<str:kind>/unlock/', users_access_unlock, name='users_access_unlock'),
    # Profile setup wizard
    path('profile-setup/', profile_setup_wizard, name='profile_setup'),
    path('profile-setup/<str:step>/', profile_setup_step, name='profile_setup_step'),
]
