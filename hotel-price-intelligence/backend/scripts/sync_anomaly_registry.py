# Replays the anomaly registry event log into the operational database
from __future__ import annotations

import argparse
import json
import os
import sys
from datetime import datetime, timezone
from pathlib import Path

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from app.core.database import get_db_connection
from app.scraper.anomaly_registry_lib import (
    DEFAULT_REGISTRY_PATH,
    OBSERVATION_FINGERPRINT_QUERY,
    RegistryError,
    SourceIdentityError,
    event_payload_sha256,
    load_registry,
    local_member_checksum,
    observation_fingerprint,
    parse_iso_utc,
    registry_file_sha256,
    require_source_identity,
    validate_events,
    verify_db_matches_event_log,
)
from reconcile_anomaly_projection import (
    compute_active_resolution_checksum,
    compute_anomaly_projection_checksum,
)


def verify_and_prepare_local_members(cursor, members: list[dict], this_source: str) -> list[dict]:
    local = [m for m in members if m["source_code"] == this_source]
    prepared = []
    for m in local:
        cursor.execute(OBSERVATION_FINGERPRINT_QUERY, (m["source_record_id"],))
        row = cursor.fetchone()
        if row is None:
            raise RegistryError(
                f"record_id={m['source_record_id']} (source_code={this_source}) KHONG TON TAI trong "
                f"DB nay - khong the materialize. Neu day la lan dau chay tren DB nay, kiem tra lai "
                f"dung DB/dung run da duoc quet chua."
            )
        actual_fp = observation_fingerprint(row)
        if actual_fp != m["source_record_sha256"]:
            raise RegistryError(
                f"record_id={m['source_record_id']} TON TAI nhung fingerprint KHONG KHOP evidence "
                f"goc trong registry (mong {m['source_record_sha256']}, thuc te {actual_fp}) - co the "
                f"do DB bi reset/reseed va record_id bi tai su dung cho quan sat khac. KHONG "
                f"materialize - can review lai thu cong truoc khi retry."
            )
        prepared.append({**m, "_row": row})
    return prepared


def refresh_projection_for_records(cursor, record_ids: list[int], is_anomaly: bool) -> None:
    if not record_ids:
        return
    for start in range(0, len(record_ids), 5000):
        chunk = record_ids[start:start + 5000]
        placeholders = ",".join(["%s"] * len(chunk))
        cursor.execute(
            f"UPDATE price_observations SET is_anomaly=%s WHERE record_id IN ({placeholders})",
            (is_anomaly, *chunk),
        )


def find_payload_drifted_events(events: list[dict], applied_rows: dict[str, str]) -> list[dict]:
    return [
        ev for ev in events
        if ev["event_id"] in applied_rows and event_payload_sha256(ev) != applied_rows[ev["event_id"]]
    ]


def _require_rowcount(cursor, expected: int, context: str) -> None:
    if cursor.rowcount != expected:
        raise RegistryError(
            f"{context}: mong {expected} dong bi anh huong, thuc te {cursor.rowcount} - "
            f"dung, khong tiep tuc (defense-in-depth rowcount check)."
        )


def _insert_decision(cursor, review_id, ev, state, member_count, member_checksum, now):
    cursor.execute(
        """
        INSERT INTO anomaly_review_decisions
          (review_id, decision, reason_code, rationale, evidence_json, reviewer, decided_at,
           state, member_count, member_checksum, created_at)
        VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)
        """,
        (
            review_id, ev["decision"], ev["reason_code"], ev["rationale"],
            json.dumps(ev.get("evidence", {}), ensure_ascii=False), ev["reviewer"],
            ev["decided_at"], state, member_count, member_checksum, now,
        ),
    )


def _reject_overlapping_activate(cursor, this_source: str, record_ids: list[int], review_id: str) -> None:
    if not record_ids:
        return
    placeholders = ",".join(["%s"] * len(record_ids))
    cursor.execute(
        f"SELECT source_record_id, review_id FROM anomaly_review_resolutions "
        f"WHERE source_code=%s AND source_record_id IN ({placeholders})",
        (this_source, *record_ids),
    )
    conflicts = cursor.fetchall()
    if conflicts:
        detail = ", ".join(f"record={c['source_record_id']}->review={c['review_id']}" for c in conflicts)
        raise RegistryError(
            f"activate review_id={review_id}: {len(conflicts)} record DA co resolution active tro "
            f"toi review khac ({detail}) - khong the activate chong len, can retract/supersede "
            f"review cu truoc."
        )


def apply_event(cursor, ev: dict, this_source: str, now: datetime) -> int:
    action = ev["action"]
    review_id = ev["review_id"]
    ev = {**ev, "decided_at": parse_iso_utc(ev["decided_at"])}

    if action == "activate":
        prepared = verify_and_prepare_local_members(cursor, ev.get("members", []), this_source)
        record_ids = [m["source_record_id"] for m in prepared]
        _reject_overlapping_activate(cursor, this_source, record_ids, review_id)
        _insert_decision(cursor, review_id, ev, "active", len(prepared), local_member_checksum(prepared), now)
        for m in prepared:
            cursor.execute(
                "INSERT INTO anomaly_review_members "
                "(review_id, source_code, source_record_id, source_record_sha256, materialized_at) "
                "VALUES (%s,%s,%s,%s,%s)",
                (review_id, this_source, m["source_record_id"], m["source_record_sha256"], now),
            )
            cursor.execute(
                "INSERT INTO anomaly_review_resolutions "
                "(source_code, source_record_id, review_id, resolved_at) VALUES (%s,%s,%s,%s)",
                (this_source, m["source_record_id"], review_id, now),
            )
        refresh_projection_for_records(cursor, record_ids, ev["decision"] == "exclude_from_train")
        return len(prepared)

    if action == "supersede":
        old_review_id = ev["supersedes_review_id"]
        cursor.execute(
            "SELECT source_record_id FROM anomaly_review_members WHERE review_id=%s AND source_code=%s",
            (old_review_id, this_source),
        )
        old_local_ids = [r["source_record_id"] for r in cursor.fetchall()]
        prepared = verify_and_prepare_local_members(cursor, ev.get("members", []), this_source)
        prepared_ids = {m["source_record_id"] for m in prepared}
        if prepared_ids != set(old_local_ids):
            raise RegistryError(
                f"supersede review_id={review_id}: member local moi khong khop het voi member local "
                f"cua review cu '{old_review_id}' - vi pham rang buoc giu nguyen member set."
            )

        cursor.execute(
            "UPDATE anomaly_review_decisions SET state='superseded', superseded_by_review_id=%s "
            "WHERE review_id=%s AND state='active'",
            (review_id, old_review_id),
        )
        _require_rowcount(cursor, 1, f"supersede {old_review_id}: UPDATE state cu sang superseded")

        if not old_local_ids:
            _insert_decision(cursor, review_id, ev, "active", 0, local_member_checksum([]), now)
            return 0

        _insert_decision(cursor, review_id, ev, "active", len(prepared), local_member_checksum(prepared), now)
        record_ids = []
        for m in prepared:
            cursor.execute(
                "INSERT INTO anomaly_review_members "
                "(review_id, source_code, source_record_id, source_record_sha256, materialized_at) "
                "VALUES (%s,%s,%s,%s,%s)",
                (review_id, this_source, m["source_record_id"], m["source_record_sha256"], now),
            )
            cursor.execute(
                "UPDATE anomaly_review_resolutions SET review_id=%s, resolved_at=%s "
                "WHERE source_code=%s AND source_record_id=%s AND review_id=%s",
                (review_id, now, this_source, m["source_record_id"], old_review_id),
            )
            _require_rowcount(
                cursor, 1,
                f"supersede {old_review_id}->{review_id}: UPDATE resolution record={m['source_record_id']}"
                f" (khong con tro toi '{old_review_id}' - co the da bi doi boi thao tac khac)",
            )
            record_ids.append(m["source_record_id"])
        refresh_projection_for_records(cursor, record_ids, ev["decision"] == "exclude_from_train")
        return len(prepared)

    if action == "retract":
        target = ev["retracts_review_id"]
        cursor.execute(
            "SELECT source_record_id FROM anomaly_review_members WHERE review_id=%s AND source_code=%s",
            (target, this_source),
        )
        local_ids = [r["source_record_id"] for r in cursor.fetchall()]
        cursor.execute(
            "UPDATE anomaly_review_decisions SET state='retracted' WHERE review_id=%s AND state='active'",
            (target,),
        )
        _require_rowcount(cursor, 1, f"retract {target}: UPDATE state sang retracted")

        if local_ids:
            placeholders = ",".join(["%s"] * len(local_ids))
            cursor.execute(
                f"DELETE FROM anomaly_review_resolutions "
                f"WHERE source_code=%s AND review_id=%s AND source_record_id IN ({placeholders})",
                (this_source, target, *local_ids),
            )
            _require_rowcount(
                cursor, len(local_ids),
                f"retract {target}: DELETE resolutions (mot vai record co the da tro toi review khac "
                f"qua supersede - retract khong duoc dung nham vao chung)",
            )
            refresh_projection_for_records(cursor, local_ids, False)
        return len(local_ids)

    raise RegistryError(f"action khong duoc ho tro: {action!r}")


def main() -> None:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    parser = argparse.ArgumentParser()
    parser.add_argument("--source-code", required=True)
    parser.add_argument("--registry-file", type=Path, default=DEFAULT_REGISTRY_PATH)
    parser.add_argument("--apply", action="store_true", help="Ghi that; mac dinh chi validate + dry list, khong ghi gi.")
    args = parser.parse_args()

    data, raw = load_registry(args.registry_file)
    file_hash = registry_file_sha256(raw)
    events = validate_events(data)
    print(f"registry_file_sha256: {file_hash}")
    print(f"declared_sources: {data['declared_sources']}")
    print(f"tong so event trong file: {len(events)}")

    with get_db_connection() as conn:
        cursor = conn.cursor(dictionary=True)
        try:
            require_source_identity(cursor, args.source_code)
        except SourceIdentityError as exc:
            cursor.close()
            raise SystemExit(str(exc)) from exc

        if not args.apply:
            cursor.execute(
                "SELECT event_id, event_payload_sha256 FROM anomaly_registry_events_applied ORDER BY sequence_no"
            )
            applied_rows = {r["event_id"]: r["event_payload_sha256"] for r in cursor.fetchall()}
            pending = [e for e in events if e["event_id"] not in applied_rows]
            drifted = find_payload_drifted_events(events, applied_rows)
            print(f"Da apply truoc do: {len(applied_rows)} event. Con {len(pending)} event CHUA apply.")
            if drifted:
                print(
                    f"CANH BAO: {len(drifted)} event DA apply truoc do nhung noi dung file HIEN TAI "
                    f"khac voi luc apply (vi pham append-only, --apply se raise ngay khi gap):"
                )
                for e in drifted:
                    print(f"  - {e['event_id']} (sequence {e['sequence']})")
            print("Dry run - khong ghi gi. Chay lai voi --apply.")
            cursor.close()
            return

        now = datetime.now(timezone.utc).replace(tzinfo=None)
        cursor.execute(
            """
            INSERT INTO anomaly_registry_sync_runs
              (source_code, registry_file_sha256, started_at, status, expected_event_count)
            VALUES (%s,%s,%s,'running',%s)
            """,
            (args.source_code, file_hash, now, len(events)),
        )
        conn.commit()
        sync_id = cursor.lastrowid

        applied_through = None
        try:
            for ev in events:
                seq = ev["sequence"]
                event_id = ev["event_id"]
                payload_hash = event_payload_sha256(ev)

                cursor.execute(
                    "SELECT event_payload_sha256 FROM anomaly_registry_events_applied WHERE event_id=%s",
                    (event_id,),
                )
                existing = cursor.fetchone()
                if existing is not None:
                    if existing["event_payload_sha256"] != payload_hash:
                        raise RegistryError(
                            f"event_id='{event_id}' (sequence {seq}) DA duoc apply truoc do voi noi "
                            f"dung KHAC - event da publish khong duoc sua (vi pham append-only)."
                        )
                    applied_through = seq
                    continue

                member_count = apply_event(cursor, ev, args.source_code, now)
                cursor.execute(
                    """
                    INSERT INTO anomaly_registry_events_applied
                      (event_id, sequence_no, event_payload_sha256, action, review_id, member_count, applied_at)
                    VALUES (%s,%s,%s,%s,%s,%s,%s)
                    """,
                    (event_id, seq, payload_hash, ev["action"], ev["review_id"], member_count, now),
                )
                conn.commit()
                applied_through = seq
                print(f"  [{seq}/{len(events)}] {event_id} ({ev['action']}) -> {member_count} record local")

            mismatch_errors = verify_db_matches_event_log(cursor, events, args.source_code)
            if mismatch_errors:
                detail = "\n  - ".join(mismatch_errors[:20])
                more = f"\n  ... va {len(mismatch_errors) - 20} loi khac" if len(mismatch_errors) > 20 else ""
                raise RegistryError(
                    f"Sau khi replay het event, DB KHONG khop voi event log ({len(mismatch_errors)} "
                    f"loi) - dung, khong danh dau success:\n  - {detail}{more}"
                )

            active_checksum = compute_active_resolution_checksum(cursor, args.source_code)
            projection_checksum = compute_anomaly_projection_checksum(cursor)
            cursor.execute(
                """
                UPDATE anomaly_registry_sync_runs
                SET status='success', finished_at=%s, applied_through_sequence=%s,
                    active_resolution_checksum=%s, anomaly_projection_checksum=%s
                WHERE sync_id=%s
                """,
                (datetime.now(timezone.utc).replace(tzinfo=None), applied_through,
                 active_checksum, projection_checksum, sync_id),
            )
            conn.commit()
            print(f"\nSync THANH CONG. applied_through_sequence={applied_through}")
            print(f"active_resolution_checksum: {active_checksum}")
            print(f"anomaly_projection_checksum: {projection_checksum}")
        except Exception as exc:
            conn.rollback()
            cursor2 = conn.cursor()
            cursor2.execute(
                "UPDATE anomaly_registry_sync_runs SET status='failed', finished_at=%s, "
                "applied_through_sequence=%s, error_message=%s WHERE sync_id=%s",
                (datetime.now(timezone.utc).replace(tzinfo=None), applied_through, str(exc), sync_id),
            )
            conn.commit()
            cursor2.close()
            cursor.close()
            raise
        cursor.close()


if __name__ == "__main__":
    main()
