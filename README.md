# AWS Cloud Cost Calculator

[![CI](https://github.com/fabian-reyestoledo/aws-cloud-cost-calculator/actions/workflows/ci.yml/badge.svg)](https://github.com/fabian-reyestoledo/aws-cloud-cost-calculator/actions/workflows/ci.yml)
[![License: MIT](https://img.shields.io/badge/License-MIT-yellow.svg)](LICENSE)

A Python command-line estimator for monthly AWS infrastructure costs. EC2
compute is priced with **live data from [instances.vantage.sh](https://instances.vantage.sh/)**
— the full public dataset of 1,400+ EC2 instance types with per-region,
per-operating-system on-demand, spot, reserved, and Savings Plans rates. EBS,
S3, and data-transfer rates are configurable in `pricing.json`.

> **Pricing disclaimer:** This is an educational estimator, not an official AWS
> bill. `instances.vantage.sh` reflects published AWS list prices; your account
> may see different rates (EDPs, Savings Plans attribution, taxes, region
> availability, and many possible charges not covered here). EBS, S3, and data
> transfer use sample rates — verify them for your budget.

## Features

- **Live EC2 pricing** fetched from `https://instances.vantage.sh/instances.json`
  via a streaming builder that compacts ~300 MB of source data into a ~15 MB
  gzip cache
- Multiple instances per config ("workloads"), each with its own count, OS,
  purchase option, and hours
- Purchase options: **On-Demand, Spot (average), Reserved 1-yr/3-yr (Standard
  and Convertible, with upfront variants), Compute / EC2 Instance Savings Plans**
- All regions and OS platforms published by Vantage (Linux, Windows, RHEL,
  SLES, SQL variants, etc.)
- Instance explorer: search and compare types/specs/prices per region
- **Conversational wizard** (`--interactive`): step-by-step questions for
  instances, region, storage, load balancers, Lambda functions, data
  transfer, and budget — with defaults and free-text answers
- EBS volumes with `gp2/gp3/io1/io2/st1/sc1` rates (GB, IOPS, throughput),
  S3 standard storage, ALB/NLB load balancers, Lambda functions, and
  data-transfer-out
- Monthly + annual estimates, budget status, CSV export
- Unit tests with Python's built-in `unittest`

## Project structure

```text
aws-cloud-cost-calculator/
├── cost_calculator.py          # CLI estimator (estimate / search / regions)
├── architect.py                # conversational architecture session
├── fetch_vantage_data.py       # downloads & compacts the Vantage dataset
├── get_ec2_price.py            # single price via the AWS Price List API (boto3)
├── get_ec2_price_from_json.py  # single price via the public AWS price CSV
├── pricing.json                # EBS / S3 / data-transfer rates (samples)
├── example_config.json         # example multi-workload workload
├── data/vantage_cache.json.gz  # generated cache (gitignored, created on fetch)
├── tests/test_cost_calculator.py
├── src/aws_cloud_cost_calculator/   # packaged console-script stub
└── README.md
```

## Requirements

- Python 3.9+
- `requests` and `ijson` (installed with `pip install -e .` or `uv sync`)

## Getting started

1. Install dependencies:

   ```bash
   uv sync            # or: pip install -e .
   ```

2. Download and build the pricing cache once:

   ```bash
   python fetch_vantage_data.py
   ```

   (or let the calculator do it: `python cost_calculator.py --fetch`)

3. Edit `example_config.json` to describe your workload, then run:

   ```bash
   python cost_calculator.py
   ```

   This prints a monthly/annual breakdown and writes `cost_report.csv`.

## Usage

### Estimate a comprehensive workload

```bash
python cost_calculator.py --config example_config.json --cache data/vantage_cache.json.gz
```

Flags:

| Flag | Meaning |
| --- | --- |
| `--config PATH` | Workload JSON (default `example_config.json`) |
| `--pricing PATH` | EBS/S3/data-transfer rates JSON (default `pricing.json`) |
| `--cache PATH` | Vantage cache file (default `data/vantage_cache.json.gz`) |
| `--fetch` | Re-download and refresh the cache before estimating |
| `--csv PATH` | CSV output (default `cost_report.csv`) |
| `--list-instances QUERY` | Search instance types and show per-region prices |
| `--regions` | List regions available in the cache |
| `--region CODE` | Region for the explorer commands (default `us-east-1`) |
| `--platform OS` | OS filter for the explorer (default `linux`) |

Build a cache for only a few regions (faster, smaller file):

```bash
python fetch_vantage_data.py --regions us-east-1,us-west-2
```

### Example workload config

```json
{
  "project_name": "Production Web Stack",
  "region": "us-east-1",
  "hours_per_month": 730,
  "monthly_budget": 400,
  "workloads": [
    { "name": "web frontend", "instance_type": "t3.small", "count": 3,
      "operating_system": "linux", "purchase_option": "ondemand" },
    { "name": "app servers", "instance_type": "m6i.large", "count": 2,
      "operating_system": "linux", "purchase_option": "reserved-3y" },
    { "name": "analytics", "instance_type": "m5.xlarge", "count": 1,
      "operating_system": "linux", "purchase_option": "spot" }
  ],
  "ebs_volumes": [
    { "type": "gp3", "gb": 200, "iops": 6000 },
    { "type": "io1", "gb": 100, "iops": 1000 }
  ],
  "s3_gb": 250,
  "load_balancers": [
    { "type": "alb", "count": 1, "lcus": 1 }
  ],
  "lambda_functions": [
    { "name": "api-handler", "requests_per_month": 2000000,
      "memory_gb": 1, "avg_duration_s": 0.2 }
  ],
  "data_transfer_out_gb": 200
}
```

Legacy single-instance configs (`ec2_instance_type`, `hours_per_month`,
`ebs_gb`, `s3_gb`) are still accepted and routed through the same engine.

### Purchase options

| Alias | Equivalent Vantage term |
| --- | --- |
| `ondemand` | On-Demand hourly rate |
| `spot` | Average spot price |
| `reserved-1y` | 1-yr Standard, no upfront |
| `reserved-3y` | 3-yr Standard, all upfront |
| `convertible-1y` / `convertible-3y` | Convertible, all upfront |
| `compute-sp-1y` / `compute-sp-3y` | Compute Savings Plans, all upfront |
| `ec2-sp-1y` / `ec2-sp-3y` | EC2 Instance Savings Plans, all upfront |

Any full term key from the Vantage dataset works too, e.g.
`"yrTerm1Standard.partialUpfront"` or `"yrTerm3Convertible.noUpfront"`.
Reserved/Savings-Plan rates in the cache are effective hourly rates.

### Conversational mode

A guided questionnaire that walks you through your architecture step by step
— no JSON required. It asks about instance type, count, OS, purchase option,
region, EBS storage, S3, load balancers, Lambda functions, data transfer, and
budget. Press Enter to take the shown default, or answer ahead of a question
(e.g. "2 m5.large in us-west-2 with 300 GB gp3"):

```bash
python cost_calculator.py --interactive
# or: python architect.py
```

<img src="assets/demo.svg" alt="Interactive demo of the conversational wizard" width="620">

```text
[1/8] COMPUTE — which EC2 instances are you running?
  > What type of instance? [ t3.small ]         ✓ 3 x t3.small ≈ $45.55/mo
  > How many t3.small? [3]                      ✓ 1 x r6g.large ≈ $73.58/mo
  > Operating system? (linux / windows) [linux]
  > Purchase option? (on-demand / spot / reserved)
[2/8] REGION                                    > us-west-2
[3/8] STORAGE — EBS                             > 200 GB gp3
[4/8] STORAGE — S3                              > 100 GB
[5/8] LOAD BALANCER                             > 1 ALB
[6/8] SERVERLESS — Lambda                       > 1 lambda with 1m requests
[7/8] DATA TRANSFER                             > 50 GB
[8/8] BUDGET                                    > $400
> estimate
```

Free-text parsing still works at every prompt: instance names with or without
the dot (`t3.micro`, `t3 micro`, `m5 xlarge`), counts, regions (codes or
nicknames like `oregon`/`frankfurt`/`sydney`), spot/reserved/Savings-Plan
options, Windows vs Linux, EBS volume types with IOPS, S3, data transfer,
budgets, ALB/NLB load balancers, and Lambda functions. Unknown family
mentions (`"a t3 for monitoring"`) get candidate suggestions.

Finishing writes `conversation_config.json` (reusable as `--config`) and
`conversation_cost_report.csv`.

### Instance explorer

```bash
python cost_calculator.py --list-instances "r8g" --region us-east-1
python cost_calculator.py --list-instances "t3" --platform windows
python cost_calculator.py --regions
```

## How the data and estimates work

1. **Fetch** — `fetch_vantage_data.py` streams `instances.json` (~300 MB) with
   `ijson`, keeps instance specs plus per-region/per-OS on-demand, spot, and
   reserved/Savings-Plan effective hourly rates, and gzip-compresses the result.
2. **Lookup** — `cost_calculator.py` reads the cache and resolves the rate for
   each workload's instance, region, OS, and purchase option.
3. **Estimate** — EC2 cost = rate × count × hours/month; EBS, S3, load
   balancers, Lambda, and data transfer are added from `pricing.json`;
   annual estimate = monthly × 12.
4. **Report** — printed breakdown, budget status, and `cost_report.csv`.

## Alternative pricing fetchers

The estimator is driven by the instances.vantage.sh cache, but the repo also
includes two small scripts for looking up a single on-demand price straight
from AWS. Both fetch the same published price this calculator would use for
`t3.micro` in `us-east-1` ($0.0104/hr).

| Script | Data source | Credentials | Typical use |
| --- | --- | --- | --- |
| `get_ec2_price.py` | AWS Price List API (`pricing:GetProducts`, boto3) | Yes (AWS account) | Scripted price checks from an authorized account |
| `get_ec2_price_from_json.py` | Official AWS price list CSV (public) | No | Anyone — great fallback without an AWS account |

```bash
uv run python get_ec2_price.py --instance-type t3.micro --region us-east-1
uv run python get_ec2_price_from_json.py --instance-type t3.micro --region us-east-1
```

Run without flags and either script prompts interactively.

## Tests

```bash
python -m unittest discover -s tests -v
```

Tests use a small synthetic cache so they run offline and never hit the network.

## Security

No AWS credentials are needed — pricing comes from public data. Do not commit
AWS access keys, billing exports, or account-specific data to this repository.

## Portfolio description

**AWS Cloud Cost Calculator | Python**

Built a Python CLI that estimates monthly AWS costs using live EC2 pricing from
instances.vantage.sh. Streams and compacts the public 300 MB instance dataset
with `ijson`, models multiple workloads across purchase options (on-demand,
spot, reserved, Savings Plans), regions, and OSes, adds EBS/S3/data-transfer
line items, and exports CSV reports with budget alerts — covered by unit tests.
