"""An owner-only workspace for one client project."""
from django.conf import settings
from django.core.paginator import Paginator
from django.db.models import Case, Exists, OuterRef, Q, Value, When
from django.http import Http404
from django.shortcuts import get_object_or_404
from django.urls import reverse
from django.views.decorators.http import require_GET

from core.localization import render

from .models import ClientProject, MasterResponse, ServiceRequest, SupplierResponse, UserProfile
from .views import role_required
from .whole_journey import project_stage, tr


def _request_url(service_request):
    if service_request.whole_estimate_id:
        return reverse('accounts:whole_request', args=(service_request.pk,))
    if service_request.target_master_id:
        return reverse('accounts:turnkey_request', args=(service_request.pk,))
    if service_request.target_supplier_id:
        return reverse('accounts:supplier_request_detail', args=(service_request.pk,))
    return reverse('accounts:dashboard_client') + f'?request={service_request.pk}#client-requests'


def _agreements(project, user):
    if not settings.CONTRACT_DEMO_ENABLED:
        return []
    from repairs.services import scoped_repair
    try:
        repair, role = scoped_repair(user, project.pk)
    except Http404:
        return []
    if role != 'client':
        return []
    return list(repair.agreements.filter(request__project=project, request__client=user)
                .select_related('request', 'demo_contract').order_by('-pk'))


def _contract_link(project, agreement):
    return dict(
        kind=agreement.kind,
        title=tr('Договор поставки' if agreement.kind == 'materials' else 'Договор на ремонт',
                 'Жеткізу шарты' if agreement.kind == 'materials' else 'Жөндеу шарты'),
        open=hasattr(agreement, 'demo_contract'),
        url=reverse('repairs:contract_show', args=(project.pk, agreement.kind)),
    )


def _request_stage(service_request, contract):
    if contract:
        return dict(
            code='contract-open' if contract['open'] else 'contract-create',
            label=tr('Открыть договор', 'Шартты ашу') if contract['open'] else
                  tr('Создать договор', 'Шарт жасау'),
            url=contract['url'],
            heading=tr('Договор сохранён', 'Шарт сақталды') if contract['open'] else
                    tr('Предложение принято', 'Ұсыныс қабылданды'),
        )
    code = service_request.status
    url = _request_url(service_request)
    if code == ServiceRequest.Status.RESPONDED:
        return dict(code='answered', heading=tr('Есть ответ', 'Жауап бар'),
                    label=tr('Посмотреть предложение', 'Ұсынысты қарау'), url=url,
                    detail=tr('Следующий шаг за вами: проверьте предложение.',
                              'Келесі қадам сізде: ұсынысты тексеріңіз.'))
    if code in (ServiceRequest.Status.ACCEPTED, ServiceRequest.Status.REJECTED, ServiceRequest.Status.CLOSED):
        return dict(code='closed', heading=service_request.get_status_display(), translate_heading=True,
                    label=tr('Открыть заявку', 'Өтінімді ашу'), url=url)
    if service_request.target_supplier_id or service_request.target_master_id:
        return dict(code='waiting', heading=tr('Заявка отправлена', 'Өтінім жіберілді'),
                    label=tr('Открыть заявку', 'Өтінімді ашу'), url=url,
                    detail=(tr('Сейчас отвечает мастер.', 'Қазір шебер жауап береді.')
                            if service_request.target_master_id else
                            tr('Сейчас отвечает магазин.', 'Қазір дүкен жауап береді.')))
    if service_request.hub_has_reply:
        return dict(code='answered', heading=tr('Есть ответ', 'Жауап бар'),
                    label=tr('Посмотреть ответ', 'Жауапты қарау'), url=url,
                    detail=tr('Следующий шаг за вами: проверьте ответ.',
                              'Келесі қадам сізде: жауапты тексеріңіз.'))
    return dict(code='unassigned', heading=tr('Получатель не указан', 'Алушы көрсетілмеген'),
                label=tr('Проверить заявку', 'Өтінімді тексеру'), url=url)


def project_workspace(user, project, *, summary=False, history_page=None):
    """One source of truth for the project page and its dashboard card."""
    whole = project.whole_estimates.select_related('source__upload').filter(
        source__upload__user=user).order_by('-created_at', '-pk').first()
    calculation = project.calculations.first()
    estimate_is_whole = bool(whole and (not calculation or whole.created_at >= calculation.created_at))
    estimate = None
    if estimate_is_whole:
        estimate = dict(url=reverse('accounts:whole_saved', args=(whole.pk,)),
                        title=tr('Материалы по плану', 'Жоспар бойынша материалдар'),
                        total=whole.snapshot.get('priced_subtotal'), indicative=True, created_at=whole.created_at)
    elif calculation:
        from calculators.definitions import CALCULATORS_BY_SLUG
        definition = CALCULATORS_BY_SLUG.get(calculation.calculator_slug, {})
        estimate = dict(url=reverse('accounts:calculation_detail', args=(calculation.pk,)),
                        title=definition.get('title', tr('Смета', 'Смета')),
                        total=calculation.grand_total, created_at=calculation.created_at)
    plan = None
    if whole and not summary:
        page = next((row.get('schedule_floor_page') or row.get('page')
                     for row in whole.snapshot.get('rooms', [])
                     if isinstance(row, dict) and (row.get('schedule_floor_page') or row.get('page'))), 1)
        if not isinstance(page, int) or isinstance(page, bool) or page < 1:
            page = 1
        plan = dict(url=reverse('projects:whole_plan', args=(whole.source.upload_id,)) + f'?project={project.pk}',
                    image=reverse('projects:plan_image', args=(whole.source.upload_id, page)))

    request_rows = project.service_requests.filter(client=user).select_related(
        'target_supplier', 'target_master', 'whole_offer', 'whole_estimate').filter(
        Q(whole_estimate__isnull=True) | Q(whole_estimate__project=project, whole_estimate__source__upload__user=user),
    ).annotate(
        hub_master_reply=Exists(MasterResponse.objects.filter(request_id=OuterRef('pk'), status='pending')),
        hub_supplier_reply=Exists(SupplierResponse.objects.filter(request_id=OuterRef('pk'), status='pending')),
    ).order_by('-created_at', '-pk')
    contracts = {agreement.request_id: _contract_link(project, agreement)
                 for agreement in _agreements(project, user)}

    # Select the action before paginating history. Keep the most recent within each priority.
    open_statuses = (ServiceRequest.Status.NEW, ServiceRequest.Status.VIEWED)
    answered = Q(status=ServiceRequest.Status.RESPONDED) | (
        Q(status__in=open_statuses) & (Q(hub_master_reply=True) | Q(hub_supplier_reply=True)))
    assigned = Q(status__in=open_statuses) & (
        Q(target_master__isnull=False) | Q(target_supplier__isnull=False) | Q(whole_estimate__isnull=False))
    current = request_rows.order_by(
        Case(When(answered, then=Value(0)), When(pk__in=contracts, then=Value(1)),
             When(assigned, then=Value(2)), default=Value(3)),
        '-created_at', '-pk',
    ).first()
    page = Paginator(request_rows, 20).get_page(history_page) if not summary else None
    requests = list(page.object_list) if page is not None else []
    for service_request in ([current] if current else []) + requests:
        service_request.hub_has_reply = service_request.hub_master_reply or service_request.hub_supplier_reply
        snapshot = service_request.request_snapshot
        service_request.hub_url = _request_url(service_request)
        service_request.hub_party = (snapshot.get('supplier_name') or snapshot.get('master_name')
                                     or (service_request.target_supplier.company_name
                                         if service_request.target_supplier_id else None)
                                     or (service_request.target_master.full_name
                                         if service_request.target_master_id else None))
        service_request.hub_training = bool(snapshot.get('demo') or snapshot.get('prepared_demo') or snapshot.get('schema') == 'turnkey-demo-v1')

    if current and current.whole_estimate_id and current.whole_estimate.project_id == project.pk:
        stage = project_stage(user, current.whole_estimate, current)
        if stage['code'] == 'contract' and current.pk in contracts:
            stage = _request_stage(current, contracts[current.pk])
        if stage['code'] == 'closed':
            stage['translate_heading'] = True
    elif current:
        stage = _request_stage(current, contracts.get(current.pk))
    elif estimate_is_whole:
        stage = project_stage(user, whole)
        if stage['code'] == 'ready':
            stage['label'] = tr('Проверить заявку', 'Өтінімді тексеру')
    elif estimate:
        stage = dict(code='calculated', heading=tr('Смета сохранена', 'Смета сақталды'))
    else:
        stage = dict(code='new', heading=tr('Сметы ещё нет', 'Смета әлі жоқ'),
                     label=tr('Начать расчёт', 'Есептеуді бастау'), url=reverse('calculators:home'))
    if estimate and not stage.get('url'):
        stage.update(url=estimate['url'], label=tr('Открыть смету', 'Сметаны ашу'))

    if current and current.hub_training:
        stage['training'] = True
    return dict(project=project, estimate=estimate, plan=plan, current=current, requests=requests, request_page=page,
                whole=whole, documents=[row for row in contracts.values() if row['open']], stage=stage)


@require_GET
@role_required(UserProfile.Role.CLIENT)
def client_project(request, pk):
    project = get_object_or_404(ClientProject.objects.filter(user=request.user), pk=pk)
    history_page = request.GET.get('requests')
    workspace = project_workspace(request.user, project, history_page=history_page)
    workspace['history_open'] = history_page is not None
    response = render(request, 'accounts/client_project.html', workspace)
    response['Cache-Control'] = 'private, no-store'
    return response
