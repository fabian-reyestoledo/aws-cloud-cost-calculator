
import boto3
import json
from botocore.exceptions import ClientError

# API endpoint region, not the EC2 workload region.
pricing = boto3.client("pricing", region_name="us-east-1")

try:
    response = pricing.get_products(
        ServiceCode="AmazonEC2",
        Filters=[
            {
                "Type": "TERM_MATCH",
                "Field": "instanceType",
                "Value": "t3.micro",
            },
            {
                "Type": "TERM_MATCH",
                "Field": "location",
                "Value": "US East (N. Virginia)",
            },
            {
                "Type": "TERM_MATCH",
                "Field": "operatingSystem",
                "Value": "Linux",
            },
            {
                "Type": "TERM_MATCH",
                "Field": "tenancy",
                "Value": "Shared",
            },
            {
                "Type": "TERM_MATCH",
                "Field": "preInstalledSw",
                "Value": "NA",
            },
            {
                "Type": "TERM_MATCH",
                "Field": "capacitystatus",
                "Value": "Used",
            },
        ],
        MaxResults=10,
    )

    prices_found = set()

    for product_json in response["PriceList"]:
        product_data = json.loads(product_json)

        attributes = product_data.get("product", {}).get(
            "attributes", {}
        )

        terms = product_data.get("terms", {}).get("OnDemand", {})

        for term in terms.values():
            for dimension in term.get("priceDimensions", {}).values():
                if dimension.get("unit") != "Hrs":
                    continue

                usd = dimension.get("pricePerUnit", {}).get("USD")

                if usd is None:
                    continue

                prices_found.add(usd)

                print(f"Instance: {attributes.get('instanceType')}")
                print(f"Region: {attributes.get('location')}")
                print(f"Operating system: {attributes.get('operatingSystem')}")
                print(f"Description: {dimension.get('description')}")
                print(f"Price: ${float(usd):.6f} per hour")
                print("-" * 40)

    if not prices_found:
        print("No hourly On-Demand prices found.")

except ClientError as error:
    error_code = error.response["Error"]["Code"]

    if error_code == "AccessDeniedException":
        print("Access denied: your AWS credentials lack pricing:GetProducts.")
        print("Use an authorized AWS account or another pricing data source.")
    else:
        print(f"AWS error: {error_code}")
        print(error)
