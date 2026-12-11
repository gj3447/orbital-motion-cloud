import copy
import time
import unittest
from unittest.mock import patch

from scripts import comparison_routes as routes
from tests.test_program_launch import catalog


def planner(rows, calls):
    def run(value, name, memory=None, on=None):
        calls.append((name, memory, on))
        return {"program": name, "candidates": rows, "reservation_created": False}
    return run


def candidate(name, *, eligible=True, reason=None, at=None, ttl=30, reservation=False):
    value = {"node": name, "host_uid": catalog()["nodes"][name]["uid"], "eligible": eligible}
    if reason is not None:
        value["reason"] = reason
    if eligible:
        value["observation"] = {"at": time.time() if at is None else at, "ttl": ttl, "reservation": reservation}
    return value


class ComparisonRoutesTests(unittest.TestCase):
    def test_comparison_preserves_only_the_bound_native_refusal(self):
        from scripts import cluster_owner
        from tests.test_versioned_rollout_review import catalog as cluster_catalog
        value = cluster_catalog()
        name, = value["programs"]
        row = {"node":"fixture", "host_uid":"host:fixture", "eligible":False,
               "reason":cluster_owner.INTERPRETER_ERROR,
               "owner_admission":{**cluster_owner.INTERPRETER_REFUSAL, "other":"unrelated"}}
        def compare(candidate):
            return routes.comparison_routes(value, name, planner=planner([candidate], []))["routes"][0]
        self.assertEqual(compare(row)["owner_admission"], cluster_owner.INTERPRETER_REFUSAL)
        for changed in ({"host_uid":"host:other"}, {"reason":"connection failed"}, {"observation":{}},
                        {"owner_admission":{**cluster_owner.INTERPRETER_REFUSAL, "observation_verified":0}}):
            with self.subTest(changed=changed):
                self.assertNotIn("owner_admission", compare({**row, **changed}))

    def configured(self):
        value = catalog()
        value["nodes"]["dev-01"]["physical_host_uid"] = "host:physical-a"
        value["nodes"]["delltower"]["physical_host_uid"] = "host:physical-b"
        value["nodes"]["dtd"]["physical_host_uid"] = "host:physical-c"
        return value

    def test_two_distinct_known_physical_routes_and_all_profiles_are_checked(self):
        value, calls = self.configured(), []
        rows = [candidate(name) for name in value["programs"]["hash"]["profiles"]]
        result = routes.comparison_routes(value, "hash", planner=planner(rows, calls))
        self.assertEqual(result["status"], "TWO_PHYSICAL_ROUTES")
        self.assertEqual(calls, [("hash", None, None)])
        self.assertEqual({row["node"] for row in result["routes"]}, set(value["programs"]["hash"]["profiles"]))

    def test_profiles_on_one_physical_host_do_not_make_a_pair(self):
        value, calls = self.configured(), []
        value["nodes"]["delltower"]["physical_host_uid"] = "host:physical-a"
        value["nodes"]["dtd"]["physical_host_uid"] = "host:physical-a"
        rows = [candidate(name) for name in value["programs"]["hash"]["profiles"]]
        result = routes.comparison_routes(value, "hash", planner=planner(rows, calls))
        self.assertEqual(result["status"], "INSUFFICIENT_PHYSICAL_ROUTES")

    def test_missing_physical_identity_stays_unknown(self):
        value, calls = catalog(), []
        rows = [candidate(name) for name in value["programs"]["hash"]["profiles"]]
        result = routes.comparison_routes(value, "hash", planner=planner(rows, calls))
        self.assertEqual(result["status"], "INSUFFICIENT_PHYSICAL_ROUTES")
        self.assertTrue(all(row["reason"] == "PHYSICAL_HOST_UNKNOWN" for row in result["routes"]))

    def test_final_freshness_reservation_and_planner_failure_are_not_eligible(self):
        value, calls = self.configured(), []
        now = 500.0
        rows = [candidate("dev-01", at=469.0), candidate("delltower", reservation=True),
                candidate("dtd", eligible=False, reason="OWNER_BATCH_HEADROOM")]
        with patch.object(routes.time, "time", return_value=now):
            result = routes.comparison_routes(value, "hash", planner=planner(rows, calls))
        by_node = {row["node"]: row for row in result["routes"]}
        self.assertEqual(by_node["dev-01"]["reason"], "STALE_OBSERVATION")
        self.assertEqual(by_node["delltower"]["reason"], "RESERVATION_PRESENT_OR_UNKNOWN")
        self.assertEqual(by_node["dtd"]["reason"], "OWNER_BATCH_HEADROOM")

    def test_route_identity_and_profile_uniqueness(self):
        value = self.configured()
        rows = [candidate(name) for name in value["programs"]["hash"]["profiles"]]
        rows[0]["host_uid"] = "host:unrelated"
        result = routes.comparison_routes(value, "hash", planner=planner(rows, []))
        row = next(row for row in result["routes"] if row["node"] == rows[0]["node"])
        self.assertFalse(row["eligible"])
        self.assertEqual(row["reason"], "HOST_IDENTITY_MISMATCH")
        with self.assertRaisesRegex(ValueError, "every registered program profile"):
            routes.comparison_routes(value, "hash", planner=planner([*rows, rows[0]], []))

    def test_different_program_cannot_supply_profiles(self):
        value, calls = self.configured(), []
        value["programs"]["other"] = copy.deepcopy(value["programs"]["hash"])
        rows = [candidate(name) for name in value["programs"]["hash"]["profiles"]]
        with self.assertRaisesRegex(ValueError, "this program"):
            routes.comparison_routes(value, "hash", planner=lambda *args, **kwargs: {"program": "other", "candidates": rows, "reservation_created": False})

