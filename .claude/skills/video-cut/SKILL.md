---
name: video-cut
description: "Transcribe, edit, and execute publication-ready cuts on a talking-head video"
user_invocable: true
---

# Video Smart-Cut Skill

You are orchestrating a **publication-ready** editing pipeline for 口播 (talking-head) videos. The user writes a script first, then records free-form. Your job: transcribe, edit the text to publication quality, get approval, execute.

## Core principle

**You are editing TEXT, not video.** The script is your reference for what the speaker intended to say. The transcript is what they actually said. Your job is to select the cleanest spoken rendition of each intended sentence, using **word-level timestamps** for precision. The video cuts are just the execution mechanism.

You have full editorial authority: remove hesitations (呃/啊/嗯), false starts, repeated phrases, stutters, off-script tangents, redundant content, and excessive pauses. The goal is a video that can be published directly.

Two default biases apply unless the user overrides them:
- **Prefer the later take.** If the speaker re-recorded or restarted a sentence, assume the later rendition is better unless it is clearly worse.
- **Bias toward over-cutting.** If uncertain, cut more aggressively; losing a marginal sentence is better than leaving obviously redundant or messy material.

**Hard process gate:** after generating the review documents in Step 4, stop and wait for the user's review. Do **not** execute Step 6 until the user has explicitly approved the kept-content draft.

## Prerequisites

- Run from a checkout of the `video-cut` toolkit repository.
- Install the Python dependencies from `requirements.txt`.
- Provide `VOLC_APP_ID`, `VOLC_TOKEN`, and `TOS_BUCKET` via `.env` or shell env.
- Ensure `ffmpeg`, `ffprobe`, and `tosutil` are available on `PATH` (or configure `FFMPEG_BIN`, `FFPROBE_BIN`, and `TOSUTIL_BIN`).

## Inputs

Arguments passed after `/video-cut`:
- First arg: path to the raw video file (e.g. `raw.MOV`)
- Second arg: path to the script text file (e.g. `script.md`)

If either is missing, ask the user before proceeding.

## Working directory & environment

Run commands from the repository root with your virtualenv activated.

## Pipeline

### Step 1 — Transcribe

Run:
```
python transcribe.py <video> -o /tmp/vc_transcript.json
```

This takes a few minutes (ASR polling). Keep the user informed. When done, read `/tmp/vc_transcript.json`.

The transcript structure:
```json
{
  "result": {
    "utterances": [
      {
        "start_time": 1200,
        "end_time": 3800,
        "text": "大家好...",
        "words": [
          { "text": "大家", "start_time": 1200, "end_time": 1500 },
          { "text": "好", "start_time": 1500, "end_time": 1800 }
        ]
      }
    ]
  }
}
```

Timestamps are in **milliseconds**. Words with `start_time: -1` are spaces/punctuation (skip them for timing).

### Step 2 — Read the script

Read the script file. Understand the intended structure, content flow, and key points. This is your editorial reference.

### Step 3 — Build word-level keep-list via Python script

This is the core editorial step. **Write a Python script** (`/tmp/vc_edit.py`) that encodes all decisions and generates outputs programmatically. This is far more reliable than manual timestamp wrangling.

#### Script architecture

```python
decisions = {
    0: "keep",
    1: [(18, 31), (33, 36)],
    2: "cut",
}
```

Each utterance gets one of three decision types:
- `"keep"` — keep the entire utterance
- `"cut"` — remove the entire utterance
- `[(start_wi, end_wi), ...]` — keep only these word-index ranges (inclusive)

#### Editorial decision categories

1. **CUT entire utterance** when:
   - Off-script tangent
   - Exact duplicate of a previous utterance
   - Complete false start replaced by a better later take
   - Abandoned fragment

2. **PARTIAL keep** when:
   - Fillers appear mid-sentence
   - The speaker restarts mid-sentence
   - The speaker stutters or repeats a word
   - The speaker trails off before the next utterance cleanly restarts

3. **KEEP entire utterance** when:
   - The take is clean and matches the script closely
   - The imperfections are natural spoken-language variations

#### Getting word indices

To determine the correct word indices for partial edits, inspect only the utterances that need partial editing:

```python
for wi, word in enumerate(utterance["words"]):
    if word["start_time"] != -1:
        print(f'w{wi}: "{word["text"]}" ({word["start_time"]}-{word["end_time"]})')
```

#### Building keep-segments from decisions

For each utterance:
- `keep` → keep from the first real word start to the last real word end
- `cut` → skip the utterance entirely
- partial ranges → emit one keep-segment per kept word range

#### Gap handling and transitions

- Merge segments closer than 300ms
- For keep→keep transitions with gaps > 500ms, add 150ms padding on each side of the cut
- Cut leading silence if it exceeds 500ms
- Trim trailing silence with 300ms padding

### Step 4 — Generate review documents

The Python script should produce three outputs:

- `/tmp/vc_cuts.json` — cut segments in seconds for `cut.py`
- `/tmp/vc_raw_annotated.md` — full transcript with cut regions struck through
- `/tmp/vc_kept_content.md` — kept text only, stitched into readable prose with `→ ✂️ →` at join points

Ask the user: **"Read the kept content — does the flow work? Any sections to adjust?"**

This review step is mandatory. Do not render the video yet.

### Step 5 — Refine

If the user wants changes, update the decisions dict in the Python script and re-run.

### Step 6 — Execute

Once approved, run:
```
python cut.py <video> --remove /tmp/vc_cuts.json -o <video_basename>_cut.<ext>
```

Report the output filename, total time removed, and final duration.
