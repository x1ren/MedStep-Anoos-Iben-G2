"""PD3 Hardening & Regression Test Suite.

Covers all PD3 hardening requirements:
1. Valid core workflow (PRG + server-side grading)
2. Invalid input rejection (server-side validation & business rules)
3. Unauthenticated access redirected to login
4. IDOR protection on learner attempts
5. Role-based access control (403 Forbidden in views)
6. POST-only enforcement on state-changing & delete actions
7. Invalid IDs / URLs return 404 (not 500) + custom 404/500 pages with DEBUG=False
8. PD1 Standard Features regression (Registration, Login/Logout, Dashboards, Profile)
9. PD2 ISS-01 (Challenge mode hides gramType + server-side live preview)
10. PD2 ISS-03 (Profile photo serving when DEBUG=False + auth & path-traversal safety)
11. Database integrity constraints (case-insensitive unique title, max timings, difficulty)
"""

import io
import json
import tempfile
from urllib.parse import quote

from django.core.files.uploadedfile import SimpleUploadedFile
from django.db import IntegrityError, transaction
from django.template.loader import render_to_string
from django.test import TestCase, override_settings
from django.urls import reverse
from PIL import Image

from accounts.models import User
from simulator.grading import StepValidationError, validate_steps
from simulator.models import GramStainScenario, SimulationAttempt
from simulator.tests.factories import protocol_steps

PASSWORD = 'Hardening-Pass-2026!'


def _make_test_png():
    buf = io.BytesIO()
    Image.new('RGB', (16, 16), color=(13, 110, 110)).save(buf, format='PNG')
    return SimpleUploadedFile('avatar.png', buf.getvalue(), content_type='image/png')


@override_settings(ATTEMPT_COOLDOWN_SECONDS=0)
class PD3HardeningTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.learner_a = User.objects.create_user(
            'hardening_lea_a', 'lea.a@example.com', PASSWORD,
            first_name='Lea', last_name='Alpha', role=User.Role.LEARNER,
        )
        cls.learner_b = User.objects.create_user(
            'hardening_lea_b', 'lea.b@example.com', PASSWORD,
            first_name='Leo', last_name='Beta', role=User.Role.LEARNER,
        )
        cls.lab_admin = User.objects.create_user(
            'hardening_admin', 'admin.h@example.com', PASSWORD,
            first_name='Maria', last_name='Curator', role=User.Role.ADMIN,
        )
        cls.staph = GramStainScenario.objects.get(title='Practice #1: Staphylococcus aureus')
        cls.unknown = GramStainScenario.objects.get(title='Unknown Clinical Smear')

    # ------------------------------------------------------------------
    # 1. Valid input submission & full core workflow (PRG + server grading)
    # ------------------------------------------------------------------
    def test_01_valid_submission_workflow_ignores_tampered_fields(self):
        self.client.force_login(self.learner_a)
        steps = protocol_steps(decolorizer=self.staph.decolorizer_seconds)
        response = self.client.post(
            reverse('simulator:submit_attempt', args=[self.staph.pk]),
            {'steps': json.dumps(steps), 'score': '0', 'is_passed': 'false'},
        )
        attempt = SimulationAttempt.objects.get(user=self.learner_a, scenario=self.staph)
        self.assertRedirects(response, reverse('simulator:attempt_detail', args=[attempt.pk]))
        self.assertEqual(attempt.score, 100)
        self.assertTrue(attempt.is_passed)

        # Update lab notes (PRG)
        notes_resp = self.client.post(
            reverse('simulator:attempt_notes', args=[attempt.pk]),
            {'lab_notes': 'Clean violet cocci clusters.'},
        )
        self.assertRedirects(notes_resp, reverse('simulator:attempt_detail', args=[attempt.pk]))
        attempt.refresh_from_db()
        self.assertEqual(attempt.lab_notes, 'Clean violet cocci clusters.')

    # ------------------------------------------------------------------
    # 2. Invalid input rejection (server-side validation & business rules)
    # ------------------------------------------------------------------
    def test_02_invalid_inputs_rejected_server_side(self):
        self.client.force_login(self.learner_a)
        submit_url = reverse('simulator:submit_attempt', args=[self.staph.pk])

        invalid_payloads = [
            '',
            'not-json',
            '[]',
            json.dumps([{'reagent': 'bleach', 'seconds': 10}]),
            json.dumps([{'reagent': 'crystal_violet', 'seconds': -5}]),
            json.dumps([{'reagent': 'crystal_violet', 'seconds': 9999}]),
        ]
        for payload in invalid_payloads:
            with self.subTest(payload=payload[:40]):
                resp = self.client.post(submit_url, {'steps': payload})
                self.assertRedirects(resp, reverse('simulator:workbench', args=[self.staph.pk]))
        self.assertEqual(SimulationAttempt.objects.filter(user=self.learner_a).count(), 0)

        # Non-finite float values (NaN / Infinity) rejected by validate_steps
        for bad in (float('nan'), float('inf'), float('-inf')):
            with self.assertRaises(StepValidationError):
                validate_steps([{'reagent': 'crystal_violet', 'seconds': bad}])

    # ------------------------------------------------------------------
    # 3. Unauthenticated access redirected to login
    # ------------------------------------------------------------------
    def test_03_unauthenticated_access_redirected_to_login(self):
        protected_urls = [
            reverse('simulator:workbench', args=[self.staph.pk]),
            reverse('simulator:attempt_list'),
            reverse('simulator:scenario_list'),
            reverse('simulator:scenario_create'),
            reverse('dashboard:home'),
            reverse('dashboard:learner'),
            reverse('dashboard:admin'),
            reverse('accounts:profile'),
            reverse('accounts:profile_edit'),
        ]
        login_url = reverse('accounts:login')
        for url in protected_urls:
            with self.subTest(url=url):
                resp = self.client.get(url)
                self.assertRedirects(resp, f'{login_url}?next={quote(url)}')

    # ------------------------------------------------------------------
    # 4. IDOR protection — cannot view, edit, or delete another user's attempt
    # ------------------------------------------------------------------
    def test_04_idor_protection_blocks_other_learners_attempts(self):
        attempt = SimulationAttempt.objects.create(
            user=self.learner_a,
            scenario=self.staph,
            recorded_steps_json=protocol_steps(decolorizer=self.staph.decolorizer_seconds),
            score=100,
            outcome_diagnosis='Accurate Stain: Gram-Positive Cocci (Violet)',
            is_passed=True,
            observed_color='violet',
            expected_color='violet',
            lab_notes='Private notes',
        )
        self.client.force_login(self.learner_b)

        self.assertEqual(
            self.client.get(reverse('simulator:attempt_detail', args=[attempt.pk])).status_code,
            404,
        )
        self.assertEqual(
            self.client.post(
                reverse('simulator:attempt_notes', args=[attempt.pk]),
                {'lab_notes': 'Hacked'},
            ).status_code,
            404,
        )
        self.assertEqual(
            self.client.post(reverse('simulator:attempt_delete', args=[attempt.pk])).status_code,
            404,
        )
        attempt.refresh_from_db()
        self.assertEqual(attempt.lab_notes, 'Private notes')

    # ------------------------------------------------------------------
    # 5. Role-based access denial enforced in views (403 Forbidden)
    # ------------------------------------------------------------------
    def test_05_role_based_access_control_enforced_in_views(self):
        # Learner blocked from Lab Admin views
        self.client.force_login(self.learner_a)
        for url in (
            reverse('dashboard:admin'),
            reverse('simulator:scenario_list'),
            reverse('simulator:scenario_create'),
            reverse('simulator:scenario_update', args=[self.staph.pk]),
            reverse('simulator:scenario_delete', args=[self.staph.pk]),
        ):
            with self.subTest(role='learner', url=url):
                self.assertEqual(self.client.get(url).status_code, 403)

        # Lab Admin blocked from Learner views
        self.client.force_login(self.lab_admin)
        for url in (
            reverse('dashboard:learner'),
            reverse('simulator:workbench', args=[self.staph.pk]),
            reverse('simulator:attempt_list'),
        ):
            with self.subTest(role='admin', url=url):
                self.assertEqual(self.client.get(url).status_code, 403)
        self.assertEqual(
            self.client.post(
                reverse('simulator:submit_attempt', args=[self.staph.pk]),
                {'steps': json.dumps(protocol_steps(decolorizer=self.staph.decolorizer_seconds))},
            ).status_code,
            403,
        )

    # ------------------------------------------------------------------
    # 6. POST-only enforcement on state-changing and delete actions
    # ------------------------------------------------------------------
    def test_06_post_only_enforcement_on_mutations_and_deletes(self):
        attempt = SimulationAttempt.objects.create(
            user=self.learner_a,
            scenario=self.staph,
            recorded_steps_json=protocol_steps(decolorizer=self.staph.decolorizer_seconds),
            score=95,
            outcome_diagnosis='Accurate Stain',
            is_passed=True,
            observed_color='violet',
            expected_color='violet',
        )
        self.client.force_login(self.learner_a)

        # Pure mutation endpoints reject GET with 405
        for url in (
            reverse('simulator:submit_attempt', args=[self.staph.pk]),
            reverse('simulator:workbench_preview', args=[self.staph.pk]),
            reverse('simulator:attempt_notes', args=[attempt.pk]),
            reverse('accounts:logout'),
        ):
            with self.subTest(url=url):
                self.assertEqual(self.client.get(url).status_code, 405)

        # Delete confirmation page: GET renders confirmation without deleting; POST deletes
        delete_url = reverse('simulator:attempt_delete', args=[attempt.pk])
        get_resp = self.client.get(delete_url)
        self.assertEqual(get_resp.status_code, 200)
        self.assertTrue(SimulationAttempt.objects.filter(pk=attempt.pk).exists())

        post_resp = self.client.post(delete_url)
        self.assertRedirects(post_resp, reverse('simulator:attempt_list'))
        self.assertFalse(SimulationAttempt.objects.filter(pk=attempt.pk).exists())

    # ------------------------------------------------------------------
    # 7. Invalid IDs / URLs return 404 (not 500) + custom 404/500 pages
    # ------------------------------------------------------------------
    @override_settings(DEBUG=False, ALLOWED_HOSTS=['testserver'], SECURE_SSL_REDIRECT=False)
    def test_07_invalid_ids_and_custom_error_pages_when_debug_false(self):
        self.client.force_login(self.learner_a)
        for url in (
            reverse('simulator:workbench', args=[999999]),
            reverse('simulator:attempt_detail', args=[999999]),
            '/this-route-does-not-exist/',
        ):
            with self.subTest(url=url):
                resp = self.client.get(url)
                self.assertEqual(resp.status_code, 404)
                self.assertTemplateUsed(resp, '404.html')
                self.assertNotContains(resp, 'Traceback', status_code=404)

        # Verify 500.html renders cleanly standalone (no template context required)
        html_500 = render_to_string('500.html')
        self.assertIn('Error 500', html_500)
        self.assertNotIn('Traceback', html_500)

    # ------------------------------------------------------------------
    # 8. Regression checks for PD1 Standard Features
    # ------------------------------------------------------------------
    def test_08_pd1_standard_features_regression(self):
        # Registration creates a learner and ignores any tampered role field
        reg_resp = self.client.post(reverse('accounts:register'), {
            'first_name': 'New',
            'last_name': 'Student',
            'username': 'pd3_reg_student',
            'email': 'pd3.student@example.com',
            'contact_number': '+63 917 555 0101',
            'password1': PASSWORD,
            'password2': PASSWORD,
            'role': User.Role.ADMIN,
        })
        self.assertRedirects(reg_resp, reverse('accounts:login'))
        new_user = User.objects.get(username='pd3_reg_student')
        self.assertEqual(new_user.role, User.Role.LEARNER)

        # Login with email -> redirects to role dashboard
        login_resp = self.client.post(reverse('accounts:login'), {
            'username': 'pd3.student@example.com',
            'password': PASSWORD,
        })
        self.assertRedirects(login_resp, reverse('dashboard:home'), target_status_code=302)
        self.assertRedirects(self.client.get(reverse('dashboard:home')), reverse('dashboard:learner'))

        # Profile view & edit
        self.assertEqual(self.client.get(reverse('accounts:profile')).status_code, 200)
        edit_resp = self.client.post(reverse('accounts:profile_edit'), {
            'first_name': 'Updated',
            'last_name': 'Student',
            'email': 'pd3.student@example.com',
            'contact_number': '+63 917 555 0102',
        })
        self.assertRedirects(edit_resp, reverse('accounts:profile'))
        new_user.refresh_from_db()
        self.assertEqual(new_user.first_name, 'Updated')

        # POST logout
        logout_resp = self.client.post(reverse('accounts:logout'))
        self.assertRedirects(logout_resp, reverse('accounts:login'))

    # ------------------------------------------------------------------
    # 9. PD2 ISS-01: Challenge mode hides gramType & previews server-side
    # ------------------------------------------------------------------
    def test_09_challenge_mode_hides_gram_type_and_previews_server_side(self):
        self.client.force_login(self.learner_a)
        resp = self.client.get(reverse('simulator:workbench', args=[self.unknown.pk]))
        self.assertEqual(resp.status_code, 200)
        config = resp.context['workbench_config']
        self.assertNotIn('gramType', config)
        self.assertIn('previewUrl', config)
        self.assertNotContains(resp, 'gramType')
        self.assertNotContains(resp, 'gram_positive')
        self.assertNotContains(resp, 'gram_negative')

        preview_url = config['previewUrl']
        # Empty steps -> unstained
        r0 = self.client.post(
            preview_url,
            data=json.dumps({'steps': []}),
            content_type='application/json',
        )
        self.assertEqual(r0.status_code, 200)
        self.assertEqual(r0.json(), {'stain': 'unstained'})

        # Valid full run on Unknown Clinical Smear (Gram-positive) -> violet
        r1 = self.client.post(
            preview_url,
            data=json.dumps({'steps': protocol_steps(decolorizer=self.unknown.decolorizer_seconds)}),
            content_type='application/json',
        )
        self.assertEqual(r1.status_code, 200)
        self.assertEqual(r1.json(), {'stain': 'violet'})

        # Invalid payload -> 400
        r_bad = self.client.post(
            preview_url,
            data=json.dumps({'steps': [{'reagent': 'unknown', 'seconds': 10}]}),
            content_type='application/json',
        )
        self.assertEqual(r_bad.status_code, 400)

    # ------------------------------------------------------------------
    # 10. PD2 ISS-03: Uploaded profile photo served safely when DEBUG=False
    # ------------------------------------------------------------------
    def test_10_profile_photo_served_when_debug_false(self):
        with tempfile.TemporaryDirectory() as tmp_media:
            with override_settings(
                DEBUG=False,
                ALLOWED_HOSTS=['testserver'],
                SECURE_SSL_REDIRECT=False,
                MEDIA_ROOT=tmp_media,
            ):
                self.client.force_login(self.learner_a)
                self.learner_a.profile_photo = _make_test_png()
                self.learner_a.save()
                photo_url = self.learner_a.profile_photo.url

                resp = self.client.get(photo_url)
                self.assertEqual(resp.status_code, 200)
                self.assertEqual(resp['X-Content-Type-Options'], 'nosniff')
                # Close the underlying file handle on Windows without triggering
                # request_finished inside the TestCase transaction.
                for closer in resp._resource_closers:
                    closer()

                # Path traversal blocked (400 SuspiciousFileOperation or 404)
                traversal = self.client.get('/media/../manage.py')
                self.assertIn(traversal.status_code, (400, 404))

                # Anonymous user redirected to login
                self.client.logout()
                anon = self.client.get(photo_url)
                self.assertEqual(anon.status_code, 302)

    # ------------------------------------------------------------------
    # 11. Database integrity constraints on GramStainScenario
    # ------------------------------------------------------------------
    def test_11_database_constraints_enforced_in_postgresql(self):
        # Case-insensitive duplicate title blocked at DB level
        with self.assertRaises(IntegrityError):
            with transaction.atomic():
                GramStainScenario.objects.create(
                    title=self.staph.title.upper(),
                    specimen_name='Staphylococcus aureus',
                    gram_type=GramStainScenario.GramType.POSITIVE,
                    cell_shape=GramStainScenario.CellShape.COCCI,
                )

        # Decolorizer timing above 120s blocked at DB level
        with self.assertRaises(IntegrityError):
            with transaction.atomic():
                GramStainScenario.objects.create(
                    title='Invalid Decolorizer Max',
                    specimen_name='Test org',
                    gram_type=GramStainScenario.GramType.POSITIVE,
                    cell_shape=GramStainScenario.CellShape.COCCI,
                    decolorizer_seconds=999,
                )

        # Invalid difficulty blocked at DB level
        with self.assertRaises(IntegrityError):
            with transaction.atomic():
                GramStainScenario.objects.create(
                    title='Invalid Difficulty',
                    specimen_name='Test org',
                    gram_type=GramStainScenario.GramType.POSITIVE,
                    cell_shape=GramStainScenario.CellShape.COCCI,
                    difficulty='impossible',
                )
