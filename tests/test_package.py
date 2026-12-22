import importlib
import pkgutil

import retep


def test_every_module_imports():
    count = 0
    for module in pkgutil.walk_packages(retep.__path__, "retep."):
        importlib.import_module(module.name)
        count += 1
    assert count >= 25
