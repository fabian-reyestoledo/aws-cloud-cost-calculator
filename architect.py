"""A conversational architecture session for the AWS cost calculator.

Describe your planned architecture in plain English and this tool turns it
into a workload config, asks for whatever is missing, and finishes with a
cost summary. Examples of what you can type:

    "3 t3.small web servers and 1 r6g.large database in us-west-2"
    "2 m5.xlarge on spot for analytics"
    "add a windows m5.large, 200 GB of gp3 storage, budget 500"
    "estimate" / "done" / "summarize"   -> finish and get the numbers
    "help"                              -> show tips
    "quit" / "exit"                     -> leave without estimating

Reused the same cache and engine as cost_calculator.py, so the dialogue is
driven by the exact same live instances.vantage.sh pricing.
"""
from __future__ import annotations

import argparse
import re
import sys
from pathlib import Path
from typing import Any

from cost_calculator import (
    DEFAULT_CACHE_FILE,
    DEFAULT_PRICING_FILE,
    estimate_costs,
    fmt_price,
    get_instance_rates,
    hourly_rate,
    load_cache,
    load_pricing,
)

DONE_WORDS = {"estimate", "done", "summarize", "finally", "finish", "that's it"}
QUIT_WORDS = {"quit", "exit"}
HELP_WORDS = {"help", "?"}

# Region nicknames that map onto Vantage region codes.
REGION_ALIASES = {
    "virginia": "us-east-1",
    "north virginia": "us-east-1",
    "n. virginia": "us-east-1",
    "ohio": "us-east-2",
    "oregon": "us-west-2",
    "california": "us-west-1",
    "n california": "us-west-1",
    "ireland": "eu-west-1",
    "london": "eu-west-2",
    "paris": "eu-west-3",
    "frankfurt": "eu-central-1",
    "stockholm": "eu-north-1",
    "bahrain": "me-south-1",
    "mumbai": "ap-south-1",
    "singapore": "ap-southeast-1",
    "sydney": "ap-southeast-2",
    "tokyo": "ap-northeast-1",
    "seoul": "ap-northeast-2",
    "osaka": "ap-northeast-3",
    "sao paulo": "sa-east-1",
    "canada": "ca-central-1",
    "central": "eu-central-1",
}

OS_WORDS = {
    "windows": "mswin",
    "win": "mswin",
    "linux": "linux",
    "rhel": "rhel",
    "red hat": "rhel",
    "redhat": "rhel",
    "suse": "sles",
    "sles": "sles",
    "ubuntu": "ubuntu",
}

PURCHASE_WORDS = [
    (re.compile(r"\bspot\b", re.I), "spot"),
    (re.compile(r"\bon[- ]?demand\b", re.I), "ondemand"),
    (re.compile(r"\breserved\b", re.I), "reserved-1y"),
    (re.compile(r"\bconvertible\b", re.I), "convertible-1y"),
    (re.compile(r"\bsavings\s+plans?\b", re.I), "compute-sp-1y"),
]

STORAGE_TYPES = {"gp3", "gp2", "io1", "io2", "st1", "sc1"}
STOP_TOKENS = {
    "add", "and", "the", "for", "with", "of", "in", "is", "a", "an", "to",
    "on", "server", "servers", "instance", "instances", "web", "db",
    "database", "app", "application", "cache", "worker", "workers", "job",
    "jobs", "api", "backend", "frontend", "cluster", "node", "nodes", "let's",
}


def build_index(cache: dict[str, Any]) -> dict[str, Any]:
    """Pre-compile regexes / lookups over the cache for fast parsing."""
    types = sorted(cache["instances"], key=len, reverse=True)
    # Match full names exactly OR with loose spacing, so "t3.micro",
    # "t3 micro", and "t3micro" all resolve to t3.micro.
    parts = []
    for t in types:
        family, dot, size = t.partition(".")
        if dot:
            parts.append(re.escape(family) + r"[\s.]*" + re.escape(size))
        else:
            parts.append(re.escape(t))
    type_regex = re.compile(r"\b(" + "|".join(parts) + r")\b", re.IGNORECASE)
    normalized = {re.sub(r"[\s.]", "", t).lower(): t for t in types}
    regions = sorted(
        {r for entry in cache["instances"].values()
         for r in entry.get("pricing", {})},
        key=len, reverse=True)
    region_regex = re.compile(
        r"\b(" + "|".join(re.escape(r) for r in regions) + r")\b", re.IGNORECASE)
    # Prefix lookup for fuzzy family mentions such as "t3" or "r6g".
    family: dict[str, list[str]] = {}
    for t in types:
        match = re.match(r"^([a-z]{1,4}\d+[a-z]*)\b", t, re.I)
        if match:
            family.setdefault(match.group(1).lower(), []).append(t)
    for value in family.values():
        value.sort()
    return {
        "types": types,
        "type_regex": type_regex,
        "normalized": normalized,
        "region_regex": region_regex,
        "family": family,
    }


def find_region(text: str, index: dict[str, Any]) -> str | None:
    match = index["region_regex"].search(text)
    if match:
        return match.group(1).lower()
    lowered = text.lower()
    for alias, region in REGION_ALIASES.items():
        if alias in lowered:
            return region
    return None


def find_budget(text: str) -> float | None:
    match = re.search(r"(?:\$\s?|\bbudget\s+(?:of\s+)?)(\d+(?:\.\d+)?)", text, re.I)
    if not match:
        return None
    amount = float(match.group(1))
    return amount if amount >= 1 else None


def find_os(text: str) -> str | None:
    lowered = text.lower()
    for word, platform in OS_WORDS.items():
        if re.search(rf"\b{re.escape(word)}(?:\s|$)", lowered):
            return platform
    return None


def find_purchase(text: str) -> str | None:
    for pattern, alias in PURCHASE_WORDS:
        if pattern.search(text):
            return alias
    return None


def _count_before(text: str, start: int) -> int:
    """Read the count right before a matched instance type."""
    before = text[max(0, start - 10):start]
    match = re.search(r"(\d+)\s*x?\s*$", before, re.I)
    return int(match.group(1)) if match else 1


def extract_workloads(text: str, index: dict[str, Any],
                      os_default: str = "linux",
                      purchase_default: str = "ondemand") -> list[dict[str, Any]]:
    """Find instance types in free text and normalize names like 't3 small'."""
    found: dict[str, dict[str, Any]] = {}
    for match in index["type_regex"].finditer(text):
        key = re.sub(r"[\s.]", "", match.group(0)).lower()
        instance_type = index["normalized"].get(key)
        if instance_type is None:
            continue
        count = _count_before(text, match.start())
        if instance_type in found:
            found[instance_type]["count"] += count
        else:
            found[instance_type] = {
                "instance_type": instance_type,
                "count": count,
                "operating_system": os_default,
                "purchase_option": purchase_default,
            }
    return list(found.values())


def extract_storage(text: str, index: dict[str, Any]) -> tuple[list[dict[str, Any]], float, float]:
    """Parse EBS volume, S3, and data-transfer amounts from free text."""
    volumes: list[dict[str, Any]] = []
    s3_gb = 0.0
    transfer_gb = 0.0
    multiple = float(index.get("GB_PER_TB", 1024))
    # The tail runs up to 10 characters but stops at the start of the next
    # amount (e.g. "50 GB"), so "200 GB of gp3 and 50 GB s3" stays two items.
    tail = r"(?:(?!\d+(?:\.\d+)?\s*(?:tb|gib|gb)\b)[^.\n]){0,10}"
    pattern = re.compile(
        r"(?P<amt>\d+(?:\.\d+)?)\s*(?P<unit>tb|gib|gb)\b"
        r"(?:\s+of\s+)?(?P<tail>" + tail + r")", re.I)
    for match in pattern.finditer(text):
        gb = float(match.group("amt")) * (
            multiple if match.group("unit").lower() == "tb" else 1.0)
        tail = match.group("tail").lower()
        if re.search(r"\bs3\b", tail):
            s3_gb += gb
        elif re.search(r"\b(transfer|egress|out)\b", tail):
            transfer_gb += gb
        else:
            volume_type = next(
                (t for t in STORAGE_TYPES if re.search(rf"\b{t}\b", tail)), "gp3")
            volumes.append({"type": volume_type, "gb": round(gb, 2)})
    return volumes, round(s3_gb, 2), round(transfer_gb, 2)


def extract_iops(text: str) -> int | None:
    match = re.search(r"(\d+)\s*iops?\b", text, re.I)
    return int(match.group(1)) if match else None


def suggest_families(text: str, index: dict[str, Any]) -> list[tuple[str, list[str]]]:
    """Return fuzzy 't3'/'m5'-style mentions and matching instance families."""
    known_types = set(t.lower() for t in index["types"])
    suggestions: dict[str, list[str]] = {}
    for token in re.findall(r"[a-z]{1,4}\d[a-z]?\d*", text.lower()):
        if token in known_types or token in STOP_TOKENS:
            continue
        matches = index["family"].get(token, [])[:6]
        if matches:
            suggestions.setdefault(token, []).extend(matches)
    return sorted((token, cands) for token, cands in suggestions.items()
                  if token not in STOP_TOKENS)


def confirmation_mini_estimate(config: dict[str, Any], state: dict[str, Any],
                               cache: dict[str, Any] | None) -> float | None:
    """One-line monthly estimate for an EC2 workload, for the live recap."""
    if cache is None:
        return None
    try:
        rates = get_instance_rates(
            cache, config["instance_type"], state["region"], config["operating_system"])
        rate, _ = hourly_rate(rates, config["purchase_option"])
    except ValueError:
        return None
    return config["count"] * state["hours_per_month"] * rate


def extract_extras(text: str) -> dict[str, Any]:
    """Pick load balancers and Lambda functions out of free text."""
    result: dict[str, Any] = {"load_balancers": [], "lambda_functions": []}
    lb_pattern = re.compile(
        r"(?:\b(\d+)\s*)?\b(?:application\s+)?(?:load\s+)?balancers?\b"
        r"|\b(?:application\s+)?lbs?\b\s*|\balbs?\b", re.I)
    for match in lb_pattern.finditer(text):
        count = int(match.group(1)) if match.group(1) else 1
        result["load_balancers"].append({"type": "alb", "count": count, "lcus": 0})
    if re.search(r"\blambdas?\b|\bfunctions?\b", text, re.I):
        count_match = re.search(r"(\d+)\s*lambda", text, re.I)
        count = int(count_match.group(1)) if count_match else 1
        requests = parse_requests(text) or 1_000_000
        for _ in range(count):
            result["lambda_functions"].append({
                "name": f"lambda-{len(result['lambda_functions']) + 1}",
                "requests_per_month": requests // count,
                "memory_gb": 1,
                "avg_duration_s": 0.2,
            })
    return result


def parse_requests(text: str) -> int | None:
    """Parse '2m requests', '1.5 million', '500k', '25000'."""
    match = (
        # number + unit (optionally followed by 'requests')
        re.search(r"(\d+(?:\.\d+)?)\s*(k|thousand|m|million)\b", text, re.I)
        # number + explicit 'requests' word
        or re.search(r"(\d+(?:\.\d+)?)\s+requests?\b", text, re.I)
        # standalone large number
        or re.search(r"\b(\d{4,})\b", text)
    )
    if not match:
        return None
    value = float(match.group(1))
    unit = (match.group(2) if match.lastindex and match.lastindex >= 2
            else "") or ""
    unit = unit.lower()
    if unit in ("k", "thousand"):
        value *= 1_000
    elif unit in ("m", "million"):
        value *= 1_000_000
    return int(value)


def parse_yes_no(text: str, default: bool | None = None) -> bool | None:
    lowered = text.strip().lower()
    if lowered in {"y", "yes", "yeah", "yep", "sure", "ok", "1", "true"}:
        return True
    if lowered in {"n", "no", "nope", "nah", "skip", "none", "0", "false"}:
        return False
    return default


def parse_count(text: str) -> int | None:
    match = re.match(r"\s*(\d{1,6})\b", text)
    return int(match.group(1)) if match else None


def parse_float(text: str) -> float | None:
    match = re.match(r"\s*(\d+(?:\.\d+)?)", text)
    return float(match.group(1)) if match else None


def parse_purchase(text: str) -> str | None:
    """Resolve purchase-option answers (spot / reserved 3y / savings plan...)."""
    for pattern, alias in PURCHASE_WORDS:
        if pattern.search(text):
            return alias
    lowered = text.lower()
    year = re.search(r"\b([13])\s*[- ]?year\b", lowered)
    if year and re.search(r"reserved|convertible", lowered):
        return year.group(1) == "1" and "yrTerm1Standard.allUpfront" \
            or "yrTerm3Standard.allUpfront"
    if re.search(r"\breserved\b", lowered):
        return "reserved-1y"
    if re.search(r"savings plan", lowered):
        return "compute-sp-3y" if re.search(r"3\s*year", lowered) \
            else "compute-sp-1y"
    return None


def parse_os(text: str) -> str | None:
    return find_os(text)


def apply_mentions(state: dict[str, Any], text: str,
                   index: dict[str, Any],
                   cache: dict[str, Any] | None = None,
                   add_workloads: bool = True) -> list[str]:
    """Fold one user message into the session state; return confirmation lines."""
    lines: list[str] = []

    region = find_region(text, index)
    if region:
        state["region"] = region
        state["region_explicit"] = True
        lines.append(f"  • Region: {region}")

    budget = find_budget(text)
    if budget is not None:
        state["budget"] = budget
        lines.append(f"  • Monthly budget: ${budget:,.0f}")

    os_name = find_os(text) or state.get("os_default", "linux")
    purchase = find_purchase(text) or state.get("purchase_default", "ondemand")

    if add_workloads:
        for workload in extract_workloads(text, index, os_name, purchase):
            estimate = confirmation_mini_estimate(workload, state, cache)
            line = (f"  + {workload['count']} x {workload['instance_type']} "
                    f"({workload['operating_system']}, {workload['purchase_option']})")
            if estimate is not None:
                line += f"  ≈ ${estimate:,.2f}/mo"
            lines.append(line)
            state["workloads"].append(workload)

    volumes, s3_gb, transfer_gb = extract_storage(text, index)
    for volume in volumes:
        lines.append(f"  + EBS {volume['type']} {volume['gb']:g} GB")
        state["ebs_volumes"].append(volume)
    iops = extract_iops(text)
    if iops is not None and volumes:
        lines[-1] += f" @ {iops} IOPS"
        state["ebs_volumes"][-1]["iops"] = iops
    if s3_gb:
        lines.append(f"  + S3 {s3_gb:g} GB standard")
        state["s3_gb"] += s3_gb
    if transfer_gb:
        lines.append(f"  + Data transfer {transfer_gb:g} GB out")
        state["data_transfer_out_gb"] += transfer_gb

    for lb in extract_extras(text)["load_balancers"]:
        state.setdefault("load_balancers", []).append(lb)
        lines.append(f"  + Load balancer ({lb['type'].upper()} x {lb['count']})")
    for fn in extract_extras(text)["lambda_functions"]:
        state.setdefault("lambda_functions", []).append(fn)
        lines.append(f"  + Lambda {fn['requests_per_month']/1e6:g}M req/mo")

    return lines


def build_config(state: dict[str, Any]) -> dict[str, Any]:
    return {
        "project_name": state.get("project_name", "Conversational Architecture"),
        "region": state["region"],
        "hours_per_month": state["hours_per_month"],
        "monthly_budget": float(state.get("budget") or 0),
        "workloads": state["workloads"],
        "ebs_volumes": state["ebs_volumes"],
        "s3_gb": state.get("s3_gb", 0.0),
        "load_balancers": state.get("load_balancers", []),
        "lambda_functions": state.get("lambda_functions", []),
        "data_transfer_out_gb": state.get("data_transfer_out_gb", 0.0),
    }


def summarize(result: dict[str, Any]) -> None:
    print("\n" + "=" * 66)
    print(f'ARCHITECTURE RECAP — {result["project_name"]}')
    print(f'Region: {result["region"]}  ·  Hours/month: {result["hours_per_month"]:g}'
          + (f'  ·  Budget: ${result["monthly_budget"]:,.2f}'
             if result["monthly_budget"] > 0 else ""))
    print("-" * 66)
    for item in result["items"]:
        print(f'  {item["service"]:<14} {item["details"]:<42} ${item["monthly_cost"]:>10,.2f}')
    print("-" * 66)
    print(f'  MONTHLY ESTIMATE: ${result["monthly_total"]:,.2f} '
          f'  ANNUAL: ${result["annual_estimate"]:,.2f}')
    print(f'  BUDGET STATUS: {result["budget_status"]}')
    print("=" * 66)


HELP_TEXT = """
Tip: answer the questions with defaults in [brackets] or type your own,
e.g. '3 t3.small', 'windows', 'spot', '200 GB gp3', 'oregon'.
You can also answer ahead — '2 m5.large in us-west-2 with 300 GB gp3'
works as an answer to any question.
Commands: "help", "quit".
""".strip()

NO_RESPONSE = {"none", "no", "n", "skip", "0", ""}


def ask(question: str) -> str:
    """Prompt the user; raises EOFError on end of input."""
    return input(f"  > {question} ").strip()


def _size_from_text(text: str) -> float | None:
    """Parse a plain size like '150 GB' or '2 TB' without the s3/ebs tags."""
    match = re.search(r"(\d+(?:\.\d+)?)\s*(tb|gb|gib)\b", text, re.I)
    if not match:
        return None
    value = float(match.group(1))
    return round(value * 1024 if match.group(2).lower() == "tb" else value, 2)


def run_session(cache: dict[str, Any], pricing: dict[str, Any]) -> int:
    index = build_index(cache)
    state: dict[str, Any] = {
        "region": "us-east-1",
        "region_explicit": False,
        "budget": None,
        "hours_per_month": 730.0,
        "os_default": "linux",
        "purchase_default": "ondemand",
        "workloads": [],
        "ebs_volumes": [],
        "s3_gb": 0.0,
        "load_balancers": [],
        "lambda_functions": [],
        "data_transfer_out_gb": 0.0,
    }

    print("\nAWS Architecture Cost Chat  🏗️")
    print("I'll ask about your architecture step by step. Type your answer,")
    print("or just press Enter to take the default in [brackets]. "
          "'quit' leaves at any time.")

    try:
        # ---------------- 1. Compute: instance groups ---------------------
        print("\n[1/8] COMPUTE — which EC2 instances are you running?")
        first_group = True
        while True:
            if first_group:
                prompt = ("What type of instance? e.g. t3.small, m6i.large, "
                          "r6g.xlarge (or 'none' to skip compute)")
                first_group = False
            else:
                prompt = "Add another instance group? (e.g. '2 t3.small', or 'no')"
            text = ask(prompt)
            lowered = text.lower()
            if lowered in QUIT_WORDS:
                return 0
            if lowered in NO_RESPONSE:
                break

            # Pick up region/storage/budget if the answer oversupplies info.
            for line in apply_mentions(state, text, index, cache,
                                       add_workloads=False):
                print(line)

            workloads = extract_workloads(text, index)
            if not workloads:
                hints = suggest_families(text, index)
                if hints:
                    for token, candidates in hints:
                        print(f'  Did you mean an instance from the "{token}" '
                              f'family? e.g. {", ".join(candidates)}')
                else:
                    print("  I didn't recognize that as an instance type. "
                          "Try the exact name, e.g. 't3.small'.")
                continue

            for workload in workloads:
                it = workload["instance_type"]
                count = workload["count"]
                answer = ask(f"How many {it}? [{count}]")
                count = parse_count(answer) or count

                default_os = workload["operating_system"] or "linux"
                answer = ask(f"Operating system? (linux / windows / ubuntu / "
                             f"rhel) [{default_os}]")
                os_name = parse_os(answer) or default_os

                default_purchase = workload["purchase_option"]
                answer = ask("Purchase option? (on-demand / spot / "
                             f"reserved 1y or 3y) [{default_purchase}]")
                purchase = parse_purchase(answer) or default_purchase

                group_number = len(state["workloads"]) + 1
                answer = ask(f"Name for this group? [group-{group_number}]")
                name = answer or f"group-{group_number}"

                group = {
                    "name": name,
                    "instance_type": it,
                    "count": count,
                    "operating_system": os_name,
                    "purchase_option": purchase,
                }
                state["workloads"].append(group)
                estimate = confirmation_mini_estimate(group, state, cache)
                line = (f"  ✓ {count} x {it} ({os_name}, {purchase})")
                if estimate is not None:
                    line += f"  ≈ ${estimate:,.2f}/mo"
                print(line)

        # ---------------- 2. Region ---------------------------------------
        print("\n[2/8] REGION")
        if not state["region_explicit"]:
            text = ask("Which region? e.g. us-east-1, 'oregon', 'frankfurt' "
                       "[us-east-1]")
            region = find_region(text, index)
            if region:
                state["region"] = region
                print(f"  ✓ Region: {region}")
            else:
                print("  Keeping us-east-1.")
        else:
            print(f"  ✓ Region already set: {state['region']}")

        # ---------------- 3. EBS storage ----------------------------------
        print("\n[3/8] STORAGE — EBS volumes")
        while True:
            text = ask("How much EBS storage? e.g. '200 GB gp3', '50 GB io1' "
                       "(or 'none') ")
            if text.lower() in NO_RESPONSE:
                break
            volumes, s3_gb, transfer_gb = extract_storage(text, index)
            if not volumes and not s3_gb and not transfer_gb:
                print("  I didn't spot a size — try '200 GB gp3' or 'none'.")
                continue
            for volume in volumes:
                state["ebs_volumes"].append(volume)
                detail = f"  ✓ EBS {volume['type']} {volume['gb']:g} GB"
                iops = extract_iops(text)
                if iops:
                    volume["iops"] = iops
                    detail += f" @ {iops} IOPS"
                print(detail)
            if s3_gb:
                state["s3_gb"] += s3_gb
                print(f"  ✓ S3 {s3_gb:g} GB")
            if transfer_gb:
                state["data_transfer_out_gb"] += transfer_gb
                print(f"  ✓ Data transfer {transfer_gb:g} GB")
            if not parse_yes_no(ask("More EBS volumes? (y/n) [n]"), False):
                break

        # ---------------- 4. S3 -------------------------------------------
        print("\n[4/8] STORAGE — S3 buckets")
        if not state["s3_gb"]:
            text = ask("Any S3 bucket storage? e.g. '100 GB' (or 'none')")
            if text.lower() not in NO_RESPONSE:
                _, s3_gb, _ = extract_storage(text, index)
                s3_gb = s3_gb or (_size_from_text(text) or 0)
                if s3_gb:
                    state["s3_gb"] += s3_gb
                    print(f"  ✓ S3 {s3_gb:g} GB")
                else:
                    print("  OK, no S3.")
        else:
            print(f"  ✓ S3 already noted: {state['s3_gb']:g} GB")

        # ---------------- 5. Load balancer --------------------------------
        print("\n[5/8] LOAD BALANCER")
        if not state["load_balancers"]:
            text = ask("Do you want a load balancer in front? (e.g. '1 ALB', "
                       "or 'no') [no]")
            lowered = text.lower()
            if lowered in NO_RESPONSE:
                print("  OK, no load balancer.")
            else:
                extras = extract_extras(text)
                if extras["load_balancers"]:
                    state["load_balancers"].extend(extras["load_balancers"])
                elif parse_yes_no(text, None) is True:
                    state["load_balancers"].append({
                        "type": "alb", "count": parse_count(text) or 1,
                        "lcus": 0})
                else:
                    print("  OK, no load balancer.")
                if state["load_balancers"]:
                    lcu_text = ask("Rough LCUs per hour? (capacity units, "
                                   "usually small) [0]")
                    state["load_balancers"][-1]["lcus"] = parse_count(lcu_text) or 0
                    lb = state["load_balancers"][-1]
                    print(f"  ✓ Load balancer: {lb['count']} x {lb['type'].upper()}")
        else:
            print(f"  ✓ Load balancer already noted.")

        # ---------------- 6. Lambda ---------------------------------------
        print("\n[6/8] SERVERLESS — Lambda functions")
        if not state["lambda_functions"]:
            text = ask("Do you want automated Lambda functions handling "
                       "requests? (e.g. '1 lambda with 1m requests', or 'no') [no]")
            lowered = text.lower()
            wants_lambda = lowered not in NO_RESPONSE and (
                re.search(r"\blambda\b|\bfunctions?\b", text, re.I)
                or parse_yes_no(text, None) is True)
            if not wants_lambda:
                print("  OK, no Lambda.")
            else:
                fn_count = 1
                count_match = re.search(r"(\d+)\s*lambda", text, re.I)
                if count_match:
                    fn_count = int(count_match.group(1))
                requests = parse_requests(text) or 1_000_000
                mem_answer = ask("Average memory per function? (GB) [1]")
                duration_answer = ask("Average duration per invocation? "
                                      "(seconds) [0.2]")
                memory_gb = parse_float(mem_answer) or 1.0
                duration_s = parse_float(duration_answer) or 0.2
                for i in range(fn_count):
                    state["lambda_functions"].append({
                        "name": f"lambda-{i + 1}",
                        "requests_per_month": requests // fn_count,
                        "memory_gb": memory_gb,
                        "avg_duration_s": duration_s,
                    })
                print(f"  ✓ {fn_count} Lambda function(s) @ "
                      f"{requests/1e6:g}M req/mo")
        else:
            print(f"  ✓ Lambda already noted.")

        # ---------------- 7. Data transfer --------------------------------
        print("\n[7/8] DATA TRANSFER")
        if not state["data_transfer_out_gb"]:
            text = ask("How much outbound data transfer per month? e.g. "
                       "'50 GB' (or 'none') ")
            if text.lower() not in NO_RESPONSE:
                _, _, transfer_gb = extract_storage(text, index)
                transfer_gb = transfer_gb or (_size_from_text(text) or 0)
                if transfer_gb:
                    state["data_transfer_out_gb"] += transfer_gb
                    print(f"  ✓ Data transfer {transfer_gb:g} GB out")
                else:
                    print("  OK, no data transfer.")
        else:
            print(f"  ✓ Data transfer already noted.")

        # ---------------- 8. Budget ---------------------------------------
        print("\n[8/8] BUDGET")
        if state["budget"] is None:
            text = ask("Want to set a monthly budget to watch for overruns? "
                       "e.g. '$400' (or 'none')")
            budget = find_budget(text)
            if budget is None:
                if re.fullmatch(r"\d+(?:\.\d+)?", text.strip()):
                    budget = float(text.strip())
            if budget:
                state["budget"] = budget
                print(f"  ✓ Budget: ${budget:,.0f}/month")
            else:
                print("  OK, no budget (status will read NO BUDGET SET).")

        # ---------------- Final adjustments -------------------------------
        print("\nLet's finalize.")
        while True:
            text = ask("Anything else to add or adjust? (e.g. '2 more "
                       "t3.small', '50 GB s3', or 'estimate')")
            lowered = text.lower()
            if lowered in QUIT_WORDS:
                return 0
            if lowered in DONE_WORDS or lowered == "":
                break
            lines = apply_mentions(state, text, index, cache)
            for line in lines:
                print(line)
            if not lines:
                print("  Nothing new picked up — type 'estimate' to finish.")

        config = build_config(state)
        try:
            result = estimate_costs(config, cache, pricing)
        except ValueError as error:
            print(f"\n  Hmm, one of those isn't available: {error}")
            print("  Say the fix (e.g. another region or purchase option), "
                  "then 'estimate' again.")
            # Loop back into the adjust step until a valid estimate is made.
            return _retry_after_error(cache, pricing, state, index)
    except EOFError:
        print("\n(no input) — quitting without estimating.")
        return 0

    summarize(result)
    print("\nCSV-ready config saved to: conversation_config.json")
    Path("conversation_config.json").write_text(
        json_dumps(config), encoding="utf-8")
    from cost_calculator import write_csv
    write_csv(result, Path("conversation_cost_report.csv"))
    print("Line-item report saved to: conversation_cost_report.csv")
    return 0


def _retry_after_error(cache: dict[str, Any], pricing: dict[str, Any],
                       state: dict[str, Any], index: dict[str, Any]) -> int:
    """After an estimate error, let the user adjust and retry once."""
    while True:
        text = ask("What should I change? (or 'quit')")
        if text.lower() in QUIT_WORDS:
            return 0
        lines = apply_mentions(state, text, index, cache)
        for line in lines:
            print(line)
        if not lines:
            print("  Nothing new picked up — try again or 'quit'.")
            continue
        config = build_config(state)
        try:
            estimate_costs(config, cache, pricing)
        except ValueError as error:
            print(f"  Still no: {error}")
            continue
        # Success: rerun the session to its natural end with valid config.
        result = estimate_costs(config, cache, pricing)
        summarize(result)
        Path("conversation_config.json").write_text(
            json_dumps(config), encoding="utf-8")
        from cost_calculator import write_csv
        write_csv(result, Path("conversation_cost_report.csv"))
        print("\nCSV-ready config saved to: conversation_config.json")
        print("Line-item report saved to: conversation_cost_report.csv")
        return 0


def json_dumps(data: dict[str, Any]) -> str:
    import json
    return json.dumps(data, indent=2)


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Conversational AWS cost estimation (interactive).")
    parser.add_argument("--cache", default=str(DEFAULT_CACHE_FILE),
                        help="Path to the Vantage pricing cache")
    parser.add_argument("--pricing", default=str(DEFAULT_PRICING_FILE),
                        help="Path to EBS/S3/data-transfer rates JSON")
    args = parser.parse_args()

    cache_path = Path(args.cache)
    if not cache_path.exists():
        print("error: no pricing cache found at", cache_path)
        print("Run `python fetch_vantage_data.py` once to download it, "
              "or `python cost_calculator.py --fetch`.",
              file=sys.stderr)
        raise SystemExit(1)

    pricing = load_pricing(Path(args.pricing))
    raise SystemExit(run_session(load_cache(cache_path), pricing))


if __name__ == "__main__":
    main()
