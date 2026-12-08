"""
Base class for tests that run inside a school.

django-tenants' TenantTestCase creates the school (a Postgres schema with
every migration run in it) before each test class and drops it after - about
100 times a run, which was most of the test suite's time. SchoolTestCase
creates it once and reuses it; each test's data is still rolled back after
the test, as with any Django TestCase.

Because the school is shared, a test class must not change the school itself
in setUpClass (changes inside a test are rolled back like any data). A class
that needs a differently set-up school gives it its own schema name and
domain (see students.tests' Basic-only school).
"""
from django_tenants.test.cases import FastTenantTestCase


class SchoolTestCase(FastTenantTestCase):
    @classmethod
    def setup_tenant(cls, tenant):
        tenant.name = 'Test School'
        tenant.short_name = 'TEST'
