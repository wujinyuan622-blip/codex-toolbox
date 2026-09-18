"""Forced-align approved script segments with WhisperX."""

import argparse
import json
from pathlib import Path


def main(argv=None) -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--audio", required=True)
    parser.add_argument("--segments-json", required=True)
    parser.add_argument("--language", required=True)
    parser.add_argument("--device", required=True)
    parser.add_argument("--output", required=True)
    args = parser.parse_args(argv)

    import whisperx

    timing_document = json.loads(
        Path(args.segments_json).read_text(encoding="utf-8")
    )
    segments = [
        {
            "text": segment["text"],
            "start": segment["start_us"] / 1_000_000,
            "end": segment["end_us"] / 1_000_000,
        }
        for segment in timing_document["segments"]
    ]
    audio = whisperx.load_audio(args.audio)
    model, metadata = whisperx.load_align_model(
        language_code=args.language, device=args.device,
    )
    result = whisperx.align(
        segments, model, metadata, audio, args.device,
        return_char_alignments=False,
    )
    aligned = result.get("word_segments")
    if aligned is None:
        aligned = [
            word
            for segment in result["segments"]
            for word in segment.get("words", [])
        ]
    words = [
        {
            "word": word["word"],
            "start": word["start"],
            "end": word["end"],
            "score": word["score"],
        }
        for word in aligned
    ]
    Path(args.output).write_text(
        json.dumps({"words": words}, indent=2, ensure_ascii=False) + "\n",
        encoding="utf-8",
    )


if __name__ == "__main__":
    main()
