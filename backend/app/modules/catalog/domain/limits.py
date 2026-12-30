from datetime import timedelta

from app.core.limits import RateLimit

IMAGE_UPLOAD_LIMIT = RateLimit("image_upload", 100, timedelta(days=1))
