"""Every part on a plate is credited to the project lines naming it."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import select

from app.models import File, FilePart, PrintJob
from app.models.enums import ArchiveFetchState, ArchiveResult, PrintJobOrigin, PrintJobState
from app.models.library import Print
from app.models.printing import PrintArchive
from tests.assembly_helpers import file_id, make_model, mint, upload

pytestmark = pytest.mark.usefixtures("library_root", "data_dir")


async def test_every_part_on_the_plate(client, db_session, make_user, login_as):
    session = await login_as(await make_user("admin"))
    h = await mint(session)
    mid, vid = await make_model(client, h)
    ids = {}
    for path in ("a.stl", "b.stl", "both.gcode.3mf"):
        await upload(client, h, vid, path)
        ids[path] = await file_id(db_session, vid, path)
    sliced = ids["both.gcode.3mf"]
    for position, (name, count) in enumerate((("a.stl", 3), ("b.stl", 1))):
        db_session.add(
            FilePart(
                file_id=sliced, part_file_id=ids[name], name=name, count=count, position=position
            )
        )
    await db_session.commit()

    r = await session.post("/api/projects", json={"name": "p"})
    pid = r.json()["id"]
    url = f"/api/projects/{pid}/items"
    for name, quantity in (("a.stl", 2), ("b.stl", 4), ("a.stl", 5)):
        body = {
            "kind": "part",
            "model_id": mid,
            "file_id": ids[name],
            "quantity": quantity,
        }
        assert (await session.post(url, json=body)).status_code == 201
    body = {"kind": "purchased", "name": "Glue", "quantity": 1}
    assert (await session.post(url, json=body)).status_code == 201

    user = await db_session.scalar(select(File.created_by_user_id).limit(1))
    job = PrintJob(
        file_id=sliced,
        created_by_user_id=user,
        origin=PrintJobOrigin.EXTERNAL,
        state=PrintJobState.FINISHED,
    )
    db_session.add(job)
    await db_session.flush()
    db_session.add(
        PrintArchive(
            print_job_id=job.id,
            model_id=mid,
            result=ArchiveResult.COMPLETED,
            fetch_state=ArchiveFetchState.DONE,
            created_at=datetime.now(UTC) + timedelta(minutes=1),
        )
    )
    db_session.add(Print(model_id=mid, print_job_id=job.id, total_cost=8.0, filament_g=40.0))
    await db_session.commit()

    out = (await session.get(f"/api/projects/{pid}")).json()
    # the two lines of a.stl fill in list order
    assert [i["done"] for i in out["items"]] == [2, 1, 1, 0]
    cost = out["cost"]
    # one run, counted once over the lines it fed
    assert (cost["print_cost"], cost["filament_g"], cost["total_cost"]) == (8.0, 40.0, 8.0)
    assert cost["estimated_remaining_cost"] == 14.0  # 2.0 a copy x (3 + 4)
    assert not cost["complete"]
    assert [(u["name"], u["reason"]) for u in cost["unpriced"]] == [("Glue", "no_price")]
