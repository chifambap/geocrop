"""
Sync API — allows devices to push batches of field entries and pull changes
since a given timestamp. Idempotent via client_uuid.
"""
from django.conf import settings
from django.db import IntegrityError, transaction
from django.urls import path
from django.utils import timezone
from rest_framework import permissions, status
from rest_framework.decorators import api_view, permission_classes
from rest_framework.response import Response

from apps.fields.models import FieldEntry, ValidationRecord
from apps.fields.serializers import FieldEntrySerializer
from apps.fields.views import FULL_ACCESS_ROLES, scope_to_user


def _parse_since(raw):
    """Parse an ISO 8601 cursor, or None if it isn't one.

    `next_since` carries a '+00:00' offset. An unencoded '+' in a query string
    decodes to a space, so a client that forgets to escape it would otherwise
    get a 400 and silently never advance. Accept both spellings.
    """
    from datetime import datetime

    for candidate in (raw.strip(), raw.strip().replace(' ', '+')):
        try:
            return datetime.fromisoformat(candidate.replace('Z', '+00:00'))
        except ValueError:
            continue
    return None


@api_view(['POST'])
@permission_classes([permissions.IsAuthenticated])
def push_view(request):
    """
    Device pushes an array of feature objects it collected offline.
    Each entry must include a unique `client_uuid` to prevent duplicates.
    Optionally includes validation data per entry.

    POST /api/sync/push/
    Body: { "entries": [ <FieldEntry JSON>, ... ] }
    """
    entries = request.data.get('entries', [])
    if not isinstance(entries, list):
        return Response({'detail': '"entries" must be a list.'}, status=400)

    max_entries = settings.SYNC_PUSH_MAX_ENTRIES
    if len(entries) > max_entries:
        return Response({
            'detail': f'Too many entries in one request ({len(entries)}). '
                      f'Send at most {max_entries} per batch.',
            'max_entries': max_entries,
        }, status=413)

    # Single bulk query to find all already-known client_uuids — replaces N per-entry queries
    all_uuids = [item['client_uuid'] for item in entries
                 if isinstance(item, dict) and isinstance(item.get('client_uuid'), str)
                 and item['client_uuid']]
    existing_uuids = {
        str(u) for u in
        FieldEntry.objects.filter(client_uuid__in=all_uuids)
                          .values_list('client_uuid', flat=True)
    }

    created_ids = []
    skipped     = []
    errors      = []

    # Only reviewers may attach a validation. Letting any role do it here would
    # let a collector mark their own entry "correct", bypassing the independent
    # review the validate endpoint enforces.
    may_validate = request.user.role in FULL_ACCESS_ROLES
    validations_ignored = 0

    for i, item in enumerate(entries):
        if not isinstance(item, dict):
            errors.append({'index': i, 'errors': 'Each entry must be an object.'})
            continue
        uuid = item.get('client_uuid')
        if uuid and str(uuid) in existing_uuids:  # O(1) set lookup, no DB hit
            skipped.append(uuid)
            continue

        # Pop validation data before passing to serializer (not a model field)
        validation_data = item.pop('validation', None)

        serializer = FieldEntrySerializer(data=item, context={'request': request})
        if serializer.is_valid():
            try:
                # Savepoint per entry: the client_uuid unique constraint is the
                # real dedup guarantee (the set check above only covers uuids
                # already committed when this request started). Two devices
                # pushing the same uuid at once lands here, not in a 500.
                with transaction.atomic():
                    obj = serializer.save(collected_by=request.user)
            except IntegrityError:
                skipped.append(uuid)
                continue
            created_ids.append(obj.pk)

            # Create ValidationRecord if validation data was included
            if validation_data and not may_validate:
                validations_ignored += 1
            elif validation_data and isinstance(validation_data, dict):
                v_status = validation_data.get('status', '')
                v_confidence = validation_data.get('confidence')
                if v_status and v_confidence:
                    try:
                        with transaction.atomic():
                            ValidationRecord.objects.create(
                                field=obj,
                                validated_by=request.user,
                                status=v_status,
                                confidence=int(v_confidence),
                                note=validation_data.get('note', ''),
                            )
                    except Exception:
                        pass  # Don't fail the whole sync for a validation issue
        else:
            errors.append({'index': i, 'errors': serializer.errors})

    return Response({
        'created': len(created_ids),
        'skipped': len(skipped),
        'errors':  errors,
        'ids':     created_ids,
        'validations_ignored': validations_ignored,
    }, status=207 if errors else 201)


@api_view(['GET'])
@permission_classes([permissions.IsAuthenticated])
def pull_view(request):
    """
    Device pulls all entries updated since a given ISO timestamp.

    GET /api/sync/pull/?since=2024-01-01T00:00:00Z
    Returns entries the device doesn't have yet.

    Paging: results are ordered by `updated_at` ascending so the response is a
    resumable cursor. When `has_more` is true the client must re-request with
    `since=next_since` until it is false. `next_since` is the last row actually
    sent — never `server_ts` — so a page boundary cannot skip rows that were
    updated while the client was draining earlier pages.
    """
    since = request.query_params.get('since')
    qs = scope_to_user(
        FieldEntry.objects.select_related('collected_by', 'validation', 'survey')
                          .prefetch_related('photos'),
        request.user,
    )

    if since:
        dt = _parse_since(since)
        if dt is None:
            return Response({'detail': 'Invalid `since` timestamp. Use ISO 8601.'}, status=400)
        qs = qs.filter(updated_at__gt=dt)

    cap = settings.SYNC_PULL_MAX_ROWS
    # Override the model's default -collected_at ordering: paging is only
    # resumable if it walks the same field the cursor filters on.
    qs = qs.order_by('updated_at', 'id')

    # Fetch one extra row to detect a further page without a second COUNT query.
    window = list(qs[:cap + 1])
    has_more = len(window) > cap
    rows = window[:cap]

    server_ts = timezone.now().isoformat()
    next_since = rows[-1].updated_at.isoformat() if rows else (since or server_ts)

    serializer = FieldEntrySerializer(rows, many=True, context={'request': request})
    return Response({
        'count':      len(rows),
        'has_more':   has_more,
        'next_since': next_since,
        'server_ts':  server_ts,
        'entries':    serializer.data,
    })


@api_view(['GET'])
@permission_classes([permissions.IsAuthenticated])
def sync_status_view(request):
    """Quick status endpoint for the device to check connectivity + token validity."""
    return Response({
        'ok':        True,
        'user':      request.user.username,
        'role':      request.user.role,
        'server_ts': timezone.now().isoformat(),
    })


urlpatterns = [
    path('push/',   push_view,        name='sync-push'),
    path('pull/',   pull_view,        name='sync-pull'),
    path('status/', sync_status_view, name='sync-status'),
]
