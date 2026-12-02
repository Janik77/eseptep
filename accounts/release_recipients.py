"""Fail-closed name-to-city routing; roles alone do not authorize a partner."""
from django.conf import settings

from repairs.models import city_key

from .models import MasterProfile, SupplierProfile, UserProfile


def live_market_enabled():
    return bool(settings.ESEPTEP_LIVE_MARKET and not settings.ESEPTEP_DEMO_MODE)


def legacy_broadcast_enabled():
    # Keep existing development fixtures only. Never expose unassigned customer
    # requests to self-registered partner accounts in a real workflow.
    return not (settings.PRODUCTION or live_market_enabled())


def _partner(city, routes, model, role, condition):
    key = city_key(city or '')
    if not key or not live_market_enabled():
        return None
    matches = [username for configured_city, username in routes.items()
               if city_key(configured_city) == key]
    if len(matches) != 1 or not isinstance(matches[0], str):
        return None
    username = matches[0].strip()
    fixture_accounts = ('demo-supplier@example.test', 'demo-master@example.test')
    if not username or username.casefold() in fixture_accounts:
        return None
    filters = dict(user__username=username, user__is_active=True, user__profile__role=role, **condition)
    if settings.ESEPTEP_CLOSED_PILOT:
        from core.closed_pilot import INVITED_GROUP
        filters['user__groups__name'] = INVITED_GROUP
    profile = model.objects.filter(**filters).first()
    return profile if profile and city_key(profile.city) == key else None


def live_supplier(city):
    return _partner(city, settings.ESEPTEP_LIVE_SUPPLIERS, SupplierProfile,
                    UserProfile.Role.SUPPLIER, {'is_active': True})


def live_master(city):
    return _partner(city, settings.ESEPTEP_LIVE_MASTERS, MasterProfile,
                    UserProfile.Role.MASTER, {'is_available': True})


def whole_supplier(city):
    if live_market_enabled():
        return live_supplier(city)
    from .views import _meeting_supplier
    return _meeting_supplier()
