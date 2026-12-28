"""The runs query must not lean on the planner's statistics: no joins, so every
step is a lookup by id, however stale the tables' numbers are."""

from __future__ import annotations

from datetime import UTC, datetime

from sqlalchemy import event, true

from app.models import PrintJob
from app.models.enums import ArchiveFetchState, ArchiveResult, PrintJobOrigin, PrintJobState
from app.models.library import Print
from app.models.printing import PrintArchive
from app.services import print_match


async def test_runs_reads_one_table_at_a_time(db_session):
    job = PrintJob(origin=PrintJobOrigin.EXTERNAL, state=PrintJobState.FINISHED)
    db_session.add(job)
    await db_session.flush()
    archive = PrintArchive(
        print_job_id=job.id,
        result=ArchiveResult.COMPLETED,
        fetch_state=ArchiveFetchState.DONE,
        created_at=datetime(2026, 1, 1, tzinfo=UTC),
    )
    db_session.add(archive)
    await db_session.flush()
    # a reprint folded into the archive, and the archive's own run
    again = PrintJob(origin=PrintJobOrigin.EXTERNAL, state=PrintJobState.FINISHED)
    db_session.add(again)
    await db_session.flush()
    when = datetime(2025, 1, 1, tzinfo=UTC)
    db_session.add(Print(archive_id=archive.id, print_job_id=again.id, printed_at=when))
    db_session.add(Print(print_job_id=job.id, printed_at=datetime(2024, 1, 1, tzinfo=UTC)))
    await db_session.commit()

    sent: list[str] = []
    engine = db_session.bind.sync_engine

    def record(conn, cursor, statement, *args) -> None:
        sent.append(statement.upper())

    event.listen(engine, "before_cursor_execute", record)
    try:
        found = await print_match.runs(db_session, true())
    finally:
        event.remove(engine, "before_cursor_execute", record)
    assert [r.created_at.year for r in found] == [2026, 2025]
    assert sent and not [s for s in sent if " JOIN " in s]
