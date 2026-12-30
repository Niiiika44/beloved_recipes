from datetime import timedelta

from app.core.limits import RateLimit

NICKNAME_CHANGE_LIMIT = RateLimit("nickname_change", 3, timedelta(days=1))
NICKNAME_CHECK_LIMIT = RateLimit("nickname_check", 60, timedelta(minutes=1))
REGISTRATION_EMAIL_LIMIT = RateLimit("registration_email", 5, timedelta(hours=1))
REGISTRATION_IP_LIMIT = RateLimit("registration_ip", 20, timedelta(hours=1))
RESEND_CONFIRMATION_EMAIL_LIMIT = RateLimit("resend_confirmation_email", 5, timedelta(hours=1))
RESEND_CONFIRMATION_IP_LIMIT = RateLimit("resend_confirmation_ip", 20, timedelta(hours=1))
LOGIN_EMAIL_LIMIT = RateLimit("login_email", 10, timedelta(minutes=15))
LOGIN_IP_LIMIT = RateLimit("login_ip", 30, timedelta(minutes=15))
PASSWORD_RESET_EMAIL_LIMIT = RateLimit("password_reset_email", 5, timedelta(hours=1))
PASSWORD_RESET_IP_LIMIT = RateLimit("password_reset_ip", 20, timedelta(hours=1))
PASSWORD_CHANGE_LIMIT = RateLimit("password_change", 5, timedelta(hours=1))
GOOGLE_LOGIN_START_IP_LIMIT = RateLimit("google_login_start_ip", 20, timedelta(minutes=1))
GOOGLE_CALLBACK_IP_LIMIT = RateLimit("google_callback_ip", 20, timedelta(minutes=1))
WORKSPACE_CREATE_LIMIT = RateLimit("workspace_create", 3, timedelta(days=1))
INVITE_CREATE_LIMIT = RateLimit("invite_create", 20, timedelta(days=1))
INVITE_REDEEM_IP_LIMIT = RateLimit("invite_redeem_ip", 10, timedelta(minutes=1))
USER_READS_LIMIT = RateLimit("user_reads", 600, timedelta(minutes=1))
USER_WRITES_LIMIT = RateLimit("user_writes", 120, timedelta(minutes=1))
WORKSPACE_ACTIONS_LIMIT = RateLimit("workspace_actions", 1200, timedelta(minutes=1))
TOKEN_IP_LIMIT = RateLimit("token_ip", 30, timedelta(minutes=1))
