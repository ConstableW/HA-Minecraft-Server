#!/usr/bin/env python3
"""Keep Supervisor options/schema and runtime packaged defaults aligned."""
import importlib
import re
import sys
import unittest
from pathlib import Path

try:
    import yaml
except ImportError as exc:
    raise ImportError(
        "test_options_consistency requires PyYAML (CI package: python3-yaml); "
        "the consistency check must not be skipped."
    ) from exc


ROOT = Path(__file__).resolve().parents[1]
LIB = ROOT / "minecraft-java" / "rootfs" / "usr" / "local" / "lib" / "ha-minecraft"
sys.path.insert(0, str(LIB))
options_config = importlib.import_module("options_config")

# World registry and legacy folder selection are managed by world_manager,
# rather than exposed in the Supervisor form. All other defaults need schema.
INTERNAL_DEFAULT_TYPES = {"worlds": list, "level_name": str}
SCALAR_SCHEMA = re.compile(r"(bool|str|password|int(?:\(\d*,\d*\))?|list\([^()]+\))\??")


class OptionsConsistencyTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        config = yaml.safe_load((ROOT / "minecraft-java" / "config.yaml").read_text(encoding="utf-8"))
        cls.options = config["options"]
        cls.schema = config["schema"]
        cls.defaults = options_config.PACKAGED_DEFAULTS

    def test_option_keys_have_schema_and_runtime_defaults(self):
        self.assertFalse(
            self.options.keys() - self.schema.keys(),
            f"config.yaml options without schema: {sorted(self.options.keys() - self.schema.keys())}",
        )
        self.assertFalse(
            self.options.keys() - self.defaults.keys(),
            f"config.yaml options without PACKAGED_DEFAULTS: {sorted(self.options.keys() - self.defaults.keys())}",
        )
        for key, declaration in self.schema.items():
            with self.subTest(key=key):
                self.assertIsInstance(declaration, str, f"schema.{key} must be a scalar type declaration")
                self.assertIsNotNone(
                    SCALAR_SCHEMA.fullmatch(declaration),
                    f"schema.{key}: unsupported type {declaration!r}; extend this test explicitly",
                )
                if not declaration.endswith("?"):
                    self.assertIn(key, self.options, f"Required schema.{key} has no config.yaml default")

    def test_packaged_defaults_match_options_in_value_and_type(self):
        for key, value in self.options.items():
            with self.subTest(key=key):
                self.assertIn(key, self.defaults, f"Missing PACKAGED_DEFAULTS[{key!r}]")
                runtime_value = self.defaults[key]
                self.assertIs(type(value), type(runtime_value), f"Default type mismatch for {key}")
                self.assertEqual(value, runtime_value, f"Default mismatch for {key}: config.yaml vs options_config.py")

    def test_runtime_only_defaults_are_internal_or_optional(self):
        for key in self.defaults.keys() - self.options.keys():
            with self.subTest(key=key):
                if key in INTERNAL_DEFAULT_TYPES:
                    self.assertIs(type(self.defaults[key]), INTERNAL_DEFAULT_TYPES[key])
                else:
                    self.assertIn(key, self.schema, f"Undocumented runtime-only default: {key}")
                    self.assertTrue(self.schema[key].endswith("?"), f"Missing required config.yaml option: {key}")
        for key in INTERNAL_DEFAULT_TYPES:
            with self.subTest(internal_key=key):
                self.assertIn(key, self.defaults)
                self.assertNotIn(key, self.schema, f"{key} is now public; update the internal-only exception")
                self.assertNotIn(key, self.options)

    def test_defaults_satisfy_schema_types_choices_and_bounds(self):
        for source, values in (("options", self.options), ("PACKAGED_DEFAULTS", self.defaults)):
            for key in values.keys() & self.schema.keys():
                with self.subTest(source=source, key=key):
                    self.assert_matches_schema(values[key], self.schema[key], f"{source}.{key}")

    def assert_matches_schema(self, value, declaration, label):
        self.assertIsInstance(declaration, str, label)
        self.assertIsNotNone(SCALAR_SCHEMA.fullmatch(declaration), f"{label}: unsupported schema {declaration!r}")
        kind = declaration.removesuffix("?")
        if kind == "bool":
            self.assertIs(type(value), bool, label)
        elif kind in {"str", "password"}:
            self.assertIs(type(value), str, label)
        elif kind.startswith("int"):
            self.assertIs(type(value), int, label)  # bool must not pass as int
            if kind != "int":
                lower, upper = kind[4:-1].split(",")
                if lower:
                    self.assertGreaterEqual(value, int(lower), label)
                if upper:
                    self.assertLessEqual(value, int(upper), label)
        else:
            choices = kind[5:-1].split("|")
            # anti_xray_engine_mode is an integer with a numeric list schema.
            expected_type = int if all(choice.isdigit() for choice in choices) else str
            self.assertIs(type(value), expected_type, label)
            self.assertIn(str(value), choices, label)


if __name__ == "__main__":
    unittest.main()
