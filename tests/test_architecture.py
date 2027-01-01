"""Architecture mutations must fail even when old edges are grandfathered."""
from __future__ import annotations

import importlib.util
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("taki_architecture", ROOT / "scripts/check_architecture.py")
gate = importlib.util.module_from_spec(spec)
sys.modules[spec.name] = gate
spec.loader.exec_module(gate)


class ArchitectureTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.write("__init__", "")
        self.write("commands", "")
        self.policy = {"schema": 1, "debts": {}, "exceptions": []}

    def write(self, module, code):
        path = self.root / "src/ournotes_bot" / (module.replace(".", "/") + ".py")
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(code, encoding="utf-8")

    def check(self):
        (self.root / "architecture_exceptions.json").write_text(json.dumps(self.policy), encoding="utf-8")
        return gate.check(self.root)[:2]

    def test_real_checkout_is_within_reviewed_edges(self):
        new, stale, _ = gate.check(ROOT)
        self.assertEqual(new, set())
        self.assertEqual(stale, set())

    def test_core_rejects_sdk_lazy_type_and_relative_imports(self):
        cases = ("import botpy", "def f():\n import botpy.http",
                 "from typing import TYPE_CHECKING\nif TYPE_CHECKING:\n from botpy import Client",
                 "from ..platforms.qq import qq")
        for code in cases:
            with self.subTest(code=code):
                self.write("query.new", code)
                self.assertIn("core-no-qq", {v.rule for v in self.check()[0]})

    def test_direct_queries_cannot_acquire_a_model_client(self):
        for module in ("commands", "structured_query", "query.new"):
            for target in ("ai_client", "application.model_runtime", "sources.model_provider"):
                with self.subTest(module=module, target=target):
                    self.write(module, f"import ournotes_bot.{target}")
                    self.assertIn(gate.Violation("deterministic-no-model", "ournotes_bot." + module,
                                                 "ournotes_bot." + target), self.check()[0])

    def test_chat_has_no_host_implementation_or_private_contract(self):
        self.write("application.backend", "")
        self.write("application.backend_protocol", "")
        for code in ("from .backend import _send",
                     "from . import backend as host\nhost._send()",
                     "from . import backend as host\ngetattr(host, '_send')"):
            with self.subTest(code=code):
                self.write("application.chat_agent", code)
                new, _ = self.check()
                self.assertIn(gate.Violation("private-boundary", "ournotes_bot.application.chat_agent",
                                             "ournotes_bot.application.backend", "_send"), new)
        self.write("application.chat_agent", "from .backend_protocol import _decode")
        self.assertIn("private-boundary", {v.rule for v in self.check()[0]})
        self.write("application.chat_agent", "from .backend_protocol import ProtocolError")
        self.assertEqual(self.check(), (set(), set()))
        for source, target in (("application.chat_tasks", "application.backend"),
                               ("application.chat_agent", "application.delivery_ledger"),
                               ("application.proactive_chat", "application.usage_ledger"),
                               ("application.chat_proactive_runtime", "application.personal_runtime"),
                               ("agent.decisions", "application.model_runtime"),
                               ("agent.tools", "sources.model_provider")):
            with self.subTest(source=source, target=target):
                self.write(source, f"from ournotes_bot.{target} import Owner")
                self.assertIn(gate.Violation("chat-no-host", "ournotes_bot." + source,
                                             "ournotes_bot." + target), self.check()[0])

    def test_query_composition_rejects_personal_code_including_helpers(self):
        for source, code in (
            ("application.query_runtime", "from .model_runtime import ModelRuntime"),
            ("application.query_runtime", "from .chat_native_tools import TOOLS"),
            ("application.reply_preparation", "from ..ai_client import AIClient"),
            ("application.backend_protocol", "from .model_runtime import ModelRuntime"),
            ("application.replies", "def f():\n from .chat_agent import ChatAgent"),
            ("query.continuation", "from typing import TYPE_CHECKING\nif TYPE_CHECKING:\n import ournotes_bot.application.chat_store"),
            ("query.test", "import ournotes_bot.agent.executor"),
            ("structured_query", "from importlib import import_module as load\nload('ournotes_bot.application.proactive_chat')"),
            ("commands", "import ournotes_bot.sources.chat_images"),
            ("query.tool", "from ..ai_client import AIClient"),
        ):
            with self.subTest(source=source, code=code):
                self.write(source, code)
                self.assertTrue(any(v.source == "ournotes_bot." + source and v.rule == "deterministic-no-model"
                                    for v in self.check()[0]))
                self.write(source, "")
        self.write("application.query_runtime", "from . import helper")
        self.write("application.helper", "from .chat_agent import ChatAgent")
        self.assertIn(gate.Violation("deterministic-no-model", "ournotes_bot.application.helper",
                                     "ournotes_bot.application.chat_agent"), self.check()[0])

    def test_query_and_backend_reject_even_model_client_types(self):
        for module, rule in (("query.new", "deterministic-no-model"),
                             ("application.backend", "host-no-chat-core")):
            for symbol in ("AIClientError", "AIInvalidResponse", "ModelResponse", "AIClient"):
                with self.subTest(module=module, symbol=symbol):
                    self.write(module, f"from ..ai_client import {symbol} as Imported")
                    self.assertIn(gate.Violation(rule, "ournotes_bot." + module, "ournotes_bot.ai_client"),
                                  self.check()[0])

    def test_retired_query_cannot_return_through_lazy_or_dynamic_imports(self):
        for code in ("from ournotes_bot import ai_query",
                     "def run():\n from ..natural_query.parser import LocalQueryParser",
                     "import importlib\nimportlib.import_module('ournotes_bot.natural_query.query_agent')"):
            with self.subTest(code=code):
                self.write("application.chat_agent", code)
                self.assertIn("retired-query", {v.rule for v in self.check()[0]})

    def test_shared_image_contract_does_not_grant_execution_access(self):
        self.write("domain.chat_images", "from dataclasses import dataclass")
        for source in ("application.backend_protocol", "application.query_runtime",
                       "application.chat_agent", "query.new", "agent.decisions"):
            self.write(source, "from ..domain.chat_images import parse_attachments")
        self.assertEqual(self.check(), (set(), set()))
        self.write("domain.chat_images", "from ..application.chat_agent import ChatAgent")
        self.assertIn("pure-contract", {v.rule for v in self.check()[0]})

    def test_composition_root_can_wire_chat_but_shared_backend_cannot_load_it(self):
        self.write("application.backend_bootstrap", "def _build_backend(query_only):\n if query_only: pass\n"
                   " else:\n  from .personal_runtime import configure_personal")
        self.write("application.personal_runtime", "from .model_runtime import ModelRuntime")
        self.write("application.model_runtime", "from .chat_agent import ChatAgent")
        self.write("application.backend", "async def chat_status(request):\n from .chat_admin import status")
        self.assertEqual(self.check(), (set(), set()))
        self.write("application.backend", "async def chat_status(request):\n from .chat_admin import status, start")
        self.assertIn("deterministic-no-model", {v.rule for v in self.check()[0]})
        self.write("application.backend", "from .chat_agent import ChatAgent")
        self.assertIn("host-no-chat-core", {v.rule for v in self.check()[0]})

    def test_query_root_checks_import_time_and_indirect_dependencies(self):
        self.write("application.helper.__init__", "from ..chat_agent import ChatAgent")
        self.write("application.helper.child", "")
        for source, code in (
            ("backend_bootstrap", "from .personal_runtime import configure_personal"),
            ("backend_bootstrap", "def build_query_backend():\n from .personal_runtime import configure_personal"),
            ("backend", "from .chat_admin import status"),
            ("backend", "from .helper.child import item"),
            ("query_runtime", "import ournotes_bot.application.helper.child"),
        ):
            with self.subTest(source=source, code=code):
                self.write("application." + source, code)
                self.assertIn("deterministic-no-model", {v.rule for v in self.check()[0]})
                self.write("application." + source, "")
        self.write("application.chat_agent", "from .helper.child import item")
        self.write("application.helper.child", "from ..backend import _send")
        self.assertIn("chat-no-host", {v.rule for v in self.check()[0]})

    def test_implicit_package_init_and_helpers_cannot_bypass_roots(self):
        for name in ("__init__", "application.__init__"):
            with self.subTest(name=name):
                self.write(name, "import ournotes_bot.ai_client")
                self.assertIn("deterministic-no-model", {v.rule for v in self.check()[0]})
                self.write(name, "")
        self.write("application.backend", "from .backend_bootstrap import build_backend")
        self.assertIn("no-bootstrap-backedge", {v.rule for v in self.check()[0]})
        self.write("application.backend", "from .recovery_entry import recover")
        self.assertIn("no-bootstrap-backedge", {v.rule for v in self.check()[0]})
        self.write("application.backend", "")
        self.write("application.recovery_entry", "from .backend_bootstrap import build_backend")
        self.assertEqual(self.check(), (set(), set()))
        self.write("application.delivery_ledger", "from .bridge import run")
        self.write("application.bridge", "from .chat_agent import ChatAgent")
        self.assertIn("host-no-chat-core", {v.rule for v in self.check()[0]})

    def test_agent_and_service_private_names_do_not_leak_across_roles(self):
        for module, code in (("agent.decisions", "from ..config import _INTERNAL"),
                             ("config", "from .agent.decisions import _secret"),
                             ("application.model_admin", "from .chat_jobs import _other"),
                             ("application.model_runtime", "from .backend_protocol import _decode")):
            with self.subTest(module=module):
                self.write(module, code)
                self.assertIn("private-boundary", {v.rule for v in self.check()[0]})
                self.write(module, "")

    def test_local_import_aliases_do_not_escape_their_scope(self):
        self.write("application.backend_protocol", "")
        self.write("application.chat_topics", "")
        host = "def f():\n from . import backend_protocol as mod\n return mod."
        chat = "def g():\n from . import chat_topics as mod\n return mod._normalize()\n"
        load = "def f():\n from importlib import import_module as load\n return load('ournotes_bot.ai_client')\n"
        data = "def g(raw):\n from json import loads as load\n return load(raw)\n"
        for reverse in (False, True):
            def join(a, b):
                return b + a if reverse else a + b

            with self.subTest(reverse=reverse, access="private"):
                self.write("application.chat_agent", join(host + "_decode()\n", chat))
                self.assertEqual({v.symbol for v in self.check()[0]}, {"_decode"})
            with self.subTest(reverse=reverse, access="public"):
                self.write("application.chat_agent", join(host + "ProtocolError\n", chat))
                self.assertEqual(self.check(), (set(), set()))
            with self.subTest(reverse=reverse, access="dynamic"):
                self.write("query.new", join(load, data))
                self.assertEqual({v.rule for v in self.check()[0]}, {"deterministic-no-model"})
                self.write("query.new", "")
        self.write("query.new", "")
        self.write("application.chat_agent", "from . import backend_protocol as mod\n"
                   "def f(mod): return mod._meta\ndef g():\n mod = object()\n return mod._meta")
        self.assertEqual(self.check(), (set(), set()))
        self.write("query.new", "from importlib import import_module as load\n"
                   "items = [load for load in []]\nload('ournotes_bot.ai_client')")
        self.assertIn("deterministic-no-model", {v.rule for v in self.check()[0]})

    def test_method_sees_late_globals_but_not_class_aliases(self):
        self.write("application.backend_protocol", "")
        self.write("application.chat_topics", "")
        self.write("application.chat_agent", "class C:\n from . import chat_topics as mod\n"
                   " def m(self): return mod._decode()\nfrom . import backend_protocol as mod")
        with self.subTest(access="protocol"):
            self.assertIn(gate.Violation("private-boundary", "ournotes_bot.application.chat_agent",
                                         "ournotes_bot.application.backend_protocol", "_decode"), self.check()[0])
        self.write("query.new", "class C:\n from json import loads as load\n"
                   " def m(self): return load('ournotes_bot.ai_client')\n"
                   "from importlib import import_module as load")
        with self.subTest(access="dynamic"):
            self.assertIn("deterministic-no-model", {v.rule for v in self.check()[0]})
        self.write("query.new", "")
        self.write("application.chat_agent", "class C:\n from . import backend_protocol as mod\n"
                   " def m(self): return mod._normalize()\nfrom . import chat_topics as mod")
        self.assertEqual(self.check(), (set(), set()))

    def test_chat_helper_cannot_reexport_private_service_symbols(self):
        self.write("application.chat_agent", "from .helper import decode")
        for service in ("backend_protocol", "story_service"):
            with self.subTest(service=service):
                self.write("application.helper", f"from .{service} import _decode as decode")
                self.assertIn(gate.Violation("private-boundary", "ournotes_bot.application.helper",
                                             "ournotes_bot.application." + service, "_decode"), self.check()[0])
        self.write("application.helper", "from .backend_protocol import decode")
        self.assertEqual(self.check(), (set(), set()))

    def test_recovery_is_an_entry_even_behind_personal_services(self):
        self.write("application.recovery_entry", "from .backend_bootstrap import build_backend")
        self.write("main", "from .application.recovery_entry import recover")
        self.write("application.backend", "async def chat_status(request):\n from .chat_admin import status")
        self.write("application.chat_agent", "from .story_service import read")
        self.assertEqual(self.check(), (set(), set()))
        for source in ("query.new", "application.query_runtime", "application.story_service",
                       "application.chat_admin", "application.helper"):
            for suffix in ("", ".child"):
                with self.subTest(source=source, suffix=suffix):
                    self.write(source, f"from ournotes_bot.application.recovery_entry{suffix} import recover")
                    self.assertIn("no-bootstrap-backedge", {v.rule for v in self.check()[0]})
                    self.write(source, "")

    def test_shared_services_keep_their_internal_private_dependencies(self):
        self.write("application.chat_agent", "from .helper import decode")
        self.write("application.helper.__init__", "from .impl import _run as decode")
        self.write("application.helper.impl", "from ..backend_protocol import decode\nfrom ..story_service import read")
        self.write("application.backend_protocol", "from .replies import _fmt")
        self.assertEqual(self.check(), (set(), set()))
        for service in ("backend_protocol", "story_service"):
            with self.subTest(service=service):
                self.write("application.helper.impl", f"from ..{service} import _decode as decode")
                self.assertEqual({v.symbol for v in self.check()[0]}, {"_decode"})

    def test_dotted_private_access_and_dynamic_fromlist(self):
        self.write("application.backend_protocol", "")
        module = "ournotes_bot.application.backend_protocol"
        for expression in (module + "._decode", f"getattr({module}, '_decode')"):
            with self.subTest(expression=expression):
                self.write("application.chat_agent", f"import {module}\n{expression}")
                self.assertIn("private-boundary", {v.rule for v in self.check()[0]})
        for code in ("__import__('ournotes_bot.application', fromlist=['chat_agent'])",
                     "__import__('ai_client', globals(), locals(), (), 1)"):
            with self.subTest(code=code):
                self.write("commands", code)
                self.assertIn("dynamic-import", {v.rule for v in self.check()[0]})

    def test_source_query_and_bootstrap_new_edges_fail(self):
        for module, code, rule in (
            ("sources.new", "from ..query import new", "source-direction"),
            ("query.new", "from .. import commands", "query-direction"),
            ("query.new", "import ournotes_bot.main", "no-bootstrap-backedge"),
            ("sources.new", "import ournotes_bot.ai_client", "source-direction"),
        ):
            with self.subTest(module=module, code=code):
                self.write(module, code)
                self.assertIn(rule, {v.rule for v in self.check()[0]})

    def test_new_pure_modules_cannot_hide_imports_through_helpers(self):
        self.write("domain.records", "from . import helpers")
        self.write("domain.helpers", "from .. import data")
        self.write("data", "")
        self.assertIn(gate.Violation("pure-contract", "ournotes_bot.domain.helpers", "ournotes_bot.data"), self.check()[0])
        for module in ("query.contracts", "query.songs.contracts", "query.pagination", "rendering.contracts", "sources.errors"):
            self.write(module, "import urllib.request")
            self.assertTrue(any(v.source == "ournotes_bot." + module and v.rule == "pure-contract" for v in self.check()[0]))

    def test_haneoka_foundations_cannot_import_concrete_adapters(self):
        self.write("sources.haneoka.chart_data", "")
        for module in ("sources.haneoka.transport", "sources.haneoka.identity"):
            self.write(module, "from . import chart_data")
            self.assertIn("source-foundation", {v.rule for v in self.check()[0]})

    def test_public_facilities_are_not_a_rendering_or_query_bypass(self):
        self.write("sources.haneoka.transport", "")
        for module, rule in (("query.new", "query-direction"), ("rendering.new", "rendering-direction")):
            self.write(module, "from ..sources.haneoka.transport import public_get")
            self.assertIn(rule, {v.rule for v in self.check()[0]})

    def test_catalog_activity_and_assets_no_longer_depend_on_chart_implementation(self):
        edges, _ = gate.collect(ROOT / "src")
        owners = {"catalog", "catalog_records", "catalog_assets", "event_metadata", "event_cutoffs", "transport", "identity"}
        self.assertFalse(any(edge.source in {"ournotes_bot.sources.haneoka." + name for name in owners}
                             and edge.target == "ournotes_bot.sources.haneoka.chart_data" for edge in edges))

    def test_private_access_is_symbol_exact_for_import_alias_and_getattr(self):
        self.write("commands", "")
        for code in ("from ..commands import _split_page as page",
                     "from .. import commands as c\nc._split_page('x')",
                     "import ournotes_bot.commands as c\ngetattr(c, '_split_page')('x')"):
            self.write("query.new", code)
            self.assertIn(gate.Violation("private-boundary", "ournotes_bot.query.new", "ournotes_bot.commands", "_split_page"), self.check()[0])

    def test_dynamic_imports_are_not_a_bypass(self):
        for code in ("import importlib as loader\nloader.import_module('botpy.http')",
                     "from importlib import import_module as load\nload('botpy')",
                     "__import__('ournotes_bot.platforms.qq.qq')"):
            self.write("query.new", code)
            self.assertIn("core-no-qq", {v.rule for v in self.check()[0]})
        self.write("query.new", "import importlib\nimportlib.import_module(name)")
        self.assertIn("dynamic-import", {v.rule for v in self.check()[0]})

    def test_debt_never_covers_another_source_or_private_symbol(self):
        self.policy["debts"] = {"old": {"reason": "Existing pagination", "owner": "Query", "remove_when": "Pagination extraction"}}
        self.policy["exceptions"] = [["query-direction", "query.old", "commands", "", "old"],
                                     ["private-boundary", "query.old", "commands", "_split_page", "old"]]
        self.write("commands", "")
        self.write("query.old", "from ..commands import _split_page")
        self.assertEqual(self.check(), (set(), set()))
        self.write("query.old", "from ..commands import _split_page, _new_secret")
        self.write("query.new", "from ..commands import _split_page")
        new, stale = self.check()
        self.assertFalse(stale)
        self.assertIn(gate.Violation("private-boundary", "ournotes_bot.query.old", "ournotes_bot.commands", "_new_secret"), new)
        self.assertIn(gate.Violation("query-direction", "ournotes_bot.query.new", "ournotes_bot.commands"), new)
        self.write("query.old", "")
        self.assertTrue(self.check()[1], "removed debt must be removed from the policy")

    def test_invalid_policy_is_rejected(self):
        self.policy["debts"] = {"old": {"reason": "existing", "owner": "Query", "remove_when": "migration"}}
        for rule, source, target in (("deterministic-no-model", "query.old", "ai_client"),
                                     ("host-no-chat-core", "application.backend", "application.chat_agent"),
                                     ("chat-no-host", "application.chat_agent", "application.backend"),
                                     ("query-direction", "query.*", "commands"),
                                     ("core-no-qq", "query.old", "platforms.qq"),
                                     ("pure-contract", "domain.records", "data")):
            self.policy["exceptions"] = [[rule, source, target, "", "old"]]
            with self.subTest(rule=rule), self.assertRaises(ValueError):
                self.check()
        self.policy["exceptions"] = [["query-direction", "query.old", "commands", "", "old"]] * 2
        with self.assertRaisesRegex(ValueError, "duplicate"):
            self.check()

    def test_cli_is_nonzero_for_a_real_source_mutation(self):
        self.write("query.new", "import botpy")
        self.check()
        run = subprocess.run([sys.executable, "-B", str(ROOT / "scripts/check_architecture.py"), "--root", str(self.root)], capture_output=True, text=True)
        self.assertEqual(run.returncode, 1)
        self.assertIn("NEW core-no-qq", run.stdout)

    def test_publish_waits_for_architecture_and_existing_jobs(self):
        # No YAML package is needed by this development-only gate.
        workflow = (ROOT / ".github/workflows/checks.yml").read_text(encoding="utf-8")
        publish = workflow.split("  publish-linux-bundle:", 1)[1]
        needs = next(line.strip() for line in publish.splitlines() if line.strip().startswith("needs:"))
        self.assertEqual(needs, "needs: [architecture, test-and-package, offline-linux-bundle, koishi-probe, koishi-combination]")
        self.assertIn("scripts/check_architecture.py", workflow.split("  test-and-package:", 1)[0])
        self.assertIn("python-version: ['3.10', '3.12']", workflow.split("  test-and-package:", 1)[0])

    def test_updaters_reject_failed_workflow_before_named_jobs(self):
        # Architecture adds matrix jobs outside Linux's historical fixed list.
        # Both existing controllers must reject the failed overall workflow.
        from unittest.mock import Mock
        from deploy.linux_backend import LinuxBackend, Rejected
        from scripts.update_bot import ci_passed

        sha = "a" * 40
        repo = {"id": 1388384844, "full_name": "haneoka-gakuen/taki-ournotes-bot"}
        run = {"id": 123, "repository": repo, "head_repository": repo,
               "head_sha": sha, "head_branch": "main", "event": "push",
               "name": "Checks", "path": ".github/workflows/checks.yml", "run_number": 1,
               "run_attempt": 1, "status": "completed", "conclusion": "failure"}
        get = Mock(return_value={"workflow_runs": [run]})
        backend = LinuxBackend.__new__(LinuxBackend)
        backend._json = get
        with self.assertRaisesRegex(Rejected, "ci_failed"):
            backend.check_ci(sha)
        self.assertEqual(get.call_count, 1, "must reject before looking at the old job list")
        self.assertFalse(ci_passed(sha, get=get))
