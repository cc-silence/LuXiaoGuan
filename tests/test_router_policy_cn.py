"""CN replacement policy gates and native rollback-protected application."""
import copy
import json
import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch

from tests.test_router_policy import PolicyDevice, environment, environment_with_cn
from tests.test_wireless_setup import LuaRuntime
from modules.capture_services.openwrt.router_policy_plan import build_plan


@unittest.skipUnless(LuaRuntime, "Lua runtime unavailable")
class PolicyCountryTests(unittest.TestCase):
    def setUp(self):
        self.device = PolicyDevice()
        self.policy = self.device.policy
        self.cancel = self.device.cancel

    def plan(self, env=None):
        snapshot = self.policy.read(self.cancel)
        plan = build_plan(snapshot, "initial", {"items": ["replace_ap"]},
                          environment_with_cn() if env is None else env)
        plan["signature"] = snapshot["signature"]
        return plan

    def apply(self, plan):
        return self.policy.apply(plan, None, None, self.cancel, Mock())

    def test_cn_reinspects_application_connection_and_writes_parent_only(self):
        self.device.config["wireless"]["radio7"].update(disabled="1", country="GB")
        self.device.files["/etc/config/wireless"] = json.dumps(self.device.config["wireless"], sort_keys=True)
        plan = self.plan()
        runner = Mock(wraps=self.device)
        factory = self.policy._apply_channel_factory
        def channel(*args, **kwargs):
            value = factory(*args, **kwargs)
            value.runner = runner
            return value
        self.policy._apply_channel_factory = channel
        with patch("modules.capture_services.openwrt.router_policy.WirelessSetupManager") as wireless:
            wireless.return_value.inspect.return_value = SimpleNamespace(ready=True, data=environment_with_cn())
            result = self.apply(plan)
            wireless.assert_called_once_with(runner)
            wireless.return_value.inspect.assert_called_once_with(unittest.mock.ANY, readonly=True)
        self.assertTrue(result["applied"])
        rows = self.device.config["wireless"]
        self.assertEqual(rows["radio7"]["country"], "CN")
        self.assertEqual(rows["radio7"]["disabled"], "0")
        self.assertNotIn("country", rows[plan["new_ap"]["section"]])
        self.assertNotIn("default_radio7", rows)

    def test_no_cn_keeps_old_path_without_capability_inspection(self):
        plan = self.plan(environment())
        with patch("modules.capture_services.openwrt.router_policy.WirelessSetupManager") as wireless:
            result = self.apply(plan)
            wireless.assert_not_called()
        self.assertTrue(result["applied"])
        self.assertNotIn("country", self.device.config["wireless"]["radio7"])

    def test_changed_unknown_or_ambiguous_capabilities_stop_before_writing(self):
        cases = []
        for support in (False, None, "true", 1):
            env = environment_with_cn()
            env["radios"][0]["option_support"]["device"]["country"] = support
            cases.append((True, env))
        for change in ("countries", "option_support", "radio", "duplicate", "not_ready"):
            env = environment_with_cn()
            if change == "countries": env["radios"][0]["countries"] = []
            elif change == "option_support": del env["radios"][0]["option_support"]
            elif change == "radio": env["radios"][0]["name"] = "other"
            elif change == "duplicate": env["radios"].append(copy.deepcopy(env["radios"][0]))
            cases.append((change != "not_ready", env))
        plan = self.plan()
        before = copy.deepcopy(self.device.config)
        for ready, env in cases:
            with self.subTest(ready=ready, env=env):
                with patch("modules.capture_services.openwrt.router_policy.WirelessSetupManager") as wireless:
                    wireless.return_value.inspect.return_value = SimpleNamespace(ready=ready, data=env)
                    with self.assertRaisesRegex(RuntimeError, "CN"):
                        self.apply(plan)
                self.assertEqual(self.device.config, before)
                self.assertFalse(self.device.commits)
                self.assertFalse(self.device.sessions)

    def test_inspection_failure_preserves_configuration_and_factory_ap(self):
        plan = self.plan()
        before = copy.deepcopy(self.device.config)
        with patch("modules.capture_services.openwrt.router_policy.WirelessSetupManager") as wireless:
            wireless.return_value.inspect.side_effect = RuntimeError("inspection failed")
            with self.assertRaisesRegex(RuntimeError, "inspection failed"):
                self.apply(plan)
        self.assertEqual(self.device.config, before)
        self.assertFalse(self.device.commits)

    def test_native_apply_failure_restores_country_and_retains_factory_ap(self):
        plan = self.plan()
        before = copy.deepcopy(self.device.config)
        self.device.fail = ("uci", "apply")
        with patch("modules.capture_services.openwrt.router_policy.WirelessSetupManager") as wireless:
            wireless.return_value.inspect.return_value = SimpleNamespace(ready=True, data=environment_with_cn())
            with self.assertRaises(RuntimeError):
                self.apply(plan)
        self.assertEqual(self.device.config, before)
        self.assertIn("default_radio7", self.device.config["wireless"])


if __name__ == "__main__":
    unittest.main()
