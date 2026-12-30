from datetime import timedelta

from app.core.limits import RateLimit

IMAGE_UPLOAD_LIMIT = RateLimit(100, timedelta(days=1))
