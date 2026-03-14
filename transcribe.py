#!/usr/bin/env python3
"""Transcription tool using Volcengine ASR.

Workflow:
  1. Extract audio from video (ffmpeg → mp3, 16kHz mono)
  2. Upload mp3 to TOS via tosutil
  3. Generate a presigned GET URL for the object
  4. Submit the ASR task to Volcengine using that URL
  5. Poll until complete (5s interval, 15min timeout)
  6. Delete the temp object from TOS
  7. Save the timestamped transcript to JSON

Required env vars:
  VOLC_APP_ID, VOLC_TOKEN, TOS_BUCKET

Optional env vars:
  TOS_PREFIX                  — object prefix, defaults to `video-cut-tmp`
  FFMPEG_BIN                  — overrides `ffmpeg`
  TOSUTIL_BIN                 — overrides `tosutil`
  VIDEO_CUT_INFO_FILE         — optional local note file for bucket defaults
"""

import argparse
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
import uuid

import requests
from dotenv import load_dotenv

SUBMIT_URL = "https://openspeech.bytedance.com/api/v3/auc/bigmodel/submit"
QUERY_URL = "https://openspeech.bytedance.com/api/v3/auc/bigmodel/query"
SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))

load_dotenv(os.path.join(SCRIPT_DIR, ".env"))

POLL_INTERVAL = 5
MAX_POLLS = 180  # 15 minutes


def _headers(task_id, include_sequence=False):
    headers = {
        "X-Api-App-Key": os.environ["VOLC_APP_ID"],
        "X-Api-Access-Key": os.environ["VOLC_TOKEN"],
        "X-Api-Resource-Id": "volc.bigasr.auc",
        "X-Api-Request-Id": task_id,
        "Content-Type": "application/json",
    }
    if include_sequence:
        headers["X-Api-Sequence"] = "-1"
    return headers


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


def extract_audio(video_path, output_path):
    """Extract audio from video as mono 16kHz MP3."""
    ffmpeg = resolve_binary("FFMPEG_BIN", "ffmpeg")
    cmd = [
        ffmpeg,
        "-y",
        "-i",
        video_path,
        "-vn",
        "-ar",
        "16000",
        "-ac",
        "1",
        "-f",
        "mp3",
        output_path,
    ]
    subprocess.run(cmd, check=True, capture_output=True)


def load_tos_defaults():
    defaults = {}
    info_file = os.environ.get("VIDEO_CUT_INFO_FILE")
    if not info_file or not os.path.exists(info_file):
        return defaults

    with open(info_file, "r", encoding="utf-8") as handle:
        lines = [line.strip() for line in handle if line.strip()]

    for index, line in enumerate(lines):
        if line == "桶" and index + 1 < len(lines):
            defaults["bucket"] = lines[index + 1]
            break

    for line in lines:
        if re.fullmatch(r"cn-[a-z0-9-]+", line):
            defaults["region"] = line
            break

    for line in lines:
        if line.startswith("外网：tos-cn-"):
            defaults["endpoint"] = line.split("外网：", 1)[1]
            break

    return defaults


def get_tos_settings():
    defaults = load_tos_defaults()
    bucket = os.environ.get("TOS_BUCKET") or defaults.get("bucket")
    if not bucket:
        raise RuntimeError("TOS bucket not configured. Set TOS_BUCKET or provide VIDEO_CUT_INFO_FILE.")
    prefix = os.environ.get("TOS_PREFIX", "video-cut-tmp").strip("/")
    return {"bucket": bucket, "prefix": prefix}


def run_tosutil(*args):
    tosutil = resolve_binary("TOSUTIL_BIN", "tosutil")
    result = subprocess.run(
        [tosutil, *args],
        capture_output=True,
        text=True,
    )
    if result.returncode != 0:
        raise RuntimeError(
            f"tosutil {' '.join(args)} failed (rc={result.returncode}):\n"
            f"  stderr: {result.stderr[:1000]}\n"
            f"  stdout: {result.stdout[:1000]}"
        )
    return result.stdout


def tos_upload_and_presign(audio_path, bucket, key):
    object_path = f"tos://{bucket}/{key}"
    run_tosutil("cp", audio_path, object_path)
    output = run_tosutil("presign", object_path)
    for line in reversed(output.splitlines()):
        line = line.strip()
        if line.startswith("http://") or line.startswith("https://"):
            return line
    raise RuntimeError(f"Unable to parse presign URL from tosutil output:\n{output[:1000]}")


def tos_delete(bucket, key):
    object_path = f"tos://{bucket}/{key}"
    tosutil = resolve_binary("TOSUTIL_BIN", "tosutil")
    subprocess.run(
        [tosutil, "rm", object_path, "-f"],
        capture_output=True,
        text=True,
    )


def submit_task(audio_url, task_id):
    body = {
        "audio": {
            "format": "mp3",
            "url": audio_url,
        },
        "request": {
            "model_name": "bigmodel",
            "enable_itn": True,
            "enable_punc": True,
            "show_utterances": True,
        },
    }
    response = requests.post(
        SUBMIT_URL,
        headers=_headers(task_id, include_sequence=True),
        json=body,
        timeout=30,
    )
    status = response.headers.get("X-Api-Status-Code")
    if status != "20000000":
        raise RuntimeError(f"Submit failed: {status} — {response.headers.get('X-Api-Message')}")


def query_result(task_id):
    response = requests.post(
        QUERY_URL,
        headers=_headers(task_id),
        json={},
        timeout=30,
    )
    status = response.headers.get("X-Api-Status-Code")
    message = response.headers.get("X-Api-Message", "")
    body = response.json() if response.content else None
    return status, message, body


def transcribe(video_path, output_path):
    task_id = str(uuid.uuid4())
    tos_settings = get_tos_settings()
    prefix = tos_settings["prefix"]
    bucket = tos_settings["bucket"]
    key = f"{prefix}/{task_id}.mp3" if prefix else f"{task_id}.mp3"
    audio_url = None

    try:
        with tempfile.TemporaryDirectory() as tmpdir:
            audio_path = os.path.join(tmpdir, "audio.mp3")

            print("Extracting audio...")
            extract_audio(video_path, audio_path)
            size_kb = os.path.getsize(audio_path) // 1024
            print(f"  Audio extracted ({size_kb} KB)")

            print("Uploading to TOS...")
            audio_url = tos_upload_and_presign(audio_path, bucket, key)
            print(f"  Uploaded → tos://{bucket}/{key}")

        print(f"Submitting ASR task (id: {task_id})...")
        submit_task(audio_url, task_id)
        print("  Submitted. Polling for result", end="", flush=True)

        result = None
        for _ in range(MAX_POLLS):
            time.sleep(POLL_INTERVAL)
            status, message, body = query_result(task_id)
            if status == "20000000":
                result = body
                print(" done.")
                break
            if status in ("20000001", "20000002"):
                print(".", end="", flush=True)
                continue
            raise RuntimeError(f"ASR error: status={status}, message={message!r}")
        else:
            raise RuntimeError("Timed out waiting for ASR result (15min)")
    finally:
        if audio_url:
            print("\nCleaning up TOS object...")
            tos_delete(bucket, key)

    with open(output_path, "w", encoding="utf-8") as handle:
        json.dump(result, handle, ensure_ascii=False, indent=2)

    utterances = result.get("result", {}).get("utterances", [])
    duration_ms = result.get("audio_info", {}).get("duration", 0)
    print(f"Saved {len(utterances)} utterances ({duration_ms / 1000:.1f}s) → {output_path}")


def main():
    parser = argparse.ArgumentParser(description="Transcribe video using Volcengine ASR")
    parser.add_argument("input", help="Input video or audio file")
    parser.add_argument(
        "-o",
        "--output",
        default="transcript.json",
        help="Output JSON file (default: transcript.json)",
    )
    args = parser.parse_args()

    if not os.path.exists(args.input):
        print(f"Error: file not found: {args.input}", file=sys.stderr)
        sys.exit(1)

    for key in ("VOLC_APP_ID", "VOLC_TOKEN"):
        if not os.environ.get(key):
            print(f"Error: {key} not set. Check your .env file.", file=sys.stderr)
            sys.exit(1)

    try:
        transcribe(args.input, args.output)
    except (RuntimeError, requests.RequestException, subprocess.CalledProcessError) as exc:
        print(f"Error: {exc}", file=sys.stderr)
        sys.exit(1)


if __name__ == "__main__":
    main()
