"""Local closed-pilot flow. No provider calls, repricing or external notifications."""
from copy import deepcopy
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
import hashlib
import json
from types import SimpleNamespace
from django.contrib import messages
from django.core import signing
from django.db import transaction
from django.db.models import F
from django.http import HttpResponse, HttpResponseBadRequest, HttpResponseForbidden, Http404
from django.shortcuts import get_object_or_404, redirect, render
from django.contrib.auth.decorators import login_required
from django.views.decorators.http import require_http_methods, require_POST, require_GET
from django.utils.translation import get_language
from django.utils import timezone
from .models import ClientProject, SavedWholeEstimate, WholeSupplierOffer, WholeSupplierOfferRevision, ServiceRequest, UserProfile
from .views import role_required
from .release_recipients import live_market_enabled, whole_supplier
from projects.room_scope_views import active_revision, current_key, SCOPE
from projects.models import WholePlanEstimate, ProjectUpload
from .identifiers import parse_positive_id
from .whole_comparison import compare_terms, date_text


def tr(ru, kk):
    return kk if (get_language() or '').startswith('kk') else ru


def digest(value):
    return hashlib.sha256(json.dumps(value,sort_keys=True,ensure_ascii=False).encode()).hexdigest()


@role_required(UserProfile.Role.CLIENT)
@require_http_methods(['GET','POST'])
def save_whole(request, estimate_id):
    source = get_object_or_404(WholePlanEstimate.objects.select_related('upload'), pk=estimate_id, upload__user=request.user)
    if request.method == 'GET':
        procurement = source.snapshot.get('procurement', [])
        unresolved = sum(row.get('line_total') is None for row in procurement)
        return render(request, 'accounts/whole_choose_project.html', {
            'source': source, 'project_options': ClientProject.objects.filter(user=request.user),
            'next_action': 'save' if request.GET.get('next') == 'save' else 'quote',
            'unresolved_positions': unresolved, 'priced_positions': len(procurement) - unresolved,
        })
    if request.POST.get('project_id') == 'new':
        from .whole_guest import new_floor_project
        title = request.POST.get('project_title', '').strip()
        city = request.POST.get('project_city', request.user.profile.city).strip()
        if len(title) > 120 or any(ord(c) < 32 for c in title):
            return HttpResponseBadRequest(tr('Введите название проекта до 120 символов.', 'Жобаның атауын 120 таңбаға дейін енгізіңіз.'))
        if (title and not city) or len(city) > 120 or any(ord(c) < 32 for c in city):
            return HttpResponseBadRequest(tr('Укажите город проекта до 120 символов.', 'Жоба қаласын 120 таңбаға дейін енгізіңіз.'))
        with transaction.atomic():
            # An explicitly requested first project is stored with its immutable estimate.
            ProjectUpload.objects.filter(pk=source.upload_id,user=request.user).update(ai_status=F('ai_status'))
            source = get_object_or_404(WholePlanEstimate.objects.select_related('upload'),pk=source.pk,upload__user=request.user)
            existing = SavedWholeEstimate.objects.filter(source=source, project__user=request.user)
            # A different, explicitly named destination is intentional even when
            # this revision already belongs to one of the user's other projects.
            if title:
                existing = existing.filter(project__title=title, project__city=city)
            saved = existing.order_by('-pk').first()
            if saved is None:
                if not active_revision(source.upload, source):
                    return HttpResponseBadRequest(tr('Расчёт изменился. Откройте текущую версию.', 'Есеп өзгерді. Ағымдағы нұсқаны ашыңыз.'))
                project = new_floor_project(request.user, source, title=title, city=city)
                saved = SavedWholeEstimate.objects.create(project=project,source=source,snapshot=deepcopy(source.snapshot))
        if request.POST.get('next') != 'quote':
            messages.success(request, tr('Смета сохранена в «%(project)s».', 'Смета «%(project)s» жобасында сақталды.') % {'project': saved.project.title})
        return redirect('accounts:whole_preview' if request.POST.get('next') == 'quote' and whole_supplier(saved.project.city) else 'accounts:whole_saved', pk=saved.pk)
    project = get_object_or_404(ClientProject, pk=parse_positive_id(request.POST.get('project_id')) or 0, user=request.user)
    # First statement inside the transaction is a write: no SQLite lock upgrade race.
    with transaction.atomic():
        ClientProject.objects.filter(pk=project.pk).update(title=F('title'))
        project = get_object_or_404(ClientProject,pk=project.pk,user=request.user)
        ProjectUpload.objects.filter(pk=source.upload_id,user=request.user).update(ai_status=F('ai_status'))
        source = get_object_or_404(WholePlanEstimate.objects.select_related('upload'),pk=source.pk,upload__user=request.user)
        saved = SavedWholeEstimate.objects.filter(project=project,source=source).first()
        if not saved:
            if not active_revision(source.upload, source):
                return HttpResponseBadRequest(tr('Расчёт изменился. Откройте текущую версию.', 'Есеп өзгерді. Ағымдағы нұсқаны ашыңыз.'))
            saved = SavedWholeEstimate.objects.create(project=project,source=source,snapshot=deepcopy(source.snapshot))
    if request.POST.get('next') != 'quote':
        messages.success(request, tr('Смета сохранена в «%(project)s».', 'Смета «%(project)s» жобасында сақталды.') % {'project': saved.project.title})
    return redirect('accounts:whole_preview' if request.POST.get('next') == 'quote' and whole_supplier(saved.project.city) else 'accounts:whole_saved', pk=saved.pk)


def owned_saved(request, pk):
    return get_object_or_404(SavedWholeEstimate.objects.select_related('project','source'),pk=pk,project__user=request.user)


@role_required(UserProfile.Role.CLIENT)
@require_GET
def whole_saved(request, pk):
    saved = owned_saved(request,pk)
    from .whole_journey import project_stage
    requests = saved.requests.filter(client=request.user)
    if live_market_enabled():
        requests = requests.filter(request_snapshot__demo=False)
    requests = requests.select_related('target_supplier','whole_offer').order_by('-pk')
    active_request = requests.first()
    return render(request,'accounts/whole_saved.html',{'saved':saved,
        'requests':requests, 'stage':project_stage(request.user, saved, active_request),
        'priced_positions':sum(row.get('line_total') is not None for row in saved.snapshot.get('procurement', []))})


@role_required(UserProfile.Role.CLIENT)
@require_POST
def guided_demo_offer(request, pk):
    from .whole_journey import prepare_demo_answer
    saved = owned_saved(request, pk)
    req = prepare_demo_answer(request.user, saved)
    return redirect('accounts:whole_request', pk=req.pk)


@role_required(UserProfile.Role.CLIENT)
@require_http_methods(['GET','POST'])
def whole_preview(request, pk):
    saved = owned_saved(request,pk)
    supplier = whole_supplier(saved.project.city)
    if not supplier or supplier.user_id == request.user.pk:
        if live_market_enabled():
            if request.method == 'GET':
                return redirect('accounts:whole_saved', pk=saved.pk)
            return HttpResponseBadRequest(tr('Магазин в вашем городе не подключён. Смета сохранена.', 'Қалаңызда дүкен қосылмаған. Смета сақталды.'))
        raise Http404
    snapshot = {'schema':'whole-offer-v1','demo':not live_market_enabled(),'saved_id':saved.pk,'project_title':saved.project.title,
        'city':saved.project.city,'supplier_name':supplier.company_name}
    # Suppliers receive only reviewed procurement rows, not drawing or room evidence.
    from .whole_journey import quote_rows
    all_lines = quote_rows(saved)
    if not all_lines:
        return HttpResponseBadRequest(tr('Сначала уточните площади комнат.', 'Алдымен бөлмелердің ауданын нақтылаңыз.'))
    if request.method == 'GET':
        existing = saved.requests.filter(client=request.user,target_supplier=supplier).first()
        if existing:
            return redirect('accounts:whole_request',pk=existing.pk)
    valid_ids = {row['line_id'] for row in all_lines}
    reviewing = request.method == 'GET' and request.GET.get('select') == '1'
    posted = None
    try:
        if request.method == 'POST':
            posted = signing.loads(request.POST.get('token',''),salt='whole-request-v1',max_age=3600)
            ids = posted.get('ids') if isinstance(posted,dict) else None
        else:
            ids = request.GET.getlist('line') if reviewing else list(valid_ids)
        requested_date = date_text(posted.get('delivery_date') if isinstance(posted, dict) else None) if request.method == 'POST' else date_text(request.GET.get('delivery_date'))
        if (not isinstance(ids,list) or not ids or len(ids)>len(valid_ids)
                or any(not isinstance(i,str) or i not in valid_ids for i in ids)
                or len(set(ids))!=len(ids)):
            raise ValueError
    except (signing.BadSignature,ValueError):
        if request.method == 'POST':
            return HttpResponseBadRequest(tr('Проверьте состав и подтвердите запрос заново.', 'Құрамын тексеріп, сұранысты қайта растаңыз.'))
        snapshot['lines'] = all_lines
        return render(request,'accounts/whole_preview.html',{'saved':saved,'snapshot':snapshot,'reviewing':False,
            'selection_error':tr('Выберите хотя бы одну позицию.', 'Кемінде бір позицияны таңдаңыз.')},status=400)
    if requested_date:
        snapshot['delivery_date'] = requested_date
    selected_ids = set(ids)
    snapshot['lines'] = [row for row in all_lines if row['line_id'] in selected_ids]
    priced_lines = [Decimal(row['line_total']) for row in snapshot['lines'] if row.get('line_total') is not None]
    snapshot['priced_subtotal'] = str(sum(priced_lines, Decimal(0))) if priced_lines else None
    snapshot['unpriced_positions'] = len(snapshot['lines']) - len(priced_lines)
    payload = {'user':request.user.pk,'saved':saved.pk,'supplier':supplier.pk,
        'ids':[row['line_id'] for row in snapshot['lines']],'digest':digest(snapshot)}
    if requested_date:
        payload['delivery_date'] = requested_date
    if request.method == 'POST':
        if posted != payload or request.POST.get('confirm') != 'yes':
            return HttpResponseBadRequest(tr('Проверьте состав и подтвердите запрос заново.', 'Құрамын тексеріп, сұранысты қайта растаңыз.'))
        with transaction.atomic():
            SavedWholeEstimate.objects.filter(pk=saved.pk).update(snapshot=F('snapshot'))
            locked = owned_saved(request,pk)
            current_supplier = whole_supplier(locked.project.city)
            if not current_supplier or current_supplier.pk != supplier.pk:
                raise Http404
            if locked.snapshot != saved.snapshot:
                return HttpResponseBadRequest(tr('Смета изменилась.', 'Смета өзгерді.'))
            req,_ = ServiceRequest.objects.get_or_create(whole_estimate=locked,target_supplier=supplier,
                defaults={'client':request.user,'project':locked.project,'request_type':'supplier','request_snapshot':snapshot})
        # A retry or second tab opens the immutable original, not a pretend new request.
        return redirect('accounts:whole_request',pk=req.pk)
    return render(request,'accounts/whole_preview.html',{'saved':saved,'snapshot':snapshot,'reviewing':reviewing,
        'token':signing.dumps(payload,salt='whole-request-v1') if reviewing else None})


def accessible_request(request, pk):
    qs=ServiceRequest.objects.filter(whole_estimate__isnull=False,request_type='supplier',project__user=F('client'),project_id=F('whole_estimate__project_id')).select_related('project','target_supplier','whole_estimate')
    role=getattr(getattr(request.user,'profile',None),'role',None)
    if role == 'client':
        qs=qs.filter(client=request.user)
    elif role == 'supplier':
        qs=qs.filter(target_supplier__user=request.user,target_supplier__is_active=True)
    else:
        raise Http404
    row = get_object_or_404(qs, pk=pk)
    if row.request_snapshot.get('demo') is False:
        if role == 'supplier':
            assigned = whole_supplier(row.request_snapshot.get('city'))
            if not live_market_enabled() or not assigned or assigned.pk != row.target_supplier_id:
                raise Http404
    elif live_market_enabled():
        # Do not let historic fixture/demonstration requests enter live checkout.
        raise Http404
    return row, role == 'supplier'


def offer_snapshot(post, snapshot):
    rows=[]
    offered_date = date_text(post.get("delivery_date"))
    for row in snapshot['lines']:
        key=row['line_id']
        availability=post.get('availability_'+key,'unknown')
        if availability not in ('available','unavailable','unknown'):
            raise ValueError
        raw=post.get('price_'+key,'').strip().replace(',','.')
        price=None
        if raw:
            if len(raw)>12:
                raise ValueError
            try:
                price=Decimal(raw)
                if not price.is_finite() or price<0 or price>Decimal('999999999.99') or price.as_tuple().exponent < -2:
                    raise ValueError
            except InvalidOperation:
                raise ValueError
        quoted_qty = post.get('offered_quantity_'+key, '').strip().replace(',', '.')
        quantity = Decimal(row.get('purchase_quantity', row['quantity']))
        supplied = deepcopy(row)
        if quoted_qty:
            try:
                offered = Decimal(quoted_qty)
                if (len(quoted_qty) > 13 or not offered.is_finite() or not 0 < offered <= Decimal('9999999.9999')
                        or offered.as_tuple().exponent < -4
                        or (row.get('purchase_unit') == 'pack' and offered != offered.to_integral_value())):
                    raise ValueError
            except InvalidOperation:
                raise ValueError
            if offered != quantity:
                quantity = offered
                supplied['purchase_quantity' if row.get('purchase_quantity') is not None else 'quantity'] = str(offered)
                if row.get('purchase_unit') == 'pack' and row.get('pack_coverage') is not None:
                    supplied['purchase_covered_quantity'] = str(offered * Decimal(row['pack_coverage']))
        if snapshot.get('demo') is False:
            raw_stock = post.get('in_stock_'+key, '').strip().replace(',', '.')
            later = date_text(post.get('backorder_on_'+key))
            if raw_stock:
                try:
                    stock = Decimal(raw_stock)
                    if (len(raw_stock) > 13 or not stock.is_finite() or not 0 <= stock <= quantity
                            or stock.as_tuple().exponent < -4 or
                            (row.get('purchase_unit') == 'pack' and stock != stock.to_integral_value())):
                        raise ValueError
                except InvalidOperation as exc:
                    raise ValueError from exc
                rest = quantity - stock
                if (availability != 'available' or price is None or not rest or not later
                        or (offered_date and later < offered_date)):
                    raise ValueError
                supplied.update(stock_now=str(stock), backorder_quantity=str(rest), backorder_on=later)
            elif later:
                raise ValueError
        # Price alone is not a confirmed offer when stock is unknown/unavailable.
        total=(price*quantity).quantize(Decimal('.01'),rounding=ROUND_HALF_UP) if price is not None and availability=='available' else None
        rows.append({**supplied,'unit_price':str(price) if price is not None else None,
            'availability':availability,'line_total':str(total) if total is not None else None})
    known=sum(Decimal(r['line_total']) for r in rows if r['line_total'] is not None)
    complete=bool(rows) and all(r['line_total'] is not None for r in rows)
    return {**({'delivery_date': offered_date} if offered_date else {}), 'schema':'whole-supplier-offer-v1','lines':rows,'confirmed_subtotal':str(known) if any(r['line_total'] is not None for r in rows) else None,
        'total':str(known) if complete else None,'unconfirmed':sum(r['line_total'] is None for r in rows),
        'message':post.get('message','').strip()[:2000]}


@login_required
@require_http_methods(['GET','POST'])
def whole_request(request, pk):
    from .whole_journey import accept_context, acceptance, material_contract_state, project_stage
    req, recipient=accessible_request(request,pk)
    error=''
    if request.method=='POST' and not recipient:
        if request.POST.get('action') != 'accept_materials':
            return HttpResponseForbidden()
        try:
            return redirect(acceptance(request.user, req, request.POST))
        except (ValueError, signing.BadSignature, KeyError, TypeError):
            error = tr('Предложение изменилось или уже принято. Проверьте текущее состояние.',
                       'Ұсыныс өзгерді немесе қабылданған. Ағымдағы күйін тексеріңіз.')
    elif request.method=='POST':
        try:
            token=signing.loads(request.POST.get('token',''),salt='whole-response-v1',max_age=3600)
            base_token={'request':req.pk,'supplier':req.target_supplier_id,'digest':digest(req.request_snapshot)}
            if not isinstance(token, dict) or token != {**base_token, 'revision': token.get('revision')}:
                raise ValueError
            revising = request.POST.get('action') == 'revise_offer'
            result=offer_snapshot(request.POST,req.request_snapshot)
        except (signing.BadSignature,ValueError):
            error=tr('Проверьте цены, количество, наличие и дату. Для упаковок нужно целое число.', 'Бағаны, санын, қолжетімділігін және күнін тексеріңіз. Қаптама саны бүтін болуы керек.')
        else:
            with transaction.atomic():
                ServiceRequest.objects.filter(pk=req.pk).update(status=F('status'))
                req,recipient=accessible_request(request,pk)
                if not recipient:
                    return HttpResponseForbidden()
                if digest(req.request_snapshot)!=token['digest']:
                    return HttpResponseBadRequest(tr('Состав запроса изменился.', 'Сұраныс құрамы өзгерді.'))
                existing=WholeSupplierOffer.objects.filter(request=req,supplier_id=req.target_supplier_id).first()
                if not revising and existing:
                    return redirect('accounts:whole_request',pk=pk)
                if req.status not in ('new','viewed','responded'):
                    return HttpResponseBadRequest(tr('Заявка закрыта.', 'Өтінім жабылды.'))
                if revising:
                    if req.request_snapshot.get('demo') is not False or not existing:
                        return HttpResponseBadRequest(tr('Ответ недоступен для обновления.', 'Жауапты жаңарту мүмкін емес.'))
                    if result == existing.snapshot:
                        return redirect('accounts:whole_request',pk=pk)
                    if existing.revision != token['revision']:
                        return HttpResponseBadRequest(tr('Ответ уже обновлён. Откройте текущую версию.', 'Жауап жаңартылды. Ағымдағы нұсқаны ашыңыз.'))
                    WholeSupplierOfferRevision.objects.create(offer=existing, revision=existing.revision,
                        snapshot=existing.snapshot, issued_at=existing.issued_at)
                    existing.revision += 1
                    existing.revised_at = timezone.now()
                    existing.snapshot = result
                    existing.save(update_fields=['revision','revised_at','snapshot'])
                else:
                    if token['revision'] != 0:
                        return HttpResponseBadRequest(tr('Откройте запрос заново.', 'Сұранысты қайта ашыңыз.'))
                    WholeSupplierOffer.objects.create(request=req,supplier=req.target_supplier,snapshot=result)
                    req.status='responded';req.save(update_fields=['status'])
            return redirect('accounts:whole_request',pk=pk)
    offer=WholeSupplierOffer.objects.filter(request=req,supplier_id=req.target_supplier_id).first()
    offer_history=offer.history.order_by('-revision') if offer else ()
    can_revise=bool(recipient and offer and req.request_snapshot.get('demo') is False
                    and req.status == ServiceRequest.Status.RESPONDED)
    prior_lines = {row['line_id']: row for row in offer.snapshot['lines']} if can_revise else {}
    def form_row(row):
        key=row['line_id']
        prior=prior_lines.get(key,{})
        def entered(field, default='', limit=13):
            value=request.POST.get(field+'_'+key,'') if error else default
            return str(value or '')[:limit]
        pack_key='purchase_quantity' if 'purchase_quantity' in row else 'quantity'
        return {**row, 'entered_quantity':entered('offered_quantity',prior.get(pack_key,'')),
                'entered_price':entered('price',prior.get('unit_price'),12),
                'entered_availability':entered('availability',prior.get('availability','unknown'),12),
                'entered_stock':entered('in_stock',prior.get('stock_now')),
                'entered_backorder_on':entered('backorder_on',prior.get('backorder_on'),10)}
    prior=offer.snapshot if can_revise else {}
    return render(request,'accounts/whole_request.html',{'service_request':req,'snapshot':req.request_snapshot,
        'offer':offer,'offer_history':offer_history,'can_revise':can_revise,
        'comparison':compare_terms(req.request_snapshot, offer.snapshot) if offer else None,'is_recipient':recipient,
        'error':error,'quote_lines':[form_row(row) for row in req.request_snapshot['lines']],
        'offer_accept':accept_context(request.user, req) if offer and not recipient else None,
        'contract_state':material_contract_state(request.user, req) if not recipient else None,
        'stage':project_stage(request.user, req.whole_estimate, req) if not recipient else None,
        'entered_delivery_date':(request.POST.get('delivery_date','') if error else prior.get('delivery_date',''))[:10],
        'entered_message':(request.POST.get('message','') if error else prior.get('message',''))[:2000],
        'token':signing.dumps({'request':req.pk,'supplier':req.target_supplier_id,'digest':digest(req.request_snapshot),
                               'revision':offer.revision if offer else 0},salt='whole-response-v1')})


@role_required(UserProfile.Role.CLIENT)
@require_GET
def saved_whole_pdf(request, pk):
    saved=owned_saved(request,pk)
    from projects.whole_pdf import build_pdf
    response=HttpResponse(build_pdf(SimpleNamespace(snapshot=saved.snapshot,pk=saved.pk,created_at=saved.created_at)),content_type='application/pdf')
    response['Content-Disposition']=f'attachment; filename="saved-floor-{pk}.pdf"'
    response['Cache-Control']='private, no-store'
    return response


@login_required
@require_GET
def whole_offer_pdf(request, pk, revision=None):
    req,_=accessible_request(request,pk)
    offer=get_object_or_404(WholeSupplierOffer,request=req,supplier_id=req.target_supplier_id)
    if revision is not None and revision != offer.revision:
        offer=get_object_or_404(offer.history,revision=revision)
    from .whole_pdf import offer_pdf
    response=HttpResponse(offer_pdf(req,offer),content_type='application/pdf')
    response['Content-Disposition']=f'attachment; filename="supplier-offer-{pk}-r{offer.revision}.pdf"'
    response['Cache-Control']='private, no-store'
    return response
