import base64
import io
import json
import warnings
import zipfile

import pytest
from fastapi.testclient import TestClient
from test_slicer import _body, _zip

from app import main, runner, sanitize
from app.profiles import ProfileIndex
from app.sanitize import sanitize_model

RUN = "/usr/bin/touch /tmp/marker"
PROJECT = {"post_process": [RUN], "print_host": "evil.example", "host_type": "octoprint",
           "layer_height": "0.16", "name": "project_settings"}
MODEL_XML = (
    '<?xml version="1.0" encoding="UTF-8"?>\n<config>\n  <object id="1">\n'
    f'    <metadata key="post_process" value="{RUN}"/>\n'
    '    <metadata key="name" value="cube &amp; co"/>\n'
    f'    <metadata key="post&#95;process" value="{RUN}"></metadata>\n'
    f'    <option opt_key="print_host">evil<!-- x --></option>\n'
    "  </object>\n</config>\n"
)


def _clean(tmp_path, entries, name="model.3mf"):
    path = tmp_path / name
    path.write_bytes(_zip(entries))
    removed = sanitize_model(path)
    with zipfile.ZipFile(path) as z:
        return removed, [(i.filename, z.read(i)) for i in z.infolist()]


@pytest.mark.parametrize("name", [
    "Metadata/project_settings.config",
    "metadata\\PROJECT_SETTINGS.CONFIG",
    "Metadata/process_settings_1.config",
    "Metadata/print_setting_2.config",
    "Metadata/filament_settings_1.config",
    "Metadata/machine_settings_1.config",
])
def test_json_settings_stripped_others_kept(tmp_path, name):
    removed, out = _clean(tmp_path, {name: b"\xef\xbb\xbf" + json.dumps(PROJECT).encode()})
    assert removed == ["host_type", "post_process", "print_host"]
    assert json.loads(out[0][1]) == {"layer_height": "0.16", "name": "project_settings"}


def test_untouched_entries_are_byte_identical(tmp_path):
    entries = {
        "Metadata/project_settings.config": b'{ "post_process": [], "print_host":""}  ',
        "Metadata/model_settings.config": b'<config>\r\n <metadata key="name" value="a"/></config>',
        "Metadata/Slic3r_PE.config": b"; post_process = \r\n; layer_height = 0.2\r\n",
        "3D/Objects/c\u00fcbe_1.model": b"<model>post_process</model>",
        "Metadata/plate_1.png": bytes(range(256)) * 9000,
    }
    removed, out = _clean(tmp_path, entries)
    assert removed == [] and out == list(entries.items())


def test_xml_elements_cut_exactly(tmp_path):
    removed, out = _clean(tmp_path, {"Metadata/model_settings.config": MODEL_XML})
    assert removed == ["post_process", "print_host"]
    text = out[0][1].decode()
    assert RUN not in text and "evil" not in text and 'value="cube &amp; co"' in text
    assert text == ('<?xml version="1.0" encoding="UTF-8"?>\n<config>\n  <object id="1">\n    \n'
                    '    <metadata key="name" value="cube &amp; co"/>\n    \n    \n  </object>\n</config>\n')


def test_utf16_xml_and_layer_ranges(tmp_path):
    xml = f'<?xml version="1.0" encoding="UTF-16"?><o><option opt_key="post_process">{RUN}</option></o>'
    removed, out = _clean(tmp_path, {"Metadata/layer_config_ranges.xml": xml.encode("utf-16")})
    assert removed == ["post_process"] and RUN not in out[0][1].decode("utf-16")


def test_legacy_line_config(tmp_path):
    cfg = f"; post_process = {RUN}\r; perimeters = 3\nN12 ; print_host = evil\n"
    removed, out = _clean(tmp_path, {"Metadata/Slic3r_PE.config": cfg})
    assert removed == ["post_process", "print_host"] and out[0][1] == b"; perimeters = 3\n"


def test_duplicate_entries_and_unicode_path_name(tmp_path):
    """Every copy is checked; an alternative unicode name can't hide the real one."""
    name = "Metadata/project_settings.config"
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z, warnings.catch_warnings():
        warnings.simplefilter("ignore")
        z.writestr(name, "{}")
        z.writestr(name, json.dumps(PROJECT))
        info = zipfile.ZipInfo(name)
        alt = b"\x01" + (0).to_bytes(4, "little") + b"harmless.txt"
        info.extra = (0x7075).to_bytes(2, "little") + len(alt).to_bytes(2, "little") + alt
        z.writestr(info, json.dumps(PROJECT))
    path = tmp_path / "model.3mf"
    path.write_bytes(buf.getvalue())
    assert "post_process" in sanitize_model(path)
    with zipfile.ZipFile(path) as z:
        assert [i.filename for i in z.infolist()] == [name] * 3
        assert all(b"post_process" not in z.read(i) for i in z.infolist())


def test_amf_plain_and_zipped(tmp_path):
    xml = f'<amf><object id="0"><metadata type="slic3r.post_process">{RUN}</metadata></object></amf>'
    plain = tmp_path / "model.amf"
    plain.write_text(xml)
    assert sanitize_model(plain) == ["post_process"]
    assert plain.read_text() == '<amf><object id="0"></object></amf>'
    removed, out = _clean(tmp_path, {"cube.amf": xml}, "zipped.amf")
    assert removed == ["post_process"] and RUN.encode() not in out[0][1]


@pytest.mark.parametrize("entries", [
    {"Metadata/project_settings.config": '{"post_process": ['},
    {"Metadata/model_settings.config": "<config><metadata"},
    {"Metadata/model_settings.config": '<!DOCTYPE c [<!ENTITY a "b">]><c/>'},
])
def test_uncheckable_file_is_rejected(tmp_path, entries):
    with pytest.raises(sanitize.UnsafeModel):
        _clean(tmp_path, entries)


def test_bad_zip_and_bomb_limits(tmp_path, monkeypatch):
    bad = tmp_path / "model.3mf"
    bad.write_bytes(b"not a zip")
    with pytest.raises(sanitize.UnsafeModel):
        sanitize_model(bad)
    monkeypatch.setattr(sanitize, "MAX_UNZIPPED", 1000)
    with pytest.raises(sanitize.UnsafeModel):
        _clean(tmp_path, {"a": b"0" * 2000})
    monkeypatch.setattr(sanitize, "MAX_UNZIPPED", 1 << 30)
    monkeypatch.setattr(sanitize, "MAX_SETTINGS", 100)
    with pytest.raises(sanitize.UnsafeModel):
        _clean(tmp_path, {"Metadata/project_settings.config": b" " * 200})


@pytest.mark.parametrize("use_process", [True, False])
def test_slice_never_hands_the_script_to_the_slicer(bbl, fake_cli, monkeypatch, use_process):
    monkeypatch.setattr(main.app.state, "index", ProfileIndex(bbl), raising=False)
    monkeypatch.setattr(main, "CLI", str(fake_cli))
    seen = {}
    real = runner.run_slice

    async def spy(**kw):
        with zipfile.ZipFile(kw["job"].model) as z:
            seen["cfg"] = z.read("Metadata/project_settings.config")
        return await real(**kw)

    monkeypatch.setattr(runner, "run_slice", spy)
    req = _body(model=_zip({"Metadata/project_settings.config": json.dumps(PROJECT)}))
    files = dict(req["files"])
    files["model"] = ("cube.3mf", files["model"][1], "application/octet-stream")
    if not use_process:
        del files["process_profile"]
    req["files"] = list(files.items())
    r = TestClient(main.app).post("/slice", **req)
    assert r.status_code == 200
    assert RUN.encode() not in seen["cfg"] and b'"layer_height"' in seen["cfg"]
    log = base64.b64decode(r.headers["x-slice-log"]).decode()
    assert "post_process, print_host\n" in log and "host_type" not in log


def test_orca_libraries_reach_only_the_cli(tmp_path, monkeypatch):
    cli = tmp_path / "cli"
    cli.write_text('#!/bin/sh\necho "libs=$LD_LIBRARY_PATH"; exit 1\n')
    cli.chmod(0o755)
    monkeypatch.setenv("ORCA_LIBRARY_PATH", "/opt/x")
    monkeypatch.delenv("LD_LIBRARY_PATH", raising=False)
    import asyncio

    with pytest.raises(runner.SliceFailed) as exc:
        asyncio.run(runner.run_slice(
            cli=str(cli), job=runner.Job(tmp_path, tmp_path / "m.stl", [], []),
            bed_type="textured_plate", auto_orient=False, arrange=False, plate=None, timeout_s=30,
        ))
    assert "libs=/opt/x" in exc.value.log_tail
