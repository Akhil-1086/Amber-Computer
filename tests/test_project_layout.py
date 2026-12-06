from importlib import import_module


def test_core_packages_import():
    for package in (
        "amber",
        "amber.config",
        "amber.engine",
        "amber.intelligence",
        "amber.tools",
        "amber.store",
        "amber.interface",
        "amber.sim",
    ):
        import_module(package)

