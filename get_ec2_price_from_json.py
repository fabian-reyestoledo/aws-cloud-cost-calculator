"""Fetch on-demand EC2 prices from AWS's public price list CSV.

This is an alternative pricing source to the instances.vantage.sh cache used by
cost_calculator.py. Instead of the Vantage dataset or the boto3 Price List API
(get_ec2_price.py), it streams the official AWS price list CSV published at
https://pricing.us-east-1.amazonaws.com/ and prints the hourly on-demand rate
for one Linux instance type in a region.

No AWS credentials are required — the CSV is public — which makes this a handy
fallback for accounts without `pricing:GetProducts` permission.

Usage:
    python get_ec2_price_from_json.py --instance-type t3.micro --region us-east-1
    python get_ec2_price_from_json.py    # prompts for instance type and region

See also:
    - cost_calculator.py                 # full estimator using the Vantage cache
    - get_ec2_price.py                   # same query via the boto3 Price List API
"""
from __future__ import annotations

import argparse
import csv
import sys
from typing import Any

import requests

# Base URL for the public AWS price list CSV (one file per region).
PRICING_BASE_URL = "https://pricing.us-east-1.amazonaws.com/offers/v1.0/aws/AmazonEC2/current"

REGIONS: dict[str, dict[str, str]] = {
    "us-east-1": {
        "location": "US East (N. Virginia)",
        "pricing_url": f"{PRICING_BASE_URL}/us-east-1/index.csv",
    },
    "us-west-2": {
        "location": "US West (Oregon)",
        "pricing_url": f"{PRICING_BASE_URL}/us-west-2/index.csv",
    },
}


def calculate_monthly_cost(hourly_price: float, monthly_hours: int = 730) -> float:
    """Approximate monthly cost from an hourly price (730-hour month)."""
    return hourly_price * monthly_hours


def iter_price_rows(url: str) -> Any:
    """Stream the price list CSV, skipping the five metadata rows."""
    with requests.get(url, stream=True, timeout=120) as response:
        response.raise_for_status()
        lines = (
            line.decode("utf-8-sig")
            for line in response.iter_lines()
            if line
        )
        reader = csv.reader(lines)
        # AWS price list CSVs have five metadata rows before the header.
        for _ in range(5):
            next(reader)
        headers = [header.strip() for header in next(reader)]
        for row in reader:
            if len(row) == len(headers):
                yield dict(zip(headers, row))


def get_ec2_price(instance_type: str = "t3.micro", region: str = "us-east-1") -> list[dict[str, str]]:
    """Return matching on-demand price entries from the public CSV."""
    print("Reading AWS public pricing data...")

    if region not in REGIONS:
        print(f"Unsupported region: {region} (supported: "
              f"{', '.join(sorted(REGIONS))})")
        return []

    region_info = REGIONS[region]
    matches: dict[tuple[str, str], dict[str, str]] = {}

    for item in iter_price_rows(region_info["pricing_url"]):
        if (
            item.get("Instance Type") == instance_type
            and item.get("Location") == region_info["location"]
            and item.get("Operating System") == "Linux"
            and item.get("Tenancy") == "Shared"
            and item.get("Pre Installed S/W") == "NA"
            and item.get("TermType") == "OnDemand"
            and item.get("Unit") == "Hrs"
            and item.get("Currency") == "USD"
            and item.get("usageType") == f"BoxUsage:{instance_type}"
        ):
            price = item.get("PricePerUnit")
            if not price:
                continue
            # Keep one entry per SKU/price pair.
            matches[(item.get("SKU", ""), price)] = item
    return list(matches.values())


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Fetch one EC2 on-demand price from the public AWS CSV.")
    parser.add_argument("--instance-type", default=None,
                        help="e.g. t3.micro (default: prompted interactively)")
    parser.add_argument("--region", default=None,
                        help="AWS region id: us-east-1 or us-west-2")
    args = parser.parse_args()

    instance_type = args.instance_type or input(
        "Enter an EC2 instance type (e.g., t3.micro, t3.small): ").strip()
    region = args.region or input(
        "Enter a region (us-east-1 or us-west-2): ").strip()

    matches = get_ec2_price(instance_type, region)

    for item in matches:
        price = float(item["PricePerUnit"])
        print(f"SKU: {item.get('SKU')}")
        print(f"Instance type: {item.get('Instance Type')}")
        print(f"Region: {item.get('Location')}")
        print(f"Operating system: {item.get('Operating System')}")
        print(f"Usage type: {item.get('usageType')}")
        print(f"Operation: {item.get('operation')}")
        print(f"Purchase option: {item.get('PurchaseOption')}")
        print(f"Price description: {item.get('PriceDescription')}")
        print(f"Hourly price: ${price:.6f} USD")
        print(f"Estimated monthly cost (730 hours): "
              f"${calculate_monthly_cost(price):.2f} USD")
        print("-" * 30)

    if not matches:
        print("No matching price found.")
        raise SystemExit(1)
    print(f"Unique SKU/price entries: {len(matches)}")


if __name__ == "__main__":
    main()
