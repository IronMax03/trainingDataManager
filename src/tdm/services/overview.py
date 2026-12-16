"""Read-only summaries. Only the identity dialog requests personal data."""

from dataclasses import dataclass
from decimal import Decimal

from tdm.services.session import Session, one


@dataclass(frozen=True)
class Recording:
    id: int
    patient: int
    seconds: Decimal
    hz: int
    channels: int
    age: int | None
    seizures: int


@dataclass(frozen=True)
class Patient:
    id: int
    sex: str
    recordings: int
    seizures: int
    seconds: Decimal


@dataclass(frozen=True)
class Dashboard:
    patients: int
    recordings: int
    hours: Decimal
    seizures: int
    windows: int
    positive: int
    recent: list[Recording]


# Count annotations before joining so a recording's duration is counted only once.
RECORDINGS = """
    SELECT r.recording_id, r.patient_id, r.duration_s, r.sample_rate_hz, r.n_channels, r.age_years,
           (SELECT count(*) FROM public.seizure_annotation s WHERE s.recording_id = r.recording_id)
    FROM public.recording r
"""


def dashboard(session: Session) -> Dashboard:
    totals = one(session.conn.execute("""
        SELECT (SELECT count(*) FROM public.patient),
               (SELECT count(*) FROM public.recording),
               (SELECT coalesce(sum(duration_s), 0) / 3600 FROM public.recording),
               (SELECT count(*) FROM public.seizure_annotation),
               count(*), count(*) FILTER (WHERE is_seizure)
        FROM public.window_label
    """))
    recent = session.conn.execute(RECORDINGS + " ORDER BY recording_id DESC LIMIT 20")
    return Dashboard(*totals, [Recording(*row) for row in recent])


def patients(session: Session) -> list[Patient]:
    rows = session.conn.execute("""
        WITH counts AS (
            SELECT recording_id, count(*) AS seizures FROM public.seizure_annotation GROUP BY recording_id
        )
        SELECT p.patient_id, p.sex, count(r.recording_id), coalesce(sum(c.seizures), 0)::bigint,
               coalesce(sum(r.duration_s), 0)
        FROM public.patient p
        LEFT JOIN public.recording r USING (patient_id)
        LEFT JOIN counts c USING (recording_id)
        GROUP BY p.patient_id ORDER BY p.patient_id
    """)
    return [Patient(*row) for row in rows]


def details(session: Session, patient_id: int) -> tuple[list[Recording], list[tuple]]:
    rows = session.conn.execute(RECORDINGS + " WHERE patient_id = %s ORDER BY recording_id", [patient_id])
    annotations = session.conn.execute("""
        SELECT s.recording_id, s.start_s, s.end_s
        FROM public.seizure_annotation s JOIN public.recording r USING (recording_id)
        WHERE r.patient_id = %s ORDER BY s.recording_id, s.start_s
    """, [patient_id])
    return [Recording(*row) for row in rows], annotations.fetchall()
