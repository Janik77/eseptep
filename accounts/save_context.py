"""Owner-scoped project context for a floor estimate."""
from django.http import Http404
from django.shortcuts import get_object_or_404, redirect
from django.urls import reverse

from .identifiers import parse_positive_id
from .models import ClientProject, UserProfile


def floor_project(request):
    value = request.GET.get('project')
    if value is None and request.method == 'POST':
        value = request.POST.get('project')
    if not value:
        return None
    if getattr(getattr(request.user, 'profile', None), 'role', None) != UserProfile.Role.CLIENT:
        raise Http404
    return get_object_or_404(ClientProject, pk=parse_positive_id(value) or 0, user=request.user)


def floor_result(upload_id, project=None):
    url = reverse('projects:whole_plan', args=(upload_id,))
    if project:
        url += f'?project={project.pk}'
    return redirect(url)
