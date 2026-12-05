import os

from utils.security import is_production

ALLOWED_TEST_DATABASES = {
    "vera_erp",
    "vera_erp_test",
    "test_vera_erp",
    "db",  # DDEV MariaDB database name
}


def current_database_name():
    return (os.environ.get("DB_NAME") or "vera_erp").strip()


def assert_test_database():
    if is_production():
        raise RuntimeError("Refusing destructive test cleanup when VERA_ENV=production.")
    name = current_database_name()
    if name in ALLOWED_TEST_DATABASES or name.endswith("_test"):
        return name
    raise RuntimeError(
        "Refusing destructive tests on database %s. "
        "Use vera_erp_test or set DB_NAME to an allowlisted name." % name
    )
