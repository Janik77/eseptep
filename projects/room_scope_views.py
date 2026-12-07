"""Unified editable room draft. Uses existing private uploads and immutable estimates."""
from copy import deepcopy
from decimal import Decimal
from hashlib import sha256
import json

from django.db import transaction
from django.db.models import F
from django.http import Http404, HttpResponseBadRequest
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils.translation import get_language
from django.views.decorators.http import require_http_methods, require_POST

from accounts.models import UserProfile
from accounts.save_context import floor_project
from .models import ProjectUpload, WholePlanEstimate
from .plan_analysis import PARSER_VERSION
from .plan_views import current_analysis
from .views import accessible_uploads

SCOPE = 'room-finishes-v1'
SCOPE_LABELS = {
    'demontazh': ('Демонтаж', 'Бөлшектеу'),
    'nalivnoy-pol': ('Наливной пол', 'Құйма еден'),
    'shtukaturka': ('Штукатурка', 'Сылақ'),
    'gipsokarton-potolok': ('Гипсокартон', 'Гипсокартон'),
    'dveri': ('Двери', 'Есіктер'),
    'teplyy-pol': ('Тёплый пол', 'Жылы еден'),
    'elektrika': ('Электрика', 'Электр жұмыстары'),
    'santehnika': ('Сантехника', 'Сантехника'),
}
FIELD_LABELS = {
    'demolition_area': ('Площадь демонтажа, м²', 'Бөлшектеу ауданы, м²'),
    'demolition_type': ('Что предстоит снять', 'Не алынады'),
    'electrical_floor_area': ('Площадь помещения, м²', 'Бөлме ауданы, м²'),
    'rooms': ('Количество помещений в расчёте', 'Есептегі бөлме саны'),
    'plumbing_floor_area': ('Площадь зоны, м²', 'Аймақ ауданы, м²'),
    'bathrooms': ('Количество санузлов', 'Санторап саны'),
    'plaster_area': ('Площадь штукатурки, м²', 'Сылақ ауданы, м²'),
    'plaster_thickness_cm': ('Толщина штукатурки, см', 'Сылақ қалыңдығы, см'),
    'drywall_area': ('Площадь обшивки или перегородки, м²', 'Қаптама немесе қалқа ауданы, м²'),
    'construction_type': ('Тип конструкции', 'Құрылым түрі'),
    'leveling_area': ('Площадь заливки, м²', 'Құю ауданы, м²'),
    'leveling_thickness_cm': ('Средняя толщина смеси, см', 'Қоспаның орташа қалыңдығы, см'),
    'door_count': ('Количество дверей', 'Есік саны'),
    'heated_area': ('Активная площадь обогрева, м²', 'Белсенді жылыту ауданы, м²'),
    'heating_type': ('Тип тёплого пола', 'Жылы еден түрі'),
}
REVIEW_LABELS = {
    'surfaces_and_existing_materials': ('Поверхности и существующие материалы', 'Беттер мен қолданыстағы материалдар'),
    'debris_disposal': ('Объём и вывоз отходов', 'Қалдықтың көлемі мен шығарылуы'),
    'point_schedule': ('Точки на плане', 'Жоспардағы нүктелер'),
    'cable_routes': ('Длины трасс кабеля', 'Кабель жолының ұзындығы'),
    'protective_devices': ('Защита по проекту электрика', 'Электрик жобасындағы қорғаныс'),
    'fixture_schedule': ('Перечень приборов', 'Құралдар тізімі'),
    'pipe_routes': ('Длины трасс труб', 'Құбыр жолының ұзындығы'),
    'substrate_and_product_specification': ('Основание и техкарта смеси', 'Негіз бен қоспа техкартасы'),
    'construction_dimensions': ('Размеры конструкции и проёмов', 'Құрылым мен ойықтардың өлшемдері'),
    'board_and_frame_specification': ('Спецификация листов и каркаса', 'Парақ пен қаңқаның сипаттамасы'),
    'substrate_and_primer_consumption': ('Основание и расход грунтовки по техкарте', 'Негіз және техкартаға сай астар шығыны'),
    'opening_dimensions': ('Размеры дверных проёмов', 'Есік ойықтарының өлшемдері'),
    'door_and_fittings_specification': ('Состав дверного комплекта', 'Есік жиынтығының құрамы'),
    'unheated_zones': ('Исключённые из обогрева зоны', 'Жылытылмайтын аймақтар'),
    'heating_layout_and_specification': ('Укладка и спецификация системы', 'Төсеу және жүйе сипаттамасы'),
}
CURRENT_KEY = 'whole_room_scope_id'
GEOMETRY_FIELDS = ('name', 'area_m2', 'length_m', 'width_m', 'perimeter_m', 'height_m',
                   'door_width_m', 'door_height_m', 'window_width_m', 'window_height_m',
                   'door_count', 'window_count', 'openings_m2', 'wall_area_m2')
WORK_FIELDS = {'floor': 'floor_sku', 'walls': 'walls_sku', 'ceiling': 'ceiling_sku'}


def tr(ru, kk):
    return kk if (get_language() or '').startswith('kk') else ru


def current_key(snapshot):
    return CURRENT_KEY if snapshot.get('scope') == SCOPE else 'whole_estimate_id'


def active_revision(upload, estimate):
    return (upload.ai_summary or {}).get(current_key(estimate.snapshot)) == estimate.pk


def source_url(upload, project, name='whole_plan'):
    url = reverse(f'projects:{name}', args=(upload.pk,))
    return f'{url}?project={project.pk}' if project else url


def _blank(i=0):
    return {'id': str(i), **dict.fromkeys((*GEOMETRY_FIELDS, *WORK_FIELDS.values()), ''),
            'source': 'manual'}


def _initial(legacy, analysis):
    src = legacy.snapshot.get('rooms', []) if legacy else (
        analysis.rooms if analysis and analysis.status == 'completed' else [])
    result = []
    for i, old in enumerate(src[:20]):
        # A room area is evidence for the floor, not evidence for wall lengths.
        row = _blank(i)
        row.update(name=old.get('name') or tr('Комната', 'Бөлме') + f' {i+1}',
                   area_m2=str(old.get('area') or ''), source=old.get('source', 'plan'))
        if old.get('finish_source') == 'user' and old.get('finish') in ('laminate', 'spc', 'tile'):
            row['floor_sku'] = {'tile': 'floor_tile'}.get(old['finish'], old['finish'])
        result.append(row)
    return result or [_blank()]


def _selected_fields(post, original, catalog):
    room = dict(original)
    prefix = f"room-{room['id']}-"
    for key in GEOMETRY_FIELDS:
        if prefix + key not in post:
            continue
        value = post[prefix + key].strip()
        if len(value) > (100 if key == 'name' else 22) or any(ord(c) < 32 for c in value):
            raise ValueError('invalid_field')
        if key == 'area_m2' and value and value.replace(',', '.') != room.get(key, '').replace(',', '.'):
            room['source'] = 'manual'
        room[key] = value
    for category, key in WORK_FIELDS.items():
        if prefix + key in post:
            chosen = post[prefix + key]
            if chosen and catalog.get(chosen, {}).get('category') != category:
                raise ValueError('invalid_product')
            room[key] = chosen
    return room


def _input(rooms):
    data = []
    for room in rooms:
        works = {surface: {'sku': room[key]} for surface, key in WORK_FIELDS.items() if room.get(key)}
        if 'walls' in works and room.get('wall_area_m2'):
            works['walls']['area_m2'] = room['wall_area_m2']
        openings = [
            {'width_m': room.get(f'{kind}_width_m'), 'height_m': room.get(f'{kind}_height_m'),
             'count': room.get(f'{kind}_count') or 1}
            for kind in ('door', 'window')
            if any(room.get(f'{kind}_{field}') for field in ('width_m','height_m','count'))
        ]
        data.append({**room, 'name': room.get('name') or tr('Комната', 'Бөлме'),
                     'works': works, 'openings': openings})
    return data


def _snapshot(rooms, result, default_height, analysis_id, legacy_estimate_id=None):
    procurement = []
    for item in result['purchase']:
        total, price = item.get('total'), item.get('unit_price')
        quantity, size = str(item.get('quantity') or ''), item.get('package_size')
        need = str(item.get('need') or '0')
        unit_code = str(item.get('need_unit') or item.get('unit') or '')
        unit = {'m2': 'м²', 'm': 'м', 'l': 'л', 'kg': 'кг'}.get(unit_code, unit_code)
        slug = item.get('calculator_slug') or {
            'laminate': 'laminat-spc-parket', 'spc': 'laminat-spc-parket', 'floor_tile': 'plitka-keramogranit',
            'wall_tile': 'plitka-keramogranit', 'wall_paint': 'malyarka', 'ceiling_pvc': 'natyazhnoy-potolok',
        }.get(item['sku'], '')
        line = {'title': item.get('label_ru') or item.get('label') or item['sku'],
                'title_kk': item.get('label_kk') or item.get('label') or item['sku'],
                'unit': unit, 'quantity': need, 'unit_price': price, 'line_total': total,
                'finish': item['category'], 'material_key': item['sku'], 'variant': '',
                'specification': item['sku'], 'calculator_slug': slug,
                'scope_line': item}
        if item.get('sale_unit') == 'pack' and size:
            line.update(purchase_quantity=quantity, purchase_unit='pack', pack_coverage=str(size),
                        purchase_covered_quantity=str(Decimal(quantity)*Decimal(str(size))),
                        price_basis='pack')
        procurement.append(line)
    view_rooms = []
    known_area = Decimal('0')
    for raw, calc in zip(rooms, result['rooms']):
        geom = calc['geometry']
        area = geom.get('floor_m2')
        if area:
            known_area += Decimal(area)
        view_rooms.append({'index': int(raw['id']), 'name': calc['name'], 'known': area is not None,
                           'area': area, 'finish': raw['floor_sku'], 'source': raw['source'],
                           'materials': [], 'multiroom': calc})
    subtotal = result.get('known_total')
    priced_count = sum(r['line_total'] is not None for r in procurement)
    complete = bool(procurement) and priced_count == len(procurement) and not result.get('issues')
    return {'scope': SCOPE, 'version': PARSER_VERSION, 'analysis_id': analysis_id,
            'legacy_estimate_id': legacy_estimate_id, 'rooms': view_rooms,
            'scope_inputs': rooms, 'scope_result': result, 'default_height': default_height,
            'known_area': str(known_area), 'unknown_rooms': sum(not r['known'] for r in view_rooms),
            'procurement': procurement, 'priced_subtotal': str(subtotal) if subtotal is not None else '0',
            'prices_complete': complete, 'materials_total': subtotal if complete else None,
            'price_source': None, 'price_version': None, 'priced_positions': priced_count,
            'total_positions': len(procurement), 'total': None, 'work_total': None}


@transaction.atomic
def _save(upload, scope, legacy, snapshot):
    # Acquire the upload row before reading its summary; preserve other pointers.
    ProjectUpload.objects.filter(pk=upload.pk).update(ai_status=F('ai_status'))
    upload.refresh_from_db(fields=['ai_summary'])
    summary = dict(upload.ai_summary or {})
    if summary.get(CURRENT_KEY) != (scope.pk if scope else None):
        raise ValueError('stale')
    if not scope and summary.get('whole_estimate_id') != (legacy.pk if legacy else None):
        raise ValueError('stale')
    data = json.dumps(snapshot, sort_keys=True, ensure_ascii=False, separators=(',', ':'))
    record, _ = WholePlanEstimate.objects.get_or_create(
        upload=upload, fingerprint=sha256(data.encode()).hexdigest(), defaults={'snapshot': snapshot})
    if summary.get(CURRENT_KEY) != record.pk:
        summary[CURRENT_KEY] = record.pk
        upload.ai_summary = summary
        upload.save(update_fields=['ai_summary'])
    return record


@require_http_methods(['GET', 'POST'])
def room_scope(request, pk):
    from .multiroom_estimate import calculate_estimate, get_catalog
    upload = get_object_or_404(accessible_uploads(request), pk=pk)
    project = floor_project(request)
    records = WholePlanEstimate.objects.filter(upload=upload, snapshot__version=PARSER_VERSION)
    pointers = upload.ai_summary or {}
    scope = records.filter(pk=pointers.get(CURRENT_KEY), snapshot__scope=SCOPE).first()
    legacy = records.filter(pk=pointers.get('whole_estimate_id')).first()
    analysis = current_analysis(upload) if upload.file else None
    rooms = scope.snapshot['scope_inputs'] if scope else _initial(legacy, analysis)
    default_height = scope.snapshot.get('default_height', '') if scope else ''
    result = scope.snapshot.get('scope_result') if scope else None
    catalog = get_catalog()
    error = ''
    current = scope or legacy
    if request.method == 'POST':
        if request.POST.get('estimate_id', '') != (str(current.pk) if current else ''):
            return HttpResponseBadRequest(tr('Расчёт изменился. Обновите страницу.', 'Есеп өзгерді. Бетті жаңартыңыз.'))
        try:
            rooms = [_selected_fields(request.POST, row, catalog) for row in rooms]
            default_height = request.POST.get('default_height', '').strip()
            if len(default_height) > 22:
                raise ValueError('invalid_height')
            action = request.POST.get('action')
            removal = request.POST.get('remove_room')
            if removal:
                if not any(row['id'] == removal for row in rooms):
                    raise ValueError('room_missing')
                rooms = [row for row in rooms if row['id'] != removal] or [_blank()]
                # Keep room edits if another POST follows a non-saved UI operation.
                # The persisted snapshot below contains the exact updated room list.
            elif action == 'add_room':
                if len(rooms) >= 20:
                    raise ValueError('room_limit')
                rooms.append(_blank(max(int(row['id']) for row in rooms) + 1))
            elif action != 'calculate':
                raise ValueError('unknown_action')
            calculation = calculate_estimate(_input(rooms), default_height=default_height)
            snapshot = _snapshot(rooms, calculation, default_height, analysis.pk if analysis else None,
                                 legacy.pk if legacy else None)
            if scope:
                previous = scope.snapshot
                prior_by_room = {row['id']: row for row in (previous.get('scope_result') or {}).get('rooms', [])}
                new_by_room = {row['id']: row for row in calculation.get('rooms', [])}
                saved_details = []
                for detail in previous.get('scope_categories', []):
                    room_id = detail['room_id']
                    if room_id not in new_by_room:
                        continue
                    previous_geo = prior_by_room.get(room_id, {}).get('geometry')
                    updated_geo = new_by_room[room_id]['geometry']
                    saved_details.append({**detail, 'room_name': new_by_room[room_id]['name'],
                                          'stale': bool(detail['stale'] or previous_geo != updated_geo)})
                snapshot['scope_categories'] = saved_details
            scope = _save(upload, scope, legacy, snapshot)
            return redirect(source_url(upload, project, 'room_scope') + ('#rooms' if removal or action == 'add_room' else '#estimate'))
        except (ValueError, ArithmeticError):
            error = tr('Проверьте размеры, материалы и версию расчёта. Данные не заменены.',
                       'Өлшемдерді, материалдарды және есеп нұсқасын тексеріңіз. Деректер өзгертілген жоқ.')
            result = None
    def label(item):
        return item.get('label_kk' if (get_language() or '').startswith('kk') else 'label_ru') or item.get('label')
    option_sets = {key: [{'sku': sku, 'code': sku, 'label': label(item), 'label_kk': item.get('label_kk')} for sku, item in catalog.items() if item.get('category') == key]
                   for key in WORK_FIELDS}
    plan_url = reverse('projects:plan_image', args=(pk, 1)) if upload.file else None
    extra = scope.snapshot.get('scope_categories', []) if scope else []
    has_result = bool(scope and result and (result.get('purchase') or any(not x['stale'] for x in extra)))
    category_rows = [{'id': row['id'], 'name': row['name'],
                      'links': [{'label': tr(*labels),
                                 'url': reverse('projects:scope_category', args=(pk, row['id'], slug)) +
                                        (f'?project={project.pk}' if project else '')}
                                for slug, labels in SCOPE_LABELS.items()]} for row in rooms] if scope else []
    client = getattr(getattr(request.user, 'profile', None), 'role', None) == UserProfile.Role.CLIENT
    save_href = reverse('accounts:save_whole', args=(scope.pk,)) + '?next=save' if has_result and client else None
    return render(request, 'projects/multiroom.html', {
        'upload': upload, 'project': project, 'analysis': analysis, 'source_href': source_url(upload, project) if upload.file else reverse('projects:upload'),
        'rooms': rooms, 'default_height': default_height, 'result': result,
        'estimate': scope or legacy, 'error': error,
        'plan_url': plan_url, 'drawing_url': plan_url, 'drawing_is_pdf': False,
        'save_href': save_href,
        'guest_save_href': reverse('accounts:whole_guest_save', args=(scope.pk,)) if has_result and not request.user.is_authenticated else None,
        'pdf_href': reverse('projects:whole_pdf', args=(pk, scope.pk)) if has_result else None,
        'scope_categories': extra, 'category_rows': category_rows,
        'catalog': option_sets, 'floor_options': option_sets['floor'],
        'wall_options': option_sets['walls'], 'ceiling_options': option_sets['ceiling'],
    }, status=400 if error else 200)

@require_POST
def manual_room_scope(request):
    project = floor_project(request)
    if request.user.is_authenticated:
        if getattr(getattr(request.user, 'profile', None), 'role', None) != UserProfile.Role.CLIENT:
            from django.http import Http404
            raise Http404
        owner = request.user
        key = ''
    else:
        if not request.session.session_key:
            request.session.create()
        owner = None
        key = request.session.session_key
    upload = ProjectUpload.objects.create(user=owner, guest_session_key=key, comment='MANUAL_ROOM_SCOPE', ai_summary={})
    return redirect(source_url(upload, project, 'room_scope'))


@require_http_methods(['GET', 'POST'])
def scope_category(request, pk, room_id, slug):
    from calculators.definitions import CALCULATORS_BY_SLUG
    from .scope_adapters import ADAPTERS, REVIEW_FIELDS, category_estimate

    upload = get_object_or_404(accessible_uploads(request), pk=pk)
    project = floor_project(request)
    if slug not in SCOPE_LABELS or slug not in ADAPTERS:
        raise Http404
    pointers = upload.ai_summary or {}
    scope = get_object_or_404(WholePlanEstimate, upload=upload, pk=pointers.get(CURRENT_KEY), snapshot__scope=SCOPE)
    result_room = next((r for r in scope.snapshot['scope_result']['rooms'] if r['id'] == str(room_id)), None)
    if result_room is None:
        raise Http404
    room = {'id': result_room['id'], 'name': result_room['name']}
    previous = next((item for item in scope.snapshot.get('scope_categories', [])
                     if item['room_id'] == str(room_id) and item['slug'] == slug), None)
    attrs = ADAPTERS[slug][0]
    measure = dict(previous.get('measurements', {})) if previous else {}
    back = source_url(upload, project, 'room_scope') + '#additional-categories'
    if request.method == 'POST':
        if request.POST.get('scope_id') != str(scope.pk):
            return HttpResponseBadRequest(tr('Расчёт изменился. Откройте актуальную версию.',
                                            'Есеп өзгерді. Ағымдағы нұсқаны ашыңыз.'))
        measure = {field: request.POST.get(field, '').strip() for field in attrs.values()}
        if any(len(value) > 55 for value in measure.values()):
            return HttpResponseBadRequest(tr('Проверьте параметры расчёта.', 'Есеп параметрлерін тексеріңіз.'))
    geom = result_room['geometry']
    report = category_estimate(slug, measure, {'floor_area': geom.get('floor_m2'), 'wall_area': geom.get('wall_m2')})
    can_apply = request.method == 'POST' and report['status'] == 'preliminary' and bool(report['materials'])
    if request.method == 'POST' and request.POST.get('action') == 'add_to_estimate':
        if not can_apply:
            return HttpResponseBadRequest(tr('Уточните параметры перед сохранением.', 'Сақтау алдында параметрлерді нақтылаңыз.'))
        snapshot = deepcopy(scope.snapshot)
        new = {'slug': slug, 'title': SCOPE_LABELS[slug][0], 'title_kk': SCOPE_LABELS[slug][1],
               'room_id': str(room_id), 'room_name': room['name'], 'stale': False,
               'measurements': measure, 'report': report}
        categories = snapshot.setdefault('scope_categories', [])
        categories[:] = [item for item in categories if (item['room_id'], item['slug']) != (str(room_id), slug)]
        categories.append(new)
        try:
            _save(upload, scope, None, snapshot)
        except ValueError:
            return HttpResponseBadRequest(tr('Расчёт изменился. Откройте актуальную версию.',
                                              'Есеп өзгерді. Ағымдағы нұсқаны ашыңыз.'))
        return redirect(back)
    fields = {field['name']: field for field in CALCULATORS_BY_SLUG[slug]['fields']}
    parameters = []
    for key, client_key in attrs.items():
        source_field = fields.get(key, {})
        vals = source_field.get('options', [])
        value = measure.get(client_key, '')
        source = report['sources'].get(client_key)
        if not value and source == 'verified_room_geometry':
            fallback_key = ADAPTERS[slug][1].get(key)
            value = geom.get('floor_m2' if fallback_key == 'floor_area' else 'wall_m2') or ''
        labels = FIELD_LABELS[client_key]
        parameters.append({'key': client_key, 'label': labels[0], 'label_kk': labels[1],
                           'value': value, 'options': vals, 'source': source,
                           'required': True, 'error': report['invalid'].get(client_key)})
    return render(request,'projects/scope_category.html',{
        'category': {'slug': slug, 'title': SCOPE_LABELS[slug][0], 'title_kk': SCOPE_LABELS[slug][1]},
        'room': room, 'parameters': parameters,
        'report': report if request.method == 'POST' else None, 'can_apply': can_apply,
        'back_href': back, 'scope_id': scope.pk,
        'review_items': [{'label': REVIEW_LABELS[key][0], 'label_kk': REVIEW_LABELS[key][1]} for key in REVIEW_FIELDS[slug]],
    })
