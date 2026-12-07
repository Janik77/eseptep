"""Stage of one owned estimate; prepared responses are local synthetic data only."""
from copy import deepcopy
from datetime import timedelta
from decimal import Decimal
import uuid
from django.conf import settings
from django.core import signing
from django.db import transaction
from django.db.models import F
from django.http import Http404, QueryDict
from django.urls import reverse
from django.utils import timezone
from django.utils.translation import get_language

from .models import SavedWholeEstimate, ServiceRequest, WholeSupplierOffer
from .views import _meeting_supplier
from .release_recipients import whole_supplier


DEMO_CLIENTS = frozenset(('demo-client@example.test', 'demo-client-b@example.test'))
DEMO_SUPPLIER = 'demo-supplier@example.test'
DEMO_PRICES = {
    'Ламинат': ('10200', '4650'),
    'Подложка': ('0', '720'),
    'Плинтус': ('0', '1250'),
    'Уголки/соединители/заглушки': ('0', '5000'),
    'Порог': ('0', '2600'),
    'Мусорные мешки': ('0', '500'),
    'Плитка комфорт': ('0', '6800'),
    'Грунтовка': ('0', '330'),
    'Усиленный плиточный клей': ('0', '2300'),
    'Фуга улучшенная': ('0', '1500'),
    'СВП': ('0', '24'),
    'SPC покрытие': ('14900', '6600'),
    'Подложка, если требуется': ('0', '720'),
    'Паркет / инженерная доска': ('32900', '14900'),
    'Клей для паркета': ('0', '2600'),
    'Краска для стен': ('12800', '1800'),
    'Полотно натяжного потолка': ('0', '2650'),
    'Напольная плитка': ('15400', '7100'),
    'Настенная плитка': ('14200', '6500'),
    'SPC': ('14900', '6600'),
}


def tr(ru, kk):
    return kk if (get_language() or '').startswith('kk') else ru


def demo_available(user, saved):
    if (not settings.ESEPTEP_GUIDED_DEMO or not settings.CONTRACT_DEMO_ENABLED
            or user.username not in DEMO_CLIENTS or not saved.source_id
            or saved.project.user_id != user.pk or saved.source.upload.user_id != user.pk
            or not saved.snapshot.get('procurement') or saved.snapshot.get('unknown_rooms')):
        return False
    from projects.models import PlanAnalysis
    from repairs.models import PilotCity, Repair, city_key
    supplier = _meeting_supplier()
    city = PilotCity.objects.filter(enabled=True, key=city_key(saved.project.city)).first()
    explicit = Repair.objects.filter(project_id=saved.project_id).values_list('enabled', 'city_id').first()
    return bool(supplier and supplier.user.username == DEMO_SUPPLIER and city and
                (explicit is None or explicit == (True, city.pk)) and
                PlanAnalysis.objects.filter(pk=saved.snapshot.get('analysis_id'), model='offline-fixture',
                                            status='completed', upload_id=saved.source.upload_id).exists() and
                all(_demo_price(row) for row in saved.snapshot['procurement']))


def _demo_price(row):
    pack, unit = DEMO_PRICES.get(row['title'], ('0', '0'))
    price = pack if row.get('purchase_unit') == 'pack' else unit
    return '' if price == '0' else price


def quote_rows(receipt):
    fields = ('title','unit','quantity','unit_price','line_total','material_key','calculator_slug','variant','specification',
              'purchase_quantity','purchase_unit','purchase_covered_quantity','pack_coverage','price_basis','catalog_unit_price')
    return [{**{key:deepcopy(row[key]) for key in fields if key in row},'line_id':str(i)}
            for i,row in enumerate(receipt.snapshot['procurement'])]


def material_contract_state(user, req):
    from repairs.models import Agreement
    from repairs.services import scoped_repair
    if not settings.CONTRACT_DEMO_ENABLED:
        return None
    # All transitions continue to check project role, enabled city and explicit
    # per-project pilot enrollment through the shared repairs service.
    try:
        repair, role = scoped_repair(user, req.project_id)
    except Http404:
        return None
    if role != 'client':
        return None
    agreement = repair.agreements.filter(kind=Agreement.Kind.MATERIALS, request=req).first()
    if not agreement:
        return None
    return {'state': 'open' if getattr(agreement, 'demo_contract', None) else 'create',
            'url': reverse('repairs:contract_show', args=(req.project_id, 'materials'))}


def accept_context(user, req):
    from repairs.services import offer_rows, offer_token, scoped_repair
    if not settings.CONTRACT_DEMO_ENABLED:
        return None
    try:
        repair, role = scoped_repair(user, req.project_id)
    except Http404:
        return None
    if role != 'client':
        return None
    offer = next((row for row in offer_rows(repair)
                  if row['kind'] == 'materials' and row['request'] == req.pk), None)
    if not offer:
        return None
    return {'kind': 'materials', 'offer_id': offer['id'], 'partial': bool(offer.get('excluded_count')),
            'offer_token': offer_token(repair, user, offer), 'token': uuid.uuid4()}


def acceptance(user, req, post):
    from repairs.services import perform
    if not settings.CONTRACT_DEMO_ENABLED or req.client_id != user.pk:
        raise Http404
    # Never pass arbitrary repair actions or trust a posted offer ID to
    # identify this request. Decode only the existing server-signed offer.
    signed = signing.loads(post.get('offer_token', ''), salt='repairs.offer.v1', max_age=3600)
    offer = signed.get('offer', {})
    if (signed.get('project') != req.project_id or signed.get('user') != user.pk
            or offer.get('request') != req.pk or offer.get('kind') != 'materials'):
        raise Http404
    data = QueryDict(mutable=True)
    data.update({'action': 'accept_offer', 'kind': 'materials', 'offer_id': str(offer['id']),
                 'offer_token': post.get('offer_token', ''), 'token': post.get('token', ''),
                 'confirm': post.get('confirm', '')})
    if 'confirm_partial' in post:
        data['confirm_partial'] = post['confirm_partial']
    perform(user, req.project_id, data)
    return material_contract_state(user, req)['url']


@transaction.atomic
def prepare_demo_answer(user, receipt):
    from accounts.whole_views import offer_snapshot
    from repairs.models import PilotCity, Repair, city_key
    SavedWholeEstimate.objects.filter(pk=receipt.pk, project__user=user).update(snapshot=F('snapshot'))
    if not demo_available(user, receipt):
        raise Http404
    supplier = _meeting_supplier()
    city = PilotCity.objects.get(enabled=True, key=city_key(receipt.project.city))
    repair, _ = Repair.objects.get_or_create(project=receipt.project, defaults={'city': city, 'enabled': True})
    if not repair.enabled or repair.city_id != city.pk:
        raise Http404
    rows = quote_rows(receipt)
    delivery = timezone.localdate() + timedelta(days=7)
    snapshot = {'delivery_date': delivery.isoformat(), 'schema': 'whole-offer-v1', 'demo': True, 'prepared_demo': True, 'saved_id': receipt.pk,
                'project_title': receipt.project.title, 'city': receipt.project.city,
                'supplier_name': supplier.company_name, 'lines': rows,
                'priced_subtotal': receipt.snapshot.get('priced_subtotal'),
                'unpriced_positions': sum(row['line_total'] is None for row in rows)}
    req, created = ServiceRequest.objects.get_or_create(whole_estimate=receipt, target_supplier=supplier,
        defaults={'client': user, 'project': receipt.project, 'request_type': 'supplier',
                  'request_snapshot': snapshot, 'status': ServiceRequest.Status.RESPONDED})
    if created:
        post = {'delivery_date': (delivery + timedelta(days=2)).isoformat()}
        for row in rows:
            post[f"availability_{row['line_id']}"] = 'available'
            post[f"price_{row['line_id']}"] = _demo_price(row)
            if row['title'] == 'Мусорные мешки':
                post[f"offered_quantity_{row['line_id']}"] = str(Decimal(row.get('purchase_quantity', row['quantity'])) + 1)
        WholeSupplierOffer.objects.create(request=req, supplier=supplier, snapshot=offer_snapshot(post, snapshot))
    return req


def project_stage(user, receipt, req=None):
    """One primary action, with enough context to tell whose turn it is."""
    if req is None:
        if demo_available(user, receipt):
            return dict(code='demo-ready', heading=tr('Смета сохранена', 'Смета сақталды'),
                        detail=tr('Учебный ответ уже подготовлен. Внешней отправки не будет.',
                                  'Оқу жауабы дайын. Сыртқы хабарлама жіберілмейді.'),
                        label=tr('Открыть учебный ответ магазина', 'Дүкеннің оқу жауабын ашу'),
                        url=reverse('accounts:guided_demo_offer', args=(receipt.pk,)))
        if whole_supplier(receipt.project.city) is not None:
            return dict(code='ready', heading=tr('Смета сохранена', 'Смета сақталды'),
                        detail=tr('Следующий шаг за вами: проверьте состав запроса.',
                                  'Келесі қадам сізде: сұраныс құрамын тексеріңіз.'),
                        label=tr('Запросить предложение', 'Ұсыныс сұрау'),
                        url=reverse('accounts:whole_preview', args=(receipt.pk,)))
        return dict(code='saved', heading=tr('Смета сохранена', 'Смета сақталды'),
                    detail=tr('В вашем городе пока нет подключённого магазина. Смету можно открыть или скачать.',
                              'Қалаңызда әзірге қосылған дүкен жоқ. Сметаны ашуға немесе жүктеуге болады.'))
    url = reverse('accounts:whole_request', args=(req.pk,))
    contract = material_contract_state(user, req)
    if contract:
        created = contract['state'] == 'open'
        return dict(code='contract', heading=tr('Предложение принято', 'Ұсыныс қабылданды'),
                    detail=tr('Сохранённый договор доступен в проекте.' if created else
                              'Следующий шаг за вами: оформите договор поставки.',
                              'Сақталған шарт жобада қолжетімді.' if created else
                              'Келесі қадам сізде: жеткізу шартын рәсімдеңіз.'),
                    label=tr('Открыть договор' if created else 'Создать договор поставки',
                             'Шартты ашу' if created else 'Жеткізу шартын жасау'), url=contract['url'])
    if req.status in (ServiceRequest.Status.ACCEPTED, ServiceRequest.Status.REJECTED, ServiceRequest.Status.CLOSED):
        return dict(code='closed', heading=req.get_status_display(),
                    label=tr('Открыть отправленный состав', 'Жіберілген құрамды ашу'), url=url)
    if hasattr(req, 'whole_offer'):
        return dict(code='answered', heading=tr('Магазин ответил', 'Дүкен жауап берді'),
                    detail=tr('Следующий шаг за вами: проверьте цену и наличие.',
                              'Келесі қадам сізде: баға мен қолжетімділікті тексеріңіз.'),
                    label=tr('Посмотреть предложение', 'Ұсынысты қарау'), url=url)
    return dict(code='waiting', heading=tr('Сейчас отвечает магазин', 'Қазір дүкен жауап береді'),
                detail=tr('Сейчас ход за магазином. Его ответ появится в этом проекте.',
                          'Кезек дүкенде. Жауап осы жобада пайда болады.'),
                label=tr('Открыть отправленный состав', 'Жіберілген құрамды ашу'), url=url)
