
import csv
import requests

URL = (
    "https://pricing.us-east-1.amazonaws.com/"
    "offers/v1.0/aws/AmazonEC2/current/us-east-1/index.csv"
)

REGIONS = {
    "us-east-1": {
        "location": "US East (N. Virginia)",
        "pricing_url": (
            "https://pricing.us-east-1.amazonaws.com/"
            "offers/v1.0/aws/AmazonEC2/current/us-east-1/index.csv"
        ),
    },
    "us-west-2": {
        "location": "US West (Oregon)",
        "pricing_url": (
            "https://pricing.us-east-1.amazonaws.com/"
            "offers/v1.0/aws/AmazonEC2/current/us-west-2/index.csv"
        ),
    },
}

def calculate_monthly_cost(hourly_price):
    monthly_hours = 730
    return hourly_price * monthly_hours

def get_ec2_price(instance_type="t3.micro", region="us-east-1"):
    print("Reading AWS public pricing data...")

    if region not in REGIONS:
        print(f"Unsupported region: {region}")
        return

    region_info = REGIONS[region]
    url = region_info["pricing_url"]
    location = region_info["location"]

    with requests.get(url, stream=True, timeout=120) as response:
        response.raise_for_status()

        lines = (
            line.decode("utf-8-sig")
            for line in response.iter_lines()
            if line
        )
        reader = csv.reader(lines)

        # AWS CSV files contain five metadata rows before the header.
        for _ in range(5):
            next(reader)

        headers = next(reader)
        headers = [header.strip() for header in headers]


        matches = {}

        for row in reader:
            if len(row) != len(headers):
                continue

            item = dict(zip(headers, row))

            if (
                item.get("Instance Type") == instance_type
                and item.get("Location") == location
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

                # Keep one entry per SKU and price.
                key = (item.get("SKU"), price)
                matches[key] = item

        if not matches:
            print("No matching price found.")
            return

        for (sku, price), item in matches.items():
            print(f"SKU: {sku}")
            print(f"Instance type: {item.get('Instance Type')}")
            print(f"Region: {item.get('Location')}")
            print(f"Operating system: {item.get('Operating System')}")
            print(f"Usage type: {item.get('usageType')}")
            print(f"Operation: {item.get('operation')}")
            print(f"Purchase option: {item.get('PurchaseOption')}")
            print(f"Price description: {item.get('PriceDescription')}")
            print(f"Hourly price: ${float(price):.6f} USD")
            monthly_cost = calculate_monthly_cost(float(price))
            print(f"Estimated monthly cost (730 hours): ${monthly_cost:.2f} USD")
            print("-" * 30)

        print(f"Unique SKU/price entries: {len(matches)}")



if __name__ == "__main__":
    instance_type = input(
        "Enter an EC2 instance type (e.g., t3.micro, t3.small): "
    ).strip()

    region = input(
        "Enter a region (us-east-1 or us-west-2): "
    ).strip()

    get_ec2_price(instance_type, region)
