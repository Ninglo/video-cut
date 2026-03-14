#!/usr/bin/env python3
"""Video cutting tool using FFmpeg.

Usage:
  python cut.py input.mov --trim 15 -o output.mov
  python cut.py input.mov --remove cuts.json -o output.mov

cuts.json format: [{"start": 5.2, "end": 7.8}, ...]
"""

import argparse
import json
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path


def resolve_binary(env_var, default_name):
    candidate = os.environ.get(env_var, default_name)
    expanded = os.path.expanduser(candidate)

    if os.path.sep in expanded:
        if os.path.exists(expanded):
            return expanded
    else:
        resolved = shutil.which(expanded)
        if resolved:
            return resolved

    raise RuntimeError(f"Could not find `{candidate}`. Set {env_var} to override.")


def get_duration(video_path):
    ffprobe = resolve_binary("FFPROBE_BIN", "ffprobe")
    cmd = [ffprobe, "-v", "quiet", "-print_format", "json", "-show_format", video_path]
    result = subprocess.run(cmd, capture_output=True, text=True, check=True)
    return float(json.loads(result.stdout)["format"]["duration"])


def trim(input_path, duration, output_path):
    ffmpeg = resolve_binary("FFMPEG_BIN", "ffmpeg")
    cmd = [ffmpeg, "-y", "-i", input_path, "-t", str(duration), "-c", "copy", output_path]
    subprocess.run(cmd, check=True, capture_output=True)
    print(f"Trimmed to {duration}s → {output_path}")


def load_segments(json_path):
    with open(json_path, "r", encoding="utf-8") as handle:
        raw_segments = json.load(handle)

    if not isinstance(raw_segments, list):
        raise RuntimeError("cuts JSON must be a list of {start, end} objects.")

    normalized = []
    for index, segment in enumerate(raw_segments):
        if not isinstance(segment, dict):
            raise RuntimeError(f"Segment #{index} must be an object.")

        try:
            start = float(segment["start"])
            end = float(segment["end"])
        except (KeyError, TypeError, ValueError) as exc:
            raise RuntimeError(
                f"Segment #{index} must contain numeric `start` and `end` values."
            ) from exc

        if start < 0 or end <= start:
            raise RuntimeError(f"Segment #{index} has an invalid range: {start} → {end}.")

        normalized.append({"start": start, "end": end})

    normalized.sort(key=lambda item: item["start"])

    merged = []
    for segment in normalized:
        if not merged or segment["start"] > merged[-1]["end"] + 0.01:
            merged.append(segment.copy())
            continue

        merged[-1]["end"] = max(merged[-1]["end"], segment["end"])

    return merged


def remove_segments(input_path, segments, output_path):
    """Remove time segments via per-segment extraction plus concat."""
    ffmpeg = resolve_binary("FFMPEG_BIN", "ffmpeg")
    total = get_duration(input_path)

    keep_segments = []
    cursor = 0.0
    for segment in segments:
        if segment["start"] > cursor + 0.01:
            keep_segments.append((cursor, min(segment["start"], total)))
        cursor = max(cursor, segment["end"])

    if cursor < total - 0.01:
        keep_segments.append((cursor, total))

    keep_segments = [segment for segment in keep_segments if segment[1] - segment[0] > 0.01]
    if not keep_segments:
        raise RuntimeError("Nothing remains after removing all requested segments.")

    segment_count = len(keep_segments)
    kept_duration = sum(end - start for start, end in keep_segments)
    tmpdir = tempfile.mkdtemp(prefix="vc_seg_")
    print(f"Extracting {segment_count} keep-segments ({kept_duration:.1f}s) ...")

    try:
        rendered_segments = []
        for index, (start, end) in enumerate(keep_segments, start=1):
            seg_path = os.path.join(tmpdir, f"seg_{index:04d}.mp4")
            rendered_segments.append(seg_path)
            duration = end - start
            cmd = [
                ffmpeg,
                "-y",
                "-hide_banner",
                "-loglevel",
                "error",
                "-ss",
                str(start),
                "-i",
                input_path,
                "-t",
                str(duration),
                "-c:v",
                "h264_videotoolbox",
                "-b:v",
                "35M",
                "-c:a",
                "aac",
                "-b:a",
                "192k",
                seg_path,
            ]
            print(f"  [{index}/{segment_count}] {start:.2f}–{end:.2f} ({duration:.2f}s)")
            result = subprocess.run(cmd, capture_output=True, text=True)
            if result.returncode != 0:
                raise RuntimeError(f"Segment render failed: {result.stderr[-300:]}")

        list_path = os.path.join(tmpdir, "concat.txt")
        with open(list_path, "w", encoding="utf-8") as handle:
            for seg_path in rendered_segments:
                handle.write(f"file '{Path(seg_path).as_posix()}'\n")

        print(f"Concatenating {segment_count} segments ...")
        cmd = [
            ffmpeg,
            "-y",
            "-hide_banner",
            "-loglevel",
            "error",
            "-f",
            "concat",
            "-safe",
            "0",
            "-i",
            list_path,
            "-c",
            "copy",
            output_path,
        ]
        result = subprocess.run(cmd, capture_output=True, text=True)
        if result.returncode != 0:
            raise RuntimeError(f"Concat failed: {result.stderr[-300:]}")
    finally:
        shutil.rmtree(tmpdir, ignore_errors=True)

    total_removed = sum(segment["end"] - segment["start"] for segment in segments)
    print(f"Removed {len(segments)} segment(s) ({total_removed:.2f}s) → {output_path}")


def main():
    parser = argparse.ArgumentParser(description="Video cutting tool")
    parser.add_argument("input", help="Input video file")
    parser.add_argument("-o", "--output", help="Output file (default: auto-named)")
    group = parser.add_mutually_exclusive_group(required=True)
    group.add_argument("--trim", type=float, metavar="SECONDS", help="Keep only the first N seconds")
    group.add_argument("--remove", metavar="JSON_FILE", help="JSON file with segments to remove")
    args = parser.parse_args()

    if not os.path.exists(args.input):
        print(f"Error: {args.input} not found", file=sys.stderr)
        sys.exit(1)

    if not args.output:
        base, ext = os.path.splitext(args.input)
        suffix = f"_trim{int(args.trim)}s" if args.trim else "_cut"
        args.output = f"{base}{suffix}{ext}"

    try:
        if args.trim is not None:
            trim(args.input, args.trim, args.output)
            return

        segments = load_segments(args.remove)
        remove_segments(args.input, segments, args.output)
    except (RuntimeError, subprocess.CalledProcessError) as exc:
        print(f"Error: {exc}", file=sys.stderr)
        sys.exit(1)


if __name__ == "__main__":
    main()
