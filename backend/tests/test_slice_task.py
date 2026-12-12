"""Tests for `app.tasks.slicing.slice_file` (P6 Task 5): the sliced output
becomes a new File on the source file's revision, with the retry rule for
`SlicerError`/`SlicerUnavailable`/validation failures."""

from __future__ import annotations

from pathlib import Path

import pytest
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models.enums import BlobFormat, BlobKind, Fanout, ProfileKind, QueueState
from app.models.library import File, Model, PrintQueueEntry, Revision
from app.models.slicing import PrintRecipe, SlicerProfile
from app.services.slicer_client import SlicerError, SlicerUnavailable
from app.tasks import base, slicing

pytestmark = pytest.mark.usefixtures("data_dir")


class FakeSlicerClient:
    """Duck-types `SlicerClient.slice` for the task: returns a fixed byte
    payload, or raises whatever `side_effect` is given."""

    def __init__(self, result: bytes | None = None, side_effect: Exception | None = None):
        self.result = result
        self.side_effect = side_effect
        self.calls = 0

    def close(self) -> None:

        pass

    def slice(self, **kwargs) -> bytes:
        self.calls += 1
        self.seen = kwargs
        if self.side_effect is not None:
            raise self.side_effect
        assert self.result is not None
        return self.result


def _seed(
    session: Session, *, plate: int | None = 1, printer_model: str = "Bambu Lab A1 mini"
) -> PrintQueueEntry:
    model = Model(slug="dotc-part-1", name="DotC Part 1")
    session.add(model)
    session.flush()
    revision = Revision(model_id=model.id, number=1, dir_name="rev-001")
    session.add(revision)
    session.flush()
    model.current_revision_id = revision.id

    source_bytes = b"fake-3mf-source-bytes"
    from blake3 import blake3

    digest = blake3(source_bytes).hexdigest()
    from app.models.library import Blob

    blob = Blob(hash=digest, size=len(source_bytes), kind=BlobKind.MESH, format=BlobFormat.THREEMF)
    session.add(blob)
    session.flush()
    source_file = File(
        revision_id=revision.id,
        blob_hash=digest,
        rel_path="DotC Part 1.3mf",
        storage_path="x",
        verified_at=None,
    )
    session.add(source_file)
    session.flush()

    printer_profile = SlicerProfile(
        name="Printer", kind=ProfileKind.PRINTER, printer_model=printer_model, data={}
    )
    process_profile = SlicerProfile(name="Process", kind=ProfileKind.PROCESS, data={})
    filament_profile = SlicerProfile(name="Filament", kind=ProfileKind.FILAMENT, data={})
    session.add_all([printer_profile, process_profile, filament_profile])
    session.flush()

    recipe = PrintRecipe(
        name="My Recipe",
        printer_profile_id=printer_profile.id,
        process_profile_id=process_profile.id,
        filament_profile_ids=[filament_profile.id],
        bed_type="textured_pei",
        options={},
        fanout=Fanout.SINGLE,
    )
    session.add(recipe)
    session.flush()

    entry = PrintQueueEntry(
        model_id=model.id,
        position=1,
        file_id=source_file.id,
        recipe_id=recipe.id,
        plate=plate,
        state=QueueState.SLICING,
    )
    session.add(entry)
    session.commit()
    return entry


def _write_project_3mf(dest: Path, cfg: dict | None = None) -> None:
    import json
    import zipfile

    cfg = {"layer_height": "0.2", "nozzle_diameter": ["0.4"], **(cfg or {})}
    with zipfile.ZipFile(dest, "w") as zf:
        zf.writestr("Metadata/project_settings.config", json.dumps(cfg))


@pytest.fixture(autouse=True)
def _verify_source_blob(data_dir: Path, monkeypatch: pytest.MonkeyPatch):
    """`derivatives.fetch_blob_to_temp` requires a verified File row AND a
    real backend to read the bytes from -- stub both so the task's `_slice`
    can fetch the (fake) source model without a real storage backend."""
    from app.services import derivatives

    def _fake_fetch(session, settings, blob_hash, dest_dir, suffix):
        dest = dest_dir / f"blob{suffix}"
        dest.write_bytes(b"fake-3mf-source-bytes")
        return dest

    monkeypatch.setattr(derivatives, "fetch_blob_to_temp", _fake_fetch)
    yield


@pytest.mark.usefixtures("migrated_db")
def test_slice_success_ready(monkeypatch: pytest.MonkeyPatch, sliced_3mf_bytes: bytes):
    with base.sync_session() as session:
        entry = _seed(session)
        entry_id = entry.id

    fake_client = FakeSlicerClient(result=sliced_3mf_bytes)
    monkeypatch.setattr(slicing, "client_from_config", lambda cfg: fake_client)

    slicing.slice_file(entry_id)

    with base.sync_session() as session:
        refreshed = session.get(PrintQueueEntry, entry_id)
        assert refreshed.state == QueueState.READY
        assert refreshed.sliced_file_id is not None
        new_file = session.get(File, refreshed.sliced_file_id)
        assert new_file.rel_path == f"DotC Part 1 - My Recipe (q{entry_id} p1).gcode.3mf"
        source_file = session.get(File, refreshed.file_id)
        assert new_file.revision_id == source_file.revision_id


@pytest.mark.usefixtures("migrated_db")
def test_file_settings_slice_sends_no_process_profile(
    monkeypatch: pytest.MonkeyPatch, sliced_3mf_bytes: bytes
):
    with base.sync_session() as session:
        entry = _seed(session)
        entry.slice_options = {"file_settings": True}
        session.commit()
        entry_id = entry.id

    from app.services import derivatives

    def _fetch_project(session, settings, blob_hash, dest_dir, suffix):
        dest = dest_dir / f"blob{suffix}"
        _write_project_3mf(dest)
        return dest

    monkeypatch.setattr(derivatives, "fetch_blob_to_temp", _fetch_project)
    fake_client = FakeSlicerClient(result=sliced_3mf_bytes)
    monkeypatch.setattr(slicing, "client_from_config", lambda cfg: fake_client)
    slicing.slice_file(entry_id)

    assert fake_client.seen["process_profile"] is None
    with base.sync_session() as session:
        refreshed = session.get(PrintQueueEntry, entry_id)
        assert refreshed.state == QueueState.READY
        new_file = session.get(File, refreshed.sliced_file_id)
        assert new_file.rel_path == (
            f"DotC Part 1 - My Recipe, file settings (q{entry_id} p1).gcode.3mf"
        )


@pytest.mark.usefixtures("migrated_db")
def test_slice_failure_retries_then_fails(monkeypatch: pytest.MonkeyPatch):
    with base.sync_session() as session:
        entry = _seed(session)
        entry_id = entry.id

    fake_client = FakeSlicerClient(side_effect=SlicerError("boom"))
    monkeypatch.setattr(slicing, "client_from_config", lambda cfg: fake_client)

    for expected_attempts in (1, 2, 3):
        with base.sync_session() as session:
            session.execute(
                PrintQueueEntry.__table__.update()
                .where(PrintQueueEntry.id == entry_id)
                .values(state=QueueState.SLICING.value)
            )
            session.commit()
        slicing.slice_file(entry_id)
        with base.sync_session() as session:
            refreshed = session.get(PrintQueueEntry, entry_id)
            assert refreshed.attempts == expected_attempts
            if expected_attempts < 3:
                assert refreshed.state == QueueState.WAITING
            else:
                assert refreshed.state == QueueState.FAILED


@pytest.mark.usefixtures("migrated_db")
def test_unavailable_no_attempt(monkeypatch: pytest.MonkeyPatch):
    with base.sync_session() as session:
        entry = _seed(session)
        entry_id = entry.id

    fake_client = FakeSlicerClient(side_effect=SlicerUnavailable("down"))
    monkeypatch.setattr(slicing, "client_from_config", lambda cfg: fake_client)

    slicing.slice_file(entry_id)

    with base.sync_session() as session:
        refreshed = session.get(PrintQueueEntry, entry_id)
        assert refreshed.attempts == 0
        assert refreshed.state == QueueState.WAITING
        assert refreshed.last_error == "down"


@pytest.mark.usefixtures("migrated_db")
def test_plate_zero_means_all_plates_and_stores_plate_one(
    monkeypatch: pytest.MonkeyPatch, sliced_3mf_bytes: bytes
):
    # 0 = "all plates" on the wire (Orca `--slice 0`); the stored result is plate 1.
    with base.sync_session() as session:
        entry_id = _seed(session, plate=0).id

    monkeypatch.setattr(
        slicing, "client_from_config", lambda cfg: FakeSlicerClient(result=sliced_3mf_bytes)
    )
    slicing.slice_file(entry_id)

    with base.sync_session() as session:
        refreshed = session.get(PrintQueueEntry, entry_id)
        assert refreshed.sliced_file_id is not None, refreshed.last_error


@pytest.mark.usefixtures("migrated_db")
def test_plate_missing_fails(monkeypatch: pytest.MonkeyPatch, sliced_3mf_bytes: bytes):
    with base.sync_session() as session:
        entry = _seed(session, plate=2)  # fixture 3mf only has plate 1
        entry_id = entry.id

    fake_client = FakeSlicerClient(result=sliced_3mf_bytes)
    monkeypatch.setattr(slicing, "client_from_config", lambda cfg: fake_client)

    slicing.slice_file(entry_id)

    with base.sync_session() as session:
        refreshed = session.get(PrintQueueEntry, entry_id)
        assert refreshed.attempts == 1
        assert refreshed.sliced_file_id is None
        assert "plate" in refreshed.last_error


@pytest.mark.usefixtures("migrated_db")
def test_reslice_never_deletes_existing_file_referenced_by_a_job(
    monkeypatch: pytest.MonkeyPatch, sliced_3mf_bytes: bytes
):
    """C1: two separate queue entries slicing the same source+recipe must
    never delete each other's sliced File -- the first one may already be
    referenced by a PrintJob."""
    from app.models.enums import PrinterKind, PrintJobState
    from app.models.printing import Printer, PrintJob

    with base.sync_session() as session:
        entry_a = _seed(session)
        entry_a_id = entry_a.id
        model_id, file_id, recipe_id, plate = (
            entry_a.model_id,
            entry_a.file_id,
            entry_a.recipe_id,
            entry_a.plate,
        )
        entry_b = PrintQueueEntry(
            model_id=model_id,
            position=2,
            file_id=file_id,
            recipe_id=recipe_id,
            plate=plate,
            state=QueueState.SLICING,
        )
        session.add(entry_b)
        session.commit()
        entry_b_id = entry_b.id

    fake_client = FakeSlicerClient(result=sliced_3mf_bytes)
    monkeypatch.setattr(slicing, "client_from_config", lambda cfg: fake_client)
    slicing.slice_file(entry_a_id)

    with base.sync_session() as session:
        file_a_id = session.get(PrintQueueEntry, entry_a_id).sliced_file_id
        assert file_a_id is not None
        printer = Printer(
            name="P",
            kind=PrinterKind.BAMBU_LAN,
            host="h",
            serial="s",
            access_code_enc="x",
        )
        session.add(printer)
        session.flush()
        job = PrintJob(printer_id=printer.id, file_id=file_a_id, state=PrintJobState.FINISHED)
        session.add(job)
        session.commit()

    # A different sliced byte payload for the second entry -> a different
    # blob hash, so it's stored as its own new File, not deduped.
    fake_client_b = FakeSlicerClient(result=sliced_3mf_bytes + b"\x00")
    monkeypatch.setattr(slicing, "client_from_config", lambda cfg: fake_client_b)
    slicing.slice_file(entry_b_id)

    with base.sync_session() as session:
        file_b_id = session.get(PrintQueueEntry, entry_b_id).sliced_file_id
        assert file_b_id is not None
        assert file_b_id != file_a_id
        # Neither file was deleted -- the job's own file row still resolves.
        assert session.get(File, file_a_id) is not None
        assert session.get(File, file_b_id) is not None
        assert session.get(PrintJob, job.id).file_id == file_a_id


@pytest.mark.usefixtures("migrated_db")
def test_http_slice_call_holds_no_row_lock(
    monkeypatch: pytest.MonkeyPatch, sliced_3mf_bytes: bytes
):
    """I3: the row is claimed (CAS + timestamp) and the claim transaction
    committed BEFORE the HTTP slice call -- a concurrent writer touching the
    same row (e.g. `queue.move_entry`) must never block on it."""
    from sqlalchemy import text

    with base.sync_session() as session:
        entry = _seed(session)
        entry_id = entry.id

    probe: dict[str, bool] = {}

    class ProbingClient(FakeSlicerClient):
        def close(self) -> None:
            pass

        def slice(self, **kwargs) -> bytes:
            engine = base.get_sync_engine()
            with engine.connect() as conn:
                conn.execute(text("SET lock_timeout = '500ms'"))
                try:
                    conn.execute(
                        text("UPDATE print_queue SET last_error = 'probe' WHERE id = :id"),
                        {"id": entry_id},
                    )
                    conn.commit()
                    probe["blocked"] = False
                except Exception:
                    probe["blocked"] = True
            return super().slice(**kwargs)

    fake_client = ProbingClient(result=sliced_3mf_bytes)
    monkeypatch.setattr(slicing, "client_from_config", lambda cfg: fake_client)

    slicing.slice_file(entry_id)

    assert probe["blocked"] is False


@pytest.mark.usefixtures("migrated_db")
def test_result_discarded_if_entry_reset_during_slice(
    monkeypatch: pytest.MonkeyPatch, sliced_3mf_bytes: bytes
):
    """Re-review follow-up: if the entry is reset to `waiting` (e.g.
    `_reconcile`'s stale-slicing recovery, or a manual retry) while the HTTP
    slice is still running, the result must not be written back once it
    finally returns -- the entry's own current state wins."""
    with base.sync_session() as session:
        entry = _seed(session)
        entry_id = entry.id

    class ResettingClient(FakeSlicerClient):
        def close(self) -> None:
            pass

        def slice(self, **kwargs) -> bytes:
            with base.sync_session() as session:
                session.execute(
                    PrintQueueEntry.__table__.update()
                    .where(PrintQueueEntry.id == entry_id)
                    .values(state=QueueState.WAITING.value, slicing_started_at=None)
                )
                session.commit()
            return super().slice(**kwargs)

    fake_client = ResettingClient(result=sliced_3mf_bytes)
    monkeypatch.setattr(slicing, "client_from_config", lambda cfg: fake_client)

    slicing.slice_file(entry_id)

    with base.sync_session() as session:
        refreshed = session.get(PrintQueueEntry, entry_id)
        assert refreshed.state == QueueState.WAITING
        assert refreshed.sliced_file_id is None


@pytest.mark.usefixtures("migrated_db")
def test_slice_reuses_first_existing_file_when_hash_shared_by_two(
    monkeypatch: pytest.MonkeyPatch, sliced_3mf_bytes: bytes
):
    """Re-review follow-up: the existing-by-hash lookup must not raise when
    more than one File on the revision shares the same blob hash (no DB
    uniqueness on (revision_id, blob_hash), only on (revision_id,
    rel_path))."""
    from blake3 import blake3

    with base.sync_session() as session:
        entry = _seed(session)
        entry_id = entry.id
        source_file = session.get(File, entry.file_id)
        revision_id = source_file.revision_id

        digest = blake3(sliced_3mf_bytes).hexdigest()
        from app.models.enums import BlobFormat as _BlobFormat
        from app.models.library import Blob

        blob = session.get(Blob, digest)
        if blob is None:
            blob = Blob(
                hash=digest,
                size=len(sliced_3mf_bytes),
                kind=BlobKind.SLICED,
                format=_BlobFormat.GCODE_3MF,
            )
            session.add(blob)
            session.flush()

        dup_a = File(
            revision_id=revision_id,
            blob_hash=digest,
            rel_path="dup-a.gcode.3mf",
            storage_path="x",
            verified_at=None,
        )
        dup_b = File(
            revision_id=revision_id,
            blob_hash=digest,
            rel_path="dup-b.gcode.3mf",
            storage_path="x",
            verified_at=None,
        )
        session.add_all([dup_a, dup_b])
        session.commit()
        dup_a_id, dup_b_id = dup_a.id, dup_b.id

    fake_client = FakeSlicerClient(result=sliced_3mf_bytes)
    monkeypatch.setattr(slicing, "client_from_config", lambda cfg: fake_client)

    slicing.slice_file(entry_id)

    with base.sync_session() as session:
        refreshed = session.get(PrintQueueEntry, entry_id)
        assert refreshed.state == QueueState.READY
        assert refreshed.sliced_file_id in (dup_a_id, dup_b_id)


@pytest.mark.usefixtures("migrated_db")
def test_wrong_printer_model_fails(monkeypatch: pytest.MonkeyPatch, sliced_3mf_bytes: bytes):
    with base.sync_session() as session:
        entry = _seed(session, printer_model="Bambu Lab X1 Carbon")
        entry_id = entry.id

    fake_client = FakeSlicerClient(result=sliced_3mf_bytes)
    monkeypatch.setattr(slicing, "client_from_config", lambda cfg: fake_client)

    slicing.slice_file(entry_id)

    with base.sync_session() as session:
        refreshed = session.get(PrintQueueEntry, entry_id)
        assert refreshed.attempts == 1
        assert refreshed.sliced_file_id is None
        assert "printer_model" in refreshed.last_error


RANGE_MSG = "slicer returned 422: tree_support_wall_count: -1 not in range [0.000000,2.000000]"


class _Range422Once(FakeSlicerClient):
    def slice(self, **kwargs) -> bytes:
        if self.calls == 0:
            self.calls += 1
            self.seen = kwargs
            raise SlicerError("x", 422, RANGE_MSG)
        return super().slice(**kwargs)


def _set_process_data(data: dict) -> None:
    with base.sync_session() as session:
        p = session.scalars(
            select(SlicerProfile).where(SlicerProfile.kind == ProfileKind.PROCESS)
        ).one()
        p.data = data
        session.commit()


@pytest.mark.usefixtures("migrated_db")
def test_known_bad_value_never_reaches_client(
    monkeypatch: pytest.MonkeyPatch, sliced_3mf_bytes: bytes
):
    with base.sync_session() as session:
        entry_id = _seed(session).id
    _set_process_data({"tree_support_wall_count": "-1"})
    fake = FakeSlicerClient(result=sliced_3mf_bytes)
    monkeypatch.setattr(slicing, "client_from_config", lambda cfg: fake)
    slicing.slice_file(entry_id)
    assert "tree_support_wall_count" not in fake.seen["process_profile"]


@pytest.mark.usefixtures("migrated_db")
def test_422_range_error_clamps_and_retries_once(
    monkeypatch: pytest.MonkeyPatch, sliced_3mf_bytes: bytes
):
    with base.sync_session() as session:
        entry_id = _seed(session).id
    fake = _Range422Once(result=sliced_3mf_bytes)
    monkeypatch.setattr(slicing, "client_from_config", lambda cfg: fake)
    # bypass up-front sanitize so the 422 path is what fixes it
    monkeypatch.setattr(slicing, "sanitize_profile", lambda d: (dict(d), []))
    _set_process_data({"tree_support_wall_count": "-1"})
    slicing.slice_file(entry_id)
    assert fake.calls == 2
    assert "tree_support_wall_count" not in fake.seen["process_profile"]
    with base.sync_session() as session:
        e = session.get(PrintQueueEntry, entry_id)
        assert e.state == QueueState.READY and e.attempts == 0


@pytest.mark.usefixtures("migrated_db")
def test_unparseable_422_fails_after_one_attempt(monkeypatch: pytest.MonkeyPatch):
    with base.sync_session() as session:
        entry_id = _seed(session).id
    fake = FakeSlicerClient(side_effect=SlicerError("slicer exited 205", 422, "garbage"))
    monkeypatch.setattr(slicing, "client_from_config", lambda cfg: fake)
    slicing.slice_file(entry_id)
    with base.sync_session() as session:
        e = session.get(PrintQueueEntry, entry_id)
        assert e.state == QueueState.FAILED and e.attempts == 1
    assert fake.calls == 1


@pytest.mark.usefixtures("migrated_db")
def test_422_transient_exit_stays_retryable(monkeypatch: pytest.MonkeyPatch):
    with base.sync_session() as session:
        entry_id = _seed(session).id
    fake = FakeSlicerClient(side_effect=SlicerError("slicer exited 137", 422))
    monkeypatch.setattr(slicing, "client_from_config", lambda cfg: fake)
    slicing.slice_file(entry_id)
    with base.sync_session() as session:
        e = session.get(PrintQueueEntry, entry_id)
        assert e.state == QueueState.WAITING and e.attempts == 1


@pytest.mark.usefixtures("migrated_db")
def test_422_config_marker_is_permanent(monkeypatch: pytest.MonkeyPatch):
    with base.sync_session() as session:
        entry_id = _seed(session).id
    fake = FakeSlicerClient(
        side_effect=SlicerError("slicer exited 205", 422, "Param values in 3mf/config error: x")
    )
    monkeypatch.setattr(slicing, "client_from_config", lambda cfg: fake)
    slicing.slice_file(entry_id)
    with base.sync_session() as session:
        e = session.get(PrintQueueEntry, entry_id)
        assert e.state == QueueState.FAILED and e.attempts == 1


@pytest.mark.usefixtures("migrated_db")
def test_all_plates_siblings_share_one_slice(
    monkeypatch: pytest.MonkeyPatch, sliced_3mf_bytes: bytes
):
    from app.models.library import PrintBatch

    with base.sync_session() as session:
        first = _seed(session, plate=1)
        batch = PrintBatch(name="all", model_id=first.model_id, quantity=2, status="active")
        session.add(batch)
        session.flush()
        opts = {slicing.ALL_PLATES_KEY: True}
        second = PrintQueueEntry(
            model_id=first.model_id,
            position=2,
            file_id=first.file_id,
            recipe_id=first.recipe_id,
            plate=2,
            state=QueueState.SLICING,
        )
        first.batch_id = batch.id
        first.slice_options = opts
        second.batch_id = batch.id
        second.slice_options = opts
        session.add(second)
        session.commit()
        first_id, second_id = first.id, second.id

    fake_client = FakeSlicerClient(result=sliced_3mf_bytes)
    monkeypatch.setattr(slicing, "client_from_config", lambda cfg: fake_client)
    slicing.slice_file(first_id)
    slicing.slice_file(second_id)

    assert fake_client.calls == 1
    assert fake_client.seen["options"].plate is None  # whole project, once
    with base.sync_session() as session:
        a, b = session.get(PrintQueueEntry, first_id), session.get(PrintQueueEntry, second_id)
        assert a.sliced_file_id is not None and a.sliced_file_id == b.sliced_file_id
        assert (a.plate, b.plate) == (1, 2) and b.state == QueueState.READY


@pytest.mark.usefixtures("migrated_db")
def test_all_plates_permanent_failure_fails_siblings_once(monkeypatch: pytest.MonkeyPatch):
    from app.models.library import PrintBatch

    with base.sync_session() as session:
        first = _seed(session, plate=1)
        batch = PrintBatch(name="all", model_id=first.model_id, quantity=2, status="active")
        session.add(batch)
        session.flush()
        opts = {slicing.ALL_PLATES_KEY: True}
        second = PrintQueueEntry(
            model_id=first.model_id,
            position=2,
            file_id=first.file_id,
            recipe_id=first.recipe_id,
            plate=2,
            state=QueueState.WAITING,
        )
        first.batch_id = batch.id
        first.slice_options = opts
        second.batch_id = batch.id
        second.slice_options = opts
        session.add(second)
        session.commit()
        first_id, second_id = first.id, second.id

    notes: list[tuple] = []
    monkeypatch.setattr(slicing, "_notify", lambda event, payload: notes.append((event, payload)))
    fake_client = FakeSlicerClient(side_effect=ValueError("permanent"))
    monkeypatch.setattr(slicing, "client_from_config", lambda cfg: fake_client)
    slicing.slice_file(first_id)

    assert fake_client.calls == 1
    with base.sync_session() as session:
        a, b = session.get(PrintQueueEntry, first_id), session.get(PrintQueueEntry, second_id)
        assert a.state == b.state == QueueState.FAILED
        assert b.last_error == a.last_error and b.attempts == 0
    assert [n[0] for n in notes] == ["slice_failed"]


@pytest.mark.usefixtures("migrated_db")
def test_unresolved_include_is_permanent_and_never_reaches_client(
    monkeypatch: pytest.MonkeyPatch, sliced_3mf_bytes: bytes
):
    with base.sync_session() as session:
        entry_id = _seed(session).id
    _set_process_data({"name": "Stale Process", "include": ["tmpl"]})
    fake = FakeSlicerClient(result=sliced_3mf_bytes)
    monkeypatch.setattr(slicing, "client_from_config", lambda cfg: fake)
    slicing.slice_file(entry_id)
    with base.sync_session() as session:
        e = session.get(PrintQueueEntry, entry_id)
        assert e.state == QueueState.FAILED and e.attempts == 1
        assert 'Profile "Stale Process" is incomplete' in e.last_error
        assert "re-sync profiles" in e.last_error
    assert fake.calls == 0


@pytest.mark.usefixtures("migrated_db")
def test_reslice_with_existing_same_name_file_gets_numbered_path(
    monkeypatch: pytest.MonkeyPatch, sliced_3mf_bytes: bytes
):
    with base.sync_session() as session:
        entry_id = _seed(session).id
    outputs = iter([sliced_3mf_bytes, sliced_3mf_bytes + b"\0", sliced_3mf_bytes + b"\0\0"])
    monkeypatch.setattr(
        slicing, "client_from_config", lambda cfg: FakeSlicerClient(result=next(outputs))
    )
    paths = []
    for _ in range(3):  # retry_entry: sliced_file_id cleared, state back to slicing
        slicing.slice_file(entry_id)
        with base.sync_session() as session:
            e = session.get(PrintQueueEntry, entry_id)
            assert e.state == QueueState.READY, e.last_error
            paths.append(session.get(File, e.sliced_file_id).rel_path)
            e.sliced_file_id = None
            e.state = QueueState.SLICING
            session.commit()
    stem = f"DotC Part 1 - My Recipe (q{entry_id} p1)"
    assert paths == [f"{stem}.gcode.3mf", f"{stem} (2).gcode.3mf", f"{stem} (3).gcode.3mf"]


@pytest.mark.usefixtures("migrated_db")
def test_last_error_never_stores_raw_exception_text(
    monkeypatch: pytest.MonkeyPatch, sliced_3mf_bytes: bytes
):
    with base.sync_session() as session:
        entry_id = _seed(session).id
    monkeypatch.setattr(
        slicing, "client_from_config", lambda cfg: FakeSlicerClient(result=sliced_3mf_bytes)
    )
    raw = "(psycopg.errors.UniqueViolation) INSERT INTO files (a) VALUES (%(a)s) [parameters: {}]"

    def boom(*a, **k):
        raise RuntimeError(raw)

    monkeypatch.setattr(slicing.library, "store_imported_file_sync", boom)
    slicing.slice_file(entry_id)
    with base.sync_session() as session:
        e = session.get(PrintQueueEntry, entry_id)
        assert e.last_error is not None
        assert "INSERT" not in e.last_error and "parameters" not in e.last_error
        assert len(e.last_error) < 100


@pytest.mark.usefixtures("migrated_db")
def test_plate_zero_uses_lowest_output_plate(
    monkeypatch: pytest.MonkeyPatch, sliced_3mf_bytes: bytes
):
    import dataclasses

    real = slicing.slicedmeta.parse_gcode_3mf

    def only_plate_3(path):
        m = real(path)
        return dataclasses.replace(m, plates=[{**p, "index": 3} for p in m.plates[:1]])

    monkeypatch.setattr(slicing.slicedmeta, "parse_gcode_3mf", only_plate_3)
    with base.sync_session() as session:
        entry_id = _seed(session, plate=0).id
    monkeypatch.setattr(
        slicing, "client_from_config", lambda cfg: FakeSlicerClient(result=sliced_3mf_bytes)
    )
    slicing.slice_file(entry_id)
    with base.sync_session() as session:
        refreshed = session.get(PrintQueueEntry, entry_id)
        assert refreshed.sliced_file_id is not None, refreshed.last_error
        assert "p3)" in session.get(File, refreshed.sliced_file_id).rel_path


@pytest.mark.usefixtures("migrated_db")
def test_sliced_from_recorded_and_pins_hash_read_before_slicing(
    monkeypatch: pytest.MonkeyPatch, sliced_3mf_bytes: bytes
):
    """The slice-time source (id + library hash) is stored on the sliced file,
    and a source rewritten while the slicer runs keeps the ORIGINAL hash."""
    from app.models.library import Blob

    with base.sync_session() as session:
        entry = _seed(session)
        entry_id, src_id = entry.id, entry.file_id
        original = session.get(File, src_id).blob_hash

    class Rewriting(FakeSlicerClient):
        def slice(self, **kwargs):
            with base.sync_session() as s:  # scanner-style in-place change mid-slice
                s.add(Blob(hash="b" * 64, size=1, kind=BlobKind.MESH, format=BlobFormat.THREEMF))
                s.flush()
                s.get(File, src_id).blob_hash = "b" * 64
                s.commit()
            return super().slice(**kwargs)

    monkeypatch.setattr(slicing, "client_from_config", lambda cfg: Rewriting(sliced_3mf_bytes))
    slicing.slice_file(entry_id)

    with base.sync_session() as session:
        sliced = session.get(File, session.get(PrintQueueEntry, entry_id).sliced_file_id)
        assert sliced.source_meta["sliced_from"] == {"file_id": src_id, "blob_hash": original}
