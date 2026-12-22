"""Evaluate a supplied capacity reading with a configurable threshold."""

import argparse


def main(job):
    parser = argparse.ArgumentParser()
    parser.add_argument("--free-gib", type=int, required=True)
    args = parser.parse_args(job.argv)
    if args.free_gib < 0:
        parser.error("Free space must be nonnegative")
    low = args.free_gib < job.config.get("minimum_gib", 20)
    job.log("capacity_check", low=int(low))
    if low and not job.state.get("low"):
        job.notify("Guest storage", "Free capacity is below the configured minimum.",
                   key="guest-storage-low")
    job.state["low"] = low
    return {"below_minimum": low}
