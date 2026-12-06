"""Populate a database with everything needed to demo MedStep right after login.

    python manage.py seed_demo                          # keeps existing demo passwords
    python manage.py seed_demo --password "<pw>"        # sets both demo passwords
    DEMO_PASSWORD="<pw>" python manage.py seed_demo     # same, for build.sh on Render

Creates (or repairs):
* the demo Student Learner and Lab Admin accounts,
* the starter Gram stain scenarios plus one Lab Admin-authored scenario,
* a short practice history for the demo learner, graded by the real grading
  engine (passes, a failed run and its retry, a failed challenge).

Idempotent: running it again never duplicates rows, never edits scenarios a
Lab Admin has changed, and never touches non-demo users or their attempts.
Without --password / DEMO_PASSWORD, existing demo accounts keep their password
and newly created ones get a random password that is printed once.
"""

import os
import secrets
from datetime import timedelta
from importlib import import_module

from django.contrib.auth.password_validation import validate_password
from django.core.exceptions import ValidationError
from django.core.management.base import BaseCommand, CommandError
from django.db import transaction
from django.utils import timezone

from accounts.management.commands.seed_demo_accounts import DEMO_ACCOUNTS
from accounts.models import User
from simulator.grading import grade_attempt
from simulator.models import GramStainScenario, SimulationAttempt

STARTER_SCENARIOS = import_module(
    'simulator.migrations.0002_seed_starter_scenarios'
).STARTER_SCENARIOS

CURATED_SCENARIO = {
    'title': 'Practice #3: Streptococcus pyogenes',
    'specimen_name': 'Streptococcus pyogenes',
    'gram_type': 'gram_positive',
    'cell_shape': 'cocci',
    'difficulty': 'intermediate',
    'description': (
        'Chains of cocci from a throat swab of a patient with pharyngitis. '
        'Streptococci are Gram-positive but decolorize faster than staphylococci, '
        'so keep the alcohol rinse short to avoid a false Gram-negative result.'
    ),
    'crystal_violet_seconds': 60,
    'iodine_seconds': 60,
    'decolorizer_seconds': 10,
    'safranin_seconds': 45,
}


def protocol(crystal_violet, iodine, decolorizer, safranin=None, rinse=5):
    """Reagent steps in the standard order, each followed by a water rinse."""
    steps = []
    for reagent, seconds in (
        ('crystal_violet', crystal_violet),
        ('iodine', iodine),
        ('decolorizer', decolorizer),
        ('safranin', safranin),
    ):
        if seconds:
            steps += [{'reagent': reagent, 'seconds': seconds},
                      {'reagent': 'water', 'seconds': rinse}]
    return steps


# The demo learner's practice log, oldest first.
SAMPLE_RUNS = (
    {
        'scenario': 'Practice #1: Staphylococcus aureus',
        'steps': protocol(62, 58, 14, 47),
        'days_ago': 6,
        'lab_notes': 'Clusters stayed violet after decolorizing. Clean first run.',
    },
    {
        'scenario': 'Practice #2: Escherichia coli',
        'steps': protocol(60, 60, 15),
        'days_ago': 5,
        'lab_notes': 'Forgot the safranin counterstain, so the rods were colorless.',
    },
    {
        'scenario': 'Practice #2: Escherichia coli',
        'steps': protocol(58, 61, 13, 44),
        'days_ago': 4,
        'lab_notes': 'Retry with safranin: pink rods, as expected for Gram-negatives.',
    },
    {
        'scenario': 'Unknown Clinical Smear',
        'steps': protocol(60, 60, 25, 45),
        'days_ago': 2,
        'lab_notes': 'Held the decolorizer far too long. Rods looked pink (false Gram-negative).',
    },
)


class Command(BaseCommand):
    help = 'Create or repair demo accounts, Gram stain scenarios and sample attempts.'

    def add_arguments(self, parser):
        parser.add_argument(
            '--password',
            help='Password for both demo accounts (default: the DEMO_PASSWORD '
                 'environment variable; if neither is set, existing passwords are kept).',
        )

    @transaction.atomic
    def handle(self, *args, **options):
        password = options['password'] or os.environ.get('DEMO_PASSWORD') or None
        if password:
            try:
                validate_password(password)
            except ValidationError as error:
                raise CommandError(' '.join(error.messages))

        users, generated = self.seed_accounts(password)
        self.seed_scenarios(users['demo_admin'])
        self.seed_attempts(users['demo_learner'])

        if generated:
            self.stdout.write(f'Password for newly created demo accounts: {generated}')
        elif password:
            self.stdout.write('Demo account passwords set from the supplied value.')
        else:
            self.stdout.write('Existing demo account passwords were left unchanged.')

    def seed_accounts(self, password):
        users, generated = {}, None
        for data in DEMO_ACCOUNTS:
            fields = {key: value for key, value in data.items() if key != 'username'}
            user, created = User.objects.update_or_create(
                username=data['username'], defaults={**fields, 'is_active': True}
            )
            if password:
                user.set_password(password)
                user.save(update_fields=['password'])
            elif created:
                generated = generated or secrets.token_urlsafe(12)
                user.set_password(generated)
                user.save(update_fields=['password'])
            users[user.username] = user
            self.report('Created' if created else 'Updated',
                        f'{user.get_role_display()}: {user.username}')
        return users, generated

    def seed_scenarios(self, curator):
        for data in (*STARTER_SCENARIOS, {**CURATED_SCENARIO, 'created_by': curator}):
            defaults = {key: value for key, value in data.items() if key != 'title'}
            # get_or_create, not update_or_create: never undo a Lab Admin's edits.
            _, created = GramStainScenario.objects.get_or_create(
                title=data['title'], defaults=defaults
            )
            self.report('Created' if created else 'Kept', f'scenario: {data["title"]}')

    def seed_attempts(self, learner):
        now = timezone.now()
        for run in SAMPLE_RUNS:
            scenario = GramStainScenario.objects.filter(title=run['scenario']).first()
            if scenario is None:  # a Lab Admin renamed or deleted it
                self.report('Skipped', f'attempt on missing scenario: {run["scenario"]}')
                continue
            result = grade_attempt(scenario, run['steps'])
            exists = SimulationAttempt.objects.filter(
                user=learner, scenario=scenario, recorded_steps_json=result.steps
            ).exists()
            if exists:
                self.report('Kept', f'attempt: {scenario.title} ({result.score}/100)')
                continue
            attempt = SimulationAttempt.objects.create(
                user=learner,
                scenario=scenario,
                recorded_steps_json=result.steps,
                score=result.score,
                outcome_diagnosis=result.outcome_diagnosis,
                is_passed=result.is_passed,
                observed_color=result.observed_color,
                expected_color=result.expected_color,
                grading_feedback=result.feedback,
                lab_notes=run['lab_notes'],
            )
            # completed_at is auto_now_add, so backdate it with an update.
            SimulationAttempt.objects.filter(pk=attempt.pk).update(
                completed_at=now - timedelta(days=run['days_ago'])
            )
            self.report('Created', f'attempt: {scenario.title} ({result.score}/100)')

    def report(self, action, label):
        style = self.style.SUCCESS if action == 'Created' else (lambda text: text)
        self.stdout.write(style(f'{action} {label}'))
