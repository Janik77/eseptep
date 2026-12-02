from core.localization import render
from django.utils.translation import gettext as _
from django.contrib import messages
from django.http import Http404
from django.core.exceptions import ValidationError
from django.shortcuts import redirect

from accounts.models import ClientProject, ServiceRequest, UserProfile

from .definitions import CALCULATORS, CALCULATORS_BY_SLUG, SEGMENT_MULTIPLIERS
from .services import calculate_materials, save_calculation_for_user
from .validation import InputValidationError, validate_calculator_input

RECOMMENDED_MASTERS = [
    {
        'name': 'Азамат Рахимов',
        'photo': 'https://images.unsplash.com/photo-1560250097-0b93528c311a?auto=format&fit=crop&w=360&q=80',
        'rating': '4.9',
        'specialization': 'Черновые работы',
        'experience': '9 лет опыта',
        'city': 'Алматы',
        'status': 'Свободен',
    },
    {
        'name': 'Айдана Сеитова',
        'photo': 'https://images.unsplash.com/photo-1494790108377-be9c29b29330?auto=format&fit=crop&w=360&q=80',
        'rating': '5.0',
        'specialization': 'Плитка и санузлы',
        'experience': '7 лет опыта',
        'city': 'Астана',
        'status': 'Свободен',
    },
    {
        'name': 'Бригада Qurylys Pro',
        'photo': 'https://images.unsplash.com/photo-1507003211169-0a1dd7228f2d?auto=format&fit=crop&w=360&q=80',
        'rating': '4.8',
        'specialization': 'Ремонт под ключ',
        'experience': '12 лет опыта',
        'city': 'Алматы',
        'status': 'Свободен',
    },
    {
        'name': 'Руслан Темир',
        'photo': 'https://images.unsplash.com/photo-1500648767791-00dcc994a43e?auto=format&fit=crop&w=360&q=80',
        'rating': '4.9',
        'specialization': 'Электрика',
        'experience': '8 лет опыта',
        'city': 'Шымкент',
        'status': 'Свободен',
    },
    {
        'name': 'Мария Волкова',
        'photo': 'https://images.unsplash.com/photo-1580489944761-15a19d654956?auto=format&fit=crop&w=360&q=80',
        'rating': '4.7',
        'specialization': 'Дизайн + отделка',
        'experience': '6 лет опыта',
        'city': 'Алматы',
        'status': 'Свободен',
    },
    {
        'name': 'Ержан Мусин',
        'photo': 'https://images.unsplash.com/photo-1519085360753-af0119f7cbe7?auto=format&fit=crop&w=360&q=80',
        'rating': '4.8',
        'specialization': 'Сантехника',
        'experience': '10 лет опыта',
        'city': 'Караганда',
        'status': 'Свободен',
    },
]

MATERIAL_SELLERS = [
    {
        'name': 'СтройМарт Astana',
        'price': 'от ₸ 3 200',
        'delivery': 'Доставка 2–3 часа',
        'address': 'пр. Кабанбай Батыра, 48',
        'availability': 'В наличии: 142 позиции',
        'whatsapp': 'https://wa.me/?text=ESEPTEP%20-%20хочу%20заказать%20материалы%20в%20СтройМарт%20Astana',
    },
    {
        'name': 'Keruen Build Market',
        'price': 'от ₸ 4 100',
        'delivery': 'Доставка сегодня',
        'address': 'ул. Сыганак, 16/5',
        'availability': 'В наличии: плитка, клей, СВП',
        'whatsapp': 'https://wa.me/?text=ESEPTEP%20-%20нужен%20счёт%20Keruen%20Build%20Market',
    },
    {
        'name': 'ДомСтрой склад',
        'price': 'от ₸ 2 850',
        'delivery': 'Самовывоз + доставка',
        'address': 'ул. Алаш, 29',
        'availability': 'В наличии: ГКЛ, профиль, смеси',
        'whatsapp': 'https://wa.me/?text=ESEPTEP%20-%20заказ%20материалов%20ДомСтрой%20склад',
    },
    {
        'name': 'MegaPlitka Astana',
        'price': 'от ₸ 6 900 / м²',
        'delivery': 'Доставка завтра',
        'address': 'пр. Туран, 55',
        'availability': 'В наличии: 38 коллекций',
        'whatsapp': 'https://wa.me/?text=ESEPTEP%20-%20подберите%20плитку%20MegaPlitka%20Astana',
    },
]

def calculators_home(request):
    return render(request, 'calculators/home.html', {'calculators': CALCULATORS})


def calculator_detail(request, slug):
    calculator = CALCULATORS_BY_SLUG.get(slug)
    if calculator is None:
        raise Http404('Калькулятор не найден')

    preview = request.method == 'GET' and request.GET.get('_preview') in {'0', '1'}
    source = request.POST if request.method == 'POST' else (request.GET if preview else None)
    calculate = request.method == 'POST' or (preview and request.GET.get('_preview') == '1')
    form_data = _get_form_data(calculator, source)
    if source is not None and 'selected_variant' in source:
        form_data['selected_variant'] = source.get('selected_variant')
    field_errors = {}
    if calculate:
        try:
            validate_calculator_input(calculator, form_data)
        except InputValidationError as exc:
            field_errors = exc.errors
    plan_token = source.get('plan_token', '') if source is not None else ''
    plan_source = None
    if plan_token:
        from projects.plan_views import confirmed_source
        try:
            plan_source = confirmed_source(request, plan_token, slug, form_data)
        except ValidationError as exc:
            field_errors['area'] = exc.messages[0]
        # Bind source confirmation into the existing signed save intent.
        form_data['plan_token'] = plan_token
    form_errors = list(field_errors.values())
    form_fields = _get_form_fields(calculator, form_data)
    for field in form_fields:
        field['error'] = field_errors.get(field['name'])
    result = None

    if calculate and not form_errors:
        result = calculate_materials(calculator, form_data)
        from .pricing import attach_quotation
        attach_quotation(slug, result)
        if plan_source:
            result['plan_source'] = plan_source
        action = request.POST.get('action') if request.method == 'POST' else None

        if action in {'save_estimate', 'request_master', 'request_supplier'}:
            from .submissions import submit_result
            try:
                calculation = submit_result(request.user, slug, form_data, request.POST, result, save_calculation_for_user)
            except ValidationError as error:
                form_errors.extend(error.messages)
                result = calculate_materials(calculator, form_data)
                attach_quotation(slug, result)
            else:
                if action == 'request_master':
                    messages.success(request, _('Смета сохранена и заявка мастерам отправлена.'))
                elif action == 'request_supplier':
                    messages.success(request, _('Смета сохранена и запрос поставщикам отправлен.'))
                else:
                    messages.success(request, _('Смета сохранена в личный кабинет.'))
                return redirect('accounts:calculation_detail', calculation_id=calculation.pk)
    if result:
        from .offers import attach_offers
        attach_offers(result)
    from .submissions import result_token
    from accounts.release_recipients import legacy_broadcast_enabled
    return render(
        request,
        'calculators/detail.html',
        {
            'plan_token': plan_token,
            'plan_source': plan_source,
            'calculator': calculator,
            'form_data': form_data,
            'form_fields': form_fields,
            'segments': SEGMENT_MULTIPLIERS,
            'result': result,
            'submission_token': result_token(request.user, slug, form_data) if result else '',
            'form_errors': form_errors,
            'calculators': CALCULATORS,
            'recommended_masters': RECOMMENDED_MASTERS,
            'material_sellers': MATERIAL_SELLERS,
            'client_projects': ClientProject.objects.filter(user=request.user, status__in=['draft', 'calculated']) if request.user.is_authenticated else ClientProject.objects.none(),
            'can_save_calculation': request.user.is_authenticated and getattr(getattr(request.user, 'profile', None), 'role', None) == UserProfile.Role.CLIENT,
            'selected_project_id': (source or {}).get('project_id', ''),
            'show_auth_save_cta': not request.user.is_authenticated,
            'legacy_broadcast_enabled': legacy_broadcast_enabled(),
        },
    )

def _get_form_data(calculator, post_data=None):
    form_data = {}
    for field in calculator.get('fields', []):
        default = field.get('default', '')
        form_data[field['name']] = post_data.get(field['name'], '') if post_data is not None else str(default)
    return form_data


def _get_form_fields(calculator, form_data):
    fields = []
    for field in calculator.get('fields', []):
        value = form_data.get(field['name'], field.get('default', ''))
        prepared = {**field, 'value': value, 'display_value': value}
        if field.get('type') == 'select':
            prepared['display_value'] = next(
                (option['label'] for option in field.get('options', []) if option['value'] == value),
                value,
            )
        fields.append(prepared)
    return fields
