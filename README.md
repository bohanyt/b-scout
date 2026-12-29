# B-Scout

**Turn raw footage into timestamped evidence for editors and AI agents.**

B-Scout is a small local engine with one job: **what text was on screen, and when**. It is a proof of concept. Other apps can use its output, for example as word hints for transcribing a meeting.

```
pip install -e .
bscout video.mp4 out.jsonl                 # every text, even if shown for one frame
bscout video.mp4 out.jsonl --min-show 5    # meetings and slides: much less OCR
```

Each output line is one text with its start, end, position and score. Every frame gets a cheap change check, and OCR (RapidOCR with PP-OCR models) only runs on the parts that changed. Everything runs on your computer. OCR takes most of the time: on a laptop CPU, busy screens can take longer than the video itself.

## Documentation

- [Documentation index](docs/README.md).
- [Product purpose](docs/PRODUCT.md).
- [Architecture and timing](docs/ARCHITECTURE.md).
- [Privacy](docs/PRIVACY.md).
- [Contribution boundaries](AGENTS.md).

## Principles

Preserve source timing and short-lived evidence; keep source media read-only; separate observations from OCR/editorial interpretation; preserve repeated occurrences; keep raw user media private.

Project coordination, current development status and private runtime reports are maintained in the owner workspace. This repository contains source, reproducible test inputs and public documentation.

Independent repository, not a fork. Repository material is MIT-licensed; third-party software/model/media licensing remains separate.
