from datetime import timedelta

from app.core.limits import RateLimit

NICKNAME_CHANGE_LIMIT = RateLimit(3, timedelta(days=1))
NICKNAME_CHECK_LIMIT = RateLimit(60, timedelta(minutes=1))
REGISTRATION_EMAIL_LIMIT = RateLimit(5, timedelta(hours=1))
REGISTRATION_IP_LIMIT = RateLimit(20, timedelta(hours=1))
RESEND_CONFIRMATION_EMAIL_LIMIT = RateLimit(5, timedelta(hours=1))
RESEND_CONFIRMATION_IP_LIMIT = RateLimit(20, timedelta(hours=1))
LOGIN_EMAIL_LIMIT = RateLimit(10, timedelta(minutes=15))
LOGIN_IP_LIMIT = RateLimit(30, timedelta(minutes=15))
PASSWORD_RESET_EMAIL_LIMIT = RateLimit(5, timedelta(hours=1))
PASSWORD_RESET_IP_LIMIT = RateLimit(20, timedelta(hours=1))
PASSWORD_CHANGE_LIMIT = RateLimit(5, timedelta(hours=1))
GOOGLE_LOGIN_START_IP_LIMIT = RateLimit(20, timedelta(minutes=1))
GOOGLE_CALLBACK_IP_LIMIT = RateLimit(20, timedelta(minutes=1))
WORKSPACE_CREATE_LIMIT = RateLimit(3, timedelta(days=1))
INVITE_CREATE_LIMIT = RateLimit(20, timedelta(days=1))
INVITE_REDEEM_IP_LIMIT = RateLimit(10, timedelta(minutes=1))
USER_READS_LIMIT = RateLimit(600, timedelta(minutes=1))
USER_WRITES_LIMIT = RateLimit(120, timedelta(minutes=1))
WORKSPACE_ACTIONS_LIMIT = RateLimit(1200, timedelta(minutes=1))
TOKEN_IP_LIMIT = RateLimit(30, timedelta(minutes=1))
