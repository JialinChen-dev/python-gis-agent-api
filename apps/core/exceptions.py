import logging
from rest_framework.views import exception_handler

logger = logging.getLogger(__name__)


def core_exception_handler(exc, context):
    response = exception_handler(exc, context)
    if response is not None:
        data = response.data
        if isinstance(data, dict):
            detail = data.get("detail", str(exc))
        elif isinstance(data, list):
            detail = "; ".join(str(x) for x in data)
        else:
            detail = str(exc)
        response.data = {
            "error": detail,
            "status_code": response.status_code,
        }
    return response
