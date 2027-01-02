import json
from fractions import Fraction
from pathlib import Path
import sqlite3
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from ournotes_bot.application.diagnostics import Diagnostics
from ournotes_bot.application.library_admin import LibraryAdmin, changes
from ournotes_bot.application.model_admin import ModelAdmin
from ournotes_bot.domain.knowledge import KnowledgeError
from ournotes_bot.domain.model_calls import ModelError
import test_platform_boundary as story_fixtures


class ConsoleContractTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)

    def administration(self):
        diagnostics = Diagnostics(self.root / "events.sqlite3")
        self.addCleanup(diagnostics.close)
        backend = SimpleNamespace(runtime="epoch", instance_id="fixture", app_id="app", diagnostics=diagnostics)
        runtime = SimpleNamespace(backend=backend, config=SimpleNamespace(namespace=("fixture", "app")),
                                  usage=SimpleNamespace(primary_daily_micro=Fraction(1234567)), agent=None)
        admin = ModelAdmin(runtime, self.root / "admin.sqlite3")
        self.addCleanup(admin.db.close)
        return admin

    def test_turn_limit_validation_persistence_and_inflight_snapshot(self):
        from ournotes_bot.application.chat_agent import ChatAgent
        admin=self.administration()
        admin.runtime.usage.proactive_percent=40
        agent=admin.runtime.agent=ChatAgent.__new__(ChatAgent)
        agent.configure_limits(admin.turn_limits)
        work=SimpleNamespace(request=SimpleNamespace(kind='group'),proactive=None)
        self.assertEqual(agent.budget_for(work).model_calls,8)
        previous=admin.budget_settings()
        limits=previous['turn_limits']
        limits['named'].update(model_calls=5,tool_calls=7,web_rounds=1)
        limits['proactive'].update(model_calls=3,web_rounds=0)
        for key,n in [('model_calls',9),('tool_calls',13),('execution_seconds',0),('final_seconds',51),
                      ('web_rounds',4),('web_rounds',True)]:
            with self.assertRaisesRegex(ModelError,'turn_limits_invalid'):
                admin.validate_turn_limits(dict(limits,named={**limits['named'],key:n}))
        with patch.object(admin,'settings',side_effect=admin.budget_settings):
            saved=admin.save_budget(dict(operation_id='f'*32,guard=previous['guard'],daily_usd='2.5',turn_limits=limits))
        self.assertEqual(saved['turn_limits'],limits)
        self.assertEqual(agent.budget_for(work).model_calls,8)
        self.assertEqual(agent.named_budget.model_calls,5)
        self.assertEqual(agent.budget.model_calls,3)
        reopened=ModelAdmin(admin.runtime,self.root/'admin.sqlite3')
        self.addCleanup(reopened.db.close)
        self.assertEqual(reopened.turn_limits,limits)

    def test_budget_split_save_and_validation(self):
        admin=self.administration()
        admin.runtime.usage.proactive_percent=40
        value=dict(operation_id='d'*32,guard=admin.budget_settings()['guard'],daily_usd='2.5',proactive_percent=35)
        with patch.object(admin,'settings',side_effect=admin.budget_settings):
            saved=admin.save_budget(value)
            self.assertEqual(saved['proactive_percent'],35)
            self.assertEqual(admin.db.execute("SELECT value FROM budget WHERE key='proactive_percent'").fetchone()[0],'35')
            for i,percent in enumerate((True, -1, 101, 0.5, None)):
                with self.assertRaisesRegex(ModelError,'primary_budget_configuration'):
                    admin.save_budget(dict(value,operation_id=str(i)*32,guard=saved['guard'],proactive_percent=percent))
            self.assertEqual(admin.budget_settings(),saved)

    def test_daily_split_persists_without_moving_short_term_rates(self):
        admin = self.administration()
        usage = admin.runtime.usage
        usage.proactive_percent = 40
        value = dict(operation_id='f'*32, guard=admin.budget_settings()['guard'],
                     daily_usd='16', daily_proactive_permille=625)
        with patch.object(admin, 'settings', side_effect=admin.budget_settings):
            saved = admin.save_budget(value)
            self.assertEqual(admin.save_budget(value), saved)
            for i, bad in enumerate((True, -1, 1001, 62.5, None)):
                with self.assertRaisesRegex(ModelError, 'primary_budget_configuration'):
                    admin.save_budget(dict(value, operation_id=str(i)*32,
                                           guard=saved['guard'], daily_proactive_permille=bad))
        self.assertEqual(saved['daily_usd'], '16')
        self.assertEqual(saved['daily_proactive_permille'], 625)
        self.assertEqual(saved['proactive_percent'], 40)
        self.assertEqual(usage.primary_daily_micro, 16000000)
        # An older reader needs an integer percentage and a conservative total.
        rows = dict(admin.db.execute('SELECT key,value FROM budget'))
        self.assertEqual(Fraction(rows['primary_daily_usd']), 10)
        self.assertEqual(rows['proactive_percent'], '40')
        usage.primary_daily_micro = 0
        usage.daily_proactive_permille = None
        reopened = ModelAdmin(admin.runtime, self.root/'admin.sqlite3')
        self.addCleanup(reopened.db.close)
        self.assertEqual(reopened.budget_settings(), saved)
        self.assertEqual(usage.primary_daily_micro, 16000000)
        # Saving on the old version supersedes the more precise split.
        with reopened.db:
            reopened.db.execute("UPDATE budget SET value='8',revision='legacy' WHERE key='primary_daily_usd'")
        after = ModelAdmin(admin.runtime, self.root/'admin.sqlite3')
        self.addCleanup(after.db.close)
        self.assertEqual(usage.primary_daily_micro, 8000000)
        self.assertIsNone(after.budget_settings().get('daily_proactive_permille'))
        self.assertIsNone(usage.daily_proactive_permille)

    def test_old_budget_reader_never_exceeds_either_pool(self):
        for amount in (0, 1, 1234567, 16000000, 999999999999):
            for share in (0, 1, 400, 625, 999, 1000):
                for percent in (0, 1, 40, 63, 99, 100):
                    active = amount * share // 1000
                    total = ModelAdmin.budget_amount(ModelAdmin.legacy_daily_usd(Fraction(amount), share, percent))
                    old_active = total * percent // 100
                    self.assertLessEqual(old_active, active)
                    self.assertLessEqual(total - old_active, amount - active)

    def test_budget_decimal_limits_conflict_and_audit_rollback(self):
        admin = self.administration()
        for value, micros in (("0", 0), ("0.000001", 1), ("999999.999999", 999999999999)):
            with self.subTest(value=value):
                self.assertEqual(admin.budget_amount(value), micros)
        for value in (0, False, "-0.1", "+1", "1.", ".1", "1.0000001", "1000000", "1e4", "NaN"):
            with self.subTest(value=value), self.assertRaisesRegex(ModelError, "primary_budget_configuration"):
                admin.budget_amount(value)
        original = admin.budget_settings()["guard"]
        value = dict(operation_id="a" * 32, guard=original, daily_usd="0.000001")
        with patch.object(admin, "settings", side_effect=admin.budget_settings):
            saved = admin.save_budget(value)
            self.assertEqual(admin.save_budget(value), saved)
            self.assertEqual(admin.runtime.usage.primary_daily_micro, 1)
            self.assertEqual(saved["guard"]["revision"], value["operation_id"])
            with self.assertRaisesRegex(ModelError, "model_config_conflict"):
                admin.save_budget({**value, "operation_id": "b"*32})
            with self.assertRaisesRegex(ModelError, "model_operation_conflict"):
                admin.save_budget({**value, "daily_usd": "2"})
            admin.db.execute("""CREATE TRIGGER fault BEFORE UPDATE OF state ON actions
                WHEN NEW.state='succeeded' BEGIN SELECT RAISE(ABORT,'synthetic audit failure'); END""")
            with self.assertRaisesRegex(sqlite3.IntegrityError, "synthetic audit failure"):
                admin.save_budget(dict(operation_id="c"*32, guard=saved["guard"], daily_usd="17"))
        self.assertEqual(admin.budget_settings(), saved)
        self.assertEqual(admin.runtime.usage.primary_daily_micro, 1)
        states = {r["id"]: r["state"] for r in admin.db.execute("SELECT id,state FROM actions")}
        self.assertEqual(states, {"a"*32: "succeeded", "b"*32: "failed", "c"*32: "unknown"})

    def test_group_settings_return_four_counters_and_last_fifty_scoped_events(self):
        admin = self.administration()
        diag = admin.backend.diagnostics
        for i in range(57):
            group = "other" if i == 55 else "target"
            diag.conversation_event(str(i), group, "decision", 1000+i, reason="excluded_user",
                                    continuation=bool(i%2), elapsed_ms=i)
        response = admin.chat_settings("target")
        self.assertEqual(response["tasks"], dict(active_tasks=0, waiting_tasks=0, partial_tasks=0,
                                                completed_tasks=0, window_seconds=900))
        self.assertEqual([e["request_id"] for e in response["recent_events"]],
                         [str(i) for i in range(56, 5, -1) if i != 55])
        for event in response["recent_events"]:
            i = int(event["request_id"])
            self.assertEqual(event["data"], {"reason":"excluded_user", "continuation":bool(i%2), "elapsed_ms":i})
        with self.assertRaisesRegex(ModelError, "chat_settings_invalid"):
            admin.save_chat_settings("target", dict(operation_id="d"*32, guard=response["guard"],
                                                    settings={**response["settings"], "tasks_enabled":False}))

    def test_preview_bounds_measure_changes_characters_and_encoded_diff(self):
        for size, expected in ((100, False), (101, True)):
            delta = changes({}, {str(i):"line" for i in range(size)})
            self.assertEqual((delta["total_changes"], delta["truncated"]), (size, expected))
        self.assertFalse(changes({}, {"file":"a"*20000})["truncated"])
        self.assertTrue(changes({}, {"file":"a"*20001})["truncated"])
        self.assertTrue(changes({"file":"a"*10001}, {"file":"b"*10000})["truncated"])
        self.assertFalse(changes({}, {"file":"文"*9900})["truncated"])
        clipped = changes({}, {"file":"文"*10000})
        self.assertTrue(clipped["truncated"])
        self.assertLessEqual(len(clipped["diff"].encode()), 30000)

    def test_preview_mints_only_complete_tokens_and_consumes_before_publishing(self):
        owner = Mock()
        owner.current.return_value = None
        owner.revocations.return_value = {"revision":0}
        backend = SimpleNamespace(runtime="runtime", model_runtime=SimpleNamespace(agent=SimpleNamespace(story=owner)))
        admin = LibraryAdmin(backend)
        candidate = story_fixtures.StoryPublicationTests().bundle(kind="fan_analysis")
        request = {"kind":"story", "content":json.dumps(candidate, ensure_ascii=False)}
        with patch("ournotes_bot.application.library_admin.changes",
                   return_value=changes({}, {str(i):"x" for i in range(101)})):
            self.assertIsNone(admin.preview(request)["preview_id"])
        self.assertEqual(admin.plans, {})
        preview = admin.preview(request)
        self.assertFalse(preview["fact_review"])
        self.assertEqual(preview["expires_in"], 600)
        token = preview["preview_id"]
        with self.assertRaisesRegex(KnowledgeError, "library_confirmation_required"):
            admin.publish({"preview_id":token, "confirm_reviewed":False})
        owner.import_value.assert_not_called()
        owner.import_value.side_effect = OSError("synthetic unknown write outcome")
        confirmed = {"preview_id":token, "confirm_reviewed":True}
        with self.assertRaisesRegex(OSError, "synthetic unknown write outcome"):
            admin.publish(confirmed)
        with self.assertRaisesRegex(KnowledgeError, "library_preview_expired"):
            admin.publish(confirmed)
        owner.import_value.assert_called_once_with(candidate, expected=[None,0])
