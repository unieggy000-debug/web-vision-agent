"""One-case, test-project-only redaction cleanup. Never prints field contents."""

from __future__ import annotations

import argparse
import json
from pathlib import Path
from urllib.parse import urlsplit

from supabase import create_client

from agent.orchestrate import ROOT, _env_values, validate_test_environment
from tools.security import redact_data, safe_url

TEST_HOST = "dqttwucfrdslviuljnkj.supabase.co"
CASE_ID = "case_20261110_2e3f8f8b4fbd"
CASE_URL = "https://www.raycast.com"
FIELDS = ("title", "url", "screenshots", "visual", "interaction", "frontend", "replication")


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--env-file", default=".env.batch-test")
    parser.add_argument("--execute", action="store_true")
    args = parser.parse_args()
    try:
        test_file = validate_test_environment(args.env_file)
        test = _env_values(test_file)
        prod = _env_values(ROOT / ".env")
        test_host = urlsplit(test.get("SUPABASE_URL") or "").hostname
        prod_host = urlsplit(prod.get("SUPABASE_URL") or "").hostname
        if test_host != TEST_HOST or test_host == prod_host:
            raise ValueError("Refusing cleanup outside the exact isolated test project.")
        client = create_client(test["SUPABASE_URL"], test["SUPABASE_KEY"])
        select = "id," + ",".join(FIELDS)
        rows = client.table("research_cases").select(select).eq("id", CASE_ID).limit(1).execute().data or []
        if len(rows) != 1 or rows[0].get("url") != CASE_URL:
            raise ValueError("Target case identity mismatch; no changes made.")
        row = rows[0]
        cleaned = {field: (safe_url(row[field], keep_public_query=True) if field == "url"
                           else redact_data(row.get(field))) for field in FIELDS}
        changes = {field: cleaned[field] for field in FIELDS if cleaned[field] != row.get(field)}
        if args.execute and changes:
            client.table("research_cases").update(changes).eq("id", CASE_ID).eq("url", CASE_URL).execute()
        verified = None
        if args.execute:
            after = client.table("research_cases").select(select).eq("id", CASE_ID).limit(1).execute().data or []
            verified = len(after) == 1 and all(after[0].get(field) == cleaned[field] for field in FIELDS)
            if not verified:
                raise RuntimeError("Post-update verification failed.")
        print(json.dumps({"project": "isolated_test", "case_id": CASE_ID,
                          "mode": "execute" if args.execute else "dry_run",
                          "changed_fields": sorted(changes), "verified_clean": verified}, ensure_ascii=False))
    except Exception as exc:
        # Exception messages from API clients may contain request URLs or headers.
        print(json.dumps({"ok": False, "error_type": type(exc).__name__}))
        raise SystemExit(1) from None


if __name__ == "__main__":
    main()
