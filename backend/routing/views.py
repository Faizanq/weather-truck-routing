import logging

from rest_framework import status
from rest_framework.decorators import api_view, throttle_classes
from rest_framework.response import Response
from rest_framework.throttling import AnonRateThrottle

from .planner import TripRequest, plan_trip
from .serializers import PlanRequestSerializer
from .services import geocoding
from .services.http import UpstreamError

log = logging.getLogger(__name__)


class PlanThrottle(AnonRateThrottle):
    scope = "plan"


class GeocodeThrottle(AnonRateThrottle):
    scope = "geocode"




@api_view(["GET"])
def health(request):
    return Response({"ok": True})


@api_view(["GET"])
@throttle_classes([GeocodeThrottle])
def geocode(request):
    query = request.query_params.get("q", "")[:200]
    try:
        places = geocoding.search(query)
    except UpstreamError as exc:
        return Response({"detail": str(exc)}, status=status.HTTP_502_BAD_GATEWAY)
    return Response({"results": [p.__dict__ for p in places]})


@api_view(["POST"])
@throttle_classes([PlanThrottle])
def plan(request):
    serializer = PlanRequestSerializer(data=request.data)
    serializer.is_valid(raise_exception=True)
    data = serializer.validated_data
    trip = TripRequest(
        origin=(data["origin"]["lat"], data["origin"]["lon"]),
        destination=(data["destination"]["lat"], data["destination"]["lon"]),
        origin_label=data["origin"]["label"],
        destination_label=data["destination"]["label"],
        departure=data["departure"],
        load_lb=data["load_lb"],
        interval_mi=int(data["interval_mi"]),
        weather=data["weather"],
    )
    try:
        return Response(plan_trip(trip))
    except UpstreamError as exc:
        return Response({"detail": str(exc)}, status=status.HTTP_502_BAD_GATEWAY)
