from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch
from urllib.parse import parse_qs, urlsplit

from django.conf import settings
from django.contrib.auth import get_user_model
from django.contrib.auth.models import AnonymousUser, Group
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import TestCase, override_settings
from django.urls import reverse

from core.closed_pilot import INVITED_GROUP
from projects.models import PlanAnalysis, PlanAnalysisBudget, ProjectUpload
from projects.plan_access import plan_ai_state
from projects.plan_analysis import PlanError


@override_settings(PLAN_AI_ENABLED=False, ESEPTEP_DEMO_MODE=False)
class PlanEntryTests(TestCase):
    def setUp(self):
        self.media = TemporaryDirectory()
        self.addCleanup(self.media.cleanup)
        media = override_settings(MEDIA_ROOT=self.media.name)
        media.enable()
        self.addCleanup(media.disable)

    def test_home_routes_and_my_projects_login_target(self):
        response = self.client.get(reverse('core:home'))
        for label in ('Посчитать материалы', 'Рассчитать по плану', 'Оценить ремонт под ключ', 'Мои проекты'):
            self.assertContains(response, label)
        target = reverse('accounts:dashboard_client')
        redirect = self.client.get(target)
        self.assertEqual(parse_qs(urlsplit(redirect.url).query)['next'], [target])

    def test_bilingual_choices_carry_no_provider_claim_when_disabled(self):
        for language, own, ready, unavailable, manual in (
            ('ru', 'Загрузить свой план', 'Выбрать готовый план', 'ИИ сейчас недоступен.', 'Сохранить план и ввести площади'),
            ('kk', 'Өз жоспарыңызды жүктеу', 'Дайын жоспарды таңдау', 'ЖИ талдауы қазір қолжетімсіз.', 'Жоспарды сақтап, аудандарды енгізу'),
        ):
            self.client.cookies[settings.LANGUAGE_COOKIE_NAME] = language
            response = self.client.get(reverse('projects:upload'))
            self.assertContains(response, own)
            self.assertContains(response, ready)
            self.assertNotContains(response, unavailable)
            self.assertNotContains(response, 'data-live-upload-disclosure')
            self.assertContains(response, manual)
            self.assertContains(response, 'value="save_plan"')
            self.assertNotContains(response, 'value="upload_calculate"')

    def test_manual_upload_preserves_original_and_never_calls_provider(self):
        with patch('projects.plan_analysis.responses_create') as provider:
            path = Path(settings.BASE_DIR, 'tests/fixtures/plans/apartment-explication.pdf')
            response = self.client.post(reverse('projects:upload'), {
                'action': 'save_plan', 'file': SimpleUploadedFile(path.name, path.read_bytes()),
            })
            upload = ProjectUpload.objects.get()
            self.assertRedirects(response, reverse('projects:whole_plan', args=[upload.pk]))
            self.assertEqual(upload.file.read(), path.read_bytes())
            result = self.client.get(response.url)
            preview_url = reverse('projects:plan_image', args=[upload.pk, 1])
            self.assertContains(result, 'id="drawing"')
            self.assertContains(result, preview_url)
            preview = self.client.get(preview_url)
            self.assertEqual(preview.status_code, 200)
            self.assertEqual(preview['Content-Type'], 'image/jpeg')
            provider.assert_not_called()

    @override_settings(PLAN_AI_ENABLED=True, OPENAI_API_KEY='test-key',
                       OPENAI_MODEL='gpt-6.1-sol', OPENAI_LIVE_CONFIRMED=True,
                       OPENAI_PILOT_MAX_RESERVED_CENTS=20, PRODUCTION=False,
                       CONTRACT_DEMO_ENABLED=False, LOCAL_AI_BUDGET_PATH='',
                       CONTRACT_OFFLINE_MOCK=False, ESEPTEP_CLOSED_PILOT=False)
    def test_failed_analysis_leaves_original_downloadable_and_manual_link(self):
        landing = self.client.get(reverse('projects:upload'))
        self.assertContains(landing, 'data-live-upload-disclosure')
        self.assertContains(landing, 'По кнопке файл отправится в OpenAI для распознавания.')
        self.assertContains(landing, 'value="upload_calculate"')
        path = Path(settings.BASE_DIR, 'tests/fixtures/plans/apartment-explication.pdf')
        with patch('projects.plan_analysis.analyze', side_effect=PlanError('not_configured')) as analyze:
            response = self.client.post(reverse('projects:upload'), {
                'action': 'upload_calculate', 'file': SimpleUploadedFile(path.name, path.read_bytes()),
            }, follow=True)
        analyze.assert_called_once()
        upload = ProjectUpload.objects.get()
        self.assertContains(response, 'План сохранён')
        self.assertContains(response, 'data-manual-plan')
        download = self.client.get(reverse('projects:download', args=[upload.pk]))
        try:
            self.assertEqual(b''.join(download.streaming_content), path.read_bytes())
        finally:
            download.close()

    @override_settings(ESEPTEP_CLOSED_PILOT=True)
    def test_invited_hosted_account_can_open_ready_plan_without_paid_access(self):
        invited = get_user_model().objects.create_user(username='test-invite')
        invited.groups.add(Group.objects.create(name=INVITED_GROUP))
        self.client.force_login(invited)
        with patch('projects.plan_analysis.responses_create') as provider:
            response = self.client.post(reverse('projects:upload'), {'sample': 'two-room'}, follow=True)
            self.assertContains(response, 'Готовый учебный расчёт')
            fixture = PlanAnalysis.objects.get(model='offline-fixture', upload__user=invited)
            self.assertEqual(len(fixture.rooms), 5)
            provider.assert_not_called()


class PlanAIStateTests(TestCase):
    @override_settings(PLAN_AI_ENABLED=True, OPENAI_API_KEY='test-key',
                       OPENAI_MODEL='gpt-6.1-sol', OPENAI_LIVE_CONFIRMED=True,
                       OPENAI_PILOT_MAX_RESERVED_CENTS=20, PRODUCTION=False,
                       CONTRACT_DEMO_ENABLED=False, LOCAL_AI_BUDGET_PATH='',
                       CONTRACT_OFFLINE_MOCK=False, ESEPTEP_CLOSED_PILOT=False)
    def test_preflight_respects_confirmation_and_budget_without_reserving(self):
        user = AnonymousUser()
        self.assertEqual(plan_ai_state(user), 'live')
        self.assertFalse(PlanAnalysisBudget.objects.exists())
        with override_settings(OPENAI_LIVE_CONFIRMED=False):
            self.assertEqual(plan_ai_state(user), 'unavailable')
        PlanAnalysisBudget.objects.create(pk=1, reserved_cents=20)
        self.assertEqual(plan_ai_state(user), 'unavailable')
        self.assertEqual(PlanAnalysisBudget.objects.get(pk=1).reserved_cents, 20)
