from decimal import Decimal
from io import BytesIO
from tempfile import TemporaryDirectory
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.test import Client, TestCase, override_settings
from django.urls import reverse
from pypdf import PdfReader

from accounts.models import UserProfile, SavedWholeEstimate
from .floor_workspace import DEMO_KEY, DEMO_ROOMS, demo_source


@override_settings(ESEPTEP_DEMO_MODE=False, PLAN_AI_ENABLED=False)
class FloorWorkspaceTests(TestCase):
    def setUp(self):
        media = TemporaryDirectory()
        self.addCleanup(media.cleanup)
        private = override_settings(PRIVATE_MEDIA_ROOT=media.name)
        private.enable()
        self.addCleanup(private.disable)

    def open_demo(self, client):
        result = client.post(reverse('projects:upload'), {'sample': DEMO_KEY}, follow=True)
        self.assertContains(result, 'Учебная квартира · 40 м²')
        self.assertContains(result, 'data-floor-map=', count=4)
        return result

    def test_room_geometry_matches_offline_pdf_and_keeps_existing_example(self):
        text = PdfReader(BytesIO(demo_source().read_bytes())).pages[0].extract_text()
        for room in DEMO_ROOMS:
            self.assertIn(room['name'], text)
            self.assertIn(room['area'].replace('.', ','), text)
        self.assertContains(self.client.get(reverse('projects:upload')), 'Попробовать на готовой квартире')
        with patch('projects.plan_analysis.responses_create') as provider:
            demo = self.open_demo(self.client)
            self.assertEqual(Decimal(demo.context['snapshot']['known_area']), 40)
            self.assertEqual(demo.context['analysis'].model, 'offline-fixture')
            other = self.client.post(reverse('projects:upload'), {'sample': 'two-room'}, follow=True)
            self.assertContains(other, 'Оригинал плана')
            self.assertNotContains(other, 'data-floor-map=')
            self.assertEqual(Decimal(other.context['snapshot']['known_area']), 72)
            provider.assert_not_called()

    def test_bedroom_only_and_reopen_after_guest_claim(self):
        with patch('projects.plan_analysis.responses_create') as provider:
            first = self.open_demo(self.client)
            url = first.redirect_chain[-1][0]
            estimate_id = first.context['estimate'].pk
            before = {r['index']: r['finish'] for r in first.context['snapshot']['rooms']}
            self.assertEqual(before[2], 'laminate')
            response = self.client.post(url, {'action':'update', 'room':2, 'estimate_id':estimate_id,
                                              'finish':'spc', 'edit_finish':'yes'}, follow=True)
            before[2] = 'spc'
            self.assertEqual({r['index']:r['finish'] for r in response.context['snapshot']['rooms']}, before)
            current = response.context['estimate']
            self.client.post(reverse('accounts:whole_guest_save', args=[current.pk]), {'next':'save'})
            owner = get_user_model().objects.create_user('owner-floor@example.test', password='Synthetic-Floor-40!')
            UserProfile.objects.create(user=owner, role='client', city='Шымкент')
            login = self.client.post(reverse('accounts:login'), {'username':owner.username, 'password':'Synthetic-Floor-40!'}, follow=True)
            self.assertEqual(login.status_code, 200)
            self.assertEqual(SavedWholeEstimate.objects.get(project__user=owner).snapshot, current.snapshot)
            reopened = self.client.get(url)
            self.assertEqual(reopened.context['estimate'].pk, current.pk)
            self.assertContains(reopened, 'data-floor-map=', count=4)
            anonymous = Client()
            self.assertEqual(anonymous.get(url).status_code, 404)
            other = self.open_demo(anonymous)
            self.assertEqual(other.context['snapshot']['rooms'][2]['finish'], 'laminate')
            provider.assert_not_called()
