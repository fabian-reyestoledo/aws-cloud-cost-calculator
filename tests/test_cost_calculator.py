import unittest
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from cost_calculator import (
    estimate_cost,
    estimate_costs,
    get_instance_rates,
    hourly_rate,
    normalize_option,
    parse_workloads,
)


def sample_cache():
    """Tiny synthetic cache mirroring the instances.vantage.sh schema."""
    return {
        "fetched_at": "2026-01-01T00:00:00+00:00",
        "instances": {
            "t3.micro": {
                "specs": {"vCPU": 2, "memory": 1, "family": "General purpose"},
                "pricing": {
                    "us-east-1": {
                        "linux": {
                            "ondemand": 0.0104,
                            "spot_avg": 0.0019,
                            "reserved": {
                                "yrTerm1Standard.noUpfront": 0.0065,
                                "yrTerm3Standard.allUpfront": 0.0039,
                            },
                        },
                        "mswin": {"ondemand": 0.0208},
                    },
                    "us-west-2": {
                        "linux": {"ondemand": 0.0114, "spot_avg": 0.0020},
                    },
                },
            },
            "m5.large": {
                "specs": {"vCPU": 2, "memory": 8, "family": "General purpose"},
                "pricing": {
                    "us-east-1": {
                        "linux": {
                            "ondemand": 0.096,
                            "spot_avg": 0.0287,
                            "reserved": {
                                "yrTerm1Standard.noUpfront": 0.0611,
                                "yrTerm3Standard.allUpfront": 0.0366,
                            },
                        },
                    },
                },
            },
        },
    }


def sample_pricing():
    return {
        "region": "us-east-1",
        "ebs_volume_types": {
            "gp3": {
                "gb_month": 0.08,
                "iops_month": 0.005,
                "throughput_mbps_month": 0.04,
                "free_iops": 3000,
                "free_throughput_mbps": 125,
            },
            "io1": {"gb_month": 0.125, "iops_month": 0.065},
        },
        "s3_gb_month": 0.023,
        "data_transfer_out_gb": 0.09,
        "load_balancer": {"alb_hourly": 0.0225, "lcu_hourly": 0.006},
        "lambda": {"per_million_requests": 0.20, "gb_second": 0.0000166667},
    }


class LegacyEstimatorTests(unittest.TestCase):
    def setUp(self):
        self.pricing = {
            "region": "us-east-1",
            "ec2_hourly": {"t3.micro": 0.01},
            "ebs_gb_month": 0.08,
            "s3_gb_month": 0.02,
        }

    def test_calculates_monthly_total(self):
        config = {
            "ec2_instance_type": "t3.micro",
            "hours_per_month": 100,
            "ebs_gb": 10,
            "s3_gb": 5,
            "monthly_budget": 10,
        }
        result = estimate_cost(config, self.pricing)
        # EC2 0.01*100 + EBS 0.08*10 + S3 0.02*5 = 1.90
        self.assertAlmostEqual(result["monthly_total"], 1.90)
        self.assertAlmostEqual(result["annual_estimate"], 22.80)
        self.assertEqual(result["budget_status"], "WITHIN BUDGET")

    def test_flags_over_budget(self):
        config = {
            "ec2_instance_type": "t3.micro",
            "hours_per_month": 730,
            "ebs_gb": 20,
            "s3_gb": 10,
            "monthly_budget": 1,
        }
        self.assertEqual(
            estimate_cost(config, self.pricing)["budget_status"], "OVER BUDGET"
        )

    def test_rejects_unknown_instance(self):
        with self.assertRaises(ValueError):
            estimate_cost({"ec2_instance_type": "not-real"}, self.pricing)

    def test_rejects_negative_storage(self):
        with self.assertRaises(ValueError):
            estimate_cost({
                "ec2_instance_type": "t3.micro",
                "ebs_gb": -1,
            }, self.pricing)


class ComprehensiveEstimatorTests(unittest.TestCase):
    def setUp(self):
        self.cache = sample_cache()
        self.pricing = sample_pricing()

    def test_workloads_total(self):
        config = {
            "project_name": "Test",
            "region": "us-east-1",
            "hours_per_month": 100,
            "workloads": [
                {"name": "web", "instance_type": "t3.micro", "count": 2},
                {"name": "db", "instance_type": "m5.large", "count": 1,
                 "purchase_option": "spot"},
            ],
        }
        result = estimate_costs(config, self.cache, self.pricing)
        expected = (0.0104 * 2 * 100) + (0.0287 * 1 * 100)
        self.assertAlmostEqual(result["monthly_total"], expected)
        self.assertEqual(len(result["ec2_groups"]), 2)
        self.assertAlmostEqual(result["annual_estimate"], expected * 12)

    def test_reserved_option_and_ebs_iops(self):
        config = {
            "region": "us-east-1",
            "hours_per_month": 730,
            "workloads": [
                {"instance_type": "t3.micro", "count": 1,
                 "purchase_option": "reserved-3y"},
            ],
            "ebs_volumes": [
                {"type": "gp3", "gb": 100, "iops": 4000, "throughput_mbps": 250},
            ],
            "s3_gb": 10,
            "data_transfer_out_gb": 100,
        }
        result = estimate_costs(config, self.cache, self.pricing)
        ec2 = result["ec2_groups"][0]
        self.assertAlmostEqual(ec2["rate_per_hour"], 0.0039)  # yrTerm3Standard.allUpfront
        # gp3: 100*0.08 + (4000-3000)*0.005 + (250-125)*0.04
        ebs = next(i for i in result["items"] if i["service"] == "Amazon EBS")
        # gp3: 100*0.08 + (4000-3000)*0.005 + (250-125)*0.04 = 18.0
        self.assertAlmostEqual(ebs["monthly_cost"], 18.0)
        expected_ec2 = 0.0039 * 730
        expected_total = expected_ec2 + 18.0 + 0.023 * 10 + 0.09 * 100
        self.assertAlmostEqual(result["monthly_total"], expected_total)

    def test_windows_platform_alias(self):
        rates = get_instance_rates(self.cache, "t3.micro", "us-east-1", "windows")
        self.assertAlmostEqual(rates["ondemand"], 0.0208)

    def test_unknown_instance_raises(self):
        with self.assertRaises(ValueError):
            estimate_costs(
                {"workloads": [{"instance_type": "not-real"}]},
                self.cache, self.pricing)

    def test_unknown_region_raises(self):
        with self.assertRaises(ValueError):
            estimate_costs(
                {"region": "eu-mars-1", "workloads": [{"instance_type": "t3.micro"}]},
                self.cache, self.pricing)

    def test_missing_platform_raises(self):
        with self.assertRaises(ValueError):
            get_instance_rates(self.cache, "m5.large", "us-east-1", "rhel")

    def test_unknown_purchase_option_raises(self):
        with self.assertRaises(ValueError):
            hourly_rate(
                self.cache["instances"]["t3.micro"]["pricing"]["us-east-1"]["linux"],
                "yrTerm9Standard.allUpfront")

    def test_spot_missing_raises(self):
        rates = {"ondemand": 0.01}  # no spot_avg key
        with self.assertRaises(ValueError):
            hourly_rate(rates, "spot")

    def test_negative_count_rejected(self):
        config = {
            "workloads": [{"instance_type": "t3.micro", "count": -1}],
        }
        with self.assertRaises(ValueError):
            parse_workloads(config)

    def test_options_normalize_case_insensitive(self):
        self.assertEqual(normalize_option("RESERVED-3Y")[0], "yrTerm3Standard.allUpfront")
        self.assertEqual(normalize_option("On-Demand")[0], "ondemand")

    def test_load_balancer_and_lambda(self):
        config = {
            "hours_per_month": 100,
            "load_balancers": [{"type": "alb", "count": 2, "lcus": 1}],
            "lambda_functions": [{
                "name": "api",
                "requests_per_month": 1_000_000,
                "memory_gb": 1,
                "avg_duration_s": 0.5,
            }],
        }
        result = estimate_costs(config, self.cache, self.pricing)
        lb = next(i for i in result["items"] if i["service"] == "Load Balancer")
        # 2 ALBs * 100h * 0.0225 + 1 LCU * 100h * 0.006
        self.assertAlmostEqual(lb["monthly_cost"], 4.50 + 0.60)
        fn = next(i for i in result["items"] if i["service"] == "AWS Lambda")
        # 1M/1M*0.20 + 1M * 1GB * 0.5s * 1.66667e-5
        self.assertAlmostEqual(fn["monthly_cost"], 0.20 + 8.33335)

    def test_invalid_load_balancer_type(self):
        with self.assertRaises(ValueError):
            estimate_costs(
                {"load_balancers": [{"type": "clb"}]},
                self.cache, self.pricing)


if __name__ == "__main__":
    unittest.main()
