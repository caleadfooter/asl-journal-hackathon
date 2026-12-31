"""Put the small public clip and one real, saved API result into demo/.

Make the small clip first (Windows): powershell -ExecutionPolicy Bypass -File shrink_clip.ps1

    python build_demo.py --model iris.5.glance --consent-public
"""
import argparse
import json
import shutil
import sys
from datetime import datetime, timezone

import signspeak

DEMO = signspeak.ROOT / "demo"


def public_result(raw):
    """Only what the page shows. File, job and segment IDs stay out."""
    if raw.get("stand_in") or raw.get("object") != "sign.translation" or raw.get("status") != "completed":
        sys.exit("Refused: this is not a completed result from the Sign-Speak API.")
    return {"model": raw["model"], "text": raw["text"],
            "completed": datetime.fromtimestamp(raw["completed_at"], timezone.utc).isoformat(),
            "segments": [{k: s[k] for k in ("start", "end", "text")} for s in raw.get("segments") or []]}


def main():
    parser = argparse.ArgumentParser(description="Build the public replay page.")
    parser.add_argument("--model", choices=signspeak.MODELS, required=True)
    parser.add_argument("--consent-public", action="store_true",
                        help="the signer agrees that this clip may be shown publicly")
    args = parser.parse_args()
    if not args.consent_public:
        sys.exit("Nothing built. Add --consent-public once the signer agrees to a public video.")
    clip = signspeak.sample_clip()
    small = signspeak.ROOT / "data" / "public" / "sample.mp4"
    if not small.exists():
        sys.exit("Make the small copy first: powershell -ExecutionPolicy Bypass -File shrink_clip.ps1")
    raw = signspeak.read_json(signspeak.run_folder(clip) / f"{args.model}.json")
    if raw is None:
        sys.exit("No saved result for this clip and model. Run signspeak.py first.")
    result = public_result(raw)
    for old in DEMO.glob("sample.*"):
        old.unlink()
    result["video"] = "sample.mp4"
    shutil.copyfile(small, DEMO / "sample.mp4")
    signspeak.scrub(DEMO / "sample.mp4")
    (DEMO / "result.js").write_text(
        "window.DEMO_RESULT = " + json.dumps(result, indent=2) + ";\n", encoding="utf-8")
    print("demo/ is ready. Host the whole folder, including", result["video"], "(Git ignores the video).")


if __name__ == "__main__":
    main()
