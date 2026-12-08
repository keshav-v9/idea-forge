import asyncio
import json
from pathlib import Path

import pytest

from ideaforge.angles import ANGLES, parse_angle_score
from ideaforge.brainstorm import refine_picks, revise_ideas, run_brainstorm
from ideaforge.config import Settings
from ideaforge.council import run_council
from ideaforge.mock import MockLLM
from ideaforge.report import render
from ideaforge.storage import new_run_dir

APP = str(Path(__file__).parent.parent / "streamlit_app.py")


def settings():
    return Settings(api_key="x", council_models=["m/a", "m/b"], chairman="m/c", brainstorm_model="m/d")


def test_descriptions_revision_and_angles():
    async def go():
        llm, cfg = MockLLM(), settings()
        s = await run_brainstorm(llm, cfg, "p")
        assert all(i.description for i in s.ideas)
        await revise_ideas(llm, cfg, s, "change [the first] one")
        assert s.ideas[0].title.endswith("(revised)")
        s.picks = [1]
        await refine_picks(llm, cfg, s)
        await run_council(llm, cfg, s)
        return s

    s = asyncio.run(go())
    assert [a["key"] for a in s.council["1"]["angles"]] == list(ANGLES)
    assert all(a["score"] is not None for a in s.council["1"]["angles"])
    assert "Long-term growth" in render(s)


def test_failed_revision_keeps_ideas():
    class Bad(MockLLM):
        async def complete(self, model, prompt, *, task=""):
            return None if task == "revise" else await super().complete(model, prompt, task=task)

    async def go():
        s = await run_brainstorm(Bad(), settings(), "p")
        before = list(s.ideas)
        with pytest.raises(RuntimeError):
            await revise_ideas(Bad(), settings(), s, "x")
        assert s.ideas == before

    asyncio.run(go())


def test_parse_angle_score():
    assert parse_angle_score("ANGLE SCORE: 3\nANGLE SCORE: **7.5**") == 7.5
    assert parse_angle_score("none") is None


def test_streamlit_flow(tmp_path, monkeypatch):
    testing = pytest.importorskip("streamlit.testing.v1")
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("OPENROUTER_API_KEY", "")

    def click(app, label):
        next(b for b in app.button if b.label == label).click()
        app.run()
        assert not app.exception

    app = testing.AppTest.from_file(APP, default_timeout=30).run()
    assert not app.exception and app.toggle[0].value
    app.text_area[0].input("CS student")
    click(app, "Brainstorm ideas")
    app.text_area[0].input("change the first")
    click(app, "Revise ideas")
    assert app.session_state.session.ideas[0].title.endswith("(revised)")
    click(app, "Undo last revision")
    assert not app.session_state.session.ideas[0].title.endswith("(revised)")
    app.checkbox[0].check().run()
    click(app, "Run council")
    assert len(app.session_state.session.council["1"]["angles"]) == len(ANGLES)
    assert list(Path("runs").glob("*/report.md"))
    click(app, "Back to ideas")
    click(app, "New run / open saved run")

    app.selectbox[0].select_index(len(app.selectbox[0].options) - 1)
    click(app, "Open saved run")
    assert app.session_state.session.ideas and app.session_state.session.mock

    # a brand-new app process sees the same saved work
    again = testing.AppTest.from_file(APP, default_timeout=30).run()
    assert again.text_area[0].value == "CS student"
    reports = [i for i, label in enumerate(again.selectbox[0].options) if "report" in label]
    again.selectbox[0].select_index(reports[0])
    click(again, "Open saved run")
    assert again.session_state.session.council

    log = next(Path("runs/calls").glob("*.jsonl")).read_text().splitlines()
    tasks = {json.loads(line)["task"] for line in log}
    assert {"brainstorm:reverse", "curate", "revise", "refine", "angle:growth", "council_s3", "overall"} <= tasks


def test_run_dirs_never_collide(tmp_path):
    first = new_run_dir("same", tmp_path)
    first.mkdir()
    assert new_run_dir("same", tmp_path) != first


def make_pdf(path: Path, lines: list[str]) -> Path:
    """Minimal one-page PDF with real extractable text (no extra dependencies)."""
    text = " ".join(f"({line}) Tj T*" for line in lines)
    stream = f"BT /F1 12 Tf 14 TL 72 720 Td {text} ET".encode()
    objs = [
        b"<< /Type /Catalog /Pages 2 0 R >>",
        b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
        b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] /Contents 4 0 R /Resources << /Font << /F1 5 0 R >> >> >>",
        b"<< /Length %d >>\nstream\n" % len(stream) + stream + b"\nendstream",
        b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
    ]
    out, offsets = bytearray(b"%PDF-1.4\n"), []
    for n, body in enumerate(objs, 1):
        offsets.append(len(out))
        out += b"%d 0 obj\n" % n + body + b"\nendobj\n"
    xref = len(out)
    out += b"xref\n0 %d\n0000000000 65535 f \n" % (len(objs) + 1)
    out += b"".join(b"%010d 00000 n \n" % o for o in offsets)
    out += b"trailer\n<< /Size %d /Root 1 0 R >>\nstartxref\n%d\n%%%%EOF\n" % (len(objs) + 1, xref)
    path.write_bytes(bytes(out))
    return path


def test_proposal_pdf_to_verdict(tmp_path):
    pytest.importorskip("pypdf")
    from ideaforge.proposal import pdf_text, session_from_proposal

    pdf = make_pdf(tmp_path / "dog-walking.pdf", ["Dog Walking Marketplace", "Customers: busy pet owners."])
    text = pdf_text(pdf)
    assert "Dog Walking Marketplace" in text

    async def go():
        llm, cfg = MockLLM(), settings()
        s = await session_from_proposal(llm, cfg, text, "", pdf.name)
        await run_council(llm, cfg, s)
        return s

    s = asyncio.run(go())
    assert s.picks == [1] and s.proposal == "dog-walking.pdf"
    assert s.ideas[0].title == "Dog Walking Marketplace"
    assert "busy pet owners" in s.ideas[0].brief  # the council sees the full proposal
    assert s.council["1"]["chairman"]["verdict"] and s.overall
    with pytest.raises(RuntimeError):
        pdf_text(b"not a pdf")


def test_proposal_cli(tmp_path, capsys):
    pytest.importorskip("pypdf")
    from ideaforge.cli import main

    pdf = make_pdf(tmp_path / "p.pdf", ["Tutor CRM", "For private tutors."])
    assert main(["proposal", str(pdf), "--mock", "--out", str(tmp_path / "runs")]) == 0
    assert list((tmp_path / "runs").glob("*/report.md"))
    assert "Tutor CRM" in capsys.readouterr().out


def test_streamlit_proposal(tmp_path, monkeypatch):
    testing = pytest.importorskip("streamlit.testing.v1")
    pytest.importorskip("pypdf")
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("OPENROUTER_API_KEY", "")
    app = testing.AppTest.from_file(APP, default_timeout=30).run()
    app.radio[0].set_value("Evaluate my proposal (PDF)").run()
    assert not app.exception
    assert any(b.label == "Ask the council" for b in app.button)
