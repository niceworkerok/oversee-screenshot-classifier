import screen_classifier


def test_package_imports_with_version() -> None:
    assert screen_classifier.__version__ == "0.1.0.dev0"
