# SPDX-License-Identifier: GPL-3.0-or-later

from __future__ import annotations

import contextlib
import importlib
import io
import re
import sys
import tomllib
import unittest
from pathlib import Path


REPOSITORY_ROOT = Path(__file__).resolve().parents[1]
if str(REPOSITORY_ROOT) not in sys.path:
    sys.path.insert(0, str(REPOSITORY_ROOT))

import bpy  # noqa: E402
import source  # noqa: E402

SOURCE = REPOSITORY_ROOT / "source"


def has_operator(name):
    """Whether an operator such as ``import_scene.blender_max`` is registered."""
    group, _, function = name.partition(".")
    return hasattr(bpy.types, "%s_OT_%s" % (group.upper(), function))


class RegistrationTests(unittest.TestCase):
    def test_file_handler_names_operators_that_exist(self):
        source.register()
        self.addCleanup(source.unregister)
        handler = bpy.types.FileHandler.bl_rna_get_subclass_py("IO_FH_blender_max")
        self.assertTrue(has_operator(handler.bl_import_operator))
        # Blender offers a handler with an export operator as a collection exporter.
        exporter = getattr(handler, "bl_export_operator", "")
        self.assertTrue(not exporter or has_operator(exporter), exporter)

    def test_reload_leaves_no_old_code(self):
        modules = {path.stem: sys.modules["source." + path.stem]
                   for path in SOURCE.glob("*.py") if path.stem != "__init__"}

        def code(module):
            """The functions and classes of the add-on that a module defines or imports."""
            return {name: value for name, value in vars(module).items()
                    if (getattr(value, "__module__", None) or "").startswith("source.")}

        old = [value for module in modules.values() for value in code(module).values()]
        with contextlib.redirect_stdout(io.StringIO()):
            importlib.reload(source)
        replaced = {id(value) for value in old}
        # A module that is not reloaded keeps its own code, and one that is reloaded
        # before a module it imports from keeps the old code of that one.
        stale = {name: sorted(key for key, value in code(module).items() if id(value) in replaced)
                 for name, module in modules.items()}
        self.assertEqual({name: keys for name, keys in stale.items() if keys}, {})

    def test_version_is_the_same_everywhere(self):
        version = tomllib.loads((SOURCE / "blender_manifest.toml").read_text(encoding="utf-8"))["version"]
        self.assertEqual(source.__version__, version)
        readme = (REPOSITORY_ROOT / "README.md").read_text(encoding="utf-8")
        self.assertEqual(set(re.findall(r"blender_3dsmax-([\d.]+)\.zip", readme)), {version})
        coverage = (REPOSITORY_ROOT / "docs" / "coverage.md").read_text(encoding="utf-8")
        self.assertIn("It describes version %s." % version, coverage)


if __name__ == "__main__":
    unittest.main(argv=[sys.argv[0]])
