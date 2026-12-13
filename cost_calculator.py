"""Comprehensive monthly AWS cost estimator powered by instances.vantage.sh data.

EC2 rates (on-demand, spot, reserved, and Savings Plans, per region and
operating system) come from the public dataset at
https://instances.vantage.sh/instances.json. Run fetch_vantage_data.py once to
build the local cache (data/vantage_cache.json.gz), or pass --fetch to have this
tool download and cache it automatically.

EBS, S3, and data-transfer rates are configurable in pricing.json because
instances.vantage.sh only publishes EC2 instance pricing.

This is an educational estimator, not an official AWS bill or live price quote.
"""
from __future__ import annotations

import argparse
import csv
import gzip
import json
import sys
from pathlib import Path
from typing import Any

BASE_DIR = Path(__file__).resolve().parent
DEFAULT_PRICING_FILE = BASE_DIR / "pricing.json"
DEFAULT_CACHE_FILE = BASE_DIR / "data" / "vantage_cache.json.gz"
DEFAULT_MONTHLY_HOURS = 730.0

# Full Vantage reserved-term keys -> human-readable labels. The values in the
# cache are effective hourly rates (already amortized).
TERMS: dict[str, str] = {
    "yrTerm1Standard.noUpfront": "Reserved Std 1-yr, no upfront",
    "yrTerm1Standard.partialUpfront": "Reserved Std 1-yr, partial upfront",
    "yrTerm1Standard.allUpfront": "Reserved Std 1-yr, all upfront",
    "yrTerm3Standard.noUpfront": "Reserved Std 3-yr, no upfront",
    "yrTerm3Standard.partialUpfront": "Reserved Std 3-yr, partial upfront",
    "yrTerm3Standard.allUpfront": "Reserved Std 3-yr, all upfront",
    "yrTerm1Convertible.noUpfront": "Reserved Conv 1-yr, no upfront",
    "yrTerm1Convertible.partialUpfront": "Reserved Conv 1-yr, partial upfront",
    "yrTerm1Convertible.allUpfront": "Reserved Conv 1-yr, all upfront",
    "yrTerm3Convertible.noUpfront": "Reserved Conv 3-yr, no upfront",
    "yrTerm3Convertible.partialUpfront": "Reserved Conv 3-yr, partial upfront",
    "yrTerm3Convertible.allUpfront": "Reserved Conv 3-yr, all upfront",
    "yrTerm1Savings.allUpfront": "Compute SP 1-yr, all upfront",
    "yrTerm3Savings.allUpfront": "Compute SP 3-yr, all upfront",
    "yrTerm1InstanceSavings.allUpfront": "EC2 Instance SP 1-yr, all upfront",
    "yrTerm3InstanceSavings.allUpfront": "EC2 Instance SP 3-yr, all upfront",
}

# Purchase-option aliases -> (canonical key, label). Canonical keys are either
# "ondemand"/"spot" or one of the TERMS keys above.
PURCHASE_ALIASES: dict[str, tuple[str, str]] = {
    "ondemand": ("ondemand", "On-Demand"),
    "on-demand": ("ondemand", "On-Demand"),
    "od": ("ondemand", "On-Demand"),
    "spot": ("spot", "Spot (avg)"),
    "reserved-1y": ("yrTerm1Standard.noUpfront", TERMS["yrTerm1Standard.noUpfront"]),
    "reserved-3y": ("yrTerm3Standard.allUpfront", TERMS["yrTerm3Standard.allUpfront"]),
    "convertible-1y": ("yrTerm1Convertible.allUpfront", TERMS["yrTerm1Convertible.allUpfront"]),
    "convertible-3y": ("yrTerm3Convertible.allUpfront", TERMS["yrTerm3Convertible.allUpfront"]),
    "compute-sp-1y": ("yrTerm1Savings.allUpfront", TERMS["yrTerm1Savings.allUpfront"]),
    "compute-sp-3y": ("yrTerm3Savings.allUpfront", TERMS["yrTerm3Savings.allUpfront"]),
    "ec2-sp-1y": ("yrTerm1InstanceSavings.allUpfront", TERMS["yrTerm1InstanceSavings.allUpfront"]),
    "ec2-sp-3y": ("yrTerm3InstanceSavings.allUpfront", TERMS["yrTerm3InstanceSavings.allUpfront"]),
}

# Operating-system names as used on instances.vantage.sh.
PLATFORM_ALIASES: dict[str, str] = {
    "linux": "linux",
    "windows": "mswin",
    "mswin": "mswin",
    "win": "mswin",
    "rhel": "rhel",
    "redhat": "rhel",
    "sles": "sles",
    "suse": "sles",
    "ubuntu": "ubuntu",
    "macos": "macos",
    "dedicated": "dedicated",
}


# --------------------------------------------------------------------------- #
# Input/loading helpers
# --------------------------------------------------------------------------- #

def load_json(path: Path) -> dict[str, Any]:
    with path.open(encoding="utf-8") as file:
        return json.load(file)


def load_pricing(path: Path = DEFAULT_PRICING_FILE) -> dict[str, Any]:
    return load_json(path)


def load_cache(path: Path = DEFAULT_CACHE_FILE) -> dict[str, Any]:
    """Load the Vantage cache, transparently handling .gz files."""
    with path.open("rb") as file:
        raw = file.read()
    if raw[:2] == b"\x1f\x8b":  # gzip magic bytes
        cache = json.loads(gzip.decompress(raw))
    else:
        cache = json.loads(raw.decode("utf-8"))
    if "instances" not in cache:
        raise ValueError(
            f"{path} is not a valid Vantage cache; regenerate it with "
            "`python fetch_vantage_data.py`"
        )
    return cache


def resolve_cache(cache_path: Path, fetch: bool) -> dict[str, Any] | None:
    """Return the cache, optionally fetching it first (or with a clear error)."""
    if fetch:
        print("Fetching current pricing from instances.vantage.sh...")
        import fetch_vantage_data
        if fetch_vantage_data.fetch(cache_path) != 0:
            raise SystemExit(1)
        print("Cache updated.\n")
    if not cache_path.exists():
        print("error: no pricing cache found at", cache_path)
        print("Run `python fetch_vantage_data.py` once to download it, ")
        print("or pass --fetch to download automatically.", file=sys.stderr)
        raise SystemExit(1)
    return load_cache(cache_path)


# --------------------------------------------------------------------------- #
# Rate lookup
# --------------------------------------------------------------------------- #

def normalize_platform(platform: str) -> str:
    key = str(platform).strip().lower()
    return PLATFORM_ALIASES.get(key, key)


def normalize_option(option: str) -> tuple[str, str]:
    key = str(option).strip().lower()
    if key in PURCHASE_ALIASES:
        return PURCHASE_ALIASES[key]
    for term in TERMS:
        if term.lower() == key:
            return term, TERMS[term]
    raise ValueError(
        f"Unknown purchase option {option!r}. Use 'ondemand', 'spot', a short "
        f"alias such as 'reserved-1y'/'convertible-3y'/'compute-sp-3y', or a "
        f"full reserved-term key such as 'yrTerm3Standard.allUpfront'."
    )


def instance_specs(cache: dict[str, Any], instance_type: str) -> dict[str, Any]:
    instances = cache["instances"]
    if instance_type not in instances:
        raise ValueError(
            f"Unknown EC2 instance type: {instance_type}. "
            "Run `python cost_calculator.py --list-instances <query>` to explore."
        )
    return instances[instance_type]


def get_instance_rates(cache: dict[str, Any], instance_type: str,
                       region: str, platform: str = "linux") -> dict[str, Any]:
    """Return the rate table for one instance/region/OS from the cache."""
    entry = instance_specs(cache, instance_type)
    by_region = entry.get("pricing", {})
    if region not in by_region:
        raise ValueError(
            f"{instance_type} has no pricing data for region {region!r}. "
            f"Available regions: {', '.join(sorted(by_region)) or 'none'}."
        )
    normalized = normalize_platform(platform)
    rates = by_region[region].get(normalized)
    if not rates:
        available = ", ".join(sorted(by_region[region])) or "none"
        raise ValueError(
            f"{instance_type} in {region} has no {normalized!r} pricing "
            f"(available OS options: {available})."
        )
    return rates


def hourly_rate(rates: dict[str, Any], option: str) -> tuple[float, str]:
    """Return (effective $/hour, label) for a purchase option."""
    canonical, label = normalize_option(option)
    if canonical == "ondemand":
        if "ondemand" in rates:
            return float(rates["ondemand"]), label
        raise ValueError("No on-demand price available for this instance/region/OS.")
    if canonical == "spot":
        if "spot_avg" in rates:
            return float(rates["spot_avg"]), label
        raise ValueError("No spot price is published for this instance/region/OS.")
    reserved = (rates.get("reserved") or {}).get(canonical)
    if reserved is not None:
        return float(reserved), label
    available = ", ".join(rates.get("reserved", {})) or "none"
    raise ValueError(
        f"Purchase option {canonical!r} is not available for this "
        f"instance/region/OS (available reserved terms: {available})."
    )


# --------------------------------------------------------------------------- #
# Cost estimation
# --------------------------------------------------------------------------- #

def _validate_nonnegative(name: str, value: float) -> None:
    if value < 0:
        raise ValueError(f"{name} cannot be negative.")


def _positive_int(value: Any, name: str) -> int:
    try:
        number = int(value)
    except (TypeError, ValueError):
        raise ValueError(f"{name} must be an integer.") from None
    if number < 1:
        raise ValueError(f"{name} must be at least 1.")
    return number


def parse_workloads(config: dict[str, Any]) -> list[dict[str, Any]]:
    """Normalize the workload list (or a legacy single-instance config)."""
    if "workloads" in config:
        raw = config["workloads"]
        if not isinstance(raw, list):
            raise ValueError("'workloads' must be a list of workload objects.")
        workloads: list[dict[str, Any]] = []
        for index, workload in enumerate(raw):
            if not isinstance(workload, dict):
                raise ValueError(f"workloads[{index}] must be an object.")
            instance_type = workload.get("instance_type")
            if not instance_type:
                raise ValueError(f"workloads[{index}] is missing 'instance_type'.")
            try:
                count = int(workload.get("count", 1))
            except (TypeError, ValueError):
                raise ValueError(
                    f"workloads[{index}] 'count' must be an integer.") from None
            if count < 1:
                raise ValueError(f"workloads[{index}] 'count' must be >= 1.")
            workloads.append({
                "name": str(workload.get("name") or f"workload-{index + 1}"),
                "instance_type": instance_type,
                "count": count,
                "platform": workload.get("operating_system")
                            or workload.get("os", "linux"),
                "purchase_option": workload.get("purchase_option") or "ondemand",
            })
        return workloads

    if "ec2_instance_type" in config:
        return [{
            "name": "ec2",
            "instance_type": config["ec2_instance_type"],
            "count": 1,
            "platform": config.get("operating_system", "linux"),
            "purchase_option": config.get("purchase_option", "ondemand"),
        }]

    # Configs that consist only of storage, load balancers, Lambda, or data
    # transfer are valid too (no EC2 compute at all).
    return []


def ebs_volume_cost(pricing: dict[str, Any],
                    volume: dict[str, Any]) -> tuple[float, str]:
    """Monthly cost for one EBS volume from configurable pricing rates."""
    volume_type = str(volume.get("type") or "gp3")
    spec = (pricing.get("ebs_volume_types") or {}).get(volume_type)
    if not spec:
        known = ", ".join(sorted(pricing.get("ebs_volume_types", {}))) or "none"
        raise ValueError(f"Unknown EBS volume type {volume_type!r} (known: {known}).")
    gb = float(volume.get("gb", 0))
    _validate_nonnegative("EBS volume size", gb)
    cost = gb * float(spec.get("gb_month", 0))
    iops = float(volume.get("iops") or 0)
    _validate_nonnegative("EBS IOPS", iops)
    cost += max(0.0, iops - float(spec.get("free_iops", 0))) * float(
        spec.get("iops_month", 0))
    mbps = float(volume.get("throughput_mbps") or 0)
    _validate_nonnegative("EBS throughput", mbps)
    cost += max(0.0, mbps - float(spec.get("free_throughput_mbps", 0))) * float(
        spec.get("throughput_mbps_month", 0))
    return cost, volume_type


def estimate_costs(config: dict[str, Any], cache: dict[str, Any],
                   pricing: dict[str, Any]) -> dict[str, Any]:
    """Comprehensive estimate: EC2 workloads + EBS + S3 + data transfer."""
    region = config.get("region") or pricing.get("region") or "us-east-1"
    hours = float(config.get("hours_per_month", DEFAULT_MONTHLY_HOURS))
    if hours < 0 or hours > 744:
        raise ValueError("hours_per_month must be between 0 and 744.")
    budget = float(config.get("monthly_budget", 0))

    items: list[dict[str, Any]] = []
    groups: list[dict[str, Any]] = []

    for workload in parse_workloads(config):
        rates = get_instance_rates(
            cache, workload["instance_type"], region, workload["platform"])
        rate, option_label = hourly_rate(rates, workload["purchase_option"])
        monthly = rate * workload["count"] * hours
        details = (
            f"{workload['instance_type']} x {workload['count']} "
            f"({normalize_platform(workload['platform'])}, {option_label})"
        )
        groups.append({
            "name": workload["name"],
            "instance_type": workload["instance_type"],
            "count": workload["count"],
            "operating_system": normalize_platform(workload["platform"]),
            "purchase_option": workload["purchase_option"],
            "purchase_option_label": option_label,
            "rate_per_hour": round(rate, 6),
            "monthly_cost": monthly,
        })
        items.append({
            "service": "Amazon EC2",
            "details": details,
            "monthly_cost": monthly,
        })

    # EBS
    volumes = config.get("ebs_volumes", [])
    if volumes:
        if not isinstance(volumes, list):
            raise ValueError("'ebs_volumes' must be a list.")
        for index, volume in enumerate(volumes):
            cost, volume_type = ebs_volume_cost(pricing, volume)
            gb = volume.get("gb", 0)
            suffix = ""
            if volume.get("iops"):
                suffix += f" @ {volume['iops']} IOPS"
            if volume.get("throughput_mbps"):
                suffix += f" @ {volume['throughput_mbps']} MB/s"
            items.append({
                "service": "Amazon EBS",
                "details": f"{volume_type} {gb} GB{suffix}"
                           or f"{volume_type} volume",
                "monthly_cost": cost,
            })
    elif "ebs_gb" in config:
        ebs_gb = float(config.get("ebs_gb", 0))
        _validate_nonnegative("ebs_gb", ebs_gb)
        items.append({
            "service": "Amazon EBS",
            "details": f"{ebs_gb:g} GB-month",
            "monthly_cost": float(pricing.get("ebs_gb_month", 0)) * ebs_gb,
        })

    # S3
    s3_gb = float(config.get("s3_gb", 0))
    _validate_nonnegative("s3_gb", s3_gb)
    if s3_gb:
        items.append({
            "service": "Amazon S3",
            "details": f"{s3_gb:g} GB-month standard storage",
            "monthly_cost": float(pricing.get("s3_gb_month", 0)) * s3_gb,
        })

    # Data transfer out
    transfer_gb = float(config.get("data_transfer_out_gb", 0))
    _validate_nonnegative("data_transfer_out_gb", transfer_gb)
    if transfer_gb:
        items.append({
            "service": "Data Transfer",
            "details": f"{transfer_gb:g} GB out",
            "monthly_cost": float(
                pricing.get("data_transfer_out_gb", 0.09)) * transfer_gb,
        })

    # Load balancers (ALB / NLB, hourly + optional LCUs)
    load_balancers = config.get("load_balancers", [])
    if load_balancers:
        if not isinstance(load_balancers, list):
            raise ValueError("'load_balancers' must be a list.")
        lb_rates = pricing.get("load_balancer", {})
        for index, lb in enumerate(load_balancers):
            if not isinstance(lb, dict):
                raise ValueError(f"load_balancers[{index}] must be an object.")
            lb_type = str(lb.get("type") or "alb").strip().lower()
            if lb_type not in ("alb", "nlb"):
                raise ValueError(
                    f"Unknown load balancer type {lb_type!r}; use 'alb' or 'nlb'.")
            count = _positive_int(lb.get("count", 1), "load balancer count")
            lcus = float(lb.get("lcus") or 0)
            _validate_nonnegative("load balancer LCUs", lcus)
            hourly = float(lb_rates.get(
                "alb_hourly" if lb_type == "alb" else "nlb_hourly", 0.0225))
            lcu_hourly = float(lb_rates.get("lcu_hourly", 0.006))
            monthly = count * hourly * hours + lcus * lcu_hourly * hours
            details = f"{lb_type.upper()} x {count}"
            if lcus:
                details += f" @ {lcus:g} LCUs"
            items.append({
                "service": "Load Balancer",
                "details": details,
                "monthly_cost": monthly,
            })

    # Lambda functions (requests + compute GB-seconds)
    lambda_functions = config.get("lambda_functions", [])
    if lambda_functions:
        if not isinstance(lambda_functions, list):
            raise ValueError("'lambda_functions' must be a list.")
        lambda_rates = pricing.get("lambda", {})
        per_million = float(lambda_rates.get("per_million_requests", 0.20))
        gb_second = float(lambda_rates.get("gb_second", 0.0000166667))
        for index, fn in enumerate(lambda_functions):
            if not isinstance(fn, dict):
                raise ValueError(f"lambda_functions[{index}] must be an object.")
            requests = float(fn.get("requests_per_month", 0))
            _validate_nonnegative("lambda requests_per_month", requests)
            memory_gb = float(fn.get("memory_gb", 1))
            duration_s = float(fn.get("avg_duration_s", 0.2))
            if memory_gb < 0 or duration_s < 0:
                raise ValueError("Lambda memory and duration cannot be negative.")
            request_cost = requests / 1e6 * per_million
            compute_cost = requests * memory_gb * duration_s * gb_second
            details = (
                f"{fn.get('name') or f'function-{index+1}'} · "
                f"{requests/1e6:g}M req, {memory_gb:g} GB × {duration_s:g}s")
            items.append({
                "service": "AWS Lambda",
                "details": details,
                "monthly_cost": request_cost + compute_cost,
            })

    total = sum(item["monthly_cost"] for item in items)
    return {
        "project_name": config.get("project_name", "My AWS Project"),
        "region": region,
        "hours_per_month": hours,
        "monthly_budget": budget,
        "ec2_groups": groups,
        "items": items,
        "monthly_total": total,
        "annual_estimate": total * 12,
        "budget_status": (
            "OVER BUDGET" if budget > 0 and total > budget else
            "WITHIN BUDGET" if budget > 0 else "NO BUDGET SET"
        ),
    }


def estimate_cost(config: dict[str, Any], pricing: dict[str, Any]) -> dict[str, Any]:
    """Legacy simple estimate (EC2 + flat EBS + S3) kept for compatibility."""
    region = config.get("region", pricing.get("region", "us-east-1"))
    hours = float(config.get("hours_per_month", 730))
    if hours < 0 or hours > 744:
        raise ValueError("hours_per_month must be between 0 and 744.")

    ec2_type = config["ec2_instance_type"]
    if ec2_type not in pricing["ec2_hourly"]:
        raise ValueError(f"Unknown EC2 instance type: {ec2_type}")

    ebs_gb = float(config.get("ebs_gb", 0))
    s3_gb = float(config.get("s3_gb", 0))
    if ebs_gb < 0 or s3_gb < 0:
        raise ValueError("Storage sizes cannot be negative.")

    items = [
        {
            "service": "Amazon EC2",
            "details": f"{ec2_type} x {hours:g} hours",
            "monthly_cost": pricing["ec2_hourly"][ec2_type] * hours,
        },
        {
            "service": "Amazon EBS",
            "details": f"{ebs_gb:g} GB-month",
            "monthly_cost": pricing["ebs_gb_month"],
        },
    ]
    items[1]["monthly_cost"] *= ebs_gb
    items.append({
        "service": "Amazon S3",
        "details": f"{s3_gb:g} GB-month",
        "monthly_cost": pricing["s3_gb_month"] * s3_gb,
    })

    total = sum(item["monthly_cost"] for item in items)
    budget = float(config.get("monthly_budget", 0))
    return {
        "project_name": config.get("project_name", "My AWS Project"),
        "region": region,
        "monthly_budget": budget,
        "items": items,
        "monthly_total": total,
        "annual_estimate": total * 12,
        "budget_status": (
            "OVER BUDGET" if budget > 0 and total > budget else
            "WITHIN BUDGET" if budget > 0 else "NO BUDGET SET"
        ),
    }


# --------------------------------------------------------------------------- #
# Output
# --------------------------------------------------------------------------- #

def write_csv(result: dict[str, Any], output_path: Path) -> None:
    with output_path.open("w", newline="", encoding="utf-8") as file:
        writer = csv.DictWriter(file, fieldnames=["service", "details", "monthly_cost"])
        writer.writeheader()
        for item in result["items"]:
            writer.writerow({
                **item,
                "monthly_cost": f'{item["monthly_cost"]:.2f}',
            })
        writer.writerow({
            "service": "TOTAL",
            "details": "Estimated monthly total",
            "monthly_cost": f'{result["monthly_total"]:.2f}',
        })


def fmt_price(value: float | None) -> str:
    if value is None:
        return "—"
    if value >= 100:
        return f"${value:,.2f}"
    if value >= 1:
        return f"${value:.2f}"
    return f"${value:.4f}"


def _truncate(text: str, width: int) -> str:
    return text if len(text) <= width else text[: width - 1] + "…"


def show_instances(cache: dict[str, Any], query: str,
                   region: str, platform: str) -> None:
    query = query.strip().lower()
    matches: list[dict[str, Any]] = []
    for instance_type, entry in cache["instances"].items():
        specs = entry.get("specs", {})
        pretty = str(specs.get("pretty_name", ""))
        if query in instance_type.lower() or query in pretty.lower():
            matches.append((instance_type, entry))

    headers = [
        "Instance", "Family", "vCPU", "Mem(GiB)", "Storage",
        "Network", "On-Demand $/hr", "Spot avg $/hr", "Std1y $/hr", "Std3y $/hr",
    ]
    widths = [15, 18, 5, 9, 20, 16, 14, 14, 14, 14]

    rows: list[list[str]] = []
    for instance_type, entry in sorted(matches, key=lambda pair: pair[0]):
        specs = entry.get("specs", {})
        rates = entry.get("pricing", {}).get(region)
        platform_rates = (rates or {}).get(normalize_platform(platform)) if rates else None
        od = spot = std1 = std3 = None
        if platform_rates:
            od = platform_rates.get("ondemand")
            spot = platform_rates.get("spot_avg")
            reserved = platform_rates.get("reserved", {})
            std1 = reserved.get("yrTerm1Standard.allUpfront")
            std3 = reserved.get("yrTerm3Standard.allUpfront")
        rows.append([
            _truncate(instance_type, widths[0]),
            _truncate(str(specs.get("family", "")), widths[1]),
            str(specs.get("vCPU", "")),
            str(specs.get("memory", "")),
            _truncate(str(specs.get("storage", "")), widths[4]),
            _truncate(str(specs.get("network_performance", "")), widths[5]),
            fmt_price(od),
            fmt_price(spot),
            fmt_price(std1),
            fmt_price(std3),
        ])

    rows.sort(key=lambda row: (float("inf") if row[6] == "—"
                               else float(row[6].replace("$", "").replace(",", ""))))

    print(f"Instance types matching {query!r} "
          f"(prices: {region}, {normalize_platform(platform)}):")
    print((" " * 2).join(_truncate(header, width).rjust(width)
                         for header, width in zip(headers, widths)).strip())
    for row in rows:
        print((" " * 2).join(cell.rjust(width) for cell, width in zip(row, widths)).strip())
    print(f"\n{len(rows)} instance type(s) matched.")


def show_regions(cache: dict[str, Any]) -> None:
    from collections import Counter
    counts: Counter[str] = Counter()
    for entry in cache["instances"].values():
        for region in entry.get("pricing", {}):
            counts[region] += 1
    print(f"Regions in cache ({len(counts)}):")
    for region, count in sorted(counts.items(), key=lambda pair: (-pair[1], pair[0])):
        print(f"  {region:<24} {count:>5} instance types")


def print_estimate(result: dict[str, Any], cache: dict[str, Any] | None) -> None:
    print(f'\nAWS COST ESTIMATE: {result["project_name"]}')
    print(f'Region: {result["region"]}')
    if "hours_per_month" in result:
        print(f'Hours/month: {result["hours_per_month"]:g}')
    if cache is not None:
        fetched = cache.get("fetched_at", "?")
        print(f'EC2 pricing source: instances.vantage.sh (fetched {fetched})')
    print("-" * 78)
    for item in result["items"]:
        print(f'{item["service"]:<16} {item["details"]:<45} ${item["monthly_cost"]:>10.2f}')
    print("-" * 78)
    print(f'Estimated monthly total:  ${result["monthly_total"]:.2f}')
    print(f'Estimated annual total:   ${result["annual_estimate"]:.2f}')
    if result["monthly_budget"] > 0:
        print(f'Monthly budget:           ${result["monthly_budget"]:.2f}')
    print(f'Budget status: {result["budget_status"]}')
    print("\nNote: EC2 uses instances.vantage.sh rates; EBS/S3/data-transfer use the")
    print("sample rates in pricing.json. This is an estimate, not an official bill.")


# --------------------------------------------------------------------------- #
# CLI
# --------------------------------------------------------------------------- #

def main() -> None:
    parser = argparse.ArgumentParser(
        description="Estimate monthly AWS costs using instances.vantage.sh data.")
    parser.add_argument("--config", default=str(BASE_DIR / "example_config.json"),
                        help="Path to workload configuration JSON")
    parser.add_argument("--pricing", default=str(DEFAULT_PRICING_FILE),
                        help="Path to EBS/S3/data-transfer rates JSON")
    parser.add_argument("--csv", default="cost_report.csv",
                        help="CSV output path (default: cost_report.csv)")
    parser.add_argument("--cache", default=str(DEFAULT_CACHE_FILE),
                        help="Path to the Vantage pricing cache")
    parser.add_argument("--fetch", action="store_true",
                        help="Download/refresh the pricing cache before estimating")
    parser.add_argument("--list-instances", metavar="QUERY",
                        help="Search instance types and show prices, then exit")
    parser.add_argument("--region", default=None,
                        help="Region for --list-instances/--regions (default: us-east-1)")
    parser.add_argument("--platform", default="linux",
                        help="OS/platform for --list-instances (default: linux)")
    parser.add_argument("--regions", action="store_true",
                        help="List regions available in the cache, then exit")
    parser.add_argument("--interactive", "-i", action="store_true",
                        help="Start the conversational architecture session")
    args = parser.parse_args()

    cache_path = Path(args.cache)
    cache = resolve_cache(cache_path, fetch=args.fetch)

    if args.interactive:
        import architect
        import sys
        pricing = load_pricing(Path(args.pricing))
        raise SystemExit(architect.run_session(cache, pricing))

    if args.regions:
        show_regions(cache)
        return

    if args.list_instances is not None:
        show_instances(cache, args.list_instances,
                       region=args.region or "us-east-1", platform=args.platform)
        return

    with Path(args.config).open(encoding="utf-8") as file:
        config = json.load(file)
    pricing = load_pricing(Path(args.pricing))

    estimator_keys = (
        "workloads", "ec2_instance_type", "ebs_volumes", "s3_gb",
        "load_balancers", "lambda_functions", "data_transfer_out_gb")
    if any(key in config for key in estimator_keys):
        result = estimate_costs(config, cache, pricing)
    else:
        raise ValueError(
            "Config looks empty — add 'workloads', 'ebs_volumes', "
            "'load_balancers', etc. See example_config.json for the format.")

    print_estimate(result, cache)
    write_csv(result, Path(args.csv))
    print(f'CSV report saved to: {args.csv}')


if __name__ == "__main__":
    main()
