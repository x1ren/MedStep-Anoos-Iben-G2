"""Project-level views (authenticated media serving for DEBUG=False)."""

from django.conf import settings
from django.contrib.auth.decorators import login_required
from django.views.decorators.http import require_GET
from django.views.static import serve


@login_required
@require_GET
def serve_media(request, path):
    """Serve user-uploaded media files safely when DEBUG=False (PD2 ISS-03).

    Delegates to Django's static.serve (which uses safe_join to block path
    traversal and disables directory listing) while requiring authentication
    and setting nosniff + private cache headers.
    """
    response = serve(request, path, document_root=settings.MEDIA_ROOT, show_indexes=False)
    response['X-Content-Type-Options'] = 'nosniff'
    response['Cache-Control'] = 'private, max-age=3600'
    return response
