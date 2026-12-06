import os
from io import StringIO
from unittest import mock

from django.core.management import CommandError, call_command
from django.test import TestCase
from django.urls import reverse

from accounts.models import User
from simulator.grading import grade_attempt
from simulator.management.commands.seed_demo import CURATED_SCENARIO, SAMPLE_RUNS
from simulator.models import GramStainScenario, SimulationAttempt

PASSWORD = 'Gram-Stain#Demo-42'


def run(*args):
    out = StringIO()
    call_command('seed_demo', *args, stdout=out)
    return out.getvalue()


class SeedDemoTests(TestCase):

    def test_creates_accounts_scenarios_and_graded_attempts(self):
        run('--password', PASSWORD)
        learner = User.objects.get(username='demo_learner')
        admin = User.objects.get(username='demo_admin')
        self.assertEqual(learner.role, User.Role.LEARNER)
        self.assertEqual(admin.role, User.Role.ADMIN)
        self.assertTrue(learner.check_password(PASSWORD))
        self.assertTrue(admin.check_password(PASSWORD))

        curated = GramStainScenario.objects.get(title=CURATED_SCENARIO['title'])
        self.assertEqual(curated.created_by, admin)
        self.assertEqual(GramStainScenario.objects.count(), 4)

        attempts = SimulationAttempt.objects.filter(user=learner)
        self.assertEqual(attempts.count(), len(SAMPLE_RUNS))
        self.assertTrue(attempts.filter(is_passed=True).exists())
        self.assertTrue(attempts.filter(is_passed=False).exists())
        for attempt in attempts:
            # Stored grades match what the grading engine produces today.
            result = grade_attempt(attempt.scenario, attempt.recorded_steps_json)
            self.assertEqual(attempt.score, result.score)
            self.assertEqual(attempt.is_passed, result.is_passed)
            self.assertEqual(attempt.outcome_diagnosis, result.outcome_diagnosis)

    def test_running_twice_does_not_duplicate(self):
        run('--password', PASSWORD)
        counts = (User.objects.count(), GramStainScenario.objects.count(),
                  SimulationAttempt.objects.count())
        run('--password', PASSWORD)
        self.assertEqual(counts, (User.objects.count(), GramStainScenario.objects.count(),
                                  SimulationAttempt.objects.count()))

    def test_keeps_lab_admin_edits_to_scenarios(self):
        run('--password', PASSWORD)
        GramStainScenario.objects.filter(title='Unknown Clinical Smear').update(
            decolorizer_seconds=12, is_active=False
        )
        run('--password', PASSWORD)
        unknown = GramStainScenario.objects.get(title='Unknown Clinical Smear')
        self.assertEqual(unknown.decolorizer_seconds, 12)
        self.assertFalse(unknown.is_active)

    def test_without_password_new_accounts_get_one_and_existing_keep_theirs(self):
        with mock.patch.dict(os.environ, {}, clear=False):
            os.environ.pop('DEMO_PASSWORD', None)
            output = run()
            password = output.strip().splitlines()[-1].split(': ', 1)[1]
            self.assertTrue(User.objects.get(username='demo_learner').check_password(password))

            output = run()
        self.assertIn('left unchanged', output)
        self.assertNotIn(password, output)
        self.assertTrue(User.objects.get(username='demo_admin').check_password(password))

    def test_demo_password_environment_variable(self):
        with mock.patch.dict(os.environ, {'DEMO_PASSWORD': PASSWORD}):
            output = run()
        self.assertNotIn(PASSWORD, output)
        self.assertTrue(User.objects.get(username='demo_learner').check_password(PASSWORD))

    def test_weak_password_rejected_and_nothing_created(self):
        with self.assertRaises(CommandError):
            run('--password', '12345')
        self.assertFalse(User.objects.filter(username__startswith='demo_').exists())
        self.assertFalse(SimulationAttempt.objects.exists())

    def test_demo_learner_sees_practice_log_and_reports(self):
        run('--password', PASSWORD)
        self.client.login(username='demo_learner', password=PASSWORD)
        response = self.client.get(reverse('simulator:attempt_list'))
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'Unknown Clinical Smear')
        attempt = SimulationAttempt.objects.filter(user__username='demo_learner').first()
        self.assertContains(self.client.get(attempt.get_absolute_url()), attempt.outcome_diagnosis)

    def test_demo_admin_dashboard_lists_curated_scenario(self):
        run('--password', PASSWORD)
        self.client.login(username='demo_admin', password=PASSWORD)
        response = self.client.get(reverse('dashboard:admin'))
        self.assertContains(response, CURATED_SCENARIO['title'])
