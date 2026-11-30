import json
import logging

from django.http import JsonResponse
from django.views.decorators.csrf import csrf_exempt
from django.views.decorators.http import require_GET, require_POST

from . import planner, risk
from .services import ServiceError

log = logging.getLogger(__name__)


@require_GET
def health(request):
    return JsonResponse({"ok": True})


@require_GET
def rules(request):
    """The risk thresholds, so the UI legend always matches the backend."""
    return JsonResponse({
        "levels": risk.LEVEL_NAMES,
        "intervals": list(planner.ALLOWED_INTERVALS),
        "truck_time_factor": planner.TRUCK_TIME_FACTOR,
    })


@csrf_exempt  # public JSON API, no cookies/session used
@require_POST
def plan(request):
    try:
        body = json.loads(request.body or "{}")
    except json.JSONDecodeError:
        return JsonResponse({"error": "Request body must be JSON."}, status=400)
    try:
        req = planner.parse_request(body)
        return JsonResponse(planner.plan_trip(req))
    except ServiceError as exc:
        return JsonResponse({"error": str(exc)}, status=400)
    except Exception:  # pragma: no cover - last-resort guard
        log.exception("plan failed")
        return JsonResponse({"error": "Something went wrong while planning. Please try again."}, status=500)
