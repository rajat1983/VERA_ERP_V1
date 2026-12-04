import pytest

from utils.test_db import assert_test_database


@pytest.fixture(autouse=True)
def _protect_test_database():
    assert_test_database()
