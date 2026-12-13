"""Build a compact EC2 pricing cache from https://instances.vantage.sh/.

The public dataset at https://instances.vantage.sh/instances.json is a large
JSON file (~300 MB, one entry per EC2 instance type with per-region, per-OS
pricing). This script streams through it with `ijson`, keeps the fields the
calculator needs, and writes a small gzip-compressed cache that
`cost_calculator.py` reads.

Usage:
    python fetch_vantage_data.py                # download from the internet
    python fetch_vantage_data.py --input instances_vantage.json  # offline build
    python fetch_vantage_data.py --regions us-east-1,us-west-2   # smaller cache
    python fetch_vantage_data.py --no-gzip      # plain .json for debugging
"""
from __future__ import annotations

import argparse
import gzip
import json
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterator

import ijson
import requests

SOURCE_URL = "https://instances.vantage.sh/instances.json"
DEFAULT_OUTPUT = Path(__file__).resolve().parent / "data" / "vantage_cache.json.gz"

# Instance spec fields kept in the cache (all other fields are dropped).
SPEC_FIELDS = [
    "pretty_name",
    "family",
    "generation",
    "vCPU",
    "memory",
    "cores",
    "arch",
    "physical_processor",
    "clock_speed_ghz",
    "network_performance",
    "storage",
    "ebs_optimized",
    "ebs_max_bandwidth",
    "ebs_baseline_bandwidth",
    "ebs_baseline_iops",
    "ebs_throughput",
    "is_bare_metal",
    "max_pods",
    "linux_virtualization_types",
    "enhanced_networking",
    "ipv6_support",
]

# Reserved-instance / Savings-Plan terms kept in the cache. Values from
# instances.vantage.sh are effective hourly rates already amortized to hourly.
RESERVED_TERMS = [
    "yrTerm1Standard.noUpfront",
    "yrTerm1Standard.partialUpfront",
    "yrTerm1Standard.allUpfront",
    "yrTerm3Standard.noUpfront",
    "yrTerm3Standard.partialUpfront",
    "yrTerm3Standard.allUpfront",
    "yrTerm1Convertible.noUpfront",
    "yrTerm1Convertible.partialUpfront",
    "yrTerm1Convertible.allUpfront",
    "yrTerm3Convertible.noUpfront",
    "yrTerm3Convertible.partialUpfront",
    "yrTerm3Convertible.allUpfront",
    "yrTerm1Savings.allUpfront",
    "yrTerm3Savings.allUpfront",
    "yrTerm1InstanceSavings.allUpfront",
    "yrTerm3InstanceSavings.allUpfront",
]


def iter_source(input_path: Path | None) -> Iterator[dict[str, Any]]:
    """Yield instance records from the URL or from a local JSON file."""
    if input_path is not None:
        print(f"Reading local dataset: {input_path}")
        f = input_path.open("rb")
        # `yield from` (not `return`) so this function stays a generator and
        # the caller actually iterates the ijson stream.
        yield from ijson.items(f, "item", use_float=True)
    else:
        print(f"Downloading {SOURCE_URL} (this can take a while)...")
        with requests.get(SOURCE_URL, stream=True, timeout=900) as response:
            response.raise_for_status()
            body = response.raw
            # Some CDNs serve the dataset gzip-compressed; decode it so the
            # streaming JSON parser sees plain text.
            if response.headers.get("Content-Encoding", "").lower() == "gzip":
                body = gzip.GzipFile(fileobj=body, mode="rb")
            try:
                yield from ijson.items(body, "item", use_float=True)
            finally:
                response.close()


def _to_float(value: Any) -> float | None:
    if value is None or value == "":
        return None
    return float(value)


def compact_instance(instance: dict[str, Any],
                     only_regions: set[str] | None) -> dict[str, Any] | None:
    instance_type = instance.get("instance_type")
    if not instance_type:
        return None

    specs = {
        field: instance[field]
        for field in SPEC_FIELDS
        if field in instance and instance[field] is not None
    }

    pricing: dict[str, dict[str, dict[str, Any]]] = {}
    for region, platforms in (instance.get("pricing") or {}).items():
        if only_regions is not None and region not in only_regions:
            continue
        compact_platforms: dict[str, dict[str, Any]] = {}
        for platform, rates in platforms.items():
            # Some records mix non-platform extras into pricing, e.g.
            # "ebs": "0" or {"emr": "0.105"} add-on rates. Skip anything
            # that is not a normal platform rates object.
            if not isinstance(rates, dict):
                continue
            compact_rates: dict[str, Any] = {}
            ondemand = _to_float(rates.get("ondemand"))
            if ondemand is not None:
                compact_rates["ondemand"] = ondemand
            spot = _to_float(rates.get("spot_avg"))
            if spot is not None:
                compact_rates["spot_avg"] = spot
            reserved: dict[str, float] = {}
            for term in RESERVED_TERMS:
                value = _to_float((rates.get("reserved") or {}).get(term))
                if value is not None:
                    reserved[term] = value
            if reserved:
                compact_rates["reserved"] = reserved
            if compact_rates:
                compact_platforms[platform] = compact_rates
        if compact_platforms:
            pricing[region] = compact_platforms

    return {"instance_type": instance_type, "specs": specs, "pricing": pricing}


def build_cache(instances: Iterator[dict[str, Any]],
                only_regions: set[str] | None) -> tuple[dict[str, Any], int, int]:
    cache_instances: dict[str, dict[str, Any]] = {}
    processed = 0
    for instance in instances:
        processed += 1
        compact = compact_instance(instance, only_regions)
        if compact is not None:
            cache_instances[compact["instance_type"]] = compact
        if processed % 250 == 0:
            print(f"  ...streamed {processed} instance records")
    return cache_instances, processed, len(cache_instances)


def write_cache(cache: dict[str, Any], output: Path, use_gzip: bool) -> None:
    output.parent.mkdir(parents=True, exist_ok=True)
    payload = json.dumps(cache, indent=2, sort_keys=True, allow_nan=False)
    if use_gzip:
        with gzip.open(output, "wt", encoding="utf-8", compresslevel=9) as file:
            file.write(payload)
    else:
        output.write_text(payload, encoding="utf-8")
    size_mb = output.stat().st_size / (1024 * 1024)
    print(f"Wrote {output} ({size_mb:.1f} MB)")


def fetch(output: Path, only_regions: set[str] | None = None,
          input_path: Path | None = None, use_gzip: bool = True) -> int:
    """Download (or read locally) and build the cache file.

    Returns 0 on success, 1 if nothing could be parsed.
    """
    source = iter_source(input_path)
    cache_instances, processed, kept = build_cache(source, only_regions)
    if processed == 0:
        print("No instance records found; nothing written.", file=sys.stderr)
        return 1

    cache = {
        "source": SOURCE_URL if input_path is None else str(input_path),
        "fetched_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "instance_count": kept,
        "instances": cache_instances,
    }
    write_cache(cache, output, use_gzip=use_gzip)
    print(f"Streamed {processed} records; kept {kept} instance types.")
    return 0


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Build the compact pricing cache used by cost_calculator.py")
    parser.add_argument("--input", type=Path, default=None,
                        help="Local instances_vantage.json instead of downloading")
    parser.add_argument("--output", type=Path, default=DEFAULT_OUTPUT,
                        help=f"Cache output path (default: {DEFAULT_OUTPUT})")
    parser.add_argument("--regions", default=None,
                        help="Comma-separated sub-set of regions to keep")
    parser.add_argument("--no-gzip", action="store_true",
                        help="Write plain .json instead of gzip")
    args = parser.parse_args()

    only_regions: set[str] | None = (
        {r.strip() for r in args.regions.split(",") if r.strip()}
        if args.regions else None
    )
    if fetch(args.output, only_regions=only_regions,
             input_path=args.input, use_gzip=not args.no_gzip) != 0:
        raise SystemExit(1)


if __name__ == "__main__":
    main()
