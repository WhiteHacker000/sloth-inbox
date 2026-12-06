import json
from collections.abc import Callable
from io import BytesIO
from pathlib import Path

import pytest
from docx import Document
from pypdf import PdfWriter
from pypdf.generic import DecodedStreamObject, DictionaryObject, NameObject
from streamlit.testing.v1 import AppTest

import backend.document_service as document_service
from backend.ai import OllamaClient, OllamaModelNotFoundError, OllamaUnavailableError
from backend.database import DocumentRepository


def test_local_model_card_hides_endpoint_and_model_name(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("DATABASE_PATH", str(tmp_path / "status.db"))
    monkeypatch.setattr(OllamaClient, "ensure_model_available", lambda self: None)

    app = AppTest.from_file(str(Path(__file__).parents[1] / "app.py")).run(timeout=60)

    assert not app.exception
    assert "Local Model" in [header.value for header in app.header]
    assert any(
        success.value == "Ollama is available and the configured model is installed."
        for success in app.success
    )
    assert all("localhost:11434" not in caption.value for caption in app.caption)
    assert all("qwen2.5:3b" not in caption.value for caption in app.caption)


@pytest.mark.parametrize(
    ("mode", "provider_description"),
    [
        ("local", "Local Ollama"),
        ("hosted", "Hosted Cloudflare AI"),
        ("byok", "selected BYOK provider"),
    ],
)
def test_document_description_reflects_selected_ai_provider(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    mode: str,
    provider_description: str,
) -> None:
    monkeypatch.setenv("DATABASE_PATH", str(tmp_path / f"{mode}.db"))
    monkeypatch.setattr(OllamaClient, "ensure_model_available", lambda self: None)

    app = AppTest.from_file(str(Path(__file__).parents[1] / "app.py")).run(timeout=60)
    app.segmented_control[0].set_value(mode).run(timeout=60)

    assert not app.exception
    assert any(
        provider_description in caption.value
        for caption in app.caption
        if "Analysis uses" in caption.value
    )


def test_gemma_sidebar_selection_is_used_for_document_analysis(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("DATABASE_PATH", str(tmp_path / "gemma.db"))
    monkeypatch.setenv("OLLAMA_MODEL", "qwen2.5:3b")
    monkeypatch.setattr(OllamaClient, "ensure_model_available", lambda self: None)
    model_calls: list[str] = []
    response = json.dumps(
        {
            "summary": "Configure DNS.",
            "tasks": [
                {
                    "description": "Configure DNS",
                    "evidence": "Configure DNS.",
                }
            ],
            "events": [],
            "potential_blockers": [],
        }
    )

    def generate(
        self: OllamaClient,
        prompt: str,
        **kwargs: object,
    ) -> str:
        model_calls.append(self.settings.ollama_model)
        return response

    monkeypatch.setattr(OllamaClient, "generate", generate)
    app = AppTest.from_file(str(Path(__file__).parents[1] / "app.py")).run(timeout=60)

    model_selectbox = next(widget for widget in app.selectbox if widget.label == "Ollama model")
    model_selectbox.select("gemma3:1b").run(timeout=60)
    app.text_area[0].set_value("Configure DNS.").run()
    analyze_button = next(button for button in app.button if button.label == "Analyze document")
    app = analyze_button.click().run(timeout=60)

    assert not app.exception
    assert model_calls == ["gemma3:1b"]
    assert any(success.value == "Analysis completed and saved locally." for success in app.success)


@pytest.mark.parametrize(
    ("error", "expected_message"),
    [
        (
            OllamaUnavailableError("Could not connect to http://localhost:11434"),
            "Ollama is unavailable. Start the local service and try again.",
        ),
        (
            OllamaModelNotFoundError("Model qwen2.5:3b is not installed."),
            "Ollama is running, but the configured model is unavailable.",
        ),
    ],
)
def test_local_model_card_shows_safe_failure_state(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    error: OllamaUnavailableError | OllamaModelNotFoundError,
    expected_message: str,
) -> None:
    monkeypatch.setenv("DATABASE_PATH", str(tmp_path / "status.db"))

    def raise_error(self: OllamaClient) -> None:
        raise error

    monkeypatch.setattr(OllamaClient, "ensure_model_available", raise_error)
    app = AppTest.from_file(str(Path(__file__).parents[1] / "app.py")).run(timeout=60)

    assert not app.exception
    assert any(expected_message in warning.value for warning in app.warning)
    assert all("localhost:11434" not in warning.value for warning in app.warning)
    assert all("qwen2.5:3b" not in warning.value for warning in app.warning)


def test_actionable_empty_extraction_shows_review_warning(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("DATABASE_PATH", str(tmp_path / "review.db"))
    monkeypatch.setattr(OllamaClient, "ensure_model_available", lambda self: None)
    response = json.dumps(
        {
            "summary": "Technical implementation requirements.",
            "tasks": [],
            "events": [],
            "potential_blockers": [],
        }
    )
    prompts: list[str] = []

    def generate(self: OllamaClient, prompt: str, **kwargs: object) -> str:
        prompts.append(prompt)
        return response

    monkeypatch.setattr(OllamaClient, "generate", generate)
    source_text = "1. Configure DNS on the client machines.\n2. Verify failover."

    app = AppTest.from_file(str(Path(__file__).parents[1] / "app.py")).run(timeout=60)
    app.text_area[0].set_value(source_text).run()
    analyze_button = next(button for button in app.button if button.label == "Analyze document")
    app = analyze_button.click().run(timeout=60)

    assert not app.exception
    assert any("despite actionable content" in warning.value for warning in app.warning)
    assert len(prompts) == 2
    assert "Work through every numbered or lettered item" in prompts[1]
    assert all(success.value != "Analysis completed and saved locally." for success in app.success)


def test_informational_empty_extraction_does_not_trigger_review_warning(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("DATABASE_PATH", str(tmp_path / "informational.db"))
    monkeypatch.setattr(OllamaClient, "ensure_model_available", lambda self: None)
    response = json.dumps(
        {
            "summary": "A general description of the project background.",
            "tasks": [],
            "events": [],
            "potential_blockers": [],
        }
    )
    prompts: list[str] = []

    def generate(self: OllamaClient, prompt: str, **kwargs: object) -> str:
        prompts.append(prompt)
        return response

    monkeypatch.setattr(OllamaClient, "generate", generate)
    source_text = "The project was founded in 2018 and operates in three regions."

    app = AppTest.from_file(str(Path(__file__).parents[1] / "app.py")).run(timeout=60)
    app.text_area[0].set_value(source_text).run()
    analyze_button = next(button for button in app.button if button.label == "Analyze document")
    app = analyze_button.click().run(timeout=60)

    assert not app.exception
    assert len(prompts) == 1
    assert not any("despite actionable content" in warning.value for warning in app.warning)
    assert any(
        success.value
        == "Analysis completed and saved locally. No actionable items were identified."
        for success in app.success
    )


def _make_pdf(text: str) -> bytes:
    writer = PdfWriter()
    page = writer.add_blank_page(width=300, height=300)
    font = DictionaryObject(
        {
            NameObject("/Type"): NameObject("/Font"),
            NameObject("/Subtype"): NameObject("/Type1"),
            NameObject("/BaseFont"): NameObject("/Helvetica"),
        }
    )
    font_ref = writer._add_object(font)
    page[NameObject("/Resources")] = DictionaryObject(
        {NameObject("/Font"): DictionaryObject({NameObject("/F1"): font_ref})}
    )
    stream = DecodedStreamObject()
    stream.set_data(b"BT /F1 12 Tf 72 240 Td (" + text.encode("ascii") + b") Tj ET")
    page[NameObject("/Contents")] = writer._add_object(stream)
    output = BytesIO()
    writer.write(output)
    return output.getvalue()


def _make_docx(text: str) -> bytes:
    document = Document()
    document.add_paragraph(text)
    output = BytesIO()
    document.save(output)
    return output.getvalue()


@pytest.mark.parametrize(
    ("filename", "mime_type", "make_content"),
    [
        ("brief.txt", "text/plain", lambda text: text.encode("utf-8")),
        ("brief.pdf", "application/pdf", _make_pdf),
        (
            "brief.docx",
            "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
            _make_docx,
        ),
    ],
)
def test_uploaded_documents_are_analyzed_persisted_and_tasks_remain_manageable(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    filename: str,
    mime_type: str,
    make_content: Callable[[str], bytes],
) -> None:
    monkeypatch.setenv("DATABASE_PATH", str(tmp_path / "uploads.db"))
    monkeypatch.setattr(OllamaClient, "ensure_model_available", lambda self: None)
    monkeypatch.setattr(
        OllamaClient,
        "generate",
        lambda self, prompt, **kwargs: json.dumps(
            {
                "summary": "Configure the DNS resolver.",
                "tasks": [
                    {
                        "description": "Configure the DNS resolver",
                        "evidence": "Configure the DNS resolver.",
                    }
                ],
                "events": [],
                "potential_blockers": [],
            }
        ),
    )

    app = AppTest.from_file(str(Path(__file__).parents[1] / "app.py")).run(timeout=60)
    title_input = next(
        widget for widget in app.text_input if widget.label == "Document title (optional)"
    )
    app = title_input.set_value("Custom document title").run()
    app.file_uploader[0].set_value(
        (filename, make_content("Configure the DNS resolver."), mime_type)
    ).run()
    analyze_button = next(button for button in app.button if button.label == "Analyze document")
    app = analyze_button.click().run(timeout=60)

    assert not app.exception
    assert any(success.value == "Analysis completed and saved locally." for success in app.success)
    assert any("Configure the DNS resolver." in str(element.value) for element in app.markdown)
    assert any(filename in caption.value for caption in app.caption)
    repository = DocumentRepository(tmp_path / "uploads.db")
    analyses = repository.list_analyses()
    assert len(analyses) == 1
    assert analyses[0]["title"] == "Custom document title"
    saved = repository.get_analysis(analyses[0]["id"])
    expected_source = (
        "[Document body]\nConfigure the DNS resolver."
        if filename.endswith(".docx")
        else "Configure the DNS resolver."
    )
    assert saved["source_text"] == expected_source
    assert saved["analysis"].tasks[0].evidence == "Configure the DNS resolver."

    complete_button = next(button for button in app.button if button.label == "Mark completed")
    app = complete_button.click().run(timeout=60)
    assert not app.exception
    assert repository.list_tasks()[0]["status"] == "completed"
    assert any(selectbox.label == "Select an analysis" for selectbox in app.selectbox)
    assert "Daily productivity briefing" in [header.value for header in app.subheader]

    reopen_button = next(button for button in app.button if button.label == "Reopen task")
    app = reopen_button.click().run(timeout=60)
    assert not app.exception
    assert repository.list_tasks()[0]["status"] == "pending"


def test_docx_structure_reaches_analyzer_and_saved_source(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("DATABASE_PATH", str(tmp_path / "docx-structure.db"))
    monkeypatch.setattr(OllamaClient, "ensure_model_available", lambda self: None)
    prompts: list[str] = []

    def generate(self: OllamaClient, prompt: str, **kwargs: object) -> str:
        prompts.append(prompt)
        return json.dumps(
            {
                "summary": "The document contains section details.",
                "tasks": [
                    {
                        "description": "Review the nested document content.",
                        "evidence": "Nested analyzer phrase",
                    }
                ],
                "events": [],
                "potential_blockers": [],
            }
        )

    monkeypatch.setattr(OllamaClient, "generate", generate)
    document = Document()
    document.sections[0].header.paragraphs[0].text = "Header for analyzer"
    document.sections[0].footer.paragraphs[0].text = "Footer for analyzer"
    document.add_paragraph("Numbered analyzer phrase", style="List Number")
    table = document.add_table(rows=1, cols=1)
    table.cell(0, 0).text = "Outer table content"
    table.cell(0, 0).add_table(rows=1, cols=1).cell(0, 0).text = "Nested analyzer phrase"
    content = BytesIO()
    document.save(content)

    app = AppTest.from_file(str(Path(__file__).parents[1] / "app.py")).run(timeout=60)
    app.file_uploader[0].set_value(
        (
            "structured.docx",
            content.getvalue(),
            "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
        )
    ).run(timeout=60)
    analyze_button = next(button for button in app.button if button.label == "Analyze document")
    app = analyze_button.click().run(timeout=60)

    assert not app.exception
    assert len(prompts) == 1
    assert any("Tables: 2 detected, 2 extracted" in caption.value for caption in app.caption)
    assert any("DOCX structures extracted:" in caption.value for caption in app.caption)
    assert any("Unsupported DOCX structures: none" in caption.value for caption in app.caption)
    for extracted_text in (
        "Header for analyzer",
        "Footer for analyzer",
        "1. Numbered analyzer phrase",
        "Outer table content",
        "Nested analyzer phrase",
    ):
        assert extracted_text in prompts[0]
    repository = DocumentRepository(tmp_path / "docx-structure.db")
    saved = repository.get_analysis(repository.list_analyses()[0]["id"])
    for extracted_text in (
        "Header for analyzer",
        "Footer for analyzer",
        "1. Numbered analyzer phrase",
        "Nested analyzer phrase",
    ):
        assert extracted_text in saved["source_text"]


def test_pdf_page_failure_does_not_send_partial_text_to_analysis(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("DATABASE_PATH", str(tmp_path / "partial.pdf.db"))
    monkeypatch.setattr(OllamaClient, "ensure_model_available", lambda self: None)
    prompts: list[str] = []

    def generate(self: OllamaClient, prompt: str, **kwargs: object) -> str:
        prompts.append(prompt)
        return "{}"

    monkeypatch.setattr(OllamaClient, "generate", generate)

    class FakePage:
        images: list[object] = []

        def __init__(
            self,
            text: str | None = None,
            error: Exception | None = None,
        ) -> None:
            self.text = text
            self.error = error

        def extract_text(self) -> str | None:
            if self.error is not None:
                raise self.error
            return self.text

    class FakeReader:
        is_encrypted = False
        pages = [FakePage("Partial page"), FakePage(error=ValueError("broken page"))]

        def __init__(self, *_args: object, **_kwargs: object) -> None:
            pass

    monkeypatch.setattr(document_service, "PdfReader", FakeReader)
    app = AppTest.from_file(str(Path(__file__).parents[1] / "app.py")).run(timeout=60)
    app.file_uploader[0].set_value(("partial.pdf", b"%PDF-1.4", "application/pdf")).run(timeout=60)
    analyze_button = next(button for button in app.button if button.label == "Analyze document")
    app = analyze_button.click().run(timeout=60)

    assert not app.exception
    assert not prompts
    assert any("PDF page 2 extraction failed" in warning.value for warning in app.warning)
    assert any("Pages processed: 1 of 2" in caption.value for caption in app.caption)


def test_upload_preview_truncation_is_separate_from_extraction_status(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("DATABASE_PATH", str(tmp_path / "preview.db"))
    monkeypatch.setattr(OllamaClient, "ensure_model_available", lambda self: None)
    source_text = "Background information about regional offices. " * 120
    prompts: list[str] = []

    def generate(self: OllamaClient, prompt: str, **kwargs: object) -> str:
        prompts.append(prompt)
        return json.dumps(
            {
                "summary": "Background information about regional offices.",
                "tasks": [],
                "events": [],
                "potential_blockers": [],
            }
        )

    monkeypatch.setattr(OllamaClient, "generate", generate)

    app = AppTest.from_file(str(Path(__file__).parents[1] / "app.py")).run(timeout=60)
    app.file_uploader[0].set_value(("long.txt", source_text.encode(), "text/plain")).run(timeout=60)
    analyze_button = next(button for button in app.button if button.label == "Analyze document")
    app = analyze_button.click().run(timeout=60)

    assert not app.exception
    assert source_text in prompts[0]
    assert len(prompts) == 1
    assert any(
        "Preview truncated to 4,000 characters; this does not truncate" in caption.value
        for caption in app.caption
    )
    assert any("Extraction truncation: none known" in caption.value for caption in app.caption)
    assert any(
        success.value.startswith("Analysis completed and saved locally.") for success in app.success
    )
