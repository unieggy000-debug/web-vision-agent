"""Read-only Supabase verification for one normalized research-case URL."""

from __future__ import annotations

import argparse
import json
import sys
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from tools.memory import TABLE, get_supabase, normalize_url


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--url", required=True)
    parser.add_argument("--label", required=True)
    args = parser.parse_args()

    target = normalize_url(args.url)
    rows = (
        get_supabase()
        .table(TABLE)
        .select("id,title,url,embedding,created_at")
        .execute()
        .data
        or []
    )
    matches = []
    for row in rows:
        if normalize_url(str(row.get("url") or "")) != target:
            continue
        matches.append(
            {
                "id": row.get("id"),
                "title": row.get("title"),
                "url": row.get("url"),
                "embedding_present": bool(row.get("embedding")),
                "created_at": row.get("created_at"),
            }
        )

    payload = {
        "label": args.label,
        "checked_at": datetime.now().astimezone().isoformat(timespec="seconds"),
        "target_normalized_url": target,
        "total_visible_cases": len(rows),
        "match_count": len(matches),
        "matches": matches,
        "read_only": True,
    }
    out_dir = ROOT / "reports" / "diagnostics" / "baseline_v0_1"
    out_dir.mkdir(parents=True, exist_ok=True)
    out = out_dir / f"db_verify_{args.label}.json"
    out.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps(payload, ensure_ascii=False, indent=2))
    print("RESULT_PATH", out)


if __name__ == "__main__":
    main()
