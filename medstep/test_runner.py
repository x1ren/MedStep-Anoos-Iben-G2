"""Custom test runner that cleanly tears down the PostgreSQL test DB on Supabase.

Supabase's Session Pooler (and Django's CONN_MAX_AGE) can keep an idle backend
connection attached to `test_<db>` when Django attempts `DROP DATABASE`, causing
an ObjectInUse error even after every test passes (PD2 ISS-02).

This runner:
1. Disables persistent connections (`CONN_MAX_AGE = 0`) for the test run.
2. Before destroying the test database, closes all Django connections and
   terminates any remaining PostgreSQL sessions attached to the test database.
"""

from django.conf import settings
from django.db import OperationalError, connections
from django.test.runner import DiscoverRunner
from django.test.utils import override_settings


class SupabaseTestRunner(DiscoverRunner):
    """DiscoverRunner with safe PostgreSQL/Supabase test DB teardown."""

    def setup_test_environment(self, **kwargs):
        super().setup_test_environment(**kwargs)
        # WhiteNoise's manifest storage needs `collectstatic` output; tests run
        # with DEBUG=False and no manifest, so use plain static storage instead.
        self._static_storage_override = override_settings(STORAGES={
            **settings.STORAGES,
            'staticfiles': {
                'BACKEND': 'django.contrib.staticfiles.storage.StaticFilesStorage',
            },
        })
        self._static_storage_override.enable()

    def teardown_test_environment(self, **kwargs):
        self._static_storage_override.disable()
        super().teardown_test_environment(**kwargs)

    def _force_drop_test_db(self, connection, test_db_name):
        """Atomically terminate lingering sessions and drop `test_db_name`."""
        connection.close()
        with connection._nodb_cursor() as cursor:
            quoted = connection.ops.quote_name(test_db_name)
            cursor.execute(f'DROP DATABASE IF EXISTS {quoted} WITH (FORCE)')

    def setup_databases(self, **kwargs):
        # Keep the test DB connection open across the full suite so Django's
        # request_finished handler never closes a TestCase's active transaction
        # mid-run when tests exceed DB_CONN_MAX_AGE on remote Supabase.
        for conn in connections.all():
            conn.settings_dict['CONN_MAX_AGE'] = None
            if not self.keepdb and conn.vendor == 'postgresql':
                # Atomically drop any leftover test DB (and its lingering pooler
                # sessions) before Django creates a fresh one.
                test_db_name = conn.creation._get_test_db_name()
                try:
                    self._force_drop_test_db(conn, test_db_name)
                except OperationalError:
                    pass
        return super().setup_databases(**kwargs)

    def _terminate_test_db_sessions(self, connection, test_db_name):
        """Terminate idle/lingering sessions on `test_db_name` via the maintenance DB."""
        connection.close()
        with connection._nodb_cursor() as cursor:
            cursor.execute(
                """
                SELECT pg_terminate_backend(pid)
                FROM pg_stat_activity
                WHERE datname = %s
                  AND pid <> pg_backend_pid()
                """,
                [test_db_name],
            )

    def teardown_databases(self, old_config, **kwargs):
        if self.keepdb:
            return super().teardown_databases(old_config, **kwargs)

        connections.close_all()
        for connection, _old_name, destroy in old_config:
            if destroy and connection.vendor == 'postgresql':
                test_db_name = connection.settings_dict['NAME']
                try:
                    self._terminate_test_db_sessions(connection, test_db_name)
                except OperationalError:
                    # Best-effort: fall through to Django's normal teardown.
                    pass

        try:
            return super().teardown_databases(old_config, **kwargs)
        except OperationalError:
            # Retry once with PostgreSQL 13+ DROP DATABASE ... WITH (FORCE) if
            # the pooler re-attached a session between terminate and drop.
            for connection, old_name, destroy in old_config:
                if destroy and connection.vendor == 'postgresql':
                    test_db_name = connection.settings_dict['NAME']
                    connection.close()
                    with connection._nodb_cursor() as cursor:
                        quoted = connection.ops.quote_name(test_db_name)
                        cursor.execute(f'DROP DATABASE IF EXISTS {quoted} WITH (FORCE)')
                    connection.settings_dict['NAME'] = old_name
            return None
