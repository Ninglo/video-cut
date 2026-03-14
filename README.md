# video-cut

Portable command-line tooling for script-aligned rough cuts on talking-head videos.

## What it does

`video-cut` keeps the mechanical part of talking-head editing simple:

1. `transcribe.py` extracts audio, uploads it to a private TOS bucket, and gets a timestamped transcript from Volcengine ASR.
2. An AI assistant reviews the transcript against the source script and produces a `cuts.json` file.
3. `cut.py` removes the rejected ranges and renders a rough cut.

The included skill definition in `.claude/skills/video-cut/SKILL.md` describes the review workflow in detail.

## Requirements

- Python 3.9+
- `ffmpeg` and `ffprobe` on `PATH` (or `FFMPEG_BIN` / `FFPROBE_BIN`)
- `tosutil` on `PATH` (or `TOSUTIL_BIN`)
- A Volcengine ASR app ID + token
- A private TOS bucket that `tosutil` is already configured to access

## Setup

```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
cp .env.example .env
```

Fill in `.env` with at least:

```dotenv
VOLC_APP_ID=your_volcengine_app_id
VOLC_TOKEN=your_volcengine_access_token
TOS_BUCKET=your-private-tos-bucket
TOS_PREFIX=video-cut-tmp
```

Optional overrides:

- `FFMPEG_BIN`
- `FFPROBE_BIN`
- `TOSUTIL_BIN`
- `VIDEO_CUT_INFO_FILE` if you prefer to load bucket/region defaults from a local note file

## Usage

### 1) Transcribe a video

```bash
python transcribe.py raw.MOV -o transcript.json
```

Output format:

```json
{
  "result": {
    "utterances": [
      {
        "start_time": 1200,
        "end_time": 3800,
        "text": "大家好",
        "words": [
          { "text": "大家", "start_time": 1200, "end_time": 1500 },
          { "text": "好", "start_time": 1500, "end_time": 1800 }
        ]
      }
    ]
  }
}
```

Timestamps in the transcript are milliseconds.

### 2) Generate a cut list

Have an assistant compare the transcript to the source script and produce:

```json
[
  {"start": 5.2, "end": 7.8},
  {"start": 23.1, "end": 25.0}
]
```

Timestamps in `cuts.json` are seconds.

### 3) Render the rough cut

```bash
python cut.py raw.MOV --remove cuts.json -o raw_cut.MOV
```

`cut.py` inverts the remove-list into keep-segments, re-encodes each kept segment for frame accuracy, then concatenates them.

### Utility: trim a short preview

```bash
python cut.py raw.MOV --trim 15 -o preview.MOV
```

## Notes

- The ASR API needs a temporary HTTP-accessible audio URL; `transcribe.py` uploads the extracted audio to TOS, creates a presigned URL, submits it to ASR, then deletes the object.
- The project intentionally does not ship sample footage, local credentials, machine-specific config, or vendor binaries.
- This repo is focused on the core workflow only: transcription, cut execution, and skill instructions.
