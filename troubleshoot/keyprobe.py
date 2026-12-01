#!/usr/bin/env python3
"""Capture ZMK kscan edges from a half's USB serial log and report per-key chatter.

usage: keyprobe.py capture [--device PATH] [--out FILE]      (Ctrl-C to stop)
       keyprobe.py analyze FILE [--key ROW,COL] [--segment N] [--bounce-ms 40]
       keyprobe.py settle FILE [--segment N] [--burst-gap-ms 20]
       keyprobe.py tune FILE [--segment N] [--burst-gap-ms 20]

Needs `CONFIG_ZMK_LOG_LEVEL_DBG=y` and the `zmk-usb-logging` snippet (see build.yaml).
Timestamps come from the keyboard, so host/USB latency never distorts intervals.
The log appends across runs; a firmware reboot restarts the device clock, which
`analyze` uses to split the file into segments (default: the latest).
"""
import argparse
import collections
import os
import re
import sys
import termios

EDGE = re.compile(
    r"\[(\d+):(\d+):(\d+)\.(\d+),(\d+)\].*kscan_matrix_read: "
    r"Sending event at (\d+),(\d+) state (on|off)"
)
ANSI = re.compile(r"\x1b\[[0-9;]*m")
DROPPED = re.compile(r"messages? dropped", re.IGNORECASE)
DEFAULT_DEVICE = "/dev/serial/by-id/usb-ZMK_Project_mlafkb_815AC664E0A5A158-if00"


def capture(device: str, out_path: str) -> None:
    """Append kscan edge lines from the serial device to a file until Ctrl-C."""
    descriptor = os.open(device, os.O_RDONLY | os.O_NOCTTY)
    attributes = termios.tcgetattr(descriptor)
    attributes[0] = attributes[1] = attributes[3] = 0
    attributes[2] = termios.CS8 | termios.CREAD | termios.CLOCAL
    attributes[4] = attributes[5] = termios.B115200
    attributes[6][termios.VMIN], attributes[6][termios.VTIME] = 1, 0
    termios.tcsetattr(descriptor, termios.TCSANOW, attributes)
    buffer = b""
    edge_count = 0
    with open(out_path, "a") as output:
        print(f"capturing {device} -> {out_path}; Ctrl-C to stop", file=sys.stderr)
        try:
            while True:
                buffer += os.read(descriptor, 4096)
                *lines, buffer = buffer.split(b"\n")
                for raw in lines:
                    line = ANSI.sub("", raw.decode(errors="replace")).strip()
                    is_edge = bool(EDGE.search(line))
                    if is_edge or DROPPED.search(line):
                        output.write(line + "\n")
                        output.flush()
                    if is_edge:
                        edge_count += 1
                        if edge_count % 20 == 0:
                            print(f"\r{edge_count} edges", end="", file=sys.stderr)
        except KeyboardInterrupt:
            print(f"\n{edge_count} edges captured", file=sys.stderr)


def read_segments(path: str) -> tuple[list[list[tuple[float, tuple[int, int], bool]]], int]:
    """Return (segments of (milliseconds, (row, column), pressed), drop-notice count)."""
    segments: list[list[tuple[float, tuple[int, int], bool]]] = [[]]
    previous_milliseconds = -1.0
    dropped = 0
    with open(path) as file:
        for line in file:
            line = ANSI.sub("", line)
            if DROPPED.search(line):
                dropped += 1
                continue
            match = EDGE.search(line)
            if not match:
                continue
            hours, minutes, seconds, millis, micros, row, column, state = match.groups()
            milliseconds = (
                (int(hours) * 3600 + int(minutes) * 60 + int(seconds)) * 1000
                + int(millis)
                + int(micros) / 1000
            )
            if milliseconds < previous_milliseconds:
                segments.append([])
            previous_milliseconds = milliseconds
            segments[-1].append((milliseconds, (int(row), int(column)), state == "on"))
    return segments, dropped


def analyze(path: str, focus: str, bounce_ms: float, segment: int) -> None:
    """Print per-key edge statistics for one boot segment and list the focus key's short intervals."""
    segments, dropped = read_segments(path)
    print(f"{len(segments)} boot segment(s), edges per segment: {[len(s) for s in segments]}")
    print(f"analyzing segment {segment}")
    if dropped:
        print(f"WARNING: {dropped} log-drop notices; edges may be missing from the capture")

    series_by_key: dict[tuple[int, int], list[tuple[float, bool]]] = collections.defaultdict(list)
    for milliseconds, key, pressed in segments[segment]:
        series_by_key[key].append((milliseconds, pressed))

    print(f"\n{'key':>5} {'edges':>6} {'presses':>8} {'min hold':>9} {'min gap':>8} "
          f"{'<5ms':>5} {'<20ms':>6} {'odd':>4}")
    for key, series in sorted(series_by_key.items()):
        holds, gaps, odd = [], [], 0
        for (start, was_pressed), (end, is_pressed) in zip(series, series[1:]):
            if was_pressed == is_pressed:
                odd += 1  # two same-direction edges: an edge was lost
            else:
                (holds if was_pressed else gaps).append(end - start)
        intervals = holds + gaps
        marker = "  <-- focus" if f"{key[0]},{key[1]}" == focus else ""
        print(
            f"{key[0]},{key[1]:<3} {len(series):>6} {sum(p for _, p in series):>8} "
            f"{min(holds, default=0):>8.1f}ms {min(gaps, default=0):>7.1f}ms "
            f"{sum(i < 5 for i in intervals):>5} {sum(i < 20 for i in intervals):>6} {odd:>4}{marker}"
        )

    row, column = map(int, focus.split(","))
    series = series_by_key.get((row, column), [])
    short = []
    for (start, was_pressed), (end, is_pressed) in zip(series, series[1:]):
        if was_pressed != is_pressed and end - start < bounce_ms:
            short.append((start, "HOLD" if was_pressed else "GAP ", end - start))
    print(f"\nfocus key {focus}: {len(short)} interval(s) shorter than {bounce_ms:.0f} ms")
    for start, kind, duration in short[:30]:
        print(f"  t={start / 1000:10.3f}s  short {kind} {duration:7.1f} ms")
    if len(short) > 30:
        print(f"  ... {len(short) - 30} more")


Edge = tuple[float, bool]


def split_bursts(series: list[Edge], burst_gap_ms: float) -> list[list[Edge]]:
    """Group edges separated by less than `burst_gap_ms` into one burst (one physical press or release)."""
    bursts: list[list[Edge]] = []
    for edge in series:
        if bursts and edge[0] - bursts[-1][-1][0] < burst_gap_ms:
            bursts[-1].append(edge)
        else:
            bursts.append([edge])
    return bursts


def transitions(bursts: list[list[Edge]]) -> list[tuple[list[Edge], bool | None]]:
    """Pair each burst with the stable state it ends in, or None when it returns to the prior state (a glitch)."""
    stable_state = False
    result = []
    for burst in bursts:
        final_state = burst[-1][1]
        result.append((burst, final_state if final_state != stable_state else None))
        stable_state = final_state
    return result


def keys_in_segment(path: str, segment: int) -> dict[tuple[int, int], list[Edge]]:
    """Return the edge series of every key in one boot segment."""
    segments, _ = read_segments(path)
    series_by_key: dict[tuple[int, int], list[Edge]] = collections.defaultdict(list)
    for milliseconds, key, pressed in segments[segment]:
        series_by_key[key].append((milliseconds, pressed))
    return series_by_key


def percentile(values: list[float], fraction: float) -> float:
    """Nearest-rank percentile; 0 for an empty list."""
    ordered = sorted(values)
    return ordered[min(len(ordered) - 1, int(fraction * len(ordered)))] if ordered else 0.0


def settle(path: str, segment: int, burst_gap_ms: float) -> None:
    """Print, per key, how long the signal chatters after a real press and a real release."""
    print(f"{'key':>5} {'presses':>8} {'press settle max/p99 (ms)':>27} {'release settle max/p99 (ms)':>29} "
          f"{'glitches':>9} {'min hold':>9} {'min gap':>8}")
    worst = {"press": (0.0, None), "release": (0.0, None)}
    undersampled = []
    for key, series in sorted(keys_in_segment(path, segment).items()):
        press_settle, release_settle, glitches = [], [], 0
        holds, gaps = [], []
        previous_end, previous_state = None, False
        for burst, final_state in transitions(split_bursts(series, burst_gap_ms)):
            duration = burst[-1][0] - burst[0][0]
            if final_state is None:
                glitches += 1
                continue
            (press_settle if final_state else release_settle).append(duration)
            if previous_end is not None:
                (holds if previous_state else gaps).append(burst[0][0] - previous_end)
            previous_end, previous_state = burst[-1][0], final_state
        for label, values in (("press", press_settle), ("release", release_settle)):
            if values and max(values) > worst[label][0]:
                worst[label] = (max(values), key)
        if len(press_settle) < 15:
            undersampled.append(f"{key[0]},{key[1]}({len(press_settle)})")
        print(
            f"{key[0]},{key[1]:<3} {len(press_settle):>8} "
            f"{max(press_settle, default=0):>14.1f}/{percentile(press_settle, 0.99):>9.1f} "
            f"{max(release_settle, default=0):>16.1f}/{percentile(release_settle, 0.99):>9.1f} "
            f"{glitches:>9} {min(holds, default=0):>8.1f}ms {min(gaps, default=0):>7.1f}ms"
        )
    print(f"\nworst press settle:   {worst['press'][0]:.1f} ms on key {worst['press'][1]}")
    print(f"worst release settle: {worst['release'][0]:.1f} ms on key {worst['release'][1]}")
    if undersampled:
        print(f"under 15 presses, too few to trust: {' '.join(undersampled)}")


def replay_debounce(series: list[Edge], press_ms: float, release_ms: float) -> tuple[int, int]:
    """Replay raw edges through an integrator debounce (assumed to match ZMK's); return (presses, releases)."""
    state, counter = False, 0.0
    presses = releases = 0
    for index, (start, raw) in enumerate(series):
        duration = series[index + 1][0] - start if index + 1 < len(series) else float("inf")
        if raw == state:
            counter = max(0.0, counter - duration)
            continue
        threshold = press_ms if raw else release_ms
        if counter + duration >= threshold:
            state, counter = raw, 0.0
            presses += raw
            releases += not raw
        else:
            counter += duration
    return presses, releases


def tune(path: str, segment: int, burst_gap_ms: float) -> None:
    """Find the smallest debounce pair whose replay yields exactly the real presses and releases of every key."""
    series_by_key = keys_in_segment(path, segment)
    truth = {}
    for key, series in series_by_key.items():
        states = [final for _, final in transitions(split_bursts(series, burst_gap_ms)) if final is not None]
        truth[key] = (sum(states), len(states) - sum(states))
    press_grid = [0, 1, 2, 3, 4, 5, 6, 8, 10, 12, 15]
    release_grid = [0, 2, 3, 5, 8, 10, 15, 20, 30, 40]
    print(f"{len(series_by_key)} keys, {sum(p for p, _ in truth.values())} real presses")
    print("errors = |replayed - real| presses + releases, summed over all keys\n")
    print(f"{'press':>5} | " + " ".join(f"rel={r:>2}" for r in release_grid))
    best = None
    for press_ms in press_grid:
        row = []
        for release_ms in release_grid:
            errors = 0
            for key, series in series_by_key.items():
                presses, releases = replay_debounce(series, press_ms, release_ms)
                errors += abs(presses - truth[key][0]) + abs(releases - truth[key][1])
            row.append(errors)
            if errors == 0 and best is None:
                best = (press_ms, release_ms)
        print(f"{press_ms:>5} | " + " ".join(f"{e:>6}" for e in row))
    print(f"\nsmallest zero-error pair (first in grid order): {best}" if best else "\nno zero-error pair in the grid")


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    subparsers = parser.add_subparsers(dest="command", required=True)
    capture_parser = subparsers.add_parser("capture")
    capture_parser.add_argument("--device", default=DEFAULT_DEVICE)
    capture_parser.add_argument("--out", default="keyprobe.log")
    analyze_parser = subparsers.add_parser("analyze")
    analyze_parser.add_argument("file")
    analyze_parser.add_argument("--key", default="1,3")
    analyze_parser.add_argument("--segment", type=int, default=-1)
    analyze_parser.add_argument("--bounce-ms", type=float, default=40)
    for name in ("settle", "tune"):
        sub = subparsers.add_parser(name)
        sub.add_argument("file")
        sub.add_argument("--segment", type=int, default=-1)
        sub.add_argument("--burst-gap-ms", type=float, default=20)
    arguments = parser.parse_args()
    if arguments.command == "capture":
        capture(device=arguments.device, out_path=arguments.out)
    elif arguments.command == "settle":
        settle(path=arguments.file, segment=arguments.segment, burst_gap_ms=arguments.burst_gap_ms)
    elif arguments.command == "tune":
        tune(path=arguments.file, segment=arguments.segment, burst_gap_ms=arguments.burst_gap_ms)
    else:
        analyze(path=arguments.file, focus=arguments.key, bounce_ms=arguments.bounce_ms, segment=arguments.segment)
