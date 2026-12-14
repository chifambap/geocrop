"""API behind the security console (templates/security.html). Admin-only."""
from datetime import timedelta

from django.db import transaction
from django.utils import timezone
from rest_framework import permissions, status
from rest_framework.decorators import api_view, permission_classes
from rest_framework.response import Response

from .catalog import LABEL, SOURCE, SOURCES, severity_label
from .models import Incident, SecurityEvent, Workspace

ADMIN = [permissions.IsAdminUser]
MAX_EVENTS = 10000
MAX_WORKSPACE_BYTES = 2_000_000
# Collections the client may store; anything else is dropped rather than trusted.
WORKSPACE_KEYS = ('settings', 'rules', 'playbooks', 'runs', 'hunting', 'notebooks',
                  'bookmarks', 'posts', 'audit')


def event_json(e):
    return {
        'id': f'EVT-{e.pk}', 'time': e.created_at.isoformat(),
        'source': SOURCE.get(e.event_type, 'Admin portal'),
        'user': e.username or 'unknown',
        'action': LABEL.get(e.event_type, e.event_type),
        'severity': severity_label(e.event_type, e.severity),
        'ip': e.ip or '', 'country': e.country, 'bytes': 0,
    }


def incident_json(i):
    return {'id': i.code, 'title': i.title, 'severity': i.severity, 'status': i.status,
            'owner': i.owner, 'alerts': i.alerts, 'user': i.user, 'source': i.source,
            'notes': i.notes, 'created': i.created.isoformat()}


def _incident_pk(code):
    try:
        return int(str(code).removeprefix('INC-')) - 1000
    except ValueError:
        return None


def _apply(inc, data):
    """Validate and copy editable fields onto an incident. Returns an error string or None."""
    if 'severity' in data and data['severity'] not in Incident.SEVERITIES:
        return 'Invalid severity'
    if 'status' in data and data['status'] not in Incident.STATUSES:
        return 'Invalid status'
    for f, n in (('title', 200), ('owner', 150), ('user', 150), ('source', 60)):
        if f in data:
            setattr(inc, f, str(data[f])[:n])
    if 'notes' in data:
        inc.notes = str(data['notes'])[:20000]
    if 'severity' in data:
        inc.severity = data['severity']
    if 'status' in data:
        inc.status = data['status']
    if 'alerts' in data:
        try:
            inc.alerts = max(0, int(data['alerts']))
        except (TypeError, ValueError):
            return 'Invalid alert count'
    if not inc.title.strip():
        return 'Title is required'
    return None


@api_view(['GET'])
@permission_classes(ADMIN)
def events_view(request):
    try:
        days = min(365, max(1, int(request.query_params.get('days', 30))))
    except ValueError:
        days = 30
    qs = SecurityEvent.objects.filter(created_at__gte=timezone.now() - timedelta(days=days))
    total = qs.count()
    rows = [event_json(e) for e in qs.order_by('-created_at')[:MAX_EVENTS]]
    return Response({'events': rows, 'total': total, 'truncated': total > MAX_EVENTS,
                     'sources': [{'name': n, 'description': d} for n, d in SOURCES]})


@api_view(['GET', 'POST'])
@permission_classes(ADMIN)
def incidents_view(request):
    if request.method == 'GET':
        return Response([incident_json(i) for i in Incident.objects.all()[:2000]])
    inc = Incident()
    err = _apply(inc, request.data)
    if err:
        return Response({'detail': err}, status=status.HTTP_400_BAD_REQUEST)
    inc.save()
    return Response(incident_json(inc), status=status.HTTP_201_CREATED)


@api_view(['PATCH', 'DELETE'])
@permission_classes(ADMIN)
def incident_detail_view(request, code):
    pk = _incident_pk(code)
    inc = Incident.objects.filter(pk=pk).first() if pk is not None else None
    if not inc:
        return Response({'detail': 'Not found'}, status=status.HTTP_404_NOT_FOUND)
    if request.method == 'DELETE':
        inc.delete()
        return Response(status=status.HTTP_204_NO_CONTENT)
    err = _apply(inc, request.data)
    if err:
        return Response({'detail': err}, status=status.HTTP_400_BAD_REQUEST)
    inc.save()
    return Response(incident_json(inc))


@api_view(['GET', 'PUT'])
@permission_classes(ADMIN)
def workspace_view(request):
    with transaction.atomic():
        ws, _ = Workspace.objects.select_for_update().get_or_create(pk=1)
        if request.method == 'GET':
            return Response({'data': ws.data, 'rev': ws.rev})
        if request.data.get('rev') != ws.rev:
            return Response({'detail': 'Changed by another admin', 'data': ws.data, 'rev': ws.rev},
                            status=status.HTTP_409_CONFLICT)
        data = request.data.get('data')
        if not isinstance(data, dict):
            return Response({'detail': 'Invalid workspace'}, status=status.HTTP_400_BAD_REQUEST)
        clean = {k: data[k] for k in WORKSPACE_KEYS if k in data}
        import json
        if len(json.dumps(clean)) > MAX_WORKSPACE_BYTES:
            return Response({'detail': 'Workspace too large'}, status=status.HTTP_400_BAD_REQUEST)
        ws.data, ws.rev, ws.updated_by = clean, ws.rev + 1, request.user.get_username()
        ws.save()
        return Response({'rev': ws.rev})


@api_view(['POST'])
@permission_classes(ADMIN)
def purge_view(request):
    try:
        days = int(request.data.get('days'))
    except (TypeError, ValueError):
        return Response({'detail': 'days required'}, status=status.HTTP_400_BAD_REQUEST)
    if not 1 <= days <= 365:
        return Response({'detail': 'days must be 1-365'}, status=status.HTTP_400_BAD_REQUEST)
    n, _ = SecurityEvent.objects.filter(created_at__lt=timezone.now() - timedelta(days=days)).delete()
    return Response({'deleted': n})
