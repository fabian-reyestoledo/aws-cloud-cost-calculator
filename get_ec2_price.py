"""Fetch on-demand EC2 prices from the AWS Price List API.

This is an alternative pricing source to the instances.vantage.sh cache used by
cost_calculator.py: instead of the public Vantage dataset, it queries the AWS
official `pricing:GetProducts` endpoint (ServiceCode=AmazonEC2) through the
boto3 SDK and prints the hourly on-demand rate for one instance type in a
region.

Requirements:
    - `boto3` installed (listed in pyproject.toml)
    - AWS credentials that allow `pricing:GetProducts`. The caller must pass
      `region_name="us-east-1"` to the Pricing client because the price list
      API is served from us-east-1 — that is the API endpoint region, not the
      region being priced (each region's prices come back via the Location
      filter).

Usage:
    python get_ec2_price.py --instance-type t3.micro --region us-east-1
    python get_ec2_price.py            # prompts for instance type and region

See also:
    - cost_calculator.py                # full estimator using the Vantage cache
    - get_ec2_price_from_json.py        # same query, but from the AWS public
                                        # price list CSV (no credentials needed)
"""
from __future__ import annotations

import argparse
import json
import sys
from typing import Any

import boto3
from botocore.exceptions import ClientError

# Official "Location" values for pricing filters (price list API names).
REGION_LOCATIONS: dict[str, str] = {
    "us-east-1": "US East (N. Virginia)",
    "us-east-2": "US East (Ohio)",
    "us-west-1": "US West (N. California)",
    "us-west-2": "US West (Oregon)",
    "ca-central-1": "Canada (Central)",
    "sa-east-1": "South America (Sao Paulo)",
    "eu-west-1": "EU West (Ireland)",
    "eu-central-1": "EU (Frankfurt)",
    "ap-south-1": "Asia Pacific (Mumbai)",
    "ap-southeast-1": "Asia Pacific (Singapore)",
    "ap-southeast-2": "Asia Pacific (Sydney)",
    "ap-northeast-1": "Asia Pacific (Tokyo)",
}

# Pricing client is served from us-east-1 regardless of the priced region.
PRICING_ENDPOINT_REGION = "us-east-1"


def fetch_on_demand_prices(instance_type: str, region: str) -> list[dict[str, Any]]:
    """Query the Price List API for hourly Linux on-demand USD prices."""
    location = REGION_LOCATIONS.get(region)
    if location is None:
        raise ValueError(
            f"Unsupported region: {region} (supported: "
            f"{', '.join(sorted(REGION_LOCATIONS))})")

    pricing = boto3.client("pricing", region_name=PRICING_ENDPOINT_REGION)
    response = pricing.get_products(
        ServiceCode="AmazonEC2",
        Filters=[
            {"Type": "TERM_MATCH", "Field": "instanceType", "Value": instance_type},
            {"Type": "TERM_MATCH", "Field": "location", "Value": location},
            {"Type": "TERM_MATCH", "Field": "operatingSystem", "Value": "Linux"},
            {"Type": "TERM_MATCH", "Field": "tenancy", "Value": "Shared"},
            {"Type": "TERM_MATCH", "Field": "preInstalledSw", "Value": "NA"},
            {"Type": "TERM_MATCH", "Field": "capacitystatus", "Value": "Used"},
        ],
        MaxResults=10,
    )

    matches: list[dict[str, Any]] = []
    for product_json in response["PriceList"]:
        product = json.loads(product_json)
        attributes = product.get("product", {}).get("attributes", {})
        for term in product.get("terms", {}).get("OnDemand", {}).values():
            for dimension in term.get("priceDimensions", {}).values():
                if dimension.get("unit") != "Hrs":
                    continue
                usd = dimension.get("pricePerUnit", {}).get("USD")
                if usd is None:
                    continue
                matches.append({
                    "instance": attributes.get("instanceType"),
                    "region": attributes.get("location"),
                    "os": attributes.get("operatingSystem"),
                    "description": dimension.get("description"),
                    "hourly_usd": float(usd),
                })
    return matches


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Query the AWS Price List API for one EC2 on-demand price.")
    parser.add_argument("--instance-type", default=None,
                        help="e.g. t3.micro (default: prompted interactively)")
    parser.add_argument("--region", default=None,
                        help="AWS region id, e.g. us-east-1")
    args = parser.parse_args()

    instance_type = args.instance_type or input(
        "Enter an EC2 instance type (e.g., t3.micro, t3.small): ").strip()
    region = args.region or input(
        "Enter a region (e.g. us-east-1): ").strip()

    print("Reading AWS public pricing data...")

    try:
        matches = fetch_on_demand_prices(instance_type, region)
    except ValueError as error:
        print(error, file=sys.stderr)
        raise SystemExit(1)
    except ClientError as error:
        if error.response["Error"]["Code"] == "AccessDeniedException":
            print("Access denied: your AWS credentials lack pricing:GetProducts.")
            print("Use an authorized AWS account or get_ec2_price_from_json.py "
                  "(no credentials required).")
        else:
            print(f"AWS error: {error.response['Error']['Code']}")
            print(error)
        raise SystemExit(1)

    for match in matches:
        print(f"Instance: {match['instance']}")
        print(f"Region: {match['region']}")
        print(f"Operating system: {match['os']}")
        print(f"Description: {match['description']}")
        print(f"Price: ${match['hourly_usd']:.6f} per hour")
        print("-" * 40)

    if not matches:
        print("No hourly On-Demand prices found for "
              f"{instance_type} in {region}.")
        raise SystemExit(1)


if __name__ == "__main__":
    main()
