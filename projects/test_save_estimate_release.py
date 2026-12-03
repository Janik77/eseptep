from tempfile import TemporaryDirectory
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.test import Client, TestCase, override_settings
from django.urls import reverse

from accounts.models import ClientProject, SavedWholeEstimate, ServiceRequest, UserProfile


@override_settings(ESEPTEP_DEMO_MODE=False, PLAN_AI_ENABLED=False)
class SaveEstimateReleaseTests(TestCase):
    def setUp(self):
        media = TemporaryDirectory()
        self.addCleanup(media.cleanup)
        private = override_settings(PRIVATE_MEDIA_ROOT=media.name)
        private.enable()
        self.addCleanup(private.disable)
        self.owner = self.user('owner')
        self.other = self.user('other')
        self.project = self.project_for(self.owner, 'Моя квартира')
        self.foreign = self.project_for(self.other, 'Скрытое название')

    def user(self, name):
        user = get_user_model().objects.create_user(f'{name}@example.test', password='Example-Test-Only-348')
        UserProfile.objects.create(user=user, role=UserProfile.Role.CLIENT, city='Шымкент')
        return user

    def project_for(self, user, name):
        return ClientProject.objects.create(user=user, title=name, city='Шымкент', area_m2=40, rooms=4)

    def example(self, data=None, client=None):
        return (client or self.client).post(reverse('projects:upload'), {'sample':'apartment-40', **(data or {})}, follow=True)

    def test_in_project_preserves_context_after_calculation_and_saves_one_copy(self):
        self.client.force_login(self.owner)
        response = self.example({'project': self.project.pk})
        source = response.context['estimate']
        url = reverse('projects:whole_plan', args=[source.upload_id]) + f'?project={self.project.pk}'
        self.assertEqual(response.redirect_chain[-1][0], url)
        self.assertContains(response, 'Сохранить в «Моя квартира»')
        self.assertNotContains(response, 'id="whole-project"')
        updated = self.client.post(url, {'action':'update', 'estimate_id':source.pk, 'room':2,
                                        'finish':'spc', 'edit_finish':'yes'}, follow=True)
        self.assertEqual(updated.redirect_chain[-1][0], url)
        source = updated.context['estimate']
        post = reverse('accounts:save_whole', args=[source.pk])
        for _ in range(2):
            result = self.client.post(post, {'project_id':self.project.pk, 'next':'save'}, follow=True)
            self.assertContains(result, 'Смета сохранена в «Моя квартира».')
        saved = SavedWholeEstimate.objects.get(project=self.project, source=source)
        self.assertEqual(saved.snapshot, source.snapshot)
        self.assertContains(self.client.get(url), 'data-open-saved-floor')
        self.assertEqual(SavedWholeEstimate.objects.count(), 1)
        self.assertFalse(ServiceRequest.objects.exists())

    def test_inline_existing_or_new_with_no_duplicates_and_owner_scope(self):
        self.client.force_login(self.owner)
        response = self.example()
        source = response.context['estimate']
        for text in ('data-save-summary', 'id="whole-project"', 'Создать новый проект', 'Название проекта', '40 м²', 'Цены пока не указаны'):
            self.assertContains(response, text)
        self.assertNotContains(response, self.foreign.title)
        self.assertNotContains(response, 'Сумма по известным ценам: 0 ₸')
        url = reverse('projects:whole_plan', args=[source.upload_id])
        self.assertEqual(self.client.get(url + f'?project={self.foreign.pk}').status_code, 404)
        self.assertEqual(self.example({'project':self.foreign.pk}).status_code, 404)
        post = reverse('accounts:save_whole', args=[source.pk])
        self.assertEqual(self.client.post(post, {'project_id':self.foreign.pk}).status_code, 404)
        self.client.post(post, {'project_id':self.project.pk, 'next':'save'})
        for _ in range(2):
            result = self.client.post(post, {'project_id':'new', 'project_title':'Переезд', 'project_city':'Астана', 'next':'save'}, follow=True)
            self.assertContains(result, 'Смета сохранена в «Переезд».')
        self.assertEqual(ClientProject.objects.filter(user=self.owner, title='Переезд', city='Астана').count(),1)
        self.assertEqual(SavedWholeEstimate.objects.filter(source=source).count(),2)
        self.assertFalse(ServiceRequest.objects.exists())

    def test_guest_continues_inline_after_login_without_api_call(self):
        guest = Client()
        response = self.example(client=guest)
        source = response.context['estimate']
        old_version = source.snapshot
        save = reverse('accounts:whole_guest_save', args=[source.pk])
        with patch('projects.plan_analysis.responses_create') as provider:
            guest.post(save, {'next':'select'})
            login = guest.post(reverse('accounts:login'), {'username':self.owner.username,
                               'password':'Example-Test-Only-348'}, follow=True)
            self.assertEqual(login.context['estimate'].snapshot, old_version)
            self.assertContains(login, 'id="save-estimate" open')
            self.assertContains(login, self.project.title)
            self.assertFalse(SavedWholeEstimate.objects.exists())
            provider.assert_not_called()
        guest.cookies['django_language'] = 'kk'
        result = guest.get(login.redirect_chain[-1][0])
        self.assertContains(result, 'Бар жобаны таңдау')
        self.assertContains(result, 'Жаңа жоба жасау')
