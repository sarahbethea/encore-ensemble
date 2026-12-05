"""
Print the episodic summaries Encore has stored for ENCORE_USER_ID, newest first. Read-only.

    python show_memory.py

Useful for Workbook B ("paste one stored episodic summary"). Memory holds personal data:
don't put this output on screen in class, and don't commit it.
"""

import json

from dotenv import load_dotenv

load_dotenv()

import encore    # noqa: E402  (reads ENCORE_USER_ID from .env)
import episodic  # noqa: E402


def main() -> None:
    collection = episodic._get_collection()
    records = collection.get(where={"user_id": encore.ENCORE_USER_ID}, include=["metadatas"])

    # Pair each id with its metadata, then sort newest first.
    entries = list(zip(records["ids"], records["metadatas"]))
    entries.sort(key=lambda entry: entry[1]["timestamp"], reverse=True)

    print(f"{len(entries)} episodic summaries for '{encore.ENCORE_USER_ID}'\n")
    for record_id, metadata in entries:
        if metadata.get("first_timestamp", metadata["timestamp"]) != metadata["timestamp"]:
            merged_note = "  (merged from more than one session)"
        else:
            merged_note = ""
        print(f"=== {metadata['date']}   quality: {metadata['quality']}   id: {record_id[:8]}{merged_note}")
        summary = json.loads(metadata["summary_json"])
        print(json.dumps(summary, indent=2))
        print()


if __name__ == "__main__":
    main()
