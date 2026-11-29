import procore_harness


def test_package_imports() -> None:
    assert callable(procore_harness.main)
