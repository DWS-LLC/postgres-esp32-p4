"""Project annual cost using per-port UniFi readings and an assumed daily load."""

import argparse
import csv
import json
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation, localcontext
from pathlib import Path

RESULTS = Path(__file__).resolve().parents[2] / "results/capacity/pgbench.json"
BOARD_USD = 25
HOURS = 365 * 24
# Reported switch readings per port. The high reading is approximate.
IDLE = Decimal("0.78")
HIGH = Decimal("1.87")

# AmazonRDS, US East (N. Virginia), PostgreSQL, Single-AZ, On-Demand.
CATALOG = (
    "https://pricing.us-east-1.amazonaws.com/offers/v1.0/aws/"
    "AmazonRDS/20261218175724/us-east-1/index.csv"
)
PRICES = {
    "6XDRYDRT6JADXXFD": ("Hrs", Decimal("0.178")),  # db.m5.large
    "KYVYY29G957PKY3B": ("GB-Mo", Decimal("0.115")),  # gp3
    "BM352JYZ8GWRJANX": ("GB-Mo", Decimal("0.125")),  # io1
    "87AUQYHJFZTNDMAT": ("IOPS-Mo", Decimal("0.10")),  # io1 provisioned IOPS
}


def verify_prices(path):
    with path.open(newline="", encoding="utf-8") as f:
        # The AWS CSV begins with five lines of metadata.
        for _ in range(5):
            next(f)
        prices = {
            row["SKU"]: (row["Unit"], Decimal(row["PricePerUnit"]))
            for row in csv.DictReader(f)
            if row["SKU"] in PRICES and row["TermType"] == "OnDemand" and row["Currency"] == "USD"
        }
    if prices != PRICES:
        raise ValueError(f"Price mismatch. Check the snapshot at {CATALOG}")


def quantity(text):
    try:
        value = Decimal(text)
    except InvalidOperation:
        raise argparse.ArgumentTypeError("expected a number") from None
    if not value.is_finite() or not 0 <= value <= 100000:
        raise argparse.ArgumentTypeError("expected a finite amount from 0 to 100000")
    return value


def annual_kwh(hours_high, shared_watts):
    average = IDLE + (HIGH - IDLE) * hours_high / 24
    return (2 * average + shared_watts) * HOURS / 1000


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--hours-high", type=quantity, default=6, help="hours per day at 1.87 W")
    parser.add_argument("--shared-watts", type=quantity, default=0, help="host and switch overhead")
    parser.add_argument("--usd-per-kwh", type=quantity, default=Decimal("0.20"))
    parser.add_argument("--verify-csv", type=Path, help=f"check prices against a copy of {CATALOG}")
    args = parser.parse_args()
    if args.hours_high > 24:
        parser.error("--hours-high must be between 0 and 24")
    if args.usd_per_kwh > 100:
        parser.error("--usd-per-kwh must be between 0 and 100")
    if args.verify_csv:
        verify_prices(args.verify_csv)

    print(f"Both boards at {HIGH} W each for {args.hours_high} h/day, otherwise {IDLE} W each")
    kwh = annual_kwh(args.hours_high, args.shared_watts)
    bill = kwh * args.usd_per_kwh
    hardware = 2 * BOARD_USD
    print(f"Annual electricity {kwh:.2f} kWh, ${bill:.2f} including {args.shared_watts} shared W")
    print(f"Boards ${hardware}, boards plus first year of electricity ${hardware + bill:.2f}")

    print(f"If the port averaged {HIGH} W during each pgbench run")
    nodes = json.loads(RESULTS.read_text(), parse_float=Decimal)["nodes"]
    for name, node in nodes.items():
        mj = 1000 * HIGH / node["tps"]
        print(f"{name} alone, {mj:.2f} mJ per {node['workload']} transaction")

    compute = PRICES["6XDRYDRT6JADXXFD"][1] * (HOURS // 12)
    gp3 = PRICES["KYVYY29G957PKY3B"][1] * 100
    io1 = PRICES["BM352JYZ8GWRJANX"][1] * 100 + PRICES["87AUQYHJFZTNDMAT"][1] * 3000
    print(f"RDS for 730 hours, compute alone ${compute:.2f}")
    print(
        f"With 100 GiB gp3 ${compute + gp3:.2f}, or 100 GiB io1 at 3000 IOPS ${compute + io1:.2f}"
    )


if __name__ == "__main__":
    with localcontext() as context:
        context.rounding = ROUND_HALF_UP
        main()
