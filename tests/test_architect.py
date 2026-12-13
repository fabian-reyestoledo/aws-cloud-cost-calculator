import contextlib
import io
import json
import os
import tempfile
import unittest
from pathlib import Path
import sys
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from architect import (
    apply_mentions,
    build_config,
    build_index,
    extract_extras,
    extract_storage,
    extract_workloads,
    find_budget,
    find_region,
    parse_requests,
    suggest_families,
)
from architect import run_session
from test_cost_calculator import sample_cache, sample_pricing


class ArchitectParserTests(unittest.TestCase):
    def setUp(self):
        self.cache = sample_cache()
        self.index = build_index(self.cache)

    def test_extracts_counts_and_types(self):
        workloads = extract_workloads(
            "3 t3.micro web servers and 2 m5.large workers", self.index)
        by_type = {w["instance_type"]: w for w in workloads}
        self.assertEqual(by_type["t3.micro"]["count"], 3)
        self.assertEqual(by_type["m5.large"]["count"], 2)

    def test_normalized_typing(self):
        # "t3 micro" (no dot) is normalized to the real instance name.
        workloads = extract_workloads("4 t3 micro", self.index)
        self.assertEqual(workloads[0]["instance_type"], "t3.micro")
        self.assertEqual(workloads[0]["count"], 4)

    def test_region_detection(self):
        self.assertEqual(find_region("in us-west-2", self.index), "us-west-2")
        self.assertEqual(find_region("put it in oregon", self.index), "us-west-2")
        self.assertIsNone(find_region("just some servers", self.index))

    def test_budget_detection(self):
        self.assertEqual(find_budget("5 t3.micro, budget $400"), 400.0)
        self.assertEqual(find_budget("budget of 500 dollars"), 500.0)
        self.assertIsNone(find_budget("use 3 of them"))

    def test_storage_parsing(self):
        volumes, s3_gb, transfer_gb = extract_storage(
            "200 GB of gp3 and 50 GB s3 and 10 GB transfer", self.index)
        self.assertEqual(len(volumes), 1)
        self.assertEqual(volumes[0]["type"], "gp3")
        self.assertEqual(volumes[0]["gb"], 200)
        self.assertEqual(s3_gb, 50)
        self.assertEqual(transfer_gb, 10)

    def test_family_suggestions(self):
        hints = suggest_families("I want 3 t3 instances", self.index)
        tokens = {token for token, _ in hints}
        self.assertIn("t3", tokens)

    def test_extract_extras(self):
        extras = extract_extras("1 alb and lambda with 2m requests")
        self.assertEqual(len(extras["load_balancers"]), 1)
        self.assertEqual(extras["load_balancers"][0]["count"], 1)
        self.assertEqual(len(extras["lambda_functions"]), 1)
        self.assertEqual(extras["lambda_functions"][0]["requests_per_month"],
                         2_000_000)

    def test_parse_requests_units(self):
        self.assertEqual(parse_requests("500k requests"), 500_000)
        self.assertEqual(parse_requests("1.5 million"), 1_500_000)
        self.assertEqual(parse_requests("25000"), 25_000)

    def test_apply_mentions_builds_state(self):
        state = {
            "region": "us-east-1",
            "region_explicit": False,
            "hours_per_month": 730,
            "os_default": "linux",
            "purchase_default": "ondemand",
            "workloads": [],
            "ebs_volumes": [],
            "s3_gb": 0.0,
            "data_transfer_out_gb": 0.0,
        }
        lines = apply_mentions(
            state,
            "2 m5.large on spot for analytics in us-west-2, 100 GB gp3, budget 300",
            self.index)
        self.assertEqual(len(lines), 4)  # region + budget + workload + volume
        self.assertEqual(state["region"], "us-west-2")
        self.assertTrue(state["region_explicit"])
        self.assertEqual(state["budget"], 300)
        self.assertEqual(state["workloads"][0]["count"], 2)
        self.assertEqual(state["workloads"][0]["purchase_option"], "spot")
        self.assertEqual(state["ebs_volumes"][0]["type"], "gp3")

        config = build_config(state)
        self.assertEqual(len(config["workloads"]), 1)


class GuidedSessionTests(unittest.TestCase):
    def test_guided_session_produces_config(self):
        answers = iter([
            "3 t3.micro",        # instance types
            "",                  # count [3]
            "",                  # os [linux]
            "",                  # purchase [ondemand]
            "",                  # name [group-1]
            "no",                # another group?
            "us-west-2",         # region
            "200 GB gp3",        # EBS
            "n",                 # more volumes?
            "50 GB",             # S3
            "1 alb",             # load balancer
            "",                  # LCUs [0]
            "1 lambda with 100k requests",  # lambda
            "1",                 # memory [1]
            "0.5",               # duration [0.2]
            "20 GB",             # data transfer
            "100",               # budget
            "",                  # final adjust -> estimate
        ])
        cache = sample_cache()
        pricing = sample_pricing()
        original_cwd = os.getcwd()
        with tempfile.TemporaryDirectory() as tmp:
            os.chdir(tmp)
            try:
                with patch("builtins.input", side_effect=answers):
                    with contextlib.redirect_stdout(io.StringIO()):
                        exit_code = run_session(cache, pricing)
                self.assertEqual(exit_code, 0)
                config = json.loads(
                    Path("conversation_config.json").read_text())
            finally:
                os.chdir(original_cwd)

        self.assertEqual(config["region"], "us-west-2")
        self.assertEqual(len(config["workloads"]), 1)
        self.assertEqual(config["workloads"][0]["count"], 3)
        self.assertEqual(config["workloads"][0]["instance_type"], "t3.micro")
        self.assertEqual(config["ebs_volumes"], [{"type": "gp3", "gb": 200.0}])
        self.assertEqual(config["s3_gb"], 50.0)
        self.assertEqual(config["load_balancers"],
                         [{"type": "alb", "count": 1, "lcus": 0}])
        self.assertEqual(config["lambda_functions"][0]["requests_per_month"],
                         100_000)
        self.assertEqual(config["lambda_functions"][0]["avg_duration_s"], 0.5)
        self.assertEqual(config["data_transfer_out_gb"], 20.0)
        self.assertEqual(config["monthly_budget"], 100.0)


if __name__ == "__main__":
    unittest.main()
