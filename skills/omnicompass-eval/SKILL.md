---
name: omnicompass-eval
description: Plan, run, resume, and score OmniCompass VL or AV evaluations for TG, SG, QA, and optional Spatiotemporal Grounding (STG). Use for API and self-hosted models, prompt export, scoring saved predictions, or selecting an LMMs-Eval, EvalScope, or VLMEvalKit adapter.
---

# OmniCompass evaluation

Use the official [toolkit](https://github.com/PolyU-VCLab/OmniCompass) for
prompts and scoring. Locate the checkout containing `run.sh` and
`code/release_tools.py`. An installed skill can live elsewhere. Read the
checkout's README, record the commit and local changes, and inspect
`bash run.sh --help` and `python code/release_tools.py --help`.
For a framework request, start with [Framework adapters](#framework-adapters).

## Select tasks and count requests

Use the same selection for `bash run.sh`, `release_tools.py prompts`, and
`release_tools.py score`. The table assumes a full track and `--setting both`.

| Requested tasks | Native CLI | VL requests | AV requests |
| --- | --- | ---: | ---: |
| Default core benchmark | omit `--tasks` or use `--tasks TG,SG,QA` | 4,920 | 1,440 |
| Spatiotemporal grounding alone | `--tasks STG` | 1,640 | 480 |
| All four | `--tasks TG,SG,STG,QA` | 6,560 | 1,920 |

Use a comma-separated subset for other selections. Choose `--track VL` or
`--track AV` per run. A single setting (`text` or `text_image`) halves the
counts. Only `both` supports paired cross-specification consistency (CS).
If the checkout lacks STG, locate a compatible version for a new run and
keep the original checkout for resuming previous runs.

For a subset, repeat `--video-id` for each selected video. Check that each ID
belongs to the track. Count distinct `(question_id, setting)` pairs via
`prompts` before inference. For example, with `DATA_ROOT` pointing to the
metadata directory, this exports two AV requests without reading media or
calling a model. Choose fresh output filenames for both export and scoring.

```bash
python code/release_tools.py prompts --data "$DATA_ROOT" \
  --track AV --tasks STG --setting both --video-id oc_516 \
  --out av-stg-prompts.jsonl
```

The frozen `questions.jsonl` contains TG, SG, and QA. The toolkit derives
one STG question per selected SG question, reusing its video and reference.
Keep the derived `question_id` ending in `--stg`. Its `source_question_id`
links to the SG record. Never merge the two predictions. SG supplies the
event interval. STG withholds it and asks for both event times and boxes.
Keep the video duration and sampled frame timestamps in the input. Never
send labels or a whole annotation record to a model.

## Prepare the run

- Resolve the model ID, endpoint, track, tasks, settings, sampling, audio,
  output budget, concurrency, and output directory from the request and any
  existing run. Show the planned command and request count before paid
  inference. Respect existing authorization and any requested confirmation.
  Setup alone does not authorize inference or model weight downloads.
- Use Bash and Python 3.12+ on Linux, macOS, or WSL2. Install
  `requirements-api.txt` in the client environment. Check imports of `av`,
  `PIL`, and `requests`. Activate it or set `PYTHON` to the absolute client
  interpreter for `run.sh`. Use a separate environment for GPU serving.
- Reuse verified media. For missing data, follow the `omnicompass-dataset`
  skill in the selected [Hugging Face](https://huggingface.co/datasets/VCLab-PolyU/OmniCompass)
  or [ModelScope](https://modelscope.cn/datasets/liuxuyang16/OmniCompass)
  repository. Run `python code/release_tools.py validate --data "$DATA_ROOT"`
  on metadata, then `verify` on the extracted data with the same video IDs.
  Subset extraction retains all annotations. STG needs no new download.
- For inference, point `DATA_ROOT` to the extracted root. Configure `API_BASE`,
  `MODEL_ID`, and the key variable selected by `--api-key-env` (default
  `OMNICOMPASS_API_KEY`). Keep secrets out of commands, files, logs and reports.
  Use HTTPS for remote endpoints or forward to loopback through SSH.
- The native runner uses Chat Completions. Check support for interleaved
  timestamps and images, context length, and the full output budget. For a
  local model, follow its deployment guide or the README's Qwen3.5 example.
  Check GPU resources before serving. For Text+Image allow one extra image
  beyond the frame count, e.g. 65 images for 64 frames. With FPS sampling,
  check the longest prepared input.
- For audio, verify `input_audio` support together with images and the full
  audio duration. Run `"${FFMPEG_BINARY:-ffmpeg}" -version` and check
  `-encoders` for `libmp3lame`. The runner caches complete MP3 audio from the
  original MP4 on its original timeline. Use `--audio-cache-dir` if needed.

## Preserve the protocol

- `--audio auto` uses vision for VL and vision plus audio for AV. Send
  timestamp/frame pairs, enabled audio, the reference image for `text_image`,
  then the prompt. `text` retains the track's video and audio evidence.
  Treat explicit `--audio on` or `off` as a separate modality experiment.
  Never drop audio, timestamps, videos, or references to fit a server.
- Choose one of `--nframe` (uniform frame indices) or `--fps` (sampling
  cadence). Sample the full video even for SG. Preserve decoded timestamps,
  the requested frame budget, prompts, and original media.
- New runs default to 32,768 tokens shared by reasoning and the final answer,
  and a 1,200-second read timeout. Record actual sampling, generation, retry,
  and server settings. Match historical settings when reproducing a run.
- For supported Qwen endpoints use `--thinking-api chat_template` with vLLM
  or `--thinking-api enable_thinking` with DashScope. Either enables thinking
  by default. Add `--thinking off` to disable it. Without a toggle, `auto`
  preserves the provider default. Verify endpoint support on an authorized
  probe. Score only the final answer and retain reasoning metadata separately.

## Run and resume

For a fresh preflight, prepare one selected video without a key or model calls.
This example uses AV STG. Adapt the selection and sampling to the actual run.

```bash
bash run.sh --data "$DATA_ROOT" --api-base "$API_BASE" --model "$MODEL_ID" \
  --track AV --tasks STG --setting both --video-id oc_516 --nframe 64 \
  --cache-dir .cache/frames --output outputs/preflight-av-stg --max-requests 0
```

Expect exit 2, `INCOMPLETE`, `input_receipts.json`, and
`scores.json` with `run.new_api_calls` equal to zero. Investigate exceptions
or missing receipts. This checks local preparation only. Without a video
selection, even `--max-requests 0` prepares media for the whole track.

For authorized inference remove the zero-call limit. Use a separate output
directory for each configuration, including a different task or video selection.
For an untested endpoint, check a small probe for transport, accepted media,
and parseable answers before expanding. Count probes against the agreed budget.
A positive `--max-requests` limits pending jobs but prepares the entire
selection. Keeping that selection and removing the cap allows a full resume.

- Use `--resume` with matching `run_config.json`, code hashes, and
  `input_receipts.json`. Preserve the original environment and record the
  model deployment revision when known. Never edit receipts or copy subset
  predictions to bypass the checks. Avoid competing writers on outputs and
  shared caches.
- Check `progress.json`, `run.log`, and the current process. After diagnosing
  authentication, quota, modality, or persistent transport errors, use bounded
  retries for unfinished requests. Preserve completed responses and terminal
  refusals. Do not rerun low-scoring answers or change budgets on resume.

## Score and report

For external inference, retain one final prediction per `(question_id, setting)`
with `raw_output` and any error, refusal, finish, and retry metadata. See
`code/omnicompass_public_adapter.py` and `code/run_eval.py`. Deduplicate retry
history before offline scoring. For the two exported requests above, run

```bash
python code/release_tools.py score --data "$DATA_ROOT" \
  --track AV --tasks STG --setting both --video-id oc_516 \
  --predictions av-stg-predictions.jsonl --out av-stg-scores.json
```

Check `tracks[track].complete` and the expected IDs. For native runs also check
exit status, `progress.json`, `scores.json`, and `scores.csv`. Transport errors
leave the run incomplete. Content-policy refusals are excluded. Completed
unparseable or empty answers score zero, including budget exhaustion. A
parseable truncated answer retains its score. Never score unfinished reasoning.

- TG uses temporal IoU, SG averages the two endpoint box IoUs, and QA uses
  accuracy. The core Overall and Overall CS use TG, SG, and QA only.
- STG expects `start_time` and `end_time` in seconds within the video, with
  start before end, and `start_bbox` and `end_bbox` in full-frame
  `[x1, y1, x2, y2]` coordinates normalized to 0–1000. For each answer,
  multiply temporal IoU by mean endpoint box IoU to obtain JGS. Average the
  individual products. CS-STG averages the lower JGS in each eligible pair.
- Report STG m_tIoU, m_sIoU and JGS by setting. Read CS and eligible pairs on
  the JGS row. JSON and CSV scores use 0–1, the CLI table uses 0–100.
  `code/export_hf_results.py` requires a full core-only run with both settings
  and the default modality. Keep STG results separate from that export.

Report the model, track, tasks, settings, sampling, completion counts,
exclusions, scores, and paths. Label partial results, offline replay, and
preflight checks accurately. Keep uploads separate from evaluation.

## Framework adapters

Use the installed adapter's documentation, environment, cache, and resume
options. Verify support before selecting a task. Use the OmniCompass CLI for
STG when the chosen adapter lacks it and the user permits changing runners.
Check the pinned dataset revision and transfer size before automatic downloads.

- [LMMs-Eval](https://github.com/EvolvingLMMs-Lab/lmms-eval/blob/main/lmms_eval/tasks/omnicompass/README.md)
  uses `--tasks omnicompass_vl` or `--tasks omnicompass_av`. Append `_tg`,
  `_sg`, or `_qa` to a group name for a single task. Set `OMNICOMPASS_DATA`
  to the extracted root and `OMNICOMPASS_VIDEO_IDS` for a subset. Check
  audio support for AV. Keep the response cache stable across restarts.
- [EvalScope](https://evalscope.readthedocs.io/en/latest/benchmarks/omnicompass_vl.html)
  uses `--datasets omnicompass_vl` with TG, SG, and QA subsets. Set
  `dataset_args["omnicompass_vl"]["extra_params"]["media_dir"]` to the root
  containing `videos/` and `references/`. For a full run follow the adapter's
  frame-cache instructions for `oc_581` and `oc_779` at the requested frame count.
- For VLMEvalKit check that the installed checkout includes the adapter.
  Follow its documented `run.py --config` workflow if supported. Verify the
  current attempt's status and coverage before reporting completion.
