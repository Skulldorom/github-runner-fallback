"""Validate the composite action metadata and repository workflows."""

import ast
import re
import sys
import unittest
from pathlib import Path

try:
    import yaml
except ImportError:  # pragma: no cover - the CI environment installs it
    yaml = None

ROOT = Path(__file__).resolve().parents[1]
ACTION = ROOT / "action.yml"
SHA_RE = re.compile(
    r"^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+(?:/[A-Za-z0-9_.-]+)*@[0-9a-f]{40}$"
)
LOCAL_RE = re.compile(r"^\./")
WORKFLOWS = ROOT / ".github" / "workflows"
EXAMPLES = ROOT / "examples"


def load_yaml(path):
    with path.open("r", encoding="utf-8") as handle:
        return yaml.safe_load(handle)


def walk(value):
    if isinstance(value, dict):
        yield value
        for item in value.values():
            yield from walk(item)
    elif isinstance(value, list):
        for item in value:
            yield from walk(item)


class ActionMetadataTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        if yaml is None:
            raise unittest.SkipTest("PyYAML is required for metadata tests")
        cls.action = load_yaml(ACTION)

    def test_identity_and_runtime(self):
        action = self.action
        self.assertEqual(action["name"], "GitHub Runner Fallback")
        self.assertTrue(action["description"])
        self.assertEqual(action["runs"]["using"], "composite")
        self.assertEqual(action["branding"]["icon"], "refresh-cw")
        self.assertEqual(action["branding"]["color"], "blue")

    def test_required_inputs(self):
        inputs = self.action["inputs"]
        self.assertEqual(
            set(inputs),
            {
                "organization",
                "billing-token",
                "visibility-token",
                "included-compute",
                "threshold",
                "github-runner",
                "fallback-runner",
                "cache-ttl",
                "sku-classes",
                "override",
                "timeout-seconds",
                "api-url",
            },
        )
        required = {name for name, value in inputs.items() if value.get("required")}
        self.assertEqual(
            required,
            {"organization", "included-compute", "fallback-runner"},
        )
        for name, value in inputs.items():
            with self.subTest(name=name):
                self.assertTrue(value.get("description"))
                if value.get("required"):
                    self.assertNotIn("default", value)

    def test_defaults(self):
        inputs = self.action["inputs"]
        self.assertEqual(inputs["threshold"]["default"], "99")
        self.assertEqual(inputs["cache-ttl"]["default"], "300")
        self.assertEqual(inputs["override"]["default"], "auto")
        self.assertEqual(inputs["timeout-seconds"]["default"], "60")
        self.assertEqual(inputs["github-runner"]["default"], "ubuntu-latest")
        self.assertEqual(inputs["billing-token"]["default"], "")
        self.assertEqual(inputs["visibility-token"]["default"], "")
        self.assertEqual(inputs["api-url"]["default"], "")
        self.assertEqual(inputs["sku-classes"]["default"], "")

    def test_outputs(self):
        outputs = self.action["outputs"]
        self.assertEqual(set(outputs), {"runner", "source", "reason", "cacheable"})
        for name, value in outputs.items():
            with self.subTest(name=name):
                self.assertTrue(value["description"])
                self.assertRegex(
                    value["value"],
                    r"^\$\{\{ steps\.select\.outputs\." + name + r" \}\}$",
                )

    def test_third_party_actions_are_sha_pinned(self):
        found = 0
        for node in walk(self.action):
            if "uses" not in node:
                continue
            uses = node["uses"]
            if LOCAL_RE.match(uses):
                continue
            found += 1
            with self.subTest(uses=uses):
                self.assertRegex(uses, SHA_RE)
        self.assertGreater(found, 0)

    def test_steps_are_complete(self):
        steps = self.action["runs"]["steps"]
        self.assertGreaterEqual(len(steps), 5)
        for step in steps:
            with self.subTest(step=step.get("name")):
                self.assertTrue(step.get("name"))
                if "uses" not in step:
                    self.assertEqual(step["shell"], "bash")
                    self.assertTrue(step.get("run"))
                    # Composite action steps cannot declare timeout-minutes;
                    # callers set it on the job or the action step.
                    self.assertNotIn("timeout-minutes", step)

    def test_cache_is_guarded(self):
        text = ACTION.read_text(encoding="utf-8")
        self.assertIn("--cache-key", text)
        self.assertIn("steps.select.outputs.cacheable == 'true'", text)
        self.assertIn("inputs.cache-ttl != '0'", text)
        self.assertIn("fail-on-cache-miss: false", text)
        restore = next(
            step for step in self.action["runs"]["steps"] if step.get("id") == "cache"
        )
        self.assertEqual(
            restore["with"]["path"], "${{ runner.temp }}/runner-fallback-decision.json"
        )
        self.assertTrue(restore["continue-on-error"])
        save = next(
            step
            for step in self.action["runs"]["steps"]
            if step.get("name") == "Save decision cache"
        )
        self.assertTrue(save["continue-on-error"])

    def test_linux_python_requirement_is_checked(self):
        text = ACTION.read_text(encoding="utf-8")
        self.assertIn("command -v python3", text)
        self.assertIn("::error::python3 is required", text)
        self.assertIn("sys.version_info >= (3, 9)", text)
        self.assertIn("Python 3.9 or newer is required", text)

    def test_no_ai_attribution(self):
        text = ACTION.read_text(encoding="utf-8").lower()
        for marker in (
            "co-authored-by",
            "generated by",
            "openai",
            "anthropic",
            "chatgpt",
            "claude",
        ):
            with self.subTest(marker=marker):
                self.assertNotIn(marker, text)


class RuntimeDependencyTests(unittest.TestCase):
    def test_runtime_imports_only_the_standard_library(self):
        tree = ast.parse((ROOT / "fallback.py").read_text(encoding="utf-8"))
        modules = set()
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                modules.update(alias.name.split(".")[0] for alias in node.names)
            elif isinstance(node, ast.ImportFrom) and node.level == 0 and node.module:
                modules.add(node.module.split(".")[0])
        allowed = {
            "contextlib",
            "datetime",
            "decimal",
            "email",
            "functools",
            "hashlib",
            "json",
            "math",
            "os",
            "pathlib",
            "re",
            "socket",
            "sys",
            "tempfile",
            "time",
            "urllib",
            "dataclasses",
        }
        self.assertEqual(modules - allowed, set())
        self.assertNotIn("yaml", modules)
        self.assertNotIn("requests", modules)


class WorkflowTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        if yaml is None:
            raise unittest.SkipTest("PyYAML is required for workflow tests")

    def workflow_files(self):
        return sorted(WORKFLOWS.glob("*.yml"))

    def test_workflows_exist_and_parse(self):
        files = self.workflow_files()
        self.assertTrue(files)
        for path in files:
            with self.subTest(path=path.name):
                data = load_yaml(path)
                self.assertIn("jobs", data)
                self.assertTrue(data["jobs"])

    def test_workflow_actions_are_sha_pinned(self):
        for path in self.workflow_files():
            data = load_yaml(path)
            for node in walk(data):
                if "uses" not in node:
                    continue
                uses = node["uses"]
                if LOCAL_RE.match(uses) or uses.startswith("docker://"):
                    continue
                with self.subTest(path=path.name, uses=uses):
                    self.assertRegex(uses, SHA_RE)

    def test_workflows_declare_read_only_default_permissions(self):
        for path in self.workflow_files():
            data = load_yaml(path)
            with self.subTest(path=path.name):
                permissions = data.get("permissions")
                self.assertEqual(permissions, {"contents": "read"})

    def test_examples_parse(self):
        files = sorted(EXAMPLES.glob("*.yml"))
        self.assertTrue(files)
        for path in files:
            with self.subTest(path=path.name):
                data = load_yaml(path)
                self.assertIn("jobs", data)
                text = path.read_text(encoding="utf-8")
                self.assertIn("Skulldorom/github-runner-fallback@", text)

    def test_example_selector_jobs_declare_a_timeout(self):
        for path in sorted(EXAMPLES.glob("*.yml")):
            data = load_yaml(path)
            for selector, job in (data.get("jobs") or {}).items():
                steps = job.get("steps") or []
                is_selector = any(
                    isinstance(step, dict)
                    and str(step.get("uses", "")).startswith(
                        "Skulldorom/github-runner-fallback@"
                    )
                    for step in steps
                )
                if not is_selector:
                    continue
                with self.subTest(path=path.name, job=selector):
                    timeout = job.get("timeout-minutes")
                    self.assertIsInstance(timeout, int)
                    self.assertGreater(timeout, 0)

    def test_json_runner_outputs_are_consumed_with_fromjson(self):
        for path in sorted(EXAMPLES.glob("*.yml")):
            data = load_yaml(path)
            jobs = data.get("jobs") or {}
            for selector, job in jobs.items():
                steps = job.get("steps") or []
                json_runner = any(
                    isinstance(step.get("with"), dict)
                    and str(step["with"].get("fallback-runner", ""))
                    .strip()
                    .startswith(("[", "{"))
                    for step in steps
                    if isinstance(step, dict)
                )
                if not json_runner:
                    continue
                reference = "needs.%s.outputs.runner" % selector
                consumers = [
                    other.get("runs-on")
                    for other in jobs.values()
                    if isinstance(other.get("runs-on"), str)
                    and reference in other["runs-on"]
                ]
                with self.subTest(path=path.name, selector=selector):
                    self.assertTrue(consumers, "JSON runner has no consumers")
                    for consumer in consumers:
                        self.assertIn("fromJSON", consumer)


if __name__ == "__main__":  # pragma: no cover
    sys.exit(unittest.main())
